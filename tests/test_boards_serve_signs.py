"""What the board's title and header say: when it was last right, and that it has stopped."""

import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone

import pytest
from fixtures.github_board.fake_github import BOT, FakeGitHub
from test_board_write import boards as boards  # noqa: PLC0414
from test_board_write import body
from test_board_write import queue as queue  # noqa: PLC0414
from test_board_write import run as run  # noqa: PLC0414
from test_boards import alpha
from test_boards_serve import APPLE, GITHUB, TOKEN, ZEBRA, card, slowly, statuses
from test_boards_serve import github as github  # noqa: PLC0414
from test_boards_serve import program as program  # noqa: PLC0414
from test_boards_serve import writer as writer  # noqa: PLC0414
from test_boards_serve_guards import fill, health, limited, quiet, quiet_for, tick

LIMIT = "API rate limit exceeded"
NO_ROOM = "the title has no room for the time"
UNKNOWN = "how it ended isn't known yet"
MOVED = "moved while it was being written"
LATE = "the title is late"
TOO_MANY = "the reading would end too many cards"
ENDING = " (updated 30 Dec 12:01 UTC)"
ON_TRACK = ("ON_TRACK", "Up to date.", BOT)
# The parts of a request by which the stand-in can refuse it.
TITLE = '"title": "Zebra'
HEADER = '"status": "'


def code(name):
    """Return a card's name as the header's text shows it."""
    return f"`{name}`"


def at_risk(*named):
    return "AT_RISK", f"Not right for 15 minutes or more: {'; '.join(named)}", BOT


def stopped(since):
    said = f"Not updated since {since}. The cards show the work as it was then."
    return "INACTIVE", said, BOT


def minutes(writer, count, *cards, **options):
    """Report the same cards every minute, with a run after each report."""
    for _ in range(count):
        writer.send(*cards, **options)


def signs_of(github):
    return github.title, github.header()


def state(github):
    """Return the status in the header, or None without one."""
    newest = github.header()
    return newest and newest[0]


def two(writer, github, monkeypatch):
    """Give the service a second board, with a title and a header of its own."""
    other = FakeGitHub()
    other.number, other.board, other.title = 2, "board-2", "Apple"
    answer = FakeGitHub.run

    def run(self, args, **options):
        if self is github and any(
            each == "number=2" or "board-2" in each for each in args
        ):
            return answer(other, args, **options)
        return answer(self, args, **options)

    monkeypatch.setattr(FakeGitHub, "run", run)
    writer.start(boards=ZEBRA + APPLE)
    return other


# The title


def test_01_the_title_ends_in_the_time_of_the_reading(writer, github):
    writer.send(card())
    assert github.title == "Zebra (updated 30 Dec 12:01 UTC)"
    writer.send(card(status="Blocked"))
    assert github.title == "Zebra (updated 30 Dec 12:02 UTC)"


@pytest.mark.parametrize("wrong", [timedelta(0), timedelta(hours=1)])
def test_01_it_is_when_the_reading_was_made_by_the_clock_of_the_service(
    writer, github, wrong
):
    writer.after(minutes=10)
    says = writer.now + wrong
    writer.report(card(), read_at=says - timedelta(minutes=7), sent_at=says)
    writer.service.step()
    assert github.title == "Zebra (updated 30 Dec 12:03 UTC)"


def test_01_the_first_days_of_a_month_have_one_digit(writer, github):
    writer.now = datetime(2027, 1, 2, 3, 4, tzinfo=timezone.utc)
    writer.send(card())
    writer.send(card())
    assert github.title == "Zebra (updated 2 Jan 03:06 UTC)"


def test_01_the_title_uses_utc_when_the_service_runs_in_another_zone(
    writer, github, monkeypatch
):
    if not hasattr(time, "tzset"):
        pytest.skip("the platform cannot change its local time zone")
    try:
        with monkeypatch.context() as patch:
            patch.setenv("TZ", "UTC+5")
            time.tzset()
            writer.send(card())
            assert github.title == "Zebra" + ENDING
    finally:
        time.tzset()


def test_02_an_old_reading_is_not_made_newer_by_its_run(writer, github):
    writer.send(card())
    for _ in range(3):
        writer.after(minutes=1)
        writer.alive()
        writer.service.step()
    assert github.title == "Zebra (updated 30 Dec 12:01 UTC)"


def asked(github, doing):
    """Return how many requests this takes, and how many of them change a sign."""
    before = len(github.requests), len(github.signs)
    doing()
    return len(github.requests) - before[0], len(github.signs) - before[1]


def test_02_what_it_costs(writer, github):
    def same_reading():
        writer.after(minutes=1)
        writer.alive()
        writer.service.step()

    def same_minute():
        writer.after(seconds=15)
        writer.report(card())
        writer.service.step()

    # The board, a card in four, the title in two and the header.
    assert asked(github, lambda: writer.send(card())) == (8, 2)
    assert asked(github, same_reading) == (1, 0)
    # The board, and the title in two.
    assert asked(github, lambda: writer.send(card())) == (3, 1)
    assert asked(github, same_minute) == (1, 0)
    assert github.title == "Zebra (updated 30 Dec 12:03 UTC)"


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("My board", "My board" + ENDING),
        ("My board (updated 3 Mar 09:10 UTC)", "My board" + ENDING),
        ("My board (updated 30 Dec 11:10 UTC) ", "My board" + ENDING),
        ("My board (disposable)", "My board (disposable)" + ENDING),
        ("My board (updated today)", "My board (updated today)" + ENDING),
        ("(updated 3 Mar 09:10 UTC) Zoo", "(updated 3 Mar 09:10 UTC) Zoo" + ENDING),
        ("Two\nlines (updated 3 Mar 09:10 UTC)", "Two\nlines" + ENDING),
    ],
)
def test_03_only_the_ending_changes(writer, github, title, expected):
    github.title = title
    writer.send(card())
    assert github.title == expected


def test_03_a_title_edited_during_the_run_keeps_the_edit(writer, github):
    github.before_title = lambda: setattr(github, "title", "New name")
    writer.send(card())
    assert github.title == "New name" + ENDING


def test_03_an_exactly_full_title_edited_during_the_run_keeps_the_edit(writer, github):
    github.title = "x" * (1024 - len(ENDING))
    edited = "y" * (1024 - len(ENDING))
    github.before_title = lambda: setattr(github, "title", edited)
    writer.send(card())
    assert github.title == edited + ENDING


