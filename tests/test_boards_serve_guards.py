"""What keeps the board writer's service from doing harm, and how it says that it works."""

import json
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone

import pytest
from fixtures.github_board.fake_github import FakeGitHub
from test_board_report import REPORT
from test_board_write import body
from test_boards_serve import APPLE, GITHUB, TOKEN, ZEBRA, card, statuses
from test_boards_serve import github as github  # noqa: PLC0414
from test_boards_serve import program as program  # noqa: PLC0414
from test_boards_serve import writer as writer  # noqa: PLC0414

LIMIT = "API rate limit exceeded"
HOUR = timedelta(hours=1)


def health(writer, **headers):
    return writer.ask("/healthz", method="GET", Authorization=None, **headers)


def fails(reason):
    return 503, {"status": reason}


WELL = 200, {"status": "ok"}


def tick(writer, **time):
    writer.after(**time)
    writer.service.step()


def quiet(writer, minutes):
    """Let time pass as it does: a step every half minute, and no report."""
    for _ in range(minutes * 2):
        tick(writer, seconds=30)


def two_boards(writer, github, monkeypatch):
    """Give the service a second board, which the stand-in keeps apart."""
    other = FakeGitHub()
    other.number = 2
    answer = FakeGitHub.run

    def run(self, args, **options):
        if self is github and "number=2" in args:
            return answer(other, args, **options)
        return answer(self, args, **options)

    monkeypatch.setattr(FakeGitHub, "run", run)
    writer.start(boards=ZEBRA + APPLE)
    return other


# The age of a reading


@pytest.mark.parametrize("wrong", [HOUR, -HOUR, timedelta(minutes=21)])
def test_01_a_wrong_clock_does_not_make_a_reading_old(writer, github, wrong):
    writer.after(minutes=1)
    assert writer.report(card(), sent_at=writer.now + wrong)[0] == 200
    writer.service.step()
    assert statuses(github) == [("alpha / one", "Ready")]


def test_01_a_reading_that_was_old_when_it_was_sent_is_old(writer, github):
    writer.after(minutes=30)
    made = writer.now - timedelta(minutes=19, seconds=59)
    writer.report(card(), read_at=made, sent_at=writer.now)
    writer.service.step()
    assert statuses(github) == [("alpha / one", "Ready")]

    later = made + timedelta(seconds=1)
    writer.report(card("two"), read_at=later, sent_at=later + timedelta(minutes=20))
    tick(writer, seconds=30)
    assert statuses(github) == [("alpha / one", "Ready")]


def test_01_a_reading_that_is_sent_again_gets_no_younger(writer, github):
    writer.send(card())
    made = writer.now
    for _ in range(4):
        writer.after(minutes=5)
        writer.report(card(), read_at=made)
    github.draft(body("alpha / gone", "Ready"), "Ready")
    github.items[0]["content"]["body"] = "Work: alpha / one\nScribbled"
    writer.service.step()
    assert github.items[0]["content"]["body"] == "Work: alpha / one\nScribbled"


@pytest.mark.parametrize("jump", [timedelta(days=365), -timedelta(days=365)])
def test_18_a_clock_that_was_wrong_for_a_while_stops_nothing(writer, github, jump):
    writer.after(minutes=1)
    assert writer.report(card(), sent_at=writer.now + jump)[0] == 200
    writer.service.step()
    writer.after(minutes=1)
    assert writer.report(card(status="Blocked"))[0] == 200
    writer.service.step()
    assert statuses(github) == [("alpha / one", "Blocked")]


@pytest.mark.parametrize("jump", [timedelta(0), timedelta(days=365)])
def test_18_an_older_reading_is_refused_also_after_a_jump(writer, jump):
    writer.after(minutes=30)
    assert writer.report(card(), sent_at=writer.now + jump)[0] == 200
    made = writer.now - timedelta(minutes=5)
    assert writer.report(read_at=made, sent_at=writer.now) == (409, {"error": "older"})


@pytest.mark.parametrize("back", [5, 10])
def test_18_a_clock_set_back_by_minutes_blocks_nothing(writer, back):
    writer.after(minutes=1)
    assert writer.report(card())[0] == 200
    writer.after(minutes=2)
    says = writer.now - timedelta(minutes=back)
    assert writer.report(card(), sent_at=says)[0] == 200


def test_18_a_reading_from_the_year_one_is_refused(writer):
    first = datetime(1, 1, 1, tzinfo=timezone.utc)
    assert writer.report(
        read_at=first, sent_at=datetime(9000, 1, 1, tzinfo=timezone.utc)
    ) == (
        400,
        {"error": "reading.read_at"},
    )


