import os
import re

from steward import paths
from steward.shell import approved, program, segments

NAME = "destructive"
SUMMARY = "Irreversible deletions wait for the operator's approval"
KINDS = {"shell"}
OVERRIDABLE = True

SQL_DESTRUCTION = re.compile(r"(?i)\b(drop\s+(database|schema|table)|truncate\s+(table\s+)?\w)")


def protected() -> set[str]:
    roots = {"/", "/etc", "/var", "/var/lib", "/var/lib/docker", "/data", "/home", "/root", "/opt", "/usr", "/boot",
             "/srv", "/bin", "/lib", "~", "$HOME", "*", "/*"}
    for path in (paths.machine_root(), paths.state_root(), paths.secrets_root(), paths.backups_root(),
                 paths.workspaces_root(), paths.admin_home()):
        roots.add(str(path))
    workspaces = paths.workspaces_root()
    if workspaces.is_dir():
        roots.update(str(p) for p in workspaces.iterdir() if p.is_dir())
    return roots


def message(what: str) -> str:
    return (f"{what} cannot be undone. Stop and ask the operator first, naming exactly what would be lost and how "
            f"to get it back. If the operator approves this exact command, run it prefixed with "
            f"STEWARD_APPROVED={NAME}; the override is logged.")


def check(event):
    if approved(event.command, NAME):
        return None
    targets = protected()
    for words in segments(event.command):
        name, args = program(words)
        if name == "docker" and args[:2] in (["volume", "rm"], ["volume", "prune"], ["system", "prune"]):
            return message(f"docker {' '.join(args[:2])} deletes data")
        if name == "rm" and any(re.fullmatch(r"-[a-zA-Z]*[rR][a-zA-Z]*|--recursive", a) for a in args):
            for target in (a for a in args if not a.startswith("-")):
                normal = target.rstrip("/") or "/"
                if normal in targets or os.path.normpath(normal) in targets:
                    return message(f"Recursively deleting {target}")
        if name == "pg_restore" and any(a in ("-c", "--clean") or a.startswith("--clean") for a in args):
            return message("pg_restore --clean drops objects and can silently change grants; it")
        if name in ("dropdb", "mkfs", "wipefs") or name.startswith("mkfs."):
            return message(f"{name}")
        if name == "dd" and any(a.startswith("of=/dev/") for a in args):
            return message("Writing to a raw device")
    if re.search(r"\b(psql|mysql|mariadb|sqlite3|prisma)\b", event.command) and SQL_DESTRUCTION.search(event.command):
        return message("Dropping or truncating database objects")
    return None
