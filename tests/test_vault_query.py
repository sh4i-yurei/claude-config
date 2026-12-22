"""What `query.py status` shows, checked on small vaults built for each test."""

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SOURCE = (
    ROOT / "mutants"
    if os.environ.get("MUTANT_UNDER_TEST") and ROOT.name != "mutants"
    else ROOT
)
QUERY = SOURCE / "skills/vault-query/scripts/query.py"
MODULE = "skills.vault-query.scripts.query"
EARLIER_SECTIONS = """\
Projects — active:
  (none)
Projects — paused:
  (none)
Open buildlogs:
  (none)
Worth writing up (post: candidate):
  (none)
"""


def write(vault, path, *fields):
    """Write a note at `path` in the vault; with no fields it has no frontmatter."""
    note = vault / path
    note.parent.mkdir(parents=True, exist_ok=True)
    head = "\n".join(["---", *fields, "---", ""]) if fields else ""
    note.write_text(f"{head}Some text.\n", encoding="utf-8")


def run(monkeypatch, capsys, vault, *arguments):
    """Load query.py against the vault and return its exit code, stdout and stderr."""
    monkeypatch.setenv("SECOND_BRAIN", str(vault))
    monkeypatch.setattr(sys, "argv", ["query.py", *arguments])
    spec = importlib.util.spec_from_file_location(MODULE, QUERY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    code = module.main()
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def inbox(output):
    """The rows under the inbox heading, each split into its name and its folder."""
    lines = output.split("Inbox (unfiled):\n", 1)[1].splitlines()
    return [tuple(part.strip() for part in line.split("   ", 1)) for line in lines]


@pytest.fixture
def vault(tmp_path):
    folder = tmp_path / "vault"
    folder.mkdir()
    return folder


@pytest.fixture
def status(monkeypatch, capsys, vault):
    def rows():
        code, out, err = run(monkeypatch, capsys, vault, "status")
        assert (code, err) == (0, "")
        return inbox(out)

    return rows


def test_lists_notes_at_every_depth_with_their_folder(vault, status):
    write(vault, "00_Inbox/top.md", "type: note")
    write(vault, "00_Inbox/02_Remind_me/one-deep.md", "type: note")
    write(vault, "00_Inbox/01_Ideas/16_Tooling/two-deep.md", "type: note")
    write(vault, "00_Inbox/01_Ideas/16_Tooling/herdr/three-deep.md", "type: note")
    assert [tuple(row) for row in status()] == [
        ("three-deep", "01_Ideas/16_Tooling/herdr"),
        ("two-deep", "01_Ideas/16_Tooling"),
        ("one-deep", "02_Remind_me"),
        ("top",),
    ]


def test_leaves_out_every_readme(vault, status):
    write(vault, "00_Inbox/README.md", "type: reference")
    write(vault, "00_Inbox/01_Ideas/a.md", "type: note")
    write(vault, "00_Inbox/01_Ideas/README.md", "type: reference")
    write(vault, "00_Inbox/01_Ideas/z.md", "type: note")
    assert [row[0] for row in status()] == ["a", "z"]


def test_leaves_out_the_archive_whatever_its_notes_say(vault, status):
    write(vault, "00_Inbox/01_Ideas/kept.md", "type: note")
    write(vault, "00_Inbox/09_Archive/unmarked.md", "type: note")
    write(vault, "00_Inbox/09_Archive/2026/deeper.md", "type: note")
    write(vault, "00_Inbox/zz.md", "type: note")
    assert [row[0] for row in status()] == ["kept", "zz"]


def test_leaves_out_an_archive_inside_a_branch(vault, status):
    write(vault, "00_Inbox/01_Ideas/09_Archive/old.md", "type: note")
    write(vault, "00_Inbox/01_Ideas/kept.md", "type: note")
    assert [row[0] for row in status()] == ["kept"]


def test_leaves_out_a_done_note_that_was_never_moved(vault, status):
    write(vault, "00_Inbox/01_Ideas/a.md", "type: note")
    write(vault, "00_Inbox/01_Ideas/finished.md", "type: note", "status: done")
    write(vault, "00_Inbox/01_Ideas/z.md", "type: note", "status: active")
    write(vault, "00_Inbox/finished-too.md", "type: note", 'status: "done"')
    assert [row[0] for row in status()] == ["a", "z"]


def test_lists_a_note_without_frontmatter(vault, status):
    write(vault, "00_Inbox/03_Personal/bare.md")
    assert status() == [("bare", "03_Personal")]


def test_lists_both_notes_that_share_a_name(vault, status):
    write(vault, "00_Inbox/01_Ideas/same name.md", "type: note")
    write(vault, "00_Inbox/02_Remind_me/same name.md", "type: note")
    assert status() == [("same name", "01_Ideas"), ("same name", "02_Remind_me")]


def test_only_the_vaults_own_inbox_counts(vault, status):
    write(vault, "00_Before/early.md", "type: note")
    write(vault, "00_Inbox/kept.md", "type: note")
    write(vault, "40_Reference/00_Inbox/elsewhere.md", "type: reference")
    write(vault, "00_Inbox_old/01_Ideas/lookalike.md", "type: note")
    assert status() == [("kept",)]


def test_folder_names_above_the_vault_change_nothing(tmp_path, monkeypatch, capsys):
    vault = tmp_path / "00_Inbox/09_Archive/vault"
    write(vault, "00_Inbox/01_Ideas/kept.md", "type: note")
    write(vault, "40_Reference/other.md", "type: reference")
    _, out, _ = run(monkeypatch, capsys, vault, "status")
    assert inbox(out) == [("kept", "01_Ideas")]


@pytest.mark.parametrize(
    "path", [None, "00_Inbox/README.md", "00_Inbox/09_Archive/x.md"]
)
def test_an_inbox_with_nothing_unfiled_says_empty(vault, monkeypatch, capsys, path):
    if path:
        write(vault, path, "type: note")
    code, out, err = run(monkeypatch, capsys, vault, "status")
    assert (code, err) == (0, "")
    assert out == f"{EARLIER_SECTIONS}Inbox (unfiled):\n  (empty)\n"


def test_no_subcommand_prints_the_status(vault, monkeypatch, capsys):
    write(vault, "00_Inbox/01_Ideas/kept.md", "type: note")
    named = run(monkeypatch, capsys, vault, "status")
    assert run(monkeypatch, capsys, vault) == named
    assert inbox(named[1]) == [("kept", "01_Ideas")]


def test_the_other_sections_stay_as_they_were(vault, monkeypatch, capsys):
    write(vault, "10_Projects/11_A/Going.md", "type: project", "status: active")
    write(vault, "10_Projects/11_A/Resting.md", "type: project", "status: paused")
    write(vault, "10_Projects/19_Archive/Over.md", "type: project", "status: done")
    write(vault, "20_Buildlogs/open/open-log.md", "type: buildlog", "status: active")
    write(
        vault,
        "20_Buildlogs/told/told-outline.md",
        "type: buildlog",
        "status: done",
        "post: candidate",
    )
    write(
        vault,
        "40_Reference/other-kind.md",
        "type: reference",
        "status: paused",
        "post: candidate",
    )
    write(vault, "00_Inbox/01_Ideas/idea.md", "type: project", "status: simmering")
    _, out, _ = run(monkeypatch, capsys, vault, "status")
    assert out == (
        "Projects — active:\n  Going\n"
        "Projects — paused:\n  Resting\n"
        "Open buildlogs:\n  open\n"
        "Worth writing up (post: candidate):\n  told\n"
        "Inbox (unfiled):\n  idea   01_Ideas\n"
    )


def test_the_command_finds_the_vault_in_the_home_folder(tmp_path):
    source_root = ROOT.parent if ROOT.name == "mutants" else ROOT
    home = tmp_path / "home"
    write(home / "Documents/Second_Brain", "00_Inbox/01_Ideas/kept.md", "type: note")
    result = subprocess.run(
        [
            sys.executable,
            str(source_root / "skills/vault-query/scripts/query.py"),
            "status",
        ],
        check=False,
        cwd=tmp_path,
        env={"HOME": str(home), "PATH": os.environ["PATH"], "LANG": "C.UTF-8"},
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert (result.returncode, result.stderr) == (0, "")
    assert inbox(result.stdout) == [("kept", "01_Ideas")]


def test_a_missing_vault_is_reported(tmp_path, monkeypatch, capsys):
    missing = tmp_path / "nowhere"
    assert run(monkeypatch, capsys, missing, "status") == (
        1,
        "",
        f"vault not found: {missing}\n",
    )
