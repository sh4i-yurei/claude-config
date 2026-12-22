"""The upstream check reads the objects a push would publish."""

from contextlib import chdir, redirect_stderr, redirect_stdout
import io
import os
from pathlib import Path
import subprocess
import sys
from unittest import mock

import pytest


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / "tools/workflow"
sys.path.insert(0, str(WORKFLOW))
sys.path.insert(0, str(ROOT))
import tools.workflow.issue as issue_tool

HOOKS = WORKFLOW / "upstream-hooks"
AUTHOR = "sh4i-yurei <232996764+sh4i-yurei@users.noreply.github.com>"

# The hook starts issue.py under the system Python, which has no mutmut, and a
# mutated copy of issue.py imports it. mutmut sometimes sets the variable to an
# empty string, so its presence decides.
runs_the_hook = pytest.mark.skipif(
    "MUTANT_UNDER_TEST" in os.environ,
    reason="a mutated issue.py can't run under the hook's system Python",
)


def git(where, *args, input=None, env=None, check=True):
    result = subprocess.run(
        ["git", *args], cwd=where, input=input, capture_output=True, env=env
    )
    if check:
        assert result.returncode == 0, result.stderr.decode(errors="replace")
    return result


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "repo"
    path.mkdir()
    git(path, "init", "-q", "-b", "main")
    (path / "src").mkdir()
    (path / "src/poll.ts").write_text("old\n")
    commit(path, "base")
    git(path, "update-ref", "refs/remotes/upstream/main", "HEAD")
    git(path, "switch", "-q", "-c", "work")
    return path


def commit(repo, message, *, author=AUTHOR):
    env = dict(os.environ)
    name, email = author.rsplit(" <", 1)
    email = email[:-1]
    env.update(
        GIT_AUTHOR_NAME=name,
        GIT_AUTHOR_EMAIL=email,
        GIT_COMMITTER_NAME=name,
        GIT_COMMITTER_EMAIL=email,
    )
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--allow-empty", "-m", message, env=env)
    return git(repo, "rev-parse", "--short=7", "HEAD").stdout.decode().strip()


def result(repo, *args, input=b""):
    stdin = io.TextIOWrapper(io.BytesIO(input), encoding="utf-8")
    stdout, stderr = io.StringIO(), io.StringIO()
    with (
        chdir(repo),
        mock.patch.object(sys, "stdin", stdin),
        redirect_stdout(stdout),
        redirect_stderr(stderr),
    ):
        try:
            code = issue_tool.main(["check-upstream", *args])
        except SystemExit as stop:
            code = stop.code
    return code, stdout.getvalue(), stderr.getvalue()


def pre_push(repo, *lines):
    return result(
        repo,
        "--base",
        "upstream/main",
        "--pre-push",
        input=b"".join(line + b"\n" for line in lines),
    )


def head(repo):
    return git(repo, "rev-parse", "HEAD").stdout.strip()


def write_commit(repo, raw):
    """Store a commit object git itself would refuse to write."""
    return (
        git(
            repo,
            "hash-object",
            "-t",
            "commit",
            "-w",
            "--literally",
            "--stdin",
            input=raw,
        )
        .stdout.decode()
        .strip()
    )


def range_check(repo, *args):
    return result(
        repo, "--base", "upstream/main", "--range", "upstream/main..HEAD", *args
    )


def failed(lines, count=1, commits=1, *, added=False, identity=False):
    hints = []
    if identity:
        hints.append(
            "hint: most commits have another identity; is upstream/main fetched and the branch rebased onto it?"
        )
    if added:
        hints.append(
            "hint: an added line passes only with values the rules allow or whole tokens already in upstream/main"
        )
    return "\n".join(
        [
            *lines,
            *hints,
            f"upstream check failed: {count} problems in {commits} commits",
            "",
        ]
    )


