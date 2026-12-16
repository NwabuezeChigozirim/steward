"""The capability contract, the two homes, and steward capability new|check|enable."""

import json
import os
import stat
import unittest
from pathlib import Path

from helpers import ROOT, Machine

from steward import agents, contract, paths, render


class ContractTest(unittest.TestCase):
    def setUp(self):
        self.machine = Machine()
        self.saved = {key: os.environ.get(key) for key in ("STEWARD_ETC", "STEWARD_HOME", "STEWARD_ADMIN_HOME")}
        self.framework = Path(self.machine.etc.parent) / "framework"
        (self.framework / "catalog").mkdir(parents=True)
        os.environ["STEWARD_ETC"] = str(self.machine.etc)
        os.environ["STEWARD_HOME"] = str(self.framework)
        os.environ["STEWARD_ADMIN_HOME"] = str(self.machine.home)

    def tearDown(self):
        for key, value in self.saved.items():
            os.environ.pop(key, None) if value is None else os.environ.__setitem__(key, value)
        self.machine.close()

    def test_new_check_and_enable_do_not_copy(self):
        (self.machine.etc / "machine.json").write_text(json.dumps(
            {"name": "t", "capabilities": []}))
        created = self.machine.run("capability", "new", "sample-widget", "--machine")
        self.assertEqual(created.returncode, 0, created.stderr)
        folder = self.machine.etc / "capabilities" / "sample-widget"
        self.assertTrue((folder / "skills" / "sample-widget" / "SKILL.md").is_file())
        self.assertTrue((folder / "commands" / "sample-widget").stat().st_mode & stat.S_IXUSR)
        self.assertTrue((folder / "agents" / "sample-widget.md").is_file())
        self.assertEqual(contract.folder_problems(folder), [])
        checked = self.machine.run("capability", "check", "sample-widget")
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        enabled = self.machine.run("capability", "enable", "sample-widget")
        self.assertEqual(enabled.returncode, 0, enabled.stderr)
        self.assertIn("sample-widget", json.loads((self.machine.etc / "machine.json").read_text())["capabilities"])
        self.assertFalse((self.framework / "catalog" / "sample-widget").exists())
        self.assertEqual(paths.capability_root("sample-widget"), folder)

    def test_a_failed_install_leaves_the_capability_off(self):
        (self.machine.etc / "machine.json").write_text('{"name": "t", "capabilities": []}')
        self.assertEqual(self.machine.run("capability", "new", "sample-widget", "--machine").returncode, 0)
        install = self.machine.etc / "capabilities" / "sample-widget" / "install"
        seen = self.machine.home / "listed-during-install"
        listed = f"cp {self.machine.etc / 'machine.json'} {seen}"
        listed_now = lambda: json.loads((self.machine.etc / "machine.json").read_text())["capabilities"]
        for code, wanted in ((1, []), (0, ["sample-widget"])):
            install.write_text(f"#!/bin/sh\n{listed}\nexit {code}\n")
            install.chmod(0o755)
            result = self.machine.run("capability", "enable", "sample-widget", "--no-refresh")
            self.assertEqual(result.returncode == 0, code == 0, result.stdout + result.stderr)
            self.assertEqual(listed_now(), wanted)
            self.assertIn("sample-widget", seen.read_text(), "its own command must work while it installs")
        recorded = json.loads((self.machine.state / "capabilities.json").read_text())
        self.assertIn("sample-widget", json.dumps(recorded))

    def test_same_name_in_both_places_is_an_error(self):
        catalog = self.framework / "catalog" / "shared"
        machine = self.machine.etc / "capabilities" / "shared"
        for folder in (catalog, machine):
            folder.mkdir(parents=True)
            (folder / "capability.json").write_text(json.dumps(
                {"name": "shared", "summary": "Shared", "requires": [], "settings": []}))
        self.assertEqual(paths.capability_conflicts(), ["shared"])
        live = self.machine.etc / "capabilities" / "health"
        live.mkdir(parents=True)
        (live / "capability.json").write_text(json.dumps(
            {"name": "health", "summary": "Shared", "requires": [], "settings": []}))
        result = self.machine.run("capability", "check", "health", extra_env={"STEWARD_HOME": str(ROOT)})
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("both the catalog and the machine repository", result.stdout)

    def test_catalog_capability_is_found_when_enabled(self):
        source = ROOT / "catalog" / "health"
        self.assertTrue((source / "capability.json").is_file())
        (self.machine.etc / "machine.json").write_text(json.dumps(
            {"name": "t", "capabilities": ["health"]}))
        # Point the framework at this checkout so the real catalog is visible.
        os.environ["STEWARD_HOME"] = str(ROOT)
        self.assertEqual(paths.capability_root("health"), source)
        self.assertIn("health", [name for name, _path in paths.enabled_capability_dirs()])

    def test_new_capability_is_rendered_for_every_harness(self):
        os.environ["STEWARD_HOME"] = str(ROOT)
        (self.machine.etc / "machine.json").write_text(json.dumps({"name": "t", "capabilities": []}))
        (self.machine.etc / "agents.json").write_text(json.dumps({
            "agents": ["claude-code", "codex", "cursor"],
            "skills": ["operator-decisions", "steward", "todo"],
            "review_agent": "claude-code", "mcp": {}}))
        created = self.machine.run("capability", "new", "sample-widget", "--machine",
                                   extra_env={"STEWARD_HOME": str(ROOT)})
        self.assertEqual(created.returncode, 0, created.stderr)
        enabled = self.machine.run("capability", "enable", "sample-widget", extra_env={"STEWARD_HOME": str(ROOT)})
        self.assertEqual(enabled.returncode, 0, enabled.stderr)
        _context, artifacts = render.render_all(agents.load())
        staged = {item.staged: item.content for item in artifacts}
        for harness in ("claude-code", "codex", "cursor"):
            base = f"plugins/{harness}/steward"
            self.assertIn(f"{base}/skills/sample-widget/SKILL.md", staged)
            self.assertIn(f"{base}/agents/sample-widget.md", staged)
        self.assertIn("plugins/claude-code/steward/commands/sample-widget.md", staged)
        self.assertIn("plugins/cursor/steward/commands/sample-widget.md", staged)
        self.assertIn("plugins/codex/steward/skills/sample-widget-command/SKILL.md", staged)
        manifest = json.loads(staged["plugins/claude-code/steward/.claude-plugin/plugin.json"])
        self.assertEqual(manifest["license"], "MIT")
        self.assertGreaterEqual(len(staged["plugins/claude-code/steward/README.md"].split()), 40)


if __name__ == "__main__":
    unittest.main()
