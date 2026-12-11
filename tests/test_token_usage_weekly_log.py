import datetime
import importlib.util
import io
import json
import os
from pathlib import Path
import random
import re
import runpy
import subprocess
import sys
import threading
import time

import pytest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools/token-usage/weekly_log.py"
FIXTURES = ROOT / "tests/fixtures/weekly_log"
RENDER = (FIXTURES / "render.json").read_bytes()
RENDER_FIRST = (FIXTURES / "render-first.json").read_bytes()
NOW = datetime.datetime(2026, 12, 11, 9, 0, 0, tzinfo=datetime.timezone.utc)
RESET = 1797354000
NEXT_RESET = 1797958800


@pytest.fixture
def weekly():
    name = "tools.token-usage.weekly_log"
    spec = importlib.util.spec_from_file_location(name, SCRIPT)
    module = importlib.util.module_from_spec(spec)
    previous = sys.modules.get(name)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
        yield module
    finally:
        if previous is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = previous


class Out(io.BytesIO):
    """A binary stdout that keeps its bytes after close and can probe at close."""

    def __init__(self, probe=None):
        super().__init__()
        self.probe = probe
        self.data = None
        self.probed = None
        self.flushed_before_close = False

    def flush(self):
        super().flush()
        if not self.closed:
            self.flushed_before_close = True

    def close(self):
        if self.data is None:
            self.data = self.getvalue()
            if self.probe is not None:
                self.probed = self.probe()
        super().close()


class BrokenOut(io.RawIOBase):
    def writable(self):
        return True

    def write(self, data):
        raise BrokenPipeError("closed")

    def flush(self):
        raise BrokenPipeError("closed")


class BrokenIn:
    def read(self, *args):
        raise OSError("unreadable")


def config_dir():
    return Path(os.environ["CLAUDE_CONFIG_DIR"])


def log_path():
    return config_dir() / "usage" / "weekly.jsonl"


def run(module, data, now=NOW, probe=None):
    out = Out(probe)
    code = module.main(stdin=io.BytesIO(data), stdout=out, now=now)
    return code, out


def render(percentage=74, reset=RESET, seven_day=None):
    data = json.loads(RENDER)
    data["rate_limits"]["seven_day"] = (
        {"used_percentage": percentage, "resets_at": reset}
        if seven_day is None
        else seven_day
    )
    return json.dumps(data).encode()


def line(percentage, reset=RESET, ts="2026-12-10T09:00:00Z"):
    return (
        json.dumps(
            {"resets_at": reset, "ts": ts, "used_percentage": percentage},
            sort_keys=True,
        )
        + "\n"
    )


def seed(text):
    path = log_path()
    path.parent.mkdir(parents=True)
    data = text.encode() if isinstance(text, str) else text
    path.write_bytes(data)
    return path


def seven_day_variants():
    ok = {"used_percentage": 73, "resets_at": RESET}
    variants = []
    for bad in (True, "73", float("nan"), -1, 101):
        variants.append(dict(ok, used_percentage=bad))
    for bad in (True, 1797354000.5, "1797354000", 0):
        variants.append(dict(ok, resets_at=bad))
    variants.append(None)
    return variants


def bad_inputs():
    inputs = [RENDER_FIRST, b"", b"not json", b"[1, 2]"]
    for seven_day in seven_day_variants():
        data = json.loads(RENDER)
        if seven_day is None:
            data["rate_limits"]["seven_day"] = None
        else:
            data["rate_limits"]["seven_day"] = seven_day
        inputs.append(json.dumps(data).encode())
    data = json.loads(RENDER)
    del data["rate_limits"]["seven_day"]
    inputs.append(json.dumps(data).encode())
    return inputs


# C1
def test_c1_logs_the_reading_and_passes_the_input_through(weekly):
    old = os.umask(0o022)
    try:
        code, out = run(weekly, RENDER, probe=lambda: log_path().exists())
    finally:
        os.umask(old)
    assert code == 0
    assert out.closed
    assert out.data == RENDER
    assert out.probed is False
    assert out.flushed_before_close
    stat = log_path().stat()
    assert log_path().read_text() == (
        '{"resets_at": 1797354000, "ts": "2026-12-11T09:00:00Z", '
        '"used_percentage": 74}\n'
    )
    assert stat.st_mtime_ns == int(NOW.timestamp()) * 10**9
    assert stat.st_atime_ns == int(NOW.timestamp()) * 10**9
    assert stat.st_mode & 0o777 == 0o644


