import json
from pathlib import Path


class ConfigError(Exception):
    pass


def _reject_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ConfigError(f"key '{key}' appears twice")
        result[key] = value
    return result


def read_object(path: Path, allowed: set[str] | None = None) -> dict:
    """Read a settings file strictly: one JSON object, no duplicate keys, only known keys."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise ConfigError(f"{path}: cannot read: {error}") from error
    try:
        data = json.loads(text, object_pairs_hook=_reject_duplicates)
    except ConfigError as error:
        raise ConfigError(f"{path}: {error}") from error
    except json.JSONDecodeError as error:
        raise ConfigError(f"{path}: invalid JSON at line {error.lineno}: {error.msg}") from error
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: must contain one JSON object")
    if "_note" in data and not isinstance(data["_note"], str):
        raise ConfigError(f"{path}: _note must be a string")
    if allowed is not None:
        unknown = sorted(set(data) - allowed - {"_note"})
        if unknown:
            raise ConfigError(f"{path}: unknown keys: {', '.join(unknown)}")
    return data


def read_optional(path: Path, allowed: set[str]) -> dict:
    return read_object(path, allowed) if path.exists() else {}


def require_list_of_objects(path: Path, data: dict, key: str, fields: dict[str, type]) -> list[dict]:
    value = data.get(key, [])
    if not isinstance(value, list):
        raise ConfigError(f"{path}: {key} must be a list")
    for number, item in enumerate(value, 1):
        if not isinstance(item, dict):
            raise ConfigError(f"{path}: {key} entry {number} must be an object")
        if set(item) != set(fields):
            raise ConfigError(f"{path}: {key} entry {number} must have exactly the keys {', '.join(fields)}")
        for name, expected in fields.items():
            if not isinstance(item[name], expected) or isinstance(item[name], bool) and expected is int:
                raise ConfigError(f"{path}: {key} entry {number}: {name} must be {expected.__name__}")
            if expected is str and not item[name].strip():
                raise ConfigError(f"{path}: {key} entry {number}: {name} must not be empty")
    return value
