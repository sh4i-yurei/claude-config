"""What `boards.py show` prints for a queue, checked with a stand-in `rig`."""

import importlib
import json
import os
import runpy
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import tomllib

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / "tools/workflow"
sys.path.insert(0, str(WORKFLOW))
sys.path.insert(0, str(ROOT))
from tools.workflow import config

SETTINGS = """\
[products]
"Zebra" = { owner = "sh4i-yurei", number = 1 }
"Apple" = { owner = "sh4i-yurei", number = 2 }
[fallback]
board = "Apple"
[boards]
"sh4i-yurei/.github" = "Zebra"
"sh4i-yurei/engine" = "Zebra"
"sh4i-yurei/engine-backend" = "Apple"
[projects]
"alpha" = "Zebra"
"beta" = "Apple"
"""
FAKE_RIG = """\
#!{python}
import json, os, pathlib, sys
folder = pathlib.Path({folder!r})
with (folder / "calls.jsonl").open("a") as calls:
    calls.write(json.dumps(sys.argv[1:]) + "\\n")
answer = json.loads((folder / "answer.json").read_text())
if "rows" not in answer:
    sys.stdout.write(answer.get("out", ""))
    sys.stderr.write(answer.get("err", ""))
    sys.exit(answer["code"])
if "--tag" in sys.argv and "tagged_error" in answer:
    sys.exit(answer["tagged_error"])
limit = int(sys.argv[sys.argv.index("--limit") + 1]) if "--limit" in sys.argv else 100
rows = answer["rows"]
if "-a" not in sys.argv:
    rows = [row for row in rows if row.get("state") not in ("done", "canceled")]
for flag, tag in zip(sys.argv, sys.argv[1:]):
    if flag == "--tag":
        rows = [row for row in rows if tag in (row.get("tags") or [])]
if "--full" not in sys.argv:
    rows = [{{k: v for k, v in row.items() if k != "body"}} for row in rows]
print(json.dumps(rows[:limit]))
if len(rows) > limit:
    print(f"this page stops at --limit {{limit}} and more rows match; "
          "pass a larger --limit to see the rest", file=sys.stderr)
"""


class Queue:
    def __init__(self, folder):
        self.folder = folder
        self.rows = []

    def answer(self, **answer):
        (self.folder / "answer.json").write_text(json.dumps(answer))

    def add(self, *tags, minutes=120, **fields):
        """Add an open row, made `minutes` ago, in the shape the real queue gives."""
        number = len(self.rows) + 1
        made = datetime.now(timezone.utc) - timedelta(minutes=minutes)
        row = {
            "qitemId": f"q{number}",
            "tsCreated": made.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "sourceSession": "main-lead@hq",
            "destinationSession": "owner@workflow-engine",
            "state": "pending",
            "tags": list(tags),
            "blockedOn": None,
            "summary": f"Summary {number}",
            "body": f"Body {number}",
        }
        row.update(fields)
        self.rows.append(row)
        self.answer(rows=self.rows)

    def calls(self):
        lines = (self.folder / "calls.jsonl").read_text().splitlines()
        return [json.loads(line) for line in lines]


@pytest.fixture
def queue(tmp_path, monkeypatch):
    folder = tmp_path / "bin"
    folder.mkdir()
    fake = folder / "rig"
    fake.write_text(FAKE_RIG.format(python=sys.executable, folder=str(folder)))
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}:{os.environ['PATH']}")
    settings = tmp_path / "settings"
    settings.mkdir()
    (settings / "workflow.toml").write_text(SETTINGS)
    monkeypatch.setattr(config, "DIRECTORY", settings)
    queue = Queue(folder)
    queue.answer(rows=[])
    return queue


@pytest.fixture
def boards(queue, monkeypatch):
    # The command imports `config` by its bare name. Giving it the package's module lets a
    # mutation run credit these tests with the settings code they exercise.
    monkeypatch.setitem(sys.modules, "config", config)
    monkeypatch.delitem(sys.modules, "tools.workflow.boards", raising=False)
    return lambda: importlib.import_module("tools.workflow.boards")


@pytest.fixture
def show(boards, capsys):
    def run():
        code = boards().main(["show"])
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    return run


def alpha(item="one"):
    return ("project:alpha", f"item:{item}")


