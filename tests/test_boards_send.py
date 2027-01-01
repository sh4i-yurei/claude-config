"""What the sender reads from OpenRig and reports to the board service, and when."""

import importlib
import json
import os
import re
import runpy
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from test_boards import alpha, queue  # noqa: F401
from test_boards_serve import HOST, TOKEN, github, text_of  # noqa: F401

WORKFLOW = Path(__file__).resolve().parents[1] / "tools/workflow"
PROGRAM = WORKFLOW / "boards_send.py"
START = datetime(2027, 1, 1, 12, tzinfo=timezone.utc)
FINE = {
    "version": 1,
    "endings_wanted": [],
    "problems": [],
    "moves": [],
    "read_again": False,
}


def until(what, seconds=10):
    end = time.monotonic() + seconds
    while not (found := what()) and time.monotonic() < end:
        time.sleep(0.01)
    return found


class Quiet(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def answer(self, code, body, **headers):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class DaemonHandler(Quiet):
    """The two addresses of OpenRig's daemon that the sender uses."""

    def do_GET(self):
        daemon = self.server
        daemon.asked.append(self.path)
        if self.path == "/healthz":
            names = daemon.names
            self.answer(200, names.pop(0) if len(names) > 1 else names[0])
            return
        self.send_response(daemon.status)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        self.close_connection = True
        if daemon.status == 200:
            daemon.streams.append(self)
            daemon.closing.wait()
        self.chunk(b"")

    def chunk(self, data):
        self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
        self.wfile.flush()


class ServiceHandler(Quiet):
    """The board service; `answers` holds what it says, the last one for ever."""

    def do_POST(self):
        service = self.server
        body = self.rfile.read(int(self.headers["Content-Length"]))
        service.reports.append(
            (self.path, self.headers["Authorization"], json.loads(body))
        )
        answers = service.answers
        code, said, headers = answers.pop(0) if len(answers) > 1 else answers[0]
        self.answer(code, said, **headers)


def served(handler, **state):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.daemon_threads = True
    vars(server).update(state)
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    return server


def load(patch, *names):
    """Import the tools anew, under their bare names too; return the last one.

    An import also sets an attribute of the package, which `sys.modules` doesn't cover. Each
    place is set first and then emptied, so that undoing the patch leaves it as it was.
    """
    package = importlib.import_module("tools.workflow")
    for name in names:
        full = f"tools.workflow.{name}"
        for place in (name, full):
            patch.setitem(sys.modules, place, None)
            patch.delitem(sys.modules, place)
        patch.setattr(package, name, None, raising=False)
        patch.delattr(package, name)
        module = importlib.import_module(full)
        patch.setitem(sys.modules, name, module)
    return module


@pytest.fixture
def program(queue, monkeypatch):  # noqa: F811
    assert PROGRAM.exists(), "there is no boards_send.py"
    # As in test_boards_serve.py: a mutation run credits these tests with the package's modules.
    monkeypatch.syspath_prepend(str(WORKFLOW))
    # The settings module that `queue` points at its own folder. The package's attribute can be
    # another one, which an earlier test imported anew.
    from test_boards import config

    monkeypatch.setitem(sys.modules, "config", config)
    return load(monkeypatch, "board_report", "boards", "boards_send")


class Laptop:
    """The sender under a clock that only the test moves, with its stream really open."""

    def __init__(self, program, folder, queue):  # noqa: F811
        self.program, self.queue, self.folder = program, queue, folder
        self.passed = 0
        self.daemon = served(
            DaemonHandler,
            asked=[],
            names=[{"selfHostId": "host-one"}],
            streams=[],
            closing=threading.Event(),
            status=200,
        )
        self.service = served(ServiceHandler, reports=[], answers=[(200, FINE, {})])
        (folder / "token").write_text(TOKEN + "\n")
        self.sender = None

    def settings(self, **changes):
        fields = {
            "service": f"http://127.0.0.1:{self.service.server_port}",
            "sender_token_file": str(self.folder / "token"),
            "daemon": f"http://127.0.0.1:{self.daemon.server_port}",
            "daemon_id": "host-one",
            **changes,
        }
        path = self.folder / "sender.toml"
        lines = [f"{k} = {json.dumps(v)}\n" for k, v in fields.items() if v is not None]
        path.write_text("".join(lines))
        return path

    def start(self, **changes):
        settings = self.program.load_settings(self.settings(**changes))
        self.sender = self.program.Sender(
            settings,
            self.program.config.load_card_config(),
            lambda: 1000.0 + self.passed,
            lambda: START + timedelta(seconds=self.passed),
        )
        threading.Thread(target=self.sender.follow, daemon=True).start()
        if self.daemon.status == 200:
            assert until(lambda: self.sender.open)

    def close(self):
        if self.sender:
            self.sender.stop.set()
        self.daemon.closing.set()
        for server in (self.daemon, self.service):
            server.shutdown()
            server.server_close()

    def event(self):
        before = self.sender.unread
        stream = self.daemon.streams[-1]
        stream.chunk(b'data: {"type":"queue.updated"}\nid: 7\n\n')
        now = 1000.0 + self.passed
        assert until(lambda: self.sender.unread and self.sender.unread[1] == now), (
            before
        )

    def after(self, seconds):
        self.passed += seconds
        self.sender.step()

    @property
    def readings(self):
        return sum("-a" not in call for call in self.queue.calls())

    @property
    def reports(self):
        return [report for _, _, report in self.service.reports]


@pytest.fixture
def laptop(program, tmp_path, queue, monkeypatch):  # noqa: F811
    (queue.folder / "calls.jsonl").touch()
    made = Laptop(program, tmp_path, queue)
    monkeypatch.setattr(program, "RETRIES", (0.01,))
    yield made
    made.close()


def items(report):
    return [card["item"] for card in report["reading"]["cards"]]


def test_01_it_listens_before_it_reads_and_reports_what_it_read(laptop, capsys):
    laptop.queue.add(*alpha(), state="in-progress")
    laptop.start()
    assert laptop.daemon.asked == ["/api/events?replay=0&types=queue."]
    assert laptop.readings == 0
    laptop.after(0)

    ((path, token, report),) = laptop.service.reports
    assert (path, token) == ("/v1/report", f"Bearer {TOKEN}")
    assert report.keys() == {"version", "sent_at", "reading", "moves_filed"}
    assert (report["version"], report["moves_filed"]) == (1, [])
    assert report["reading"]["read_at"] == report["sent_at"] == START.isoformat()
    assert items(report) == ["one"]
    importlib.import_module("tools.workflow.board_report").parse(json.dumps(report))
    assert capsys.readouterr().out.splitlines() == [
        "following OpenRig's events",
        "the queue can be read",
        "the board service takes the reports",
    ]


def test_02_it_reads_two_seconds_after_the_last_event(laptop):
    laptop.start()
    laptop.after(0)
    laptop.passed = 100
    laptop.event()
    laptop.after(1)
    laptop.event()
    laptop.after(1.9)
    assert laptop.readings == 1
    laptop.after(0.1)
    assert laptop.readings == 2


def test_02_events_without_a_pause_are_read_after_ten_seconds(laptop):
    laptop.start()
    laptop.after(0)
    laptop.passed = 100
    for _ in range(9):
        laptop.event()
        laptop.after(1)
    laptop.event()
    assert laptop.readings == 1
    laptop.after(1)
    assert laptop.readings == 2


def test_02_readings_begin_ten_seconds_apart(laptop):
    laptop.start()
    laptop.after(0)
    laptop.event()
    laptop.after(9.9)
    assert laptop.readings == 1
    laptop.after(0.1)
    assert laptop.readings == 2


def test_02_a_quiet_queue_is_read_every_fifteen_minutes(laptop):
    laptop.start()
    laptop.after(0)
    laptop.after(899)
    assert laptop.readings == 1
    laptop.after(1)
    assert laptop.readings == 2


def test_03_an_event_during_a_reading_brings_another(laptop, monkeypatch):
    laptop.start()
    real = laptop.program.boards.read_queue

    def slow():
        laptop.event()
        monkeypatch.setattr(laptop.program.boards, "read_queue", real)
        return real()

    monkeypatch.setattr(laptop.program.boards, "read_queue", slow)
    laptop.after(0)
    assert laptop.readings == 1
    laptop.after(10)
    assert laptop.readings == 2
    laptop.after(30)
    assert laptop.readings == 2


def test_04_without_events_it_says_nothing_and_comes_back(laptop, capsys):
    laptop.start()
    laptop.after(0)
    laptop.daemon.status = 503
    laptop.daemon.closing.set()
    assert until(lambda: not laptop.sender.open)
    asked = len(laptop.daemon.asked)
    assert until(lambda: len(laptop.daemon.asked) > asked + 3)
    laptop.after(1000)
    assert (laptop.readings, len(laptop.reports)) == (1, 1)

    laptop.daemon.closing.clear()
    laptop.daemon.status = 200
    assert until(lambda: laptop.sender.open)
    laptop.after(0)
    assert (laptop.readings, len(laptop.reports)) == (2, 2)
    said = capsys.readouterr().out.splitlines()
    assert said.count("no events from OpenRig: HTTP 503") == 1
    assert said[-1] == "following OpenRig's events"


def test_04_a_new_stream_brings_a_reading(laptop):
    laptop.start()
    laptop.after(0)
    laptop.daemon.status = 503
    laptop.daemon.closing.set()
    assert until(lambda: laptop.daemon.asked.count(laptop.daemon.asked[0]) > 2)
    laptop.daemon.closing.clear()
    laptop.daemon.status = 200
    assert until(lambda: laptop.sender.open)
    laptop.after(30)
    assert laptop.readings == 2


def test_05_a_reading_has_the_time_before_it_began(laptop, monkeypatch):
    real = laptop.program.boards.read_queue

    def slow():
        laptop.passed += 5
        return real()

    monkeypatch.setattr(laptop.program.boards, "read_queue", slow)
    laptop.start()
    laptop.after(0)
    (report,) = laptop.reports
    assert report["reading"]["read_at"] == START.isoformat()
    assert report["sent_at"] == (START + timedelta(seconds=5)).isoformat()


def test_04_a_quiet_stream_stays_open(laptop, monkeypatch, capsys):
    monkeypatch.setattr(laptop.program, "ANSWER_TIME", 0.1)
    laptop.start()
    time.sleep(0.4)
    assert len(laptop.daemon.streams) == 1
    laptop.event()
    assert capsys.readouterr().out == "following OpenRig's events\n"


def test_04_any_fault_of_the_stream_is_tried_again(laptop, monkeypatch, capsys):
    real = laptop.program.Sender.listen
    faults = [ZeroDivisionError("x")]

    def listen(sender):
        if faults:
            raise faults.pop()
        return real(sender)

    monkeypatch.setattr(laptop.program.Sender, "listen", listen)
    laptop.start()
    assert capsys.readouterr().out.splitlines() == [
        "no events from OpenRig: ZeroDivisionError",
        "following OpenRig's events",
    ]


def test_04_it_waits_longer_each_time_and_a_minute_at_most(program):
    assert program.RETRIES == (5, 10, 20, 40, 60)


@pytest.mark.parametrize(
    "names",
    [
        [{"selfHostId": "host-two"}],
        [{"selfHostId": "host-one"}, {"selfHostId": "host-two"}],
        [{"status": "ok"}],
        [["host-one"]],
    ],
)
def test_05_another_daemon_is_not_believed(laptop, names, capsys):
    laptop.queue.add(*alpha())
    laptop.start()
    laptop.after(0)
    laptop.queue.add(*alpha("two"))
    laptop.daemon.names = names
    laptop.after(900)
    assert items(laptop.reports[-1]) == ["one"]
    assert laptop.reports[-1]["reading"]["read_at"] == START.isoformat()
    said = "the queue can't be read: this is another OpenRig"
    assert said in capsys.readouterr().out.splitlines()

    laptop.daemon.names = [{"selfHostId": "host-one"}]
    laptop.after(59)
    assert len(items(laptop.reports[-1])) == 1
    laptop.after(1)
    assert items(laptop.reports[-1]) == ["one", "two"]


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        ({"code": 7, "err": "no daemon"}, "rig exit 7"),
        ({"code": 0, "out": "[{"}, "rig queue list returned invalid JSON"),
        ({"rows": [{"qitemId": "q9"}]}, "row q9 has no usable tsCreated"),
        ({"rows": [{}] * 5000}, "the queue has 5000 open rows or more"),
    ],
)
def test_06_a_queue_that_cannot_be_read_changes_nothing(laptop, answer, reason, capsys):
    laptop.queue.answer(**answer)
    laptop.start()
    laptop.after(0)
    assert laptop.reports[-1]["reading"] is None
    assert f"the queue can't be read: {reason}" in capsys.readouterr().out
    laptop.event()
    laptop.after(59)
    assert laptop.readings == 1
    laptop.after(1)
    assert laptop.readings == 2
    assert "the queue" not in capsys.readouterr().out


