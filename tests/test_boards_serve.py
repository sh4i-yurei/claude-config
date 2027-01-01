"""What the board writer's service answers, and what it does to a board."""

import copy
import hashlib
import http.client
import importlib
import json
import os
import runpy
import signal
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fixtures.github_board.fake_github import BOT, FakeGitHub
from test_board_report import REPORT
from test_board_write import NO_ROWS, body

WORKFLOW = Path(__file__).resolve().parents[1] / "tools/workflow"
FIXTURES = Path(__file__).parent / "fixtures/board_reports"
PROGRAM = WORKFLOW / "boards_serve.py"
START = datetime(2026, 12, 30, 12, tzinfo=timezone.utc)
TOKEN = "sender-secret"
GITHUB = "github-secret"
HOST = "boards.example.ts.net"
ZEBRA = """
[[boards]]
name = "Zebra"
owner = "sh4i-yurei"
number = 1
repositories = ["sh4i-yurei/engine"]
"""


def text_of(folder, **changes):
    """Return a settings file's text, with fields changed or, given None, left out."""
    boards = changes.pop("boards", ZEBRA)
    fields = {
        "listen": "127.0.0.1",
        "port": 1,
        "host": HOST,
        "github_token_file": str(folder / "token"),
        "sender_token_sha256": hashlib.sha256(TOKEN.encode()).hexdigest(),
        "bot": BOT,
        **changes,
    }
    lines = [f"{k} = {json.dumps(v)}\n" for k, v in fields.items() if v is not None]
    return "".join(lines) + boards


def card(item="one", status="Ready", board="Zebra", **changes):
    return {
        "status": status,
        "project": "alpha",
        "item": item,
        "name": f"alpha / {item}",
        "kind": "draft",
        "detail": "",
        "summary": f"Summary of {item}",
        "asks": [],
        "board": board,
        "due": True,
        "issue": None,
        **changes,
    }


@pytest.fixture
def github(monkeypatch):
    fake = FakeGitHub()
    fake.options = []
    real = subprocess.run

    def run(args, **options):
        if args[0] != "gh":
            return real(args, **options)
        fake.options.append(options)
        return fake.run(args, **options)

    monkeypatch.setattr(subprocess, "run", run)
    return fake


@pytest.fixture
def program(monkeypatch):
    assert PROGRAM.exists(), "there is no boards_serve.py"
    # The programs import each other by their bare names. Giving them the package's modules
    # lets a mutation run credit these tests with the code they exercise.
    monkeypatch.syspath_prepend(str(WORKFLOW))
    for name in (
        "config",
        "issue",
        "board_report",
        "board_write",
        "boards_serve",
    ):
        monkeypatch.delitem(sys.modules, f"tools.workflow.{name}", raising=False)
        module = importlib.import_module(f"tools.workflow.{name}")
        monkeypatch.setitem(sys.modules, name, module)
    return module


