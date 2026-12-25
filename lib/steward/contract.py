"""The capability contract (D25, D97). One folder holds the policy, commands, checks, guards,
skills, subagents and local MCP servers (mcp.json, D107) a capability adds, plus install and uninstall."""

import os
import re
from pathlib import Path

from steward import commands as cmds
from steward import guards as guard_module
from steward.config import ConfigError, read_object

SLOTS = ("workloads", "ingress", "gate")
KEYS = {"name", "summary", "requires", "settings", "slot", "when", "rules"}
RULES = ("always", "on-demand")
NAME = re.compile(r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$")


def info(root: Path) -> dict:
    path = root / "capability.json"
    data = read_object(path, KEYS)
    problems = folder_problems(root)
    if problems:
        raise ConfigError(f"{root.name}: " + "; ".join(problems))
    return data


def folder_problems(root: Path) -> list[str]:
    """Everything wrong with one capability folder. Empty when it passes the contract."""
    problems = []
    path = root / "capability.json"
    try:
        data = read_object(path, KEYS)
    except ConfigError as error:
        return [str(error)]
    name = root.name
    if data.get("name") != name:
        problems.append(f"capability.json name must be '{name}'")
    elif not NAME.match(name):
        problems.append("name must be lowercase words joined by hyphens")
    summary = data.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        problems.append("summary must be text")
    for key in ("requires", "settings"):
        value = data.get(key, [])
        if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
            problems.append(f"{key} must be a list of names")
    if "slot" in data and data["slot"] not in SLOTS:
        problems.append(f"slot must be one of {', '.join(SLOTS)}")
    if "when" in data and (not isinstance(data["when"], str) or not data["when"].strip() or data["when"].endswith(".")):
        problems.append("when must be text without a full stop")
    if data.get("rules", "always") not in RULES:
        problems.append(f"rules must be one of {', '.join(RULES)}")
    elif data.get("rules") == "on-demand":
        # The hook shows such rules at the first use, so there must be something whose use it can see.
        if not data.get("when"):
            problems.append("on-demand rules need 'when': the policy then says only when to read them")
        if not any((root / "commands").glob("*")) and not (root / "mcp.json").is_file():
            problems.append("on-demand rules need a command or an MCP server of the capability's own")
    for required in ("policy.md", "README.md"):
        if not (root / required).is_file():
            problems.append(f"missing {required}")
    for script in ("install", "uninstall"):
        file = root / script
        if not file.is_file() or not os.access(file, os.X_OK):
            problems.append(f"{script} missing or not executable")
    problems += _commands_and_checks(root)
    problems += _guards(root)
    problems += _skills(root)
    problems += _agents(root)
    problems += _mcp(root)
    return problems


def _mcp(root: Path) -> list[str]:
    path = root / "mcp.json"
    if not path.is_file():
        return []
    from steward import agents  # agents imports paths, which needs no contract; import late to stay light
    try:
        agents.capability_servers(path)
    except ConfigError as error:
        return [f"mcp.json: {error}"]
    return []


def _commands_and_checks(root: Path) -> list[str]:
    problems = []
    for kind, sub in ((cmds.COMMAND, "commands"), (cmds.CHECK, "checks")):
        for entry in cmds.discover([(root.name, root / sub)], kind):
            problems += [f"{sub}/{entry.name}: {problem}" for problem in entry.problems]
    return problems


def _guards(root: Path) -> list[str]:
    directory = root / "guards"
    if not directory.is_dir():
        return []
    problems = []
    for path in sorted(directory.glob("*.py")):
        if path.name.startswith(("_", ".")):
            continue
        guard = guard_module.load(path, root.name)
        problems += [f"guards/{path.name}: {problem}" for problem in guard.problems]
    return problems


def _skills(root: Path) -> list[str]:
    directory = root / "skills"
    if not directory.is_dir():
        return []
    problems = []
    for path in sorted(directory.iterdir()):
        skill = path / "SKILL.md"
        if not path.is_dir() or not skill.is_file():
            continue
        text = skill.read_text(encoding="utf-8")
        fields = _frontmatter(text)
        if fields is None:
            problems.append(f"skills/{path.name}: SKILL.md needs name and description frontmatter")
            continue
        extra = sorted(set(fields) - {"name", "description", "license", "metadata"})
        if extra:
            problems.append(f"skills/{path.name}: frontmatter uses only name, description, license and metadata")
        if fields.get("name") != path.name:
            problems.append(f"skills/{path.name}: name must equal the folder name")
        if not fields.get("description"):
            problems.append(f"skills/{path.name}: needs a description")
    return problems


def _agents(root: Path) -> list[str]:
    directory = root / "agents"
    if not directory.is_dir():
        return []
    problems = []
    for path in sorted(directory.glob("*.md")):
        fields = _frontmatter(path.read_text(encoding="utf-8"))
        if fields is None or not fields.get("name") or not fields.get("description"):
            problems.append(f"agents/{path.name}: needs name and description frontmatter")
        elif fields.get("name") != path.stem:
            problems.append(f"agents/{path.name}: name must equal the file name")
    return problems


def _frontmatter(text: str) -> dict[str, str] | None:
    lines = text.splitlines()
    if not lines or lines[0] != "---" or "---" not in lines[1:]:
        return None
    end = lines[1:].index("---") + 1
    fields = {}
    for line in lines[1:end]:
        if not line.strip() or line[0].isspace():
            continue  # nested values belong to the key above (metadata)
        key, _, value = line.partition(":")
        fields[key.strip()] = value.strip().strip('"')
    return fields
