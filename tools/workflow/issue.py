"""Open checked GitHub issues, file review debt, and check readiness."""

import argparse
import base64
from contextlib import redirect_stdout
import io
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tomllib
from urllib.parse import urlencode, quote

from config import (
    ConfigError,
    load,
    load_board_config,
    load_boards,
    load_card_login,
    load_bot,
    load_upstream,
)
from markers import parse_review_marker


class IssueError(Exception):
    """The input or a GitHub response cannot be used."""


def single_line(text):
    return " ".join(text.split())


def gh(args, payload=None, graphql_errors=False, env=None):
    result = subprocess.run(
        ["gh", *args],
        input=json.dumps(payload) if payload is not None else "",
        text=True,
        capture_output=True,
        env=env,
    )
    if result.returncode:
        if graphql_errors:
            try:
                response = json.loads(result.stdout)
            except json.JSONDecodeError:
                response = None
            errors = response.get("errors") if isinstance(response, dict) else None
            if isinstance(errors, list):
                raise IssueError("\n".join(error["message"] for error in errors))
        raise IssueError(
            result.stderr.strip()
            or result.stdout.strip()
            or f"gh exit {result.returncode}"
        )
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise IssueError(f"gh returned invalid JSON for {' '.join(args)}") from error


def api(endpoint, payload=None):
    args = ["api", endpoint]
    if payload is not None:
        args += ["--method", "POST", "--input", "-"]
    return gh(args, payload)


PRIORITIES = ("P1", "P2", "P3")
CARD_QUERY = """query($url: URI!, $owner: String!, $number: Int!) { resource(url: $url) { ... on Issue { projectItems(first: 20) { nodes { id project { id number owner { ... on User { login } ... on Organization { login } } } priority: fieldValueByName(name: "Priority") { ... on ProjectV2ItemFieldSingleSelectValue { name } } size: fieldValueByName(name: "Size") { ... on ProjectV2ItemFieldSingleSelectValue { name } } estimate: fieldValueByName(name: "Estimate") { ... on ProjectV2ItemFieldNumberValue { number } } status: fieldValueByName(name: "Status") { ... on ProjectV2ItemFieldSingleSelectValue { name } } } } } } repositoryOwner(login: $owner) { ... on ProjectV2Owner { projectV2(number: $number) { id field(name: "Status") { ... on ProjectV2SingleSelectField { id options { id name } } } } } } }"""
REPOSITORY_QUERY = """query($owner: String!, $name: String!, $boardOwner: String!, $number: Int!, $cursor: String) { repository(owner: $owner, name: $name) { issues(states: OPEN, first: 100, after: $cursor) { pageInfo { hasNextPage endCursor } nodes { id number url projectItems(first: 20) { nodes { project { number owner { ... on User { login } ... on Organization { login } } } } } } } } repositoryOwner(login: $boardOwner) { ... on ProjectV2Owner { projectV2(number: $number) { id field(name: "Status") { ... on ProjectV2SingleSelectField { id options { id name } } } } } } }"""
# Separate from the queries above: GitHub answers a missing field with an error, and only an
# issue file that names a priority needs its board to have this one.
PRIORITY_QUERY = """query($owner: String!, $number: Int!) { repositoryOwner(login: $owner) { ... on ProjectV2Owner { projectV2(number: $number) { id field(name: "Priority") { ... on ProjectV2SingleSelectField { id options { id name } } } } } } }"""
LINKED_BRANCHES_QUERY = "query($owner: String!, $name: String!, $number: Int!, $cursor: String) { repository(owner: $owner, name: $name) { issue(number: $number) { linkedBranches(first: 100, after: $cursor) { pageInfo { hasNextPage endCursor } nodes { ref { name } } } } } }"
CLOSING_PULLS_QUERY = "query($owner: String!, $name: String!, $number: Int!, $cursor: String) { repository(owner: $owner, name: $name) { issue(number: $number) { closedByPullRequestsReferences(first: 100, after: $cursor, includeClosedPrs: false) { pageInfo { hasNextPage endCursor } nodes { number state headRefName repository { nameWithOwner } } } } } }"


def graphql(query, env=None, **variables):
    args = ["api", "graphql", "-f", f"query={query}"]
    for name, value in variables.items():
        if value is not None:
            args.extend(["-F" if type(value) is int else "-f", f"{name}={value}"])
    return gh(args, graphql_errors=True, env=env)


# Cards are written through GraphQL: `gh project` asks for the board owner's type, which the
# machine account's token may not read.
ADD_CARD = "mutation($board: ID!, $content: ID!) { addProjectV2ItemById(input: {projectId: $board, contentId: $content}) { item { id } } }"
SET_CARD = "mutation($board: ID!, $item: ID!, $field: ID!, $option: String!) { updateProjectV2ItemFieldValue(input: {projectId: $board, itemId: $item, fieldId: $field, value: {singleSelectOptionId: $option}}) { clientMutationId } }"
WRITER_QUERY = "query($owner: String!, $name: String!, $board: ID!) { viewer { login } node(id: $board) { ... on ProjectV2 { viewerCanUpdate } } repository(owner: $owner, name: $name) { id } }"


def add_card(board_id, content_id, env=None):
    """Put an issue on a board and return its card's id; a card already there is returned."""
    response = graphql(ADD_CARD, env=env, board=board_id, content=content_id)
    try:
        return response["data"]["addProjectV2ItemById"]["item"]["id"]
    except (KeyError, TypeError) as error:
        raise IssueError("GitHub's answer has no card id") from error


class CardWriter:
    """Writes one repository's cards, as the account the board's switch names."""

    def __init__(self, repo):
        self.repo = repo
        try:
            self.login = load_card_login(repo)
        except ConfigError as error:
            raise IssueError(str(error)) from error
        self.account = self.login or "the account of GH_TOKEN"

    def environment(self):
        """Return what `gh` runs in to write a card; None keeps this program's own."""
        if self.login is None:
            return None
        token = os.environ.get("BOT_GH_TOKEN")
        if not token:
            raise IssueError(
                f"cards of {self.repo} are written as {self.login}, and BOT_GH_TOKEN is not set"
            )
        return {**os.environ, "GH_TOKEN": token}

    def check(self, board_id):
        """Refuse, before anything is written, a machine account that can't write the card."""
        if self.login is None:
            return
        env = self.environment()
        owner, name = self.repo.split("/", 1)
        try:
            response = graphql(
                WRITER_QUERY, env=env, owner=owner, name=name, board=board_id
            )
            login = response["data"]["viewer"]["login"]
            changes = (response["data"]["node"] or {}).get("viewerCanUpdate")
        except (IssueError, KeyError, TypeError) as error:
            raise IssueError(
                f"{self.login} can't write cards of {self.repo}: {single_line(str(error))}"
            ) from error
        if login != self.login:
            raise IssueError(f"BOT_GH_TOKEN belongs to {login}, not to {self.login}")
        if not changes:
            raise IssueError(f"{self.login} can't change the board of {self.repo}")

    def add(self, board_id, content_id):
        return add_card(board_id, content_id, env=self.environment())

    def select(self, board_id, field_id, option_id, item_id):
        graphql(
            SET_CARD,
            env=self.environment(),
            board=board_id,
            item=item_id,
            field=field_id,
            option=option_id,
        )


def read_input(path):
    try:
        with Path(path).open("rb") as source:
            return tomllib.load(source)
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise IssueError(f"{path}: {error}") from error


def form_files(repo):
    try:
        files = api(f"repos/{repo}/contents/.github/ISSUE_TEMPLATE")
    except IssueError as error:
        if "404" not in str(error):
            raise
        files = []
    markdown = sorted(
        item["name"] for item in files if item["name"].lower().endswith(".md")
    )
    if markdown:
        raise IssueError(
            f"{repo}: own issue templates are not forms: {', '.join(markdown)}"
        )
    forms = {
        Path(item["name"]).stem: item
        for item in files
        if item["name"].lower().endswith((".yml", ".yaml"))
        and item["name"] not in ("config.yml", "config.yaml")
    }
    if forms:
        return repo, forms
    fallback = f"{repo.split('/', 1)[0]}/.github"
    try:
        files = api(f"repos/{fallback}/contents/.github/ISSUE_TEMPLATE")
    except IssueError as error:
        if "404" in str(error):
            raise IssueError(
                f"{repo}: no issue forms in its own templates or {fallback}"
            ) from error
        raise
    forms = {
        Path(item["name"]).stem: item
        for item in files
        if item["name"].lower().endswith((".yml", ".yaml"))
        and item["name"] not in ("config.yml", "config.yaml")
    }
    if not forms:
        raise IssueError(f"{repo}: no issue forms in its own templates or {fallback}")
    return fallback, forms


