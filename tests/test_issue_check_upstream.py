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


PERSON = ("-c", "user.name=someone", "-c", "user.email=someone@example.com")


def merge(repo, *branches, files=(), author=AUTHOR, message="Merge main"):
    """Merge branches, then write these files, whatever Git made of them."""
    git(repo, *PERSON, "merge", "-q", "--no-ff", "--no-commit", *branches, check=False)
    assert git(repo, "rev-parse", "-q", "--verify", "MERGE_HEAD").stdout
    for name, content in dict(files).items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_bytes(content)
    return commit(repo, message, author=author)


def merge_refused(sha, commits):
    return failed(
        [f"{sha} is a merge commit; rebase onto upstream/main instead"],
        commits=commits,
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
    sha = merge(repo, "main")
    assert range_check(repo) == (1, merge_refused(sha, 3), "")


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


def test_a_file_that_becomes_a_link_is_checked(repo):
    (repo / "src/poll.ts").unlink()
    (repo / "src/poll.ts").symlink_to("Mark")
    (repo / "src/z.ts").write_bytes(b"for Mark\n")
    sha = commit(repo, "link")
    assert range_check(repo) == (
        1,
        failed(
            [
                f'{sha} src/poll.ts:1 has a personal name: "Mark"',
                f'{sha} src/z.ts:1 has a personal name: "Mark"',
            ],
            2,
            added=True,
        ),
        "",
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


def on_base(repo, files):
    """Publish files on the upstream base, then start a new branch from it."""
    git(repo, "switch", "-q", "main")
    for name, content in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_bytes(content)
    commit(repo, "base files")
    git(repo, "update-ref", "refs/remotes/upstream/main", "HEAD")
    git(repo, "switch", "-q", "-c", "topic")


def commit_object(repo, *, author=AUTHOR.encode(), extra=b"", message=b"clean\n"):
    """Store a commit on HEAD's tree whose raw bytes the caller chooses."""
    object_id = write_commit(
        repo,
        b"tree "
        + git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()
        + b"\nparent "
        + head(repo)
        + b"\nauthor "
        + author
        + b" 1 +0000\ncommitter "
        + AUTHOR.encode()
        + b" 1 +0000\n"
        + extra
        + b"\n"
        + message,
    )
    return git(repo, "rev-parse", "--short=7", object_id).stdout.decode().strip()


def one_commit(repo, sha):
    return result(
        repo,
        "--base",
        "upstream/main",
        "--range",
        f"upstream/main..{sha}",
        "--ref",
        "work",
    )


def broken_git(tmp_path, monkeypatch, command, code, stderr):
    """Put a git first on PATH that fails one command and passes the rest on."""
    real = git(tmp_path, "--exec-path").stdout.decode().strip() + "/git"
    folder = tmp_path / "broken"
    folder.mkdir()
    (folder / "stderr").write_bytes(stderr)
    (folder / "git").write_text(
        "#!/bin/bash\n"
        f"if [[ $1 == {command} ]]; then\n"
        f"  cat '{folder}/stderr' >&2\n"
        f"  exit {code}\n"
        "fi\n"
        f'exec {real} "$@"\n'
    )
    (folder / "git").chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}:{os.environ['PATH']}")


def test_grep_configuration_cannot_break_an_exemption(repo):
    on_base(repo, {"base.txt": b"/home/user/project\n"})
    for key in ("grep.lineNumber", "grep.column"):
        git(repo, "config", key, "true")
    git(repo, "config", "color.ui", "always")
    (repo / "src/a.ts").write_text("cd /home/user/project\n")
    sha = commit(repo, "same path")
    assert range_check(repo) == (
        0,
        f'exempt (in upstream/main): {sha} src/a.ts:1 has a private path: "/home/"\n'
        "upstream check passed: 1 commits, 0 text files\n",
        "",
    )


@pytest.mark.parametrize(
    "base, token",
    [
        # A pattern character in the token is plain text.
        (b"/home/a*b\n", "/home/a*b"),
        # A token that starts with a dash isn't an option.
        (b"--dir=/home/user\n", "--dir=/home/user"),
        # Bytes that aren't UTF-8 beside the token don't stop the check.
        (b"\xff /home/user\n", "/home/user"),
    ],
)
def test_unusual_base_tokens_are_exempt(repo, base, token):
    on_base(repo, {"base.txt": base})
    (repo / "src/a.ts").write_text(f"{token}\n")
    sha = commit(repo, "same token")
    assert range_check(repo) == (
        0,
        f'exempt (in upstream/main): {sha} src/a.ts:1 has a private path: "/home/"\n'
        "upstream check passed: 1 commits, 0 text files\n",
        "",
    )


def test_a_file_named_like_the_base_does_not_stop_the_exemption(repo):
    on_base(repo, {"base.txt": b"/home/user\n"})
    (repo / "upstream").mkdir()
    (repo / "upstream/main").write_text("clean\n")
    (repo / "src/a.ts").write_text("/home/user\n")
    sha = commit(repo, "same name as the base")
    assert range_check(repo) == (
        0,
        f'exempt (in upstream/main): {sha} src/a.ts:1 has a private path: "/home/"\n'
        "upstream check passed: 1 commits, 0 text files\n",
        "",
    )


def test_a_token_only_in_a_binary_base_file_is_not_exempt(repo):
    # git grep would name the matching binary file, and that name is the token.
    token = "upstream/main:Documents/a.bin"
    on_base(repo, {"Documents/a.bin": b"\0" + token.encode() + b"\n"})
    (repo / "src/a.ts").write_text(f"{token}\n")
    sha = commit(repo, "name the binary file")
    assert range_check(repo) == (
        1,
        failed([f'{sha} src/a.ts:1 has a private path: "Documents/"'], added=True),
        "",
    )


def test_hostname_and_private_address_in_the_base_are_exempt(repo):
    text = b"ssh vaultserv\nping 10.0.0.1\n"
    on_base(repo, {"base.txt": text})
    (repo / "src/a.ts").write_bytes(text)
    sha = commit(repo, "same hosts")
    assert range_check(repo) == (
        0,
        f'exempt (in upstream/main): {sha} src/a.ts:1 has a hostname: "vaultserv"\n'
        f'exempt (in upstream/main): {sha} src/a.ts:2 has a private address: "10.0.0.1"\n'
        "upstream check passed: 1 commits, 0 text files\n",
        "",
    )


def test_two_kinds_at_one_place_are_listed_in_kind_order(repo):
    sha = commit(repo, "First\n\nask vaultserv@operations")
    assert range_check(repo) == (
        1,
        failed(
            [
                f'{sha} message:3 has a seat address: "vaultserv@operations"',
                f'{sha} message:3 has a hostname: "vaultserv"',
            ],
            2,
        ),
        "",
    )


def test_root_commit_is_read(repo):
    git(repo, "switch", "-q", "--orphan", "fresh")
    (repo / "a.txt").write_text("/home/someone\n")
    (repo / "b.png").write_bytes(b"\0binary")
    sha = commit(repo, "root")
    assert result(repo, "--base", "upstream/main", "--range", "HEAD") == (
        1,
        failed(
            [
                f'{sha} a.txt:1 has a private path: "/home/"',
                f"{sha} b.png is binary and can't be checked",
            ],
            2,
            added=True,
        ),
        "",
    )


def test_binary_file_beside_a_rename_is_named(repo):
    on_base(repo, {"a.txt": b"one\ntwo\nthree\n", "m.png": b"\0old"})
    git(repo, "mv", "a.txt", "z.txt")
    (repo / "m.png").write_bytes(b"\0new")
    sha = commit(repo, "rename and redraw")
    assert range_check(repo) == (
        1,
        failed([f"{sha} m.png is binary and can't be checked"]),
        "",
    )


def test_renamed_path_between_other_files_is_checked(repo):
    on_base(repo, {"old.txt": b"one\ntwo\nthree\n"})
    (repo / "a.txt").write_text("clean\n")
    git(repo, "mv", "old.txt", "lockbox.txt")
    (repo / "z.txt").write_text("/home/someone\n")
    sha = commit(repo, "rename")
    assert range_check(repo) == (
        1,
        failed(
            [
                f'{sha} path lockbox.txt has a private path: "lockbox"',
                f'{sha} z.txt:1 has a private path: "/home/"',
            ],
            2,
            added=True,
        ),
        "",
    )


def test_blank_line_setting_keeps_line_numbers_right(repo):
    git(repo, "config", "diff.suppressBlankEmpty", "true")
    on_base(repo, {"a.txt": b"one\n\nthree\n"})
    (repo / "a.txt").write_text("one\n\nthree\n/home/someone\n")
    sha = commit(repo, "fourth line")
    assert range_check(repo) == (
        1,
        failed([f'{sha} a.txt:4 has a private path: "/home/"'], added=True),
        "",
    )


def test_every_problem_in_one_commit_is_counted(repo):
    (repo / "a.png").write_bytes(b"\0one")
    (repo / "b.png").write_bytes(b"\0two")
    (repo / "c.txt").write_bytes(b"\xff\n\xfe\n")
    (repo / os.fsdecode(b"d\xff.txt")).write_text("clean\n")
    (repo / "lockbox.txt").write_text("clean\n")
    sha = commit(repo, "Thanks Mark", author="Someone <a@example.com>")
    assert range_check(repo) == (
        1,
        failed(
            [
                f'{sha} author is "Someone <a@example.com>", not "{AUTHOR}"',
                f'{sha} committer is "Someone <a@example.com>", not "{AUTHOR}"',
                f'{sha} message:1 has a personal name: "Mark"',
                f"{sha} a.png is binary and can't be checked",
                f"{sha} b.png is binary and can't be checked",
                f"{sha} c.txt:1 is not valid UTF-8",
                f"{sha} c.txt:2 is not valid UTF-8",
                f"{sha} path d\\xff.txt is not valid UTF-8",
                f'{sha} path lockbox.txt has a private path: "lockbox"',
            ],
            9,
            identity=True,
        ),
        "",
    )


def test_wrong_identity_and_unreadable_message_are_both_counted(repo):
    sha = commit_object(
        repo, author=b"Jos\xe9 <jose@example.com>", message=b"caf\xe9\n"
    )
    assert one_commit(repo, sha) == (
        1,
        failed(
            [
                f'{sha} author is "Jos\\xe9 <jose@example.com>", not "{AUTHOR}"',
                f"{sha} message is not valid UTF-8",
            ],
            2,
            identity=True,
        ),
        "",
    )


def test_message_in_another_encoding_is_refused_once(repo):
    sha = commit_object(repo, extra=b"encoding ISO-8859-1\n", message=b"caf\xe9\n")
    assert one_commit(repo, sha) == (
        1,
        failed([f"{sha} has encoding ISO-8859-1; only UTF-8 can be checked"]),
        "",
    )


def test_headers_after_a_folded_header_are_read(repo):
    sha = commit_object(repo, extra=b"gpgsig abc\n def\nx-note foo\n")
    assert one_commit(repo, sha) == (
        1,
        failed(
            [
                f"{sha} has a header the check doesn't read: gpgsig",
                f"{sha} has a header the check doesn't read: x-note",
            ],
            2,
        ),
        "",
    )


def test_added_line_hint_survives_a_clean_line_after_it(repo):
    (repo / "src/a.ts").write_text("cd /home/someone\nclean\n")
    sha = commit(repo, "two lines")
    assert range_check(repo) == (
        1,
        failed([f'{sha} src/a.ts:1 has a private path: "/home/"'], added=True),
        "",
    )


@pytest.mark.parametrize(
    "stderr, message",
    [
        (b"", "git rev-list --reverse upstream/main..HEAD exited 1"),
        (b"fatal: bad \xff name\nhint: look again\n", "fatal: bad \\xff name"),
    ],
)
def test_failed_git_command_is_exit_two(repo, tmp_path, monkeypatch, stderr, message):
    commit(repo, "clean")
    broken_git(tmp_path, monkeypatch, "rev-list", 1, stderr)
    assert range_check(repo) == (2, "", f"{message}\n")


def test_failed_grep_is_exit_two(repo, tmp_path, monkeypatch):
    (repo / "src/a.ts").write_text("cd /home/someone\n")
    commit(repo, "path")
    broken_git(tmp_path, monkeypatch, "grep", 128, b"fatal: grep broke\n")
    assert range_check(repo) == (2, "", "fatal: grep broke\n")


def test_current_branch_name_is_checked(repo):
    git(repo, "switch", "-q", "-c", "sh4i_yurei-fix")
    commit(repo, "clean")
    assert range_check(repo) == (
        1,
        failed(['branch has a private path: "sh4i_yurei"']),
        "",
    )
    # Only the branch's own name counts, not the refs/heads/ in front of it.
    git(repo, "switch", "-q", "-c", "home/fix")
    assert range_check(repo) == (
        0,
        "upstream check passed: 1 commits, 0 text files\n",
        "",
    )


@pytest.mark.parametrize(
    "wrong, right, hinted", [(1, 1, False), (2, 1, True)], ids=["half", "most"]
)
def test_identity_hint_needs_more_than_half(repo, wrong, right, hinted):
    lines = []
    for _ in range(wrong):
        sha = commit(repo, "theirs", author="Someone <a@example.com>")
        lines += [
            f'{sha} {key} is "Someone <a@example.com>", not "{AUTHOR}"'
            for key in ("author", "committer")
        ]
    for _ in range(right):
        commit(repo, "ours")
    assert range_check(repo) == (
        1,
        failed(lines, 2 * wrong, wrong + right, identity=hinted),
        "",
    )


def test_pre_push_reads_every_line(repo):
    commit(repo, "clean")
    sha, zero = head(repo), b"0" * 40
    assert pre_push(
        repo,
        b"",
        b"refs/tags/v1 " + sha + b" refs/tags/v1 " + zero,
        b"refs/tags/v2 " + sha + b" refs/tags/\xff " + zero,
    ) == (
        1,
        failed(
            [
                "refs/tags/v1 is not a branch; only branches are pushed upstream",
                "refs/tags/\\xff is not a branch; only branches are pushed upstream",
            ],
            2,
            0,
        ),
        "",
    )


def test_pre_push_reads_new_commits_after_shared_ones(repo):
    commit(repo, "shared")
    first = head(repo)
    (repo / "src/a.ts").write_text("cd /home/someone\n")
    sha = commit(repo, "leak")
    zero = b"0" * 40
    assert pre_push(
        repo,
        b"refs/heads/a " + first + b" refs/heads/a " + zero,
        b"refs/heads/b " + head(repo) + b" refs/heads/b " + zero,
    ) == (
        1,
        failed(
            [f'{sha} src/a.ts:1 has a private path: "/home/"'], commits=2, added=True
        ),
        "",
    )


def test_pre_push_input_errors_say_what_is_wrong(repo):
    assert pre_push(repo, b"bad line") == (
        2,
        "",
        "check-upstream: invalid pre-push line\n",
    )
    blob = git(repo, "hash-object", "-w", "--stdin", input=b"clean").stdout.strip()
    line = b"refs/heads/work " + blob + b" refs/heads/work " + b"0" * 40
    assert pre_push(repo, line) == (2, "", f"{blob.decode()} is not a commit\n")


@pytest.mark.parametrize(
    "args, message",
    [
        ((), "one of --range, --pre-push or --text is required"),
        (("--range", "HEAD"), "--base is required with --range or --pre-push"),
        (("--pre-push",), "--base is required with --range or --pre-push"),
    ],
)
def test_usage_errors_name_the_missing_option(repo, args, message):
    code, out, err = result(repo, *args)
    assert (code, out) == (2, "")
    assert err.endswith(f" error: {message}\n")


def upstream_moves(repo, files, message="upstream change"):
    """Commit files on upstream's main, then go back to the work branch."""
    git(repo, "switch", "-q", "main")
    for name, content in files.items():
        (repo / name).write_bytes(content)
    commit(repo, message, author="Someone Else <else@example.com>")
    git(repo, "update-ref", "refs/remotes/upstream/main", "HEAD")
    git(repo, "switch", "-q", "work")


@pytest.fixture
def both_changed(repo):
    """Upstream and the work branch changed the same line and one file each."""
    (repo / "src/poll.ts").write_bytes(b"ours\n")
    (repo / "src/ours.ts").write_bytes(b"ours\n")
    commit(repo, "our change")
    upstream_moves(repo, {"src/poll.ts": b"theirs\n", "src/theirs.ts": b"theirs\n"})
    return repo


def test_merge_of_upstreams_main_passes(both_changed):
    merge(both_changed, "main", files={"src/poll.ts": b"ours and theirs\n"})
    assert range_check(both_changed) == (
        0,
        "upstream check passed: 2 commits, 0 text files\n",
        "",
    )


def test_merge_of_an_older_upstream_commit_passes(both_changed):
    git(both_changed, "branch", "older", "main")
    upstream_moves(both_changed, {"src/later.ts": b"later\n"})
    merge(both_changed, "older", files={"src/poll.ts": b"both\n"})
    assert range_check(both_changed)[0] == 0


def test_merge_of_a_newer_main_than_the_base_is_refused(both_changed):
    git(both_changed, "update-ref", "refs/remotes/upstream/main", "main^")
    sha = merge(both_changed, "main", files={"src/poll.ts": b"both\n"})
    code, out, _ = range_check(both_changed)
    assert code == 1
    assert f"{sha} is a merge commit; rebase onto upstream/main instead" in out


def test_merge_with_upstreams_main_as_the_first_parent_is_refused(both_changed):
    git(both_changed, "switch", "-q", "--detach", "main")
    sha = merge(both_changed, "work", files={"src/poll.ts": b"both\n"})
    assert range_check(both_changed) == (1, merge_refused(sha, 2), "")


def test_merge_of_three_parents_is_refused(repo):
    commit(repo, "our change")
    for name in ("one", "two"):
        git(repo, "switch", "-q", "-c", name, "upstream/main")
        (repo / f"src/{name}.ts").write_bytes(b"clean\n")
        commit(repo, name)
        git(repo, "switch", "-q", "main")
        git(repo, *PERSON, "merge", "-q", "--no-edit", name)
        git(repo, "switch", "-q", "work")
    git(repo, "update-ref", "refs/remotes/upstream/main", "main")
    sha = merge(repo, "one", "two")
    assert range_check(repo) == (1, merge_refused(sha, 2), "")


def test_lines_only_the_merge_has_are_checked(both_changed):
    (both_changed / "src/poll.ts").write_bytes(b"1\n2\nours\n")
    commit(both_changed, "more of ours")
    sha = merge(
        both_changed,
        "main",
        files={"src/poll.ts": b"1\n2\nours\ntheirs\nask Mark\n+Mark\n"},
    )
    assert range_check(both_changed) == (
        1,
        failed(
            [
                f'{sha} src/poll.ts:5 has a personal name: "Mark"',
                f'{sha} src/poll.ts:6 has a personal name: "Mark"',
            ],
            2,
            commits=3,
            added=True,
        ),
        "",
    )


def test_a_line_from_upstream_is_not_reported_as_ours(repo):
    (repo / "src/poll.ts").write_bytes(b"ours\nold\n")
    commit(repo, "our change")
    upstream_moves(repo, {"src/poll.ts": b"old\nthanks to Mark\n"})
    merge(repo, "main", files={"src/poll.ts": b"ours\nold\nthanks to Mark\n"})
    assert range_check(repo) == (
        0,
        "upstream check passed: 2 commits, 0 text files\n",
        "",
    )


def test_our_line_is_reported_by_its_own_commit_and_not_by_the_merge(repo):
    (repo / "src/poll.ts").write_bytes(b"for Mark\nold\n")
    sha = commit(repo, "our change")
    upstream_moves(repo, {"src/poll.ts": b"old\ntheirs\n"})
    merge(repo, "main", files={"src/poll.ts": b"for Mark\nold\ntheirs\n"})
    assert range_check(repo) == (
        1,
        failed(
            [f'{sha} src/poll.ts:1 has a personal name: "Mark"'], commits=2, added=True
        ),
        "",
    )


def test_line_numbers_in_a_later_part_of_a_merged_file(repo):
    lines = [b"%d\n" % number for number in range(1, 21)]
    # Git repeats this line after the @@ of the next part.
    lines[11] = b"function f() { // +7 @@ x\n"
    (repo / "src/long.ts").write_bytes(b"".join(lines))
    git(repo, "switch", "-q", "main")
    commit(repo, "long file")
    git(repo, "update-ref", "refs/remotes/upstream/main", "HEAD")
    git(repo, "switch", "-q", "work")
    git(repo, "reset", "-q", "--hard", "main")
    ours, theirs = lines.copy(), lines.copy()
    ours[1], theirs[1] = b"ours\n", b"theirs\n"
    ours[14:16], theirs[14] = [b"ours\n"], b"theirs\n"
    (repo / "src/long.ts").write_bytes(b"".join(ours))
    commit(repo, "our change")
    upstream_moves(repo, {"src/long.ts": b"".join(theirs)})
    merged = lines.copy()
    merged[1:2] = [b"both\n", b"ours\n", b"theirs\n"]
    merged[18] = b"Mark\n"
    sha = merge(repo, "main", files={"src/long.ts": b"".join(merged)})
    assert range_check(repo) == (
        1,
        failed(
            [f'{sha} src/long.ts:19 has a personal name: "Mark"'], commits=2, added=True
        ),
        "",
    )


def test_only_a_path_that_is_new_to_both_sides_is_checked(both_changed):
    upstream_moves(both_changed, {"src/sh4i_yurei-theirs.ts": b"1\n"})
    sha = merge(
        both_changed,
        "main",
        files={
            "src/poll.ts": b"both\n",
            "src/sh4i_yurei-theirs.ts": b"2\n",
            "src/sh4i_yurei-new.ts": b"clean\n",
        },
    )
    assert range_check(both_changed) == (
        1,
        failed(
            [
                f'{sha} path src/sh4i_yurei-new.ts has a private path: "sh4i_yurei"',
            ],
            commits=2,
        ),
        "",
    )


def test_binary_file_is_refused_only_when_it_differs_from_both_sides(repo):
    (repo / "ours.png").write_bytes(b"\0ours")
    ours = commit(repo, "our image")
    upstream_moves(repo, {"theirs.png": b"\0theirs"})
    merge(repo, "main")
    refusal = f"{ours} ours.png is binary and can't be checked"
    assert range_check(repo) == (1, failed([refusal], commits=2), "")
    git(repo, "reset", "-q", "--hard", ours)
    sha = merge(repo, "main", files={"theirs.png": b"\0changed"})
    assert range_check(repo) == (
        1,
        failed(
            [refusal, f"{sha} theirs.png is binary and can't be checked"], 2, commits=2
        ),
        "",
    )


@pytest.mark.parametrize("binary_side", ["ours", "upstream"])
def test_lines_are_checked_when_the_file_is_binary_on_one_side(repo, binary_side):
    old, new = b"\0old\n", b"text\n"
    if binary_side == "upstream":
        old, new = new, old
    git(repo, "switch", "-q", "main")
    (repo / "data").write_bytes(old)
    commit(repo, "data")
    git(repo, "update-ref", "refs/remotes/upstream/main", "HEAD")
    git(repo, "switch", "-q", "work")
    git(repo, "reset", "-q", "--hard", "main")
    commit(repo, "our change")
    upstream_moves(repo, {"data": new})
    sha = merge(repo, "main", files={"data": b"text\nfor Mark\n"})
    assert range_check(repo) == (
        1,
        failed([f'{sha} data:2 has a personal name: "Mark"'], commits=2, added=True),
        "",
    )


def test_a_file_we_renamed_is_compared_with_upstreams_old_one(repo):
    lines = b"".join(b"%d\n" % number for number in range(1, 21))
    git(repo, "switch", "-q", "main")
    (repo / "src/old.ts").write_bytes(lines)
    commit(repo, "long file")
    git(repo, "update-ref", "refs/remotes/upstream/main", "HEAD")
    git(repo, "switch", "-q", "work")
    git(repo, "reset", "-q", "--hard", "main")
    git(repo, "mv", "src/old.ts", "src/new.ts")
    commit(repo, "rename it")
    upstream_moves(repo, {"src/old.ts": lines + b"thanks to Mark\n"})
    merge(repo, "main")
    assert (repo / "src/new.ts").read_bytes() == lines + b"thanks to Mark\n"
    assert range_check(repo) == (
        0,
        "upstream check passed: 2 commits, 0 text files\n",
        "",
    )


def test_a_link_that_only_the_merge_has_is_checked(both_changed):
    git(both_changed, *PERSON, "merge", "-q", "--no-commit", "main", check=False)
    (both_changed / "src/poll.ts").unlink()
    (both_changed / "src/poll.ts").symlink_to("Mark")
    sha = commit(both_changed, "Merge main")
    assert range_check(both_changed) == (
        1,
        failed(
            [f'{sha} src/poll.ts:1 has a personal name: "Mark"'], commits=2, added=True
        ),
        "",
    )


def test_a_file_that_upstream_made_a_link_passes(repo):
    (repo / "src/ours.ts").write_bytes(b"ours\n")
    commit(repo, "our change")
    git(repo, "switch", "-q", "main")
    (repo / "src/poll.ts").unlink()
    (repo / "src/poll.ts").symlink_to("Mark")
    upstream_moves(repo, {})
    sha = merge(repo, "main", files={"src/z.ts": b"Mark\n"})
    assert range_check(repo) == (
        1,
        failed(
            [f'{sha} src/z.ts:1 has a personal name: "Mark"'], commits=2, added=True
        ),
        "",
    )


def test_a_name_after_a_nul_byte_far_into_a_merged_file_is_found(both_changed):
    # Git calls a file binary only for a NUL byte in its first 8000 bytes.
    filler = b"".join(b"line %d of filler text here\n" % n for n in range(600))
    sha = merge(
        both_changed,
        "main",
        files={"src/poll.ts": b"both\n", "src/big.ts": filler + b"ok\0 for Mark\n"},
    )
    assert range_check(both_changed) == (
        1,
        failed(
            [f'{sha} src/big.ts:601 has a personal name: "Mark"'], commits=2, added=True
        ),
        "",
    )


@pytest.mark.parametrize("missing", ["--raw", "--numstat", "-U0"])
def test_a_merges_file_list_that_does_not_fit_its_patch_is_exit_two(
    both_changed, tmp_path, monkeypatch, missing
):
    sha = merge(both_changed, "main", files={"src/poll.ts": b"both\n"})
    second = git(both_changed, "rev-parse", "main").stdout.decode().strip()
    real = git(both_changed, "--exec-path").stdout.decode().strip() + "/git"
    stand_in = tmp_path / "bin"
    stand_in.mkdir()
    (stand_in / "git").write_text(
        "#!/bin/bash\n"
        f'if [[ $1 == diff-tree && " $* " == *" {missing} "*{second}* ]]; then exit; fi\n'
        f'exec {real} "$@"\n'
    )
    (stand_in / "git").chmod(0o755)
    monkeypatch.setenv("PATH", f"{stand_in}:{os.environ['PATH']}")
    assert range_check(both_changed) == (
        2,
        "",
        f"{sha}: diff sections don't match the file list\n",
    )


def test_message_and_identity_of_an_accepted_merge_are_checked(both_changed):
    sha = merge(
        both_changed,
        "main",
        files={"src/poll.ts": b"both\n"},
        author="Mark T <mark@example.com>",
        message="Merge main for Mark",
    )
    code, out, _ = range_check(both_changed)
    assert code == 1
    assert out.splitlines()[:3] == [
        f'{sha} author is "Mark T <mark@example.com>", not "{AUTHOR}"',
        f'{sha} committer is "Mark T <mark@example.com>", not "{AUTHOR}"',
        f'{sha} message:1 has a personal name: "Mark"',
    ]


def test_a_push_with_a_merge_of_upstreams_main_passes(both_changed):
    merge(both_changed, "main", files={"src/poll.ts": b"both\n"})
    line = b"refs/heads/work " + head(both_changed) + b" refs/heads/work " + b"0" * 40
    assert pre_push(both_changed, line)[0] == 0
