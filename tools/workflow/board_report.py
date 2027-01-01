"""What a report of the queue's cards holds, and the checks before it is used."""

import json
import re
from dataclasses import dataclass, fields
from datetime import datetime

VERSION = 1
WAITING = "Waiting on me"
# Most urgent first.
STATUSES = (WAITING, "In progress", "Blocked", "Ready")
# The first line of a draft, which says which work it is for.
IDENTITY = re.compile(r"(?:Work: .+ / .+|Row: \S+)")
ENDINGS = ("finished", "dropped", "held")


class ReportError(Exception):
    """A report that can't be used; the text is the path of the field at fault."""


class OtherVersion(Exception):
    """A report written for another version of the protocol."""


@dataclass(frozen=True)
class Card:
    status: str
    project: str
    item: str
    name: str
    kind: str
    detail: str
    summary: str
    asks: tuple
    board: str
    due: bool
    issue: tuple | None = None

    @property
    def order(self):
        return STATUSES.index(self.status), self.project, self.item

    def line(self, name):
        return f"  {self.status}: {name}{self.detail}: {self.summary}"


@dataclass(frozen=True)
class Reading:
    """One reading of the queue: the cards, held work and how work ended."""

    read_at: datetime
    cards: tuple
    held: frozenset
    endings: dict


@dataclass(frozen=True)
class Report:
    """One report: a reading, or None, and the moves that a row exists for."""

    reading: Reading | None
    moves_filed: frozenset
    # The sender's time when it sent this.
    sent_at: datetime


def parse(body):
    """Return what the report holds."""
    try:
        report = json.loads(body)
    except (ValueError, RecursionError) as error:
        raise ReportError("report") from error
    if not isinstance(report, dict):
        raise ReportError("report")
    # The version comes first: another one may hold anything else.
    if "version" not in report:
        raise ReportError("version")
    if type(report["version"]) is not int or report["version"] != VERSION:
        raise OtherVersion
    whole(report, "", ("version", "sent_at", "reading", "moves_filed"))
    sent_at = time_of(report["sent_at"], "sent_at")
    reading = None if report["reading"] is None else reading_of(report["reading"])
    if reading and reading.read_at > sent_at:
        raise ReportError("reading.read_at")
    moves_filed = frozenset(texts(report["moves_filed"], "moves_filed"))
    return Report(reading, moves_filed, sent_at)


def reading_of(value):
    reading = whole(value, "reading", ("read_at", "cards", "held", "endings"))
    return Reading(
        read_at=time_of(reading["read_at"], "reading.read_at"),
        cards=cards_of(reading["cards"]),
        held=frozenset(texts(reading["held"], "reading.held")),
        endings=endings_of(reading["endings"]),
    )


def whole(value, path, names):
    """Require an object with exactly these fields."""
    if not isinstance(value, dict):
        raise ReportError(path)
    prefix = f"{path}." if path else ""
    for name in names:
        if name not in value:
            raise ReportError(prefix + name)
    for name in value:
        if name not in names:
            raise ReportError(prefix + name)
    return value


def entries(value, path):
    """Return each entry of a list with its path."""
    if not isinstance(value, list):
        raise ReportError(path)
    return [(entry, f"{path}[{index}]") for index, entry in enumerate(value)]


def text(value, path):
    """Require a string that can be handed to another program."""
    if not isinstance(value, str) or "\0" in value:
        raise ReportError(path)
    try:
        value.encode()
    except UnicodeEncodeError as error:
        raise ReportError(path) from error
    return value


def texts(value, path):
    return [text(entry, where) for entry, where in entries(value, path)]


def one_of(value, path, allowed):
    if text(value, path) not in allowed:
        raise ReportError(path)
    return value


def time_of(value, path):
    try:
        time = datetime.fromisoformat(text(value, path))
    except ValueError as error:
        raise ReportError(path) from error
    if time.tzinfo is None:
        raise ReportError(path)
    return time


def cards_of(value):
    cards, names, issues = [], set(), set()
    for entry, path in entries(value, "reading.cards"):
        card = card_of(entry, path)
        # Two cards for one piece of work would each make a new draft on every run.
        if card.name in names:
            raise ReportError(f"{path}.name")
        if card.issue in issues:
            raise ReportError(f"{path}.issue")
        names.add(card.name)
        if card.issue:
            issues.add(card.issue)
        cards.append(card)
    return tuple(cards)


def card_of(value, path):
    whole(value, path, tuple(field.name for field in fields(Card)))
    status = one_of(value["status"], f"{path}.status", STATUSES)
    words = {
        name: text(value[name], f"{path}.{name}")
        for name in ("project", "item", "name", "kind", "detail", "summary", "board")
    }
    name = words["name"]
    first_line = f"Work: {name}" if words["project"] else f"Row: {name}"
    if " ".join(name.split()) != name or not IDENTITY.fullmatch(first_line):
        raise ReportError(f"{path}.name")
    if type(value["due"]) is not bool:
        raise ReportError(f"{path}.due")
    return Card(
        status=status,
        asks=tuple(texts(value["asks"], f"{path}.asks")),
        due=value["due"],
        issue=issue_of(value["issue"], f"{path}.issue"),
        **words,
    )


def issue_of(value, path):
    """Return a repository's short name and the issue's number, or None."""
    if value is None:
        return None
    if not isinstance(value, list) or len(value) != 2:
        raise ReportError(path)
    repository, number = value
    if not text(repository, path) or type(number) is not int or number < 1:
        raise ReportError(path)
    return repository, number


def endings_of(value):
    endings = {}
    for entry, path in entries(value, "reading.endings"):
        whole(entry, path, ("project", "item", "ended"))
        work = tuple(
            text(entry[name], f"{path}.{name}") for name in ("project", "item")
        )
        endings[work] = one_of(entry["ended"], f"{path}.ended", ENDINGS)
    return endings
