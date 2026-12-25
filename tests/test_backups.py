import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path

from helpers import Machine

from unittest import mock

from steward import backups as bk
from steward import secretsindex
from steward.config import ConfigError

RESTIC = os.environ.get("STEWARD_RESTIC") or shutil.which("restic")


class BackupCase(unittest.TestCase):
    capabilities = ["backups", "secrets"]

    def setUp(self):
        self.machine = Machine()
        (self.machine.etc / "machine.json").write_text(
            json.dumps({"name": "t", "role": "host", "capabilities": self.capabilities}))
        self.env = {"STEWARD_ETC": str(self.machine.etc), "STEWARD_STATE": str(self.machine.state),
                    "STEWARD_BACKUPS": str(self.machine.backups), "STEWARD_ADMIN_HOME": str(self.machine.home),
                    "STEWARD_WORKSPACES": str(self.machine.workspaces)}
        if RESTIC:
            self.env["STEWARD_RESTIC"] = RESTIC
        self.saved = {k: os.environ.get(k) for k in self.env}
        os.environ.update(self.env)

    def tearDown(self):
        for key, value in self.saved.items():
            os.environ.pop(key, None) if value is None else os.environ.__setitem__(key, value)
        self.machine.close()

    def jobs(self, jobs, rebuildable=()):
        self.machine.config("backups", json.dumps({"jobs": jobs, "rebuildable": list(rebuildable)}))


class SettingsTest(BackupCase):
    def test_defaults(self):
        config = bk.settings()
        self.assertEqual(config["repository"], str(self.machine.backups / "restic"))
        self.assertEqual(config["keep"], {"daily": 7, "weekly": 4, "monthly": 6})

    def test_strict_jobs(self):
        cases = (({"jobs": [{"name": "a", "type": "tar", "why": "x"}]}, "type must be"),
                 ({"jobs": [{"name": "a", "type": "volume", "why": "x"}]}, "exactly"),
                 ({"jobs": [{"name": "a", "type": "files", "paths": ["rel"], "why": "x"}]}, "absolute"),
                 ({"jobs": [{"name": "a", "type": "volume", "volume": "v", "why": " "}]}, "what would be lost"),
                 ({"jobs": [{"name": "a", "type": "volume", "volume": "v", "why": "x"}] * 2}, "unique"),
                 ({"rebuildable": [{"store": "x"}]}, "rebuildable"),
                 ({"keep": {"hourly": 3}}, "keep"), ({"keep": 3}, "keep"),
                 ({"repository": "relative/path"}, "repository"), ({"password_file": "/etc/key"}, "secrets home"))
        for data, fragment in cases:
            self.machine.config("backups", json.dumps(data))
            with self.assertRaisesRegex(ConfigError, fragment, msg=data):
                bk.settings()