def test_02_no_reading_can_be_made_after_it_was_sent(writer):
    second = timedelta(seconds=1)
    assert writer.report(read_at=writer.now + second, sent_at=writer.now) == (
        400,
        {"error": "reading.read_at"},
    )
    assert writer.report(read_at=writer.now, sent_at=writer.now)[0] == 200


@pytest.mark.parametrize("value", [..., None, 5, "today", "2026-12-30T12:00:00"])
def test_02_a_report_says_when_it_was_sent(writer, value):
    report = {**REPORT, "sent_at": value}
    if value is ...:
        del report["sent_at"]
    assert writer.ask(body=json.dumps(report)) == (400, {"error": "sent_at"})


# The guard against a wrong queue


def fill(github, drafts, status="Ready"):
    for number in range(drafts):
        name = f"alpha / w{number}"
        github.draft(body(name, status), status, title=name)


def works(first, last):
    return [card(f"w{number}") for number in range(first, last)]


def untouched(github):
    return github.mutations == []


@pytest.mark.parametrize(
    ("cards", "gone", "stopped"),
    [(19, 10, True), (20, 10, False), (10, 9, False), (10, 10, True), (21, 11, True)],
)
def test_03_too_many_cards_at_once_are_left_alone(writer, github, cards, gone, stopped):
    fill(github, cards)
    writer.send(*works(gone, cards))
    assert writer.wanted() == ([] if stopped else sorted(f"w{n}" for n in range(gone)))

    writer.send(*works(gone, cards), card("new"))
    assert untouched(github) is stopped
    tick(writer, minutes=13)
    writer.report(*works(gone, cards))
    assert writer.problems() == []
    tick(writer, minutes=1)
    said = f"the reading would end {gone} of {cards} cards in use"
    waiting = [
        ("Zebra", f"alpha / w{number} (draft)", "how it ended isn't known yet")
        for number in range(gone)
    ]
    assert writer.problems() == ([("Zebra", "", said)] if stopped else waiting)


def test_03_work_whose_ending_is_known_counts_as_well(writer, github):
    fill(github, 10)
    writer.send(endings=[(f"w{number}", "finished") for number in range(10)])
    assert untouched(github)


def test_03_what_was_asked_before_is_not_asked_while_the_queue_looks_wrong(
    writer, github
):
    fill(github, 11)
    writer.send(*works(1, 11))
    assert writer.wanted() == ["w0"]
    writer.send()
    assert writer.wanted() == []


def issues(github, count, status, state="OPEN", **fields):
    for number in range(1, count + 1):
        github.issue_card(f"sh4i-yurei/engine#{number}", status, state=state, **fields)


@pytest.mark.parametrize("status", ["In progress", "Blocked", "Waiting on me"])
def test_04_open_issues_count_too(writer, github, status):
    issues(github, 12, status)
    writer.send()
    assert untouched(github)


@pytest.mark.parametrize("status", ["Backlog", "Ready", None])
def test_04_issues_that_rest_do_not_count(writer, github, status):
    issues(github, 12, status)
    writer.send(card("new"))
    assert ("alpha / new", "Ready") in statuses(github)


def test_04_done_drafts_do_not_count(writer, github):
    fill(github, 12, "Done")
    writer.send(card("new"))
    assert ("alpha / new", "Ready") in statuses(github)


def test_04_closed_and_archived_cards_do_not_count(writer, github):
    issues(github, 12, "In progress", state="CLOSED", reason="COMPLETED")
    for number in range(12):
        github.draft(body(f"alpha / a{number}", "Ready"), "Ready", archived=True)
    writer.send()
    assert {status for status, _, _, _ in github.cards()} == {"Done", "Ready"}


def test_04_held_drafts_are_not_gone(writer, github):
    fill(github, 12)
    writer.send(card("new"), held=[f"Work: alpha / w{number}" for number in range(12)])
    assert ("alpha / new", "Ready") in statuses(github)


def test_04_held_issues_are_not_gone(writer, github):
    issues(github, 12, "In progress")
    writer.send(card("new"), held=[f"engine#{number}" for number in range(1, 13)])
    assert ("alpha / new", "Ready") in statuses(github)


def test_04_issues_with_a_card_in_the_reading_are_not_gone(writer, github):
    issues(github, 12, "In progress")
    works_on = [
        card(f"w{number}", issue=["engine", number], kind=f"engine#{number}")
        for number in range(1, 13)
    ]
    writer.send(*works_on)
    assert {status for _, status in statuses(github)} == {"Ready"}


