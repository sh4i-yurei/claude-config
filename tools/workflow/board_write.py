"""Reconcile one GitHub project board with cards derived from the queue."""

import hashlib
import re
import time
from dataclasses import dataclass, field
from datetime import datetime

from board_report import IDENTITY
from issue import IssueError, add_card, graphql, single_line

STATUSES = ("Backlog", "Ready", "In progress", "Blocked", "Waiting on me", "Done")
# An open issue's card in one of these is work that somebody is on.
BUSY = ("In progress", "Blocked", "Waiting on me")
# What is waited when GitHub names a limit and no time with it.
LIMIT_SECONDS = 60
RECORD = "Set by program"
VARIABLE = re.compile(r"\$(\w+)")

# What the board itself says: its title and its newest status update.
SIGNS = """fragment Signs on ProjectV2 {
 title
 statusUpdates(first: 1, orderBy: {field: CREATED_AT, direction: DESC}) {
  nodes { id status body creator { login } }
 }
}"""
READ_SIGNS = (
    """query($board: ID!) { node(id: $board) { ... on ProjectV2 { ...Signs } } }
"""
    + SIGNS
)
SET_TITLE = """mutation($board: ID!, $title: String!) {
 updateProjectV2(input: {projectId: $board, title: $title}) { clientMutationId }
}"""
ADD_UPDATE = """mutation($board: ID!, $status: ProjectV2StatusUpdateStatus!, $body: String!) {
 createProjectV2StatusUpdate(input: {projectId: $board, status: $status, body: $body}) {
  clientMutationId
 }
}"""
CHANGE_UPDATE = """mutation($update: ID!, $status: ProjectV2StatusUpdateStatus!, $body: String!) {
 updateProjectV2StatusUpdate(input: {statusUpdateId: $update, status: $status, body: $body}) {
  clientMutationId
 }
}"""
BOARD = (
    """query($owner: String!, $number: Int!, $after: String) {
 viewer { login }
 repositoryOwner(login: $owner) { ... on ProjectV2Owner {
  projectV2(number: $number) {
   id public viewerCanUpdate ...Signs
   fields(first: 50) { nodes {
    ... on ProjectV2FieldCommon { id name dataType }
    ... on ProjectV2SingleSelectField { options { id name } }
   } }
   items(first: 100, after: $after, archivedStates: [ARCHIVED, NOT_ARCHIVED]) {
    pageInfo { hasNextPage endCursor }
    nodes {
     id isArchived createdAt
     status: fieldValueByName(name: "Status") {
      ... on ProjectV2ItemFieldSingleSelectValue { name updatedAt }
     }
     asks: fieldValueByName(name: "Asks") {
      ... on ProjectV2ItemFieldTextValue { text }
     }
     outcome: fieldValueByName(name: "Outcome") {
      ... on ProjectV2ItemFieldTextValue { text }
     }
     record: fieldValueByName(name: "Set by program") {
      ... on ProjectV2ItemFieldTextValue { text }
     }
     content {
      __typename
      ... on DraftIssue { id title body creator { login } }
      ... on Issue {
       number state stateReason(enableDuplicate: true)
       repository { nameWithOwner }
      }
     }
    }
   }
  }
 } }
}
"""
    + SIGNS
)
ISSUE = """query($url: URI!) { resource(url: $url) {
 ... on Issue { id number repository { nameWithOwner } }
} }"""
# The last hundred status changes; GitHub keeps one history for all of an issue's boards.
HISTORY = """query($url: URI!) { resource(url: $url) {
 ... on Issue {
  timelineItems(last: 100, itemTypes: [PROJECT_V2_ITEM_STATUS_CHANGED_EVENT]) {
   nodes { ... on ProjectV2ItemStatusChangedEvent {
    actor { login } createdAt status project { id }
   } }
  }
 }
} }"""
CARD_STATUS = """query($item: ID!) { node(id: $item) {
 ... on ProjectV2Item { status: fieldValueByName(name: "Status") {
  ... on ProjectV2ItemFieldSingleSelectValue { name }
 } }
} }"""
CREATE_DRAFT = """mutation($board: ID!, $title: String!, $body: String!) {
 add: addProjectV2DraftIssue(input: {projectId: $board, title: $title, body: $body}) {
  projectItem { id }
 }
}"""
OPERATIONS = {
    "unarchive": "unarchiveProjectV2Item(input: {projectId: $board, itemId: $item}) { clientMutationId }",
    "text": "updateProjectV2DraftIssue(input: {draftIssueId: $draft, title: $title, body: $body}) { clientMutationId }",
    "status": "updateProjectV2ItemFieldValue(input: {projectId: $board, itemId: $item, fieldId: $statusField, value: {singleSelectOptionId: $option}}) { clientMutationId }",
    "asks": "updateProjectV2ItemFieldValue(input: {projectId: $board, itemId: $item, fieldId: $asksField, value: {text: $asks}}) { clientMutationId }",
    "outcome": "updateProjectV2ItemFieldValue(input: {projectId: $board, itemId: $item, fieldId: $outcomeField, value: {text: $outcome}}) { clientMutationId }",
    "going": "updateProjectV2ItemFieldValue(input: {projectId: $board, itemId: $item, fieldId: $recordField, value: {text: $going}}) { clientMutationId }",
    "settled": "updateProjectV2ItemFieldValue(input: {projectId: $board, itemId: $item, fieldId: $recordField, value: {text: $settled}}) { clientMutationId }",
    "clear_asks": "clearProjectV2ItemFieldValue(input: {projectId: $board, itemId: $item, fieldId: $asksField}) { clientMutationId }",
    "clear_outcome": "clearProjectV2ItemFieldValue(input: {projectId: $board, itemId: $item, fieldId: $outcomeField}) { clientMutationId }",
}