class CoverageTest(BackupCase):
    STORES = {"volumes": ["shop-db-data", "uploads", "registry-data", "a" * 64, "b" * 64, "old-named"],
              "containers": [{"name": "shop-db", "image": "postgres:16-alpine", "volumes": ["shop-db-data"]},
                             {"name": "shop", "image": "ghcr.io/x/shop:1", "volumes": ["uploads", "b" * 64]},
                             {"name": "cache", "image": "redis:7-alpine", "volumes": []},
                             {"name": "registry", "image": "registry:2", "volumes": ["registry-data"]}]}

    def subjects(self):
        return [p[0] for p in bk.coverage(bk.settings(), self.STORES)]

    def test_everything_undeclared_is_flagged(self):
        self.jobs([])
        self.assertEqual(self.subjects(), ["database cache", "database shop-db", "volume b" + "b" * 63,
                                           "volume old-named", "volume registry-data",
                                           "volume uploads", "1 unnamed volumes"])

    def test_jobs_and_rebuildable_cover_stores(self):
        self.jobs([{"name": "shop-db", "type": "postgres", "container": "shop-db", "why": "orders"},
                   {"name": "uploads", "type": "volume", "volume": "uploads", "why": "customer files"}],
                  [{"store": "registry*", "why": "images rebuild from source"},
                   {"store": "cache", "why": "a cache"}, {"store": "shop", "why": "its anonymous volume is scratch"},
                   {"store": "old-named", "why": "left from a test"}])
        self.assertEqual(self.subjects(), ["1 unnamed volumes"])

    def test_stale_declarations_are_flagged(self):
        self.jobs([{"name": "gone", "type": "mysql", "container": "nope", "why": "x"}],
                  [{"store": "nothing-*", "why": "x"}])
        subjects = self.subjects()
        self.assertIn("backup job gone", subjects)
        self.assertIn("rebuildable nothing-*", subjects)

    def test_database_images(self):
        for image in ("postgres:15", "docker.io/library/mariadb:11", "bitnami/redis:7", "postgis/postgis:16-3.4",
                      "mongo@sha256:abc"):
            self.assertTrue(bk.is_database(image), image)
        for image in ("registry:2", "ghcr.io/x/postgres-exporter:1", "nginx:1"):
            self.assertFalse(bk.is_database(image), image)

    def test_dumps_use_the_containers_own_credentials(self):
        command = bk.dump_command("mysql", "db")
        self.assertEqual(command[:3], ["docker", "exec", "db"])
        self.assertIn("MYSQL_ROOT_PASSWORD", command[-1])
        self.assertIn("pg_dumpall", bk.dump_command("postgres", "db")[-1])


class LooseTest(BackupCase):
    def test_finds_dumps_outside_the_backup_home(self):
        home = self.machine.home
        (home / "old.sql.gz").write_text("x")
        (home / "notes.txt").write_text("x")
        (home / "app").mkdir()
        (home / "app" / "backup-2026.tar.gz").write_text("x")
        (home / "app" / ".git").mkdir()
        (home / "app" / ".git" / "pack.bak").write_text("x")
        self.machine.backups.mkdir()
        (self.machine.backups / "kept.sql").write_text("x")
        roots = [(home, 4), (self.machine.backups.parent, 1)]
        self.assertEqual([p.name for p in bk.loose_files(roots)], ["backup-2026.tar.gz", "old.sql.gz"])

    def test_a_committed_file_is_code(self):
        repo = self.machine.home / "app"
        repo.mkdir()
        for name in ("schema.sql", "stray.sql"):
            (repo / name).write_text("x")
        for args in (("init", "-q"), ("add", "schema.sql")):
            subprocess.run(["git", "-C", str(repo), *args], check=True)
        self.assertEqual([p.name for p in bk.loose_files([(self.machine.home, 4)])], ["stray.sql"])

    def test_move_needs_approval_and_a_listed_file(self):
        (self.machine.home / "old.sql").write_text("x")
        refused = self.machine.run("backup", "loose", "move", str(self.machine.home / "old.sql"), extra_env=self.env)
        self.assertIn("--operator-approved", refused.stderr)
        (self.machine.home / "notes.txt").write_text("x")
        self.assertIn("not in the loose list", self.machine.run(
            "backup", "loose", "delete", str(self.machine.home / "notes.txt"), "--operator-approved", "yes",
            extra_env=self.env).stderr)
        moved = self.machine.run("backup", "loose", "move", str(self.machine.home / "old.sql"),
                                 "--operator-approved", "yes", extra_env=self.env)
        self.assertEqual(moved.returncode, 0, moved.stderr)
        kept = list((self.machine.backups / "loose").iterdir())
        self.assertEqual(len(kept), 1)
        self.assertEqual(oct(kept[0].stat().st_mode & 0o777), "0o600")


