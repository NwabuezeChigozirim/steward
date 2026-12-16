import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from helpers import ROOT, Machine

from steward import access, guards, hookio, safeapply
from steward.config import ConfigError

SSHD_T = {"passwordauthentication": "no", "kbdinteractiveauthentication": "no", "permitrootlogin": "without-password",
          "permitemptypasswords": "no", "x11forwarding": "no", "allowtcpforwarding": "local", "maxauthtries": "3",
          "logingracetime": "30"}
KEYGEN = """256 SHA256:AAAAoperatorkey nwabu@laptop (ED25519)
256 SHA256:BBBBplatformkey platform (ED25519)
3072 SHA256:CCCCmystery unknown box (RSA)
"""
JOURNAL = """Accepted publickey for root from 203.0.113.7 port 51234 ssh2: ED25519 SHA256:x
Failed password for root from 198.51.100.9 port 1 ssh2
Accepted publickey for root from 192.0.2.44 port 4 ssh2: ED25519 SHA256:y
"""


class EnvCase(unittest.TestCase):
    def setUp(self):
        self.machine = Machine()
        self.saved = {k: os.environ.get(k) for k in ("STEWARD_ETC", "STEWARD_STATE", "STEWARD_BACKUPS")}
        os.environ.update(STEWARD_ETC=str(self.machine.etc), STEWARD_STATE=str(self.machine.state),
                          STEWARD_BACKUPS=str(self.machine.backups))

    def tearDown(self):
        for key, value in self.saved.items():
            os.environ.pop(key, None) if value is None else os.environ.__setitem__(key, value)
        self.machine.close()


class LogicTest(EnvCase):
    def test_profile_render_and_compare(self):
        text = access.render_sshd(access.PROFILE)
        self.assertIn("PasswordAuthentication no", text)
        self.assertEqual(access.profile_differences(access.PROFILE, SSHD_T), [])
        drifted = dict(SSHD_T, passwordauthentication="yes", x11forwarding="yes")
        self.assertEqual(len(access.profile_differences(access.PROFILE, drifted)), 2)

    def test_settings_validation(self):
        self.machine.config("access", json.dumps({"ssh": {"PermitRootLogin": "no"},
                                                  "known_login_sources": ["192.0.2.0/24"]}))
        config = access.settings()
        self.assertEqual(config["ssh"]["PermitRootLogin"], "no")
        for bad, fragment in (({"ssh": {"Port": "2222"}}, "may only override"),
                              ({"known_login_sources": ["nope"]}, "addresses or networks"),
                              ({"fail2ban": "yes"}, "true or false"),
                              ({"keys": [{"user": "root"}]}, "exactly the keys")):
            self.machine.config("access", json.dumps(bad))
            with self.assertRaisesRegex(ConfigError, fragment):
                access.settings()

    def test_inventory(self):
        keys = access.parse_fingerprints(KEYGEN)
        self.assertEqual(keys[0], ("SHA256:AAAAoperatorkey", "nwabu@laptop"))
        self.assertEqual(keys[2], ("SHA256:CCCCmystery", "unknown box"))
        accounts = [{"name": "root", "uid": 0, "shell": "/bin/bash", "keys": keys, "sudo": True},
                    {"name": "spare", "uid": 1000, "shell": "/bin/bash", "keys": [], "sudo": True}]
        config = {"accounts": [{"name": "root", "purpose": "operator"}],
                  "keys": [{"user": "root", "fingerprint": "SHA256:AAAAoperatorkey", "owner": "op", "purpose": "x"},
                           {"user": "root", "fingerprint": "SHA256:BBBBplatformkey", "owner": "pf", "purpose": "x"},
                           {"user": "root", "fingerprint": "SHA256:GONE", "owner": "old", "purpose": "x"}]}
        problems = {(s, p) for s, p, _ in access.inventory_problems(accounts, config)}
        self.assertIn(("account spare", "has sudo rights but is not in the access inventory"), problems)
        self.assertIn(("key SHA256:CCCCmystery (unknown box) for root", "is authorized but not in the access inventory"),
                      problems)
        self.assertIn(("key SHA256:GONE for root", "is in the inventory but not authorized any more"), problems)
        self.assertEqual(len(problems), 3)

    def test_docker_rules_and_ufw(self):
        rules = access.docker_user_rules("eth0", [("tcp", 443), ("udp", 443), ("tcp", 80)])
        self.assertEqual(rules[0][-1], "RETURN")
        self.assertIn("--ctorigdstport", rules[1])
        self.assertEqual(rules[1][rules[1].index("--ctorigdstport") + 1], "80")
        self.assertEqual(rules[-2], ["-A", "DOCKER-USER", "-i", "eth0", "-j", "DROP"])
        self.assertEqual(rules[-1], ["-A", "DOCKER-USER", "-j", "RETURN"])
        self.assertTrue(access.ufw_ssh_limited("22/tcp                     LIMIT       Anywhere"))
        self.assertTrue(access.ufw_ssh_limited("OpenSSH (v6)               LIMIT       Anywhere (v6)"))
        self.assertFalse(access.ufw_ssh_limited("OpenSSH                    ALLOW       Anywhere"))

    def test_the_limit_is_needed_while_anything_can_be_guessed(self):
        keys = {"passwordauthentication": "no", "kbdinteractiveauthentication": "no"}
        for effective, fail2ban, needed in ((keys, True, False), (keys, False, True), ({}, True, True),
                                            ({**keys, "passwordauthentication": "yes"}, True, True)):
            with mock.patch.object(access, "sshd_effective", return_value=effective):
                self.assertEqual(access.ssh_limit_needed({"fail2ban": fail2ban}), needed)

    def test_logins(self):
        logins = access.parse_logins(JOURNAL)
        self.assertEqual([l["source"] for l in logins], ["203.0.113.7", "192.0.2.44"])
        import ipaddress
        networks = [ipaddress.ip_network("192.0.2.0/24")]
        self.assertTrue(access.known_source("192.0.2.44", networks))
        self.assertTrue(access.known_source("127.0.0.1", []))
        self.assertFalse(access.known_source("203.0.113.7", networks))


