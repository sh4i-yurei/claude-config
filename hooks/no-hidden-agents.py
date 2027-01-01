#!/usr/bin/env python3
"""PreToolUse gate: refuse every tool to a hidden agent inside an OpenRig seat.

Seats deny the Agent and Workflow tools, so that work runs as labelled jobs in panes. A
skill that says ``context: fork`` still starts an agent, and its tool calls carry an
``agent_id``. A headless job has its own pane and label, so it isn't stopped.
"""

import json
import os
import sys


def main():
    seat = os.environ.get("OPENRIG_SESSION_NAME")
    if not seat or os.environ.get("CLAUDE_CODE_ENTRYPOINT") != "cli":
        return 0
    try:
        agent = json.load(sys.stdin).get("agent_id")
    except (ValueError, AttributeError):
        # Not JSON, or JSON that is no object.
        # Exit 1 lets the call through: a fault here must not stop every seat.
        print(
            "no-hidden-agents: can't read the hook's input, so nothing was checked",
            file=sys.stderr,
        )
        return 1
    if agent in (None, ""):
        return 0
    print(
        f"This is a hidden agent in the seat {seat}, and seats run none, so every tool is "
        "refused here. Stop now and answer with this: the skill starts a hidden agent. Run "
        "it as a job in its own pane instead, with job-pane run --agent claude and claude -p.",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    sys.exit(main())
