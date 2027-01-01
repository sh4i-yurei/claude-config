"""What the service does with a card somebody moved: when it is sure, what it says, and when it
puts the card back."""

import hashlib

import pytest
from fixtures.github_board.fake_github import BOT, FakeGitHub
from test_board_write import body
from test_boards_serve import APPLE, GITHUB, ZEBRA, card, statuses
from test_boards_serve import github as github  # noqa: PLC0414
from test_boards_serve import program as program  # noqa: PLC0414
from test_boards_serve import writer as writer  # noqa: PLC0414

ISSUE = "sh4i-yurei/engine#7"
OWNER = "sh4i-yurei"
WORKS = card(status="In progress")
ON_ISSUE = card(status="In progress", issue=["engine", 7], kind="engine#7")


def moves(writer):
    return writer.alive()[1]["moves"]


def names(writer):
    return [each["name"] for each in moves(writer)]


def again(writer):
    return writer.alive()[1]["read_again"]


def moved(writer, github, to="Done", cards=(WORKS,), **by):
    """Let the service write the cards, and then move the first one by hand."""
    writer.send(*cards)
    github.move(github.items[0], to, **by)


def sure(writer, *cards, **options):
    """Two runs a minute apart, the second with a reading made after the first."""
    writer.send(*cards or [WORKS], **options)
    writer.send(*cards or [WORKS], **options)


# When it is sure


def test_01_a_move_is_named_once_it_has_stayed_for_a_minute(writer, github):
    moved(writer, github)
    at = github.items[0]["status_at"]
    assert (moves(writer), again(writer)) == ([], False)
    writer.send(WORKS)
    assert (moves(writer), again(writer)) == ([], True)
    before = len(github.mutations)
    writer.send(WORKS)

    (move,) = moves(writer)
    assert len(move.pop("name")) == 16
    assert move == {
        "board": "Zebra",
        "card": "alpha / one (draft)",
        "from": "In progress",
        "to": "Done",
        "at": at,
    }
    assert again(writer) is False
    assert len(github.mutations) == before
    assert statuses(github) == [("alpha / one", "Done")]


def test_01_less_than_a_minute_is_too_short(writer, github):
    moved(writer, github)
    writer.send(WORKS)
    writer.after(seconds=59)
    writer.report(WORKS)
    writer.service.step()
    assert moves(writer) == []
    writer.after(seconds=60)
    writer.alive()
    writer.service.step()
    assert len(moves(writer)) == 1


@pytest.mark.parametrize(("seconds", "named"), [(None, 0), (9, 0), (10, 1)])
def test_02_the_reading_has_to_be_made_after_the_first_sighting(
    writer, github, seconds, named
):
    moved(writer, github)
    writer.send(WORKS)
    if seconds:
        writer.after(seconds=seconds)
        writer.report(WORKS)
        assert again(writer) is not bool(named)
    for _ in range(3):
        writer.after(minutes=1)
        writer.alive()
        writer.service.step()

    assert len(moves(writer)) == named
    assert again(writer) is not bool(named)


def test_03_a_card_that_went_back_in_time_was_never_moved(writer, github):
    moved(writer, github)
    writer.send(WORKS)
    github.move(github.items[0], "In progress")
    writer.send(WORKS)
    writer.send(WORKS)
    assert (moves(writer), again(writer)) == ([], False)


def test_03_a_second_move_starts_the_minute_again(writer, github):
    moved(writer, github)
    writer.send(WORKS)
    github.move(github.items[0], "Backlog")
    writer.send(WORKS)
    assert moves(writer) == []
    writer.send(WORKS)
    assert [each["to"] for each in moves(writer)] == ["Backlog"]


def test_04_a_move_the_queue_catches_up_with_is_no_move(writer, github):
    moved(writer, github, to="Blocked")
    writer.send(WORKS)
    writer.send(card(status="Blocked"))
    writer.send(card(status="Blocked"))

    assert (moves(writer), again(writer)) == ([], False)
    assert github.records() == [("Blocked", "Blocked")]


# Names


def test_05_the_same_move_has_the_same_name_after_a_restart(writer, github):
    moved(writer, github)
    sure(writer)
    before = names(writer)
    writer.start()
    writer.report(WORKS)
    assert moves(writer) == []
    sure(writer)
    assert names(writer) == before != []


