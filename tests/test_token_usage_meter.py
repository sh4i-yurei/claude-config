"""D1-D20: the meter reads the logged weekly percentage.

U1, P1-P8 and R1: the meter waits for the dev container and never starts it.
"""

import configparser
import datetime as dt
import importlib.util
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import time

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools/token-usage/meter.py"
LOG_SCRIPT = ROOT / "tools/token-usage/weekly_log.py"
R = 1797958800
NOW = "2026-12-16T14:30Z"
REPORT = (
    "week 2026-12-15T17:00Z to 2026-12-22T17:00Z, now 2026-12-16T14:30Z, 12.8% gone\n"
    "used 9% at 2026-12-16T13:00Z, line 12.8%\n"
    "won't run out this week at its average rate\n"
)
PREFIX = [
    "/bin/bash",
    "-lc",
    'exec distrobox "$@"',
    "_",
    "enter",
    "dev",
    "--",
    "bash",
    "-lc",
    'exec "$@"',
    "_",
    "rig",
    "queue",
    "create",
    "--source",
    "token-meter@workflow-engine",
    "--destination",
    "main-lead@hq",
    "--priority",
]
TAGS = "project:token-baseline-and-quick-wins,item:E,token-meter"
PODMAN = [
    "/usr/bin/podman",
    "container",
    "inspect",
    "--format",
    "{{.State.Running}}",
    "dev",
]
UP = (0, "true\n")
REFUSED = "dev container isn't running: not posting"


@pytest.fixture(autouse=True)
def forbid_post(monkeypatch):
    monkeypatch.setattr(
        subprocess, "run", lambda *a, **k: pytest.fail("real post attempted")
    )


@pytest.fixture
def meter(monkeypatch):
    name = "tools.token-usage.meter"
    spec = importlib.util.spec_from_file_location(name, SCRIPT)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, module)
    spec.loader.exec_module(module)
    return module


def row(p, ts, reset=R):
    return json.dumps({"resets_at": reset, "used_percentage": p, "ts": ts}).encode()


def base():
    return [
        row(1, "2026-12-15T20:58:40Z"),
        row(2, "2026-12-15T20:58:40Z"),
        row(9, "2026-12-16T13:00:00Z"),
    ]


def path():
    return Path(os.environ["CLAUDE_CONFIG_DIR"]) / "usage/weekly.jsonl"


def write(rows, now=NOW, age=60, target=None):
    target = target or path()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"\n".join(rows) + b"\n")
    stamp = dt.datetime.fromisoformat(now.replace("Z", "+00:00")).timestamp() - age
    os.utime(target, (stamp, stamp))
    return target


def invoke(meter, capsys, now=NOW, post=False, run=None):
    code = meter.main(["--now", now] + (["--post"] if post else []), run=run)
    output = capsys.readouterr()
    return code, output.out, output.err


class Recorder:
    """Answer each call in turn: an exception is raised, a (code, stdout)
    pair or a bare return code is returned. Each call's command is kept in
    calls and its keyword arguments in options."""

    def __init__(self, answers):
        self.answers = answers
        self.calls = []
        self.options = []

    def __call__(self, command, **kwargs):
        if len(self.calls) == len(self.answers):
            pytest.fail(f"unexpected call {command}")
        self.calls.append(command)
        self.options.append(kwargs)
        answer = self.answers[len(self.calls) - 1]
        if isinstance(answer, BaseException):
            raise answer
        code, stdout = answer if isinstance(answer, tuple) else (answer, "")
        return type("Result", (), {"returncode": code, "stdout": stdout})()


def recorder(answers=(UP, 0)):
    run = Recorder(answers)
    return run.calls, run


def posts(calls):
    """The posting calls, after checking that podman was asked first."""
    assert calls[0] == PODMAN
    return calls[1:]


def d7_log():
    write([row(10, "2026-12-16T11:00:00Z"), row(13, "2026-12-16T14:00:00Z")])


def d13_commands(body):
    return [
        PREFIX
        + [
            "routine",
            "--tags",
            TAGS,
            "--summary",
            "Claude week over its line: 13% used, line 12.8%",
            "--body",
            body,
        ],
        PREFIX
        + [
            "routine",
            "--tags",
            TAGS,
            "--summary",
            "Claude week report: 13% used, line 12.8%",
            "--body",
            body,
            "--no-nudge",
        ],
    ]