class SafeApplyTest(EnvCase):
    def plan(self, target, **overrides):
        values = dict(name="t", files={target: "new\n"}, validate=[["true"]], apply=[["true"]],
                      verify=lambda: [], revert_after=60)
        values.update(overrides)
        return safeapply.Plan(**values)

    def run_plan(self, plan):
        calls = []
        outcome = safeapply.run(plan, arm=lambda script, seconds: calls.append(("arm", seconds)) or None,
                                disarm=lambda: calls.append(("disarm",)))
        return outcome, calls

    def test_success(self):
        target = self.machine.home / "conf"
        target.write_text("old\n")
        outcome, calls = self.run_plan(self.plan(target))
        self.assertTrue(outcome.ok, outcome.steps)
        self.assertEqual(target.read_text(), "new\n")
        self.assertEqual(calls, [("arm", 60), ("disarm",)])
        self.assertEqual((outcome.backup / "files" / str(target).lstrip("/")).read_text(), "old\n")

    def test_failures_restore(self):
        for label, overrides in (("validate", {"validate": [["false"]]}),
                                 ("apply", {"apply": [["false"]]}),
                                 ("verify", {"verify": lambda: ["login broke"]})):
            target = self.machine.home / f"conf-{label}"
            target.write_text("old\n")
            outcome, _ = self.run_plan(self.plan(target, **overrides))
            self.assertFalse(outcome.ok, label)
            self.assertEqual(target.read_text(), "old\n", label)
        fresh = self.machine.home / "absent"
        outcome, _ = self.run_plan(self.plan(fresh, verify=lambda: ["no"]))
        self.assertFalse(fresh.exists())

    def test_no_apply_without_a_way_back(self):
        target = self.machine.home / "conf"
        marker = self.machine.home / "applied"
        plan = self.plan(target, apply=[["touch", str(marker)]])
        outcome = safeapply.run(plan, arm=lambda s, n: "systemd-run missing", disarm=lambda: None)
        self.assertFalse(outcome.ok)
        self.assertFalse(marker.exists())
        self.assertFalse(target.exists())

    def test_a_check_that_breaks_restores_at_once(self):
        target = self.machine.home / "conf"
        target.write_text("old\n")

        def verify():
            raise TimeoutError("no answer")
        outcome, calls = self.run_plan(self.plan(target, verify=verify))
        self.assertFalse(outcome.ok)
        self.assertIn("no answer", outcome.steps[-1])
        self.assertEqual((target.read_text(), calls[-1]), ("old\n", ("disarm",)))

    def test_describe(self):
        target = self.machine.home / "conf"
        lines = safeapply.describe(self.plan(target))
        self.assertTrue(any(line.startswith("write ") for line in lines))
        self.assertIn("arm automatic revert after 60 seconds", lines)


class GuardTest(EnvCase):
    def test_raw_firewall(self):
        (self.machine.etc / "machine.json").write_text(json.dumps({"name": "t", "role": "dev",
                                                                   "capabilities": ["access"]}))
        guard = {g.name: g for g in guards.discover()}["raw-firewall"]
        self.assertEqual(guard.problems, [])

        def blocked(command, tool="Bash", tool_input=None):
            event = hookio.parse("claude-code", "before-tool", json.dumps(
                {"tool_name": tool, "tool_input": tool_input or {"command": command}}))
            return bool(guards.evaluate(event, [guard])[0])
        for command in ("ufw allow 8080/tcp", "sudo ufw disable", "iptables -A INPUT -j ACCEPT", "iptables -F",
                        "nft flush ruleset", "systemctl stop ufw", "systemctl disable --now ssh",
                        "echo 'ssh-ed25519 AAA x' >> /root/.ssh/authorized_keys",
                        "sed -i s/no/yes/ /etc/ssh/sshd_config"):
            self.assertTrue(blocked(command), command)
        for command in ("ufw status verbose", "iptables -S DOCKER-USER", "iptables -L -n", "systemctl status ssh",
                        "cat /etc/ssh/sshd_config", "steward firewall limit 22/tcp --reason x --operator-approved y"):
            self.assertFalse(blocked(command), command)
        self.assertTrue(blocked("", tool="Edit", tool_input={"file_path": "/etc/ssh/sshd_config.d/x.conf"}))