def test_05_every_move_has_a_name_of_its_own(writer, github):
    two = card("two", status="In progress")
    moved(writer, github, cards=(WORKS, two))
    github.move(github.items[1], "Done")
    sure(writer, WORKS, two)
    first = names(writer)
    github.move(github.items[0], "Ready")
    github.move(github.items[0], "Done")
    sure(writer, WORKS, two)

    assert len(set(first)) == 2
    assert len(set(first + names(writer))) == 3


def test_05_two_cards_moved_in_the_same_second_have_two_names(writer, github):
    two = card("two", status="In progress")
    moved(writer, github, cards=(WORKS, two))
    github.move(github.items[1], "Done")
    github.items[1]["status_at"] = github.items[0]["status_at"]
    sure(writer, WORKS, two)
    assert len(set(names(writer))) == 2


def test_02_a_reading_that_arrives_during_the_run_does_not_count(
    writer, github, monkeypatch
):
    moved(writer, github)
    writer.send(WORKS)
    answer = FakeGitHub.run

    def reports(self, args, **options):
        writer.after(seconds=1)
        writer.report(WORKS)
        return answer(self, args, **options)

    writer.after(minutes=1)
    writer.alive()
    with monkeypatch.context() as patch:
        patch.setattr(FakeGitHub, "run", reports)
        writer.service.step()
    assert moves(writer) == []


def test_02_a_board_that_is_read_late_is_judged_from_then(writer, github, monkeypatch):
    """The first board takes 100 seconds, and a reading comes in before the second is read."""
    writer.start(boards=APPLE + ZEBRA)
    writer.send(WORKS)
    answer, calls = FakeGitHub.run, []

    def slow(self, args, **options):
        if not calls:
            writer.after(seconds=15)
            writer.report(WORKS)
            writer.after(seconds=85)
            github.move(github.items[0], "Blocked")
        calls.append(1)
        return answer(self, args, **options)

    writer.after(minutes=1)
    writer.report(WORKS)
    with monkeypatch.context() as patch:
        patch.setattr(FakeGitHub, "run", slow)
        writer.service.step()
    writer.after(seconds=10)
    writer.service.step()
    assert (moves(writer), again(writer)) == ([], True)


# Putting a card back


def test_06_a_card_goes_back_only_when_a_row_says_so(writer, github):
    moved(writer, github)
    for _ in range(5):
        writer.send(WORKS)
    assert statuses(github) == [("alpha / one", "Done")]
    before = len(github.mutations)
    writer.send(WORKS, filed=names(writer))

    assert github.records() == [("In progress", "In progress")]
    assert [set(each) & {"going", "option", "settled"} for each in github.mutations][
        before:
    ] == [{"going"}, {"option"}, {"settled"}]
    writer.send(WORKS)
    assert (moves(writer), again(writer)) == ([], False)


def test_06_a_row_for_an_earlier_move_does_not_count(writer, github):
    moved(writer, github)
    sure(writer)
    old = names(writer)
    github.move(github.items[0], "Ready")
    for _ in range(4):
        writer.send(WORKS, filed=old)
    assert statuses(github) == [("alpha / one", "Ready")]


def test_06_a_name_counts_at_once_after_a_restart(writer, github):
    moved(writer, github)
    sure(writer)
    name = names(writer)
    writer.start()
    writer.send(WORKS, filed=name)
    assert github.records() == [("In progress", "In progress")]


def test_06_only_the_last_report_says_which_rows_exist(writer, github):
    moved(writer, github)
    sure(writer)
    writer.after(seconds=5)
    writer.report(WORKS, filed=names(writer))
    writer.send(WORKS)
    assert statuses(github) == [("alpha / one", "Done")]


@pytest.mark.parametrize(
    ("part", "named"), [("Done > In progress", 1), ("option-In progress", 0)]
)
def test_07_a_card_that_cannot_be_put_back_is_tried_again_and_becomes_a_problem(
    writer, github, part, named
):
    """Once the record says that the card is on its way back, it is the program's own work."""
    moved(writer, github)
    sure(writer)
    github.refuse = {part: "No thanks"}
    for _ in range(17):
        writer.send(WORKS, filed=names(writer))
    assert len(names(writer)) == named
    assert writer.problems() == [
        ("Zebra", "", "the title is late"),
        ("Zebra", "alpha / one (draft)", "No thanks"),
    ]
    github.refuse = {}
    writer.send(WORKS, filed=names(writer))

    assert github.records() == [("In progress", "In progress")]


def test_07_a_card_moved_again_while_it_is_put_back_stays(writer, github):
    moved(writer, github)
    sure(writer)
    github.before_read = {github.items[0]["id"]: "Backlog"}
    writer.send(WORKS, filed=names(writer))
    assert statuses(github) == [("alpha / one", "Backlog")]