def test_03_a_title_that_says_it_by_now_is_not_written(writer, github):
    github.update("ON_TRACK", "Up to date.")
    github.before_title = lambda: setattr(github, "title", "New name" + ENDING)
    writer.send(card())
    assert github.signs == []


def test_03_a_title_of_nothing_but_the_time_is_written_once(writer, github):
    github.title = ENDING.strip()
    writer.send(card())
    assert github.title == ENDING.strip()


def test_05_the_title_comes_after_the_cards(writer, github, monkeypatch):
    seen = []
    github.before_title = lambda: seen.append(statuses(github))
    writer.send(card(), card("two"))
    assert seen == [[("alpha / one", "Ready"), ("alpha / two", "Ready")]]


def test_05_writes_stay_a_second_apart(writer, github, monkeypatch):
    monkeypatch.setattr("time.sleep", github.events.append)
    writer.send(card())
    assert github.events == ["write", 1] * 5 + ["write"]


def test_04_a_card_that_failed_keeps_the_time_back(writer, github):
    writer.send(card())
    github.refuse = {"alpha / two": "No thanks"}
    writer.send(card(), card("two"))
    assert github.title == "Zebra" + ENDING
    github.refuse = {}
    writer.send(card(), card("two"))
    assert github.title == "Zebra (updated 30 Dec 12:03 UTC)"


def test_04_a_card_moved_during_its_write_keeps_the_time_back(writer, github):
    writer.send(card())
    github.before_read = {github.items[0]["id"]: "Backlog"}
    writer.send(card(status="Blocked"))
    assert github.before_read == {}
    assert github.title == "Zebra" + ENDING


def test_04_a_card_that_waits_for_its_ending_keeps_the_time_back(writer, github):
    writer.send(card())
    writer.send()
    assert writer.wanted() == ["one"]
    assert github.title == "Zebra" + ENDING
    writer.send(endings=[("one", "finished")])
    assert statuses(github) == [("alpha / one", "Done")]
    assert github.title == "Zebra (updated 30 Dec 12:03 UTC)"


def test_04_a_card_left_for_a_later_run_keeps_the_time_back(
    writer, github, monkeypatch
):
    """The sender goes quiet during the first card and is back before the title's turn."""
    answer = FakeGitHub.run

    def slow(self, args, **options):
        if len(self.mutations) == 2:
            writer.after(minutes=10)
        return answer(self, args, **options)

    class Log:
        def write(self, text):
            if "1 changed" in text:
                writer.alive()

        def flush(self):
            pass

    with monkeypatch.context() as patch:
        patch.setattr(FakeGitHub, "run", slow)
        patch.setattr(sys, "stdout", Log())
        writer.send(card(), card("two"))
    assert statuses(github) == [("alpha / one", "Ready")]
    assert signs_of(github) == ("Zebra", None)
    writer.after(minutes=15)
    assert writer.problems() == []
    writer.send(card(), card("two"))
    assert signs_of(github) == ("Zebra (updated 30 Dec 12:27 UTC)", ON_TRACK)


def test_04_a_card_left_alone_on_purpose_does_not(writer, github):
    writer.send(card(), card("two"))
    github.move(github.items[0], "Done")
    writer.send(card(), card("two"), held=["Work: alpha / two"])
    assert github.title == "Zebra (updated 30 Dec 12:02 UTC)"


def test_04_work_whose_ending_is_held_does_not_either(writer, github):
    writer.send(card())
    writer.send(endings=[("one", "held")])
    assert writer.wanted() == ["one"]
    assert github.title == "Zebra (updated 30 Dec 12:02 UTC)"


@pytest.mark.parametrize("letter", ["x", "é", "木"])
def test_06_the_longest_title_that_has_room(writer, github, letter):
    name = letter * (1024 - len(ENDING))
    github.title = name
    writer.send(card())
    assert github.title == name + ENDING


def test_06_a_stop_while_the_title_is_read_again_leaves_it(writer, github):
    github.before_title = lambda: writer.service.stop.set()
    writer.send(card())
    assert signs_of(github) == ("Zebra", None)


def test_06_a_title_without_room_stays_and_is_a_problem(writer, github):
    github.title = name = "x" * (1025 - len(ENDING))
    assert asked(github, lambda: writer.send(card())) == (5, 0)
    assert signs_of(github) == (name, None)
    minutes(writer, 14, card())
    assert writer.problems() == []
    assert signs_of(github) == (name, None)
    minutes(writer, 1, card())
    assert writer.problems() == [("Zebra", "", NO_ROOM), ("Zebra", "", LATE)]
    assert signs_of(github) == (name, at_risk(NO_ROOM, LATE))

    github.title = "Short"
    writer.send(card())
    assert writer.problems() == []
    assert signs_of(github) == ("Short (updated 30 Dec 12:17 UTC)", ON_TRACK)


def test_06_a_title_that_lost_its_room_during_the_run_stays(writer, github):
    github.before_title = lambda: setattr(github, "title", "x" * 1020)
    writer.send(card())
    assert signs_of(github) == ("x" * 1020, None)


def test_14_a_newer_report_during_the_board_read_does_not_sign_the_old_run(
    writer, github, monkeypatch
):
    read = FakeGitHub._board
    once = False

    def newer(self, info, number):
        nonlocal once
        board = read(self, info, number)
        if not once:
            once = True
            writer.after(minutes=21)
            assert writer.report()[0] == 200
        return board

    monkeypatch.setattr(FakeGitHub, "_board", newer)
    writer.send()
    assert signs_of(github) == ("Zebra", None)
    assert writer.problems() == []


def test_14_a_newer_report_during_the_second_sign_read_does_not_sign_the_old_run(
    writer, github
):
    def newer():
        writer.after(minutes=21)
        assert writer.report()[0] == 200

    github.before_title = newer
    writer.send()
    assert signs_of(github) == ("Zebra", None)
    assert writer.problems() == []


def test_14_a_newer_report_during_the_title_write_cannot_break_the_header(
    writer, github, monkeypatch, capsys
):
    write = FakeGitHub.updateProjectV2

    def newer(self, info, input):
        answer = write(self, info, input)
        writer.after(minutes=21)
        assert writer.report()[0] == 200
        return answer

    monkeypatch.setattr(FakeGitHub, "updateProjectV2", newer)
    writer.send()
    assert github.title == "Zebra" + ENDING
    assert "the header can't be written" not in capsys.readouterr().out


