"""steward bootstrap: the questions, each step's decisions, and the rules of a run (D114)."""

import io
import json
import os
import shutil
import stat
import subprocess
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from helpers import BARRIER, ROOT, Machine

from steward import access, agents, bootstrap as bs, coolify, gitpolicy, machine, paths
from steward.bootstrap import answers, capabilities, common, harness, hosting, protect, repo, system
from steward.config import ConfigError

GIVEN = {"name": "lab", "operator_name": "Operator", "operator_email": "operator@example.com",
         "agents": ["claude-code", "grok"], "capabilities": ["health"], "settings_backup": False, "secure_access": False}
GIB = 1024 ** 3


class BootstrapCase(unittest.TestCase):
    def setUp(self):
        self.machine = Machine()
        (self.machine.etc / "machine.json").unlink(missing_ok=True)
        self.bin = self.machine.home / "shared-bin"
        self.env = {"STEWARD_ETC": str(self.machine.etc), "STEWARD_STATE": str(self.machine.state),
                    "STEWARD_ADMIN_HOME": str(self.machine.home), "STEWARD_BACKUPS": str(self.machine.backups),
                    "STEWARD_BIN_DIR": str(self.bin), "STEWARD_PROFILE_DIR": str(self.machine.home / "profile.d"),
                    "STEWARD_SYSTEM_ROOT": str(self.machine.home / "system"),
                    "STEWARD_WORKSPACES": str(self.machine.home / "projects"),
                    "GIT_CONFIG_SYSTEM": "/dev/null", "GIT_CONFIG_GLOBAL": "/dev/null",
                    "PATH": f"{BARRIER.name}:/usr/bin:/bin"}
        self.saved = {key: os.environ.get(key) for key in self.env}
        os.environ.update(self.env)

    def tearDown(self):
        common.looking_only = False
        for key, value in self.saved.items():
            os.environ.pop(key, None) if value is None else os.environ.__setitem__(key, value)
        self.machine.close()

    def config(self, **changes) -> dict:
        return answers.validated({**GIVEN, **changes})

    def set_up_settings(self, **changes) -> dict:
        config = self.config(**changes)
        repo.machine_run(config)
        return config

    def plant(self, name: str, body: str = "echo 1", folder: str = ".local/bin") -> Path:
        path = self.machine.home / folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        path.chmod(0o755)
        return path