@unittest.skipUnless(RESTIC, "restic is not installed (set STEWARD_RESTIC to run these)")
class ResticTest(BackupCase):
    def setUp(self):
        super().setUp()
        self.data = self.machine.home / "data"
        self.data.mkdir()
        (self.data / "orders.csv").write_text("1,coffee\n")
        secretsindex.save([])
        self.jobs([{"name": "orders", "type": "files", "paths": [str(self.data)], "why": "orders"}])

    def cli(self, *args):
        return self.machine.run(*args, extra_env=self.env)

    def test_init_run_restore(self):
        self.assertIn("Would generate the machine key", self.cli("backup", "init", "--operator-approved", "yes",
                                                                  "--dry-run").stdout)
        init = self.cli("backup", "init", "--operator-approved", "yes")
        self.assertEqual(init.returncode, 0, init.stderr)
        key = self.machine.state / "secrets" / "backup-machine.key"
        self.assertEqual(oct(key.stat().st_mode & 0o777), "0o600")
        self.assertIn("backup-machine", self.cli("secret", "list").stdout)
        run = self.cli("backup", "run")
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("orders: ok", run.stdout)
        self.assertIn("orders", self.cli("backup", "list").stdout)
        self.assertNotIn("last: never", self.cli("backup", "status").stdout)
        target = self.machine.home / "restored"
        restored = self.cli("backup", "restore", "orders", "--to", str(target))
        self.assertEqual(restored.returncode, 0, restored.stderr)
        copies = list(target.rglob("orders.csv"))
        self.assertEqual([c.read_text() for c in copies], ["1,coffee\n"])
        again = self.cli("backup", "restore", "orders", "--to", str(target))
        self.assertIn("not empty", again.stderr)

    @unittest.skipUnless(shutil.which("age") and shutil.which("ssh-keygen"), "age or ssh-keygen missing")
    def test_operator_key_opens_the_backups_alone(self):
        self.assertEqual(self.cli("backup", "init", "--operator-approved", "yes").returncode, 0)
        self.assertEqual(self.cli("backup", "run").returncode, 0)
        identity = self.machine.home / "operator"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(identity)], check=True)
        issued = self.cli("backup", "operator-key", "--recipient", f"{identity}.pub", "--operator-approved", "yes")
        self.assertEqual(issued.returncode, 0, issued.stderr)
        secrets = self.machine.state / "secrets"
        self.assertEqual(sorted(p.name for p in secrets.iterdir()), ["backup-machine.key", "backup-operator-key.age"])
        password = self.machine.home / "operator-password"
        subprocess.run(["age", "-d", "-i", str(identity), "-o", str(password), str(secrets / "backup-operator-key.age")],
                       check=True)
        (secrets / "backup-machine.key").unlink()
        listed = subprocess.run([RESTIC, "snapshots", "--json"], capture_output=True, text=True,
                                env=dict(os.environ, RESTIC_REPOSITORY=str(self.machine.backups / "restic"),
                                         RESTIC_PASSWORD_FILE=str(password),
                                         RESTIC_CACHE_DIR=str(self.machine.home / "restic-cache")))
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertEqual(len(json.loads(listed.stdout)), 1)
        self.assertIn("already exists", self.cli("backup", "operator-key", "--recipient", f"{identity}.pub",
                                                 "--operator-approved", "yes").stderr)


class ManifestTest(unittest.TestCase):
    def test_uninstall_dry_run(self):
        root = Path(__file__).resolve().parents[1] / "catalog" / "backups"
        result = subprocess.run([str(root / "uninstall"), "--dry-run"], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()


class NoHomeTest(BackupCase):
    def test_restic_runs_without_a_home_folder(self):
        cache = self.machine.state / "restic-cache"
        seen = {}

        def fake_run(command, **kwargs):
            seen.update(kwargs["env"])
            return subprocess.CompletedProcess(command, 0, "", "")
        env = {k: v for k, v in os.environ.items() if k not in ("HOME", "XDG_CACHE_HOME", "RESTIC_CACHE_DIR")}
        with mock.patch.dict(os.environ, {**env, "STEWARD_RESTIC_CACHE": str(cache)}, clear=True), \
                mock.patch.object(bk.subprocess, "run", side_effect=fake_run), \
                mock.patch.object(bk, "restic_binary", return_value="restic"):
            bk.restic({"repository": "/x", "password_file": "k", "target_env": None}, "snapshots")
        self.assertEqual(seen["RESTIC_CACHE_DIR"], str(cache))
        self.assertTrue(cache.is_dir())
