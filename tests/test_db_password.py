"""Public behavior of db-password against local store doubles."""

import base64
from contextlib import redirect_stderr, redirect_stdout
import copy
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tempfile
import unittest
from urllib.error import URLError
from urllib.request import urlopen
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import vault_item

sys.modules["vault_item"] = vault_item
from tools import secret_store

sys.modules["secret_store"] = secret_store
from tools import db_password
from tests.fixtures.secret_load.fake_openbao import FakeOpenBao

OB = "openbao:engine-test/database-password#value"
VW = "vaultwarden:engine verifiers#engine_test"
ARGS = ["--to", "openbao:engine-test/database-password", "--verifier-to", VW]
RECOVERY = (
    "db-password: OpenBao holds the new password and Vaultwarden doesn't hold its "
    "verifier. PostgreSQL hasn't been given the new verifier, so nothing running "
    "is affected. Rerun with --replace to finish.\n"
)
READBACK = (
    f"db-password: OpenBao's read-back of {OB} doesn't match what was written; "
    "Vaultwarden was not written. PostgreSQL hasn't been given the new verifier, "
    "so nothing running is affected. Rerun with --replace to finish.\n"
)
REFUSED = (
    f"db-password: OpenBao refused the write of {OB}; neither store was written. "
    "PostgreSQL hasn't been given the new verifier, so nothing running is affected. "
    "Rerun with --replace to finish.\n"
)
GOOD_OB = f"{OB}: write 200, read back 200, matches True, length 43, version 1\n"
GOOD_VW = f"{VW}: write 0, read back 0, matches True, length 133\n"
HELP = (
    "usage: db-password [-h] --to DEST --verifier-to DEST [--replace] [--dry-run] "
    "options: -h, --help show this help message and exit --to DEST "
    "openbao:PATH[#KEY], where the new password goes --verifier-to DEST "
    "vaultwarden:ITEM#FIELD, the hidden field where the password's "
    "SCRAM-SHA-256 verifier goes --replace Replace different existing values. "
    "OpenBao keeps the old version; Vaultwarden keeps a replaced hidden field "
    "in the item's password history. --dry-run Check both stores and print what "
    "each would do, without making a password or writing anything."
)


def verifier_from_password(password, salt):
    salted = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 4096)
    client = hmac.new(salted, b"Client Key", hashlib.sha256).digest()
    stored = hashlib.sha256(client).digest()
    server = hmac.new(salted, b"Server Key", hashlib.sha256).digest()
    encoded = lambda value: base64.b64encode(value).decode()
    return f"SCRAM-SHA-256$4096:{encoded(salt)}${encoded(stored)}:{encoded(server)}"


class DbPasswordTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "bin").mkdir()
        (self.root / "bin/bw").symlink_to(
            ROOT / "tests/fixtures/secret_load/fake_bw_store.py"
        )
        (self.root / "bw-session").write_text("dummy-session")
        self.marker = self.root / "container"
        self.marker.touch()
        fixture = json.loads((ROOT / "tests/fixtures/fake_bw_store.json").read_text())
        self.server = self.root / "server.json"
        self.local = self.root / "local.json"
        self.set_items(fixture)
        self.calls_path = self.root / "calls.jsonl"
        self.edits_path = self.root / "edits.jsonl"
        self.environment = dict(os.environ)
        for name in list(self.environment):
            if name.startswith(("BW_", "BAO_", "VAULT_")) or name in (
                "http_proxy",
                "https_proxy",
                "HTTP_PROXY",
                "HTTPS_PROXY",
                "all_proxy",
                "ALL_PROXY",
            ):
                self.environment.pop(name)
        self.environment.update(
            PATH=f"{self.root}/bin:/usr/bin",
            XDG_RUNTIME_DIR=str(self.root),
            FAKE_BW_CALLS=str(self.calls_path),
            FAKE_BW_EDITS=str(self.edits_path),
            FAKE_BW_SERVER=str(self.server),
            FAKE_BW_LOCAL=str(self.local),
        )
        self.bao = FakeOpenBao().start()
        self.addCleanup(self.bao.close)

    def set_items(self, items):
        self.server.write_text(json.dumps(items))
        self.local.write_text(json.dumps(items))

    def items(self):
        return json.loads(self.server.read_text())

    def seed_field(self, value, type_=1):
        items = self.items()
        items[1]["fields"] = [
            {"name": "engine_test", "value": value, "type": type_, "linkedId": None}
        ]
        self.set_items(items)

    def seed_entry(self, value):
        self.bao.entries["engine-test/database-password"] = {
            "data": {"value": value},
            "version": 1,
            "deleted": False,
        }

    def calls(self):
        return (
            [json.loads(line) for line in self.calls_path.read_text().splitlines()]
            if self.calls_path.exists()
            else []
        )

    def edits(self):
        return (
            [json.loads(line) for line in self.edits_path.read_text().splitlines()]
            if self.edits_path.exists()
            else []
        )

    def run_tool(self, *args):
        stdout, stderr = io.StringIO(), io.StringIO()
        out_path, err_path = self.root / "stdout", self.root / "stderr"
        saved = os.dup(1), os.dup(2)
        previous = Path.cwd()
        try:
            with out_path.open("w+") as out, err_path.open("w+") as err:
                os.dup2(out.fileno(), 1)
                os.dup2(err.fileno(), 2)
                os.chdir(self.root)
                with (
                    patch.dict(os.environ, self.environment, clear=True),
                    patch.object(vault_item, "CONTAINER_MARKER", self.marker),
                    patch.object(os, "getuid", return_value=4294967294),
                    patch.object(
                        db_password,
                        "OPENBAO_ADDR",
                        getattr(self, "address_override", self.bao.address),
                    ),
                    redirect_stdout(stdout),
                    redirect_stderr(stderr),
                ):
                    code = db_password.main(list(args))
        finally:
            os.dup2(saved[0], 1)
            os.dup2(saved[1], 2)
            os.close(saved[0])
            os.close(saved[1])
            os.chdir(previous)
        return (
            code,
            stdout.getvalue() + out_path.read_text(),
            stderr.getvalue() + err_path.read_text(),
        )

    def run_default(self, *flags):
        return self.run_tool(*ARGS, *flags)

    def assert_revoked(self):
        self.assertEqual(
            self.bao.requests[-1],
            ("POST", "/v1/auth/token/revoke-self", "dummy-bao-token-7777", None),
        )

    def test_new_password_and_verifier(self):
        result = self.run_default()
        self.assertEqual(
            result,
            (0, "login: 200\n" + GOOD_OB + GOOD_VW + "revoke: 204\n", ""),
        )
        password = self.bao.entries["engine-test/database-password"]["data"]["value"]
        self.assertRegex(password, r"^[A-Za-z0-9_-]{43}$")
        field = self.items()[1]["fields"][0]
        self.assertEqual((field["name"], field["type"]), ("engine_test", 1))
        self.assertRegex(
            field["value"],
            r"^SCRAM-SHA-256\$4096:[A-Za-z0-9+/=]+\$[A-Za-z0-9+/=]+:[A-Za-z0-9+/=]+$",
        )
        salt = base64.b64decode(field["value"].split("$")[1].split(":")[1])
        self.assertEqual(len(salt), 16)
        self.assertEqual(field["value"], verifier_from_password(password, salt))
        self.assertNotIn(password, result[1] + result[2])
        self.assertNotIn(field["value"], result[1] + result[2])
        self.assertNotIn(password, json.dumps(self.calls()))
        self.assertNotIn(field["value"], json.dumps(self.calls()))
        self.assert_revoked()

    def test_known_answer(self):
        salt = base64.b64decode("9sQF7GUrv6Ab5t5/byJlZg==")
        self.assertEqual(
            db_password.scram_verifier("engineserv-golden-vector-2026", salt),
            "SCRAM-SHA-256$4096:9sQF7GUrv6Ab5t5/byJlZg==$W6LKiO5KrkehVEiBEy8nfFmcycQvsmn4AOrZYXbpUIE=:Nqd3cJNIKRalIW8KFbHD92piwCdOm7P2/o9bv0orVNs=",
        )

    def test_refusals_before_writes(self):
        self.seed_field("dummy-old-verifier-3333")
        self.assertEqual(
            self.run_default(),
            (
                1,
                "",
                f"db-password: {VW} holds a different value; use --replace to rotate it\n",
            ),
        )
        self.assertEqual(self.bao.requests, [])
        self.assertEqual(self.edits(), [])

    def test_openbao_refusal(self):
        self.seed_entry("dummy-old-password-3333")
        self.assertEqual(
            self.run_default(),
            (
                1,
                "login: 200\nrevoke: 204\n",
                f"db-password: {OB} holds a different value; use --replace to rotate it\n",
            ),
        )
        self.assertEqual(
            self.bao.entries["engine-test/database-password"]["version"], 1
        )
        self.assertEqual(self.edits(), [])
        self.assert_revoked()

    def test_dry_run_empty(self):
        self.assertEqual(
            self.run_default("--dry-run"),
            (
                0,
                f"login: 200\ndry run: {OB}: would write a new key\ndry run: {VW}: would add a hidden field\nrevoke: 204\n",
                "",
            ),
        )
        self.assertEqual(self.bao.entries, {})
        self.assertEqual(self.edits(), [])
        self.assert_revoked()

    def test_vaultwarden_edit_failure(self):
        self.environment["FAKE_BW_MODE"] = "edit-fails"
        self.assertEqual(
            self.run_default(),
            (1, "login: 200\n" + GOOD_OB + f"{VW}: write 1\nrevoke: 204\n", RECOVERY),
        )
        self.assert_revoked()

    def test_existing_values_and_dry_run_actions(self):
        self.seed_entry("dummy-old-password-3333")
        self.seed_field("dummy-old-verifier-3333")
        self.assertEqual(
            self.run_default("--dry-run", "--replace"),
            (
                0,
                f"login: 200\ndry run: {OB}: would replace a different value\ndry run: {VW}: would replace a different value\nrevoke: 204\n",
                "",
            ),
        )
        self.assertEqual(
            self.bao.entries["engine-test/database-password"]["version"], 1
        )
        self.assertEqual(
            self.items()[1]["fields"][0]["value"], "dummy-old-verifier-3333"
        )
        self.assert_revoked()

    def test_replacement(self):
        self.seed_entry("dummy-old-password-3333")
        self.seed_field("dummy-old-verifier-3333")
        self.assertEqual(
            self.run_default("--replace"),
            (
                0,
                "login: 200\n"
                + GOOD_OB.replace("version 1", "version 2")
                + GOOD_VW
                + "revoke: 204\n",
                "",
            ),
        )
        self.assertEqual(
            self.bao.entries["engine-test/database-password"]["version"], 2
        )
        password = self.bao.entries["engine-test/database-password"]["data"]["value"]
        self.assertRegex(password, r"^[A-Za-z0-9_-]{43}$")
        verifier = self.items()[1]["fields"][0]["value"]
        salt = base64.b64decode(verifier.split("$")[1].split(":")[1])
        self.assertEqual(verifier, verifier_from_password(password, salt))
        self.assert_revoked()

    def test_empty_values_in_dry_run(self):
        self.seed_entry("")
        self.seed_field("")
        self.assertEqual(
            self.run_default("--dry-run"),
            (
                0,
                f"login: 200\ndry run: {OB}: would set an empty key\ndry run: {VW}: would set an empty field\nrevoke: 204\n",
                "",
            ),
        )
        self.assertEqual(self.edits(), [])
        self.assert_revoked()

    def test_dry_run_openbao_refusal(self):
        self.seed_entry("dummy-old-password-3333")
        self.assertEqual(
            self.run_default("--dry-run"),
            (
                1,
                "login: 200\nrevoke: 204\n",
                f"db-password: {OB} holds a different value; use --replace to rotate it\n",
            ),
        )
        self.assertEqual(self.edits(), [])
        self.assert_revoked()

    def test_dry_run_vaultwarden_refusal(self):
        self.seed_field("dummy-old-verifier-3333")
        self.assertEqual(
            self.run_default("--dry-run"),
            (
                1,
                "",
                f"db-password: {VW} holds a different value; use --replace to rotate it\n",
            ),
        )
        self.assertEqual(self.bao.requests, [])
        self.assertEqual(self.edits(), [])

    def test_dry_run_both_refuse_at_vaultwarden(self):
        self.seed_entry("dummy-old-password-3333")
        self.seed_field("dummy-old-verifier-3333")
        self.assertEqual(
            self.run_default("--dry-run"),
            (
                1,
                "",
                f"db-password: {VW} holds a different value; use --replace to rotate it\n",
            ),
        )
        self.assertEqual(self.bao.requests, [])
        self.assertEqual(self.edits(), [])

    def test_nonstring_store_values_are_refused(self):
        self.seed_field(0)
        self.assertEqual(
            self.run_default(),
            (
                1,
                "",
                f"db-password: {VW} holds a different value; use --replace to rotate it\n",
            ),
        )
        self.assertEqual(self.bao.requests, [])
        self.assertEqual(self.edits(), [])
        self.seed_field(None)
        self.seed_entry(False)
        self.assertEqual(
            self.run_default(),
            (
                1,
                "login: 200\nrevoke: 204\n",
                f"db-password: {OB} holds a different value; use --replace to rotate it\n",
            ),
        )
        self.assertEqual(
            self.bao.entries["engine-test/database-password"]["data"], {"value": False}
        )
        self.assertEqual(self.edits(), [])
        self.assert_revoked()

    def test_vaultwarden_field_and_item_failures(self):
        self.seed_field("", type_=0)
        self.assertEqual(
            self.run_default(), (1, "", f"db-password: {VW} is not a hidden field\n")
        )
        self.assertEqual(self.bao.requests, [])
        self.assertEqual(self.edits(), [])
        self.set_items(self.items()[:1])
        self.assertEqual(
            self.run_default(),
            (1, "", 'db-password: no vault item is named exactly "engine verifiers"\n'),
        )
        self.assertEqual(self.bao.requests, [])

    def test_vaultwarden_target_errors(self):
        items = self.items()
        item = items[1]
        field = {"name": "engine_test", "value": "true", "type": 1, "linkedId": None}
        item["fields"] = [field, copy.deepcopy(field)]
        self.set_items(items)
        self.assertEqual(
            self.run_default(),
            (1, "", f'db-password: {VW}: 2 fields are named exactly "engine_test"\n'),
        )
        self.assertEqual(self.bao.requests, [])
        item["fields"] = [{**field, "type": 2}]
        self.set_items(items)
        self.assertEqual(
            self.run_default(),
            (1, "", f"db-password: {VW}: the field is not a text or hidden field\n"),
        )
        self.assertEqual(self.bao.requests, [])

    def test_vaultwarden_readback_and_stale_edit(self):
        self.environment["FAKE_BW_MODE"] = "readback-differs"
        self.assertEqual(
            self.run_default(),
            (
                1,
                "login: 200\n"
                + GOOD_OB
                + f"{VW}: write 0, read back 0, matches False, length 133\nrevoke: 204\n",
                RECOVERY,
            ),
        )
        self.assert_revoked()

    def test_stale_vaultwarden_edit(self):
        self.environment["FAKE_BW_MODE"] = "concurrent"
        self.assertEqual(
            self.run_default(),
            (
                1,
                "login: 200\n" + GOOD_OB + "revoke: 204\n",
                f"db-password: {VW} changed while writing; nothing written\n"
                + RECOVERY,
            ),
        )
        self.assertEqual(self.items()[1]["fields"], [])
        self.assertEqual(
            self.bao.entries["engine-test/database-password"]["version"], 1
        )
        self.assert_revoked()

    def test_openbao_write_failures(self):
        for fault, out, err in (
            (
                "raise_version",
                "login: 200\nrevoke: 204\n",
                f"db-password: {OB} changed while writing; nothing written\n" + REFUSED,
            ),
            ("write_error", f"login: 200\n{OB}: write 500\nrevoke: 204\n", REFUSED),
            (
                "readback_mismatch",
                f"login: 200\n{OB}: write 200, read back 200, matches False, length 43, version 1\nrevoke: 204\n",
                READBACK,
            ),
        ):
            with self.subTest(fault=fault):
                self.bao.entries.clear()
                self.bao.written = False
                setattr(self.bao, fault, True)
                self.assertEqual(self.run_default(), (1, out, err))
                self.assertEqual(self.edits(), [])
                self.assert_revoked()
                setattr(self.bao, fault, False)

    def test_openbao_readback_status_failure(self):
        owner = self.bao

        class ArmReadFailure(list):
            def append(self, request):
                super().append(request)
                if request[0] == "POST" and request[1].startswith("/v1/secret/data/"):
                    owner.read_fault = "server-error"

        self.bao.requests = ArmReadFailure()
        self.assertEqual(
            self.run_default(),
            (
                1,
                "login: 200\nrevoke: 204\n",
                f"db-password: {OB}: OpenBao read failed with status 500\n" + READBACK,
            ),
        )
        self.assertEqual(self.edits(), [])
        self.assert_revoked()

    def test_openbao_dropped_write(self):
        def dropped(request, *args, **kwargs):
            if request.get_method() == "POST" and request.full_url.split("/v1/")[
                -1
            ].startswith("secret/data/"):
                raise URLError("dummy-dropped")
            return urlopen(request, *args, **kwargs)

        with patch.object(secret_store, "urlopen", side_effect=dropped):
            self.assertEqual(
                self.run_default(),
                (
                    1,
                    "login: 200\nrevoke: 204\n",
                    f"db-password: {OB}: cannot reach OpenBao: <urlopen error dummy-dropped>\n"
                    + READBACK,
                ),
            )
        self.assertEqual(self.bao.entries, {})
        self.assertEqual(self.edits(), [])
        self.assert_revoked()

    def test_dry_run_revoke_disconnect(self):
        self.bao.revoke_disconnect = True
        self.assertEqual(
            self.run_default("--dry-run"),
            (
                1,
                f"login: 200\ndry run: {OB}: would write a new key\ndry run: {VW}: would add a hidden field\n",
                "db-password: cannot reach OpenBao: Remote end closed connection without response\n",
            ),
        )
        self.assertEqual(self.bao.entries, {})
        self.assertEqual(self.edits(), [])
        self.assert_revoked()

    def test_revoke_failure_after_both_stores(self):
        self.bao.revoke_error = True
        self.assertEqual(
            self.run_default(),
            (
                1,
                "login: 200\n" + GOOD_OB + GOOD_VW + "revoke: 500\n",
                "db-password: both stores hold the new values; only the token revoke failed\n",
            ),
        )
        password = self.bao.entries["engine-test/database-password"]["data"]["value"]
        verifier = self.items()[1]["fields"][0]["value"]
        salt = base64.b64decode(verifier.split("$")[1].split(":")[1])
        self.assertEqual(verifier, verifier_from_password(password, salt))
        self.assert_revoked()

    def test_revoke_disconnect_after_both_stores(self):
        self.bao.revoke_disconnect = True
        self.assertEqual(
            self.run_default(),
            (
                1,
                "login: 200\n" + GOOD_OB + GOOD_VW,
                "db-password: cannot reach OpenBao: Remote end closed connection without response\ndb-password: both stores hold the new values; only the token revoke failed\n",
            ),
        )
        self.assert_revoked()

    def test_revoke_disconnect_after_readback_mismatch(self):
        self.bao.readback_mismatch = True
        self.bao.revoke_disconnect = True
        self.assertEqual(
            self.run_default(),
            (
                1,
                f"login: 200\n{OB}: write 200, read back 200, matches False, length 43, version 1\n",
                READBACK
                + "db-password: cannot reach OpenBao: Remote end closed connection without response\n",
            ),
        )
        self.assert_revoked()

    def test_revoke_disconnect_after_vaultwarden_failure(self):
        self.environment["FAKE_BW_MODE"] = "edit-fails"
        self.bao.revoke_disconnect = True
        self.assertEqual(
            self.run_default(),
            (
                1,
                "login: 200\n" + GOOD_OB + f"{VW}: write 1\n",
                RECOVERY
                + "db-password: cannot reach OpenBao: Remote end closed connection without response\n",
            ),
        )
        self.assert_revoked()

    def test_revoke_error_after_refusal(self):
        self.seed_entry("dummy-old-password-3333")
        self.bao.revoke_error = True
        self.assertEqual(
            self.run_default(),
            (
                1,
                "login: 200\nrevoke: 500\n",
                f"db-password: {OB} holds a different value; use --replace to rotate it\n",
            ),
        )
        self.assert_revoked()

    def test_late_sync_failure(self):
        self.environment["FAKE_BW_MODE"] = "late-sync-fails"
        self.assertEqual(
            self.run_default(),
            (
                1,
                "login: 200\n" + GOOD_OB + f"{VW}: write 0\nrevoke: 204\n",
                "db-password: bw sync failed\n" + RECOVERY,
            ),
        )
        self.assert_revoked()

    def test_edit_loses_container_marker(self):
        owner = self.bao
        marker = self.marker

        class RemoveMarkerAfterReadback(list):
            def append(self, request):
                super().append(request)
                if (
                    request[0] == "GET"
                    and request[1].startswith("/v1/secret/data/")
                    and any(
                        previous[0] == "POST"
                        and previous[1].startswith("/v1/secret/data/")
                        for previous in self
                    )
                ):
                    marker.unlink(missing_ok=True)

        owner.requests = RemoveMarkerAfterReadback()
        self.assertEqual(
            self.run_default(),
            (
                1,
                "login: 200\n" + GOOD_OB + "revoke: 204\n",
                "db-password: bw runs only inside the dev container (distrobox enter dev)\n"
                + RECOVERY,
            ),
        )
        self.assertEqual(self.edits(), [])
        self.assert_revoked()

    def test_vaultwarden_sync_failure_before_openbao(self):
        self.environment["FAKE_BW_MODE"] = "sync-fails"
        self.assertEqual(self.run_default(), (1, "", "db-password: bw sync failed\n"))
        self.assertEqual(self.bao.requests, [])

    def test_login_item_failures(self):
        items = self.items()
        self.set_items(items[1:])
        self.assertEqual(
            self.run_default(),
            (
                1,
                "",
                'db-password: no vault item is named exactly "openbao keepbreath0 (hub)"\n',
            ),
        )
        self.assertEqual(self.bao.requests, [])
        extra = {**items[0], "id": "22222222-2222-4222-8222-222222222223"}
        self.set_items(items + [extra])
        self.assertEqual(
            self.run_default(),
            (
                1,
                "",
                'db-password: 2 vault items are named exactly "openbao keepbreath0 (hub)"\n',
            ),
        )
        self.assertEqual(self.bao.requests, [])
        items[0]["login"]["password"] = None
        self.set_items(items)
        self.assertEqual(
            self.run_default(),
            (1, "", 'db-password: "openbao keepbreath0 (hub)" has no password\n'),
        )
        self.assertEqual(self.bao.requests, [])

    def test_bad_login_and_unreadable_login(self):
        items = self.items()
        items[0]["login"]["password"] = "dummy-wrong-pw-8888"
        self.set_items(items)
        self.assertEqual(
            self.run_default(),
            (1, "login: 400\n", "db-password: OpenBao sign-in failed\n"),
        )
        self.assertEqual(len(self.bao.requests), 1)
        self.assertEqual(self.edits(), [])
        items[0]["login"]["password"] = "dummy-login-pw-5555"
        self.set_items(items)
        for fault in ("no-body", [], {"auth": {}}):
            with self.subTest(fault=fault):
                self.bao.requests.clear()
                self.bao.login_fault = fault
                self.assertEqual(
                    self.run_default(),
                    (1, "login: 200\n", "db-password: OpenBao sign-in failed\n"),
                )
                self.assertEqual(len(self.bao.requests), 1)
                self.assertEqual(self.edits(), [])

    def test_openbao_unreachable(self):
        self.address_override = "http://127.0.0.1:1"
        self.assertEqual(
            self.run_default(),
            (
                1,
                "",
                "db-password: cannot reach OpenBao: <urlopen error [Errno 111] Connection refused>\n",
            ),
        )
        self.assertEqual(self.edits(), [])

    def test_openbao_read_faults(self):
        for fault, expected in (
            ("invalid-json", "OpenBao returned unreadable JSON"),
            ("malformed-present", "OpenBao returned an unreadable entry"),
            ("malformed-deleted", "OpenBao could not read the entry"),
            ("status-500", "OpenBao read failed with status 500"),
        ):
            with self.subTest(fault=fault):
                self.bao.requests.clear()
                self.bao.read_fault = fault
                self.assertEqual(
                    self.run_default(),
                    (1, "login: 200\nrevoke: 204\n", f"db-password: {expected}\n"),
                )
                self.assertEqual(self.bao.entries, {})
                self.assertEqual(self.edits(), [])
                self.assert_revoked()

    def test_usage_errors_before_store_calls(self):
        for args, expected in (
            (
                [
                    "--to",
                    "openbao:engine-test/../database-password",
                    "--verifier-to",
                    VW,
                ],
                "--to must be openbao:PATH[#KEY]",
            ),
            (["--to", VW, "--verifier-to", VW], "--to must be openbao:PATH[#KEY]"),
            (
                ["--to", "engine-test/database-password", "--verifier-to", VW],
                "--to must be openbao:PATH[#KEY]",
            ),
            (
                [
                    "--to",
                    "openbao:engine-test/database-password",
                    "--verifier-to",
                    "openbao:engine-test/verifier",
                ],
                "--verifier-to must be vaultwarden:ITEM#FIELD",
            ),
            (
                [
                    "--to",
                    "openbao:engine-test/database-password",
                    "--verifier-to",
                    "vaultwarden:engine verifiers",
                ],
                "--verifier-to must be vaultwarden:ITEM#FIELD",
            ),
            (
                [
                    "--to",
                    "openbao:engine-test/database-password",
                    "--verifier-to",
                    "vaultwarden:engine verifiers#login.password",
                ],
                "--verifier-to must name a field, not login.password",
            ),
        ):
            with self.subTest(args=args):
                self.assertEqual(
                    self.run_tool(*args), (2, "", f"db-password: {expected}\n")
                )
                self.assertEqual(self.calls(), [])
                self.assertEqual(self.bao.requests, [])
        self.assertEqual(
            self.run_tool("--to", "openbao:engine-test/database-password"),
            (
                2,
                "",
                "usage: db-password [-h] --to DEST --verifier-to DEST [--replace] [--dry-run]\ndb-password: error: the following arguments are required: --verifier-to\n",
            ),
        )
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.bao.requests, [])

    def test_symlink_help(self):
        link = self.root / "bin/db-password"
        link.symlink_to(ROOT / "tools/db_password.py")
        process = subprocess.run(
            [sys.executable, str(link), "--help"],
            env=self.environment,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(process.returncode, 0)
        self.assertEqual(process.stderr, "")
        self.assertEqual(" ".join(process.stdout.split()), HELP)

    def test_help_in_process(self):
        code, out, err = self.run_tool("--help")
        self.assertEqual(code, 0)
        self.assertEqual(" ".join(out.split()), HELP)
        self.assertEqual(err, "")

    def test_read_failure_and_failed_revoke(self):
        self.bao.read_fault = "status-500"
        self.bao.revoke_error = True
        self.assertEqual(
            self.run_default(),
            (
                1,
                "login: 200\nrevoke: 500\n",
                "db-password: OpenBao read failed with status 500\n",
            ),
        )

    def test_version_change_and_failed_revoke(self):
        self.bao.raise_version = True
        self.bao.revoke_error = True
        self.assertEqual(
            self.run_default(),
            (
                1,
                "login: 200\nrevoke: 500\n",
                f"db-password: {OB} changed while writing; nothing written\n" + REFUSED,
            ),
        )

    def test_write_error_and_failed_revoke(self):
        self.bao.write_error = True
        self.bao.revoke_error = True
        self.assertEqual(
            self.run_default(),
            (1, f"login: 200\n{OB}: write 500\nrevoke: 500\n", REFUSED),
        )

    def test_readback_status_failure_and_failed_revoke(self):
        owner = self.bao

        class ArmReadFailure(list):
            def append(self, request):
                super().append(request)
                if request[0] == "POST" and request[1].startswith("/v1/secret/data/"):
                    owner.read_fault = "server-error"

        self.bao.requests = ArmReadFailure()
        self.bao.revoke_error = True
        self.assertEqual(
            self.run_default(),
            (
                1,
                "login: 200\nrevoke: 500\n",
                f"db-password: {OB}: OpenBao read failed with status 500\n" + READBACK,
            ),
        )

    def test_stale_edit_and_failed_revoke(self):
        self.environment["FAKE_BW_MODE"] = "concurrent"
        self.bao.revoke_error = True
        self.assertEqual(
            self.run_default(),
            (
                1,
                "login: 200\n" + GOOD_OB + "revoke: 500\n",
                f"db-password: {VW} changed while writing; nothing written\n"
                + RECOVERY,
            ),
        )

    def test_lost_container_marker_and_failed_revoke(self):
        marker = self.marker

        class RemoveMarkerAfterReadback(list):
            def append(self, request):
                super().append(request)
                if (
                    request[0] == "GET"
                    and request[1].startswith("/v1/secret/data/")
                    and any(
                        previous[0] == "POST"
                        and previous[1].startswith("/v1/secret/data/")
                        for previous in self
                    )
                ):
                    marker.unlink(missing_ok=True)

        self.bao.requests = RemoveMarkerAfterReadback()
        self.bao.revoke_error = True
        self.assertEqual(
            self.run_default(),
            (
                1,
                "login: 200\n" + GOOD_OB + "revoke: 500\n",
                "db-password: bw runs only inside the dev container (distrobox enter dev)\n"
                + RECOVERY,
            ),
        )

    def test_late_sync_failure_and_failed_revoke(self):
        self.environment["FAKE_BW_MODE"] = "late-sync-fails"
        self.bao.revoke_error = True
        self.assertEqual(
            self.run_default(),
            (
                1,
                "login: 200\n" + GOOD_OB + f"{VW}: write 0\nrevoke: 500\n",
                "db-password: bw sync failed\n" + RECOVERY,
            ),
        )

    def test_vaultwarden_readback_difference_and_failed_revoke(self):
        self.environment["FAKE_BW_MODE"] = "readback-differs"
        self.bao.revoke_error = True
        self.assertEqual(
            self.run_default(),
            (
                1,
                "login: 200\n"
                + GOOD_OB
                + f"{VW}: write 0, read back 0, matches False, length 133\nrevoke: 500\n",
                RECOVERY,
            ),
        )

    def test_help_via_entry(self):
        output = io.StringIO()
        with (
            patch.object(sys, "argv", ["db-password", "--help"]),
            redirect_stdout(output),
        ):
            with self.assertRaises(SystemExit) as outcome:
                runpy.run_path(str(ROOT / "tools/db_password.py"), run_name="__main__")
        self.assertEqual(outcome.exception.code, 0)
        self.assertEqual(" ".join(output.getvalue().split()), HELP)


if __name__ == "__main__":
    unittest.main()