def test_d1_exact_report(meter, capsys):
    write(base())
    assert invoke(meter, capsys)[:2] == (0, REPORT)


def test_d2_highest_for_current_reset_at_now(meter, capsys):
    write(
        [
            row(9, "2026-12-16T13:00:00Z"),
            row(7, "2026-12-16T13:30:00Z"),
            row(98, "2026-12-15T15:00:00Z", 1797354000),
            row(50, "2026-12-16T13:00:00Z", 1798563600),
            row(40, "2026-12-16T15:00:00Z"),
        ]
    )
    assert "used 9% at 2026-12-16T13:00Z" in invoke(meter, capsys)[1]


def test_d3_bad_lines_skipped(meter, capsys):
    bad = [
        b"",
        row("90", "2026-12-16T13:30:00Z"),
        row(True, "2026-12-16T13:30:00Z"),
        json.dumps({"resets_at": R, "used_percentage": 90}).encode(),
        row(90, "2026-12-16 13:30:00"),
        row(90, 5),
        row(90, None),
        b"[" * 1_000_000 + b"]" * 1_000_000,
    ]
    target = write(base() + bad)
    with target.open("ab") as stream:
        stream.write(b'{"resets_at": 1797958800, "used_percentage": 80')
    stamp = dt.datetime.fromisoformat(NOW.replace("Z", "+00:00")).timestamp() - 60
    os.utime(target, (stamp, stamp))
    code, output, _ = invoke(meter, capsys)
    assert code == 0 and "used 9% at 2026-12-16T13:00Z" in output


@pytest.mark.parametrize("kind", ["missing", "other", "directory"])
def test_d4_no_reading_daily_only(meter, capsys, kind):
    target = path()
    if kind == "other":
        write([row(90, "2026-12-16T13:00:00Z", 1797354000)])
    elif kind == "directory":
        target.mkdir(parents=True)
    calls, run = recorder()
    code, output, _ = invoke(meter, capsys, post=True, run=run)
    expected = (
        f"no reading for this week: can't read {target} (Is a directory)\n"
        if kind == "directory"
        else f"no reading for this week in {target}\n"
    )
    assert (code, output) == (0, expected)
    sent = posts(calls)
    assert len(sent) == 1 and sent[0][-1] == "--no-nudge"
    assert (
        sent[0][sent[0].index("--summary") + 1] == "Claude week report: no live reading"
    )
    calls, run = recorder(())
    invoke(meter, capsys, "2026-12-16T13:30Z", True, run)
    assert calls == []


def test_d5_stale_and_exact_boundary(meter, capsys):
    rows = [row(80, "2026-12-21T10:00:00Z"), row(90, "2026-12-21T14:00:00Z")]
    write(rows, "2026-12-21T14:30Z", 960)
    calls, run = recorder()
    code, output, _ = invoke(meter, capsys, "2026-12-21T14:30Z", True, run)
    assert code == 0
    assert output == (
        "week 2026-12-15T17:00Z to 2026-12-22T17:00Z, now 2026-12-21T14:30Z, 84.2% gone\n"
        "no live reading: the weekly log last changed 2026-12-21T14:14Z\n"
    )
    sent = posts(calls)
    assert (
        len(sent) == 1
        and sent[0][sent[0].index("--summary") + 1]
        == "Claude week report: no live reading"
    )
    write(rows, "2026-12-21T14:30Z", 900)
    calls, run = recorder((UP, 0, 0))
    assert invoke(meter, capsys, "2026-12-21T14:30Z", True, run)[0] == 0
    sent = posts(calls)
    assert sent[0][sent[0].index("--priority") + 1] == "urgent"


@pytest.mark.parametrize("setting", ["folder", "unset", "empty"])
def test_d6_log_path(meter, capsys, monkeypatch, tmp_path, setting):
    if setting == "folder":
        target = path()
    else:
        monkeypatch.setenv("HOME", str(tmp_path))
        if setting == "unset":
            monkeypatch.delenv("CLAUDE_CONFIG_DIR")
        else:
            monkeypatch.setenv("CLAUDE_CONFIG_DIR", "")
        target = tmp_path / ".claude/usage/weekly.jsonl"
    write(base(), target=target)
    assert invoke(meter, capsys)[1] == REPORT


