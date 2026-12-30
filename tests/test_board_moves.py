"""How `boards.py write` tells a card somebody moved from one it was still changing itself."""

import pytest
from fixtures.github_board.fake_github import RECORD
from test_board_write import WAITS, body, done, one, total
from test_board_write import boards as boards  # noqa: PLC0414
from test_board_write import github as github  # noqa: PLC0414
from test_board_write import run as run  # noqa: PLC0414
from test_board_write import write as write  # noqa: PLC0414
from test_boards import alpha
from test_boards import queue as queue  # noqa: PLC0414

ISSUE = "sh4i-yurei/engine#7"
RUNS = {"state": "in-progress"}


class Killed(BaseException):
    """The program stops here, as if its process was killed."""


def sent(github):
    """Return what each write changed about the status or the record, in order."""
    said = []
    for values in github.mutations:
        for name in ("going", "settled"):
            said += [f"{name} {values[name]}"] if name in values else []
        said += [f"status {values['option']}"] if "option" in values else []
    return said


def test_1_a_status_is_written_between_two_records(queue, github, write):
    queue.add(*alpha(), **RUNS)
    github.draft(body("alpha / one", "Ready"), "Ready", title="alpha / one")

    assert write() == (
        "Changed\n  In progress: alpha / one (draft): was Ready, text\n" + total(1)
    )
    assert sent(github) == [
        "going Ready > In progress",
        "status option-In progress",
        "settled In progress",
    ]
    assert github.records() == [("In progress", "In progress")]
    before = len(github.mutations)
    assert write() == total(right=1)
    assert len(github.mutations) == before


def test_1_a_new_card_says_that_it_had_no_status_of_the_programs(queue, github, write):
    queue.add(*alpha())
    write()

    assert sent(github) == ["going ? > Ready", "status option-Ready", "settled Ready"]
    assert github.records() == [("Ready", "Ready")]


@pytest.mark.parametrize("rule", [None, "Backlog"])
@pytest.mark.parametrize("old", [True, False])
@pytest.mark.parametrize("issue", [True, False])
@pytest.mark.parametrize("stop", range(5))
def test_2_a_run_that_was_killed_is_finished_by_the_next(
    queue, github, run, write, monkeypatch, rule, old, issue, stop
):
    queue.add(*alpha(), *(["issue:engine-7"] if issue else []), **RUNS)
    github.built_in_status = rule
    if issue and old:
        github.issue_card(ISSUE, "Ready")
    elif issue:
        github.issue(ISSUE)
    elif old:
        github.draft(body("alpha / one", "Ready"), "Ready", title="alpha / one")
    answer = type(github).run

    def dies(self, args, **options):
        done = answer(self, args, **options)
        if len(github.mutations) > stop:
            raise Killed
        return done

    with monkeypatch.context() as patch:
        patch.setattr(type(github), "run", dies)
        try:
            run("write", "Zebra")
        except Killed:
            pass

    assert "moved" not in write()
    assert github.records() == [("In progress", "In progress")]


@pytest.mark.parametrize("part", [">", "option-", '"text": "In progress"'])
def test_2_a_request_that_failed_is_made_good_by_the_next_run(
    queue, github, run, write, part
):
    queue.add(*alpha(), **RUNS)
    github.draft(body("alpha / one", "Ready"), "Ready", title="alpha / one")
    github.refuse = {part: "No thanks"}
    assert run("write", "Zebra")[0] == 1
    github.refuse = {}

    assert "moved" not in write()
    assert github.records() == [("In progress", "In progress")]


@pytest.mark.parametrize("to", ["Ready", "Done", "Backlog"])
def test_3_a_card_that_was_moved_keeps_its_status(queue, github, write, to):
    queue.add(*alpha(), **RUNS)
    text = body("alpha / one", "In progress", "Summary 1")
    github.draft(text, to, title="alpha / one", record="In progress")

    left = f"  In progress: alpha / one (draft): moved by hand to {to}\n"
    assert write() == "Left alone\n" + left + total(left=1)
    assert github.mutations == []