def test_04_work_that_moved_to_an_issue_or_another_board_is_not_gone(writer, github):
    writer.start(boards=ZEBRA + APPLE)
    fill(github, 12)
    cards = [card(f"w{number}", board="Apple") for number in range(6)]
    for number in range(6, 12):
        github.issue(f"sh4i-yurei/engine#{number}")
        on_issue = {"issue": ["engine", number], "kind": f"engine#{number}"}
        cards.append(card(f"w{number}", **on_issue))
    writer.send(*cards)
    assert not untouched(github)


def test_05_the_other_board_is_written(writer, github, monkeypatch):
    other = two_boards(writer, github, monkeypatch)
    fill(github, 10)
    writer.send(card("new", board="Apple"))
    # The stand-in puts every new card on its first board.
    assert statuses(github)[10:] == [("alpha / new", "Ready")]
    assert {status for _, status in statuses(github)} == {"Ready"}
    assert other.requests != []


def wrong_for(writer, minutes, *cards):
    """Send a reading that ends everything every ten minutes, and once at the end."""
    until = writer.now + timedelta(minutes=minutes)
    while writer.now < until:
        writer.now = min(writer.now + timedelta(minutes=10), until)
        assert writer.report(*cards)[0] == 200
        writer.service.step()


def test_06_an_hour_later_the_reading_is_believed(writer, github):
    fill(github, 10)
    writer.send(card("new"))
    wrong_for(writer, 59, card("new"))
    assert untouched(github)

    # It arrives after the hour, but was made within it.
    writer.after(minutes=3)
    made = writer.now - timedelta(minutes=2, seconds=1)
    writer.report(card("new"), read_at=made, sent_at=writer.now)
    writer.service.step()
    assert untouched(github)

    writer.after(minutes=1)
    writer.report(card("new"))
    writer.service.step()
    assert ("alpha / new", "Ready") in statuses(github)


@pytest.mark.parametrize(("gap", "believed"), [(20, True), (21, False)])
def test_06_the_hour_has_no_gap(writer, github, gap, believed):
    fill(github, 10)
    writer.send(card("new"))
    wrong_for(writer, 30, card("new"))
    writer.after(minutes=gap - 1)
    writer.send(card("new"))
    wrong_for(writer, 20, card("new"))
    assert untouched(github) is not believed


def test_06_two_wrong_readings_hours_apart_are_not_an_hour(writer, github):
    fill(github, 12)
    writer.send()
    quiet(writer, 120)
    writer.send(card("new"))
    assert untouched(github)
    assert writer.wanted() == []


@pytest.mark.parametrize("jump", [timedelta(days=1), -timedelta(days=1)])
def test_06_a_jump_of_the_senders_clock_is_no_hour(writer, github, jump):
    fill(github, 10)
    writer.send()
    writer.after(minutes=1)
    assert writer.report(card("new"), sent_at=writer.now + jump)[0] == 200
    writer.service.step()
    assert untouched(github)


def test_06_a_fast_clock_of_the_sender_makes_no_hour(writer, github):
    fill(github, 10)
    writer.send(card("new"))
    says = writer.now
    for _ in range(6):
        writer.after(minutes=5)
        says += timedelta(minutes=12)
        assert writer.report(card("new"), sent_at=says)[0] == 200
        writer.service.step()
    assert untouched(github)


def test_06_a_good_reading_in_between_starts_the_hour_again(writer, github):
    fill(github, 10)
    writer.send()
    wrong_for(writer, 30)
    writer.send(*works(0, 10))
    wrong_for(writer, 40, card("new"))
    assert statuses(github) == [(f"alpha / w{number}", "Ready") for number in range(10)]


def test_07_the_endings_need_no_second_hour(writer, github):
    fill(github, 10)
    writer.send()
    wrong_for(writer, 60)
    assert len(writer.wanted()) == 10
    writer.send(endings=[(f"w{number}", "finished") for number in range(10)])
    assert {status for _, status in statuses(github)} == {"Done"}


# How long GitHub asks to wait


def limited(github, **headers):
    github.headers = {name.replace("_", "-"): value for name, value in headers.items()}


def quiet_for(writer, github):
    """Return after how many seconds the next request goes out, with new readings waiting."""
    asked = len(github.requests)
    for seconds in range(3700):
        writer.service.step()
        if len(github.requests) > asked:
            return seconds
        writer.after(seconds=1)
        if seconds < 60 or seconds % 60 == 0:
            writer.report()
    return None


DATE = "Wed, 30 Dec 2026 05:00:00 GMT"  # 1798606800


def reset(seconds):
    """Return the reset that is so many seconds after DATE."""
    return str(1798606800 + seconds)