def read_form(repo, filename):
    raw = api(f"repos/{repo}/contents/.github/ISSUE_TEMPLATE/{filename}")
    try:
        import yaml
    except ImportError as error:
        raise IssueError(
            "PyYAML is required; install it in dev with /usr/bin/python3 -m pip install --user PyYAML"
        ) from error
    try:
        form = yaml.safe_load(base64.b64decode(raw["content"]))
    except (KeyError, ValueError, yaml.YAMLError) as error:
        raise IssueError(f"{repo}/{filename}: invalid issue form: {error}") from error
    if not isinstance(form, dict) or not isinstance(form.get("body"), list):
        raise IssueError(f"{repo}/{filename}: invalid issue form body")
    return form


def validate(data, form=None, scopes=None, global_labels=None):
    problems = []
    allowed = {
        "repo",
        "kind",
        "title",
        "scope",
        "milestone",
        "parent",
        "blocked_by",
        "labels",
        "body",
        "priority",
    }
    problems += [f"unknown file key {key}" for key in sorted(set(data) - allowed)]
    for key in ("repo", "kind", "title"):
        if not isinstance(data.get(key), str) or not data[key].strip():
            problems.append(f"{key} must be a nonempty string")
    body = data.get("body")
    if not isinstance(body, dict):
        problems.append("body must be a table")
        body = {}
    if form is not None:
        fields = [field for field in form["body"] if field.get("type") != "markdown"]
        ids = {field.get("id") for field in fields}
        problems += [f"unknown body field {key}" for key in sorted(set(body) - ids)]
        for field in fields:
            key = field.get("id")
            if not isinstance(key, str):
                raise IssueError("issue form contains a field without an id")
            value = body.get(key)
            if field.get("validations", {}).get("required") and (
                value is None
                or (isinstance(value, str) and not value.strip())
                or value == []
            ):
                problems.append(f"required body field {key} is missing or empty")
            if value is not None and not isinstance(value, (str, list)):
                problems.append(f"body.{key} must be text or a list")
            if isinstance(value, list) and not all(
                isinstance(part, str) and part.strip() for part in value
            ):
                problems.append(f"body.{key} has an empty or nontext choice")
    if scopes is not None:
        if scopes and data.get("scope") not in scopes:
            problems.append(f"scope must be one of: {', '.join(sorted(scopes))}")
        if not scopes and "scope" in data:
            problems.append("scope is not defined for this repository")
        if "milestone" in data and (
            type(data["milestone"]) not in (str, int) or not data["milestone"]
        ):
            problems.append("milestone must be a title or positive number")
        if "parent" in data and (type(data["parent"]) is not int or data["parent"] < 1):
            problems.append("parent must be a positive issue number")
        if "blocked_by" in data:
            blocked = data["blocked_by"]
            if not isinstance(blocked, list) or not blocked:
                problems.append("blocked_by must be a nonempty list of issue numbers")
            else:
                problems += [
                    f"invalid blocked_by issue {number}"
                    for number in blocked
                    if type(number) is not int or number < 1
                ]
    if "labels" in data and global_labels is not None:
        extra_labels = data["labels"]
        if not isinstance(extra_labels, list) or not all(
            isinstance(label, str) and label.strip() for label in extra_labels
        ):
            problems.append("labels must be a list of label names")
        else:
            for label in extra_labels:
                if label.startswith("type:"):
                    problems.append(
                        f"labels: {label} is set by the issue form, not the labels list"
                    )
                elif label.startswith("scope:"):
                    problems.append(
                        f"labels: {label} is set by the scope key, not the labels list"
                    )
                elif label not in global_labels:
                    problems.append(
                        f"labels: {label} is not a global label in labels.toml"
                    )
    if "priority" in data and data["priority"] not in PRIORITIES:
        problems.append(f"priority must be one of: {', '.join(PRIORITIES)}")
    return problems


VAULT_FOLDER = re.compile(
    r"(?<![A-Za-z0-9_])(?:\d\d(?:\.\d+)?_[A-Z][A-Za-z_]*|_Templates|Second_Brain)(?![A-Za-z0-9_])"
)
NOTE_LINK = re.compile(r"\[\[(?!\s)[^\[\]\n]+\]\]")
FENCED = re.compile(
    r"(?ms)^(?: {0,3}> ?)* {0,3}(`{3,}|~{3,}).*?(?:^(?: {0,3}> ?)* {0,3}\1[`~]*[ \t]*$|\Z)"
)
INLINE = re.compile(r"(?s)(?<!`)(`+)(?!`)(?:(?!\n[ \t>]*\n).)+?(?<!`)\1(?!`)")


def vault_names(texts):
    found = []
    for text in texts:
        prose = INLINE.sub(" ", FENCED.sub(" ", text))
        found += VAULT_FOLDER.findall(text) + NOTE_LINK.findall(prose)
    return list(dict.fromkeys(found))


def issue_texts(data):
    body = data.get("body")
    values = [data.get("title"), *(body.values() if isinstance(body, dict) else ())]
    for value in values:
        yield from (
            part
            for part in (value if isinstance(value, list) else [value])
            if isinstance(part, str)
        )


def render_body(form, values):
    sections = []
    for field in form["body"]:
        if field.get("type") == "markdown":
            continue
        value = values.get(field["id"])
        if isinstance(value, list):
            value = "\n".join(f"- {part}" for part in value)
        sections.append(
            f"### {field['attributes']['label']}\n\n{value or '_No response_'}"
        )
    return "\n\n".join(sections) + "\n"


def related(repo, number):
    try:
        issue = api(f"repos/{repo}/issues/{number}")
    except IssueError as error:
        if "404" in str(error):
            raise IssueError(f"{repo} issue #{number} does not exist") from error
        raise
    if "pull_request" in issue:
        raise IssueError(f"{repo} #{number} is a pull request, not an issue")
    return issue


def board_data(response, board, option_name="Backlog", field_name="Status"):
    data = response.get("data") if isinstance(response, dict) else None
    owner = data.get("repositoryOwner") if isinstance(data, dict) else None
    project = owner.get("projectV2") if isinstance(owner, dict) else None
    field = project.get("field") if isinstance(project, dict) else None
    option = next(
        (
            option
            for option in (field or {}).get("options", [])
            if option["name"] == option_name
        ),
        None,
    )
    if not field or not option:
        raise IssueError(
            f"project {board['owner']}/{board['number']}: no {field_name} {option_name} option"
        )
    return project["id"], field["id"], option["id"]


def on_board(card, board):
    project = card.get("project") if isinstance(card, dict) else None
    owner = project.get("owner") if isinstance(project, dict) else None
    return (
        isinstance(project, dict)
        and project.get("number") == board["number"]
        and isinstance(owner, dict)
        and owner.get("login") == board["owner"]
    )


def card_nodes(response):
    data = response.get("data") if isinstance(response, dict) else None
    resource = data.get("resource") if isinstance(data, dict) else None
    if not isinstance(resource, dict):
        raise IssueError("resource is not an issue")
    items = resource.get("projectItems")
    if not isinstance(items, dict):
        raise IssueError("projectItems is missing")
    nodes = items.get("nodes")
    if not isinstance(nodes, list):
        raise IssueError("board cards are missing")
    return nodes


def card_read(board, url):
    response = graphql(
        CARD_QUERY, url=url, owner=board["owner"], number=board["number"]
    )
    card = next((card for card in card_nodes(response) if on_board(card, board)), None)
    if card is not None and not isinstance(card.get("id"), str):
        raise IssueError("board card is incomplete")
    return response, card


