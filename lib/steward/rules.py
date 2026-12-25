"""Which rules every agent always has, and which it gets when it needs them (D123).

The rendered policy lists every enabled capability, so an agent knows from the start what this machine can do. A
capability whose capability.json says "rules": "on-demand" keeps its policy.md out of the rendered policy. Its rules are
printed by `steward help <name>`, and the before-tool hook shows them the first time a session uses the capability, so
an agent that skipped them still gets them before anything runs.
"""

import json
import os
import re
from pathlib import Path

from steward import commands, paths
from steward.shell import calls

ON_DEMAND = "on-demand"
MCP_TOOL = re.compile(r"^mcp__(?:plugin_steward_)?([a-z0-9-]+)__")
NOT_USING = {"--help", "-h"}


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def on_demand(root: Path) -> bool:
    return _read(root / "capability.json").get("rules") == ON_DEMAND


def text(root: Path) -> str:
    path = root / "policy.md"
    return path.read_text(encoding="utf-8").strip() if path.is_file() else ""


def command_names(name: str, root: Path) -> list[str]:
    return [entry.name for entry in commands.discover([(name, root / "commands")]) if entry.valid]


def mcp_names(name: str, root: Path) -> set[str]:
    """MCP servers whose tools belong to the capability: those it ships, and one that carries its name."""
    return {name} | {key for key in _read(root / "mcp.json") if key != "_note"}


def toolbox_commands() -> dict[str, str]:
    """Everyday tools as command -> the capability whose rules cover it."""
    from steward import toolbox
    enabled = {name for name, _root in paths.enabled_capability_dirs()}
    if "toolbox" not in enabled:
        return {}
    return {command: source if source in enabled else "toolbox"
            for command, source in toolbox.commands(toolbox.fragments()).items()}


def purpose(info: dict) -> str:
    return f"Use when {info['when']}" if info.get("when") else info.get("summary", "")


def index(mcp_servers: list) -> str:
    """The section of the policy that lists everything this machine can do. Empty when nothing is enabled."""
    enabled = paths.enabled_capability_dirs()
    if not enabled:
        return ""
    lines = ["## What this machine can do",
             "Every capability is listed here. Use it instead of working by hand. Where a line ends in \"Read first\", run "
             "that command before you use the capability; its rules bind like the rest of this policy."]
    servers = {server.name for server in mcp_servers}
    for name, root in sorted(enabled):
        info = _read(root / "capability.json")
        ways = [f"`steward {command}`" for command in command_names(name, root)]
        ways += [f"MCP `{server}`" for server in sorted(mcp_names(name, root) & servers)]
        line = f"- **{name}**" + (f" ({', '.join(ways)})" if ways else "") + f": {purpose(info)}."
        lines.append(line + (f" Read first: `steward help {name}`." if info.get("rules") == ON_DEMAND else ""))
    tools = sorted(toolbox_commands())
    if tools:
        lines.append(f"- Everyday tools, run by name: {', '.join(f'`{tool}`' for tool in tools)}. "
                     "What each is for: `steward toolbox list`.")
    lines.append("- Every command, with one line each: `steward help`."
                 + (" Installed tools: `steward tool list`." if "tools" in dict(enabled) else ""))
    return "\n".join(lines) + "\n"


def used(event) -> tuple[set[str], set[str]]:
    """(capabilities the tool call uses, capabilities whose rules it asks for), on-demand ones only."""
    if event.kind not in ("shell", "mcp"):
        return set(), set()
    waiting = {name: root for name, root in paths.enabled_capability_dirs() if on_demand(root)}
    if not waiting:
        return set(), set()
    if event.kind == "mcp":
        match = MCP_TOOL.match(event.tool)
        return {name for name, root in waiting.items() if match and match.group(1) in mcp_names(name, root)}, set()
    owner = {command: name for name, root in waiting.items() for command in command_names(name, root)}
    everyday = {command: name for command, name in toolbox_commands().items() if name in waiting}
    using, asking = set(), set()
    for call in calls(event.command, event.cwd):
        if call.container:
            continue
        name = os.path.basename(call.name)
        if name == "steward" and call.args:
            if call.args[0] == "help":
                asking |= {word for word in call.args[1:] if word in waiting}
            elif call.args[0] in owner and not NOT_USING & set(call.args):
                using.add(owner[call.args[0]])
        elif name in everyday and not NOT_USING & set(call.args):
            using.add(everyday[name])
    return using, asking


def first_use(names: set[str]) -> str:
    """What an agent is told instead of running its first command of a capability."""
    roots = dict(paths.enabled_capability_dirs())
    found = sorted(name for name in names if name in roots)
    return ("Steward: not run yet. These rules apply to what you are about to use, and this session has not seen them. "
            "Read them, then run the same command again if it follows them; it will go through.\n\n"
            + "\n\n".join(text(roots[name]) for name in found))