def test_06_a_fault_of_any_other_kind_is_a_failed_reading(laptop, monkeypatch, capsys):
    def broken():
        raise ZeroDivisionError("secret summary")

    monkeypatch.setattr(laptop.program.boards, "read_queue", broken)
    laptop.start()
    laptop.after(0)
    assert laptop.reports[-1]["reading"] is None
    said = capsys.readouterr().out
    assert "the queue can't be read: ZeroDivisionError\n" in said


def test_07_an_ending_that_cannot_be_told_holds_up_nothing(laptop, monkeypatch, capsys):
    real = laptop.program.boards.how_it_ended

    def how(project, item, held):
        if item == "bad":
            raise laptop.program.boards.QueueError("no")
        return real(project, item, held)

    monkeypatch.setattr(laptop.program.boards, "how_it_ended", how)
    wants = [{"project": "alpha", "item": item} for item in ("bad", "gone")]
    laptop.service.answers = [(200, {**FINE, "endings_wanted": wants}, {})]
    laptop.start()
    laptop.after(0)
    laptop.queue.add(*alpha("new"))
    laptop.after(10)
    assert items(laptop.reports[-1]) == ["new"]
    ended = [each["item"] for each in laptop.reports[-1]["reading"]["endings"]]
    assert ended == ["gone"]
    assert "an ending can't be told: no\n" in capsys.readouterr().out