def test_c1_clean_range(repo):
    (repo / "src/poll.ts").write_text("new\n")
    commit(repo, "Keep polling after a failed write")
    assert range_check(repo) == (
        0,
        "upstream check passed: 1 commits, 0 text files\n",
        "",
    )


def test_c2_message_line(repo):
    sha = commit(repo, "First\n\nReported by Mark.")
    assert range_check(repo) == (
        1,
        failed([f'{sha} message:3 has a personal name: "Mark"']),
        "",
    )


def test_c3_added_line_and_c4_removed_line(repo):
    (repo / "src/a.ts").write_text('a\nb\nconst root = "/var/home/sh4i_yurei/x";\n')
    sha = commit(repo, "add")
    lines = [
        f'{sha} src/a.ts:3 has a private path: "{item}"'
        for item in ("/var/home/", "/home/", "sh4i_yurei")
    ]
    assert range_check(repo) == (1, failed(lines, 3, added=True), "")
    git(repo, "switch", "-q", "main")
    (repo / "src/poll.ts").write_text("/home/someone\n")
    commit(repo, "base private path")
    git(repo, "update-ref", "refs/remotes/upstream/main", "HEAD")
    git(repo, "switch", "-q", "-c", "remove")
    (repo / "src/poll.ts").write_text("clean\n")
    commit(repo, "remove private path")
    assert range_check(repo) == (
        0,
        "upstream check passed: 1 commits, 0 text files\n",
        "",
    )


def test_c5_exemption_and_c5c_all_exempt(repo):
    git(repo, "switch", "-q", "main")
    (repo / "base.txt").write_text(
        'seat: "operator-agent@kernel"\ncwd: "/home/user/project"\n'
    )
    commit(repo, "upstream vocabulary")
    git(repo, "update-ref", "refs/remotes/upstream/main", "HEAD")
    git(repo, "switch", "-q", "-c", "vocabulary")
    target = repo / "src/b.ts"
    target.write_text('seat: "operator-agent@kernel"\ncwd: "/home/user/project"\n')
    sha = commit(repo, "reuse")
    exempt = [
        f'exempt (in upstream/main): {sha} src/b.ts:1 has a seat address: "operator-agent@kernel"',
        f'exempt (in upstream/main): {sha} src/b.ts:2 has a private path: "/home/"',
    ]
    assert range_check(repo) == (
        0,
        "\n".join([*exempt, "upstream check passed: 1 commits, 0 text files", ""]),
        "",
    )
    target.write_text(target.read_text() + 'to: "workflow-upkeep-owner@tooling"\n')
    sha = commit(repo, "new seat")
    assert range_check(repo, "--ref", "safe") == (
        1,
        failed(
            [
                *exempt,
                f'{sha} src/b.ts:3 has a seat address: "workflow-upkeep-owner@tooling"',
            ],
            added=True,
            commits=2,
        ),
        "",
    )


def test_c5b_all_matches_after_an_exempt_one(repo):
    git(repo, "switch", "-q", "main")
    (repo / "base.txt").write_text("/home/user/project/a\n")
    commit(repo, "base token")
    git(repo, "update-ref", "refs/remotes/upstream/main", "HEAD")
    git(repo, "switch", "-q", "-c", "tokens")
    (repo / "run.sh").write_text("cp /home/user/project/a /var/home/sh4i_yurei/b\n")
    sha = commit(repo, "copy")
    lines = [f'exempt (in upstream/main): {sha} run.sh:1 has a private path: "/home/"']
    lines += [
        f'{sha} run.sh:1 has a private path: "{item}"'
        for item in ("/var/home/", "/home/", "sh4i_yurei")
    ]
    assert range_check(repo) == (1, failed(lines, 3, added=True), "")


