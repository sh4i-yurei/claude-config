"""What `boards.py write` does to a board, checked with a stand-in `rig` and GitHub."""

import importlib
import json
import subprocess
import sys

import pytest
import test_boards as cards
from fixtures.github_board.fake_github import BOT, FakeGitHub
from test_boards import alpha, config
from test_boards import queue as queue  # noqa: PLC0414

SETTINGS = f'[bot]\nlogin = "{BOT}"\n[writing]\nboards = ["Zebra"]\n' + cards.SETTINGS
WAITS = {"state": "blocked", "blockedOn": "mark"}
NO_ROWS = "No open row names this work any more."
SECOND = "An older card stands for this work."


@pytest.fixture
def github(monkeypatch):
    fake = FakeGitHub()
    real = subprocess.run

    def run(args, **options):
        return fake.run(args, **options) if args[0] == "gh" else real(args, **options)

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr("time.sleep", lambda seconds: fake.events.append(seconds))
    return fake


@pytest.fixture
def boards(queue, github, monkeypatch):
    # The programs import each other by their bare names. Giving them the package's modules
    # lets a mutation run credit these tests with the code they exercise.
    settings(SETTINGS)
    monkeypatch.setitem(sys.modules, "config", config)
    for name in ("issue", "board_write", "boards"):
        if not (cards.WORKFLOW / f"{name}.py").exists():
            continue
        monkeypatch.delitem(sys.modules, f"tools.workflow.{name}", raising=False)
        module = importlib.import_module(f"tools.workflow.{name}")
        monkeypatch.setitem(sys.modules, name, module)
    return module


@pytest.fixture
def run(boards, capsys):
    def run(*arguments):
        try:
            code = boards.main([*arguments])
        except SystemExit as stopped:
            code = stopped.code
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    return run


@pytest.fixture
def write(run, github):
    def write(*options):
        code, out, err = run("write", "Zebra", *options)
        assert (code, err) == (0, "")
        return out

    return write


def settings(text):
    (config.DIRECTORY / "workflow.toml").write_text(text)


def body(name, status, *lines, kind="Work"):
    return "\n".join([f"{kind}: {name}", f"Status: {status}", "", *lines])


def done(name="alpha / one", text=NO_ROWS, **options):
    return body(name, "Done", text, **options)


def total(changed=0, failed=0, right=0, left=0, unplaced="0 rows"):
    return (
        f"{changed} changed, {failed} failed, {right} already right, "
        f"{left} left alone, {unplaced} not placed\n"
    )


def one(github):
    (item,) = github.items
    return item


# New cards


def test_01_every_status_gets_its_card_and_a_second_run_writes_nothing(
    queue, github, write
):
    queue.add(*alpha("ready"))
    queue.add(*alpha("held"), state="blocked", blockedOn="q9")
    queue.add(*alpha("runs"), state="in-progress")
    queue.add(*alpha("asks"), body="Ask: merge it", **WAITS)
    queue.add("project:beta", "item:other-board", minutes=300, **WAITS)

    assert write() == (
        "Changed\n"
        "  Waiting on me: alpha / asks (draft): new card\n"
        "  In progress: alpha / runs (draft): new card\n"
        "  Blocked: alpha / held (draft): new card\n"
        "  Ready: alpha / ready (draft): new card\n" + total(4)
    )
    assert github.cards() == [
        ("Waiting on me", "alpha / asks", "merge it", None),
        ("In progress", "alpha / runs", None, None),
        ("Blocked", "alpha / held", None, None),
        ("Ready", "alpha / ready", None, None),
    ]
    assert [item["content"]["body"] for item in github.items] == [
        body("alpha / asks", "Waiting on me", "Summary 4", "Asks: merge it"),
        body("alpha / runs", "In progress", "Summary 3"),
        body("alpha / held", "Blocked", "Summary 2", "Note: on q9"),
        body("alpha / ready", "Ready", "Summary 1"),
    ]
    sent = len(github.mutations)

    assert write() == total(right=4)
    assert len(github.mutations) == sent


def test_02_an_issue_card_is_added_with_its_status_and_asks(queue, github, write):
    github.issue("sh4i-yurei/engine#7")
    queue.add(*alpha(), "issue:engine-7", **WAITS)

    assert "  Waiting on me: alpha / one (engine#7): new card\n" in write()
    assert github.cards() == [("Waiting on me", "sh4i-yurei/engine#7", "Body 1", None)]


def test_03_a_status_set_by_a_built_in_rule_is_overwritten(queue, github, write):
    github.built_in_status = "Backlog"
    queue.add(*alpha(), state="in-progress")
    write()

    assert github.cards() == [("In progress", "alpha / one", None, None)]