@pytest.mark.parametrize(
    ("headers", "seconds"),
    [
        ({"Retry_After": "120"}, 120),
        ({"retry_after": "120"}, 120),
        (
            {
                "X_Ratelimit_Remaining": "0",
                "X_Ratelimit_Reset": reset(300),
                "Date": DATE,
            },
            300,
        ),
        (
            {
                "Retry_After": "90",
                "X_Ratelimit_Remaining": "0",
                "X_Ratelimit_Reset": reset(300),
                "Date": DATE,
            },
            90,
        ),
        ({}, 60),
        ({"Retry_After": "soon"}, 60),
        ({"Retry_After": "-5"}, 60),
        ({"Retry_After": "5"}, 60),
        ({"Retry_After": "61"}, 61),
        ({"Retry_After": "3599"}, 3599),
        ({"Retry_After": "100000"}, 3600),
        (
            {
                "X_Ratelimit_Remaining": "7",
                "X_Ratelimit_Reset": reset(300),
                "Date": DATE,
            },
            60,
        ),
        ({"X_Ratelimit_Remaining": "0", "Date": DATE}, 60),
        ({"X_Ratelimit_Remaining": "0", "X_Ratelimit_Reset": reset(300)}, 60),
        (
            {
                "X_Ratelimit_Remaining": "0",
                "X_Ratelimit_Reset": reset(300),
                "Date": "now",
            },
            60,
        ),
    ],
)
def test_08_nothing_is_sent_for_as_long_as_github_asks(
    writer, github, headers, seconds
):
    github.refuse = {"repositoryOwner": LIMIT}
    limited(github, **headers)
    writer.send(card())
    assert quiet_for(writer, github) == seconds


def test_08_a_retry_after_is_a_limit_whatever_the_text_says(writer, github):
    github.refuse = {"repositoryOwner": "Slow down"}
    limited(github, Retry_After="200")
    writer.send(card())
    assert quiet_for(writer, github) == 200


ON_ISSUE = {"issue": ["engine", 7], "kind": "engine#7"}


@pytest.mark.parametrize("part", ["repositoryOwner", "resource", "alpha / one"])
def test_10_a_limit_counts_wherever_it_comes(writer, github, part):
    writer.send()
    github.refuse = {part: LIMIT}
    limited(github, Retry_After="500")
    writer.send(card(), card("two", **ON_ISSUE))
    assert quiet_for(writer, github) == 500


def test_10_a_limit_on_a_history_counts(writer, github):
    github.issue("sh4i-yurei/engine#7")
    works_on = card(status="In progress", **ON_ISSUE)
    writer.send(works_on)
    github.move(github.items[0], "Done")
    writer.send(works_on)
    github.refuse = {"resource": LIMIT}
    limited(github, Retry_After="500")
    writer.send(works_on)
    assert quiet_for(writer, github) == 500


def test_10_a_limit_on_adding_an_issue_counts(writer, github):
    github.issue("sh4i-yurei/engine#7")
    github.refuse = {"contentId": LIMIT}
    limited(github, Retry_After="500")
    writer.send(card(**ON_ISSUE))
    assert quiet_for(writer, github) == 500


def test_10_a_limit_just_before_a_status_counts(writer, github):
    writer.send(card())
    github.refuse = {"node": LIMIT}
    limited(github, Retry_After="500")
    writer.send(card(status="Blocked"))
    assert quiet_for(writer, github) == 500


@pytest.mark.parametrize("stopped", [True, False])
def test_10_a_look_goes_no_further_after_a_limit_or_a_stop(
    writer, github, monkeypatch, stopped
):
    writer.start(boards=ZEBRA + APPLE)
    answer = FakeGitHub.run

    def last(self, args, **options):
        if stopped:
            writer.service.stop.set()
        return answer(self, args, **options)

    monkeypatch.setattr(FakeGitHub, "run", last)
    if not stopped:
        github.refuse = {"repositoryOwner": LIMIT}
    writer.service.step()
    assert [each["number"] for each in github.requests] == [1]


def test_10_a_limit_in_a_look_counts(writer, github):
    github.refuse = {"repositoryOwner": LIMIT}
    limited(github, Retry_After="500")
    writer.service.step()
    assert quiet_for(writer, github) == 500


def test_08_the_headers_are_no_part_of_a_fault(writer, github, capsys, monkeypatch):
    def refused(self, args, **options):
        self.requests.append({})
        head = "HTTP/2.0 502 Bad Gateway\nX-Secret: no\n\n"
        return subprocess.CompletedProcess(args, 1, head + "<html>", "")

    monkeypatch.setattr(FakeGitHub, "run", refused)
    writer.service.step()
    assert capsys.readouterr().out == "Zebra: can't be written: <html>\n"


# Looking without writing


