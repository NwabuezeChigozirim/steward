import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from helpers import ROOT, Machine

from steward import guards, hookio

INSTALL = ROOT / "capabilities" / "commit-authorship" / "install"
UNINSTALL = ROOT / "capabilities" / "commit-authorship" / "uninstall"
IDENTITY = {"name": "Test Operator", "email": "operator@example.com", "other_emails": ["op@example.org"]}


class AuthorshipCase(unittest.TestCase):
    def setUp(self):
        self.machine = Machine()
        self.root = self.machine.home.parent
        self.hooks = self.root / "hooks"
        self.gitconfig = self.root / "gitconfig"
        (self.machine.etc / "machine.json").write_text(json.dumps(
            {"name": "test", "role": "dev", "capabilities": []}))
        self.machine.config("identity", json.dumps(IDENTITY))
        self.env = dict(os.environ, STEWARD_ETC=str(self.machine.etc), STEWARD_STATE=str(self.machine.state),
                        STEWARD_BACKUPS=str(self.machine.backups), STEWARD_WORKSPACES=str(self.machine.workspaces),
                        STEWARD_GIT_HOOKS_DIR=str(self.hooks), GIT_CONFIG_SYSTEM=str(self.gitconfig),
                        GIT_CONFIG_GLOBAL=str(self.root / "global-gitconfig"), HOME=str(self.machine.home))
        for key in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"):
            self.env.pop(key, None)

    def tearDown(self):
        self.machine.close()

    def run_cmd(self, argv, cwd=None, env=None, input_text=None):
        return subprocess.run(argv, cwd=cwd, env={**self.env, **(env or {})}, capture_output=True, text=True,
                              input=input_text, timeout=60)

    def git(self, repo, *args, env=None):
        return self.run_cmd(["git", *args], cwd=repo, env=env)

    def install(self):
        result = self.run_cmd([str(INSTALL)])
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def repo(self, name="repo"):
        path = self.machine.workspaces / name
        path.mkdir()
        self.git(path, "init", "-q", "-b", "main")
        return path

    def commit(self, repo, message, env=None, extra=()):
        (repo / "file.txt").write_text(message)
        self.git(repo, "add", "file.txt")
        return self.git(repo, *extra, "commit", "-q", "-m", message, env=env)