def test_07_endings_take_a_minute_at_most_and_the_failed_one_comes_last(
    laptop, monkeypatch
):
    asked = []

    def how(project, item, held):
        asked.append(item)
        laptop.passed += 30
        if item == "a":
            raise laptop.program.boards.QueueError("no")
        return "finished"

    monkeypatch.setattr(laptop.program.boards, "how_it_ended", how)
    wants = [{"project": "alpha", "item": item} for item in "abc"]
    laptop.service.answers = [(200, {**FINE, "endings_wanted": wants}, {})]
    laptop.start()
    laptop.after(0)
    laptop.after(60)
    assert asked == ["a", "b"]
    laptop.after(60)
    assert asked == ["a", "b", "b", "c"]


def test_07_an_ending_is_brought_once(laptop):
    wants = {**FINE, "endings_wanted": [{"project": "alpha", "item": "gone"}]}
    laptop.queue.add(*alpha("gone"), state="canceled")
    laptop.service.answers = [(200, wants, {})]
    laptop.start()
    laptop.after(0)
    assert laptop.reports[-1]["reading"]["endings"] == []
    laptop.after(10)
    assert laptop.reports[-1]["reading"]["endings"] == [
        {"project": "alpha", "item": "gone", "ended": "dropped"}
    ]
    assert laptop.readings == 2
    laptop.after(300)
    assert laptop.readings == 2
    laptop.service.answers = [(200, FINE, {})]
    laptop.after(60)
    laptop.after(900)
    assert laptop.reports[-1]["reading"]["endings"] == []