def test_c6_names_and_attribution_never_exempt(repo):
    git(repo, "switch", "-q", "main")
    (repo / "base.txt").write_text("Mark Co-authored-by\n")
    commit(repo, "tokens")
    git(repo, "update-ref", "refs/remotes/upstream/main", "HEAD")
    git(repo, "switch", "-q", "-c", "lines")
    (repo / "src/a.ts").write_text("// Co-authored-by: Claude\n// thanks Mark\n")
    sha = commit(repo, "add")
    lines = [
        f'{sha} src/a.ts:1 has an attribution line: "Co-authored-by"',
        f'{sha} src/a.ts:2 has a personal name: "Mark"',
    ]
    assert range_check(repo) == (1, failed(lines, 2, added=True), "")


@pytest.mark.parametrize("changed", ["author", "committer"])
def test_c7_identity(repo, changed):
    env = dict(os.environ)
    env.update(
        GIT_AUTHOR_NAME="sh4i-yurei",
        GIT_AUTHOR_EMAIL="232996764+sh4i-yurei@users.noreply.github.com",
        GIT_COMMITTER_NAME="sh4i-yurei",
        GIT_COMMITTER_EMAIL="232996764+sh4i-yurei@users.noreply.github.com",
    )
    env[f"GIT_{changed.upper()}_NAME"] = "Someone"
    env[f"GIT_{changed.upper()}_EMAIL"] = "a@example.com"
    git(repo, "commit", "-q", "--allow-empty", "-m", "change", env=env)
    sha = git(repo, "rev-parse", "--short=7", "HEAD").stdout.decode().strip()
    assert range_check(repo) == (
        1,
        failed(
            [f'{sha} {changed} is "Someone <a@example.com>", not "{AUTHOR}"'],
            identity=True,
        ),
        "",
    )


def test_c9_binary_and_c10_new_path(repo):
    (repo / "img").mkdir()
    (repo / "img/a.png").write_bytes(b"\x00\x01binary")
    sha = commit(repo, "image")
    assert range_check(repo) == (
        1,
        failed([f"{sha} img/a.png is binary and can't be checked"]),
        "",
    )
    git(repo, "switch", "-q", "main")
    git(repo, "switch", "-q", "-c", "path")
    (repo / "notes").mkdir()
    (repo / "notes/sh4i_yurei.md").write_text("clean\n")
    sha = commit(repo, "path")
    assert range_check(repo) == (
        1,
        failed([f'{sha} path notes/sh4i_yurei.md has a private path: "sh4i_yurei"']),
        "",
    )


def test_c11_each_commit_and_c18_secret_never_exempt(repo):
    (repo / "src/a.ts").write_text('token = "' + "ghp_" + "a" * 36 + '"\n')
    sha = commit(repo, "add token")
    (repo / "src/a.ts").unlink()
    commit(repo, "remove token")
    assert range_check(repo) == (
        1,
        failed(
            [f'{sha} src/a.ts:1 has a secret: "ghp_{"a" * 36}"'], added=True, commits=2
        ),
        "",
    )


def test_c12_branch_and_detached_head(repo):
    commit(repo, "clean")
    assert range_check(repo, "--ref", "sh4i_yurei-fix") == (
        1,
        failed(['branch has a private path: "sh4i_yurei"']),
        "",
    )
    git(repo, "checkout", "-q", "--detach", "HEAD")
    assert range_check(repo) == (
        0,
        "upstream check passed: 1 commits, 0 text files\n",
        "",
    )


def test_c14_draft_text_without_repository(tmp_path):
    (tmp_path / "draft.md").write_text("a\nb\nThanks, Mark, and see main-lead.\n")
    assert result(tmp_path, "--text", "draft.md") == (
        1,
        failed(
            [
                'draft.md:3 has a personal name: "Mark"',
                'draft.md:3 has a seat address: "main-lead"',
            ],
            2,
            0,
        ),
        "",
    )
    (tmp_path / "draft.md").write_text("clean\n")
    assert result(tmp_path, "--text", "draft.md") == (
        0,
        "upstream check passed: 0 commits, 1 text files\n",
        "",
    )


