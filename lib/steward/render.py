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

from steward import VERSION, agents, paths
from steward.config import ConfigError, read_object

POLICY_TARGET = "/var/lib/steward/AGENTS.md"
PORTABLE_SKILL_KEYS = {"name", "description"}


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
    admin_home: Path
    subagents: list[agents.Subagent] = field(default_factory=list)
    version: str = VERSION

    def hook_command(self, agent: str, event: str) -> str:
        return f"{Path(self.steward_bin).parent / 'steward-hook'} --agent {agent} {event}"

    def command_skills(self) -> list[dict]:
        """Slash commands that need a skill of their own: those whose name no core skill already takes."""
        return [c for c in self.slash_commands if c["name"] not in self.skills]


def frontmatter_value(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    text = str(value)
    if text[:1] in "[]{}&*!|>'\"%@`#,?:-" or ": " in text or " #" in text:
        return json.dumps(text, ensure_ascii=False)  # a JSON string is a valid double-quoted YAML scalar
    return text


def skill_text(name: str, description: str, body: str, extra: dict | None = None) -> str:
    """A SKILL.md with name and description first, then the agent-specific keys an adapter adds."""
    lines = ["---", f"name: {name}", f"description: {description}"]
    lines += [f"{key}: {frontmatter_value(value)}" for key, value in (extra or {}).items()]
    return "\n".join(lines) + "\n---\n\n" + body.strip() + "\n"


def add_frontmatter(text: str, extra: dict) -> str:
    """Add agent-specific keys to the end of a portable skill's frontmatter."""
    if not extra:
        return text
    lines = text.splitlines(keepends=True)
    end = lines[1:].index("---\n") + 1
    added = [f"{key}: {frontmatter_value(value)}\n" for key, value in extra.items()]
    return "".join(lines[:end] + added + lines[end:])


def command_body(command: dict, arguments: str) -> str:
    return (f"Run `{command['run']}{arguments}` and show the operator its output. "
            "If it fails, show the error and what it says to do.")


def build_context(config: agents.AgentsConfig) -> Context:
    root = paths.framework_root()
    policy = (root / "core" / "policy.md").read_text(encoding="utf-8")
    for name in sorted(paths.enabled_capabilities()):
        fragment = root / "capabilities" / name / "policy.md"
        if fragment.is_file():
            policy += "\n" + fragment.read_text(encoding="utf-8")
    skills = {name: (root / "core" / "skills" / name / "SKILL.md").read_text(encoding="utf-8")
              for name in config.skills}
    return Context(steward_bin=str(root / "bin" / "steward"), policy_target=POLICY_TARGET, policy_text=policy,
                   skills=skills, slash_commands=agents.slash_commands(), mcp=config.mcp,
                   admin_home=paths.admin_home(), subagents=agents.core_subagents())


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


def _frontmatter(text: str) -> dict[str, str]:
    lines = text.splitlines()
    if not lines or lines[0] != "---" or "---" not in lines[1:]:
        raise ValueError("must start with a --- frontmatter block")
    end = lines[1:].index("---") + 1
    fields = {}
    for line in lines[1:end]:
        key, _, value = line.partition(":")
        fields[key.strip()] = value.strip()
    return fields


def validate(root: Path, artifacts: list[Artifact]) -> tuple[list[tuple[str, str]], list[str]]:
    """Return (problems, notes). Problems are (subject, problem) pairs; notes say which validators ran or not."""
    problems, notes = [], []
    skill_keys = {agent: getattr(load_adapter(agent), "SKILL_KEYS", PORTABLE_SKILL_KEYS)
                  for agent in {a.agent for a in artifacts} - {"steward"}}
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
                extra = sorted(set(fields) - skill_keys.get(artifact.agent, PORTABLE_SKILL_KEYS))
                if extra:
                    problems.append((artifact.staged, f"{artifact.agent} skills do not take {extra}"))
            elif path.suffix == ".md" and "/agents/" in artifact.staged:
                fields = _frontmatter(artifact.content)
                if fields.get("name") != path.stem or not fields.get("description"):
                    problems.append((artifact.staged, "a subagent needs a name equal to its file name and a description"))
            elif path.suffix == ".mdc":
                _frontmatter(artifact.content)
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
