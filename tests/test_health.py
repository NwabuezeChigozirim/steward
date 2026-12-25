import json
import os
import subprocess
import time
import unittest
from unittest import mock

from helpers import ROOT, Machine

from steward import health, hookrun
from steward.config import ConfigError


class EnvCase(unittest.TestCase):
    def setUp(self):
        self.machine = Machine()
        (self.machine.etc / "machine.json").write_text(json.dumps({"name": "t", "role": "dev", "capabilities": ["health"]}))
        self.saved = {k: os.environ.get(k) for k in ("STEWARD_ETC", "STEWARD_STATE")}
        os.environ.update(STEWARD_ETC=str(self.machine.etc), STEWARD_STATE=str(self.machine.state))

    def tearDown(self):
        for key, value in self.saved.items():
            os.environ.pop(key, None) if value is None else os.environ.__setitem__(key, value)
        self.machine.close()


class LogicTest(EnvCase):
    def test_settings(self):
        self.assertEqual(health.settings()["cert_days"], 21)
        for bad, fragment in (({"disk_percent": 100}, "50 to 99"), ({"cert_days": 0}, "positive"),
                              ({"ignore_units": ["x"]}, "ignore_units"), ({"extra": 1}, "unknown keys")):
            self.machine.config("health", json.dumps(bad))
            with self.assertRaisesRegex(ConfigError, fragment):
                health.settings()

    def test_forecast(self):
        gib = 1024 ** 3
        day = 86400
        history = [{"time": 0, "used": 50 * gib, "total": 100 * gib}, {"time": 10 * day, "used": 60 * gib, "total": 100 * gib}]
        self.assertAlmostEqual(health.days_until_full(history), 40, places=3)
        self.assertIsNone(health.days_until_full(history[:1]))
        self.assertIsNone(health.days_until_full([history[0], {**history[1], "used": 40 * gib}]))
        self.assertIsNone(health.days_until_full([history[0], {**history[1], "time": 3600}]))
        now = time.time()
        health.record_disk({"used": 1, "total": 2}, now=now - 40 * day)
        kept = health.record_disk({"used": 1, "total": 2}, now=now)
        self.assertEqual(len(kept), 1)

    def fake_run(self, output):
        return mock.patch.object(health.subprocess, "run",
                                 return_value=subprocess.CompletedProcess([], 0, stdout=output, stderr=""))

    def test_parsers(self):
        with self.fake_run("x.service loaded failed failed X\nrun-u2045.service loaded failed failed Y\n"
                           "wait.service loaded failed failed Z\n"):
            self.assertEqual(health.failed_units({"wait.service"}), ["x.service"])
        with self.fake_run("web|Up 2 hours (unhealthy)|running\ndb|Up 3 days (healthy)|running\n"
                           "loop|Restarting (1) 5 seconds ago|restarting\n"):
            self.assertEqual(health.troubled_containers(), [("web", "is unhealthy"), ("loop", "is restarting in a loop")])
        with self.fake_run("Archived and active journals take up 1.9G in the file system.\n"):
            self.assertEqual(health.journal_mb(), int(1.9 * 1024))
        with self.fake_run("Archived and active journals take up 120.0M in the file system.\n"):
            self.assertEqual(health.journal_mb(), 120)


