#!/usr/bin/env python3
"""Synthetic tests for scripts/private-checklist-set-password.

Never touches the real vault or the real vault password file: every test works
on a temporary copy with a synthetic vault encrypted with a synthetic key, and
the only credential values are clearly labelled test strings.
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import io
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import bcrypt
import yaml
from ansible.parsing.vault import VaultLib, VaultSecret

REPO_ROOT = Path(__file__).resolve().parent.parent
HELPER = REPO_ROOT / "scripts" / "private-checklist-set-password"
DEFAULTS = REPO_ROOT / "roles" / "private_checklist" / "defaults" / "main.yml"
HTPASSWD_TEMPLATE = REPO_ROOT / "roles" / "private_checklist" / "templates" / "htpasswd.j2"
ROLE_TASKS = REPO_ROOT / "roles" / "private_checklist" / "tasks" / "main.yml"

SYNTHETIC_VAULT_KEY = b"test-only-vault-key-not-a-real-one"
NEW_LOGIN = "Test-Only-New-Login-Passphrase-01"
SECOND_LOGIN = "Test-Only-Second-Login-Passphrase-02"
OLD_LOGINS = {
    "mark-debian": "Test-Only-Old-debian-Passphrase-00",
    "mark-android": "Test-Only-Old-android-Passphrase-01",
    "mark-windows-pc": "Test-Only-Old-windows-pc-Passphrase-02",
    "mark-windows-laptop": "Test-Only-Old-windows-laptop-Passphrase-03",
}
DEACTIVATED = ["mark-android", "mark-windows-pc", "mark-windows-laptop"]


def _load_helper_module():
    loader = importlib.machinery.SourceFileLoader(
        "private_checklist_helper", str(HELPER)
    )
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def _old_hash(login: str) -> str:
    return bcrypt.hashpw(
        OLD_LOGINS[login].encode(), bcrypt.gensalt(rounds=4)
    ).decode()


def _encrypt_vault(plain: dict) -> bytes:
    secret = VaultSecret(_bytes=SYNTHETIC_VAULT_KEY)
    vault = VaultLib(secrets=[("default", secret)])
    return vault.encrypt(yaml.safe_dump(plain, sort_keys=False).encode(), secret)


def _decrypt_vault(raw: bytes) -> dict:
    secret = VaultSecret(_bytes=SYNTHETIC_VAULT_KEY)
    vault = VaultLib(secrets=[("default", secret)])
    return yaml.safe_load(vault.decrypt(raw))


class HelperTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="private-helper-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.vault_file = self.tmp / "private_checklist_vault.yml"
        self.key_file = self.tmp / "vault-key"
        self.key_file.write_bytes(SYNTHETIC_VAULT_KEY + b"\n")
        os.chmod(self.key_file, 0o600)
        self.old_hashes = {name: _old_hash(name) for name in OLD_LOGINS}
        self.synthetic_users = [
            {"name": name, "hash": self.old_hashes[name]} for name in OLD_LOGINS
        ]
        self.write_vault({"private_checklist_users": self.synthetic_users})
        os.chmod(self.vault_file, 0o640)
        self.module = _load_helper_module()

    def write_vault(self, data: dict) -> bytes:
        raw = _encrypt_vault(data)
        self.vault_file.write_bytes(raw)
        return raw

    def run_helper(self, answers):
        out, err = io.StringIO(), io.StringIO()
        prompts = []

        def fake_prompt(text):
            prompts.append(text)
            return answers[len(prompts) - 1]

        rc = self.module.run(
            [
                "--vault-file",
                str(self.vault_file),
                "--vault-password-file",
                str(self.key_file),
            ],
            prompt=fake_prompt,
            stdout=out,
            stderr=err,
        )
        return rc, out.getvalue(), err.getvalue(), prompts

    def assert_no_leak(self, text: str):
        self.assertNotIn("$2", text)
        for name, old_hash in self.old_hashes.items():
            self.assertNotIn(old_hash, text)
            self.assertNotIn(OLD_LOGINS[name], text)
        self.assertNotIn(NEW_LOGIN, text)
        self.assertNotIn(SECOND_LOGIN, text)

    def assert_no_plaintext_on_disk(self, root: Path):
        needles = [NEW_LOGIN, SECOND_LOGIN, *OLD_LOGINS.values()]
        for path in root.rglob("*"):
            if not path.is_file():
                continue
            blob = path.read_bytes()
            for needle in needles:
                self.assertNotIn(
                    needle.encode(), blob, f"plaintext found in {path}"
                )

    def test_helper_is_executable_script(self):
        self.assertTrue(os.access(HELPER, os.X_OK))
        self.assertTrue(HELPER.read_bytes().startswith(b"#!/usr/bin/env python3"))

    def test_success_rotates_mark_debian_and_deactivates_others(self):
        listed_before = sorted(p.name for p in self.tmp.iterdir())
        rc, out, err, prompts = self.run_helper([NEW_LOGIN, NEW_LOGIN])

        self.assertEqual(rc, 0, err)
        self.assertEqual(err, "")
        self.assertEqual(len(prompts), 2)
        self.assertEqual(
            out.splitlines(),
            [
                "bijgewerkt: mark-debian (actief)",
                "gedeactiveerd: mark-android, mark-windows-pc, mark-windows-laptop",
            ],
        )
        self.assert_no_leak(out + err)

        raw = self.vault_file.read_bytes()
        self.assertTrue(raw.startswith(b"$ANSIBLE_VAULT;1.1;AES256"))
        data = _decrypt_vault(raw)
        users = data["private_checklist_users"]
        self.assertEqual([u["name"] for u in users], ["mark-debian"])
        new_hash = users[0]["hash"]
        self.assertEqual(new_hash.split("$")[2], "12")
        self.assertTrue(bcrypt.checkpw(NEW_LOGIN.encode(), new_hash.encode()))
        for name in DEACTIVATED:
            self.assertFalse(
                bcrypt.checkpw(OLD_LOGINS[name].encode(), new_hash.encode())
            )

        self.assertEqual(
            stat.S_IMODE(self.vault_file.stat().st_mode),
            0o640,
            "vault file mode must be preserved",
        )
        no_leftovers = sorted(p.name for p in self.tmp.iterdir())
        self.assertEqual(
            [n for n in no_leftovers if n not in listed_before],
            [],
            "no temporary file may remain next to the vault",
        )
        self.assert_no_plaintext_on_disk(self.tmp)

    def test_no_temp_files_left_in_tmpdir(self):
        old_tempdir = tempfile.tempdir
        dedicated = self.tmp / "tmpdir"
        dedicated.mkdir()
        tempfile.tempdir = str(dedicated)
        self.addCleanup(setattr, tempfile, "tempdir", old_tempdir)

        rc, out, err, _ = self.run_helper([NEW_LOGIN, NEW_LOGIN])
        self.assertEqual(rc, 0, err)
        self.assertEqual(list(dedicated.iterdir()), [])
        self.assert_no_plaintext_on_disk(dedicated)

    def test_mismatch_refused_and_vault_untouched(self):
        before = self.vault_file.read_bytes()
        rc, out, err, _ = self.run_helper([NEW_LOGIN, "Test-Only-Other-Passphrase-99"])
        self.assertNotEqual(rc, 0)
        self.assertEqual(out, "")
        self.assertIn("komen niet overeen", err)
        self.assert_no_leak(out + err)
        self.assertEqual(self.vault_file.read_bytes(), before)
        self.assertEqual(
            sorted(p.name for p in self.tmp.iterdir()),
            ["private_checklist_vault.yml", "vault-key"],
        )

    def test_short_and_empty_refused(self):
        before = self.vault_file.read_bytes()
        for answer in ["", "short", "15-tekens-hier", "x" * 73]:
            with self.subTest(answer_length=len(answer)):
                rc, out, err, _ = self.run_helper([answer, answer])
                self.assertNotEqual(rc, 0)
                self.assertEqual(out, "")
                self.assertTrue(err.startswith("geweigerd:"))
                self.assertNotIn("Traceback", err)
                self.assert_not_contains_secret(err, answer)
                self.assertEqual(self.vault_file.read_bytes(), before)

    def assert_not_contains_secret(self, text: str, value: str):
        if len(value) >= 4:
            self.assertNotIn(value, text)

    def test_wrong_vault_key_refused_without_traceback(self):
        wrong_key = self.tmp / "wrong-key"
        wrong_key.write_bytes(b"another-test-only-key\n")
        os.chmod(wrong_key, 0o600)
        before = self.vault_file.read_bytes()
        out, err = io.StringIO(), io.StringIO()
        rc = self.module.run(
            [
                "--vault-file",
                str(self.vault_file),
                "--vault-password-file",
                str(wrong_key),
            ],
            prompt=lambda text: NEW_LOGIN,
            stdout=out,
            stderr=err,
        )
        self.assertEqual(rc, 2)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("kon niet worden ontsleuteld", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())
        self.assertEqual(self.vault_file.read_bytes(), before)

    def test_repeated_run_keeps_only_mark_debian(self):
        rc, _, err, _ = self.run_helper([NEW_LOGIN, NEW_LOGIN])
        self.assertEqual(rc, 0, err)
        rc, out, err, _ = self.run_helper([SECOND_LOGIN, SECOND_LOGIN])
        self.assertEqual(rc, 0, err)
        self.assertEqual(out.splitlines(), ["bijgewerkt: mark-debian (actief)"])
        self.assert_no_leak(out + err)
        data = _decrypt_vault(self.vault_file.read_bytes())
        users = data["private_checklist_users"]
        self.assertEqual([u["name"] for u in users], ["mark-debian"])
        self.assertTrue(
            bcrypt.checkpw(SECOND_LOGIN.encode(), users[0]["hash"].encode())
        )
        self.assertEqual(stat.S_IMODE(self.vault_file.stat().st_mode), 0o640)

    def test_other_vault_keys_survive(self):
        self.write_vault(
            {
                "private_checklist_users": self.synthetic_users,
                "unrelated_key": ["keep", "me"],
            }
        )
        rc, _, err, _ = self.run_helper([NEW_LOGIN, NEW_LOGIN])
        self.assertEqual(rc, 0, err)
        data = _decrypt_vault(self.vault_file.read_bytes())
        self.assertEqual(data["unrelated_key"], ["keep", "me"])
        self.assertEqual([u["name"] for u in data["private_checklist_users"]], ["mark-debian"])

    def _run_playbook(self, play: dict):
        play_path = self.tmp / "play.yml"
        play_path.write_text(yaml.safe_dump([play], sort_keys=False))
        cmd = [
            "ansible-playbook",
            "-i",
            "localhost,",
            "-c",
            "local",
            "--vault-password-file",
            str(self.key_file),
            str(play_path),
        ]
        env = dict(os.environ)
        env["ANSIBLE_LOCALHOST_WARNING"] = "False"
        return subprocess.run(
            cmd, cwd=str(REPO_ROOT), env=env, capture_output=True, text=True
        )

    def test_role_template_renders_one_line_after_rotation(self):
        rc, _, err, _ = self.run_helper([NEW_LOGIN, NEW_LOGIN])
        self.assertEqual(rc, 0, err)
        new_hash = _decrypt_vault(self.vault_file.read_bytes())[
            "private_checklist_users"
        ][0]["hash"]
        rendered = self.tmp / "htpasswd.out"
        play = {
            "hosts": "localhost",
            "connection": "local",
            "gather_facts": False,
            "vars_files": [str(self.vault_file)],
            "tasks": [
                {"ansible.builtin.include_vars": {"file": str(DEFAULTS)}},
                {
                    "ansible.builtin.assert": {
                        "that": ["private_checklist_active_users | length == 1"]
                    }
                },
                {
                    "ansible.builtin.template": {
                        "src": str(HTPASSWD_TEMPLATE),
                        "dest": str(rendered),
                    }
                },
            ],
        }
        result = self._run_playbook(play)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        content = rendered.read_text()
        self.assertEqual(content, f"mark-debian:{new_hash}\n")
        for name in DEACTIVATED:
            self.assertNotIn(name, content)
            self.assertNotIn(self.old_hashes[name], content)
        self.assertEqual(len(content.splitlines()), 1)

    def test_role_assert_refuses_empty_active_set(self):
        self.write_vault(
            {
                "private_checklist_users": [
                    {"name": "mark-debian", "hash": "", "active": False},
                    {"name": "mark-android", "hash": self.old_hashes["mark-android"], "active": False},
                ]
            }
        )
        rendered = self.tmp / "htpasswd.out"
        play = {
            "hosts": "localhost",
            "connection": "local",
            "gather_facts": False,
            "vars_files": [str(self.vault_file)],
            "tasks": [
                {"ansible.builtin.include_vars": {"file": str(DEFAULTS)}},
                {
                    "ansible.builtin.assert": {
                        "that": ["private_checklist_active_users | length > 0"],
                        "fail_msg": "refusing to render an htpasswd file that would lock every device out",
                    }
                },
                {
                    "ansible.builtin.template": {
                        "src": str(HTPASSWD_TEMPLATE),
                        "dest": str(rendered),
                    }
                },
            ],
        }
        result = self._run_playbook(play)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("refusing to render", result.stdout + result.stderr)
        self.assertFalse(rendered.exists())

    def test_inactive_entry_renders_no_line(self):
        self.write_vault(
            {
                "private_checklist_users": [
                    {"name": "mark-debian", "hash": self.old_hashes["mark-debian"]},
                    {
                        "name": "mark-android",
                        "hash": self.old_hashes["mark-android"],
                        "active": False,
                    },
                    {"name": "mark-windows-pc", "hash": ""},
                ]
            }
        )
        rendered = self.tmp / "htpasswd.out"
        play = {
            "hosts": "localhost",
            "connection": "local",
            "gather_facts": False,
            "vars_files": [str(self.vault_file)],
            "tasks": [
                {"ansible.builtin.include_vars": {"file": str(DEFAULTS)}},
                {
                    "ansible.builtin.template": {
                        "src": str(HTPASSWD_TEMPLATE),
                        "dest": str(rendered),
                    }
                },
            ],
        }
        result = self._run_playbook(play)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(
            rendered.read_text(),
            f"mark-debian:{self.old_hashes['mark-debian']}\n",
        )

    def test_role_tasks_never_write_a_plaintext_passphrase_file(self):
        tasks = yaml.safe_load(ROLE_TASKS.read_text())

        def walk(value):
            if isinstance(value, dict):
                for key, item in value.items():
                    yield key, item
                    yield from walk(item)
            elif isinstance(value, list):
                for item in value:
                    yield from walk(item)

        for _task in tasks:
            for _key, value in walk(_task):
                if isinstance(value, str):
                    self.assertNotIn("passwords.txt", value)
                    self.assertNotIn("private-checklist-passwords", value)


if __name__ == "__main__":
    unittest.main(verbosity=2)