class BoardError(Exception):
    """A required board read or write prerequisite failed."""

    # Seconds to leave GitHub alone, when a limit caused this.
    wait = None
    # The board was read, and what to write to it couldn't be worked out.
    planning = False


class MovedDuringWrite(Exception):
    """The card's status changed since the board was read."""


@dataclass
class Change:
    label: str
    differences: list
    desired: dict
    item_id: str = ""
    draft_id: str = ""
    issue_id: str = ""
    seen_status: str = ""
    batches: list = field(default_factory=list)

    @property
    def card(self):
        """The label without the status it asks for."""
        return self.label.partition(": ")[2]


@dataclass(frozen=True)
class Move:
    """A card that somebody moved by hand, as one run saw it."""

    name: str
    card: str
    # Where the program last put the card or meant to, and where it is.
    source: str
    target: str
    at: str
    board_id: str
    # Empty for a draft, which has no history.
    issue_url: str


@dataclass
class Written:
    """What writing one board did."""

    problems: list
    plan: "Plan"
    made: list
    failed: list
    untried: list
    # Seconds to leave GitHub alone, or None without a limit.
    wait: int | None = None
    # Why the guard let nothing be planned or written.
    stopped: str = ""
    # Cards that somebody moved while they were being written.
    moved: list = field(default_factory=list)


def shorten(text, limit):
    return text if len(text) <= limit else text[: limit - 3] + "..."


def field_text(text):
    raw = text.encode()
    return text if len(raw) <= 1024 else raw[:1021].decode(errors="ignore") + "..."


def asks_text(asks):
    value = " | ".join(asks)
    if len(asks) > 1:
        value = f"{len(asks)} asks: {value}"
    return field_text(value)


def key_for(card):
    return f"Work: {card.name}" if card.project else f"Row: {card.name}"


def desired_draft(card, issue_missing=""):
    lines = [
        key_for(card),
        f"Status: {card.status}",
        "",
        shorten(card.summary, 1000),
    ]
    if card.detail:
        lines.append("Note: " + shorten(card.detail.removeprefix(", "), 1000))
    if issue_missing:
        lines.append(f"Note: issue {issue_missing} wasn't found")
    lines.extend(f"Asks: {text}" for text in card.asks)
    return {
        "status": card.status,
        "asks": asks_text(card.asks),
        "outcome": "",
        "title": shorten(card.name if card.project else card.summary, 200),
        "body": "\n".join(lines),
    }


