import json
import os
import shutil
import subprocess
import tarfile
import time
import unittest

from helpers import ROOT, Machine

from steward import workspaces as ws
from steward.config import ConfigError

IDENTITY = {"GIT_AUTHOR_NAME": "Test Operator", "GIT_AUTHOR_EMAIL": "operator@example.com",
            "GIT_COMMITTER_NAME": "Test Operator", "GIT_COMMITTER_EMAIL": "operator@example.com"}


class Case(unittest.TestCase):
    def setUp(self):
        self.machine = Machine()
        (self.machine.etc / "machine.json").write_text(json.dumps({"name": "t", "role": "dev",
                                                                   "capabilities": ["workspaces"]}))
        import pwd
        self.user = pwd.getpwuid(os.geteuid()).pw_name
        self.machine.config("workspaces", json.dumps({"user": self.user, "stale_days": 3,
                                                      "ignore": [{"name": "tools", "why": "downloads"}]}))
        self.root = self.machine.workspaces
        # An empty system Git configuration: on a machine run by Steward, the real one rejects the test identity.
        self.gitconfig = self.machine.home / "gitconfig-system"
        self.gitconfig.touch()
        isolated = {"STEWARD_ETC": str(self.machine.etc), "STEWARD_WORKSPACES": str(self.root),
                    "GIT_CONFIG_SYSTEM": str(self.gitconfig), "GIT_CONFIG_GLOBAL": "/dev/null"}
        self.saved = {k: os.environ.get(k) for k in isolated}
        os.environ.update(isolated)

    def tearDown(self):
        for key, value in self.saved.items():
            os.environ.pop(key, None) if value is None else os.environ.__setitem__(key, value)
        self.machine.close()

    def project(self, *args):
        return self.machine.run("project", *args, extra_env={**IDENTITY, "STEWARD_BACKUPS": str(self.machine.backups)})

    def git(self, folder, *args, env=None):
        return subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True,
                              env={**os.environ, **IDENTITY, **(env or {})})

    def new(self, slug="shop"):
        result = self.project("new", slug, "--purpose", "A test shop", "--no-remote", "--remote-why", "test")
        self.assertEqual(result.returncode, 0, result.stderr)
        return self.root / slug


class NewProjectTest(Case):
    def test_new_project(self):
        folder = self.new()
        for name in ("README.md", "AGENTS.md", ".gitignore", ".steward/project.json"):
            self.assertTrue((folder / name).is_file(), name)
        data = json.loads((folder / ".steward" / "project.json").read_text())
        self.assertEqual((data["status"], data["remote_required"], data["remote_why"]), ("active", False, "test"))
        self.assertEqual(self.git(folder, "log", "--format=%an").stdout.strip(), "Test Operator")
        self.assertEqual(self.git(folder, "status", "--porcelain").stdout, "")

    def test_refusals(self):
        self.assertIn("--remote-why", self.project("new", "x", "--purpose", "p", "--no-remote").stderr)
        self.assertEqual(self.project("new", "Bad Slug", "--purpose", "p", "--no-remote", "--remote-why", "t").returncode, 1)
        self.new()
        self.assertIn("already exists", self.project("new", "shop", "--purpose", "p", "--no-remote",
                                                     "--remote-why", "t").stderr)
        dry = self.project("new", "other", "--purpose", "p", "--dry-run")
        self.assertIn("private GitHub repository", dry.stdout)
        self.assertFalse((self.root / "other").exists())

    def test_register_and_list(self):
        (self.root / "loose").mkdir()
        listing = self.project("list").stdout
        self.assertIn("unregistered", listing)
        self.assertEqual(self.project("register", "loose", "--purpose", "old work", "--no-remote",
                                      "--remote-why", "scratch").returncode, 0)
        self.assertIn("already registered", self.project("register", "loose", "--purpose", "x", "--no-remote",
                                                         "--remote-why", "y").stderr)