def test_07_a_title_that_github_refuses_undoes_nothing(writer, github, capsys):
    github.refuse = {TITLE: "No thanks"}
    writer.send(card())
    assert statuses(github) == [("alpha / one", "Ready")]
    assert signs_of(github) == ("Zebra", None)
    said = "the title can't be written: No thanks"
    assert f"Zebra: {said}\n" in capsys.readouterr().out
    minutes(writer, 14, card())
    assert writer.problems() == []
    minutes(writer, 1, card())
    assert writer.problems() == [("Zebra", "", said), ("Zebra", "", LATE)]
    assert signs_of(github) == ("Zebra", at_risk("the title can't be written", LATE))
    assert health(writer)[0] == 200

    github.refuse = {}
    writer.send(card())
    assert writer.problems() == []
    assert signs_of(github) == ("Zebra (updated 30 Dec 12:17 UTC)", ON_TRACK)


def test_07_a_title_keeps_its_problem_while_it_is_not_tried(writer, github):
    github.refuse = {TITLE: "No thanks"}
    writer.send(card())
    github.refuse = {"alpha / two": "Not now"}
    minutes(writer, 14, card(), card("two"))
    assert writer.problems() == []
    minutes(writer, 1, card(), card("two"))
    assert writer.problems() == [
        ("Zebra", "", "the title can't be written: No thanks"),
        ("Zebra", "", LATE),
    ]


def test_07_a_title_that_failed_twice_far_apart_has_no_lasting_problem(writer, github):
    github.refuse = {TITLE: "No thanks"}
    writer.send(card())
    github.refuse = {}
    minutes(writer, 14, card())
    assert signs_of(github) == ("Zebra (updated 30 Dec 12:15 UTC)", ON_TRACK)
    github.refuse = {TITLE: "No thanks"}
    minutes(writer, 2, card())
    assert writer.problems() == []


# The header


def test_08_a_good_run_says_on_track_in_one_update(writer, github):
    minutes(writer, 3, card())
    assert github.header() == ON_TRACK
    assert len(github.updates) == 1


@pytest.mark.parametrize(
    "edit",
    [{"body": "Scribbled"}, {"body": None}, {"status": "OFF_TRACK"}, {"status": None}],
)
def test_08_an_edited_update_of_its_own_is_put_right(writer, github, edit):
    writer.send(card())
    assert github.header() == ON_TRACK
    github.updates[0].update(edit)
    writer.send(card())
    assert github.header() == ON_TRACK
    assert len(github.updates) == 1


def test_09_a_card_that_stays_wrong_puts_the_board_at_risk(writer, github):
    writer.send(card())
    github.refuse = {"Work: alpha / two": "No thanks"}
    minutes(writer, 15, card(), card("two"))
    assert writer.problems() == []
    assert github.header() == ON_TRACK
    minutes(writer, 1, card(), card("two"))
    assert github.header() == at_risk(LATE, code("alpha / two (draft)"))
    assert asked(github, lambda: writer.send(card(), card("two"))) == (2, 0)

    github.refuse = {}
    writer.send(card(), card("two"))
    assert github.header() == ON_TRACK
    assert len(github.updates) == 1


def test_09_it_names_every_card_that_lasted_and_no_other(writer, github):
    github.refuse = {"Work: alpha / one": "No", "Work: alpha / two": "No"}
    minutes(writer, 10, card(), card("two"))
    github.refuse["Work: alpha / three"] = "No"
    minutes(writer, 6, card(), card("two"), card("three"))
    assert github.header() == at_risk(
        LATE, code("alpha / one (draft)"), code("alpha / two (draft)")
    )


def test_09_held_work_and_a_wrong_repository_count(writer, github):
    fill(github, 1)
    cards = [card("five", issue=["other", 7], kind="other#7")]
    minutes(writer, 15, *cards, held=["Work: alpha / w0"])
    assert github.title == "Zebra (updated 30 Dec 12:15 UTC)"
    assert github.header() is None
    minutes(writer, 1, *cards, held=["Work: alpha / w0"])
    assert github.header() == at_risk(code("alpha / five"), code("alpha / w0"))


def test_09_a_long_list_ends_after_a_whole_name(writer, github):
    github.refuse = {"Work: alpha / n": "No thanks"}
    names = ["n" * 200 + str(number) for number in range(7)]
    minutes(writer, 16, *[card(name) for name in names[:6]])
    shown = [code(f"alpha / {name} (draft)") for name in names[:4]]
    assert github.header() == at_risk(LATE, *shown, "and more")
    assert len(github.header()[1]) <= 1000
    # One more card that lasts changes nothing in the text.
    before = len(github.signs)
    minutes(writer, 17, *[card(name) for name in names])
    assert len(writer.problems()) == 8
    assert len(github.signs) == before


def test_09_one_long_name_is_cut_by_itself(writer, github):
    github.refuse = {"Work: alpha / n": "No"}
    minutes(writer, 16, card("n" * 400))
    assert github.header() == at_risk(LATE, code("alpha / " + "n" * 289 + "..."))


@pytest.mark.parametrize(
    ("lengths", "shown"),
    [
        # The whole text is 1,000 characters, and then one more.
        ((217, 217, 217, 218), 4),
        ((217, 217, 217, 219), 3),
        # With `and more` it is 1,000 characters, and then one more.
        ((214, 215, 215, 215, 200), 4),
        ((215, 215, 215, 215, 200), 3),
    ],
)
def test_09_the_text_is_cut_at_1000_characters(writer, github, lengths, shown):
    github.refuse = {"Work: alpha / ": "No thanks"}
    names = [letter * length for letter, length in zip("abcde", lengths, strict=False)]
    minutes(writer, 16, *[card(name) for name in names])
    listed = [code(f"alpha / {name} (draft)") for name in names[:shown]]
    more = ["and more"] if shown < len(names) else []
    assert github.header() == at_risk(LATE, *listed, *more)
    assert len(github.header()[1]) <= 1000


def test_09_a_lasting_problem_counts_more_than_a_right_title(writer, github):
    fill(github, 1)
    minutes(writer, 16, card(), held=["Work: alpha / w0"])
    assert signs_of(github) == (
        "Zebra (updated 30 Dec 12:16 UTC)",
        at_risk(code("alpha / w0")),
    )