@pytest.mark.parametrize("kind", [None, "PullRequest"])
def test_04_work_whose_issue_is_not_there_gets_a_draft_at_once(
    queue, github, write, kind
):
    if kind:
        github.issue("sh4i-yurei/engine#7", kind=kind)
    queue.add(*alpha(), "issue:engine-7", minutes=1)

    assert "  Ready: alpha / one (draft): new card\n" in write()
    assert one(github)["content"]["body"] == body(
        "alpha / one", "Ready", "Summary 1", "Note: issue engine#7 wasn't found"
    )


def test_05_an_issue_that_moved_to_another_repository_is_not_taken(
    queue, github, write
):
    moved = github.issue("sh4i-yurei/engine#7")
    moved["repository"] = {"nameWithOwner": "sh4i-yurei/engine-backend"}
    queue.add(*alpha(), "issue:engine-7")
    write()

    assert github.cards() == [("Ready", "alpha / one", None, None)]


def test_05_an_issue_is_taken_when_github_spells_its_repository_in_other_letters(
    queue, github, write
):
    issue = github.issue("sh4i-yurei/engine#7")
    issue["repository"] = {"nameWithOwner": "SH4I-Yurei/Engine"}
    queue.add(*alpha(), "issue:engine-7")

    assert "  Ready: alpha / one (engine#7): new card\n" in write()
    assert one(github)["content"] is issue


def test_06_too_new_work_gets_no_new_card_but_its_old_card_moves(queue, github, write):
    github.draft(done(), "Done", title="alpha / one")
    queue.add(*alpha(), minutes=5, state="in-progress")
    queue.add(*alpha("two"), minutes=5)

    assert write() == (
        "Changed\n  In progress: alpha / one (draft): was Done, text\n" + total(1)
    )
    assert github.cards() == [("In progress", "alpha / one", None, None)]


def test_07_a_waiting_row_that_cannot_be_placed_gets_a_card_named_by_its_row(
    queue, github, write
):
    settings(SETTINGS.replace('board = "Apple"', 'board = "Zebra"'))
    queue.add(**WAITS)
    queue.add()

    assert write() == (
        "Changed\n  Waiting on me: q1 (draft): new card\n"
        "Not placed\n  q2: no project tag: Summary 2\n" + total(1, unplaced="1 row")
    )
    assert one(github)["content"]["title"] == "Summary 1"
    assert one(github)["content"]["body"] == body(
        "q1",
        "Waiting on me",
        "Summary 1",
        "Note: no project tag",
        "Asks: Body 1",
        kind="Row",
    )
    queue.answer(rows=[])
    write()

    assert one(github)["values"]["Status"] == "Done"
    assert one(github)["content"]["title"] == "Summary 1"
    assert one(github)["content"]["body"] == done(
        "q1", "This row no longer needs a card here.", kind="Row"
    )


# Text


def test_08_every_ask_is_on_the_card_oldest_first_and_each_once(queue, github, run):
    queue.add(*alpha(), body="second", minutes=200, **WAITS)
    queue.add(*alpha(), body="first", minutes=300, **WAITS)
    queue.add(*alpha(), body="second", minutes=100, **WAITS)
    queue.add(*alpha(), body="not asked", minutes=400)

    assert "    Asks: first\n    Asks: second\n" in run("show")[1]
    run("write", "Zebra")
    assert one(github)["values"]["Asks"] == "2 asks: first | second"
    assert one(github)["content"]["body"].endswith(
        "\nSummary 2\nAsks: first\nAsks: second"
    )


def test_08_long_asks_that_start_the_same_are_all_there(queue, github, write):
    for end in ("one", "two", "two"):
        queue.add(*alpha(), body="a" * 200 + end, **WAITS)
    queue.add(*alpha(), body="b" * 200, **WAITS)
    write()

    long = "a" * 197 + "..."
    text = f"3 asks: {long} | {long} | {'b' * 200}"
    assert one(github)["values"]["Asks"] == text


def test_09_a_waiting_row_without_a_body_asks_with_its_summary(queue, github, write):
    queue.add(*alpha(), body="", **WAITS)
    write()

    assert one(github)["values"]["Asks"] == "Summary 1"


