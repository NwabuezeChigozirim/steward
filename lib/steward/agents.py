"""The one list of agents, skills and MCP servers (design section 8), read strictly from agents.json.

An enabled capability may also ship local MCP servers in its own mcp.json (D107); agents.json wins on a name clash.
"""

import json
import os
import re
import shlex
import shutil
import subprocess
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

from steward import paths
from steward.config import ConfigError, read_object

KNOWN_AGENTS = ("claude-code", "codex", "cursor", "grok")
NAME = re.compile(r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$")
ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]*$")
# Vendor status commands only. Never read credential files or scrape tokens (D101).
SIGN_IN_STATUS = {
    "claude-code": ("claude", "auth", "status"),
    "codex": ("codex", "login", "status"),
    "cursor": ("cursor-agent", "status"),
    "grok": ("grok", "models"),
}
SIGNED_OUT_MARKERS = ("not logged in", "not authenticated", "logged out")


@dataclass
class McpServer:
    """A local command, or an HTTP server (url + secret_env for the bearer). Not both."""

    name: str
    command: str = ""
    args: list[str] = field(default_factory=list)
    secret_env: dict[str, str] = field(default_factory=dict)
    url: str = ""

    @property
    def http(self) -> bool:
        return bool(self.url)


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


def valid_http_mcp_url(url: str) -> bool:
    """HTTPS, or HTTP on loopback only. The path ends in /mcp. No userinfo, query, or fragment."""
    if not isinstance(url, str) or not url or any(character.isspace() for character in url):
        return False
    parsed = urllib.parse.urlparse(url)
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        return False
    host = (parsed.hostname or "").lower()
    if parsed.scheme == "http":
        if host not in {"127.0.0.1", "localhost", "::1"}:
            return False
    elif parsed.scheme != "https" or not host:
        return False
    path = parsed.path.rstrip("/") or "/"
    return path == "/mcp" or path.endswith("/mcp")


def _secret_env(where: str, settings: dict) -> dict[str, str]:
    secret_env = settings.get("secret_env", {})
    if not isinstance(secret_env, dict) or not all(
            isinstance(key, str) and ENV_NAME.match(key) and isinstance(value, str) and value and "/" not in value
            for key, value in secret_env.items()):
        raise ConfigError(f"{where}: secret_env maps VARIABLE_NAMES to file names in the secrets directory")
    return secret_env


def _mcp(path: Path, value) -> list[McpServer]:
    if not isinstance(value, dict):
        raise ConfigError(f"{path}: mcp must be an object of server name to settings")
    servers = []
    allowed = {"command", "args", "secret_env", "url"}
    for name, settings in sorted(value.items()):
        where = f"{path}: mcp.{name}"
        if not NAME.match(name):
            raise ConfigError(f"{where}: server names are lowercase words joined by hyphens")
        if not isinstance(settings, dict):
            raise ConfigError(f"{where}: must be an object")
        unknown = sorted(set(settings) - allowed)
        if unknown:
            raise ConfigError(f"{where}: unknown keys: {', '.join(unknown)}")
        has_command = "command" in settings
        has_url = "url" in settings
        if has_command == has_url:
            raise ConfigError(f"{where}: set command for a local server, or url for an HTTP server, not both")
        secret_env = _secret_env(where, settings)
        if has_url:
            if "args" in settings:
                raise ConfigError(f"{where}: an HTTP server does not take args")
            url = settings["url"]
            if not valid_http_mcp_url(url):
                raise ConfigError(f"{where}: url must be https://<host>/mcp, or http://loopback/mcp")
            if len(secret_env) != 1:
                raise ConfigError(f"{where}: secret_env must name the one bearer file")
            servers.append(McpServer(name, "", [], secret_env, url))
            continue
        command = settings["command"]
        if not isinstance(command, str) or not command.startswith("/"):
            raise ConfigError(f"{where}: command must be an absolute path")
        args = settings.get("args", [])
        if not isinstance(args, list) or not all(isinstance(item, str) for item in args):
            raise ConfigError(f"{where}: args must be a list of text")
        servers.append(McpServer(name, command, args, secret_env, ""))
    return servers


def bearer_files() -> list[tuple[str, Path]]:
    """HTTP MCP bearers as (VARIABLE, secrets-home path). Empty when agents.json cannot be read."""
    try:
        servers = load().mcp
    except ConfigError:
        return []
    found = []
    root = paths.secrets_root()
    for server in servers:
        if not server.http or len(server.secret_env) != 1:
            continue
        variable, filename = next(iter(server.secret_env.items()))
        found.append((variable, root / filename))
    return found