class DoctorRecordTest(EnvCase):
    def test_record_and_session_line(self):
        check = self.machine.add_check("always-fails", """echo '{"subject": "x", "problem": "p", "fix": "f"}'\nexit 1\n""")
        check.write_text(check.read_text().replace("for the tests\n", "for the tests\n# @severity urgent\n", 1))
        self.machine.run("doctor", "--record", "--dry-run")
        self.assertFalse((self.machine.state / "doctor" / "last.json").exists())
        self.machine.run("doctor", "--record")
        record = json.loads((self.machine.state / "doctor" / "last.json").read_text())
        self.assertGreaterEqual(record["counts"]["fail"], 1)
        self.assertIn("always-fails", [p["check"] for p in record["problems"]])
        hook = subprocess.run([str(ROOT / "bin" / "steward-hook"), "--agent", "codex", "session-start"], input="{}",
                              capture_output=True, text=True, timeout=30, env=dict(os.environ))
        self.assertIn("doctor (0h ago)", hook.stdout)
        self.assertIn("always-fails", hook.stdout)
        self.assertIn("Doctor", self.machine.run("status").stdout)

    def session_line(self, problems):
        folder = self.machine.state / "doctor"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "last.json").write_text(json.dumps({"time": time.time(), "counts": {"fail": len(problems)}, "problems": [
            {"check": name, "status": "fail", "count": 1, **({"severity": level} if level else {})}
            for name, level in problems]}))
        return hookrun.todo_summary()

    def test_the_session_line_names_what_is_urgent(self):
        self.assertIn("URGENT door-open, and 2 less urgent: steward doctor",
                      self.session_line([("door-open", "urgent"), ("untidy", "minor"), ("other", "normal")]))
        # A record from before severities still reads.
        self.assertIn("1 checks found problems (untidy): steward doctor", self.session_line([("untidy", "")]))

    def test_the_scheduled_run_does_not_count_a_finding_as_its_own_failure(self):
        text = (ROOT / "catalog" / "health" / "install").read_text()
        self.assertIn('"doctor --record", ran="1"', text)
        self.assertIn("SuccessExitStatus=", text)


class RebootTest(EnvCase):
    def load_reboot(self):
        import importlib.machinery
        import importlib.util
        path = str(ROOT / "catalog" / "health" / "commands" / "reboot")
        loader = importlib.machinery.SourceFileLoader("steward_reboot", path)
        module = importlib.util.module_from_spec(importlib.util.spec_from_loader("steward_reboot", loader))
        with mock.patch("sys.exit"), mock.patch("sys.argv", ["reboot", "--status"]):
            loader.exec_module(module)
        return module

    def test_compare(self):
        reboot = self.load_reboot()
        before = {"containers": ["db", "web"], "hosts": {"a.example.com": 200, "p.example.com": 302, "x.example.com": 200}}
        after = {"containers": ["db"], "hosts": {"a.example.com": 200, "p.example.com": 302, "x.example.com": 502}}
        problems = reboot.compare(before, after)
        self.assertEqual(problems, ["container web is not running", "x.example.com answered 200 before and 502 after"])

    def test_usage_and_dry_run(self):
        self.assertEqual(self.machine.run("reboot", "--now").returncode, 2)
        self.assertEqual(self.machine.run("reboot", "--at", "25:00", "--operator-approved", "y").returncode, 2)
        dry = self.machine.run("reboot", "--at", "03:30", "--operator-approved", "y", "--dry-run")
        self.assertIn("reboot at 03:30", dry.stdout)
        self.assertFalse((self.machine.state / "health" / "pre-reboot.json").exists())
        self.assertEqual(self.machine.run("reboot", "--verify").returncode, 0)

    def test_status_and_session_line(self):
        directory = self.machine.state / "health"
        directory.mkdir(parents=True)
        (directory / "post-reboot.json").write_text(json.dumps(
            {"time": time.time(), "problems": ["container web is not running"], "acknowledged": False}))
        self.assertIn("container web is not running", self.machine.run("reboot", "--status").stdout)
        hook = subprocess.run([str(ROOT / "bin" / "steward-hook"), "--agent", "codex", "session-start"], input="{}",
                              capture_output=True, text=True, timeout=30, env=dict(os.environ))
        self.assertIn("after the last reboot: 1 problems", hook.stdout)


class FixAndInstallTest(EnvCase):
    def test_dry_runs(self):
        fix = self.machine.run("health", "fix", "--dry-run", extra_env={"STEWARD_JOURNALD_DIR": str(self.machine.home / "j")})
        self.assertIn("SystemMaxUse=500M", fix.stdout)
        self.assertFalse((self.machine.home / "j").exists())
        install = subprocess.run([str(ROOT / "catalog" / "health" / "install"), "--dry-run"], capture_output=True,
                                 text=True, env=dict(os.environ, STEWARD_SYSTEMD_DIR=str(self.machine.home / "u")))
        self.assertIn("steward-doctor.timer", install.stdout)
        self.assertIn("steward-reboot-verify.service", install.stdout)


if __name__ == "__main__":
    unittest.main()