def test_3_an_issue_card_that_was_moved_keeps_its_status(queue, github, write):
    queue.add(*alpha(), "issue:engine-7", **RUNS)
    github.issue_card(ISSUE, "Done", record="In progress")

    assert "moved by hand to Done" in write()
    assert github.records() == [("Done", "In progress")]


def test_4_the_rest_of_a_moved_card_is_kept_up_to_date(queue, github, write):
    queue.add(*alpha(), body="Ask: merge it", **WAITS)
    github.draft(body("alpha / one", "Ready"), "Done", title="old", record="Ready")

    assert write() == (
        "Changed\n  Waiting on me: alpha / one (draft): text, asks\n"
        "Left alone\n  Waiting on me: alpha / one (draft): moved by hand to Done\n"
        + total(1, left=1)
    )
    card = one(github)
    assert card["content"]["title"] == "alpha / one"
    assert card["values"]["Asks"] == "merge it"
    assert github.records() == [("Done", "Ready")]


def test_5_a_move_to_the_right_status_is_taken_over(queue, github, write):
    queue.add(*alpha(), **RUNS)
    text = body("alpha / one", "In progress", "Summary 1")
    github.draft(text, "In progress", title="alpha / one", record="Ready")

    assert write() == (
        "Changed\n  In progress: alpha / one (draft): set by program\n" + total(1)
    )
    assert github.records() == [("In progress", "In progress")]
    queue.rows[0]["state"] = "blocked"
    queue.answer(rows=queue.rows)
    assert "Blocked: alpha / one (draft): was In progress" in write()


@pytest.mark.parametrize(
    "column, record, moved",
    [
        ("Ready", "Ready > Blocked", False),
        ("Blocked", "Ready > Blocked", False),
        ("Done", "Ready > Blocked", True),
        ("Done", "? > Blocked", False),
        ("Done", None, False),
        ("Done", "something else", False),
        ("Done", "Ready > something else", False),
        (None, "Ready", False),
        (None, "Ready > Blocked", False),
    ],
)
def test_6_what_the_record_says_decides_who_moved_it(
    queue, github, write, column, record, moved
):
    queue.add(*alpha(), **RUNS)
    github.draft(body("alpha / one", "Ready"), column, record=record)

    assert ("moved by hand" in write()) is moved
    assert github.records() == [
        (column, record) if moved else ("In progress", "In progress")
    ]


def test_6_a_record_with_two_arrows_is_judged_by_its_last_status(queue, github, write):
    queue.add(*alpha(), **RUNS)
    github.draft(
        body("alpha / one", "Ready"), "Backlog", record="Ready > Blocked > Done"
    )

    assert "moved by hand to Backlog" in write()
    assert github.records() == [("Backlog", "Ready > Blocked > Done")]


@pytest.mark.parametrize("to", ["Backlog", "Ready"])
def test_7_an_issue_without_open_rows_may_be_moved_to_backlog_or_ready(
    github, write, to
):
    before = {"Backlog": "Ready", "Ready": "Backlog"}[to]
    github.issue_card(ISSUE, to, record=before)

    assert write() == f"Changed\n  {to}: engine#7: set by program\n" + total(1)
    assert github.records() == [(to, to)]


@pytest.mark.parametrize("to", ["In progress", "Done"])
def test_7_moving_it_anywhere_else_is_a_move_by_hand(github, write, to):
    github.issue_card(ISSUE, to, record="Backlog")

    left = f"  Backlog: engine#7: moved by hand to {to}\n"
    assert write() == "Left alone\n" + left + total(left=1)


def test_8_a_card_moved_while_it_was_being_written_is_not_overwritten(
    queue, github, write
):
    queue.add(*alpha(), **RUNS)
    queue.add(*alpha("two"), **RUNS)
    card = github.draft(body("alpha / one", "Ready"), "Ready", title="alpha / one")
    github.before_read = {card["id"]: "Done"}

    assert write() == (
        "Changed\n  In progress: alpha / two (draft): new card\n"
        "Left alone\n"
        "  In progress: alpha / one (draft): moved while it was being written\n"
        + total(1, left=1)
    )
    assert github.records()[0] == ("Done", "Ready > In progress")
    assert "moved by hand to Done" in write()
    assert github.records()[0] == ("Done", "Ready > In progress")


