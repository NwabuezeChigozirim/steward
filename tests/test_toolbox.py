"""The shared toolbox (D106) and the reverse-engineering capability (D107): recipe, container arguments,
capability-shipped skills with references and MCP servers, and steward re add."""

import hashlib
import json
import os
import subprocess
import unittest
from pathlib import Path

from helpers import ROOT, Machine

from steward import agents, render
from steward import toolbox as tb
from steward.config import ConfigError

BASE = ("# @tool     base 1\n# @purpose  Base\n"
        "FROM example/base@sha256:" + "a" * 64 + "\n")
ENABLED = ["reverse-engineering", "toolbox", "workspaces"]


class Env(unittest.TestCase):
    keys = ("STEWARD_ETC", "STEWARD_HOME", "STEWARD_ADMIN_HOME", "STEWARD_STATE", "STEWARD_WORKSPACES",
            "STEWARD_TOOLS_ROOT", "STEWARD_BIN_DIR")

    def setUp(self):
        self.machine = Machine()
        self.saved = {key: os.environ.get(key) for key in self.keys}
        os.environ.update(STEWARD_ETC=str(self.machine.etc), STEWARD_HOME=str(ROOT),
                          STEWARD_ADMIN_HOME=str(self.machine.home), STEWARD_STATE=str(self.machine.state),
                          STEWARD_WORKSPACES=str(self.machine.workspaces),
                          STEWARD_TOOLS_ROOT=str(self.machine.home / "tools"),
                          STEWARD_BIN_DIR=str(self.machine.home / "bin"))
        (self.machine.etc / "machine.json").write_text(json.dumps({"name": "t", "capabilities": ENABLED}))

    def tearDown(self):
        for key, value in self.saved.items():
            os.environ.pop(key, None) if value is None else os.environ.__setitem__(key, value)
        self.machine.close()

    def fragment(self, name: str, text: str, source: str = "x") -> tb.Fragment:
        path = self.machine.home / name
        path.write_text(text, encoding="utf-8")
        return tb.parse(source, path)


class RecipeTest(Env):
    def test_catalog_recipe_is_valid_and_ordered(self):
        found = tb.fragments()
        self.assertEqual(tb.problems(found), [])
        self.assertEqual(found[0].source, "toolbox")
        self.assertEqual([f.path.name for f in found[1:]], ["ghidra.dockerfile", "jadx.dockerfile", "rea.dockerfile"])
        self.assertEqual(tb.commands(found), {"ghidra-headless": "reverse-engineering",
                                              "apktool": "reverse-engineering", "rea": "reverse-engineering"})
        text = tb.recipe(found)
        self.assertEqual(tb.image(text), tb.image(tb.recipe(tb.fragments())))
        self.assertTrue(text.startswith("# ---- toolbox/base.dockerfile"))

    def test_machine_fragments_come_last(self):
        folder = self.machine.etc / "toolbox"
        folder.mkdir()
        (folder / "ripgrep.dockerfile").write_text("# @tool ripgrep 14\n# @purpose Search\nRUN true\n")
        found = tb.fragments()
        self.assertEqual((found[-1].source, found[-1].path.name), ("machine", "ripgrep.dockerfile"))

    def test_refusals(self):
        unpinned = self.fragment("base", "# @tool b 1\n# @purpose B\nFROM ubuntu:24.04\n")
        self.assertTrue(any("@sha256" in p for p in tb.problems([unpinned])))
        base = self.fragment("good-base", BASE)
        for body, words in (("FROM other\n", "FROM"), ("COPY a b\n", "COPY"), ("USER root\n", "USER"),
                            ("RUN curl -fsSL -o /x https://e.org/x\n", "sha256sum")):
            bad = self.fragment("bad", "# @tool t 1\n# @purpose T\n" + body)
            self.assertTrue(any(words in p for p in tb.problems([base, bad])), body)
        nameless = self.fragment("nameless", "# @tool t\nRUN true\n")
        self.assertTrue(any("version" in p for p in tb.problems([base, nameless])))
        one = self.fragment("one", "# @tool a 1\n# @purpose A\n# @command same\nRUN true\n", "a")
        two = self.fragment("two", "# @tool b 1\n# @purpose B\n# @command same\nRUN true\n", "b")
        self.assertTrue(any("named by both" in p for p in tb.problems([base, one, two])))
        checked = self.fragment("ok", "# @tool t 1\n# @purpose T\n"
                                      "RUN curl -fsSL -o /x https://e.org/x && echo 'h  /x' | sha256sum -c -\n")
        self.assertEqual(tb.problems([base, checked]), [])

    def test_with_counts_a_capability_being_enabled(self):
        (self.machine.etc / "machine.json").write_text(json.dumps({"name": "t", "capabilities": ["toolbox",
                                                                                                  "workspaces"]}))
        self.assertEqual(tb.commands(tb.fragments()), {})
        including = tb.commands(tb.fragments(["reverse-engineering"]))
        self.assertEqual(set(including), {"ghidra-headless", "apktool", "rea"})
        with self.assertRaises(ConfigError):
            tb.fragments(["no-such-capability"])

    def test_installs_run_before_the_command_is_known(self):
        (self.machine.etc / "machine.json").write_text(json.dumps({"name": "t", "capabilities": ["workspaces"]}))
        env = dict(os.environ, PYTHONPATH="")
        for capability in ("toolbox", "reverse-engineering"):
            result = subprocess.run([str(ROOT / "catalog" / capability / "install"), "--dry-run"],
                                    capture_output=True, text=True, env=env, timeout=60)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("steward-toolbox:", result.stdout)
        self.assertIn("rea", result.stdout)

    def test_settings(self):
        self.assertEqual(tb.settings()["network"], "bridge")
        self.machine.config("toolbox", json.dumps({"network": "host"}))
        with self.assertRaises(ConfigError):
            tb.settings()
        self.machine.config("toolbox", json.dumps({"memory_mib": 10}))
        with self.assertRaises(ConfigError):
            tb.settings()


