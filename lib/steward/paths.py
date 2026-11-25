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


def catalog_dir() -> Path:
    return framework_root() / "catalog"


def machine_capabilities_dir() -> Path:
    return machine_root() / "capabilities"


def enabled_capabilities() -> list[str]:
    """Capabilities listed in machine.json. Empty when the machine repository is not set up or the file is
    unreadable; `steward capability list` and the machine-repository check report such problems."""
    try:
        data = json.loads((machine_root() / "machine.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    names = data.get("capabilities") if isinstance(data, dict) else None
    return [n for n in names if isinstance(n, str)] if isinstance(names, list) else []


def iter_capability_dirs() -> list[tuple[str, str, Path]]:
    """Every capability folder as (name, place, path). place is `catalog` or `machine`."""
    found = []
    for place, root in (("catalog", catalog_dir()), ("machine", machine_capabilities_dir())):
        if not root.is_dir():
            continue
        for path in sorted(root.iterdir()):
            if path.is_dir() and (path / "capability.json").is_file():
                found.append((path.name, place, path))
    return found


def capability_conflicts() -> list[str]:
    """Names that exist in both the catalog and the machine repository (D97)."""
    places: dict[str, set[str]] = {}
    for name, place, _path in iter_capability_dirs():
        places.setdefault(name, set()).add(place)
    return sorted(name for name, seen in places.items() if len(seen) > 1)


def capability_root(name: str) -> Path | None:
    """The one folder for a capability. None when it is missing or the name is in both places."""
    if name in capability_conflicts():
        return None
    matches = [path for found, _place, path in iter_capability_dirs() if found == name]
    return matches[0] if len(matches) == 1 else None


def enabled_capability_dirs() -> list[tuple[str, Path]]:
    """Enabled capabilities, machine ones first, then catalog ones, each sorted by name."""
    conflicts = set(capability_conflicts())
    located = {name: (place, path) for name, place, path in iter_capability_dirs() if name not in conflicts}
    chosen = [(name, located[name]) for name in enabled_capabilities() if name in located]
    machine = sorted((name, path) for name, (place, path) in chosen if place == "machine")
    catalog = sorted((name, path) for name, (place, path) in chosen if place == "catalog")
    return machine + catalog


def component_roots(subdirectory: str, machine_directory: Path) -> list[tuple[str, Path]]:
    """Discovery order (D97): machine rules, enabled machine capabilities, enabled catalog capabilities, core."""
    roots = [("machine", machine_directory)]
    for name, path in enabled_capability_dirs():
        roots.append((f"capability:{name}", path / subdirectory))
    roots.append(("core", framework_root() / "core" / subdirectory))
    return roots


def command_roots() -> list[tuple[str, Path]]:
    return component_roots("commands", machine_root() / "commands")


def check_roots() -> list[tuple[str, Path]]:
    return component_roots("checks", machine_root() / "rules" / "checks")
