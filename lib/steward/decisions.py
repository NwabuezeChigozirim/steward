"""Operator decisions (design section 10): a temporary answer log and a small register of kept decisions."""

import json
import os
import re
import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from steward import paths, todos
from steward.config import ConfigError, read_object
from steward.redact import redact

ANSWER_ID = re.compile(r"^A-\d{8}-\d{6}-[a-z2-7]{4}$")
DECISION_ID = re.compile(r"^D-\d{8}-[a-z2-7]{4}$")
KEEP_DAYS = 30
DECISION_KEYS = {"id", "date", "scope", "question", "options", "recommended", "chosen", "notes", "agent",
                 "answer_id", "replaces", "status"}
PROJECT_DIRECTORY = Path(".steward") / "decisions"


class DecisionError(Exception):
    pass


def answers_root() -> Path:
    return paths.state_root() / "answers"


def _suffix() -> str:
    return "".join(secrets.choice("abcdefghijklmnopqrstuvwxyz234567") for _ in range(4))


def _clean_options(options) -> list[dict]:
    cleaned = []
    for option in options if isinstance(options, list) else []:
        if isinstance(option, dict):
            cleaned.append({"label": redact(str(option.get("label", "")), 200),
                            "description": redact(str(option.get("description", "")), 1000)})
        else:
            cleaned.append({"label": redact(str(option), 200), "description": ""})
    return cleaned


