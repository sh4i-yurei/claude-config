"""Which account writes the cards that `issue.py` adds and moves."""

import io
import json
import os
import shutil
import sys
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / "tools/workflow"
FIXTURES = ROOT / "tests/fixtures"
sys.path.insert(0, str(WORKFLOW))
sys.path.insert(0, str(ROOT))
import config as workflow_config

import tools.workflow.issue as issue_tool
from tests.fixtures.card_account import BOT, CardGitHub, card_writes
from tools.workflow import config as packaged_config

REPO = "sh4i-yurei/claude-config"
BOARD = "PVT_kwHODeM_nM4Bo2B8"
CARD = "PVTI_lAHODeM_nM4Bo2B8zhE6DaM"
BACKLOG, READY = "f75ad846", "3f5349bd"
PRIORITIES = {"P1": "3ccbee9a", "P2": "9e659860", "P3": "341e8fa9"}
FIELDS = {"priority": "P1", "size": "Feature", "estimate": 2}
ISSUE = (
    f'repo = "{REPO}"\nkind = "feature"\ntitle = "A feature"\n'
    'scope = "scope:ci"\n[body]\ndone = "It works"\n'
)
PRIORITY_ISSUE = ISSUE.replace("[body]", 'priority = "P2"\n[body]')


class Tool:
    def __init__(self, root):
        self.root = root
        self.github = CardGitHub()
        self.workflow = root / "workflow"
        shutil.copytree(WORKFLOW, self.workflow)
        (root / "bin").mkdir()
        self.state = {}
        self.tokens = {"GH_TOKEN": "owner-token"}

    def switch_on(self, *boards, token="bot-token"):
        self.writing(f"[writing]\nboards = {json.dumps(boards)}\n")
        if token is not None:
            self.tokens["BOT_GH_TOKEN"] = token

    def writing(self, text):
        path = self.workflow / "workflow.toml"
        old = path.read_text()
        assert old.count("[writing]\nboards = []\n") == 1
        path.write_text(old.replace("[writing]\nboards = []\n", text))

    def run(self, *arguments, fake="issue_open/fake_gh.py", rig=None):
        programs = {"gh": fake, **({"rig": rig} if rig else {})}
        for name, source in programs.items():
            shutil.copy(FIXTURES / source, self.root / "bin" / name)
            (self.root / "bin" / name).chmod(0o755)
        (self.root / "state.json").write_text(json.dumps(self.state))
        environment = {
            **{key: os.environ[key] for key in os.environ if "GH_TOKEN" not in key},
            "PATH": f"{self.root / 'bin'}:{os.environ['PATH']}",
            "FAKE_GH_CALLS": str(self.root / "calls.jsonl"),
            "FAKE_GH_STATE": str(self.root / "state.json"),
            "FAKE_GH_WORKFLOW": str(self.workflow / "workflow.toml"),
            "FAKE_GH_FIXTURES": str((FIXTURES / fake).parent),
            "FAKE_RIG_CALLS": str(self.root / "rig-calls.jsonl"),
            "FAKE_RIG_STATE": str(self.root / "rig-state.json"),
            **self.tokens,
        }
        output = io.StringIO()
        with (
            patch.dict(os.environ, environment, clear=True),
            patch.object(workflow_config, "DIRECTORY", self.workflow),
            patch("subprocess.run", self.github.run),
            redirect_stdout(output),
        ):
            code = issue_tool.main(list(arguments))
        return SimpleNamespace(code=code, text=output.getvalue())

    def open(self, *options, text=ISSUE):
        path = self.root / "issue.toml"
        path.write_text(text)
        return self.run("open", str(path), *options)

    def ready(self, *options, fields=FIELDS):
        self.state = {"number": "23", "board_fields": fields}
        return self.run(
            "ready", f"{REPO}#23", *options, fake="issue_open/fake_ready_gh.py"
        )

    def upstream(self, *options):
        (self.root / "rig-state.json").write_text(
            json.dumps(
                {
                    "approval": {
                        "sourceSession": "main-lead@hq",
                        "destinationSession": "filing@tooling",
                        "body": "File the upstream request in mvschwarz/openrig.",
                    }
                }
            )
        )
        path = self.root / "upstream.toml"
        path.write_text(
            'repo = "mvschwarz/openrig"\ntitle = "A title"\nbody = "A short body."\n'
            'approval = "qitem-approval"\ntracking = "sh4i-yurei/workflow-engine"\n'
        )
        return self.run(
            "upstream",
            str(path),
            *options,
            fake="issue_upstream/fake_gh.py",
            rig="issue_upstream/fake_rig.py",
        )

    def created(self):
        return [
            (account, args[1])
            for account, args in self.github.others
            if "--method" in args
        ]


