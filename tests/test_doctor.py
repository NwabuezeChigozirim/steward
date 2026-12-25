import json
import os
import subprocess
import unittest

from helpers import Machine


class Doctor(unittest.TestCase):
    def setUp(self):
        self.machine = Machine()

    def tearDown(self):
        self.machine.close()

    def doctor(self, *checks):
        result = self.machine.run("doctor", *checks, "--json")
        data = json.loads(result.stdout) if result.stdout.strip().startswith("{") else None
        return result, data

    def status_of(self, check):
        result, data = self.doctor(check)
        return result.returncode, data["results"][0]


class ProtocolTest(Doctor):
    def test_pass(self):
        self.machine.add_check("quiet", "exit 0\n")
        code, result = self.status_of("quiet")
        self.assertEqual((code, result["status"]), (0, "pass"))

    def test_findings(self):
        self.machine.add_check("finds", """echo '{"subject": "x", "problem": "is wrong", "fix": "do y"}'\nexit 1\n""")
        code, result = self.status_of("finds")
        self.assertEqual((code, result["status"]), (1, "fail"))
        self.assertEqual(result["findings"], [{"subject": "x", "problem": "is wrong", "fix": "do y"}])

    def test_skip(self):
        self.machine.add_check("skips", "echo 'docker is not installed' >&2\nexit 3\n")
        code, result = self.status_of("skips")
        self.assertEqual((code, result["status"], result["detail"]), (0, "skip", "docker is not installed"))

    def test_broken_checks(self):
        cases = {
            "talks-on-pass": ("echo hello\nexit 0\n", "printed output"),
            "silent-failure": ("exit 1\n", "without reporting a finding"),
            "not-json": ("echo oops\nexit 1\n", "not JSON"),
            "missing-fix": ("""echo '{"subject": "x", "problem": "p"}'\nexit 1\n""", "exactly subject"),
            "extra-key": ("""echo '{"subject": "x", "problem": "p", "fix": "f", "a": "b"}'\nexit 1\n""",
                          "exactly subject"),
            "crashes": ("exit 7\n", "exited 7"),
        }
        for name, (body, fragment) in cases.items():
            self.machine.add_check(name, body)
            code, result = self.status_of(name)
            self.assertEqual((code, result["status"]), (1, "error"), name)
            self.assertIn(fragment, result["detail"], name)

    def test_invalid_header_is_broken(self):
        path = self.machine.add_check("bad-header", "exit 0\n")
        path.write_text(path.read_text().replace("# @summary  Check something for the tests\n", ""))
        code, result = self.status_of("bad-header")
        self.assertEqual((code, result["status"]), (1, "error"))
        self.assertIn("missing @summary", result["detail"])

    def test_urgent_problems_come_first(self):
        finding = """echo '{"subject": "x", "problem": "p", "fix": "f"}'\nexit 1\n"""
        for name, level in (("a-minor", "minor"), ("b-plain", ""), ("c-urgent", "urgent"), ("d-odd", "loud")):
            path = self.machine.add_check(name, finding)
            if level:
                path.write_text(path.read_text().replace("for the tests\n", f"for the tests\n# @severity {level}\n", 1))
        self.machine.add_check("e-quiet", "exit 0\n")
        result, data = self.doctor("e-quiet", "a-minor", "b-plain", "c-urgent", "d-odd")
        self.assertEqual([(r["check"], r["severity"]) for r in data["results"]],
                         [("c-urgent", "urgent"), ("b-plain", "normal"), ("d-odd", "normal"), ("a-minor", "minor"),
                          ("e-quiet", "normal")])
        self.assertIn("@severity must be one of", data["results"][2]["detail"])
        text = self.machine.run("doctor", "e-quiet", "c-urgent").stdout
        self.assertLess(text.index("[urgent]"), text.index("e-quiet"))
        self.assertIn("1 urgent", text)

    def test_unknown_check(self):
        result = self.machine.run("doctor", "no-such-check")
        self.assertEqual(result.returncode, 2)

    def test_check_names_listed_in_help(self):
        self.machine.add_check("quiet", "exit 0\n")
        listing = self.machine.run("help").stdout
        self.assertIn("doctor checks (machine)", listing)
        self.assertIn("quiet", listing)
        self.assertIn("Check something for the tests", self.machine.run("help", "quiet").stdout)