@pytest.fixture
def auckland_time(monkeypatch):
    monkeypatch.setenv("TZ", "Pacific/Auckland")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def test_c1_defaults_come_from_the_process_streams(weekly, monkeypatch, auckland_time):
    class Std:
        def __init__(self, buffer):
            self.buffer = buffer

    out = Out()
    monkeypatch.setattr(sys, "stdin", Std(io.BytesIO(RENDER)))
    monkeypatch.setattr(sys, "stdout", Std(out))
    assert weekly.main() == 0
    assert out.data == RENDER
    entry = json.loads(log_path().read_text())
    assert entry["used_percentage"] == 74
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", entry["ts"])
    logged = datetime.datetime.strptime(entry["ts"], "%Y-%m-%dT%H:%M:%SZ")
    logged = logged.replace(tzinfo=datetime.timezone.utc)
    now = datetime.datetime.now(datetime.timezone.utc)
    assert abs((now - logged).total_seconds()) < 60


# C2
@pytest.mark.parametrize("data", bad_inputs())
def test_c2_not_a_reading_touches_nothing(weekly, data):
    code, out = run(weekly, data)
    assert code == 0
    assert out.data == data
    assert not (config_dir() / "usage").exists()


@pytest.mark.parametrize("data", bad_inputs())
def test_c2_not_a_reading_leaves_an_existing_log_alone(weekly, data):
    path = seed(line(73))
    os.utime(path, (1_000_000, 1_000_000))
    before = path.read_bytes()
    code, out = run(weekly, data)
    assert code == 0
    assert out.data == data
    assert path.read_bytes() == before
    assert path.stat().st_mtime_ns == 1_000_000 * 10**9


@pytest.mark.parametrize("percentage", [0, 100, 0.0, 100.0, 99.5])
def test_c2_the_edges_of_the_range_count(weekly, percentage):
    run(weekly, render(percentage))
    assert json.loads(log_path().read_text())["used_percentage"] == percentage


# C3
def test_c3_appends_only_a_higher_reading_and_marks_every_valid_one(weekly):
    path = seed(line(73))
    run(weekly, render(74))
    after_74 = path.read_bytes()
    assert after_74.endswith(
        b'{"resets_at": 1797354000, "ts": "2026-12-11T09:00:00Z", '
        b'"used_percentage": 74}\n'
    )
    assert after_74.count(b"\n") == 2
    for minutes, percentage in ((1, 74), (2, 56)):
        now = NOW + datetime.timedelta(minutes=minutes)
        run(weekly, render(percentage), now=now)
        assert path.read_bytes() == after_74
        assert path.stat().st_mtime_ns == int(now.timestamp()) * 10**9


def test_c3_the_weeks_highest_counts_not_the_last_line(weekly):
    path = seed(line(80) + line(70))
    before = path.read_bytes()
    run(weekly, render(75))
    assert path.read_bytes() == before


# C4
def test_c4_a_new_week_counts_even_when_lower(weekly):
    path = seed(line(73))
    run(weekly, render(5, NEXT_RESET))
    lines = path.read_text().splitlines()
    assert len(lines) == 2
    assert json.loads(lines[1])["resets_at"] == NEXT_RESET
    assert json.loads(lines[1])["used_percentage"] == 5


# C5
def test_c5_a_fraction_above_the_highest_counts(weekly):
    path = seed(line(73))
    run(weekly, render(73.5))
    assert json.loads(path.read_text().splitlines()[1])["used_percentage"] == 73.5
    after = path.read_bytes()
    run(weekly, render(73))
    assert path.read_bytes() == after