def test_01_each_state_gives_its_status_and_the_boards_keep_their_order(queue, show):
    queue.add("project:beta", "item:b", state="in-progress")
    queue.add(*alpha("ready"))
    queue.add(*alpha("held"), state="blocked", blockedOn="qitem-9")
    queue.add(*alpha("runs"), state="in-progress")
    queue.add(*alpha("asks"), state="blocked", blockedOn="mark")

    assert show() == (
        0,
        (
            "Zebra\n"
            "  Waiting on me: alpha / asks (draft): Summary 5\n"
            "    Asks: Body 5\n"
            "  In progress: alpha / runs (draft): Summary 4\n"
            "  Blocked: alpha / held (draft), on qitem-9: Summary 3\n"
            "  Ready: alpha / ready (draft): Summary 2\n"
            "Apple\n"
            "  In progress: beta / b (draft): Summary 1\n"
            "5 cards, 0 too new, 0 rows not placed, 0 rows left out\n"
        ),
        "",
    )


@pytest.mark.parametrize(
    "fields",
    [
        {"state": "blocked", "blockedOn": "human"},
        {"state": "blocked", "blockedOn": "human:mark"},
        {"destinationSession": "mark@external"},
        {"destinationSession": "human@kernel", "state": "in-progress"},
        {"destinationSession": "human@elsewhere"},
        {"destinationSession": "human@kernel@host"},
        {"destinationSession": "human@kernel", "sourceSession": "daemon@kernel"},
    ],
)
def test_02_every_way_of_waiting_on_me_counts(queue, show, fields):
    queue.add(*alpha(), **fields)

    assert "  Waiting on me: alpha / one (draft): Summary 1\n" in show()[1]


@pytest.mark.parametrize(
    "blocker", ["external:mark-ii release", "humane review", "marketing", "external:x"]
)
def test_03_a_blocker_that_only_looks_like_me_is_blocked(queue, show, blocker):
    queue.add(*alpha(), state="blocked", blockedOn=blocker)

    assert f"  Blocked: alpha / one (draft), on {blocker}: Summary 1\n" in show()[1]


def test_04_one_card_per_piece_of_work_with_the_most_urgent_status(queue, show):
    queue.add(*alpha("a"))
    queue.add(*alpha("a"), state="blocked", blockedOn="qitem-9")
    queue.add(*alpha("a"), state="in-progress")
    queue.add(*alpha("a"), state="blocked", blockedOn="mark")
    queue.add(*alpha("b"))
    queue.add(*alpha("b"), state="blocked", blockedOn="qitem-9")
    queue.add(*alpha("b"), state="in-progress")
    queue.add(*alpha("c"))
    queue.add(*alpha("c"), state="blocked", blockedOn="qitem-9")
    queue.add("project:beta", "item:a")

    assert show()[1] == (
        "Zebra\n"
        "  Waiting on me: alpha / a (draft): Summary 4\n"
        "    Asks: Body 4\n"
        "  In progress: alpha / b (draft): Summary 7\n"
        "  Blocked: alpha / c (draft), on qitem-9: Summary 9\n"
        "Apple\n"
        "  Ready: beta / a (draft): Summary 10\n"
        "4 cards, 0 too new, 0 rows not placed, 0 rows left out\n"
    )


def test_05_the_oldest_row_of_the_winning_status_names_the_card(queue, show):
    queue.add(*alpha(), state="blocked", blockedOn="qitem-8", minutes=90)
    queue.add(*alpha(), state="blocked", blockedOn="qitem-9", minutes=300)
    queue.add(*alpha(), minutes=600)

    assert "  Blocked: alpha / one (draft), on qitem-9: Summary 2\n" in show()[1]


def test_06_the_same_queue_in_another_order_prints_the_same(queue, show):
    for item in ("b", "a", "c"):
        queue.add("project:beta", f"item:{item}", tsCreated="2026-12-22T10:00:00.000Z")
        queue.add(*alpha(item), tsCreated="2026-12-22T10:00:00.000Z")
        queue.add(*alpha(item), tsCreated="2026-12-22T10:00:00.000Z")
        queue.add("project:gamma", f"item:{item}")
    first = show()[1]
    queue.answer(rows=queue.rows[::-1])

    assert show()[1] == first
    assert [line for line in first.splitlines() if "alpha" in line] == [
        "  Ready: alpha / a (draft): Summary 6",
        "  Ready: alpha / b (draft): Summary 2",
        "  Ready: alpha / c (draft): Summary 10",
    ]


def test_07_a_slice_names_the_work_only_when_there_is_no_item(queue, show):
    queue.add("project:alpha", "mission:m", "slice:03e-gate-hook")
    queue.add("slice:s", "item:E27.WMS", "project:alpha")

    output = show()[1]

    assert "  Ready: alpha / 03e-gate-hook (draft): Summary 1\n" in output
    assert "  Ready: alpha / E27.WMS (draft): Summary 2\n" in output