@pytest.mark.parametrize("shift", ["", "x"])
@pytest.mark.parametrize("letter", ["a", "é", "€", "😀"])
def test_10_long_asks_are_cut_to_what_the_field_takes(
    queue, github, write, letter, shift
):
    asks = [f"{number}{letter * 198}" for number in range(8)]
    asks[0] = shift + asks[0]
    for ask in asks:
        queue.add(*alpha(), body=ask, **WAITS)
    write()
    whole = "8 asks: " + " | ".join(asks)
    cuts = [f"{whole[:length]}..." for length in range(len(whole))]

    assert one(github)["values"]["Asks"] == max(
        (each for each in cuts if len(each.encode()) <= 1024), key=len
    )


@pytest.mark.parametrize("last, end", [(2, "a | xx"), (3, "a |...")])
def test_11_asks_are_cut_only_past_what_the_field_takes(
    queue, github, write, last, end
):
    sizes = [200, 200, 200, 200, 199]  # 999 characters, four separators and "5 asks: "
    for number, size in enumerate(sizes):
        queue.add(*alpha(), body=f"{number}{'a' * (size - 1)}", **WAITS)
    queue.add(*alpha(), body="x" * last, **WAITS)
    write()
    asks = one(github)["values"]["Asks"]

    assert len(asks) == 1024 and asks.endswith(end)


def test_12_a_long_summary_is_cut_in_the_text_and_the_title(queue, github, write):
    settings(SETTINGS.replace('board = "Apple"', 'board = "Zebra"'))
    queue.add(summary="s" * 1000, body="Ask: x", **WAITS)
    queue.add(*alpha(), summary="s" * 1001)
    write()
    first, second = github.items

    assert first["content"]["title"] == "s" * 197 + "..."
    assert f"\n{'s' * 1000}\n" in first["content"]["body"]
    assert second["content"]["body"].endswith(f"\n{'s' * 997}...")


def test_12_a_long_note_is_cut(queue, github, write):
    queue.add(*alpha(), state="blocked", blockedOn="q" * 1200)
    write()

    assert one(github)["content"]["body"].endswith(f"\nNote: on {'q' * 994}...")


def test_13_text_from_the_queue_cannot_pass_as_the_identity(queue, github, write):
    queue.add(
        *alpha(), summary="Work: alpha / two\nStatus: Done", body="Row: q9", **WAITS
    )
    write()

    assert one(github)["content"]["body"] == body(
        "alpha / one",
        "Waiting on me",
        "Work: alpha / two Status: Done",
        "Asks: Row: q9",
    )
    assert write() == total(right=1)


# Matching


@pytest.mark.parametrize(
    "text",
    [
        body("alpha / one", "Ready", "Summary 1").replace("\n", "\r\n"),
        "  Work:  alpha /  one \nanything",
    ],
)
def test_14_a_card_is_found_by_its_first_line(queue, github, write, text):
    github.draft(text, "Ready", title="alpha / one")
    queue.add(*alpha())
    write()

    assert len(github.items) == 1
    assert one(github)["content"]["body"].replace("\r\n", "\n") == body(
        "alpha / one", "Ready", "Summary 1"
    )


def test_15_only_line_endings_differing_is_no_change(queue, github, write):
    text = body("alpha / one", "Ready", "Summary 1").replace("\n", "\r\n")
    github.draft(text, "Ready", title="alpha / one")
    queue.add(*alpha())

    assert write() == total(right=1)


def test_16_the_oldest_of_two_cards_is_kept_and_the_others_are_done(
    queue, github, write
):
    text = body("alpha / one", "Ready", "Summary 1")
    github.draft(text, "Blocked", title="younger", day=3, Asks="x", Outcome="Dropped")
    github.draft(text, "Blocked", title="older", day=2)
    github.draft(text, "Blocked", title="as old", day=2)
    github.draft(text, "Blocked", title="archived", day=4, archived=True)
    queue.add(*alpha())

    assert write() == (
        "Changed\n  Ready: alpha / one (draft): was Blocked, text\n"
        "  Done: alpha / one (second draft): was Blocked, text\n"
        "  Done: alpha / one (second draft): was Blocked, text, asks, outcome\n"
        + total(3)
    )
    assert github.cards() == [
        ("Done", "younger", None, None),
        ("Ready", "alpha / one", None, None),
        ("Done", "as old", None, None),
        ("Blocked", "archived", None, None),
    ]
    assert github.items[0]["content"]["body"] == done(text=SECOND)
    assert write() == total(right=3)


def test_16_the_card_that_is_done_is_named_in_full(queue, github, write):
    for day in (1, 2):
        text = body("alpha / a: b", "Ready", "Summary 1")
        github.draft(text, "Ready", title="alpha / a: b", day=day)
    queue.add(*alpha("a: b"))

    assert write() == (
        "Changed\n  Done: alpha / a: b (second draft): was Ready, text\n"
        + total(1, right=1)
    )