@pytest.fixture
def tool(tmp_path):
    return Tool(tmp_path)


def writes(account, strays=("I_18", "I_12")):
    """The changes for a new issue and the two the board lacks, in order."""
    return [
        change
        for content in ("I_new", *strays)
        for change in (
            (account, "add", BOARD, content),
            (account, "status", BOARD, f"card of {content}", BACKLOG),
        )
    ]


OPENED = f"""https://github.com/{REPO}/issues/99
created https://github.com/{REPO}/issues/99 with labels type:feature, scope:ci
added new issue to board
set new issue Status Backlog
added stray #18 to board
set stray #18 Status Backlog
added stray #12 to board
set stray #12 Status Backlog
"""


# 1 and 2: a board that isn't switched on keeps the owner's account.


@pytest.mark.parametrize("token", [None, "bot-token"])
def test_board_not_switched_on_is_written_by_the_owner(tool, token):
    tool.switch_on("Workflow engine", token=token)
    result = tool.open()
    assert (result.code, result.text) == (0, OPENED)
    assert tool.github.writes == writes("owner")


def test_ready_on_a_board_not_switched_on_is_written_by_the_owner(tool):
    result = tool.ready()
    assert result.code == 0, result.text
    assert tool.github.writes == [("owner", "status", BOARD, CARD, READY)]


# 3 and 4: a switched-on board gets its cards from the machine account.


def test_open_on_a_switched_on_board_writes_cards_as_the_machine_account(tool):
    tool.switch_on("Tooling")
    linked = "parent = 20\nblocked_by = [22]\n[body]\n"
    result = tool.open(text=ISSUE.replace("[body]\n", linked))
    links = "linked parent #20\nlinked blocked-by #22\nadded new issue"
    assert (result.code, result.text) == (
        0,
        OPENED.replace("added new issue", links),
    )
    assert tool.github.writes == writes(BOT)
    assert tool.created() == [
        ("owner", f"repos/{REPO}/issues"),
        ("owner", f"repos/{REPO}/issues/20/sub_issues"),
        ("owner", f"repos/{REPO}/issues/99/dependencies/blocked_by"),
    ]
    assert {account for account, _ in tool.github.others} == {"owner"}


@pytest.mark.parametrize(
    ("switched", "account"), [(True, BOT), (False, "owner")], ids=["on", "off"]
)
@pytest.mark.parametrize("priority", PRIORITIES)
def test_the_new_issue_gets_its_priority_from_the_account_that_adds_it(
    tool, switched, account, priority
):
    if switched:
        tool.switch_on("Tooling")
    result = tool.open(text=PRIORITY_ISSUE.replace("P2", priority))
    backlog = "set new issue Status Backlog\n"
    assert (result.code, result.text) == (
        0,
        OPENED.replace(backlog, backlog + f"set new issue Priority {priority}\n"),
    )
    expected = writes(account)
    expected.insert(
        2, (account, "priority", BOARD, "card of I_new", PRIORITIES[priority])
    )
    assert tool.github.writes == expected


def test_ready_on_a_switched_on_board_moves_the_card_as_the_machine_account(tool):
    tool.switch_on("Tooling")
    result = tool.ready()
    assert result.code == 0, result.text
    assert result.text.endswith(f"set Status Ready on {REPO}#23\n")
    assert tool.github.writes == [(BOT, "status", BOARD, CARD, READY)]
    assert {account for account, _ in tool.github.others} == {"owner"}


# 5 and 6: when the machine account can't write, nothing is written at all.

REFUSED = {
    "no token": (
        {"token": None},
        {},
        f"cards of {REPO} are written as {BOT}, and BOT_GH_TOKEN is not set",
    ),
    "empty token": (
        {"token": ""},
        {},
        f"cards of {REPO} are written as {BOT}, and BOT_GH_TOKEN is not set",
    ),
    "somebody else's token": (
        {"token": "other-token"},
        {},
        f"BOT_GH_TOKEN belongs to someone-else, not to {BOT}",
    ),
    "dead token": (
        {"token": "expired"},
        {},
        f"{BOT} can't write cards of {REPO}: gh: Bad credentials (HTTP 401)",
    ),
    "board it can't change": (
        {},
        {"can_update": False},
        f"{BOT} can't change the board of {REPO}",
    ),
    "repository it can't read": (
        {},
        {"can_read": False},
        (
            f"{BOT} can't write cards of {REPO}: "
            f"Could not resolve to a Repository with the name '{REPO}'."
        ),
    ),
}


