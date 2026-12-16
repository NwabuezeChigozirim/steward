import json
import os
import subprocess
import unittest

from helpers import ROOT, Machine

TODAY = {"STEWARD_TODAY": "2026-11-23", "STEWARD_AGENT": "codex"}
INSTALL = ROOT / "core" / "install" / "secrets"


class SecretsCase(unittest.TestCase):
    def setUp(self):
        self.machine = Machine()
        (self.machine.etc / "machine.json").write_text(json.dumps(
            {"name": "test", "role": "dev", "capabilities": ["secrets"]}))
        self.home = self.machine.state / "secrets"
        env = dict(os.environ, STEWARD_ETC=str(self.machine.etc), STEWARD_STATE=str(self.machine.state))
        result = subprocess.run([str(INSTALL)], capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)

    def tearDown(self):
        self.machine.close()

    def secret(self, *args):
        return self.machine.run("secret", *args, cwd=self.machine.home, extra_env=TODAY)

    def index(self):
        return json.loads((self.machine.etc / "secrets.json").read_text())["secrets"]

    def doctor(self):
        result = self.machine.run("doctor", "secrets-index", "--json")
        return result.returncode, json.loads(result.stdout)["results"][0]


class InstallAndAddTest(SecretsCase):
    def test_install(self):
        self.assertEqual(oct(self.home.stat().st_mode & 0o777), "0o700")
        self.assertEqual(self.index(), [])
        self.assertEqual(self.doctor()[1]["status"], "pass")

    def test_an_agents_login_folder_is_known(self):
        (self.home / "logins").mkdir(mode=0o700)
        self.assertEqual(self.doctor()[1]["status"], "fail")
        added = self.secret("add", "logins", "--kind", "agent-login", "--location", "logins", "--recovery",
                            "Log the agent in again", "--used-by", "codex")
        self.assertEqual(added.returncode, 0, added.stderr)
        self.assertEqual(self.doctor()[1]["status"], "pass")

    def test_generate_never_prints_the_value(self):
        result = self.secret("add", "api-token", "--kind", "file", "--location", "api.token", "--recovery",
                             "Password manager: API token", "--used-by", "deploy", "--generate", "--length", "48")
        self.assertEqual(result.returncode, 0, result.stderr)
        value = (self.home / "api.token").read_text().strip()
        self.assertEqual(len(value), 48)
        self.assertEqual(oct((self.home / "api.token").stat().st_mode & 0o777), "0o600")
        for command in (("list",), ("where", "api-token"), ("list", "--json")):
            self.assertNotIn(value, self.secret(*command).stdout)
        self.assertNotIn(value, (self.machine.etc / "secrets.json").read_text())
        self.assertEqual(self.doctor()[1]["status"], "pass")

    def test_import_keeps_original(self):
        original = self.machine.home / "old.env"
        original.write_text("KEY=value\n")
        result = self.secret("add", "old-env", "--kind", "file", "--location", "old.env", "--recovery", "rebuild",
                             "--import", str(original))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(original.exists())
        self.assertEqual((self.home / "old.env").read_text(), "KEY=value\n")
        self.assertIn("switch its users", result.stdout)

    def test_refusals(self):
        missing = self.secret("add", "gone", "--kind", "file", "--location", "gone.token", "--recovery", "x")
        self.assertEqual(missing.returncode, 1)
        self.assertIn("does not exist", missing.stderr)
        bad_location = self.secret("add", "bad", "--kind", "file", "--location", "../x", "--recovery", "x",
                                   "--generate")
        self.assertIn("plain file name", bad_location.stderr)
        no_recovery = self.secret("add", "x", "--kind", "external", "--location", "hPanel", "--recovery", " ")
        self.assertIn("recovery", no_recovery.stderr)
        self.secret("add", "dup", "--kind", "external", "--location", "hPanel", "--recovery", "pm")
        self.assertIn("already in the index", self.secret("add", "dup", "--kind", "external", "--location", "y",
                                                          "--recovery", "pm").stderr)
        self.assertEqual(self.secret("add", "x", "--kind", "app-env", "--location", "y", "--recovery", "z",
                                     "--generate").returncode, 1)


