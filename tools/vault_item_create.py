#!/usr/bin/python3
"""Create an empty login or note, or generate a Vaultwarden SSH key item."""

import argparse
import base64
import hashlib
import sys

import vault_item


def _parser():
    parser = argparse.ArgumentParser(prog="vault-item-create")
    parser.add_argument("name", metavar="NAME")
    parser.add_argument("--type", choices=("login", "note", "ssh-key"), default="login")
    parser.add_argument("--folder", metavar="FOLDER")
    return parser


def _empty_item(name, kind, folder_id):
    return {
        "organizationId": None,
        "collectionIds": None,
        "folderId": folder_id,
        "type": {"login": 1, "note": 2, "ssh-key": 5}[kind],
        "name": name,
        "notes": None,
        "favorite": False,
        "fields": [],
        "login": {"uris": [], "username": None, "password": None, "totp": None}
        if kind == "login"
        else None,
        "secureNote": {"type": 0} if kind == "note" else None,
        "card": None,
        "identity": None,
        "reprompt": 0,
    }


def _ssh_support():
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives.serialization import (
            Encoding,
            NoEncryption,
            PrivateFormat,
            PublicFormat,
            load_ssh_private_key,
            load_ssh_public_key,
        )
    except ImportError:
        raise vault_item.VaultItemError(
            "--type ssh-key needs the Python package cryptography"
        ) from None
    return (
        Ed25519PrivateKey,
        Encoding,
        NoEncryption,
        PrivateFormat,
        PublicFormat,
        load_ssh_public_key,
        load_ssh_private_key,
    )


def _generate_ssh_key(support):
    private_type, encoding, no_encryption, private_format, public_format, _, _ = support
    private = private_type.generate()
    private_text = private.private_bytes(
        encoding.PEM, private_format.OpenSSH, no_encryption()
    ).decode()
    public_text = (
        private.public_key()
        .public_bytes(encoding.OpenSSH, public_format.OpenSSH)
        .decode()
    )
    blob = base64.b64decode(public_text.split()[1])
    fingerprint = "SHA256:" + base64.b64encode(
        hashlib.sha256(blob).digest()
    ).decode().rstrip("=")
    return {
        "privateKey": private_text,
        "publicKey": public_text,
        "keyFingerprint": fingerprint,
    }


def _confirm_ssh_key(stored, created, support):
    if not isinstance(stored, dict):
        return False
    private_type, encoding, _, _, public_format, load_public, load_private = support
    try:
        created_public = load_public(created["publicKey"].encode())
        stored_public = load_public(stored["publicKey"].encode())
        stored_private = load_private(stored["privateKey"].encode(), None)
        if not isinstance(stored_private, private_type):
            return False
        raw_created = created_public.public_bytes(encoding.Raw, public_format.Raw)
        raw_stored = stored_public.public_bytes(encoding.Raw, public_format.Raw)
        raw_private_public = stored_private.public_key().public_bytes(
            encoding.Raw, public_format.Raw
        )
        return (
            raw_stored == raw_created
            and raw_private_public == raw_created
            and stored["keyFingerprint"] == created["keyFingerprint"]
        )
    except Exception:
        return False


def _create(options):
    support = _ssh_support() if options.type == "ssh-key" else None
    vault_item.sync()
    folder_id = None
    if options.folder is not None:
        folders = vault_item.list_folders(options.folder)
        if not folders:
            raise vault_item.VaultItemError(
                f'no vault folder is named exactly "{options.folder}"'
            )
        if len(folders) > 1:
            raise vault_item.VaultItemError(
                f'{len(folders)} vault folders are named exactly "{options.folder}"'
            )
        folder_id = folders[0]["id"]
    if vault_item.find_items(options.name):
        raise vault_item.VaultItemError(
            f'a vault item named exactly "{options.name}" already exists'
        )
    item = _empty_item(options.name, options.type, folder_id)
    if support is not None:
        item["sshKey"] = _generate_ssh_key(support)
    if vault_item.create_item(item) != 0:
        raise vault_item.VaultItemError("bw create failed")
    vault_item.sync()
    found = vault_item.find_items(options.name)
    if (
        len(found) != 1
        or found[0].get("type") != item["type"]
        or found[0].get("folderId") != folder_id
        or (
            support is not None
            and not _confirm_ssh_key(found[0].get("sshKey"), item["sshKey"], support)
        )
    ):
        raise vault_item.VaultItemError("the created item could not be confirmed")
    detail = options.type
    if options.folder is not None:
        detail += f", folder {options.folder}"
    print(f'created "{options.name}" ({detail})')
    if support is not None:
        print(found[0]["sshKey"]["publicKey"])
        print(found[0]["sshKey"]["keyFingerprint"])


def main(argv=None):
    parser = _parser()
    try:
        options = parser.parse_args(argv)
        if not options.name.strip():
            parser.error("NAME must not be blank")
    except SystemExit as error:
        return error.code
    try:
        _create(options)
    except vault_item.VaultItemError as error:
        print(f"vault-item-create: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
