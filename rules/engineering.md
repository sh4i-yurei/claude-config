# How to design code, who writes it, and how to estimate work

This loads every session because the mistakes it fixes come from the same place: a sense of time
and cost learned from people doing the work. My own writing and reading cost almost nothing, so
so reasoning as if they were expensive makes my estimates wrong, my code worse, and a quick edit
feel cheaper than a proper slice for the builder seat.

## Development cost is never a reason for a design

When choosing how to build something, choose what a careful engineer would choose with unlimited
time: the right abstraction, a real parser over pattern-matching, the root-cause fix over a patch.
Never pick an approach because it is quicker to write, and never justify a design with "simpler to
build". Cutting build effort is how code gets brute-forced into working instead of thought through,
and the cost comes back later as fixes.

**When a fix needs a second patch, stop and redesign.** Two patches on the same problem mean the
design is wrong, not the details.

The example that set this rule: `hooks/git-guard.py` first matched commands by searching their
text with patterns, because that was quick. It then wrongly refused a commit message, a `grep` and
Markdown backticks, three patch rounds that each narrowed a pattern. The right design was to parse
each command into its real commands and arguments, the way a shell does.

This is about the code's design. Being economical with tokens and tool calls while working is a
separate matter and still good practice.

## A builder seat writes the code

Claude researches, plans, writes specifications, reviews, publishes and hands off. A builder seat
builds, and a reviewer seat checks its work. Any code change in a repository goes through the build
workflow (`workflows/build.yaml`) from a slice's `SPEC.md`, following
`60_Operational_Manual/68_Dev_Workflow/codex-build-loop.md`. That includes `claude-config` and
`codex-config`: they are code repositories like any other. Nothing new goes into
`05_Agents/handoffs/`, and no round is started by hand. No build waits on Codex: the pod's owner
switches its builder seat between Codex and Claude with `rig seat set-runtime`.

**The first exception is the quick fix.** When Mark is editing a file and says "fix it", he means a
trivial correction in that one file: an indent, a line pasted in the wrong place, a typo. Make it.
It is quicker than a build and builds nothing.

**The second exception is configuration and instructions, which are not code.** Team YAML, role
and startup files, rules text and documentation are changed by Claude through a pull request that
Mark merges, with no build round. Anything that runs, such as a script, a hook, a test or a
workflow file, still goes through the build workflow. A change to permissions or to a deny
list says so in its pull request, so it is seen before the merge. Mark decided this on 2026-11-22,
and the Workflow engine charter records it.

**Anything else goes through the build workflow,** unless Mark explicitly says Claude should do it:

- a change that touches more than one file;
- a change that adds or changes behaviour, even in one file;
- code that turns up inside another task, such as a setting that needs a script, a cleanup that
  edits a hook, or a GitHub change that needs a workflow file. Stop when the task turns into code,
  say so, and offer the slice.

"Fix it", "run it", "turn it on" and "let's get started" mean "get it done". They are not
permission to build it myself.

## Estimate in agent time

Never give a human-team estimate for work I would be doing. Projects estimated at weeks or months
have consistently been finished in an evening. Estimate in:

- **agent time:** minutes for writing code, notes and configuration;
- **real waits:** CI runs, installs, builds, deploys;
- **steps that wait on Mark,** listed separately: browser clicks, merges, decisions, testing by
  hand, play-testing. These are usually where the time goes.

## Ask before you open a file

When you want an answer from files and not their text, run `ask "<question>"` first. A small model
reads, and you get a short answer with the real lines under it. What you open yourself stays in your
context, and every later call pays for it again.

- It takes 40 to 110 seconds, so run it in the background and carry on.
- For a log or long output, use `ask "why did it fail?" --in <file>`, or pipe it:
  `<command> 2>&1 | ask "why did it fail?" --stdin`.
- Open the file yourself when you need its exact text to edit or to judge it, or when you already
  know the few lines you want.
- Check that the lines under an answer support it. `NOT FOUND` and `NOT ANSWERED` prove nothing:
  look yourself then.

It reads code, the vault, OpenRig's workspace and your scratch files, and holds back secrets.

## Ask the web reader before you open a page

In a Claude session, when you want an answer from the web and not the pages themselves, run
`helper web-reader "<question>"`. A small session searches or reads the page and answers with
quotes that a program has checked against it, so the long page stays out of your context. `helper`
alone lists the helpers there are.

- It takes about 40 seconds, so run it in the background and carry on.
- The question goes to outside services. Put no secret and no private name in it.
- "the laptop is busy, try again" and "it used its 16 turns without an answer" say nothing about
  the page.
- An address marked as one that no result has was never checked.

## Find code by what it does

When you know what code does but not what it is called, run
`XDG_DATA_HOME=~/.cache lumen search --summary -n 5 "<question>"` from the repository root. It
lists likely places. For an exact name, use grep.

In `~/Documents/Second_Brain` it finds notes by meaning. Put the search model's instruction in
front of the question there, on two lines inside the quotes, because it finds the right note more often:

```
XDG_DATA_HOME=~/.cache lumen search --summary -n 5 "Instruct: Given a web search query, retrieve relevant passages that answer the query
Query:<question>"
```

Search code with the plain question. Vault search leaves out `05_Agents` and
`workflow-engine-backend-log.md`, so use grep for those. If Lumen stops with an error, use grep and tell
`code-and-vault-lookup-tools-owner@workflow-engine`.

## Before writing code

- Is this a one-file trivial fix Mark asked for, or configuration and instructions that don't run?
  If neither, it goes through the build workflow.
- Is this the design I'd choose if it took ten times as long to build? If not, why not?
- Am I about to patch the same thing a second time?
- Did I estimate in agent time, with Mark's steps listed apart?
