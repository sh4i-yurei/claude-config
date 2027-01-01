"""A stand-in for `gh api graphql` that keeps one project board in memory.

It parses and checks each request against GitHub's own names and types, so a query that GitHub
would refuse is refused here too, and the tests never depend on how a query is written.
"""

import itertools
import json
import subprocess

from graphql import (
    GraphQLError,
    OperationType,
    build_schema,
    get_operation_ast,
    graphql_sync,
    parse,
)

SCHEMA = build_schema(
    """
    scalar URI
    scalar DateTime
    scalar Date
    scalar HTML
    scalar BigInt
    interface Node { id: ID! }
    enum ProjectV2ItemArchivedState { ARCHIVED NOT_ARCHIVED }
    enum ProjectV2FieldType { TITLE TEXT SINGLE_SELECT }
    enum IssueState { OPEN CLOSED }
    enum IssueTimelineItemsItemType { LABELED_EVENT PROJECT_V2_ITEM_STATUS_CHANGED_EVENT }
    enum IssueStateReason { REOPENED NOT_PLANNED COMPLETED DUPLICATE }
    interface Actor { login: String! }
    type User implements Actor & ProjectV2Owner { login: String! projectV2(number: Int!): ProjectV2 }
    interface ProjectV2Owner { projectV2(number: Int!): ProjectV2 }
    interface RepositoryOwner { login: String! }
    type Organization implements ProjectV2Owner & RepositoryOwner {
      login: String! projectV2(number: Int!): ProjectV2
    }
    interface UniformResourceLocatable { url: URI! }
    interface ProjectV2FieldCommon { id: ID! name: String! dataType: ProjectV2FieldType! }
    type ProjectV2Field implements ProjectV2FieldCommon {
      id: ID! name: String! dataType: ProjectV2FieldType!
    }
    type ProjectV2SingleSelectField implements ProjectV2FieldCommon {
      id: ID! name: String! dataType: ProjectV2FieldType!
      options: [ProjectV2SingleSelectFieldOption!]!
    }
    type ProjectV2SingleSelectFieldOption { id: String! name: String! }
    union ProjectV2FieldConfiguration = ProjectV2Field | ProjectV2SingleSelectField
    type FieldConnection { nodes: [ProjectV2FieldConfiguration] }
    type PageInfo { hasNextPage: Boolean! endCursor: String }
    type ItemConnection { pageInfo: PageInfo! nodes: [ProjectV2Item] }
    enum ProjectV2StatusUpdateStatus { INACTIVE ON_TRACK AT_RISK OFF_TRACK COMPLETE }
    enum ProjectV2StatusUpdateOrderField { CREATED_AT }
    enum OrderDirection { ASC DESC }
    input ProjectV2StatusOrder {
      field: ProjectV2StatusUpdateOrderField! direction: OrderDirection!
    }
    type ProjectV2StatusUpdate implements Node {
      id: ID! body: String bodyHTML: HTML createdAt: DateTime! creator: Actor
      fullDatabaseId: BigInt project: ProjectV2! startDate: Date
      status: ProjectV2StatusUpdateStatus targetDate: Date updatedAt: DateTime!
    }
    type StatusUpdateConnection { nodes: [ProjectV2StatusUpdate] totalCount: Int! }
    type ProjectV2 implements Node {
      id: ID! title: String! public: Boolean! viewerCanUpdate: Boolean!
      statusUpdates(
        after: String, before: String, first: Int, last: Int,
        orderBy: ProjectV2StatusOrder = {field: CREATED_AT, direction: DESC}
      ): StatusUpdateConnection!
      fields(first: Int): FieldConnection!
      items(
        first: Int, after: String,
        archivedStates: [ProjectV2ItemArchivedState] = [ARCHIVED, NOT_ARCHIVED]
      ): ItemConnection!
    }
    type ProjectV2ItemFieldSingleSelectValue { name: String updatedAt: DateTime! }
    type ProjectV2ItemStatusChangedEvent {
      actor: Actor createdAt: DateTime! previousStatus: String! status: String! project: ProjectV2
    }
    type LabeledEvent { createdAt: DateTime! }
    union IssueTimelineItems = LabeledEvent | ProjectV2ItemStatusChangedEvent
    type IssueTimelineItemsConnection { nodes: [IssueTimelineItems] }
    type ProjectV2ItemFieldTextValue { text: String }
    union ProjectV2ItemFieldValue =
      ProjectV2ItemFieldSingleSelectValue | ProjectV2ItemFieldTextValue
    type Repository { nameWithOwner: String! }
    type DraftIssue { id: ID! title: String! body: String! creator: Actor }
    type Issue implements UniformResourceLocatable {
      id: ID! url: URI! number: Int! state: IssueState! repository: Repository!
      stateReason(enableDuplicate: Boolean = false): IssueStateReason
      timelineItems(
        first: Int, last: Int, itemTypes: [IssueTimelineItemsItemType!]
      ): IssueTimelineItemsConnection!
    }
    type PullRequest implements UniformResourceLocatable {
      id: ID! url: URI! number: Int! repository: Repository!
    }
    union ProjectV2ItemContent = DraftIssue | Issue | PullRequest
    type ProjectV2Item implements Node {
      id: ID! isArchived: Boolean! createdAt: DateTime! content: ProjectV2ItemContent
      fieldValueByName(name: String!): ProjectV2ItemFieldValue
    }
    type Query {
      viewer: User!
      repositoryOwner(login: String!): Organization
      resource(url: URI!): UniformResourceLocatable
      node(id: ID!): Node
    }
    input AddProjectV2DraftIssueInput { projectId: ID! title: String! body: String }
    input AddProjectV2ItemByIdInput { projectId: ID! contentId: ID! }
    input UnarchiveProjectV2ItemInput { projectId: ID! itemId: ID! }
    input UpdateProjectV2DraftIssueInput { draftIssueId: ID! title: String body: String }
    input ClearProjectV2ItemFieldValueInput { projectId: ID! itemId: ID! fieldId: ID! }
    input ProjectV2FieldValue { text: String singleSelectOptionId: String }
    input UpdateProjectV2ItemFieldValueInput {
      projectId: ID! itemId: ID! fieldId: ID! value: ProjectV2FieldValue!
    }
    input UpdateProjectV2Input {
      clientMutationId: String projectId: ID! title: String shortDescription: String
      readme: String closed: Boolean public: Boolean
    }
    input CreateProjectV2StatusUpdateInput {
      clientMutationId: String projectId: ID! startDate: Date targetDate: Date
      status: ProjectV2StatusUpdateStatus body: String
    }
    input UpdateProjectV2StatusUpdateInput {
      clientMutationId: String statusUpdateId: ID! startDate: Date targetDate: Date
      status: ProjectV2StatusUpdateStatus body: String
    }
    type UpdateProjectV2Payload { clientMutationId: String projectV2: ProjectV2 }
    type StatusUpdatePayload {
      clientMutationId: String statusUpdate: ProjectV2StatusUpdate
    }
    type AddProjectV2DraftIssuePayload { clientMutationId: String projectItem: ProjectV2Item }
    type AddProjectV2ItemByIdPayload { clientMutationId: String item: ProjectV2Item }
    type Payload { clientMutationId: String }
    type Mutation {
      addProjectV2DraftIssue(input: AddProjectV2DraftIssueInput!): AddProjectV2DraftIssuePayload
      addProjectV2ItemById(input: AddProjectV2ItemByIdInput!): AddProjectV2ItemByIdPayload
      unarchiveProjectV2Item(input: UnarchiveProjectV2ItemInput!): Payload
      updateProjectV2DraftIssue(input: UpdateProjectV2DraftIssueInput!): Payload
      updateProjectV2ItemFieldValue(input: UpdateProjectV2ItemFieldValueInput!): Payload
      clearProjectV2ItemFieldValue(input: ClearProjectV2ItemFieldValueInput!): Payload
      updateProjectV2(input: UpdateProjectV2Input!): UpdateProjectV2Payload
      createProjectV2StatusUpdate(
        input: CreateProjectV2StatusUpdateInput!
      ): StatusUpdatePayload
      updateProjectV2StatusUpdate(
        input: UpdateProjectV2StatusUpdateInput!
      ): StatusUpdatePayload
    }
    """
)
STATUSES = ("Backlog", "Ready", "In progress", "Blocked", "Waiting on me", "Done")
BOT = "board-bot"
RECORD = "Set by program"
TEXT_FIELDS = ("Asks", "Outcome", RECORD)
# What changes the board itself and none of its cards.
SIGNS = {
    "updateProjectV2",
    "createProjectV2StatusUpdate",
    "updateProjectV2StatusUpdate",
}


