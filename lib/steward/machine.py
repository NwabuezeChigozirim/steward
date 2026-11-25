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
