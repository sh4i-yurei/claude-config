"""What `sweep-check.py` repeats from the vault check, on small vaults built for each test."""

import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SOURCE = (
    ROOT / "mutants"
    if os.environ.get("MUTANT_UNDER_TEST") and ROOT.name != "mutants"
    else ROOT
)
SWEEP = SOURCE / "skills/vault-sweep/scripts/sweep-check.py"
MODULE = "skills.vault-sweep.scripts.sweep-check"


@pytest.fixture
def sweep(tmp_path, monkeypatch, capsys):
    """Run the correctness section against a vault whose check prints the given text."""

    def run(stdout, stderr="", arguments=("--section", "correctness")):
        check = tmp_path / ".github/scripts/check.py"
        check.parent.mkdir(parents=True, exist_ok=True)
        # The stand-in answers only when it is asked for JSON, as the real check does.
        check.write_text(
            "import sys\n"
            f"sys.stderr.write({stderr!r})\n"
            f"sys.stdout.write({stdout!r} if sys.argv[1:] == ['--json'] else 'text report')\n",
            encoding="utf-8",
        )
        monkeypatch.setenv("SECOND_BRAIN", str(tmp_path))
        monkeypatch.setattr(sys, "argv", ["sweep-check.py", *arguments])
        spec = importlib.util.spec_from_file_location(MODULE, SWEEP)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        code = module.main()
        return code, capsys.readouterr().out

    return run


def finding(severity, path, message):
    return {"severity": severity, "path": path, "message": message}


def test_every_finding_of_the_vault_check_is_repeated(sweep):
    inbox = "sitting in the inbox for 30 days — file it or drop it"
    found = [
        finding("error", "00_Inbox/a.md", "no frontmatter"),
        finding("warning", "00_Inbox/b.md", inbox),
        finding("warning", "40_Reference/c.md", "reference note has no updated: field"),
    ]
    assert sweep(json.dumps(found)) == (
        1,
        (
            "== correctness (3)\n"
            "  00_Inbox/a.md\n      [error] no frontmatter\n"
            f"  00_Inbox/b.md\n      [warning] {inbox}\n"
            "  40_Reference/c.md\n      [warning] reference note has no updated: field\n"
            "\n3 finding(s) across 1 section(s).\n"
        ),
    )


def test_a_clean_vault_check_leaves_the_sweep_clean(sweep):
    assert sweep("[]") == (0, "Sweep check: clean.\n")


def test_a_vault_check_that_does_not_answer_in_json_is_a_finding(sweep):
    stderr = "  Traceback: " + "x" * 300 + "\n"
    said = ("Traceback: " + "x" * 300)[:200]
    assert sweep("not json", stderr) == (
        1,
        (
            "== correctness (1)\n"
            f"  vault-health\n      check.py did not return JSON: {said}\n"
            "\n1 finding(s) across 1 section(s).\n"
        ),
    )