# C6
def test_c6_junk_lines_are_ignored_and_left_in_place(weekly):
    original = (
        line(73)
        + "\n"
        + '{"resets_at": 1797354000, "used_percentage": "90"}\n'
        + '{"resets_at": 1797354000, "used_percentage": 80'
    ).encode()
    path = seed(original)
    run(weekly, render(74))
    data = path.read_bytes()
    assert data.startswith(original)
    added = data[len(original) :]
    assert added.startswith(b"\n")
    assert added.count(b"\n") == 2
    assert json.loads(data.splitlines()[-1])["used_percentage"] == 74


def test_c6_a_log_ending_in_a_newline_gets_no_extra_blank_line(weekly):
    path = seed(line(73))
    run(weekly, render(74))
    assert b"\n\n" not in path.read_bytes()


def test_c6_ignores_lines_with_wrong_types_even_when_higher(weekly):
    junk = (
        '{"resets_at": 1797354000, "used_percentage": true}\n'
        '{"resets_at": true, "used_percentage": 99}\n'
        '{"resets_at": 1797354000, "used_percentage": 101}\n'
        '{"resets_at": 1797354000, "used_percentage": NaN}\n'
        "[1, 2]\n"
        '"text"\n'
    )
    path = seed(line(73) + junk)
    run(weekly, render(74))
    assert path.read_bytes().endswith(
        b'{"resets_at": 1797354000, "ts": "2026-12-11T09:00:00Z", '
        b'"used_percentage": 74}\n'
    )


def test_c6_a_junk_line_does_not_end_the_read(weekly):
    path = seed("garbage\n" + line(80))
    before = path.read_bytes()
    run(weekly, render(75))
    assert path.read_bytes() == before


def test_c2_the_smallest_reset_counts(weekly):
    run(weekly, render(5, 1))
    assert json.loads(log_path().read_text())["resets_at"] == 1


def test_c6_an_empty_log_gets_the_line_without_a_leading_newline(weekly):
    path = seed(b"")
    run(weekly, render(74))
    assert path.read_bytes().startswith(b"{")


# C7
def test_c7_unset_variable_uses_the_home_folder(weekly, monkeypatch):
    monkeypatch.delenv("CLAUDE_CONFIG_DIR")
    run(weekly, RENDER)
    assert (Path(os.environ["HOME"]) / ".claude/usage/weekly.jsonl").exists()


def test_c7_empty_variable_counts_as_unset(weekly, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "")
    run(weekly, RENDER)
    assert (Path(os.environ["HOME"]) / ".claude/usage/weekly.jsonl").exists()
    assert not (Path.cwd() / "usage").exists()


def test_c7_a_set_variable_wins_and_home_is_left_alone(weekly):
    run(weekly, RENDER)
    assert log_path().exists()
    assert not (Path(os.environ["HOME"]) / ".claude").exists()


# C8
def test_c8_a_folder_that_cannot_be_made_does_not_fail(weekly, monkeypatch, capsys, tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(blocker / "sub"))
    code, out = run(weekly, RENDER)
    assert code == 0
    assert out.data == RENDER
    assert capsys.readouterr().err == ""


def test_c8_a_log_that_is_a_directory_does_not_fail(weekly, capsys):
    log_path().mkdir(parents=True)
    code, out = run(weekly, RENDER)
    assert code == 0
    assert out.data == RENDER
    assert capsys.readouterr().err == ""


def test_c8_an_unreadable_log_does_not_fail(weekly, capsys):
    path = seed(line(73))
    path.chmod(0)
    try:
        if os.access(path, os.R_OK):
            pytest.skip("permissions are not enforced for this user")
        code, out = run(weekly, RENDER)
    finally:
        path.chmod(0o644)
    assert code == 0
    assert out.data == RENDER
    assert capsys.readouterr().err == ""


# C9
def test_c9_a_broken_stdout_still_logs(weekly):
    code = weekly.main(stdin=io.BytesIO(RENDER), stdout=BrokenOut(), now=NOW)
    assert code == 0
    assert json.loads(log_path().read_text())["used_percentage"] == 74


def test_c9_a_stdin_error_writes_nothing(weekly, capsys):
    out = Out()
    code = weekly.main(stdin=BrokenIn(), stdout=out, now=NOW)
    assert code == 0
    assert out.getvalue() == b"" and (out.data in (None, b""))
    assert not (config_dir() / "usage").exists()
    assert capsys.readouterr().err == ""


