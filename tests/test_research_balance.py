"""The gateway goes by the balance Firecrawl reports, and not by a count of its own."""

import io
import json
import os
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SOURCE = (
    ROOT / "mutants"
    if os.environ.get("MUTANT_UNDER_TEST") and ROOT.name != "mutants"
    else ROOT
)
sys.path.insert(0, str(SOURCE / "skills" / "research" / "scripts"))
sys.path.insert(0, str(SOURCE))

from skills.research.scripts import gw

HOST = "api.firecrawl.dev"
BALANCE_URL = "https://api.firecrawl.dev/v2/team/credit-usage"
SCRAPE_URL = "https://api.firecrawl.dev/v2/scrape"
END = "2027-01-19T03:00:49.530Z"
NOW = datetime(2027, 1, 1, 6, tzinfo=timezone.utc).timestamp()
# The whole answer of 2027-01-01, as the account gave it.
REAL = (
    '{"success":true,"data":{"remainingCredits":1211,"planCredits":1000,'
    '"billingPeriodStart":"2026-12-19T03:00:49.530Z",'
    '"billingPeriodEnd":"2027-01-19T03:00:49.530Z"}}'
)


def answer(credits):
    return REAL.replace("1211", str(credits))


class BalanceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.vault = self.root / "vault"
        self.state = self.root / "state.json"
        for change in (
            patch.object(gw, "STATE", self.state),
            patch.object(gw, "LOCK", self.root / "gateway.lock"),
            patch.object(gw, "public_address", return_value="140.82.112.6"),
            patch.object(gw, "credential", return_value="TEST_ONLY_SECRET"),
            patch.object(gw, "repository_name", return_value="a-repo"),
            patch.object(gw.time, "sleep"),
            patch.dict(
                os.environ, {"SECOND_BRAIN": str(self.vault), "RESEARCH_RUN": "a-run"}
            ),
        ):
            change.start()
            self.addCleanup(change.stop)
        self.balance = (0, REAL + "\n200 0.25")
        self.cost = 1
        self.asked = []
        self.pages = 0
        self.runs = 0

    def curl(self, command, *, input, capture_output, text, check, errors=None):
        self.assertEqual((capture_output, text, check), (True, True, False))
        self.assertNotIn("TEST_ONLY_SECRET", " ".join(command))
        self.assertIn('header = "Authorization: Bearer TEST_ONLY_SECRET"', input)
        if f'url = "{BALANCE_URL}"' in input:
            self.assertEqual(errors, "replace")
            self.asked.append(command)
            if isinstance(self.balance, Exception):
                raise self.balance
            return SimpleNamespace(returncode=self.balance[0], stdout=self.balance[1])
        self.assertIn(f'url = "{SCRAPE_URL}"', input)
        self.pages += 1
        Path(command[command.index("--output") + 1]).write_text(
            json.dumps({"creditsUsed": self.cost})
        )
        Path(command[command.index("--dump-header") + 1]).write_text(
            "HTTP/2 200\r\nContent-Type: application/json\r\n\r\n"
        )
        return SimpleNamespace(returncode=0, stdout="200 0.2 20 0.05")

    def request(self, at=NOW):
        """Send one page request and return its exit code and what it complained about."""
        self.runs += 1
        out = self.vault / "70_Research" / "_lookups" / f"reply-{self.runs}.json"
        stderr = io.StringIO()
        with (
            patch.object(gw.subprocess, "run", side_effect=self.curl),
            patch.object(gw.time, "time", return_value=at),
            redirect_stdout(io.StringIO()),
            redirect_stderr(stderr),
        ):
            code = gw.main([str(out), "--", SCRAPE_URL])
        return code, stderr.getvalue()

    def save(self, **entry):
        self.state.write_text(json.dumps({HOST: entry}))

    def entry(self):
        return json.loads(self.state.read_text())[HOST]

    def log(self):
        (path,) = (self.vault / "70_Research" / "_log").glob("*.jsonl")
        return [json.loads(line) for line in path.read_text().splitlines()]

    def test_old_count_over_the_plan_no_longer_stops_a_page(self):
        self.save(window_used=1048, window_end=NOW + 9999, window_seed_end=1.0)
        self.cost = 3
        self.assertEqual(self.request(), (0, ""))
        entry = self.entry()
        self.assertEqual(
            (entry["balance"], entry["balance_end"], entry["balance_at"]),
            (1208, END, NOW),
        )
        self.assertFalse([name for name in entry if name.startswith("window_")])
        self.assertEqual(entry["count"], 1)

    def test_balance_request_is_bounded_and_keeps_the_key_off_the_command_line(self):
        self.request()
        self.assertEqual(
            self.asked,
            [
                [
                    "/usr/bin/curl",
                    "-q",
                    "--silent",
                    "--connect-timeout",
                    "10",
                    "--max-time",
                    "15",
                    "--proto",
                    "=https",
                    "--noproxy",
                    "*",
                    "--resolve",
                    "api.firecrawl.dev:443:140.82.112.6",
                    "--max-filesize",
                    "5242880",
                    "--write-out",
                    "\n%{http_code} %{time_total}",
                    "--config",
                    "-",
                ]
            ],
        )

    def test_balance_request_is_logged_like_every_request(self):
        self.request()
        record = self.log()[0]
        self.assertTrue(record.pop("ts").endswith("Z"))
        self.assertTrue(record.pop("h"))
        self.assertEqual(
            record,
            {
                "via": "gw",
                "host": HOST,
                "url": BALANCE_URL,
                "status": 200,
                "duration_s": 0.25,
                "attempt": 1,
                "run": "a-run",
                "repo": "a-repo",
                "archive": None,
            },
        )
        self.assertEqual(len(self.log()), 2)

    def test_answer_holds_for_ten_minutes(self):
        for age, asked in ((0, 0), (599, 0), (600, 1), (-1, 1)):
            with self.subTest(age=age):
                self.asked.clear()
                self.save(balance=500, balance_end=END, balance_at=NOW - age)
                self.assertEqual(self.request(), (0, ""))
                self.assertEqual(len(self.asked), asked)
                self.assertEqual(self.entry()["balance"], 1210 if asked else 499)

    def test_balance_process_failure_does_not_stop_the_page(self):
        for failure in (
            OSError("curl could not start"),
            TimeoutError("curl timed out"),
        ):
            with self.subTest(failure=type(failure).__name__):
                self.state.unlink(missing_ok=True)
                self.balance = failure
                self.pages = 0
                code, warning = self.request()
                self.assertEqual(code, 0)
                self.assertIn("balance unknown, so the request goes ahead", warning)
                self.assertEqual(self.pages, 1)

    def test_reserve_is_the_line(self):
        for credits, code in ((101, 0), (100, 4), (0, 4)):
            with self.subTest(credits=credits):
                self.state.unlink(missing_ok=True)
                self.pages = 0
                self.balance = (0, answer(credits) + "\n200 0.25")
                refusal = (
                    f"[gw] REFUSED {HOST}: {credits} credits left and 100 are kept in "
                    f"reserve; the period ends {END}\n"
                )
                self.assertEqual(self.request(), (code, refusal if code else ""))
                self.assertEqual(self.pages, 0 if code else 1)
                self.assertEqual(
                    self.entry()["balance"], credits if code else credits - 1
                )

    def test_old_figure_at_the_reserve_is_asked_again_before_refusing(self):
        self.save(balance=100, balance_end="before", balance_at=NOW - 5)
        self.assertEqual(self.request(), (0, ""))
        self.assertEqual(len(self.asked), 1)
        self.assertEqual(self.entry()["balance"], 1210)

    def test_page_goes_ahead_when_the_balance_cannot_be_read(self):
        for returncode, stdout in (
            (28, "\n000 15.0"),
            (28, REAL + "\n200 15.0"),
            (0, REAL + "\n500 0.2"),
            (0, "<html>down</html>\n200 0.2"),
            (0, "[]\n200 0.2"),
            (0, '{"data":null}\n200 0.2'),
            (0, answer("null") + "\n200 0.2"),
            (0, answer("true") + "\n200 0.2"),
            (0, answer('"1211"') + "\n200 0.2"),
            (0, REAL.replace(f'"{END}"', "7") + "\n200 0.2"),
            (0, '{"data":{"remainingCredits":1211}}\n200 0.2'),
            (0, ""),
            (0, REAL),
        ):
            with self.subTest(returncode=returncode, stdout=stdout):
                self.pages = 0
                self.save(balance=90, balance_end=END, balance_at=NOW - 5)
                self.balance = (returncode, stdout)
                self.assertEqual(
                    self.request(),
                    (
                        0,
                        f"[gw] {HOST}: balance unknown, so the request goes ahead\n",
                    ),
                )
                self.assertEqual(self.pages, 1)
                self.assertFalse(
                    [name for name in self.entry() if name.startswith("balance")]
                )

    def test_failed_balance_request_is_logged_with_status_zero(self):
        self.balance = (28, "")
        self.request()
        self.assertEqual(
            [(line["status"], line["duration_s"]) for line in self.log()],
            [(0, 0.0), (200, 0.2)],
        )

    def test_locked_vault_still_gets_its_own_refusal(self):
        with patch.object(
            gw, "credential", side_effect=ValueError("Vaultwarden session unavailable")
        ):
            code, stderr = self.request()
        self.assertEqual(code, 2)
        self.assertIn(f"[gw] REFUSED {HOST}: Vaultwarden session unavailable\n", stderr)
        self.assertEqual((self.asked, self.pages), ([], 0))

    def test_answer_over_several_lines_is_read_whole(self):
        self.balance = (0, json.dumps(json.loads(REAL), indent=2) + "\n200 0.2")
        self.assertEqual(self.request(), (0, ""))
        self.assertEqual(self.entry()["balance"], 1210)

    def test_balance_request_is_logged_under_the_lock_already_held(self):
        with patch.object(gw, "append_log") as append:
            self.request()
        self.assertEqual(
            [call.kwargs for call in append.call_args_list], [{"lock_held": True}] * 2
        )

    def test_other_providers_are_not_asked(self):
        entry = {"window_used": 3}
        self.assertIsNone(gw.balance_refusal(entry, {}, {}, "h", "a", NOW))
        self.assertEqual(entry, {"window_used": 3})