def test_c15_usage_and_input_errors(repo):
    for args in (
        (),
        ("--range", "HEAD"),
        ("--base", "upstream/main", "--range", "HEAD", "--pre-push"),
    ):
        code, out, err = result(repo, *args)
        assert code == 2 and out == "" and err.startswith("usage:") and "error:" in err
    for args in (
        ("--base", "upstream/main", "--range", "missing..HEAD"),
        ("--text", "missing.txt"),
    ):
        code, out, err = result(repo, *args)
        assert code == 2 and out == "" and len(err.splitlines()) == 1
    (repo / "bad.txt").write_bytes(b"\xff")
    code, out, err = result(repo, "--text", "bad.txt")
    assert code == 2 and out == "" and "bad.txt" in err and len(err.splitlines()) == 1


def test_c25_newline_only(repo):
    (repo / "src/d.txt").write_bytes(b"one\nok\r/var/home/sh4i_yurei/x\n")
    sha = commit(repo, "newline")
    lines = [
        f'{sha} src/d.txt:2 has a private path: "{item}"'
        for item in ("/var/home/", "/home/", "sh4i_yurei")
    ]
    assert range_check(repo) == (1, failed(lines, 3, added=True), "")
    (repo / "draft.md").write_bytes(b"ok\r/var/home/sh4i_yurei/x\n")
    lines = [
        f'draft.md:1 has a private path: "{item}"'
        for item in ("/var/home/", "/home/", "sh4i_yurei")
    ]
    assert result(repo, "--text", "draft.md") == (1, failed(lines, 3, 0), "")


def test_c24_symlink_target(repo):
    (repo / "link").symlink_to("/var/home/sh4i_yurei/x")
    sha = commit(repo, "link")
    lines = [
        f'{sha} link:1 has a private path: "{item}"'
        for item in ("/var/home/", "/home/", "sh4i_yurei")
    ]
    assert range_check(repo) == (1, failed(lines, 3, added=True), "")


def test_c8_merge_refused(repo):
    commit(repo, "work change")
    git(repo, "switch", "-q", "main")
    commit(repo, "main change")
    git(repo, "switch", "-q", "work")
    git(
        repo,
        "-c",
        "user.name=sh4i-yurei",
        "-c",
        "user.email=232996764+sh4i-yurei@users.noreply.github.com",
        "merge",
        "--no-ff",
        "-q",
        "-m",
        "Merge main",
        "main",
    )
    sha = git(repo, "rev-parse", "--short=7", "HEAD").stdout.decode().strip()
    assert range_check(repo) == (
        1,
        failed(
            [f"{sha} is a merge commit; rebase onto upstream/main instead"], commits=3
        ),
        "",
    )


@runs_the_hook
def test_c13_hook_push_and_c20_tag(repo, tmp_path):
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "--bare", "-q", str(remote))
    git(repo, "remote", "add", "origin", str(remote))
    git(repo, "config", "core.hooksPath", str(HOOKS))
    git(repo, "switch", "-q", "-c", "clean")
    commit(repo, "clean")
    assert git(repo, "push", "origin", "clean:clean", check=False).returncode == 0
    assert git(remote, "show-ref", "--verify", "refs/heads/clean").returncode == 0
    git(repo, "switch", "-q", "-c", "leak")
    (repo / "src/a.ts").write_text('p = "/var/home/sh4i_yurei/x"\n')
    sha = commit(repo, "leak")
    push = git(repo, "push", "origin", "leak:leak", check=False)
    assert push.returncode != 0
    assert (
        f'{sha} src/a.ts:1 has a private path: "/var/home/"'.encode()
        in push.stdout + push.stderr
    )
    assert (
        git(remote, "show-ref", "--verify", "refs/heads/leak", check=False).returncode
        != 0
    )
    assert git(repo, "push", "origin", ":clean", check=False).returncode == 0
    git(repo, "switch", "-q", "clean")
    git(
        repo,
        "-c",
        "user.name=sh4i-yurei",
        "-c",
        "user.email=232996764+sh4i-yurei@users.noreply.github.com",
        "tag",
        "-a",
        "v1",
        "-m",
        "tag",
    )
    push = git(repo, "push", "origin", "v1", check=False)
    assert push.returncode != 0
    assert (
        b"refs/tags/v1 is not a branch; only branches are pushed upstream"
        in push.stdout + push.stderr
    )
    assert (
        git(remote, "show-ref", "--verify", "refs/tags/v1", check=False).returncode != 0
    )