def test_07_read_again_brings_one_reading_a_minute(laptop):
    laptop.service.answers = [(200, {**FINE, "read_again": True}, {})]
    laptop.start()
    laptop.after(0)
    laptop.after(10)
    assert laptop.readings == 2
    laptop.after(59)
    assert laptop.readings == 2
    laptop.after(1)
    assert laptop.readings == 3


@pytest.mark.parametrize("step", [-300, -30, 7200])
def test_08_a_clock_that_was_set_does_not_change_the_age(laptop, step):
    laptop.start()
    laptop.after(0)
    real = laptop.sender.now
    laptop.sender.now = lambda: real() + timedelta(seconds=step)
    laptop.after(60)
    report = laptop.reports[-1]
    assert report["reading"]["read_at"] == START.isoformat()
    assert report["sent_at"] == (START + timedelta(seconds=60)).isoformat()


def test_08_a_stream_lost_during_the_reading_stops_the_report(laptop, monkeypatch):
    real = laptop.program.boards.read_queue

    def lost():
        laptop.daemon.status = 503
        laptop.daemon.closing.set()
        assert until(lambda: not laptop.sender.open)
        return real()

    monkeypatch.setattr(laptop.program.boards, "read_queue", lost)
    laptop.start()
    laptop.after(0)
    assert (laptop.readings, laptop.reports) == (1, [])


def test_08_it_reports_every_minute_with_the_same_reading(laptop):
    laptop.start()
    laptop.after(0)
    laptop.after(59)
    assert len(laptop.reports) == 1
    laptop.after(1)
    first, second = laptop.reports
    assert second["reading"] == first["reading"]
    sent = START + timedelta(seconds=60)
    assert second["sent_at"] == sent.isoformat()
    assert laptop.readings == 1


@pytest.mark.parametrize(
    ("code", "said", "reason"),
    [
        (401, {"error": "token"}, "HTTP 401"),
        (500, b"", "HTTP 500"),
        (302, b"", "HTTP 302"),
        (200, b"<html>", "its answer isn't whole"),
        (200, [], "its answer isn't whole"),
        (200, {**FINE, "version": 2}, "it answers in another version"),
        (200, {**FINE, "version": True}, "it answers in another version"),
        (200, {**FINE, "read_again": 1}, "its answer isn't whole"),
        (200, {**FINE, "endings_wanted": [{"project": "a"}]}, "its answer isn't whole"),
        (
            200,
            {**FINE, "endings_wanted": [{"project": "a", "item": 1}]},
            "its answer isn't whole",
        ),
    ],
)
def test_09_a_report_that_fails_is_sent_again(laptop, code, said, reason, capsys):
    other = served(ServiceHandler, reports=[], answers=[(200, FINE, {})])
    away = {"Location": f"http://127.0.0.1:{other.server_port}/v1/report"}
    laptop.service.answers = [(code, said, away)]
    laptop.start()
    laptop.after(0)
    laptop.after(59)
    assert len(laptop.reports) == 1
    laptop.after(1)
    assert len(laptop.reports) == 2
    line = f"the board service can't be used: {reason}"
    assert capsys.readouterr().out.splitlines().count(line) == 1
    laptop.service.answers = [(200, FINE, {})]
    laptop.after(60)
    assert "the board service takes the reports" in capsys.readouterr().out
    assert other.reports == []
    other.shutdown()
    other.server_close()


def test_09_a_service_that_is_away_or_hangs(laptop, monkeypatch, capsys):
    monkeypatch.setattr(laptop.program, "ANSWER_TIME", 0.2)
    with ThreadingHTTPServer(("127.0.0.1", 0), Quiet) as silent:  # it never accepts
        laptop.start(service=f"http://127.0.0.1:{silent.server_port}")
        laptop.after(0)
    laptop.after(60)
    said = capsys.readouterr().out
    assert "the board service can't be used: TimeoutError\n" in said
    assert "the board service can't be used: ConnectionRefusedError\n" in said


def test_09_an_older_reading_makes_it_read_again(laptop):
    laptop.service.answers = [(409, {"error": "older"}, {}), (200, FINE, {})]
    laptop.start()
    laptop.after(0)
    laptop.after(10)
    assert (laptop.readings, len(laptop.reports)) == (2, 2)
    laptop.service.answers = [(409, {"error": "protocol", "wants": 2}, {})]
    laptop.after(60)
    laptop.after(60)
    assert laptop.readings == 2