def test_11_the_boards_are_read_without_any_report(writer, github):
    github.draft(body("alpha / one", "Ready"), "In progress", record="Ready")
    writer.service.step()
    assert len(github.requests) == 1
    tick(writer, seconds=59)
    assert len(github.requests) == 1
    tick(writer, seconds=1)
    assert len(github.requests) == 2
    assert untouched(github)


def test_11_a_look_does_not_hold_up_a_reading(writer, github):
    writer.service.step()
    tick(writer, minutes=1)
    writer.report(card())
    writer.service.step()
    assert statuses(github) == [("alpha / one", "Ready")]


def test_11_a_run_needs_no_look_beside_it(writer, github):
    writer.send(card())
    asked = []
    for _ in range(4):
        tick(writer, seconds=15)
        writer.alive()
        asked.append(len(github.requests))
    assert len(set(asked[:3])) == 1
    assert asked[3] == asked[2] + 1


# The health


def test_12_it_is_not_well_before_the_first_look(writer):
    assert health(writer) == fails("no answer yet")
    writer.service.step()
    assert health(writer) == WELL


def test_12_anybody_may_ask(writer, capsys):
    writer.service.step()
    assert health(writer, Host="hub", Origin="https://hub") == WELL
    assert writer.ask("/healthz", method="POST")[0] == 404
    assert writer.ask("/healthz/", method="GET")[0] == 404
    said = capsys.readouterr().out
    assert said == "request refused: 404 not found\n" * 2


def test_12_it_answers_while_github_hangs(writer, monkeypatch):
    asked, go_on = threading.Event(), threading.Event()
    answer = FakeGitHub.run

    def hangs(self, args, **options):
        asked.set()
        go_on.wait(10)
        return answer(self, args, **options)

    monkeypatch.setattr(FakeGitHub, "run", hangs)
    worker = threading.Thread(target=writer.service.step)
    worker.start()
    assert asked.wait(5)
    assert health(writer) == fails("no answer yet")
    go_on.set()
    worker.join()
    assert health(writer) == WELL


@pytest.mark.parametrize("broken", ["", " \n", None, b"\xff"])
@pytest.mark.parametrize("reports", [True, False])
def test_13_without_a_token_it_is_not_well(writer, broken, reports, capsys):
    if broken is None:
        writer.token.unlink()
    elif isinstance(broken, bytes):
        writer.token.write_bytes(broken)
    else:
        writer.token.write_text(broken)
    writer.after(minutes=1)
    if reports:
        writer.report(card())
    writer.service.step()
    assert health(writer) == fails("no GitHub token")
    assert ("Zebra" in capsys.readouterr().out) is reports

    writer.token.write_text(GITHUB)
    tick(writer, minutes=1)
    assert health(writer) == WELL


def test_13_a_token_that_goes_away_is_missed(writer):
    writer.service.step()
    writer.token.unlink()
    tick(writer, minutes=1)
    assert health(writer) == fails("no GitHub token")


@pytest.mark.parametrize("reports", [True, False])
def test_13_a_board_that_cannot_be_read_is_not_well(writer, github, reports):
    github.refuse = {"repositoryOwner": "Bad credentials"}
    writer.after(minutes=1)
    if reports:
        writer.report(card())
    writer.service.step()
    assert health(writer) == fails("no board can be read")
    github.refuse = {}
    tick(writer, minutes=1)
    assert health(writer) == WELL


def test_13_one_board_that_can_be_read_is_enough(writer, github):
    writer.start(boards=APPLE + ZEBRA)
    writer.service.step()
    assert health(writer) == WELL
    writer.start(boards=APPLE)
    writer.service.step()
    assert health(writer) == fails("no board can be read")


@pytest.mark.parametrize("reports", [True, False])
def test_14_boards_that_cannot_be_written_for_long_are_not_well(
    writer, github, reports
):
    github.public = True
    for _ in range(15):
        if reports:
            writer.send(card())
        else:
            tick(writer, minutes=1)
        assert health(writer) == WELL
    tick(writer, minutes=1)
    assert health(writer) == fails("no board can be written")
    writer.after(minutes=5)
    github.public = False
    tick(writer, minutes=1)
    assert health(writer) == WELL


def lasting(writer, *cards, minutes=16):
    for _ in range(minutes):
        writer.send(*cards)


@pytest.mark.parametrize("part", ["projectId", "resource"])
def test_19_a_board_where_nothing_can_be_done_is_not_well(writer, github, part):
    github.refuse = {part: "Resource not accessible"}
    lasting(writer, card(**ON_ISSUE), minutes=15)
    assert health(writer) == WELL
    writer.send(card(**ON_ISSUE))
    assert health(writer) == fails("no board can be written")
    assert writer.problems() != []

    quiet(writer, 20)
    assert health(writer) == fails("no board can be written")
    github.refuse = {}
    writer.send(card(**ON_ISSUE))
    assert health(writer) == WELL