class InstallTest(AuthorshipCase):
    def test_dry_run_changes_nothing(self):
        result = self.run_cmd([str(INSTALL), "--dry-run"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Would set system git config user.useConfigOnly = true", result.stdout)
        self.assertFalse(self.hooks.exists())
        self.assertFalse(self.gitconfig.exists())

    def test_install_is_complete_and_idempotent(self):
        self.install()
        second = self.install()
        self.assertIn("Backup:", second.stdout)
        get = lambda key: self.run_cmd(["git", "config", "--system", "--get-all", key]).stdout.split()
        self.assertEqual(get("core.hooksPath"), [str(self.hooks)])
        self.assertEqual(get("user.useConfigOnly"), ["true"])
        self.assertEqual(sorted(get("steward.allowedEmail")), ["op@example.org", "operator@example.com"])
        self.assertEqual(os.readlink(self.hooks / "pre-push"), "_dispatch")
        self.assertEqual(os.readlink(self.hooks / "reference-transaction"), "_delegate")
        self.assertNotIn("@STEWARD_LIB@", (self.hooks / "_dispatch").read_text())

    def test_refuses_without_identity(self):
        (self.machine.etc / "config" / "identity.json").unlink()
        self.assertEqual(self.run_cmd([str(INSTALL)]).returncode, 3)
        self.machine.config("identity", json.dumps({**IDENTITY, "name": "Claude", "email": "a@example.com"}))
        self.assertEqual(self.run_cmd([str(INSTALL)]).returncode, 3)

    def test_uninstall(self):
        self.install()
        result = self.run_cmd([str(UNINSTALL)])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.run_cmd(["git", "config", "--system", "--get", "core.hooksPath"]).stdout, "")
        self.assertIn("Test Operator", self.run_cmd(["git", "config", "--system", "--get", "user.name"]).stdout)


class HookTest(AuthorshipCase):
    def setUp(self):
        super().setUp()
        self.install()
        self.repository = self.repo()

    def test_attribution_removed_and_logged(self):
        result = self.commit(self.repository, "Add file\n\nCo-Authored-By: Claude <bot@example.com>\n"
                                              "🤖 Generated with [Claude Code](https://example.com)\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        message = self.git(self.repository, "log", "-1", "--format=%B").stdout
        self.assertEqual(message.strip(), "Add file")
        events = (self.machine.state / "events").glob("*.jsonl")
        logged = [json.loads(line) for path in events for line in path.read_text().splitlines()]
        self.assertTrue(any("removed commit attribution" in e["summary"] for e in logged))

    def test_operator_identity_used_and_others_rejected(self):
        self.assertEqual(self.commit(self.repository, "first").returncode, 0)
        author = self.git(self.repository, "log", "-1", "--format=%an <%ae>").stdout.strip()
        self.assertEqual(author, "Test Operator <operator@example.com>")
        other = self.commit(self.repository, "second", extra=("-c", "user.email=someone@example.net"))
        self.assertNotEqual(other.returncode, 0)
        self.assertIn("not one of the operator's identities", other.stderr)
        agent = self.commit(self.repository, "third", env={"GIT_AUTHOR_NAME": "Claude",
                                                           "GIT_AUTHOR_EMAIL": "cursoragent@example.com"})
        self.assertNotEqual(agent.returncode, 0)
        self.assertIn("agent identity", agent.stderr)
        listed = self.commit(self.repository, "fourth", extra=("-c", "user.email=op@example.org"))
        self.assertEqual(listed.returncode, 0, listed.stderr)

    def test_no_identity_guessing(self):
        self.run_cmd(["git", "config", "--system", "--unset", "user.email"])
        result = self.commit(self.repository, "no identity")
        self.assertNotEqual(result.returncode, 0)

    def test_pre_push_scans_outgoing_commits(self):
        remote = self.root / "remote.git"
        self.run_cmd(["git", "init", "-q", "--bare", str(remote)])
        self.git(self.repository, "remote", "add", "origin", str(remote))
        self.commit(self.repository, "good")
        self.assertEqual(self.git(self.repository, "push", "-q", "origin", "main").returncode, 0)
        sneaky = self.commit(self.repository, "sneaky\n\nCo-Authored-By: Codex <bot@example.com>",
                             extra=("-c", "core.hooksPath=/dev/null", "-c", "user.email=someone@example.net"))
        self.assertEqual(sneaky.returncode, 0, sneaky.stderr)
        pushed = self.git(self.repository, "push", "origin", "main")
        self.assertNotEqual(pushed.returncode, 0)
        self.assertIn("not one of the operator's identities", pushed.stderr)
        self.assertIn("message carries agent attribution", pushed.stderr)

    def test_repository_hooks_still_run(self):
        hook = self.repository / ".git" / "hooks" / "post-commit"
        hook.write_text("#!/bin/sh\ntouch \"$(git rev-parse --show-toplevel)/.post-commit-ran\"\n")
        hook.chmod(0o755)
        self.commit(self.repository, "with local hook")
        self.assertTrue((self.repository / ".post-commit-ran").exists())


class CheckAndGuardTest(AuthorshipCase):
    def doctor(self):
        result = self.run_cmd([str(ROOT / "bin" / "steward"), "doctor", "commit-authorship", "--json"])
        return json.loads(result.stdout)["results"][0]

    def test_check_before_and_after(self):
        (self.machine.etc / "machine.json").write_text(json.dumps(
            {"name": "test", "role": "dev", "capabilities": ["commit-authorship"]}))
        self.assertEqual(self.doctor()["status"], "fail")
        self.install()
        self.assertEqual(self.doctor()["status"], "pass", self.doctor())
        bad = self.repo("bad")
        self.git(bad, "config", "--local", "core.hooksPath", ".husky")
        self.git(bad, "config", "--local", "user.email", "someone@example.net")
        problems = " | ".join(f["problem"] for f in self.doctor()["findings"])
        self.assertIn("sets its own core.hooksPath", problems)
        self.assertIn("not one of the operator's emails", problems)

    def test_bypass_guard(self):
        self.install()
        (self.machine.etc / "machine.json").write_text(json.dumps(
            {"name": "test", "role": "dev", "capabilities": ["commit-authorship"]}))
        saved = {k: os.environ.get(k) for k in ("STEWARD_ETC", "GIT_CONFIG_SYSTEM", "STEWARD_GIT_HOOKS_DIR")}
        os.environ.update(STEWARD_ETC=str(self.machine.etc), GIT_CONFIG_SYSTEM=str(self.gitconfig),
                          STEWARD_GIT_HOOKS_DIR=str(self.hooks))
        try:
            loaded = {g.name: g for g in guards.discover()}
            self.assertIn("git-bypass", loaded)
            guard = loaded["git-bypass"]
            self.assertEqual(guard.problems, [])

            def blocked(command, tool="Bash", tool_input=None):
                event = hookio.parse("codex", "before-tool", json.dumps(
                    {"tool_name": tool, "tool_input": tool_input or {"command": command}}))
                return bool(guards.evaluate(event, [guard])[0])
            for command in ("git -c core.hooksPath=/dev/null commit -m x", "git config core.hooksPath .husky",
                            "git config --global user.email someone@example.net",
                            "GIT_AUTHOR_EMAIL=someone@example.net git commit -m x", "git push --no-verify",
                            'git commit --author="X <someone@example.net>" -m x',
                            f"rm -rf {self.hooks}", "sudo tee -a /etc/gitconfig"):
                self.assertTrue(blocked(command), command)
            for command in ("git commit -m fix", "git config user.email op@example.org", "git push origin main",
                            f"ls {self.hooks}", "git -c color.ui=always log"):
                self.assertFalse(blocked(command), command)
            self.assertTrue(blocked("", tool="Edit", tool_input={"file_path": "/etc/gitconfig"}))
        finally:
            for key, value in saved.items():
                os.environ.pop(key, None) if value is None else os.environ.__setitem__(key, value)


class CapabilityCommandTest(AuthorshipCase):
    def steward(self, *args):
        return self.run_cmd([str(ROOT / "bin" / "steward"), *args])

    def test_list_enable_disable(self):
        listing = self.steward("capability", "list")
        self.assertIn("off  commit-authorship", listing.stdout)
        dry = self.steward("capability", "enable", "commit-authorship", "--dry-run")
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertEqual(json.loads((self.machine.etc / "machine.json").read_text())["capabilities"], [])
        enabled = self.steward("capability", "enable", "commit-authorship")
        self.assertEqual(enabled.returncode, 0, enabled.stderr)
        self.assertEqual(json.loads((self.machine.etc / "machine.json").read_text())["capabilities"],
                         ["commit-authorship"])
        self.assertIn("git-bypass", self.steward("help").stdout)
        disabled = self.steward("capability", "disable", "commit-authorship")
        self.assertEqual(disabled.returncode, 0, disabled.stderr)
        self.assertNotIn("git-bypass", self.steward("help").stdout)

    def test_unknown_and_unset_machine(self):
        self.assertEqual(self.steward("capability", "enable", "nope").returncode, 2)
        (self.machine.etc / "machine.json").unlink()
        self.assertEqual(self.steward("capability", "enable", "commit-authorship").returncode, 3)


if __name__ == "__main__":
    unittest.main()