def desired_issue(status, asks="", outcome=""):
    return {"status": status, "asks": asks, "outcome": outcome, "title": "", "body": ""}


def read_board(owner, number, options):
    items = []
    cursor = None
    while True:
        data = graphql(BOARD, **options, owner=owner, number=number, after=cursor)[
            "data"
        ]
        board = (data["repositoryOwner"] or {}).get("projectV2")
        if board is None:
            raise BoardError(f"no board {number} of {owner} can be read")
        page = board["items"]
        items.extend(page["nodes"])
        if not page["pageInfo"]["hasNextPage"]:
            return data["viewer"]["login"], board, items
        cursor = page["pageInfo"]["endCursor"]


def problems_with(board):
    fields = {entry["name"]: entry for entry in board["fields"]["nodes"] if entry}
    options = {
        option["name"] for option in fields.get("Status", {}).get("options") or []
    }
    problems = [f"no {name} column" for name in STATUSES if name not in options]
    problems += [
        f"no text field {name}"
        for name in ("Asks", "Outcome", RECORD)
        if fields.get(name, {}).get("dataType") != "TEXT"
    ]
    if board["public"]:
        problems.append("it is public")
    return problems


def lookup_issue(repository, number, options):
    url = f"https://github.com/{repository}/issues/{number}"
    found = graphql(ISSUE, **options, url=url)["data"]["resource"]
    if not found or found.get("number") != number:
        return ""
    return (
        found["id"]
        if found["repository"]["nameWithOwner"].lower() == repository.lower()
        else ""
    )


def current(node, name):
    value = node[name] or {}
    return value.get("name" if name == "status" else "text") or ""


def moved_by_hand(node, wanted):
    """Recognize a status outside the program's finished or unfinished move."""
    column = current(node, "status")
    record = current(node, "record")
    if not column or column == wanted or not record or record.startswith("?"):
        return False
    previous, separator, latest = record.rpartition(" > ")
    if not separator:
        latest = record
    if latest not in STATUSES:
        return False
    return column not in (previous, latest)


def move_of(node, label, board_id):
    """Describe a moved card. Its name stays the same until it is moved again."""
    at = node["status"]["updatedAt"]
    content = node["content"]
    url = ""
    if content["__typename"] == "Issue":
        repository = content["repository"]["nameWithOwner"]
        url = f"https://github.com/{repository}/issues/{content['number']}"
    return Move(
        name=hashlib.sha256(f"{node['id']} {at}".encode()).hexdigest()[:16],
        card=label.partition(": ")[2],
        source=current(node, "record").rpartition(" > ")[2],
        target=current(node, "status"),
        at=at,
        board_id=board_id,
        issue_url=url,
    )


def moved_by_another(move, owner, options):
    """Say whether GitHub shows that another account than the owner made this move."""
    found = graphql(HISTORY, **options, url=move.issue_url)["data"]["resource"]
    nodes = ((found or {}).get("timelineItems") or {}).get("nodes") or []
    events = [
        event
        for event in nodes
        if event and (event["project"] or {}).get("id") == move.board_id
    ]
    if not events:
        return False
    last = events[-1]
    login = (last["actor"] or {}).get("login")
    return (
        last["status"] == move.target
        and datetime.fromisoformat(last["createdAt"]) >= datetime.fromisoformat(move.at)
        and login is not None
        and login.lower() != owner.lower()
    )


def differences(node, desired):
    said, operations = [], []
    if node["isArchived"]:
        said.append("was archived")
        operations.append("unarchive")
    actual_status = current(node, "status")
    if actual_status != desired["status"]:
        said.append(f"was {actual_status}" if actual_status else "had no status")
    content = node["content"]
    if desired["body"] and (
        content["title"],
        content["body"].replace("\r\n", "\n"),
    ) != (desired["title"], desired["body"]):
        said.append("text")
        operations.append("text")
    for name in ("asks", "outcome"):
        if current(node, name) != desired[name]:
            said.append(name)
            operations.append(name if desired[name] else f"clear_{name}")
    if actual_status == desired["status"] and current(node, "record") != actual_status:
        said.append("set by program")
        operations.append("settled")
    return said, operations