class AnswersTest(BootstrapCase):
    def test_bad_answers_are_refused(self):
        for change, fragment in (({"name": "Lab!"}, "--name"), ({"operator_email": "nope"}, "Git name and email"),
                                 ({"operator_name": " "}, "Git name and email"), ({"agents": ["gpt"]}, "no agent named"),
                                 ({"capabilities": ["nope"]}, "no capability named"), ({"agents": []}, "at least one"),
                                 ({"capabilities": ["coolify"]}, "needs a domain"), ({"domain": "lab"}, "full one"),
                                 ({"restore": True}, "settings repository"), ({"settings_repo": "x"}, "owner/name"),
                                 ({"secure_access": "no"}, "true or false"), ({"colour": 1}, "unknown")):
            with self.subTest(change), self.assertRaisesRegex(ConfigError, fragment):
                self.config(**change)

    def test_a_choice_brings_what_it_needs_in_install_order(self):
        self.assertEqual(self.config(capabilities=["backups"])["capabilities"], ["tools", "backups"])
        names = self.config(capabilities=["file-share", "health"], domain="example.com")["capabilities"]
        self.assertLess(names.index("coolify"), names.index("traefik"))
        self.assertLess(names.index("traefik"), names.index("file-share"))

    def test_every_catalog_capability_has_a_place_in_the_order(self):
        offered = {*answers.RECOMMENDED, *answers.HOSTING, *answers.EXTRAS}
        self.assertEqual(offered, set(answers.ORDER))
        self.assertEqual(set(answers.ORDER) - set(machine.all_capabilities()), set())

    def test_every_known_agent_can_be_chosen_and_installed(self):
        self.assertEqual(set(answers.AGENT_LABELS), set(agents.KNOWN_AGENTS))
        self.assertEqual({v.name for v in harness.VENDORS}, set(agents.KNOWN_AGENTS))

    def ask(self, *typed: str) -> dict:
        replies = iter(typed)
        with redirect_stdout(io.StringIO()):
            return answers.ask(lambda _question: next(replies))

    def test_questions_on_a_new_server(self):
        data = self.ask("n", "lab", "Operator", "wrong", "operator@example.com", "1,3", "", "y", "example.com", "n", "n", "n",
                        "", "n")
        self.assertEqual(data["agents"], ["claude-code", "grok"])
        self.assertTrue({"coolify", "authelia", "backups", "toolbox"} <= set(data["capabilities"]))
        self.assertEqual((data["domain"], data["secure_access"], data["settings_backup"]), ("example.com", True, False))
        self.assertFalse(answers.path().exists(), "asking must not write anything")

    def test_questions_on_a_rebuild_ask_only_for_the_repository(self):
        data = self.ask("y", "someone/settings", "lab", "")
        self.assertTrue(data["restore"] and data["settings_backup"])
        self.assertEqual((data["settings_repo"], data["agents"], data["capabilities"]), ("someone/settings", [], ["exposure", "access"]))

    def test_defaults_on_a_server_already_set_up_are_what_it_has(self):
        self.set_up_settings()
        (self.machine.etc / "machine.json").write_text('{"name": "old-box", "capabilities": ["exposure"]}')
        (self.machine.etc / "agents.json").write_text('{"agents": ["codex"]}')
        data = answers.current()
        self.assertEqual((data["name"], data["capabilities"], data["agents"]), ("old-box", ["exposure"], ["codex"]))
        self.assertEqual(data["operator_email"], "operator@example.com")
        self.assertEqual((data["secure_access"], data["settings_backup"]), (False, False))

    def test_protecting_access_brings_the_capability_that_keeps_it(self):
        self.assertEqual(self.config(secure_access=True)["capabilities"], ["exposure", "health", "access"])

    def test_settings_from_the_older_bootstrap_are_not_run_silently(self):
        common.write_json(answers.path(), {k: GIVEN[k] for k in ("name", "operator_name", "operator_email")})
        with self.assertRaisesRegex(ConfigError, "older bootstrap"):
            answers.load()


class SettingsRepositoryTest(BootstrapCase):
    def test_new_settings_are_committed_as_the_operator(self):
        config = self.set_up_settings()
        self.assertTrue(repo.machine_done(config))
        self.assertEqual(gitpolicy.load_identity()["email"], "operator@example.com")
        author = repo.git("log", "-1", "--format=%an <%ae>").stdout.strip()
        self.assertEqual(author, "Operator <operator@example.com>")
        self.assertEqual(machine.set_up(), [])

    def test_running_again_keeps_every_setting(self):
        config = self.set_up_settings()
        wanted = {"name": "lab", "capabilities": ["health", "exposure"]}
        (self.machine.etc / "machine.json").write_text(json.dumps(wanted))
        (self.machine.etc / "identity.json").unlink(missing_ok=True)
        path = paths.config_file("identity")
        path.write_text(json.dumps({"name": "Operator", "email": "operator@example.com",
                                    "other_emails": ["old@example.com"]}))
        repo.machine_run(config)
        self.assertEqual(json.loads((self.machine.etc / "machine.json").read_text()), wanted)
        self.assertEqual(json.loads(path.read_text())["other_emails"], ["old@example.com"])

    def test_a_corrected_email_stays_allowed_for_older_commits(self):
        self.set_up_settings()
        repo.machine_run(self.config(operator_email="new@example.com"))
        identity = gitpolicy.load_identity()
        self.assertEqual((identity["email"], identity["other_emails"]), ("new@example.com", ["operator@example.com"]))

    def test_restoring_never_mixes_into_existing_files(self):
        (self.machine.etc / "note").write_text("mine")
        with self.assertRaisesRegex(ConfigError, "already has files"):
            repo.restore(self.config(restore=True, settings_repo="someone/settings"))

    def github(self, view: str, returncode: int = 0):
        calls = []

        def run(*command, **_options):
            calls.append(command)
            if command[:3] == ("gh", "repo", "view"):
                return subprocess.CompletedProcess(command, returncode, view, "")
            return subprocess.CompletedProcess(command, 0, "someone\n", "")
        return calls, mock.patch.multiple(repo, run=run, github_signed_in=lambda: True)

    def test_settings_never_go_to_a_public_or_filled_repository(self):
        for view in ("PUBLIC true", "PRIVATE false"):
            config = self.set_up_settings(settings_backup=True)
            calls, patched = self.github(view)
            with self.subTest(view), patched, self.assertRaisesRegex(ConfigError, "not private"):
                repo.backup_run(config)
            self.assertFalse([c for c in calls if "push" in c or "create" in c])

    def test_settings_changed_by_someone_else_stop_the_copy(self):
        config = self.set_up_settings(settings_backup=True)
        repo.git("remote", "add", "origin", "https://github.com/someone/settings.git")
        (self.machine.etc / "notes" / "draft").write_text("not mine")
        _calls, patched = self.github("PRIVATE")
        with patched, self.assertRaisesRegex(ConfigError, "notes/draft"):
            repo.backup_run(config)

    def test_commit_leaves_other_peoples_changes_alone(self):
        config = self.set_up_settings()
        (self.machine.etc / "notes" / "theirs").write_text("x")
        before = common.changed_paths()
        (self.machine.etc / "notes" / "mine").write_text("x")
        self.assertTrue(common.commit(config, "Mine", before))
        self.assertEqual(common.changed_paths(), {"notes/theirs"})


