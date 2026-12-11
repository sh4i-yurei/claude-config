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

## The weekly meter

`meter.py` prints the current Claude token week's total, its pace against 73M tokens, the total by
model, and the projected run-out. It recomputes the report from session files on every run and
keeps no state. `--projects FOLDER` selects the Claude projects folder, `--now WHEN` sets the
reporting time using an ISO 8601 date or date and time, and `--post` sends queue rows. Without
`--post`, the report is printed only.

With `--post`, the meter puts a routine row on Operator's queue when the week crosses its pace
line and an urgent row when it crosses 85% of 73M tokens. A run during the 14:00 UTC hour also
posts a daily report without a nudge.

From the repository root, install the user timer by hand:

```bash
cp tools/token-usage/systemd/token-meter.service tools/token-usage/systemd/token-meter.timer ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now token-meter.timer
```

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

## Limits

- The characters-per-token rates were fitted on 2026-10-01 against Opus 5 and Codex's tokenizers.
  Refit them if a model changes: the regression is in the 2026-10-01 session record and the method
  is in the vault, in `00_Inbox/local-agent-layer-idea.md` under "What put the tokens there".
- Categories are good to about 10%. Totals are exact.
- Claude Code deletes session files after 30 days, so the window it can measure is the last month.
