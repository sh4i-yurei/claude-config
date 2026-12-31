"""Public behavior of the machine setup command."""

import copy
from datetime import datetime, timedelta, timezone
import json
import locale
import os
from pathlib import Path
import re
import runpy
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import setup

PIECES = ("skills", "hooks", "rules", "roles")
STAMP = r"\.bak-\d{8}-\d{6}-\d{6}"
NOTICE_COMMAND = (
    "sh -c '[ -x ~/.local/bin/seat-handover ]"
    " && ~/.local/bin/seat-handover notice || true'"
)
NOTICE = {"type": "command", "command": NOTICE_COMMAND, "timeout": 10}
NOTICE_EVENTS = ("PostToolUse", "Stop")


def tracked(home):
    data = json.loads((ROOT / "user-settings.json").read_text())
    for groups in data["hooks"].values():
        for group in groups:
            for hook in group["hooks"]:
                hook["command"] = shlex.join(
                    [
                        str(home) + word[1:] if word.startswith("~/") else word
                        for word in shlex.split(hook["command"])
                    ]
                )
    return data


def settings(home):
    return home / ".claude" / "settings.json"


def expected_links(home, verb="Linked"):
    return [f"{verb}: {home}/.claude/{piece} -> {ROOT / piece}" for piece in PIECES]


def run(home, capsys):
    code = setup.main(["--home", str(home)])
    output = capsys.readouterr()
    assert code == 0
    assert output.err == ""
    return output.out.splitlines()


def assert_links(home):
    for piece in PIECES:
        link = home / ".claude" / piece
        assert link.is_symlink()
        assert link.resolve() == ROOT / piece


def test_empty_home_and_second_run(tmp_path, capsys):
    home = tmp_path / "empty"
    old_umask = os.umask(0o022)
    try:
        assert run(home, capsys) == expected_links(home) + [
            f"Created: {settings(home)}"
        ]
    finally:
        os.umask(old_umask)
    assert_links(home)
    path = settings(home)
    assert (
        path.read_text()
        == json.dumps(tracked(home), indent=2, ensure_ascii=False) + "\n"
    )
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    before = (path.read_bytes(), path.stat().st_mtime_ns)
    assert run(home, capsys) == expected_links(home, "OK") + [
        f"OK: {path} already holds the tracked settings"
    ]
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before
    assert not list((home / ".claude").glob("*.bak-*"))


def live(home, mode=0o644):
    path = settings(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.loads((ROOT / "tests/fixtures/setup/live-settings.json").read_text())
    for groups in data["hooks"].values():
        for group in groups:
            for hook in group["hooks"]:
                hook["command"] = hook["command"].replace("{home}", str(home))
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    path.chmod(mode)
    return data


def test_live_fixture_merge_and_layout(tmp_path, capsys):
    home = tmp_path / "live"
    original = live(home)
    old_bytes = settings(home).read_bytes()
    lines = run(home, capsys)
    assert lines[:4] == expected_links(home)
    assert re.fullmatch(re.escape(f"Backup: {settings(home)}") + STAMP, lines[4])
    assert lines[5:] == [f"Updated: {settings(home)}"]
    backup = Path(lines[4].removeprefix("Backup: "))
    assert backup.read_bytes() == old_bytes
    assert stat.S_IMODE(settings(home).stat().st_mode) == 0o644
    merged = json.loads(settings(home).read_text())
    assert list(merged) == [*original, "deniedMcpServers"]
    for key in ("env", "permissions", "statusLine", "theme"):
        assert merged[key] == original[key]
    assert '"theme": "café"' in settings(home).read_text()
    assert "\\u00e9" not in settings(home).read_text()
    expected = tracked(home)
    herdr = original["hooks"]["SessionStart"][1]
    rtk = original["hooks"]["PreToolUse"][3]
    assert list(merged["hooks"]) == [
        "SessionStart",
        "PreToolUse",
        "PostToolUse",
        "Stop",
        "PreCompact",
    ]
    assert merged["hooks"]["SessionStart"] == [
        herdr,
        *expected["hooks"]["SessionStart"],
    ]
    assert merged["hooks"]["PreToolUse"] == [rtk, *expected["hooks"]["PreToolUse"]]
    for event in ("PostToolUse", "Stop", "PreCompact"):
        assert merged["hooks"][event] == expected["hooks"][event]
    assert (
        settings(home).read_text()
        == json.dumps(merged, indent=2, ensure_ascii=False) + "\n"
    )
    before = (settings(home).read_bytes(), settings(home).stat().st_mtime_ns)
    assert run(home, capsys) == expected_links(home, "OK") + [
        f"OK: {settings(home)} already holds the tracked settings"
    ]
    assert (settings(home).read_bytes(), settings(home).stat().st_mtime_ns) == before
    assert list((home / ".claude").glob("settings.json.bak-*")) == [backup]


@pytest.mark.parametrize("mode", [0o640, 0o644])
def test_existing_mode_is_kept(tmp_path, capsys, mode):
    home = tmp_path / "mode"
    live(home, mode)
    run(home, capsys)
    assert stat.S_IMODE(settings(home).stat().st_mode) == mode


@pytest.fixture
def auckland(monkeypatch):
    monkeypatch.setenv("TZ", "Pacific/Auckland")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def test_backup_stamp_is_utc_under_another_zone(tmp_path, capsys, auckland):
    home = tmp_path / "zone"
    live(home)
    lines = run(home, capsys)
    found = re.search(r"\.bak-(\d{8}-\d{6})-\d{6}$", lines[4])
    stamped = datetime.strptime(found.group(1), "%Y%m%d-%H%M%S").replace(
        tzinfo=timezone.utc
    )
    assert abs(datetime.now(timezone.utc) - stamped) < timedelta(minutes=1)


def test_temporary_file_is_made_beside_the_settings(tmp_path, capsys, monkeypatch):
    home = tmp_path / "temp"
    live(home)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "missing"))
    lines = run(home, capsys)
    assert lines[-1] == f"Updated: {settings(home)}"
    assert not (tmp_path / "missing").exists()