def test_08_finished_work_that_was_moved_goes_back_to_done(writer, github):
    writer.send(WORKS)
    writer.send(endings=[("one", "finished")])
    github.move(github.items[0], "Ready")
    writer.send()
    writer.send()
    assert [(each["from"], each["to"]) for each in moves(writer)] == [("Done", "Ready")]
    writer.send(filed=names(writer))

    assert github.records() == [("Done", "Done")]


def test_08_an_issue_without_rows_may_stand_in_ready_but_not_in_done(writer, github):
    github.issue_card(ISSUE, "Backlog")
    github.move(github.items[0], "Ready")
    writer.send()
    writer.send()
    assert (moves(writer), again(writer)) == ([], False)
    github.move(github.items[0], "Done")
    writer.send()
    writer.send()
    writer.send(filed=names(writer))

    assert github.records() == [("Backlog", "Backlog")]


# Who moved it


def test_09_an_issue_moved_by_the_owner_is_named(writer, github):
    github.issue(ISSUE)
    moved(writer, github, cards=(ON_ISSUE,), by="Sh4i-Yurei")
    sure(writer, ON_ISSUE)
    assert [each["card"] for each in moves(writer)] == ["alpha / one (engine#7)"]
    assert statuses(github) == [(ISSUE, "Done")]


@pytest.mark.parametrize("by", [BOT, "github-project-automation"])
def test_09_an_issue_moved_by_anybody_else_is_put_back_and_not_named(
    writer, github, by
):
    github.issue(ISSUE)
    moved(writer, github, cards=(ON_ISSUE,), by=by)
    sure(writer, ON_ISSUE)
    assert moves(writer) == []
    writer.send(ON_ISSUE)

    assert github.records() == [("In progress", "In progress")]


@pytest.mark.parametrize(
    "unclear",
    ["no history", "older", "newer", "late", "other board", "no board", "no actor"],
)
def test_10_a_move_nobody_can_be_named_for_is_a_request(writer, github, unclear):
    github.issue(ISSUE)
    moved(writer, github, cards=(ON_ISSUE,), by=None if unclear == "no actor" else BOT)
    history = github.issues[ISSUE]["history"]
    if unclear == "no history":
        history.clear()
    elif unclear == "older":
        history.pop()
    elif unclear == "newer":
        github.history(github.items[0], "Done", "Ready", BOT)
    elif unclear == "late":
        history[-1]["createdAt"] = "2026-12-30T12:00:00Z"
    elif unclear == "no board":
        history[-1]["project"] = None
    elif unclear == "other board":
        history[-1]["project"] = {"id": "another"}
    sure(writer, ON_ISSUE)

    assert len(moves(writer)) == 1
    assert statuses(github) == [(ISSUE, "Done")]


def test_10_only_the_last_move_on_this_board_counts(writer, github):
    github.issue(ISSUE)
    moved(writer, github, cards=(ON_ISSUE,), by=BOT)
    github.move(github.items[0], "Blocked", by=BOT)
    github.move(github.items[0], "Done", by=OWNER)
    github.history(github.items[0], "Ready", "Done", BOT, board="another")
    sure(writer, ON_ISSUE)
    assert len(moves(writer)) == 1


def test_10_a_later_change_on_another_board_does_not_hide_the_move(writer, github):
    github.issue(ISSUE)
    moved(writer, github, cards=(ON_ISSUE,), by=BOT)
    github.history(github.items[0], "Ready", "Done", OWNER, board="another")
    sure(writer, ON_ISSUE)
    writer.send(ON_ISSUE)
    assert github.records() == [("In progress", "In progress")]


def test_10_a_history_is_read_once_for_a_move(writer, github):
    github.issue(ISSUE)
    moved(writer, github, cards=(ON_ISSUE,))
    sure(writer, ON_ISSUE)
    asked = sum("url" in each for each in github.requests)
    sure(writer, ON_ISSUE)
    assert sum("url" in each for each in github.requests) == asked


def test_11_a_history_that_can_never_be_read_makes_a_request_in_the_end(writer, github):
    github.issue(ISSUE)
    moved(writer, github, cards=(ON_ISSUE,), by=BOT)
    github.refuse = {"resource": "Bad gateway"}
    # The second run is the first to ask.
    for _ in range(16):
        writer.send(ON_ISSUE)
    assert moves(writer) == []
    writer.send(ON_ISSUE)
    assert len(moves(writer)) == 1