class Writer:
    """The service under a clock that only the test moves."""

    def __init__(self, program, folder):
        self.now = START
        self.waited = []
        self.token = folder / "token"
        self.token.write_text(GITHUB + "\n")
        self.file = folder / "settings.toml"
        self.program = program
        self.server = None
        self.start()

    def close(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()

    def start(self, **changes):
        self.close()
        self.file.write_text(text_of(self.file.parent, **changes))
        settings = self.program.load_settings(self.file)
        settings = type(settings)(**{**vars(settings), "port": 0})
        self.service, self.server = self.program.serve(settings, lambda: self.now)
        self.port = self.server.server_port
        threading.Thread(
            target=self.server.serve_forever, args=(0.01,), daemon=True
        ).start()

    def ask(self, path="/v1/report", body=b"", method="POST", **headers):
        line = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {
            "Host": HOST,
            "Authorization": f"Bearer {TOKEN}",
            **{k.replace("_", "-"): v for k, v in headers.items()},
        }
        headers = {name: value for name, value in headers.items() if value is not None}
        line.request(method, path, body, headers)
        answer = line.getresponse()
        return answer.status, json.loads(answer.read())

    def report(self, *cards, held=(), endings=(), read_at=None, sent_at=None, filed=()):
        """Send a reading; both its times are the sender's, `sent_at` in place of now."""
        sent_at = sent_at or self.now
        reading = {
            "read_at": (read_at or sent_at).isoformat(),
            "cards": list(cards),
            "held": list(held),
            "endings": [
                {"project": "alpha", "item": item, "ended": ended}
                for item, ended in endings
            ],
        }
        report = {
            "version": 1,
            "sent_at": sent_at.isoformat(),
            "reading": reading,
            "moves_filed": list(filed),
        }
        return self.ask(body=json.dumps(report))

    def alive(self):
        report = {
            "version": 1,
            "sent_at": self.now.isoformat(),
            "reading": None,
            "moves_filed": [],
        }
        return self.ask(body=json.dumps(report))

    def after(self, **time):
        self.now += timedelta(**time)

    def send(self, *cards, **options):
        """Report the cards a minute later and let the service do its run."""
        self.after(minutes=1)
        code, _ = self.report(*cards, **options)
        assert code == 200
        self.service.step()

    def wanted(self):
        return [each["item"] for each in self.alive()[1]["endings_wanted"]]

    def problems(self):
        return [
            (each["board"], each["card"], each["reason"])
            for each in self.alive()[1]["problems"]
        ]


@pytest.fixture
def writer(program, github, tmp_path, monkeypatch):
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    writer = Writer(program, tmp_path)
    yield writer
    writer.close()


def statuses(github):
    return [(name, status) for status, name, _, _ in github.cards()]


# Who may report, and what


@pytest.mark.parametrize(
    "token",
    [
        None,
        "",
        "Bearer",
        "Bearer ",
        "Bearer wrong",
        f"Basic {TOKEN}",
        TOKEN,
        "Bearer \u00e9",
    ],
)
def test_04_a_report_without_the_right_token_changes_nothing(
    writer, github, token, capsys
):
    sent = json.dumps(REPORT)
    if token == "Bearer \u00e9":
        token = token.encode("latin-1")
    assert writer.ask(body=sent, Authorization=token) == (401, {"error": "token"})
    writer.service.step()

    assert github.mutations == []
    assert capsys.readouterr().out == "request refused: 401 token\n"


@pytest.mark.parametrize(
    ("headers", "said"),
    [
        ({"Host": "other.example"}, "host"),
        ({"Host": f"{HOST}:80"}, "host"),
        ({"Origin": f"https://{HOST}"}, "origin"),
        ({"Origin": ""}, "origin"),
    ],
)
def test_04_a_report_a_browser_could_send_is_refused(writer, headers, said):
    assert writer.ask(body=json.dumps(REPORT), **headers) == (403, {"error": said})


def test_04_the_host_name_counts_in_any_letters(writer):
    assert writer.ask(body=json.dumps(REPORT), Host=HOST.upper())[0] == 200


def test_05_a_body_that_is_too_long_is_refused_before_it_is_read(writer):
    assert writer.ask(body=b"{", Content_Length="5000001") == (
        413,
        {"error": "too large"},
    )
    longest = (FIXTURES / "alive.json").read_text().ljust(5_000_000)
    assert writer.ask(body=longest)[0] == 200


def test_05_a_caller_that_stops_sending_is_cut_off(program, writer):
    settings = writer.service.settings
    _, server = program.serve(settings, patience=0.1)
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    with socket.create_connection(("127.0.0.1", server.server_port), 5) as line:
        line.sendall(b"POST /v1/report HTTP/1.0\r\nContent-Length: 9\r\n\r\n{")
        assert line.recv(100) == b""
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize("length", ["-1", "many", ""])
def test_05_a_body_needs_a_length(writer, length):
    assert writer.ask(Content_Length=length) == (400, {"error": "Content-Length"})


@pytest.mark.parametrize(
    ("method", "path"),
    [("POST", "/"), ("POST", "/v1/report/"), ("GET", "/v1/report"), ("GET", "/")],
)
def test_05_nothing_else_is_there(writer, method, path):
    assert writer.ask(path, method=method) == (404, {"error": "not found"})


def test_06_a_bad_report_names_its_field_and_changes_nothing(writer, github):
    writer.send(card())
    bad = copy.deepcopy(REPORT)
    bad["reading"]["cards"][0]["due"] = "yes"
    writer.after(minutes=1)

    assert writer.ask(body=json.dumps(bad)) == (
        400,
        {"error": "reading.cards[0].due"},
    )
    writer.service.step()
    assert statuses(github) == [("alpha / one", "Ready")]


def test_06_another_version_is_told_which_one_is_wanted(writer):
    assert writer.ask(body=b'{"version": 2}') == (
        409,
        {"error": "protocol", "wants": 1},
    )


def test_07_an_older_reading_is_refused_and_the_same_one_is_a_sign_of_life(
    writer, github
):
    writer.send(card(status="In progress"))
    seconds = timedelta(seconds=1)

    assert writer.report(card(), read_at=writer.now - seconds) == (
        409,
        {"error": "older"},
    )
    assert writer.report(card(), read_at=writer.now)[0] == 200
    writer.after(minutes=1)
    writer.service.step()
    assert statuses(github) == [("alpha / one", "In progress")]


def test_07_a_reading_made_after_it_was_sent_is_refused(writer):
    late = writer.now + timedelta(seconds=1)
    assert writer.report(read_at=late, sent_at=writer.now) == (
        400,
        {"error": "reading.read_at"},
    )
    assert writer.report(read_at=writer.now, sent_at=writer.now)[0] == 200


def test_08_a_report_is_answered_while_github_hangs(writer, github, monkeypatch):
    asked, go_on = threading.Event(), threading.Event()
    answer = type(github).run

    def hangs(self, args, **options):
        asked.set()
        go_on.wait(10)
        return answer(self, args, **options)

    monkeypatch.setattr(type(github), "run", hangs)
    writer.report(card())
    writer.after(seconds=10)
    run = threading.Thread(target=writer.service.step)
    run.start()
    assert asked.wait(5)
    writer.after(seconds=1)
    before = time.monotonic()
    assert writer.report(card(status="In progress"))[0] == 200
    assert writer.report(card(), read_at=START)[0] == 409
    assert time.monotonic() - before < 1
    go_on.set()
    run.join(10)

    assert statuses(github) == [("alpha / one", "Ready")]
    writer.after(seconds=10)
    writer.service.step()
    assert statuses(github) == [("alpha / one", "In progress")]


# When it writes


def test_09_one_report_after_a_start_is_enough_for_a_full_run(writer, github):
    github.issue("sh4i-yurei/engine#7")
    assert writer.ask(body=json.dumps(REPORT))[0] == 200
    # Before that, GitHub may not list a card that the service made just before its restart.
    writer.after(seconds=9)
    writer.service.step()
    assert github.mutations == []
    writer.after(seconds=1)
    writer.service.step()

    assert github.cards() == [
        ("Waiting on me", "alpha / one", "Red or blue?", None),
        ("In progress", "sh4i-yurei/engine#7", None, None),
        ("Waiting on me", "Whose is this?", "Whose is this?", None),
    ]


def test_09_nothing_is_written_before_the_first_reading(writer, github):
    github.draft(body("alpha / one", "Ready"), "Ready")
    writer.alive()
    writer.service.step()
    assert github.mutations == []


def test_10_the_board_is_read_again_after_a_minute(writer, github):
    writer.send(card())
    github.items[0]["content"]["body"] = body("alpha / one", "Ready", "Scribbled")
    writer.alive()
    writer.after(seconds=59)
    writer.service.step()
    assert "Scribbled" in github.items[0]["content"]["body"]
    writer.after(seconds=1)
    writer.service.step()

    assert "Summary of one" in github.items[0]["content"]["body"]


def test_10_a_newer_reading_waits_ten_seconds_for_github_to_catch_up(writer, github):
    writer.send(card())
    writer.after(seconds=9)
    writer.report(card(status="In progress"))
    writer.service.step()
    assert statuses(github) == [("alpha / one", "Ready")]
    writer.after(seconds=1)
    writer.service.step()

    assert statuses(github) == [("alpha / one", "In progress")]


def test_10_the_ten_seconds_count_from_the_end_of_a_run(writer, github, monkeypatch):
    monkeypatch.setattr("time.sleep", lambda seconds: writer.after(seconds=30))
    writer.send(card())
    took = writer.now
    writer.report(card(status="In progress"))
    writer.service.step()
    assert statuses(github) == [("alpha / one", "Ready")]

    writer.now = took + timedelta(seconds=10)
    writer.service.step()
    assert statuses(github) == [("alpha / one", "In progress")]


@pytest.mark.parametrize(("seconds", "written"), [(1199, True), (1200, False)])
def test_11_a_list_of_twenty_minutes_is_never_written(writer, github, seconds, written):
    writer.send(card())
    github.items.clear()
    writer.after(seconds=seconds)
    writer.alive()
    writer.service.step()
    assert bool(github.items) == written


def slowly(writer, monkeypatch, **time):
    """Let every request to GitHub take this long, and note how old the list was."""
    answer, ages = FakeGitHub.run, []

    def run(self, args, **options):
        ages.append(writer.now - START - timedelta(minutes=1))
        writer.after(**time)
        return answer(self, args, **options)

    monkeypatch.setattr(FakeGitHub, "run", run)
    return ages


def test_11_a_run_stops_when_its_list_has_become_old(writer, github, monkeypatch):
    ages = slowly(writer, monkeypatch, minutes=2)
    real = writer.service.too_old

    def kept_alive(reading):
        writer.service.reported = writer.now
        return real(reading)

    monkeypatch.setattr(writer.service, "too_old", kept_alive)
    writer.send(*[card(f"n{number}") for number in range(10)])

    # A card that was begun is finished, which takes three more requests here.
    assert timedelta(minutes=18) <= max(ages) < timedelta(minutes=28)
    assert set(github.records()) == {("Ready", "Ready")}
    assert 0 < len(github.items) < 10


def test_11_a_run_stops_when_its_sender_has_gone_quiet(writer, github, monkeypatch):
    ages = slowly(writer, monkeypatch, minutes=1)
    writer.send(*[card(f"n{number}") for number in range(10)])

    assert timedelta(minutes=9) <= max(ages) < timedelta(minutes=14)
    assert set(github.records()) == {("Ready", "Ready")}


def test_11_what_failed_in_a_run_that_was_cut_short_is_still_a_problem(
    writer, github, monkeypatch
):
    with monkeypatch.context() as patch:
        slowly(writer, patch, minutes=6)
        github.refuse = {"alpha / one": "No thanks"}
        writer.send(card(), card("two"), card("three"))
    assert github.items == []
    writer.after(minutes=15)
    assert writer.problems() == [("Zebra", "alpha / one (draft)", "No thanks")]


def test_11_a_card_written_in_a_run_that_was_cut_short_is_no_problem(
    writer, github, monkeypatch
):
    github.refuse = {"alpha / one": "No thanks", "alpha / two": "No thanks"}
    writer.send(card(), card("two"))
    writer.after(minutes=15)
    github.refuse = {}
    slowly(writer, monkeypatch, minutes=2)
    writer.send(card(), card("two"))

    assert statuses(github) == [("alpha / one", "Ready")]
    assert writer.problems() == [("Zebra", "alpha / two (draft)", "No thanks")]


@pytest.mark.parametrize(("seconds", "written"), [(599, True), (600, False)])
def test_11_a_sender_quiet_for_ten_minutes_stops_the_writing(
    writer, github, seconds, written
):
    writer.send(card())
    github.items.clear()
    writer.after(seconds=seconds)
    writer.service.step()
    assert bool(github.items) == written


# What it may write


def test_12_a_card_for_an_unknown_board_or_repository_is_left_out(writer, github):
    github.issue_card("sh4i-yurei/engine#7", "Blocked")
    github.draft(body("alpha / two", "Ready"), "Ready", title="alpha / two")
    before = github.cards()
    lost = [
        card("two", board="Apple"),
        card("three", issue=["other", 7], kind="other#7"),
        card("four", issue=["engine", 7], kind="engine#7", board="Apple"),
    ]
    writer.send(card(), *lost)

    assert github.cards()[:2] == before
    assert statuses(github)[2:] == [("alpha / one", "Ready")]
    assert "Apple" not in json.dumps(github.requests)
    for _ in range(3):
        writer.after(minutes=5)
        writer.report(card(), *lost)
    assert writer.problems() == [
        ("Apple", "alpha / four", "the board isn't in the settings"),
        ("Apple", "alpha / two", "the board isn't in the settings"),
        ("Zebra", "alpha / three", "repository other isn't in the settings"),
        ("Zebra", "alpha / two", "it has a row that isn't placed"),
        ("Zebra", "engine#7", "it has a row that isn't placed"),
    ]


def test_13_a_moved_card_is_left_alone_and_is_no_problem(writer, github):
    writer.send(card(status="In progress"))
    github.items[0]["values"]["Status"] = "Done"
    for _ in range(4):
        writer.after(minutes=4)
        writer.send(card(status="In progress"))

    assert statuses(github) == [("alpha / one", "Done")]
    assert writer.problems() == []


# Finished work


def test_14_a_card_waits_for_how_its_work_ended(writer, github):
    writer.send(card())
    before = github.items[0]["content"]["body"]
    writer.send()
    assert github.items[0]["content"]["body"] == before
    assert statuses(github) == [("alpha / one", "Ready")]
    assert writer.wanted() == ["one"]
    writer.send(endings=[("one", "finished")])

    assert github.cards() == [("Done", "alpha / one", None, None)]
    assert github.items[0]["content"]["body"] == body("alpha / one", "Done", NO_ROWS)
    writer.send()
    assert writer.wanted() == []


def test_14_dropped_work_says_so(writer, github):
    writer.send(card())
    writer.send(endings=[("one", "dropped")])
    assert github.cards() == [("Done", "alpha / one", None, "Dropped")]


def test_14_held_work_stays_and_is_asked_for_again(writer, github):
    writer.send(card())
    writer.send(endings=[("one", "held")])
    assert statuses(github) == [("alpha / one", "Ready")]
    assert writer.wanted() == ["one"]
    writer.after(minutes=15)
    assert writer.problems() == [
        ("Zebra", "alpha / one", "it has a row that isn't placed")
    ]


@pytest.mark.parametrize("part", ["option-Done", '"body"'])
def test_14_a_finish_that_fails_is_tried_again_and_becomes_a_problem(
    writer, github, part
):
    writer.send(card())
    github.refuse = {part: "No thanks"}
    for minute in range(17):
        asked = writer.wanted()
        writer.send(endings=[(item, "finished") for item in asked])
        assert minute == 0 or asked == ["one"]
    assert writer.problems() == [
        ("Zebra", "", "the title is late"),
        ("Zebra", "alpha / one (draft)", "No thanks"),
    ]

    github.refuse = {}
    writer.send(endings=[("one", "finished")])
    assert github.cards() == [("Done", "alpha / one", None, None)]
    writer.send()
    assert (writer.wanted(), writer.problems()) == ([], [])


def test_15_work_that_is_open_again_is_not_finished(writer, github):
    writer.send(card())
    writer.send()
    writer.send(card(status="Blocked"), endings=[("one", "finished")])

    assert statuses(github) == [("alpha / one", "Blocked")]
    assert writer.wanted() == []


def test_15_an_ending_counts_only_with_the_reading_it_came_with(writer, github):
    writer.send(card())
    writer.send(card(), endings=[("one", "finished")])
    writer.send()
    assert statuses(github) == [("alpha / one", "Ready")]
    assert writer.wanted() == ["one"]


# When something fails


def test_16_a_problem_is_named_once_it_has_lasted_a_quarter_of_an_hour(writer, github):
    github.refuse = {"alpha / one": "No thanks"}
    writer.send(card(), card("two"))
    writer.after(minutes=14, seconds=59)
    writer.report(card(), card("two"))
    writer.service.step()
    assert writer.problems() == []
    writer.after(seconds=1)
    assert writer.problems() == [("Zebra", "alpha / one (draft)", "No thanks")]
    assert statuses(github) == [("alpha / two", "Ready")]

    github.refuse = {}
    writer.send(card(), card("two"))
    assert writer.problems() == []


def test_16_a_problem_that_came_back_starts_its_time_again(writer, github):
    github.refuse = {"alpha / one": "No thanks"}
    writer.send(card())
    github.refuse = {}
    writer.send()
    github.refuse = {"alpha / one": "No thanks"}
    writer.after(minutes=14)
    writer.send(card())
    writer.after(minutes=14)
    assert writer.problems() == []


def test_17_a_board_that_cannot_be_read_keeps_its_earlier_problems(
    writer, github, capsys
):
    github.refuse = {"alpha / one": "No thanks"}
    writer.send(card())
    writer.send()
    writer.send(card())
    github.refuse = {"repositoryOwner": "Bad gateway"}
    for _ in range(4):
        writer.after(minutes=4)
        writer.send(card())

    assert writer.problems() == [
        ("Zebra", "", "the title is late"),
        ("Zebra", "", "Bad gateway"),
        ("Zebra", "alpha / one (draft)", "No thanks"),
    ]
    assert "Zebra: not written: Bad gateway\n" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"public": True}, "Zebra can't be written: it is public"),
        ({"login": "someone"}, f"the GitHub account is someone, not {BOT}"),
        ({"can_update": False}, f"Zebra can't be written: {BOT} can't change it"),
        ({"text_fields": {}}, "Zebra can't be written: no text field Asks, "),
    ],
)
def test_18_a_board_that_may_not_be_written_is_not(
    writer, github, capsys, change, reason
):
    for name, value in change.items():
        setattr(github, name, value)
    writer.send(card())
    assert github.mutations == []
    assert f"Zebra: not written: {reason}" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        (None, "the GitHub token can't be read"),
        (" \n", "the GitHub token file is empty"),
    ],
)
def test_19_a_token_that_comes_later_needs_no_restart(
    writer, github, capsys, text, reason
):
    writer.token.unlink()
    if text:
        writer.token.write_text(text)
    writer.send(card())
    assert github.requests == []
    assert capsys.readouterr().out == f"Zebra: not written: {reason}\n"
    writer.token.write_text("a-newer-one")
    writer.send(card())

    assert statuses(github) == [("alpha / one", "Ready")]
    assert {each["env"]["GH_TOKEN"] for each in github.options} == {"a-newer-one"}
    github.options.clear()
    writer.token.write_text("a-third")
    writer.send(card())
    assert {each["env"]["GH_TOKEN"] for each in github.options} == {"a-third"}


