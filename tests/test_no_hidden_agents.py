"""The gate that refuses every tool to a hidden agent inside a seat."""

import importlib.util
import io
import json
import runpy
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / "hooks" / "no-hidden-agents.py"
SEAT = {"OPENRIG_SESSION_NAME": "backups-owner@platform", "CLAUDE_CODE_ENTRYPOINT": "cli"}
# Copied from a real call, trimmed.
CALL = {
    "session_id": "5d9aa85b",
    "hook_event_name": "PreToolUse",
    "tool_name": "Bash",
    "tool_input": {"command": "echo hello"},
}
HIDDEN = CALL | {"agent_id": "a7684a5ebaf201597", "agent_type": "general-purpose"}
REFUSAL = (
    "This is a hidden agent in the seat backups-owner@platform, and seats run none, so every tool "
    "is refused here. Stop now and answer with this: the skill starts a hidden agent. Run it as a "
    "job in its own pane instead, with job-pane run --agent claude and claude -p.\n"
)
UNREADABLE = "no-hidden-agents: can't read the hook's input, so nothing was checked\n"
TOOLS = ["Bash", "Read", "mcp__serena__find_symbol"]
SEATS_OWN = [{}, {"agent_type": "reviewer"}, {"agent_id": None}, {"agent_id": ""}]
ELSEWHERE = [
    {"CLAUDE_CODE_ENTRYPOINT": "cli"},
    SEAT | {"OPENRIG_SESSION_NAME": ""},
    SEAT | {"CLAUDE_CODE_ENTRYPOINT": "sdk-cli"},
    {"OPENRIG_SESSION_NAME": "backups-owner@platform"},
]
NOT_AN_OBJECT = ["", "not json", "[1]"]


def text_of(call):
    return call if isinstance(call, str) else json.dumps(call)


def started(call, env, folder):
    """The hook as Claude Code runs it: a program of its own, with only this environment."""
    done = subprocess.run(
        [sys.executable, str(HOOK)],
        input=text_of(call),
        env={"PATH": "/usr/bin:/bin"} | env,
        cwd=folder,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    return done.returncode, done.stdout, done.stderr


def called(call, env):
    """The hook's ``main`` in this process, where mutation testing sees it."""
    spec = importlib.util.spec_from_file_location("hooks.no-hidden-agents", HOOK)
    hook = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hook)
    out, err = io.StringIO(), io.StringIO()
    with (
        patch.dict("os.environ", env, clear=True),
        patch("sys.stdin", io.StringIO(text_of(call))),
        redirect_stdout(out),
        redirect_stderr(err),
    ):
        code = hook.main()
    return code, out.getvalue(), err.getvalue()


@pytest.mark.parametrize("tool", TOOLS)
def test_h1_a_hidden_agent_in_a_seat_gets_no_tool(tool, tmp_path):
    assert started(HIDDEN | {"tool_name": tool}, SEAT, tmp_path) == (2, "", REFUSAL)


@pytest.mark.parametrize("extra", SEATS_OWN)
def test_h2_the_seats_own_calls_pass(extra, tmp_path):
    assert started(CALL | extra, SEAT, tmp_path) == (0, "", "")


@pytest.mark.parametrize("env", ELSEWHERE)
def test_h3_outside_a_seats_own_terminal_session_everything_passes(env, tmp_path):
    assert started(HIDDEN, env, tmp_path) == (0, "", "")


@pytest.mark.parametrize("text", NOT_AN_OBJECT)
def test_h4_input_it_cannot_read_lets_the_call_through_and_says_so(text, tmp_path):
    assert started(text, SEAT, tmp_path) == (1, "", UNREADABLE)


def test_h5_registered_last_for_every_tool():
    group = json.loads((ROOT / "user-settings.json").read_text())["hooks"]["PreToolUse"][-1]
    assert group == {
        "hooks": [
            {"type": "command", "command": "python3 ~/.claude/hooks/no-hidden-agents.py", "timeout": 10}
        ]
    }


@pytest.mark.parametrize("tool", TOOLS)
def test_main_refuses_a_hidden_agent_in_a_seat(tool):
    assert called(HIDDEN | {"tool_name": tool}, SEAT) == (2, "", REFUSAL)


@pytest.mark.parametrize("extra", SEATS_OWN)
def test_main_passes_the_seats_own_calls(extra):
    assert called(CALL | extra, SEAT) == (0, "", "")


@pytest.mark.parametrize("env", ELSEWHERE)
def test_main_passes_everything_outside_a_seats_terminal_session(env):
    assert called(HIDDEN, env) == (0, "", "")


@pytest.mark.parametrize("text", NOT_AN_OBJECT)
def test_main_says_when_it_cannot_read_the_input(text):
    assert called(text, SEAT) == (1, "", UNREADABLE)


def test_the_program_ends_with_the_refusals_exit_code():
    """The file run as a program, in this process: what ``main`` returns is the exit code."""
    out, err = io.StringIO(), io.StringIO()
    with (
        patch.dict("os.environ", SEAT, clear=True),
        patch("sys.stdin", io.StringIO(text_of(HIDDEN))),
        redirect_stdout(out),
        redirect_stderr(err),
        pytest.raises(SystemExit) as ended,
    ):
        runpy.run_path(str(HOOK), run_name="__main__")
    assert (ended.value.code, out.getvalue(), err.getvalue()) == (2, "", REFUSAL)