def repository_read(repo, board):
    owner, name = repo.split("/", 1)
    cursor = None
    strays = []
    board_ids = None
    while True:
        response = graphql(
            REPOSITORY_QUERY,
            owner=owner,
            name=name,
            boardOwner=board["owner"],
            number=board["number"],
            cursor=cursor,
        )
        if board_ids is None:
            board_ids = board_data(response, board)
        data = response.get("data") if isinstance(response, dict) else None
        repository = data.get("repository") if isinstance(data, dict) else None
        issues = repository.get("issues") if isinstance(repository, dict) else None
        if not isinstance(issues, dict) or not isinstance(issues.get("nodes"), list):
            raise IssueError("repository issues are missing")
        for issue in issues["nodes"]:
            cards = issue.get("projectItems") if isinstance(issue, dict) else None
            nodes = cards.get("nodes") if isinstance(cards, dict) else None
            if not isinstance(nodes, list):
                raise IssueError("board cards are missing")
            if not any(on_board(card, board) for card in nodes):
                if not issue.get("id"):
                    raise IssueError("a repository issue has no id")
                strays.append(issue)
        page = issues.get("pageInfo")
        if not isinstance(page, dict):
            raise IssueError("repository issue page is missing")
        if not page.get("hasNextPage"):
            return (*board_ids, strays)
        cursor = page.get("endCursor")
        if not isinstance(cursor, str) or not cursor:
            raise IssueError("repository issue cursor is missing")


def board_card(board, url):
    _, card = card_read(board, url)
    return card["id"] if card else None


def open_issue(path, dry_run):
    return open_data(read_input(path), dry_run)


def open_data(data, dry_run, return_link=False, check_writer=True):
    repo = data.get("repo")
    try:
        _, exceptions, global_labels, labels = load()
        boards, products = load_board_config()
    except ConfigError as error:
        raise IssueError(str(error)) from error
    problems = []
    mapped = False
    if not isinstance(repo, str) or repo.count("/") != 1 or not all(repo.split("/")):
        problems.append("repo must be owner/name")
    elif repo in exceptions:
        problems.append(f"{repo}: workflow exception")
    elif repo not in boards:
        problems.append(
            f"no board mapping for {repo}; add to workflow.toml [boards], naming its product:\n"
            f'"{repo}" = "<product>"\nproducts: {", ".join(products)}'
        )
    else:
        mapped = True
    source, files = None, None
    if mapped:
        try:
            source, files = form_files(repo)
        except IssueError as error:
            problems.append(str(error))
    kind = data.get("kind")
    form = None
    if files is not None and isinstance(kind, str):
        if kind in files:
            try:
                form = read_form(source, files[kind]["name"])
            except IssueError as error:
                problems.append(str(error))
        else:
            problems.append(
                f"kind {kind!r} matches no issue form; valid kinds: {', '.join(sorted(files))}"
            )
    problems = (
        validate(data, form, labels.get(repo, {}) if mapped else None, global_labels)
        + problems
    )
    names = vault_names(issue_texts(data))
    if mapped and names and api(f"repos/{repo}").get("private") is not True:
        problems.append(
            f"{repo} is public, so its issue can't name the vault: {', '.join(names)}. "
            "Describe a folder or note in words, and put [[...]] that is code in a fenced code block."
        )
    milestone_number = None
    if mapped and (
        "milestone" in data
        and type(data["milestone"]) in (str, int)
        and data["milestone"]
    ):
        milestones = api(f"repos/{repo}/milestones?state=all&per_page=100")
        wanted = data["milestone"]
        found = next(
            (
                item
                for item in milestones
                if item["title"] == wanted or item["number"] == wanted
            ),
            None,
        )
        if found is None:
            problems.append(f"milestone {wanted!r} does not exist in {repo}")
        else:
            milestone_number = found["number"]
    parent = None
    if mapped and type(data.get("parent")) is int and data["parent"] > 0:
        try:
            parent = related(repo, data["parent"])
        except IssueError as error:
            problems.append(str(error))
    blocked = []
    for number in (
        data.get("blocked_by", [])
        if mapped and isinstance(data.get("blocked_by", []), list)
        else []
    ):
        if type(number) is not int or number < 1:
            continue
        try:
            blocked.append(related(repo, number))
        except IssueError as error:
            problems.append(str(error))
    if problems:
        if return_link:
            raise IssueError("\n".join(problems))
        print("\n".join(problems))
        return 2
    board = boards[repo]
    project_id, field_id, backlog_id, strays = repository_read(repo, board)
    priority = data.get("priority")
    if priority:
        response = graphql(PRIORITY_QUERY, owner=board["owner"], number=board["number"])
        priority_ids = board_data(response, board, priority, "Priority")
    writer = CardWriter(repo)
    if check_writer:
        writer.check(project_id)
    body = render_body(form, data["body"])
    issue_labels = list(
        dict.fromkeys(
            [
                *form.get("labels", []),
                *([data["scope"]] if "scope" in data else []),
                *data.get("labels", []),
            ]
        )
    )
    create = {"title": data["title"], "body": body, "labels": issue_labels}
    if milestone_number is not None:
        create["milestone"] = milestone_number
    endpoint = f"repos/{repo}/issues"
    if dry_run:
        print(f"Rendered body:\n{body}")
        print(f"Would call: POST {endpoint} {json.dumps(create, ensure_ascii=False)}")
        if parent:
            print(
                f"Would call: POST repos/{repo}/issues/{parent['number']}/sub_issues with sub_issue_id NEW_ISSUE_ID"
            )
        for issue in blocked:
            print(
                f"Would call: POST repos/{repo}/issues/NEW_ISSUE_NUMBER/dependencies/blocked_by with issue_id {issue['id']}"
            )
        where = f"to board {board['owner']}/{board['number']} as {writer.account}"
        print(f"Would add NEW_ISSUE_URL {where}")
        empty = "Size, Estimate and Iteration"
        if not priority:
            empty = f"Priority, {empty}"
        print(
            f"Would set Status Backlog on new issue as {writer.account}; leave {empty} empty"
        )
        if priority:
            print(f"Would set Priority {priority} on new issue as {writer.account}")
        for item in strays:
            print(f"Would add {item['url']} {where}")
            print(
                f"Would set Status Backlog on stray #{item['number']} as {writer.account}"
            )
        return 0
    created = api(endpoint, payload=create)
    try:
        url = created["html_url"]
    except (KeyError, TypeError) as error:
        raise IssueError("created issue response has no link") from error
    completed = [
        f"created {url} with labels {', '.join(issue_labels)}"
        + (f" and milestone {milestone_number}" if milestone_number else "")
    ]
    planned = []
    if parent:
        planned.append(
            [
                f"linked parent #{parent['number']}",
                lambda: api(
                    f"repos/{repo}/issues/{parent['number']}/sub_issues",
                    payload={"sub_issue_id": created["id"]},
                ),
            ]
        )
    for issue in blocked:
        planned.append(
            [
                f"linked blocked-by #{issue['number']}",
                lambda issue=issue: api(
                    f"repos/{repo}/issues/{created['number']}/dependencies/blocked_by",
                    payload={"issue_id": issue["id"]},
                ),
            ]
        )
    item_ids = {}

    def plan_board(description, item_url, content_id):
        def add():
            if not content_id:
                raise IssueError("GitHub's answer has no issue id")
            try:
                item_ids[item_url] = writer.add(project_id, content_id)
            except IssueError as add_error:
                try:
                    item_id = board_card(board, item_url)
                except IssueError as lookup_error:
                    raise IssueError(
                        f"{add_error}; checking the board also failed: {lookup_error}"
                    ) from lookup_error
                if item_id is None:
                    raise
                item_ids[item_url] = item_id
                step[0] = f"found {description} already on board"

        step = [f"added {description} to board", add]
        planned.append(step)
        planned.append(
            [
                f"set {description} Status Backlog",
                lambda: writer.select(
                    project_id, field_id, backlog_id, item_ids[item_url]
                ),
            ]
        )

    plan_board("new issue", url, created.get("node_id"))
    if priority:
        planned.append(
            [
                f"set new issue Priority {priority}",
                lambda: writer.select(*priority_ids, item_ids[url]),
            ]
        )
    for item in strays:
        plan_board(f"stray #{item['number']}", item["url"], item["id"])
    for index, step in enumerate(planned):
        try:
            step[1]()
        except (IssueError, KeyError) as error:
            if return_link:
                raise IssueError(f"{url}: {step[0]} failed: {error}") from error
            print(url)
            print("completed: " + "; ".join(completed))
            print("not completed: " + "; ".join(name for name, _ in planned[index:]))
            print(f"failed: {error}")
            return 2
        completed.append(step[0])
    print(url)
    for step in completed:
        print(step)
    if return_link:
        return url
    return 0


def review_blocks(lines):
    """Find complete review result blocks among the given lines."""
    blocks = []
    inside = False
    content = []
    for line in lines:
        if not inside and line == "```json":
            inside = True
            content = []
        elif inside and line == "```":
            inside = False
            try:
                value = json.loads("\n".join(content))
            except json.JSONDecodeError:
                continue
            if (
                isinstance(value, dict)
                and {"repo", "issue", "item", "verdict", "findings"} <= value.keys()
            ):
                blocks.append(value)
        elif inside:
            content.append(line)
    return blocks