class Plan:
    def __init__(self, board_name, repositories, bot, options, board_id, undo):
        self.repositories = [
            repo for repo, name in repositories.items() if name == board_name
        ]
        self.bot = bot
        self.changes = []
        self.left = []
        self.right = 0
        self.duplicates = []
        self.options = options
        self.board_id = board_id
        # The names of the moves to put back.
        self.undo = undo
        self.moves = []
        # What the service reports: (card, reason), and work not yet seen finished.
        self.problems = []
        self.unconfirmed = set()
        # Cards whose work is gone, while how it ended isn't known.
        self.waiting = []

    def repository(self, short_name):
        return next(
            repo for repo in self.repositories if repo.partition("/")[2] == short_name
        )

    def collect(self, nodes):
        drafts, issues = {}, {}
        for node in sorted(nodes, key=lambda n: (n["createdAt"], n["id"])):
            content = node["content"] or {"__typename": "Unreadable"}
            kind = content["__typename"]
            if kind == "Issue":
                repo = content["repository"]["nameWithOwner"]
                if repo in self.repositories:
                    issues[repo, content["number"]] = node
            elif (
                kind == "DraftIssue"
                and (content["creator"] or {}).get("login") == self.bot
            ):
                key = single_line(content["body"].partition("\n")[0])
                if IDENTITY.fullmatch(key):
                    if key in drafts:
                        self.duplicates.append((key, node))
                    else:
                        drafts[key] = node
                else:
                    self.leave(
                        single_line(content["title"]),
                        "its first line doesn't say which work it is",
                    )
        return drafts, issues

    def leave(self, name, reason):
        """Leave a card alone because of a fault."""
        self.left.append(f"{name}: {reason}")
        self.problems.append((name, reason))

    def compare(self, label, node, desired, split_outcome=False):
        said, operations = differences(node, desired)
        actual = current(node, "status")
        moved = moved_by_hand(node, desired["status"])
        # An archived card drops out: it comes back first, and is judged after that.
        if moved and not node["isArchived"]:
            move = move_of(node, label, self.board_id)
            self.moves.append(move)
            moved = move.name not in self.undo
        if moved:
            said = [part for part in said if part != f"was {actual}"]
            self.left.append(f"{label}: moved by hand to {actual}")
        changing_status = actual != desired["status"] and not moved
        if not operations and not changing_status:
            if not moved:
                self.right += 1
            return
        batches = []
        if split_outcome and "outcome" in operations:
            operations.remove("outcome")
            batches.append(["outcome"])
        if changing_status:
            batches.extend([[*operations, "going"], ["status"], ["settled"]])
        else:
            batches.append(operations)
        self.changes.append(
            Change(
                label,
                said,
                desired,
                item_id=node["id"],
                draft_id=(node["content"] or {}).get("id", ""),
                seen_status=actual,
                batches=batches,
            )
        )

    def create(self, label, desired, issue_id=""):
        first = ["asks", "going"] if desired["asks"] else ["going"]
        self.changes.append(
            Change(
                label,
                ["new card"],
                desired,
                issue_id=issue_id,
                batches=[first, ["status"], ["settled"]],
            )
        )

    def active(self, card, drafts, issues):
        missing = ""
        if card.issue:
            repo, number = card.issue
            full = self.repository(repo)
            key = (full, number)
            label = f"{card.status}: {card.name} ({card.kind})"
            wanted = desired_issue(card.status, asks_text(card.asks))
            if key in issues:
                self.compare(label, issues[key], wanted)
                return key
            issue_id = lookup_issue(full, number, self.options)
            if issue_id:
                self.create(label, wanted, issue_id)
                return key
            missing = card.kind
        wanted = desired_draft(card, missing)
        label = f"{card.status}: {card.name} (draft)"
        old = drafts.pop(key_for(card), None)
        if old:
            self.compare(label, old, wanted)
        elif card.due:
            self.create(label, wanted)
        return None

    def hold(self, name):
        self.leave(name, "it has a row that isn't placed")

    def finish_draft(self, key, node, elsewhere, ended):
        if node["isArchived"]:
            return
        kind, _, name = key.partition(": ")
        where = elsewhere.get(key)
        if kind == "Row":
            reason = "This row no longer needs a card here."
        elif where:
            reason = f"Its card is now {where}."
        else:
            reason = "No open row names this work any more."
        body = f"{key}\nStatus: Done\n\n{reason}"
        # A card with the finished text was looked up already, wherever it was moved since.
        known = node["content"]["body"].replace("\r\n", "\n") == body and (
            current(node, "status") == "Done" or moved_by_hand(node, "Done")
        )
        outcome = current(node, "outcome") if known else ""
        if not known and kind == "Work" and not where:
            work = tuple(name.split(" / ", 1))
            self.unconfirmed.add(work)
            end = ended(*work)
            if end is None:
                self.waiting.append(f"{name} (draft)")
                return
            if end == "held":
                self.hold(name)
                return
            if end == "dropped":
                outcome = "Dropped"
        desired = {
            "status": "Done",
            "asks": "",
            "outcome": outcome,
            "title": node["content"]["title"],
            "body": body,
        }
        self.compare(
            f"Done: {name} (draft)", node, desired, split_outcome=bool(outcome)
        )

    def finish_duplicate(self, key, node):
        if node["isArchived"]:
            return
        content = node["content"]
        desired = {
            "status": "Done",
            "asks": "",
            "outcome": "",
            "title": content["title"],
            "body": f"{key}\nStatus: Done\n\nAn older card stands for this work.",
        }
        self.compare(f"Done: {key.partition(': ')[2]} (second draft)", node, desired)

    def idle_issue(self, key, node):
        if node["isArchived"]:
            return
        content = node["content"]
        if content["state"] == "CLOSED":
            desired = desired_issue(
                "Done",
                outcome="Dropped" if content["stateReason"] == "NOT_PLANNED" else "",
            )
        else:
            status = current(node, "status")
            desired = desired_issue(
                status if status in ("Backlog", "Ready") else "Backlog"
            )
        short = f"{key[0].partition('/')[2]}#{key[1]}"
        self.compare(f"{desired['status']}: {short}", node, desired)


