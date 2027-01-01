"""Print or write the board card that each piece of open work in OpenRig's queue should have."""

import argparse
import json
import re
import subprocess
import sys
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import config
from board_report import STATUSES, WAITING, Card

LIMIT = 5000
# A `rig` that takes longer than this has hung.
RIG_SECONDS = 60
LIST_ROWS = ["rig", "queue", "list", "-A", "--json", "--full", "--limit", str(LIMIT)]
STATES = {"blocked": "Blocked", "in-progress": "In progress", "pending": "Ready"}
# Notices about another row, which has a card of its own.
NOTICE_TAGS = {"parked-owner-escalation", "stuck-sweep-finding"}
ISSUE = re.compile(r"(.+)-([1-9][0-9]*)")
DRAFT_AGE = timedelta(hours=1)
ASK_LENGTH = 200


class QueueError(Exception):
    """The queue can't be read, or what it answered can't be trusted."""


class RigFailed(QueueError):
    """A `rig` that ended with a fault.

    What it said can hold any text of the queue, so a log names only the exit code.
    """

    def __init__(self, code, said):
        super().__init__(said or f"rig exit {code}")
        self.code = code


class Unplaced(Exception):
    """Why a row can't go on a card of its own work."""


@dataclass(frozen=True)
class Row:
    id: str
    created: datetime
    source: str
    destination: str
    state: str
    tags: tuple
    blocker: str
    summary: str
    body: str
    updated: datetime
    canceled: bool

    def tagged(self, kind):
        """Return the different values of the `kind:` tags that say something."""
        prefix = f"{kind}:"
        return {
            tag.removeprefix(prefix)
            for tag in self.tags
            if tag.startswith(prefix) and tag != prefix
        }

    @property
    def for_a_person(self):
        return (
            self.destination == "mark@external"
            or self.destination.partition("@")[0] == "human"
        )

    @property
    def status(self):
        """Return the card status this row asks for, or None for an unknown state."""
        blocked_on_me = self.state == "blocked" and (
            self.blocker in ("mark", "human") or self.blocker.startswith("human:")
        )
        if self.for_a_person or blocked_on_me:
            return WAITING
        return STATES.get(self.state)

    @property
    def left_out(self):
        return (
            bool(NOTICE_TAGS.intersection(self.tags))
            or "-test-" in self.destination.partition("@")[2]
            or (self.source == "daemon@kernel" and not self.for_a_person)
        )


def one_line(text):
    return " ".join(text.split())


def parse_row(raw):
    name = raw.get("qitemId")
    if not isinstance(name, str) or not name:
        raise QueueError("row ? has no usable qitemId")

    def refuse(field):
        raise QueueError(f"row {name} has no usable {field}")

    def required(field):
        value = raw.get(field)
        if not isinstance(value, str) or not value:
            refuse(field)
        return value

    def optional(field):
        value = raw.get(field)
        if value is not None and not isinstance(value, str):
            refuse(field)
        return value or ""

    try:
        created = datetime.fromisoformat(required("tsCreated"))
    except ValueError:
        refuse("tsCreated")
    if created.tzinfo is None:
        refuse("tsCreated")
    tags = raw.get("tags")
    if tags is None:
        tags = []
    if not isinstance(tags, list) or not all(isinstance(tag, str) for tag in tags):
        refuse("tags")
    return Row(
        id=name,
        created=created,
        source=required("sourceSession"),
        destination=required("destinationSession"),
        state=required("state"),
        tags=tuple(tags),
        blocker=optional("blockedOn"),
        summary=optional("summary"),
        body=optional("body"),
        updated=datetime.fromisoformat(optional("tsUpdated") or required("tsCreated")),
        canceled="canceled" in (raw["state"], optional("closureReason")),
    )


def list_rows(*filters):
    """Read a complete queue listing with optional CLI filters."""
    try:
        done = subprocess.run(
            [*LIST_ROWS, *filters],
            capture_output=True,
            text=True,
            check=False,
            timeout=RIG_SECONDS,
        )
        if done.returncode:
            said = one_line(done.stderr) or one_line(done.stdout)
            raise RigFailed(done.returncode, said)
        answer = json.loads(done.stdout)
    except FileNotFoundError as error:
        raise QueueError("rig is not on the PATH") from error
    except OSError as error:
        raise QueueError(f"rig could not be run: {error}") from error
    except ValueError as error:
        raise QueueError("rig queue list returned invalid JSON") from error
    except subprocess.TimeoutExpired as error:
        raise QueueError(f"rig gave no answer within {RIG_SECONDS} seconds") from error
    if not isinstance(answer, list) or not all(isinstance(row, dict) for row in answer):
        raise QueueError("rig queue list returned no list of rows")
    if len(answer) >= LIMIT:
        raise QueueError(
            f"the queue has {LIMIT} open rows or more, so the list may be cut short"
        )
    return answer


def read_queue():
    return [parse_row(row) for row in list_rows()]


def tagged_rows(project, kind, value):
    rows = list_rows("-a", "--tag", f"project:{project}", "--tag", f"{kind}:{value}")
    return [row for raw in rows if not (row := parse_row(raw)).left_out]


