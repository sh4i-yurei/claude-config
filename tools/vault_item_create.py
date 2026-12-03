#!/usr/bin/python3
"""Create an empty Vaultwarden item."""

import argparse
import sys

import vault_item


def _parser():
    parser = argparse.ArgumentParser(prog="vault-item-create")
    parser.add_argument("name", metavar="NAME")
    parser.add_argument("--type", choices=("login", "note"), default="login")
    parser.add_argument("--folder", metavar="FOLDER")
    return parser


def _empty_item(name, kind, folder_id):
    return {
        "organizationId": None,
        "collectionIds": None,
        "folderId": folder_id,
        "type": 1 if kind == "login" else 2,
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


def _create(options):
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
    if vault_item.create_item(item) != 0:
        raise vault_item.VaultItemError("bw create failed")
    vault_item.sync()
    found = vault_item.find_items(options.name)
    if (
        len(found) != 1
        or found[0].get("type") != item["type"]
        or found[0].get("folderId") != folder_id
    ):
        raise vault_item.VaultItemError("the created item could not be confirmed")
    detail = options.type
    if options.folder is not None:
        detail += f", folder {options.folder}"
    print(f'created "{options.name}" ({detail})')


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