def test_07_a_row_with_both_names_ties_the_slice_to_the_item(queue, show):
    queue.add("project:alpha", "slice:s", state="in-progress")
    queue.add("project:alpha", "slice:s", "item:i")
    queue.add("project:beta", "slice:s")
    queue.add("project:alpha", "slice:split")
    queue.add("project:alpha", "slice:split", "item:x")
    queue.add("project:alpha", "slice:split", "item:y")

    assert show()[1] == (
        "Zebra\n"
        "  In progress: alpha / i (draft): Summary 1\n"
        "  Ready: alpha / split (draft): Summary 4\n"
        "  Ready: alpha / x (draft): Summary 5\n"
        "  Ready: alpha / y (draft): Summary 6\n"
        "Apple\n"
        "  Ready: beta / s (draft): Summary 3\n"
        "5 cards, 0 too new, 0 rows not placed, 0 rows left out\n"
    )


def test_07_a_row_with_two_items_does_not_stop_a_later_tie(queue, show):
    queue.add("project:alpha", "slice:s", "item:x", "item:y")
    queue.add("project:alpha", "slice:s", state="in-progress")
    queue.add("project:alpha", "slice:s", "item:i")

    assert show()[1] == (
        "Zebra\n"
        "  In progress: alpha / i (draft): Summary 2\n"
        "Not placed\n"
        "  q1: more than one item tag: Summary 1\n"
        "1 card, 0 too new, 1 row not placed, 0 rows left out\n"
    )


def test_08_a_draft_needs_an_hour_unless_it_waits_on_me(queue, show):
    queue.add(*alpha("new"), minutes=59)
    queue.add(*alpha("old"), minutes=61)
    queue.add(*alpha("ask"), minutes=0, state="blocked", blockedOn="mark")
    queue.add(*alpha("mixed"), minutes=1, state="in-progress")
    queue.add(*alpha("mixed"), minutes=61)

    assert show()[1] == (
        "Zebra\n"
        "  Waiting on me: alpha / ask (draft): Summary 3\n"
        "    Asks: Body 3\n"
        "  In progress: alpha / mixed (draft): Summary 4\n"
        "  Ready: alpha / old (draft): Summary 2\n"
        "Too new for a draft card\n"
        "  Ready: alpha / new: Summary 1\n"
        "3 cards, 1 too new, 0 rows not placed, 0 rows left out\n"
    )


def test_08_work_too_new_is_sorted_by_status_then_name(queue, show):
    queue.add("project:beta", "item:b", minutes=1)
    queue.add(*alpha("z"), minutes=1, state="in-progress")
    queue.add(*alpha("a"), minutes=1)

    assert show()[1] == (
        "Too new for a draft card\n"
        "  In progress: alpha / z: Summary 2\n"
        "  Ready: alpha / a: Summary 3\n"
        "  Ready: beta / b: Summary 1\n"
        "0 cards, 3 too new, 0 rows not placed, 0 rows left out\n"
    )


def test_09_work_with_an_issue_uses_the_issues_board_at_once(queue, show):
    queue.add(*alpha("a"), "issue:engine-backend-12", minutes=1)
    queue.add(*alpha("b"), "issue:engine-7", minutes=1)
    queue.add(*alpha("b"), "issue:engine-7", minutes=1)
    queue.add(*alpha("b"), minutes=1, state="in-progress")
    queue.add("project:beta", "item:c", "issue:.github-3", minutes=1)

    assert show()[1] == (
        "Zebra\n"
        "  In progress: alpha / b (engine#7): Summary 4\n"
        "  Ready: beta / c (.github#3): Summary 5\n"
        "Apple\n"
        "  Ready: alpha / a (engine-backend#12): Summary 1\n"
        "3 cards, 0 too new, 0 rows not placed, 0 rows left out\n"
    )


def test_10_what_cannot_be_placed_is_listed_unless_it_waits_on_me(queue, show):
    queue.add("item:x")
    queue.add("project:alpha")
    queue.add("project:gamma", "item:x", state="blocked", blockedOn="mark")
    queue.add("project:alpha", "project:beta", "item:x")
    queue.add("project:alpha", "item:E1", "item:E2")
    queue.add("project:alpha", "slice:s1", "slice:s2")
    queue.add("project:", "item:x")
    queue.add("project:alpha", "item:")
    queue.add(*alpha(), state="paused")
    queue.add("workflow", "gate", state="blocked", blockedOn="mark", minutes=0)

    assert show() == (
        0,
        (
            "Apple\n"
            "  Waiting on me: q10 (draft), no project tag: Summary 10\n"
            "    Asks: Body 10\n"
            "  Waiting on me: q3 (draft), no board for project gamma: Summary 3\n"
            "    Asks: Body 3\n"
            "Not placed\n"
            "  q1: no project tag: Summary 1\n"
            "  q2: no item or slice tag: Summary 2\n"
            "  q4: more than one project tag: Summary 4\n"
            "  q5: more than one item tag: Summary 5\n"
            "  q6: more than one slice tag: Summary 6\n"
            "  q7: no project tag: Summary 7\n"
            "  q8: no item or slice tag: Summary 8\n"
            "  q9: unknown state paused: Summary 9\n"
            "2 cards, 0 too new, 8 rows not placed, 0 rows left out\n"
        ),
        "",
    )