def test_17_cards_that_are_not_this_commands_are_left_alone(queue, github, write):
    github.draft(body("alpha / one", "Ready"), "Ready", creator="sh4i-yurei")
    github.draft(body("alpha / one", "Ready"), "Ready", creator=None)
    github.draft("Buy milk", "Ready", title="Bot\nnote")
    github.draft("", "Ready", title="Empty")
    github.issue_card("sh4i-yurei/unknown#1", "Ready", state="CLOSED")
    github.issue_card("sh4i-yurei/engine-backend#1", "Ready", state="CLOSED")
    pull = github.issue_card("sh4i-yurei/engine#2", "Ready", state="CLOSED")
    pull["content"]["__typename"] = "PullRequest"
    github.issue_card("sh4i-yurei/engine#3", "Ready")["content"] = None
    before = github.cards()

    assert write() == (
        "Left alone\n"
        "  Bot note: its first line doesn't say which work it is\n"
        "  Empty: its first line doesn't say which work it is\n" + total(left=2)
    )
    assert github.cards() == before


def test_18_cards_past_the_first_page_are_found(queue, github, write):
    for number in range(205):
        github.issue_card(f"sh4i-yurei/engine#{number + 1}", "Ready")
    queue.add(*alpha(), "issue:engine-205", state="in-progress")

    assert write() == (
        "Changed\n  In progress: alpha / one (engine#205): was Ready\n"
        + total(1, right=204)
    )
    # Only a cursor that GitHub handed out is sent back to it.
    pages = [asked.get("after") for asked in github.requests if "owner" in asked]
    assert pages == [None, "100", "200"]


@pytest.mark.parametrize("on_issue", [True, False])
def test_19_an_archived_card_comes_back_when_its_work_does(
    queue, github, write, on_issue
):
    if on_issue:
        github.issue_card("sh4i-yurei/engine#7", "Done", archived=True)
        queue.add(*alpha(), "issue:engine-7")
        text = "  Ready: alpha / one (engine#7): was archived, was Done\n"
    else:
        github.draft(done(), "Done", title="alpha / one", archived=True)
        queue.add(*alpha())
        text = "  Ready: alpha / one (draft): was archived, was Done, text\n"

    assert text in write()
    assert not one(github)["isArchived"]
    assert one(github)["values"]["Status"] == "Ready"


def test_20_an_archived_card_with_no_work_stays_archived(github, write):
    github.issue_card("sh4i-yurei/engine#7", "Ready", archived=True, state="CLOSED")
    github.draft(body("alpha / one", "Ready"), "Ready", archived=True)

    assert write() == total()
    assert github.mutations == []


# Finished work


def test_21_finished_work_moves_to_done_and_stays_there(github, write):
    github.draft(
        body("alpha / one", "Waiting on me", "x"),
        "Waiting on me",
        title="Mine",
        Asks="x",
    )

    assert write() == (
        "Changed\n  Done: alpha / one (draft): was Waiting on me, text, asks\n"
        + total(1)
    )
    assert github.cards() == [("Done", "Mine", None, None)]
    assert one(github)["content"]["body"] == done()
    assert write() == total(right=1)


@pytest.mark.parametrize(
    "state, reason, before, after, outcome",
    [
        ("CLOSED", "COMPLETED", "Ready", "Done", None),
        ("CLOSED", "DUPLICATE", "Ready", "Done", None),
        ("CLOSED", None, "Ready", "Done", None),
        ("CLOSED", "NOT_PLANNED", "Ready", "Done", "Dropped"),
        ("OPEN", None, "Ready", "Ready", None),
        ("OPEN", None, "Backlog", "Backlog", None),
        ("OPEN", "REOPENED", "Done", "Backlog", None),
        ("OPEN", None, "In progress", "Backlog", None),
        ("OPEN", None, "Waiting on me", "Backlog", None),
        ("OPEN", None, None, "Backlog", None),
    ],
)
def test_22_an_issue_without_open_rows_goes_where_its_state_says(
    github, write, state, reason, before, after, outcome
):
    name = "sh4i-yurei/engine#7"
    github.issue_card(name, before, state=state, reason=reason, Asks="old")
    out = write()

    assert github.cards() == [(after, name, None, outcome)]
    was = [] if before == after else [f"was {before}" if before else "had no status"]
    said = ", ".join([*was, "asks", *(["outcome"] if outcome else [])])
    assert out == f"Changed\n  {after}: engine#7: {said}\n" + total(1)
    # An issue says by its own state that it was dropped, so that needs no request of its own.
    assert len(github.mutations) == (1 if before == after else 3)


