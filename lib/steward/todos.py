"""To-dos: one strict JSON file per to-do, machine-wide or per project (design section 9)."""

import json
import os
import re
import secrets
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from steward import paths
from steward.config import ConfigError, read_object

ID_PATTERN = re.compile(r"^T-\d{8}-[a-z2-7]{4}$")
DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")
AGENT_PATTERN = re.compile(r"^[a-z][a-z0-9-]{0,39}$")
STATUSES = ("open", "done", "dropped")
KEYS = {"id", "title", "scope", "status", "added", "added_by", "remind", "closed", "notes"}
MAX_TITLE = 120
MAX_NOTE = 2000
PROJECT_DIRECTORY = Path(".steward") / "todo"


class TodoError(Exception):
    pass


@dataclass(frozen=True)
class Scope:
    name: str
    directory: Path
    owner_directory: Path

    @property
    def is_machine(self) -> bool:
        return self.name == "machine"


def machine_scope() -> Scope:
    return Scope("machine", paths.machine_root() / "todo", paths.machine_root())


def project_scope(name: str) -> Scope:
    root = paths.workspaces_root() / name
    if not name or "/" in name or name.startswith(".") or not root.is_dir():
        raise TodoError(f"no project workspace named '{name}' in {paths.workspaces_root()}")
    return Scope(f"project:{name}", root / PROJECT_DIRECTORY, root)


def scope_for_directory(directory: Path) -> Scope:
    workspaces = paths.workspaces_root().resolve()
    try:
        relative = directory.resolve().relative_to(workspaces)
    except ValueError:
        return machine_scope()
    return project_scope(relative.parts[0]) if relative.parts else machine_scope()


def all_scopes() -> list[Scope]:
    scopes = [machine_scope()]
    workspaces = paths.workspaces_root()
    if workspaces.is_dir():
        for project in sorted(p for p in workspaces.iterdir() if p.is_dir() and not p.name.startswith(".")):
            if (project / PROJECT_DIRECTORY).is_dir():
                scopes.append(Scope(f"project:{project.name}", project / PROJECT_DIRECTORY, project))
    return scopes


def today() -> date:
    override = os.environ.get("STEWARD_TODAY")
    return date.fromisoformat(override) if override else date.today()


def parse_date(text: str) -> date:
    if not DATE_PATTERN.match(text):
        raise TodoError(f"'{text}' is not a date in the form YYYY-MM-DD")
    try:
        return date.fromisoformat(text)
    except ValueError as error:
        raise TodoError(f"'{text}' is not a real date") from error


def reminder_date(text: str) -> str:
    """Accept YYYY-MM-DD or +Nd. A reminder must be today or later."""
    match = re.fullmatch(r"\+(\d{1,3})d", text)
    value = today() + timedelta(days=int(match.group(1))) if match else parse_date(text)
    if value < today():
        raise TodoError(f"reminder {value.isoformat()} is in the past")
    return value.isoformat()


def check_title(title: str) -> str:
    if title != title.strip() or not title:
        raise TodoError("title must not be empty or start or end with spaces")
    if "\n" in title:
        raise TodoError("title must be one line")
    if len(title) > MAX_TITLE:
        raise TodoError(f"title is longer than {MAX_TITLE} characters")
    return title


def check_note(text: str) -> str:
    if not text.strip():
        raise TodoError("note must not be empty")
    if len(text) > MAX_NOTE:
        raise TodoError(f"note is longer than {MAX_NOTE} characters")
    return text.strip()


def current_agent() -> str:
    explicit = os.environ.get("STEWARD_AGENT")
    if explicit:
        if not AGENT_PATTERN.match(explicit):
            raise TodoError(f"STEWARD_AGENT '{explicit}' is not a valid agent name")
        return explicit
    if os.environ.get("CLAUDECODE"):
        return "claude-code"
    return "unknown"