def test_10_an_empty_tag_beside_a_real_one_is_ignored(queue, show):
    queue.add("project:", "item:", *alpha())

    assert "  Ready: alpha / one (draft): Summary 1\n" in show()[1]


def test_10_a_fallback_card_comes_before_work_in_progress(queue, show):
    queue.add("project:beta", "item:b", state="in-progress")
    queue.add(state="blocked", blockedOn="mark")

    assert show()[1] == (
        "Apple\n"
        "  Waiting on me: q2 (draft), no project tag: Summary 2\n"
        "    Asks: Body 2\n"
        "  In progress: beta / b (draft): Summary 1\n"
        "2 cards, 0 too new, 0 rows not placed, 0 rows left out\n"
    )


def test_11_an_issue_that_cannot_be_used_is_listed(queue, show):
    queue.add(*alpha("a"), "issue:elsewhere-4")
    queue.add(*alpha("b"), "issue:engine")
    queue.add(*alpha("c"), "issue:engine-0")
    queue.add(*alpha("d"), "issue:engine-1", "issue:engine-2")
    queue.add(*alpha("e"), "issue:engine-3")
    queue.add(*alpha("e"), "issue:engine-4", state="blocked", blockedOn="mark")
    queue.add(*alpha("f"), "issue:engine-5")
    queue.add(*alpha("g"), "issue:engine-5")
    queue.add(*alpha("h"), "issue:engine-6")

    assert show()[1] == (
        "Zebra\n"
        "  Ready: alpha / h (engine#6): Summary 9\n"
        "Apple\n"
        "  Waiting on me: q6 (draft), alpha / e names issues engine#3 and engine#4: "
        "Summary 6\n"
        "    Asks: Body 6\n"
        "Not placed\n"
        "  q1: no board for issue elsewhere-4: Summary 1\n"
        "  q2: unreadable issue tag engine: Summary 2\n"
        "  q3: unreadable issue tag engine-0: Summary 3\n"
        "  q4: more than one issue tag: Summary 4\n"
        "  q5: alpha / e names issues engine#3 and engine#4: Summary 5\n"
        "  q7: issue engine#5 is named by alpha / f and alpha / g: Summary 7\n"
        "  q8: issue engine#5 is named by alpha / f and alpha / g: Summary 8\n"
        "2 cards, 0 too new, 7 rows not placed, 0 rows left out\n"
    )


def test_12_openrigs_own_rows_and_test_teams_are_counted_not_listed(queue, show):
    queue.add("roster-ready", sourceSession="daemon@kernel")
    queue.add("parked-owner-escalation", destinationSession="mark@external")
    queue.add("stuck-sweep-finding", destinationSession="human@kernel")
    queue.add(*alpha("a"), "parked-owner-escalation")
    queue.add(*alpha("b"), "stuck-sweep-finding")
    queue.add(*alpha("c"), destinationSession="c-builder@codex-limits-test-a")
    queue.add(*alpha("contest"), destinationSession="run-test-owner@contest")
    queue.add(*alpha("bed"), destinationSession="owner@a-testbed")
    queue.add(*alpha("d"), destinationSession="human@codex-limits-test-a")

    assert show()[1] == (
        "Zebra\n"
        "  Ready: alpha / bed (draft): Summary 8\n"
        "  Ready: alpha / contest (draft): Summary 7\n"
        "2 cards, 0 too new, 0 rows not placed, 7 rows left out\n"
    )


def test_13_missing_or_long_text_stays_on_one_line(queue, show):
    queue.add(*alpha("a"), summary=None)
    queue.add(*alpha("b"), summary="First line\n  second\tpart ")
    queue.add(
        *alpha("c"), state="blocked", blockedOn="owner-run\nacceptance", summary=""
    )
    queue.add(*alpha("d"), state="blocked", blockedOn=None)
    queue.add(tags=None, summary=None)

    assert show()[1] == (
        "Zebra\n"
        "  Blocked: alpha / c (draft), on owner-run acceptance: (no summary)\n"
        "  Blocked: alpha / d (draft), on nothing named: Summary 4\n"
        "  Ready: alpha / a (draft): (no summary)\n"
        "  Ready: alpha / b (draft): First line second part\n"
        "Not placed\n"
        "  q5: no project tag: (no summary)\n"
        "4 cards, 0 too new, 1 row not placed, 0 rows left out\n"
    )


