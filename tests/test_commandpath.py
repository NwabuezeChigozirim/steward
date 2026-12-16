"""Every installed command runs from every terminal and script (D114), and what survives a reboot."""

import os
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from helpers import Machine

from steward import commandpath, health, resources
from steward.config import ConfigError


class CommandPathTest(unittest.TestCase):
    def setUp(self):
        self.machine = Machine()
        self.addCleanup(self.machine.close)
        self.bin = self.machine.home / "shared-bin"
        self.bin.mkdir()
        env = {"STEWARD_ADMIN_HOME": str(self.machine.home), "STEWARD_BIN_DIR": str(self.bin),
               "STEWARD_PROFILE_DIR": str(self.machine.home / "profile.d"), "STEWARD_ETC": str(self.machine.etc)}
        patched = mock.patch.dict(os.environ, env)
        patched.start()
        self.addCleanup(patched.stop)
        system = mock.patch.object(commandpath, "SYSTEM_PATH", f"{self.bin}:/usr/bin:/bin")
        system.start()
        self.addCleanup(system.stop)
        self.target = self.machine.home / ".local" / "bin" / "claude"
        self.target.parent.mkdir(parents=True, exist_ok=True)
        self.target.write_text("#!/bin/sh\necho ok\n")
        self.target.chmod(0o755)

    def test_a_home_command_is_linked_by_its_stable_name(self):
        self.assertIn("scripts and some terminals", commandpath.link_problem("claude", self.target))
        commandpath.fix(["claude-code"])
        self.assertEqual(os.readlink(self.bin / "claude"), str(self.target))
        self.assertEqual(commandpath.missing_in(["sh", "-c"], ["claude", "steward"]), [])
        self.assertEqual(commandpath.fix(["claude-code"]), [])

    def test_a_real_file_is_never_replaced(self):
        (self.bin / "claude").write_text("#!/bin/sh\necho other\n")
        (self.bin / "claude").chmod(0o755)
        with self.assertRaisesRegex(ConfigError, "did not put there"):
            commandpath.fix(["claude-code"])

    def test_a_broken_link_is_reported_and_repaired(self):
        (self.bin / "claude").symlink_to("/nowhere")
        self.assertIn("broken link", commandpath.link_problem("claude", self.target))
        commandpath.fix(["claude-code"])
        self.assertEqual(commandpath.link_problem("claude", self.target), "")

    def test_new_terminals_search_every_home_folder(self):
        other = self.machine.home / ".bun" / "bin" / "thing"
        other.parent.mkdir(parents=True)
        other.write_text("#!/bin/sh\n")
        other.chmod(0o755)
        commandpath.fix([])
        found = subprocess.run(["sh", "-c", f". {commandpath.profile_file()}; command -v thing"], capture_output=True,
                               text=True, env={"HOME": str(self.machine.home), "PATH": "/usr/bin:/bin"})
        self.assertEqual(found.stdout.strip(), str(other))


class RebootTest(unittest.TestCase):
    def test_a_container_without_a_restart_rule_is_reported(self):
        def run(command, **_options):
            text = {"is-enabled": "enabled\n", "ps": "a b c\n",
                    "inspect": "/web|unless-stopped|false\n/api|no|false\n/job|no|true\n"}
            key = next(k for k in text if k in command)
            return subprocess.CompletedProcess(command, 0, text[key], "")
        with mock.patch.object(health.subprocess, "run", run), mock.patch("shutil.which", lambda *_a, **_k: "/usr/bin/docker"):
            lost = " ".join(str(item) for item in health.lost_at_reboot())
        self.assertIn("api", lost)
        self.assertNotIn("web", lost)
        self.assertNotIn("job", lost)

    def test_limits_work_without_docker(self):
        with mock.patch("shutil.which", lambda *_a, **_k: None):
            self.assertEqual((resources.containers(), resources.docker_stats()), ([], {}))


if __name__ == "__main__":
    unittest.main()
