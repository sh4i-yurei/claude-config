"""What a report of the queue's cards must look like to be used."""

import copy
import importlib
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

FOLDER = Path(__file__).parent / "fixtures/board_reports"
REPORT = json.loads((FOLDER / "report.json").read_text())
PROGRAM = Path(__file__).resolve().parents[1] / "tools/workflow/board_report.py"


@pytest.fixture
def reports():
    assert PROGRAM.exists(), "there is no board_report.py"
    return importlib.import_module("tools.workflow.board_report")


def changed(path, value):
    """Return the example report with one place changed; a value of ... takes it out."""
    report = copy.deepcopy(REPORT)
    place = report
    for step in path[:-1]:
        place = place[step]
    if value is ...:
        del place[path[-1]]
    else:
        place[path[-1]] = value
    return json.dumps(report)


def test_01_the_example_is_read_whole(reports):
    report = reports.parse((FOLDER / "report.json").read_bytes())
    reading = report.reading

    assert report.moves_filed == {"5f0c6a1d9e3b7c24"}
    assert report.sent_at == datetime(2026, 12, 30, 12, tzinfo=timezone.utc)

    assert reading.read_at == datetime(2026, 12, 30, 12, tzinfo=timezone.utc)
    assert [card.name for card in reading.cards] == ["alpha / one", "alpha / two", "q9"]
    assert reading.cards[0] == reports.Card(
        status="Waiting on me",
        project="alpha",
        item="one",
        name="alpha / one",
        kind="draft",
        detail="",
        summary="Pick a colour",
        asks=("Red or blue?",),
        board="Zebra",
        due=True,
        issue=None,
    )
    assert reading.cards[1].issue == ("engine", 7)
    assert reading.held == {"Work: alpha / three", "engine#8"}
    assert reading.endings == {("alpha", "four"): "dropped"}


def test_01_a_report_without_a_reading_only_says_the_sender_is_there(reports):
    report = reports.parse((FOLDER / "alive.json").read_bytes())
    assert (report.reading, report.moves_filed) == (None, frozenset())


CARD = ("reading", "cards", 1)


@pytest.mark.parametrize(
    ("path", "value", "named"),
    [
        (("reading",), ..., "reading"),
        (("reading",), [], "reading"),
        (("version",), ..., "version"),
        (("extra",), 1, "extra"),
        (("sent_at",), ..., "sent_at"),
        (("sent_at",), None, "sent_at"),
        (("sent_at",), 5, "sent_at"),
        (("sent_at",), "today", "sent_at"),
        (("sent_at",), "2026-12-30T12:00:00", "sent_at"),
        (("sent_at",), "2026-12-30T11:59:59+00:00", "reading.read_at"),
        (("moves_filed",), ..., "moves_filed"),
        (("moves_filed",), "5f0c", "moves_filed"),
        (("moves_filed", 0), 5, "moves_filed[0]"),
        (("reading", "read_at"), ..., "reading.read_at"),
        (("reading", "read_at"), 5, "reading.read_at"),
        (("reading", "read_at"), "soon", "reading.read_at"),
        (("reading", "read_at"), "2026-12-30T12:00:00", "reading.read_at"),
        (("reading", "extra"), 1, "reading.extra"),
        (("reading", "cards"), {}, "reading.cards"),
        (CARD, "card", "reading.cards[1]"),
        ((*CARD, "summary"), ..., "reading.cards[1].summary"),
        ((*CARD, "extra"), 1, "reading.cards[1].extra"),
        ((*CARD, "summary"), None, "reading.cards[1].summary"),
        ((*CARD, "summary"), "a\0b", "reading.cards[1].summary"),
        ((*CARD, "summary"), "\ud800", "reading.cards[1].summary"),
        ((*CARD, "status"), "Done", "reading.cards[1].status"),
        ((*CARD, "status"), [], "reading.cards[1].status"),
        ((*CARD, "name"), "", "reading.cards[1].name"),
        ((*CARD, "name"), "alpha /\ntwo", "reading.cards[1].name"),
        ((*CARD, "name"), "two", "reading.cards[1].name"),
        (("reading", "cards", 2, "name"), "q 9", "reading.cards[2].name"),
        ((*CARD, "name"), "alpha / one", "reading.cards[1].name"),
        ((*CARD, "due"), 1, "reading.cards[1].due"),
        ((*CARD, "asks"), "why", "reading.cards[1].asks"),
        ((*CARD, "asks"), ["why", 5], "reading.cards[1].asks[1]"),
        ((*CARD, "issue"), "engine#7", "reading.cards[1].issue"),
        ((*CARD, "issue"), ["engine"], "reading.cards[1].issue"),
        ((*CARD, "issue"), ["engine", "7"], "reading.cards[1].issue"),
        ((*CARD, "issue"), ["engine", True], "reading.cards[1].issue"),
        ((*CARD, "issue"), ["engine", 0], "reading.cards[1].issue"),
        ((*CARD, "issue"), ["", 7], "reading.cards[1].issue"),
        (("reading", "cards", 2, "issue"), ["engine", 7], "reading.cards[2].issue"),
        (("reading", "held"), "engine#8", "reading.held"),
        (("reading", "held", 1), 8, "reading.held[1]"),
        (("reading", "endings"), {}, "reading.endings"),
        (("reading", "endings", 0, "item"), ..., "reading.endings[0].item"),
        (("reading", "endings", 0, "item"), 4, "reading.endings[0].item"),
        (("reading", "endings", 0, "ended"), "lost", "reading.endings[0].ended"),
        (("reading", "endings", 0, "ended"), [], "reading.endings[0].ended"),
    ],
)
def test_02_a_report_that_is_not_whole_is_refused_by_its_field(
    reports, path, value, named
):
    with pytest.raises(reports.ReportError) as refused:
        reports.parse(changed(path, value))
    assert str(refused.value) == named


@pytest.mark.parametrize("body", [b"", b"{", b"\xff", b"[]", b"5", b"[" * 200_000])
def test_02_something_else_than_a_report_is_refused(reports, body):
    with pytest.raises(reports.ReportError) as refused:
        reports.parse(body)
    assert str(refused.value) == "report"


@pytest.mark.parametrize("version", [2, 0, "1", None])
def test_03_another_version_is_told_apart_whatever_else_it_holds(reports, version):
    with pytest.raises(reports.OtherVersion):
        reports.parse(json.dumps({"version": version, "new": "field"}))


def test_02_an_issue_repository_with_nul_names_the_issue_field(reports):
    with pytest.raises(reports.ReportError) as refused:
        reports.parse(changed((*CARD, "issue"), ["eng\0ine", 7]))
    assert str(refused.value) == "reading.cards[1].issue"


def test_02_issue_number_one_is_accepted(reports):
    reading = reports.parse(changed((*CARD, "issue"), ["engine", 1])).reading
    assert reading.cards[1].issue == ("engine", 1)
