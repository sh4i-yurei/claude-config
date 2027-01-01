"""Find one Bitwarden item by its exact name."""

import base64
import json
import os
from pathlib import Path
import subprocess


CONTAINER_MARKER = Path("/run/.containerenv")
BW_TIMEOUT_SECONDS = 120


class VaultItemError(Exception):
    """A vault item cannot be read unambiguously."""


class StaleItemError(VaultItemError):
    """The local copy was changed by another client."""


def _container_check():
    if not CONTAINER_MARKER.is_file():
        raise VaultItemError(
            "bw runs only inside the dev container (distrobox enter dev)"
        )


def _no_answer():
    return f"no answer in {BW_TIMEOUT_SECONDS} seconds"


def _environment():
    environment = os.environ.copy()
    environment["BW_NOINTERACTION"] = "true"
    if not environment.get("BW_SESSION"):
        session_file = (
            Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
            / "bw-session"
        )
        try:
            environment["BW_SESSION"] = session_file.read_text()
        except OSError:
            environment.pop("BW_SESSION", None)
    return environment


def read_item(name):
    exact = find_items(name)
    if not exact:
        raise VaultItemError(f'no vault item is named exactly "{name}"')
    if len(exact) > 1:
        raise VaultItemError(f'{len(exact)} vault items are named exactly "{name}"')
    return exact[0]


def _find_exact(kind, name, unavailable):
    _container_check()
    environment = _environment()
    timed_out = False
    try:
        result = subprocess.run(
            ["bw", "list", kind, "--search", name],
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=BW_TIMEOUT_SECONDS,
        )
        if result.returncode != 0:
            raise VaultItemError(unavailable)
        items = json.loads(result.stdout)
    except subprocess.TimeoutExpired:
        timed_out = True
    except (OSError, ValueError) as error:
        raise VaultItemError(unavailable) from error
    if timed_out:
        raise VaultItemError(f"{unavailable}: {_no_answer()}")
    if not isinstance(items, list):
        raise VaultItemError(unavailable)

    return [
        item for item in items if isinstance(item, dict) and item.get("name") == name
    ]


def find_items(name):
    return _find_exact(
        "items", name, f'nothing from the vault for "{name}". Is it unlocked? Run vu.'
    )


def list_folders(name):
    return _find_exact(
        "folders",
        name,
        f'nothing from the vault for folder "{name}". Is it unlocked? Run vu.',
    )


def create_item(item):
    _container_check()
    request = base64.b64encode(json.dumps(item).encode())
    timed_out = False
    try:
        environment = _environment()
        environment["BW_QUIET"] = "true"
        result = subprocess.run(
            ["bw", "create", "item"],
            input=request,
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=BW_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        timed_out = True
    except OSError as error:
        raise VaultItemError("bw create could not run") from error
    if timed_out:
        raise VaultItemError(
            f"bw create could not run: {_no_answer()}; "
            "it may have worked, so look before you try again"
        )
    return result.returncode


def sync():
    _container_check()
    timed_out = False
    try:
        result = subprocess.run(
            ["bw", "sync"],
            env=_environment(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=BW_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        timed_out = True
    except OSError as error:
        raise VaultItemError("bw sync failed") from error
    if timed_out:
        raise VaultItemError(f"bw sync failed: {_no_answer()}")
    if result.returncode != 0:
        raise VaultItemError("bw sync failed")


def edit_item(item_id, item):
    _container_check()
    request = base64.b64encode(json.dumps(item).encode())
    timed_out = False
    try:
        result = subprocess.run(
            ["bw", "edit", "item", item_id],
            input=request,
            env=_environment(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=BW_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        timed_out = True
    except OSError as error:
        raise VaultItemError("bw edit could not run") from error
    if timed_out:
        raise VaultItemError(
            f"bw edit could not run: {_no_answer()}; "
            "it may have worked, so look before you try again"
        )
    if result.returncode != 0 and result.stderr.decode(
        "utf-8", errors="replace"
    ).startswith("The client copy of this cipher is out of date."):
        raise StaleItemError("item changed while loading")
    return result.returncode