class SystemTest(BootstrapCase):
    def test_swap_follows_memory_and_spares_the_disk(self):
        for memory, free, wanted in ((1, 100, 2), (8, 100, 8), (64, 500, 10), (8, 20, 4), (8, 4, 0)):
            with self.subTest(memory=memory, free=free):
                self.assertEqual(system.swap_wanted(memory * GIB, free * GIB), wanted * GIB)

    def test_packages_wait_for_the_servers_own_updates(self):
        results = [subprocess.CompletedProcess([], 100, "", "E: Could not get lock /var/lib/apt/lists/lock."),
                   subprocess.CompletedProcess([], 1, "Lock could not be acquired (another package manager running?)", ""),
                   subprocess.CompletedProcess([], 0, "", "")]
        with mock.patch.object(system, "run", side_effect=results) as run, mock.patch.object(system.time, "sleep"), \
                redirect_stdout(io.StringIO()):
            system.apt("update")
            self.assertEqual(run.call_count, 3)
            run.side_effect = [subprocess.CompletedProcess([], 100, "", "E: Unable to locate package x")]
            with self.assertRaisesRegex(ConfigError, "Unable to locate"):
                system.apt("install", "x")

    def test_docker_is_installed_only_for_what_needs_it(self):
        self.assertFalse(system.docker_needed(self.config()))
        self.assertTrue(system.docker_needed(self.config(capabilities=["toolbox"])))


class GuardTest(BootstrapCase):
    def test_a_guard_that_lets_things_through_is_reported(self):
        hook = {"before-tool": ""}

        def run(*command, **_options):
            if command[0].endswith("steward-hook"):
                return subprocess.CompletedProcess(command, 0, hook["before-tool"], "")
            if "log" in command:
                return subprocess.CompletedProcess(command, 0, "test\n", "")
            return subprocess.CompletedProcess(command, int("-m" in command and bool(_options.get("env"))), "", "")
        with mock.patch.object(harness, "run", run):
            self.assertIn("did not stop a forbidden action by Grok", harness.guard_failures(["grok"])[0])
            hook["before-tool"] = "would block (attribution): no"
            self.assertEqual(harness.guard_failures(["grok"]), [])

    def test_the_real_hook_stops_the_trial_action_for_every_agent(self):
        failures = harness.guard_failures(agents.KNOWN_AGENTS)
        self.assertEqual([f for f in failures if "forbidden action" in f], [])

    def test_agents_list_is_written_without_losing_mcp(self):
        path = self.machine.etc / "agents.json"
        path.write_text(json.dumps({"agents": ["codex"], "mcp": {"docs": {"url": "https://docs.example.com/mcp",
                                    "secret_env": {"DOCS_TOKEN": "docs.token"}}}}))
        servers = json.loads(path.read_text())["mcp"]
        config = self.config()
        harness.listed_run(config)
        data = json.loads(path.read_text())
        self.assertEqual(data["agents"], [a for a in agents.KNOWN_AGENTS if a in ("claude-code", "codex", "grok")])
        self.assertEqual(data["mcp"], servers)
        self.assertTrue(harness.listed_done(config))