class FakeGitHub:
    def __init__(self):
        self.login = BOT
        self.owner = "sh4i-yurei"
        self.number = 1
        self.board = "board"
        self.title = "Zebra"
        # The status updates, in the order in which they were made.
        self.updates = []
        self.public = False
        self.can_update = True
        self.statuses = list(STATUSES)
        self.text_fields = dict.fromkeys(TEXT_FIELDS, "TEXT")
        self.items = []
        self.issues = {}
        self.ids = itertools.count(1)
        self.requests = []
        # What was sent to change cards, and what to change the title or a status update.
        self.mutations = []
        self.signs = []
        self.events = []
        self.refuse = {}
        self.before_read = {}
        # What to do just before the title is read by itself.
        self.before_title = None
        self.built_in_status = None
        # The headers of the answers, when they are asked for.
        self.headers = {"X-Ratelimit-Remaining": "4999"}
        self.ticks = itertools.count(1)

    # What a test puts on the board, and what it reads back.

    def draft(self, body, status=None, title="Title", creator=BOT, day=1, **fields):
        number = next(self.ids)
        content = {
            "__typename": "DraftIssue",
            "id": f"draft-{number}",
            "title": title,
            "body": body,
            "creator": creator and {"__typename": "User", "login": creator},
        }
        return self._item(number, content, status, day, fields)

    def issue(self, name, state="OPEN", reason=None, kind="Issue"):
        repository, number = name.split("#")
        self.issues[name] = {
            "__typename": kind,
            "id": f"issue-{name}",
            "url": f"https://github.com/{repository}/issues/{number}",
            "number": int(number),
            "state": state,
            "reason": reason,
            "stateReason": lambda info, enableDuplicate: (
                "COMPLETED" if reason == "DUPLICATE" and not enableDuplicate else reason
            ),
            "repository": {"nameWithOwner": repository},
            "history": [],
        }
        self.issues[name]["timelineItems"] = lambda info, last, itemTypes, first=None: {
            "nodes": self.issues[name]["history"][-last:]
        }
        return self.issues[name]

    def issue_card(self, name, status=None, day=1, state="OPEN", reason=None, **fields):
        issue = self.issue(name, state, reason)
        return self._item(next(self.ids), issue, status, day, fields)

    def _item(self, number, content, status, day, fields):
        item = {
            "id": f"item-{number}",
            "isArchived": fields.pop("archived", False),
            "createdAt": f"2026-12-{day:02}T00:00:00Z",
            "content": content,
            "values": {
                "Status": status,
                RECORD: fields.pop("record", status),
                **fields,
            },
        }
        item["status_at"] = self.tick()
        item["fieldValueByName"] = lambda info, name: self._value(item, name)
        self.items.append(item)
        return item

    def update(self, status, body="", by=BOT):
        """Put a status update on the board, as an account does on its page."""
        at = self.tick()
        update = {
            "__typename": "ProjectV2StatusUpdate",
            "id": f"{self.board}-update-{next(self.ids)}",
            "status": status,
            "body": body,
            "createdAt": at,
            "updatedAt": at,
            "creator": by and {"__typename": "User", "login": by},
        }
        self.updates.append(update)
        return update

    def header(self):
        """Return the newest status update as (status, body, who made it), or None."""
        if not self.updates:
            return None
        newest = max(self.updates, key=lambda update: update["createdAt"])
        by = newest["creator"] and newest["creator"]["login"]
        return newest["status"], newest["body"], by

    def tick(self):
        """Return the time of the next change, a second after the one before."""
        minutes, seconds = divmod(next(self.ticks), 60)
        return f"2026-12-30T12:{minutes:02}:{seconds:02}Z"

    def move(self, item, status, by="sh4i-yurei", board="board"):
        """Put a card in another column, as an account does on the board's page."""
        if status == item["values"]["Status"]:
            return
        before, item["values"]["Status"] = item["values"]["Status"], status
        item["status_at"] = self.tick()
        self.history(item, before, status, by, board)

    def history(self, item, before, status, by, board="board"):
        if (item["content"] or {}).get("__typename") == "Issue":
            item["content"]["history"].append(
                {
                    "__typename": "ProjectV2ItemStatusChangedEvent",
                    "actor": by and {"__typename": "User", "login": by},
                    "createdAt": self.tick(),
                    "previousStatus": before or "",
                    "status": status,
                    "project": board and {"id": board},
                }
            )

    def cards(self):
        """Return every card as (status, name, asks, outcome), in the board's order."""
        return [
            (
                item["values"].get("Status"),
                self.name(item["content"]),
                item["values"].get("Asks"),
                item["values"].get("Outcome"),
            )
            for item in self.items
        ]

    @staticmethod
    def name(content):
        if content is None or content["__typename"] == "DraftIssue":
            return content and content["title"]
        return f"{content['repository']['nameWithOwner']}#{content['number']}"

    def records(self):
        """Return every card as (status, what the program recorded), in the board's order."""
        return [
            (item["values"].get("Status"), item["values"].get(RECORD))
            for item in self.items
        ]

    # The program under test starts `gh` with this.

    def run(self, args, **options):
        assert args[:3] == ["gh", "api", "graphql"]
        assert not options.get("shell")
        values = {}
        self.included = "--include" in args
        flags = iter([each for each in args[3:] if each != "--include"])
        for flag, pair in zip(flags, flags, strict=True):
            name, _, value = pair.partition("=")
            assert flag in ("-f", "-F")
            values[name] = int(value) if flag == "-F" else value
        query = values.pop("query")
        self.requests.append(values)
        if "mutation" in query.split("{")[0]:
            operation = get_operation_ast(parse(query))
            changed = {each.name.value for each in operation.selection_set.selections}
            (self.signs if changed <= SIGNS else self.mutations).append(values)
            self.events.append("write")
        result = graphql_sync(
            SCHEMA, query, self, variable_values=values, middleware=[self]
        )
        return self._answer(args, result.formatted)

    def resolve(self, following, source, info, **given):
        """Fail one part of a request, and let its other parts go through as GitHub does."""
        if source is self:
            said = info.field_name
            if info.operation.operation is OperationType.MUTATION:
                said = json.dumps(given, ensure_ascii=False)
            for text, message in self.refuse.items():
                if text in said:
                    raise GraphQLError(message)
        return following(source, info, **given)

    def _answer(self, args, body):
        failed = bool(body.get("errors"))
        said = "\n".join(f"gh: {error['message']}" for error in body.get("errors", []))
        head = ""
        if self.included:
            lines = [f"{name}: {value}\n" for name, value in self.headers.items()]
            head = "HTTP/2.0 200 OK\n" + "".join(lines) + "\n"
        return subprocess.CompletedProcess(
            args, int(failed), head + json.dumps(body), said
        )

    # What GitHub does with a request. The names are GitHub's.

    def viewer(self, info):
        return {"login": self.login}

    def repositoryOwner(self, info, login):
        if login != self.owner:
            return None
        return {"__typename": "Organization", "login": login, "projectV2": self._board}

    def resource(self, info, url):
        return next((each for each in self.issues.values() if each["url"] == url), None)

    def node(self, info, id):
        if id == self.board:
            if self.before_title:
                self.before_title()
            return self._project()
        item = next((each for each in self.items if each["id"] == id), None)
        if item and id in self.before_read:
            item["values"]["Status"] = self.before_read.pop(id)
        return item and {"__typename": "ProjectV2Item", **item}

    def _board(self, info, number):
        if number != self.number:
            raise GraphQLError(
                f"Could not resolve to a ProjectV2 with the number {number}."
            )
        return self._project()

    def _project(self):
        return {
            "__typename": "ProjectV2",
            "id": self.board,
            "title": self.title,
            "statusUpdates": self._updates,
            "public": self.public,
            "viewerCanUpdate": self.can_update,
            "fields": lambda info, first: {"nodes": self._fields()[:first]},
            "items": self._page,
        }

    def _updates(self, info, orderBy, first=None):
        assert first
        newest_first = orderBy["direction"] == "DESC"
        ordered = sorted(
            self.updates, key=lambda update: update["createdAt"], reverse=newest_first
        )
        return {"nodes": ordered[:first], "totalCount": len(ordered)}

    def _fields(self):
        fields = [
            {
                "__typename": "ProjectV2SingleSelectField"
                if options
                else "ProjectV2Field",
                "id": f"field-{name}",
                "name": name,
                "dataType": kind,
                "options": options,
            }
            for name, kind, options in (
                ("Title", "TITLE", None),
                (
                    "Status",
                    "SINGLE_SELECT",
                    [{"id": f"option-{each}", "name": each} for each in self.statuses],
                )
                if self.statuses
                else ("Title", "TITLE", None),
                *((name, kind, None) for name, kind in self.text_fields.items()),
            )
        ]
        return fields

    def _page(self, info, archivedStates, first, after=None):
        assert first <= 100
        wanted = [
            item
            for item in self.items
            if ("ARCHIVED" if item["isArchived"] else "NOT_ARCHIVED") in archivedStates
        ]
        start = int(after or 0)
        end = start + first
        return {
            "nodes": wanted[start:end],
            "pageInfo": {"hasNextPage": end < len(wanted), "endCursor": str(end)},
        }

    def _value(self, item, name):
        value = item["values"].get(name)
        if not value:
            return None
        if name == "Status":
            return {
                "__typename": "ProjectV2ItemFieldSingleSelectValue",
                "name": value,
                "updatedAt": item["status_at"],
            }
        return {"__typename": "ProjectV2ItemFieldTextValue", "text": value}

    def _find(self, given, editing=True):
        assert given["projectId"] == self.board
        item = next(each for each in self.items if each["id"] == given["itemId"])
        if editing and item["isArchived"]:
            raise GraphQLError("The item is archived and cannot be updated.")
        return item

    def addProjectV2DraftIssue(self, info, input):
        assert input["projectId"] == self.board
        if not input["title"].strip() or len(input["title"]) > 1024:
            raise GraphQLError("Title is invalid")
        item = self.draft(
            input["body"],
            self.built_in_status,
            title=input["title"],
            creator=self.login,
            record=None,
        )
        return {"projectItem": item}

    def addProjectV2ItemById(self, info, input):
        assert input["projectId"] == self.board
        issue = next(e for e in self.issues.values() if e["id"] == input["contentId"])
        for item in self.items:
            if item["content"] is issue:
                item["isArchived"] = False
                return {"item": item}
        fields = {"record": None}
        item = self._item(next(self.ids), issue, self.built_in_status, 1, fields)
        return {"item": item}

    def unarchiveProjectV2Item(self, info, input):
        self._find(input, editing=False)["isArchived"] = False
        return {}

    def updateProjectV2DraftIssue(self, info, input):
        item = next(
            each
            for each in self.items
            if each["content"] and each["content"]["id"] == input["draftIssueId"]
        )
        if item["isArchived"]:
            raise GraphQLError("The item is archived and cannot be updated.")
        item["content"].update(title=input["title"], body=input["body"])
        return {}

    def updateProjectV2ItemFieldValue(self, info, input):
        item = self._find(input)
        name = input["fieldId"].removeprefix("field-")
        if name == "Status":
            option = input["value"]["singleSelectOptionId"].removeprefix("option-")
            assert option in self.statuses
            self.move(item, option, by=self.login)
        else:
            text = input["value"]["text"]
            if len(text.encode()) > 1024:
                raise GraphQLError("Text is too long")
            item["values"][name] = text
        return {}

    def clearProjectV2ItemFieldValue(self, info, input):
        self._find(input)["values"][input["fieldId"].removeprefix("field-")] = None
        return {}

    def updateProjectV2(self, info, input):
        assert input["projectId"] == self.board
        assert set(input) == {"projectId", "title"}
        if len(input["title"]) > 1024:
            raise GraphQLError("Title is too long (maximum is 1024 characters)")
        self.title = input["title"]
        return {"projectV2": self._project()}

    def createProjectV2StatusUpdate(self, info, input):
        assert input["projectId"] == self.board
        return {"statusUpdate": self.update(input["status"], input["body"], self.login)}

    def updateProjectV2StatusUpdate(self, info, input):
        update = next(
            each for each in self.updates if each["id"] == input["statusUpdateId"]
        )
        update.update(status=input["status"], body=input["body"], updatedAt=self.tick())
        return {"statusUpdate": update}