class HomeLayoutTest(Doctor):
    def test_clean_home_passes(self):
        (self.machine.home / ".hidden").write_text("x")
        self.assertEqual(self.status_of("home-layout")[1]["status"], "pass")

    def test_loose_entries_and_stale_declarations(self):
        (self.machine.home / "notes").mkdir()
        (self.machine.home / "dump.sql").write_text("x")
        self.machine.config("layout", '{"home_allowed": [{"name": "notes", "why": "operator notes"},'
                                      ' {"name": "gone", "why": "old"}]}')
        code, result = self.status_of("home-layout")
        subjects = sorted(f["subject"].rsplit("/", 1)[-1] for f in result["findings"])
        self.assertEqual((code, subjects), (1, ["dump.sql", "gone"]))

    def test_invalid_settings_reported(self):
        self.machine.config("layout", '{"home_allowed": [{"name": "notes"}]}')
        code, result = self.status_of("home-layout")
        self.assertEqual(result["status"], "fail")
        self.assertIn("exactly the keys", result["findings"][0]["problem"])


class SecretModesTest(Doctor):
    def write(self, relative, mode):
        path = self.machine.home / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("value")
        path.chmod(mode)
        return path

    def test_reports_readable_secrets_only(self):
        self.write("app/.env", 0o644)
        self.write("app/deep/a/b/token/api.token", 0o640)
        self.write("app/ok.env", 0o600)
        self.write("app/.env.example", 0o644)
        self.write("app/readme.txt", 0o644)
        code, result = self.status_of("secret-file-modes")
        subjects = sorted(f["subject"].replace(str(self.machine.home) + "/", "") for f in result["findings"])
        self.assertEqual((code, subjects), (1, ["app/.env", "app/deep/a/b/token/api.token"]))
        self.assertTrue(result["findings"][0]["fix"].startswith("chmod 600 "))

    def test_symlinks_not_followed(self):
        target = self.write("elsewhere/real.env", 0o600)
        os.symlink(target, self.machine.home / "link.env")
        self.assertEqual(self.status_of("secret-file-modes")[1]["status"], "pass")

    def test_secrets_directory_rules(self):
        secrets = self.machine.state / "secrets"
        secrets.mkdir(parents=True)
        secrets.chmod(0o755)
        (secrets / "anything").write_text("x")
        (secrets / "anything").chmod(0o644)
        subprocess.run(["git", "init", "-q", str(self.machine.state)], check=True)
        code, result = self.status_of("secret-file-modes")
        problems = " | ".join(f["problem"] for f in result["findings"])
        self.assertEqual(code, 1)
        self.assertIn("not 0700", problems)
        self.assertIn("inside the Git working tree", problems)
        self.assertIn("readable by group or others", problems)


class MachineRepositoryTest(Doctor):
    def test_missing_repository(self):
        for child in sorted(self.machine.etc.rglob("*"), reverse=True):
            child.rmdir()
        self.machine.etc.rmdir()
        code, result = self.status_of("machine-repository")
        self.assertEqual(code, 1)
        self.assertIn("does not exist", result["findings"][0]["problem"])

    def test_not_git_and_invalid_json(self):
        self.machine.config("exposure", '{"public": [], "public": []}')
        code, result = self.status_of("machine-repository")
        problems = " | ".join(f["problem"] for f in result["findings"])
        self.assertIn("not a Git working tree", problems)
        self.assertIn("appears twice", problems)

    def test_clean_repository_passes(self):
        self.machine.config("exposure", '{"_note": "none yet", "public": []}')
        etc = str(self.machine.etc)
        subprocess.run(["git", "init", "-q", etc], check=True)
        subprocess.run(["git", "-C", etc, "add", "-A"], check=True)
        subprocess.run(["git", "-C", etc, "-c", "user.name=t", "-c", "user.email=t@example.com",
                        "commit", "-q", "-m", "x"], check=True)
        self.assertEqual(self.status_of("machine-repository")[1]["status"], "pass")


class PublicListenersTest(Doctor):
    def test_invalid_exposure_settings_reported(self):
        self.machine.config("exposure", '{"public": [{"proto": "tcp", "port": 22}]}')
        code, result = self.status_of("public-listeners")
        self.assertEqual(code, 1)
        self.assertIn("must have proto, port, why", result["findings"][0]["problem"])


class StatusTest(unittest.TestCase):
    def test_json_has_every_section(self):
        machine = Machine()
        try:
            result = machine.run("status", "--json")
        finally:
            machine.close()
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertTrue({"host", "listeners", "containers", "timers", "unavailable", "steward"} <= set(data))
        self.assertGreater(data["host"]["memory_total"], 0)
        self.assertNotIn("Env", result.stdout)


if __name__ == "__main__":
    unittest.main()
