"""The machine repository's machine.json: which role and capabilities this machine has."""

import json
import os
from pathlib import Path

from steward import paths
from steward import contract
from steward.config import ConfigError, read_object

ROLES = ("dev", "host")


def machine_file() -> Path:
    return paths.machine_root() / "machine.json"


def load() -> dict:
    path = machine_file()
    if not path.exists():
        raise ConfigError(f"{path} does not exist; the machine repository is not set up")
    data = read_object(path, {"name", "role", "capabilities"})
    if not isinstance(data.get("name"), str) or not data["name"].strip():
        raise ConfigError(f"{path}: name must be text")
    if "role" in data and data.get("role") not in ROLES:
        raise ConfigError(f"{path}: role must be one of {', '.join(ROLES)}")
    capabilities = data.get("capabilities")
    if not isinstance(capabilities, list) or not all(isinstance(c, str) for c in capabilities) \
            or len(set(capabilities)) != len(capabilities):
        raise ConfigError(f"{path}: capabilities must be a list of names without repeats")
    return data


def save(data: dict) -> None:
    path = machine_file()
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def set_capability(name: str, on: bool) -> None:
    """Change one name in the file as it is now: an install may have edited settings meanwhile."""
    data = load()
    names = set(data["capabilities"])
    names.add(name) if on else names.discard(name)
    data["capabilities"] = sorted(names)
    save(data)


def set_up_file() -> Path:
    return paths.state_root() / "capabilities.json"


def set_up() -> list[str] | None:
    """Capabilities whose install ran on this machine. machine.json alone cannot say: restored settings list
    capabilities that were only ever installed on the old server. None when nothing was recorded yet."""
    try:
        names = json.loads(set_up_file().read_text(encoding="utf-8"))["installed"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return [n for n in names if isinstance(n, str)] if isinstance(names, list) else None


def save_set_up(names: list[str]) -> None:
    path = set_up_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(json.dumps({"installed": sorted(set(names))}, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def mark_set_up(name: str, on: bool) -> None:
    known = set_up()
    if known is None:  # an older install: what it lists was installed here
        known = [n for n in paths.enabled_capabilities() if n != name]
    save_set_up([*known, name] if on else [n for n in known if n != name])


def capability_root(name: str) -> Path:
    if name in paths.capability_conflicts():
        raise ConfigError(f"capability '{name}' exists in both the catalog and the machine repository")
    found = paths.capability_root(name)
    if found is None:
        raise ConfigError(f"no capability named '{name}'")
    return found


def capability_info(name: str) -> dict:
    return contract.info(capability_root(name))


def all_capabilities() -> list[str]:
    return sorted({name for name, _place, _path in paths.iter_capability_dirs()})
