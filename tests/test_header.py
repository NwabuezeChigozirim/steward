import unittest

from helpers import VALID_HEADER, Machine

from steward import commands as cmds


class HeaderTest(unittest.TestCase):
    def setUp(self):
        self.machine = Machine()

    def tearDown(self):
        self.machine.close()

    def load(self, name, content=None, executable=True):
        return cmds.load(self.machine.add(name, content, executable), "machine")

    def assertProblem(self, command, fragment):
        self.assertTrue(any(fragment in p for p in command.problems),
                        f"expected a problem containing {fragment!r}, got {command.problems}")

    def test_valid_header(self):
        command = self.load("show-thing")
        self.assertEqual(command.problems, [])
        self.assertEqual(command.summary, "Show something useful")
        self.assertFalse(command.writes)
        self.assertEqual(command.risk, "low")
        self.assertEqual(command.description, ["Usage: steward show-thing"])

    def test_missing_field(self):
        content = VALID_HEADER.format(name="x-y").replace("# @risk     low\n", "")
        self.assertProblem(self.load("x-y", content), "missing @risk")

    def test_unknown_field(self):
        content = VALID_HEADER.format(name="x-y").replace("# @risk     low\n", "# @risk     low\n# @owner    me\n")
        self.assertProblem(self.load("x-y", content), "unknown header field @owner")

    def test_duplicate_field(self):
        content = VALID_HEADER.format(name="x-y").replace("# @risk     low\n", "# @risk     low\n# @risk     high\n")
        self.assertProblem(self.load("x-y", content), "@risk appears twice")

    def test_name_must_match_file(self):
        self.assertProblem(self.load("x-y", VALID_HEADER.format(name="other")), "file is named 'x-y'")

    def test_bad_name(self):
        self.assertProblem(self.load("Bad_Name", VALID_HEADER.format(name="Bad_Name")), "lowercase words")

    def test_extension_rejected(self):
        self.assertProblem(self.load("tool.sh", VALID_HEADER.format(name="tool.sh")), "no extension")

    def test_bad_risk(self):
        content = VALID_HEADER.format(name="x-y").replace("@risk     low", "@risk     extreme")
        self.assertProblem(self.load("x-y", content), "@risk must be one of")

    def test_bad_writes(self):
        content = VALID_HEADER.format(name="x-y").replace("@writes   no", "@writes   maybe")
        self.assertProblem(self.load("x-y", content), "@writes must be yes or no")

    def test_summary_rules(self):
        for summary, fragment in (("show it", "capital letter"), ("Show it.", "full stop"),
                                  ("S" + "x" * 90, "longer than")):
            content = VALID_HEADER.format(name="x-y").replace("Show something useful", summary)
            self.assertProblem(self.load("x-y", content), fragment)

    def test_usage_line_required(self):
        content = VALID_HEADER.format(name="x-y").replace("# Usage: steward x-y", "# Does a thing")
        self.assertProblem(self.load("x-y", content), "Usage:")

    def test_fields_must_follow_shebang(self):
        content = VALID_HEADER.format(name="x-y").replace("#!/usr/bin/env bash\n", "#!/usr/bin/env bash\n# note\n")
        self.assertProblem(self.load("x-y", content), "must start on the line after")

    def test_shebang_required(self):
        content = VALID_HEADER.format(name="x-y").replace("#!/usr/bin/env bash\n", "")
        self.assertProblem(self.load("x-y", content), "#! interpreter line")

    def test_not_executable(self):
        self.assertProblem(self.load("x-y", executable=False), "not executable")

    def test_bad_needs(self):
        content = VALID_HEADER.format(name="x-y").replace("# @risk     low\n", "# @risk     low\n# @needs    Coolify\n")
        self.assertProblem(self.load("x-y", content), "not a valid capability name")

    def test_template_placeholder_marks_unfinished(self):
        content = VALID_HEADER.format(name="x-y").replace(
            "# Usage: steward x-y\n", "# Usage: steward x-y\n#\n# Replace this paragraph: what it does.\n")
        command = self.load("x-y", content)
        self.assertTrue(command.valid)
        self.assertTrue(command.unfinished)


class ResolveTest(unittest.TestCase):
    def test_two_word_form_wins(self):
        by_name = {"tool": [], "tool-add": []}
        self.assertEqual(cmds.resolve(["tool", "add", "x"], by_name), ("tool-add", ["x"]))
        self.assertEqual(cmds.resolve(["tool", "list"], by_name), ("tool", ["list"]))
        self.assertEqual(cmds.resolve(["nothing"], by_name), (None, ["nothing"]))


if __name__ == "__main__":
    unittest.main()