def test_09_the_token_is_read_for_each_call(laptop, capsys):
    (laptop.folder / "token").unlink()
    laptop.start()
    laptop.after(0)
    assert laptop.reports == []
    line = "the board service can't be used: its token can't be read"
    assert line in capsys.readouterr().out.splitlines()
    (laptop.folder / "token").write_text("another\n")
    laptop.after(60)
    assert laptop.service.reports[0][1] == "Bearer another"


def test_10_everything_goes_on_the_board_it_names(laptop):
    laptop.queue.add(*alpha(), "issue:engine-7")
    laptop.queue.add("project:beta", "item:two")
    laptop.start(everything_on="Disposable")
    laptop.after(0)
    cards = laptop.reports[0]["reading"]["cards"]
    assert [(each["item"], each["board"]) for each in cards] == [
        ("one", "Disposable"),
        ("two", "Disposable"),
    ]
    assert {(each["kind"], each["issue"]) for each in cards} == {("draft", None)}


def test_10_a_text_the_service_would_refuse_is_mended(laptop):
    laptop.queue.add(*alpha(), summary="a\0b \ud800")
    laptop.queue.add(*alpha("two"), destinationSession="human@kernel", body="Ask: \0?")
    laptop.start()
    laptop.after(0)
    report = laptop.reports[0]
    importlib.import_module("tools.workflow.board_report").parse(json.dumps(report))
    two, one = report["reading"]["cards"]
    assert (one["summary"], two["asks"]) == ("a?b ?", ["??"])


def test_10_without_it_the_cards_are_those_of_boards(laptop):
    laptop.queue.add(*alpha(), "issue:engine-7")
    laptop.queue.add("project:beta", "item:two")
    laptop.queue.add("project:beta", "item:three", "issue:nowhere-1")
    laptop.start()
    laptop.after(0)
    reading = laptop.reports[0]["reading"]
    found = [(each["board"], each["kind"], each["issue"]) for each in reading["cards"]]
    assert found == [("Zebra", "engine#7", ["engine", 7]), ("Apple", "draft", None)]
    assert "nowhere#1" in reading["held"] and reading["held"] == sorted(reading["held"])


@pytest.mark.parametrize(
    ("changes", "said"),
    [
        ({"daemon_id": None}, "daemon_id: missing"),
        ({"service": None}, "service: missing"),
        ({"sender_token_file": ""}, "sender_token_file: not usable"),
        ({"daemon_id": 7}, "daemon_id: not usable"),
        ({"everything_on": ""}, "everything_on: not usable"),
        ({"other": "x"}, "other: unknown"),
        ({"service": "http://boards.example.ts.net"}, "service: not usable"),
        ({"service": "https://boards.example.ts.net/v1"}, "service: not usable"),
        ({"service": "https://me@boards.example.ts.net"}, "service: not usable"),
        ({"service": "https://boards.example.ts.net:no"}, "service: not usable"),
        ({"service": "https://"}, "service: not usable"),
        ({"daemon": "http://192.168.1.2:7433"}, "daemon: not usable"),
        ({"daemon": "https://127.0.0.1:7433"}, "daemon: not usable"),
    ],
)
def test_11_settings_that_cannot_be_used_are_named(laptop, changes, said):
    with pytest.raises(laptop.program.SettingsError) as refused:
        laptop.program.load_settings(laptop.settings(**changes))
    assert str(refused.value) == said


def test_11_a_settings_file_that_is_missing_or_broken(program, tmp_path, capsys):
    path = tmp_path / "none.toml"
    assert program.main(["--settings", str(path)]) == 2
    path.write_text("service = ")
    assert program.main(["--settings", str(path)]) == 2
    first, second = capsys.readouterr().err.splitlines()
    assert first.startswith(f"boards_send: {path}: ")
    assert second.startswith(f"boards_send: {path}: ")


def test_11_a_service_elsewhere_needs_tls(program, laptop):
    path = laptop.settings(service="https://boards.example.ts.net:8443")
    assert program.load_settings(path).service == "https://boards.example.ts.net:8443"
    line = program.connect("https://boards.example.ts.net", 3)
    assert isinstance(line, program.http.client.HTTPSConnection)
    assert (line.host, line.port, line.timeout) == ("boards.example.ts.net", 443, 3)