def test_19_the_token_reaches_gh_only_in_its_environment(writer, github, capsys):
    github.refuse = {"alpha / two": "No thanks"}
    writer.send(card(), card("two"))
    writer.ask(body=b"{", Authorization="Bearer wrong")
    writer.ask(body=b"{")
    out = capsys.readouterr()

    assert out.err == ""
    assert out.out == (
        "Zebra: 1 changed, 1 failed; Ready: alpha / two (draft): No thanks\n"
        "request refused: 401 token\n"
        "request refused: 400 report\n"
    )
    assert GITHUB not in json.dumps(github.requests)
    assert os.environ.get("GH_TOKEN") != GITHUB
    assert {each["env"]["GH_TOKEN"] for each in github.options} == {GITHUB}
    assert {each["env"]["PATH"] for each in github.options} == {os.environ["PATH"]}


def test_20_gh_is_stopped_when_it_gives_no_answer(writer, github, monkeypatch, capsys):
    def never(args, **options):
        raise subprocess.TimeoutExpired(args, options["timeout"])

    monkeypatch.setattr(subprocess, "run", never)
    writer.send(card())
    assert (
        capsys.readouterr().out
        == "Zebra: not written: gh gave no answer within 20 seconds\n"
    )


def test_20_every_request_of_a_run_has_the_limit(writer, github):
    for number in range(101):
        github.draft("Somebody's own", title=f"Note {number}", creator="someone")
    github.issue("sh4i-yurei/engine#7")
    github.draft(body("alpha / one", "Ready"), "Ready", title="alpha / one")
    changes = [
        card(status="Blocked"),
        card("two"),
        card("three", issue=["engine", 7], kind="engine#7"),
    ]
    writer.send(*changes)

    kinds = [set(each) for each in github.requests]
    assert {"owner", "number", "after"} in kinds
    assert {"url"} in kinds
    assert {"item"} in kinds
    assert {"board", "title", "body"} in kinds
    assert {"board", "content"} in kinds
    assert len(github.mutations) == 11
    assert [each["timeout"] for each in github.options] == [20] * len(kinds)