class CountTests(unittest.TestCase):
    """What the other providers' own count does, which stays as it was."""

    def setUp(self):
        zone = patch.dict(os.environ, {"TZ": "America/Chicago"})
        zone.start()
        time.tzset()
        self.addCleanup(time.tzset)
        self.addCleanup(zone.stop)

    def test_calendar_month_ends_on_the_first_in_utc(self):
        month = {"window_calendar": "month"}
        for start, end in (
            ((2027, 1, 1, 2), (2027, 2, 1)),
            ((2026, 12, 31, 23), (2027, 1, 1)),
            ((2026, 11, 30, 23), (2026, 12, 1)),
        ):
            with self.subTest(start=start):
                self.assertEqual(
                    gw.window_end(
                        datetime(*start, tzinfo=timezone.utc).timestamp(), month
                    ),
                    datetime(*end, tzinfo=timezone.utc).timestamp(),
                )

    def test_other_windows_last_their_seconds(self):
        self.assertEqual(gw.window_end(100.0, {"window_seconds": 30}), 130.0)
        self.assertEqual(gw.window_end(100.0, {}), 100.0)
        self.assertEqual(
            gw.window_end(100.0, {"window_calendar": "day", "window_seconds": 5}), 105.0
        )

    def test_count_starts_with_the_first_request(self):
        entry = {}
        gw.count_use(entry, {"window_seconds": 30}, "h", b"", 200, 0)
        self.assertEqual(entry, {"window_end": 30, "window_used": 1})