def how_it_ended(project, item, held_slices):
    """Use closed rows to decide whether finished work was canceled."""
    rows = tagged_rows(project, "item", item)
    slices = set().union(*(row.tagged("slice") for row in rows))
    if any((project, name) in held_slices for name in slices):
        return "held"
    for name in sorted(slices):
        members = tagged_rows(project, "slice", name)
        if slice_items(members).get((project, name)) == {item}:
            rows.extend(members)
    if not rows or any(row.state in STATES for row in rows):
        return "finished"
    newest = max(row.created for row in rows)
    latest = max(row.updated for row in rows)
    last = [row for row in rows if row.created == newest or row.updated == latest]
    return (
        "dropped"
        if all(
            row.canceled and (row.created, row.updated) == (newest, latest)
            for row in last
        )
        else "finished"
    )


def slice_items(rows):
    """Return the items that the rows naming both tie to each project's slice."""
    items = defaultdict(set)
    for row in rows:
        names = [row.tagged(kind) for kind in ("project", "slice", "item")]
        if all(len(values) == 1 for values in names):
            project, slice_name, item = (next(iter(values)) for values in names)
            items[project, slice_name].add(item)
    return items


def repository_board(repositories, repository):
    """Return the one board of the repository with this name, or None."""
    found = {
        board
        for full_name, board in repositories.items()
        if full_name.partition("/")[2] == repository
    }
    return found.pop() if len(found) == 1 else None


def place(row, ties, repositories, projects):
    """Return the row's work and its issue, if it names one, or raise Unplaced."""
    project, item, slice_name, issue = (
        row.tagged(kind) for kind in ("project", "item", "slice", "issue")
    )
    if not project:
        raise Unplaced("no project tag")
    if len(project) > 1:
        raise Unplaced("more than one project tag")
    if not item and not slice_name:
        raise Unplaced("no item or slice tag")
    for kind, values in (("item", item), ("slice", slice_name), ("issue", issue)):
        if len(values) > 1:
            raise Unplaced(f"more than one {kind} tag")
    (project,) = project
    if project not in projects:
        raise Unplaced(f"no board for project {project}")
    if row.status is None:
        raise Unplaced(f"unknown state {row.state}")
    if item:
        (item,) = item
    else:
        (slice_name,) = slice_name
        tied = ties.get((project, slice_name), set())
        item = next(iter(tied)) if len(tied) == 1 else slice_name
    if not issue:
        return (project, item), None
    (issue,) = issue
    match = ISSUE.fullmatch(issue)
    if not match:
        raise Unplaced(f"unreadable issue tag {issue}")
    if repository_board(repositories, match[1]) is None:
        raise Unplaced(f"no board for issue {issue}")
    return (project, item), (match[1], int(match[2]))


def listed(names):
    return f"{', '.join(names[:-1])} and {names[-1]}"


def work_name(work):
    return " / ".join(work)


def issue_name(issue):
    return f"{issue[0]}#{issue[1]}"


def group(rows, repositories, projects):
    """Sort the rows into pieces of work, their issues and the rows left unplaced."""
    ties = slice_items(rows)
    works = defaultdict(list)
    issues = defaultdict(set)
    unplaced = []
    for row in rows:
        try:
            work, issue = place(row, ties, repositories, projects)
        except Unplaced as error:
            unplaced.append((row, str(error)))
            continue
        works[work].append(row)
        if issue:
            issues[work].add(issue)
    namers = defaultdict(set)
    for work, named in issues.items():
        for issue in named:
            namers[issue].add(work)
    issue_of = {}
    clashes = {}
    for work, named in issues.items():
        if len(named) > 1:
            names = [issue_name(issue) for issue in sorted(named)]
            clashes[work] = f"{work_name(work)} names issues {listed(names)}"
            continue
        (issue,) = named
        if len(namers[issue]) > 1:
            names = [work_name(other) for other in sorted(namers[issue])]
            clashes[work] = f"issue {issue_name(issue)} is named by {listed(names)}"
        else:
            issue_of[work] = issue
    for work, reason in clashes.items():
        unplaced.extend((row, reason) for row in works.pop(work))
    return works, issue_of, unplaced


def make_card(rows, now, **fields):
    """Make a card from the rows it stands for; the most urgent and oldest speaks."""
    first = min(rows, key=lambda row: (STATUSES.index(row.status), row.created, row.id))
    status = first.status
    if status == "Blocked":
        fields["detail"] = f", on {one_line(first.blocker) or 'nothing named'}"
    age = now - min(row.created for row in rows)
    return Card(
        status=status,
        summary=one_line(first.summary) or "(no summary)",
        asks=all_asks(rows),
        due=status == WAITING or fields["kind"] != "draft" or age >= DRAFT_AGE,
        **fields,
    )


def all_asks(rows):
    waiting = sorted(
        (row for row in rows if row.status == WAITING),
        key=lambda row: (row.created, row.id),
    )
    distinct = dict.fromkeys(ask(row.body) or one_line(row.summary) for row in waiting)
    return tuple(
        text if len(text) <= ASK_LENGTH else text[: ASK_LENGTH - 3] + "..."
        for text in distinct
        if text
    )