@pytest.fixture
def ascii_locale():
    old = locale.setlocale(locale.LC_CTYPE)
    locale.setlocale(locale.LC_CTYPE, "C")
    yield
    locale.setlocale(locale.LC_CTYPE, old)


def test_utf8_settings_under_an_ascii_locale(tmp_path, capsys, ascii_locale):
    home = tmp_path / "ascii"
    locale.setlocale(locale.LC_CTYPE, "C.UTF-8")
    live(home)
    locale.setlocale(locale.LC_CTYPE, "C")
    run(home, capsys)
    assert '"theme": "café"' in settings(home).read_text(encoding="utf-8")


def test_help_prints_the_description(capsys):
    assert setup.main(["--help"]) == 0
    assert (
        "Link Claude's configuration and merge the tracked user settings."
        in capsys.readouterr().out
    )


def test_equal_data_with_different_layout_is_unchanged(tmp_path, capsys):
    home = tmp_path / "layout"
    path = settings(home)
    path.parent.mkdir(parents=True)
    text = json.dumps(tracked(home), indent=4, ensure_ascii=False) + "\n"
    path.write_text(text)
    before = path.stat().st_mtime_ns
    assert run(home, capsys) == expected_links(home) + [
        f"OK: {path} already holds the tracked settings"
    ]
    assert (path.read_text(), path.stat().st_mtime_ns) == (text, before)
    assert not list(path.parent.glob("*.bak-*"))


def test_attribution_replaced_and_missing_keys_appended(tmp_path, capsys):
    home = tmp_path / "keys"
    path = settings(home)
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            {
                "env": {"A": "1"},
                "attribution": {
                    "commit": "x",
                    "pr": "",
                    "sessionUrl": True,
                    "extra": 1,
                },
            }
        )
    )
    run(home, capsys)
    result = json.loads(path.read_text())
    assert list(result) == ["env", "attribution", "hooks", "deniedMcpServers"]
    assert result["attribution"] == tracked(home)["attribution"]
    assert result["hooks"] == tracked(home)["hooks"]


def test_mixed_group_keeps_unowned_entries(tmp_path, capsys):
    home = tmp_path / "mixed"
    path = settings(home)
    path.parent.mkdir(parents=True)
    group = {
        "matcher": "Bash",
        "hooks": [
            {"type": "command", "command": "rtk hook claude"},
            {
                "type": "command",
                "command": f"python3 {home}/.claude/hooks/git-guard.py --agent claude",
            },
            {"type": "command", "command": "echo kept"},
        ],
    }
    path.write_text(json.dumps({"hooks": {"PreToolUse": [group]}}))
    run(home, capsys)
    groups = json.loads(path.read_text())["hooks"]["PreToolUse"]
    assert groups[0] == {
        "matcher": "Bash",
        "hooks": [group["hooks"][0], group["hooks"][2]],
    }
    assert groups[1:] == tracked(home)["hooks"]["PreToolUse"]