# C10
def test_c10_large_input_that_is_not_utf8_passes_through(weekly):
    data = b"\xff\xfe" * (5 * 1024 * 1024)
    code, out = run(weekly, data)
    assert code == 0
    assert out.data == data
    assert not (config_dir() / "usage").exists()


# C11
def test_c11_simultaneous_renders_leave_only_whole_lines(weekly):
    percentages = list(range(50, 70))
    random.Random(7).shuffle(percentages)
    barrier = threading.Barrier(len(percentages))
    codes = []

    def work(percentage):
        data = render(percentage)
        barrier.wait()
        codes.append(run(weekly, data)[0])

    threads = [threading.Thread(target=work, args=(p,)) for p in percentages]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert codes == [0] * 20
    text = log_path().read_text()
    lines = text.splitlines()
    assert text.endswith("\n")
    assert 1 <= len(lines) <= 20
    for entry in lines:
        parsed = json.loads(entry)
        assert set(parsed) == {"resets_at", "ts", "used_percentage"}
        assert entry == json.dumps(parsed, sort_keys=True)
    assert max(json.loads(entry)["used_percentage"] for entry in lines) == 69


# C12
def test_c12_runs_as_a_script(tmp_path):
    folder = tmp_path / "claude"
    folder.mkdir()
    env = {
        "CLAUDE_CONFIG_DIR": str(folder),
        "HOME": str(tmp_path / "home"),
        "PATH": os.environ["PATH"],
    }
    # conftest.py keeps the user site's packages reachable; under mutmut the
    # mutated script imports mutmut's trampoline from there.
    if "PYTHONUSERBASE" in os.environ:
        env["PYTHONUSERBASE"] = os.environ["PYTHONUSERBASE"]
    done = subprocess.run(
        [sys.executable, str(SCRIPT)], input=RENDER, capture_output=True, env=env
    )
    assert done.returncode == 0
    assert done.stdout == RENDER
    assert done.stderr == b""
    entry = json.loads((folder / "usage/weekly.jsonl").read_text())
    assert entry["used_percentage"] == 74
    assert entry["resets_at"] == RESET
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", entry["ts"])


def test_c12_main_block_runs_in_process(tmp_path, monkeypatch):
    class Std:
        def __init__(self, buffer):
            self.buffer = buffer

    out = Out()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.setattr(sys, "stdin", Std(io.BytesIO(RENDER)))
    monkeypatch.setattr(sys, "stdout", Std(out))
    with pytest.raises(SystemExit) as error:
        runpy.run_path(str(SCRIPT), run_name="__main__")
    assert error.value.code == 0
    assert out.data == RENDER
    entry = json.loads((tmp_path / "claude/usage/weekly.jsonl").read_text())
    assert entry["used_percentage"] == 74


def test_c6_a_log_line_nested_too_deep_does_not_end_the_read(weekly):
    path = log_path()
    path.parent.mkdir(parents=True)
    deep = b"[" * 1000000 + b"]" * 1000000
    path.write_bytes(deep + b"\n")
    code, out = run(weekly, RENDER)
    assert code == 0
    assert out.data == RENDER
    lines = path.read_bytes().split(b"\n")
    assert json.loads(lines[-2])["used_percentage"] == 74


# C13
def test_c13_documentation_names_the_script():
    # Under mutmut, ROOT is the mutants copy, which doesn't hold ARCHITECTURE.md.
    docs = ROOT.parent if ROOT.name == "mutants" else ROOT
    architecture = (docs / "ARCHITECTURE.md").read_text().splitlines()
    rows = [
        row
        for row in architecture
        if row.startswith("|") and "tools/token-usage/weekly_log.py" in row.split("|")[1]
    ]
    assert len(rows) == 1
    assert len(rows[0].strip().strip("|").split("|")) == 5
    readme = (docs / "tools/token-usage/README.md").read_text()
    start = readme.index("## The weekly log")
    end = readme.index("## Limits")
    assert start < end
    assert "weekly_log.py |" in readme[start:end]