def test_10_it_is_not_on_track_with_a_problem_or_a_late_title(writer, github):
    github.update("INACTIVE", "Old")
    fill(github, 1)
    writer.send(held=["Work: alpha / w0"])
    assert signs_of(github) == ("Zebra" + ENDING, ("INACTIVE", "Old", BOT))
    writer.send()
    assert writer.wanted() == ["w0"]
    assert signs_of(github) == ("Zebra" + ENDING, ("INACTIVE", "Old", BOT))
    writer.send(endings=[("w0", "finished")])
    assert github.header() == ON_TRACK


def test_10_a_board_that_cannot_be_used_is_at_risk_too(writer, github):
    github.statuses.remove("Ready")
    minutes(writer, 15, card())
    assert github.header() is None
    minutes(writer, 1, card())
    said = "Zebra can't be written: no Ready column"
    assert writer.problems() == [("Zebra", "", said), ("Zebra", "", LATE)]
    assert signs_of(github) == ("Zebra", at_risk("the board can't be written", LATE))
    quiet(writer, 10)
    said = "Not updated, and the title doesn't say since when. "
    said += "The cards may show the work as it was before."
    assert github.header() == ("INACTIVE", said, BOT)


def test_10_a_board_that_cannot_be_planned_is_at_risk_too(writer, github, monkeypatch):
    github.refuse = {"resource": "Not now"}
    on_issue = card(issue=["engine", 7], kind="engine#7")
    minutes(writer, 16, on_issue)
    assert github.header() == at_risk("the board can't be planned", LATE)
    writer.start()
    github.refuse = {}
    monkeypatch.setattr(
        writer.program.board_write, "make_plan", lambda *args, **options: 1 / 0
    )
    minutes(writer, 16, on_issue)
    assert github.header() == at_risk("the run failed", LATE)


def test_11_ten_minutes_without_a_report_are_inactive(writer, github):
    writer.send(card())
    tick(writer, minutes=9, seconds=59)
    assert github.header() == ON_TRACK
    tick(writer, minutes=1)
    assert signs_of(github) == ("Zebra" + ENDING, stopped("30 Dec 12:01 UTC"))
    assert asked(github, lambda: tick(writer, minutes=1)) == (1, 0)

    writer.send(card())
    assert signs_of(github) == ("Zebra (updated 30 Dec 12:13 UTC)", ON_TRACK)
    assert len(github.updates) == 1


def test_11_a_reading_of_twenty_minutes_is_inactive(writer, github):
    writer.send(card())
    for _ in range(19):
        writer.after(minutes=1)
        writer.alive()
        writer.service.step()
    assert github.header() == ON_TRACK
    writer.after(minutes=1)
    writer.alive()
    writer.service.step()
    assert github.header() == stopped("30 Dec 12:01 UTC")


def test_11_a_problem_does_not_hide_that_it_has_stopped(writer, github):
    writer.send(card())
    github.refuse = {"Work: alpha / two": "No thanks"}
    minutes(writer, 16, card(), card("two"))
    assert state(github) == "AT_RISK"
    quiet(writer, 11)
    assert github.header() == stopped("30 Dec 12:01 UTC")
    assert statuses(github) == [("alpha / one", "Ready")]


def test_11_a_title_edited_while_it_has_stopped_gives_the_time(writer, github):
    writer.send(card())
    quiet(writer, 11)
    github.title = "New name (updated 29 Dec 08:00 UTC)"
    tick(writer, minutes=1)
    assert github.header() == stopped("29 Dec 08:00 UTC")


@pytest.mark.parametrize("reports", [False, True])
def test_12_ten_minutes_after_a_start_without_a_reading(writer, github, reports):
    github.title = "Zebra (updated 29 Dec 08:00 UTC)"
    github.update("ON_TRACK", "Up to date.")
    writer.service.step()
    writer.after(minutes=9, seconds=59)
    if reports:
        writer.alive()
    writer.service.step()
    assert github.header() == ON_TRACK
    tick(writer, minutes=1)
    assert github.header() == stopped("29 Dec 08:00 UTC")
    assert github.title == "Zebra (updated 29 Dec 08:00 UTC)"
    assert len(github.updates) == 1


def test_12_ten_minutes_exactly(writer, github):
    tick(writer, minutes=10)
    assert state(github) == "INACTIVE"


# Somebody else's update


@pytest.mark.parametrize("by", ["somebody", None])
def test_13_on_track_leaves_a_newer_one_in_the_header(writer, github, capsys, by):
    writer.send(card())
    github.update("COMPLETE", "We are done", by=by)
    assert asked(github, lambda: writer.send(card())) == (3, 1)
    assert github.header() == ("COMPLETE", "We are done", by)
    assert len(github.updates) == 2
    assert "can't be written" not in capsys.readouterr().out


def test_13_on_track_adds_none_beside_somebody_elses(writer, github):
    github.update("OFF_TRACK", "Help", by="somebody")
    minutes(writer, 2, card())
    assert github.header() == ("OFF_TRACK", "Help", "somebody")
    assert len(github.updates) == 1


def test_13_at_risk_and_inactive_come_before_somebody_elses(writer, github):
    writer.send(card())
    github.update("ON_TRACK", "All is well", by="somebody")
    github.refuse = {"Work: alpha / two": "No thanks"}
    minutes(writer, 17, card(), card("two"))
    assert github.header() == at_risk(LATE, code("alpha / two (draft)"))
    assert len(github.updates) == 3

    github.update("ON_TRACK", "I see nothing", by="somebody")
    quiet(writer, 12)
    assert github.header() == stopped("30 Dec 12:01 UTC")
    assert len(github.updates) == 5
    assert [
        (each["status"], each["body"])
        for each in github.updates
        if each["creator"]["login"] == "somebody"
    ] == [("ON_TRACK", "All is well"), ("ON_TRACK", "I see nothing")]

    github.refuse = {}
    writer.send(card(), card("two"))
    assert github.header() == ON_TRACK
    assert len(github.updates) == 5


def test_13_an_older_one_of_somebody_else_changes_nothing(writer, github):
    github.update("AT_RISK", "Help", by="somebody")
    github.update("INACTIVE", "Old")
    writer.send(card())
    assert github.header() == ON_TRACK
    assert [each["body"] for each in github.updates] == ["Help", "Up to date."]


