"""Offline checks for the Claude fetch recorder's shared-log entry."""

import importlib.util
import io
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SOURCE = (
    ROOT / "mutants"
    if os.environ.get("MUTANT_UNDER_TEST") and ROOT.name != "mutants"
    else ROOT
)
sys.path.insert(0, str(SOURCE))
HOOK = SOURCE / "hooks" / "research-log.py"
from hooks.research_log_shared import registered_domain

SPEC = importlib.util.spec_from_file_location("hooks.research-log", HOOK)
research_log = importlib.util.module_from_spec(SPEC)
assert SPEC.loader
SPEC.loader.exec_module(research_log)
NOW = datetime(2030, 3, 5, 23, 30, tzinfo=timezone.utc).timestamp()
DAY = "2030-03-06"
URL = "https://docs.example.com/page"


class ResearchLogHookTests(unittest.TestCase):
    def run_case(self, payload, initial, expected, records):
        with tempfile.TemporaryDirectory() as directory:
            state_file = Path(directory) / "state.json"
            if initial is not None:
                state_file.write_text(json.dumps(initial))
            source = payload if isinstance(payload, str) else json.dumps(payload)
            zone = patch.dict(os.environ, {"TZ": "Etc/GMT-2", "RESEARCH_RUN": "topic"})
            zone.start()
            time.tzset()
            try:
                with (
                    patch.object(research_log, "STATE_FILE", state_file),
                    patch.object(research_log, "append_log") as append,
                    patch.object(research_log, "repository_name", return_value="repo"),
                    patch.object(research_log.time, "time", return_value=NOW),
                    patch.object(sys, "stdin", io.StringIO(source)),
                ):
                    self.assertEqual(research_log.main(), 0)
            finally:
                zone.stop()
                time.tzset()
            if expected is None:
                self.assertFalse(state_file.exists())
            else:
                self.assertEqual(json.loads(state_file.read_text()), expected)
            self.assertEqual([call.args[0] for call in append.call_args_list], records)

    def test_whole_state_and_log_for_fetch_search_and_skipped_inputs(self):
        def entry(count, errors, **more):
            return {
                "last_fetch": NOW,
                "day": DAY,
                "count_today": count,
                "consecutive_errors": errors,
                **more,
            }

        def session(sid="s1", started=NOW, fetches=1, searches=0):
            return {
                "id": sid,
                "started": started,
                "fetches": fetches,
                "searches": searches,
            }

        def payload(tool="WebFetch", url=URL, response="ok", sid="s1"):
            return {
                "tool_name": tool,
                "tool_input": {"url": url},
                "tool_response": response,
                "session_id": sid,
            }

        def record(url=URL, host="docs.example.com", via="webfetch", duration=None):
            return {
                "ts": "2030-03-05T23:30:00Z",
                "via": via,
                "host": host,
                "url": url[:300],
                "status": None,
                "duration_s": duration,
                "attempt": 1,
                "run": "topic",
                "repo": "repo",
                "archive": None,
            }

        old = entry(1, 0, last_fetch=NOW - 100)
        cases = (
            (
                "new fetch",
                payload(),
                None,
                {"domains": {"example.com": entry(1, 0)}, "session": session()},
                [record()],
            ),
            (
                "elapsed fetch",
                payload(),
                {
                    "domains": {"example.com": {**old, "pending_since": NOW - 2.5}},
                    "session": session(started=NOW - 100),
                },
                {
                    "domains": {"example.com": entry(2, 0, last_duration_ms=2500)},
                    "session": session(started=NOW - 100, fetches=2),
                },
                [record(duration=2.5)],
            ),
            (
                "zero elapsed fetch",
                payload(),
                {
                    "domains": {"example.com": {**old, "pending_since": NOW}},
                    "session": session(started=NOW - 100),
                },
                {
                    "domains": {"example.com": entry(2, 0, last_duration_ms=0)},
                    "session": session(started=NOW - 100, fetches=2),
                },
                [record(duration=0.0)],
            ),
            (
                "new day and session with error",
                payload(response={"error": "x"}, sid="s2"),
                {
                    "domains": {
                        "example.com": {
                            "last_fetch": NOW - 100,
                            "day": "2030-03-01",
                            "count_today": 7,
                            "consecutive_errors": 2,
                        }
                    },
                    "session": session(started=NOW - 100, fetches=9, searches=4),
                },
                {
                    "domains": {"example.com": entry(1, 3, last_error=NOW)},
                    "session": session("s2"),
                },
                [record()],
            ),
            (
                "rate limit",
                payload(response="HTTP 429"),
                None,
                {
                    "domains": {"example.com": entry(1, 1, last_error=NOW)},
                    "session": session(),
                },
                [record()],
            ),
            (
                "success clears error streak",
                payload(),
                {
                    "domains": {"example.com": entry(1, 2, last_fetch=NOW - 100)},
                    "session": session(started=NOW - 100),
                },
                {
                    "domains": {"example.com": entry(2, 0)},
                    "session": session(started=NOW - 100, fetches=2),
                },
                [record()],
            ),
            (
                "search increments existing session",
                payload(tool="WebSearch", url=""),
                {
                    "domains": {},
                    "session": session(started=NOW - 100, fetches=0, searches=1),
                },
                {
                    "domains": {},
                    "session": session(started=NOW - 100, fetches=0, searches=2),
                },
                [record(url="", host="")],
            ),
            (
                "search without session id",
                payload(tool="WebSearch", url="", sid=None),
                None,
                {"domains": {}, "session": session("unknown", fetches=0, searches=1)},
                [record(url="", host="")],
            ),
            (
                "connector fetch",
                payload(tool="mcp__claude_ai_Firecrawl__firecrawl_scrape"),
                None,
                {"domains": {"example.com": entry(1, 0)}, "session": session()},
                [record(via="firecrawl-connector")],
            ),
            (
                "long address",
                payload(url="https://docs.example.com/" + "x" * 310),
                None,
                {"domains": {"example.com": entry(1, 0)}, "session": session()},
                [record(url="https://docs.example.com/" + "x" * 310)],
            ),
            (
                "address without host",
                payload(url="example"),
                None,
                {"domains": {}, "session": session()},
                [record(url="example", host="")],
            ),
            ("invalid JSON", "{", None, None, []),
            ("other tool", payload(tool="Bash"), None, None, []),
        )
        for name, source, initial, expected, records in cases:
            with self.subTest(name=name):
                self.run_case(source, initial, expected, records)

    def test_registered_domain_groups_hosts(self):
        for host, expected in (
            ("docs.github.com", "github.com"),
            ("a.b.co.uk", "b.co.uk"),
            ("EXAMPLE.COM.", "example.com"),
            ("", ""),
        ):
            with self.subTest(host=host):
                self.assertEqual(registered_domain(host), expected)

    def test_webfetch_appends_to_shared_log(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory) / "state.json"
            payload = {
                "session_id": "session",
                "tool_name": "WebFetch",
                "tool_input": {"url": "https://docs.example.com/page"},
                "tool_response": {"content": "ok"},
            }
            with (
                patch.object(research_log, "STATE_FILE", state),
                patch.object(research_log, "append_log") as append,
                patch.object(research_log, "repository_name", return_value="repo"),
                patch.object(sys, "stdin", io.StringIO(json.dumps(payload))),
            ):
                self.assertEqual(research_log.main(), 0)
            record = append.call_args.args[0]
            self.assertEqual(record["via"], "webfetch")
            self.assertEqual(record["host"], "docs.example.com")
            self.assertEqual(record["repo"], "repo")
            self.assertIsNone(record["archive"])


if __name__ == "__main__":
    unittest.main()