def test_19_a_card_that_fails_beside_one_that_is_written_is_no_fault(writer, github):
    github.refuse = {"alpha / one": "No thanks"}
    for number in range(20):
        writer.send(card(), card("two", summary=f"Summary {number}"))
    assert writer.problems() != []
    assert health(writer) == WELL


def test_19_a_board_with_nothing_to_write_is_well(writer, github):
    lasting(writer, card(), minutes=20)
    assert health(writer) == WELL


def test_19_a_board_that_has_nothing_left_to_write_is_well_again(writer, github):
    github.refuse = {"projectId": "Bad gateway"}
    lasting(writer, card())
    assert health(writer) == fails("no board can be written")
    writer.send()
    assert health(writer) == WELL


def test_19_one_failure_before_the_laptop_sleeps_is_no_fault(writer, github):
    github.refuse = {"projectId": "Bad gateway"}
    writer.send(card())
    quiet(writer, 60)
    assert health(writer) == WELL


def test_19_a_fault_in_the_plan_counts(writer, github, monkeypatch):
    monkeypatch.setattr(
        writer.program.board_write, "make_plan", lambda *args, **options: 1 / 0
    )
    lasting(writer, card())
    assert health(writer) == fails("no board can be written")
    quiet(writer, 20)
    assert health(writer) == fails("no board can be written")


def test_14_one_board_that_can_be_written_is_enough(writer, github):
    writer.start(boards=APPLE + ZEBRA)
    quiet(writer, 20)
    assert health(writer) == WELL


def test_14_a_wrong_queue_is_no_fault_of_the_service(writer, github):
    fill(github, 10)
    writer.send()
    for _ in range(20):
        writer.send()
    assert writer.problems() != []
    assert health(writer) == WELL


def test_15_a_service_that_stands_still_is_not_well(writer):
    writer.service.step()
    writer.after(minutes=14, seconds=59)
    assert health(writer) == WELL
    writer.after(seconds=1)
    assert health(writer) == fails("standing still")


def test_15_a_long_wait_for_github_is_not_well(writer, github):
    github.refuse = {"alpha / one": LIMIT}
    limited(github, Retry_After="3000")
    writer.send(card())
    assert health(writer) == WELL
    quiet(writer, 15)
    assert health(writer) == fails("standing still")


def test_15_a_long_run_is_well(writer, github, monkeypatch):
    answer, said = FakeGitHub.run, []

    def slow(self, args, **options):
        writer.after(seconds=100)
        writer.report(*cards)
        said.append(health(writer))
        return answer(self, args, **options)

    cards = [card(f"w{number}") for number in range(6)]
    writer.service.step()
    monkeypatch.setattr(FakeGitHub, "run", slow)
    writer.send(*cards)
    assert len(said) * 100 > 15 * 60
    assert all(each == WELL for each in said)


def test_11_a_fault_in_a_look_does_not_stop_it(writer, github, capsys, monkeypatch):
    writer.start(boards=ZEBRA + APPLE)

    def odd(self, args, **options):
        return subprocess.CompletedProcess(args, 0, "HTTP/2.0 200 OK\n\n[]", "")

    monkeypatch.setattr(FakeGitHub, "run", odd)
    writer.service.step()
    assert capsys.readouterr().out == (
        "Zebra: can't be read: TypeError\nApple: can't be read: TypeError\n"
    )
    assert health(writer) == fails("no board can be read")


def test_17_nobody_else_is_given_headers(program, github, monkeypatch):
    issue, asked = sys.modules["issue"], []
    answer = FakeGitHub.run

    def watches(self, args, **options):
        asked.append(args)
        return answer(self, args, **options)

    monkeypatch.setattr(FakeGitHub, "run", watches)
    github.refuse = {"viewer": LIMIT}
    with pytest.raises(issue.IssueError, match=f"^{LIMIT}$"):
        issue.graphql("{ viewer { login } }")
    assert "--include" not in asked[0]


def test_11_a_quiet_laptop_is_no_fault(writer):
    quiet(writer, 60)
    assert health(writer) == WELL


def test_16_no_answer_shows_a_secret(writer, github, capsys):
    github.refuse = {"repositoryOwner": f"no {GITHUB}x"}
    quiet(writer, 20)
    answer = json.dumps(health(writer))
    assert "Zebra" not in answer
    assert TOKEN not in answer + capsys.readouterr().out
    assert GITHUB not in answer


# What a look finds, and what the guard counts


