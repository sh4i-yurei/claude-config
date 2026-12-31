"""Link Claude's configuration and merge the tracked user settings."""

import argparse
import copy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shlex
import shutil
import stat
import sys
import tempfile


PIECES = ("skills", "hooks", "rules", "roles")


def stamp():
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")


def words(command, home):
    return tuple(
        str(home) + word[1:] if word.startswith("~/") else word
        for word in shlex.split(command)
    )


def read_settings(path):
    if path.is_symlink():
        print(f"Refusing to merge into symlinked settings: {path}", file=sys.stderr)
        return None
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError):
        print(f"Refusing to merge into unreadable settings: {path}", file=sys.stderr)
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        data = None
    if not isinstance(data, dict):
        print(
            f"Refusing to merge into settings that are not a JSON object: {path}",
            file=sys.stderr,
        )
        return None
    hooks = data.get("hooks", {})
    if not isinstance(hooks, dict) or any(
        not isinstance(groups, list)
        or any(
            not isinstance(group, dict) or not isinstance(group.get("hooks"), list)
            for group in groups
        )
        for groups in hooks.values()
    ):
        print(
            f"Refusing to merge into settings whose hooks are not an object of lists of groups: {path}",
            file=sys.stderr,
        )
        return None
    if not isinstance(data.get("deniedMcpServers", []), list):
        print(
            f"Refusing to merge into settings whose deniedMcpServers is not a list: {path}",
            file=sys.stderr,
        )
        return None
    return data


def install_link(link, source):
    if link.is_symlink() and link.resolve() == source:
        print(f"OK: {link} -> {source}")
        return
    if link.exists() or link.is_symlink():
        backup = link.with_name(f"{link.name}.bak-{stamp()}")
        link.rename(backup)
        print(f"Backup: {backup}")
    link.symlink_to(source)
    print(f"Linked: {link} -> {source}")


def merged_settings(current, tracked, home):
    merged = copy.deepcopy(current)
    merged["attribution"] = copy.deepcopy(tracked["attribution"])
    if "hooks" not in merged:
        merged["hooks"] = {}
    hooks = merged["hooks"]
    owned = {
        event: {
            words(entry["command"], home)
            for group in groups
            for entry in group["hooks"]
        }
        for event, groups in tracked["hooks"].items()
    }
    for event in list(hooks):
        if event not in owned:
            continue
        kept_groups = []
        for group in hooks[event]:
            original = group["hooks"]
            kept = []
            for entry in original:
                command = entry.get("command") if isinstance(entry, dict) else None
                try:
                    is_owned = (
                        isinstance(command, str)
                        and words(command, home) in owned[event]
                    )
                except ValueError:
                    is_owned = False
                if not is_owned:
                    kept.append(entry)
            if kept or not original:
                group["hooks"] = kept
                kept_groups.append(group)
        if kept_groups or not hooks[event]:
            hooks[event] = kept_groups
        else:
            del hooks[event]
    for event, groups in tracked["hooks"].items():
        if event not in hooks:
            hooks[event] = []
        for group in groups:
            appended = copy.deepcopy(group)
            for entry in appended["hooks"]:
                entry["command"] = shlex.join(words(entry["command"], home))
            hooks[event].append(appended)
    merged["deniedMcpServers"] = copy.deepcopy(tracked["deniedMcpServers"])
    return merged


def write_settings(path, current, merged):
    if current == merged:
        print(f"OK: {path} already holds the tracked settings")
        return
    existed = path.exists()
    if existed:
        mode = stat.S_IMODE(path.stat().st_mode)
        backup = path.with_name(f"{path.name}.bak-{stamp()}")
        shutil.copy2(path, backup)
        print(f"Backup: {backup}")
    else:
        mode = 0o600
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    ) as stream:
        stream.write(json.dumps(merged, indent=2, ensure_ascii=False) + "\n")
        temporary = Path(stream.name)
    temporary.chmod(mode)
    os.replace(temporary, path)
    print(f"{'Updated' if existed else 'Created'}: {path}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=Path, default=None)
    try:
        args = parser.parse_args(argv)
    except SystemExit as error:
        return error.code
    home = (args.home if args.home is not None else Path.home()).expanduser().resolve()
    root = Path(__file__).resolve().parent.parent
    folder = home / ".claude"
    path = folder / "settings.json"
    current = read_settings(path)
    if current is None:
        return 1
    folder.mkdir(parents=True, exist_ok=True)
    for piece in PIECES:
        install_link(folder / piece, root / piece)
    tracked = json.loads((root / "user-settings.json").read_text(encoding="utf-8"))
    merged = merged_settings(current, tracked, home)
    write_settings(path, current, merged)
    for entry in current.get("deniedMcpServers", []):
        if entry not in tracked["deniedMcpServers"]:
            text = json.dumps(entry, ensure_ascii=False)
            print(f"Removed from deniedMcpServers: {text}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
