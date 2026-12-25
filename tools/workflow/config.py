"""The sole reader and validator of workflow TOML files."""

from pathlib import Path
import re
import tomllib


DIRECTORY = Path(__file__).resolve().parent
COLOR = re.compile(r"[0-9a-fA-F]{6}\Z")
PROJECT = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


class ConfigError(Exception):
    """A named workflow file cannot be used."""


def _read(filename):
    path = DIRECTORY / filename
    try:
        with path.open("rb") as source:
            return tomllib.load(source)
    except FileNotFoundError as error:
        raise ConfigError(f"{filename}: missing") from error
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{filename}: malformed: {error}") from error
    except OSError as error:
        raise ConfigError(f"{filename}: {error}") from error


def _labels(group, filename):
    if not isinstance(group, dict):
        raise ConfigError(f"{filename}: labels must be tables")
    result = {}
    for name, fields in group.items():
        if not isinstance(fields, dict):
            raise ConfigError(f"{filename}: {name}: label must be a table")
        color = fields.get("color")
        if color is None:
            raise ConfigError(f"{filename}: missing color for {name}")
        if not isinstance(color, str) or not COLOR.fullmatch(color):
            raise ConfigError(f"{filename}: invalid color for {name}")
        description = fields.get("description")
        if not isinstance(description, str):
            raise ConfigError(f"{filename}: missing or invalid description for {name}")
        result[name] = {"color": color, "description": description}
    return result


def load():
    """Return owners, exceptions, global labels and repository scope labels."""
    label_data = _read("labels.toml")
    workflow_data = _read("workflow.toml")
    global_labels = _labels(label_data.get("global"), "labels.toml")
    if not global_labels:
        raise ConfigError("labels.toml: missing global labels")
    repository_data = label_data.get("repository", {})
    if not isinstance(repository_data, dict):
        raise ConfigError("labels.toml: repository labels must be tables")
    repository_labels = {
        repo: _labels(group, "labels.toml") for repo, group in repository_data.items()
    }
    for repo, labels in repository_labels.items():
        overlap = global_labels.keys() & labels.keys()
        if overlap:
            raise ConfigError(
                f"labels.toml: duplicate label {sorted(overlap)[0]} in {repo}"
            )
    owners = workflow_data.get("owners")
    exceptions = workflow_data.get("exceptions")
    if (
        not isinstance(owners, list)
        or not owners
        or not all(isinstance(owner, str) and owner for owner in owners)
    ):
        raise ConfigError("workflow.toml: missing or invalid owners")
    if not isinstance(exceptions, list) or not all(
        isinstance(repo, str) and repo for repo in exceptions
    ):
        raise ConfigError("workflow.toml: missing or invalid exceptions")
    return owners, set(exceptions), global_labels, repository_labels


def _board_tables(data):
    """Check [products] and [boards]; return both, with each board as a product name."""
    products = data.get("products")
    if not isinstance(products, dict):
        raise ConfigError("workflow.toml: missing or invalid products table")
    used_boards = {}
    for name, product in products.items():
        if (
            not name
            or not isinstance(product, dict)
            or set(product) != {"owner", "number"}
            or not isinstance(product["owner"], str)
            or not product["owner"]
            or type(product["number"]) is not int
            or product["number"] < 1
        ):
            raise ConfigError(f"workflow.toml: invalid product {name}")
        board = (product["owner"], product["number"])
        if board in used_boards:
            raise ConfigError(
                f"workflow.toml: products {used_boards[board]} and {name} "
                f"share board {board[0]} {board[1]}"
            )
        used_boards[board] = name
    boards = data.get("boards")
    if not isinstance(boards, dict):
        raise ConfigError("workflow.toml: missing or invalid boards table")
    for repo, product in boards.items():
        if (
            not isinstance(repo, str)
            or "/" not in repo
            or not isinstance(product, str)
            or not product
        ):
            raise ConfigError(f"workflow.toml: invalid board mapping for {repo}")
        if product not in products:
            raise ConfigError(
                f"workflow.toml: board mapping for {repo} names unknown product {product}"
            )
    return products, boards


