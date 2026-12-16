"""Log the highest real weekly usage reading for each week.

Runs in front of Claude Code's statusline command, as a pipe stage. It copies
its input to its output unchanged, then, when the input carries a real weekly
reading, appends it to a log if it beats the highest reading already logged for
the same week. It never fails and never waits, because the status bar waits for
it to exit.

This script owns the log's line format. The meter uses log_line and log_path.
"""

import datetime
import json
import os
from pathlib import Path
import sys


def _reading(entry):
    """Return (resets_at, used_percentage) when entry is a real reading, else None."""
    if not isinstance(entry, dict):
        return None
    percentage = entry.get("used_percentage")
    reset = entry.get("resets_at")
    if isinstance(percentage, bool) or not isinstance(percentage, (int, float)):
        return None
    if not 0 <= percentage <= 100:
        return None
    if isinstance(reset, bool) or not isinstance(reset, int) or reset <= 0:
        return None
    return reset, percentage


def log_path():
    folder = os.environ.get("CLAUDE_CONFIG_DIR")
    base = Path(folder) if folder else Path.home() / ".claude"
    return base / "usage" / "weekly.jsonl"


def log_line(raw):
    """Parse one logged reading, including its optional UTC timestamp."""
    try:
        entry = json.loads(raw)
        found = _reading(entry)
    except (ValueError, RecursionError):
        return None
    if found is None:
        return None
    stamp = entry.get("ts")
    when = None
    if isinstance(stamp, str):
        try:
            when = datetime.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            pass
        else:
            when = when.replace(tzinfo=datetime.timezone.utc)
    return found[0], found[1], when


def _highest_for(data, reset):
    """The highest counted percentage for this reset in the log's bytes, or None."""
    highest = None
    for raw in data.split(b"\n"):
        found = log_line(raw)
        if found is not None and found[0] == reset:
            if highest is None or found[1] > highest:
                highest = found[1]
    return highest


def _record(raw, now):
    try:
        found = _reading(json.loads(raw).get("rate_limits", {}).get("seven_day"))
    except (ValueError, AttributeError):
        return
    if found is None:
        return
    reset, percentage = found
    path = log_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        data = b""
    highest = _highest_for(data, reset)
    if highest is None or percentage > highest:
        text = json.dumps(
            {
                "used_percentage": percentage,
                "ts": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "resets_at": reset,
            },
            sort_keys=True,
        )
        payload = (text + "\n").encode()
        if data and not data.endswith(b"\n"):
            payload = b"\n" + payload
        descriptor = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        try:
            os.write(descriptor, payload)
        finally:
            os.close(descriptor)
    stamp = now.timestamp()
    os.utime(path, (stamp, stamp))


def main(stdin=None, stdout=None, now=None):
    try:
        raw = (stdin if stdin is not None else sys.stdin.buffer).read()
    except Exception:
        return 0
    out = stdout if stdout is not None else sys.stdout.buffer
    for step in ("write", "flush", "close"):
        try:
            getattr(out, step)(*((raw,) if step == "write" else ()))
        except Exception:
            pass
    try:
        _record(
            raw,
            now if now is not None else datetime.datetime.now(datetime.timezone.utc),
        )
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
