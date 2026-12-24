# token-usage

Measures where Claude Code's and Codex's tokens go, from their own session files, and what
outsourcing a kind of work would have saved. I use it to size the local agent layer and to check
each change before and after.

Every model call re-sends the whole conversation so far. So the cost of anything that enters a
conversation (a file read, a command's output, a skill, Claude's own reasoning) is its size times
the number of later calls that carried it. These scripts record that for every item, fitted against
the real context sizes the API reported, and scaled so the parts add up to the exact totals.

## Running it

Run the scripts from an empty scratch folder. They write their data files into the folder they are
run from, or into `$TOKEN_USAGE_OUT`, never into this repository.

```bash
mkdir -p /tmp/token-usage && cd /tmp/token-usage
python3 ~/Documents/claude-config/tools/token-usage/claude_tokens.py   # reads ~/.claude/projects
python3 ~/Documents/claude-config/tools/token-usage/codex_tokens.py    # reads ~/.codex/sessions
python3 ~/Documents/claude-config/tools/token-usage/analyze_claude.py summary
python3 ~/Documents/claude-config/tools/token-usage/analyze_codex.py detail
python3 ~/Documents/claude-config/tools/token-usage/simulate.py claude
python3 ~/Documents/claude-config/tools/token-usage/simulate.py codex
```

`codex_tokens.py --sessions FOLDER` reads Codex session files from `FOLDER`; without this option it reads `~/.codex/sessions`.
`--since WHEN` keeps sessions that started at or after WHEN, and `--until WHEN` keeps sessions that started before WHEN. Each accepts an ISO 8601 date or date and time; values without an offset use the machine's local time zone.

`claude_tokens.py --projects FOLDER` reads Claude Code project folders from `FOLDER`; without this option it reads `~/.claude/projects`. `--since WHEN` and `--until WHEN` keep the Claude sessions that started in that window, as they do for `codex_tokens.py`; a subagent goes with its session.

- `claude_tokens.py` and `codex_tokens.py` parse the session files into `items.jsonl`,
  `calls.jsonl`, `cx_items.jsonl` and `cx_calls.jsonl`.
- `analyze_claude.py` ranks what put tokens into Claude's context. Its modes are `top`, `tools`,
  `inputs`, `injected`, `singles` and `summary`.
- `analyze_codex.py` does the same for Codex, with `detail` for the full tables.
- `simulate.py` replays the real conversations with one kind of work handed to a local helper and
  recomputes every later call. It reports two bounds: step by step, where each step's output is
  condensed and no calls disappear, and whole runs, where a run of steps becomes one request.

## The weekly log

The meter needs the real weekly figure, and Claude Code hands it to the statusline command on every
render. Each session reports the last figure it saw, and idle sessions keep reporting old, lower
ones, so a file that the latest writer overwrites would show whichever session rendered last.
Within one week the real figure only rises, so `weekly_log.py` keeps a line only when it beats the
highest figure already logged for the same week. The highest line for the current week is then the
freshest real reading.

The log is `$CLAUDE_CONFIG_DIR/usage/weekly.jsonl`, or `~/.claude/usage/weekly.jsonl` when that
variable is unset or empty. Each line holds `resets_at`, `ts` and `used_percentage`. The log's
modification time is the time of the last valid reading, so a reader can tell a live logger from one
that stopped.

To install it, replace the `statusLine.command` in `~/.claude/settings.json` with
`/usr/bin/python3 <path to claude-config>/tools/token-usage/weekly_log.py | ` followed by the
existing command, unchanged. The script passes its input through untouched and never fails, so the
bar renders as before.

A reading can only be beaten, never lowered, within its week. To repair a wrong reading, delete its
line from the log.

## The weekly meter

`meter.py` reports the highest logged percentage for the current week against the week's pace
line, and projects when that pace would use the full week. It reads `weekly.jsonl` through the
logger's path rule and keeps no state. `--now WHEN` sets the reporting time using an ISO 8601 date
or date and time, and `--post` sends queue rows. Without `--post`, it only prints the report.

The installed unit runs the meter without `--post` every three hours. It prints the report to the
unit's journal and sends nothing to Operator. Read the report with:

```bash
journalctl --user -u token-meter.service
```

`--post` is for a run by hand, and that run has to be on the host. Inside the dev container there
is no `/usr/bin/podman`, so the meter refuses there even though the container is running. A run
with `--post` outside the 14:00 UTC hour, with no crossing in the last three hours, sends nothing,
doesn't say so, and exits 0.

With `--post`, a crossing of the pace line posts a routine row to Operator, and a crossing of 85%
posts an urgent row. A run during the 14:00 UTC hour also posts a daily report without a nudge.
When the log is older than 15 minutes, the report says `no live reading` and no alert is posted.

The meter never starts the dev container itself. token-meter.service requires workflow-engine's
`dev-container.service` and runs after it, although a run without `--post` doesn't use the
container. That way, adding `--post` back to the unit can't make the meter start the container
itself. The consequence is that systemd starts `dev-container.service` if it is down, and doesn't
run the meter if that fails. So install and enable that unit first, as workflow-engine's own
instructions say. Then, from the repository root, install the user timer by
hand:

```bash
cp tools/token-usage/systemd/token-meter.service tools/token-usage/systemd/token-meter.timer ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now token-meter.timer
```

- A live log means the logger is being fed. Idle sessions can repaint an old figure and refresh
  its modification time, while usage in a session that renders nothing is unseen. The reported
  reading is therefore a lower bound on current usage.
- A crossing can be missed if the log is stale as usage crosses a mark and goes live more than
  three hours later. The earlier reading is then already over the mark, so no run reports the
  crossing: the printed `crossed ... since` lines and the posted rows use the same three-hour
  comparison. While the log remains stale, every printed report says `no live reading`, and with
  `--post` the daily row says it too.
- Before posting, the meter asks podman whether the dev container is running. A run made while
  the container is down posts nothing: it prints the report, says `dev container isn't running:
  not posting` with the reason, and exits 1.
- A run with `--post` that refuses tells nobody but the person who ran it, through its message
  and exit code 1.
- In a run with `--post`, the check and the posts aren't atomic. If the container stops in the
  moment between the check and a later row, that row's `distrobox enter dev` can still start it.

## Limits
- The characters-per-token rates were fitted on 2026-10-01 against Opus 5 and Codex's tokenizers.
  Refit them if a model changes: the regression is in the 2026-10-01 session record and the method
  is in the vault, in `00_Inbox/local-agent-layer-idea.md` under "What put the tokens there".
- Categories are good to about 10%. Totals are exact.
- Claude Code deletes session files after 30 days, so the window it can measure is the last month.
