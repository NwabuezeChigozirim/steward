"""Render both agent layers into a staging tree, validate them, and compare them with the live machine.

Nothing here installs anything. `steward apply --check` uses it to report drift.
"""

import importlib.util
import json
import os
import shutil
import subprocess
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from steward import VERSION, agents, commands, paths, rules
from steward.config import ConfigError, read_object

POLICY_TARGET = "/var/lib/steward/AGENTS.md"


@dataclass
class Artifact:
    agent: str
    layer: str
    staged: str
    target: str | None = None
    content: str | None = None
    link: str | None = None


@dataclass
class Context:
    steward_bin: str
    policy_target: str
    policy_text: str
    skills: dict[str, str]
    slash_commands: list[dict]
    mcp: list[agents.McpServer]
    subagents: list[dict]
    admin_home: Path
    version: str = VERSION
    skill_files: dict[str, dict[str, str]] = field(default_factory=dict)

    def hook_command(self, agent: str, event: str) -> str:
        return f"{Path(self.steward_bin).parent / 'steward-hook'} --agent {agent} {event}"


def build_context(config: agents.AgentsConfig) -> Context:
    root = paths.framework_root()
    policy = (root / "core" / "policy.md").read_text(encoding="utf-8")
    listed = rules.index(config.mcp)
    if listed:
        policy += "\n" + listed
    for _name, capability in paths.enabled_capability_dirs():
        if rules.on_demand(capability):
            continue
        fragment = capability / "policy.md"
        if fragment.is_file():
            policy += "\n" + fragment.read_text(encoding="utf-8")
    policy_dir = paths.machine_root() / "rules" / "policy"
    if policy_dir.is_dir():
        for fragment in sorted(policy_dir.glob("*.md")):
            text = fragment.read_text(encoding="utf-8").strip()
            if text:
                policy += "\n" + text + "\n"
    skills = {name: (root / "core" / "skills" / name / "SKILL.md").read_text(encoding="utf-8")
              for name in config.skills}
    skill_files = {name: supporting_files(root / "core" / "skills" / name) for name in config.skills}
    slash = agents.slash_commands()
    subagents = []
    for capability_name, capability in paths.enabled_capability_dirs():
        skill_root = capability / "skills"
        if skill_root.is_dir():
            for folder in sorted(path for path in skill_root.iterdir() if (path / "SKILL.md").is_file()):
                if folder.name not in skills:
                    skills[folder.name] = (folder / "SKILL.md").read_text(encoding="utf-8")
                    skill_files[folder.name] = supporting_files(folder)
        for entry in commands.discover([(capability_name, capability / "commands")]):
            if entry.valid and entry.name not in {item["name"] for item in slash}:
                slash.append({"name": entry.name, "summary": entry.summary,
                              "run": f"steward {entry.name}", "arguments": ""})
        agent_dir = capability / "agents"
        if agent_dir.is_dir():
            for path in sorted(agent_dir.glob("*.md")):
                subagents.append({"name": path.stem, "text": path.read_text(encoding="utf-8")})
    return Context(steward_bin=str(root / "bin" / "steward"), policy_target=POLICY_TARGET, policy_text=policy,
                   skills=skills, slash_commands=slash, mcp=config.mcp, subagents=subagents,
                   admin_home=paths.admin_home(), skill_files={k: v for k, v in skill_files.items() if v})