def test_d7_line_cross_and_daily(meter, capsys):
    d7_log()
    calls, run = recorder((UP, 0, 0))
    output = invoke(meter, capsys, post=True, run=run)[1]
    assert "used 13% at 2026-12-16T14:00Z, line 12.8%" in output
    assert "runs out 2026-12-22T14:23Z at this week's average rate" in output
    assert "crossed its line since 2026-12-16T11:30Z" in output
    sent = posts(calls)
    assert [
        (c[c.index("--priority") + 1], c[c.index("--summary") + 1]) for c in sent
    ] == [
        ("routine", "Claude week over its line: 13% used, line 12.8%"),
        ("routine", "Claude week report: 13% used, line 12.8%"),
    ]
    assert sent[0][-1] != "--no-nudge" and sent[1][-1] == "--no-nudge"
    write([row(12, "2026-12-16T11:00:00Z"), row(13, "2026-12-16T14:00:00Z")])
    calls, run = recorder()
    assert "crossed its line" not in invoke(meter, capsys, post=True, run=run)[1]
    assert len(posts(calls)) == 1


@pytest.mark.parametrize("first,count", [(85, 1), (80, 2)])
def test_d8_mark_cross_one_urgent(meter, capsys, first, count):
    write(
        [row(first, "2026-12-21T10:00:00Z"), row(86, "2026-12-21T14:00:00Z")],
        "2026-12-21T14:30Z",
    )
    calls, run = recorder((UP, 0, 0))
    output = invoke(meter, capsys, "2026-12-21T14:30Z", True, run)[1]
    assert "used 86% at 2026-12-21T14:00Z, line 84.2%" in output
    assert "runs out 2026-12-22T13:32Z at this week's average rate" in output
    assert "crossed 85% of the week since 2026-12-21T11:30Z" in output
    assert output.count("crossed ") == count
    sent = posts(calls)
    assert len(sent) == 2 and sent[0][sent[0].index("--priority") + 1] == "urgent"
    assert (
        sent[0][sent[0].index("--summary") + 1]
        == "Claude week past 85%: 86% used, line 84.2%"
    )
    assert sent[1][-1] == "--no-nudge"
    write([row(85, "2026-12-21T14:00:00Z")], "2026-12-21T14:30Z")
    assert "crossed 85%" not in invoke(meter, capsys, "2026-12-21T14:30Z")[1]


def test_d9_earlier_ignores_old_week(meter, capsys):
    write(
        [row(98, "2026-12-15T15:00:00Z", 1797354000), row(1, "2026-12-15T18:00:00Z")],
        "2026-12-15T18:30Z",
    )
    output = invoke(meter, capsys, "2026-12-15T18:30Z")[1]
    assert "used 1% at 2026-12-15T18:00Z, line 0.9%" in output
    assert "runs out 2026-12-21T23:00Z at this week's average rate" in output
    assert "crossed its line since 2026-12-15T15:30Z" in output


@pytest.mark.parametrize("amount", [1e-12, 0])
def test_d10_tiny_and_zero(meter, capsys, amount):
    write([row(amount, "2026-12-16T13:00:00Z")])
    code, output, _ = invoke(meter, capsys)
    assert code == 0 and "won't run out this week at its average rate" in output
    assert f"used {amount:g}%" in output
    assert "won't run out this week at its average rate" in output.splitlines()


def test_d11_full_use(meter, capsys):
    write([row(100, "2026-12-16T14:00:00Z")])
    assert (
        "ran out 2026-12-16T14:30Z at this week's average rate"
        in invoke(meter, capsys)[1]
    )


def test_d12_failed_posts_all_tried(meter, capsys):
    d7_log()
    calls, run = recorder((UP, 1, 1))
    code, _, err = invoke(meter, capsys, post=True, run=run)
    assert (
        code == 1
        and len(posts(calls)) == 2
        and err.count("rig queue create exited 1") == 2
    )
    calls, run = recorder((UP, 0, 0))
    assert invoke(meter, capsys, post=True, run=run)[0] == 0


