"""A page is asked for only when the site's robots.txt allows it."""

import json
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
sys.path.insert(0, str(SOURCE / "skills" / "research" / "scripts"))
sys.path.insert(0, str(SOURCE))

from skills.research.scripts import lookup

FIXTURES = ROOT / "tests" / "fixtures" / "research_robots"
ANSWERS = json.loads((FIXTURES / "firecrawl-answers.json").read_text())
SCRAPE = "https://api.firecrawl.dev/v2/scrape"
PAGE = {
    "success": True,
    "data": {
        "markdown": "A page with enough words to count as one. " * 5,
        "metadata": {"statusCode": 200, "title": "A page"},
    },
}
UNREAD = "robots.txt could not be read, so the page was not read"


def rules(text, status=200):
    return {"data": {"rawHtml": text, "metadata": {"statusCode": status}}}


class RobotsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.robots = ANSWERS["none"]
        self.page = {"status": 200, "body": PAGE}
        self.sent = []
        self.stderr = ""
        self.bright = {"status": 500, "body": ""}
        for change in (
            # Nothing may end up here, because every lookup is told its own folder.
            mock.patch.dict(os.environ, {"SECOND_BRAIN": str(self.root / "default")}),
            mock.patch.object(lookup, "public_address", return_value="93.184.216.34"),
            mock.patch.object(lookup.subprocess, "run", side_effect=self.gateway),
        ):
            change.start()
            self.addCleanup(change.stop)
        os.environ.pop("RESEARCH_RUN", None)

    def gateway(self, command, **options):
        """Stand in for gw.py: answer robots.txt and pages, or refuse when told to."""
        self.assertEqual(
            options, {"capture_output": True, "text": True, "check": False}
        )
        _python, _script, path, dashes, url, flag, body = command
        self.assertEqual((dashes, flag), ("--", "--json"))
        request = json.loads(body)
        self.assertEqual(body, json.dumps(request, separators=(",", ":")))
        self.sent.append((url, request))
        reply = self.robots if request["url"].endswith("/robots.txt") else self.page
        if "brightdata" in url:
            reply = self.bright
        if isinstance(reply, str):
            return mock.Mock(returncode=4, stderr=f"[gw] {reply}\n")
        Path(path).write_text(
            json.dumps(
                {
                    "url": url,
                    "requested_at": lookup.timestamp(),
                    "status": reply["status"],
                    "headers": {},
                    "body": reply["body"]
                    if isinstance(reply["body"], str)
                    else json.dumps(reply["body"]),
                }
            )
        )
        return mock.Mock(returncode=0, stderr=self.stderr)

    def read(self, url, **options):
        outcome = lookup.page_lookup([url], root=self.root / "vault", **options)
        self.assertEqual((outcome["kind"], outcome["query"]), ("page", {"url": url}))
        return outcome

    def forget_rules(self):
        for saved in (self.root / "vault/70_Research/_lookups").glob("*/robots/*.json"):
            saved.unlink()

    def asked(self):
        return [request["url"] for _url, request in self.sent]

    def assert_stopped(self, outcome, status, reason):
        self.assertEqual(
            (outcome["status"], outcome["answer"]), (status, {"reason": reason})
        )
        self.assertEqual(outcome["tried"][0]["reason"], reason)
        self.assertEqual(outcome["tried"][0]["status"], status)
        self.assertEqual(outcome["tried"][0]["source"], "robots.txt")
        self.assertEqual(len(outcome["tried"]), 1)
        self.assertIsNone(outcome["source"])
        self.assertEqual(len(self.sent), 1)

    def test_rules_are_read_as_the_standard_says(self):
        cases = json.loads((FIXTURES / "rfc9309-cases.json").read_text())
        self.assertEqual(len(cases), 30)
        for case in cases:
            text, problem = lookup.robots_text(rules(case["rules"]))
            self.assertIsNone(problem)
            for path, allowed in case["expected"].items():
                with self.subTest(case=case["name"], path=path):
                    name = lookup.robots_forbids(
                        text, "https://e.org" + path, [case["agent"]]
                    )
                    self.assertEqual(name, None if allowed else case["agent"])

    def test_forbidden_page_is_never_asked_for(self):
        self.robots = ANSWERS["python"]
        outcome = self.read("https://docs.python.org/dev/whatsnew/")
        self.assert_stopped(
            outcome,
            "refused",
            "robots.txt forbids this page for keepbreath.ing-research",
        )
        self.assertEqual(
            outcome["query"], {"url": "https://docs.python.org/dev/whatsnew/"}
        )
        self.assertIn("/robots/", outcome["tried"][0]["archive"])
        self.assertEqual(
            self.sent,
            [
                (
                    SCRAPE,
                    {
                        "url": "https://docs.python.org/robots.txt",
                        "formats": ["rawHtml"],
                        "maxAge": 0,
                    },
                )
            ],
        )

    def test_forbidden_page_ends_the_command_with_refused(self):
        self.robots = ANSWERS["python"]
        with mock.patch("builtins.print"), mock.patch.object(lookup, "log_local"):
            self.assertEqual(lookup.main(["page", "https://docs.python.org/dev/"]), 4)

    def test_allowed_page_is_read_after_the_rules(self):
        self.robots = ANSWERS["python"]
        outcome = self.read("https://docs.python.org/3/library/os.html?highlight=a")
        self.assertEqual(outcome["status"], "found")
        self.assertEqual(
            self.asked(),
            [
                "https://docs.python.org/robots.txt",
                "https://docs.python.org/3/library/os.html?highlight=a",
            ],
        )

    def test_rules_see_the_query_of_the_page(self):
        self.robots = {"status": 200, "body": rules("User-agent: *\nDisallow: /*?\n")}
        self.assertEqual(self.read("https://example.com/a?b=1")["status"], "refused")
        self.assertEqual(self.read("https://example.com/a")["status"], "found")

    def test_address_a_browser_would_change_is_refused(self):
        self.robots = ANSWERS["python"]
        for url in (
            "https://docs.python.org/3/../dev/whatsnew/",
            "https://docs.python.org/3/%2e%2e/dev/whatsnew/",
            "https://docs.python.org/3/.%2E/dev/whatsnew/",
            "https://docs.python.org/./dev/",
            "https://docs.python.org/3/..",
            "https://docs.python.org/3\\..\\dev/whatsnew/",
            "https://docs.python.org/3/a b",
            "https://docs.python.org/3/.\t./dev/",
            "https://docs.python.org/3/a\x7f",
        ):
            with self.subTest(url=url):
                outcome = lookup.page_lookup([url], root=self.root / "vault")
                self.assertEqual(
                    (outcome["status"], outcome["answer"], outcome["tried"]),
                    (
                        "refused",
                        {
                            "reason": "a dot segment, backslash or space makes the "
                            "address ambiguous"
                        },
                        [{"source": "routing", "status": "refused", "http": None}],
                    ),
                )
                self.assertIsNone(outcome["source"])
                self.assertEqual(self.sent, [])
                self.assertEqual(outcome["query"], {"url": lookup.normalize_url(url)})
                self.assertEqual(outcome["kind"], "page")

    def test_dots_inside_a_name_are_fine(self):
        for url in (
            "https://example.com/v1..2/a.b",
            "https://example.com/...",
            "https://example.com/a?next=../b",
        ):
            with self.subTest(url=url):
                self.assertEqual(self.read(url)["status"], "found")

    def test_page_web_site_without_rules_is_not_mistaken_for_rules(self):
        self.robots = {"status": 200, "body": rules("<html>Welcome</html>")}
        self.assertEqual(self.read("https://example.com/a")["status"], "found")

    def test_unknown_balance_shows_in_the_answer(self):
        warning = "api.firecrawl.dev: balance unknown, so the request goes ahead"
        self.stderr = f"[gw] pacing api.firecrawl.dev: waiting 6.0s\n[gw] {warning}\n"
        outcome = self.read("https://example.com/a")
        self.assertEqual(outcome["status"], "found")
        self.assertEqual(outcome["tried"][0]["reason"], warning)
        self.stderr = "[gw] pacing api.firecrawl.dev: waiting 6.0s\n"
        outcome = self.read("https://example.com/b")
        self.assertNotIn("reason", outcome["tried"][0])

    def test_page_that_expires_during_the_lookup_is_still_the_saved_one(self):
        self.read("https://example.com/a")
        self.sent.clear()
        found = lookup.newest_cached_envelope
        answers = iter([True, False])

        def once(*arguments, **options):
            return found(*arguments, **options) if next(answers) else None

        with mock.patch.object(lookup, "newest_cached_envelope", side_effect=once):
            self.assertTrue(self.read("https://example.com/a")["cached"])
        self.assertEqual(self.sent, [])

    def test_rules_for_the_page_service_count_too(self):
        self.robots = {
            "status": 200,
            "body": rules("User-agent: FirecrawlAgent\nDisallow: /\n"),
        }
        self.assert_stopped(
            self.read("https://example.com/a"),
            "refused",
            "robots.txt forbids this page for FirecrawlAgent",
        )

    def test_site_without_robots_txt_may_be_read(self):
        for status in (404, 410):
            with self.subTest(status=status):
                self.robots = {
                    "status": 200,
                    "body": rules("User-agent: *\nDisallow: /\n", status),
                }
                outcome = self.read("https://example.com/a", fresh=True)
                self.assertEqual(outcome["status"], "found")

    def test_rules_that_cannot_be_read_stop_the_page(self):
        for body, problem in (
            (rules("", 403), "the site answered 403"),
            (rules("", 503), "the site answered 503"),
            (rules("User-agent: *\nAllow: /\n", 199), "the site answered 199"),
            (rules("User-agent: *\nAllow: /\n", 300), "the site answered 300"),
            (rules(None), "the site answered 200"),
            (
                rules("<html><pre>User-agent: *\nDisallow: /x\n</pre></html>"),
                "the rules came back as a web page",
            ),
            (
                rules("\n <pre>USER-AGENT: *\nDisallow: /x\n</pre>"),
                "the rules came back as a web page",
            ),
            ({"data": {"rawHtml": "x", "metadata": {}}}, "no answer from the site"),
            ({"data": []}, "no answer from the site"),
        ):
            with self.subTest(body=body):
                self.sent.clear()
                self.robots = {"status": 200, "body": body}
                self.assert_stopped(
                    self.read("https://example.com/a"), "error", f"{UNREAD}: {problem}"
                )

    def test_site_firecrawl_will_not_read_is_left_alone(self):
        self.robots = ANSWERS["reddit"]
        outcome = self.read("https://www.reddit.com/r/selfhosted/")
        self.assert_stopped(outcome, "error", UNREAD)
        self.assertEqual(outcome["tried"][0]["http"], 403)

    def test_missing_service_address_is_not_a_missing_robots_txt(self):
        self.robots = {"status": 404, "body": {}}
        self.assert_stopped(self.read("https://example.com/a"), "error", UNREAD)

    def test_gateway_refusal_is_passed_on(self):
        self.robots = "REFUSED api.firecrawl.dev: 90 credits left"
        self.assert_stopped(
            self.read("https://example.com/a"),
            "refused",
            f"{UNREAD}: REFUSED api.firecrawl.dev: 90 credits left",
        )

    def test_rules_are_kept_for_a_day_and_asked_again_when_fresh(self):
        self.read("https://example.com/a")
        self.read("https://example.com/b")
        robots = "https://example.com/robots.txt"
        self.assertEqual(self.asked().count(robots), 1)
        self.read("https://example.com/c", fresh=True)
        self.assertEqual(self.asked().count(robots), 2)
        later = lookup.utc_now() + lookup.timedelta(days=1, minutes=1)
        with mock.patch.object(lookup, "utc_now", return_value=later):
            self.read("https://example.com/d")
        self.assertEqual(self.asked().count(robots), 3)

    def test_unreadable_rules_are_not_kept(self):
        self.robots = {"status": 200, "body": rules("", 503)}
        self.read("https://example.com/a")
        self.robots = ANSWERS["none"]
        self.assertEqual(self.read("https://example.com/a")["status"], "found")

    def test_saved_page_needs_no_request_at_all(self):
        first = self.read("https://example.com/a")
        self.forget_rules()
        self.robots = {"status": 200, "body": rules("User-agent: *\nDisallow: /\n")}
        self.sent.clear()
        outcome = self.read("https://example.com/a")
        self.assertEqual(outcome, {**first, "cached": True})
        self.assertEqual(outcome["source"]["name"], "Firecrawl scrape")
        self.assertEqual(self.sent, [])
        (log,) = (self.root / "default/70_Research/_log").glob("*.jsonl")
        record = json.loads(log.read_text().splitlines()[-1])
        self.assertEqual((record["via"], record["url"]), ("lookup", SCRAPE))
        self.assertTrue(record["archive"].startswith("70_Research/_lookups/"))
        self.assertEqual(
            self.read("https://example.com/a", fresh=True)["status"], "refused"
        )

    def test_saved_page_of_another_paper_does_not_count(self):
        paper = {"cache_kind": "fulltext", "subject": "10.1/a"}
        self.read("https://example.com/a", **paper)
        self.forget_rules()
        self.sent.clear()
        self.assertTrue(self.read("https://example.com/a", **paper)["cached"])
        self.assertEqual(self.sent, [])
        self.robots = {"status": 200, "body": rules("User-agent: *\nDisallow: /\n")}
        paper["subject"] = "10.1/b"
        self.assertEqual(
            self.read("https://example.com/a", **paper)["status"], "refused"
        )

    def test_saved_answer_that_is_no_page_is_asked_for_again(self):
        self.page = {"status": 200, "body": rules("x", 404)}
        for _ in range(2):
            self.assertEqual(self.read("https://example.com/a")["status"], "not found")
        self.assertEqual(self.asked().count("https://example.com/a"), 2)

    def test_page_saved_by_bright_data_is_not_taken_for_firecrawls(self):
        self.bright = {"status": 200, "body": "Words of a page that was read. " * 9}
        self.page = {"status": 500, "body": {}}
        self.assertEqual(self.read("https://example.com/a")["status"], "found")
        self.forget_rules()
        self.sent.clear()
        outcome = self.read("https://example.com/a")
        self.assertEqual(outcome["source"]["name"], "Bright Data")
        self.assertEqual(
            self.asked(), ["https://example.com/robots.txt", "https://example.com/a"]
        )

    def test_bright_data_answer_with_firecrawl_shape_is_not_a_saved_firecrawl_page(
        self,
    ):
        target = "https://example.com/a"
        root = self.root / "vault"
        path = lookup.reserve_archive_path("page", [target], root=root)
        path.write_text(
            json.dumps(
                {
                    "lookup": lookup.lookup_identity("page", [target]),
                    "url": "https://api.brightdata.com/request",
                    "requested_at": lookup.timestamp(),
                    "status": 200,
                    "headers": {},
                    "body": json.dumps(PAGE),
                }
            )
        )
        outcome = self.read(target)
        self.assertEqual(outcome["status"], "found")
        self.assertEqual(outcome["source"]["name"], "Firecrawl scrape")
        self.assertEqual(self.asked(), ["https://example.com/robots.txt", target])

    def test_rules_alone_are_kept_too(self):
        self.robots = ANSWERS["python"]
        for _ in range(2):
            blocked = lookup.robots_block(
                "https://docs.python.org/dev/", root=self.root / "vault"
            )
            self.assertEqual(blocked["status"], "refused")
        self.assertEqual(len(self.sent), 1)

    def test_missing_rules_are_no_rules(self):
        self.assertEqual(lookup.robots_text(rules("anything", 404)), ("", None))

    def test_default_folder_is_the_vault(self):
        for _ in range(2):
            outcome = lookup.page_lookup(["https://example.com/a"])
            self.assertEqual(outcome["status"], "found")
        self.assertTrue(outcome["cached"])
        self.assertEqual(
            sorted(path.name for path in (self.root / "default/70_Research").iterdir()),
            ["_log", "_lookups"],
        )

    def test_robots_is_no_lookup_of_its_own(self):
        with self.assertRaises(lookup.BadArguments):
            lookup.dispatch("robots", ["https://example.com"])


if __name__ == "__main__":
    unittest.main()