def test_20_an_answer_that_is_no_json_shows_nothing_of_the_card(
    writer, monkeypatch, capsys, github
):
    answer = FakeGitHub.run

    def garbled(self, args, **options):
        done = answer(self, args, **options)
        if self.mutations:
            done.stdout = "<html>"
        return done

    monkeypatch.setattr(FakeGitHub, "run", garbled)
    writer.send(card(asks=["Red or blue?"]))
    said = "gh returned invalid JSON for api graphql"
    assert capsys.readouterr().out == (
        f"Zebra: 0 changed, 1 failed; Ready: alpha / one (draft): {said}\n"
    )


@pytest.mark.parametrize("part", ["repositoryOwner", '"title": "alpha / one"'])
def test_21_after_a_rate_limit_nothing_is_sent_for_a_minute(writer, github, part):
    github.refuse = {part: "API rate limit exceeded"}
    writer.send(card(), card("two"))
    github.refuse = {}
    sent = len(github.requests)
    writer.after(seconds=59)
    writer.report(card(), card("two"))
    writer.service.step()
    assert len(github.requests) == sent
    writer.after(seconds=1)
    writer.service.step()

    assert statuses(github) == [("alpha / one", "Ready"), ("alpha / two", "Ready")]


def test_22_a_fault_in_a_run_does_not_end_the_service(
    writer, github, monkeypatch, capsys
):
    with monkeypatch.context() as patch:
        patch.setattr(subprocess, "run", lambda args, **options: 1 / 0)
        writer.send(card())
    assert (
        capsys.readouterr().out
        == "Zebra: not written: the run failed: ZeroDivisionError\n"
    )
    writer.send(card())
    assert statuses(github) == [("alpha / one", "Ready")]