class MarginTests(unittest.TestCase):
    """The saved quota state and the refusal are both observable outcomes."""

    def test_quota_boundaries_and_saved_state(self):
        reset = datetime.fromtimestamp(NOW + 5, timezone.utc).isoformat()
        cases = (
            (
                {"remaining_usd": 0.05, "usd_reset": NOW},
                {"daily_budget_usd": 1.0},
                None,
                {},
            ),
            (
                {"remaining_usd": 0.1, "usd_reset": NOW + 5},
                {"daily_budget_usd": 1.0},
                f"USD quota margin reached; resets {reset}",
                {"remaining_usd": 0.1, "usd_reset": NOW + 5},
            ),
            (
                {"remaining_usd": 0.05, "usd_reset": NOW + 5},
                {},
                None,
                {"remaining_usd": 0.05, "usd_reset": NOW + 5},
            ),
            (
                {
                    "limit": 10,
                    "remaining": 0,
                    "reset": NOW,
                    "window_end": NOW + 5,
                    "window_used": 50,
                },
                {"window_count": 50},
                None,
                {"window_end": 0, "window_used": 0},
            ),
            (
                {"window_end": NOW, "window_used": 50},
                {"window_count": 50},
                None,
                {"window_end": NOW, "window_used": 50},
            ),
            (
                {"window_end": NOW + 5, "window_used": 45},
                {"window_count": 50},
                f"local quota margin reached; resets {reset}",
                {"window_end": NOW + 5, "window_used": 45},
            ),
        )
        for starting, provider, expected, saved in cases:
            with self.subTest(starting=starting, provider=provider):
                entry = starting.copy()
                self.assertEqual(gw.margin_refusal(entry, provider, 0.1, NOW), expected)
                self.assertEqual(entry, saved)


class UsageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.log = self.root / "70_Research" / "_log" / "laptop-2027-01.jsonl"
        self.log.parent.mkdir(parents=True)
        for change in (
            patch.object(gw, "STATE", self.root / "state.json"),
            patch.object(gw, "LOCK", self.root / "gateway.lock"),
            patch.dict(
                os.environ, {"SECOND_BRAIN": str(self.root), "TZ": "America/Chicago"}
            ),
        ):
            change.start()
            self.addCleanup(change.stop)
        time.tzset()
        self.addCleanup(time.tzset)

    def usage(self, providers, state=None, lines=()):
        if state is not None:
            (self.root / "state.json").write_text(json.dumps(state))
        self.log.write_text("".join(json.dumps(line) + "\n" for line in lines))
        output = io.StringIO()
        now = datetime(2027, 1, 2, 3, tzinfo=timezone.utc)  # 1 January in Chicago

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return now if tz is None else now.astimezone(tz)

        with (
            patch.object(gw, "datetime", Clock),
            patch.object(gw.time, "time", return_value=now.timestamp()),
            patch.object(
                gw,
                "load_config",
                return_value={"gateway": {"margin": 0.1}, "providers": providers},
            ),
            redirect_stdout(output),
        ):
            self.assertEqual(gw.usage(), 0)
        return output.getvalue().splitlines()

    def test_requests_are_counted_by_local_day_and_month(self):
        def line(stamp, **more):
            return {"via": "gw", "host": "h", "ts": stamp, **more}

        self.assertEqual(
            self.usage(
                {},
                lines=[
                    line("2027-01-01T06:30:00Z"),
                    line("2027-01-02T02:00:00+00:00"),
                    line(datetime(2027, 1, 1, 12, tzinfo=timezone.utc).timestamp()),
                    line(datetime(2027, 1, 1, 13, tzinfo=timezone.utc).timestamp()),
                    line(1798783200),
                    line("2027-01-02T07:00:00Z"),
                    line("2027-01-01T05:30:00Z"),
                    line(datetime(2027, 1, 1, 5, tzinfo=timezone.utc).timestamp()),
                    line("2027-01-01T12:00:00Z", via="lookup"),
                    {"ts": "2027-01-01T12:00:00Z"},
                    line("2027-01-01T12:00:00Z", host="a"),
                    {"via": "gw", "ts": "2027-01-01T12:00:00Z"},
                ],
            ),
            [
                ": today=1 month=1 remaining=unknown margin=10%",
                "a: today=1 month=1 remaining=unknown margin=10%",
                "h: today=5 month=6 remaining=unknown margin=10%",
            ],
        )

    def test_each_kind_of_quota_has_its_own_figures(self):
        later = datetime(2027, 1, 3, tzinfo=timezone.utc).timestamp()
        now = datetime(2027, 1, 2, 3, tzinfo=timezone.utc).timestamp()
        self.assertEqual(
            self.usage(
                {
                    "dollars": {"daily_budget_usd": 2.0},
                    "fire": {"balance_reserve": 100},
                    "over": {"window_count": 50},
                    "unused": {"window_count": 50},
                    "window": {"window_count": 50},
                },
                {
                    "dollars": {"remaining_usd": 0.5},
                    "fire": {
                        "balance": 963,
                        "balance_end": END,
                        "balance_at": NOW,
                        "remaining": 7,
                    },
                    "foreign": {"remaining_usd": 0.25},
                    "over": {"window_used": 70, "window_end": later},
                    "ended": {"window_used": 3, "window_end": now},
                    "reported": {"limit": 5000, "remaining": 4000.0},
                    "both": {"remaining": 3, "remaining_usd": 0.25, "limit": "x"},
                    "unused": {"window_used": 9, "window_end": now},
                    "window": {"window_used": 9, "window_end": later},
                },
            ),
            [
                "both: today=0 month=0 remaining=3 margin=10%",
                "dollars: today=0 month=0 remaining=$0.5 margin=10% usd_margin=$0.2",
                "ended: today=0 month=0 remaining=unknown margin=10%",
                (
                    "fire: today=0 month=0 remaining=963 margin=10% reserve=100 "
                    f"read=2027-01-01T06:00:00Z period_end={END}"
                ),
                "foreign: today=0 month=0 remaining=$0.25 margin=10%",
                (
                    "over: today=0 month=0 remaining=unknown margin=10% "
                    "local_used=70/50 local_remaining=0 local_margin=5"
                ),
                (
                    "reported: today=0 month=0 remaining=4000.0 margin=10% "
                    "reported_margin=500"
                ),
                (
                    "unused: today=0 month=0 remaining=unknown margin=10% "
                    "local_used=0/50 local_remaining=50 local_margin=5"
                ),
                (
                    "window: today=0 month=0 remaining=unknown margin=10% "
                    "local_used=9/50 local_remaining=41 local_margin=5"
                ),
            ],
        )

    def test_provider_that_was_never_used(self):
        self.assertEqual(
            self.usage(
                {"fire": {"balance_reserve": 100}, "new": {"window_count": 20}},
                {"new": {"window_end": 9_999_999_999}},
            ),
            [
                "fire: today=0 month=0 remaining=unknown margin=10%",
                (
                    "new: today=0 month=0 remaining=unknown margin=10% "
                    "local_used=0/20 local_remaining=20 local_margin=2"
                ),
            ],
        )

    def test_balance_and_reported_quota_share_one_line(self):
        self.assertEqual(
            self.usage(
                {"fire": {"balance_reserve": 100}},
                {
                    "fire": {
                        "balance": 963,
                        "balance_end": END,
                        "balance_at": NOW,
                        "limit": 5000,
                    }
                },
            ),
            [
                (
                    "fire: today=0 month=0 remaining=963 margin=10% "
                    f"reserve=100 read=2027-01-01T06:00:00Z period_end={END} "
                    "reported_margin=500"
                )
            ],
        )


if __name__ == "__main__":
    unittest.main()