def make_plan(
    board_name, repositories, bot, nodes, cards, held, ended, options, board_id, undo
):
    plan = Plan(board_name, repositories, bot, options, board_id, undo)
    drafts, issues = plan.collect(nodes)
    elsewhere, used = {}, set()
    for card in cards:
        if card.board != board_name:
            elsewhere[key_for(card)] = f"on the {card.board} board"
            continue
        issue = plan.active(card, drafts, issues)
        if issue:
            used.add(issue)
            elsewhere[key_for(card)] = f"issue {card.kind}"
    for key, node in drafts.items():
        if key in held:
            plan.hold(key.partition(": ")[2])
        else:
            plan.finish_draft(key, node, elsewhere, ended)
    for key, node in plan.duplicates:
        plan.finish_duplicate(key, node)
    for key, node in sorted(issues.items()):
        if key in used:
            continue
        short = f"{key[0].partition('/')[2]}#{key[1]}"
        if short in held:
            plan.hold(short)
        else:
            plan.idle_issue(key, node)
    return plan


def count_in_use(board_name, repositories, bot, nodes, cards, held):
    """Count the cards in use, and those among them that the reading takes out of use."""
    plan = Plan(board_name, repositories, bot, options={}, board_id="", undo=set())
    drafts, issues = plan.collect(nodes)
    works = {key_for(card) for card in cards} | held
    on_issues = {card.issue for card in cards}
    used = [
        key not in works
        for key, node in [*drafts.items(), *plan.duplicates]
        if not node["isArchived"] and current(node, "status") != "Done"
    ]
    for (repository, number), node in issues.items():
        closed = node["content"]["state"] == "CLOSED"
        if node["isArchived"] or closed or current(node, "status") not in BUSY:
            continue
        short = repository.partition("/")[2]
        used.append(
            (short, number) not in on_issues and f"{short}#{number}" not in held
        )
    return sum(used), len(used)