def test_d13_exact_command_and_no_post(meter, capsys):
    d7_log()
    calls, run = recorder((UP, 0, 0))
    _, output, _ = invoke(meter, capsys, post=True, run=run)
    assert posts(calls) == d13_commands(output.rstrip("\n"))
    calls, run = recorder(())
    invoke(meter, capsys, run=run)
    assert calls == []


def test_d14_bad_args_exit_two(meter):
    calls, run = recorder(())
    for args in (["--projects", "/tmp/x"], ["--now", "yesterday"]):
        with pytest.raises(SystemExit) as exc:
            meter.main(args, run=run)
        assert exc.value.code == 2
    assert calls == []


def test_bad_time_reports_its_argument(meter, capsys):
    with pytest.raises(SystemExit) as exc:
        meter.main(["--now", "yesterday"])
    assert exc.value.code == 2
    assert "not an ISO 8601 date or date and time" in capsys.readouterr().err


def test_d15_logger_output_used(meter, capsys, monkeypatch):
    name = "tools.token-usage.weekly_log"
    spec = importlib.util.spec_from_file_location(name, LOG_SCRIPT)
    logger = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, logger)
    spec.loader.exec_module(logger)
    raw = (ROOT / "tests/fixtures/weekly_log/render.json").read_bytes()
    assert (
        logger.main(
            stdin=io.BytesIO(raw),
            stdout=io.BytesIO(),
            now=dt.datetime(2026, 12, 11, 9, tzinfo=dt.timezone.utc),
        )
        == 0
    )
    assert (
        "used 74% at 2026-12-11T09:00Z" in invoke(meter, capsys, "2026-12-11T09:05Z")[1]
    )


def test_d16_main_entry(meter, capsys, monkeypatch):
    write(base())
    monkeypatch.setattr(sys, "argv", ["meter.py", "--now", NOW])
    with pytest.raises(SystemExit) as exc:
        runpy.run_path(str(SCRIPT), run_name="__main__")
    assert exc.value.code == 0 and capsys.readouterr().out == REPORT


def test_d17_docs_and_unit():
    readme = (SCRIPT.parent / "README.md").read_text()
    headings = [
        readme.index("## " + title)
        for title in ("Running it", "The weekly log", "The weekly meter", "Limits")
    ]
    assert headings == sorted(headings)
    assert readme.index("analyze_claude.py` ranks") < headings[1]
    section = readme[headings[2] : headings[3]]
    assert all(
        s in section for s in ("--now", "--post", "lower bound", "no alert is posted")
    )
    assert "73" not in section and "--projects" not in section
    architecture = (ROOT / "ARCHITECTURE.md").read_text()
    meter_row = next(
        line
        for line in architecture.splitlines()
        if line.startswith("|") and "tools/token-usage/meter.py" in line.split("|")[1]
    )
    assert "weekly.jsonl" in meter_row and "--projects" not in meter_row
    unit = (SCRIPT.parent / "systemd/token-meter.service").read_text()
    assert (
        "Description=Print the week's real Claude usage to the journal (Token baseline decision 17)"
        in unit
    )


@pytest.mark.parametrize("now", ["2026-12-16T15:30Z", "2026-12-16T23:30Z"])
def test_d18_daily_row_only_in_fourteen_utc_hour(meter, capsys, now):
    write(base(), now=now)
    calls, run = recorder()
    code, output, error = invoke(meter, capsys, now, post=True, run=run)
    assert code == 0 and error == ""
    assert "used 9% at 2026-12-16T13:00Z" in output
    assert "crossed " not in output
    assert calls == []


def test_d19_smallest_current_reset_even_when_larger_is_first(meter, capsys):
    write([row(5, "2026-12-16T13:00:00Z", 1798020000)] + base())
    assert invoke(meter, capsys)[:2] == (0, REPORT)