def claude_bearer_exports() -> list[str]:
    """Shell lines that export each bearer from its file. The value is not written into the line."""
    lines = []
    for variable, path in bearer_files():
        if path.is_file():
            lines.append(f"export {variable}=\"$(tr -d '\\n' < {shlex.quote(str(path))})\"\n")
    return lines


def bearer_values() -> dict[str, str]:
    """Bearer values for a harness that injects session env. Callers must not log the result."""
    values = {}
    for variable, path in bearer_files():
        try:
            text = path.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if text:
            values[variable] = text
    return values


def _cli_env() -> dict[str, str]:
    """HOME and PATH so vendor CLIs in the admin home bin directory are found."""
    home = paths.admin_home()
    env = dict(os.environ)
    env["HOME"] = str(home)
    env["PATH"] = str(home / ".local" / "bin") + os.pathsep + env.get("PATH", "")
    return env


def detected(home: Path | None = None) -> list[str]:
    """Harnesses installed on this machine (D99). Order is Claude Code, Codex, Cursor, Grok."""
    home = paths.admin_home() if home is None else home
    path = _cli_env()["PATH"]
    found = []
    if (home / ".claude").exists():
        found.append("claude-code")
    if (home / ".codex").exists():
        found.append("codex")
    if (home / ".cursor").exists() or shutil.which("cursor-agent", path=path) or shutil.which("cursor", path=path):
        found.append("cursor")
    if (home / ".grok").exists() or shutil.which("grok", path=path):
        found.append("grok")
    return found


def signed_in(name: str) -> bool:
    """True when the harness CLI reports a signed-in session. Uses only vendor status commands."""
    argv = SIGN_IN_STATUS.get(name)
    if argv is None:
        return False
    env = _cli_env()
    if shutil.which(argv[0], path=env["PATH"]) is None:
        return False
    try:
        result = subprocess.run(list(argv), capture_output=True, text=True, timeout=60, env=env)
    except (OSError, subprocess.TimeoutExpired):
        return False
    if result.returncode != 0:
        return False
    text = f"{result.stdout}\n{result.stderr}".lower()
    return not any(marker in text for marker in SIGNED_OUT_MARKERS)


def load() -> AgentsConfig:
    path = paths.machine_root() / "agents.json"
    skills = core_skills()
    if not path.exists():
        chosen = detected()
        review = "claude-code" if "claude-code" in chosen else (chosen[0] if chosen else "")
        return AgentsConfig(chosen, skills, review, merge_mcp([], capability_mcp()),
                            "detected harnesses (no agents.json)")
    data = read_object(path, {"agents", "skills", "review_agent", "mcp"})
    missing = sorted({"agents", "skills", "review_agent", "mcp"} - set(data))
    if missing:
        raise ConfigError(f"{path}: missing keys: {', '.join(missing)}")
    agents = _list_of_names(path, data, "agents", KNOWN_AGENTS)
    chosen_skills = _list_of_names(path, data, "skills", skills)
    if data["review_agent"] not in agents:
        raise ConfigError(f"{path}: review_agent must be one of the listed agents")
    servers = _mcp(path, data["mcp"])
    return AgentsConfig(agents, chosen_skills, data["review_agent"], merge_mcp(servers, capability_mcp()),
                        str(path))


def capability_mcp() -> list[McpServer]:
    """Local MCP servers that enabled capabilities ship in mcp.json, same format as agents.json's mcp."""
    servers = []
    for _name, capability in paths.enabled_capability_dirs():
        path = capability / "mcp.json"
        if path.is_file():
            servers += capability_servers(path)
    return servers


def capability_servers(path: Path) -> list[McpServer]:
    data = {key: value for key, value in read_object(path, None).items() if key != "_note"}
    servers = _mcp(path, data)
    if any(server.http or server.secret_env for server in servers):
        raise ConfigError(f"{path}: a capability ships local servers only, with no secrets")
    return servers


def merge_mcp(own: list[McpServer], shipped: list[McpServer]) -> list[McpServer]:
    names = {server.name for server in own}
    merged = list(own)
    for server in shipped:
        if server.name not in names:
            merged.append(server)
            names.add(server.name)
    return sorted(merged, key=lambda server: server.name)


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