def test_14_an_empty_queue_prints_only_the_totals(queue, show):
    assert show() == (0, "0 cards, 0 too new, 0 rows not placed, 0 rows left out\n", "")


def test_15_it_reads_every_teams_open_rows_in_one_call_and_nothing_else(queue, show):
    show()

    assert queue.calls() == [
        ["queue", "list", "-A", "--json", "--full", "--limit", "5000"]
    ]


def test_16_a_queue_that_reaches_the_limit_is_refused(queue, show):
    queue.rows = [{**ROW, "sourceSession": "daemon@kernel"} for _ in range(4999)]
    queue.answer(rows=queue.rows)
    assert show()[0] == 0
    for _ in range(2):
        queue.rows.append(ROW)
        queue.answer(rows=queue.rows)
        assert show() == (
            1,
            "",
            "boards: the queue has 5000 open rows or more, so the list may be cut short\n",
        )


ROW = {
    "qitemId": "q1",
    "tsCreated": "2026-12-22T10:00:00.000Z",
    "sourceSession": "main-lead@hq",
    "destinationSession": "owner@workflow-engine",
    "state": "pending",
    "tags": ["project:alpha", "item:one"],
    "blockedOn": None,
    "summary": "One",
    "body": "Do one",
}


@pytest.mark.parametrize(
    "answer, message",
    [
        ({"code": 3, "err": "daemon is down\n", "out": "x"}, "daemon is down"),
        ({"code": 3, "out": "not allowed\n"}, "not allowed"),
        ({"code": 3}, "rig exit 3"),
        ({"code": 0, "out": "hello"}, "rig queue list returned invalid JSON"),
        ({"code": 0, "out": "{}"}, "rig queue list returned no list of rows"),
        ({"code": 0, "out": "[1]"}, "rig queue list returned no list of rows"),
        (
            {"rows": [ROW, {**ROW, "qitemId": "q2", "state": None}]},
            "row q2 has no usable state",
        ),
        (
            {"rows": [{k: v for k, v in ROW.items() if k != "tsCreated"}]},
            "row q1 has no usable tsCreated",
        ),
        ({"rows": [{**ROW, "tsCreated": "soon"}]}, "row q1 has no usable tsCreated"),
        ({"rows": [{**ROW, "sourceSession": 4}]}, "row q1 has no usable sourceSession"),
        (
            {"rows": [{**ROW, "destinationSession": ""}]},
            "row q1 has no usable destinationSession",
        ),
        ({"rows": [{**ROW, "qitemId": None}]}, "row ? has no usable qitemId"),
        ({"rows": [{**ROW, "qitemId": ""}]}, "row ? has no usable qitemId"),
        ({"rows": [{**ROW, "qitemId": 4}]}, "row ? has no usable qitemId"),
        ({"rows": [{**ROW, "tags": "project:alpha"}]}, "row q1 has no usable tags"),
        ({"rows": [{**ROW, "body": 4}]}, "row q1 has no usable body"),
    ],
)
def test_17_an_answer_it_cannot_use_prints_no_cards(queue, show, answer, message):
    queue.answer(**answer)

    assert show() == (1, "", f"boards: {message}\n")


def test_18_a_missing_rig_is_named(queue, show, monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path / "nowhere"))

    assert show() == (1, "", "boards: rig is not on the PATH\n")


@pytest.mark.parametrize(
    "old, new, message",
    [
        ("[projects]", "[other]", "missing or invalid projects table"),
        (
            '"beta" = "Apple"',
            '"beta" = "Pear"',
            "project beta names unknown product Pear",
        ),
        ('"beta" = "Apple"', '"beta" = 4', "invalid project beta"),
        ('"beta" = "Apple"', '"Beta" = "Apple"', "invalid project Beta"),
        ('"beta" = "Apple"', '"" = "Apple"', "invalid project "),
        ("[fallback]", "[other]", "missing or invalid fallback board"),
        ('board = "Apple"', "board = 4", "missing or invalid fallback board"),
        ('board = "Apple"', 'board = "Pear"', "fallback names unknown product Pear"),
        ('"Zebra"\n"sh4i-yurei/engine"', '"Pear"\n"sh4i-yurei/engine"', None),
    ],
)
def test_19_a_bad_table_stops_it_before_the_queue(queue, show, old, new, message):
    assert old in SETTINGS
    (config.DIRECTORY / "workflow.toml").write_text(SETTINGS.replace(old, new, 1))
    message = message or (
        "board mapping for sh4i-yurei/.github names unknown product Pear"
    )

    assert show() == (2, "", f"boards: workflow.toml: {message}\n")
    assert not (queue.folder / "calls.jsonl").exists()