def test_word_comparison_and_duplicate_removal(tmp_path, capsys):
    home = tmp_path / "words"
    path = settings(home)
    path.parent.mkdir(parents=True)
    original = {
        "hooks": {
            "PreToolUse": [
                {
                    "matcher": "other",
                    "hooks": [
                        {"command": "python3  ~/.claude/hooks/writing-style-gate.py"},
                        {
                            "command": f"python3 {home}/.claude/hooks/git-guard.py --agent claude"
                        },
                    ],
                }
            ],
            "PostToolUse": [
                {
                    "hooks": [
                        {
                            "command": f"bash '{home}/.claude/hooks/claude-autoformat.sh'"
                        },
                        {"command": "python3 ~/.claude/hooks/research-log.py"},
                        {"command": f"python3 {home}/.claude/hooks/research-log.py"},
                    ]
                }
            ],
        }
    }
    path.write_text(json.dumps(original))
    run(home, capsys)
    assert json.loads(path.read_text())["hooks"] == tracked(home)["hooks"]


def test_foreign_malformed_and_wrong_event_are_kept(tmp_path, capsys):
    home = tmp_path / "foreign"
    path = settings(home)
    path.parent.mkdir(parents=True)
    kept = [
        {"command": "python3 /opt/elsewhere/git-guard.py --agent claude"},
        {"command": f"python3 {home}/.claude/hooks/git-guard.py"},
        "x",
        {"command": "echo 'kept"},
    ]
    wrong = {"hooks": [{"command": f"python3 {home}/.claude/hooks/buildlog-stop.py"}]}
    path.write_text(
        json.dumps({"hooks": {"PreToolUse": [{"hooks": kept}], "SessionEnd": [wrong]}})
    )
    run(home, capsys)
    hooks = json.loads(path.read_text())["hooks"]
    assert hooks["PreToolUse"] == [
        {"hooks": kept},
        *tracked(home)["hooks"]["PreToolUse"],
    ]
    assert hooks["SessionEnd"] == [wrong]


def test_empty_event_and_removed_event_order(tmp_path, capsys):
    home = tmp_path / "events"
    path = settings(home)
    path.parent.mkdir(parents=True)
    stop = copy.deepcopy(tracked(home)["hooks"]["Stop"][0])
    path.write_text(json.dumps({"hooks": {"Notification": [], "Stop": [stop]}}))
    run(home, capsys)
    hooks = json.loads(path.read_text())["hooks"]
    assert list(hooks) == [
        "Notification",
        "PreToolUse",
        "PostToolUse",
        "Stop",
        "SessionStart",
        "PreCompact",
    ]
    assert hooks["Notification"] == []
    assert hooks["Stop"] == tracked(home)["hooks"]["Stop"]


def test_space_in_home_uses_shell_words(tmp_path, capsys):
    home = tmp_path / "my home"
    run(home, capsys)
    data = json.loads(settings(home).read_text())
    assert data["hooks"]["PreToolUse"][2]["hooks"][0]["command"] == (
        f"python3 '{home}/.claude/hooks/git-guard.py' --agent claude"
    )
    assert run(home, capsys) == expected_links(home, "OK") + [
        f"OK: {settings(home)} already holds the tracked settings"
    ]


def test_link_backups_and_correct_link(tmp_path, capsys):
    home = tmp_path / "links"
    folder = home / ".claude"
    folder.mkdir(parents=True)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (folder / "skills").symlink_to(elsewhere)
    (folder / "hooks").symlink_to(ROOT / "hooks")
    (folder / "rules").mkdir()
    (folder / "rules" / "kept").write_text("content")
    (folder / "roles").symlink_to(tmp_path / "missing")
    lines = run(home, capsys)
    assert len(lines) == 8
    for at, piece in ((0, "skills"), (3, "rules"), (5, "roles")):
        assert re.fullmatch(re.escape(f"Backup: {folder / piece}") + STAMP, lines[at])
        assert lines[at + 1] == expected_links(home)[PIECES.index(piece)]
    assert lines[2] == expected_links(home, "OK")[1]
    assert lines[7] == f"Created: {settings(home)}"
    assert Path(lines[0][8:]).resolve() == elsewhere
    assert (Path(lines[3][8:]) / "kept").read_text() == "content"
    assert Path(lines[5][8:]).readlink() == tmp_path / "missing"
    assert_links(home)
    assert run(home, capsys) == expected_links(home, "OK") + [
        f"OK: {settings(home)} already holds the tracked settings"
    ]