@pytest.mark.parametrize(
    "refused",
    [
        {"resource": "Bad gateway"},
        {'"title": "alpha / two"': "API rate limit exceeded"},
    ],
)
def test_11_the_time_counts_from_the_first_failure_and_not_from_the_move(
    writer, github, refused
):
    """After a quiet half hour, one failure or one run that doesn't ask names nothing."""
    github.issue(ISSUE)
    moved(writer, github, cards=(ON_ISSUE,), by=BOT)
    writer.send(ON_ISSUE)
    writer.after(minutes=30)
    github.refuse = refused
    writer.send(ON_ISSUE, card("two"))
    assert moves(writer) == []
    github.refuse = {}
    writer.send(ON_ISSUE, card("two"))
    writer.send(ON_ISSUE, card("two"))
    assert moves(writer) == []
    assert statuses(github)[0] == (ISSUE, "In progress")


def test_11_a_fault_in_asking_does_not_stop_the_other_boards(
    writer, github, capsys, monkeypatch
):
    writer.start(boards=ZEBRA + APPLE)
    github.issue(ISSUE)
    moved(writer, github, cards=(ON_ISSUE,))
    writer.send(ON_ISSUE)
    capsys.readouterr()
    answer = FakeGitHub.run

    def odd(self, args, **options):
        done = answer(self, args, **options)
        if "url" in self.requests[-1]:
            done.stdout = "HTTP/2.0 200 OK\n\n[]"
        return done

    monkeypatch.setattr(FakeGitHub, "run", odd)
    writer.send(ON_ISSUE)
    said = capsys.readouterr().out
    assert said.startswith(
        "Zebra: alpha / one (engine#7): its history can't be read: TypeError\nApple: "
    )
    assert again(writer) is False
    writer.send(ON_ISSUE)
    assert "the run failed" not in capsys.readouterr().out


def test_11_no_history_is_asked_for_after_a_stop(writer, github, monkeypatch):
    github.issue(ISSUE)
    moved(writer, github, cards=(ON_ISSUE,))
    writer.send(ON_ISSUE)
    before = len(github.requests)
    answer = FakeGitHub.run

    def stops(self, args, **options):
        writer.service.stop.set()
        return answer(self, args, **options)

    monkeypatch.setattr(FakeGitHub, "run", stops)
    writer.send(ON_ISSUE)
    assert len(github.requests) == before + 1


def test_11_a_history_that_cannot_be_read_is_asked_for_again(writer, github, capsys):
    github.issue(ISSUE)
    moved(writer, github, cards=(ON_ISSUE,))
    github.issues[ISSUE]["url"] = "https://example.com/gone"
    capsys.readouterr()
    github.refuse = {"resource": "Bad gateway"}
    sure(writer, ON_ISSUE)
    assert moves(writer) == []
    assert capsys.readouterr().out == (
        "Zebra: alpha / one (engine#7): its history can't be read: Bad gateway\n"
    )
    github.refuse = {}
    writer.send(ON_ISSUE)
    assert len(moves(writer)) == 1


def test_11_a_rate_limit_on_the_history_stops_everything_for_a_minute(writer, github):
    github.issue(ISSUE)
    two = card("two", status="In progress", issue=["engine", 8], kind="engine#8")
    github.issue("sh4i-yurei/engine#8")
    moved(writer, github, cards=(ON_ISSUE, two))
    github.move(github.items[1], "Done")
    writer.send(ON_ISSUE, two)
    github.refuse = {"resource": "API rate limit exceeded"}
    writer.after(minutes=1)
    writer.report(ON_ISSUE, two)
    before = len(github.requests)
    writer.service.step()
    assert len(github.requests) == before + 2
    writer.after(seconds=59)
    writer.report(ON_ISSUE, two)
    writer.service.step()
    assert len(github.requests) == before + 2


def test_11_no_history_is_asked_for_after_a_rate_limit(writer, github):
    github.issue(ISSUE)
    moved(writer, github, cards=(ON_ISSUE,))
    writer.send(ON_ISSUE)
    github.refuse = {'"title": "alpha / two"': "API rate limit exceeded"}
    writer.send(ON_ISSUE, card("two"))
    assert "url" not in github.requests[-1]
    assert moves(writer) == []


def test_11_a_draft_has_no_history_to_ask_for(writer, github):
    moved(writer, github)
    sure(writer)
    assert all("url" not in each for each in github.requests)


# Boards


