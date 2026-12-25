import json
import os
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from helpers import ROOT, Machine

from steward import agents, render
from steward.config import ConfigError


class EnvironmentCase(unittest.TestCase):
    """Points the library at a temporary machine repository and home."""

    def setUp(self):
        self.machine = Machine()
        self.saved = {k: os.environ.get(k) for k in ("STEWARD_ETC", "STEWARD_ADMIN_HOME", "STEWARD_HOME")}
        os.environ["STEWARD_ETC"] = str(self.machine.etc)
        os.environ["STEWARD_ADMIN_HOME"] = str(self.machine.home)
        os.environ.pop("STEWARD_HOME", None)

    def tearDown(self):
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.machine.close()

    def agents_json(self, data):
        (self.machine.etc / "agents.json").write_text(json.dumps(data))


class AgentsConfigTest(EnvironmentCase):
    GOOD = {"agents": ["claude-code", "codex"], "skills": ["steward", "todo"], "review_agent": "codex",
            "mcp": {"rea": {"command": "/usr/local/bin/rea"},
                    "host-api": {"command": "/usr/local/bin/x", "args": ["--stdio"],
                                 "secret_env": {"API_TOKEN": "host-api.token"}}}}

    def test_default_without_file_wires_only_what_is_installed(self):
        with mock.patch("steward.agents.shutil.which", return_value=None):
            self.assertEqual(agents.detected(), [])
            config = agents.load()
        self.assertEqual(config.agents, [])
        self.assertEqual(config.review_agent, "")
        self.assertIn("no agents.json", config.source)
        (self.machine.home / ".codex").mkdir()
        with mock.patch("steward.agents.shutil.which",
                        side_effect=lambda name, path=None: "/usr/bin/cursor" if name == "cursor" else None):
            self.assertEqual(agents.detected(), ["codex", "cursor"])
            self.assertEqual(agents.load().review_agent, "codex")
        (self.machine.home / ".claude").mkdir()
        with mock.patch("steward.agents.shutil.which", return_value=None):
            self.assertEqual(agents.load().review_agent, "claude-code")
            self.assertEqual(agents.load().agents, ["claude-code", "codex"])

    def test_installed_harness_that_is_not_wired_fails(self):
        (self.machine.home / ".claude").mkdir()
        self.agents_json({"agents": ["codex"], "skills": ["steward", "todo"], "review_agent": "codex", "mcp": {}})
        result = self.machine.run("doctor", "agent-wiring")
        self.assertEqual(result.returncode, 1)
        self.assertIn("claude-code", result.stdout)
        self.assertIn("not wired", result.stdout)

    def test_signed_in_harness_that_is_not_wired_fails(self):
        folder = self.machine.home / ".local" / "bin"
        folder.mkdir(parents=True, exist_ok=True)
        claude = folder / "claude"
        claude.write_text("#!/bin/sh\nprintf '%s\\n' 'logged in'\nexit 0\n", encoding="utf-8")
        claude.chmod(0o755)
        self.agents_json({"agents": ["codex"], "skills": ["steward", "todo"], "review_agent": "codex", "mcp": {}})
        self.assertFalse((self.machine.home / ".claude").exists())
        self.assertTrue(agents.signed_in("claude-code"))
        result = self.machine.run("doctor", "agent-wiring")
        self.assertEqual(result.returncode, 1)
        self.assertIn("claude-code", result.stdout)
        self.assertIn("not wired", result.stdout)

    def test_valid_file(self):
        self.agents_json(self.GOOD)
        config = agents.load()
        self.assertEqual([s.name for s in config.mcp], ["host-api", "rea"])
        self.assertEqual(config.mcp[0].secret_env, {"API_TOKEN": "host-api.token"})

    def test_rejections(self):
        cases = [
            ({"agents": ["claude-code", "vim"]}, "unknown names: vim"),
            ({"agents": ["codex", "codex"]}, "twice"),
            ({"skills": ["nope"]}, "unknown names: nope"),
            ({"review_agent": "cursor"}, "review_agent"),
            ({"mcp": {"rea": {"command": "rea"}}}, "absolute path"),
            ({"mcp": {"rea": {"command": "/x", "env": {}}}}, "unknown keys: env"),
            ({"mcp": {"rea": {"command": "/x", "secret_env": {"lower": "a"}}}}, "secret_env"),
            ({"mcp": {"rea": {"command": "/x", "secret_env": {"TOKEN": "../a"}}}}, "secret_env"),
            ({"extra": 1}, "unknown keys: extra"),
        ]
        for change, fragment in cases:
            self.agents_json({**self.GOOD, **change})
            with self.assertRaisesRegex(ConfigError, fragment, msg=str(change)):
                agents.load()
        self.agents_json({k: v for k, v in self.GOOD.items() if k != "mcp"})
        with self.assertRaisesRegex(ConfigError, "missing keys: mcp"):
            agents.load()