@pytest.mark.parametrize(
    "bad,reason",
    [
        ("folder-file", "unreadable settings"),
        ("symlink", "symlinked settings"),
        ("dangling", "symlinked settings"),
        ("directory", "unreadable settings"),
        ("bytes", "unreadable settings"),
        ("empty", "settings that are not a JSON object"),
        ("invalid", "settings that are not a JSON object"),
        ("array", "settings that are not a JSON object"),
        ("null", "settings that are not a JSON object"),
        ("hooks-array", "settings whose hooks are not an object of lists of groups"),
        ("hooks-string", "settings whose hooks are not an object of lists of groups"),
        ("event-object", "settings whose hooks are not an object of lists of groups"),
        ("group-string", "settings whose hooks are not an object of lists of groups"),
        ("bad-middle", "settings whose hooks are not an object of lists of groups"),
    ],
)
def test_refusals_happen_before_links(tmp_path, capsys, bad, reason):
    home = tmp_path / bad
    folder = home / ".claude"
    path = settings(home)
    if bad == "folder-file":
        home.mkdir()
        folder.write_text("kept")
    else:
        folder.mkdir(parents=True)
        if bad == "symlink":
            target = tmp_path / "valid.json"
            target.write_text("{}")
            path.symlink_to(target)
        elif bad == "dangling":
            path.symlink_to(tmp_path / "absent")
        elif bad == "directory":
            path.mkdir()
        elif bad == "bytes":
            path.write_bytes(b"\xff\xfe{")
        else:
            values = {
                "empty": "",
                "invalid": '{"a": ',
                "array": "[]",
                "null": "null",
                "hooks-array": '{"hooks": []}',
                "hooks-string": '{"hooks": "x"}',
                "event-object": '{"hooks": {"Stop": {}}}',
                "group-string": '{"hooks": {"Stop": ["x"]}}',
                "bad-middle": json.dumps(
                    {
                        "hooks": {
                            "PreToolUse": [{"hooks": []}],
                            "Stop": [{"matcher": "x"}],
                            "PreCompact": [{"hooks": []}],
                        }
                    }
                ),
            }
            path.write_text(values[bad])
    old = (
        None
        if bad in ("folder-file", "directory")
        else (path.read_bytes() if path.exists() and not path.is_symlink() else None)
    )
    link_target = path.readlink() if path.is_symlink() else None
    assert setup.main(["--home", str(home)]) == 1
    result = capsys.readouterr()
    assert result.out == ""
    assert result.err == f"Refusing to merge into {reason}: {path}\n"
    for piece in PIECES:
        assert not (folder / piece).exists()
    if bad == "folder-file":
        assert folder.read_text() == "kept"
    elif bad == "directory":
        assert path.is_dir() and not list(path.iterdir())
    elif link_target is not None:
        assert path.is_symlink() and path.readlink() == link_target
    else:
        assert path.read_bytes() == old


def test_home_resolution_environment_and_usage(tmp_path, monkeypatch, capsys):
    home = tmp_path / "default"
    monkeypatch.setenv("HOME", str(home))
    alien = tmp_path / "alien"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(alien))
    monkeypatch.setattr(sys, "argv", ["setup.py"])
    assert setup.main() == 0
    assert capsys.readouterr().out.splitlines() == expected_links(home) + [
        f"Created: {settings(home)}"
    ]
    assert not alien.exists()
    relative = tmp_path / "relative"
    monkeypatch.chdir(tmp_path)
    assert setup.main(["--home", "relative"]) == 0
    assert capsys.readouterr().out.splitlines() == expected_links(relative) + [
        f"Created: {settings(relative)}"
    ]
    real = tmp_path / "real"
    real.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(real)
    assert setup.main(["--home", str(alias)]) == 0
    assert capsys.readouterr().out.splitlines() == expected_links(real) + [
        f"Created: {settings(real)}"
    ]
    assert setup.main(["--unknown"]) == 2
    capsys.readouterr()
    assert not (tmp_path / "--unknown").exists()