@pytest.fixture(params=REFUSED.values(), ids=REFUSED)
def refused(tool, request):
    switch, github, message = request.param
    tool.switch_on("Tooling", **switch)
    vars(tool.github).update(github)
    return SimpleNamespace(tool=tool, message=message)


@pytest.mark.parametrize("options", [[], ["--dry-run"]], ids=["open", "dry run"])
def test_open_stops_before_the_issue_is_made(refused, options):
    result = refused.tool.open(*options)
    assert (result.code, result.text) == (2, refused.message + "\n")
    assert refused.tool.created() == []
    assert refused.tool.github.writes == []


def test_ready_stops_before_the_card_moves(refused):
    result = refused.tool.ready()
    assert (result.code, result.text) == (2, refused.message + "\n")
    assert refused.tool.github.writes == []


# 7: a check that writes nothing needs no machine account.


def test_ready_check_needs_no_machine_account(tool):
    tool.switch_on("Tooling", token=None)
    result = tool.ready("--check")
    assert result.code == 0, result.text
    assert result.text.endswith(f"ready: {REPO}#23\n")
    assert tool.github.writes == []


def test_an_issue_that_is_not_ready_says_what_is_missing(tool):
    tool.switch_on("Tooling", token=None)
    result = tool.ready(fields={**FIELDS, "priority": None})
    assert result.code == 1
    assert "unmet: Priority" in result.text
    assert "BOT_GH_TOKEN" not in result.text
    assert tool.github.writes == []


# 8: an upstream request is public, so it isn't filed when its card can't be written.


@pytest.mark.parametrize("options", [[], ["--dry-run"]], ids=["file", "dry run"])
def test_upstream_files_nothing_when_its_card_cannot_be_written(tool, options):
    tool.switch_on("Workflow engine", token=None)
    result = tool.upstream(*options)
    assert (result.code, result.text) == (
        2,
        (
            f"cards of sh4i-yurei/workflow-engine are written as {BOT}, "
            "and BOT_GH_TOKEN is not set\n"
        ),
    )
    assert tool.created() == []


def test_upstream_card_is_written_by_the_machine_account(tool):
    tool.switch_on("Workflow engine")
    result = tool.upstream()
    assert result.code == 0, result.text
    assert [change[:3] for change in tool.github.writes] == [
        (BOT, "add", BOARD),
        (BOT, "status", BOARD),
    ]
    assert tool.created() == [
        ("owner", "repos/mvschwarz/openrig/issues"),
        ("owner", "repos/sh4i-yurei/workflow-engine/issues"),
    ]


def test_upstream_does_not_check_again_once_the_public_issue_is_filed(tool):
    tool.switch_on("Workflow engine")
    tool.github.checks = 1
    result = tool.upstream()
    assert result.code == 0, result.text
    assert [account for account, *_ in tool.github.writes] == [BOT, BOT]
    assert [endpoint for _, endpoint in tool.created()] == [
        "repos/mvschwarz/openrig/issues",
        "repos/sh4i-yurei/workflow-engine/issues",
    ]


# 9: a write that fails half way is reported as before.


def test_a_card_already_on_the_board_is_found_and_moved(tool):
    tool.switch_on("Tooling")
    tool.github.refuse["add"] = "Content already exists in this project"
    tool.state["lookup_board"] = 2
    result = tool.open()
    assert result.code == 0, result.text
    assert "found new issue already on board\n" in result.text
    assert [change for change in tool.github.writes if change[1] == "status"] == [
        (BOT, "status", BOARD, CARD, BACKLOG)
    ] * 3


def test_a_card_already_on_the_board_gets_its_priority(tool):
    tool.switch_on("Tooling")
    tool.github.refuse["add"] = "Content already exists in this project"
    tool.state["lookup_board"] = 2
    result = tool.open(text=PRIORITY_ISSUE)
    assert result.code == 0, result.text
    assert "set new issue Priority P2\n" in result.text
    assert [change for change in tool.github.writes if change[1] == "priority"] == [
        (BOT, "priority", BOARD, CARD, PRIORITIES["P2"])
    ]


@pytest.mark.parametrize(
    ("step", "left"),
    [
        ("add", "added new issue to board; set new issue Status Backlog; "),
        ("status", "set new issue Status Backlog; "),
    ],
)
def test_a_failed_card_write_names_the_issue_and_what_is_left(tool, step, left):
    tool.switch_on("Tooling")
    tool.github.refuse[step] = "Something went wrong"
    result = tool.open()
    assert result.code == 2
    assert result.text.startswith(f"https://github.com/{REPO}/issues/99\n")
    assert f"\nnot completed: {left}added stray #18 to board; " in result.text
    assert result.text.endswith("\nfailed: Something went wrong\n")