@runs_the_hook
def test_c13b_linked_worktree_hook(repo, tmp_path):
    remote = tmp_path / "remote.git"
    linked = tmp_path / "linked"
    git(tmp_path, "init", "--bare", "-q", str(remote))
    git(repo, "remote", "add", "origin", str(remote))
    git(repo, "config", "core.hooksPath", str(HOOKS))
    git(repo, "worktree", "add", "-q", "-b", "linked", str(linked), "work")
    commit(linked, "clean")
    assert git(linked, "push", "origin", "linked:linked", check=False).returncode == 0
    (linked / "src/a.ts").write_text('p = "/var/home/sh4i_yurei/x"\n')
    sha = commit(linked, "leak")
    push = git(linked, "push", "origin", "linked:linked", check=False)
    assert push.returncode != 0
    assert (
        f'{sha} src/a.ts:1 has a private path: "/var/home/"'.encode()
        in push.stdout + push.stderr
    )
    assert (
        git(remote, "rev-parse", "refs/heads/linked").stdout.strip()
        != git(linked, "rev-parse", "HEAD").stdout.strip()
    )
    assert git(linked, "push", "origin", ":linked", check=False).returncode == 0


def test_c18_secret_with_base_token(repo):
    git(repo, "switch", "-q", "main")
    (repo / "base.txt").write_text("Bearer\n")
    commit(repo, "bearer")
    git(repo, "update-ref", "refs/remotes/upstream/main", "HEAD")
    git(repo, "switch", "-q", "-c", "secret")
    secret = "Bearer " + "a" * 40
    (repo / "src/a.ts").write_text(f'h = "Authorization: {secret}"\n')
    sha = commit(repo, "secret")
    assert range_check(repo) == (
        1,
        failed([f'{sha} src/a.ts:1 has a secret: "{secret}"'], added=True),
        "",
    )


def test_c19_whole_token_exemption(repo):
    git(repo, "switch", "-q", "main")
    (repo / "base.txt").write_text("code-reviewer@kernel\n/home/user/project\n")
    commit(repo, "long tokens")
    git(repo, "update-ref", "refs/remotes/upstream/main", "HEAD")
    git(repo, "switch", "-q", "-c", "short")
    (repo / "src/a.ts").write_text("to: reviewer@kernel\ncd /home/user\n")
    sha = commit(repo, "short tokens")
    lines = [
        f'{sha} src/a.ts:1 has a seat address: "reviewer@kernel"',
        f'{sha} src/a.ts:2 has a private path: "/home/"',
    ]
    assert range_check(repo) == (1, failed(lines, 2, added=True), "")


def test_match_wider_than_a_token_is_never_exempt(repo):
    git(repo, "switch", "-q", "main")
    (repo / "base.txt").write_text("My Files/a\n")
    commit(repo, "same text in the base")
    git(repo, "update-ref", "refs/remotes/upstream/main", "HEAD")
    git(repo, "switch", "-q", "-c", "spaced")
    (repo / "src/a.ts").write_text("My Files/a\n")
    sha = commit(repo, "same text again")
    rules = {**issue_tool.load_upstream(), "private_paths": ["My Files/"]}
    with mock.patch.object(issue_tool, "load_upstream", return_value=rules):
        assert range_check(repo) == (
            1,
            failed([f'{sha} src/a.ts:1 has a private path: "My Files/"'], added=True),
            "",
        )