def subprocess_env(tmp_path, home):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    wrapper = bin_dir / "python3"
    wrapper.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n')
    wrapper.chmod(0o755)
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "HOME": str(home),
        "PYTHONUSERBASE": os.environ["PYTHONUSERBASE"],
    }
    return env


@pytest.mark.parametrize("program", ["shell", "python"])
def test_program_entry_points(tmp_path, capsys, program):
    bash = shutil.which("bash")
    home = tmp_path / "program"
    command = (
        [bash, str(ROOT / "setup.sh")]
        if program == "shell"
        else [sys.executable, str(ROOT / "tools/setup.py")]
    ) + ["--home", str(home)]
    result = subprocess.run(
        command,
        cwd=tmp_path if program == "shell" else ROOT,
        env=subprocess_env(tmp_path, home),
        capture_output=True,
        text=True,
    )
    assert (result.returncode, result.stdout.splitlines(), result.stderr) == (
        0,
        expected_links(home) + [f"Created: {settings(home)}"],
        "",
    )
    assert_links(home)
    assert (
        settings(home).read_text()
        == json.dumps(tracked(home), indent=2, ensure_ascii=False) + "\n"
    )


def test_python_main_block_in_process(tmp_path, monkeypatch, capsys):
    home = tmp_path / "main-block"
    monkeypatch.setattr(sys, "argv", ["setup.py", "--home", str(home)])
    with pytest.raises(SystemExit) as caught:
        runpy.run_path(str(ROOT / "tools/setup.py"), run_name="__main__")
    assert caught.value.code == 0
    assert capsys.readouterr().out.splitlines() == expected_links(home) + [
        f"Created: {settings(home)}"
    ]
    assert_links(home)


def test_tracked_file_and_documentation():
    raw = (ROOT / "user-settings.json").read_text()
    data = json.loads(raw)
    assert raw == json.dumps(data, indent=2) + "\n"
    assert data["attribution"] == {"commit": "", "pr": "", "sessionUrl": False}
    assert list(data["hooks"]) == [
        "PreToolUse",
        "PostToolUse",
        "Stop",
        "SessionStart",
        "PreCompact",
    ]
    assert (
        sum(
            len(group["hooks"]) for groups in data["hooks"].values() for group in groups
        )
        == 13
    )
    for groups in data["hooks"].values():
        for group in groups:
            for hook in group["hooks"]:
                if hook["command"] == NOTICE_COMMAND:
                    # Its script belongs to workflow-engine, not to hooks/.
                    continue
                script = next(
                    word
                    for word in shlex.split(hook["command"])
                    if word.endswith((".py", ".sh"))
                )
                assert script.startswith("~/.claude/hooks/")
                assert (ROOT / "hooks" / Path(script).name).is_file()
    shell = (ROOT / "setup.sh").read_text().splitlines()
    assert shell[:2] == ["#!/usr/bin/env bash", "set -euo pipefail"]
    import tomllib

    config = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert config["tool"]["mutmut"]["also_copy"] == [
        "vendor",
        "README.md",
        ".github",
        "rules",
        "skills",
        ".mutation-survivors.yml",
        "user-settings.json",
        "setup.sh",
        "roles",
        "ARCHITECTURE.md",
    ]
    readme = (ROOT / "README.md").read_text()
    sections = {
        part.splitlines()[0]: part for part in re.split(r"^## ", readme, flags=re.M)[1:]
    }
    assert "bash ~/Documents/claude-config/setup.sh" in sections["Setting up a machine"]
    assert "ln -s" not in sections["Setting up a machine"]
    for name in ("Handoff check registration", "Session naming registration"):
        assert "```json\n" not in sections[name]


def notice_env(home):
    return {"HOME": str(home), "PATH": "/usr/bin:/bin"}


