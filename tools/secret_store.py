"""Shared OpenBao and Vaultwarden store operations for secret tools."""

import copy
import json
from http.client import HTTPException
from typing import NamedTuple
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

import vault_item

VaultItemError = vault_item.VaultItemError
StaleItemError = vault_item.StaleItemError
LOGIN_ITEM = "openbao keepbreath0 (hub)"


class SourceError(Exception):
    """A source or destination is unusable."""


class StoreError(Exception):
    """A store operation failed."""


class BaoError(StoreError):
    """OpenBao failed or answered unexpectedly."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class CasMismatchError(StoreError):
    """The OpenBao entry changed after it was checked."""


class VaultTargetError(StoreError):
    """The selected Vaultwarden target cannot be used."""


class SignInError(StoreError):
    """OpenBao sign-in failed."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class EntryCheck(NamedTuple):
    status: int
    current: object
    data: dict
    version: int


class FieldCheck(NamedTuple):
    item_name: str
    item: dict
    current: object
    kind: str
    index: int | None


def _vault_target(item, field):
    if field == "login.password":
        login = item.get("login")
        if not isinstance(login, dict):
            raise VaultTargetError("the item is not a login")
        return login.get("password"), "login", None
    fields = item.get("fields") or []
    matching = [
        (index, entry)
        for index, entry in enumerate(fields)
        if entry.get("name") == field
    ]
    if len(matching) > 1:
        raise VaultTargetError(f'{len(matching)} fields are named exactly "{field}"')
    if not matching:
        return None, "new", None
    index, entry = matching[0]
    if entry.get("type") not in (0, 1):
        raise VaultTargetError("the field is not a text or hidden field")
    return entry.get("value"), "field", index


def parse_destination(text: str, option: str) -> tuple[str, str, str]:
    if text.startswith("vaultwarden:"):
        item_field = text[len("vaultwarden:") :]
        item, separator, field = item_field.rpartition("#")
        if not separator or not item or not field:
            raise SourceError(f"{option} must be vaultwarden:ITEM#FIELD")
        return item, field, text
    if not text.startswith("openbao:"):
        raise SourceError(
            f"{option} must be openbao:PATH[#KEY] or vaultwarden:ITEM#FIELD"
        )
    path_key = text[len("openbao:") :]
    path, separator, key = path_key.rpartition("#")
    if not separator:
        path, key = path_key, "value"
    if (
        not path
        or not key
        or any(segment in ("", ".", "..") for segment in path.split("/"))
        or any(char in path_key for char in ("?", "\\"))
        or "#" in path
        or "/" in key
    ):
        raise SourceError(f"{option} must be openbao:PATH[#KEY]")
    return path, key, f"openbao:{path}#{key}"


def _request(address, method, route, token=None, body=None):
    payload = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["X-Vault-Token"] = token
    request = Request(address + route, data=payload, headers=headers, method=method)
    try:
        response = urlopen(request, timeout=30)
    except HTTPError as error:
        response = error
    except (URLError, OSError) as error:
        raise BaoError(f"cannot reach OpenBao: {error}") from error
    try:
        with response:
            status = response.status
            raw = response.read()
    except (OSError, HTTPException) as error:
        raise BaoError(f"cannot reach OpenBao: {error}") from error
    try:
        answer = json.loads(raw) if raw else None
    except (ValueError, UnicodeDecodeError) as error:
        raise BaoError("OpenBao returned unreadable JSON") from error
    return status, answer


def _read(address, route, token):
    status, answer = _request(address, "GET", route, token)
    if status == 200:
        try:
            data = answer["data"]["data"]
            version = answer["data"]["metadata"]["version"]
            if not isinstance(data, dict) or not isinstance(version, int):
                raise TypeError
        except (KeyError, TypeError) as error:
            raise BaoError("OpenBao returned an unreadable entry") from error
        return status, data, version
    if status == 404 and answer == {"errors": []}:
        return status, {}, 0
    if status == 404:
        try:
            data = answer["data"]["data"]
            version = answer["data"]["metadata"]["version"]
            if data is not None or not isinstance(version, int):
                raise TypeError
        except (KeyError, TypeError) as error:
            raise BaoError("OpenBao could not read the entry") from error
        return status, {}, version
    raise BaoError(f"OpenBao read failed with status {status}")


def _route(path):
    return "/v1/secret/data/" + "/".join(
        quote(segment, safe="") for segment in path.split("/")
    )


def sign_in(address: str) -> str:
    item = vault_item.read_item(LOGIN_ITEM)
    password = (item.get("login") or {}).get("password")
    if not isinstance(password, str):
        raise SignInError(f'"{LOGIN_ITEM}" has no password')
    status, answer = _request(
        address,
        "POST",
        "/v1/auth/userpass/login/keepbreath0",
        body={"password": password},
    )
    if (
        status != 200
        or not isinstance(answer, dict)
        or not isinstance(answer.get("auth"), dict)
        or not isinstance(answer["auth"].get("client_token"), str)
    ):
        raise SignInError("OpenBao sign-in failed", status)
    return answer["auth"]["client_token"]


def check_entry(address: str, token: str, path: str, key: str) -> EntryCheck:
    status, data, version = _read(address, _route(path), token)
    return EntryCheck(status, data.get(key), data, version)


def write_entry(
    address: str, token: str, path: str, key: str, value: str, check: EntryCheck
) -> None:
    status, answer = _request(
        address,
        "POST",
        _route(path),
        token,
        {"options": {"cas": check.version}, "data": {**check.data, key: value}},
    )
    if (
        status == 400
        and isinstance(answer, dict)
        and "check-and-set parameter did not match the current version"
        in answer.get("errors", [])
    ):
        raise CasMismatchError("OpenBao check-and-set mismatch")
    if status != 200:
        raise BaoError(f"OpenBao write failed with status {status}", status)


def revoke(address: str, token: str) -> int:
    status, _ = _request(address, "POST", "/v1/auth/token/revoke-self", token)
    return status


def check_field(item_name: str, field: str) -> FieldCheck:
    vault_item.sync()
    item = vault_item.read_item(item_name)
    current, kind, index = _vault_target(item, field)
    return FieldCheck(item_name, item, current, kind, index)


def write_field(check: FieldCheck, field: str, value: str) -> int:
    changed = copy.deepcopy(check.item)
    if check.kind == "login":
        changed["login"]["password"] = value
    elif check.kind == "new":
        changed["fields"] = (changed.get("fields") or []) + [
            {"name": field, "value": value, "type": 1, "linkedId": None}
        ]
    else:
        changed["fields"][check.index]["value"] = value
    return vault_item.edit_item(check.item["id"], changed)


def read_back_field(check: FieldCheck, field: str, value: str) -> bool:
    vault_item.sync()
    read_back = vault_item.read_item(check.item_name)
    try:
        current, _, _ = _vault_target(read_back, field)
        return read_back.get("id") == check.item["id"] and current == value
    except VaultTargetError:
        return False