def test_22_a_fault_outside_the_boards_does_not_end_the_service_either(
    program, writer, github, monkeypatch, capsys
):
    with monkeypatch.context() as patch:
        patch.setattr(program.Service, "misplaced", lambda *_: 1 / 0)
        writer.send(card())
    assert capsys.readouterr().out == "the run failed: ZeroDivisionError\n"
    writer.send(card())
    assert statuses(github) == [("alpha / one", "Ready")]


APPLE = ZEBRA.replace("Zebra", "Apple").replace("number = 1", "number = 2")


def test_23_one_board_that_fails_does_not_stop_the_next(writer, github, capsys):
    writer.start(boards=APPLE + ZEBRA)
    writer.send(card("two", board="Apple"), card())

    assert statuses(github) == [("alpha / one", "Ready")]
    out = capsys.readouterr().out
    assert "Apple: not written: Could not resolve" in out
    assert out.endswith("Zebra: 1 changed, 0 failed\n")


def test_22_a_log_that_cannot_be_written_does_not_end_the_service(
    writer, github, monkeypatch
):
    class Closed:
        def write(self, text):
            raise BrokenPipeError

        flush = write

    monkeypatch.setattr(sys, "stdout", Closed())
    writer.send(card())
    writer.send(card(status="Blocked"))
    assert statuses(github) == [("alpha / one", "Blocked")]