def review_result(path):
    try:
        lines = Path(path).read_text().splitlines()
    except OSError as error:
        raise IssueError(f"{path}: {error}") from error
    response = []
    in_response = False
    for line in lines:
        if line == "## Response":
            in_response = True
            continue
        if in_response and line.startswith("## "):
            break
        if in_response:
            response.append(line)
    blocks = review_blocks(response)
    if len(blocks) != 1:
        raise IssueError(
            f"{Path(path).name}: expected exactly one review result block in Response, found {len(blocks)}"
        )
    return blocks[0]


def review_file_identity(name):
    match = re.search(r"-review-(\d+)\.md$", name)
    if match is None:
        return None
    build = re.sub(r"^\d{4}-\d{2}-\d{2}-", "", name[: match.start()])
    return build, int(match.group(1))


def file_debt_rounds(path):
    result = review_result(path)
    name = Path(path).name
    identity = review_file_identity(name)
    if identity is None:
        raise IssueError(f"{name}: expected a -review-<round>.md file name")
    build, final_round = identity
    rounds = {}
    for candidate in Path(path).parent.iterdir():
        if not candidate.is_file():
            continue
        candidate_identity = review_file_identity(candidate.name)
        if candidate_identity is not None and candidate_identity[0] == build:
            rounds.setdefault(candidate_identity[1], []).append(candidate)
    if 0 in rounds:
        zero = min(candidate.name for candidate in rounds[0])
        raise IssueError(f"{name}: {zero} is round 0; rounds start at 1")
    for number in sorted(rounds):
        if len(rounds[number]) > 1:
            names = sorted(candidate.name for candidate in rounds[number])
            files = ", ".join(names[:-1]) + " and " + names[-1]
            raise IssueError(
                f"{name}: round {number} appears in more than one file: {files}"
            )
    rounds = {number: paths[0] for number, paths in rounds.items()}
    highest = max(rounds)
    if highest > final_round:
        raise IssueError(
            f"{name}: round {highest} exists in {rounds[highest].name}; run debt on the final round"
        )
    for round_number in range(1, final_round + 1):
        if round_number not in rounds:
            raise IssueError(f"{name}: round {round_number} is missing")
    reviews = []
    for round_number in range(1, final_round + 1):
        round_path = rounds[round_number]
        round_result = (
            result if round_number == final_round else review_result(round_path)
        )
        reviews.append((round_number, round_path.name, round_result))
    return name, reviews, final_round, None


def pr_debt_rounds(reference):
    match = re.fullmatch(r"([^/#\s]+/[^/#\s]+)#([1-9][0-9]*)", reference)
    if not match:
        raise IssueError("--pr must be owner/repo#number")
    repo, number = match.groups()
    try:
        bot = load_bot()
    except ConfigError as error:
        raise IssueError(str(error)) from error
    reviews = []
    page = 1
    while True:
        response = api(f"repos/{repo}/pulls/{number}/reviews?per_page=100&page={page}")
        if not isinstance(response, list):
            raise IssueError(f"{reference}: GitHub returned invalid reviews")
        reviews.extend(response)
        if len(response) < 100:
            break
        page += 1
    rounds = []
    for review in reviews:
        if not isinstance(review, dict) or review.get("state") != "COMMENTED":
            continue
        user = review.get("user")
        if not isinstance(user, dict) or user.get("login") != bot:
            continue
        body = review.get("body")
        lines = body.splitlines() if isinstance(body, str) else []
        markers = [marker for line in lines if (marker := parse_review_marker(line))]
        if not markers:
            continue
        address = review.get("html_url")
        if len(markers) != 1:
            raise IssueError(
                f"{reference}: {address} has more than one nightly review marker"
            )
        blocks = review_blocks(lines)
        if len(blocks) != 1:
            raise IssueError(
                f"{reference}: {address}: expected exactly one review result block, found {len(blocks)}"
            )
        result = blocks[0]
        marker_issue, round_number = markers[0]
        if marker_issue != result["issue"]:
            raise IssueError(
                f"{reference}: {address}: its marker names issue {marker_issue} but its result names issue {result['issue']}"
            )
        if result["repo"] != repo:
            raise IssueError(
                f"{reference}: {address}: its result names repository {result['repo']}, not {repo}"
            )
        rounds.append((round_number, address, result))
    if not rounds:
        raise IssueError(
            f"{reference}: no review by {bot} carries a nightly review marker"
        )
    return reference, rounds, max(round_number for round_number, _, _ in rounds), repo


def debt_rounds(name, reviews, final_round, pr_repo, dry_run):
    by_number = {}
    for number, address, result in reviews:
        by_number.setdefault(number, []).append((address, result))
    for number in sorted(by_number):
        if len(by_number[number]) > 1:
            addresses = [address for address, _ in by_number[number]]
            raise IssueError(
                f"{name}: round {number} appears in more than one review: {' and '.join(addresses)}"
            )
    for number in range(1, final_round + 1):
        if number not in by_number:
            raise IssueError(f"{name}: round {number} is missing")
    reviews = [(number, *by_number[number][0]) for number in range(1, final_round + 1)]
    result = reviews[-1][2]
    if result["verdict"] != "pass":
        raise IssueError(
            f"{name}: the final round's verdict is {result['verdict']}; leftovers are filed once the build passes"
        )
    for number, address, prior in reviews[:-1]:
        if any(prior[key] != result[key] for key in ("repo", "issue", "item")):
            raise IssueError(
                f"{name}: {address} names a different repository, issue or item"
            )
    leftovers = []
    for round_number, round_name, round_result in reviews:
        findings = round_result["findings"]
        if not isinstance(findings, list):
            raise IssueError(f"{round_name}: findings must be a list")
        leftovers.extend(
            (round_number, finding)
            for finding in findings
            if isinstance(finding, dict)
            and finding.get("severity") == "non_blocking"
            and finding.get("breaks_test_case") == "none"
        )
    if not leftovers:
        print(f"{name}: no leftover findings; nothing opened")
        return 0
    repo, number, item = result["repo"], result["issue"], result["item"]
    if (
        not isinstance(repo, str)
        or repo.count("/") != 1
        or type(number) is not int
        or number < 1
        or not isinstance(item, str)
        or not item
    ):
        raise IssueError(f"{name}: review result has invalid repo, issue or item")
    children = api(f"repos/{repo}/issues/{number}/sub_issues")
    if not isinstance(children, list):
        raise IssueError(f"{name}: GitHub returned invalid sub-issues")
    final_address = reviews[-1][1]
    for child in children:
        if isinstance(child, dict) and final_address in (child.get("body") or ""):
            raise IssueError(
                f"{name}: #{child['number']} already files this review's leftovers"
            )
    for _, round_name, _ in reviews[:-1]:
        for child in children:
            if isinstance(child, dict) and round_name in (child.get("body") or ""):
                raise IssueError(
                    f"{name}: #{child['number']} already files leftovers from {round_name}"
                )
    issue = related(repo, number)
    scopes = [
        label["name"]
        for label in issue.get("labels", [])
        if label["name"].startswith("scope:")
    ]
    if len(scopes) != 1:
        raise IssueError(f"{name}: #{number} must have one scope label")
    changes = []
    for round_number, finding in leftovers:
        summary = finding.get("summary")
        if not isinstance(summary, str) or not summary:
            raise IssueError(f"{name}: leftover finding has no summary")
        prefix = f"Round {round_number}: " if final_round > 1 else ""
        location = finding.get("file")
        if location:
            location = f"{location}:{finding['line']}"
            changes.append(f"- {prefix}{location}: {summary}")
        else:
            changes.append(f"- {prefix}{summary}")
    sources = [round_name for _, round_name, _ in reviews]
    if final_round == 1:
        context = f"Non-blocking findings from {item}'s round 1 review of #{number}, in {sources[0]}."
    else:
        context = f"Non-blocking findings from {item}'s review rounds 1 to {final_round} of #{number}, in {', '.join(sources[:-1])} and {sources[-1]}."
    data = {
        "repo": repo,
        "kind": "chore",
        "title": f"Tech debt from the review of {item}",
        "scope": scopes[0],
        "parent": number,
        "labels": ["tech-debt"],
        "body": {
            "context": context,
            "changes": "\n".join(changes),
            "done": "Each finding above is fixed with a test, or closed in triage with the reason it stays.",
        },
    }
    return open_data(data, dry_run)