def test_23_a_closed_issue_with_open_rows_keeps_the_status_of_the_rows(
    queue, github, write
):
    github.issue_card(
        "sh4i-yurei/engine#7",
        "Done",
        state="CLOSED",
        reason="NOT_PLANNED",
        Outcome="Dropped",
    )
    github.issue_card("sh4i-yurei/engine#9", "In progress")
    queue.add(*alpha(), "issue:engine-7", **WAITS)
    write()

    assert github.cards() == [
        ("Waiting on me", "sh4i-yurei/engine#7", "Body 1", None),
        ("Backlog", "sh4i-yurei/engine#9", None, None),
    ]


def test_24_a_draft_whose_work_got_an_issue_says_where_it_went(queue, github, write):
    github.draft(body("alpha / one", "Ready", "Summary 1"), "Ready")
    github.issue("sh4i-yurei/engine#7")
    queue.add(*alpha(), "issue:engine-7")
    queue.add(*alpha(), state="canceled")
    write()

    assert github.items[0]["content"]["body"] == done(
        text="Its card is now issue engine#7."
    )
    assert [card[0] for card in github.cards()] == ["Done", "Ready"]
    assert github.cards()[0][3] is None


def test_25_a_draft_whose_work_moved_to_another_board_says_so(queue, github, write):
    github.draft(body("alpha / one", "Ready", "Summary 1"), "Ready")
    queue.add(*alpha(), "issue:engine-backend-7")
    write()

    assert one(github)["content"]["body"] == done(
        text="Its card is now on the Apple board."
    )


@pytest.mark.parametrize(
    "tags",
    [
        ("project:alpha", "project:beta", "item:one"),
        ("project:alpha", "item:two", "item:one"),
        ("project:alpha", "item:one", "issue:gone-4"),
        ("project:alpha", "slice:one", "issue:gone-4"),
        ("item:one",),
        ("slice:one",),
        ("project:alhpa", "item:one"),
        ("project:beta", "project:alhpa", "item:one"),
    ],
)
def test_26_work_with_a_row_that_cannot_be_placed_is_not_called_done(
    queue, github, write, tags
):
    github.draft(body("alpha / one", "Ready"), "Ready")
    github.draft(body("alpha / gone", "Ready"), "Ready")
    github.draft(body("alpha / a: b", "Ready"), "Ready")
    queue.add(*tags)
    queue.add(*alpha("a: b"), "issue:gone-4")
    out = write()

    assert [card[0] for card in github.cards()] == ["Ready", "Done", "Ready"]
    assert (
        "Left alone\n  alpha / one: it has a row that isn't placed\n"
        "  alpha / a: b: it has a row that isn't placed\n"
    ) in out


@pytest.mark.parametrize(
    "tags, held",
    [
        (("project:alpha", "slice:s1", "issue:gone-4"), True),
        (("slice:s1",), True),
        (("project:alhpa", "slice:s1"), True),
        (("project:beta", "slice:s1", "issue:gone-4"), False),
        (("project:alpha", "slice:s2", "issue:gone-4"), False),
        # This one says which item it is about, and it is another one.
        (("project:alpha", "item:two", "slice:s1", "issue:gone-4"), False),
    ],
)
def test_44_a_row_that_names_only_the_slice_of_the_work_holds_its_card(
    queue, github, write, tags, held
):
    queue.add(*alpha(), "slice:s1", state="done")
    queue.add(*alpha(), "slice:s0", state="done")
    queue.add(*tags)
    github.draft(body("alpha / one", "In progress"), "In progress")
    left = "Left alone\n  alpha / one: it has a row that isn't placed\n"
    out = write()

    assert (left in out) is held
    assert one(github)["values"]["Status"] == ("In progress" if held else "Done")


def test_44_an_open_row_holds_a_card_whose_project_left_the_settings(
    queue, github, write
):
    queue.add("project:gone", "item:one")
    github.draft(body("gone / one", "Ready"), "Ready")

    assert "Left alone\n  gone / one: it has a row that isn't placed\n" in write()
    assert github.mutations == []


def test_45_a_row_that_names_another_project_holds_nothing_here(queue, github, write):
    queue.add("project:beta", "item:one", "issue:gone-4")
    github.draft(body("alpha / one", "Ready"), "Ready")
    write()

    assert github.cards() == [("Done", "Title", None, None)]


def test_46_work_that_goes_on_under_its_slice_is_not_called_dropped(
    queue, github, write
):
    queue.add(*alpha(), "slice:s1", state="canceled", minutes=100)
    queue.add("project:alpha", "slice:s1", minutes=200)
    github.draft(body("alpha / one", "Ready"), "Ready")
    write()

    assert github.cards() == [
        ("Done", "Title", None, None),
        ("Ready", "alpha / s1", None, None),
    ]
    assert github.items[0]["content"]["body"] == done()