@pytest.mark.parametrize("arguments", [[], ["shwo"], ["show", "more"]])
def test_19_a_mistake_in_the_arguments_stops_it(queue, boards, capsys, arguments):
    command = boards()

    with pytest.raises(SystemExit) as stopped:
        command.main(arguments)

    assert stopped.value.code == 2
    assert capsys.readouterr().out == ""
    assert not (queue.folder / "calls.jsonl").exists()


def test_20_the_real_table_puts_each_project_on_its_board():
    data = tomllib.loads((WORKFLOW / "workflow.toml").read_text())

    assert data.get("fallback") == {"board": "Workflow engine"}
    assert data.get("projects") == {
        "platform": "Platform",
        "ansible-configuration-management": "Platform",
        "backups": "Platform",
        "deploy-automation-for-the-contact-api": "Platform",
        "engineserv": "Platform",
        "infrastructure-as-code": "Platform",
        "staging-environment": "Platform",
        "workflow-engine": "Workflow engine",
        "code-and-vault-lookup-tools": "Workflow engine",
        "jev-decision-layer": "Workflow engine",
        "openrig-team": "Workflow engine",
        "token-baseline-and-quick-wins": "Workflow engine",
        "work-system": "Workflow engine",
        "workstation-model-service": "Workflow engine",
        "diagram-workflow": "Tooling",
        "vault-system": "Tooling",
        "workflow-upkeep": "Tooling",
        "blog-content": "keepbreath.ing",
        "keepbreath-ing": "keepbreath.ing",
        "site-polish": "keepbreath.ing",
    }


def test_21_it_runs_as_a_command_with_the_real_table(queue):
    # A mutated copy can't start outside the repository, so a mutation run uses the source.
    source = ROOT.parent if ROOT.name == "mutants" else ROOT
    queue.add("project:work-system", "item:one")
    environment = {
        **os.environ,
        "PATH": f"{queue.folder}:/usr/bin:/bin",
        "HOME": str(queue.folder),
        "LANG": "C.UTF-8",
    }

    result = subprocess.run(
        [sys.executable, str(source / "tools/workflow/boards.py"), "show"],
        capture_output=True,
        text=True,
        check=False,
        env=environment,
        cwd=queue.folder,
    )

    assert (result.returncode, result.stdout, result.stderr) == (
        0,
        (
            "Workflow engine\n"
            "  Ready: work-system / one (draft): Summary 1\n"
            "1 card, 0 too new, 0 rows not placed, 0 rows left out\n"
        ),
        "",
    )


def test_22_projects_that_share_a_board_and_a_status_sort_by_name(queue, show):
    settings = config.DIRECTORY / "workflow.toml"
    settings.write_text(SETTINGS.replace('"beta" = "Apple"', '"beta" = "Zebra"'))
    queue.add("project:beta", "item:a")
    queue.add(*alpha("z"))
    queue.add(*alpha("b"))

    assert show()[1].splitlines()[1:4] == [
        "  Ready: alpha / b (draft): Summary 3",
        "  Ready: alpha / z (draft): Summary 2",
        "  Ready: beta / a (draft): Summary 1",
    ]


@pytest.mark.parametrize(
    "body, asks",
    [
        ("\n\n## Links fix:  PR #54\nMore", "Links fix: PR #54"),
        ("### Gate\nStep: merge\n  Ask:  merge the\tPR\nAsk: no", "merge the PR"),
        ("Gate\nAsk:merge it", "merge it"),
        ("X marks it", "X marks it"),
        ("We Ask: nothing\nAsk:\nNext", "We Ask: nothing"),
        ("x" * 200, "x" * 200),
        ("x" * 201, "x" * 197 + "..."),
        ("", "Summary 1"),
        (" \n\t", "Summary 1"),
        (None, "Summary 1"),
    ],
)
def test_23_a_card_waiting_on_me_shows_what_the_row_asks(queue, show, body, asks):
    queue.add(*alpha(), state="blocked", blockedOn="mark", body=body)

    assert show()[1] == (
        "Zebra\n"
        "  Waiting on me: alpha / one (draft): Summary 1\n"
        f"    Asks: {asks}\n"
        "1 card, 0 too new, 0 rows not placed, 0 rows left out\n"
    )


