"""The policy lists every capability, and rules left out of it are shown before the capability is first used (D123)."""

import json
import os
import subprocess
import unittest

from helpers import ROOT, Machine

from steward import agents, contract, render, rules

HOOK = ROOT / "bin" / "steward-hook"


def everything() -> list[str]:
    return sorted(p.parent.name for p in (ROOT / "catalog").glob("*/capability.json"))


class RulesCase(unittest.TestCase):
    capabilities = everything()

    def setUp(self):
        self.machine = Machine()
        self.env = {"STEWARD_ETC": str(self.machine.etc), "STEWARD_STATE": str(self.machine.state),
                    "STEWARD_ADMIN_HOME": str(self.machine.home), "STEWARD_WORKSPACES": str(self.machine.workspaces)}
        self.saved = {key: os.environ.get(key) for key in self.env}
        os.environ.update(self.env)
        (self.machine.etc / "machine.json").write_text(json.dumps({"name": "t", "capabilities": self.capabilities}))
        (self.machine.etc / "agents.json").write_text(json.dumps({
            "agents": ["claude-code"], "skills": ["steward"], "review_agent": "claude-code",
            "mcp": {"coolify": {"url": "http://127.0.0.1:8000/mcp", "secret_env": {"COOLIFY_TOKEN": "t.token"}}}}))

    def tearDown(self):
        for key, value in self.saved.items():
            os.environ.pop(key, None) if value is None else os.environ.__setitem__(key, value)
        self.machine.close()


class PolicyTest(RulesCase):
    def test_nothing_is_left_out(self):
        """Every capability, command, MCP server and everyday tool is named, and all rules are there or pointed to."""
        config = agents.load()
        text = render.build_context(config).policy_text
        for name in self.capabilities:
            root = ROOT / "catalog" / name
            line = next((row for row in text.splitlines() if row.startswith(f"- **{name}**")), "")
            self.assertTrue(line, f"{name} is not listed")
            for command in rules.command_names(name, root):
                self.assertIn(f"`steward {command}`", line)
            if rules.on_demand(root):
                self.assertIn(f"Read first: `steward help {name}`", line)
                self.assertNotIn(rules.text(root), text)
            else:
                self.assertIn(rules.text(root), text)
        for server in config.mcp:
            self.assertIn(f"MCP `{server.name}`", text)
        for command in rules.toolbox_commands():
            self.assertIn(f"`{command}`", text)

    def test_help_prints_the_rules_and_the_commands(self):
        for name in self.capabilities:
            root = ROOT / "catalog" / name
            result = self.machine.run("help", name, extra_env=self.env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(rules.text(root), result.stdout)
            for command in rules.command_names(name, root):
                self.assertIn(f"steward {command}: ", result.stdout)

    def test_on_demand_rules_need_something_the_hook_can_see(self):
        root = self.machine.etc / "capabilities" / "bare"
        root.mkdir(parents=True)
        (root / "capability.json").write_text(json.dumps({"name": "bare", "summary": "Bare", "rules": "on-demand"}))
        problems = "; ".join(contract.folder_problems(root))
        self.assertIn("need 'when'", problems)
        self.assertIn("need a command or an MCP server", problems)


class FirstUseTest(RulesCase):
    def before(self, command="", session="s", agent="claude-code", tool="Bash", **more):
        payload = {"tool_name": tool, "tool_input": {"command": command} if command else {}, "session_id": session,
                   "cwd": "/srv", **more}
        return subprocess.run([str(HOOK), "--agent", agent, "before-tool"], input=json.dumps(payload),
                              capture_output=True, text=True, timeout=30, env=dict(os.environ))

    def test_the_first_use_shows_the_rules_and_the_second_goes_through(self):
        for agent in ("claude-code", "codex", "cursor", "grok"):
            first = self.before("cd /srv && steward phone status", agent=agent)
            self.assertEqual(first.returncode, 2, agent)
            self.assertIn(rules.text(ROOT / "catalog" / "phone"), first.stderr)
            self.assertEqual(self.before("steward phone ui", agent=agent).returncode, 0, agent)
            self.assertEqual(self.before("steward app list", agent=agent).returncode, 2, agent)
        self.assertFalse((self.machine.state / "events").exists(), "showing rules is not a mistake to log")

    def test_reading_them_first_is_enough(self):
        self.assertEqual(self.before("steward help coolify").returncode, 0)
        self.assertEqual(self.before("steward app list").returncode, 0)

    def test_tools_count_as_use(self):
        self.assertIn("## Coolify", self.before(tool="mcp__plugin_steward_coolify__list_apps").stderr)
        self.assertEqual(self.before(tool="mcp__coolify__list_apps").returncode, 0)
        self.assertIn("## Reverse engineering", self.before(tool="mcp__plugin_steward_rea__open").stderr)
        self.assertEqual(self.before("rea doctor").returncode, 0)

    def test_other_work_is_never_held(self):
        for command in ("ls", "steward status", "steward phone --help", "echo steward phone", "steward backup status",
                        "docker ps", "grep -r 'steward app' ."):
            result = self.before(command)
            self.assertEqual((command, result.returncode, result.stderr), (command, 0, ""))
        # Without a session nothing remembers that they were shown, so nothing is held.
        self.assertEqual(self.before("steward phone status", session="").returncode, 0)

    def test_a_subagent_and_a_compacted_session_see_them_again(self):
        self.before("steward phone status")
        self.assertEqual(self.before("steward phone status", agent_id="sub").returncode, 2)
        self.assertEqual(self.before("steward phone status", agent_id="sub").returncode, 0)
        subprocess.run([str(HOOK), "--agent", "claude-code", "session-start"], capture_output=True, text=True,
                       input=json.dumps({"session_id": "s", "source": "compact"}), env=dict(os.environ), timeout=30)
        self.assertEqual(self.before("steward phone status").returncode, 2)


if __name__ == "__main__":
    unittest.main()