def debt_issue(path, dry_run):
    return debt_rounds(*file_debt_rounds(path), dry_run)


def debt_pr(reference, dry_run):
    return debt_rounds(*pr_debt_rounds(reference), dry_run)


def form_sections(body):
    """Read GitHub's issue-form heading layout and the text below each heading."""
    sections = {}
    heading = None
    for line in body.splitlines():
        if line.startswith("### "):
            heading = line[4:].strip()
            sections.setdefault(heading, [])
        elif heading is not None:
            sections[heading].append(line)
    return {name: "\n".join(lines).strip() for name, lines in sections.items()}


def stacked_branch(repo, number):
    owner, name = repo.split("/")
    cursor = None
    while True:
        response = graphql(
            LINKED_BRANCHES_QUERY, owner=owner, name=name, number=number, cursor=cursor
        )
        branches = response["data"]["repository"]["issue"]["linkedBranches"]
        for node in branches["nodes"]:
            ref = node.get("ref") if node else None
            branch = ref.get("name") if ref else None
            if branch and branch.startswith("agent/"):
                endpoint = f"repos/{repo}/pulls?" + urlencode(
                    {"state": "open", "head": f"{owner}:{branch}"}
                )
                if api(endpoint):
                    return branch
        if not branches["pageInfo"]["hasNextPage"]:
            return None
        cursor = branches["pageInfo"]["endCursor"]


def closing_pull(repo, number):
    owner, name = repo.split("/")
    cursor = None
    while True:
        response = graphql(
            CLOSING_PULLS_QUERY, owner=owner, name=name, number=number, cursor=cursor
        )
        pulls = response["data"]["repository"]["issue"][
            "closedByPullRequestsReferences"
        ]
        for node in pulls["nodes"]:
            repository = node.get("repository") if node else None
            if (
                node
                and node.get("state") == "OPEN"
                and repository
                and repository.get("nameWithOwner") == repo
            ):
                return node
        if not pulls["pageInfo"]["hasNextPage"]:
            return None
        cursor = pulls["pageInfo"]["endCursor"]


def ready_issue(reference, check, stacked_on=(), proposed_with=()):
    if stacked_on and not check:
        raise IssueError("--stacked-on needs --check")
    if proposed_with and not check:
        raise IssueError("--proposed-with needs --check")
    for stacked in stacked_on:
        if not re.fullmatch(r"[^/#]+/[^/#]+#[1-9][0-9]*", stacked):
            raise IssueError("--stacked-on must be owner/repo#number")
    for proposed in proposed_with:
        if not re.fullmatch(r"[^/#]+/[^/#]+#[1-9][0-9]*", proposed):
            raise IssueError("--proposed-with must be owner/repo#number")
        if proposed in stacked_on:
            raise IssueError(
                f"{proposed} is named by both --stacked-on and --proposed-with"
            )
    if reference.count("#") != 1:
        raise IssueError("issue must be owner/repo#number")
    repo, number_text = reference.split("#")
    if (
        repo.count("/") != 1
        or not all(repo.split("/"))
        or not number_text.isdigit()
        or int(number_text) < 1
    ):
        raise IssueError("issue must be owner/repo#number")
    number = int(number_text)
    try:
        _, _, _, repository_labels = load()
        boards = load_boards()
    except ConfigError as error:
        raise IssueError(str(error)) from error
    if repo not in boards:
        raise IssueError(f"no board mapping for {repo}")
    issue = related(repo, number)
    board = boards[repo]
    issue_url = issue["html_url"]
    response, item = card_read(board, issue_url)
    project_id, status_id, ready_id = board_data(response, board, "Ready")
    if item is None:
        raise IssueError(f"{reference} is not on its repository's board")

    source, files = form_files(repo)
    forms = [read_form(source, file["name"]) for file in files.values()]
    labels = [label["name"] for label in issue.get("labels", [])]
    types = [label for label in labels if label.startswith("type:")]
    matched = [
        form
        for form in forms
        if any(label in types for label in form.get("labels", []))
    ]
    form = matched[0] if len(types) == 1 and len(matched) == 1 else None
    scope_labels = set(repository_labels.get(repo, {}))
    scopes = [label for label in labels if label.startswith("scope:")]
    output = []
    unmet = False

    def report(ok, name, detail=""):
        nonlocal unmet
        output.append(f"{'met' if ok else 'unmet'}: {name}{detail}")
        unmet |= not ok

    report(
        len(types) == 1 and form is not None,
        "one type: label",
        " (" + ", ".join(types) + ")" if types and len(types) != 1 else "",
    )
    report(
        not scope_labels or len(scopes) == 1 and scopes[0] in scope_labels,
        "a scope: label" if scope_labels else "scope: label not required",
        " (" + ", ".join(scopes) + ")"
        if scopes and (len(scopes) != 1 or scopes[0] not in scope_labels)
        else "",
    )

    def required_labels(candidate):
        return {
            field["attributes"]["label"]
            for field in candidate["body"]
            if field.get("type") != "markdown"
            and field.get("validations", {}).get("required")
        }

    required = (
        required_labels(form)
        if form
        else set.intersection(*(required_labels(candidate) for candidate in forms))
        if forms
        else set()
    )
    sections = form_sections(issue.get("body") or "")
    missing = sorted(
        label
        for label in required
        if not sections.get(label) or sections[label] == "_No response_"
    )
    if missing:
        for label in missing:
            report(False, label)
    else:
        report(True, "required form sections")

    values = {
        "Priority": item["priority"].get("name")
        if isinstance(item.get("priority"), dict)
        else None,
        "Size": item["size"].get("name")
        if isinstance(item.get("size"), dict)
        else None,
        "Estimate": item["estimate"].get("number")
        if isinstance(item.get("estimate"), dict)
        else None,
    }
    for field in ("Priority", "Size", "Estimate"):
        report(values.get(field) not in (None, ""), field)
    try:
        parent = api(f"repos/{repo}/issues/{number}/parent")
    except IssueError as error:
        if "No parent issue found" in str(error) and "404" in str(error):
            parent = None
        else:
            raise
    report(bool(issue.get("milestone") or parent), "milestone or parent")
    blockers = api(f"repos/{repo}/issues/{number}/dependencies/blocked_by")
    if not isinstance(blockers, list):
        raise IssueError(f"{reference}: blocked_by response is not a list")
    open_blockers = [blocker for blocker in blockers if blocker.get("state") == "open"]
    named_stacked = set(stacked_on)
    named_proposed = set(proposed_with)
    if open_blockers:
        for blocker in open_blockers:
            blocker_repo = blocker["repository"]["full_name"]
            blocker_ref = f"{blocker_repo}#{blocker['number']}"
            if blocker_ref not in named_stacked and blocker_ref not in named_proposed:
                report(False, f"open blocker {blocker_ref}")
                continue
            if blocker_ref in named_stacked:
                named_stacked.remove(blocker_ref)
                proposed = False
            else:
                named_proposed.remove(blocker_ref)
                proposed = True
            if blocker_repo != repo:
                report(False, f"open blocker {blocker_ref} is in another repository")
                continue
            if proposed:
                _, blocker_card = card_read(board, blocker["html_url"])
                status = blocker_card.get("status") if blocker_card else None
                status_name = status.get("name") if isinstance(status, dict) else None
                if blocker_card is None:
                    where = "no card on this board"
                else:
                    where = status_name or "no Status"
                if status_name == "Proposed":
                    report(
                        True,
                        f"open blocker {blocker_ref} is in Proposed beside this issue",
                    )
                else:
                    report(
                        False,
                        f"open blocker {blocker_ref} is not in Proposed ({where})",
                    )
                continue
            branch = stacked_branch(blocker_repo, blocker["number"])
            if branch:
                report(
                    True,
                    f"open blocker {blocker_ref} sits lower in this stack on {branch}",
                )
            else:
                pull = closing_pull(blocker_repo, blocker["number"])
                if pull:
                    report(
                        True,
                        f"open blocker {blocker_ref} sits lower in this stack in pull request #{pull['number']} from {pull['headRefName']}",
                    )
                else:
                    report(
                        False,
                        f"open blocker {blocker_ref} has no open pull request in this repository from a linked agent/ branch or with a closing reference",
                    )
    else:
        report(True, "no open blocking issues")
    for stacked in stacked_on:
        if stacked in named_stacked:
            report(False, f"stacked-on {stacked} is not an open blocker of this issue")
            named_stacked.remove(stacked)
    for proposed in proposed_with:
        if proposed in named_proposed:
            report(
                False, f"proposed-with {proposed} is not an open blocker of this issue"
            )
            named_proposed.remove(proposed)
    architecture = values.get("Size") == "Architecture"
    design = any(
        line.startswith("Design: ") for line in (issue.get("body") or "").splitlines()
    )
    report(
        not architecture or design,
        "Architecture design link"
        if architecture and design
        else "Architecture design link not required"
        if not architecture
        else "Design: line",
    )
    if unmet:
        print("\n".join(output))
        return 1
    if not check:
        writer = CardWriter(repo)
        writer.check(project_id)
        writer.select(project_id, status_id, ready_id, item["id"])
        output.append(f"set Status Ready on {reference}")
    else:
        output.append(f"ready: {reference}")
    print("\n".join(output))
    return 0


