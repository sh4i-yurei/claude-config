#!/usr/bin/python3
"""Load one staged secret without displaying its value."""

import argparse
import os
from pathlib import Path
import sys
import tempfile
import secret_store
from secret_store import SourceError

OPENBAO_ADDR = "https://openbao.tail4cf2f3.ts.net"


def _vaultwarden(item_name, field, destination, value, options):
    try:
        check = secret_store.check_field(item_name, field)
        current, kind = check.current, check.kind
    except secret_store.VaultItemError as error:
        print(f"secret-load: {error}", file=sys.stderr)
        return 1
    except secret_store.VaultTargetError as error:
        print(f"secret-load: {destination}: {error}", file=sys.stderr)
        return 1
    if current not in (None, "") and current != value and not options.replace:
        print(
            f"secret-load: {destination} holds a different value; use --replace to rotate it",
            file=sys.stderr,
        )
        return 1
    if options.dry_run:
        action = (
            "already holds this value"
            if current == value
            else "would replace a different value"
            if current not in (None, "")
            else "would add a hidden field"
            if kind == "new"
            else "would set the login password"
            if kind == "login"
            else "would set an empty field"
        )
        print(f"dry run: {destination}: {action}, length {len(value)}")
        return 0
    if current == value:
        print(f"{destination}: already holds this value, length {len(value)}")
        return 0
    try:
        status = secret_store.write_field(check, field, value)
    except secret_store.StaleItemError:
        print(
            f"secret-load: {destination} changed while loading; nothing written",
            file=sys.stderr,
        )
        return 1
    except secret_store.VaultItemError as error:
        print(f"secret-load: {error}", file=sys.stderr)
        return 1
    if status != 0:
        print(f"{destination}: write {status}")
        return 1
    try:
        matches = secret_store.read_back_field(check, field, value)
    except secret_store.VaultItemError as error:
        print(f"{destination}: write 0")
        print(f"secret-load: {error}", file=sys.stderr)
        return 1
    print(
        f"{destination}: write 0, read back 0, matches {matches}, length {len(value)}"
    )
    return 0 if matches else 1


def _parser():
    parser = argparse.ArgumentParser(prog="secret-load")
    parser.add_argument("--from", dest="source", required=True, metavar="FILE")
    parser.add_argument("--label", metavar="LABEL")
    parser.add_argument(
        "--to",
        required=True,
        metavar="DEST",
        help="openbao:PATH[#KEY] or vaultwarden:ITEM#FIELD",
    )
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--replace",
        action="store_true",
        help="Replace a different existing value. OpenBao keeps the old version; Vaultwarden keeps a replaced login password or hidden field in the item's password history, but not a replaced text field.",
    )
    parser.add_argument(
        "--remove-source",
        action="store_true",
        help="After a verified match, remove the label's line, or the whole file. Removal does not scrub the old data from a btrfs disk.",
    )
    return parser


def _source(filename, label):
    try:
        original = Path(filename).read_bytes()
    except OSError as error:
        raise SourceError(f"cannot read {filename}: {error.strerror}") from error
    try:
        content = original.decode("utf-8")
    except UnicodeDecodeError as error:
        raise SourceError(
            f"cannot read {filename}: source is not UTF-8 text"
        ) from error
    if label is None:
        value = content.removesuffix("\r\n").removesuffix("\n")
        if not value:
            raise SourceError(f"{filename} is empty")
        return value, original, None
    matches = []
    for number, raw_line in enumerate(original.splitlines(), 1):
        line = raw_line.decode("utf-8")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        positions = [
            position for position in (line.find("="), line.find(":")) if position >= 0
        ]
        if not positions:
            raise SourceError(
                f'line {number} of {filename} is not "label = value" or "label: value" (length {len(line)})'
            )
        position = min(positions)
        name = line[:position].strip()
        value = line[position + 1 :].strip()
        if not name or not value or any(character.isspace() for character in value):
            raise SourceError(
                f'line {number} of {filename} is not "label = value" or "label: value" (length {len(line)})'
            )
        if name == label:
            matches.append((number, value))
    if not matches:
        raise SourceError(f'no line labelled "{label}" in {filename}')
    if len(matches) > 1:
        numbers = " and ".join(str(number) for number, _ in matches)
        raise SourceError(f'"{label}" is on lines {numbers} of {filename}')
    return matches[0][1], original, matches[0][0]