class ProgramsTest(BootstrapCase):
    def vendor(self, name: str) -> harness.Vendor:
        return next(v for v in harness.VENDORS if v.name == name)

    def test_installers_are_the_documented_ones(self):
        self.assertEqual({(v.name, v.shell, v.url) for v in harness.VENDORS}, {
            ("claude-code", "bash", "https://claude.ai/install.sh"),
            ("codex", "sh", "https://chatgpt.com/codex/install.sh"),
            ("grok", "bash", "https://x.ai/cli/install.sh"), ("cursor", "bash", "https://cursor.com/install")})

    def test_the_installer_does_not_see_the_home_command_folder(self):
        for vendor in harness.VENDORS:
            self.assertNotIn(str(self.machine.home), harness.vendor_env(vendor)["PATH"])

    def install(self, name: str, script: str) -> None:
        with mock.patch.object(harness, "fetch_script", return_value="#!/bin/sh\n" + script), \
                redirect_stdout(io.StringIO()):
            harness.install(self.vendor(name))

    def test_an_installer_that_leaves_no_command_is_a_failure(self):
        with mock.patch.object(harness.commandpath, "SYSTEM_PATH", f"{self.bin}:/usr/bin:/bin"), \
                self.assertRaisesRegex(ConfigError, "not in the usual places"):
            self.install("claude-code", "exit 0")
        with self.assertRaisesRegex(ConfigError, "exited 7: no disk"):
            self.install("claude-code", "echo no disk >&2; exit 7")

    def test_an_installed_command_works_in_a_new_terminal(self):
        self.install("grok", 'mkdir -p "$HOME/.grok/bin"; printf "#!/bin/sh\\necho grok 1\\n" > "$HOME/.grok/bin/grok"; '
                             'chmod +x "$HOME/.grok/bin/grok"')
        config = self.config(agents=["grok"])
        harness.listed_run(config)
        with mock.patch.object(harness.commandpath, "SYSTEM_PATH", f"{self.bin}:/usr/bin:/bin"), \
                redirect_stdout(io.StringIO()):
            harness.programs_run(config)
            self.assertTrue(harness.programs_done(config))
        self.assertEqual(os.readlink(self.bin / "grok"), str(self.machine.home / ".grok" / "bin" / "grok"))

    def test_sign_ins_wait_with_the_makers_own_commands(self):
        with mock.patch.object(agents, "signed_in", lambda name: name == "claude-code"), \
                self.assertRaises(bs.OperatorNeeded) as raised:
            harness.signins_run(self.config())
        self.assertIn("grok login --device-auth", str(raised.exception))
        self.assertNotIn("claude auth login", str(raised.exception))


class ProtectTest(BootstrapCase):
    def test_passwords_stay_on_until_a_key_login_came_from_outside(self):
        lines = {"journal": "Accepted password for root from 203.0.113.9 port 1 ssh2\n"
                            "Accepted publickey for root from 127.0.0.1 port 1 ssh2: ED25519 SHA256:x\n"
                            "Accepted publickey for app from 203.0.113.9 port 1 ssh2: ED25519 SHA256:x\n"}
        journal = lambda *_c, **_o: subprocess.CompletedProcess([], 0, lines["journal"], "")
        with mock.patch.object(protect, "run", journal), mock.patch.object(access, "sudo_users", lambda: []):
            with self.assertRaisesRegex(bs.OperatorNeeded, "log in once with your SSH key"):
                protect.require_key_login()
            lines["journal"] += "Accepted publickey for root from 203.0.113.9 port 1 ssh2: ED25519 SHA256:x\n"
            protect.require_key_login()

    def test_a_server_that_still_offers_passwords_is_not_key_only(self):
        for refusal, wanted in (("root@x: Permission denied (publickey).", True),
                                ("root@x: Permission denied (publickey,password).", False),
                                ("ssh: connect to host x port 22: Connection refused", False)):
            self.assertEqual(access.only_keys_offered(refusal), wanted)

    def test_another_ssh_port_is_refused_before_any_change(self):
        os.environ.pop("STEWARD_SYSTEM_ROOT")
        with mock.patch.object(protect, "ssh_ports", lambda: {2222}), mock.patch.object(protect, "steward") as command, \
                self.assertRaisesRegex(ConfigError, "Nothing was changed"):
            protect.step(self.config())
        command.assert_not_called()

    def test_inventory_adds_what_is_here_and_keeps_what_was_written(self):
        path = paths.config_file("access")
        common.write_json(path, {"fail2ban": False, "accounts": [{"name": "root", "purpose": "mine"}], "keys": [
            {"user": "root", "fingerprint": "SHA256:gone", "owner": "operator", "purpose": "old laptop"}]})
        here = [{"name": "root", "keys": [("SHA256:new", "laptop"), ("SHA256:cool", "x-coolify")]}]
        with mock.patch.object(access, "login_accounts", lambda: here):
            protect.record_inventory()
            data = json.loads(path.read_text())
            self.assertEqual((data["fail2ban"], data["accounts"][0]["purpose"]), (False, "mine"))
            self.assertEqual([k["fingerprint"] for k in data["keys"]], ["SHA256:gone", "SHA256:new", "SHA256:cool"])
            self.assertEqual(data["keys"][2]["owner"], "Coolify")
            protect.record_inventory(restored=True)
        self.assertNotIn("SHA256:gone", path.read_text())


