"""Keep the allowed project boards like the cards that reports bring."""

import argparse
import contextlib
import hashlib
import hmac
import json
import os
import re
import signal
import sys
import threading
import time
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import board_report
import board_write
import tomllib
from issue import single_line

BODY_LIMIT = 5_000_000
# How far ahead of the service's clock a reading may be.
AHEAD = timedelta(minutes=5)
# GitHub lists a new card seconds later, and a run that misses it makes a second one.
REST = timedelta(seconds=10)
AGAIN = timedelta(seconds=60)
LIMIT_PAUSE = timedelta(seconds=60)
# Nothing is written once the last report or its reading is this old.
QUIET = timedelta(minutes=10)
OLD = timedelta(minutes=20)
LASTING = timedelta(minutes=15)
# A move is sure once it has stayed this long, and a reading has arrived that was made
# after it was first seen. A report takes far less than REPORT_TIME to arrive.
SURE = timedelta(seconds=60)
REPORT_TIME = timedelta(seconds=10)
GH_SECONDS = 20
STOP_SECONDS = 25
TICK_SECONDS = 0.1


class SettingsError(Exception):
    """The settings file can't be used."""


@dataclass(frozen=True)
class Board:
    name: str
    owner: str
    number: int
    repositories: tuple


@dataclass
class Settings:
    listen: str
    port: int
    host: str
    github_token_file: str
    sender_token_sha256: str
    bot: str
    boards: tuple


def is_text(value):
    return isinstance(value, str) and value != ""


def is_number(value):
    return type(value) is int and value > 0


def is_port(value):
    return is_number(value) and value < 65536


def is_token_hash(value):
    # The hash of nothing is what a missing token file would give.
    return (
        isinstance(value, str)
        and re.fullmatch(r"[0-9a-f]{64}", value) is not None
        and value != hashlib.sha256(b"").hexdigest()
    )


def is_tables(value):
    return isinstance(value, list) and value != []


def is_repositories(value):
    if not isinstance(value, list) or not all(
        isinstance(name, str) and re.fullmatch(r"[^/\s]+/[^/\s]+", name)
        for name in value
    ):
        return False
    short = {name.partition("/")[2] for name in value}
    return len(short) == len(value)


SETTINGS = {
    "listen": is_text,
    "port": is_port,
    "host": is_text,
    "github_token_file": is_text,
    "sender_token_sha256": is_token_hash,
    "bot": is_text,
    "boards": is_tables,
}
BOARD_SETTINGS = {
    "name": is_text,
    "owner": is_text,
    "number": is_number,
    "repositories": is_repositories,
}


def checked(table, fields, prefix=""):
    """Require exactly these fields, each usable."""
    for name in fields:
        if name not in table:
            raise SettingsError(f"{prefix}{name}: missing")
    for name in table:
        if name not in fields:
            raise SettingsError(f"{prefix}{name}: unknown")
    for name, usable in fields.items():
        if not usable(table[name]):
            raise SettingsError(f"{prefix}{name}: not usable")
    return table


def load_settings(path):
    try:
        data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise SettingsError(f"{path}: {single_line(str(error))}") from error
    checked(data, SETTINGS)
    boards, names, addresses = [], set(), set()
    for index, table in enumerate(data["boards"]):
        prefix = f"boards[{index}]."
        if not isinstance(table, dict):
            raise SettingsError(f"{prefix}: not a table")
        checked(table, BOARD_SETTINGS, prefix)
        address = table["owner"].lower(), table["number"]
        if table["name"] in names or address in addresses:
            raise SettingsError(f"{prefix}name: the board is named twice")
        names.add(table["name"])
        addresses.add(address)
        boards.append(Board(**{**table, "repositories": tuple(table["repositories"])}))
    return Settings(**{**data, "boards": tuple(boards)})


@dataclass(frozen=True)
class Sighting:
    """A move that the runs have seen, and what is known about it."""

    move: board_write.Move
    seen: datetime
    sure: bool = False
    # Whether it is a request (True), is to be put back (False) or isn't decided.
    request: bool | None = None
    # When its history first couldn't be read.
    failed: datetime | None = None