class RegistryTest(Case):
    def problems(self, now=None):
        return [(os.path.basename(s), p) for s, p, _ in ws.registry_problems(ws.settings(), now)]

    def test_findings(self):
        (self.root / "tools").mkdir()
        (self.root / "loose").mkdir()
        folder = self.new()
        nogit = self.root / "nogit"
        nogit.mkdir()
        ws.write_project(nogit, {"name": "nogit", "purpose": "x", "status": "active", "owner": "o",
                                 "remote_required": True, "remote_why": None}, self.user)
        problems = dict(self.problems())
        self.assertNotIn("tools", problems)
        self.assertIn("not registered", problems["loose"])
        self.assertIn("without Git", problems["nogit"])
        self.assertNotIn("shop", problems)

        data = json.loads((folder / ".steward" / "project.json").read_text())
        data.update(remote_required=True, remote_why=None)
        (folder / ".steward" / "project.json").write_text(json.dumps(data))
        self.git(folder, "add", "-A")
        self.git(folder, "commit", "-q", "-m", "require remote")
        self.assertIn("no remote", dict(self.problems())["shop"])

    def test_a_group_is_checked_repository_by_repository(self):
        folder = self.root / "suite"
        folder.mkdir()
        ws.write_project(folder, {"name": "suite", "purpose": "x", "status": "active", "owner": "o",
                                  "remote_required": False, "remote_why": "none yet"}, self.user)
        self.assertIn("holds no repository", self.project("group", "suite").stderr)
        for name in ("api", "app"):
            subprocess.run(["git", "init", "-q", str(folder / name)], check=True)
        self.assertIn("without Git", dict(self.problems())["suite"])
        marked = self.project("group", "suite")
        self.assertIn("2 repositories: api, app", marked.stdout, marked.stderr)
        self.assertEqual({n for n, p in self.problems() if "no remote" in p}, {"api", "app"})
        self.assertNotIn("suite", dict(self.problems()))
        self.git(folder / "api", "remote", "add", "origin", "elsewhere")
        self.git(folder / "app", "remote", "add", "origin", "elsewhere")
        self.assertEqual(self.problems(), [])
        self.assertIn("group of 2 repositories", self.project("list").stdout)
        self.assertEqual(self.project("group", "suite", "--undo", "--remote-why", "x").returncode, 0)
        self.assertIn("without Git", dict(self.problems())["suite"])

    def test_stale_work(self):
        folder = self.new()
        remote = self.machine.home / "remote.git"
        subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
        self.git(folder, "remote", "add", "origin", str(remote))
        self.git(folder, "push", "-q", "origin", "main")
        self.assertEqual(self.problems(), [])
        (folder / "draft.txt").write_text("x")
        old = time.time() - 10 * 86400
        os.utime(folder / "draft.txt", (old, old))
        (folder / "new.txt").write_text("y")
        self.git(folder, "add", "new.txt")
        self.git(folder, "commit", "-q", "-m", "old commit", env={"GIT_COMMITTER_DATE": "@%d +0000" % old})
        problems = [p for _, p in self.problems()]
        self.assertTrue(any("uncommitted work 10 days old" in p for p in problems), problems)
        self.assertTrue(any("1 commits not pushed for 10 days" in p for p in problems), problems)

        hook = subprocess.run([str(ROOT / "bin" / "steward-hook"), "--agent", "codex", "session-start"],
                              input=json.dumps({"cwd": str(folder / "src")}), capture_output=True, text=True,
                              env=dict(os.environ, STEWARD_STATE=str(self.machine.state)), timeout=30)
        self.assertIn("this project (shop) has uncommitted work", hook.stdout)


