"""Tools (D79-D82): one registry entry per tool, pinned and verified installs, links every agent can find.

Registry: <machine repository>/tools/<name>.json

    {"name": "ripgrep", "version": "14.1.1", "source": "https://.../ripgrep-14.1.1.tar.gz",
     "sha256": "<64 hex>", "kind": "download", "purpose": "...", "installed_by": "codex", "installed": "2026-11-23",
     "update": "steward tool add again with the new version", "users": "all",
     "location": "/opt/steward-tools/ripgrep/14.1.1", "commands": {"rg": "/opt/steward-tools/ripgrep/14.1.1/rg"}}

kind: download (pinned URL plus sha256), apt (signed apt repository), npm (npm registry integrity, exact
version), or existing (registered where it already is).
"""

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

from steward import paths
from steward.config import ConfigError, read_object, read_optional

NAME = re.compile(r"^[a-z0-9][a-z0-9._+-]{0,63}$")
KEYS = {"name", "version", "source", "sha256", "kind", "purpose", "installed_by", "installed", "update", "users",
        "location", "commands"}
KINDS = ("download", "apt", "npm", "existing")


def registry_dir() -> Path:
    return paths.machine_root() / "tools"


def tools_root() -> Path:
    return Path(os.environ.get("STEWARD_TOOLS_ROOT", "/opt/steward-tools"))


def bin_dir() -> Path:
    return Path(os.environ.get("STEWARD_BIN_DIR", "/usr/local/bin"))


def validate(data: dict, path: Path) -> list[str]:
    if set(data) != KEYS:
        return [f"keys must be exactly {', '.join(sorted(KEYS))}"]
    problems = []
    if not isinstance(data["name"], str) or not NAME.match(data["name"]) or path.name != f"{data['name']}.json":
        problems.append("name must be a simple tool name matching the file name")
    if data["kind"] not in KINDS:
        problems.append(f"kind must be one of {', '.join(KINDS)}")
    for key in ("version", "source", "purpose", "installed_by", "installed", "update", "location"):
        if not isinstance(data[key], str) or not data[key].strip():
            problems.append(f"{key} must be text")
    if data["kind"] == "download" and not (isinstance(data["sha256"], str) and re.fullmatch(r"[0-9a-f]{64}", data["sha256"])):
        problems.append("a downloaded tool needs its sha256")
    if data["kind"] in ("apt", "npm", "existing") and data["sha256"] is not None and not (
            isinstance(data["sha256"], str) and re.fullmatch(r"[0-9a-f]{64}", data["sha256"])):
        problems.append("sha256 must be 64 hex characters or null")
    if data["users"] not in ("all", "root"):
        problems.append("users must be all or root")
    if not isinstance(data["commands"], dict) or not all(
            isinstance(k, str) and re.fullmatch(r"[A-Za-z0-9._+-]+", k) and isinstance(v, str) and v.startswith("/")
            for k, v in data["commands"].items()):
        problems.append("commands maps command names to absolute paths")
    return problems


def load_all() -> tuple[list[dict], list[str]]:
    found, problems = [], []
    directory = registry_dir()
    if not directory.is_dir():
        return found, problems
    for path in sorted(directory.glob("*")):
        if path.name.startswith("."):
            continue
        try:
            data = read_object(path)
        except ConfigError as error:
            problems.append(str(error))
            continue
        bad = validate(data, path) if path.suffix == ".json" else ["only <name>.json files belong here"]
        if bad:
            problems.append(f"{path}: " + "; ".join(bad))
        else:
            found.append(data)
    return found, problems


def save(data: dict) -> Path:
    directory = registry_dir()
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{data['name']}.json"
    problems = validate(data, path)
    if problems:
        raise ConfigError("refusing to write an invalid tool entry: " + "; ".join(problems))
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return path


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def registered_targets(entries: list[dict]) -> dict[str, str]:
    return {command: target for entry in entries for command, target in entry["commands"].items()}


def unregistered_commands(entries: list[dict]) -> list[Path]:
    """Commands on the shared PATH directory that no registry entry claims."""
    claimed = set(registered_targets(entries))
    directory, shims = bin_dir(), str(tools_root() / "toolbox" / "bin") + "/"  # toolbox-image checks its shims
    return sorted(p for p in directory.iterdir() if p.name not in claimed
                  and not (p.is_symlink() and os.readlink(p).startswith(shims))) if directory.is_dir() else []


def broken_entries(entries: list[dict]) -> list[tuple[str, str]]:
    problems = []
    for entry in entries:
        for command, target in entry["commands"].items():
            link = bin_dir() / command
            if not Path(target).exists():
                problems.append((entry["name"], f"{target} (for {command}) does not exist"))
            elif entry["kind"] != "existing" and not (link.is_symlink() and os.readlink(link) == target):
                problems.append((entry["name"], f"{link} does not link to {target}"))
    return problems


def host_packages() -> list[str]:
    output = subprocess.run(["apt-mark", "showmanual"], capture_output=True, text=True, timeout=60).stdout
    return sorted(line.strip() for line in output.splitlines() if line.strip())


def allowed_packages() -> dict:
    path = paths.config_file("host-packages")
    data = read_optional(path, {"allowed"})
    allowed = data.get("allowed", [])
    if not isinstance(allowed, list) or not all(isinstance(a, dict) and set(a) == {"name", "why"} for a in allowed):
        raise ConfigError(f"{path}: allowed must be a list of {{name, why}}")
    return {a["name"]: a["why"] for a in allowed}


PIPE_TO_SHELL = re.compile(
    r"\b(curl|wget|fetch)\b[^|;&]*\|\s*(sudo\s+(-\S+\s+)*)?(ba|z|k|da)?sh\b"
    r"|\b(curl|wget)\b[^|;&]*\|\s*(sudo\s+)?(python3?|perl|ruby|node)\b"
    r"|(ba|z)?sh\s+(-c\s+)?[\"']?\$\(\s*(curl|wget)\b"
    r"|(ba|z)?sh\s+<\(\s*(curl|wget)\b"
    r"|\b(iwr|invoke-webrequest)\b.*\|\s*iex\b", re.I)