class ExposureTest(SecretsCase):
    def setUp(self):
        super().setUp()
        self.secret("add", "db-password", "--kind", "app-env", "--location", "coolify app web: DATABASE_URL",
                    "--recovery", "Password manager: web database")

    def test_exposed_then_rotated(self):
        result = self.secret("exposed", "db-password", "--how", "printed by docker inspect in a session")
        self.assertEqual(result.returncode, 0, result.stderr)
        entry = self.index()[0]
        self.assertEqual(entry["status"], "exposed")
        todo_id = entry["rotation_todo"]
        todo = self.machine.run("todo", "show", todo_id, "--json", cwd=self.machine.home)
        self.assertEqual(json.loads(todo.stdout)["remind"], "2026-11-23")
        code, check = self.doctor()
        self.assertEqual(code, 1)
        self.assertIn("owed a rotation", check["findings"][0]["problem"])
        again = self.secret("exposed", "db-password", "--how", "pasted in chat")
        self.assertEqual(again.returncode, 0)
        self.assertEqual(self.index()[0]["rotation_todo"], todo_id)
        self.assertEqual(len(self.index()[0]["exposures"]), 2)

        hook = subprocess.run([str(ROOT / "bin" / "steward-hook"), "--agent", "codex", "session-start"],
                              input="{}", capture_output=True, text=True, timeout=30,
                              env=dict(os.environ, STEWARD_ETC=str(self.machine.etc),
                                       STEWARD_STATE=str(self.machine.state),
                                       STEWARD_WORKSPACES=str(self.machine.workspaces), **TODAY))
        context = json.loads(hook.stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("1 secrets owe a rotation", context)
        self.assertIn("1 open to-dos, 1 due", context)

        self.assertEqual(self.secret("rotated", "db-password").returncode, 0)
        self.assertEqual(self.index()[0]["status"], "ok")
        self.assertEqual(self.index()[0]["rotated"], "2026-11-23")
        closed = json.loads(self.machine.run("todo", "show", todo_id, "--json", cwd=self.machine.home).stdout)
        self.assertEqual(closed["status"], "done")
        self.assertEqual(self.doctor()[1]["status"], "pass")

    def test_routine_rotation_needs_a_note(self):
        self.assertEqual(self.secret("rotated", "db-password").returncode, 1)
        self.assertEqual(self.secret("rotated", "db-password", "--note", "yearly").returncode, 0)

    def test_retire(self):
        self.assertEqual(self.secret("retire", "db-password").returncode, 0)
        self.assertEqual(self.index()[0]["status"], "retired")
        self.assertEqual(self.secret("exposed", "db-password", "--how", "x").returncode, 1)


class CheckTest(SecretsCase):
    def test_unlisted_and_unsafe_files(self):
        (self.home / "stray.key").write_text("x")
        os.chmod(self.home / "stray.key", 0o600)
        self.secret("add", "loose", "--kind", "file", "--location", "loose.token", "--recovery", "pm", "--generate")
        os.chmod(self.home / "loose.token", 0o644)
        problems = " | ".join(f["problem"] for f in self.doctor()[1]["findings"])
        self.assertIn("not in the index", problems)
        self.assertIn("mode 0600", problems)

    def test_hand_edited_index_is_caught(self):
        path = self.machine.etc / "secrets.json"
        path.write_text(json.dumps({"secrets": [{"name": "x", "value": "oops"}]}))
        code, check = self.doctor()
        self.assertEqual(code, 1)
        self.assertIn("keys must be exactly", check["findings"][0]["problem"])
        self.assertEqual(self.secret("list").returncode, 1)


if __name__ == "__main__":
    unittest.main()