def log(line, stream=None):
    """Write one line; a log that can't be written stops nothing."""
    line = "".join(each if each.isprintable() else "?" for each in line)
    with contextlib.suppress(OSError, ValueError):
        print(line, file=stream or sys.stdout, flush=True)


def utc_now():
    return datetime.now(timezone.utc)


def aged(before, reasons, now):
    """Give each problem the time since which it has lasted without a break."""
    return {
        key: (before[key][0] if key in before else now, reason)
        for key, reason in reasons.items()
    }


class Service:
    """The held reading, what is known from the runs, and the runs themselves."""

    def __init__(self, settings, now):
        self.settings = settings
        self.now = now
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.reading = None
        self.reported = None
        self.fresh = False
        # When the held reading arrived, and when the one of this run did.
        self.arrived = None
        self.used = None
        self.filed = frozenset()
        self.begun = None
        # A card made just before a restart may not be listed yet.
        self.ended = now()
        self.pause_until = None
        self.limited = False
        # For each board: card -> (since, reason), and the work whose ending it wants.
        self.failing = {}
        self.wanted = {}
        # For each board: a move's name -> its Sighting.
        self.moves = {}
        # Cards the settings leave out: (board, card) -> (since, reason).
        self.lost = {}

    def take(self, body):
        """Use one report and return the status and the answer."""
        try:
            report = board_report.parse(body)
        except board_report.OtherVersion:
            return 409, {"error": "protocol", "wants": board_report.VERSION}
        except board_report.ReportError as error:
            return 400, {"error": str(error)}
        now = self.now()
        reading = report.reading
        with self.lock:
            if reading:
                if reading.read_at - now > AHEAD:
                    return 400, {"error": "reading.read_at"}
                if self.reading and reading.read_at < self.reading.read_at:
                    return 409, {"error": "older"}
                if not self.reading or reading.read_at > self.reading.read_at:
                    self.reading = reading
                    self.arrived = now
                    self.fresh = True
            self.filed = report.moves_filed
            self.reported = now
            return 200, self.answer(now)

    def answer(self, now):
        known = {
            (board, card): problem
            for board, cards in self.failing.items()
            for card, problem in cards.items()
        }
        known.update(self.lost)
        wanted = set().union(*self.wanted.values())
        sightings = [
            (board, sighting)
            for board, named in self.moves.items()
            for sighting in named.values()
        ]
        moves = [
            {
                "name": sighting.move.name,
                "board": board,
                "card": sighting.move.card,
                "from": sighting.move.source,
                "to": sighting.move.target,
                "at": sighting.move.at,
            }
            for board, sighting in sightings
            if sighting.request
        ]
        return {
            "version": board_report.VERSION,
            "endings_wanted": [
                {"project": project, "item": item} for project, item in sorted(wanted)
            ],
            "problems": [
                {"board": board, "card": card, "reason": reason}
                for (board, card), (since, reason) in sorted(known.items())
                if now - since >= LASTING
            ],
            "moves": sorted(moves, key=lambda move: (move["board"], move["card"])),
            # No reading has arrived that could have been made after the first sighting.
            "read_again": any(
                self.arrived - sighting.seen < REPORT_TIME for _, sighting in sightings
            ),
        }

    def too_old(self, reading):
        now = self.now()
        return now - self.reported >= QUIET or now - reading.read_at >= OLD

    def due(self):
        """Return the reading to write now, or None."""
        now = self.now()
        with self.lock:
            reading = self.reading
            if (
                reading is None
                or now - self.ended < REST
                or (self.pause_until and now < self.pause_until)
                or (not self.fresh and self.begun and now - self.begun < AGAIN)
                or self.too_old(reading)
            ):
                return None
            self.fresh = False
            self.begun = now
            self.used = self.arrived
            return reading

    def step(self):
        """Do one run, if one is due."""
        reading = self.due()
        if reading is None:
            return
        self.limited = False
        try:
            self.run(reading)
        except Exception as error:  # noqa: BLE001 - no fault ends the service
            log(f"the run failed: {type(error).__name__}")
        finally:
            with self.lock:
                self.ended = self.now()
                if self.limited:
                    self.pause_until = self.ended + LIMIT_PAUSE

    def halted(self, reading):
        return self.stop.is_set() or self.too_old(reading)

    def misplaced(self, cards):
        """Split off the cards the settings leave out, and the work to leave alone."""
        repositories = {
            board.name: {full.partition("/")[2] for full in board.repositories}
            for board in self.settings.boards
        }
        kept, lost, held = [], {}, set()
        for card in cards:
            if card.board not in repositories:
                reason = "the board isn't in the settings"
            elif card.issue and card.issue[0] not in repositories[card.board]:
                reason = f"repository {card.issue[0]} isn't in the settings"
            else:
                kept.append(card)
                continue
            lost[card.board, card.name] = reason
            held.add(board_write.key_for(card))
            if card.issue:
                held.add(f"{card.issue[0]}#{card.issue[1]}")
        return kept, lost, held

    def github_options(self):
        """Read the token for this run; it reaches `gh` in its environment only."""
        try:
            token = Path(self.settings.github_token_file).read_text("utf-8").strip()
        except (OSError, ValueError) as error:
            raise board_write.BoardError("the GitHub token can't be read") from error
        if not token:
            raise board_write.BoardError("the GitHub token file is empty")
        return {"env": {**os.environ, "GH_TOKEN": token}, "timeout": GH_SECONDS}

    def run(self, reading):
        cards, lost, held = self.misplaced(reading.cards)
        with self.lock:
            self.lost = aged(self.lost, lost, self.now())
        try:
            options, unusable = self.github_options(), None
        except board_write.BoardError as error:
            options, unusable = None, error
        for board in self.settings.boards:
            if self.halted(reading):
                return
            with self.lock:
                filed = self.filed
            machine = {
                name
                for name, sighting in self.moves.get(board.name, {}).items()
                if sighting.request is False
            }
            try:
                if unusable:
                    raise unusable
                written = board_write.write_board(
                    board.name,
                    {"owner": board.owner, "number": board.number},
                    self.settings.bot,
                    dict.fromkeys(board.repositories, board.name),
                    cards,
                    held | reading.held,
                    lambda project, item: reading.endings.get((project, item)),
                    dry_run=False,
                    halted=lambda: self.halted(reading),
                    options=options,
                    undo=filed | machine,
                    clock=self.now,
                )
            except board_write.BoardError as error:
                self.board_failed(board.name, str(error))
                self.limited = "rate limit" in str(error).lower()
            except Exception as error:  # noqa: BLE001 - the next board is still written
                self.board_failed(board.name, f"the run failed: {type(error).__name__}")
            else:
                self.board_written(board.name, written)
                self.limited = written.rate_limited
                self.judge_moves(board, written, reading, options)
            if self.limited:
                return

    def board_failed(self, name, reason):
        """A board that couldn't be written keeps what was known about its cards."""
        log(f"{name}: not written: {reason}")
        with self.lock:
            before = self.failing.get(name, {})
            self.failing[name] = {**before, **aged(before, {"": reason}, self.now())}

    def board_written(self, name, written):
        if written.made or written.failed:
            said = "".join(
                f"; {change.label}: {reason}" for change, reason in written.failed
            )
            log(
                f"{name}: {len(written.made)} changed, {len(written.failed)} failed{said}"
            )
        with self.lock:
            before = self.failing.get(name, {})
            reasons = dict(written.plan.problems)
            reasons.update((change.card, reason) for change, reason in written.failed)
            # A card the run didn't reach keeps the problem it had.
            for change in written.untried:
                if change.card in before:
                    reasons[change.card] = before[change.card][1]
            self.failing[name] = aged(before, reasons, self.now())
            self.wanted[name] = written.plan.unconfirmed

    def judge_moves(self, board, written, reading, options):
        """Keep the sightings of this board's moves, and decide those that are sure."""
        before = self.moves.get(board.name, {})
        sightings = {}
        for move in written.plan.moves:
            old = before.get(move.name)
            if old is None:
                sightings[move.name] = Sighting(move, written.read_at)
                continue
            sure = old.sure or (
                written.read_at - old.seen >= SURE
                and self.used - old.seen >= REPORT_TIME
            )
            sighting = replace(old, move=move, sure=sure)
            if sure and sighting.request is None:
                if not move.issue_url:
                    sighting = replace(sighting, request=True)
                else:
                    sighting = self.ask_who_moved(board, sighting, reading, options)
            sightings[move.name] = sighting
        with self.lock:
            self.moves[board.name] = sightings

    def ask_who_moved(self, board, sighting, reading, options):
        """Read an issue's history once, unless GitHub has to be left alone."""
        if self.limited or self.halted(reading):
            return sighting
        try:
            another = board_write.moved_by_another(sighting.move, board.owner, options)
        except Exception as error:  # noqa: BLE001 - no history ends a run
            said = str(error)
            if not isinstance(error, board_write.IssueError):
                said = type(error).__name__
            log(
                f"{board.name}: {sighting.move.card}: its history can't be read: "
                f"{single_line(said)}"
            )
            self.limited = "rate limit" in said.lower()
            failed = sighting.failed or self.now()
            # A request too many is better than a card that stays wrong for good.
            given_up = self.now() - failed >= LASTING
            return replace(sighting, failed=failed, request=given_up or None)
        return replace(sighting, request=not another)

    def work(self):
        while not self.stop.wait(TICK_SECONDS):
            self.step()


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        log(f"a request failed: {type(sys.exc_info()[1]).__name__}")


