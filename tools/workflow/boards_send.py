"""Report OpenRig's queue to the board service, after every change and once a minute."""

import argparse
import contextlib
import http.client
import json
import os
import signal
import sys
import threading
import time
from dataclasses import MISSING, asdict, dataclass, fields, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

import boards
import config
import tomllib
from board_report import VERSION

LOOPBACK = ("127.0.0.1", "localhost", "::1")
# All times are in seconds.
QUIET = 2  # without an event before a reading
PATIENCE = 10  # the longest that an event waits while others follow it
APART = 10  # at least this from the start of one reading to the next
MINUTE = 60
LONGEST = 15 * MINUTE  # without a reading
ANSWER_TIME = 10
RETRIES = (5, 10, 20, 40, 60)  # before a lost stream is opened again
TICK = 0.1
ANSWER_LIMIT = 5_000_000  # bytes
# With any of these, `rig` would act as a seat.
SEAT_VARIABLES = (
    "OPENRIG_SESSION_NAME",
    "OPENRIG_NODE_ID",
    "RIGGED_SESSION_NAME",
    "RIGGED_NODE_ID",
)


class SettingsError(Exception):
    """A setting that is missing or can't be used."""


class Failed(Exception):
    """Why a reading or a call is no good, in words that may be logged."""


@dataclass(frozen=True)
class Settings:
    service: str
    sender_token_file: str
    daemon: str
    daemon_id: str
    everything_on: str | None = None


def is_address(value, schemes):
    """Say whether this is a server's bare address; without TLS only a local one."""
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        return False
    return (
        parts.scheme in schemes
        and value == f"{parts.scheme}://{parts.netloc}"
        and bool(parts.hostname)
        and "@" not in parts.netloc
        and port != 0
        and (parts.scheme == "https" or parts.hostname in LOOPBACK)
    )


def load_settings(path):
    try:
        data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise SettingsError(f"{path}: {boards.one_line(str(error))}") from error
    known = {field.name: field for field in fields(Settings)}
    for name, field in known.items():
        if field.default is MISSING and name not in data:
            raise SettingsError(f"{name}: missing")
    for name, value in data.items():
        if name not in known:
            raise SettingsError(f"{name}: unknown")
        if not isinstance(value, str) or not value:
            raise SettingsError(f"{name}: not usable")
    for name, schemes in (("service", ("http", "https")), ("daemon", ("http",))):
        if not is_address(data[name], schemes):
            raise SettingsError(f"{name}: not usable")
    return Settings(**data)


def connect(address, timeout):
    parts = urlsplit(address)
    if parts.scheme == "https":
        return http.client.HTTPSConnection(parts.hostname, parts.port, timeout=timeout)
    return http.client.HTTPConnection(parts.hostname, parts.port, timeout=timeout)


def exchange(address, method, path, headers, body=None):
    """Make one call; return the status and what the server said. No redirect is followed."""
    with contextlib.closing(connect(address, ANSWER_TIME)) as line:
        line.request(method, path, body, headers)
        answer = line.getresponse()
        return answer.status, answer.read(ANSWER_LIMIT)


def parsed(data):
    """Return what the JSON holds, or None when it can't be read."""
    try:
        return json.loads(data)
    except (ValueError, RecursionError):
        return None


def mended(value):
    """Replace what the board service refuses in any text of a card."""
    if isinstance(value, str):
        return value.replace("\0", "?").encode(errors="replace").decode()
    if isinstance(value, (list, tuple)):
        return [mended(each) for each in value]
    return value


def reason_of(error):
    """Say what went wrong, without any text that came from the queue."""
    if isinstance(error, boards.RigFailed):
        return f"rig exit {error.code}"
    if isinstance(error, (Failed, boards.QueueError)):
        return str(error)
    return type(error).__name__


def answer_of(said):
    """Return the endings the service wants and whether to read again."""
    try:
        version = said["version"]
        if type(version) is not int or version != VERSION:
            raise Failed("it answers in another version")
        lists = [said[name] for name in ("endings_wanted", "problems", "moves")]
        wanted = frozenset((each["project"], each["item"]) for each in lists[0])
        again = said["read_again"]
    except (KeyError, TypeError) as error:
        raise Failed("its answer isn't whole") from error
    if (
        type(again) is not bool
        or not all(isinstance(each, list) for each in lists)
        or not all(isinstance(name, str) for work in wanted for name in work)
    ):
        raise Failed("its answer isn't whole")
    return wanted, again


def running_time():
    """Count seconds, also those the laptop sleeps."""
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def utc_now():
    return datetime.now(timezone.utc)