class CapabilityTest(BootstrapCase):
    def test_restored_settings_do_not_count_as_installed(self):
        self.set_up_settings()
        (self.machine.etc / "machine.json").write_text('{"name": "lab", "capabilities": ["health"]}')
        self.assertFalse(capabilities.ready("health"))
        machine.mark_set_up("health", True)
        self.assertTrue(capabilities.ready("health"))

    def test_access_comes_before_the_rest_and_backups_after(self):
        config = self.config(capabilities=["backups", "access", "health"])
        self.assertEqual(capabilities.group(config, "early"), ["exposure", "access"])
        self.assertEqual(capabilities.group(config, "main"), ["tools", "health"])
        self.assertEqual(capabilities.group(config, "late"), ["backups"])

    def test_settings_the_operator_wrote_are_never_changed(self):
        path = paths.config_file("exposure")
        mine = {"proto": "tcp", "port": 22, "why": "mine"}
        common.write_json(path, {"public": [mine]})
        capabilities.declare_ports([capabilities.SSH, hosting.WEB_PORTS[0]])
        self.assertEqual(json.loads(path.read_text())["public"], [mine, hosting.WEB_PORTS[0]])

    def test_tools_in_restored_settings_are_installed_again(self):
        entry = {"name": "restic", "version": "1.2", "source": "https://example.com/r.bz2", "sha256": "a" * 64,
                 "kind": "download", "purpose": "backups", "installed_by": "x", "installed": "2026-01-01", "update": "x",
                 "users": "root", "location": "/nowhere/restic/1.2", "commands": {"restic": "/nowhere/restic/1.2/r"}}
        capabilities.tools.save(entry)
        record = capabilities.tools.registry_dir() / "restic.json"
        for code in (1, 0):
            result = subprocess.CompletedProcess([], code, "", "no network")
            with mock.patch.object(capabilities, "steward", return_value=result) as command, \
                    redirect_stdout(io.StringIO()):
                if code:
                    with self.assertRaisesRegex(ConfigError, "no network"):
                        capabilities.after_tools({})
                    self.assertTrue(record.exists(), "a failed install must not lose the record")
                else:
                    capabilities.after_tools({})
            self.assertIn("restic=r", command.call_args.args)

    def test_the_servers_own_ports_are_declared_also_on_a_later_run(self):
        port = lambda proto, number, scope: mock.Mock(proto=proto, port=number, scope=scope)
        here = [port("tcp", 22, "all"), port("udp", 68, "public"), port("udp", 546, "loopback"), port("tcp", 99, "all")]
        with mock.patch.object(capabilities.live, "listeners", lambda: here):
            self.assertFalse(capabilities.own_ports_declared())
            capabilities.prepare_exposure({})
            self.assertTrue(capabilities.own_ports_declared())
        listed = json.loads(paths.config_file("exposure").read_text())["public"]
        self.assertEqual([p["port"] for p in listed], [22, 68])

    def test_the_backup_key_is_never_given_to_coolify(self):
        folder = self.machine.home / ".ssh"
        folder.mkdir(exist_ok=True)
        (folder / "authorized_keys").write_text("ssh-ed25519 AAAA root@coolify\n# note\nssh-ed25519 BBBB laptop\n")
        self.assertEqual(capabilities.operator_keys(), ["ssh-ed25519 BBBB laptop"])