class GitAccessTest(Case):
    """Git works in every workspace whoever owns it (D108). GIT_TEST_ASSUME_DIFFERENT_OWNER is Git's own switch for
    treating each repository as another account's."""

    def setUp(self):
        super().setUp()
        self.other = {"GIT_TEST_ASSUME_DIFFERENT_OWNER": "1"}

    def script(self, *parts):
        return subprocess.run([str(ROOT.joinpath("catalog", "workspaces", *parts[:1])), *parts[1:]], capture_output=True,
                              text=True, env={**os.environ, **self.other}, timeout=60)

    def exceptions(self):
        return subprocess.run(["git", "config", "--system", "--get-all", "safe.directory"], capture_output=True,
                              text=True, env={**os.environ, **self.other}).stdout.split()

    @unittest.skipUnless(shutil.which("setfacl"), "needs the acl tools")
    def test_install_lets_git_work_everywhere(self):
        repos = [self.root / "shop", self.root / "shop" / "backend", self.root / ".worktree"]
        for repo in repos[:2]:
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
        self.git(repos[0], "commit", "-q", "--allow-empty", "-m", "start")
        self.git(repos[0], "worktree", "add", "-q", "--detach", str(repos[2]))
        for repo in repos:
            self.assertIn("dubious ownership", self.git(repo, "status", env=self.other).stderr)
        before = self.machine.run("doctor", "workspace-git", extra_env=self.other)
        self.assertEqual(before.returncode, 1, before.stdout + before.stderr)
        for repo in repos:
            self.assertIn(f"{repo}: Git refuses", before.stdout)

        self.assertIn("Would add system git config safe.directory", self.script("install", "--dry-run").stdout)
        self.assertEqual(self.exceptions(), [])
        subprocess.run(["git", "config", "--system", "--add", "safe.directory", "/srv/kept"], check=True,
                       env={**os.environ, **self.other})
        for _ in range(2):
            result = self.script("install")
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.exceptions(), ["/srv/kept", f"{self.root}/*"])
        for repo in repos:
            self.assertEqual(self.git(repo, "status", env=self.other).returncode, 0)
        after = self.machine.run("doctor", "workspace-git", extra_env=self.other)
        self.assertEqual(after.returncode, 0, after.stdout + after.stderr)

        outside = self.machine.home / "outside"
        subprocess.run(["git", "init", "-q", str(outside)], check=True)
        self.assertIn("dubious ownership", self.git(outside, "status", env=self.other).stderr)

        self.assertEqual(self.script("uninstall").returncode, 0)
        self.assertEqual(self.exceptions(), ["/srv/kept"])

    @unittest.skipUnless(os.geteuid() == 0 and shutil.which("setfacl") and shutil.which("runuser"), "needs root and acl")
    def test_only_files_the_account_cannot_edit_count(self):
        self.machine.home.parent.chmod(0o755)
        folder = self.root / "shop"
        (folder / ".git" / "objects").mkdir(parents=True)
        for name in ("editable", "blocked", ".git/objects/object"):
            (folder / name).write_text("x")
            (folder / name).chmod(0o644)
        (folder / ".git" / "objects" / "object").chmod(0o444)
        subprocess.run(["setfacl", "-m", "u:nobody:rwx", str(folder), str(folder / ".git"),
                        str(folder / ".git" / "objects"), str(folder / "editable")], check=True)
        self.assertEqual(ws.not_editable(folder, "nobody"), [folder / "blocked"])


class TidyTest(Case):
    def test_clean_and_archive(self):
        folder = self.new()
        for cache in ("node_modules/pkg", "app/.next", "crate/target/debug"):
            (folder / cache).mkdir(parents=True)
            (folder / cache / "blob").write_bytes(b"x" * 2048)
        listed = self.project("clean", "shop")
        self.assertIn("3 cache folders", listed.stdout)
        self.assertTrue((folder / "node_modules").exists())
        self.assertEqual(self.project("clean", "shop", "--confirm").returncode, 0)
        self.assertFalse((folder / "node_modules").exists())
        self.assertTrue((folder / ".git").exists())

        self.assertEqual(self.project("archive", "shop", "--keep").returncode, 2)
        kept = self.project("archive", "shop", "--operator-approved", "yes", "--keep")
        self.assertEqual(kept.returncode, 0, kept.stderr)
        archives = list((self.machine.backups / "projects").glob("shop-*.tar.gz"))
        self.assertEqual(len(archives), 1)
        self.assertTrue(archives[0].with_name(archives[0].name + ".sha256").is_file())
        with tarfile.open(archives[0]) as archive:
            self.assertIn("shop/README.md", archive.getnames())
        self.assertTrue(folder.exists())
        removed = self.project("archive", "shop", "--operator-approved", "yes")
        self.assertEqual(removed.returncode, 0, removed.stderr)
        self.assertFalse(folder.exists())

    def test_settings_validation(self):
        for bad, fragment in (({"stale_days": 0}, "stale_days"), ({"cache_dirs": [".git"]}, "never .git"),
                              ({"ignore": ["tools"]}, "ignore must be"), ({"user": "Bad User"}, "account name")):
            self.machine.config("workspaces", json.dumps(bad))
            with self.assertRaisesRegex(ConfigError, fragment):
                ws.settings()


if __name__ == "__main__":
    unittest.main()