def validate(data: dict, path: Path, scope: Scope) -> list[str]:
    problems = []
    if set(data) != KEYS:
        missing, extra = sorted(KEYS - set(data)), sorted(set(data) - KEYS)
        return [f"keys must be exactly {', '.join(sorted(KEYS))}"
                + (f"; missing {', '.join(missing)}" if missing else "")
                + (f"; unknown {', '.join(extra)}" if extra else "")]
    if not isinstance(data["id"], str) or not ID_PATTERN.match(data["id"]):
        problems.append("id must look like T-YYYYMMDD-abcd")
    elif path.name != f"{data['id']}.json":
        problems.append(f"file name must be {data['id']}.json")
    try:
        check_title(data["title"]) if isinstance(data["title"], str) else problems.append("title must be text")
    except TodoError as error:
        problems.append(str(error))
    if data["scope"] != scope.name:
        problems.append(f"scope is '{data['scope']}' but the file is in {scope.name}")
    if data["status"] not in STATUSES:
        problems.append(f"status must be one of: {', '.join(STATUSES)}")
    for key in ("added", "remind", "closed"):
        value = data[key]
        if value is None and key != "added":
            continue
        try:
            parse_date(value) if isinstance(value, str) else problems.append(f"{key} must be a date")
        except TodoError as error:
            problems.append(f"{key}: {error}")
    if data["status"] == "open" and data["closed"] is not None:
        problems.append("an open to-do must have closed set to null")
    if data["status"] in ("done", "dropped") and data["closed"] is None:
        problems.append(f"a {data['status']} to-do must have a closed date")
    if not isinstance(data["added_by"], str) or not AGENT_PATTERN.match(data["added_by"]):
        problems.append("added_by must be an agent name")
    if not isinstance(data["notes"], list):
        problems.append("notes must be a list")
    else:
        for number, note in enumerate(data["notes"], 1):
            if not isinstance(note, dict) or set(note) != {"date", "text"} or not isinstance(note.get("text"), str):
                problems.append(f"note {number} must have exactly date and text")
                continue
            try:
                parse_date(note["date"]) if isinstance(note["date"], str) else problems.append(
                    f"note {number}: date must be a date")
                check_note(note["text"])
            except TodoError as error:
                problems.append(f"note {number}: {error}")
    return problems


@dataclass
class Todo:
    data: dict
    path: Path
    scope: Scope

    @property
    def due(self) -> bool:
        return self.data["status"] == "open" and self.data["remind"] is not None and \
            self.data["remind"] <= today().isoformat()


def load(path: Path, scope: Scope) -> Todo:
    try:
        data = read_object(path)
    except ConfigError as error:
        raise TodoError(str(error)) from error
    problems = validate(data, path, scope)
    if problems:
        raise TodoError(f"{path}: " + "; ".join(problems))
    return Todo(data, path, scope)


def scan(scope: Scope) -> tuple[list[Todo], list[str]]:
    todos, problems = [], []
    if not scope.directory.is_dir():
        return todos, problems
    for path in sorted(scope.directory.iterdir()):
        if path.name.startswith("."):
            continue
        if not path.is_file() or path.suffix != ".json":
            problems.append(f"{path}: only to-do JSON files belong in {scope.directory}")
            continue
        try:
            todos.append(load(path, scope))
        except TodoError as error:
            problems.append(str(error))
    return todos, problems


def find(todo_id: str) -> Todo:
    if not ID_PATTERN.match(todo_id):
        raise TodoError(f"'{todo_id}' is not a to-do id (T-YYYYMMDD-abcd)")
    for scope in all_scopes():
        path = scope.directory / f"{todo_id}.json"
        if path.is_file():
            return load(path, scope)
    raise TodoError(f"no to-do with id {todo_id}")


def new_id(scope: Scope) -> str:
    stamp = today().strftime("%Y%m%d")
    for _ in range(20):
        candidate = f"T-{stamp}-" + "".join(secrets.choice("abcdefghijklmnopqrstuvwxyz234567") for _ in range(4))
        if not (scope.directory / f"{candidate}.json").exists():
            return candidate
    raise TodoError("could not find a free id")


def render(data: dict) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def _match_owner(path: Path, scope: Scope) -> None:
    if os.geteuid() != 0:
        return
    owner = scope.owner_directory.stat()
    os.chown(path, owner.st_uid, owner.st_gid)


def write(todo: Todo, create: bool) -> None:
    problems = validate(todo.data, todo.path, todo.scope)
    if problems:
        raise TodoError("refusing to write an invalid to-do: " + "; ".join(problems))
    directory = todo.path.parent
    if not directory.is_dir():
        if not scope_owner_exists(todo.scope):
            raise TodoError(f"{todo.scope.owner_directory} does not exist")
        for part in reversed([directory, *directory.parents]):
            if not part.exists():
                part.mkdir(mode=0o755)
                _match_owner(part, todo.scope)
    temporary = directory / f".{todo.path.name}.tmp"
    if create and todo.path.exists():
        raise TodoError(f"{todo.path} already exists")
    temporary.write_text(render(todo.data), encoding="utf-8")
    temporary.chmod(0o644)
    _match_owner(temporary, todo.scope)
    os.replace(temporary, todo.path)
    load(todo.path, todo.scope)


def scope_owner_exists(scope: Scope) -> bool:
    return scope.owner_directory.is_dir()