class ContainerTest(Env):
    def args(self, cwd: Path, **kwargs) -> list[str]:
        environ = kwargs.pop("environ", {"TERM": "xterm"})
        return tb.docker_args(["rea", "mcp"], cwd, tb.settings(), "steward-toolbox:abc", 990, 990,
                              environ=environ, **kwargs)

    def test_isolation_and_ceilings(self):
        project = self.machine.workspaces / "demo"
        project.mkdir()
        args = self.args(project)
        joined = " ".join(args)
        for expected in ("--rm", "--init", "--cap-drop ALL", "--security-opt no-new-privileges", "--user 990:990",
                         "--memory 3072m", "--memory-swap 3072m", "--cpus 2.0", "--network bridge", "-i"):
            self.assertIn(expected, joined)
        root = str(self.machine.workspaces.resolve())
        self.assertIn(f"{root}:{root}", args)
        self.assertEqual(args[args.index("-w") + 1], str(project.resolve()))
        self.assertEqual(args[-3:], ["steward-toolbox:abc", "rea", "mcp"])
        volumes = [args[i + 1] for i, value in enumerate(args) if value == "-v"]
        self.assertEqual(len(volumes), 2)
        for forbidden in ("/root", "/var/lib/steward/secrets", "docker.sock"):
            self.assertFalse(any(v.startswith(forbidden) or forbidden in v for v in volumes), forbidden)

    def test_workdir_outside_projects_is_the_root(self):
        args = self.args(self.machine.home)
        self.assertEqual(args[args.index("-w") + 1], str(self.machine.workspaces.resolve()))

    def test_network_and_environment(self):
        args = self.args(self.machine.workspaces, environ={"STEWARD_TOOLBOX_NETWORK": "none",
                                                           "REA_GHIDRA_LANGUAGE_ID": "x86:LE:32:default",
                                                           "GITHUB_TOKEN": "secret"})
        self.assertIn("--network none", " ".join(args))
        self.assertIn("REA_GHIDRA_LANGUAGE_ID", args)
        self.assertNotIn("GITHUB_TOKEN", " ".join(args))
        self.assertNotIn("x86:LE:32:default", args)   # passed by name, never written into the arguments
        with self.assertRaises(ConfigError):
            self.args(self.machine.workspaces, network="host")

    def project(self, name: str, status: str = "active") -> None:
        folder = self.machine.workspaces / name / ".steward"
        folder.mkdir(parents=True)
        (folder / "project.json").write_text(json.dumps({
            "name": name, "purpose": "A test project", "status": status, "owner": "operator",
            "remote_required": False, "remote_why": "a test"}))

    @staticmethod
    def networks(*names: str, running: tuple = ("demo-web-1",), fails: str = ""):
        """A docker that lists these networks and running containers; the subcommand in `fails` exits 1."""
        seen = []

        def runner(argv, **_kwargs):
            seen.append(argv)
            if argv[1] == fails:
                return subprocess.CompletedProcess(argv, 1, "", "permission denied\n")
            listed = names if argv[1] == "network" else running
            return subprocess.CompletedProcess(argv, 0, "\n".join(listed) + "\n", "")
        return runner, seen

    def test_project_network_joins_that_projects_default_network_only(self):
        self.project("demo")
        runner, seen = self.networks("demo_default")
        args = self.args(self.machine.workspaces, network="project:demo", runner=runner)
        self.assertEqual(args[args.index("--network") + 1], "demo_default")
        self.assertIn("label=com.docker.compose.project=demo", seen[0])
        self.assertIn("label=com.docker.compose.network=default", seen[0])
        for expected in ("label=com.docker.compose.project=demo", "network=demo_default", "status=running"):
            self.assertIn(expected, seen[1])

    def test_project_network_is_only_ever_asked_for_by_the_flag(self):
        self.project("demo")
        runner, seen = self.networks("demo_default")
        environ = {"STEWARD_TOOLBOX_NETWORK": "project:demo"}
        with self.assertRaisesRegex(ConfigError, "--network project:demo"):
            self.args(self.machine.workspaces, environ=environ, runner=runner)
        self.assertEqual(seen, [])
        # The flag still wins over whatever the environment holds.
        args = self.args(self.machine.workspaces, network="none", environ=environ, runner=runner)
        self.assertIn("--network none", " ".join(args))
        (self.machine.etc / "config").mkdir(exist_ok=True)
        (self.machine.etc / "config" / "toolbox.json").write_text(json.dumps({"network": "project:demo"}))
        with self.assertRaises(ConfigError):
            tb.settings()

    def test_project_network_refusals(self):
        self.project("demo")
        self.project("old", status="archived")
        (self.machine.workspaces / "loose").mkdir()
        runner, _seen = self.networks("demo_default")
        for value in ("project:loose", "project:missing", "project:old", "project:../demo", "project:",
                      "container:abc", "host", "demo_default"):
            with self.assertRaises(ConfigError, msg=value):
                self.args(self.machine.workspaces, network=value, runner=runner)
        for (runner, _seen), message in (
                (self.networks(), "no Compose stack"),
                (self.networks("a_default", "b_default"), "2 default networks"),
                (self.networks("demo_default", running=()), "no running container on demo_default"),
                (self.networks("demo_default", fails="network"), "could not ask Docker.*permission denied"),
                (self.networks("demo_default", fails="ps"), "could not ask Docker.*permission denied")):
            with self.assertRaisesRegex(ConfigError, message):
                self.args(self.machine.workspaces, network="project:demo", runner=runner)

        def missing(argv, **_kwargs):
            raise FileNotFoundError("docker")

        def slow(argv, **_kwargs):
            raise subprocess.TimeoutExpired(argv, 30)
        for runner in (missing, slow):
            with self.assertRaisesRegex(ConfigError, "could not ask Docker"):
                self.args(self.machine.workspaces, network="project:demo", runner=runner)

    def test_network_choice(self):
        for value in ("bridge", "none", "project:i4smart-v2"):
            self.assertEqual(tb.network_choice(value), value)
        for value in ("host", "project:Demo", "project:a b", "default"):
            with self.assertRaises(ConfigError):
                tb.network_choice(value)

    def test_shim(self):
        text = tb.shim_text("rea")
        self.assertTrue(text.startswith("#!/bin/sh\n"))
        self.assertIn('toolbox exec rea "$@"', text)