def test_27_an_issue_named_by_a_row_that_cannot_be_placed_is_left_alone(
    queue, github, write
):
    github.issue_card("sh4i-yurei/engine#7", "In progress", state="CLOSED")
    queue.add("project:gone", "item:one", "issue:engine-7")

    assert "Left alone\n  engine#7: it has a row that isn't placed\n" in write()
    assert github.mutations == []


# Dropped work

S1 = (*alpha(), "slice:s1")
SLICE = ("project:alpha", "slice:s1")
CANCELED = {"state": "canceled"}
DONE = {"state": "done"}


@pytest.mark.parametrize(
    "rows, outcome",
    [
        ([{"state": "canceled"}], "Dropped"),
        ([{"state": "done", "closureReason": "canceled"}], "Dropped"),
        ([{"state": "done", "closureReason": "no-follow-on"}], None),
        ([{"state": "done", "closureReason": "superseded"}], None),
        ([{"state": "canceled", "at": 1}, {"state": "done", "at": 2}], None),
        ([{"state": "done", "at": 1}, {"state": "canceled", "at": 2}], "Dropped"),
        ([{"state": "canceled", "at": 2}, {"state": "done", "at": 1}], "Dropped"),
        ([{"state": "canceled", "tsUpdated": None}, {"state": "done"}], None),
        (
            [
                {"state": "canceled", "at": 1},
                {"state": "done", "at": 2, "sourceSession": "daemon@kernel"},
            ],
            "Dropped",
        ),
        ([], None),
        # An old canceled row that got a note after the work was completed.
        (
            [{"state": "canceled", "at": 1, "noted": 3}, {"state": "done", "at": 2}],
            None,
        ),
        (
            [{"state": "done", "at": 1, "noted": 3}, {"state": "canceled", "at": 2}],
            None,
        ),
        # Of two canceled rows, one is the newest and the other changed last.
        (
            [
                {"state": "canceled", "at": 1, "noted": 3},
                {"state": "canceled", "at": 2},
            ],
            None,
        ),
        # Rows that name only the slice count when the slice belongs to this item alone.
        ([{**CANCELED, "tags": S1}, {"state": "done", "at": 2, "tags": SLICE}], None),
        (
            [{**DONE, "tags": S1}, {"state": "canceled", "at": 2, "tags": SLICE}],
            "Dropped",
        ),
        (
            [
                {**DONE, "tags": (*alpha("two"), "slice:s1")},
                {**CANCELED, "tags": S1},
                {"state": "done", "at": 2, "tags": SLICE},
            ],
            "Dropped",
        ),
        # Another item's row in the same slice says nothing about this one.
        (
            [
                {**CANCELED, "tags": S1},
                {"state": "done", "at": 2, "tags": (*alpha("two"), "slice:s1")},
            ],
            "Dropped",
        ),
    ],
)
def test_28_only_work_whose_last_row_was_canceled_is_dropped(
    queue, github, write, rows, outcome
):
    github.draft(body("alpha / one", "Ready"), "Ready")
    queue.add("project:beta", "item:one", state="canceled", tsUpdated="2026-12-09")
    queue.add(*alpha("two"), state="canceled", tsUpdated="2026-12-09")
    for row in rows:
        row = {"at": 1, "tags": alpha(), **row}
        made, tags = row.pop("at"), row.pop("tags")
        days = {"tsCreated": made, "tsUpdated": row.pop("noted", made)}
        when = {name: f"2026-12-0{day}T00:00:00.000Z" for name, day in days.items()}
        queue.add(*tags, **{**when, **row})
    write()

    assert github.cards() == [("Done", "Title", None, outcome)]
    calls = len(queue.calls())

    assert write() == total(right=1)
    assert len(queue.calls()) == calls + 1


def test_29_dropped_lands_before_done_and_a_failure_is_tried_again(
    queue, github, run, write
):
    github.draft(body("alpha / one", "Ready"), "Ready")
    queue.add(*alpha(), state="canceled", tsUpdated="2026-12-09")
    github.refuse = {"Dropped": "Something\nwent wrong"}

    assert run("write", "Zebra") == (
        1,
        "Failed\n  Done: alpha / one (draft): Something went wrong\n" + total(failed=1),
        "",
    )
    assert github.cards() == [("Ready", "Title", None, None)]
    github.refuse = {}
    write()

    assert github.cards() == [("Done", "Title", None, "Dropped")]