def test_23_after_a_rate_limit_the_next_board_waits_too(writer, github):
    writer.start(boards=APPLE + ZEBRA)
    github.refuse = {"repositoryOwner": "API rate limit exceeded"}
    writer.send(card("two", board="Apple"), card())
    assert len(github.requests) == 1


def test_23_a_list_that_became_old_is_written_to_no_other_board(
    writer, github, monkeypatch
):
    writer.start(boards=APPLE + ZEBRA)
    slowly(writer, monkeypatch, minutes=10)
    writer.send(card("two", board="Apple"), card())
    assert len(github.requests) == 1


def test_23_a_stop_starts_no_other_board(writer, github, monkeypatch):
    writer.start(boards=APPLE + ZEBRA)
    answer = type(github).run

    def stops(self, args, **options):
        writer.service.stop.set()
        return answer(self, args, **options)

    monkeypatch.setattr(type(github), "run", stops)
    writer.send(card("two", board="Apple"), card())
    assert len(github.requests) == 1


# Starting and stopping


@pytest.mark.parametrize(
    ("changes", "said"),
    [
        ({"listen": None}, "listen: missing"),
        ({"host": ""}, "host: not usable"),
        ({"bot": 5}, "bot: not usable"),
        ({"colour": "red"}, "colour: unknown"),
        ({"port": "80"}, "port: not usable"),
        ({"port": 0}, "port: not usable"),
        ({"port": 65536}, "port: not usable"),
        ({"port": True}, "port: not usable"),
        ({"sender_token_sha256": TOKEN}, "sender_token_sha256: not usable"),
        (
            {"sender_token_sha256": hashlib.sha256(b"").hexdigest()},
            "sender_token_sha256: not usable",
        ),
        ({"sender_token_sha256": 5}, "sender_token_sha256: not usable"),
        ({"boards": ""}, "boards: missing"),
        ({"boards": "boards = []"}, "boards: not usable"),
        ({"boards": "boards = [5]"}, "boards[0].: not a table"),
        (
            {"boards": ZEBRA.replace("number = 1", "")},
            "boards[0].number: missing",
        ),
        (
            {"boards": ZEBRA.replace("number = 1", "number = 0")},
            "boards[0].number: not usable",
        ),
        (
            {"boards": ZEBRA.replace("sh4i-yurei/engine", "engine")},
            "boards[0].repositories: not usable",
        ),
        (
            {"boards": ZEBRA.replace('["', '["other/engine", "')},
            "boards[0].repositories: not usable",
        ),
        ({"boards": ZEBRA + ZEBRA}, "boards[1].name: the board is named twice"),
        (
            {"boards": APPLE + ZEBRA + ZEBRA.replace("Zebra", "Third")},
            "boards[2].name: the board is named twice",
        ),
    ],
)
def test_24_settings_that_cannot_be_used_stop_it_with_one_line(
    program, tmp_path, capsys, changes, said
):
    file = tmp_path / "settings.toml"
    file.write_text(text_of(tmp_path, **changes))
    assert program.main(["--settings", str(file)]) == 2
    out = capsys.readouterr()
    assert (out.out, out.err) == ("", f"boards_serve: {said}\n")


@pytest.mark.parametrize("text", [None, "listen =", b"\xff"])
def test_24_a_settings_file_that_cannot_be_read_stops_it(
    program, tmp_path, capsys, text
):
    file = tmp_path / "settings.toml"
    if text:
        file.write_bytes(text if isinstance(text, bytes) else text.encode())
    assert program.main(["--settings", str(file)]) == 2
    said = capsys.readouterr().err
    assert said.startswith(f"boards_serve: {file}: ")
    assert said.count("\n") == 1


def test_24_a_port_that_is_taken_stops_it(program, writer, tmp_path, capsys):
    file = tmp_path / "taken.toml"
    file.write_text(text_of(tmp_path, port=writer.port))
    assert program.main(["--settings", str(file)]) == 1
    assert capsys.readouterr().err.startswith("boards_serve: can't listen: ")


def free_port():
    with socket.create_server(("127.0.0.1", 0)) as taken:
        return taken.getsockname()[1]


@pytest.fixture
def signals():
    """Fail the test, and not the whole run, when the program doesn't take its signals."""

    def missed(number, frame):
        raise AssertionError("the program doesn't take this signal")

    names = (signal.SIGTERM, signal.SIGINT)
    before = [signal.signal(name, missed) for name in names]
    yield
    for name, handler in zip(names, before, strict=True):
        signal.signal(name, handler)


@pytest.mark.parametrize("name", ["SIGTERM", "SIGINT"])
def test_25_a_stop_finishes_the_card_and_starts_no_other(
    program, github, tmp_path, monkeypatch, signals, name
):
    """The whole program runs here; a thread plays the sender and then stops it."""
    port = free_port()
    (tmp_path / "token").write_text(GITHUB)
    file = tmp_path / "settings.toml"
    file.write_text(text_of(tmp_path, port=port))
    nap = time.sleep
    monkeypatch.setattr("time.sleep", lambda seconds: nap(min(seconds, 0.01)))
    monkeypatch.setattr(program, "REST", timedelta(0))
    answer = type(github).run

    def stops(self, args, **options):
        done = answer(self, args, **options)
        if len(self.mutations) == 2 and not self.events.count("stop"):
            self.events.append("stop")
            os.kill(os.getpid(), getattr(signal, name))
            nap(0.2)
        return done

    monkeypatch.setattr(type(github), "run", stops)
    reading = {
        "read_at": START.isoformat(),
        "cards": [card(), card("two")],
        "held": [],
        "endings": [],
    }
    report = {
        "version": 1,
        "sent_at": START.isoformat(),
        "reading": reading,
        "moves_filed": [],
    }

    def sender():
        for _ in range(100):
            line = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                line.request(
                    "POST",
                    "/v1/report",
                    json.dumps(report),
                    {"Host": HOST, "Authorization": f"Bearer {TOKEN}"},
                )
                if line.getresponse().status != 200:
                    # Nothing will be written, so nothing else would end the program.
                    os.kill(os.getpid(), signal.SIGTERM)
                return
            except ConnectionError:
                nap(0.05)

    threading.Thread(target=sender, daemon=True).start()
    assert program.main(["--settings", str(file)]) == 0

    assert github.records() == [("Ready", "Ready")]