class Sender:
    """One thread follows OpenRig's events; another reads the queue and reports it."""

    def __init__(self, settings, cards, clock=running_time, now=utc_now):
        self.settings = settings
        _, self.repositories, self.projects, self.fallback = cards
        self.clock, self.now = clock, now
        self.stop = threading.Event()
        # What was last logged about each thing.
        self.said = {}

        # Shared by the two threads, under the lock.
        self.lock = threading.Lock()
        self.open = False
        # When the first and the last event came that no reading has covered.
        self.unread = None
        # A new stream has to be followed by a reading.
        self.must_read = False

        # The readings.
        self.began = None
        self.failed_at = None
        # The last good reading, and its time by both clocks.
        self.reading = None
        self.taken = None

        # The reports and what the service answered.
        self.called = None
        self.unreported = False
        self.wanted = frozenset()
        # Whether the service waits for a reading, and when one was last made for that.
        self.asked_for = False
        self.obliged_at = None
        # Endings that couldn't be told, which are asked for last.
        self.untold = set()

    def say(self, topic, line):
        """Log a line when it isn't what was last said about this."""
        if self.said.get(topic) == line:
            return
        self.said[topic] = line
        # A log that can't be written stops nothing.
        with contextlib.suppress(OSError, ValueError):
            print(boards.one_line(line), flush=True)

    # The stream.

    def follow(self):
        """Keep the event stream open, for ever."""
        tries = 0
        while not self.stop.is_set():
            try:
                self.listen()
                reason = "it ended"
            except Exception as error:  # noqa: BLE001 - it is always tried again
                reason = reason_of(error)
            with self.lock:
                if self.open:
                    tries = 0
                self.open = False
            self.say("stream", f"no events from OpenRig: {reason}")
            self.stop.wait(RETRIES[min(tries, len(RETRIES) - 1)])
            tries += 1

    def listen(self):
        """Read one stream of events until it ends."""
        with contextlib.closing(connect(self.settings.daemon, ANSWER_TIME)) as line:
            line.connect()
            # The connection lets go of its socket once the answer has begun.
            sock = line.sock
            line.request("GET", "/api/events?replay=0&types=queue.")
            answer = line.getresponse()
            if answer.status != 200:
                raise Failed(f"HTTP {answer.status}")
            # A quiet queue sends nothing, so from here on silence is no fault.
            sock.settimeout(None)
            with self.lock:
                self.open = self.must_read = True
            self.say("stream", "following OpenRig's events")
            while text := answer.readline():
                if text.startswith(b"data:"):
                    now = self.clock()
                    with self.lock:
                        first = self.unread[0] if self.unread else now
                        self.unread = first, now

    # When to do what.

    def is_open(self):
        with self.lock:
            return self.open

    def reading_is_due(self):
        now = self.clock()
        if self.failed_at is not None:
            return now >= self.failed_at + MINUTE
        if self.began is None:
            return True
        if now < self.began + APART:
            return False
        with self.lock:
            if self.must_read or now >= self.began + LONGEST:
                return True
            if self.unread:
                first, last = self.unread
                if now >= last + QUIET or now >= first + PATIENCE:
                    return True
        # For the service's sake at most once a minute.
        return self.asked_for and (
            self.obliged_at is None or now >= self.obliged_at + MINUTE
        )

    def report_is_due(self):
        return (
            self.unreported
            or self.called is None
            or self.clock() >= self.called + MINUTE
        )

    def step(self):
        """Do what is due; nothing while the stream is closed."""
        if not self.is_open():
            return
        if self.reading_is_due():
            self.read()
        # The stream may have been lost during the reading.
        if self.is_open() and self.report_is_due():
            self.report()

    def work(self):
        while not self.stop.wait(TICK):
            try:
                self.step()
            except Exception as error:  # noqa: BLE001 - the next step is still taken
                self.say("step", f"a step failed: {type(error).__name__}")

    # The queue.

    def read(self):
        with self.lock:
            self.unread, self.must_read = None, False
        self.began = self.clock()
        if self.asked_for:
            self.asked_for, self.obliged_at = False, self.began
        read_at = self.now()
        try:
            reading = self.read_queue(read_at)
        except Exception as error:  # noqa: BLE001 - the last good reading stays
            self.failed_at = self.clock()
            self.say("queue", f"the queue can't be read: {reason_of(error)}")
        else:
            self.reading, self.taken = reading, (read_at, self.began)
            self.failed_at = None
            self.unreported = True
            self.say("queue", "the queue can be read")

    def read_queue(self, read_at):
        """Return a reading in the report's shape, from the right daemon only."""
        self.check_daemon()
        rows = boards.read_queue()
        cards, _, held, held_slices, _ = boards.work_out(
            rows, read_at, self.repositories, self.projects, self.fallback
        )
        endings = self.endings(held_slices)
        self.check_daemon()
        if board := self.settings.everything_on:
            cards = [
                replace(card, board=board, kind="draft", issue=None) for card in cards
            ]
        return {
            "read_at": read_at.isoformat(),
            "cards": [
                {name: mended(value) for name, value in asdict(card).items()}
                for card in cards
            ],
            "held": sorted(mended(name) for name in held),
            "endings": endings,
        }

    def endings(self, held_slices):
        """Ask how the wanted work ended.

        What a minute isn't enough for waits for a later reading, and so does what can't
        be told. That is asked for last, so that it can't keep the others waiting.
        """
        told = []
        begun = self.clock()
        self.untold &= self.wanted
        for work in sorted(self.wanted, key=lambda work: (work in self.untold, work)):
            if self.clock() >= begun + MINUTE:
                break
            try:
                ended = boards.how_it_ended(*work, held_slices)
            except Exception as error:  # noqa: BLE001 - its card stays as it is
                self.untold.add(work)
                self.say("ending", f"an ending can't be told: {reason_of(error)}")
            else:
                self.untold.discard(work)
                project, item = work
                told.append({"project": project, "item": item, "ended": ended})
        if not self.untold:
            # So that the next ending that can't be told is logged, whatever the reason.
            self.said.pop("ending", None)
        return told

    def check_daemon(self):
        """Refuse another daemon, such as one started on an empty home."""
        try:
            _, said = exchange(self.settings.daemon, "GET", "/healthz", {})
        except (OSError, http.client.HTTPException) as error:
            raise Failed("OpenRig doesn't say who it is") from error
        found = parsed(said)
        if found is None:
            raise Failed("OpenRig doesn't say who it is")
        if (
            not isinstance(found, dict)
            or found.get("selfHostId") != self.settings.daemon_id
        ):
            raise Failed("this is another OpenRig")

    # The service.

    def report(self):
        self.called, self.unreported = self.clock(), False
        try:
            self.wanted, again = self.call()
        except Failed as error:
            self.say("service", f"the board service can't be used: {error}")
            return
        self.say("service", "the board service takes the reports")
        endings = self.reading["endings"] if self.reading else []
        brought = {(each["project"], each["item"]) for each in endings}
        self.asked_for = again or not self.wanted <= brought

    def sent_at(self):
        """Return a time that is later than the reading's by the reading's real age.

        The laptop's own clock may have been set since.
        """
        if self.taken is None:
            return self.now()
        read_at, began = self.taken
        return read_at + timedelta(seconds=self.clock() - began)

    def call(self):
        """Send the report and return what the service wants."""
        try:
            token = Path(self.settings.sender_token_file).read_text("utf-8").strip()
        except (OSError, ValueError) as error:
            raise Failed("its token can't be read") from error
        body = {
            "version": VERSION,
            "sent_at": self.sent_at().isoformat(),
            "reading": self.reading,
            "moves_filed": [],
        }
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }
        try:
            status, said = exchange(
                self.settings.service,
                "POST",
                "/v1/report",
                headers,
                json.dumps(body),
            )
        except (OSError, http.client.HTTPException, ValueError) as error:
            # The text of such an error can hold the token.
            raise Failed(type(error).__name__) from error
        said = parsed(said)
        if status == 409 and said == {"error": "older"}:
            self.asked_for = True
        if status != 200:
            raise Failed(f"HTTP {status}")
        return answer_of(said)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--settings", required=True, help="the settings file")
    args = parser.parse_args(argv)
    try:
        settings = load_settings(args.settings)
        cards = config.load_card_config()
    except (SettingsError, config.ConfigError) as error:
        print(f"boards_send: {error}", file=sys.stderr)
        return 2
    # Each `rig` asks the daemon whose identity is checked, and as nobody's seat.
    os.environ["OPENRIG_URL"] = settings.daemon
    for name in SEAT_VARIABLES:
        os.environ.pop(name, None)
    sender = Sender(settings, cards)
    # The handler only notes the signal: setting an event inside it could deadlock.
    received = []
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda number, frame: received.append(number))
    for task in (sender.follow, sender.work):
        threading.Thread(target=task, daemon=True).start()
    while not received:
        time.sleep(TICK)
    sender.stop.set()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
