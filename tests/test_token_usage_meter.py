import datetime as dt
import importlib.util
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tempfile
import time

import pytest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools/token-usage/meter.py"
UNITS = SCRIPT.parent / "systemd"
START = "2026-12-01T17:00Z"
END = "2026-12-08T17:00Z"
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


@pytest.fixture(autouse=True)
def forbid_real_post(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("subprocess.run must be replaced in posting tests")

    monkeypatch.setattr(subprocess, "run", forbidden)


@pytest.fixture
def local_zone(monkeypatch):
    previous = os.environ.get("TZ")

    def set_zone(value):
        monkeypatch.setenv("TZ", value)
        time.tzset()

    set_zone("UTC0")
    yield set_zone
    if previous is None:
        monkeypatch.delenv("TZ", raising=False)
    else:
        monkeypatch.setenv("TZ", previous)
    time.tzset()


@pytest.fixture
def meter(monkeypatch, tmp_path, local_zone):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    for name in ("TOKEN_USAGE_OUT", "FORCE_COLOR", "PYTHON_COLORS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("COLUMNS", "80")
    name = "tools.token-usage.meter"
    spec = importlib.util.spec_from_file_location(name, SCRIPT)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, module)
    spec.loader.exec_module(module)
    return module


def call(name, ts, cw, model="claude-opus-5-5", input_tokens=0, cr=0, output=0):
    record = {
        "type": "assistant",
        "message": {
            "id": "msg_" + name,
            "role": "assistant",
            "content": [{"type": "text", "text": "Done."}],
            "usage": {
                "input_tokens": input_tokens,
                "cache_creation_input_tokens": cw,
                "cache_read_input_tokens": cr,
                "output_tokens": output,
            },
        },
        "requestId": "req_" + name,
    }
    if ts is not None:
        record["timestamp"] = ts
    if model is not None:
        record["message"]["model"] = model
    return record


def projects(tmp_path, kind):
    root = tmp_path / kind

    def write(folder, filename, rows):
        target = root / folder / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("".join(json.dumps(row) + "\n" for row in rows))

    if kind == "boundary":
        write(
            "-p",
            "s1.jsonl",
            [
                call("A", "2026-11-24T16:59:59.000Z", 1_000_000),
                call("B", "2026-11-24T17:00:00.000Z", 2_000_000),
                call("C", "2026-12-01T16:59:58.000Z", 4_000_000),
                call("D", "2026-12-01T17:00:00.000Z", 8_000_000),
                call("E", "2026-12-01T17:00:01.000Z", 16_000_000),
            ],
        )
    elif kind == "week":
        shared = call(
            "S1b",
            "2026-12-01T18:00:00.000Z",
            2_000_000,
            input_tokens=1_000_000,
            cr=50_000_000,
            output=500_000,
        )
        write(
            "-p",
            "s1.jsonl",
            [
                call("S1a", "2026-12-01T16:00:00.000Z", 0, input_tokens=1_000_000),
                shared,
                call(
                    "S1c",
                    "2026-12-02T06:00:00.000Z",
                    2_500_000,
                    model="claude-sonnet-5-5",
                    cr=9_000_000,
                    output=260_000,
                ),
                call("S1d", "2026-12-02T12:00:00.000Z", 9_000_000),
            ],
        )
        write(
            "-q",
            "s2.jsonl",
            [
                call(
                    "S2a",
                    "2026-12-01T19:00:00.000Z",
                    1_000_000,
                    model="claude-sonnet-5-5",
                ),
                {**shared, "timestamp": "2026-12-01T19:30:00.000Z"},
                call("S2c", None, 5_000_000),
                call("S2d", "2026-12-01T20:00:00.000Z", 400_000, model=None),
            ],
        )
    else:
        data = {
            "ranout": [call("R", "2026-12-01T18:00:00.000Z", 80_000_000)],
            "line": [
                call("OLD", "2026-11-30T12:00:00.000Z", 72_900_000),
                call("L", "2026-12-01T18:13:00.000Z", 7_000_000),
            ],
            "p85": [
                call("P1", "2026-12-02T17:00:00.000Z", 60_000_000),
                call("P2", "2026-12-05T15:00:00.000Z", 3_000_000),
            ],
            "both": [call("Q", "2026-12-05T15:00:00.000Z", 63_000_000)],
            "eq85": [call("Z", "2026-12-05T15:00:00.000Z", 62_050_000)],
            "eqline": [call("Y", "2026-12-01T17:30:00.000Z", 730_000)],
            "overline": [call("Y", "2026-12-01T17:30:00.000Z", 730_001)],
            "quiet": [call("X", "2026-12-02T12:30:00.000Z", 9_000_000)],
            "busy": [
                call("D1", "2026-12-01T18:00:00.000Z", 3_000_000),
                call("D2", "2026-12-02T12:00:00.000Z", 7_000_000),
            ],
        }
        write("-p", "s.jsonl", data[kind])
    return root


def report(
    now,
    gone,
    spent,
    pct,
    line,
    models=(),
    outcome="won't run out this week at its average rate",
    crossings=(),
    start=START,
    end=END,
):
    return [
        f"week {start} to {end}, now {now}, {gone}% gone",
        f"spent {spent}M of 73.0M ({pct}%), line {line}M",
        *(f"  {name} {tokens}M" for name, tokens in models),
        outcome,
        *crossings,
    ]


def row(priority, summary, lines, daily=False):
    return (
        PREFIX
        + [priority, "--tags", TAGS, "--summary", summary, "--body", "\n".join(lines)]
        + (["--no-nudge"] if daily else [])
    )


class Fake:
    def __init__(self, codes=()):
        self.commands = []
        self.codes = iter(codes)

    def __call__(self, command):
        self.commands.append(command)
        return subprocess.CompletedProcess(command, next(self.codes, 0))


def check(meter, capsys, root, now, expected, post=False, rows=(), codes=(), rc=0):
    fake = Fake(codes)
    args = ["--projects", str(root), "--now", now] + (["--post"] if post else [])
    assert meter.main(args, run=fake) == rc
    captured = capsys.readouterr()
    assert captured.out == "\n".join(expected) + "\n"
    assert captured.err == "".join(
        f"rig queue create exited {code}\n" for code in codes if code
    )
    assert fake.commands == list(rows)


def check_extracted_calls(
    meter, capsys, tmp_path, monkeypatch, now, records, expected, rows=()
):
    def extract(argv):
        assert argv == ["--projects", str(tmp_path / "unused")]
        (Path(os.environ["TOKEN_USAGE_OUT"]) / "calls.jsonl").write_text(
            "".join(json.dumps(record) + "\n" for record in records)
        )
        return 0

    monkeypatch.setattr(sys.modules["claude_tokens"], "main", extract)
    check(meter, capsys, tmp_path / "unused", now, expected, post=True, rows=rows)


def counted(ts, tokens, model="alpha"):
    return {"new": True, "ts": ts, "model": model, "in": tokens, "cw": 0, "out": 0}


def test_rounding_in_report_and_line_summary(meter, capsys, tmp_path, monkeypatch):
    now = "2026-12-01T19:24:59.182225Z"
    lines = report(
        "2026-12-01T19:24Z",
        "1.4",
        "1.1",
        "1.4",
        "1.1",
        [("alpha", "1.1")],
        "runs out 2026-12-08T16:59Z at this week's average rate",
        ["crossed its line since 2026-12-01T16:24Z"],
    )
    check_extracted_calls(
        meter,
        capsys,
        tmp_path,
        monkeypatch,
        now,
        [counted("2026-12-01T18:00:00Z", 1_050_001)],
        lines,
        [row("routine", "Claude week over its line: 1.1M of 73.0M, line 1.1M", lines)],
    )


def test_rounding_in_daily_summary(meter, capsys, tmp_path, monkeypatch):
    now = "2026-12-02T14:03:27.127430Z"
    lines = report(
        "2026-12-02T14:03Z",
        "12.5",
        "1.1",
        "1.4",
        "9.2",
        [("alpha", "1.1")],
    )
    check_extracted_calls(
        meter,
        capsys,
        tmp_path,
        monkeypatch,
        now,
        [counted("2026-12-02T12:00:00Z", 1_050_000)],
        lines,
        [
            row(
                "routine",
                "Claude week report: 1.1M of 73.0M, line 9.2M",
                lines,
                daily=True,
            )
        ],
    )


def test_rounding_in_urgent_summary(meter, capsys, tmp_path, monkeypatch):
    now = "2026-12-05T17:00:00Z"
    lines = report(
        "2026-12-05T17:00Z",
        "57.1",
        "63.1",
        "86.4",
        "41.7",
        [("alpha", "63.1")],
        "runs out 2026-12-06T08:08Z at this week's average rate",
        [
            "crossed its line since 2026-12-05T14:00Z",
            "crossed 85% of 73.0M since 2026-12-05T14:00Z",
        ],
    )
    check_extracted_calls(
        meter,
        capsys,
        tmp_path,
        monkeypatch,
        now,
        [counted("2026-12-05T15:00:00Z", 63_050_001)],
        lines,
        [
            row(
                "urgent",
                "Claude week past 85%: 63.1M of 73.0M; seats finish their step and park",
                lines,
            )
        ],
    )


def test_equal_models_sort_by_name(meter, capsys, tmp_path, monkeypatch):
    lines = report(
        "2026-12-02T14:59Z",
        "13.1",
        "2.0",
        "2.7",
        "9.6",
        [("alpha", "1.0"), ("zeta", "1.0")],
    )
    check_extracted_calls(
        meter,
        capsys,
        tmp_path,
        monkeypatch,
        "2026-12-02T14:59:00Z",
        [
            counted("2026-12-02T12:00:00Z", 1_000_000, "zeta"),
            counted("2026-12-02T12:01:00Z", 1_000_000, "alpha"),
        ],
        lines,
        [
            row(
                "routine",
                "Claude week report: 2.0M of 73.0M, line 9.6M",
                lines,
                daily=True,
            )
        ],
    )


def test_runout_at_now_is_past(meter, capsys, tmp_path, monkeypatch):
    lines = report(
        "2026-12-02T17:00Z",
        "14.3",
        "73.0",
        "100.0",
        "10.4",
        [("alpha", "73.0")],
        "ran out 2026-12-02T17:00Z at this week's average rate",
        [
            "crossed its line since 2026-12-02T14:00Z",
            "crossed 85% of 73.0M since 2026-12-02T14:00Z",
        ],
    )
    check_extracted_calls(
        meter,
        capsys,
        tmp_path,
        monkeypatch,
        "2026-12-02T17:00:00Z",
        [counted("2026-12-02T15:00:00Z", 73_000_000)],
        lines,
        [
            row(
                "urgent",
                "Claude week past 85%: 73.0M of 73.0M; seats finish their step and park",
                lines,
            )
        ],
    )


def test_call_at_previous_run_counts_as_new(meter, capsys, tmp_path, monkeypatch):
    lines = report(
        "2026-12-02T17:00Z",
        "14.3",
        "11.0",
        "15.1",
        "10.4",
        [("alpha", "11.0")],
        "runs out 2026-12-08T08:16Z at this week's average rate",
        ["crossed its line since 2026-12-02T14:00Z"],
    )
    check_extracted_calls(
        meter,
        capsys,
        tmp_path,
        monkeypatch,
        "2026-12-02T17:00:00Z",
        [counted("2026-12-02T14:00:00Z", 11_000_000)],
        lines,
        [
            row(
                "routine",
                "Claude week over its line: 11.0M of 73.0M, line 10.4M",
                lines,
            )
        ],
    )


@pytest.mark.parametrize(
    "tokens,priority,summary",
    [
        (7_000_000, "routine", "Claude week over its line: 7.0M of 73.0M, line 1.3M"),
        (
            63_000_000,
            "urgent",
            "Claude week past 85%: 63.0M of 73.0M; seats finish their step and park",
        ),
    ],
)
def test_crossing_at_week_start(
    meter, capsys, tmp_path, monkeypatch, tokens, priority, summary
):
    lines = report(
        "2026-12-01T20:00Z",
        "1.8",
        f"{tokens / 1e6:.1f}",
        f"{100 * tokens / 73_000_000:.1f}",
        "1.3",
        [("alpha", f"{tokens / 1e6:.1f}")],
        "runs out 2026-12-03T00:17Z at this week's average rate"
        if tokens == 7_000_000
        else "runs out 2026-12-01T20:28Z at this week's average rate",
        ["crossed its line since 2026-12-01T17:00Z"]
        + (
            ["crossed 85% of 73.0M since 2026-12-01T17:00Z"]
            if priority == "urgent"
            else []
        ),
    )
    check_extracted_calls(
        meter,
        capsys,
        tmp_path,
        monkeypatch,
        "2026-12-01T20:00:00Z",
        [counted("2026-12-01T19:00:00Z", tokens)],
        lines,
        [row(priority, summary, lines)],
    )


def test_first_second_already_over_previous_line(meter, capsys, tmp_path, monkeypatch):
    lines = report(
        "2026-12-01T20:00Z",
        "1.8",
        "1.5",
        "2.1",
        "1.3",
        [("alpha", "1.5")],
        "runs out 2026-12-07T18:59Z at this week's average rate",
    )
    check_extracted_calls(
        meter,
        capsys,
        tmp_path,
        monkeypatch,
        "2026-12-01T20:00:00.5+00:00",
        [
            counted("2026-12-01T17:00:00+00:00", 100),
            counted("2026-12-01T19:00:00+00:00", 1_500_000),
        ],
        lines,
    )


def test_equal_previous_line_crosses(meter, capsys, tmp_path, monkeypatch):
    lines = report(
        "2026-12-02T17:00Z",
        "14.3",
        "11.1",
        "15.2",
        "10.4",
        [("alpha", "11.1")],
        "runs out 2026-12-08T06:28Z at this week's average rate",
        ["crossed its line since 2026-12-02T14:00Z"],
    )
    check_extracted_calls(
        meter,
        capsys,
        tmp_path,
        monkeypatch,
        "2026-12-02T17:00:00Z",
        [
            counted("2026-12-02T13:59:00Z", 9_125_000),
            counted("2026-12-02T14:01:00Z", 2_000_000),
        ],
        lines,
        [
            row(
                "routine",
                "Claude week over its line: 11.1M of 73.0M, line 10.4M",
                lines,
            )
        ],
    )


def test_equal_previous_85_percent_crosses(meter, capsys, tmp_path, monkeypatch):
    lines = report(
        "2026-12-05T17:00Z",
        "57.1",
        "63.1",
        "86.4",
        "41.7",
        [("alpha", "63.1")],
        "runs out 2026-12-06T08:08Z at this week's average rate",
        ["crossed 85% of 73.0M since 2026-12-05T14:00Z"],
    )
    check_extracted_calls(
        meter,
        capsys,
        tmp_path,
        monkeypatch,
        "2026-12-05T17:00:00Z",
        [
            counted("2026-12-05T13:59:00Z", 62_050_000),
            counted("2026-12-05T14:01:00Z", 1_000_001),
        ],
        lines,
        [
            row(
                "urgent",
                "Claude week past 85%: 63.1M of 73.0M; seats finish their step and park",
                lines,
            )
        ],
    )


def test_help_describes_options(meter, capsys):
    with pytest.raises(SystemExit) as error:
        meter.main(["--help"])
    assert error.value.code == 0
    help_text = capsys.readouterr().out
    assert (
        "Report the current Claude token week and optionally post it to Operator."
        in help_text
    )
    assert "--projects FOLDER" in help_text
    assert "--now WHEN" in help_text


@pytest.mark.parametrize(
    "now,expected",
    [
        (
            "2026-12-01T16:59:59Z",
            report(
                "2026-12-01T16:59Z",
                "100.0",
                "6.0",
                "8.2",
                "73.0",
                [("claude-opus-5-5", "6.0")],
                start="2026-11-24T17:00Z",
                end=START,
            ),
        ),
        ("2026-12-01T17:00:00Z", report(START, "0.0", "0.0", "0.0", "0.0")),
        (
            "2026-12-02T17:00:00Z",
            report(
                "2026-12-02T17:00Z",
                "14.3",
                "24.0",
                "32.9",
                "10.4",
                [("claude-opus-5-5", "24.0")],
                "runs out 2026-12-04T18:00Z at this week's average rate",
            ),
        ),
        (
            "2026-12-01T10:59:59-06:00",
            report(
                "2026-12-01T16:59Z",
                "100.0",
                "6.0",
                "8.2",
                "73.0",
                [("claude-opus-5-5", "6.0")],
                start="2026-11-24T17:00Z",
                end=START,
            ),
        ),
        (
            "2026-11-30",
            report(
                "2026-11-30T06:00Z",
                "79.2",
                "2.0",
                "2.7",
                "57.8",
                [("claude-opus-5-5", "2.0")],
                start="2026-11-24T17:00Z",
                end=START,
            ),
        ),
    ],
)
def test_week_boundaries(meter, capsys, tmp_path, local_zone, now, expected):
    if now == "2026-11-30":
        local_zone("CST6")
    check(meter, capsys, projects(tmp_path, "boundary"), now, expected)


def test_count_by_call_time_and_model(meter, capsys, tmp_path):
    expected = report(
        "2026-12-02T11:00Z",
        "10.7",
        "7.7",
        "10.5",
        "7.8",
        [("claude-sonnet-5-5", "3.8"), ("claude-opus-5-5", "3.5"), ("unknown", "0.4")],
    )
    check(meter, capsys, projects(tmp_path, "week"), "2026-12-02T11:00:00Z", expected)


def test_unreadable_call_times_are_excluded(meter, capsys, tmp_path, monkeypatch):
    records = [
        {
            "new": True,
            "ts": stamp,
            "model": "claude-opus-5-5",
            "in": 0,
            "cw": 9_000_000,
            "out": 0,
        }
        for stamp in (
            None,
            42,
            "",
            "yesterday",
            "2026-12-02T25:00Z",
            "2026-12-02T12:30:00",
        )
    ]
    records.append(
        {
            "new": True,
            "ts": "2026-12-02T12:30:00Z",
            "model": "claude-opus-5-5",
            "in": 0,
            "cw": 9_000_000,
            "out": 0,
        }
    )

    def extract(argv):
        assert argv == ["--projects", str(tmp_path / "unused")]
        (Path(os.environ["TOKEN_USAGE_OUT"]) / "calls.jsonl").write_text(
            "".join(json.dumps(record) + "\n" for record in records)
        )
        return 0

    monkeypatch.setattr(sys.modules["claude_tokens"], "main", extract)
    lines = report(
        "2026-12-02T14:59Z", "13.1", "9.0", "12.3", "9.6", [("claude-opus-5-5", "9.0")]
    )
    check(meter, capsys, tmp_path / "unused", "2026-12-02T14:59:00Z", lines)


@pytest.mark.parametrize(
    "kind,now,expected,priority,summary",
    [
        (
            "ranout",
            "2026-12-02T17:00:00Z",
            report(
                "2026-12-02T17:00Z",
                "14.3",
                "80.0",
                "109.6",
                "10.4",
                [("claude-opus-5-5", "80.0")],
                "ran out 2026-12-02T14:54Z at this week's average rate",
            ),
            None,
            None,
        ),
        (
            "line",
            "2026-12-01T20:00:00Z",
            report(
                "2026-12-01T20:00Z",
                "1.8",
                "7.0",
                "9.6",
                "1.3",
                [("claude-opus-5-5", "7.0")],
                "runs out 2026-12-03T00:17Z at this week's average rate",
                [f"crossed its line since {START}"],
            ),
            "routine",
            "Claude week over its line: 7.0M of 73.0M, line 1.3M",
        ),
        (
            "line",
            "2026-12-01T23:00:00Z",
            report(
                "2026-12-01T23:00Z",
                "3.6",
                "7.0",
                "9.6",
                "2.6",
                [("claude-opus-5-5", "7.0")],
                "runs out 2026-12-04T07:34Z at this week's average rate",
            ),
            None,
            None,
        ),
        (
            "line",
            "2026-12-01T18:30:00Z",
            report(
                "2026-12-01T18:30Z",
                "0.9",
                "7.0",
                "9.6",
                "0.7",
                [("claude-opus-5-5", "7.0")],
                "runs out 2026-12-02T08:38Z at this week's average rate",
                ["crossed its line since 2026-12-01T15:30Z"],
            ),
            "routine",
            "Claude week over its line: 7.0M of 73.0M, line 0.7M",
        ),
        (
            "eqline",
            "2026-12-01T18:40:48Z",
            report(
                "2026-12-01T18:40Z",
                "1.0",
                "0.7",
                "1.0",
                "0.7",
                [("claude-opus-5-5", "0.7")],
            ),
            None,
            None,
        ),
        (
            "overline",
            "2026-12-01T18:40:48Z",
            report(
                "2026-12-01T18:40Z",
                "1.0",
                "0.7",
                "1.0",
                "0.7",
                [("claude-opus-5-5", "0.7")],
                "runs out 2026-12-08T16:59Z at this week's average rate",
                ["crossed its line since 2026-12-01T15:40Z"],
            ),
            "routine",
            "Claude week over its line: 0.7M of 73.0M, line 0.7M",
        ),
        (
            "p85",
            "2026-12-05T17:00:00Z",
            report(
                "2026-12-05T17:00Z",
                "57.1",
                "63.0",
                "86.3",
                "41.7",
                [("claude-opus-5-5", "63.0")],
                "runs out 2026-12-06T08:14Z at this week's average rate",
                ["crossed 85% of 73.0M since 2026-12-05T14:00Z"],
            ),
            "urgent",
            "Claude week past 85%: 63.0M of 73.0M; seats finish their step and park",
        ),
        (
            "both",
            "2026-12-05T17:00:00Z",
            report(
                "2026-12-05T17:00Z",
                "57.1",
                "63.0",
                "86.3",
                "41.7",
                [("claude-opus-5-5", "63.0")],
                "runs out 2026-12-06T08:14Z at this week's average rate",
                [
                    "crossed its line since 2026-12-05T14:00Z",
                    "crossed 85% of 73.0M since 2026-12-05T14:00Z",
                ],
            ),
            "urgent",
            "Claude week past 85%: 63.0M of 73.0M; seats finish their step and park",
        ),
        (
            "eq85",
            "2026-12-05T17:00:00Z",
            report(
                "2026-12-05T17:00Z",
                "57.1",
                "62.0",
                "85.0",
                "41.7",
                [("claude-opus-5-5", "62.0")],
                "runs out 2026-12-06T09:56Z at this week's average rate",
                ["crossed its line since 2026-12-05T14:00Z"],
            ),
            "routine",
            "Claude week over its line: 62.0M of 73.0M, line 41.7M",
        ),
    ],
)
def test_crossings(meter, capsys, tmp_path, kind, now, expected, priority, summary):
    rows = [row(priority, summary, expected)] if priority else []
    check(meter, capsys, projects(tmp_path, kind), now, expected, post=True, rows=rows)


def test_line_without_post(meter, capsys, tmp_path):
    lines = report(
        "2026-12-01T20:00Z",
        "1.8",
        "7.0",
        "9.6",
        "1.3",
        [("claude-opus-5-5", "7.0")],
        "runs out 2026-12-03T00:17Z at this week's average rate",
        [f"crossed its line since {START}"],
    )
    check(meter, capsys, projects(tmp_path, "line"), "2026-12-01T20:00:00Z", lines)


@pytest.mark.parametrize(
    "kind,now,spent,pct,line,gone,outcome,crossing,post,priority,summary",
    [
        (
            "quiet",
            "2026-12-02T14:00:00Z",
            "9.0",
            "12.3",
            "9.1",
            "12.5",
            "won't run out this week at its average rate",
            (),
            True,
            None,
            None,
        ),
        (
            "quiet",
            "2026-12-02T13:59:00Z",
            "9.0",
            "12.3",
            "9.1",
            "12.5",
            "won't run out this week at its average rate",
            (),
            True,
            None,
            None,
        ),
        (
            "quiet",
            "2026-12-02T14:59:00Z",
            "9.0",
            "12.3",
            "9.6",
            "13.1",
            "won't run out this week at its average rate",
            (),
            True,
            None,
            None,
        ),
        (
            "busy",
            "2026-12-02T14:00:00Z",
            "10.0",
            "13.7",
            "9.1",
            "12.5",
            "runs out 2026-12-08T02:18Z at this week's average rate",
            ("crossed its line since 2026-12-02T11:00Z",),
            True,
            "routine",
            "Claude week over its line: 10.0M of 73.0M, line 9.1M",
        ),
        (
            "busy",
            "2026-12-02T14:00:00Z",
            "10.0",
            "13.7",
            "9.1",
            "12.5",
            "runs out 2026-12-08T02:18Z at this week's average rate",
            ("crossed its line since 2026-12-02T11:00Z",),
            False,
            None,
            None,
        ),
    ],
)
def test_daily(
    meter,
    capsys,
    tmp_path,
    kind,
    now,
    spent,
    pct,
    line,
    gone,
    outcome,
    crossing,
    post,
    priority,
    summary,
):
    lines = report(
        now.replace(":00Z", "Z"),
        gone,
        spent,
        pct,
        line,
        [("claude-opus-5-5", spent)],
        outcome,
        crossing,
    )
    rows = []
    if post and priority:
        rows.append(row(priority, summary, lines))
    if post and now[11:13] == "14":
        rows.append(
            row(
                "routine",
                f"Claude week report: {spent}M of 73.0M, line {line}M",
                lines,
                daily=True,
            )
        )
    check(meter, capsys, projects(tmp_path, kind), now, lines, post=post, rows=rows)


def test_missing_projects(meter, capsys, tmp_path):
    lines = report("2026-12-02T14:00Z", "12.5", "0.0", "0.0", "9.1")
    check(
        meter,
        capsys,
        tmp_path / "missing",
        "2026-12-02T14:00:00Z",
        lines,
        post=True,
        rows=[
            row(
                "routine",
                "Claude week report: 0.0M of 73.0M, line 9.1M",
                lines,
                daily=True,
            )
        ],
    )


def test_failed_rows_are_all_attempted(meter, capsys, tmp_path):
    lines = report(
        "2026-12-02T14:00Z",
        "12.5",
        "10.0",
        "13.7",
        "9.1",
        [("claude-opus-5-5", "10.0")],
        "runs out 2026-12-08T02:18Z at this week's average rate",
        ["crossed its line since 2026-12-02T11:00Z"],
    )
    rows = [
        row("routine", "Claude week over its line: 10.0M of 73.0M, line 9.1M", lines),
        row(
            "routine",
            "Claude week report: 10.0M of 73.0M, line 9.1M",
            lines,
            daily=True,
        ),
    ]
    check(
        meter,
        capsys,
        projects(tmp_path, "busy"),
        "2026-12-02T14:00:00Z",
        lines,
        post=True,
        rows=rows,
        codes=(3, 0),
        rc=1,
    )


def test_run_lookup_at_call_time(meter, capsys, tmp_path, monkeypatch):
    fake = Fake()
    monkeypatch.setattr(subprocess, "run", fake)
    lines = report(
        "2026-12-01T20:00Z",
        "1.8",
        "7.0",
        "9.6",
        "1.3",
        [("claude-opus-5-5", "7.0")],
        "runs out 2026-12-03T00:17Z at this week's average rate",
        [f"crossed its line since {START}"],
    )
    assert (
        meter.main(
            [
                "--projects",
                str(projects(tmp_path, "line")),
                "--now",
                "2026-12-01T20:00:00Z",
                "--post",
            ]
        )
        == 0
    )
    assert capsys.readouterr().out == "\n".join(lines) + "\n"
    assert fake.commands == [
        row("routine", "Claude week over its line: 7.0M of 73.0M, line 1.3M", lines)
    ]


def test_default_projects_read_at_call_time(meter, capsys, tmp_path, monkeypatch):
    source = projects(tmp_path, "quiet") / "-p" / "s.jsonl"
    home = Path(os.environ["HOME"])
    target = home / ".claude/projects/-p/s.jsonl"
    target.parent.mkdir(parents=True)
    target.write_bytes(source.read_bytes())
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    lines = report(
        "2026-12-02T14:59Z", "13.1", "9.0", "12.3", "9.6", [("claude-opus-5-5", "9.0")]
    )
    assert meter.main(["--now", "2026-12-02T14:59:00Z"]) == 0
    assert capsys.readouterr().out == "\n".join(lines) + "\n"


@pytest.mark.parametrize("preset", [False, True])
def test_output_isolation(meter, capsys, tmp_path, monkeypatch, preset):
    quiet = projects(tmp_path, "quiet")
    cwd, temporary, previous = (tmp_path / name for name in ("cwd", "tmp", "preset"))
    for folder in (cwd, temporary, previous):
        folder.mkdir()
    monkeypatch.chdir(cwd)
    monkeypatch.setattr(tempfile, "tempdir", str(temporary))
    if preset:
        monkeypatch.setenv("TOKEN_USAGE_OUT", str(previous))
    lines = report(
        "2026-12-02T14:59Z", "13.1", "9.0", "12.3", "9.6", [("claude-opus-5-5", "9.0")]
    )
    check(meter, capsys, quiet, "2026-12-02T14:59:00Z", lines)
    assert os.environ.get("TOKEN_USAGE_OUT") == (str(previous) if preset else None)
    assert (
        list(cwd.iterdir())
        == list(temporary.iterdir())
        == list(previous.iterdir())
        == []
    )


def test_bad_now(meter, capsys):
    with pytest.raises(SystemExit) as error:
        meter.main(["--now", "yesterday"])
    assert error.value.code == 2
    output = capsys.readouterr()
    assert output.out == ""
    assert (
        output.err.splitlines()[-1]
        == "meter.py: error: argument --now: not an ISO 8601 date or date and time: 'yesterday'"
    )


def test_current_time(meter, capsys, tmp_path):
    before = dt.datetime.now(dt.timezone.utc).replace(second=0, microsecond=0)
    assert meter.main(["--projects", str(projects(tmp_path, "quiet"))]) == 0
    after = dt.datetime.now(dt.timezone.utc)
    printed = re.search(r"now ([0-9T:\-]+Z),", capsys.readouterr().out).group(1)
    moment = dt.datetime.strptime(printed, "%Y-%m-%dT%H:%MZ").replace(
        tzinfo=dt.timezone.utc
    )
    assert before <= moment <= after


def test_script_entry(meter, capsys, tmp_path, monkeypatch):
    quiet = projects(tmp_path, "quiet")
    monkeypatch.setattr(
        sys,
        "argv",
        [str(SCRIPT), "--projects", str(quiet), "--now", "2026-12-02T14:59:00Z"],
    )
    with pytest.raises(SystemExit) as error:
        runpy.run_path(str(SCRIPT), run_name="__main__")
    assert error.value.code == 0
    lines = report(
        "2026-12-02T14:59Z", "13.1", "9.0", "12.3", "9.6", [("claude-opus-5-5", "9.0")]
    )
    assert capsys.readouterr().out == "\n".join(lines) + "\n"


def test_service_file():
    assert (UNITS / "token-meter.service").read_text().splitlines() == [
        "[Unit]",
        "Description=Report the week's Claude tokens to Operator (Token baseline decision 14)",
        "",
        "[Service]",
        "Type=oneshot",
        "TimeoutStartSec=15min",
        "ExecStart=/usr/bin/python3 %h/Documents/claude-config/tools/token-usage/meter.py --post",
    ]


def test_timer_file():
    assert (UNITS / "token-meter.timer").read_text().splitlines() == [
        "[Unit]",
        "Description=Run the weekly Claude token meter every three hours",
        "",
        "[Timer]",
        "OnCalendar=*-*-* 02,05,08,11,14,17,20,23:00:00 UTC",
        "Persistent=true",
        "",
        "[Install]",
        "WantedBy=timers.target",
    ]


def test_cleanup_when_extractor_raises(meter, capsys, tmp_path, monkeypatch):
    quiet = projects(tmp_path, "quiet")
    cwd, temporary, previous = (tmp_path / name for name in ("cwd", "tmp", "preset"))
    for folder in (cwd, temporary, previous):
        folder.mkdir()
    monkeypatch.chdir(cwd)
    monkeypatch.setattr(tempfile, "tempdir", str(temporary))
    monkeypatch.setenv("TOKEN_USAGE_OUT", str(previous))

    def fail(argv):
        (Path(os.environ["TOKEN_USAGE_OUT"]) / "data").write_bytes(b"x" * 1000)
        raise RuntimeError("extractor failed")

    monkeypatch.setattr(sys.modules["claude_tokens"], "main", fail)
    with pytest.raises(RuntimeError, match="extractor failed"):
        meter.main(["--projects", str(quiet), "--now", "2026-12-02T14:59:00Z"])
    assert capsys.readouterr().out == ""
    assert os.environ["TOKEN_USAGE_OUT"] == str(previous)
    assert (
        list(cwd.iterdir())
        == list(temporary.iterdir())
        == list(previous.iterdir())
        == []
    )


def test_cleanup_when_every_row_fails(meter, capsys, tmp_path, monkeypatch):
    temporary = tmp_path / "tmp"
    temporary.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temporary))
    lines = report(
        "2026-12-02T14:00Z",
        "12.5",
        "10.0",
        "13.7",
        "9.1",
        [("claude-opus-5-5", "10.0")],
        "runs out 2026-12-08T02:18Z at this week's average rate",
        ["crossed its line since 2026-12-02T11:00Z"],
    )
    rows = [
        row("routine", "Claude week over its line: 10.0M of 73.0M, line 9.1M", lines),
        row(
            "routine",
            "Claude week report: 10.0M of 73.0M, line 9.1M",
            lines,
            daily=True,
        ),
    ]
    check(
        meter,
        capsys,
        projects(tmp_path, "busy"),
        "2026-12-02T14:00:00Z",
        lines,
        post=True,
        rows=rows,
        codes=(3, 3),
        rc=1,
    )
    assert list(temporary.iterdir()) == []