def test_13_one_made_during_the_run_is_seen(writer, github):
    github.update("INACTIVE", "Old")
    github.before_title = lambda: github.update("COMPLETE", "Done", by="somebody")
    writer.send(card())
    assert github.header() == ("COMPLETE", "Done", "somebody")
    assert [each["body"] for each in github.updates] == ["Old", "Done"]


# When neither is written


@pytest.mark.parametrize(
    "fault", [{"public": True}, {"login": "somebody"}, {"can_update": False}]
)
@pytest.mark.parametrize("reports", [True, False])
def test_14_neither_is_written_where_it_may_not_be(writer, github, fault, reports):
    for name, value in fault.items():
        setattr(github, name, value)
    minutes(writer, 17, card()) if reports else quiet(writer, 17)
    assert github.signs == []
    for name, value in vars(FakeGitHub()).items():
        if name in fault:
            setattr(github, name, value)
    quiet(writer, 11)
    assert state(github) == "INACTIVE"


@pytest.mark.parametrize("part", [TITLE, "alpha / two", "resource"])
def test_14_neither_is_written_while_github_asks_to_wait(writer, github, part):
    """A problem has lasted long enough for At risk when the limit comes."""
    fill(github, 1)
    held = {"held": ["Work: alpha / w0"]}
    minutes(writer, 15, **held)
    github.refuse = {part: LIMIT}
    limited(github, Retry_After="500")
    on_issue = card("three", issue=["engine", 7], kind="engine#7")
    writer.send(*[] if part == TITLE else [card("two"), on_issue], **held)
    assert github.header() is None
    assert quiet_for(writer, github) == 500


def test_14_a_limit_on_a_history_keeps_both_back(writer, github):
    github.issue("sh4i-yurei/engine#7")
    works_on = card(status="In progress", issue=["engine", 7], kind="engine#7")
    writer.send(works_on)
    github.move(github.items[0], "Done")
    writer.send(works_on)
    github.refuse = {"resource": LIMIT}
    writer.send(works_on)
    assert github.title == "Zebra (updated 30 Dec 12:02 UTC)"


def test_14_a_limit_on_the_header_counts(writer, github):
    github.refuse = {HEADER: LIMIT}
    limited(github, Retry_After="500")
    writer.send(card())
    assert quiet_for(writer, github) == 500


def test_14_a_limit_on_the_header_in_a_look_counts(writer, github):
    github.refuse = {HEADER: LIMIT}
    limited(github, Retry_After="500")
    tick(writer, minutes=10)
    assert quiet_for(writer, github) == 500


@pytest.mark.parametrize("last", [True, False])
def test_14_a_stop_during_the_last_card_or_the_title_ends_it(
    writer, github, monkeypatch, last
):
    answer = FakeGitHub.run

    def stops(self, args, **options):
        done = answer(self, args, **options)
        if len(self.mutations) == 4 and (last or self.signs):
            writer.service.stop.set()
        return done

    monkeypatch.setattr(FakeGitHub, "run", stops)
    writer.send(card())
    assert github.records() == [("Ready", "Ready")]
    assert signs_of(github) == ("Zebra" if last else "Zebra" + ENDING, None)


def test_14_a_stop_during_a_look_ends_it(writer, github, monkeypatch):
    answer = FakeGitHub.run

    def stops(self, args, **options):
        writer.service.stop.set()
        return answer(self, args, **options)

    monkeypatch.setattr(FakeGitHub, "run", stops)
    tick(writer, minutes=10)
    assert len(github.requests) == 1


def test_14_a_reading_that_became_old_in_its_run_gives_no_title(
    writer, github, monkeypatch
):
    with monkeypatch.context() as patch:
        slowly(writer, patch, minutes=3)
        writer.send(card())
    assert github.records() == [("Ready", "Ready")]
    assert signs_of(github) == ("Zebra", None)


# A header that fails


def test_15_a_header_that_github_refuses_undoes_nothing(writer, github, capsys):
    github.refuse = {HEADER: "No thanks"}
    writer.send(card())
    assert statuses(github) == [("alpha / one", "Ready")]
    assert signs_of(github) == ("Zebra" + ENDING, None)
    said = "the header can't be written: No thanks"
    assert f"Zebra: {said}\n" in capsys.readouterr().out
    minutes(writer, 14, card())
    assert writer.problems() == []
    minutes(writer, 1, card())
    assert writer.problems() == [("Zebra", "", said)]
    assert health(writer)[0] == 200

    github.refuse = {}
    writer.send(card())
    assert writer.problems() == []
    assert signs_of(github) == ("Zebra (updated 30 Dec 12:17 UTC)", ON_TRACK)


def test_15_a_header_that_fails_while_the_laptop_is_quiet(writer, github):
    github.refuse = {HEADER: "No thanks"}
    # The boards are looked at every minute, 30 seconds after it.
    quiet(writer, 25)
    assert writer.problems() == []
    quiet(writer, 1)
    assert writer.problems() == [
        ("Zebra", "", "the header can't be written: No thanks")
    ]
    quiet(writer, 1)
    assert health(writer)[0] == 200
    github.refuse = {}
    tick(writer, minutes=1)
    assert writer.problems() == []


def test_15_a_header_that_fails_keeps_its_time_when_reports_come_back(writer, github):
    writer.send(card())
    github.refuse = {HEADER: "No thanks"}
    quiet(writer, 27)
    assert writer.problems() == [
        ("Zebra", "", "the header can't be written: No thanks")
    ]


def test_15_the_header_does_not_name_its_own_failure(writer, github):
    github.refuse = {HEADER: "No thanks", "Work: alpha / one": "No thanks"}
    # The header is first written at 16, so its failure has lasted at 31.
    minutes(writer, 31, card())
    assert ("Zebra", "", "the header can't be written: No thanks") in writer.problems()
    del github.refuse[HEADER]
    writer.send(card())
    assert github.header() == at_risk(LATE, code("alpha / one (draft)"))


def test_15_both_can_fail_beside_a_card(writer, github):
    github.refuse = {HEADER: "No", TITLE: "No", "Work: alpha / one": "No"}
    writer.send()
    minutes(writer, 32, card())
    assert writer.problems() == [
        ("Zebra", "", "the title can't be written: No"),
        ("Zebra", "", LATE),
        ("Zebra", "", "the header can't be written: No"),
        ("Zebra", "alpha / one (draft)", "No"),
    ]


