"""steward bootstrap installs the core and the three harness CLIs."""

import io
import json
import os
import subprocess
import unittest
from contextlib import redirect_stdout
from unittest import mock

from helpers import Machine

from steward import agents, bootstrap as bs, gitpolicy
from steward.config import ConfigError

SETTINGS = {"name": "lab", "operator_name": "Operator", "operator_email": "operator@example.com"}
AGENTS = {"agents": ["claude-code", "codex", "cursor"],
          "skills": ["operator-decisions", "steward", "todo"],
          "review_agent": "claude-code", "mcp": {}}


class BootstrapCase(unittest.TestCase):
    def setUp(self):
        self.machine = Machine()
        (self.machine.etc / "machine.json").unlink(missing_ok=True)
        self.env = {"STEWARD_ETC": str(self.machine.etc), "STEWARD_STATE": str(self.machine.state),
                    "STEWARD_ADMIN_HOME": str(self.machine.home), "STEWARD_BACKUPS": str(self.machine.backups),
                    "GIT_CONFIG_SYSTEM": "/dev/null", "GIT_CONFIG_GLOBAL": "/dev/null",
                    "PATH": "/usr/bin:/bin"}
        self.saved = {key: os.environ.get(key) for key in self.env}
        os.environ.update(self.env)

    def tearDown(self):
        for key, value in self.saved.items():
            os.environ.pop(key, None) if value is None else os.environ.__setitem__(key, value)
        self.machine.close()

    def plant(self, name: str, version: str = "1") -> None:
        folder = self.machine.home / ".local" / "bin"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / name
        path.write_text(f"#!/bin/sh\necho {version}\n", encoding="utf-8")
        path.chmod(0o755)

    def plant_clis(self) -> None:
        self.plant("claude", "claude 1")
        self.plant("codex", "codex 1")
        self.plant("cursor-agent", "cursor-agent 1")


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

    def test_validation_does_not_write(self):
        data = bs.validated_settings(SETTINGS)
        self.assertEqual(data["name"], "lab")
        self.assertFalse(bs.settings_path().exists())

    def test_steps_end_with_doctor(self):
        names = [step.name for step in bs.STEPS]
        self.assertEqual(names, ["machine", "agents", "sign-ins", "harnesses", "authorship", "apply", "doctor"])
        self.assertLess(names.index("agents"), names.index("sign-ins"))
        self.assertLess(names.index("sign-ins"), names.index("authorship"))
        self.assertLess(names.index("authorship"), names.index("apply"))
        self.assertLess(names.index("apply"), names.index("doctor"))

    def test_vendor_installers_are_the_documented_ones(self):
        self.assertEqual([(vendor.name, vendor.shell, vendor.url) for vendor in bs.VENDORS], [
            ("claude-code", "bash", "https://claude.ai/install.sh"),
            ("codex", "sh", "https://chatgpt.com/codex/install.sh"),
            ("cursor", "bash", "https://cursor.com/install"),
        ])
        for vendor in bs.VENDORS:
            self.assertNotIn("version", dict(vendor.extra_env))

    def test_command_needs_root(self):
        result = self.machine.run("bootstrap", extra_env=self.env)
        if os.geteuid() == 0:
            self.assertIn("no bootstrap settings yet", result.stderr)
        else:
            self.assertIn("run it as root", result.stderr)

    def test_help_describes_the_install(self):
        result = self.machine.run("help", "bootstrap", extra_env=self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--dry-run", result.stdout)
        self.assertIn("doctor fails", result.stdout)
        self.assertIn("apply --install", result.stdout)


class MachineRepositoryTest(BootstrapCase):
    def test_machine_step_records_identity(self):
        config = bs.save_settings(SETTINGS)
        bs.machine_run(config)
        self.assertTrue(bs.machine_done(config))
        self.assertEqual(gitpolicy.load_identity()["email"], "operator@example.com")
        self.assertEqual(json.loads((self.machine.etc / "machine.json").read_text())["capabilities"], [])
        self.assertTrue((self.machine.state / "secrets").is_dir())
        author = subprocess.run(["git", "-C", str(self.machine.etc), "log", "-1", "--format=%an <%ae>"],
                                capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual(author, "Operator <operator@example.com>")
        self.assertTrue((self.machine.etc / "rules" / "policy").is_dir())


class HarnessTest(BootstrapCase):
    def test_missing_cli_does_not_write_agents_json(self):
        with self.assertRaisesRegex(ConfigError, "not installed"):
            bs.harness_run(SETTINGS)
        self.assertFalse((self.machine.etc / "agents.json").exists())
        self.assertEqual(agents.load().agents, [])
        self.assertFalse(bs.harness_done(SETTINGS))

    def test_rejected_file_is_left_untouched_when_a_cli_is_missing(self):
        path = self.machine.etc / "agents.json"
        path.write_text('{"agents": []}\n', encoding="utf-8")
        with self.assertRaisesRegex(ConfigError, "not installed"):
            bs.harness_run(SETTINGS)
        self.assertEqual(path.read_text(encoding="utf-8"), '{"agents": []}\n')

    def test_writes_all_three_when_the_clis_exist(self):
        self.plant_clis()
        config = bs.save_settings(SETTINGS)
        bs.machine_run(config)
        bs.harness_run(config)
        self.assertTrue(bs.harness_done(config))
        self.assertEqual(agents.load().agents, ["claude-code", "codex", "cursor"])
        self.assertEqual(agents.load().review_agent, "claude-code")
        subject = subprocess.run(["git", "-C", str(self.machine.etc), "log", "-1", "--format=%s"],
                                 capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual(subject, "Record the harnesses bootstrap installed")

    def test_replaces_a_rejected_file_and_keeps_mcp(self):
        self.plant_clis()
        config = bs.save_settings(SETTINGS)
        bs.machine_run(config)
        path = self.machine.etc / "agents.json"
        path.write_text(json.dumps({**AGENTS, "agents": ["codex"], "review_agent": "codex",
                                    "mcp": {"rea": {"command": "/usr/bin/rea"}}}), encoding="utf-8")
        bs.harness_run(config)
        loaded = agents.load()
        self.assertEqual(loaded.agents, ["claude-code", "codex", "cursor"])
        self.assertEqual(loaded.review_agent, "codex")
        self.assertEqual(loaded.mcp[0].name, "rea")


class AgentInstallTest(BootstrapCase):
    def test_installs_only_the_missing_clis(self):
        self.plant("claude")
        called = []

        def fake(vendor):
            called.append(vendor.name)
            self.plant(vendor.commands[0])

        with mock.patch.object(bs, "run_vendor", side_effect=fake):
            bs.agents_run(SETTINGS)
        self.assertEqual(called, ["codex", "cursor"])
        self.assertTrue(bs.agents_done(SETTINGS))

    def test_run_vendor_executes_the_script_and_records_the_version(self):
        vendor = bs.VENDORS[1]

        def fetch(url):
            self.assertEqual(url, vendor.url)
            return ("#!/bin/sh\nmkdir -p \"$HOME/.local/bin\"\n"
                    "printf '%s\\n' '#!/bin/sh' 'echo codex-cli 9' > \"$HOME/.local/bin/codex\"\n"
                    "chmod +x \"$HOME/.local/bin/codex\"\n")

        with mock.patch.object(bs, "fetch_script", side_effect=fetch):
            bs.run_vendor(vendor)
        self.assertTrue(vendor.installed())
        self.assertIn("installed codex codex-cli 9", (bs.state() / "log.txt").read_text(encoding="utf-8"))

    def test_installer_failure_leaves_agents_json_unwritten(self):
        vendor = bs.VENDORS[1]
        with mock.patch.object(bs, "fetch_script", return_value="#!/bin/sh\nexit 1\n"):
            with self.assertRaisesRegex(ConfigError, "exited 1"):
                bs.run_vendor(vendor)
        self.assertFalse(vendor.installed())
        self.assertFalse((self.machine.etc / "agents.json").exists())

    def test_installer_that_exits_zero_without_a_cli_fails(self):
        with mock.patch.object(bs, "fetch_script", return_value="#!/bin/sh\nexit 0\n"):
            with self.assertRaisesRegex(ConfigError, "not in"):
                bs.run_vendor(bs.VENDORS[1])

    def test_cli_whose_version_fails_is_not_accepted(self):
        script = ("#!/bin/sh\nmkdir -p \"$HOME/.local/bin\"\n"
                  "printf '%s\\n' '#!/bin/sh' 'exit 1' > \"$HOME/.local/bin/codex\"\n"
                  "chmod +x \"$HOME/.local/bin/codex\"\n")
        with mock.patch.object(bs, "fetch_script", return_value=script):
            with self.assertRaisesRegex(ConfigError, "--version failed"):
                bs.run_vendor(bs.VENDORS[1])


class CoreInstallTest(BootstrapCase):
    def test_authorship_step_installs_hooks(self):
        config = bs.save_settings(SETTINGS)
        bs.machine_run(config)
        os.environ["GIT_CONFIG_SYSTEM"] = str(self.machine.home / "gitconfig")
        os.environ["STEWARD_GIT_HOOKS_DIR"] = str(self.machine.home / "hooks")
        self.assertFalse(bs.authorship_done(config))
        bs.authorship_run(config)
        self.assertTrue(bs.authorship_done(config))
        bs.authorship_run(config)
        self.assertEqual(gitpolicy.system_get("user.email"), ["operator@example.com"])
        self.assertTrue((self.machine.home / "hooks" / "pre-commit").is_symlink())

    def test_apply_run_passes_bootstrap_as_the_approval(self):
        seen = {}

        def fake(*args, timeout=180):
            seen["args"] = args
            return subprocess.CompletedProcess(args, 0, stdout="installed\n", stderr="")

        with mock.patch.object(bs, "_steward", side_effect=fake):
            bs.apply_run(SETTINGS)
        self.assertEqual(seen["args"], ("apply", "--install", "--operator-approved", bs.APPLY_APPROVAL))

    def test_apply_installs_the_three_plugins(self):
        (self.machine.etc / "agents.json").write_text(json.dumps(AGENTS), encoding="utf-8")
        root = self.machine.home / "install-root"
        os.environ["STEWARD_INSTALL_ROOT"] = str(root)
        bs.apply_run(SETTINGS)
        self.assertTrue((root / "etc" / "claude-code" / "managed-settings.d" / "50-steward.json").is_file())
        self.assertTrue((root / "etc" / "codex" / "requirements.toml").is_file())
        self.assertTrue((root / "etc" / "cursor" / "hooks.json").is_file())
        home = root / str(self.machine.home).lstrip("/")
        self.assertTrue((home / ".codex" / "plugins" / "cache" / "steward-local" / "steward" / "plugin.json").is_file())
        self.assertTrue((home / ".cursor" / "plugins" / "local" / "steward").is_dir())
        self.assertTrue((home / ".claude" / "settings.json").is_file())

    def test_apply_failure_is_reported(self):
        failed = subprocess.CompletedProcess((), 3, stdout="", stderr="needs approval\n")
        with mock.patch.object(bs, "_steward", return_value=failed):
            with self.assertRaisesRegex(ConfigError, "exited 3"):
                bs.apply_run(SETTINGS)

    def test_doctor_failure_is_not_done(self):
        failed = subprocess.CompletedProcess((), 1, stdout="FAIL something\n", stderr="")
        with mock.patch.object(bs, "_steward", return_value=failed):
            with self.assertRaisesRegex(ConfigError, "steward doctor exited 1"):
                bs.doctor_run(SETTINGS)
        self.assertFalse(bs.doctor_done(SETTINGS))
        self.assertIn("FAIL something", (bs.state() / "doctor.txt").read_text(encoding="utf-8"))
        self.assertEqual(bs.doctor_exit_path().read_text(encoding="utf-8").strip(), "1")

    def test_doctor_exit_3_is_not_success(self):
        skipped = subprocess.CompletedProcess((), 3, stdout="", stderr="needs root\n")
        with mock.patch.object(bs, "_steward", return_value=skipped):
            with self.assertRaisesRegex(ConfigError, "exited 3"):
                bs.doctor_run(SETTINGS)
        self.assertFalse(bs.doctor_done(SETTINGS))

    def test_doctor_success_is_done(self):
        passed = subprocess.CompletedProcess((), 0, stdout="0 passed\n", stderr="")
        with mock.patch.object(bs, "_steward", return_value=passed):
            bs.doctor_run(SETTINGS)
        self.assertTrue(bs.doctor_done(SETTINGS))


class ExecuteTest(BootstrapCase):
    def test_failed_doctor_does_not_print_success(self):
        def fail(_config):
            raise ConfigError("steward doctor exited 1")

        step = bs.Step("doctor", "doctor", lambda _config: False, fail, lambda _config: None)
        with mock.patch.object(bs, "STEPS", [step]):
            output = io.StringIO()
            with redirect_stdout(output):
                with self.assertRaisesRegex(ConfigError, "doctor exited 1"):
                    bs.execute(SETTINGS)
        self.assertNotIn("Bootstrap finished", output.getvalue())

    def test_success_is_printed_only_after_every_step(self):
        flag = {"done": False}

        def run(_config):
            flag["done"] = True

        step = bs.Step("doctor", "doctor", lambda _config: flag["done"], run, lambda _config: None)
        with mock.patch.object(bs, "STEPS", [step]):
            output = io.StringIO()
            with redirect_stdout(output):
                bs.execute(SETTINGS)
        self.assertIn("Bootstrap finished: every step is done and steward doctor passes.", output.getvalue())

    def test_dry_run_writes_nothing(self):
        output = io.StringIO()
        with redirect_stdout(output):
            bs.execute(SETTINGS, dry_run=True)
        text = output.getvalue()
        self.assertIn("Would install Claude Code", text)
        self.assertIn("Would install Codex", text)
        self.assertIn("Would install Cursor", text)
        self.assertIn("Would wait for the operator to sign in to Claude Code", text)
        self.assertIn("claude auth login", text)
        self.assertIn("codex login --device-auth", text)
        self.assertIn("cursor-agent login", text)
        self.assertIn('steward apply --install --operator-approved "steward bootstrap"', text)
        self.assertIn("Dry run: nothing was changed.", text)
        self.assertNotIn("Bootstrap finished", text)
        self.assertFalse((self.machine.etc / "machine.json").exists())
        self.assertFalse((self.machine.etc / "agents.json").exists())
        self.assertFalse(bs.settings_path().exists())


class SignInTest(BootstrapCase):
    def plant_status(self, name: str, body: str, exit_code: int = 0) -> None:
        folder = self.machine.home / ".local" / "bin"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / name
        path.write_text(
            "#!/bin/sh\n"
            f"printf '%s\\n' {json.dumps(body)}\n"
            f"exit {exit_code}\n",
            encoding="utf-8",
        )
        path.chmod(0o755)

    def test_signed_in_uses_vendor_status_only(self):
        self.plant_status("claude", '{"authMethod":"claude.ai"}', 0)
        self.plant_status("codex", "Logged in using ChatGPT", 0)
        self.plant_status("cursor-agent", "Logged in as operator", 0)
        self.assertTrue(agents.signed_in("claude-code"))
        self.assertTrue(agents.signed_in("codex"))
        self.assertTrue(agents.signed_in("cursor"))
        self.assertTrue(bs.signins_done(SETTINGS))

    def test_not_signed_in_when_status_says_so(self):
        self.plant_status("claude", '{"authMethod":"none"}', 1)
        self.plant_status("codex", "Not logged in", 0)
        self.plant_status("cursor-agent", "Not authenticated", 0)
        self.assertFalse(agents.signed_in("claude-code"))
        self.assertFalse(agents.signed_in("codex"))
        self.assertFalse(agents.signed_in("cursor"))
        self.assertFalse(bs.signins_done(SETTINGS))

    def test_signins_run_pauses_with_vendor_login_commands(self):
        self.plant_status("claude", "ok", 0)
        self.plant_status("codex", "Not logged in", 0)
        self.plant_status("cursor-agent", "Not logged in", 0)
        with self.assertRaises(bs.OperatorNeeded) as raised:
            bs.signins_run(SETTINGS)
        message = str(raised.exception)
        self.assertIn("Do not paste tokens", message)
        self.assertNotIn("Claude Code", message)
        self.assertIn("Codex:", message)
        self.assertIn("codex login --device-auth", message)
        self.assertIn("Cursor:", message)
        self.assertIn("cursor-agent login", message)
        self.assertNotIn("auth.json", message)

    def test_signins_run_skips_when_all_signed_in(self):
        self.plant_status("claude", "ok", 0)
        self.plant_status("codex", "Logged in using ChatGPT", 0)
        self.plant_status("cursor-agent", "Logged in", 0)
        output = io.StringIO()
        with redirect_stdout(output):
            bs.signins_run(SETTINGS)
        self.assertTrue(bs.signins_done(SETTINGS))
        self.assertIn("already signed in", output.getvalue())

    def test_execute_stops_at_sign_ins_before_wiring(self):
        self.plant_clis()
        config = bs.save_settings(SETTINGS)
        bs.machine_run(config)

        def refuse(_config):
            raise bs.OperatorNeeded("sign in first")

        steps = []
        for step in bs.STEPS:
            if step.name == "sign-ins":
                steps.append(bs.Step(step.name, step.summary, lambda _c: False, refuse, step.preview))
            elif step.name in {"harnesses", "authorship", "apply", "doctor"}:
                steps.append(bs.Step(
                    step.name, step.summary, lambda _c: False,
                    lambda _c, name=step.name: (_ for _ in ()).throw(AssertionError(f"{name} ran too early")),
                    step.preview,
                ))
            else:
                steps.append(step)
        with mock.patch.object(bs, "STEPS", steps):
            with self.assertRaisesRegex(bs.OperatorNeeded, "sign in first"):
                bs.execute(config)
        self.assertFalse((self.machine.etc / "agents.json").exists())


if __name__ == "__main__":
    unittest.main()