def test_c20_blob_is_exit_two(repo):
    blob = (
        git(repo, "hash-object", "-w", "--stdin", input=b"clean")
        .stdout.decode()
        .strip()
    )
    line = f"refs/heads/work {blob} refs/heads/work {'0' * 40}\n".encode()
    code, out, err = result(repo, "--base", "upstream/main", "--pre-push", input=line)
    assert code == 2 and out == "" and len(err.splitlines()) == 1


@pytest.mark.parametrize(
    "extra, expected",
    [
        (
            b"encoding ISO-8859-1\n",
            "has encoding ISO-8859-1; only UTF-8 can be checked",
        ),
        (b"x-note foo\n", "has a header the check doesn't read: x-note"),
        (b"gpgsig abc\n def\n", "has a header the check doesn't read: gpgsig"),
        (
            b"author Someone <a@example.com> 1 +0000\n",
            "must have exactly one author header",
        ),
    ],
)
def test_c21_commit_headers(repo, extra, expected):
    tree = git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()
    parent = git(repo, "rev-parse", "HEAD").stdout.strip()
    raw = (
        b"tree "
        + tree
        + b"\nparent "
        + parent
        + b"\nauthor "
        + AUTHOR.encode()
        + b" 1 +0000\ncommitter "
        + AUTHOR.encode()
        + b" 1 +0000\n"
        + extra
        + b"\nx\n"
    )
    object_id = write_commit(repo, raw)
    sha = git(repo, "rev-parse", "--short=7", object_id).stdout.decode().strip()
    assert result(
        repo,
        "--base",
        "upstream/main",
        "--range",
        f"upstream/main..{object_id}",
        "--ref",
        "work",
    ) == (1, failed([f"{sha} {expected}"]), "")


def test_c22_invalid_utf8_line_and_path(repo):
    (repo / "src/c.txt").write_bytes(b"\xff\xfe bad\n")
    sha = commit(repo, "bytes")
    assert range_check(repo) == (
        1,
        failed([f"{sha} src/c.txt:1 is not valid UTF-8"]),
        "",
    )
    git(repo, "switch", "-q", "main")
    git(repo, "switch", "-q", "-c", "badpath")
    name = os.fsdecode(b"src/\xff.txt")
    (repo / name).write_text("clean\n")
    sha = commit(repo, "bad path")
    assert range_check(repo) == (
        1,
        failed([f"{sha} path src/\\xff.txt is not valid UTF-8"]),
        "",
    )


def test_c23_git_configuration_cannot_hide_text(repo):
    for key, value in (
        ("diff.noprefix", "true"),
        ("diff.mnemonicPrefix", "true"),
        ("core.quotePath", "true"),
        ("color.ui", "always"),
        ("grep.lineNumber", "true"),
        ("diff.renames", "false"),
    ):
        git(repo, "config", key, value)
    (repo / ".git/info/attributes").write_text("*.ts diff=conceal\n")
    git(repo, "config", "diff.conceal.textconv", "sed s/sh4i_yurei/clean/")
    (repo / "src/é.ts").write_text('p = "/var/home/sh4i_yurei/x"\n')
    git(repo, "mv", "src/poll.ts", "src/moved.ts")
    sha = commit(repo, "unicode")
    lines = [
        f'{sha} src/é.ts:1 has a private path: "{item}"'
        for item in ("/var/home/", "/home/", "sh4i_yurei")
    ]
    assert range_check(repo) == (1, failed(lines, 3, added=True), "")


def test_c15_late_pre_push_error_has_no_stdout(repo):
    commit(repo, "clean")
    object_id = git(repo, "rev-parse", "HEAD").stdout.decode().strip()
    first = f"refs/heads/work {object_id} refs/heads/work {'0' * 40}\n"
    code, out, err = result(
        repo,
        "--base",
        "upstream/main",
        "--pre-push",
        input=(first + "bad line\n").encode(),
    )
    assert code == 2 and out == "" and len(err.splitlines()) == 1


