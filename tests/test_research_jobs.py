"""What each Claude job of the research tool is started with, seen by a stand-in program."""

import json
import os
import shutil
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

from skills.research.scripts import research

TOPIC = "test-jobs"
RESULT = {
    "type": "result",
    "subtype": "success",
    "is_error": False,
    "result": "Done.",
    "total_cost_usd": 0.25,
}
# The stand-in records how it was started, then prints the reply beside it.
CLAUDE = """#!{python}
import json, os, sys
from pathlib import Path
here = Path({folder!r})
(here / "started.json").write_text(json.dumps(
    {{"argv": sys.argv[1:], "cwd": os.getcwd(), "env": sorted(os.environ),
      "run": os.environ.get("RESEARCH_RUN")}}))
sys.stdout.write((here / "reply").read_text())
sys.stderr.write("a warning")
sys.exit(int((here / "status").read_text()))
"""


class ResearchJobTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "vault"
        self.bin = Path(temp.name).resolve() / "bin"
        self.root.mkdir()
        self.bin.mkdir()
        self.program = self.bin / "claude"
        self.program.write_text(
            CLAUDE.format(python=sys.executable, folder=str(self.bin))
        )
        self.program.chmod(0o755)
        self.reply(RESULT)
        path = mock.patch.dict(
            os.environ, {"PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}"}
        )
        path.start()
        self.addCleanup(path.stop)
        self.assertEqual(shutil.which("claude"), str(self.program))

    def reply(self, *events, status=0):
        text = "\n".join(json.dumps(event) for event in events)
        (self.bin / "reply").write_text(text)
        (self.bin / "status").write_text(str(status))

    def started(self):
        return json.loads((self.bin / "started.json").read_text())

    def option(self, name):
        argv = self.started()["argv"]
        self.assertEqual(argv.count(name), 1, name)
        return argv[argv.index(name) + 1]

    def options(self):
        """Every option the job got, with its value, apart from its model and effort."""
        found = {}
        for word in self.started()["argv"]:
            if word.startswith("--") or word == "-p":
                self.assertNotIn(word, found)
                found[word] = []
            else:
                found[list(found)[-1]].append(word)
        found.pop("--model", None)
        found.pop("--effort", None)
        return found

    def settings(self, **agent):
        config = {
            "agent": {
                "command": str(self.program),
                "model": "a-model",
                "effort": "low",
                "disallowed_tools": ["WebFetch", "Task"],
                **agent,
            }
        }
        patch = mock.patch.object(research, "load_config", return_value=config)
        patch.start()
        self.addCleanup(patch.stop)

    def topic(self):
        sources = research.new_topic(
            TOPIC, "survey", "Question", root=self.root, today="2026-12-24"
        )
        archive = sources.parent / "raw" / "proof.json"
        archive.parent.mkdir(parents=True, exist_ok=True)
        archive.write_text("{}")
        text = sources.read_text().replace(research.PLACEHOLDER, "filled")
        row = f"| 1 | SUPPORTED | {archive.relative_to(self.root)} | none |"
        sources.write_text(
            text.replace("|---|---|---|---|\n", f"|---|---|---|---|\n{row}\n", 1)
        )
        return sources

    def assert_research_tier(self):
        self.assertEqual(self.option("--model"), "claude-sonnet-5-6")
        self.assertEqual(self.option("--effort"), "medium")

    def test_a_gather_round_runs_on_the_research_tier(self):
        self.topic()
        research.gather_once(TOPIC, cost_limit=1, root=self.root)
        self.assertIn("Run one gather round", self.option("-p"))
        self.assert_research_tier()

    def test_a_claim_check_runs_on_the_research_tier(self):
        self.topic()
        verdict = {"claim": 1, "supported": True, "passage": "{}", "reason": ""}
        self.reply({**RESULT, "structured_output": {"claims": [verdict]}})
        research.isolated_check(TOPIC, {1}, cost_limit=1, root=self.root)
        self.assertIn("Check only whether each claim", self.option("-p"))
        self.assert_research_tier()

    def test_writing_runs_on_the_research_tier(self):
        sources = self.topic()
        claims = research.ledger_claims(sources.read_text())
        research.record_checked_claims(sources, {1}, claims)
        # The stand-in writes no synthesis, so the writer refuses its answer afterwards.
        with (
            mock.patch.object(research, "LOCK_PATH", self.bin / "lock"),
            self.assertRaisesRegex(ValueError, "did not edit or write"),
        ):
            research.write_topic(TOPIC, cost_limit=1, root=self.root)
        self.assertIn("Write the synthesis", self.option("-p"))
        self.assert_research_tier()

    def test_the_model_and_effort_come_from_the_settings(self):
        self.settings()
        research.run_agent("prompt", ["Read"], 1, root=self.root)
        self.assertEqual(self.option("--model"), "a-model")
        self.assertEqual(self.option("--effort"), "low")

    def test_a_job_does_not_start_without_a_model_or_an_effort(self):
        for name in ("model", "effort"):
            with self.subTest(name=name):
                self.settings()
                del research.load_config()["agent"][name]
                with self.assertRaisesRegex(KeyError, name):
                    research.run_agent("prompt", ["Read"], 1, root=self.root)
                self.assertFalse((self.bin / "started.json").exists())

    def test_only_the_callers_effort_and_secrets_are_kept_from_the_job(self):
        self.settings()
        secrets = ("AN_API_KEY", "a_token", "MY_SECRET", "DB_PASSWORD", "BW_SESSION")
        words = ("KEY", "TOKEN", "SECRET", "PASSWORD", "SESSION")
        given = dict.fromkeys(secrets, "x")
        given |= {"CLAUDE_CODE_EFFORT_LEVEL": "max", "CLAUDE_CONFIG_DIR": "x"}
        given |= {"ANTHROPIC_BASE_URL": "x", "KEPT": "x"}
        with mock.patch.dict(os.environ, given):
            os.environ.pop("RESEARCH_RUN", None)
            caller = set(os.environ)
            research.run_agent("prompt", ["Read"], 1, root=self.root)
        names = set(self.started()["env"])
        kept = {n for n in caller if not any(word in n.upper() for word in words)}
        kept.remove("CLAUDE_CODE_EFFORT_LEVEL")
        self.assertLessEqual({"CLAUDE_CONFIG_DIR", "ANTHROPIC_BASE_URL", "KEPT"}, kept)
        # Python may add a locale variable of its own, so only the caller's names count.
        self.assertEqual(names & caller, kept)
        self.assertNotIn("RESEARCH_RUN", names)

    def test_a_plain_job_is_started_locked_down(self):
        self.settings()
        research.run_agent(
            "the prompt", ["Read", "Edit(//a)", "Edit(//b)"], 1.5, root=self.root
        )
        self.assertEqual(self.started()["cwd"], str(self.root))
        self.assertEqual(
            self.options(),
            {
                "--safe-mode": [],
                "--restricted": [],
                "-p": ["the prompt"],
                "--max-budget-usd": ["1.5"],
                "--allowedTools": ["Read,Edit(//a),Edit(//b)"],
                "--tools": ["Read,Edit"],
                "--strict-mcp-config": [],
                "--mcp-config": ['{"mcpServers":{}}'],
                "--disable-slash-commands": [],
                "--settings": ['{"disableAllHooks":true}'],
                "--disallowedTools": ["WebFetch,Task"],
                "--output-format": ["json"],
            },
        )

    def test_a_streaming_job_gets_its_schema_tools_folder_and_run(self):
        self.settings()
        folder = self.root / "elsewhere"
        folder.mkdir()
        research.run_agent("prompt", ["Read"], 1, root=self.root)
        plain = self.options()
        research.run_agent(
            "prompt",
            ["Read"],
            1,
            stream=True,
            schema={"type": "object", "properties": {}},
            root=self.root,
            run="a-run",
            working_directory=folder,
            enabled_tools=["Read", "Bash"],
        )
        self.assertEqual(
            self.options(),
            {
                **plain,
                "--output-format": ["stream-json"],
                "--verbose": [],
                "--json-schema": ['{"type":"object","properties":{}}'],
                "--tools": ["Read,Bash"],
            },
        )
        started = self.started()
        self.assertEqual(started["cwd"], str(folder))
        self.assertEqual(started["run"], "a-run")

    def test_a_job_runs_in_the_vault_when_no_folder_is_given(self):
        self.settings()
        with mock.patch.dict(os.environ, {"SECOND_BRAIN": str(self.root)}):
            research.run_agent("prompt", ["Read"], 1)
        self.assertEqual(self.started()["cwd"], str(self.root))

    def test_the_answer_is_read_from_the_last_event(self):
        self.settings()
        first = {"type": "system"}
        final = {**RESULT, "structured_output": {"claims": []}}
        expected = {
            "text": "Done.",
            "structured_output": {"claims": []},
            "cost_usd": 0.25,
            "error": False,
            "subtype": "success",
            "stderr": "a warning",
        }
        for stream, events in ((True, [first, final]), (False, [])):
            with self.subTest(stream=stream):
                self.reply(*(events or [final]))
                outcome = research.run_agent(
                    "prompt", ["Read"], 1, stream=stream, root=self.root
                )
                self.assertEqual(outcome, {**expected, "events": events})

    def test_an_answer_with_fields_missing_goes_by_the_exit_status(self):
        self.settings()
        for status in (0, 1):
            with self.subTest(status=status):
                self.reply({}, status=status)
                outcome = research.run_agent("prompt", ["Read"], 1, root=self.root)
                self.assertEqual(outcome["error"], bool(status))
                self.assertEqual(outcome["text"], "")

    def test_an_answer_that_says_it_failed_is_an_error(self):
        self.settings()
        self.reply({**RESULT, "is_error": True}, status=0)
        outcome = research.run_agent("prompt", ["Read"], 1, root=self.root)
        self.assertIs(outcome["error"], True)

    def test_an_unreadable_answer_is_refused(self):
        self.settings()
        for text in ("not json", "[]"):
            with self.subTest(text=text):
                (self.bin / "reply").write_text(text)
                with self.assertRaisesRegex(
                    ValueError, "^Claude returned invalid JSON$"
                ):
                    research.run_agent("prompt", ["Read"], 1, root=self.root)


if __name__ == "__main__":
    unittest.main()
