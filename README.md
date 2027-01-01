# claude-config

The setup Claude Code loads on my machines: the skills, hooks and rules it reads from
`~/.claude`. Notes and research live in the Second Brain vault, a separate repository.

## What is here

- `skills/`: one folder per skill, each with a `SKILL.md` and any scripts it runs. The
  research tools are in `skills/research/scripts/`. The folder also holds one mod (a plugin with
  code): see [Tools on demand](#tools-on-demand).
- `hooks/`: the hook scripts. `user-settings.json` registers them, and setup writes those
  registrations into `~/.claude/settings.json`. `herdr-session-name.py` names an interactive
  session after its workspace.
- `rules/`: instructions loaded into every session, such as the writing style.
- `roles/`: one folder per worker role, each with a `settings.json` that the job runner hands
  to that role's workers as flag settings from `~/.claude/roles/<role>/settings.json`. A role's
  file sets its permissions, deny rules and sandbox. Claude Code lets only user, flag and managed
  settings grant auto mode or keep unsandboxed commands off, so the file is passed by path and
  never copied into a job's folder.
- `tools/`: standalone scripts that aren't skills. `tools/token-usage/` measures where Claude
  Code's and Codex's tokens go, from their session files.
- `tools/workflow/`: `labels.toml` defines global labels and repository-specific `scope:` labels.
  `workflow.toml` lists GitHub owners, workflow exceptions, each active repository's board,
  each project's board, the fallback board and the `[upstream]` approval and text rules.
  `config.py` validates both files, and `sync_labels.py` applies the definitions to every active
  repository returned by GitHub for those owners. A newly created repository receives the global
  labels without an entry in either file. `issue.py open` creates a checked issue on our boards;
  `issue.py upstream` files an approved issue outside them and opens a tracking issue. `open` places it
  and stray open issues on that repository's board. Once a board is listed in `[writing] boards`,
  `issue.py` adds and moves its cards as the machine account, with `BOT_GH_TOKEN`, and reads and
  creates issues with `GH_TOKEN`. `handoff_cost.py` counts the Codex sessions
  that followed one handoff, with their model calls and tokens. `handoff_send.py` delivers a
  handoff or its Response notice to a named live session. `boards.py show` reads OpenRig's open
  queue rows and prints the card each piece of work should have, with its board and status, and
  the rows it can't place. It touches no GitHub board. `boards.py write <board>` makes one
  switched-on board match those cards; `--dry-run` previews the changes without writing. It
  requires the board's `Set by program` text field, and leaves a card moved by hand in its
  column while naming the move. `boards_serve.py --settings <file>` is the same writer as a
  service: it takes reports of the queue's cards over HTTP, keeps the boards in its settings like
  them and asks how finished work ended. A card moved by hand is named in its answers once the move
  has stayed for a minute, and goes back to its place once a report says that a queue row for the
  move exists. An issue's card that the machine account or one of GitHub's rules moved goes back
  without one. It writes nothing to a board when the reading would end most of the cards in use,
  until readings an hour apart still say so, and it waits as long as GitHub asks. A board's title
  ends in the time at which it was last right, such as `(updated 30 Dec 16:30 UTC)`, and the rest
  of the title can be edited by hand. Its header, the newest status update, says On track, At risk
  with what has been wrong for 15 minutes, or Inactive once nothing is written any more. Somebody
  else's update is never changed. It looks at the boards each minute also without reports, and
  `GET /healthz` says whether it works. It never reads the queue. It holds the GitHub token, and
  accepts a report only from a sender that shows a second token of its own. `boards.py write`
  leaves a board's title and header alone.

  `boards_send.py --settings <file>` runs on the machine with OpenRig and reports its queue to
  that service; no unit starts it yet. It follows OpenRig's events and reads the queue 2 seconds
  after the last one, at the latest 10 seconds after the first, and every 15 minutes without any.
  Readings begin at least 10 seconds apart, and a failed one is tried again a minute later. It
  reports after each reading and once a minute, only while it hears OpenRig's events, and sends
  the last good reading when a newer one can't be made. It counts a reading only from the daemon
  whose id is in its settings. It writes no board and no queue row, keeps nothing on disk, and
  logs no token and no text of the work. It runs until SIGTERM or SIGINT. The settings file is
  TOML, with every setting required but the last:

  ```toml
  service = "https://boards.example.ts.net"  # or http on this machine
  sender_token_file = "/path/to/the/token"   # read anew for each report
  daemon = "http://127.0.0.1:7433"           # OpenRig, on this machine only
  daemon_id = "<selfHostId from the daemon's /healthz>"
  everything_on = "Disposable"               # every card as a draft on this one board
  ```
- `telemetry/`: a Podman Quadlet unit and an OpenTelemetry Collector config that keep Claude
  Code's `skill_activated` events, and nothing else, in one local file. See
  [Skill telemetry](#skill-telemetry).
- `vale/`: configuration for Vale, the prose linter. `vale.ini` covers posts and is run by
  the `vale-post-lint.py` hook; `vale-sweep.ini` covers every prose note and is run by the
  vault sweep. `styles/` holds the rules: `keepbreath`, my own, and `ai-tells`, a downloaded
  pack. Both are tracked, so every machine gets the same rules. Vale itself is installed
  separately.

## Setting up a machine

```bash
git clone https://github.com/sh4i-yurei/claude-config.git ~/Documents/claude-config
bash ~/Documents/claude-config/setup.sh
```

Setup links `skills/`, `hooks/`, `rules/` and `roles/` into `~/.claude`. It keeps anything
in the way as a timestamped backup and leaves a correct link alone. It merges
`user-settings.json` into `~/.claude/settings.json`, where it owns the attribution setting,
the `deniedMcpServers` list and registrations of the hooks in `hooks/`. It also registers one
command whose script belongs to workflow-engine and not to `hooks/`: `seat-handover notice`,
after every tool call and at the end of a turn. The command does nothing where
`~/.local/bin/seat-handover` isn't installed. Every other setting and hook in that file stays.
Running setup again changes nothing.

`deniedMcpServers` lists the connectors Claude Code blocks. Setup replaces the whole live list
with the one in `user-settings.json` and prints each entry it takes out, so an entry added only
to the live file goes at the next run.

Taking a hook out of `user-settings.json` leaves it in the live `~/.claude/settings.json`, so
undoing a registration means deleting it there too.

## Tools on demand

`skills/tools-on-demand/` is a mod that stops Claude Code from loading rarely used tools into
every session. Claude sees only their names and fetches a tool through `ToolSearch` when it
needs it, which leaves more of the context window for work. It covers `ScheduleWakeup`,
`ListAgents`, `ReportFindings`, and every tool whose name starts with `mcp__claude-artifacts__`
or `mcp__claude_ai_Firecrawl__`. Nothing is hidden or refused.

It is off until you turn it on. Add this line under `enabledPlugins` in `~/.claude/settings.json`:

```json
"tools-on-demand@skills-dir": true
```

Run `/context` to check: the listed tools no longer appear as loaded. To undo, remove the line.
A session that is already running changes only after `/clear` or a new start. Where `ToolSearch`
is off, denied or left out, Claude Code loads the tools in full as before.

## Skill telemetry

Claude Code reports which skills run through OpenTelemetry. A collector in a pinned container
receives those events on `127.0.0.1:4318`. It keeps only `skill_activated` and deletes the
email and account and organisation ids. The result goes to
`~/.local/share/claude-telemetry/skill-activations.jsonl`, rotated at 10 MB. The two files run
from links, like the skills:

```bash
mkdir -p ~/.config/containers/systemd ~/.config/claude-telemetry
ln -s ~/Documents/claude-config/telemetry/claude-telemetry.container ~/.config/containers/systemd/
ln -s ~/Documents/claude-config/telemetry/collector.yaml ~/.config/claude-telemetry/
systemctl --user daemon-reload
systemctl --user start claude-telemetry.service
```

These run on the host, not inside `dev`. The `env` block in `~/.claude/settings.json` turns the
export on:

```json
"CLAUDE_CODE_ENABLE_TELEMETRY": "1",
"OTEL_LOGS_EXPORTER": "otlp",
"OTEL_METRICS_EXPORTER": "none",
"OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf",
"OTEL_EXPORTER_OTLP_LOGS_ENDPOINT": "http://127.0.0.1:4318/v1/logs",
"OTEL_LOG_TOOL_DETAILS": "1"
```

`OTEL_LOG_TOOL_DETAILS` gives skills their real names. It also puts full commands and file paths
on other events, which is why the collector keeps only `skill_activated`. Prompt text, response
text, raw API bodies, the host name and tracing stay off. When the collector isn't running, a
session carries on normally and its events are lost.

## Secrets for agents

Agents use `vault-run` inside `dev` to pass a requested secret to one command. After it is linked
as `~/.local/bin/vault-run`, a named hidden field goes into that command's environment:

```bash
vault-run --env GH_TOKEN -- gh run list
```

An item's login password goes to the command's standard input, followed by a newline:

```bash
vault-run --stdin "keepbreath0 sudo (hub)" -- ssh hub "sudo -S -p '' true"
```

The runner reads the existing vault session itself. It does not pass the session key to the
command or print secret values.

vault-run, vault-env, git-credential-bw, secret-load, db-password, vault-item-create and the research gateway all use tools/vault_item.py, which finds items by exact name. When no item or several items have that name, readers say so instead of reading the wrong one. vault-env and git-credential-bw are linked as ~/.local/bin/vault-env and ~/.local/bin/git-credential-bw, from tools/vault_env.py and tools/git_credential_bw.py.

`vault-item-create` makes an empty Vaultwarden item with `vault-item-create NAME [--type login|note] [--folder FOLDER]`. It takes no value, refuses a name already taken and a folder that does not exist, and is linked by hand with `ln -s ~/Documents/claude-config/tools/vault_item_create.py ~/.local/bin/vault-item-create`. Put a value in afterwards with `secret-load` or `db-password`.

`vault-item-create NAME --type ssh-key [--folder FOLDER]` makes a Vaultwarden SSH key item instead. A key item can't be empty and `bw` can't generate a key, so the tool generates a new Ed25519 key in its own process and sends it to `bw` on standard input. The private key never appears in an argument, the environment, a file or the tool's output. After reading the item back and confirming the stored key is the one it generated, it prints exactly three lines: `created "NAME" (ssh-key[, folder FOLDER])`, the public key line (`ssh-ed25519 AAAA...`), ready to copy into an `authorized_keys` or `.pub` file, and its `SHA256:` fingerprint. Ed25519 is the only algorithm. This type needs the Python package `cryptography` in the `python3` that runs the tool; without it, `--type ssh-key` stops with a message naming the package before any vault call, and the login and note types still work. Every create sets `BW_QUIET=true`, because `bw` otherwise echoes the whole created item, private key included.

`secret-load` moves one staged value into OpenBao's `secret/` KV store, or into a field or the login password of an existing Vaultwarden item, without printing it. Use `secret-load --from FILE --label LABEL --to openbao:PATH[#KEY] --dry-run` to check a labelled line first; omit `--label` to load a whole file. A matching value stays as it is. Use `--replace` to rotate a different value and `--remove-source` to remove the source only after verification, and for OpenBao after token revocation. Source removal does not scrub old blocks on btrfs. `--to vaultwarden:ITEM#FIELD` sets the custom field FIELD of the item named exactly ITEM, adding it as a hidden field when the item lacks it, or the login password when FIELD is `login.password`; create the item first with `vault-item-create`. The Bitwarden CLI keeps a replaced login password or hidden field in the item's password history, but not a replaced text field.

`db-password` makes a new database password and stores it in OpenBao, with its SCRAM-SHA-256 verifier in a hidden field of a Vaultwarden item, without printing either. Run `db-password --to openbao:PATH[#KEY] --verifier-to "vaultwarden:ITEM#FIELD"` inside dev; it is linked by hand, with `ln -s ~/Documents/claude-config/tools/db_password.py ~/.local/bin/db-password`. It never creates a Vaultwarden item, so create the item that holds the verifiers with `vault-item-create` before the first run; a missing field is added to it as a hidden field. `--dry-run` makes no password and writes nothing: when both stores pass their checks, it prints one line for each, such as `dry run: openbao:engine-test/database-password#value: would write a new key`, and a refusal stops it just as it stops a real run. Use `--replace` to rotate values that are already there. If the Vaultwarden write fails after OpenBao holds the new password, db-password says so, and the fix is to rerun it with `--replace`; nothing running is affected, because PostgreSQL hasn't been given the new verifier yet.

## Committing to the vault

Agents commit vault work only with `vault-commit -m MESSAGE -- PATH...` inside `dev`.
It commits only the named paths even when other sessions have staged work.
If the push is refused, the commit stays local for a person to sort out.
It refuses a commit that adds or changes an over-long line in a note, and names the file and line.
A line is over-long when it and the note's path come to more than 2,000 bytes together.
One such line can be too long for the vault search's embedding model, and then every search fails.
A line that was already over-long in the note passes, also when the note moves.
So does one in a file that `.lumenignore` or `.gitignore` leaves out of the search.

```bash
vault-commit -m "Workflow upkeep: a note" -- "10_Projects/16_Tooling/Workflow upkeep.md"
```

## Agent guard registration

`hooks/git-guard.py` runs under the host's `/usr/bin/python3`. It loads the vendored
`bashlex` 0.18 parser from `vendor/bashlex/`; its license is beside the package. The
vendor files match the upstream release. `hooks/bashlex_compat.py` contains both quote
corrections: heredoc delimiters lose their quotes before matching, and nested script
words have their source spans decoded. Ruff excludes explicitly named vendor files.
`vendor/protego/` is the unmodified Protego 0.7.0, which reads `robots.txt` for
`skills/research/scripts/lookup.py`; its license is beside it too. Python's own reader follows
the standard only from 3.13 on, and CI runs 3.12.
The guard reads commands only from Bash PreToolUse events. Codex also sends patch text
in `tool_input.command` for `apply_patch`, and that text is not a shell command.
For every agent, the guard refuses `gh issue create`, `gh api` POST requests to a
repository's issue list, and GraphQL `createIssue` mutations. Its refusal directs issue
creation through `tools/workflow/issue.py open` for our repositories or `issue.py upstream`
for one outside our boards, as described in [Opening an issue from a file](#opening-an-issue-from-a-file).
Issue reads, issue comments, edits and closes, and writes to other API endpoints remain
available under each agent's other guard rules.
For every agent, the guard also refuses `git commit` in the shared vault checkout, found at `SECOND_BRAIN` or `~/Documents/Second_Brain`, and names `vault-commit`, because every session shares that checkout's index; worktrees and clones of the vault have their own index and stay allowed.
Under the strict policy the guard refuses every push, including git send-pack and git http-push, and any git alias, because only a project's owner pushes and an alias can hide a push.
Under both policies the guard refuses git worktree remove with --force while the worktree holds modified or untracked files, because they exist nowhere else.
The guard refuses AI attribution in a commit message it can read.
The guard refuses a new queue task without a project tag and an item tag.
It also refuses `rig workflow instantiate` and `rig workflow run` without a project and an item, so a build's queue tasks can be found by both.
Under both policies the guard refuses rig send without --verify, which checks that the message left the seat's input box.
Under both policies the guard refuses resuming or forking an old Codex session, because every build runs in a fresh session.
The guard judges the command inside herdr pane run as it judges bash -c.
The guard refuses rig seat set-permissions and rig seat set-permissions-to unless the session's OPENRIG_SESSION_NAME is openrig-team-owner@workflow-engine.
For an `rtk` command, the guard judges every command RTK could run.
The guard reads built-in `gh` commands and aliases from
`hooks/gh-command-tree-2.97.0.json`. It resolves each command word to its canonical
name before checking the strict read list, pull request merges, and issue creation.
The tree also records flags accepted before a subcommand. An unknown first command
or a flag needed to judge a command is refused as unjudgeable. Local aliases from
`gh alias` are not in the versioned tree.

Claude Code's `~/.claude/settings.json` registers it for Bash PreToolUse with
`--agent claude`. Codex's `~/Documents/codex-config/hooks.json` registers the same hook for
PreToolUse with a 10-second timeout and no agent flag, so the strict rules apply. They
also apply to a builder seat on Claude, which the guard knows by an `OPENRIG_SESSION_NAME`
whose part before the `@` ends in `-builder`. The flag and the name select a rule set;
GitHub repository rules enforce protected branches.

The guard parses simple commands, lists, pipelines, groups, loops, substitutions,
and redirects. It follows scripts passed to `bash` or `sh` with a short `-c`
option, direct heredocs and here-strings fed to those shells, and the named
options of `distrobox enter`, `flatpak-spawn --host`, `env`, `sudo`, `timeout`,
`command`, `exec`, `nohup`, `xargs`, and `rtk`. It checks commands up to 64 KB and
refuses a command when its five-second judgement budget expires.
For `sudo`, it reads options and variable assignments as sudo 1.9.17p2 does
before checking the command sudo would run.

Any other wrapper, shell, interpreter, or `eval` is outside the guard's view.
This includes a heredoc routed through a compound command into a shell.
GitHub repository rulesets enforce protected branches even when the guard
cannot see the eventual command, as decisions 15 and 17 specify.

### If the guard refuses every command

The guard fails closed: when it can't run or judge a command, it refuses it with a
`Guard error:` reason. A bad change to `hooks/git-guard.py` can therefore refuse every
shell command for every agent. No agent can repair that, because the agents' shell
commands are refused and every Claude session is denied editing `hooks/`, `tools/` and
`rules/` in this checkout and `~/.claude/hooks/`. The person at the machine recovers it
from a terminal outside any agent, in one of two ways.

The first way puts back the last good guard. `~/.claude/hooks` links to this checkout's
`hooks/`, so the restored file takes effect at once:

```bash
git -C ~/Documents/claude-config log --oneline -5 -- hooks/git-guard.py
git -C ~/Documents/claude-config checkout <last-good-commit> -- hooks/git-guard.py
```

The fix then goes through a pull request as usual. Once it merges, running
`git -C ~/Documents/claude-config checkout -- hooks/git-guard.py` and a fast-forward
pull returns the checkout to `main`.

The second way turns the guard off for a short time. Remove the
`git-guard.py --agent claude` entry from the Bash PreToolUse hooks in
`~/.claude/settings.json`, and the `git-guard.py` entry in `~/.codex/hooks.json` if Codex
is affected. Put both back as soon as the guard is fixed, because while they are out
nothing checks the agents' Git, GitHub and secret commands.
Running setup again puts Claude's git-guard entry back.

## Handoff check registration

Setup registers `handoff-check.py` from `user-settings.json`.

The hook checks only files under `05_Agents/handoffs/` with
`template: handoff-codex-build` in their frontmatter. It checks a Write to a path that
doesn't exist yet or can't be read in full, and a Write or Edit to an existing handoff
only when the Request block it produces differs from the one in the file now.
When the template has a section named exactly `FACTS`, it refuses a FACTS bullet that has
no `Evidence:` followed by text, and a FACTS section with no bullets. It also finds the note
named by the handoff's `project:` wikilink under `Second_Brain/10_Projects` and requires each
FACTS bullet to match one in that note's `## Facts` section after removing backticks and
collapsing whitespace. Missing, ambiguous, unreadable or factless project notes are refused.
`HANDOFF_PROJECTS_ROOT` can point the hook at another project notes folder.
It reads required section names
from `Second_Brain/_Templates/handoff-codex-build.md` whenever it checks a handoff.
Tests load the hook in-process and patch its `HANDOFFS`, `PROJECTS` and `TEMPLATE` to point it at
repository fixtures. If the template cannot be read, the hook allows the write
and sends a warning to Claude through `additionalContext`.

## Synchronizing labels

Run this command in the `dev` shell from the `claude-config` repository root. `vault-run` gives
it GitHub's token for that one run, and it prints every planned create, update and delete without
changing GitHub:

```bash
vault-run --env GH_TOKEN -- /usr/bin/python3 tools/workflow/sync_labels.py --dry-run
```

After reviewing the plan, omit `--dry-run` to apply it. The command skips archived repositories
and the exceptions in `workflow.toml`. It keeps undefined labels that still appear on open issues
or open pull requests, prints their numbers, continues through the other repositories, and exits 1. A configuration
or GitHub error exits 2. Edit `labels.toml` to change the shared label definitions; repository
entries there apply only to their named repository. GitHub's default labels are absent from the
file, so the sync removes unused defaults.

## Opening an issue from a file

Run these commands in the `dev` shell from the repository root. PyYAML is needed by the same
`/usr/bin/python3` that runs the command. If it is absent in `dev`, install it in that shell with
`/usr/bin/python3 -m pip install --user --break-system-packages PyYAML`.

```bash
vault-run --env GH_TOKEN --env BOT_GH_TOKEN -- /usr/bin/python3 tools/workflow/issue.py open issue.toml --dry-run
vault-run --env GH_TOKEN --env BOT_GH_TOKEN -- /usr/bin/python3 tools/workflow/issue.py open issue.toml
```

`BOT_GH_TOKEN` is the machine account's token. These commands, `upstream` and `ready` need
it once the repository's board is listed in `[writing] boards`; for any other board it is not used.
On a listed board the command first checks that the token is set, belongs to the machine account,
can change the board and can read the repository. If a check fails it writes nothing and exits 2.

The first invocation validates the file, reads GitHub's current issue form, labels, milestone,
related issues and board, and prints the body and planned GitHub calls. It changes nothing. Review
that output before running the second invocation. The command refuses a repository until it has a
`[boards]` entry in `workflow.toml`; it prints the line to add and the available products. A repository with its own Markdown
issue templates is refused until those templates are replaced by forms. Exit 2 means the input
was refused or a GitHub step failed. If a step fails after issue creation, the output includes the
new issue URL and lists completed and unfinished steps.

In a public repository, the command also refuses an issue whose title or body names the vault. That
covers a vault folder name such as `40_Reference`, `_Templates` or `Second_Brain`, even inside code,
and an Obsidian `[[note]]` link outside code. The refusal lists what it found and writes nothing.
Describe the folder or note in words, and put `[[...]]` that is code in a fenced code block. This
also applies to the tracking issue `upstream` opens.

The input is TOML. `repo`, `kind` and `title` are required. `kind` is the name of a `.yml` or
`.yaml` issue form without its extension. `body` is a TOML table keyed by that form's field ids;
required fields must have values. The optional `scope` is a `scope:` label from `labels.toml`,
and is required when that repository defines scope labels. `milestone` is a milestone title or
number. `parent` is an issue number, and `blocked_by` is a list of issue numbers. Each related
issue must exist in the same repository. The optional `labels` list accepts global label names
from `labels.toml`, excluding `type:` and `scope:` labels. The optional `priority` is `P1`, `P2`
or `P3`, and goes above `[body]`: below it, TOML makes it a body field, which is refused as unknown.
An issue with the `tech-debt` label must have one.
These are the only accepted keys. For example:

```toml
repo = "sh4i-yurei/claude-config"
kind = "feature"
title = "Describe the feature"
scope = "scope:ci"
priority = "P2"
milestone = "Workflow · M1: Global GitHub workflow"
parent = 20
blocked_by = [22]

[body]
context = "Project, step and reason."
changes = "What changes."
done = "The condition that finishes the issue."
```

The tool reads this repository's forms when it has any; otherwise it reads the forms from
the issue repository owner's `.github` repository. It renders fields in form order, adds the form's labels and the scope label,
links the parent and blockers, and puts the issue on its configured board with Status Backlog.
With `priority`, it also sets the new issue's Priority; without it, Priority stays empty for
triage. Size, Estimate and Iteration stay empty for triage either way. It also adds any open issues
from the same repository that are missing from that board, with Status Backlog.

### Filing an issue upstream

Run these commands in the `dev` shell from the repository root. The first reads the approval row,
GitHub labels and issues, and the tracking repository's chore form and board. It prints both planned
issues without writing either one. The second files the upstream issue, opens its tracking issue
on our board, then notes both links on the approval row.

```bash
vault-run --env GH_TOKEN --env BOT_GH_TOKEN -- /usr/bin/python3 tools/workflow/issue.py upstream issue.toml --dry-run
vault-run --env GH_TOKEN --env BOT_GH_TOKEN -- /usr/bin/python3 tools/workflow/issue.py upstream issue.toml
```

The TOML file accepts exactly `repo`, `title`, `body`, `approval`, `tracking`, optional
`tracking_scope` and optional `labels`. The target repository must be outside our owners and
boards. Every label must already exist there. For example:

```toml
repo = "mvschwarz/openrig"
title = "Per-seat list of MCP servers to block, through deniedMcpServers in the seat's settings"
body = "A per-seat list could block selected MCP servers at launch."
approval = "qitem-<id>"
tracking = "sh4i-yurei/workflow-engine"
labels = ["enhancement"]
```

The approval row must come from `main-lead@hq`, be addressed to the filing seat, say
"upstream", and name the target repository. One approval may file one issue. The title and body
are checked against the `[upstream]` text rules before any write. If a later step fails, the
command prints the links it created and the failed step; keep those links when resolving the
failure, rather than filing the same upstream issue again.

### Checking text before an upstream push or post

In the `dev` shell, run `check-upstream` from the fork clone before pushing. `--base` is the
upstream branch from which the work was cut. The command reads every commit in the range,
including each commit's message, identity, new paths, and added lines. It also checks the
branch name. A draft pull request or comment can be checked with `--text`; that form works
outside a Git repository.

```bash
/usr/bin/python3 "$HOME/Documents/claude-config/tools/workflow/issue.py" check-upstream --base upstream/main --range upstream/main..HEAD
/usr/bin/python3 "$HOME/Documents/claude-config/tools/workflow/issue.py" check-upstream --text draft.md
```

An added line may repeat a seat address, private path, hostname, or private address only when
the whole token is already in the tree at `upstream/main`. The check prints each such finding
as exempt. Names, secrets, attribution, commit messages, paths, branch names, and draft text
have no exemption.

A merge commit passes when it has two parents and the second is already in `--base`, as a merge of
upstream's own `main` is. Its message and identity are checked like any commit's, and so are the paths, lines
and binary files that are in neither parent. Every other merge is refused with the advice to rebase.

Exit 0 means the checked input passed; exit 1 names refused content; exit
2 means the check could not safely read or validate the input.

The executable `tools/workflow/upstream-hooks/pre-push` runs the same check for every push
from a clone that installs it. In the `dev` shell, with the working directory set to the fork
clone, set its local commit identity to the `[upstream].author` value in
`tools/workflow/workflow.toml`, then install the hook directory from the live `claude-config`
checkout:

```bash
git config --local user.name 'sh4i-yurei'
git config --local user.email '232996764+sh4i-yurei@users.noreply.github.com'
git config --local core.hooksPath "$HOME/Documents/claude-config/tools/workflow/upstream-hooks"
```

The local name differs from the global Git identity on purpose, because upstream commits carry
the handle. The hook checks branch pushes and refuses tags and other refs. It runs the live
checkout's command, so install it only after that checkout contains `check-upstream`.

## Checking whether an issue is Ready

Run this command in the `dev` shell from the repository root. It checks the issue against its
current form and board fields. `--check` reports the same conditions without changing the board.

```bash
vault-run --env GH_TOKEN -- /usr/bin/python3 tools/workflow/issue.py ready sh4i-yurei/claude-config#23 --check
vault-run --env GH_TOKEN --env BOT_GH_TOKEN -- /usr/bin/python3 tools/workflow/issue.py ready sh4i-yurei/claude-config#23
```

The command requires one `type:` label, a defined `scope:` label where the repository has scope
labels, every required form section, Priority, Size and Estimate, a milestone or parent, and no
open issue blocking it. An Architecture-sized issue also needs a body line beginning `Design: `.
It prints each condition as met or unmet. Exit 0 means all conditions are met and, without
`--check`, the board Status is Ready. Exit 1 means an issue needs more work. Exit 2 means a
configuration or GitHub error, including a missing board mapping or board item.

## Delivering a handoff to a live session

In the `dev` shell from the repository root, run these commands with a handoff file in
`~/Documents/Second_Brain/05_Agents/handoffs/`:

```bash
python3 tools/workflow/handoff_send.py deliver handoff.md
python3 tools/workflow/handoff_send.py reply handoff.md
```

`deliver` waits for the session in `session:` and prompts it to read the Request. It prints
`delivered handoff.md to <session>`. After the Response is written, `reply` waits for the
session in `reply_to:` and tells it the Response is ready. It prints
`told <reply_to> that handoff.md has its Response`. Both commands accept a full path and an
optional `--wait-minutes N` (default 30). A refusal or failed delivery prints one error on
standard error.

## Session naming registration

Setup registers `herdr-session-name.py` from `user-settings.json`.

The hook prints `This session's herdr name is <name>.` into the session's context when
herdr names it. It prints nothing when the session cannot be named.

## No hidden agents in a seat

Setup registers `no-hidden-agents.py` from `user-settings.json`, for every tool.

A seat denies the Agent and Workflow tools, so that work runs as a labelled job in a pane. A
skill that says `context: fork` still starts an agent, and `/code-review` is one. In a seat's
own terminal session the hook refuses every tool to such an agent and tells it to stop, so
those skills don't work there. Run the work as a job in a pane instead. Headless jobs and
sessions outside a seat aren't affected.

To undo it, revert the change and delete the entry that names `no-hidden-agents.py` from the
live `~/.claude/settings.json` too.

## Counting a handoff's Codex cost

Run this command from the repository root with a handoff's file name or path. It reads every
Codex session file under `~/.codex/sessions`, or under the folder `--sessions` names.

```bash
python3 tools/workflow/handoff_cost.py 2026-11-07-claude-to-codex-workflow-upkeep-handoff-facts.md
```

A session counts for the handoff when its first "Follow the Request in" message names a file
with the same name. The command prints one line for each such session and then a total:

```text
rollout-2026-11-07T08-31-50-01a1c1f0-9c3e-7a63-b2d8-1e5f4c7a8d03.jsonl: 2 steps, 92069 input tokens (79616 cached), 1161 output tokens
1 sessions, 2 steps, 92069 input tokens (79616 cached), 1161 output tokens
```

A step is one model call. The tokens are the sums of each call's own usage record, which also
count the call that compacts a long session's context. When no session followed the handoff, the
command says so on standard error and exits 1.

## What is not here

- The vault's integrity check is `.github/scripts/check.py` in the vault. The
  `vault-health` skill calls it there.
- `skills/synced/` is a cache that Claude Code writes when skills sync, and it is ignored.

These files lived in the vault under `.claude/` until 2026-09-25. Their history before that
date comes from the vault's history.