class RenderTest(EnvironmentCase):
    def setUp(self):
        super().setUp()
        self.agents_json({"agents": ["claude-code", "codex", "cursor"],
                          "skills": ["operator-decisions", "steward", "todo"],
                          "review_agent": "claude-code", "mcp": {}})

    def render(self):
        return render.render_all(agents.load())

    def by_target(self, artifacts):
        return {a.target: a for a in artifacts if a.target}

    def test_enforcement_targets(self):
        context, artifacts = self.render()
        targets = self.by_target(artifacts)
        home = str(self.machine.home)
        self.assertEqual(sorted(targets), sorted([
            "/var/lib/steward/AGENTS.md", "/etc/claude-code/CLAUDE.md",
            "/etc/claude-code/managed-settings.d/50-steward.json", f"{home}/.codex/AGENTS.md",
            "/etc/codex/requirements.toml", "/AGENTS.md",
            f"{home}/.cursor/rules/00-steward.mdc", "/etc/cursor/hooks.json"]))
        policy = (ROOT / "core" / "policy.md").read_text()
        self.assertEqual(targets["/var/lib/steward/AGENTS.md"].content, policy)
        self.assertIn(policy, targets[f"{home}/.cursor/rules/00-steward.mdc"].content)
        self.assertEqual(targets["/etc/claude-code/CLAUDE.md"].content, "@/var/lib/steward/AGENTS.md\n")
        self.assertEqual(targets["/AGENTS.md"].link, "/var/lib/steward/AGENTS.md")

    def test_machine_policy_follows_capability_policy(self):
        (self.machine.etc / "machine.json").write_text(json.dumps({"name": "t", "capabilities": ["access"]}))
        folder = self.machine.etc / "rules" / "policy"
        folder.mkdir(parents=True)
        (folder / "b-later.md").write_text("## Later rule\n- second\n")
        (folder / "a-first.md").write_text("## First rule\n- earlier\n")
        text = self.by_target(self.render()[1])["/var/lib/steward/AGENTS.md"].content
        access = (ROOT / "catalog" / "access" / "policy.md").read_text().strip()
        self.assertIn(access, text)
        self.assertLess(text.index("## What this machine can do"), text.index(access))
        self.assertLess(text.index(access), text.index("## First rule"))
        self.assertLess(text.index("## First rule"), text.index("## Later rule"))
        self.assertIn("earlier", text)
        self.assertIn("second", text)

    def test_hook_shapes(self):
        context, artifacts = self.render()
        targets = self.by_target(artifacts)
        claude = json.loads(targets["/etc/claude-code/managed-settings.d/50-steward.json"].content)["hooks"]
        self.assertEqual(claude["PreToolUse"][0]["matcher"], "*")
        self.assertTrue(claude["PreToolUse"][0]["hooks"][0]["command"].endswith("hook --agent claude-code before-tool"))
        self.assertNotIn("matcher", claude["SessionStart"][0])
        self.assertTrue(claude["Stop"][0]["hooks"][0]["command"].endswith("hook --agent claude-code stop"))
        codex = tomllib.loads(targets["/etc/codex/requirements.toml"].content)
        self.assertEqual(codex["features"], {"hooks": True})
        self.assertEqual(set(codex["hooks"]), {"SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "SessionEnd"})
        self.assertEqual(codex["hooks"]["PreToolUse"][0]["matcher"], ".*")
        self.assertTrue(codex["hooks"]["PreToolUse"][0]["hooks"][0]["command"].endswith("hook --agent codex before-tool"))
        cursor = json.loads(targets["/etc/cursor/hooks.json"].content)
        self.assertEqual(cursor["version"], 1)
        self.assertTrue(cursor["hooks"]["preToolUse"][0]["command"].endswith("hook --agent cursor before-tool"))

    def test_plugins(self):
        _, artifacts = self.render()
        staged = {a.staged for a in artifacts}
        for skill in ("steward", "todo", "operator-decisions"):
            for plugin in ("plugins/claude-code/steward", "plugins/codex/steward", "plugins/cursor/steward"):
                self.assertIn(f"{plugin}/skills/{skill}/SKILL.md", staged)
        for command in ("todo", "doctor", "status"):
            self.assertIn(f"plugins/claude-code/steward/commands/{command}.md", staged)
            self.assertIn(f"plugins/cursor/steward/commands/{command}.md", staged)
        codex_skills = sorted(s.split("/")[4] for s in staged if s.startswith("plugins/codex/steward/skills/")
                              and s.endswith("/SKILL.md"))
        self.assertEqual(codex_skills, ["doctor", "operator-decisions", "status", "steward", "todo"])
        by_path = {a.staged: a.content for a in artifacts}
        self.assertIn("name: todo", by_path["plugins/claude-code/steward/commands/todo.md"])
        self.assertIn("name: todo", by_path["plugins/cursor/steward/commands/todo.md"])
        self.assertGreaterEqual(len(by_path["plugins/claude-code/steward/README.md"].split()), 40)
        self.assertGreaterEqual(len(by_path["plugins/cursor/steward/README.md"].split()), 40)
        overlay = json.loads(by_path["plugins/codex/steward/.codex-plugin/plugin.json"])
        self.assertEqual(overlay["name"], "steward")
        self.assertEqual(overlay["skills"], "./skills/")
        self.assertEqual(overlay["license"], "MIT")
        self.assertLessEqual(len(overlay["interface"]["defaultPrompt"]), 3)

    def test_mcp_uses_launcher_and_never_secret_values(self):
        self.agents_json({**AgentsConfigTest.GOOD, "agents": ["claude-code", "codex", "cursor"]})
        _, artifacts = self.render()
        mcp_files = [a for a in artifacts if a.staged.endswith(("mcp.json", ".mcp.json"))]
        self.assertEqual(len(mcp_files), 3)
        for artifact in mcp_files:
            servers = json.loads(artifact.content)["mcpServers"]
            self.assertEqual(servers["host-api"]["args"], ["mcp-run", "host-api"])
            self.assertNotIn("API_TOKEN", artifact.content)
            self.assertNotIn("host-api.token", artifact.content)

    def test_validation_catches_broken_files(self):
        _, artifacts = self.render()
        for artifact in artifacts:
            if artifact.staged == "plugins/cursor/steward/skills/todo/SKILL.md":
                artifact.content = artifact.content.replace("name: todo", "name: other")
            if artifact.staged == "enforcement/codex/etc/codex/requirements.toml":
                artifact.content = "[features\nhooks = true"
        with tempfile.TemporaryDirectory() as scratch:
            render.write_tree(artifacts, Path(scratch))
            problems, _ = render.validate(Path(scratch), artifacts)
        subjects = {s for s, _ in problems}
        self.assertIn("plugins/cursor/steward/skills/todo/SKILL.md", subjects)
        self.assertIn("enforcement/codex/etc/codex/requirements.toml", subjects)

    def test_core_skills_are_portable(self):
        _, artifacts = self.render()
        with tempfile.TemporaryDirectory() as scratch:
            render.write_tree(artifacts, Path(scratch))
            problems, notes = render.validate(Path(scratch), artifacts)
        self.assertEqual(problems, [])
        self.assertTrue(any("no plugin validator" in n for n in notes))



class GrokRenderTest(EnvironmentCase):
    def setUp(self):
        super().setUp()
        self.agents_json({"agents": ["claude-code", "grok"], "skills": ["operator-decisions", "steward", "todo"],
                          "review_agent": "claude-code",
                          "mcp": {"rea": {"command": "/usr/local/bin/rea"},
                                  "web": {"url": "http://127.0.0.1:8000/mcp",
                                          "secret_env": {"WEB_TOKEN": "web.token"}}}})

    def test_everything_enforced_from_one_root_owned_file(self):
        _, artifacts = render.render_all(agents.load())
        targets = {a.target: a for a in artifacts if a.target and a.agent == "grok"}
        self.assertEqual(sorted(targets), ["/etc/grok/requirements.toml", "/etc/grok/rules/00-steward.md"])
        self.assertEqual(targets["/etc/grok/rules/00-steward.md"].link, "/var/lib/steward/AGENTS.md")
        data = tomllib.loads(targets["/etc/grok/requirements.toml"].content)
        self.assertEqual(data["paths"]["extra_rule_dirs"], ["/etc/grok/rules"])
        self.assertEqual(data["plugins"]["paths"], ["/var/lib/steward/plugins/grok/steward"])
        self.assertEqual(set(data["hooks"]), {"SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse",
                                              "PostToolUseFailure", "SessionEnd"})
        handler = data["hooks"]["PreToolUse"][0]["hooks"][0]
        self.assertEqual(handler["type"], "command")
        self.assertTrue(handler["command"].endswith("steward-hook --agent grok before-tool"))

    def test_plugin_and_mcp_never_hold_secrets(self):
        _, artifacts = render.render_all(agents.load())
        by_path = {a.staged: a.content for a in artifacts}
        for skill in ("steward", "todo", "operator-decisions"):
            self.assertIn(f"plugins/grok/steward/skills/{skill}/SKILL.md", by_path)
        self.assertIn("name: todo", by_path["plugins/grok/steward/commands/todo.md"])
        servers = json.loads(by_path["plugins/grok/steward/.mcp.json"])["mcpServers"]
        self.assertEqual(servers["rea"]["args"], ["mcp-run", "rea"])
        self.assertTrue(servers["web"]["headersHelper"].endswith("steward mcp-headers web"))
        self.assertNotIn("WEB_TOKEN", by_path["plugins/grok/steward/.mcp.json"])
        self.assertNotIn("web.token", by_path["plugins/grok/steward/.mcp.json"])

    def test_validation_passes_and_catches_unparsable_requirements(self):
        _, artifacts = render.render_all(agents.load())
        with tempfile.TemporaryDirectory() as scratch:
            render.write_tree(artifacts, Path(scratch))
            problems, _ = render.validate(Path(scratch), artifacts)
        self.assertEqual([p for p in problems if "grok" in p[0]], [])
        for artifact in artifacts:
            if artifact.staged == "enforcement/grok/etc/grok/requirements.toml":
                artifact.content = "[paths\nextra_rule_dirs = 1"
        with tempfile.TemporaryDirectory() as scratch:
            render.write_tree(artifacts, Path(scratch))
            problems, _ = render.validate(Path(scratch), artifacts)
        self.assertIn("enforcement/grok/etc/grok/requirements.toml", {s for s, _ in problems})


class ApplyCommandTest(unittest.TestCase):
    def setUp(self):
        self.machine = Machine()
        (self.machine.etc / "agents.json").write_text(json.dumps({
            "agents": ["claude-code", "codex", "cursor"],
            "skills": ["operator-decisions", "steward", "todo"],
            "review_agent": "claude-code", "mcp": {}}))

    def tearDown(self):
        self.machine.close()

    def test_needs_a_mode_and_approval_to_install(self):
        result = self.machine.run("apply")
        self.assertEqual(result.returncode, 2)
        self.assertIn("--install", result.stderr)
        refused = self.machine.run("apply", "--install")
        self.assertEqual(refused.returncode, 3)
        self.assertIn("--operator-approved", refused.stderr)

    def test_install_writes_layers_backs_up_and_then_matches(self):
        import json
        root = self.machine.home.parent / "root-fs"
        env = {"STEWARD_INSTALL_ROOT": str(root)}
        old = root / "etc" / "claude-code" / "CLAUDE.md"
        old.parent.mkdir(parents=True)
        old.write_text("old policy\n")
        settings = root / str(self.machine.home).lstrip("/") / ".claude" / "settings.json"
        settings.parent.mkdir(parents=True)
        settings.write_text(json.dumps({"model": "keep-me"}))
        result = self.machine.run("apply", "--install", "--operator-approved", "test", extra_env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((root / "etc" / "claude-code" / "managed-settings.d" / "50-steward.json").is_file())
        self.assertTrue((root / "etc" / "codex" / "requirements.toml").is_file())
        self.assertTrue((root / "etc" / "cursor" / "hooks.json").is_file())
        self.assertNotEqual(old.read_text(), "old policy\n")
        backups = list(self.machine.backups.rglob("CLAUDE.md"))
        self.assertEqual([b.read_text() for b in backups], ["old policy\n"])
        data = json.loads(settings.read_text())
        self.assertEqual(data["model"], "keep-me")
        self.assertTrue(data["enabledPlugins"]["steward@steward-local"])
        home = root / str(self.machine.home).lstrip("/")
        self.assertTrue((home / ".codex" / "plugins" / "cache" / "steward-local" / "steward" / "plugin.json").is_file())
        self.assertTrue((home / ".cursor" / "plugins" / "local" / "steward").is_dir())
        again = self.machine.run("apply", "--install", "--operator-approved", "test", extra_env=env)
        self.assertNotIn("wrote", again.stdout)

    def test_check_reports_and_keep_writes_tree(self):
        keep = self.machine.home / "staged"
        result = self.machine.run("apply", "--check", "--keep", str(keep), "--json")
        data = json.loads(result.stdout)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(data["validation"], [])
        self.assertTrue((keep / "plugins" / "codex" / "steward" / "plugin.json").is_file())
        self.assertTrue((keep / "enforcement" / "cursor" / "AGENTS.md").is_symlink())
        states = {s["target"]: s["state"] for s in data["enforcement"]}
        self.assertEqual(states[f"{self.machine.home}/.codex/AGENTS.md"], "missing")
        self.assertEqual(self.machine.run("apply", "--check", "--keep", str(keep)).returncode, 3)

    def test_dry_run_passes_when_only_drift(self):
        self.assertEqual(self.machine.run("apply", "--dry-run").returncode, 0)

    def test_invalid_agents_json_fails(self):
        (self.machine.etc / "agents.json").write_text('{"agents": []}')
        result = self.machine.run("apply", "--check")
        self.assertEqual(result.returncode, 1)
        self.assertIn("agents.json", result.stderr)


if __name__ == "__main__":
    unittest.main()
