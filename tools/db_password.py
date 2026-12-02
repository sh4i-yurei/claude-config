#!/usr/bin/python3
"""Create a database password and store its SCRAM verifier separately."""

import argparse
import base64
import hashlib
import hmac
import secrets
import sys

import secret_store

OPENBAO_ADDR = "https://openbao.tail4cf2f3.ts.net"


def scram_verifier(password: str, salt: bytes, iterations: int = 4096) -> str:
    salted = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    client_key = hmac.new(salted, b"Client Key", hashlib.sha256).digest()
    stored_key = hashlib.sha256(client_key).digest()
    server_key = hmac.new(salted, b"Server Key", hashlib.sha256).digest()
    encoded = lambda value: base64.b64encode(value).decode()
    return f"SCRAM-SHA-256${iterations}:{encoded(salt)}${encoded(stored_key)}:{encoded(server_key)}"


def _parser():
    parser = argparse.ArgumentParser(prog="db-password")
    parser.add_argument(
        "--to",
        required=True,
        metavar="DEST",
        help="openbao:PATH[#KEY], where the new password goes",
    )
    parser.add_argument(
        "--verifier-to",
        required=True,
        metavar="DEST",
        help="vaultwarden:ITEM#FIELD, the hidden field where the password's SCRAM-SHA-256 verifier goes",
    )
    parser.add_argument(
        "--replace",
        action="store_true",
        help="Replace different existing values. OpenBao keeps the old version; Vaultwarden keeps a replaced hidden field in the item's password history.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Check both stores and print what each would do, without making a password or writing anything.",
    )
    return parser


def _error(message):
    print(f"db-password: {message}", file=sys.stderr)


def _has_value(value):
    return value is not None and value != ""


def _recovery():
    _error(
        "OpenBao holds the new password and Vaultwarden doesn't hold its verifier. "
        "PostgreSQL hasn't been given the new verifier, so nothing running is affected. "
        "Rerun with --replace to finish."
    )


def _readback_error(destination):
    _error(
        f"OpenBao's read-back of {destination} doesn't match what was written; "
        "Vaultwarden was not written. PostgreSQL hasn't been given the new verifier, "
        "so nothing running is affected. Rerun with --replace to finish."
    )


def _refused_error(destination):
    _error(
        f"OpenBao refused the write of {destination}; neither store was written. "
        "PostgreSQL hasn't been given the new verifier, so nothing running is affected. "
        "Rerun with --replace to finish."
    )


def _run_signed_in(
    token, field_check, path, key, ob_destination, field, vw_destination, options
):
    try:
        entry_check = secret_store.check_entry(OPENBAO_ADDR, token, path, key)
    except secret_store.BaoError as error:
        _error(error)
        return 1, False
    if _has_value(entry_check.current) and not options.replace:
        _error(f"{ob_destination} holds a different value; use --replace to rotate it")
        return 1, False
    if options.dry_run:
        ob_action = (
            "would replace a different value"
            if _has_value(entry_check.current)
            else "would set an empty key"
            if entry_check.current == ""
            else "would write a new key"
        )
        vw_action = (
            "would replace a different value"
            if _has_value(field_check.current)
            else "would add a hidden field"
            if field_check.kind == "new"
            else "would set an empty field"
        )
        print(f"dry run: {ob_destination}: {ob_action}")
        print(f"dry run: {vw_destination}: {vw_action}")
        return 0, False

    password = secrets.token_urlsafe(32)
    verifier = scram_verifier(password, secrets.token_bytes(16))
    try:
        secret_store.write_entry(OPENBAO_ADDR, token, path, key, password, entry_check)
    except secret_store.CasMismatchError:
        _error(f"{ob_destination} changed while writing; nothing written")
        _refused_error(ob_destination)
        return 1, False
    except secret_store.BaoError as error:
        if error.status is not None:
            print(f"{ob_destination}: write {error.status}")
            _refused_error(ob_destination)
        else:
            _error(f"{ob_destination}: {error}")
            _readback_error(ob_destination)
        return 1, False

    try:
        read_back = secret_store.check_entry(OPENBAO_ADDR, token, path, key)
    except secret_store.BaoError as error:
        _error(f"{ob_destination}: {error}")
        _readback_error(ob_destination)
        return 1, False
    matches = read_back.current == password
    print(
        f"{ob_destination}: write 200, read back {read_back.status}, matches {matches}, length {len(password)}, version {read_back.version}"
    )
    if not matches:
        _readback_error(ob_destination)
        return 1, False

    try:
        status = secret_store.write_field(field_check, field, verifier)
    except secret_store.StaleItemError:
        _error(f"{vw_destination} changed while writing; nothing written")
        _recovery()
        return 1, False
    except secret_store.VaultItemError as error:
        _error(error)
        _recovery()
        return 1, False
    if status != 0:
        print(f"{vw_destination}: write {status}")
        _recovery()
        return 1, False
    try:
        field_matches = secret_store.read_back_field(field_check, field, verifier)
    except secret_store.VaultItemError as error:
        print(f"{vw_destination}: write 0")
        _error(error)
        _recovery()
        return 1, False
    print(
        f"{vw_destination}: write 0, read back 0, matches {field_matches}, length {len(verifier)}"
    )
    if not field_matches:
        _recovery()
        return 1, False
    return 0, True


def main(argv=None):
    try:
        options = _parser().parse_args(argv)
    except SystemExit as error:
        return error.code
    if not options.to.startswith("openbao:"):
        _error("--to must be openbao:PATH[#KEY]")
        return 2
    try:
        path, key, ob_destination = secret_store.parse_destination(options.to, "--to")
    except secret_store.SourceError as error:
        _error(error)
        return 2
    if not options.verifier_to.startswith("vaultwarden:"):
        _error("--verifier-to must be vaultwarden:ITEM#FIELD")
        return 2
    try:
        item_name, field, vw_destination = secret_store.parse_destination(
            options.verifier_to, "--verifier-to"
        )
    except secret_store.SourceError as error:
        _error(error)
        return 2
    if field == "login.password":
        _error("--verifier-to must name a field, not login.password")
        return 2

    try:
        field_check = secret_store.check_field(item_name, field)
    except secret_store.VaultItemError as error:
        _error(error)
        return 1
    except secret_store.VaultTargetError as error:
        _error(f"{vw_destination}: {error}")
        return 1
    if (
        field_check.kind == "field"
        and field_check.item["fields"][field_check.index]["type"] != 1
    ):
        _error(f"{vw_destination} is not a hidden field")
        return 1
    if _has_value(field_check.current) and not options.replace:
        _error(f"{vw_destination} holds a different value; use --replace to rotate it")
        return 1

    try:
        token = secret_store.sign_in(OPENBAO_ADDR)
    except secret_store.VaultItemError as error:
        _error(error)
        return 1
    except secret_store.SignInError as error:
        if error.status is not None:
            print(f"login: {error.status}")
        _error(error)
        return 1
    except secret_store.BaoError as error:
        _error(error)
        return 1
    print("login: 200")
    result, both_stored = _run_signed_in(
        token, field_check, path, key, ob_destination, field, vw_destination, options
    )
    try:
        revoke_status = secret_store.revoke(OPENBAO_ADDR, token)
        print(f"revoke: {revoke_status}")
        revoke_failed = revoke_status != 204
    except secret_store.BaoError as error:
        _error(error)
        revoke_failed = True
    if revoke_failed:
        if both_stored:
            _error("both stores hold the new values; only the token revoke failed")
        return 1
    return result


if __name__ == "__main__":
    raise SystemExit(main())