@pytest.fixture
def running(laptop):
    """The program itself, as the laptop's service will start it."""
    started = []

    def run(**environment):
        process = subprocess.Popen(
            [
                sys.executable,
                "-c",
                (
                    "import sys; from pathlib import Path; sys.path[:0] = sys.argv[1:3]\n"
                    "from tools.workflow import config\n"
                    "config.DIRECTORY = Path(sys.argv[3]); sys.modules['config'] = config\n"
                    "from tools.workflow import boards, boards_send\n"
                    "sys.exit(boards_send.main(['--settings', sys.argv[4]]))"
                ),
                str(WORKFLOW),
                str(WORKFLOW.parents[1]),
                str(laptop.folder / "settings"),
                str(laptop.settings()),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=WORKFLOW.parents[1],
            env={**os.environ, **environment},
        )
        started.append(process)
        return process

    yield run
    for process in started:
        process.kill()
        process.communicate()


@pytest.mark.parametrize("name", [signal.SIGTERM, signal.SIGINT])
def test_11_a_signal_ends_it_at_once(laptop, running, name):
    process = running()
    assert until(lambda: laptop.reports)
    process.send_signal(name)
    out, err = process.communicate(timeout=5)
    assert (process.returncode, err) == (0, "")
    assert out.splitlines()[0] == "following OpenRig's events"


def test_11_a_signal_ends_it_during_a_reading(laptop, running):
    rig = laptop.queue.folder / "rig"
    rig.write_text(f"#!/bin/sh\necho $$ > {laptop.folder}/pid\nexec sleep 30\n")
    process = running()
    assert until((laptop.folder / "pid").exists), (
        process.kill() or process.communicate()
    )
    process.terminate()
    assert process.wait(timeout=5) == 0
    os.kill(int((laptop.folder / "pid").read_text()), signal.SIGKILL)


def test_06_each_rig_asks_the_daemon_that_was_checked(laptop, running):
    rig = laptop.queue.folder / "rig"
    seen = laptop.folder / "seen"
    rig.write_text(
        f'#!/bin/sh\necho "$OPENRIG_URL ${{OPENRIG_SESSION_NAME-none}}" > {seen}\necho "[]"\n'
    )
    process = running(OPENRIG_SESSION_NAME="a@b", OPENRIG_URL="http://127.0.0.1:1")
    assert until(seen.exists), process.kill() or process.communicate()
    assert seen.read_text() == f"http://127.0.0.1:{laptop.daemon.server_port} none\n"


def test_12_work_is_made_changed_and_finished_on_the_board(
    laptop,
    github,  # noqa: F811
    monkeypatch,
    tmp_path,
):
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    serve = load(monkeypatch, "issue", "board_write", "boards_serve")
    folder = tmp_path / "service"
    folder.mkdir()
    (folder / "token").write_text("github-secret")
    (folder / "file.toml").write_text(text_of(folder))
    settings = serve.load_settings(folder / "file.toml")
    settings = type(settings)(**{**vars(settings), "port": 0})
    service, server = serve.serve(
        settings, lambda: START + timedelta(seconds=laptop.passed)
    )
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    address = f"127.0.0.1:{server.server_port}"
    service.settings = type(settings)(**{**vars(settings), "host": address})
    laptop.queue.add(*alpha(), tsCreated="2026-12-30T00:00:00Z")
    laptop.start(service=f"http://{address}")

    def statuses():
        laptop.after(61)
        service.step()
        return [status for status, *_ in github.cards()]

    try:
        assert statuses() == ["Ready"]
        laptop.queue.rows[0]["state"] = "in-progress"
        laptop.queue.answer(rows=laptop.queue.rows)
        laptop.event()
        assert statuses() == ["In progress"]
        laptop.queue.rows[0]["state"] = "done"
        laptop.queue.answer(rows=laptop.queue.rows)
        laptop.event()
        # The service asks for the ending, hears it with the next reading, and writes it then.
        assert [statuses() for _ in range(3)][-1] == ["Done"]
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("code", [1, -9])
def test_13_what_rig_printed_is_not_logged(laptop, code, capsys):
    rig = laptop.queue.folder / "rig"
    end = "kill -9 $$" if code < 0 else f"exit {code}"
    rig.write_text(f'#!/bin/sh\necho \'[{{"summary": "a secret"}}]\'\n{end}\n')
    laptop.start()
    laptop.after(0)
    said = capsys.readouterr().out
    assert f"the queue can't be read: rig exit {code}\n" in said
    assert "secret" not in said


def test_13_the_log_holds_no_secret_and_no_text_of_the_work(laptop, capsys):
    laptop.queue.add(*alpha(), destinationSession="human@kernel", body="Ask: a secret?")
    laptop.start()
    laptop.after(0)
    laptop.service.answers = [(401, {"error": TOKEN}, {})]
    laptop.after(60)
    said = capsys.readouterr()
    assert not re.search(rf"{TOKEN}|secret|Summary|alpha", said.out + said.err)


@pytest.mark.parametrize(
    "answer",
    [
        {name: value for name, value in FINE.items() if name != "problems"},
        {name: value for name, value in FINE.items() if name != "moves"},
        {**FINE, "problems": {}},
        {**FINE, "moves": "x"},
        {**FINE, "endings_wanted": {}},
        {**FINE, "endings_wanted": [{"project": 1, "item": "b"}]},
    ],
)
def test_09_an_answer_without_all_its_parts_is_not_whole(laptop, answer, capsys):
    laptop.service.answers = [(200, answer, {})]
    laptop.start()
    laptop.after(0)
    line = "the board service can't be used: its answer isn't whole"
    assert line in capsys.readouterr().out.splitlines()


def test_06_it_is_tried_again_a_minute_after_it_failed(laptop, monkeypatch):
    real = laptop.program.boards.read_queue

    def slow():
        laptop.passed += 50
        raise laptop.program.boards.QueueError("no")

    monkeypatch.setattr(laptop.program.boards, "read_queue", slow)
    laptop.start()
    laptop.after(0)
    monkeypatch.setattr(laptop.program.boards, "read_queue", real)
    laptop.after(59)
    assert laptop.readings == 0
    laptop.after(1)
    assert laptop.readings == 1


def test_07_a_failed_ending_stays_last_until_it_can_be_told(laptop, monkeypatch):
    asked = []

    def how(project, item, held):
        asked.append(item)
        laptop.passed += 30
        if item == "a":
            raise laptop.program.boards.QueueError("no")
        return "finished"

    monkeypatch.setattr(laptop.program.boards, "how_it_ended", how)
    wants = [{"project": "alpha", "item": item} for item in "abc"]
    laptop.service.answers = [(200, {**FINE, "endings_wanted": wants}, {})]
    laptop.start()
    for seconds in (0, 60, 60, 60):
        laptop.after(seconds)
    assert asked == ["a", "b", "b", "c", "b", "c"]


def test_07_an_ending_that_fails_again_is_logged_again(laptop, monkeypatch, capsys):
    fails = [True, False, True]

    def how(project, item, held):
        if fails.pop(0):
            raise laptop.program.boards.QueueError("no")
        return "finished"

    monkeypatch.setattr(laptop.program.boards, "how_it_ended", how)
    wants = [{"project": "alpha", "item": "a"}]
    laptop.service.answers = [(200, {**FINE, "endings_wanted": wants}, {})]
    laptop.start()
    for seconds in (0, 60, 900, 900):
        laptop.after(seconds)
    assert fails == []
    assert capsys.readouterr().out.count("an ending can't be told: no\n") == 2


def test_07_an_ending_that_is_no_longer_wanted_is_forgotten(
    laptop, monkeypatch, capsys
):
    def how(project, item, held):
        if item == "bad":
            raise laptop.program.boards.QueueError("no")
        return "finished"

    monkeypatch.setattr(laptop.program.boards, "how_it_ended", how)
    bad = {**FINE, "endings_wanted": [{"project": "alpha", "item": "bad"}]}
    laptop.service.answers = [(200, bad, {})]
    laptop.start()
    laptop.after(0)
    laptop.after(60)
    laptop.service.answers = [(200, FINE, {})]
    laptop.after(60)
    laptop.after(900)
    assert laptop.sender.untold == set()
    laptop.service.answers = [(200, bad, {})]
    laptop.after(900)
    laptop.after(60)
    assert capsys.readouterr().out.count("an ending can't be told: no\n") == 2


def test_05_a_daemon_that_says_nothing_readable_is_not_believed(laptop, capsys):
    laptop.daemon.names = [b"<html>"]
    laptop.start()
    laptop.after(0)
    said = "the queue can't be read: OpenRig doesn't say who it is"
    assert said in capsys.readouterr().out.splitlines()
    assert laptop.readings == 0


def test_05_a_daemon_that_cannot_be_asked_is_not_believed(laptop, capsys):
    laptop.start()
    with ThreadingHTTPServer(("127.0.0.1", 0), Quiet) as gone:
        port = gone.server_port
    laptop.sender.settings = laptop.program.Settings(
        **{**vars(laptop.sender.settings), "daemon": f"http://127.0.0.1:{port}"}
    )
    laptop.after(0)
    said = "the queue can't be read: OpenRig doesn't say who it is"
    assert said in capsys.readouterr().out.splitlines()


def test_08_before_the_first_good_reading_the_report_is_of_nothing(laptop):
    laptop.queue.answer(code=7)
    laptop.start()
    laptop.passed = 30
    laptop.after(0)
    (report,) = laptop.reports
    assert report["reading"] is None
    assert report["sent_at"] == (START + timedelta(seconds=30)).isoformat()


def test_09_the_report_says_that_it_is_json(laptop, monkeypatch):
    seen = []
    real = ServiceHandler.do_POST

    def post(handler):
        seen.append(handler.headers["Content-Type"])
        real(handler)

    monkeypatch.setattr(ServiceHandler, "do_POST", post)
    laptop.start()
    laptop.after(0)
    assert seen == ["application/json"]


def test_04_only_data_is_an_event(laptop):
    laptop.start()
    laptop.daemon.streams[-1].chunk(b": hello\nid: 7\n\n")
    time.sleep(0.2)
    assert laptop.sender.unread is None


def test_04_the_pauses_grow_and_start_over_after_a_stream_that_opened(
    laptop, monkeypatch, capsys
):
    monkeypatch.setattr(laptop.program, "RETRIES", (5, 10, 20, 40, 60))
    laptop.start()
    sender = laptop.program.Sender(laptop.sender.settings, ((), {}, {}, ""))
    pauses = []
    opens = [False] * 6 + [True, False]

    def listen():
        sender.open = opens.pop(0)
        if not sender.open:
            raise laptop.program.Failed("HTTP 503")

    def wait(seconds):
        pauses.append(seconds)
        if not opens:
            sender.stop.set()

    monkeypatch.setattr(sender, "listen", listen)
    monkeypatch.setattr(sender.stop, "wait", wait)
    sender.follow()
    assert pauses == [5, 10, 20, 40, 60, 60, 5, 10]
    assert "no events from OpenRig: it ended\n" in capsys.readouterr().out


def test_11_a_step_that_fails_does_not_end_the_work(laptop, monkeypatch, capsys):
    laptop.start()
    sender = laptop.sender
    steps = []

    def step():
        steps.append(None)
        if len(steps) == 2:
            sender.stop.set()
        raise ZeroDivisionError("a secret")

    monkeypatch.setattr(sender, "step", step)
    monkeypatch.setattr(laptop.program, "TICK", 0.01)
    sender.work()
    assert len(steps) == 2
    assert capsys.readouterr().out.count("a step failed: ZeroDivisionError\n") == 1


def test_10_a_log_that_cannot_be_written_stops_nothing(laptop, monkeypatch):
    class Gone:
        def write(self, text):
            raise BrokenPipeError

        def flush(self):
            raise BrokenPipeError

    laptop.start()
    monkeypatch.setattr(sys, "stdout", Gone())
    laptop.after(0)
    assert len(laptop.reports) == 1


def test_11_the_times_and_the_limits(program):
    assert (program.QUIET, program.PATIENCE, program.APART) == (2, 10, 10)
    assert (program.MINUTE, program.LONGEST, program.ANSWER_TIME) == (60, 900, 10)
    assert (program.TICK, program.ANSWER_LIMIT) == (0.1, 5_000_000)
    before = time.clock_gettime(time.CLOCK_BOOTTIME)
    assert before <= program.running_time() <= time.clock_gettime(time.CLOCK_BOOTTIME)


@pytest.mark.parametrize(
    "address", ["http://localhost:7433", "http://[::1]:7433", "http://127.0.0.1"]
)
def test_11_this_machine_needs_no_tls(program, laptop, address):
    path = laptop.settings(service=address, daemon=address)
    settings = program.load_settings(path)
    assert (settings.service, settings.daemon) == (address, address)
    assert settings.everything_on is None


def test_11_port_zero_is_no_address(program, laptop):
    path = laptop.settings(daemon="http://127.0.0.1:0")
    with pytest.raises(program.SettingsError, match="^daemon: not usable$"):
        program.load_settings(path)


def test_11_a_mistake_in_workflow_toml_ends_it(program, laptop, capsys):
    (program.config.DIRECTORY / "workflow.toml").unlink()
    assert program.main(["--settings", str(laptop.settings())]) == 2
    assert capsys.readouterr().err == "boards_send: workflow.toml: missing\n"


def test_11_it_runs_as_a_program_in_this_process(program, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["boards_send.py", "--settings", "/nowhere"])
    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(str(PROGRAM), run_name="__main__")
    assert stopped.value.code == 2
    assert capsys.readouterr().err.startswith("boards_send: /nowhere: ")


def test_11_it_says_how_it_is_started(program, capsys):
    with pytest.raises(SystemExit) as ended:
        program.main(["--help"])
    assert ended.value.code == 0
    said = " ".join(capsys.readouterr().out.split())
    assert program.__doc__ in said
    assert "--settings SETTINGS the settings file" in said
    with pytest.raises(SystemExit) as ended:
        program.main([])
    assert ended.value.code == 2


@pytest.mark.parametrize("name", [signal.SIGTERM, signal.SIGINT])
def test_11_main_runs_until_a_signal(laptop, monkeypatch, name):
    for variable in ("OPENRIG_URL", *laptop.program.SEAT_VARIABLES):
        monkeypatch.setenv(variable, "a@b")
    seen = laptop.folder / "seen"
    (laptop.queue.folder / "rig").write_text(f"#!/bin/sh\nenv > {seen}\necho '[]'\n")

    def unhandled(number, frame):
        raise AssertionError("main left the signal alone")

    before = {each: signal.signal(each, unhandled) for each in (2, 15)}

    def end():
        until(lambda: laptop.reports)
        os.kill(os.getpid(), name)

    sender = threading.Thread(target=end)
    sender.start()
    try:
        assert laptop.program.main(["--settings", str(laptop.settings())]) == 0
    finally:
        sender.join()
        for each, handler in before.items():
            signal.signal(each, handler)
    assert laptop.reports[0]["reading"]["cards"] == []
    names = dict(
        line.split("=", 1) for line in seen.read_text().splitlines() if "=" in line
    )
    assert names["OPENRIG_URL"] == f"http://127.0.0.1:{laptop.daemon.server_port}"
    assert not set(laptop.program.SEAT_VARIABLES) & set(names)
    assert set(laptop.program.SEAT_VARIABLES) == {
        "OPENRIG_SESSION_NAME",
        "OPENRIG_NODE_ID",
        "RIGGED_SESSION_NAME",
        "RIGGED_NODE_ID",
    }


def test_loading_the_tools_leaves_nothing_behind(queue, monkeypatch):  # noqa: F811
    monkeypatch.syspath_prepend(str(WORKFLOW))
    package = importlib.import_module("tools.workflow")
    names = ("board_report", "boards", "boards_send", "issue", "board_write")

    def state():
        return [
            (
                sys.modules.get(name),
                sys.modules.get(f"tools.workflow.{name}"),
                getattr(package, name, None),
            )
            for name in names
        ]

    before = state()
    with pytest.MonkeyPatch.context() as patch:
        load(patch, *names)
    assert state() == before
