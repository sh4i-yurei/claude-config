"""The upstream check reads the objects a push would publish."""

import os
from pathlib import Path
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools/workflow/issue.py"
HOOKS = ROOT / "tools/workflow/upstream-hooks"
AUTHOR = "Mark Thompson <232996764+sh4i-yurei@users.noreply.github.com>"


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


def check(repo, *args, input=None):
    return subprocess.run(
        ["/usr/bin/python3", str(TOOL), "check-upstream", *args],
        cwd=repo,
        input=input,
        capture_output=True,
    )


def result(repo, *args, input=None):
    run = check(repo, *args, input=input)
    return run.returncode, run.stdout.decode(), run.stderr.decode()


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
        GIT_AUTHOR_NAME="Mark Thompson",
        GIT_AUTHOR_EMAIL="232996764+sh4i-yurei@users.noreply.github.com",
        GIT_COMMITTER_NAME="Mark Thompson",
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
        "user.name=Mark Thompson",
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
        "user.name=Mark Thompson",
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
    object_id = (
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