def limit_wait(error):
    """Return the seconds to wait when this fault is a rate limit, or None."""
    if error.wait:
        return error.wait
    return LIMIT_SECONDS if "rate limit" in str(error).lower() else None


def failed_request(error):
    fault = BoardError(single_line(str(error)))
    fault.wait = limit_wait(error)
    return fault


class Requests:
    """The requests for one board, whose writes are a second apart."""

    def __init__(self, gh):
        self.gh = gh
        self.started = False

    def pace(self):
        """Leave a second between two writes."""
        if self.started:
            time.sleep(1)
        self.started = True

    def read(self, query, **variables):
        return graphql(query, **self.gh, **variables)["data"]

    def write(self, query, **variables):
        self.pace()
        return self.read(query, **variables)


@dataclass
class Opened:
    """One board as it was read, before anything is written to it."""

    # The account that read it, and the one that may write it.
    viewer: str
    bot: str
    board: dict
    nodes: list
    requests: Requests

    def faults(self):
        """Say what keeps the board from being written."""
        if self.viewer != self.bot:
            return [f"the GitHub account is {self.viewer}, not {self.bot}"]
        faults = problems_with(self.board)
        if not self.board["viewerCanUpdate"]:
            faults.append(f"{self.bot} can't change it")
        return faults

    def may_be_signed(self):
        """Say whether its title and header may be written, also without a column."""
        return (
            self.viewer == self.bot
            and not self.board["public"]
            and self.board["viewerCanUpdate"]
        )

    def title(self):
        return self.board["title"]

    def newest_update(self):
        """Return the status update that GitHub shows at the top, or None."""
        nodes = self.board["statusUpdates"]["nodes"]
        return nodes[0] if nodes else None

    def read_signs(self):
        """Read the title and the newest status update again."""
        found = self.requests.read(READ_SIGNS, board=self.board["id"])["node"]
        self.board.update(title=found["title"], statusUpdates=found["statusUpdates"])

    def set_title(self, title):
        self.requests.write(SET_TITLE, board=self.board["id"], title=title)

    def add_update(self, status, body):
        self.requests.write(
            ADD_UPDATE, board=self.board["id"], status=status, body=body
        )

    def change_update(self, update, status, body):
        self.requests.write(CHANGE_UPDATE, update=update, status=status, body=body)


def open_board(address, bot, options):
    """Read one board, for writing it or only to know that it can be."""
    try:
        viewer, board, nodes = read_board(address["owner"], address["number"], options)
    except IssueError as error:
        raise failed_request(error) from error
    return Opened(viewer, bot, board, nodes, Requests(options))