def setup_script(home):
    return subprocess.run(
        ["bash", str(ROOT / "setup.sh"), "--home", str(home)],
        env=subprocess_env(home.parent, home),
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def notice_groups(data, event):
    return [
        group
        for group in data["hooks"][event]
        if any("seat-handover" in hook["command"] for hook in group["hooks"])
    ]


@pytest.fixture
def set_up_home(tmp_path):
    home = tmp_path / "home"
    setup_script(home)
    return home


@pytest.mark.parametrize("event", NOTICE_EVENTS)
def test_notice_is_the_last_tracked_group_without_a_matcher(event):
    data = json.loads((ROOT / "user-settings.json").read_text())
    assert notice_groups(data, event) == [{"hooks": [NOTICE]}]
    assert data["hooks"][event][-1] == {"hooks": [NOTICE]}


@pytest.mark.parametrize("event", NOTICE_EVENTS)
def test_setup_writes_the_notice_command_unchanged(set_up_home, event):
    data = json.loads(settings(set_up_home).read_text())
    assert notice_groups(data, event) == [{"hooks": [NOTICE]}]


def test_second_setup_leaves_the_notice_settings_alone(set_up_home):
    before = settings(set_up_home).read_bytes()
    output = setup_script(set_up_home)
    assert b"seat-handover" in before
    assert settings(set_up_home).read_bytes() == before
    assert "already holds the tracked settings" in output


def run_notice(home, event, text, mode=0o755):
    """Run the command setup wrote, as Claude Code does, with this tool text."""
    groups = notice_groups(json.loads(settings(home).read_text()), event)
    assert groups, f"no notice command is registered for {event}"
    tool = home / ".local/bin/seat-handover"
    if text is not None:
        tool.parent.mkdir(parents=True)
        tool.write_text(text)
        tool.chmod(mode)
    return subprocess.run(
        ["/bin/sh", "-c", groups[0]["hooks"][0]["command"]],
        input=json.dumps({"hook_event_name": event}),
        env=notice_env(home),
        capture_output=True,
        text=True,
        timeout=30,
    )


@pytest.mark.parametrize("event", NOTICE_EVENTS)
@pytest.mark.parametrize(
    ("text", "mode"),
    [
        (None, 0o755),
        ("#!/bin/sh\necho ran\n", 0o644),
        ("#!/bin/sh\necho broken >&2\nexit 1\n", 0o755),
        ("#!/bin/sh\necho broken >&2\nexit 2\n", 0o755),
        ("#!/bin/sh\nkill -9 $$\n", 0o755),
    ],
    ids=["absent", "not-executable", "exit-1", "exit-2", "killed"],
)
def test_no_state_of_the_notice_tool_fails_the_hook(set_up_home, event, text, mode):
    result = run_notice(set_up_home, event, text, mode)
    assert result.returncode == 0
    assert result.stdout == ""


@pytest.mark.parametrize("event", NOTICE_EVENTS)
def test_notice_tool_gets_the_event_and_its_answer_is_passed_on(set_up_home, event):
    result = run_notice(set_up_home, event, '#!/bin/sh\nprintf "%s|" "$@"\ncat\n')
    assert result.returncode == 0
    assert result.stdout == "notice|" + json.dumps({"hook_event_name": event})


def denied(home):
    return tracked(home)["deniedMcpServers"]


def write_live(home, data):
    path = settings(home)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(data, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def test_tracked_denied_servers():
    data = json.loads((ROOT / "user-settings.json").read_text())
    assert list(data) == ["attribution", "hooks", "deniedMcpServers"]
    assert data["deniedMcpServers"] == [
        {"serverUrl": "https://gmailmcp.googleapis.com/*"},
        {"serverUrl": "https://calendarmcp.googleapis.com/*"},
        {"serverUrl": "https://drivemcp.googleapis.com/*"},
        {"serverUrl": "https://mcp.indeed.com/*"},
    ]


@pytest.mark.parametrize(
    ("original", "keys"),
    [
        ({"env": {"A": "1"}}, ["env", "attribution", "hooks", "deniedMcpServers"]),
        ({"hooks": {}}, ["hooks", "attribution", "deniedMcpServers"]),
        ({"deniedMcpServers": []}, ["deniedMcpServers", "attribution", "hooks"]),
    ],
)
def test_denied_servers_key_order(tmp_path, capsys, original, keys):
    home = tmp_path / "order"
    path = write_live(home, original)
    run(home, capsys)
    result = json.loads(path.read_text())
    assert list(result) == keys
    assert result["deniedMcpServers"] == denied(home)


def test_matching_denied_servers_are_left_alone(tmp_path, capsys):
    home = tmp_path / "same"
    path = write_live(home, {**tracked(home), "model": "x"})
    before = (path.read_bytes(), path.stat().st_mtime_ns)
    assert run(home, capsys) == expected_links(home) + [
        f"OK: {path} already holds the tracked settings"
    ]
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before
    assert not list(path.parent.glob("*.bak-*"))


def test_removed_denied_servers_are_reported(tmp_path, capsys):
    home = tmp_path / "removed"
    live_list = [
        {"serverName": "café tools"},
        denied(home)[1],
        {"serverUrl": "https://old.example/*"},
        denied(home)[0],
    ]
    path = write_live(
        home, {"permissions": {"deny": ["a"]}, "deniedMcpServers": live_list}
    )
    old_bytes = path.read_bytes()
    lines = run(home, capsys)
    assert lines[:4] == expected_links(home)
    assert re.fullmatch(re.escape(f"Backup: {path}") + STAMP, lines[4])
    assert lines[5:] == [
        f"Updated: {path}",
        'Removed from deniedMcpServers: {"serverName": "café tools"}',
        'Removed from deniedMcpServers: {"serverUrl": "https://old.example/*"}',
    ]
    result = json.loads(path.read_text(encoding="utf-8"))
    assert result["deniedMcpServers"] == denied(home)
    assert result["permissions"] == {"deny": ["a"]}
    assert Path(lines[4].removeprefix("Backup: ")).read_bytes() == old_bytes
    before = (path.read_bytes(), path.stat().st_mtime_ns)
    assert run(home, capsys) == expected_links(home, "OK") + [
        f"OK: {path} already holds the tracked settings"
    ]
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before


@pytest.mark.parametrize(
    "value", [{}, "https://mcp.indeed.com/*", None], ids=["object", "string", "null"]
)
def test_denied_servers_that_are_not_a_list_are_refused(tmp_path, capsys, value):
    home = tmp_path / "refused"
    path = write_live(home, {"deniedMcpServers": value})
    old_bytes = path.read_bytes()
    assert setup.main(["--home", str(home)]) == 1
    result = capsys.readouterr()
    assert result.out == ""
    assert result.err == (
        "Refusing to merge into settings whose deniedMcpServers is not a list: "
        f"{path}\n"
    )
    assert path.read_bytes() == old_bytes
    assert list(path.parent.iterdir()) == [path]


def test_reordered_and_repeated_denied_servers_are_not_removals(tmp_path, capsys):
    home = tmp_path / "reordered"
    live_list = [*reversed(denied(home)), denied(home)[0]]
    path = write_live(home, {"deniedMcpServers": live_list})
    lines = run(home, capsys)
    assert json.loads(path.read_text())["deniedMcpServers"] == denied(home)
    assert not [line for line in lines if line.startswith("Removed")]


def test_a_removed_entry_listed_twice_is_reported_twice(tmp_path, capsys):
    home = tmp_path / "twice"
    entry = {"serverUrl": "https://old.example/*"}
    write_live(home, {"deniedMcpServers": [entry, entry]})
    lines = run(home, capsys)
    assert [line for line in lines if line.startswith("Removed")] == [
        'Removed from deniedMcpServers: {"serverUrl": "https://old.example/*"}'
    ] * 2


def test_a_change_to_the_hooks_alone_is_written(tmp_path, capsys):
    home = tmp_path / "hooks-only"
    path = write_live(
        home,
        {
            "attribution": tracked(home)["attribution"],
            "hooks": {},
            "deniedMcpServers": denied(home),
        },
    )
    assert run(home, capsys)[-1] == f"Updated: {path}"
    assert json.loads(path.read_text())["hooks"] == tracked(home)["hooks"]


def test_documentation_names_the_denied_servers_list():
    readme = (ROOT / "README.md").read_text()
    section = readme.split("\n## Setting up a machine\n")[1].split("\n## ")[0]
    rows = [
        line
        for line in (ROOT / "ARCHITECTURE.md").read_text().splitlines()
        if line.startswith("| `setup.sh`")
    ]
    assert len(rows) == 1
    for text in (" ".join(section.split()), " ".join(rows[0].split())):
        assert "deniedMcpServers" in text
        assert "owning only the attribution" not in text
        assert "own only attribution" not in text
