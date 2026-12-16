import os
import re

from steward import paths
from steward.shell import approved, calls, compose_args, git_args, join_cwd

NAME = "destructive"
SUMMARY = "Irreversible deletions wait for the operator's approval"
KINDS = {"shell"}
OVERRIDABLE = True

SQL_DESTRUCTION = re.compile(r"(?i)\b(drop\s+(database|schema|table)|truncate\s+(table\s+)?\w)")
FIND_FILTERS = {"-name", "-iname", "-path", "-ipath", "-regex", "-iregex", "-mtime", "-mmin", "-newer", "-size",
                "-empty", "-user", "-newermt"}
FORCE = re.compile(r"--force|-[a-zA-Z]*f[a-zA-Z]*|--mirror")


def protected() -> set[str]:
    roots = {"/", "/etc", "/var", "/var/lib", "/var/lib/docker", "/data", "/home", "/root", "/opt", "/usr", "/boot",
             "/srv", "/bin", "/lib"}
    for path in (paths.machine_root(), paths.state_root(), paths.secrets_root(), paths.backups_root(),
                 paths.workspaces_root(), paths.admin_home()):
        roots.add(str(path))
    workspaces = paths.workspaces_root()
    if workspaces.is_dir():
        roots.update(str(p) for p in workspaces.iterdir() if p.is_dir())
    return roots


def in_workspaces(path: str) -> bool:
    root = str(paths.workspaces_root())
    return path == root or path.startswith(root + "/")


def loses(target: str, cwd: str, roots: set[str]) -> bool:
    """Whether deleting target would remove a protected folder, everything in it, or a project's Git history."""
    everything = os.path.basename(target) in ("*", ".*")
    folder = os.path.dirname(target) or "." if everything else target
    path = join_cwd(cwd, folder)
    if not path:
        return everything and folder == "."
    return path in roots or (os.path.basename(path) == ".git" and in_workspaces(path))


def message(what: str) -> str:
    return (f"{what} cannot be undone. Stop and ask the operator first, naming exactly what would be lost and how "
            f"to get it back. If the operator approves this exact command, run it prefixed with "
            f"STEWARD_APPROVED={NAME}; the override is logged.")


def check_git(call) -> str | None:
    options, rest = git_args(call.args)
    folder = call.cwd
    for option, value in options:
        if option == "-C":
            folder = join_cwd(folder, value)
    flags = [a for a in rest[1:] if a.startswith("-")]
    if rest[:1] == ["clean"] and any(FORCE.fullmatch(f) for f in flags) and in_workspaces(folder) \
            and not any(f == "--dry-run" or re.fullmatch(r"-[a-zA-Z]*n[a-zA-Z]*", f) for f in flags):
        return message("git clean deletes files Git never stored, such as .env and new work; it")
    if rest[:1] == ["push"]:
        targets = [a for a in rest[1:] if not a.startswith("-")][1:]
        main = any(re.search(r"(^|[:/+])(main|master)$", t) for t in targets)
        if "--mirror" in flags or (main and (any(FORCE.fullmatch(f) for f in flags)
                                             or any(t.startswith("+") for t in targets))):
            return message("Force-pushing the main branch overwrites shared history and")
    return None


def check(event):
    if approved(event.command, NAME):
        return None
    roots = protected()
    for call in calls(event.command, event.cwd):
        name, args = call.name, call.args
        if name == "docker" and args[:2] in (["volume", "rm"], ["volume", "prune"], ["system", "prune"]):
            return message(f"docker {' '.join(args[:2])} deletes data; it")
        compose = compose_args(name, args)
        if compose and compose[0] == "down" and ("-v" in compose or "--volumes" in compose):
            return message("docker compose down -v deletes the project's volumes; it")
        roots_here = set() if call.container else roots
        if name == "rm" and any(re.fullmatch(r"-[a-zA-Z]*[rR][a-zA-Z]*|--recursive", a) for a in args):
            for target in (a for a in args if not a.startswith("-")):
                if roots_here and loses(target, call.cwd, roots_here):
                    return message(f"Recursively deleting {target}")
        if name == "find" and roots_here and not FIND_FILTERS & set(args) and (
                "-delete" in args or any(args[i:i + 2] == ["-exec", "rm"] for i in range(len(args)))):
            starts = []
            for word in args:
                if word.startswith(("-", "(", "!")):
                    break
                starts.append(word)
            for start in starts or ["."]:
                if loses(start, call.cwd, roots_here):
                    return message(f"Deleting everything under {start}")
        if name == "git":
            problem = check_git(call)
            if problem:
                return problem
        if name == "pg_restore" and any(a in ("-c", "--clean") or a.startswith("--clean") for a in args):
            return message("pg_restore --clean drops objects and can silently change grants; it")
        if name in ("dropdb", "mkfs", "wipefs") or name.startswith("mkfs."):
            return message(f"{name}")
        if name == "dd" and any(a.startswith("of=/dev/") for a in args):
            return message("Writing to a raw device")
    if re.search(r"\b(psql|mysql|mariadb|sqlite3|prisma)\b", event.command) and SQL_DESTRUCTION.search(event.command):
        return message("Dropping or truncating database objects")
    return None