@pytest.mark.parametrize(
    "card, rows, outcome",
    [
        # Moved to Done by hand, and never yet marked by this command.
        ({"body": body("alpha / one", "Ready"), "status": "Done"}, 1, "Dropped"),
        # Already marked, and its closed rows are no longer in the queue.
        ({"body": done().replace("\n", "\r\n"), "Outcome": "Dropped"}, 0, "Dropped"),
        ({"body": done(), "Outcome": "Dropped", "Asks": "x"}, 0, "Dropped"),
        # Dropped once, then started again and finished.
        ({"body": body("alpha / one", "Ready"), "Outcome": "Dropped"}, 0, None),
    ],
)
def test_43_dropped_follows_the_work_and_not_the_card(
    queue, github, write, card, rows, outcome
):
    github.draft(**{"status": "Done", **card})
    for _ in range(rows):
        queue.add(*alpha(), state="canceled", tsUpdated="2026-12-09")
    write()

    assert github.cards() == [("Done", "Title", None, outcome)]


def test_30_dropped_work_that_starts_again_is_no_longer_dropped(queue, github, write):
    github.draft(done(), "Done", title="alpha / one", Outcome="Dropped")
    queue.add(*alpha())

    assert "  Ready: alpha / one (draft): was Done, text, outcome\n" in write()
    assert github.cards() == [("Ready", "alpha / one", None, None)]
    assert len(github.mutations) == 3


# Refusals: nothing is written


@pytest.mark.parametrize(
    "change, message",
    [
        ({"login": "sh4i-yurei"}, f"the GitHub account is sh4i-yurei, not {BOT}"),
        ({"can_update": False}, f"Zebra can't be written: {BOT} can't change it"),
        ({"public": True}, "Zebra can't be written: it is public"),
        (
            {"statuses": ["Todo", "Ready", "Done", "Blocked", "In progress"]},
            "Zebra can't be written: no Backlog column, no Waiting on me column",
        ),
        (
            {"statuses": None},
            (
                "Zebra can't be written: no Backlog column, no Ready column, "
                "no In progress column, no Blocked column, no Waiting on me column, "
                "no Done column"
            ),
        ),
        (
            {"text_fields": {"Asks": "TITLE"}},
            "Zebra can't be written: no text field Asks, no text field Outcome, no text field Set by program",
        ),
        ({"number": 9}, "Could not resolve to a ProjectV2 with the number 1."),
        ({"owner": "other"}, "no board 1 of sh4i-yurei can be read"),
        ({"refuse": {"resource": "Bad\ngateway"}}, "Bad gateway"),
    ],
)
def test_31_a_board_that_cannot_be_written_is_not_touched(
    queue, github, run, change, message
):
    queue.add(*alpha(), "issue:engine-7")
    github.draft(body("alpha / two", "Ready"), "Ready")
    for name, value in change.items():
        setattr(github, name, value)

    assert run("write", "Zebra") == (1, "", f"boards: {message}\n")
    assert github.mutations == []


def test_32_a_queue_that_cannot_be_read_stops_before_github(queue, github, run):
    queue.answer(code=3, err="daemon down")

    assert run("write", "Zebra") == (1, "", "boards: daemon down\n")
    assert github.requests == []


def test_33_a_failure_reading_closed_rows_writes_nothing(queue, github, run):
    queue.add(*alpha())
    github.draft(body("alpha / two", "Ready"), "Ready")
    queue.answer(rows=queue.rows, tagged_error="daemon down")

    assert run("write", "Zebra") == (1, "", "boards: daemon down\n")
    assert github.mutations == []


@pytest.mark.parametrize(
    "old, new, board, message",
    [
        ("", "", "Apple", "writing is not switched on for Apple"),
        ("", "", "Nope", "no board is named Nope"),
        ('["Zebra"]', "[]", "Zebra", "writing is not switched on for Zebra"),
        (
            '["Zebra"]',
            '["Zebra", "Nope"]',
            "Zebra",
            "workflow.toml: writing names unknown product Nope",
        ),
        *(
            (old, new, "Zebra", "workflow.toml: missing or invalid writing boards")
            for old, new in (
                ('["Zebra"]', '"Zebra"'),
                ('["Zebra"]', '["Zebra", 1]'),
                ("boards = [", "names = ["),
                ("[writing]", "[other]"),
                ('[writing]\nboards = ["Zebra"]\n', ""),
                ("[bot]", "writing = 1\n[bot]"),
            )
        ),
    ],
)
def test_34_only_a_board_that_is_switched_on_is_written(
    queue, github, run, old, new, board, message
):
    text = SETTINGS.replace(old, new, 1)
    if new.startswith("writing"):
        text = text.replace('[writing]\nboards = ["Zebra"]\n', "")
    settings(text)

    assert run("write", board) == (2, "", f"boards: {message}\n")
    assert github.requests == []