class HostingTest(BootstrapCase):
    def test_coolify_ports_stay_private_through_its_own_upgrades(self):
        os.environ["STEWARD_COOLIFY_SOURCE"] = str(self.machine.home / "source")
        self.addCleanup(os.environ.pop, "STEWARD_COOLIFY_SOURCE", None)
        self.assertTrue(coolify.keep_ports_private())
        text = coolify.override_file().read_text()
        published = [line.strip() for line in text.splitlines() if line.strip().startswith('- "')]
        self.assertEqual(len(published), 3)
        self.assertTrue(all(line.startswith('- "127.0.0.1:') for line in published))
        self.assertIn("!override", text)
        self.assertFalse(coolify.keep_ports_private())
        coolify.override_file().write_text("services: {}\n")
        with self.assertRaisesRegex(ConfigError, "its own changes"):
            coolify.keep_ports_private()

    def test_coolify_always_records_root_as_its_login(self):
        self.assertEqual(coolify.installer_env({"USER": ""})["USER"], "root")

    def test_a_token_from_another_team_is_not_kept(self):
        token = "1|" + "a" * 40
        for servers, accepted in (([], False), ([{"uuid": "x"}], True)):
            with mock.patch.object(hosting.pf.Coolify, "servers", lambda _self, found=servers: found), \
                    mock.patch.object(hosting.getpass, "getpass", lambda _q: token), \
                    mock.patch.object(hosting.sys, "stdin", mock.Mock(isatty=lambda: True)), \
                    mock.patch.object(coolify, "ensure_token_index"), redirect_stdout(io.StringIO()) as shown:
                if accepted:
                    hosting.need_token(hosting.pf.settings())
                else:
                    with self.assertRaisesRegex(bs.OperatorNeeded, "Root Team"):
                        hosting.need_token(hosting.pf.settings())
            self.assertNotIn(token, shown.getvalue())
            self.assertEqual((paths.secrets_root() / coolify.TOKEN_FILE).exists(), accepted)

    def test_names_must_lead_to_this_server(self):
        config = self.config(capabilities=["coolify"], domain="example.com")
        with mock.patch.object(hosting, "public_addresses", lambda: {"203.0.113.8"}), \
                mock.patch.object(hosting, "resolved", lambda host: {"203.0.113.1"}), \
                self.assertRaisesRegex(bs.OperatorNeeded, r"\*\.example\.com  type A  203\.0\.113\.8"):
            hosting.require_dns(config)
        with mock.patch.object(hosting, "public_addresses", lambda: {"203.0.113.8"}), \
                mock.patch.object(hosting, "resolved", lambda host: {"203.0.113.8"}):
            hosting.require_dns(config)

    def test_saved_host_names_win(self):
        common.write_json(paths.config_file("platform"), {"coolify_admin_host": "panel.example.org"})
        config = self.config(capabilities=["coolify", "authelia"])
        self.assertEqual(hosting.host_names(config), {"coolify": "panel.example.org", "gate": "auth.example.org"})