def rig(*args):
    result = subprocess.run(["rig", *args], capture_output=True, text=True)
    if result.returncode:
        raise IssueError(
            result.stderr.strip()
            or result.stdout.strip()
            or f"rig exit {result.returncode}"
        )
    if args[:2] == ("queue", "update"):
        return result.stdout
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise IssueError(f"rig returned invalid JSON for {' '.join(args)}") from error


def search_issues(query):
    page = 1
    while True:
        response = api(
            "search/issues?" + urlencode({"q": query, "per_page": 100, "page": page})
        )
        if not isinstance(response, dict) or not isinstance(
            response.get("items"), list
        ):
            raise IssueError("GitHub issue search returned no items list")
        yield from response["items"]
        if len(response["items"]) < 100:
            return
        page += 1


TOKEN = re.compile(r"""[^\s"'`<>()\[\]{},;]+""")
ADDRESS = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?!\d|\.\d)")


def _upstream_match_details(value, rules):
    checks = [
        (
            "a personal name",
            [
                (r"(?<!\w)" + re.escape(x) + r"(?!\w)", 0)
                for x in rules["personal_names"]
            ],
        ),
        (
            "a seat address",
            [
                (r"(?<![\w.-])[\w.-]+@" + re.escape(x) + r"(?![\w-])", re.I)
                for x in rules["rigs"]
            ]
            + [(r"(?<!\w)" + re.escape(x) + r"(?!\w)", re.I) for x in rules["words"]],
        ),
        ("an attribution line", [(re.escape(x), re.I) for x in rules["attribution"]]),
        ("a secret", [(x, 0) for x in rules["secret_patterns"]]),
        ("a private path", [(re.escape(x), 0) for x in rules["private_paths"]]),
        ("a hostname", [(re.escape(x), re.I) for x in rules["hostnames"]]),
    ]
    found = []
    for kind_order, (kind, patterns) in enumerate(checks):
        for pattern_order, (pattern, flags) in enumerate(patterns):
            for match in re.finditer(pattern, value, flags):
                found.append(
                    (kind_order, pattern_order, match.start(), kind, match.group())
                )
    for match in ADDRESS.finditer(value):
        try:
            address = ipaddress.ip_address(match.group())
        except ValueError:
            continue
        if (
            address.is_private or address in ipaddress.ip_network("100.64.0.0/10")
        ) and not (address.is_loopback or address.is_unspecified):
            found.append((6, 0, match.start(), "a private address", match.group()))
    return found


def upstream_matches(value, rules):
    """Return every refused-text match in display order."""
    return [
        (kind, match, start)
        for _, _, start, kind, match in sorted(
            _upstream_match_details(value, rules), key=lambda x: (x[2], x[0], x[1])
        )
    ]


def text_problems(field, value, rules):
    if not isinstance(value, str):
        return []
    first = {}
    for kind_order, pattern_order, start, kind, match in _upstream_match_details(
        value, rules
    ):
        key = (pattern_order, start) if kind_order < 6 else (start, 0)
        if kind_order not in first or key < first[kind_order][0]:
            first[kind_order] = (key, kind, match)
    return [
        f'{field} has {first[index][1]}: "{first[index][2]}"' for index in sorted(first)
    ]


def _git_bytes(*args, input=None, allow_no_match=False):
    env = os.environ.copy()
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_PREFIX"):
        env.pop(name, None)
    env["GIT_NO_REPLACE_OBJECTS"] = "1"
    run = subprocess.run(["git", *args], input=input, capture_output=True, env=env)
    if run.returncode and not (allow_no_match and run.returncode == 1):
        detail = run.stderr.decode("utf-8", "backslashreplace").strip().split("\n")[0]
        raise IssueError(detail or f"git {' '.join(args)} exited {run.returncode}")
    return run.stdout


def _git_lines(*args):
    return [part for part in _git_bytes(*args).split(b"\n") if part]


def _path(raw):
    return raw.decode("utf-8", "backslashreplace")


def _raw_entries(*commits):
    fields = iter(
        _git_bytes(
            "diff-tree", "-r", "-z", "-M", "--raw", "--no-commit-id", "--root", *commits
        ).split(b"\0")
    )
    entries = []
    # Every record ends with a NUL, so the last field is empty.
    while header := next(fields):
        status = header.rsplit(b" ", 1)[-1][:1]
        if not header.startswith(b":") or status not in (
            b"A",
            b"C",
            b"R",
            b"M",
            b"D",
            b"T",
        ):
            raise IssueError(f"{commits[-1]}: invalid raw diff entry")
        path = next(fields)
        if status in (b"R", b"C"):
            path = next(fields)
        entries.append((status, path))
    return entries


def _binary_entries(*commits):
    fields = iter(
        _git_bytes(
            "diff-tree",
            "-r",
            "-z",
            "-M",
            "--numstat",
            "--no-commit-id",
            "--root",
            *commits,
        ).split(b"\0")
    )
    binary = []
    while first := next(fields):
        binary.append(first.startswith(b"-\t-\t"))
        # A renamed file's old and new names follow in fields of their own.
        if first.endswith(b"\t"):
            next(fields)
            next(fields)
    return binary


def _patch_sections(*commits):
    data = _git_bytes(
        "diff-tree",
        "-r",
        "-p",
        "-U0",
        "-M",
        "--no-color",
        "--no-ext-diff",
        "--no-textconv",
        "--no-relative",
        "--src-prefix=a/",
        "--dst-prefix=b/",
        "--no-commit-id",
        "--root",
        *commits,
    )
    sections = []
    for line in data.split(b"\n"):
        if line.startswith(b"diff --git "):
            sections.append([])
        if sections:
            sections[-1].append(line)
    return sections


def _added_lines(section):
    """Yield the number and content of each line a file's patch adds."""
    line_no = None
    for line in section:
        hunk = re.match(rb"@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@", line)
        if hunk:
            line_no = int(hunk.group(1))
        elif line_no is not None:
            if line.startswith(b"+"):
                yield line_no, line[1:]
                line_no += 1
            elif line.startswith(b" "):
                line_no += 1


def _changes(sha, *parent):
    """Map each file a commit changes to whether it is new, whether it is binary, and its added lines.

    Without a parent, the commit is compared with its own.
    """
    entries = _raw_entries(*parent, sha)
    binary = _binary_entries(*parent, sha)
    sections = _patch_sections(*parent, sha)
    # A file that changes its type has two parts in the patch: the old one deleted, the new one added.
    types = sum(status == b"T" for status, _ in entries)
    if len(sections) != len(entries) + types or len(binary) != len(entries):
        raise IssueError(f"{sha}: diff sections don't match the file list")
    parts = iter(sections)
    changes = {}
    for (status, path), is_binary in zip(entries, binary):
        if status == b"T":
            next(parts)
        is_new = status in (b"A", b"C", b"R")
        changes[path] = (is_new, is_binary, dict(_added_lines(next(parts))))
    return changes


def _merge_changes(sha, parents):
    """Return what a merge itself adds: only what is added against each parent."""
    first, second = (_changes(sha, _path(parent)) for parent in parents)
    changes = {}
    for path, (is_new, is_binary, lines) in first.items():
        if path not in second:
            continue
        also_new, also_binary, others = second[path]
        # A binary parent shows none of its lines, so it can't account for any of the merge's.
        if is_binary:
            lines = others
        elif not also_binary:
            lines = {number: lines[number] for number in lines if number in others}
        changes[path] = (is_new and also_new, is_binary and also_binary, lines)
    return changes


def _is_base_merge(parents, base):
    """Whether a merge only brings in commits the base already has."""
    return len(parents) == 2 and not _git_bytes(
        "rev-list", _path(parents[1]), f"^{base}"
    )