def test_15_an_answer_that_makes_no_sense_ends_nothing(
    writer, github, monkeypatch, capsys
):
    other = two(writer, github, monkeypatch)
    answer, read = FakeGitHub.run, []
    github.before_title = lambda: read.append("title")

    def odd(self, args, **options):
        done = answer(self, args, **options)
        if read:
            read.clear()
            return subprocess.CompletedProcess(args, 0, "HTTP/2.0 200 OK\n\n[]", "")
        return done

    monkeypatch.setattr(FakeGitHub, "run", odd)
    writer.send(card())
    assert "Zebra: the title can't be written: TypeError\n" in capsys.readouterr().out
    assert signs_of(github) == ("Zebra", None)
    assert signs_of(other) == ("Apple" + ENDING, ON_TRACK)


def test_15_no_secret_is_shown(writer, github, capsys):
    github.refuse = {TITLE: "No thanks"}
    minutes(writer, 17, card())
    assert (len(writer.problems()), len(github.updates)) == (2, 1)
    said = str([github.updates, github.requests, writer.problems()])
    for secret in (GITHUB, TOKEN):
        assert secret not in said + capsys.readouterr().out


# Two boards, and the command


def test_16_each_board_has_its_own(writer, github, monkeypatch):
    other = two(writer, github, monkeypatch)
    github.refuse = {"Work: alpha / one": "No thanks"}
    minutes(writer, 16, card(), card("two", board="Apple"))
    assert signs_of(github) == ("Zebra", at_risk(LATE, code("alpha / one (draft)")))
    assert signs_of(other) == ("Apple (updated 30 Dec 12:16 UTC)", ON_TRACK)
    quiet(writer, 11)
    assert state(github) == "INACTIVE"
    assert other.header() == stopped("30 Dec 12:16 UTC")


def test_16_a_title_that_fails_is_a_problem_of_its_own_board_only(
    writer, github, monkeypatch
):
    """The first board's card waits for its ending, so its own title isn't tried."""
    other = two(writer, github, monkeypatch)
    fill(github, 1)
    other.refuse = {'"title": "Apple': "No thanks"}
    minutes(writer, 16)
    said = "the title can't be written: No thanks"
    assert writer.problems() == [
        ("Apple", "", said),
        ("Apple", "", LATE),
        ("Zebra", "", LATE),
        ("Zebra", "alpha / w0 (draft)", UNKNOWN),
    ]
    assert signs_of(github) == ("Zebra", at_risk(LATE, code("alpha / w0 (draft)")))
    assert signs_of(other) == ("Apple", at_risk("the title can't be written", LATE))


def test_16_a_limit_at_one_board_keeps_the_next_back(writer, github, monkeypatch):
    other = two(writer, github, monkeypatch)
    github.refuse = {TITLE: LIMIT}
    writer.send(card())
    assert other.requests == []


def test_16_a_board_that_cannot_be_read_says_nothing(writer, github, capsys):
    github.refuse = {"repositoryOwner": "Bad gateway"}
    minutes(writer, 17, card())
    quiet(writer, 11)
    assert github.signs == []
    assert "title" not in capsys.readouterr().out


def test_17_the_command_leaves_both_alone(queue, github, run):
    github.draft(body("alpha / two", "Ready"), "Ready", title="alpha / two")
    queue.add(*alpha())
    assert run("write", "Zebra")[0] == 0
    assert github.mutations != []
    assert github.signs == []
    assert signs_of(github) == ("Zebra", None)


# What keeps the title back is a problem


def working(number):
    return [card(f"w{each}") for each in range(number)]


def test_18_a_board_that_the_guard_stops_is_at_risk(writer, github):
    fill(github, 10)
    writer.send(*working(10))
    before = len(github.mutations)
    assert signs_of(github) == ("Zebra" + ENDING, ON_TRACK)
    minutes(writer, 15)
    assert writer.problems() == []
    assert github.header() == ON_TRACK
    minutes(writer, 1)
    said = "the reading would end 10 of 10 cards in use"
    assert writer.problems() == [("Zebra", "", said)]
    assert signs_of(github) == ("Zebra" + ENDING, at_risk(TOO_MANY))
    assert len(github.mutations) == before
    assert writer.wanted() == []
    assert health(writer)[0] == 200
    assert asked(github, lambda: writer.send()) == (1, 0)

    writer.send(*working(10))
    assert signs_of(github) == ("Zebra (updated 30 Dec 12:19 UTC)", ON_TRACK)
    assert len(github.updates) == 1


def test_18_a_guarded_board_that_goes_quiet_is_inactive(writer, github):
    fill(github, 10)
    minutes(writer, 2)
    assert github.signs == []
    quiet(writer, 11)
    assert state(github) == "INACTIVE"


def test_18_the_guard_stops_one_board_and_the_other_is_signed(
    writer, github, monkeypatch
):
    other = two(writer, github, monkeypatch)
    fill(github, 10)
    minutes(writer, 16)
    assert signs_of(github) == ("Zebra", at_risk(TOO_MANY))
    assert signs_of(other) == ("Apple (updated 30 Dec 12:16 UTC)", ON_TRACK)


def test_19_an_ending_that_never_comes_is_a_problem(writer, github):
    writer.send(card())
    minutes(writer, 15)
    assert writer.problems() == []
    assert signs_of(github) == ("Zebra" + ENDING, ON_TRACK)
    minutes(writer, 1)
    name = "alpha / one (draft)"
    assert writer.problems() == [("Zebra", "", LATE), ("Zebra", name, UNKNOWN)]
    assert signs_of(github) == ("Zebra" + ENDING, at_risk(LATE, code(name)))
    assert statuses(github) == [("alpha / one", "Ready")]
    assert health(writer)[0] == 200

    writer.send(endings=[("one", "finished")])
    assert writer.problems() == []
    assert signs_of(github) == ("Zebra (updated 30 Dec 12:18 UTC)", ON_TRACK)


def test_19_a_finish_that_fails_goes_on_with_the_time_of_the_wait(writer, github):
    writer.send(card())
    minutes(writer, 10)
    github.refuse = {"Status: Done": "No thanks"}
    minutes(writer, 5, endings=[("one", "finished")])
    assert writer.problems() == []
    minutes(writer, 1, endings=[("one", "finished")])
    assert writer.problems() == [
        ("Zebra", "", LATE),
        ("Zebra", "alpha / one (draft)", "No thanks"),
    ]


