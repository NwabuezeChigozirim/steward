import json
import os
import re
import subprocess
import unittest
from datetime import date

from helpers import Machine

from steward import agents, bootstrap as bs, exposure, gitpolicy, workspaces
from steward.config import ConfigError

SETTINGS = {"name": "lab", "domain": "lab.example.com", "operator_name": "Operator",
            "operator_email": "operator@example.com", "github_owner": "operator-account"}


class BootstrapCase(unittest.TestCase):
    def setUp(self):
        self.machine = Machine()
        (self.machine.etc / "machine.json").unlink(missing_ok=True)
        self.dynamic = self.machine.state.parent / "dynamic"
        self.dynamic.mkdir()
        self.env = {"STEWARD_ETC": str(self.machine.etc), "STEWARD_STATE": str(self.machine.state),
                    "STEWARD_TRAEFIK_DYNAMIC": str(self.dynamic), "GIT_CONFIG_SYSTEM": "/dev/null",
                    "GIT_CONFIG_GLOBAL": "/dev/null"}
        self.saved = {k: os.environ.get(k) for k in self.env}
        os.environ.update(self.env)

    def tearDown(self):
        for key, value in self.saved.items():
            os.environ.pop(key, None) if value is None else os.environ.__setitem__(key, value)
        self.machine.close()


class SettingsTest(BootstrapCase):
    def test_defaults_and_validation(self):
        data = bs.save_settings(SETTINGS)
        self.assertEqual(data["gate_host"], "auth.lab.example.com")
        self.assertEqual(data["coolify_host"], "coolify.lab.example.com")
        self.assertEqual(bs.settings(), data)
        for change, fragment in (({"name": "Lab!"}, "--name"), ({"domain": "nodot"}, "domain"),
                                 ({"operator_email": "nope"}, "Git name and email"),
                                 ({"github_owner": "a/b"}, "github-owner")):
            with self.assertRaisesRegex(ConfigError, fragment):
                bs.save_settings({**SETTINGS, **change})

    def test_steps(self):
        names = [s.name for s in bs.STEPS]
        self.assertEqual(len(names), len(set(names)))
        self.assertLess(names.index("agents"), names.index("docker"), "an agent must exist before the risky steps")
        self.assertLess(names.index("operator-key"), names.index("access"), "never harden SSH before a key works")
        self.assertEqual(names[-1], "doctor")
        self.assertRegex(bs.CODEX["sha256"], r"^[0-9a-f]{64}$")

    def test_command_needs_settings(self):
        result = self.machine.run("bootstrap", extra_env=self.env)
        if os.geteuid() == 0:
            self.assertIn("no bootstrap settings yet", result.stderr)
        else:
            self.assertIn("run it as root", result.stderr)


class MachineRepositoryTest(BootstrapCase):
    def test_written_settings_load_everywhere(self):
        config = bs.save_settings(SETTINGS)
        bs.machine_run(config)
        self.assertTrue(bs.machine_done(config))
        self.assertEqual(agents.load().review_agent, "claude-code")
        self.assertEqual(gitpolicy.load_identity()["email"], "operator@example.com")
        self.assertEqual(workspaces.settings()["github_owner"], "operator-account")
        hosts = {h["host"]: h["class"] for h in exposure.load()["hosts"]}
        self.assertEqual(hosts, {"auth.lab.example.com": "public", "coolify.lab.example.com": "private"})
        log = subprocess.run(["git", "-C", str(self.machine.etc), "log", "--format=%an"], capture_output=True,
                             text=True).stdout.split()
        self.assertEqual(log, ["Operator"])

    def test_gate_routes_pass_the_exposure_check(self):
        config = bs.save_settings(SETTINGS)
        bs.machine_run(config)
        (self.dynamic / "steward-gate.yaml").write_text(bs.gate_file(config, "authentik-server-abc123"))
        routes, problems = exposure.routes_from_files(self.dynamic)
        self.assertEqual(problems, [])
        found = exposure.evaluate(exposure.load(), routes, date.today())
        self.assertEqual(found, [])
        panel = [r for r in routes if r.name == "steward-coolify"][0]
        self.assertTrue(panel.has("authentik-forward-auth"))
        text = (self.dynamic / "steward-gate.yaml").read_text()
        self.assertNotIn("8000", text)
        self.assertEqual(len(re.findall(r"X-authentik-", text)), len(bs.AUTH_HEADERS))

    def test_dashboard_ports_stay_private(self):
        source = bs.coolify_run.__code__.co_consts
        override = next(c for c in source if isinstance(c, str) and "docker-compose" not in c and "ports" in c)
        self.assertIn("127.0.0.1:8000:8080", override)
        self.assertNotRegex(override, r"'(8000|6001|6002):")


class SignInTest(unittest.TestCase):
    def test_cursor_status_text_counts(self):
        calls = {"returncode": 0, "stdout": "Not logged in\n", "stderr": ""}
        original = bs.sh
        bs.sh = lambda *a, **k: subprocess.CompletedProcess(a, calls["returncode"], calls["stdout"], calls["stderr"])
        try:
            self.assertFalse(bs.signed_in(["sh"]))
            calls["stdout"] = "Logged in as someone\n"
            self.assertTrue(bs.signed_in(["sh"]))
            calls["returncode"] = 1
            self.assertFalse(bs.signed_in(["sh"]))
            self.assertFalse(bs.signed_in(["no-such-binary-here"]))
        finally:
            bs.sh = original


if __name__ == "__main__":
    unittest.main()
