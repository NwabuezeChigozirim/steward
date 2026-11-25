"""steward bootstrap installs Steward and wires only the harnesses that are present."""

import json
import os
import unittest
from unittest import mock

from helpers import Machine

from steward import agents, bootstrap as bs, gitpolicy
from steward.config import ConfigError

SETTINGS = {"name": "lab", "operator_name": "Operator", "operator_email": "operator@example.com"}


class BootstrapCase(unittest.TestCase):
    def setUp(self):
        self.machine = Machine()
        (self.machine.etc / "machine.json").unlink(missing_ok=True)
        self.env = {"STEWARD_ETC": str(self.machine.etc), "STEWARD_STATE": str(self.machine.state),
                    "STEWARD_ADMIN_HOME": str(self.machine.home),
                    "GIT_CONFIG_SYSTEM": "/dev/null", "GIT_CONFIG_GLOBAL": "/dev/null"}
        self.saved = {key: os.environ.get(key) for key in self.env}
        os.environ.update(self.env)

    def tearDown(self):
        for key, value in self.saved.items():
            os.environ.pop(key, None) if value is None else os.environ.__setitem__(key, value)
        self.machine.close()


class SettingsTest(BootstrapCase):
    def test_validation(self):
        data = bs.save_settings(SETTINGS)
        self.assertEqual(data["operator_email"], "operator@example.com")
        self.assertEqual(bs.settings(), data)
        for change, fragment in (({"name": "Lab!"}, "--name"),
                                 ({"operator_email": "nope"}, "Git name and email"),
                                 ({"operator_name": ""}, "Git name and email")):
            with self.assertRaisesRegex(ConfigError, fragment):
                bs.save_settings({**SETTINGS, **change})

    def test_steps_end_with_doctor(self):
        names = [step.name for step in bs.STEPS]
        self.assertEqual(names, ["machine", "harnesses", "doctor"])

    def test_command_needs_root(self):
        result = self.machine.run("bootstrap", extra_env=self.env)
        if os.geteuid() == 0:
            self.assertIn("no bootstrap settings yet", result.stderr)
        else:
            self.assertIn("run it as root", result.stderr)


class MachineRepositoryTest(BootstrapCase):
    def test_machine_step_records_identity_and_wires_detected_harnesses(self):
        (self.machine.home / ".codex").mkdir()
        config = bs.save_settings(SETTINGS)
        with mock.patch("steward.agents.shutil.which", return_value=None):
            bs.machine_run(config)
            self.assertTrue(bs.machine_done(config))
            bs.harness_run(config)
            self.assertTrue(bs.harness_done(config))
            self.assertEqual(agents.load().agents, ["codex"])
        self.assertEqual(gitpolicy.load_identity()["email"], "operator@example.com")
        self.assertEqual(json.loads((self.machine.etc / "machine.json").read_text())["capabilities"], [])
        self.assertTrue((self.machine.state / "secrets").is_dir())
        import subprocess
        author = subprocess.run(["git", "-C", str(self.machine.etc), "log", "-1", "--format=%an"],
                                capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual(author, "Operator")


if __name__ == "__main__":
    unittest.main()
