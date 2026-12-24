#!/usr/bin/python3
"""Commit named vault files without reading another session's staged files."""

import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile


# The vault search can't cut inside a line. It embeds each piece of a note with the note's
# path, and one piece over 2,048 tokens stops every search. A byte is never more than one
# token, so a line and a path that fit in this many bytes together always fit.
LINE_LIMIT = 2000


def _git(vault, *args, env=None, check=True, capture=True):
    return subprocess.run(
        ["git", *args],
        cwd=vault,
        env=env,
        check=check,
        text=True,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.PIPE if capture else None,
    )


def _error(message, status):
    print(message, file=sys.stderr)
    return status


def _arguments(argv):
    parser = argparse.ArgumentParser(
        prog="vault-commit", usage="vault-commit -m MESSAGE -- PATH [PATH...]"
    )
    parser.add_argument("-m", required=True, metavar="MESSAGE")
    if "--" not in argv:
        parser.parse_args(argv)
        parser.error("-- before PATH is required")
    boundary = argv.index("--")
    options = parser.parse_args(argv[:boundary])
    paths = argv[boundary + 1 :]
    if not paths:
        parser.error("at least one PATH is required")
    return options.m, paths


def _paths(vault, names, old):
    relative = []
    for name in names:
        path = Path(name)
        absolute = path if path.is_absolute() else Path.cwd() / path
        resolved = absolute.parent.resolve() / absolute.name
        try:
            rel = resolved.relative_to(vault)
        except ValueError:
            return None, f"not in the vault: {name}"
        if resolved.is_dir() and not resolved.is_symlink():
            return None, f"not a file: {name}"
        tracked = (
            _git(
                vault, "cat-file", "-e", f"{old}:{rel.as_posix()}", check=False
            ).returncode
            == 0
        )
        if not resolved.exists() and not resolved.is_symlink() and not tracked:
            return None, f"not found: {name}"
        if (
            not tracked
            and _git(
                vault, "check-ignore", "-q", "--", rel.as_posix(), check=False
            ).returncode
            == 0
        ):
            return None, f"ignored by the vault: {name}"
        relative.append(rel.as_posix())
    return relative, None


def _git_bytes(vault, *args, given=None, harmless=0):
    result = subprocess.run(
        ["git", *args], cwd=vault, input=given, stdout=subprocess.PIPE
    )
    if result.returncode != harmless:
        result.check_returncode()
    return result.stdout


def _unsearched(vault, names):
    """Return the names that Lumen, the vault search, skips."""
    command = ("check-ignore", "--no-index", "-z", "--stdin")
    excludes = f"core.excludesFile={vault / '.lumenignore'}"
    # Git exits 1 when it ignores none of them.
    ignored = _git_bytes(
        vault, "-c", excludes, *command, given=b"\0".join(names), harmless=1
    )
    return set(ignored.split(b"\0"))


def _long_lines(vault, old, new):
    """Name each over-long line that `new` adds to a note the vault search reads."""
    fields = iter(
        _git_bytes(vault, "diff-tree", "-r", "-M", "-z", old, new).split(b"\0")
    )
    changes = []
    for entry in fields:
        if entry:
            _, _, before, after, status = entry.split()
            source = next(fields)
            name = next(fields) if status.startswith(b"R") else source
            changes.append((before, source, after, name))
    names = {path for _, source, _, name in changes for path in (source, name)}
    unsearched = _unsearched(vault, names)

    def too_long(blob, name):
        absent = blob.count(b"0") == len(blob)
        if absent or not name.endswith(b".md") or name in unsearched:
            return []
        lines = _git_bytes(vault, "cat-file", "blob", blob).split(b"\n")
        return [
            (number, line)
            for number, line in enumerate(lines, 1)
            if len(line) + len(name) > LINE_LIMIT
        ]

    found = []
    for before, source, after, name in changes:
        known = {line for _, line in too_long(before, source)}
        for number, line in too_long(after, name):
            if line not in known:
                found.append(f"{os.fsdecode(name)}:{number}: {len(line)} bytes")
    return found


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    try:
        message, names = _arguments(argv)
    except SystemExit as error:
        return error.code

    vault_given = Path(
        os.environ.get("SECOND_BRAIN", "~/Documents/Second_Brain")
    ).expanduser()
    vault = vault_given.resolve()
    if not vault.is_dir():
        return _error(f"not a git repository: {vault_given}", 2)
    top = _git(vault, "rev-parse", "--show-toplevel", check=False)
    if top.returncode != 0 or Path(top.stdout.strip()).resolve() != vault:
        return _error(f"not a git repository: {vault_given}", 2)

    branch_result = _git(
        vault, "symbolic-ref", "--quiet", "--short", "HEAD", check=False
    )
    if branch_result.returncode:
        return _error("the vault is not on a branch", 2)
    branch = branch_result.stdout.strip()
    old = _git(vault, "rev-parse", "HEAD").stdout.strip()
    paths, error = _paths(vault, names, old)
    if error:
        return _error(error, 2)

    hook_path = _git(
        vault, "rev-parse", "--git-path", "hooks/pre-commit"
    ).stdout.strip()
    hook = Path(hook_path)
    if not hook.is_absolute():
        hook = vault / hook
    if not hook.is_file() or not os.access(hook, os.X_OK):
        return _error("the vault has no pre-commit hook: set core.hooksPath", 2)

    for _ in range(3):
        old = _git(vault, "rev-parse", "HEAD").stdout.strip()
        hook_run = _git(vault, "hook", "run", "pre-commit", check=False, capture=False)
        if hook_run.returncode:
            return _error("vault check failed; nothing committed", 1)
        with tempfile.TemporaryDirectory(prefix="vault-commit-") as folder:
            index = Path(folder) / "index"
            environment = os.environ.copy()
            environment["GIT_INDEX_FILE"] = str(index)
            _git(vault, "read-tree", old, env=environment)
            _git(vault, "add", "-A", "--", *paths, env=environment)
            tree = _git(vault, "write-tree", env=environment).stdout.strip()
            previous_tree = _git(vault, "rev-parse", f"{old}^{{tree}}").stdout.strip()
            if tree == previous_tree:
                print("nothing to commit in those paths")
                return 0
            long_lines = _long_lines(vault, old, tree)
            if long_lines:
                advice = (
                    f"a line and its file's path over {LINE_LIMIT} bytes together can "
                    "stop every vault search: break the line up; nothing committed"
                )
                return _error("\n".join([*long_lines, advice]), 1)
            new = _git(
                vault, "commit-tree", tree, "-p", old, "-m", message
            ).stdout.strip()
        moved = _git(vault, "update-ref", f"refs/heads/{branch}", new, old, check=False)
        if moved.returncode:
            continue

        short = _git(vault, "rev-parse", "--short", new).stdout.strip()
        reset = _git(vault, "reset", "-q", "--", *paths, check=False)
        push = _git(vault, "push", "-q", "origin", branch, check=False)
        if push.returncode:
            print(f"committed {short} locally; the push was refused", file=sys.stderr)
            print(push.stderr, end="", file=sys.stderr)
        if reset.returncode:
            print(reset.stderr, end="", file=sys.stderr)
            return _error(
                f"committed {short}, but resetting its paths in the shared index failed",
                1,
            )
        if push.returncode:
            return 1
        print(_git(vault, "log", "--oneline", "-1", new).stdout.strip())
        return 0
    return _error(f"{branch} kept moving; nothing committed", 1)


if __name__ == "__main__":
    sys.exit(main())