# Dry run


def test_35_a_dry_run_says_what_would_change_and_writes_nothing(queue, github, run):
    settings(SETTINGS.replace('["Zebra"]', "[]"))
    github.login = "sh4i-yurei"
    github.can_update = False
    github.text_fields = {"Asks": "TEXT"}
    github.draft(body("alpha / two", "Ready"), "Ready")
    queue.add(*alpha())

    assert run("write", "Zebra", "--dry-run") == (
        0,
        (
            "Can't be written yet\n  no text field Outcome\n"
            "  no text field Set by program\n"
            "Would change\n"
            "  Ready: alpha / one (draft): new card\n"
            "  Done: alpha / two (draft): was Ready, text\n"
            "2 to change, 0 failed, 0 already right, 0 left alone, 0 rows not placed\n"
        ),
        "",
    )
    assert github.mutations == []


# Failures while writing


def test_36_one_failed_card_does_not_stop_the_others(queue, github, run, write):
    for name in ("a", "b", "c"):
        queue.add(*alpha(name))
    github.refuse = {"alpha / b": "No thanks"}

    assert run("write", "Zebra") == (
        1,
        "Changed\n  Ready: alpha / a (draft): new card\n"
        "  Ready: alpha / c (draft): new card\n"
        "Failed\n  Ready: alpha / b (draft): No thanks\n" + total(2, failed=1),
        "",
    )
    github.refuse = {}

    assert write() == (
        "Changed\n  Ready: alpha / b (draft): new card\n" + total(1, right=2)
    )


def test_37_a_rate_limit_stops_the_run(queue, github, run):
    for name in ("a", "b", "c", "d"):
        queue.add(*alpha(name))
    github.refuse = {"alpha / b": "You have exceeded a secondary Rate Limit."}

    assert run("write", "Zebra")[:2] == (
        1,
        "Changed\n  Ready: alpha / a (draft): new card\n"
        "Failed\n"
        "  Ready: alpha / b (draft): You have exceeded a secondary Rate Limit.\n"
        "  Ready: alpha / c (draft): not tried\n"
        "  Ready: alpha / d (draft): not tried\n" + total(1, failed=3),
    )
    assert len(github.mutations) == 5


def test_38_a_card_added_without_its_status_is_put_right_next_time(
    queue, github, run, write
):
    queue.add(*alpha())
    github.refuse = {"option-Ready": "No thanks"}

    assert run("write", "Zebra")[0] == 1
    assert github.cards() == [(None, "alpha / one", None, None)]
    github.refuse = {}

    assert "  Ready: alpha / one (draft): had no status\n" in write()
    assert github.cards() == [("Ready", "alpha / one", None, None)]


def test_39_writes_are_a_second_apart_and_a_status_takes_three_requests(
    queue, github, write
):
    queue.add(*alpha("a"))
    queue.add(*alpha("b"), **WAITS)
    github.draft(body("alpha / b", "Ready"), "Ready")
    write()

    # A new card is added first, and each status has a record before and after it.
    assert github.events == ["write", *[1, "write"] * 6]


# The command line


@pytest.mark.parametrize(
    "arguments, line",
    [
        (["--help"], "write make one board match the cards"),
        (["write", "--help"], "board the board's name in workflow.toml"),
        (["write", "--help"], "--dry-run print the changes without making them"),
    ],
)
def test_40_the_help_says_what_write_does(boards, capsys, monkeypatch, arguments, line):
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.setenv("NO_COLOR", "1")

    with pytest.raises(SystemExit) as stopped:
        boards.main(arguments)

    assert stopped.value.code == 0
    out = capsys.readouterr().out
    assert line in [" ".join(text.split()) for text in out.splitlines()]


def test_41_no_live_board_is_switched_on(monkeypatch):
    import tomllib

    live = cards.WORKFLOW / "workflow.toml"
    assert tomllib.loads(live.read_text()).get("writing") == {"boards": []}


def test_42_closed_rows_are_asked_for_by_both_tags(queue, github, write):
    github.draft(body("alpha / one: a / more", "Ready"), "Ready")

    assert "  Done: alpha / one: a / more (draft): was Ready, text\n" in write()
    _, closed = queue.calls()
    assert json.dumps(closed).count("--tag") == 2
    assert {"project:alpha", "item:one: a / more"} <= set(closed)