def test_a_failed_priority_names_the_issue_and_what_is_left(tool):
    tool.switch_on("Tooling")
    tool.github.refuse["priority"] = "Something went wrong"
    result = tool.open(text=PRIORITY_ISSUE)
    assert result.code == 2
    assert result.text.startswith(f"https://github.com/{REPO}/issues/99\n")
    left = "set new issue Priority P2; added stray #18 to board; "
    assert f"\nnot completed: {left}" in result.text
    assert result.text.endswith("\nfailed: Something went wrong\n")


def test_a_card_answer_without_an_id_is_reported(tool):
    tool.switch_on("Tooling")
    tool.github.names_the_card = False
    result = tool.open()
    assert result.code == 2
    assert result.text.startswith(f"https://github.com/{REPO}/issues/99\n")
    assert "\nnot completed: added new issue to board; " in result.text
    assert result.text.endswith("\nfailed: GitHub's answer has no card id\n")


def test_a_stray_already_on_the_board_is_looked_up_by_its_link(tool):
    tool.switch_on("Tooling")
    tool.github.refuse["I_18"] = "Content already exists in this project"
    tool.state["lookup_board"] = 2
    result = tool.open()
    assert result.code == 0, result.text
    assert "found stray #18 already on board\n" in result.text
    looked_up = [
        arg for _, args in tool.github.others for arg in args if arg.startswith("url=")
    ]
    assert looked_up == [f"url=https://github.com/{REPO}/issues/18"]


@pytest.mark.parametrize(
    ("posted", "said"),
    [
        ((1, ""), "gh exit 1"),
        ((1, "it said why\n"), "it said why"),
        (
            (0, "not JSON"),
            f"gh returned invalid JSON for api repos/{REPO}/issues --method POST --input -",
        ),
    ],
    ids=["nothing said", "said on stdout", "not JSON"],
)
def test_an_unusable_answer_from_gh_is_reported(tool, posted, said):
    tool.github.posted = posted
    result = tool.open()
    assert (result.code, result.text) == (2, said + "\n")
    assert tool.github.writes == []


def test_only_a_call_with_a_body_sends_gh_any_input(tool):
    tool.switch_on("Tooling")
    result = tool.open()
    assert result.code == 0, result.text
    sent = {("--input" in args, bool(body)) for args, body in tool.github.inputs}
    assert sent == {(True, True), (False, False)}


def test_the_errors_of_a_refused_check_are_printed_on_one_line(tool):
    tool.switch_on("Tooling")
    tool.github.can_see_board = False
    tool.github.can_read = False
    result = tool.open()
    assert (result.code, result.text) == (
        2,
        (
            f"{BOT} can't write cards of {REPO}: "
            f"Could not resolve to a node with the global id of '{BOARD}'. "
            f"Could not resolve to a Repository with the name '{REPO}'.\n"
        ),
    )
    assert tool.created() == []
    assert tool.github.writes == []


@pytest.mark.parametrize(
    ("boards", "login"),
    [('["Tooling"]', BOT), ('["Workflow engine"]', None)],
    ids=["on", "off"],
)
def test_the_switch_names_the_login_that_writes_a_repository(
    tool, monkeypatch, boards, login
):
    tool.writing(f"[writing]\nboards = {boards}\n")
    monkeypatch.setattr(packaged_config, "DIRECTORY", tool.workflow)
    assert packaged_config.load_card_login(REPO) == login


# 10: a dry run says what would be written, and by whom.


@pytest.mark.parametrize(
    ("switched", "account"), [(True, BOT), (False, "the account of GH_TOKEN")]
)
def test_dry_run_names_the_account_that_would_write(tool, switched, account):
    if switched:
        tool.switch_on("Tooling")
    result = tool.open("--dry-run")
    assert result.code == 0, result.text
    link = f"https://github.com/{REPO}/issues"
    assert result.text.splitlines()[-6:] == [
        f"Would add NEW_ISSUE_URL to board sh4i-yurei/2 as {account}",
        (
            f"Would set Status Backlog on new issue as {account}; "
            "leave Priority, Size, Estimate and Iteration empty"
        ),
        f"Would add {link}/18 to board sh4i-yurei/2 as {account}",
        f"Would set Status Backlog on stray #18 as {account}",
        f"Would add {link}/12 to board sh4i-yurei/2 as {account}",
        f"Would set Status Backlog on stray #12 as {account}",
    ]
    assert tool.github.writes == []