def test_12_a_board_that_cannot_be_read_keeps_its_moves(writer, github):
    moved(writer, github)
    sure(writer)
    before = moves(writer)
    github.refuse = {"repositoryOwner": "Bad gateway"}
    writer.send(WORKS)
    assert moves(writer) == before != []


def test_12_each_board_has_its_own_moves(writer, github):
    writer.start(boards=ZEBRA + APPLE)
    moved(writer, github)
    sure(writer)
    assert [each["board"] for each in moves(writer)] == ["Zebra"]


def test_13_the_rest_of_a_moved_card_is_still_written(writer, github):
    moved(writer, github)
    changed = card(status="In progress", summary="Another text")
    writer.send(changed)
    assert github.items[0]["content"]["body"] == body(
        "alpha / one", "In progress", "Another text"
    )
    assert statuses(github) == [("alpha / one", "Done")]


# What an answer holds, and what a request to GitHub carries


def test_05_the_name_is_made_of_the_card_and_the_time_on_its_status(writer, github):
    moved(writer, github)
    sure(writer)
    made_of = f"{github.items[0]['id']} {github.items[0]['status_at']}"
    assert names(writer) == [hashlib.sha256(made_of.encode()).hexdigest()[:16]]


def test_03_from_is_where_the_program_meant_to_put_an_unfinished_card(writer, github):
    writer.send(card(status="Ready"))
    github.refuse = {"option-In progress": "No thanks"}
    writer.send(WORKS)
    github.refuse = {}
    github.move(github.items[0], "Backlog")
    sure(writer)

    assert github.records() == [("Backlog", "Ready > In progress")]
    assert [(each["from"], each["to"]) for each in moves(writer)] == [
        ("In progress", "Backlog")
    ]


def test_03_an_archived_card_drops_out_of_the_answer(writer, github):
    moved(writer, github)
    sure(writer)
    github.items[0]["isArchived"] = True
    writer.send(WORKS)
    assert (moves(writer), again(writer)) == ([], False)


def test_12_the_moves_of_a_board_are_listed_in_card_order(writer, github):
    writer.start(boards=ZEBRA + APPLE)
    second = card("two", status="In progress")
    other = card("three", status="In progress", board="Apple")
    cards = (second, WORKS, other)
    writer.send(*cards)
    for item in list(github.items):
        github.move(item, "Done")
    sure(writer, *cards)

    listed = [(each["board"], each["card"]) for each in moves(writer)]
    assert listed == sorted(listed)
    assert len(listed) == len(github.items)


def test_09_the_history_is_read_with_the_same_token_and_time_limit(
    writer, github, monkeypatch
):
    github.issue(ISSUE)
    moved(writer, github, cards=(ON_ISSUE,))
    answer, asked = FakeGitHub.run, []

    def watches(self, args, **options):
        done = answer(self, args, **options)
        if "url" in self.requests[-1]:
            asked.append((options["env"]["GH_TOKEN"], options["timeout"]))
        return done

    monkeypatch.setattr(FakeGitHub, "run", watches)
    sure(writer, ON_ISSUE)
    assert asked == [(GITHUB, 20)]


def test_10_a_change_as_old_as_the_status_is_the_move(writer, github):
    github.issue(ISSUE)
    moved(writer, github, cards=(ON_ISSUE,), by=BOT)
    github.issues[ISSUE]["history"][-1]["createdAt"] = github.items[0]["status_at"]
    sure(writer, ON_ISSUE)
    assert moves(writer) == []


def test_10_an_empty_place_in_the_history_is_passed_over(writer, github):
    github.issue(ISSUE)
    moved(writer, github, cards=(ON_ISSUE,), by=BOT)
    github.issues[ISSUE]["history"].append(None)
    sure(writer, ON_ISSUE)
    assert moves(writer) == []
    writer.send(ON_ISSUE)
    assert github.records() == [("In progress", "In progress")]


def test_03_a_moved_card_is_named_by_what_it_says_now(writer, github):
    github.issue(ISSUE)
    moved(writer, github, cards=(ON_ISSUE,))
    sure(writer, ON_ISSUE)
    renamed = card("two", status="In progress", issue=["engine", 7], kind="engine#7")
    sure(writer, renamed)
    assert [each["card"] for each in moves(writer)] == ["alpha / two (engine#7)"]


def test_01_a_work_name_with_a_colon_in_it_is_named_whole(writer, github):
    works = card("one: two", status="In progress")
    moved(writer, github, cards=(works,))
    sure(writer, works)
    assert [each["card"] for each in moves(writer)] == ["alpha / one: two (draft)"]