def _remove_source(filename, original, line_number):
    source = Path(filename)
    if source.read_bytes() != original:
        raise OSError("source changed while loading")
    if line_number is None:
        source.unlink()
        print(f"deleted {filename}")
        return
    remaining = b"".join(
        line
        for index, line in enumerate(original.splitlines(keepends=True), 1)
        if index != line_number
    )
    if all(
        not line.strip() or line.lstrip().startswith(b"#")
        for line in remaining.splitlines()
    ):
        source.unlink()
        print(f"deleted {filename}")
        return
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=source.parent, prefix=f".{source.name}.", delete=False
        ) as output:
            temporary = Path(output.name)
            output.write(remaining)
            output.flush()
            os.fchmod(output.fileno(), source.stat().st_mode & 0o7777)
        os.replace(temporary, source)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()
    print(f"removed line {line_number} of {filename}")


def main(argv=None):
    try:
        options = _parser().parse_args(argv)
    except SystemExit as error:
        return error.code
    try:
        value, original, line_number = _source(options.source, options.label)
        path, key, destination = secret_store.parse_destination(options.to, "--to")
    except SourceError as error:
        print(f"secret-load: {error}", file=sys.stderr)
        return 2
    if options.to.startswith("vaultwarden:"):
        result = _vaultwarden(path, key, destination, value, options)
        if result == 0 and options.remove_source:
            if options.dry_run:
                action = (
                    f"would remove line {line_number} of {options.source}"
                    if line_number is not None
                    else f"would delete {options.source}"
                )
                print(f"dry run: {action}")
            else:
                try:
                    _remove_source(options.source, original, line_number)
                except OSError as error:
                    print(
                        f"secret-load: cannot remove {options.source}: {error.strerror or error}",
                        file=sys.stderr,
                    )
                    return 1
        return result
    try:
        token = secret_store.sign_in(OPENBAO_ADDR)
    except secret_store.VaultItemError as error:
        print(f"secret-load: {error}", file=sys.stderr)
        return 1
    except secret_store.SignInError as error:
        if error.status is not None:
            print(f"login: {error.status}")
        print(f"secret-load: {error}", file=sys.stderr)
        return 1
    except secret_store.BaoError as error:
        print(f"secret-load: {error}", file=sys.stderr)
        return 1
    print("login: 200")
    result = 1
    try:
        check = secret_store.check_entry(OPENBAO_ADDR, token, path, key)
        current = check.current
        if current is not None and current != value and not options.replace:
            print(
                f"secret-load: {destination} holds a different value; use --replace to rotate it",
                file=sys.stderr,
            )
        elif options.dry_run:
            action = (
                "already holds this value"
                if current == value
                else "would replace a different value"
                if current is not None
                else "would write a new key"
            )
            print(f"dry run: {destination}: {action}, length {len(value)}")
            result = 0
        elif current == value:
            print(f"{destination}: already holds this value, length {len(value)}")
            result = 0
        else:
            try:
                secret_store.write_entry(OPENBAO_ADDR, token, path, key, value, check)
            except secret_store.CasMismatchError:
                print(
                    f"secret-load: {destination} changed while loading; nothing written",
                    file=sys.stderr,
                )
            except secret_store.BaoError as error:
                if error.status is not None:
                    print(f"{destination}: write {error.status}")
                else:
                    raise
            else:
                read_back = secret_store.check_entry(OPENBAO_ADDR, token, path, key)
                matches = read_back.current == value
                print(
                    f"{destination}: write 200, read back {read_back.status}, matches {matches}, length {len(value)}, version {read_back.version}"
                )
                result = 0 if matches else 1
    except secret_store.BaoError as error:
        print(f"secret-load: {error}", file=sys.stderr)
    finally:
        try:
            revoke_status = secret_store.revoke(OPENBAO_ADDR, token)
            print(f"revoke: {revoke_status}")
            if revoke_status != 204:
                result = 1
        except secret_store.BaoError as error:
            print(f"secret-load: {error}", file=sys.stderr)
            result = 1
    if result == 0 and options.remove_source:
        if options.dry_run:
            action = (
                f"would remove line {line_number} of {options.source}"
                if line_number is not None
                else f"would delete {options.source}"
            )
            print(f"dry run: {action}")
        else:
            try:
                _remove_source(options.source, original, line_number)
            except OSError as error:
                print(
                    f"secret-load: cannot remove {options.source}: {error.strerror or error}",
                    file=sys.stderr,
                )
                return 1
    return result


if __name__ == "__main__":
    raise SystemExit(main())