def test_d20_stale_log_time_in_utc_whatever_the_local_zone(meter, capsys):
    rows = [row(80, "2026-12-21T10:00:00Z"), row(90, "2026-12-21T14:00:00Z")]
    write(rows, "2026-12-21T14:30Z", 960)
    saved = os.environ.get("TZ")
    os.environ["TZ"] = "America/Chicago"
    time.tzset()
    try:
        assert time.localtime(0).tm_hour == 18
        code, output, _ = invoke(meter, capsys, "2026-12-21T14:30Z")
    finally:
        if saved is None:
            del os.environ["TZ"]
        else:
            os.environ["TZ"] = saved
        time.tzset()
    assert code == 0
    assert output.splitlines()[1] == (
        "no live reading: the weekly log last changed 2026-12-21T14:14Z"
    )


def test_logged_line_parser_keeps_utc_time_and_rejects_bad_time(monkeypatch):
    name = "tools.token-usage.weekly_log"
    spec = importlib.util.spec_from_file_location(name, LOG_SCRIPT)
    logger = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, logger)
    spec.loader.exec_module(logger)
    assert logger.log_line(row(9, "2026-12-16T13:00:00Z")) == (
        R,
        9,
        dt.datetime(2026, 12, 16, 13, tzinfo=dt.timezone.utc),
    )
    assert logger.log_line(row(9, "wrong")) == (R, 9, None)
    assert logger.log_line(row(9, None)) == (R, 9, None)


def test_bad_line_before_good_line_does_not_end_scan(meter, capsys):
    write([b"not json"] + base())
    assert invoke(meter, capsys)[1] == REPORT


def test_line_at_now_counts_and_equal_highest_keeps_first_time(meter, capsys):
    write(
        [
            row(9, "2026-12-16T13:00:00Z"),
            row(9, "2026-12-16T14:00:00Z"),
            row(9, "2026-12-16T14:30:00Z"),
        ]
    )
    assert "used 9% at 2026-12-16T13:00Z" in invoke(meter, capsys)[1]
    write([row(9, "2026-12-16T13:00:00Z"), row(10, "2026-12-16T14:30:00Z")])
    assert "used 10% at 2026-12-16T14:30Z" in invoke(meter, capsys)[1]


def test_reset_boundaries_exclude_now_and_include_seven_days(meter, capsys):
    now_reset = int(dt.datetime.fromisoformat(NOW.replace("Z", "+00:00")).timestamp())
    write([row(99, "2026-12-16T13:00:00Z", now_reset)] + base())
    assert "used 9% at 2026-12-16T13:00Z" in invoke(meter, capsys)[1]
    write([row(1, "2026-12-15T17:00:00Z")], "2026-12-15T17:00Z")
    assert (
        "used 1% at 2026-12-15T17:00Z" in invoke(meter, capsys, "2026-12-15T17:00Z")[1]
    )


def test_stale_after_900_seconds(meter, capsys):
    write(base(), age=901)
    assert "no live reading: the weekly log last changed" in invoke(meter, capsys)[1]


def test_previous_line_uses_exact_pace_and_equality_is_not_over(meter, capsys):
    write([row(11.05, "2026-12-16T11:00:00Z"), row(13, "2026-12-16T14:00:00Z")])
    assert "crossed its line" not in invoke(meter, capsys)[1]
    write(
        [row(100 / 7, "2026-12-16T16:00:00Z"), row(17, "2026-12-16T19:00:00Z")],
        "2026-12-16T20:00Z",
    )
    assert (
        "crossed its line since 2026-12-16T17:00Z"
        in invoke(meter, capsys, "2026-12-16T20:00Z")[1]
    )


def test_current_at_pace_does_not_cross_or_run_out(meter, capsys):
    write([row(50, "2026-12-19T04:00:00Z")], "2026-12-19T05:00Z")
    output = invoke(meter, capsys, "2026-12-19T05:00Z")[1]
    assert "used 50%" in output
    assert "won't run out this week at its average rate" in output.splitlines()
    assert "crossed its line" not in output


def test_prior_above_85_does_not_cross_again(meter, capsys):
    write(
        [row(86, "2026-12-21T10:00:00Z"), row(90, "2026-12-21T14:00:00Z")],
        "2026-12-21T14:30Z",
    )
    assert "crossed 85%" not in invoke(meter, capsys, "2026-12-21T14:30Z")[1]