def test_9_a_finished_card_that_was_moved_is_not_looked_up_again(queue, github, write):
    github.draft(done(), "Ready", title="alpha / one", record="Done", Outcome="Dropped")

    assert "  Done: alpha / one (draft): moved by hand to Ready\n" in write()
    assert one(github)["values"]["Outcome"] == "Dropped"
    assert github.mutations == []


def test_9_a_moved_card_whose_work_is_held_is_left_alone(queue, github, write):
    queue.add(*alpha(), "slice:s1", state="done")
    queue.add("project:alpha", "slice:s1", "issue:gone-4")
    text = body("alpha / one", "In progress", "Summary 1")
    github.draft(
        text, "Blocked", title="alpha / one", record="In progress", Asks="merge it?"
    )

    assert "Left alone\n  alpha / one: it has a row that isn't placed\n" in write()
    assert one(github)["content"]["body"] == text
    assert one(github)["values"]["Asks"] == "merge it?"
    assert github.mutations == []


def test_9_a_card_moved_before_its_work_was_dropped_is_marked(queue, github, write):
    queue.add(*alpha(), state="canceled")
    text = body("alpha / one", "In progress", "Summary 1")
    github.draft(text, "Blocked", title="alpha / one", record="In progress")

    assert "  Done: alpha / one (draft): moved by hand to Blocked\n" in write()
    assert one(github)["content"]["body"] == done()
    assert one(github)["values"].get("Outcome") == "Dropped"
    assert github.records() == [("Blocked", "In progress")]

    one(github)["values"]["Status"] = "Done"
    write()

    assert one(github)["values"].get("Outcome") == "Dropped"
    assert github.records() == [("Done", "Done")]


def test_9_a_failed_dropped_request_is_retried_on_a_moved_card(
    queue, github, run, write
):
    queue.add(*alpha(), state="canceled")
    text = body("alpha / one", "In progress", "Summary 1")
    github.draft(
        text,
        "Blocked",
        title="alpha / one",
        record="In progress",
    )
    github.refuse = {"Dropped": "No thanks"}

    assert run("write", "Zebra")[0] == 1
    assert one(github)["content"]["body"] == text
    assert one(github)["values"].get("Outcome") != "Dropped"
    github.refuse = {}

    assert "moved by hand to Blocked" in write()
    assert one(github)["values"].get("Outcome") == "Dropped"
    assert github.records() == [("Blocked", "In progress")]


def test_9_unfinished_record_and_finished_text_rechecks_canceled_work(
    queue, github, write
):
    queue.add(*alpha(), state="canceled")
    github.draft(done(), "Ready", title="alpha / one", record="Ready > Done")

    assert "moved by hand" not in write()
    assert one(github)["values"].get("Outcome") == "Dropped"


def test_10_a_card_from_before_the_record_gets_one(queue, github, write):
    queue.add(*alpha())
    text = body("alpha / one", "Ready", "Summary 1")
    github.draft(text, "Ready", title="alpha / one", record=None)

    assert write() == (
        "Changed\n  Ready: alpha / one (draft): set by program\n" + total(1)
    )
    assert len(github.mutations) == 1
    assert one(github)["values"][RECORD] == "Ready"


def test_11_a_dry_run_names_a_moved_card(queue, github, run):
    queue.add(*alpha(), **RUNS)
    text = body("alpha / one", "In progress", "Summary 1")
    github.draft(text, "Done", title="alpha / one", record="In progress")

    code, out, _ = run("write", "Zebra", "--dry-run")
    assert code == 0
    assert (
        "Left alone\n  In progress: alpha / one (draft): moved by hand to Done" in out
    )
    assert github.mutations == []
