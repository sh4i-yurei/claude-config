"""Report the current Claude usage week from the weekly log and optionally post it."""

import argparse
from datetime import datetime, timedelta, timezone
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import weekly_log


WEEK = 604_800
UTC = timezone.utc
STAMP = "%Y-%m-%dT%H:%MZ"


def iso_time(value):
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"not an ISO 8601 date or date and time: {value!r}"
        ) from None
    return moment.astimezone(UTC)


def _logged_readings(path, now):
    """Return the current reset and its timestamped readings, or no reset."""
    try:
        data = path.read_bytes()
        mtime = path.stat().st_mtime
    except FileNotFoundError:
        return None, [], None, None
    except OSError as error:
        return None, [], None, error
    readings = []
    for raw in data.split(b"\n"):
        found = weekly_log.log_line(raw)
        if found is None or found[2] is None or found[2] > now:
            continue
        readings.append(found)
    now_seconds = now.timestamp()
    resets = [reset for reset, _, _ in readings
              if now_seconds < reset <= now_seconds + WEEK]
    if not resets:
        return None, [], mtime, None
    reset = min(resets)
    return reset, [(amount, stamp) for r, amount, stamp in readings if r == reset], mtime, None


def _highest_at(readings, moment):
    highest = None
    for amount, stamp in readings:
        if stamp <= moment and (highest is None or amount > highest[0]):
            highest = amount, stamp
    return highest


PODMAN = ["/usr/bin/podman", "container", "inspect", "--format", "{{.State.Running}}", "dev"]


def _not_running(run):
    """Return why the dev container isn't running, or None when it is."""
    try:
        result = run(PODMAN, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as error:
        return str(error)
    if result.returncode != 0:
        return f"podman exited {result.returncode}"
    answer = result.stdout.strip()
    if not answer:
        return "podman printed nothing"
    if answer != "true":
        return f"podman says {answer}"
    return None


def _post(rows, body, run):
    if not rows:
        return 0
    if run is None:
        run = subprocess.run
    # Posting goes through distrobox, which starts a stopped container, so
    # ask podman first and post nothing unless the container is already up.
    reason = _not_running(run)
    if reason is not None:
        print(f"dev container isn't running: not posting ({reason})", file=sys.stderr)
        return 1
    status = 0
    for priority, summary, daily in rows:
        command = [
            "/bin/bash", "-lc", 'exec distrobox "$@"', "_", "enter", "dev", "--",
            "bash", "-lc", 'exec "$@"', "_", "rig", "queue", "create",
            "--source", "token-meter@workflow-engine",
            "--destination", "main-lead@hq",
            "--priority", priority,
            "--tags", "project:token-baseline-and-quick-wins,item:E,token-meter",
            "--summary", summary,
            "--body", body,
        ]
        if daily:
            command.append("--no-nudge")
        result = run(command)
        if result.returncode != 0:
            print(f"rig queue create exited {result.returncode}", file=sys.stderr)
            status = 1
    return status


def main(argv=None, run=None):
    parser = argparse.ArgumentParser(prog="meter.py", description=__doc__)
    parser.add_argument("--now", metavar="WHEN", type=iso_time)
    parser.add_argument("--post", action="store_true")
    args = parser.parse_args(argv)
    now = args.now if args.now is not None else datetime.now(UTC)
    path = weekly_log.log_path()
    reset, readings, mtime, error = _logged_readings(path, now)
    current = _highest_at(readings, now)
    rows = []
    if error is not None:
        lines = [f"no reading for this week: can't read {path} ({error.strerror})"]
        live = False
    elif reset is None or current is None:
        lines = [f"no reading for this week in {path}"]
        live = False
    else:
        end = datetime.fromtimestamp(reset, UTC)
        start = end - timedelta(seconds=WEEK)
        elapsed = (now - start).total_seconds()
        gone = 100 * elapsed / WEEK
        earlier = now - timedelta(hours=3)
        lines = [
            f"week {start.strftime(STAMP)} to {end.strftime(STAMP)}, now {now.strftime(STAMP)}, {gone:.1f}% gone"
        ]
        live = now.timestamp() - mtime <= 900
        if not live:
            changed = datetime.fromtimestamp(mtime, UTC)
            lines.append(f"no live reading: the weekly log last changed {changed.strftime(STAMP)}")
        else:
            amount, stamp = current
            lines.append(f"used {amount:g}% at {stamp.strftime(STAMP)}, line {gone:.1f}%")
            if amount == 0:
                lines.append("won't run out this week at its average rate")
            else:
                seconds = elapsed * 100 / amount
                if seconds >= WEEK:
                    lines.append("won't run out this week at its average rate")
                else:
                    runout = start + timedelta(seconds=seconds)
                    verb = "ran out" if runout <= now else "runs out"
                    lines.append(f"{verb} {runout.strftime(STAMP)} at this week's average rate")
            previous = _highest_at(readings, earlier)
            previous_line = 100 * (earlier - start).total_seconds() / WEEK
            crossed_line = amount > gone and (
                previous is None or previous[0] <= previous_line
            )
            crossed_mark = amount > 85 and (
                previous is None or previous[0] <= 85
            )
            if crossed_line:
                lines.append(f"crossed its line since {earlier.strftime(STAMP)}")
            if crossed_mark:
                lines.append(f"crossed 85% of the week since {earlier.strftime(STAMP)}")
            if crossed_mark:
                rows.append(("urgent", f"Claude week past 85%: {amount:g}% used, line {gone:.1f}%", False))
            elif crossed_line:
                rows.append(("routine", f"Claude week over its line: {amount:g}% used, line {gone:.1f}%", False))
    if now.hour == 14:
        summary = (
            f"Claude week report: {current[0]:g}% used, line {gone:.1f}%"
            if live else "Claude week report: no live reading"
        )
        rows.append(("routine", summary, True))
    print("\n".join(lines))
    if not args.post:
        return 0
    return _post(rows, "\n".join(lines), run)


if __name__ == "__main__":
    sys.exit(main())