def load_adapter(agent: str):
    path = paths.framework_root() / "adapters" / agent / "adapter.py"
    spec = importlib.util.spec_from_file_location(f"steward_adapter_{agent.replace('-', '_')}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def render_all(config: agents.AgentsConfig) -> tuple[Context, list[Artifact]]:
    context = build_context(config)
    artifacts = [Artifact("steward", "enforcement", "policy/AGENTS.md", POLICY_TARGET, context.policy_text)]
    for agent in config.agents:
        artifacts += load_adapter(agent).render(context)
    seen = set()
    for artifact in artifacts:
        if artifact.staged in seen:
            raise ValueError(f"two artifacts render to {artifact.staged}")
        seen.add(artifact.staged)
    return context, artifacts


def write_tree(artifacts: list[Artifact], root: Path) -> None:
    for artifact in artifacts:
        path = root / artifact.staged
        path.parent.mkdir(parents=True, exist_ok=True)
        if artifact.link is not None:
            os.symlink(artifact.link, path)
        else:
            path.write_text(artifact.content, encoding="utf-8")


SKILL_REFERENCE_DIRS = ("references",)
SKILL_FIELDS = {"name", "description", "license", "metadata"}


def supporting_files(folder: Path) -> dict[str, str]:
    """A skill's reference documents (references/**/*.md), keyed by path relative to the skill folder."""
    found = {}
    for directory in SKILL_REFERENCE_DIRS:
        base = folder / directory
        if base.is_dir() and not base.is_symlink():
            for path in sorted(base.rglob("*.md")):
                if path.is_file() and not path.is_symlink():
                    found[str(path.relative_to(folder))] = path.read_text(encoding="utf-8")
    return found


def _frontmatter(text: str) -> dict[str, str]:
    lines = text.splitlines()
    if not lines or lines[0] != "---" or "---" not in lines[1:]:
        raise ValueError("must start with a --- frontmatter block")
    end = lines[1:].index("---") + 1
    fields = {}
    for line in lines[1:end]:
        if not line.strip() or line[0].isspace():
            continue  # nested values belong to the key above (metadata)
        key, _, value = line.partition(":")
        fields[key.strip()] = value.strip()
    return fields


def validate(root: Path, artifacts: list[Artifact]) -> tuple[list[tuple[str, str]], list[str]]:
    """Return (problems, notes). Problems are (subject, problem) pairs; notes say which validators ran or not."""
    problems, notes = [], []
    for artifact in artifacts:
        if artifact.link is not None:
            continue
        path = root / artifact.staged
        try:
            if path.suffix == ".json":
                json.loads(artifact.content)
            elif path.suffix == ".toml":
                tomllib.loads(artifact.content)
            elif path.name == "SKILL.md":
                fields = _frontmatter(artifact.content)
                if fields.get("name") != path.parent.name:
                    problems.append((artifact.staged, "skill name must equal its folder name"))
                if not fields.get("description"):
                    problems.append((artifact.staged, "skill needs a description"))
                extra = sorted(set(fields) - SKILL_FIELDS)
                if extra:
                    problems.append((artifact.staged, "portable skills use only name, description, license and "
                                                      f"metadata, not {extra}"))
        except (json.JSONDecodeError, tomllib.TOMLDecodeError, ValueError) as error:
            problems.append((artifact.staged, f"does not parse: {error}"))
    for agent in sorted({a.agent for a in artifacts} - {"steward"}):
        for subject, message, kind in load_adapter(agent).validate(root):
            if kind == "problem":
                problems.append((subject, message))
            else:
                notes.append(f"{agent}: {message}")
    return problems, notes


def live_state(artifact: Artifact) -> tuple[str, str]:
    try:
        return _live_state(artifact)
    except PermissionError:
        return "unknown", "cannot be read without root"


def _live_state(artifact: Artifact) -> tuple[str, str]:
    target = Path(artifact.target)
    if artifact.link is not None:
        if target.is_symlink():
            current = os.readlink(target)
            return ("same", "") if current == artifact.link else ("differs", f"links to {current}")
        if target.exists():
            return "differs", "is a regular file, not a link"
        return "missing", ""
    if target.is_symlink():
        return "differs", f"is a link to {os.readlink(target)}"
    if not target.exists():
        return "missing", ""
    try:
        current = target.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        return "differs", f"cannot read: {error}"
    if current == artifact.content:
        return "same", ""
    current_lines, wanted_lines = current.splitlines(), artifact.content.splitlines()
    return "differs", f"{len(current_lines)} lines now, {len(wanted_lines)} wanted"


def run_tool(argv: list[str], timeout: int = 120) -> tuple[str, str]:
    """Run an agent's own validator. Returns ("ok" | "failed" | "not-run", message)."""
    if shutil.which(argv[0]) is None:
        return "not-run", f"{argv[0]} is not installed"
    try:
        result = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return "failed", f"{' '.join(argv[:3])} timed out"
    except OSError as error:
        return "not-run", f"{argv[0]} cannot run here: {error.strerror}"
    lines = [line.strip() for line in (result.stdout + result.stderr).splitlines() if line.strip()]
    if result.returncode == 0:
        return "ok", lines[-1] if lines else "passed"
    errors = [line for line in lines if line.startswith("❯")] or lines[-1:]
    return "failed", "; ".join(errors) or f"exit {result.returncode}"


def read_staged_json(root: Path, relative: str) -> dict:
    try:
        return read_object(root / relative)
    except ConfigError as error:
        raise ValueError(str(error)) from error