class Handler(BaseHTTPRequestHandler):
    """One request. `service` and `timeout` are set by `serve`."""

    service = None

    def __getattr__(self, name):
        # Every method is answered here, so that none gets another status.
        if name.startswith("do_"):
            return self.receive
        raise AttributeError(name)

    def log_message(self, format, *args):
        pass

    def receive(self):
        length = self.headers.get(
            "Content-Length", "0" if self.command == "GET" else ""
        )
        if not re.fullmatch(r"[0-9]{1,20}", length):
            return self.refuse(400, {"error": "Content-Length"})
        if int(length) > BODY_LIMIT:
            return self.refuse(413, {"error": "too large"})
        # Closing with data unread can lose the answer, so read before any refusal.
        body = self.rfile.read(int(length))
        settings = self.service.settings
        if self.command != "POST" or self.path != "/v1/report":
            return self.refuse(404, {"error": "not found"})
        if self.headers.get("Host", "").lower() != settings.host.lower():
            return self.refuse(403, {"error": "host"})
        if self.headers.get("Origin") is not None:
            return self.refuse(403, {"error": "origin"})
        scheme, _, token = self.headers.get("Authorization", "").partition(" ")
        # Headers are read as Latin-1, which gives back the bytes that were sent.
        digest = hashlib.sha256(token.encode("latin-1")).hexdigest()
        known = hmac.compare_digest(digest, settings.sender_token_sha256)
        if scheme != "Bearer" or not known:
            return self.refuse(401, {"error": "token"})
        code, answer = self.service.take(body)
        if code != 200:
            return self.refuse(code, answer)
        self.send(code, answer)

    def refuse(self, code, answer):
        log(f"request refused: {code} {answer['error']}")
        self.send(code, answer)

    def send(self, code, answer):
        data = json.dumps(answer).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def serve(settings, now=utc_now, patience=10):
    """Return the service and its HTTP server, which listens already."""
    service = Service(settings, now)
    handler = type(
        "BoardHandler", (Handler,), {"service": service, "timeout": patience}
    )
    return service, Server((settings.listen, settings.port), handler)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--settings", required=True, help="the settings file")
    args = parser.parse_args(argv)
    try:
        settings = load_settings(args.settings)
    except SettingsError as error:
        log(f"boards_serve: {error}", sys.stderr)
        return 2
    try:
        service, server = serve(settings)
    except OSError as error:
        log(f"boards_serve: can't listen: {error}", sys.stderr)
        return 1
    # The handler only notes the signal: setting the event inside it could deadlock.
    signals = []
    for name in (signal.SIGTERM, signal.SIGINT):
        signal.signal(name, lambda number, frame: signals.append(number))
    log(f"listening on {settings.listen}:{server.server_port}")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    worker = threading.Thread(target=service.work, daemon=True)
    worker.start()
    while not (signals or service.stop.is_set()):
        time.sleep(TICK_SECONDS)
    service.stop.set()
    worker.join(STOP_SECONDS)
    server.shutdown()
    server.server_close()
    if worker.is_alive():
        log("boards_serve: stopped before the run had ended", sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
