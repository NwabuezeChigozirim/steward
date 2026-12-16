"""Workspaces (D66-D68): a registry of projects, how they are created, kept and archived.

config/workspaces.json:

    {"user": "projects", "github_owner": "your-account", "stale_days": 7,
     "ignore": [{"name": "tools", "why": "shared tool downloads"}],
     "cache_dirs": ["node_modules", ".next", "target", "__pycache__", ".pytest_cache", ".turbo", ".parcel-cache"]}

Each project has <workspace>/.steward/project.json:

    {"name": "shop", "purpose": "...", "status": "active", "owner": "operator",
     "remote_required": true, "remote_why": null}

A folder that only holds several repositories also says "group": true; each repository in it is checked instead.
"""

import json
import os
import pwd
import re
import subprocess
import time
from pathlib import Path

from steward import gitpolicy, paths
from steward.config import ConfigError, read_object, read_optional

SLUG = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
PROJECT_KEYS = {"name", "purpose", "status", "owner", "remote_required", "remote_why"}
DEFAULT_CACHES = ["node_modules", ".next", "target", "__pycache__", ".pytest_cache", ".turbo", ".parcel-cache",
                  ".gradle"]


def settings() -> dict:
    path = paths.config_file("workspaces")
    data = read_optional(path, {"user", "github_owner", "stale_days", "ignore", "cache_dirs"})
    user = data.get("user", "projects")
    if not isinstance(user, str) or not re.match(r"^[a-z_][a-z0-9_-]*$", user):
        raise ConfigError(f"{path}: user must be an account name")
    stale = data.get("stale_days", 7)
    if not isinstance(stale, int) or isinstance(stale, bool) or not 1 <= stale <= 365:
        raise ConfigError(f"{path}: stale_days must be a whole number from 1 to 365")
    ignore = data.get("ignore", [])
    if not isinstance(ignore, list) or not all(isinstance(i, dict) and set(i) == {"name", "why"} for i in ignore):
        raise ConfigError(f"{path}: ignore must be a list of {{name, why}}")
    caches = data.get("cache_dirs", DEFAULT_CACHES)
    if not isinstance(caches, list) or not all(isinstance(c, str) and c and "/" not in c and c not in (".", "..", ".git")
                                               for c in caches):
        raise ConfigError(f"{path}: cache_dirs must be plain directory names (never .git)")
    owner = data.get("github_owner")
    if owner is not None and (not isinstance(owner, str) or not re.match(r"^[A-Za-z0-9-]+$", owner)):
        raise ConfigError(f"{path}: github_owner must be a GitHub account or organisation name")
    return {"user": user, "github_owner": owner, "stale_days": stale, "ignore": {i["name"] for i in ignore},
            "cache_dirs": caches}


def project_file(project: Path) -> Path:
    return project / ".steward" / "project.json"


def validate_project(data: dict, folder: Path) -> list[str]:
    if set(data) - {"group"} != PROJECT_KEYS:
        return [f"keys must be exactly {', '.join(sorted(PROJECT_KEYS))}, and group when it applies"]
    problems = []
    if not isinstance(data.get("group", False), bool):
        problems.append("group must be true or false")
    if data["name"] != folder.name:
        problems.append(f"name must be the folder name '{folder.name}'")
    for key in ("purpose", "owner"):
        if not isinstance(data[key], str) or not data[key].strip():
            problems.append(f"{key} must be text")
    if data["status"] not in ("active", "archived"):
        problems.append("status must be active or archived")
    if not isinstance(data["remote_required"], bool):
        problems.append("remote_required must be true or false")
    elif not data["remote_required"] and not (isinstance(data["remote_why"], str) and data["remote_why"].strip()):
        problems.append("a project without a remote must say why in remote_why")
    return problems


def load_project(folder: Path) -> dict:
    data = read_object(project_file(folder))
    problems = validate_project(data, folder)
    if problems:
        raise ConfigError(f"{project_file(folder)}: " + "; ".join(problems))
    return data


def folders() -> list[Path]:
    root = paths.workspaces_root()
    return sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")) if root.is_dir() else []


def git(folder: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-c", "safe.directory=*", "-C", str(folder), *args], capture_output=True,
                          text=True, timeout=60)


def git_exception() -> str:
    """The safe.directory value that lets every account's Git work in all workspaces (D108)."""
    return f"{paths.workspaces_root()}/*"


def git_exception_set() -> bool:
    return git_exception() in gitpolicy.system_get("safe.directory", all_values=True)


def repositories(root: Path, depth: int = 3) -> list[Path]:
    """Every Git repository or worktree under root, nested ones included, down to depth folders below it."""
    found = []
    for directory, subdirectories, files in os.walk(root):
        path = Path(directory)
        if ".git" in subdirectories or ".git" in files:
            found.append(path)
        level = len(path.relative_to(root).parts)
        subdirectories[:] = [] if level >= depth else sorted(
            d for d in subdirectories if d != ".git" and d not in DEFAULT_CACHES)
    return found


def refused_repositories(root: Path) -> list[Path]:
    """Repositories where plain Git, with no override, stops because another account owns them."""
    refused = []
    for repo in repositories(root):
        result = subprocess.run(["git", "-C", str(repo), "rev-parse", "--git-dir"], capture_output=True, text=True,
                                timeout=60, env={**os.environ, "LC_ALL": "C"})
        if result.returncode != 0 and "dubious ownership" in result.stderr:
            refused.append(repo)
    return refused


