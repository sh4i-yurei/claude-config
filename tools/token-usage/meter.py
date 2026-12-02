"""Report the current Claude token week and optionally post it to Operator."""

import argparse
from collections import Counter
from datetime import datetime, time, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import claude_tokens


LIMIT = 73_000_000
MARK = 62_050_000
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
    return (moment.astimezone() if moment.tzinfo is None else moment).astimezone(UTC)


def week_start(now):
    tuesday = now.date() - timedelta(days=(now.weekday() - 1) % 7)
    start = datetime.combine(tuesday, time(17), UTC)
    return start - timedelta(days=7) if start > now else start


def counted_calls(path, start, now):
    calls = []
    with path.open() as source:
        for line in source:
            call = json.loads(line)
            stamp = call.get("ts")
            if not call.get("new") or not isinstance(stamp, str) or not stamp:
                continue
            try:
                moment = datetime.fromisoformat(stamp)
            except ValueError:
                continue
            if moment.tzinfo is None:
                continue
            moment = moment.astimezone(UTC)
            if start <= moment < now:
                tokens = call["in"] + call["cw"] + call["out"]
                calls.append((moment, call.get("model") or "unknown", tokens))
    return calls


def main(argv=None, run=None):
    parser = argparse.ArgumentParser(prog="meter.py", description=__doc__)
    parser.add_argument(
        "--projects", metavar="FOLDER", default=os.path.expanduser("~/.claude/projects")
    )
    parser.add_argument("--now", metavar="WHEN", type=iso_time)
    parser.add_argument("--post", action="store_true")
    args = parser.parse_args(argv)
    now = args.now if args.now is not None else datetime.now(UTC)
    start = week_start(now)
    end = start + timedelta(seconds=WEEK)
    earlier = now - timedelta(hours=3)

    with tempfile.TemporaryDirectory() as folder:
        previous = os.environ.get("TOKEN_USAGE_OUT")
        try:
            os.environ["TOKEN_USAGE_OUT"] = folder
            claude_tokens.main(["--projects", args.projects])
        finally:
            if previous is None:
                os.environ.pop("TOKEN_USAGE_OUT", None)
            else:
                os.environ["TOKEN_USAGE_OUT"] = previous
        calls = counted_calls(Path(folder) / "calls.jsonl", start, now)

    elapsed = (now - start).total_seconds()
    total = sum(tokens for _, _, tokens in calls)
    line = LIMIT * elapsed / WEEK
    models = Counter()
    for _, model, tokens in calls:
        models[model] += tokens
    lines = [
        f"week {start.strftime(STAMP)} to {end.strftime(STAMP)}, now {now.strftime(STAMP)}, {100 * elapsed / WEEK:.1f}% gone",
        f"spent {total / 1e6:.1f}M of 73.0M ({100 * total / LIMIT:.1f}%), line {line / 1e6:.1f}M",
    ]
    lines.extend(
        f"  {model} {tokens / 1e6:.1f}M"
        for model, tokens in sorted(
            models.items(), key=lambda item: (-item[1], item[0])
        )
        if tokens
    )
    if total == 0:
        lines.append("won't run out this week at its average rate")
    else:
        runout = start + timedelta(seconds=elapsed * LIMIT / total)
        if runout >= end:
            lines.append("won't run out this week at its average rate")
        elif runout <= now:
            lines.append(
                f"ran out {runout.strftime(STAMP)} at this week's average rate"
            )
        else:
            lines.append(
                f"runs out {runout.strftime(STAMP)} at this week's average rate"
            )

    previous_total = sum(tokens for moment, _, tokens in calls if moment < earlier)
    previous_line = LIMIT * (earlier - start).total_seconds() / WEEK
    crossed_line = total > line and (
        earlier <= start or previous_total <= previous_line
    )
    crossed_mark = total > MARK and (earlier <= start or previous_total <= MARK)
    if crossed_line:
        lines.append(f"crossed its line since {earlier.strftime(STAMP)}")
    if crossed_mark:
        lines.append(f"crossed 85% of 73.0M since {earlier.strftime(STAMP)}")
    print("\n".join(lines))

    if not args.post:
        return 0
    body = "\n".join(lines)
    pending = []
    if crossed_mark:
        pending.append(
            (
                "urgent",
                f"Claude week past 85%: {total / 1e6:.1f}M of 73.0M; seats finish their step and park",
                False,
            )
        )
    elif crossed_line:
        pending.append(
            (
                "routine",
                f"Claude week over its line: {total / 1e6:.1f}M of 73.0M, line {line / 1e6:.1f}M",
                False,
            )
        )
    if now.hour == 14:
        pending.append(
            (
                "routine",
                f"Claude week report: {total / 1e6:.1f}M of 73.0M, line {line / 1e6:.1f}M",
                True,
            )
        )

    failed = False
    for priority, summary, daily in pending:
        command = [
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
            priority,
            "--tags",
            "project:token-baseline-and-quick-wins,item:E,token-meter",
            "--summary",
            summary,
            "--body",
            body,
        ]
        if daily:
            command.append("--no-nudge")
        result = (run if run is not None else subprocess.run)(command)
        if result.returncode != 0:
            print(f"rig queue create exited {result.returncode}", file=sys.stderr)
            failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