def ask(body):
    """Return what a waiting row asks of me, on one line."""
    lines = [line.strip() for line in body.splitlines()]
    asked = [
        one_line(line.removeprefix("Ask:")) for line in lines if line.startswith("Ask:")
    ]
    texts = asked + [one_line(line.lstrip("#")) for line in lines]
    text = next((text for text in texts if text), "")
    return text


def count(number, noun):
    return f"{number} {noun}{'' if number == 1 else 's'}"


def work_out(rows, now, repositories, projects, fallback):
    """Derive cards and the unplaced rows from one queue snapshot."""
    kept = [row for row in rows if not row.left_out]
    works, issue_of, unplaced = group(kept, repositories, projects)
    cards = []
    for work, members in works.items():
        project, item = work
        issue = issue_of.get(work)
        cards.append(
            make_card(
                members,
                now,
                project=project,
                item=item,
                name=one_line(work_name(work)),
                kind=issue_name(issue) if issue else "draft",
                detail="",
                board=repository_board(repositories, issue[0])
                if issue
                else projects[project],
                issue=issue,
            )
        )
    not_placed = []
    for row, reason in sorted(unplaced, key=lambda entry: entry[0].id):
        if row.status == WAITING:
            cards.append(
                make_card(
                    [row],
                    now,
                    project="",
                    item=row.id,
                    name=row.id,
                    kind="draft",
                    detail=f", {reason}",
                    board=fallback,
                )
            )
        else:
            summary = one_line(row.summary) or "(no summary)"
            not_placed.append(f"  {row.id}: {reason}: {summary}")
    cards.sort(key=lambda card: card.order)
    held, held_slices = held_work(unplaced, projects)
    return cards, not_placed, held, held_slices, len(rows) - len(kept)


def held_work(unplaced, projects):
    """Track work named by an open row that cannot be placed."""
    names, slices = set(), set()
    for row, _ in unplaced:
        for tag in row.tagged("issue"):
            if match := ISSUE.fullmatch(tag):
                names.add(issue_name((match[1], int(match[2]))))
        own_projects = row.tagged("project")
        if not own_projects or not own_projects <= projects.keys():
            own_projects |= projects.keys()
        for project in own_projects:
            for item in row.tagged("item") | row.tagged("slice"):
                names.add(f"Work: {one_line(work_name((project, item)))}")
            if not row.tagged("item"):
                slices.update((project, name) for name in row.tagged("slice"))
    return names, slices


def report(work, products):
    """Return the lines that `show` prints."""
    cards, not_placed, _, _, left_out = work
    due = [card for card in cards if card.due]
    too_new = [card for card in cards if not card.due]

    lines = []
    for product in products:
        on_board = [card for card in due if card.board == product]
        if on_board:
            lines.append(product)
        for card in on_board:
            lines.append(card.line(f"{card.name} ({card.kind})"))
            lines.extend(f"    Asks: {text}" for text in card.asks)
    if too_new:
        lines.append("Too new for a draft card")
        lines.extend(card.line(card.name) for card in too_new)
    if not_placed:
        lines.append("Not placed")
        lines.extend(not_placed)
    lines.append(
        f"{count(len(due), 'card')}, {len(too_new)} too new, "
        f"{count(len(not_placed), 'row')} not placed, "
        f"{count(left_out, 'row')} left out"
    )
    return lines


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("show", help="print the cards without touching any board")
    writing = commands.add_parser("write", help="make one board match the cards")
    writing.add_argument("board", help="the board's name in workflow.toml")
    writing.add_argument(
        "--dry-run", action="store_true", help="print the changes without making them"
    )
    args = parser.parse_args(argv)
    try:
        settings = config.load_card_config()
        if args.command == "write":
            address = config.load_board_address(args.board, not args.dry_run)
            bot = config.load_bot()
        rows = read_queue()
    except config.ConfigError as error:
        print(f"boards: {error}", file=sys.stderr)
        return 2
    except QueueError as error:
        print(f"boards: {error}", file=sys.stderr)
        return 1
    products, repositories, projects, fallback = settings
    work = work_out(rows, datetime.now(timezone.utc), repositories, projects, fallback)
    if args.command == "show":
        print("\n".join(report(work, products)))
        return 0
    try:
        import board_write

        cards, not_placed, held, held_slices, _ = work
        lines, total, good = board_write.sync(
            args.board,
            address,
            bot,
            repositories,
            cards,
            held,
            lambda project, item: how_it_ended(project, item, held_slices),
            args.dry_run,
        )
    except (QueueError, board_write.BoardError) as error:
        print(f"boards: {error}", file=sys.stderr)
        return 1
    if not_placed:
        lines.extend(["Not placed", *not_placed])
    print("\n".join([*lines, f"{total}, {count(len(not_placed), 'row')} not placed"]))
    return 0 if good else 1


if __name__ == "__main__":
    raise SystemExit(main())