@pytest.mark.parametrize(
    ("fault", "said"),
    [
        ({"login": "somebody"}, "the GitHub account is somebody, not board-bot"),
        ({"can_update": False}, "board-bot can't change it"),
        ({"public": True}, "it is public"),
    ],
)
def test_14_a_look_says_why_a_board_cannot_be_written(
    writer, github, capsys, fault, said
):
    for name, value in fault.items():
        setattr(github, name, value)
    writer.service.step()
    assert capsys.readouterr().out == f"Zebra: can't be written: {said}\n"
    assert health(writer) == WELL
    quiet(writer, 15)
    assert health(writer) == fails("no board can be written")


@pytest.mark.parametrize("reports", [True, False])
def test_14_a_look_ends_the_failures_of_a_board_that_is_fit_again(
    writer, github, reports
):
    github.public = True
    if reports:
        lasting(writer, card())
    else:
        quiet(writer, 16)
    assert health(writer) == fails("no board can be written")

    quiet(writer, 25)
    github.public = False
    tick(writer, minutes=1)
    assert health(writer) == WELL

    github.public = True
    quiet(writer, 14)
    assert health(writer) == WELL


def test_03_second_drafts_count_and_so_do_drafts_without_a_column(writer, github):
    for _ in range(9):
        github.draft(body("alpha / twice", "Ready"), "Ready")
    github.draft(body("alpha / none", "Ready"))
    writer.send()
    assert untouched(github)


def test_03_a_stopped_run_says_why_in_the_log(writer, github, capsys):
    fill(github, 10)
    writer.send()
    assert capsys.readouterr().out == (
        "Zebra: not written: the reading would end 10 of 10 cards in use\n"
    )


def test_19_faults_far_apart_are_no_row_of_failures(writer, github):
    writer.send(card())
    github.refuse = {"projectId": "Bad gateway"}
    writer.send(card(status="Blocked"))
    quiet(writer, 12)
    github.refuse = {}
    quiet(writer, 480)
    assert health(writer) == WELL

    github.refuse = {"repositoryOwner": "Bad gateway"}
    tick(writer, minutes=1)
    assert health(writer) == fails("no board can be read")
    github.refuse = {}
    quiet(writer, 60)
    assert health(writer) == WELL


def test_19_a_run_that_fails_while_reading_is_ended_by_a_look(
    writer, github, monkeypatch
):
    def odd(self, args, **options):
        return subprocess.CompletedProcess(args, 0, "HTTP/2.0 200 OK\n\n[]", "")

    with monkeypatch.context() as patch:
        patch.setattr(FakeGitHub, "run", odd)
        writer.send(card())
        # Until the reading is too old for another run.
        quiet(writer, 11)
    quiet(writer, 60)
    assert health(writer) == WELL

    with monkeypatch.context() as patch:
        patch.setattr(FakeGitHub, "run", odd)
        tick(writer, minutes=1)
    assert health(writer) == fails("no board can be read")
    tick(writer, minutes=1)
    assert health(writer) == WELL


def test_19_a_look_does_not_end_failed_writes_that_a_failed_look_interrupted(
    writer, github
):
    github.refuse = {"projectId": "Bad gateway"}
    lasting(writer, card())
    github.refuse = {"repositoryOwner": "Bad gateway"}
    quiet(writer, 12)
    github.refuse = {}
    quiet(writer, 2)
    assert health(writer) == fails("no board can be written")


# What CI's mutation run on c0ec08f asked for


def odd(self, args, **options):
    """Answer with something that GitHub never says."""
    self.requests.append({})
    return subprocess.CompletedProcess(args, 0, "HTTP/2.0 200 OK\n\n[]", "")


def cannot_open(cause, writer, github, patch):
    if cause == "no token":
        writer.token.unlink()
    elif cause == "refused":
        github.refuse = {"repositoryOwner": "Bad gateway"}
    else:
        patch.setattr(FakeGitHub, "run", odd)


def can_open(writer, github):
    writer.token.write_text(GITHUB)
    github.refuse = {}


CAUSES = ["no token", "refused", "odd answer"]


@pytest.mark.parametrize("reports", [True, False])
@pytest.mark.parametrize("cause", CAUSES)
def test_14_failures_to_open_a_board_add_up_whatever_their_cause(
    writer, github, monkeypatch, cause, reports
):
    with monkeypatch.context() as patch:
        cannot_open(cause, writer, github, patch)
        for _ in range(14):
            writer.send(card()) if reports else tick(writer, minutes=1)
    can_open(writer, github)
    github.public = True
    tick(writer, minutes=1)
    assert health(writer) == WELL
    tick(writer, minutes=1)
    assert health(writer) == fails("no board can be written")


