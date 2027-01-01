"""What lookup.py makes of each way gw.py can end."""

import json
import locale
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SOURCE = (
    ROOT / "mutants"
    if os.environ.get("MUTANT_UNDER_TEST") and ROOT.name != "mutants"
    else ROOT
)
sys.path.insert(0, str(SOURCE / "skills/research/scripts"))
sys.path.insert(0, str(SOURCE))

from skills.research.scripts import lookup

URL = "https://api.github.com/advisories"
NAME = "GitHub advisories"


class GatewayAnswerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.text = None
        self.code = 0
        self.stderr = ""
        self.runs = 0
        for change in (
            mock.patch.dict(os.environ, {"SECOND_BRAIN": str(self.root)}),
            mock.patch.object(lookup.subprocess, "run", side_effect=self.run_gateway),
        ):
            change.start()
            self.addCleanup(change.stop)
        os.environ.pop("RESEARCH_RUN", None)

    def run_gateway(self, command, **_options):
        self.runs += 1
        self.path = Path(command[2])
        if self.text is not None:
            self.path.write_text(self.text, encoding="utf-8")
        return mock.Mock(returncode=self.code, stderr=self.stderr)

    def ask(self, url=URL, parts=("x",), **options):
        return lookup.gateway_response(
            "vuln", list(parts), NAME, url, root=self.root, **options
        )

    def envelope(self, **more):
        return {
            "url": URL,
            "requested_at": lookup.timestamp(),
            "status": 200,
            "body": "caf\u00e9",
            **more,
        }

    def test_end_without_an_answer(self):
        for code, stderr, failure, reason in (
            (2, "[gw] REFUSED h: Vaultwarden item unavailable: k", "not configured", 0),
            (2, "[gw] Vaultwarden session unavailable; run vu", "not configured", 0),
            (2, "[gw] contact email unavailable", "not configured", 0),
            (2, "[gw] contact email is not configured", "not configured", 0),
            (2, "[gw] REFUSED: private address", "refused", 0),
            (3, "[gw] REFUSED h: daily cap", "refused", 0),
            (4, "[gw] REFUSED h: quota", "refused", 0),
            (3, "[gw] item unavailable", "refused", 0),
            (1, "[gw] ERROR h: DNS", "error", 0),
            (1, "", "error", None),
            (1, "[gw] one\n\n  two \n", "error", "one\ntwo"),
        ):
            with self.subTest(code=code, stderr=stderr):
                self.code, self.stderr = code, stderr
                expected = stderr.removeprefix("[gw] ") if reason == 0 else reason
                self.assertEqual(
                    self.ask(),
                    lookup.RemoteResponse(
                        NAME, URL, None, None, False, failure, expected
                    ),
                )
                self.assertFalse(self.path.exists())

    def test_broken_answer_is_kept_for_a_look(self):
        self.text = "{half"
        self.assertEqual(self.ask().failure, "error")
        self.assertEqual(self.path.read_text(), "{half")

    def test_answer_that_is_no_object_is_none(self):
        self.text = "[]"
        self.assertIsNone(self.ask().envelope)

    def test_answer_is_saved_with_what_was_asked(self):
        for code, failure in ((0, None), (1, None), (3, "refused"), (4, "refused")):
            with self.subTest(code=code):
                sent = self.envelope()
                self.text, self.code = json.dumps(sent), code
                saved = {**sent, "lookup": {"kind": "vuln", "arguments": ["x"]}}
                answer = self.ask(fresh=True)
                self.assertEqual(
                    answer,
                    lookup.RemoteResponse(
                        NAME, URL, self.path, saved, False, failure, None
                    ),
                )
                self.assertEqual(
                    self.path.read_text(encoding="utf-8"),
                    json.dumps(saved, ensure_ascii=False),
                )

    def test_answer_does_not_depend_on_the_locale(self):
        before = locale.setlocale(locale.LC_ALL)
        self.addCleanup(locale.setlocale, locale.LC_ALL, before)
        locale.setlocale(locale.LC_ALL, "C")
        self.text = json.dumps(self.envelope(), ensure_ascii=False)
        self.assertEqual(self.ask().envelope["body"], "caf\u00e9")
        self.assertIn("caf\u00e9".encode(), self.path.read_bytes())

    def test_saved_answer_is_used_for_the_same_question_only(self):
        self.text = json.dumps(self.envelope())
        first = self.ask(subject="a")
        again = self.ask(subject="a")
        self.assertEqual(
            again, lookup.RemoteResponse(NAME, URL, first.path, first.envelope, True)
        )
        self.assertEqual(self.runs, 1)
        self.assertFalse(self.ask(subject="b").cached)
        self.assertFalse(self.ask(url=URL + "?page=2", subject="a").cached)
        self.assertFalse(self.ask(parts=("y",), subject="a").cached)
        self.assertFalse(self.ask(subject="a", fresh=True).cached)
        self.assertFalse(
            self.ask(subject="a", cache_validator=lambda _envelope: False).cached
        )


if __name__ == "__main__":
    unittest.main()