def record_answer(agent: str, session: str, tool_input: dict, tool_output) -> dict:
    questions = tool_input.get("questions") if isinstance(tool_input.get("questions"), list) else []
    answers = None
    for source in (tool_output, tool_input):
        if isinstance(source, dict) and isinstance(source.get("answers"), dict):
            answers = source["answers"]
            break
    entry_questions = []
    for question in questions:
        if not isinstance(question, dict):
            continue
        text = str(question.get("question") or question.get("prompt") or question.get("header") or "")
        chosen = answers.get(text) if answers else None
        entry_questions.append({"question": redact(text, 500), "header": redact(str(question.get("header", "")), 60),
                                "options": _clean_options(question.get("options")),
                                "answer": redact(str(chosen), 500) if chosen is not None else None})
    now = datetime.now(timezone.utc)
    entry = {"id": f"A-{now:%Y%m%d-%H%M%S}-{_suffix()}", "time": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
             "agent": agent, "session": session[:64], "questions": entry_questions,
             "response": None if answers else redact(json.dumps(tool_output, ensure_ascii=False)
                                                     if not isinstance(tool_output, str) else tool_output, 1500)}
    root = answers_root()
    root.mkdir(parents=True, exist_ok=True)
    os.chmod(root, 0o700)
    fd = os.open(root / f"{entry['id']}.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(entry, handle, indent=2, ensure_ascii=False)
    return entry


def prune_answers(now: float | None = None) -> int:
    root = answers_root()
    if not root.is_dir():
        return 0
    cutoff = datetime.fromtimestamp(now or time.time(), timezone.utc) - timedelta(days=KEEP_DAYS)
    removed = 0
    for path in root.glob("A-*.json"):
        stamp = path.stem[2:17]
        try:
            when = datetime.strptime(stamp, "%Y%m%d-%H%M%S").replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        if when < cutoff:
            path.unlink()
            removed += 1
    return removed


def load_answer(answer_id: str) -> dict:
    if not ANSWER_ID.match(answer_id):
        raise DecisionError(f"'{answer_id}' is not an answer id (A-YYYYMMDD-HHMMSS-abcd)")
    path = answers_root() / f"{answer_id}.json"
    if not path.is_file():
        raise DecisionError(f"no answer {answer_id} in the answer log (answers are kept {KEEP_DAYS} days)")
    return json.loads(path.read_text(encoding="utf-8"))


def recent_answers(limit: int = 20) -> list[dict]:
    root = answers_root()
    if not root.is_dir():
        return []
    files = sorted(root.glob("A-*.json"), reverse=True)[:limit]
    return [json.loads(p.read_text(encoding="utf-8")) for p in files]


@dataclass(frozen=True)
class Scope:
    name: str
    directory: Path
    owner_directory: Path


def machine_scope() -> Scope:
    return Scope("machine", paths.machine_root() / "decisions", paths.machine_root())


def scope_for(project: str | None, machine: bool) -> Scope:
    if machine:
        return machine_scope()
    todo_scope = todos.project_scope(project) if project else todos.scope_for_directory(Path.cwd())
    if todo_scope.is_machine:
        return machine_scope()
    return Scope(todo_scope.name, todo_scope.owner_directory / PROJECT_DIRECTORY, todo_scope.owner_directory)


def all_scopes() -> list[Scope]:
    scopes = [machine_scope()]
    workspaces = paths.workspaces_root()
    if workspaces.is_dir():
        for project in sorted(p for p in workspaces.iterdir() if p.is_dir() and not p.name.startswith(".")):
            if (project / PROJECT_DIRECTORY).is_dir():
                scopes.append(Scope(f"project:{project.name}", project / PROJECT_DIRECTORY, project))
    return scopes


def validate(data: dict, path: Path, scope: Scope) -> list[str]:
    if set(data) != DECISION_KEYS:
        return [f"keys must be exactly {', '.join(sorted(DECISION_KEYS))}"]
    problems = []
    if not isinstance(data["id"], str) or not DECISION_ID.match(data["id"]):
        problems.append("id must look like D-YYYYMMDD-abcd")
    elif path.name != f"{data['id']}.json":
        problems.append(f"file name must be {data['id']}.json")
    if data["scope"] != scope.name:
        problems.append(f"scope is '{data['scope']}' but the file is in {scope.name}")
    if data["status"] not in ("current", "replaced"):
        problems.append("status must be current or replaced")
    for key in ("question", "chosen", "agent"):
        if not isinstance(data[key], str) or not data[key].strip():
            problems.append(f"{key} must be non-empty text")
    if not isinstance(data["options"], list) or not all(
            isinstance(o, dict) and set(o) == {"label", "description"} for o in data["options"]):
        problems.append("options must be a list of {label, description}")
    if data["recommended"] is not None and not isinstance(data["recommended"], str):
        problems.append("recommended must be text or null")
    if not isinstance(data["notes"], str):
        problems.append("notes must be text")
    if data["replaces"] is not None and (not isinstance(data["replaces"], str) or not DECISION_ID.match(data["replaces"])):
        problems.append("replaces must be a decision id or null")
    if data["answer_id"] is not None and (not isinstance(data["answer_id"], str) or not ANSWER_ID.match(data["answer_id"])):
        problems.append("answer_id must be an answer id or null")
    try:
        datetime.strptime(data["date"], "%Y-%m-%d")
    except (TypeError, ValueError):
        problems.append("date must be YYYY-MM-DD")
    return problems


def scan(scope: Scope) -> tuple[list[dict], list[str]]:
    found, problems = [], []
    if not scope.directory.is_dir():
        return found, problems
    for path in sorted(scope.directory.iterdir()):
        if path.name.startswith("."):
            continue
        if path.suffix != ".json" or not path.is_file():
            problems.append(f"{path}: only decision JSON files belong in {scope.directory}")
            continue
        try:
            data = read_object(path)
        except ConfigError as error:
            problems.append(str(error))
            continue
        bad = validate(data, path, scope)
        if bad:
            problems.append(f"{path}: " + "; ".join(bad))
        else:
            found.append(data)
    ids = {d["id"] for s in all_scopes() for d in _quiet_scan(s)}
    for data in found:
        if data["replaces"] and data["replaces"] not in ids:
            problems.append(f"{scope.directory / (data['id'] + '.json')}: replaces unknown decision {data['replaces']}")
    return found, problems


def _quiet_scan(scope: Scope) -> list[dict]:
    if not scope.directory.is_dir():
        return []
    result = []
    for path in scope.directory.glob("D-*.json"):
        try:
            result.append(read_object(path))
        except ConfigError:
            continue
    return result


def write(data: dict, scope: Scope, create: bool) -> Path:
    path = scope.directory / f"{data['id']}.json"
    problems = validate(data, path, scope)
    if problems:
        raise DecisionError("refusing to write an invalid decision: " + "; ".join(problems))
    if not scope.owner_directory.is_dir():
        raise DecisionError(f"{scope.owner_directory} does not exist")
    if create and path.exists():
        raise DecisionError(f"{path} already exists")
    scope.directory.mkdir(parents=True, exist_ok=True)
    temporary = scope.directory / f".{path.name}.tmp"
    temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if os.geteuid() == 0:
        owner = scope.owner_directory.stat()
        for item in (scope.directory, temporary):
            os.chown(item, owner.st_uid, owner.st_gid)
    os.replace(temporary, path)
    return path


def new_decision_id(scope: Scope) -> str:
    stamp = todos.today().strftime("%Y%m%d")
    for _ in range(20):
        candidate = f"D-{stamp}-{_suffix()}"
        if not (scope.directory / f"{candidate}.json").exists():
            return candidate
    raise DecisionError("could not find a free id")
