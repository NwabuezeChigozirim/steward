import json
import unittest

from helpers import Machine

TODAY = {"STEWARD_TODAY": "2026-11-23", "STEWARD_AGENT": "codex"}


class TodoTest(unittest.TestCase):
    def setUp(self):
        self.machine = Machine()
        self.project = self.machine.workspaces / "alpha"
        self.project.mkdir()

    def tearDown(self):
        self.machine.close()

    def todo(self, *args, cwd=None, env=None):
        return self.machine.run("todo", *args, cwd=cwd or self.machine.home, extra_env={**TODAY, **(env or {})})

    def added_id(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.split()[1]

    def files(self, directory):
        return sorted(p.name for p in directory.glob("*.json")) if directory.is_dir() else []

    def test_add_machine_todo(self):
        todo_id = self.added_id(self.todo("add", "Close the ports", "--remind", "+2d", "--note", "from doctor"))
        data = json.loads((self.machine.etc / "todo" / f"{todo_id}.json").read_text())
        self.assertEqual(data["scope"], "machine")
        self.assertEqual(data["remind"], "2026-11-25")
        self.assertEqual(data["added_by"], "codex")
        self.assertEqual(data["notes"], [{"date": "2026-11-23", "text": "from doctor"}])
        self.assertTrue(todo_id.startswith("T-20261123-"))

    def test_scope_from_directory_and_flags(self):
        inside = self.project / "src"
        inside.mkdir()
        self.added_id(self.todo("add", "Write the README", cwd=inside))
        self.assertEqual(len(self.files(self.project / ".steward" / "todo")), 1)
        self.added_id(self.todo("add", "Machine item", "--machine", cwd=inside))
        self.assertEqual(len(self.files(self.machine.etc / "todo")), 1)
        self.added_id(self.todo("add", "Another", "--project", "alpha"))
        self.assertEqual(len(self.files(self.project / ".steward" / "todo")), 2)
        self.assertEqual(self.todo("add", "X", "--project", "missing").returncode, 1)
        self.assertEqual(self.todo("add", "X", "--project", "alpha", "--machine").returncode, 2)

    def test_refusals(self):
        for args, fragment in ((("add", "Old", "--remind", "2026-11-01"), "in the past"),
                               (("add", "Bad date", "--remind", "2026-02-30"), "not a real date"),
                               (("add", " padded"), "start or end with spaces"),
                               (("add", "x" * 121), "longer than 120"),
                               (("add", "two\nlines"), "one line")):
            result = self.todo(*args)
            self.assertEqual(result.returncode, 1, args)
            self.assertIn(fragment, result.stderr, args)
        self.assertIn("not a valid agent name", self.todo("add", "X", env={"STEWARD_AGENT": "Bad Name"}).stderr)

    def test_no_machine_repository(self):
        for child in sorted(self.machine.etc.rglob("*"), reverse=True):
            child.rmdir()
        self.machine.etc.rmdir()
        result = self.todo("add", "Anything")
        self.assertEqual(result.returncode, 1)
        self.assertIn("does not exist", result.stderr)

    def test_dry_run_writes_nothing(self):
        result = self.todo("add", "Maybe", "--dry-run")
        self.assertEqual(result.returncode, 0)
        self.assertIn("Would add", result.stdout)
        self.assertEqual(self.files(self.machine.etc / "todo"), [])

    def test_lifecycle(self):
        todo_id = self.added_id(self.todo("add", "Ship it"))
        self.assertEqual(self.todo("note", todo_id, "halfway").returncode, 0)
        self.assertEqual(self.todo("snooze", todo_id, "2026-12-01").returncode, 0)
        self.assertEqual(self.todo("done", todo_id, "--note", "shipped").returncode, 0)
        again = self.todo("done", todo_id)
        self.assertEqual(again.returncode, 1)
        self.assertIn("already done", again.stderr)
        self.assertIn("reopen it first", self.todo("snooze", todo_id, "+1d").stderr)
        self.assertEqual(self.todo("reopen", todo_id).returncode, 0)
        self.assertEqual(self.todo("drop", todo_id, "--note", "not needed").returncode, 0)
        data = json.loads(self.todo("show", todo_id, "--json").stdout)
        self.assertEqual(data["status"], "dropped")
        self.assertEqual(data["closed"], "2026-11-23")
        self.assertEqual(data["remind"], "2026-12-01")
        self.assertEqual([n["text"] for n in data["notes"]], ["halfway", "shipped", "not needed"])

    def test_unknown_ids(self):
        self.assertIn("not a to-do id", self.todo("show", "nope").stderr)
        self.assertIn("no to-do with id", self.todo("show", "T-20261123-aaaa").stderr)

    def test_list_and_summary(self):
        self.assertEqual(self.todo("summary").stdout, "")
        due = self.added_id(self.todo("add", "Due today", "--remind", "+0d"))
        self.added_id(self.todo("add", "Later", "--remind", "+5d"))
        closed = self.added_id(self.todo("add", "Finished"))
        self.todo("done", closed)
        self.added_id(self.todo("add", "Project item", cwd=self.project))

        self.assertEqual(self.todo("summary").stdout.strip(), "3 open to-dos, 1 due: steward todo list --all")
        machine_list = self.todo("list").stdout
        self.assertIn(f"DUE  {due}", machine_list)
        self.assertNotIn("Project item", machine_list)
        self.assertNotIn("Finished", machine_list)
        self.assertIn("Project item", self.todo("list", "--all").stdout)
        self.assertIn("DONE", self.todo("list", "--closed").stdout)
        listed = json.loads(self.todo("list", "--all", "--json").stdout)
        self.assertEqual(listed[0]["id"], due)
        self.assertEqual(len(listed), 3)


class TodoValidTest(unittest.TestCase):
    def setUp(self):
        self.machine = Machine()
        self.directory = self.machine.etc / "todo"

    def tearDown(self):
        self.machine.close()

    def add(self):
        result = self.machine.run("todo", "add", "Valid one", cwd=self.machine.home, extra_env=TODAY)
        todo_id = result.stdout.split()[1]
        return self.directory / f"{todo_id}.json"

    def doctor(self):
        result = self.machine.run("doctor", "todos-valid", "--json")
        return result.returncode, json.loads(result.stdout)["results"][0]

    def test_valid_files_pass(self):
        self.add()
        self.assertEqual(self.doctor()[1]["status"], "pass")

    def test_hand_edits_are_caught(self):
        cases = {
            "extra key": lambda d: d.update(owner="me"),
            "scope mismatch": lambda d: d.update(scope="project:alpha"),
            "closed while open": lambda d: d.update(closed="2026-11-23"),
            "done without date": lambda d: d.update(status="done"),
            "bad status": lambda d: d.update(status="waiting"),
            "bad note": lambda d: d.update(notes=[{"date": "2026-11-23"}]),
        }
        for label, change in cases.items():
            path = self.add()
            data = json.loads(path.read_text())
            change(data)
            path.write_text(json.dumps(data))
            code, result = self.doctor()
            self.assertEqual((code, result["status"]), (1, "fail"), label)
            path.unlink()

    def test_wrong_file_name_and_stray_files(self):
        path = self.add()
        path.rename(self.directory / "T-20261123-zzzz.json")
        (self.directory / "notes.txt").write_text("x")
        code, result = self.doctor()
        problems = " | ".join(f["problem"] for f in result["findings"])
        self.assertIn("file name must be", problems)
        self.assertIn("only to-do JSON files", problems)
        listing = self.machine.run("todo", "list", cwd=self.machine.home, extra_env=TODAY)
        self.assertEqual(listing.returncode, 1)
        self.assertIn("skipped invalid file", listing.stderr)


if __name__ == "__main__":
    unittest.main()