def test_c26_ignore_replace_ref(repo):
    (repo / "src/a.ts").write_text('p = "/var/home/sh4i_yurei/x"\n')
    leaking_sha = commit(repo, "leak")
    leaking_object = git(repo, "rev-parse", "HEAD").stdout.strip()
    git(repo, "reset", "--hard", "-q", "upstream/main")
    (repo / "src/a.ts").write_text("clean\n")
    commit(repo, "clean")
    clean_object = git(repo, "rev-parse", "HEAD").stdout.strip()
    git(repo, "replace", leaking_object.decode(), clean_object.decode())
    git(repo, "reset", "--hard", "-q", leaking_object.decode())
    lines = [
        f'{leaking_sha} src/a.ts:1 has a private path: "{item}"'
        for item in ("/var/home/", "/home/", "sh4i_yurei")
    ]
    assert range_check(repo) == (1, failed(lines, 3, added=True), "")


def test_c27_duplicate_commit_on_two_refs(repo):
    (repo / "src/a.ts").write_text('p = "/var/home/sh4i_yurei/x"\n')
    sha = commit(repo, "leak")
    object_id = git(repo, "rev-parse", "HEAD").stdout.decode().strip()
    line = lambda ref: f"refs/heads/work {object_id} refs/heads/{ref} {'0' * 40}\n"
    lines = [
        f'{sha} src/a.ts:1 has a private path: "{item}"'
        for item in ("/var/home/", "/home/", "sh4i_yurei")
    ]
    assert result(
        repo,
        "--base",
        "upstream/main",
        "--pre-push",
        input=(line("a") + line("b")).encode(),
    ) == (1, failed(lines, 3, added=True), "")


def test_pre_push_branch_deletion_and_tag(repo):
    commit(repo, "clean")
    sha = head(repo)
    zero = b"0" * 40
    assert pre_push(repo, b"refs/heads/work " + sha + b" refs/heads/work " + zero) == (
        0,
        "upstream check passed: 1 commits, 0 text files\n",
        "",
    )
    assert pre_push(
        repo,
        b"(delete) " + zero + b" refs/heads/gone " + sha,
        b"refs/heads/work " + sha + b" refs/heads/work " + zero,
    ) == (0, "upstream check passed: 1 commits, 0 text files\n", "")
    assert pre_push(
        repo,
        b"refs/tags/v1 " + sha + b" refs/tags/v1 " + zero,
        b"refs/heads/work " + sha + b" refs/heads/sh4i_yurei-fix " + zero,
    ) == (
        1,
        failed(
            [
                "refs/tags/v1 is not a branch; only branches are pushed upstream",
                'branch has a private path: "sh4i_yurei"',
            ],
            2,
        ),
        "",
    )


def test_pre_push_ignores_the_repository_git_names_in_a_hook(
    repo, tmp_path, monkeypatch
):
    linked = tmp_path / "linked"
    git(repo, "worktree", "add", "-q", "-b", "linked", str(linked), "work")
    (linked / "src/a.ts").write_text('p = "/home/someone"\n')
    sha = commit(linked, "leak")
    line = b"refs/heads/linked " + head(linked) + b" refs/heads/linked " + b"0" * 40
    # git accepts a work tree whose parent exists, so the parent is missing too.
    missing = str(tmp_path / "missing/repo")
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_PREFIX"):
        monkeypatch.setenv(name, missing)
    # git accepts a missing index file, so this one is damaged instead.
    damaged = tmp_path / "index"
    damaged.write_text("not an index " * 20)
    monkeypatch.setenv("GIT_INDEX_FILE", str(damaged))
    assert pre_push(linked, line) == (
        1,
        failed([f'{sha} src/a.ts:1 has a private path: "/home/"'], added=True),
        "",
    )