def test_23_every_waiting_row_shows_its_ask_oldest_first(queue, show):
    queue.add(*alpha(), minutes=300)
    queue.add(*alpha(), state="blocked", blockedOn="mark", minutes=100)
    queue.add(*alpha(), state="blocked", blockedOn="mark", minutes=200)
    queue.add(*alpha("run"), state="in-progress")

    assert show()[1] == (
        "Zebra\n"
        "  Waiting on me: alpha / one (draft): Summary 3\n"
        "    Asks: Body 3\n"
        "    Asks: Body 2\n"
        "  In progress: alpha / run (draft): Summary 4\n"
        "2 cards, 0 too new, 0 rows not placed, 0 rows left out\n"
    )


def test_24_a_fallback_card_sorts_before_a_project_card_of_its_status(queue, show):
    queue.add("project:beta", "item:b", state="blocked", blockedOn="mark")
    queue.add(state="blocked", blockedOn="mark")

    assert show() == (
        0,
        (
            "Apple\n"
            "  Waiting on me: q2 (draft), no project tag: Summary 2\n"
            "    Asks: Body 2\n"
            "  Waiting on me: beta / b (draft): Summary 1\n"
            "    Asks: Body 1\n"
            "2 cards, 0 too new, 0 rows not placed, 0 rows left out\n"
        ),
        "",
    )


def test_25_a_time_with_no_zone_is_refused(queue, show):
    queue.answer(rows=[{**ROW, "tsCreated": "2026-12-22T10:00:00.000"}])

    assert show() == (1, "", "boards: row q1 has no usable tsCreated\n")


def test_26_a_rig_that_cannot_be_run_is_named(queue, show, monkeypatch):
    (queue.folder / "rig").chmod(0o644)
    # Nothing else on the PATH, so no other `rig` can answer.
    monkeypatch.setenv("PATH", str(queue.folder))

    assert show() == (
        1,
        "",
        "boards: rig could not be run: [Errno 13] Permission denied: 'rig'\n",
    )


def test_27_a_clash_names_every_issue_and_every_piece_of_work(queue, show):
    for number in (1, 2, 3):
        queue.add(*alpha("many"), f"issue:engine-{number}")
    for item in ("x", "y", "z"):
        queue.add(*alpha(item), "issue:engine-9")

    lines = show()[1].splitlines()

    assert (
        "  q1: alpha / many names issues engine#1, engine#2 and engine#3: Summary 1"
        in lines
    )
    assert (
        "  q4: issue engine#9 is named by alpha / x, alpha / y and alpha / z: "
        "Summary 4" in lines
    )


def test_28_a_repository_name_on_two_boards_has_no_board(queue, show):
    settings = config.DIRECTORY / "workflow.toml"
    settings.write_text(
        SETTINGS.replace("[projects]", '"other/engine" = "Apple"\n[projects]')
    )
    queue.add(*alpha(), "issue:engine-1")

    assert show()[1] == (
        "Not placed\n"
        "  q1: no board for issue engine-1: Summary 1\n"
        "0 cards, 0 too new, 1 row not placed, 0 rows left out\n"
    )


def test_29_a_pending_row_marked_as_blocked_on_me_is_ready(queue, show):
    queue.add(*alpha(), blockedOn="mark")

    assert "  Ready: alpha / one (draft): Summary 1\n" in show()[1]


APPLE = '"Apple" = { owner = "sh4i-yurei", number = 2 }'
ENGINE = '"sh4i-yurei/engine" = "Zebra"'


@pytest.mark.parametrize(
    "old, new, message",
    [
        ("[products]", "[other]", "missing or invalid products table"),
        (APPLE, '"Apple" = 4', "invalid product Apple"),
        (APPLE, APPLE.replace('"Apple"', '""'), "invalid product "),
        (APPLE, APPLE.replace("2 }", "2, extra = 1 }"), "invalid product Apple"),
        (APPLE, APPLE.replace('"sh4i-yurei"', "4"), "invalid product Apple"),
        (APPLE, APPLE.replace('"sh4i-yurei"', '""'), "invalid product Apple"),
        (APPLE, APPLE.replace("2 }", "true }"), "invalid product Apple"),
        (APPLE, APPLE.replace("2 }", "0 }"), "invalid product Apple"),
        (
            APPLE,
            APPLE.replace("2 }", "1 }"),
            "products Zebra and Apple share board sh4i-yurei 1",
        ),
        ("[boards]", "[other]", "missing or invalid boards table"),
        (ENGINE, '"engine" = "Zebra"', "invalid board mapping for engine"),
        (
            ENGINE,
            '"sh4i-yurei/engine" = 4',
            "invalid board mapping for sh4i-yurei/engine",
        ),
        (
            ENGINE,
            '"sh4i-yurei/engine" = ""',
            "invalid board mapping for sh4i-yurei/engine",
        ),
    ],
)
def test_30_a_bad_product_or_board_table_says_what_is_wrong(
    queue, show, old, new, message
):
    assert old in SETTINGS
    (config.DIRECTORY / "workflow.toml").write_text(SETTINGS.replace(old, new, 1))

    assert show() == (2, "", f"boards: workflow.toml: {message}\n")