class AgentsTest(Env):
    def write_agents(self, mcp: dict) -> None:
        (self.machine.etc / "agents.json").write_text(json.dumps({
            "agents": ["claude-code", "codex", "cursor"], "skills": ["operator-decisions", "steward", "todo"],
            "review_agent": "claude-code", "mcp": mcp}))

    def test_skill_with_references_and_mcp_reach_every_harness(self):
        self.write_agents({})
        config = agents.load()
        self.assertIn("rea", [server.name for server in config.mcp])
        _context, artifacts = render.render_all(config)
        staged = {item.staged: item.content for item in artifacts}
        skill = ROOT / "catalog" / "reverse-engineering" / "skills" / "reverse-engineer-anything"
        for harness in ("claude-code", "codex", "cursor"):
            base = f"plugins/{harness}/steward/skills/reverse-engineer-anything"
            self.assertEqual(staged[f"{base}/SKILL.md"], (skill / "SKILL.md").read_text(encoding="utf-8"))
            for reference in sorted((skill / "references").glob("*.md")):
                self.assertEqual(staged[f"{base}/references/{reference.name}"],
                                 reference.read_text(encoding="utf-8"))
        claude = json.loads(staged["plugins/claude-code/steward/.mcp.json"])["mcpServers"]["rea"]
        self.assertEqual(claude["args"], ["mcp-run", "rea"])
        self.assertIn("rea", json.loads(staged["plugins/codex/steward/mcp.json"])["mcpServers"])
        self.assertIn("rea", json.loads(staged["plugins/cursor/steward/mcp.json"])["mcpServers"])
        root = self.machine.home / "staged"
        for item in artifacts:
            if item.content is not None:
                path = root / item.staged
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(item.content, encoding="utf-8")
        problems = [p for p in render.validate(root, artifacts)[0] if "reverse-engineer" in p[0]]
        self.assertEqual(problems, [])

    def test_agents_json_wins_and_capabilities_ship_no_secrets(self):
        self.write_agents({"rea": {"command": "/usr/bin/true"}})
        rea = [server for server in agents.load().mcp if server.name == "rea"]
        self.assertEqual([server.command for server in rea], ["/usr/bin/true"])
        bad = self.machine.home / "mcp.json"
        bad.write_text(json.dumps({"x": {"url": "https://example.org/mcp", "secret_env": {"T": "t"}}}))
        with self.assertRaises(ConfigError):
            agents.capability_servers(bad)


