"""A stand-in for `gh` that says which account wrote each card.

It answers every card change, and every question asked with the machine account's token, from
memory, and checks them against GitHub's own names and types. Everything else goes on to the
older stand-in script, which knows the repositories, issues and forms.
"""

import json
import os
import subprocess

from graphql import GraphQLError, build_schema, graphql_sync

SCHEMA = build_schema(
    """
    scalar URI
    interface Node { id: ID! }
    enum RepositoryPermission { ADMIN MAINTAIN WRITE TRIAGE READ }
    type User { login: String! }
    interface ProjectV2Owner { projectV2(number: Int!): ProjectV2 }
    type Owner implements ProjectV2Owner { login: String! projectV2(number: Int!): ProjectV2 }
    type ProjectV2 implements Node { id: ID! number: Int! viewerCanUpdate: Boolean! }
    type Repository implements Node {
      id: ID! nameWithOwner: String! viewerPermission: RepositoryPermission
    }
    type ProjectV2Item implements Node { id: ID! }
    type Query {
      viewer: User!
      node(id: ID!): Node
      repository(owner: String!, name: String!): Repository
      repositoryOwner(login: String!): Owner
    }
    input AddProjectV2ItemByIdInput { projectId: ID! contentId: ID! }
    input ProjectV2FieldValue { text: String singleSelectOptionId: String }
    input UpdateProjectV2ItemFieldValueInput {
      projectId: ID! itemId: ID! fieldId: ID! value: ProjectV2FieldValue!
    }
    type AddProjectV2ItemByIdPayload { clientMutationId: String item: ProjectV2Item }
    type UpdateProjectV2ItemFieldValuePayload {
      clientMutationId: String projectV2Item: ProjectV2Item
    }
    type Mutation {
      addProjectV2ItemById(input: AddProjectV2ItemByIdInput!): AddProjectV2ItemByIdPayload
      updateProjectV2ItemFieldValue(
        input: UpdateProjectV2ItemFieldValueInput!
      ): UpdateProjectV2ItemFieldValuePayload
    }
    """
)
BOT = "sh4iyureibot-cpu"
FIELDS = {
    "PVTSSF_lAHODeM_nM4Bo2B8zhnUO3k": "status",
    "PVTSSF_lAHODeM_nM4Bo2B8zhnUO5M": "priority",
}
TOKENS = {"owner-token": "owner", "bot-token": BOT, "other-token": "someone-else"}


def card_writes(calls):
    """Return the card writes among recorded `gh` calls, in order.

    A call is its list of arguments, or a stand-in's record that holds them under "args".
    An added card is ("add", board, content) and a changed field is
    ("set", board, item, field, option).
    """
    writes = []
    for call in calls:
        args = call["args"] if isinstance(call, dict) else call
        if args[:2] != ["api", "graphql"]:
            continue
        values = dict(arg.split("=", 1) for arg in args[2:] if "=" in arg)
        query = values.get("query", "")
        if not query.startswith("mutation"):
            continue
        if "addProjectV2ItemById(" in query:
            writes.append(("add", values["board"], values["content"]))
        if "updateProjectV2ItemFieldValue(" in query:
            names = ("board", "item", "field", "option")
            writes.append(("set", *(values[name] for name in names)))
    return writes


class CardGitHub:
    def __init__(self):
        self.start = subprocess.run
        self.writes = []
        self.others = []
        self.refuse = {}
        self.can_update = True
        self.can_read = True
        self.checks = None
        self.created = {"node_id": "I_new"}
        self.can_see_board = True
        self.names_the_card = True
        self.posted = None
        self.inputs = []

    def run(self, args, **options):
        if args[0] != "gh":
            return self.start(args, **options)
        environment = options.get("env") or os.environ
        token = environment.get("GH_TOKEN")
        assert not any(name in " ".join(args) for name in TOKENS)
        self.inputs.append((args[1:], options.get("input")))
        self.account = TOKENS.get(token, "nobody")
        if args[1:3] == ["api", "graphql"]:
            values = {}
            flags = iter(args[3:])
            for flag, pair in zip(flags, flags, strict=True):
                name, _, value = pair.partition("=")
                values[name] = int(value) if flag == "-F" else value
            query = values.pop("query")
            if self.account != "owner" or query.lstrip().startswith("mutation"):
                return self.answer(args, query, values)
        self.others.append((self.account, args[1:]))
        if self.posted is not None and "--method" in args:
            # What `gh` answers to a POST: its exit code and what it printed.
            code, printed = self.posted
            return subprocess.CompletedProcess(args, code, printed, "")
        result = self.start(args, **options)
        if "--method" in args and args[2].endswith("/issues") and not result.returncode:
            # The id is this stand-in's to give, so a test can leave it out.
            created = json.loads(result.stdout)
            created.pop("node_id", None)
            created.update(self.created)
            result.stdout = json.dumps(created)
        return result

    def answer(self, args, query, values):
        if self.account == "nobody":
            said = {"message": "Bad credentials", "status": "401"}
            return subprocess.CompletedProcess(
                args, 1, json.dumps(said), "gh: Bad credentials (HTTP 401)"
            )
        result = graphql_sync(SCHEMA, query, self, variable_values=values).formatted
        errors = result.get("errors", [])
        said = "\n".join(f"gh: {error['message']}" for error in errors)
        return subprocess.CompletedProcess(
            args, int(bool(errors)), json.dumps(result), said
        )

    # What GitHub does with a request. The names are GitHub's.

    def viewer(self, info):
        if self.checks is not None:
            if not self.checks:
                raise GraphQLError("Something went wrong")
            self.checks -= 1
        return {"login": self.account}

    def board(self, identity="board"):
        return {
            "__typename": "ProjectV2",
            "id": identity,
            "viewerCanUpdate": self.can_update,
        }

    def node(self, info, id):
        if not self.can_see_board:
            raise GraphQLError(
                f"Could not resolve to a node with the global id of '{id}'."
            )
        return self.board(id)

    def repositoryOwner(self, info, login):
        return {
            "__typename": "Owner",
            "login": login,
            "projectV2": lambda info, number: self.board(),
        }

    def repository(self, info, owner, name):
        if not self.can_read:
            raise GraphQLError(
                f"Could not resolve to a Repository with the name '{owner}/{name}'."
            )
        return {
            "id": "R_1",
            "nameWithOwner": f"{owner}/{name}",
            "viewerPermission": "READ",
        }

    def addProjectV2ItemById(self, info, input):
        content = input["contentId"]
        self.writes.append((self.account, "add", input["projectId"], content))
        for refused in ("add", content):
            if refused in self.refuse:
                raise GraphQLError(self.refuse[refused])
        if not self.names_the_card:
            return {"item": None}
        return {"item": {"id": f"card of {content}"}}

    def updateProjectV2ItemFieldValue(self, info, input):
        option = input["value"]["singleSelectOptionId"]
        field = FIELDS[input["fieldId"]]
        change = (self.account, field, input["projectId"], input["itemId"], option)
        self.writes.append(change)
        if field in self.refuse:
            raise GraphQLError(self.refuse[field])
        return {"clientMutationId": None}