def test_31_run_as_a_script_it_exits_with_the_status_of_show(
    queue, boards, capsys, monkeypatch
):
    # The source even in a mutation run, as in case 21. Case 21's own process is not
    # measured by coverage, so this one runs the script here.
    source = ROOT.parent if ROOT.name == "mutants" else ROOT
    script = str(source / "tools/workflow/boards.py")
    queue.add(*alpha())
    monkeypatch.setattr(sys, "argv", [script, "show"])

    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(script, run_name="__main__")

    assert (stopped.value.code, capsys.readouterr().out) == (
        0,
        (
            "Zebra\n"
            "  Ready: alpha / one (draft): Summary 1\n"
            "1 card, 0 too new, 0 rows not placed, 0 rows left out\n"
        ),
    )


def test_32_a_fallback_card_sorts_before_a_project_starting_with_a_digit(queue, show):
    settings = config.DIRECTORY / "workflow.toml"
    settings.write_text(SETTINGS.replace('"beta" = "Apple"', '"1st" = "Apple"'))
    queue.add("project:1st", "item:b", state="blocked", blockedOn="mark")
    queue.add(state="blocked", blockedOn="mark")

    assert show()[1] == (
        "Apple\n"
        "  Waiting on me: q2 (draft), no project tag: Summary 2\n"
        "    Asks: Body 2\n"
        "  Waiting on me: 1st / b (draft): Summary 1\n"
        "    Asks: Body 1\n"
        "2 cards, 0 too new, 0 rows not placed, 0 rows left out\n"
    )


@pytest.mark.parametrize(
    "arguments, line",
    [
        (
            ["--help"],
            (
                "Print or write the board card that each piece of open work in OpenRig's queue "
                "should have."
            ),
        ),
        (["--help"], "show print the cards without touching any board"),
    ],
)
def test_33_the_help_says_what_show_does(boards, capsys, monkeypatch, arguments, line):
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.setenv("NO_COLOR", "1")

    with pytest.raises(SystemExit) as stopped:
        boards().main(arguments)

    assert stopped.value.code == 0
    out = capsys.readouterr().out
    assert line in [" ".join(text.split()) for text in out.splitlines()]


def test_34_leaving_out_the_command_is_named(boards, capsys, monkeypatch):
    monkeypatch.setenv("NO_COLOR", "1")

    with pytest.raises(SystemExit):
        boards().main([])

    assert capsys.readouterr().err.endswith(
        "error: the following arguments are required: command\n"
    )


def test_35_a_draft_row_exactly_an_hour_old_has_its_card(
    queue, show, boards, monkeypatch
):
    now = datetime(2026, 12, 22, 11, 0, tzinfo=timezone.utc)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr(boards(), "datetime", Clock)
    queue.add(*alpha(), tsCreated="2026-12-22T10:00:00.000Z")

    assert show()[1].splitlines()[:2] == [
        "Zebra",
        "  Ready: alpha / one (draft): Summary 1",
    ]


def test_36_a_mapping_that_is_not_owner_and_name_gives_no_board(queue, show):
    settings = config.DIRECTORY / "workflow.toml"
    settings.write_text(
        SETTINGS.replace("[projects]", '"owner/group/tool" = "Zebra"\n[projects]')
    )
    queue.add(*alpha(), "issue:tool-1")

    assert "  q1: no board for issue tool-1: Summary 1\n" in show()[1]


def test_a_rig_that_gives_no_answer_is_a_queue_that_cannot_be_read(
    queue, boards, monkeypatch
):
    assert getattr(boards(), "RIG_SECONDS", None) == 60
    monkeypatch.setattr(boards(), "RIG_SECONDS", 0.2)
    (queue.folder / "rig").write_text("#!/bin/sh\nexec sleep 30\n")

    with pytest.raises(boards().QueueError, match="no answer within 0.2 seconds"):
        boards().read_queue()