def _commit_parts(sha, base, out):
    raw = _git_bytes("cat-file", "commit", sha)
    if b"\n\n" not in raw:
        raise IssueError(f"{sha}: commit has no message separator")
    header, message = raw.split(b"\n\n", 1)
    fields = {}
    for line in header.split(b"\n"):
        if line.startswith(b" "):
            continue
        name, _, value = line.partition(b" ")
        key = _path(name)
        fields.setdefault(key, []).append(value)
        if key not in ("tree", "parent", "author", "committer", "encoding"):
            out.append(f"{sha} has a header the check doesn't read: {key}")
    for key in ("tree", "author", "committer", "encoding"):
        count = len(fields.get(key, []))
        if (key == "encoding" and count > 1) or (key != "encoding" and count != 1):
            quantity = "at most one" if key == "encoding" else "exactly one"
            out.append(f"{sha} must have {quantity} {key} header")
    parents = fields.get("parent", [])
    refused_merge = len(parents) > 1 and not _is_base_merge(parents, base)
    if refused_merge:
        out.append(f"{sha} is a merge commit; rebase onto {base} instead")
    encodings = fields.get("encoding", [])
    bad_encoding = False
    for value in encodings:
        if value.lower() != b"utf-8":
            out.append(f"{sha} has encoding {_path(value)}; only UTF-8 can be checked")
            bad_encoding = True
    return fields, message, refused_merge, bad_encoding


def _identity_value(value):
    raw = re.sub(rb" [0-9]+ [+-][0-9]{4}$", b"", value)
    return raw.decode("utf-8", "backslashreplace")


def _base_has_token(token, base, cache):
    if token not in cache:
        lines = _git_bytes(
            "grep",
            "--no-line-number",
            "--no-column",
            "--no-color",
            "-h",
            "-F",
            "-I",
            "-e",
            token,
            base,
            "--",
            allow_no_match=True,
        )
        cache[token] = any(
            token
            in (
                item.group()
                for item in TOKEN.finditer(line.decode("utf-8", "backslashreplace"))
            )
            for line in lines.split(b"\n")
        )
    return cache[token]


def _line_findings(where, value, rules, out, *, base=None, cache=None):
    refused = 0
    added_refusal = False
    tokens = list(TOKEN.finditer(value)) if base is not None else []
    for kind, match, start in upstream_matches(value, rules):
        exempt = False
        if base is not None and kind in (
            "a seat address",
            "a private path",
            "a hostname",
            "a private address",
        ):
            for token in tokens:
                if token.start() <= start and start + len(match) <= token.end():
                    exempt = _base_has_token(token.group(), base, cache)
                    break
        prefix = f"exempt (in {base}): " if exempt else ""
        out.append(f'{prefix}{where} has {kind}: "{match}"')
        if not exempt:
            refused += 1
            added_refusal = base is not None
    return refused, added_refusal


def _check_commit(object_id, base, rules, out, cache):
    sha = _git_bytes("rev-parse", "--short=7", object_id).decode().strip()
    before = len(out)
    fields, message, refused_merge, bad_encoding = _commit_parts(sha, base, out)
    refused = len(out) - before
    identity_refused = False
    for key in ("author", "committer"):
        for value in fields.get(key, []) if len(fields.get(key, [])) == 1 else []:
            actual = _identity_value(value)
            if actual != rules["author"]:
                out.append(f'{sha} {key} is "{actual}", not "{rules["author"]}"')
                refused += 1
                identity_refused = True
    if not bad_encoding:
        try:
            decoded = message.decode("utf-8")
        except UnicodeDecodeError:
            out.append(f"{sha} message is not valid UTF-8")
            refused += 1
        else:
            for number, line in enumerate(decoded.split("\n"), 1):
                count, _ = _line_findings(f"{sha} message:{number}", line, rules, out)
                refused += count
    added_refusal = False
    parents = fields.get("parent", [])
    if refused_merge:
        changes = {}
    elif len(parents) > 1:
        changes = _merge_changes(sha, parents)
    else:
        changes = _changes(sha)
    for raw_path, (is_new, is_binary, lines) in changes.items():
        path = _path(raw_path)
        if is_new:
            try:
                raw_path.decode("utf-8")
            except UnicodeDecodeError:
                out.append(f"{sha} path {path} is not valid UTF-8")
                refused += 1
            else:
                count, _ = _line_findings(f"{sha} path {path}", path, rules, out)
                refused += count
        if is_binary:
            out.append(f"{sha} {path} is binary and can't be checked")
            refused += 1
        for line_no, line in lines.items():
            try:
                value = line.decode("utf-8")
            except UnicodeDecodeError:
                out.append(f"{sha} {path}:{line_no} is not valid UTF-8")
                refused += 1
            else:
                count, refused_here = _line_findings(
                    f"{sha} {path}:{line_no}",
                    value,
                    rules,
                    out,
                    base=base,
                    cache=cache,
                )
                refused += count
                added_refusal |= refused_here
    return refused, identity_refused, added_refusal


def check_upstream(arguments):
    try:
        rules = load_upstream()
        out = []
        problems = 0
        identities = 0
        added_refusal = False
        seen = set()
        cache = {}
        refs = []
        if arguments.range:
            refs.append((arguments.range, arguments.ref))
        if arguments.pre_push:
            for line in sys.stdin.buffer.read().split(b"\n"):
                if not line:
                    continue
                parts = line.split()
                if len(parts) != 4:
                    raise IssueError("check-upstream: invalid pre-push line")
                local_ref, local_sha, remote_ref, _ = parts
                if set(local_sha) == {48}:
                    continue
                remote = remote_ref.decode("utf-8", "backslashreplace")
                if not remote.startswith("refs/heads/"):
                    out.append(
                        f"{remote} is not a branch; only branches are pushed upstream"
                    )
                    problems += 1
                    continue
                object_id = local_sha.decode("ascii")
                if _git_bytes("cat-file", "-t", object_id).strip() != b"commit":
                    raise IssueError(f"{object_id} is not a commit")
                refs.append(
                    (f"{arguments.base}..{object_id}", remote[len("refs/heads/") :])
                )
        for revision, branch in refs:
            for object_id in _git_lines("rev-list", "--reverse", revision):
                if object_id in seen:
                    continue
                seen.add(object_id)
                count, identity, added = _check_commit(
                    object_id.decode("ascii"), arguments.base, rules, out, cache
                )
                problems += count
                identities += identity
                added_refusal |= added
            if branch is None:
                branch = (
                    _git_bytes(
                        "symbolic-ref", "--short", "-q", "HEAD", allow_no_match=True
                    )
                    .decode()
                    .strip()
                )
            if branch:
                count, _ = _line_findings("branch", branch, rules, out)
                problems += count
        for file in arguments.text:
            try:
                value = Path(file).read_bytes().decode("utf-8")
            except (OSError, UnicodeDecodeError) as error:
                raise IssueError(f"{file}: {error}") from error
            for number, line in enumerate(value.split("\n"), 1):
                count, _ = _line_findings(f"{file}:{number}", line, rules, out)
                problems += count
        if problems:
            if seen and identities > len(seen) / 2:
                out.append(
                    f"hint: most commits have another identity; is {arguments.base} fetched and the branch rebased onto it?"
                )
            if added_refusal:
                out.append(
                    f"hint: an added line passes only with values the rules allow or whole tokens already in {arguments.base}"
                )
            out.append(
                f"upstream check failed: {problems} problems in {len(seen)} commits"
            )
            print("\n".join(out))
            return 1
        out.append(
            f"upstream check passed: {len(seen)} commits, {len(arguments.text)} text files"
        )
        print("\n".join(out))
        return 0
    except (IssueError, ConfigError) as error:
        print(error, file=sys.stderr)
        return 2
    except Exception as error:
        print(
            f"check-upstream: internal error: {type(error).__name__}: {error}",
            file=sys.stderr,
        )
        return 2


def tracking_issue(data, board_repo, upstream_url):
    quoted = f"{data.get('title')}\n{data.get('body')}".splitlines()
    tracking = {
        "repo": board_repo,
        "kind": "chore",
        "title": f"Upstream: {data.get('title')}",
        "labels": ["upstream"],
        "body": {
            "context": f"Filed upstream as {upstream_url} with approval {data.get('approval')}.",
            "changes": "\n".join("> " + line for line in quoted),
            "done": f"{data.get('repo')} resolves or declines the request, and this issue closes with the outcome.",
        },
    }
    if "tracking_scope" in data:
        tracking["scope"] = data["tracking_scope"]
    return tracking


