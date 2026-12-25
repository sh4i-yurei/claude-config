"""Under mutation testing, the guard's tests start the original hook.

mutmut keeps every mutant of a file in one file, and Python compiles a script again
each time it starts it. For the guard that file is over 7 MB, so each start cost about
1.5 seconds more, and the tests start the hook about 1,900 times. A started hook can't
kill a mutant anyway: it runs as __main__, and mutmut names a mutant by its module.
"""

import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
SOURCE_ROOT = ROOT.parent if ROOT.name == "mutants" else ROOT
MAIN = '\nif __name__ == "__main__":\n'


def copy_repository(target, marker):
    """Copy what the guard's tests read, with a hook that records its start and stops."""
    for name in ("hooks", "vendor", "tests"):
        shutil.copytree(
            SOURCE_ROOT / name,
            target / name,
            ignore=shutil.ignore_patterns("__pycache__"),
        )
    hook = target / "hooks/git-guard.py"
    text = hook.read_text()
    assert text.count(MAIN) == 1
    record = f"    open({str(marker)!r}, 'a').close()\n    sys.exit(1)\n"
    hook.write_text(text.replace(MAIN, MAIN + record))


@pytest.mark.parametrize(
    "tests",
    [
        "test_git_guard.py",
        "test_vault_guard.py::VaultGuardTests::test_gh_version_allowed_for_both_agents",
        "test_git_guard_round3.py::test_round3_regressions",
    ],
)
def test_mutation_run_starts_the_original_hook(tmp_path, tests):
    original, mutated = tmp_path / "original-started", tmp_path / "mutated-started"
    repository = tmp_path / "repository"
    copy_repository(repository, original)
    copy_repository(repository / "mutants", mutated)
    run = subprocess.run(
        [sys.executable, "-m", "pytest", "-qx", f"tests/{tests}"],
        cwd=repository / "mutants",
        env={
            "PATH": os.environ["PATH"],
            "HOME": os.environ["HOME"],
            "PYTHONUSERBASE": os.environ["PYTHONUSERBASE"],
            "MUTANT_UNDER_TEST": "",
        },
        capture_output=True,
        text=True,
    )
    started = (original.exists(), mutated.exists())
    assert started == (True, False), run.stdout + run.stderr