class Writer:
    def __init__(self, board, requests):
        self.requests = requests
        fields = {entry["name"]: entry for entry in board["fields"]["nodes"] if entry}
        self.options = {
            option["name"]: option["id"] for option in fields["Status"]["options"]
        }
        self.values = {
            "board": board["id"],
            "statusField": fields["Status"]["id"],
            "asksField": fields["Asks"]["id"],
            "outcomeField": fields["Outcome"]["id"],
            "recordField": fields[RECORD]["id"],
        }

    def apply(self, change):
        values = {
            **self.values,
            "item": change.item_id,
            "draft": change.draft_id,
            "content": change.issue_id,
            "title": change.desired["title"],
            "body": change.desired["body"],
            "asks": change.desired["asks"],
            "outcome": change.desired["outcome"],
            "option": self.options[change.desired["status"]],
            "going": f"{change.seen_status or '?'} > {change.desired['status']}",
            "settled": change.desired["status"],
        }
        if not change.item_id:
            if change.issue_id:
                self.requests.pace()
                values["item"] = add_card(
                    values["board"], values["content"], **self.requests.gh
                )
            else:
                added = self.requests.write(
                    CREATE_DRAFT,
                    **{key: values[key] for key in ("board", "title", "body")},
                )
                values["item"] = added["add"]["projectItem"]["id"]
        for batch in change.batches:
            if batch == ["status"] and change.item_id:
                fresh = self.requests.read(CARD_STATUS, item=change.item_id)["node"]
                if fresh is None or current(fresh, "status") != change.seen_status:
                    raise MovedDuringWrite
            fields = " ".join(f"{name}: {OPERATIONS[name]}" for name in batch)
            names = sorted(set(VARIABLE.findall(fields)))
            declarations = ", ".join(
                f"${name}: {'String!' if name in ('title', 'body', 'option', 'asks', 'outcome', 'going', 'settled') else 'ID!'}"
                for name in names
            )
            self.requests.write(
                f"mutation({declarations}) {{ {fields} }}",
                **{name: values[name] for name in names},
            )


def write_board(
    name,
    opened,
    repositories,
    cards,
    held,
    ended,
    dry_run,
    halted=lambda: False,
    undo=frozenset(),
    guard=None,
):
    """Make one opened board match the cards and return what was done.

    `ended` says how finished work ended, or None while that isn't known. `halted` is
    asked before each card. A card moved by hand stays where it is unless `undo` has
    its move's name. `guard` is told how many cards in use the reading would take out
    of use, and of how many; when it says so, nothing is planned or written.
    """
    bot, board, nodes = opened.bot, opened.board, opened.nodes
    options = opened.requests.gh
    problems = problems_with(board)
    if not dry_run:
        faults = opened.faults()
        if opened.viewer != bot:
            raise BoardError(faults[0])
        if faults:
            raise BoardError(f"{name} can't be written: {', '.join(faults)}")
    try:
        if guard:
            gone, used = count_in_use(name, repositories, bot, nodes, cards, held)
            if guard(gone, used):
                said = f"the reading would end {gone} of {used} cards in use"
                return Written(problems, None, [], [], [], stopped=said)
        plan = make_plan(
            name,
            repositories,
            bot,
            nodes,
            cards,
            held,
            ended,
            options=options,
            board_id=board["id"],
            undo=undo,
        )
    except IssueError as error:
        fault = failed_request(error)
        fault.planning = True
        raise fault from error

    made, failed, untried, moved = [], [], [], []
    writer = None if dry_run else Writer(board, opened.requests)
    wait = None
    for change in plan.changes:
        if dry_run:
            made.append(change)
        elif wait or halted():
            untried.append(change)
        else:
            try:
                writer.apply(change)
            except MovedDuringWrite:
                moved.append(change)
                plan.left.append(f"{change.label}: moved while it was being written")
            except IssueError as error:
                failed.append((change, single_line(str(error))))
                wait = limit_wait(error)
            else:
                made.append(change)
    return Written(problems, plan, made, failed, untried, wait, moved=moved)


def sync(name, address, bot, repositories, cards, held, ended, dry_run):
    opened = open_board(address, bot, {})
    written = write_board(name, opened, repositories, cards, held, ended, dry_run)
    plan = written.plan
    made = [
        f"  {change.label}: {', '.join(change.differences)}" for change in written.made
    ]
    failed = [f"  {change.label}: {reason}" for change, reason in written.failed]
    failed += [f"  {change.label}: not tried" for change in written.untried]

    lines = []
    for heading, entries in (
        ("Can't be written yet", [f"  {problem}" for problem in written.problems]),
        ("Would change" if dry_run else "Changed", made),
        ("Failed", failed),
        ("Left alone", [f"  {entry}" for entry in plan.left]),
    ):
        if entries:
            lines.extend([heading, *entries])
    total = (
        f"{len(made)} {'to change' if dry_run else 'changed'}, {len(failed)} failed, "
        f"{plan.right} already right, {len(plan.left)} left alone"
    )
    return lines, total, not failed