def test_25_a_card_that_cannot_be_finished_in_time_is_said(
    program, github, tmp_path, monkeypatch, signals, capsys
):
    (tmp_path / "token").write_text(GITHUB)
    file = tmp_path / "settings.toml"
    file.write_text(text_of(tmp_path, port=free_port()))
    monkeypatch.setattr(program, "STOP_SECONDS", 0.05)
    go_on = threading.Event()

    def stuck(self):
        self.stop.set()
        go_on.wait(5)

    monkeypatch.setattr(program.Service, "work", stuck)
    before = set(threading.enumerate())
    assert program.main(["--settings", str(file)]) == 1
    assert all(thread.daemon for thread in set(threading.enumerate()) - before)
    go_on.set()
    assert capsys.readouterr().err == "boards_serve: stopped before the run had ended\n"


def test_25_it_runs_as_a_program_in_this_process(monkeypatch, capsys):
    monkeypatch.syspath_prepend(str(WORKFLOW))
    monkeypatch.setattr(sys, "argv", ["boards_serve.py", "--settings", "/nowhere"])
    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(str(PROGRAM), run_name="__main__")
    assert stopped.value.code == 2
    assert capsys.readouterr().err.startswith("boards_serve: /nowhere: ")


def test_25_it_runs_as_a_program():
    done = subprocess.run(
        [sys.executable, str(PROGRAM), "--settings", "/nowhere"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert (done.returncode, done.stdout) == (2, "")
    assert done.stderr.startswith("boards_serve: /nowhere: ")


# What the log and a fault may show


def test_02_a_field_name_cannot_add_a_line_to_the_log(writer, capsys):
    sent = json.dumps(
        {
            "version": 1,
            "sent_at": START.isoformat(),
            "reading": None,
            "moves_filed": [],
            "x\nZebra: 9 changed": 1,
        }
    )

    assert writer.ask(body=sent) == (400, {"error": "x\nZebra: 9 changed"})
    assert capsys.readouterr().out == "request refused: 400 x?Zebra: 9 changed\n"


def test_21_a_card_not_tried_after_a_rate_limit_keeps_its_problem(writer, github):
    github.refuse = {"alpha / one": "No thanks", "alpha / two": "No thanks"}
    writer.send(card(), card("two"))
    writer.after(minutes=15)
    github.refuse = {"alpha / one": "API rate limit exceeded"}
    writer.send(card(), card("two"))

    assert writer.problems() == [
        ("Zebra", "alpha / one (draft)", "API rate limit exceeded"),
        ("Zebra", "alpha / two (draft)", "No thanks"),
    ]


def test_22_a_fault_in_a_request_is_one_line_and_the_next_is_answered(
    program, writer, monkeypatch, capsys
):
    with monkeypatch.context() as patch:
        patch.setattr(program.Service, "take", lambda *_: 1 / 0)
        with pytest.raises((http.client.HTTPException, ConnectionError)):
            writer.alive()

    assert writer.alive()[0] == 200
    out = capsys.readouterr()
    assert (out.out, out.err) == ("a request failed: ZeroDivisionError\n", "")


def test_24_an_address_given_twice_in_other_letters_is_refused(
    program, tmp_path, capsys
):
    file = tmp_path / "settings.toml"
    other = ZEBRA.replace("Zebra", "Third").replace('"sh4i-yurei"', '"SH4I-Yurei"')
    file.write_text(text_of(tmp_path, boards=ZEBRA + other))

    assert program.main(["--settings", str(file)]) == 2
    said = "boards_serve: boards[1].name: the board is named twice\n"
    assert capsys.readouterr().err == said


def test_ci_two_distinct_repositories_are_accepted(program, tmp_path):
    file = tmp_path / "settings.toml"
    boards = ZEBRA.replace(
        '["sh4i-yurei/engine"]', '["sh4i-yurei/engine", "other/second"]'
    )
    file.write_text(text_of(tmp_path, boards=boards))
    assert program.load_settings(file).boards[0].repositories == (
        "sh4i-yurei/engine",
        "other/second",
    )


def test_ci_second_board_with_the_same_name_is_refused(program, tmp_path):
    file = tmp_path / "settings.toml"
    other = ZEBRA.replace("number = 1", "number = 2")
    file.write_text(text_of(tmp_path, boards=ZEBRA + other))
    with pytest.raises(program.SettingsError) as refused:
        program.load_settings(file)
    assert str(refused.value) == "boards[1].name: the board is named twice"


def test_ci_missing_settings_file_names_the_filesystem_error(program, tmp_path):
    with pytest.raises(program.SettingsError) as refused:
        program.load_settings(tmp_path / "absent.toml")
    assert "No such file or directory" in str(refused.value)


def test_ci_a_closed_log_stream_does_not_stop_a_run(
    program, writer, github, monkeypatch
):
    class Closed:
        def write(self, text):
            raise ValueError("closed")

        flush = write

    monkeypatch.setattr(sys, "stdout", Closed())
    program.log("listening on example")
    writer.send(card())
    assert statuses(github) == [("alpha / one", "Ready")]


def test_ci_listening_line_is_flushed_while_service_runs(
    program, tmp_path, monkeypatch, signals
):
    class Buffered:
        def __init__(self):
            self.pending = ""
            self.visible = ""

        def write(self, value):
            self.pending += value

        def flush(self):
            self.visible += self.pending
            self.pending = ""

    port = free_port()
    (tmp_path / "token").write_text(GITHUB)
    file = tmp_path / "settings.toml"
    file.write_text(text_of(tmp_path, port=port))
    stream = Buffered()
    monkeypatch.setattr(sys, "stdout", stream)
    service = []
    in_loop = threading.Event()
    observed = []
    real_serve = program.serve
    real_sleep = time.sleep

    def serve(*args, **kwargs):
        running, server = real_serve(*args, **kwargs)
        service.append(running)
        return running, server

    def sleep(seconds):
        if threading.current_thread() is threading.main_thread():
            in_loop.set()
        real_sleep(min(seconds, 0.01))

    def observe():
        entered = in_loop.wait(5)
        if service:
            observed.append((entered, stream.visible, service[0].stop.is_set()))
            service[0].stop.set()

    monkeypatch.setattr(program, "serve", serve)
    monkeypatch.setattr("time.sleep", sleep)
    observer = threading.Thread(target=observe, daemon=True)
    observer.start()
    assert program.main(["--settings", str(file)]) == 0
    observer.join(5)
    assert not observer.is_alive()
    assert observed == [(True, f"listening on 127.0.0.1:{port}\n", False)]


def test_ci_main_requires_settings_and_explains_it(program, capsys):
    with pytest.raises(SystemExit) as stopped:
        program.main([])
    assert stopped.value.code == 2
    assert "--settings" in capsys.readouterr().err

    with pytest.raises(SystemExit) as helped:
        program.main(["--help"])
    assert helped.value.code == 0
    help_text = capsys.readouterr().out
    assert (
        "Keep the allowed project boards like the cards that reports bring."
        in help_text
    )
    assert any(
        line.strip().endswith("the settings file") for line in help_text.splitlines()
    )


@pytest.mark.parametrize(
    ("method", "headers", "status", "error"),
    [
        ("GET", b"Host: boards.example.ts.net\r\n", 404, "not found"),
        ("POST", b"Host: boards.example.ts.net\r\n", 400, "Content-Length"),
        ("POST", b"Content-Length: 0\r\n", 403, "host"),
    ],
)
def test_ci_missing_wire_headers_get_the_documented_answer(
    writer, method, headers, status, error
):
    with socket.create_connection(("127.0.0.1", writer.port), 5) as line:
        line.sendall(f"{method} /v1/report HTTP/1.0\r\n".encode() + headers + b"\r\n")
        answer = http.client.HTTPResponse(line)
        answer.begin()
        assert answer.status == status
        assert json.loads(answer.read()) == {"error": error}


def test_ci_token_containing_a_space_is_accepted(writer):
    token = "two words"
    writer.start(sender_token_sha256=hashlib.sha256(token.encode()).hexdigest())
    assert (
        writer.ask(body=json.dumps(REPORT), Authorization=f"Bearer {token}")[0] == 200
    )


def test_ci_report_response_has_json_type_and_exact_length(writer):
    line = http.client.HTTPConnection("127.0.0.1", writer.port, timeout=5)
    line.request(
        "POST",
        "/v1/report",
        json.dumps(REPORT),
        {"Host": HOST, "Authorization": f"Bearer {TOKEN}"},
    )
    answer = line.getresponse()
    body = answer.read()
    assert answer.status == 200
    assert answer.getheader("Content-Type") == "application/json"
    assert int(answer.getheader("Content-Length")) == len(body)
    assert json.loads(body)["version"] == 1
    line.close()


def test_ci_no_first_reading_means_no_run(writer, github):
    writer.after(seconds=10)
    writer.service.step()
    assert github.mutations == []


def test_ci_answer_matches_the_wire_fixture(writer, github):
    fixture = Path(__file__).parent / "fixtures/board_reports/answer.json"
    for name in ("five", "three"):
        github.draft(body(f"alpha / {name}", "Ready"), "Ready", title=f"alpha / {name}")
    writer.send(held=["Work: alpha / three"])
    writer.after(minutes=14)
    writer.send(held=["Work: alpha / three"])
    assert writer.alive() == (200, json.loads(fixture.read_text()))


def test_ci_two_failed_cards_have_one_exact_log_line(writer, github, capsys):
    github.refuse = {"alpha / one": "No one", "alpha / two": "No two"}
    writer.send(card(), card("two"))
    assert capsys.readouterr().out == (
        "Zebra: 0 changed, 2 failed; Ready: alpha / one (draft): No one; "
        "Ready: alpha / two (draft): No two\n"
    )


def test_ci_fault_outside_boards_allows_a_new_reading_after_ten_seconds(
    program, writer, github, monkeypatch
):
    with monkeypatch.context() as patch:
        patch.setattr(program.Service, "misplaced", lambda *_: 1 / 0)
        writer.report(card())
        writer.after(seconds=10)
        writer.service.step()
    writer.after(seconds=10)
    writer.report(card(status="Blocked"))
    writer.service.step()
    assert statuses(github) == [("alpha / one", "Blocked")]
