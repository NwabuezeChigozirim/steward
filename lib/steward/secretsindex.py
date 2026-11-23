"""The secrets index (D49-D51): where each secret lives, who uses it, how to recover it, and whether it is
owed a rotation. Values are never stored here or printed."""

import json
import os
import re
import secrets as random_source
from pathlib import Path

from steward import paths, todos
from steward.config import ConfigError, read_object

NAME = re.compile(r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$")
KINDS = ("file", "app-env", "external", "agent-login")
STATUSES = ("ok", "exposed", "retired")
ENTRY_KEYS = {"name", "kind", "location", "used_by", "recovery", "status", "added", "exposures", "rotated",
              "rotation_todo", "notes"}


class SecretError(Exception):
    pass


def index_file() -> Path:
    return paths.machine_root() / "secrets.json"


def validate_entry(entry: dict, number: int) -> list[str]:
    where = f"secret {number}"
    if not isinstance(entry, dict) or set(entry) != ENTRY_KEYS:
        return [f"{where}: keys must be exactly {', '.join(sorted(ENTRY_KEYS))}"]
    where = f"secret '{entry.get('name')}'"
    problems = []
    if not isinstance(entry["name"], str) or not NAME.match(entry["name"]):
        problems.append(f"{where}: name must be lowercase words joined by hyphens")
    if entry["kind"] not in KINDS:
        problems.append(f"{where}: kind must be one of {', '.join(KINDS)}")
    if not isinstance(entry["location"], str) or not entry["location"].strip():
        problems.append(f"{where}: location must be text")
    elif entry["kind"] == "file" and ("/" in entry["location"] or entry["location"].startswith(".")):
        problems.append(f"{where}: a file secret's location is a plain file name inside the secrets home")
    if not isinstance(entry["used_by"], list) or not all(isinstance(u, str) and u for u in entry["used_by"]):
        problems.append(f"{where}: used_by must be a list of text")
    if not isinstance(entry["recovery"], str) or not entry["recovery"].strip():
        problems.append(f"{where}: recovery must say how to get the value back (for example a password manager entry)")
    if entry["status"] not in STATUSES:
        problems.append(f"{where}: status must be one of {', '.join(STATUSES)}")
    for key in ("added", "rotated"):
        value = entry[key]
        if value is not None:
            try:
                todos.parse_date(value)
            except (todos.TodoError, TypeError):
                problems.append(f"{where}: {key} must be a date or null")
    if entry["added"] is None:
        problems.append(f"{where}: added must be a date")
    if not isinstance(entry["exposures"], list) or not all(
            isinstance(e, dict) and set(e) == {"date", "how"} for e in entry["exposures"]):
        problems.append(f"{where}: exposures must be a list of {{date, how}}")
    if entry["status"] == "exposed" and not entry["exposures"]:
        problems.append(f"{where}: an exposed secret must record how it was exposed")
    if entry["rotation_todo"] is not None and not (isinstance(entry["rotation_todo"], str)
                                                   and todos.ID_PATTERN.match(entry["rotation_todo"])):
        problems.append(f"{where}: rotation_todo must be a to-do id or null")
    if not isinstance(entry["notes"], str):
        problems.append(f"{where}: notes must be text")
    return problems


def load() -> list[dict]:
    path = index_file()
    if not path.exists():
        raise SecretError(f"{path} does not exist; enable the secrets capability to create it")
    try:
        data = read_object(path, {"secrets"})
    except ConfigError as error:
        raise SecretError(str(error)) from error
    entries = data.get("secrets")
    if not isinstance(entries, list):
        raise SecretError(f"{path}: secrets must be a list")
    problems = [p for number, entry in enumerate(entries, 1) for p in validate_entry(entry, number)]
    names = [e.get("name") for e in entries if isinstance(e, dict)]
    problems += [f"secret '{n}' is listed twice" for n in sorted({n for n in names if names.count(n) > 1})]
    if problems:
        raise SecretError(f"{path}: " + "; ".join(problems))
    return entries


def save(entries: list[dict]) -> None:
    path = index_file()
    data = {"_note": "Where each secret lives and how to recover it. Never put a value here.",
            "secrets": sorted(entries, key=lambda e: e["name"])}
    for number, entry in enumerate(data["secrets"], 1):
        problems = validate_entry(entry, number)
        if problems:
            raise SecretError("refusing to write an invalid index: " + "; ".join(problems))
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def find(entries: list[dict], name: str) -> dict:
    for entry in entries:
        if entry["name"] == name:
            return entry
    raise SecretError(f"no secret named '{name}' in the index")


def owed(entries: list[dict]) -> list[dict]:
    return [e for e in entries if e["status"] == "exposed"]


def ensure_home() -> Path:
    home = paths.secrets_root()
    home.mkdir(parents=True, exist_ok=True)
    os.chmod(home, 0o700)
    return home


def write_secret_file(name: str, value: str) -> Path:
    """Write a value into the secrets home, mode 0600, atomically. The value is never printed."""
    home = ensure_home()
    target = home / name
    if target.exists():
        raise SecretError(f"{target} already exists; never overwrite a secret file")
    temporary = home / f".{name}.tmp"
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(value if value.endswith("\n") else value + "\n")
    os.replace(temporary, target)
    return target


def generate(length: int) -> str:
    if not 16 <= length <= 256:
        raise SecretError("--length must be between 16 and 256")
    return random_source.token_urlsafe(length)[:length]
