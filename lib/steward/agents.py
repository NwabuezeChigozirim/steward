"""The one list of agents, skills and MCP servers (design section 8), read strictly from agents.json."""

import json
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from steward import paths
from steward.config import ConfigError, read_object

KNOWN_AGENTS = ("claude-code", "codex", "cursor")
DETECTED = "detected"
NAME = re.compile(r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$")
ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]*$")

# How each agent shows that it is installed: a program on PATH, or its folder in the admin's home.
SIGNS = {"claude-code": (("claude",), ".claude"), "codex": (("codex",), ".codex"),
         "cursor": (("cursor-agent", "cursor"), ".cursor")}
SUBAGENT_KEYS = {"name", "description", "readonly"}


@dataclass
class McpServer:
    name: str
    command: str
    args: list[str] = field(default_factory=list)
    secret_env: dict[str, str] = field(default_factory=dict)


@dataclass
class AgentsConfig:
    agents: list[str]
    skills: list[str]
    review_agent: str
    mcp: list[McpServer]
    source: str


@dataclass
class Subagent:
    """A subagent defined once in core/agents/<name>.md; each adapter maps it onto its agent's native form."""
    name: str
    description: str
    readonly: bool
    instructions: str


def core_skills() -> list[str]:
    root = paths.framework_root() / "core" / "skills"
    return sorted(p.name for p in root.iterdir() if (p / "SKILL.md").is_file()) if root.is_dir() else []


def split_frontmatter(text: str, where: str) -> tuple[dict[str, str], str]:
    """Split a Markdown file into its flat `key: value` frontmatter and its body."""
    lines = text.splitlines()
    if not lines or lines[0] != "---" or "---" not in lines[1:]:
        raise ConfigError(f"{where}: must start with a --- frontmatter block")
    end = lines[1:].index("---") + 1
    fields = {}
    for line in lines[1:end]:
        key, colon, value = line.partition(":")
        if not colon or not key.strip():
            raise ConfigError(f"{where}: frontmatter lines are `key: value`, not {line!r}")
        fields[key.strip()] = value.strip()
    return fields, "\n".join(lines[end + 1:]).strip() + "\n"


def core_subagents() -> list[Subagent]:
    root = paths.framework_root() / "core" / "agents"
    found = []
    for path in sorted(root.glob("*.md")) if root.is_dir() else []:
        fields, body = split_frontmatter(path.read_text(encoding="utf-8"), str(path))
        unknown = sorted(set(fields) - SUBAGENT_KEYS)
        if unknown:
            raise ConfigError(f"{path}: unknown keys: {', '.join(unknown)} (known: {', '.join(sorted(SUBAGENT_KEYS))})")
        if fields.get("name") != path.stem or not NAME.match(path.stem):
            raise ConfigError(f"{path}: name must equal the file name, in lowercase words joined by hyphens")
        if not fields.get("description"):
            raise ConfigError(f"{path}: needs a description")
        if fields.get("readonly", "false") not in ("true", "false"):
            raise ConfigError(f"{path}: readonly is true or false")
        found.append(Subagent(path.stem, fields["description"], fields.get("readonly") == "true", body))
    return found


def detect(home: Path | None = None) -> list[str]:
    """The agents installed here: a program on PATH, or the agent's folder in the admin's home."""
    home = home if home is not None else paths.admin_home()
    found = []
    for agent in KNOWN_AGENTS:
        programs, folder = SIGNS[agent]
        try:
            has_folder = (home / folder).is_dir()
        except PermissionError:
            has_folder = False
        if has_folder or any(shutil.which(p) for p in programs):
            found.append(agent)
    return found


def _list_of_names(path: Path, data: dict, key: str, allowed: list[str] | tuple[str, ...]) -> list[str]:
    value = data[key]
    if not isinstance(value, list) or not value or not all(isinstance(v, str) for v in value):
        raise ConfigError(f"{path}: {key} must be a non-empty list of names")
    if len(set(value)) != len(value):
        raise ConfigError(f"{path}: {key} lists a name twice")
    unknown = [v for v in value if v not in allowed]
    if unknown:
        raise ConfigError(f"{path}: {key} has unknown names: {', '.join(unknown)} (known: {', '.join(allowed)})")
    return value


def _mcp(path: Path, value) -> list[McpServer]:
    if not isinstance(value, dict):
        raise ConfigError(f"{path}: mcp must be an object of server name to settings")
    servers = []
    for name, settings in sorted(value.items()):
        where = f"{path}: mcp.{name}"
        if not NAME.match(name):
            raise ConfigError(f"{where}: server names are lowercase words joined by hyphens")
        if not isinstance(settings, dict) or "command" not in settings:
            raise ConfigError(f"{where}: must be an object with a command")
        unknown = sorted(set(settings) - {"command", "args", "secret_env"})
        if unknown:
            raise ConfigError(f"{where}: unknown keys: {', '.join(unknown)}")
        command = settings["command"]
        if not isinstance(command, str) or not command.startswith("/"):
            raise ConfigError(f"{where}: command must be an absolute path")
        args = settings.get("args", [])
        if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
            raise ConfigError(f"{where}: args must be a list of text")
        secret_env = settings.get("secret_env", {})
        if not isinstance(secret_env, dict) or not all(
                isinstance(k, str) and ENV_NAME.match(k) and isinstance(v, str) and v and "/" not in v
                for k, v in secret_env.items()):
            raise ConfigError(f"{where}: secret_env maps VARIABLE_NAMES to file names in the secrets directory")
        servers.append(McpServer(name, command, args, secret_env))
    return servers


def load() -> AgentsConfig:
    path = paths.machine_root() / "agents.json"
    skills = core_skills()
    if not path.exists():
        return AgentsConfig(list(KNOWN_AGENTS), skills, "claude-code", [], "built-in default (no agents.json)")
    data = read_object(path, {"agents", "skills", "review_agent", "mcp"})
    missing = sorted({"agents", "skills", "review_agent", "mcp"} - set(data))
    if missing:
        raise ConfigError(f"{path}: missing keys: {', '.join(missing)}")
    source = str(path)
    if data["agents"] == DETECTED:
        agents = detect()
        if not agents:
            raise ConfigError(f"{path}: agents is \"detected\" but no agent is installed here "
                              f"(looked for {', '.join(KNOWN_AGENTS)}); install one or list them by name")
        source = f"{path} (agents detected: {', '.join(agents)})"
    else:
        agents = _list_of_names(path, data, "agents", KNOWN_AGENTS)
    chosen_skills = _list_of_names(path, data, "skills", skills)
    if data["review_agent"] not in KNOWN_AGENTS:
        raise ConfigError(f"{path}: review_agent must be one of {', '.join(KNOWN_AGENTS)}")
    if data["review_agent"] not in agents:
        raise ConfigError(f"{path}: review_agent must be one of the agents wired on this machine "
                          f"({', '.join(agents)})")
    return AgentsConfig(agents, chosen_skills, data["review_agent"], _mcp(path, data["mcp"]), source)


def slash_commands() -> list[dict]:
    path = paths.framework_root() / "core" / "slash-commands.json"
    data = read_object(path, {"commands"})
    commands = data["commands"]
    for command in commands:
        if set(command) != {"name", "summary", "run", "arguments"} or not NAME.match(command["name"]):
            raise ConfigError(f"{path}: every command needs exactly name, summary, run and arguments")
    return commands


def dumps(value) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False) + "\n"
