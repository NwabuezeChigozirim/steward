import json
import os
from pathlib import Path


def framework_root() -> Path:
    override = os.environ.get("STEWARD_HOME")
    if override:
        return Path(override)
    return Path(__file__).resolve().parents[2]


def machine_root() -> Path:
    return Path(os.environ.get("STEWARD_ETC", "/etc/steward"))


def state_root() -> Path:
    return Path(os.environ.get("STEWARD_STATE", "/var/lib/steward"))


def secrets_root() -> Path:
    return state_root() / "secrets"


def backups_root() -> Path:
    return Path(os.environ.get("STEWARD_BACKUPS", "/var/backups/steward"))


def admin_home() -> Path:
    return Path(os.environ.get("STEWARD_ADMIN_HOME", "/root"))


def workspaces_root() -> Path:
    return Path(os.environ.get("STEWARD_WORKSPACES", "/home/projects"))


def config_file(name: str) -> Path:
    return machine_root() / "config" / f"{name}.json"


def enabled_capabilities() -> list[str]:
    """Capabilities listed in machine.json. Empty when the machine repository is not set up or the file is
    unreadable; `steward capability list` and the machine-repository check report such problems."""
    try:
        data = json.loads((machine_root() / "machine.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    names = data.get("capabilities") if isinstance(data, dict) else None
    return [n for n in names if isinstance(n, str)] if isinstance(names, list) else []


def _roots(subdirectory: str, machine_directory: Path) -> list[tuple[str, Path]]:
    roots = [("machine", machine_directory)]
    for name in sorted(enabled_capabilities()):
        roots.append((f"capability:{name}", framework_root() / "capabilities" / name / subdirectory))
    roots.append(("core", framework_root() / "core" / subdirectory))
    return roots


def command_roots() -> list[tuple[str, Path]]:
    return _roots("commands", machine_root() / "commands")


def check_roots() -> list[tuple[str, Path]]:
    return _roots("checks", machine_root() / "rules" / "checks")