def test_unexpected_exception_is_exit_two(repo):
    assert pre_push(repo, b"refs/heads/work \xff refs/heads/work " + b"0" * 40) == (
        2,
        "",
        (
            "check-upstream: internal error: UnicodeDecodeError: 'ascii' codec can't "
            "decode byte 0xff in position 0: ordinal not in range(128)\n"
        ),
    )


def test_context_lines_keep_the_line_number(repo, monkeypatch):
    git(repo, "switch", "-q", "main")
    (repo / "src/a.ts").write_text("one\ntwo\nthree\n")
    commit(repo, "three lines")
    git(repo, "update-ref", "refs/remotes/upstream/main", "HEAD")
    git(repo, "switch", "-q", "-c", "context")
    (repo / "src/a.ts").write_text("one\ntwo\nthree\ncd /home/someone\n")
    sha = commit(repo, "fourth line")
    # git lets this variable override -U0, so the patch carries context lines.
    monkeypatch.setenv("GIT_DIFF_OPTS", "--unified=3")
    assert range_check(repo) == (
        1,
        failed([f'{sha} src/a.ts:4 has a private path: "/home/"'], added=True),
        "",
    )


def test_type_change_is_exit_two(repo):
    (repo / "src/poll.ts").unlink()
    (repo / "src/poll.ts").symlink_to("target")
    sha = commit(repo, "file becomes a link")
    assert range_check(repo) == (
        2,
        "",
        f"{sha}: diff sections don't match the file list\n",
    )


def test_unreadable_file_list_is_exit_two(repo, tmp_path, monkeypatch):
    sha = commit(repo, "clean")
    real = git(repo, "--exec-path").stdout.decode().strip() + "/git"
    stand_in = tmp_path / "bin"
    stand_in.mkdir()
    (stand_in / "git").write_text(
        "#!/bin/bash\n"
        'if [[ $1 == diff-tree && " $* " == *" --raw "* ]]; then\n'
        "  printf ':100644 100644 a b X\\0src/a.ts\\0'\n"
        "  exit\n"
        "fi\n"
        f'exec {real} "$@"\n'
    )
    (stand_in / "git").chmod(0o755)
    monkeypatch.setenv("PATH", f"{stand_in}:{os.environ['PATH']}")
    assert range_check(repo) == (2, "", f"{sha}: invalid raw diff entry\n")


def test_commit_without_a_message_separator_is_exit_two(repo):
    tree = git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()
    person = AUTHOR.encode() + b" 1 +0000\n"
    object_id = write_commit(
        repo,
        b"tree " + tree + b"\nauthor " + person + b"committer " + person,
    )
    sha = git(repo, "rev-parse", "--short=7", object_id).stdout.decode().strip()
    assert result(repo, "--base", "upstream/main", "--range", object_id) == (
        2,
        "",
        f"{sha}: commit has no message separator\n",
    )


@pytest.mark.parametrize(
    "extra, message, problems",
    [
        (b"encoding UTF-8\n", b"clean\n", []),
        (b"", b"bad \xff\n", ["message is not valid UTF-8"]),
        (
            b"encoding UTF-8\nencoding UTF-8\n",
            b"clean\n",
            ["must have at most one encoding header"],
        ),
    ],
)
def test_message_encoding(repo, extra, message, problems):
    tree = git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()
    person = AUTHOR.encode() + b" 1 +0000\n"
    object_id = write_commit(
        repo,
        b"tree "
        + tree
        + b"\nparent "
        + head(repo)
        + b"\nauthor "
        + person
        + b"committer "
        + person
        + extra
        + b"\n"
        + message,
    )
    sha = git(repo, "rev-parse", "--short=7", object_id).stdout.decode().strip()
    expected = (
        (1, failed([f"{sha} {problem}" for problem in problems]), "")
        if problems
        else (0, "upstream check passed: 1 commits, 0 text files\n", "")
    )
    revisions = f"upstream/main..{object_id}"
    assert (
        result(repo, "--base", "upstream/main", "--range", revisions, "--ref", "work")
        == expected
    )