class RunTest(BootstrapCase):
    def step(self, name: str, done, run) -> bs.Step:
        return bs.Step(name, name.capitalize(), lambda _c: done(), lambda _c: run(), lambda _c: [f"do {name}"])

    def execute(self, steps, doctor=(0, ""), pause=None) -> str:
        config = self.set_up_settings()
        output = io.StringIO()
        with mock.patch.object(bs, "STEPS", steps), mock.patch.object(bs, "steward", return_value=
                subprocess.CompletedProcess([], doctor[0], doctor[1], "")) as command, \
                mock.patch.object(bs, "run"), redirect_stdout(output):
            self.doctor = command
            bs.execute(config, pause)
        return output.getvalue()

    def test_finished_needs_a_new_passing_doctor_run(self):
        (common.state() / "doctor.txt").write_text("an old pass")
        with self.assertRaisesRegex(ConfigError, "(?s)not finished.*swap is missing"):
            self.execute([], doctor=(1, "FAIL   x  Swap\n       ! swap is missing\nPASS   y  Fine\n"))
        self.assertIn("Bootstrap finished", self.execute([]))
        self.doctor.assert_called_once()

    def test_a_step_that_changes_nothing_is_not_called_done(self):
        with self.assertRaisesRegex(ConfigError, "does not show the result"):
            self.execute([self.step("swap", lambda: False, lambda: None)])

    def test_a_second_run_at_the_same_time_is_refused(self):
        with bs.only_one(), self.assertRaisesRegex(ConfigError, "another steward bootstrap"):
            bs.execute(self.config())

    def test_done_steps_are_not_repeated(self):
        run = mock.Mock()
        self.assertIn("already done", self.execute([self.step("swap", lambda: True, run)]))
        run.assert_not_called()

    def test_it_waits_for_the_operator_and_continues_the_same_step(self):
        state = {"signed": False}

        def run():
            if not state["signed"]:
                raise bs.OperatorNeeded("sign in")

        def pause(message):
            self.assertEqual(message, "sign in")
            state["signed"] = True
            return True
        step = self.step("sign-in", lambda: state["signed"], run)
        with self.assertRaises(bs.OperatorNeeded):
            self.execute([step])
        self.assertIn("finished", self.execute([step], pause=pause))

    def test_restored_settings_can_add_steps_before_the_next_one(self):
        ran, known = [], {"restored": False}
        done = {}

        def step(name, needed=lambda _c: True):
            def run(_config):
                ran.append(name)
                done[name] = True
                known["restored"] = known["restored"] or name == "settings"
            return bs.Step(name, name, lambda _c: done.get(name, False), run, lambda _c: [], needed)
        self.execute([step("settings"), step("access", lambda _c: known["restored"]), step("agents")])
        self.assertEqual(ran, ["settings", "access", "agents"])

    def test_guards_and_protection_come_before_the_agents(self):
        names = [step.name for step in bs.STEPS]
        order = ["packages", "settings", "guards", "access", "agents", "sign-ins", "capabilities", "coolify", "backups",
                 "wiring", "settings-copy"]
        self.assertEqual(sorted(order, key=names.index), order)

    def test_a_machine_from_before_this_record_is_adopted_only_when_live(self):
        self.set_up_settings()
        machine.set_up_file().unlink()
        bs.adopt()
        self.assertIsNone(machine.set_up())


class CommandTest(BootstrapCase):
    def run_command(self, *args: str):
        return self.machine.run("bootstrap", *args, extra_env=self.env)

    @unittest.skipUnless(os.geteuid() == 0, "bootstrap runs as root")
    def test_dry_run_and_status_write_nothing(self):
        before = sorted(p for p in self.machine.state.rglob("*"))
        result = self.run_command("start", "--name", "lab", "--operator-name", "Operator", "--operator-email",
                                  "operator@example.com", "--agents", "claude-code,grok", "--no-secure-access", "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Dry run: nothing was changed.", result.stdout)
        self.assertEqual(self.run_command("status").returncode, 1)
        self.assertEqual(sorted(p for p in self.machine.state.rglob("*")), before)
        self.assertFalse((self.machine.etc / "machine.json").exists())

    @unittest.skipUnless(os.geteuid() == 0, "bootstrap runs as root")
    def test_without_a_terminal_it_asks_for_options(self):
        result = self.run_command()
        self.assertEqual(result.returncode, 1)
        self.assertIn("steward bootstrap start", result.stderr)

    def test_the_starter_script_is_safe_to_read_and_run(self):
        script = ROOT / "install.sh"
        self.assertTrue(script.stat().st_mode & stat.S_IXUSR)
        self.assertEqual(subprocess.run(["sh", "-n", str(script)]).returncode, 0)
        # Always a copy: the script in /opt/steward would not refuse but set up this machine.
        copy = self.machine.home / "install.sh"
        shutil.copy2(script, copy)
        refused = subprocess.run([str(copy)], capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"})
        self.assertEqual(refused.returncode, 3)
        self.assertIn("/opt/steward" if os.geteuid() == 0 else "as root", refused.stderr)


if __name__ == "__main__":
    unittest.main()
