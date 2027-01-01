"""Public behavior of the empty Vaultwarden item command."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ed25519
from cryptography.hazmat.primitives.serialization import (
    load_ssh_private_key,
    load_ssh_public_key,
)
import base64

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import vault_item

sys.modules["vault_item"] = vault_item
from tools import secret_store

sys.modules["secret_store"] = secret_store
from tools import secret_load, vault_item_create

FAKE = ROOT / "tests/fixtures/secret_load/fake_bw_store.py"
VALUE = "dummy-vw-secret-1234"
FOLDER_ID = "22222222-2222-4222-8222-222222222222"


class VaultItemCreateTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "bin").mkdir()
        (self.root / "bin/bw").symlink_to(FAKE)
        (self.root / "bw-session").write_text("dummy-session")
        self.marker = self.root / "container"
        self.marker.touch()
        self.server = self.root / "server.json"
        self.local = self.root / "local.json"
        self.server.write_text("[]")
        self.local.write_text("[]")
        self.calls_path = self.root / "calls.jsonl"
        self.creates_path = self.root / "creates.jsonl"
        self.folders_path = self.root / "folders.json"
        self.folders_path.write_text(
            json.dumps(
                [{"id": FOLDER_ID, "name": "Infra"}, {"id": "old", "name": "Infra old"}]
            )
        )
        self.environment = dict(os.environ)
        for name in ("BW_SESSION", "BW_NOINTERACTION", "XDG_RUNTIME_DIR"):
            self.environment.pop(name, None)
        self.environment.update(
            PATH=f"{self.root}/bin:/usr/bin",
            XDG_RUNTIME_DIR=str(self.root),
            FAKE_BW_SERVER=str(self.server),
            FAKE_BW_LOCAL=str(self.local),
            FAKE_BW_EDITS=str(self.root / "edits.jsonl"),
            FAKE_BW_CREATES=str(self.creates_path),
            FAKE_BW_FOLDERS=str(self.folders_path),
            FAKE_BW_CALLS=str(self.calls_path),
        )

    def run_command(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with (
            patch.dict(os.environ, self.environment, clear=True),
            patch.object(os, "getuid", return_value=4294967294),
            patch.object(vault_item, "CONTAINER_MARKER", self.marker),
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            code = vault_item_create.main(list(args))
        output = (code, out.getvalue(), err.getvalue())
        for hidden in (VALUE, "dummy-session"):
            self.assertNotIn(hidden, output[1] + output[2])
        return output

    def calls(self):
        return (
            [json.loads(line) for line in self.calls_path.read_text().splitlines()]
            if self.calls_path.exists()
            else []
        )

    def creates(self):
        return (
            [json.loads(line) for line in self.creates_path.read_text().splitlines()]
            if self.creates_path.exists()
            else []
        )

    def assert_public_only(self, item, out, err):
        private = item["sshKey"]["privateKey"]
        loaded = load_ssh_private_key(private.encode(), None)
        seed = loaded.private_bytes(
            serialization.Encoding.Raw,
            serialization.PrivateFormat.Raw,
            serialization.NoEncryption(),
        )
        body_lines = private.splitlines()[1:-1]
        public_body = item["sshKey"]["publicKey"].split()[1]
        markers = (
            seed.hex(),
            base64.b64encode(seed).decode(),
            base64.b64encode(seed).decode().rstrip("="),
            "".join(body_lines),
            *(line for line in body_lines if line not in public_body),
        )
        self.assertNotIn("PRIVATE KEY", out + err)
        for marker in markers:
            self.assertNotIn(marker, out + err)

    def test_ssh_key_item_and_public_output(self):
        name = "diagnosis ed25519"
        fd_out, fd_err = self.root / "fd1", self.root / "fd2"
        saved = os.dup(1), os.dup(2)
        try:
            with fd_out.open("w+") as out_file, fd_err.open("w+") as err_file:
                os.dup2(out_file.fileno(), 1)
                os.dup2(err_file.fileno(), 2)
                code, out, err = self.run_command(name, "--type", "ssh-key")
        finally:
            os.dup2(saved[0], 1)
            os.dup2(saved[1], 2)
            os.close(saved[0])
            os.close(saved[1])
        self.assertEqual(code, 0)
        self.assertEqual(len(self.creates()), 1)
        item = self.creates()[0]
        self.assertEqual(item["type"], 5)
        self.assertIsNone(item["login"])
        self.assertIsNone(item["secureNote"])
        key = item["sshKey"]
        private = load_ssh_private_key(key["privateKey"].encode(), None)
        self.assertIsInstance(private, ed25519.Ed25519PrivateKey)
        public = (
            private.public_key()
            .public_bytes(
                serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH
            )
            .decode()
        )
        self.assertEqual(key["publicKey"], public)
        self.assertEqual(len(public.split()), 2)
        self.assertEqual(public.split()[0], "ssh-ed25519")
        blob = base64.b64decode(public.split()[1])
        digest = hashes.Hash(hashes.SHA256())
        digest.update(blob)
        self.assertEqual(
            key["keyFingerprint"],
            "SHA256:" + base64.b64encode(digest.finalize()).decode().rstrip("="),
        )
        self.assertEqual(
            (out, err),
            (f'created "{name}" (ssh-key)\n{public}\n{key["keyFingerprint"]}\n', ""),
        )
        self.assertEqual((fd_out.read_text(), fd_err.read_text()), ("", ""))
        self.assert_public_only(item, out, err)

    def test_create_calls_set_bw_quiet(self):
        for kind in ("login", "note", "ssh-key"):
            with self.subTest(kind=kind):
                self.server.write_text("[]")
                self.creates_path.unlink(missing_ok=True)
                self.calls_path.unlink(missing_ok=True)
                self.assertEqual(self.run_command("x", "--type", kind)[0], 0)
                create = [
                    call for call in self.calls() if call["args"] == ["create", "item"]
                ]
                self.assertEqual(len(create), 1)
                self.assertEqual(create[0].get("quiet"), "true")

    def test_ssh_key_refusals_generate_nothing(self):
        self.server.write_text(json.dumps([{"name": "diagnosis ed25519"}]))
        with patch.object(ed25519.Ed25519PrivateKey, "generate") as generate:
            self.assertEqual(
                self.run_command("diagnosis ed25519", "--type", "ssh-key"),
                (
                    1,
                    "",
                    'vault-item-create: a vault item named exactly "diagnosis ed25519" already exists\n',
                ),
            )
            generate.assert_not_called()
        self.assertEqual(self.creates(), [])
        self.server.write_text("[]")
        with patch.object(ed25519.Ed25519PrivateKey, "generate") as generate:
            self.assertEqual(
                self.run_command(
                    "diagnosis ed25519", "--type", "ssh-key", "--folder", "Missing"
                ),
                (
                    1,
                    "",
                    'vault-item-create: no vault folder is named exactly "Missing"\n',
                ),
            )
            generate.assert_not_called()
        self.assertEqual(self.creates(), [])

    def test_ssh_key_failures_hide_private_key(self):
        for mode in (
            "create-fails",
            "create-wrong-type",
            "create-vanishes",
            "create-twice",
            "create-wrong-public",
            "create-wrong-private",
            "create-no-ssh-key",
            "create-garbled-private",
            "create-ecdsa-private",
        ):
            with self.subTest(mode=mode):
                self.server.write_text("[]")
                self.calls_path.unlink(missing_ok=True)
                self.creates_path.unlink(missing_ok=True)
                self.environment["FAKE_BW_MODE"] = mode
                code, out, err = self.run_command(
                    "diagnosis ed25519", "--type", "ssh-key"
                )
                self.assertEqual((code, out), (1, ""))
                reason = (
                    "bw create failed"
                    if mode == "create-fails"
                    else "the created item could not be confirmed"
                )
                self.assertEqual(err, f"vault-item-create: {reason}\n")
                self.assertEqual(len(self.creates()), 1)
                self.assert_public_only(self.creates()[0], out, err)

    def test_ssh_keys_are_fresh(self):
        self.assertEqual(self.run_command("first", "--type", "ssh-key")[0], 0)
        self.assertEqual(self.run_command("second", "--type", "ssh-key")[0], 0)
        first, second = self.creates()
        self.assertNotEqual(
            first["sshKey"]["privateKey"], second["sshKey"]["privateKey"]
        )
        self.assertNotEqual(first["sshKey"]["publicKey"], second["sshKey"]["publicKey"])

    def test_ssh_key_folder(self):
        code, out, err = self.run_command(
            "diagnosis ed25519", "--type", "ssh-key", "--folder", "Infra"
        )
        self.assertEqual((code, err), (0, ""))
        item = self.creates()[0]
        self.assertEqual(item["folderId"], FOLDER_ID)
        self.assertEqual(
            out,
            f'created "diagnosis ed25519" (ssh-key, folder Infra)\n{item["sshKey"]["publicKey"]}\n{item["sshKey"]["keyFingerprint"]}\n',
        )

    def test_ssh_key_missing_cryptography_in_process(self):
        blocked = {
            "cryptography.hazmat.primitives.asymmetric.ed25519": None,
            "cryptography.hazmat.primitives.serialization": None,
        }
        with patch.dict(sys.modules, blocked):
            result = self.run_command("x", "--type", "ssh-key")
        self.assertEqual(
            result,
            (
                1,
                "",
                "vault-item-create: --type ssh-key needs the Python package cryptography\n",
            ),
        )
        self.assertEqual(self.calls(), [])

    def test_ssh_key_missing_cryptography(self):
        script = (
            "import builtins, runpy, sys\n"
            f"sys.path.insert(0, {str(ROOT / 'tools')!r})\n"
            "from pathlib import Path\n"
            "import vault_item\n"
            f"vault_item.CONTAINER_MARKER = Path({str(self.marker)!r})\n"
            "original = builtins.__import__\n"
            "def blocked(name, *args, **kwargs):\n"
            "    if name == 'cryptography' or name.startswith('cryptography.'):\n"
            "        raise ImportError('blocked for test')\n"
            "    return original(name, *args, **kwargs)\n"
            "builtins.__import__ = blocked\n"
            f"sys.argv = [{str(ROOT / 'tools/vault_item_create.py')!r}, *sys.argv[1:]]\n"
            "runpy.run_path(sys.argv[0], run_name='__main__')\n"
        )
        for kind in ("ssh-key", "login"):
            result = subprocess.run(
                [sys.executable, "-c", script, "x", "--type", kind],
                env=self.environment,
                capture_output=True,
                text=True,
            )
            if kind == "ssh-key":
                self.assertEqual(
                    (result.returncode, result.stdout, result.stderr),
                    (
                        1,
                        "",
                        "vault-item-create: --type ssh-key needs the Python package cryptography\n",
                    ),
                )
                self.assertEqual(self.calls(), [])
            else:
                self.assertEqual(
                    (result.returncode, result.stdout, result.stderr),
                    (0, 'created "x" (login)\n', ""),
                )

    def expected(self, name, kind=1, folder=None):
        return {
            "organizationId": None,
            "collectionIds": None,
            "folderId": folder,
            "type": kind,
            "name": name,
            "notes": None,
            "favorite": False,
            "fields": [],
            "login": {"uris": [], "username": None, "password": None, "totp": None}
            if kind == 1
            else None,
            "secureNote": None if kind == 1 else {"type": 0},
            "card": None,
            "identity": None,
            "reprompt": 0,
        }

    def test_login_template_and_order(self):
        name = "engine database verifiers (test)"
        self.assertEqual(self.run_command(name), (0, f'created "{name}" (login)\n', ""))
        self.assertEqual(self.creates(), [self.expected(name)])
        self.assertEqual(
            [call["args"] for call in self.calls()],
            [
                ["sync"],
                ["list", "items", "--search", name],
                ["create", "item"],
                ["sync"],
                ["list", "items", "--search", name],
            ],
        )
        self.assertTrue(
            all(
                call["session"] == "dummy-session" and call["nointeraction"] == "true"
                for call in self.calls()
            )
        )

    def test_note_folder_and_usage(self):
        self.assertEqual(
            self.run_command("x", "--type", "note", "--folder", "Infra"),
            (0, 'created "x" (note, folder Infra)\n', ""),
        )
        self.assertEqual(self.creates(), [self.expected("x", 2, FOLDER_ID)])
        self.assertEqual(
            [call["args"][:3] for call in self.calls()][:3],
            [["sync"], ["list", "folders", "--search"], ["list", "items", "--search"]],
        )
        for args in ((), ("x", "--type", "secret"), (" ",)):
            self.calls_path.unlink(missing_ok=True)
            self.assertEqual(self.run_command(*args)[0], 2)
            self.assertEqual(self.calls(), [])

    def test_folder_refusals(self):
        for folders, reason in (
            ([], 'no vault folder is named exactly "Infra"'),
            (
                [{"id": FOLDER_ID, "name": "Infra"}] * 2,
                '2 vault folders are named exactly "Infra"',
            ),
        ):
            self.folders_path.write_text(json.dumps(folders))
            self.assertEqual(
                self.run_command("x", "--folder", "Infra"),
                (1, "", f"vault-item-create: {reason}\n"),
            )
            self.assertEqual(self.creates(), [])

    def test_existing_name_and_substring(self):
        for items in (
            [{"name": "x", "folderId": None}],
            [{"name": "x", "folderId": FOLDER_ID}] * 2,
        ):
            self.server.write_text(json.dumps(items))
            self.assertEqual(
                self.run_command("x"),
                (
                    1,
                    "",
                    'vault-item-create: a vault item named exactly "x" already exists\n',
                ),
            )
            self.assertEqual(json.loads(self.server.read_text()), items)
            self.assertEqual(self.creates(), [])
        self.server.write_text(json.dumps([{"name": "x old"}, {"name": "xy"}]))
        self.assertEqual(self.run_command("x"), (0, 'created "x" (login)\n', ""))

    def test_create_and_sync_failures(self):
        for mode, reason in (
            ("create-fails", "bw create failed"),
            ("create-vanishes", "the created item could not be confirmed"),
            ("create-twice", "the created item could not be confirmed"),
            ("create-wrong-type", "the created item could not be confirmed"),
            ("late-sync-fails", "bw sync failed"),
            ("sync-fails", "bw sync failed"),
        ):
            with self.subTest(mode=mode):
                self.server.write_text("[]")
                self.creates_path.unlink(missing_ok=True)
                self.environment["FAKE_BW_MODE"] = mode
                self.assertEqual(
                    self.run_command("x"), (1, "", f"vault-item-create: {reason}\n")
                )
                self.assertEqual(len(self.creates()), 0 if mode == "sync-fails" else 1)
        self.environment["FAKE_BW_MODE"] = "create-wrong-folder"
        self.creates_path.unlink(missing_ok=True)
        self.assertEqual(
            self.run_command("x", "--folder", "Infra"),
            (1, "", "vault-item-create: the created item could not be confirmed\n"),
        )

    def test_timeout_stops_create_before_any_write(self):
        link = self.root / "bin/bw"
        link.unlink()
        link.write_text("#!/bin/sh\nprintf 'PLANTED_SECRET\\n'\nexec sleep 5\n")
        link.chmod(0o700)
        with patch.object(vault_item, "BW_TIMEOUT_SECONDS", 0.5, create=True):
            outcome = self.run_command("x")
        self.assertEqual(
            outcome,
            (1, "", "vault-item-create: bw sync failed: no answer in 0.5 seconds\n"),
        )
        self.assertEqual(self.server.read_text(), "[]")
        self.assertEqual(self.creates(), [])

    def test_locked_and_no_container(self):
        (self.root / "bw-session").unlink()
        self.assertEqual(
            self.run_command("x"),
            (
                1,
                "",
                'vault-item-create: nothing from the vault for "x". Is it unlocked? Run vu.\n',
            ),
        )
        self.calls_path.unlink(missing_ok=True)
        self.marker.unlink()
        self.assertEqual(
            self.run_command("x"),
            (
                1,
                "",
                "vault-item-create: bw runs only inside the dev container (distrobox enter dev)\n",
            ),
        )
        self.assertEqual(self.calls(), [])

    def test_first_values_via_secret_load(self):
        source = self.root / "value.txt"
        source.write_text(VALUE)
        for kind, field in (("login", "login.password"), ("note", "FIELD")):
            self.server.write_text("[]")
            self.creates_path.unlink(missing_ok=True)
            self.assertEqual(self.run_command("x", "--type", kind)[0], 0)
            out, err = io.StringIO(), io.StringIO()
            with (
                patch.dict(os.environ, self.environment, clear=True),
                patch.object(vault_item, "CONTAINER_MARKER", self.marker),
                redirect_stdout(out),
                redirect_stderr(err),
            ):
                code = secret_load.main(
                    ["--from", str(source), "--to", f"vaultwarden:x#{field}"]
                )
            self.assertEqual(code, 0)
            self.assertNotIn(VALUE, out.getvalue() + err.getvalue())
            item = json.loads(self.server.read_text())[0]
            self.assertEqual(
                item["login"]["password"]
                if kind == "login"
                else item["fields"][0]["value"],
                VALUE,
            )

    def test_list_folders_exact_and_unavailable(self):
        with (
            patch.dict(os.environ, self.environment, clear=True),
            patch.object(vault_item, "CONTAINER_MARKER", self.marker),
        ):
            self.assertEqual(
                vault_item.list_folders("Infra"), [{"id": FOLDER_ID, "name": "Infra"}]
            )
            self.assertEqual(vault_item.list_folders("Absent"), [])
        self.folders_path.write_text(
            json.dumps(["junk", {"id": FOLDER_ID, "name": "Infra"}])
        )
        with (
            patch.dict(os.environ, self.environment, clear=True),
            patch.object(vault_item, "CONTAINER_MARKER", self.marker),
        ):
            self.assertEqual(
                vault_item.list_folders("Infra"), [{"id": FOLDER_ID, "name": "Infra"}]
            )
        self.environment["PATH"] = str(self.root / "missing")
        with (
            patch.dict(os.environ, self.environment, clear=True),
            patch.object(vault_item, "CONTAINER_MARKER", self.marker),
        ):
            with self.assertRaises(vault_item.VaultItemError) as raised:
                vault_item.list_folders("Infra")
            self.assertEqual(
                str(raised.exception),
                'nothing from the vault for folder "Infra". Is it unlocked? Run vu.',
            )

    def test_create_item_exit_status_and_missing_bw(self):
        with (
            patch.dict(os.environ, self.environment, clear=True),
            patch.object(vault_item, "CONTAINER_MARKER", self.marker),
        ):
            self.assertEqual(vault_item.create_item({"name": "x"}), 0)
        self.assertEqual(self.creates(), [{"name": "x"}])
        self.environment["FAKE_BW_MODE"] = "create-fails"
        with (
            patch.dict(os.environ, self.environment, clear=True),
            patch.object(vault_item, "CONTAINER_MARKER", self.marker),
        ):
            self.assertEqual(vault_item.create_item({"name": "x"}), 1)
        self.environment["PATH"] = str(self.root / "missing")
        with (
            patch.dict(os.environ, self.environment, clear=True),
            patch.object(vault_item, "CONTAINER_MARKER", self.marker),
        ):
            with self.assertRaises(vault_item.VaultItemError) as raised:
                vault_item.create_item({"name": "x"})
        self.assertEqual(str(raised.exception), "bw create could not run")

    def test_repeated_folder_uses_last(self):
        self.assertEqual(
            self.run_command("x", "--folder", "Missing", "--folder", "Infra"),
            (0, 'created "x" (login, folder Infra)\n', ""),
        )

    def test_help_via_entry(self):
        output = io.StringIO()
        with (
            patch.object(sys, "argv", ["vault-item-create", "--help"]),
            redirect_stdout(output),
        ):
            with self.assertRaises(SystemExit) as outcome:
                runpy.run_path(
                    str(ROOT / "tools/vault_item_create.py"), run_name="__main__"
                )
        self.assertEqual(outcome.exception.code, 0)
        self.assertIn("usage: vault-item-create", output.getvalue())

    def test_usage_and_help_text(self):
        usage = (
            "usage: vault-item-create [-h] [--type {login,note,ssh-key}] [--folder FOLDER]\n"
            "                         NAME\n"
        )
        code, out, err = self.run_command("--help")
        self.assertEqual((code, err), (0, ""))
        self.assertTrue(out.startswith(usage))
        code, out, err = self.run_command()
        self.assertEqual((code, out), (2, ""))
        self.assertTrue(err.startswith(usage))
        self.assertTrue(
            err.endswith(
                "vault-item-create: error: the following arguments are required: NAME\n"
            )
        )

    def test_blank_name_message(self):
        code, out, err = self.run_command(" ")
        self.assertEqual((code, out), (2, ""))
        self.assertTrue(
            err.endswith("vault-item-create: error: NAME must not be blank\n")
        )

    def test_bw_output_never_reaches_the_terminal(self):
        for mode in ("", "create-fails"):
            with self.subTest(mode=mode):
                self.server.write_text("[]")
                self.environment["FAKE_BW_MODE"] = mode
                out_file, err_file = self.root / "fd1", self.root / "fd2"
                saved = os.dup(1), os.dup(2)
                try:
                    with out_file.open("w+") as out, err_file.open("w+") as err:
                        os.dup2(out.fileno(), 1)
                        os.dup2(err.fileno(), 2)
                        self.run_command("x")
                finally:
                    os.dup2(saved[0], 1)
                    os.dup2(saved[1], 2)
                    os.close(saved[0])
                    os.close(saved[1])
                self.assertEqual(out_file.read_text(), "")
                self.assertEqual(err_file.read_text(), "")

    def test_create_item_and_list_folders_need_the_dev_container(self):
        self.marker.unlink()
        message = "bw runs only inside the dev container (distrobox enter dev)"
        with (
            patch.dict(os.environ, self.environment, clear=True),
            patch.object(vault_item, "CONTAINER_MARKER", self.marker),
        ):
            with self.assertRaises(vault_item.VaultItemError) as raised:
                vault_item.create_item({"name": "x"})
            self.assertEqual(str(raised.exception), message)
            with self.assertRaises(vault_item.VaultItemError) as raised:
                vault_item.list_folders("Infra")
            self.assertEqual(str(raised.exception), message)
        self.assertEqual(self.creates(), [])