class CommandTest(unittest.TestCase):
    def setUp(self):
        self.machine = Machine()
        (self.machine.etc / "machine.json").write_text(json.dumps({"name": "t", "role": "dev",
                                                                   "capabilities": ["access"]}))
        self.machine.config("access", json.dumps({"external_interface": "eth0", "fail2ban": True,
                                                  "known_login_sources": ["192.0.2.0/24"]}))
        self.machine.config("exposure", json.dumps({"public": [{"proto": "tcp", "port": 443, "why": "web"}]}))
        self.sshd = self.machine.home / "sshd_config.d"
        self.units = self.machine.home / "units"

    def tearDown(self):
        self.machine.close()

    def cli(self, *args):
        return self.machine.run(*args, extra_env={"STEWARD_SSHD_DIR": str(self.sshd),
                                                  "STEWARD_SYSTEMD_DIR": str(self.units),
                                                  "STEWARD_FAIL2BAN_DIR": str(self.machine.home / "jail.d")})

    def test_dry_runs(self):
        ssh = self.cli("ssh", "apply", "--operator-approved", "test", "--dry-run")
        self.assertEqual(ssh.returncode, 0, ssh.stderr)
        self.assertIn(f"write {self.sshd}/01-steward-ssh.conf", ssh.stdout)
        self.assertIn("PasswordAuthentication no", ssh.stdout)
        self.assertFalse(self.sshd.exists())
        rule = self.cli("firewall", "limit", "22/tcp", "--reason", "brute force", "--operator-approved", "t",
                        "--dry-run")
        self.assertIn("apply: ufw limit 22/tcp comment 'steward: brute force'", rule.stdout)
        sync = self.cli("firewall", "docker-sync", "--dry-run")
        self.assertIn("--ctorigdstport 443", sync.stdout)
        self.assertIn("apply: iptables -A DOCKER-USER -i eth0 -j DROP", sync.stdout)

    def test_docker_sync_refuses_without_public_ports(self):
        self.machine.config("exposure", json.dumps({"public": []}))
        result = self.cli("firewall", "docker-sync", "--dry-run")
        self.assertEqual(result.returncode, 3)
        self.assertIn("declares no public ports", result.stderr)

    def test_approval_required(self):
        self.assertEqual(self.cli("ssh", "apply", "--dry-run").returncode, 2)
        self.assertEqual(self.cli("firewall", "allow", "8080/tcp", "--reason", "x", "--dry-run").returncode, 2)
        self.assertEqual(self.cli("firewall", "allow", "80", "--reason", "x", "--operator-approved", "y",
                                  "--dry-run").returncode, 2)

    def test_install_dry_run(self):
        result = subprocess.run([str(ROOT / "catalog" / "access" / "install"), "--dry-run"], capture_output=True,
                                text=True, env=dict(os.environ, STEWARD_ETC=str(self.machine.etc),
                                                    STEWARD_SYSTEMD_DIR=str(self.units),
                                                    STEWARD_FAIL2BAN_DIR=str(self.machine.home / "jail.d")))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("steward-login-watch.service", result.stdout)
        self.assertIn("steward-sshd.local", result.stdout)
        self.assertIn("Would not change SSH or firewall rules", result.stdout)
        self.assertFalse(self.units.exists())

    def test_session_line_counts_new_logins(self):
        seen = self.machine.state / "access" / "login-sources.json"
        seen.parent.mkdir(parents=True)
        seen.write_text(json.dumps({"seen": ["203.0.113.7"], "unacknowledged": [
            {"method": "publickey", "user": "root", "source": "203.0.113.7", "found": "x"}]}))
        hook = subprocess.run([str(ROOT / "bin" / "steward-hook"), "--agent", "codex", "session-start"], input="{}",
                              capture_output=True, text=True, timeout=30,
                              env=dict(os.environ, STEWARD_ETC=str(self.machine.etc),
                                       STEWARD_STATE=str(self.machine.state),
                                       STEWARD_WORKSPACES=str(self.machine.workspaces)))
        self.assertIn("1 SSH logins from new addresses", hook.stdout)
        ack = self.machine.run("access", "logins", "--ack")
        self.assertIn("0 unacknowledged", ack.stdout)


if __name__ == "__main__":
    unittest.main()