def git_state(folder: Path, now: float | None = None) -> dict:
    """Remote, unpushed commits and the age in days of the oldest uncommitted change."""
    if not (folder / ".git").exists():
        return {"git": False}
    now = now or time.time()
    remotes = git(folder, "remote").stdout.split()
    status = git(folder, "status", "--porcelain", "-z").stdout
    oldest = None
    for record in filter(None, status.split("\0")):
        path = folder / record[3:]
        try:
            age = (now - path.stat().st_mtime) / 86400
        except OSError:
            continue
        oldest = age if oldest is None else max(oldest, age)
    unpushed, unpushed_age = 0, None
    if remotes:
        log = git(folder, "log", "--branches", "--not", "--remotes", "--format=%ct").stdout.split()
        unpushed = len(log)
        if log:
            unpushed_age = (now - min(int(t) for t in log)) / 86400
    return {"git": True, "remotes": remotes, "uncommitted_days": oldest, "unpushed": unpushed,
            "unpushed_days": unpushed_age}


def registry_problems(config: dict, now: float | None = None) -> list[tuple[str, str, str]]:
    problems = []
    for folder in folders():
        if folder.name in config["ignore"]:
            continue
        if not project_file(folder).is_file():
            problems.append((str(folder), "is not registered as a project",
                             f"Register it: steward project register {folder.name} --purpose \"...\" (or list it under "
                             "ignore in config/workspaces.json with a reason)"))
            continue
        try:
            project = load_project(folder)
        except ConfigError as error:
            problems.append((str(folder), str(error), "Fix .steward/project.json"))
            continue
        if project["status"] != "active":
            continue
        if project.get("group"):
            members = repositories(folder)
            if not members:
                problems.append((str(folder), "is registered as a group but holds no repository",
                                 f"Undo it: steward project group {folder.name} --undo --remote-why \"...\""))
            for member in members:
                problems += repository_problems(member, project, config["stale_days"], now,
                                                "Add a private remote to it")
            continue
        if not (folder / ".git").exists():
            problems.append((str(folder), "is an active project without Git",
                             f"Put it under version control: git init in {folder}, then commit. If it only holds "
                             f"other repositories: steward project group {folder.name}"))
            continue
        problems += repository_problems(folder, project, config["stale_days"], now,
                                        f"Add a private remote (steward project remote {folder.name})")
    return problems


def repository_problems(repo: Path, project: dict, stale: int, now: float | None, add: str,
                        ) -> list[tuple[str, str, str]]:
    state = git_state(repo, now)
    problems = []
    if project["remote_required"] and not state["remotes"]:
        problems.append((str(repo), "has no remote, so its only copy is on this machine",
                         f"{add}, or set remote_required false with a reason"))
    if state["uncommitted_days"] is not None and state["uncommitted_days"] > stale:
        problems.append((str(repo), f"has uncommitted work {int(state['uncommitted_days'])} days old",
                         "Commit and push it, or ask the operator whether to drop it"))
    if state["unpushed_days"] is not None and state["unpushed_days"] > stale:
        problems.append((str(repo), f"has {state['unpushed']} commits not pushed for "
                         f"{int(state['unpushed_days'])} days", "Push them"))
    return problems


def owned_by_others(folder: Path, user: str, limit: int = 5000) -> list[Path]:
    uid = pwd.getpwnam(user).pw_uid
    found = []
    for directory, subdirectories, files in os.walk(folder):
        subdirectories[:] = [d for d in subdirectories if d not in ("node_modules",)]
        for name in [*subdirectories, *files]:
            path = Path(directory) / name
            try:
                if path.lstat().st_uid != uid:
                    found.append(path)
            except OSError:
                continue
            if len(found) >= limit:
                return found
    return found


def not_editable(folder: Path, user: str) -> list[Path]:
    """Files and folders of another account that user cannot write, ACLs included. Git objects are read-only by
    design, so only their folders count."""
    prefix = ["runuser", "-u", user, "--"] if pwd.getpwuid(os.geteuid()).pw_name != user else []
    result = subprocess.run([*prefix, "find", str(folder), "-name", "node_modules", "-prune", "-o", "!", "-user", user,
                             "!", "-type", "l", "!", "-writable", "!", "(", "-type", "f", "-path",
                             "*/.git/objects/*", ")", "-print0"], capture_output=True, timeout=300, cwd="/")
    return [Path(os.fsdecode(p)) for p in result.stdout.split(b"\0") if p]


def caches(folder: Path, names: list[str]) -> list[Path]:
    found = []
    for directory, subdirectories, _ in os.walk(folder):
        if ".git" in subdirectories:
            subdirectories.remove(".git")
        for name in list(subdirectories):
            if name in names:
                found.append(Path(directory) / name)
                subdirectories.remove(name)
    return found


def size(path: Path) -> int:
    result = subprocess.run(["du", "-sb", str(path)], capture_output=True, text=True, timeout=600)
    try:
        return int(result.stdout.split()[0])
    except (IndexError, ValueError):
        return 0


def human(count: int) -> str:
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if count < 1024 or unit == "TiB":
            return f"{count:.0f} {unit}" if unit == "B" else f"{count:.1f} {unit}"
        count /= 1024
    return str(count)


def write_project(folder: Path, data: dict, user: str) -> None:
    problems = validate_project(data, folder)
    if problems:
        raise ConfigError("refusing to write an invalid project.json: " + "; ".join(problems))
    target = project_file(folder)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    if os.geteuid() == 0:
        account = pwd.getpwnam(user)
        for item in (target.parent, target):
            os.chown(item, account.pw_uid, account.pw_gid)