def moving(writer, github, count):
    """Somebody moves the card during each of these writes."""
    item = github.items[0]
    for _ in range(count):
        item["values"]["Status"] = "Ready"
        github.before_read = {item["id"]: "Backlog"}
        writer.send(card(status="Blocked"))
        assert github.before_read == {}


def test_19_a_card_moved_during_every_write_is_a_problem(writer, github):
    writer.send(card())
    moving(writer, github, 15)
    assert writer.problems() == []
    assert github.header() == ON_TRACK
    moving(writer, github, 1)
    name = "alpha / one (draft)"
    assert writer.problems() == [("Zebra", "", LATE), ("Zebra", name, MOVED)]
    assert signs_of(github) == ("Zebra" + ENDING, at_risk(LATE, code(name)))
    assert health(writer)[0] == 200

    github.items[0]["values"]["Status"] = "Ready"
    writer.send(card(status="Blocked"))
    assert writer.problems() == []
    assert signs_of(github) == ("Zebra (updated 30 Dec 12:18 UTC)", ON_TRACK)


def test_19_a_write_in_between_ends_the_row_of_moves(writer, github):
    writer.send(card())
    moving(writer, github, 10)
    github.items[0]["values"]["Status"] = "Ready"
    writer.send(card(status="Blocked"))
    github.items[0]["values"].update({"Set by program": "Ready"})
    moving(writer, github, 10)
    assert writer.problems() == []
    assert github.header() == ON_TRACK


# A text that notifies nobody


def test_20_a_name_stands_in_a_code_span(writer, github):
    github.refuse = {"Work: alpha": "No thanks"}
    minutes(writer, 16, card("`x` @one"), card("@two"))
    assert writer.problems() == [
        ("Zebra", "", LATE),
        ("Zebra", "alpha / @two (draft)", "No thanks"),
        ("Zebra", "alpha / `x` @one (draft)", "No thanks"),
    ]
    assert github.header() == at_risk(
        LATE, "`alpha / @two (draft)`", "`alpha / 'x' @one (draft)`"
    )


# The time since which the title is late


def test_22_another_card_that_waits_each_minute_makes_the_title_late(writer, github):
    """Each minute one more work is gone, and the ending of the one before arrives."""
    fill(github, 40)
    cards = working(40)
    writer.send(*cards)
    right = signs_of(github)
    assert right == ("Zebra" + ENDING, ON_TRACK)

    def one_more(gone):
        ended = [(f"w{gone - 2}", "finished")] if gone > 1 else []
        writer.send(*cards[gone:], endings=ended)

    for gone in range(1, 16):
        one_more(gone)
        assert writer.problems() == []
        assert signs_of(github) == right
    for gone in range(16, 31):
        one_more(gone)
        assert writer.problems() == [("Zebra", "", LATE)]
        assert signs_of(github) == ("Zebra" + ENDING, at_risk(LATE))
    assert len(github.signs) == 3

    writer.send(*cards[30:], endings=[("w29", "finished")])
    assert writer.problems() == []
    assert signs_of(github) == ("Zebra (updated 30 Dec 12:32 UTC)", ON_TRACK)


def busy(writer, monkeypatch, *cards):
    """Let each request take three minutes, while new readings keep coming."""
    answer = FakeGitHub.run

    def run(self, args, **options):
        done = answer(self, args, **options)
        writer.after(minutes=3)
        writer.report(*cards)
        return done

    monkeypatch.setattr(FakeGitHub, "run", run)


def test_22_runs_that_are_cut_off_make_the_title_late(writer, github, monkeypatch):
    writer.send()
    cards = working(10)
    with monkeypatch.context() as patch:
        busy(writer, patch, *cards)
        writer.send(*cards)
    assert 0 < len(github.items) < 10
    assert ("Zebra", "", LATE) in writer.problems()
    assert signs_of(github) == ("Zebra" + ENDING, at_risk(LATE))


def test_22_a_board_that_no_run_reaches_says_so_too(writer, github, monkeypatch):
    other = two(writer, github, monkeypatch)
    writer.send()
    assert other.header() == ON_TRACK
    cards = working(10)
    with monkeypatch.context() as patch:
        busy(writer, patch, *cards)
        writer.send(*cards, card("new", board="Apple"))
    assert signs_of(other) == ("Apple" + ENDING, at_risk(LATE))
    assert other.mutations == []


def test_22_a_title_found_right_is_not_late(writer, github):
    """The board can't be planned once, and the next run in that minute writes nothing."""
    on_issue = card("two", issue=["engine", 7], kind="engine#7")
    writer.send(card())
    github.refuse = {"resource": "Not now"}
    before = len(github.signs) + len(github.mutations)
    for cards in ([card(), on_issue], [card()]):
        writer.after(seconds=20)
        writer.report(*cards)
        writer.service.step()
    assert len(github.signs) + len(github.mutations) == before

    minutes(writer, 15, card(), on_issue)
    assert ("Zebra", "", LATE) not in writer.problems()
    minutes(writer, 1, card(), on_issue)
    assert ("Zebra", "", LATE) in writer.problems()


def test_22_a_quiet_time_does_not_count(writer, github):
    github.refuse = {"Work: alpha / one": "No thanks"}
    minutes(writer, 10, card())
    quiet(writer, 11)
    assert ("Zebra", "", LATE) not in writer.problems()
    quiet(writer, 11)
    assert state(github) == "INACTIVE"
    minutes(writer, 15, card())
    assert ("Zebra", "", LATE) not in writer.problems()
    minutes(writer, 1, card())
    assert ("Zebra", "", LATE) in writer.problems()


def test_22_an_old_reading_does_not_count_either(writer, github):
    github.refuse = {"Work: alpha / one": "No thanks"}
    minutes(writer, 10, card())
    for _ in range(25):
        writer.after(minutes=1)
        writer.alive()
        writer.service.step()
    assert state(github) == "INACTIVE"
    minutes(writer, 15, card())
    assert ("Zebra", "", LATE) not in writer.problems()
    minutes(writer, 1, card())
    assert ("Zebra", "", LATE) in writer.problems()


