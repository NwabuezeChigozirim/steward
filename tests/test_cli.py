import json
import unittest

from helpers import VALID_HEADER, Machine


class CliTest(unittest.TestCase):
    def setUp(self):
        self.machine = Machine()

    def tearDown(self):
        self.machine.close()

    def test_no_arguments_lists_commands(self):
        result = self.machine.run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("help", result.stdout)
        self.assertIn("new-command", result.stdout)

    def test_check_passes_on_a_clean_machine(self):
        result = self.machine.run("help", "--check")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_json_listing(self):
        result = self.machine.run("help", "--json")
        names = {c["name"] for c in json.loads(result.stdout)["commands"]}
        self.assertTrue({"help", "new-command"} <= names)

    def test_unknown_command(self):
        result = self.machine.run("no-such-command")
        self.assertEqual(result.returncode, 2)
        self.assertIn("steward help", result.stderr)

    def test_help_flag_is_answered_by_steward(self):
        self.machine.add("show-thing")
        result = self.machine.run("show-thing", "--help")
        self.assertEqual(result.returncode, 0)
        self.assertIn("Usage: steward show-thing", result.stdout)
        self.assertNotIn("ran show-thing", result.stdout)

    def test_runs_command_with_arguments(self):
        self.machine.add("show-thing")
        result = self.machine.run("show-thing", "a", "b")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "ran show-thing a b")

    def test_two_word_form(self):
        self.machine.add("tool-add")
        result = self.machine.run("tool", "add", "x")
        self.assertEqual(result.stdout.strip(), "ran tool-add x")

    def test_invalid_command_refused(self):
        self.machine.add("broken", VALID_HEADER.format(name="broken").replace("# @risk     low\n", ""))
        result = self.machine.run("broken")
        self.assertEqual(result.returncode, 2)
        self.assertIn("missing @risk", result.stderr)
        self.assertEqual(self.machine.run("help", "--check").returncode, 1)

    def test_duplicate_name_refused(self):
        self.machine.add("help")
        result = self.machine.run("help")
        self.assertEqual(result.returncode, 2)
        self.assertIn("defined more than once", result.stderr)

    def test_environment_passed_to_commands(self):
        script = VALID_HEADER.format(name="show-env").replace(
            'echo "ran show-env $*"', 'echo "$STEWARD_COMMAND $STEWARD_ETC"')
        self.machine.add("show-env", script)
        result = self.machine.run("show-env")
        self.assertEqual(result.stdout.strip(), f"show-env {self.machine.etc}")


class NewCommandTest(unittest.TestCase):
    def setUp(self):
        self.machine = Machine()

    def tearDown(self):
        self.machine.close()

    def new(self, *extra):
        return self.machine.run("new", "command", *extra)

    def test_creates_a_valid_unfinished_command(self):
        for lang, writes in (("bash", "yes"), ("bash", "no"), ("python", "yes"), ("python", "no")):
            name = f"made-{lang}-{writes}"
            result = self.new(name, "--summary", "Make a thing", "--writes", writes, "--risk", "low", "--lang", lang)
            self.assertEqual(result.returncode, 0, result.stderr)
            info = json.loads(self.machine.run("help", name, "--json").stdout)
            self.assertTrue(info["valid"], info["problems"])
            self.assertTrue(info["unfinished"])
            self.assertEqual(info["writes"], writes == "yes")
            text = (self.machine.commands / name).read_text()
            self.assertEqual("--dry-run" in text, writes == "yes")
            self.assertNotIn("{{", text)
            run = self.machine.run(name)
            self.assertEqual(run.returncode, 1)
            self.assertIn("not implemented yet", run.stderr)

    def test_unfinished_command_fails_check(self):
        self.new("made", "--summary", "Make a thing", "--writes", "no", "--risk", "low")
        self.assertEqual(self.machine.run("help", "--check").returncode, 1)

    def test_dry_run_writes_nothing(self):
        result = self.new("made", "--summary", "Make a thing", "--writes", "yes", "--risk", "low", "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Would create", result.stdout)
        self.assertFalse((self.machine.commands / "made").exists())

    def test_required_options_have_no_defaults(self):
        result = self.new("made", "--summary", "Make a thing", "--writes", "yes")
        self.assertEqual(result.returncode, 2)
        self.assertIn("--risk", result.stderr)

    def test_rejects_bad_name_and_summary(self):
        self.assertEqual(self.new("Bad", "--summary", "Make", "--writes", "no", "--risk", "low").returncode, 2)
        self.assertEqual(self.new("made", "--summary", "make it.", "--writes", "no", "--risk", "low").returncode, 2)

    def test_refuses_existing_name(self):
        result = self.new("help", "--summary", "Make a thing", "--writes", "no", "--risk", "low")
        self.assertEqual(result.returncode, 3)
        self.assertIn("already exists", result.stderr)

    def test_refuses_without_machine_repository(self):
        self.machine.etc.joinpath("commands").rmdir()
        self.machine.etc.rmdir()
        result = self.new("made", "--summary", "Make a thing", "--writes", "no", "--risk", "low")
        self.assertEqual(result.returncode, 3)
        self.assertIn("does not exist yet", result.stderr)


if __name__ == "__main__":
    unittest.main()
