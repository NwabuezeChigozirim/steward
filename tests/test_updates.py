import json
import os
import unittest
from unittest import mock

from helpers import Machine

from steward import updates as up
from steward.config import ConfigError

APT = """Listing...
apt/resolute-updates 3.2.2ubuntu0.1 amd64 [upgradable from: 3.2.1ubuntu0.1]
openssl/resolute-security 3.5.1-1ubuntu0.2 amd64 [upgradable from: 3.5.1-1ubuntu0.1]
docker-ce/resolute 5:29.10.2-1~ubuntu.26.04~resolute amd64 [upgradable from: 5:29.10.1-1~ubuntu.26.04~resolute]
gh/stable 2.108.0 amd64 [upgradable from: 2.105.0]
nodejs/nodesource 24.1.0-1nodesource1 amd64 [upgradable from: 22.18.0-1nodesource1]
"""


class UpdatesCase(unittest.TestCase):
    def setUp(self):
        self.machine = Machine()
        patch = mock.patch.dict(os.environ, {"STEWARD_ETC": str(self.machine.etc), "STEWARD_STATE": str(self.machine.state),
                                             "STEWARD_ADMIN_HOME": str(self.machine.home)})
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(self.machine.close)
        (self.machine.etc / "config").mkdir(parents=True, exist_ok=True)


class LevelTest(UpdatesCase):
    def test_steps_are_sorted(self):
        cases = [("4.7.8", "4.7.12", "patch"), ("2.105.0", "2.108.0", "minor"), ("22.18.0", "24.1.0", "major"),
                 ("0.18.0", "0.20.0", "major"), ("0.18.0", "0.18.3", "patch"), ("v1.106.6", "1.106.7", "patch"),
                 ("5:29.10.1-1~ubuntu", "5:29.10.2-1~ubuntu", "patch"), ("3.6a-2ubuntu0.2", "3.6a-2ubuntu0.3", "patch"),
                 ("1.2.3", "1.2.3", None), ("2.0.0", "1.9.9", None), ("4.7", "4.7.1", "patch")]
        for current, latest, expected in cases:
            self.assertEqual(up.level(current, latest), expected, (current, latest))

    def test_apt_lines(self):
        found = {e["name"]: e["level"] for e in up.parse_apt(APT)}
        self.assertEqual(found, {"apt": "patch", "openssl": "security", "docker-ce": "patch", "gh": "minor",
                                 "nodejs": "major"})


class CheckTest(UpdatesCase):
    def sources(self, fail=False):
        def apt():
            return up.parse_apt(APT)

        def broken():
            raise ConfigError("npm view failed: offline")
        return {"apt": apt, **({"npm": broken} if fail else {})}

    def test_decisions_follow_the_operators_choices(self):
        (self.machine.etc / "config" / "updates.json").write_text(json.dumps(
            {"hold": {"apt:gh": {"why": "waiting for a fix", "version": "2.108.0"}}}))
        result = up.check(self.sources())
        decided = {e["name"]: e["decision"] for e in result["items"]}
        self.assertEqual(decided, {"openssl": "auto", "apt": "auto", "docker-ce": "auto", "gh": "held",
                                   "nodejs": "ask"})
        self.assertEqual(result["items"][0]["level"], "security")
        self.assertEqual(up.decide({"id": "recipe:x", "kind": "recipe", "level": "patch", "latest": "1"},
                                   up.settings()), "ask")

    def test_a_failed_source_is_reported_and_the_rest_still_checked(self):
        result = up.check(self.sources(fail=True))
        self.assertIn("offline", result["errors"]["npm"])
        self.assertEqual(len(result["items"]), 5)
        self.assertEqual(up.found()["checked"], result["checked"])

    def test_first_seen_is_kept_across_checks(self):
        first = up.check(self.sources())
        old = {e["id"]: e for e in first["items"]}
        old["apt:openssl"]["since"] = "2026-01-01T00:00:00+00:00"
        (up.state_dir() / "found.json").write_text(json.dumps({**first, "items": list(old.values())}))
        again = up.check(self.sources())
        self.assertEqual(next(e for e in again["items"] if e["id"] == "apt:openssl")["since"][:10], "2026-01-01")
        found = [p[0] for p in up.problems(again)]
        self.assertIn("apt:openssl", found)
        self.assertIn("major updates", found)

    def test_problems(self):
        self.assertEqual(up.problems({})[0][1], "have never been checked")
        old = {"checked": "2026-01-01T00:00:00+00:00", "items": [], "errors": {"mcp": "npm view failed"}}
        self.assertEqual([p[0] for p in up.problems(old)], ["updates", "updates from mcp"])

    def test_bad_settings(self):
        for bad in ({"window": "25:00"}, {"auto": ["everything"]}, {"hold": {"apt:x": {}}}, {"surprise": 1}):
            (self.machine.etc / "config" / "updates.json").write_text(json.dumps(bad))
            with self.assertRaises(ConfigError, msg=bad):
                up.settings()


class CommandTest(UpdatesCase):
    def test_hold_and_release(self):
        held = self.machine.run("update", "hold", "npm:@railway/cli", "--why", "breaks deploys")
        self.assertEqual(held.returncode, 0, held.stderr)
        saved = json.loads((self.machine.etc / "config" / "updates.json").read_text())
        self.assertEqual(saved["hold"]["npm:@railway/cli"]["why"], "breaks deploys")
        self.assertEqual(self.machine.run("update", "release", "npm:@railway/cli").returncode, 0)
        self.assertNotIn("hold", json.loads((self.machine.etc / "config" / "updates.json").read_text()))
        self.assertNotEqual(self.machine.run("update", "release", "npm:other").returncode, 0)
        self.assertIn("No check has run yet", self.machine.run("update").stdout)


if __name__ == "__main__":
    unittest.main()