def test_22_a_run_that_outlasts_its_sender_leaves_the_header_to_the_look(
    writer, github, monkeypatch
):
    """The problems would have lasted long enough at the end of this run."""
    writer.send(card())
    github.refuse = {"Work: alpha / two": "No thanks"}
    minutes(writer, 10, card(), card("two"))
    with monkeypatch.context() as patch:
        slowly(writer, patch, minutes=6)
        writer.send(card(), card("two"))
    assert github.header() == ON_TRACK
    tick(writer, minutes=1)
    assert state(github) == "INACTIVE"


def test_22_a_short_pause_of_the_reports_counts(writer, github):
    github.refuse = {"Work: alpha / one": "No thanks"}
    writer.send(card())
    for _ in range(2):
        writer.after(minutes=7, seconds=30)
        writer.report(card())
        writer.service.step()
    assert ("Zebra", "", LATE) in writer.problems()


def test_22_a_wrong_queue_in_between_does_not_start_the_time_again(writer, github):
    """One run is stopped, and the next waits for an ending, each time another one."""
    fill(github, 10)
    cards = working(10)
    writer.send(*cards)
    for turn in range(7):
        writer.send()
        assert writer.problems() == []
        writer.send(*(cards[1:] if turn % 2 else cards[:9]))
        assert writer.problems() == []
        assert github.header() == ON_TRACK
    writer.send()
    assert writer.problems() == []
    writer.send(*cards[1:])
    assert writer.problems() == [("Zebra", "", LATE)]
    assert github.header() == at_risk(LATE)


@pytest.mark.parametrize("fault", [{"public": True}, {"can_update": False}])
def test_22_a_title_that_may_not_be_written_is_not_late(writer, github, fault):
    for name, value in fault.items():
        setattr(github, name, value)
    minutes(writer, 17, card())
    ((board, _, reason),) = writer.problems()
    assert (board, reason[:22]) == ("Zebra", "Zebra can't be written")


def test_22_the_guard_hides_the_lateness_only_while_it_stops_the_board(writer, github):
    fill(github, 10)
    minutes(writer, 2)
    github.refuse = {"repositoryOwner": "Bad gateway"}
    minutes(writer, 15)
    assert writer.problems() == [("Zebra", "", "Bad gateway"), ("Zebra", "", LATE)]


def test_22_a_board_that_cannot_be_read_keeps_its_last_header(writer, github):
    writer.send(card())
    right = signs_of(github)
    github.refuse = {"repositoryOwner": "Bad gateway"}
    minutes(writer, 17, card())
    assert writer.problems() == [("Zebra", "", "Bad gateway"), ("Zebra", "", LATE)]
    assert signs_of(github) == right
    assert health(writer) == (503, {"status": "no board can be read"})
    quiet(writer, 11)
    assert signs_of(github) == right
    assert health(writer) == (503, {"status": "no board can be read"})


# An error text that changes


@pytest.mark.parametrize(
    ("part", "says"),
    [(TITLE, "the title can't be written"), ("resource", "the board can't be planned")],
)
def test_23_a_reason_that_changes_writes_no_header(writer, github, capsys, part, says):
    cards = [card(issue=["engine", 7], kind="engine#7")] if part == "resource" else []
    for number in range(30):
        # One sorts before the other problem's reason, and the next one after it.
        word = "zone" if number % 2 else "area"
        github.refuse = {part: f"{word} {number} of @octo failed"}
        writer.send(*cards)
    assert github.header() == at_risk(says, LATE)
    assert len(github.signs) == 1 + 30 * (part == TITLE)
    said = "zone 29 of @octo failed"
    whole = f"{says}: {said}" if part == TITLE else said
    assert set(writer.problems()) == {("Zebra", "", whole), ("Zebra", "", LATE)}
    assert whole in capsys.readouterr().out


def test_23_a_guard_that_counts_otherwise_writes_no_header(writer, github):
    fill(github, 12)
    for number in range(30):
        writer.send(*working(number % 2))
    assert github.header() == at_risk(TOO_MANY)
    assert len(github.signs) == 1
    ((_, _, reason),) = writer.problems()
    assert reason == "the reading would end 11 of 12 cards in use"


# A fault that nobody thought of


def breaks(monkeypatch, where, name, when):
    real = getattr(where, name)

    def broken(*values, **options):
        if when(*values):
            raise ZeroDivisionError
        return real(*values, **options)

    monkeypatch.setattr(where, name, broken)


def test_24_a_fault_while_a_board_is_signed_stops_no_other(
    writer, github, monkeypatch, capsys
):
    other = two(writer, github, monkeypatch)
    breaks(
        monkeypatch,
        writer.program.board_write.Opened,
        "may_be_signed",
        lambda opened: opened.board["title"].startswith("Zebra"),
    )
    cards = [card(), card("two", board="Apple")]
    writer.send(*cards)
    assert statuses(github) == [("alpha / one", "Ready")]
    assert statuses(other) == [("alpha / two", "Ready")]
    assert signs_of(other) == ("Apple" + ENDING, ON_TRACK)
    said = "the header can't be written: ZeroDivisionError"
    assert f"Zebra: {said}\n" in capsys.readouterr().out
    minutes(writer, 15, *cards)
    assert writer.problems() == [("Zebra", "", said), ("Zebra", "", LATE)]
    assert health(writer)[0] == 200
    quiet(writer, 11)
    assert state(other) == "INACTIVE"


def test_24_a_recovered_sign_fault_does_not_keep_the_header_at_risk(
    writer, github, monkeypatch
):
    with monkeypatch.context() as patch:
        breaks(
            patch,
            writer.program.board_write.Opened,
            "may_be_signed",
            lambda opened: True,
        )
        writer.send(card())
    assert github.header() is None
    writer.send(card())
    assert writer.problems() == []
    assert github.header() == ON_TRACK


def test_24_a_fault_while_moves_are_judged_stops_no_other(
    writer, github, monkeypatch, capsys
):
    other = two(writer, github, monkeypatch)
    breaks(
        monkeypatch,
        writer.program.Service,
        "judge_moves",
        lambda service, board, *rest: board.name == "Zebra",
    )
    cards = [card(), card("two", board="Apple")]
    minutes(writer, 16, *cards)
    assert (
        "Zebra: its moves can't be judged: ZeroDivisionError\n"
        in capsys.readouterr().out
    )
    assert signs_of(other) == ("Apple (updated 30 Dec 12:16 UTC)", ON_TRACK)
    assert ("Zebra", "", LATE) in writer.problems()
    assert github.header() == at_risk(LATE)