@pytest.mark.parametrize(
    ("switched", "account"), [(True, BOT), (False, "the account of GH_TOKEN")]
)
def test_dry_run_names_the_account_that_would_set_the_priority(tool, switched, account):
    if switched:
        tool.switch_on("Tooling")
    result = tool.open("--dry-run", text=PRIORITY_ISSUE)
    assert result.code == 0, result.text
    assert result.text.splitlines()[-6:-4] == [
        (
            f"Would set Status Backlog on new issue as {account}; "
            "leave Size, Estimate and Iteration empty"
        ),
        f"Would set Priority P2 on new issue as {account}",
    ]
    assert tool.github.writes == []


# 11: a mistake in the switch stops the tool instead of choosing an account.

WRONG = {
    "": "workflow.toml: missing or invalid writing boards",
    '[writing]\nboards = "Tooling"\n': "workflow.toml: missing or invalid writing boards",
    '[writing]\nboards = ["Toolin"]\n': "workflow.toml: writing names unknown product Toolin",
}


@pytest.mark.parametrize("command", ["open", "ready"])
@pytest.mark.parametrize("text", WRONG, ids=["missing", "not a list", "unknown board"])
def test_a_mistake_in_the_switch_writes_nothing(tool, command, text):
    tool.writing(text)
    result = getattr(tool, command)()
    assert (result.code, result.text) == (2, WRONG[text] + "\n")
    assert tool.created() == []
    assert tool.github.writes == []


# 12: an issue GitHub gives no id for can't be added, so nothing is started.


def test_a_stray_without_an_id_is_refused_before_the_issue_is_made(tool):
    answer = json.loads((FIXTURES / "issue_open/repository-query.json").read_text())
    for issue in answer["data"]["repository"]["issues"]["nodes"]:
        issue.pop("id", None)
    tool.state["repository_response"] = answer
    result = tool.open()
    assert (result.code, result.text) == (2, "a repository issue has no id\n")
    assert tool.created() == []


def test_a_new_issue_without_an_id_is_reported_with_its_link(tool):
    tool.github.created = {}
    result = tool.open()
    assert result.code == 2
    assert result.text.startswith(f"https://github.com/{REPO}/issues/99\n")
    assert "\nnot completed: added new issue to board; " in result.text
    assert result.text.endswith("\nfailed: GitHub's answer has no issue id\n")
    assert tool.github.writes == []


def test_card_writes_finds_both_mutations_and_nothing_else():
    def graphql(query, **values):
        args = ["api", "graphql", "-f", f"query={query}"]
        for name, value in values.items():
            args += ["-f", f"{name}={value}"]
        return args

    add = graphql(issue_tool.ADD_CARD, board="B", content="I")
    move = graphql(issue_tool.SET_CARD, board="B", item="C", field="F", option="O")
    others = [
        graphql(issue_tool.CARD_QUERY, url="U", owner="O", number=2),
        graphql(issue_tool.WRITER_QUERY, owner="O", name="N", board="B"),
        graphql("mutation { closeIssue(input: {}) { clientMutationId } }"),
        graphql("query { addProjectV2ItemById }"),
        ["api", "repos/o/n/issues", "--method", "POST", "--input", "-"],
        ["project", "item-list", "2"],
    ]
    expected = [("add", "B", "I"), ("set", "B", "C", "F", "O")]
    assert card_writes([*others, add, *others, move]) == expected
    assert card_writes([{"args": add, "input": ""}]) == expected[:1]


def test_the_machine_account_login_comes_from_workflow_toml(tool, monkeypatch):
    monkeypatch.setattr(packaged_config, "DIRECTORY", tool.workflow)
    assert packaged_config.load_bot() == "sh4iyureibot-cpu"


@pytest.mark.parametrize("bot", ["", '[bot]\nlogin = ""\n', "[bot]\nlogin = 3\n"])
def test_a_missing_machine_account_login_is_refused(tool, monkeypatch, bot):
    path = tool.workflow / "workflow.toml"
    old = path.read_text()
    assert old.count('[bot]\nlogin = "sh4iyureibot-cpu"\n') == 1
    path.write_text(old.replace('[bot]\nlogin = "sh4iyureibot-cpu"\n', bot))
    monkeypatch.setattr(packaged_config, "DIRECTORY", tool.workflow)
    with pytest.raises(
        packaged_config.ConfigError,
        match=r"^workflow\.toml: \[bot\] login must be a non-empty string$",
    ):
        packaged_config.load_bot()
