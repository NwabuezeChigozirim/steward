"""The one list of agents, skills and MCP servers (design section 8), read strictly from agents.json."""

import json
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from steward import paths
from steward.config import ConfigError, read_object

KNOWN_AGENTS = ("claude-code", "codex", "cursor")
NAME = re.compile(r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$")
ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]*$")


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


def core_skills() -> list[str]:
    root = paths.framework_root() / "core" / "skills"
    return sorted(p.name for p in root.iterdir() if (p / "SKILL.md").is_file()) if root.is_dir() else []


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


def detected(home: Path | None = None) -> list[str]:
    """Harnesses installed on this machine (D99). Order is Claude Code, Codex, Cursor."""
    home = paths.admin_home() if home is None else home
    found = []
    if (home / ".claude").exists():
        found.append("claude-code")
    if (home / ".codex").exists():
        found.append("codex")
    if (home / ".cursor").exists() or shutil.which("cursor-agent") or shutil.which("cursor"):
        found.append("cursor")
    return found


def load() -> AgentsConfig:
    path = paths.machine_root() / "agents.json"
    skills = core_skills()
    if not path.exists():
        chosen = detected()
        review = "claude-code" if "claude-code" in chosen else (chosen[0] if chosen else "")
        return AgentsConfig(chosen, skills, review, [], "detected harnesses (no agents.json)")
    data = read_object(path, {"agents", "skills", "review_agent", "mcp"})
    missing = sorted({"agents", "skills", "review_agent", "mcp"} - set(data))
    if missing:
        raise ConfigError(f"{path}: missing keys: {', '.join(missing)}")
    agents = _list_of_names(path, data, "agents", KNOWN_AGENTS)
    chosen_skills = _list_of_names(path, data, "skills", skills)
    if data["review_agent"] not in agents:
        raise ConfigError(f"{path}: review_agent must be one of the listed agents")
    return AgentsConfig(agents, chosen_skills, data["review_agent"], _mcp(path, data["mcp"]), str(path))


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