def upstream_data(data, dry_run):
    try:
        owners, exceptions, _, _ = load()
        boards = load_boards()
        rules = load_upstream()
    except ConfigError as error:
        raise IssueError(str(error)) from error
    problems = [
        f"unknown file key {key}"
        for key in sorted(
            set(data)
            - {
                "repo",
                "title",
                "body",
                "approval",
                "tracking",
                "tracking_scope",
                "labels",
            }
        )
    ]
    for key in ("title", "body", "approval", "tracking"):
        if not isinstance(data.get(key), str) or not data[key].strip():
            problems.append(f"{key} must be a nonempty string")
    repo = data.get("repo")
    well_formed_repo = (
        isinstance(repo, str) and repo.count("/") == 1 and all(repo.split("/"))
    )
    valid_repo = well_formed_repo
    if not well_formed_repo:
        problems.append("repo must be owner/name")
    elif (
        repo.casefold() in {name.casefold() for name in boards}
        or repo.casefold() in {name.casefold() for name in exceptions}
        or repo.split("/", 1)[0].casefold() in {name.casefold() for name in owners}
    ):
        problems.append(f"{repo} is one of ours; use issue.py open")
        valid_repo = False
    labels = data.get("labels", [])
    if not isinstance(labels, list) or not all(
        isinstance(label, str) and label.strip() for label in labels
    ):
        problems.append("labels must be a list of label names")
        labels = []
    approval = data.get("approval")
    if isinstance(approval, str) and approval.strip():
        try:
            row = rig("queue", "show", approval, "--full", "--json")
        except IssueError:
            problems.append(f"approval {approval} not found")
        else:
            source = row.get("sourceSession")
            destination = row.get("destinationSession")
            body = row.get("body")
            try:
                seat = rig("whoami", "--json")["identity"]["senderAddress"]
            except IssueError as error:
                problems.append(str(error))
                seat = None
            except (KeyError, TypeError):
                problems.append("rig whoami returned no seat address")
                seat = None
            if source != rules["approver"]:
                problems.append(
                    f"approval {approval} comes from {source}, not {rules['approver']}"
                )
            if seat is not None and destination != seat:
                problems.append(
                    f"approval {approval} is addressed to {destination}, not {seat}"
                )
            if not isinstance(body, str) or "upstream" not in body.casefold():
                problems.append(f"approval {approval} doesn't say upstream")
            if well_formed_repo and (
                not isinstance(body, str) or repo.casefold() not in body.casefold()
            ):
                problems.append(f"approval {approval} doesn't name {repo}")
        for owner in owners:
            for issue in search_issues(
                f"user:{owner} label:upstream is:issue {approval}"
            ):
                if approval.casefold() in json.dumps(issue).casefold():
                    problems.append(
                        f"approval {approval} already filed {issue['html_url']}"
                    )
                    break
            if any(
                problem.startswith(f"approval {approval} already filed")
                for problem in problems
            ):
                break
    if valid_repo:
        if isinstance(data.get("title"), str) and data["title"].strip():
            for issue in search_issues(
                f"repo:{repo} is:issue author:@me in:title {data['title']}"
            ):
                if issue.get("title") == data["title"]:
                    problems.append(
                        f"{repo} already has {issue['html_url']} with this title"
                    )
                    break
        for label in labels:
            try:
                api(f"repos/{repo}/labels/{quote(label, safe='')}")
            except IssueError as error:
                if "404" in str(error):
                    problems.append(f"label {label} doesn't exist in {repo}")
                else:
                    raise
    tracking = data.get("tracking")
    if isinstance(tracking, str) and tracking.strip():
        board_repo = next(
            (name for name in boards if name.casefold() == tracking.casefold()), None
        )
        if board_repo is None:
            problems.append(f"tracking {tracking} has no board mapping")
        else:
            planned = tracking_issue(data, board_repo, "<upstream link>")
            with redirect_stdout(io.StringIO()) as captured:
                status = open_data(planned, True)
            if status:
                problems.extend(captured.getvalue().splitlines())
    for field in ("title", "body"):
        problems.extend(text_problems(field, data.get(field), rules))
    if problems:
        print("\n".join(problems))
        return 2
    if dry_run:
        print(
            f"Would call: POST repos/{repo}/issues {json.dumps({'title': data['title'], 'body': data['body'], 'labels': labels}, ensure_ascii=False)}"
        )
        with redirect_stdout(io.StringIO()) as captured:
            status = open_data(planned, True)
        print(captured.getvalue(), end="")
        if status:
            return status
        print(
            f"Would call: rig queue update {approval} --note Filed upstream: <upstream link>; tracking: <tracking link>"
        )
        return 0
    try:
        created = api(
            f"repos/{repo}/issues",
            payload={"title": data["title"], "body": data["body"], "labels": labels},
        )
        try:
            upstream_url = created["html_url"]
        except (KeyError, TypeError) as error:
            raise IssueError("created issue response has no link") from error
    except IssueError as error:
        print(f"upstream issue creation failed: {error}")
        return 1
    print(f"filed upstream: {upstream_url}")
    try:
        # The card account was checked before the public issue was filed. A passing
        # GitHub error at a second check would leave that issue without its tracker.
        tracking_url = open_data(
            tracking_issue(data, board_repo, upstream_url),
            False,
            return_link=True,
            check_writer=False,
        )
    except IssueError as error:
        print(f"tracking issue failed: {error}")
        return 1
    print(f"tracking: {tracking_url}")
    try:
        rig(
            "queue",
            "update",
            approval,
            "--note",
            f"Filed upstream: {upstream_url}; tracking: {tracking_url}",
        )
    except IssueError as error:
        print(f"approval note failed: {error}")
        return 1
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    opener = commands.add_parser("open", help="create a checked issue from a TOML file")
    opener.add_argument("file")
    opener.add_argument("--dry-run", action="store_true")
    upstream_parser = commands.add_parser(
        "upstream", help="file an approved issue outside our boards"
    )
    upstream_parser.add_argument("file")
    upstream_parser.add_argument("--dry-run", action="store_true")
    check_parser = commands.add_parser(
        "check-upstream", help="check text before publishing upstream"
    )
    check_parser.add_argument("--base")
    modes = check_parser.add_mutually_exclusive_group()
    modes.add_argument("--range")
    modes.add_argument("--pre-push", action="store_true")
    check_parser.add_argument("--ref")
    check_parser.add_argument("--text", action="append", default=[])
    debt_parser = commands.add_parser(
        "debt", help="file a build's review leftovers from its final round"
    )
    debt_parser.add_argument("review_handoff", nargs="?")
    debt_parser.add_argument(
        "--pr", help="a pull request whose bot reviews hold the rounds"
    )
    debt_parser.add_argument("--dry-run", action="store_true")
    ready_parser = commands.add_parser(
        "ready", help="check an issue's Definition of Ready"
    )
    ready_parser.add_argument("issue")
    ready_parser.add_argument("--check", action="store_true")
    ready_parser.add_argument(
        "--stacked-on",
        action="append",
        default=[],
        help="an open blocker that sits lower in this stack; needs --check",
    )
    ready_parser.add_argument(
        "--proposed-with",
        action="append",
        default=[],
        help="an open blocker whose card is in Proposed beside this one; needs --check",
    )
    arguments = parser.parse_args(argv)
    if arguments.command == "check-upstream":
        if not (arguments.range or arguments.pre_push or arguments.text):
            check_parser.error("one of --range, --pre-push or --text is required")
        if (arguments.range or arguments.pre_push) and not arguments.base:
            check_parser.error("--base is required with --range or --pre-push")
        return check_upstream(arguments)
    try:
        if arguments.command == "upstream":
            return upstream_data(read_input(arguments.file), arguments.dry_run)
        if arguments.command == "ready":
            return ready_issue(
                arguments.issue,
                arguments.check,
                arguments.stacked_on,
                arguments.proposed_with,
            )
        if arguments.command == "debt":
            if bool(arguments.review_handoff) == bool(arguments.pr):
                raise IssueError("debt takes a review file or --pr, exactly one")
            if arguments.pr:
                return debt_pr(arguments.pr, arguments.dry_run)
            return debt_issue(arguments.review_handoff, arguments.dry_run)
        return open_issue(arguments.file, arguments.dry_run)
    except IssueError as error:
        print(error)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