class TargetTest(Env):
    def project(self, name: str) -> Path:
        folder = self.machine.workspaces / name
        (folder / ".steward").mkdir(parents=True)
        (folder / ".steward" / "project.json").write_text(json.dumps({
            "name": name, "purpose": "test", "status": "active", "owner": "operator",
            "remote_required": False, "remote_why": "test"}))
        return folder

    def test_add_records_and_ignores_targets(self):
        folder = self.project("demo")
        target = self.machine.home / "sample.bin"
        target.write_bytes(b"\x7fELF fake")
        added = self.machine.run("re", "add", "demo", str(target), "--why", "our own test binary")
        self.assertEqual(added.returncode, 0, added.stdout + added.stderr)
        copy = folder / "targets" / "sample.bin"
        self.assertEqual(copy.read_bytes(), b"\x7fELF fake")
        entry = json.loads((folder / "targets" / "MANIFEST.json").read_text())["targets"][0]
        self.assertEqual(entry["sha256"], hashlib.sha256(b"\x7fELF fake").hexdigest())
        self.assertEqual(entry["why"], "our own test binary")
        ignore = (folder / ".gitignore").read_text().splitlines()
        self.assertIn("targets/*", ignore)
        self.assertIn("!targets/MANIFEST.json", ignore)
        again = self.machine.run("re", "add", "demo", str(target), "--why", "again")
        self.assertEqual(again.returncode, 0)
        self.assertIn("already", again.stdout)
        target.write_bytes(b"changed")
        clash = self.machine.run("re", "add", "demo", str(target), "--why", "changed")
        self.assertNotEqual(clash.returncode, 0)
        listed = self.machine.run("re", "list", "--json")
        self.assertEqual([row["name"] for row in json.loads(listed.stdout)], ["sample.bin"])

    def test_refusals(self):
        self.project("demo")
        (self.machine.workspaces / "loose").mkdir()
        target = self.machine.home / "sample.bin"
        target.write_bytes(b"x")
        self.assertNotEqual(self.machine.run("re", "add", "loose", str(target), "--why", "x").returncode, 0)
        self.assertNotEqual(self.machine.run("re", "add", "missing", str(target), "--why", "x").returncode, 0)
        self.assertNotEqual(self.machine.run("re", "add", "demo", str(target), "--why", " ").returncode, 0)
        secret = self.machine.etc / "config" / "secret.bin"
        secret.parent.mkdir(parents=True, exist_ok=True)
        secret.write_bytes(b"x")
        self.assertNotEqual(self.machine.run("re", "add", "demo", str(secret), "--why", "x").returncode, 0)


if __name__ == "__main__":
    unittest.main()