def test_urgent_row_nudges(meter, capsys):
    write(
        [row(80, "2026-12-21T10:00:00Z"), row(86, "2026-12-21T14:00:00Z")],
        "2026-12-21T14:30Z",
    )
    calls, run = recorder((UP, 0, 0))
    invoke(meter, capsys, "2026-12-21T14:30Z", True, run)
    sent = posts(calls)
    assert len(sent) == 2 and sent[0][-1] != "--no-nudge"


def test_post_uses_default_runner_when_not_injected(meter, capsys, monkeypatch):
    d7_log()
    calls, run = recorder((UP, 0, 0))
    monkeypatch.setattr(subprocess, "run", run)
    assert invoke(meter, capsys, post=True)[0] == 0
    assert len(posts(calls)) == 2


def test_default_now_uses_utc_clock(meter, capsys, monkeypatch):
    write(base())

    class Clock(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 16, 14, 30, tzinfo=tz)

    monkeypatch.setattr(meter, "datetime", Clock)
    assert meter.main([]) == 0
    assert capsys.readouterr().out == REPORT


def test_help_names_the_meter_and_options(meter, capsys):
    with pytest.raises(SystemExit) as exc:
        meter.main(["--help"])
    assert exc.value.code == 0
    output = capsys.readouterr().out
    assert "usage: meter.py [-h] [--now WHEN] [--post]" in output
    assert "Report the current Claude usage week from the weekly log" in output


class UnitFile(configparser.ConfigParser):
    """systemd keys are case-sensitive, so keep their case."""

    def optionxform(self, optionstr):
        return optionstr


def test_u1_unit_waits_for_dev_container():
    unit = UnitFile(interpolation=None, strict=False)
    unit.read(SCRIPT.parent / "systemd/token-meter.service")
    assert unit["Unit"]["Requires"] == "dev-container.service"
    assert unit["Unit"]["After"] == "dev-container.service"
    assert "Requires" not in unit["Service"] and "After" not in unit["Service"]
    assert unit["Service"]["Type"] == "oneshot"
    assert unit["Service"]["TimeoutStartSec"] == "15min"
    assert unit["Service"]["ExecStart"] == (
        "/usr/bin/python3 %h/Documents/claude-config/tools/token-usage/meter.py"
    )


def test_p1_podman_asked_first_then_rows_posted(meter, capsys):
    d7_log()
    calls, run = recorder((UP, 0, 0))
    code, output, err = invoke(meter, capsys, post=True, run=run)
    assert calls[0] == PODMAN
    assert run.options[0] == {"capture_output": True, "text": True, "timeout": 30}
    assert calls[1:] == d13_commands(output.rstrip("\n"))
    assert run.options[1:] == [{}, {}]
    assert (code, err) == (0, "")


def refused(meter, capsys, answer):
    d7_log()
    calls, run = recorder((answer,))
    code, output, err = invoke(meter, capsys, post=True, run=run)
    assert calls == [PODMAN]
    assert output == invoke(meter, capsys)[1]
    assert output.startswith("week 2026-12-15T17:00Z to 2026-12-22T17:00Z")
    assert code == 1
    return err


def test_p2_stopped_container_posts_nothing(meter, capsys):
    err = refused(meter, capsys, (0, "false\n"))
    assert err == f"{REFUSED} (podman says false)\n"


@pytest.mark.parametrize(
    "answer,reason",
    [((125, ""), "podman exited 125"), ((0, ""), "podman printed nothing")],
)
def test_p3_podman_error_or_silence_posts_nothing(meter, capsys, answer, reason):
    assert refused(meter, capsys, answer) == f"{REFUSED} ({reason})\n"


@pytest.mark.parametrize(
    "error",
    [
        FileNotFoundError(2, "No such file or directory", "/usr/bin/podman"),
        subprocess.TimeoutExpired(cmd=PODMAN, timeout=30),
    ],
    ids=["p4-missing", "p4b-timeout"],
)
def test_p4_podman_missing_or_hung_posts_nothing(meter, capsys, error):
    assert refused(meter, capsys, error) == f"{REFUSED} ({error})\n"