def _project_boards(data, products):
    projects = data.get("projects")
    if not isinstance(projects, dict):
        raise ConfigError("workflow.toml: missing or invalid projects table")
    for name, product in projects.items():
        if not PROJECT.fullmatch(name) or not isinstance(product, str) or not product:
            raise ConfigError(f"workflow.toml: invalid project {name}")
        if product not in products:
            raise ConfigError(
                f"workflow.toml: project {name} names unknown product {product}"
            )
    return projects


def _fallback_board(data, products):
    fallback = data.get("fallback")
    if (
        not isinstance(fallback, dict)
        or set(fallback) != {"board"}
        or not isinstance(fallback["board"], str)
        or not fallback["board"]
    ):
        raise ConfigError("workflow.toml: missing or invalid fallback board")
    if fallback["board"] not in products:
        raise ConfigError(
            f"workflow.toml: fallback names unknown product {fallback['board']}"
        )
    return fallback["board"]


def load_board_config():
    """Return repository board mappings and product names in configured order."""
    products, boards = _board_tables(_read("workflow.toml"))
    result = {repo: dict(products[product]) for repo, product in boards.items()}
    return result, list(products)


def load_card_config():
    """Return what the board cards need, naming each board by its product.

    That is the product names in configured order, the board of each repository,
    the board of each project and the fallback board.
    """
    data = _read("workflow.toml")
    products, boards = _board_tables(data)
    projects = _project_boards(data, products)
    return list(products), boards, projects, _fallback_board(data, products)


def _writing_boards(data, products):
    """Return the boards the machine account writes."""
    table = data.get("writing")
    enabled = table.get("boards") if isinstance(table, dict) else None
    if not isinstance(enabled, list) or any(not isinstance(x, str) for x in enabled):
        raise ConfigError("workflow.toml: missing or invalid writing boards")
    for product in enabled:
        if product not in products:
            raise ConfigError(f"workflow.toml: writing names unknown product {product}")
    return enabled


def load_card_login(repository):
    """Return the machine account's login if it writes this repository's cards.

    None means the board isn't switched on, so the owner's account writes them.
    """
    data = _read("workflow.toml")
    products, boards = _board_tables(data)
    if boards[repository] not in _writing_boards(data, products):
        return None
    return load_bot()


def load_board_address(name, writing):
    """Return a configured board address after checking its write switch."""
    data = _read("workflow.toml")
    products, _ = _board_tables(data)
    enabled = _writing_boards(data, products)
    if name not in products:
        raise ConfigError(f"no board is named {name}")
    if writing and name not in enabled:
        raise ConfigError(f"writing is not switched on for {name}")
    return dict(products[name])


def load_boards():
    """Return validated repository-to-project mappings from workflow.toml."""
    boards, _ = load_board_config()
    return boards


def load_bot():
    """Return the configured nightly review bot's login."""
    bot = _read("workflow.toml").get("bot")
    login = bot.get("login") if isinstance(bot, dict) else None
    if not isinstance(login, str) or not login:
        raise ConfigError("workflow.toml: [bot] login must be a non-empty string")
    return login


def load_upstream():
    """Return validated approval and text rules for upstream issues."""
    table = _read("workflow.toml").get("upstream")
    fields = {
        "approver",
        "author",
        "personal_names",
        "rigs",
        "words",
        "attribution",
        "private_paths",
        "hostnames",
        "secret_patterns",
    }
    if not isinstance(table, dict):
        raise ConfigError("workflow.toml: missing or invalid upstream table")
    if "author" not in table:
        raise ConfigError("workflow.toml: invalid upstream author")
    if set(table) != fields:
        raise ConfigError("workflow.toml: missing or invalid upstream table")
    if not isinstance(table["approver"], str) or not table["approver"]:
        raise ConfigError("workflow.toml: invalid upstream approver")
    if not isinstance(table["author"], str) or not re.fullmatch(
        r"[^<>\s][^<>]* <[^<>\s@]+@[^<>\s@]+>", table["author"]
    ):
        raise ConfigError("workflow.toml: invalid upstream author")
    for key in fields - {"approver", "author"}:
        if not isinstance(table[key], list) or not all(
            isinstance(item, str) and item for item in table[key]
        ):
            raise ConfigError(f"workflow.toml: invalid upstream {key}")
    for pattern in table["secret_patterns"]:
        try:
            re.compile(pattern)
        except re.error as error:
            raise ConfigError(
                f"workflow.toml: invalid upstream secret pattern: {error}"
            ) from error
    return table