@pytest.mark.parametrize("cause", CAUSES)
def test_19_a_look_ends_the_failures_of_runs_that_read_no_board(
    writer, github, monkeypatch, cause
):
    with monkeypatch.context() as patch:
        cannot_open(cause, writer, github, patch)
        lasting(writer, card())
        # Until the laptop has been quiet for too long for another run.
        quiet(writer, 11)
    can_open(writer, github)
    tick(writer, minutes=1)
    assert health(writer) == WELL


def test_19_a_failed_write_ends_the_failures_to_open_the_board(writer, github):
    github.public = True
    lasting(writer, card(), minutes=10)
    github.public = False
    github.refuse = {"projectId": "Bad gateway"}
    writer.send(card())
    github.public = True
    lasting(writer, card(), minutes=10)
    assert health(writer) == WELL


def test_19_a_card_moved_during_every_write_is_no_fault(writer, github):
    writer.send(card())
    item = github.items[0]
    for _ in range(20):
        item["values"]["Status"] = "Ready"
        github.before_read = {item["id"]: "Backlog"}
        writer.send(card(status="Blocked"))
        assert github.before_read == {}
    assert health(writer) == WELL


def test_13_a_board_that_a_look_did_not_reach_keeps_its_last_try(writer, github):
    writer.start(boards=ZEBRA + APPLE)
    writer.token.unlink()
    writer.service.step()
    writer.token.write_text(GITHUB)
    github.refuse = {"repositoryOwner": LIMIT}
    tick(writer, minutes=1)
    assert health(writer) == fails("no board can be read")


def test_15_a_first_look_that_meets_a_long_limit(writer, github):
    writer.start(boards=ZEBRA + APPLE)
    github.refuse = {"repositoryOwner": LIMIT}
    limited(github, Retry_After="3000")
    writer.service.step()
    writer.after(minutes=14, seconds=59)
    assert health(writer) == WELL
    writer.after(seconds=1)
    assert health(writer) == fails("standing still")


def test_13_a_board_the_guard_stopped_can_become_unreadable(writer, github):
    fill(github, 10)
    writer.send()
    github.refuse = {"repositoryOwner": "Bad gateway"}
    tick(writer, minutes=1)
    assert health(writer) == fails("no board can be read")


def test_06_after_a_gap_a_whole_hour_counts(writer, github):
    fill(github, 10)
    writer.send(card("new"))
    writer.after(minutes=29)
    writer.send(card("new"))
    wrong_for(writer, 59, card("new"))
    assert untouched(github)
    wrong_for(writer, 1, card("new"))
    assert ("alpha / new", "Ready") in statuses(github)


def test_06_each_board_has_its_own_hour(writer, github, monkeypatch):
    two_boards(writer, github, monkeypatch)
    fill(github, 10)
    writer.send(card("new"))
    wrong_for(writer, 60, card("new"))
    assert ("alpha / new", "Ready") in statuses(github)


@pytest.mark.parametrize("wrong", [timedelta(0), HOUR, -HOUR])
@pytest.mark.parametrize("seconds", [50, 60])
def test_18_a_report_held_up_does_not_block_the_next(writer, wrong, seconds):
    writer.after(minutes=1)
    made = writer.now + wrong
    writer.after(seconds=seconds)
    assert writer.report(read_at=made, sent_at=made)[0] == 200
    writer.after(seconds=5)
    late = made + timedelta(seconds=5)
    assert writer.report(read_at=late, sent_at=writer.now + wrong)[0] == 200


def test_18_a_clock_put_right_at_once_blocks_nothing(writer):
    assert writer.report(sent_at=writer.now + HOUR)[0] == 200
    assert writer.report()[0] == 200


def test_04_busy_issues_count_behind_one_that_rests(writer, github):
    github.issue_card("sh4i-yurei/engine#99", "Ready")
    issues(github, 10, "In progress")
    writer.send()
    assert untouched(github)


def test_14_a_look_says_everything_that_is_wrong(writer, github, capsys):
    github.public, github.can_update = True, False
    writer.service.step()
    said = "it is public, board-bot can't change it"
    assert capsys.readouterr().out == f"Zebra: can't be written: {said}\n"


def test_08_an_empty_line_in_an_answer_is_part_of_it(writer, github, monkeypatch):
    answer = FakeGitHub.run

    def spaced(self, args, **options):
        done = answer(self, args, **options)
        head, _, text = done.stdout.partition("\n\n")
        return subprocess.CompletedProcess(args, 0, f"{head}\n\n{{\n\n{text[1:]}", "")

    monkeypatch.setattr(FakeGitHub, "run", spaced)
    writer.send(card())
    assert statuses(github) == [("alpha / one", "Ready")]