def test_p5_nothing_to_post_runs_no_command(meter, capsys):
    write(base(), now="2026-12-16T15:30Z")
    calls, run = recorder(())
    assert invoke(meter, capsys, "2026-12-16T15:30Z", True, run)[0] == 0
    assert calls == []
    d7_log()
    assert invoke(meter, capsys, run=run)[0] == 0
    assert calls == []


def test_p6_failed_rows_all_tried_behind_the_check(meter, capsys):
    d7_log()
    calls, run = recorder((UP, 1, 1))
    code, _, err = invoke(meter, capsys, post=True, run=run)
    assert len(posts(calls)) == 2
    assert err == "rig queue create exited 1\n" * 2
    assert code == 1


def test_p7_only_exact_true_counts(meter, capsys):
    d7_log()
    calls, run = recorder(((0, "  true  \n"), 0, 0))
    assert invoke(meter, capsys, post=True, run=run)[0] == 0
    assert len(posts(calls)) == 2
    for stdout in ("True", "true running"):
        err = refused(meter, capsys, (0, stdout + "\n"))
        assert err == f"{REFUSED} (podman says {stdout})\n"


def test_p8_return_code_wins_over_stdout(meter, capsys):
    assert refused(meter, capsys, (1, "true\n")) == f"{REFUSED} (podman exited 1)\n"


def test_r1_docs_name_the_container_rule():
    readme = (SCRIPT.parent / "README.md").read_text()
    section = readme[readme.index("## The weekly meter") : readme.index("## Limits")]
    assert section.index("dev-container.service") < section.index(
        "cp tools/token-usage/systemd/token-meter.service"
    )
    assert all(s in section for s in ("not posting", "tells nobody", "atomic"))
    architecture = (ROOT / "ARCHITECTURE.md").read_text()
    cells = next(
        line.split("|")
        for line in architecture.splitlines()
        if line.startswith("|") and "tools/token-usage/meter.py" in line.split("|")[1]
    )
    assert "isn't running" in cells[4]
    assert "dev container" in cells[5]


def parsed_unit():
    unit = UnitFile(interpolation=None, strict=False)
    unit.read(SCRIPT.parent / "systemd/token-meter.service")
    return unit


def test_u1_unit_has_one_exec_start_line():
    raw = (SCRIPT.parent / "systemd/token-meter.service").read_text()
    lines = [line for line in raw.splitlines() if line.startswith("ExecStart")]
    assert len(lines) == 1


def test_u2_unit_description_says_journal():
    assert parsed_unit()["Unit"]["Description"] == (
        "Print the week's real Claude usage to the journal (Token baseline decision 17)"
    )


def test_u3_installed_unit_arguments_post_nothing(meter, capsys):
    command = parsed_unit()["Service"]["ExecStart"].split()
    script = next(i for i, part in enumerate(command) if part.endswith("/meter.py"))
    d7_log()
    calls, run = recorder(())
    code = meter.main(command[script + 1 :] + ["--now", NOW], run=run)
    assert "used 13% at 2026-12-16T14:00Z" in capsys.readouterr().out
    assert code == 0 and calls == []


def test_r1_readme_says_the_unit_only_prints():
    readme = (SCRIPT.parent / "README.md").read_text()
    section = readme[readme.index("## The weekly meter") : readme.index("## Limits")]
    section = " ".join(section.split())
    for phrase in (
        "journalctl --user -u token-meter.service",
        "unit runs the meter without `--post`",
        "tells nobody",
        "on the host",
        "outside the 14:00 UTC hour",
        "--now",
        "--post",
        "lower bound",
        "no alert is posted",
        "not posting",
        "atomic",
    ):
        assert phrase in section
    assert section.index("dev-container.service") < section.index("cp tools/")
    assert "the unit goes failed" not in section


def test_r2_architecture_says_only_post_posts():
    architecture = (ROOT / "ARCHITECTURE.md").read_text()
    cells = next(
        line.split("|")
        for line in architecture.splitlines()
        if line.startswith("|") and "tools/token-usage/meter.py" in line.split("|")[1]
    )
    assert "only with `--post`" in cells[2]
    assert "without `--post`" in cells[3]
