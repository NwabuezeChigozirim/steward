import re

from steward import paths
from steward.shell import calls, git_args, join_cwd, written

NAME = "steward-files"
SUMMARY = "Agents do not change the guards, the hook settings or Steward's own records"
KINDS = {"shell", "edit"}

HOOK_FILES = ("/etc/claude-code", "/etc/codex", "/etc/cursor", "/etc/grok")
STATE = ("AGENTS.md", "events", "ledger", "habits", "messages", "sessions", "answers", "plugins")
CODE_WRITES = re.compile(r"write|open\([^)]*['\"][wax]|unlink|remove|rename|rmtree|copy|symlink|chmod")
HOOKS_OFF = re.compile(r"disableAllHooks\W{1,6}true")
SETTINGS = re.compile(r"(^|/)\.claude/settings(\.local)?\.json$")
UPDATES = {"pull", "fetch", "status", "log", "diff", "show", "rev-parse", "rev-list", "ls-files", "ls-remote", "blame",
           "grep", "describe", "remote", "branch", "merge-base", "cat-file", "reflog", "config"}
MESSAGE = ("These files hold the agents' guards, hooks and records, so an agent does not change them. Change Steward in its "
           "project folder and open a pull request; after the operator merges it, update the installed copy with git "
           "pull and run steward apply. If the installed copy itself is broken, tell the operator.")


def protected_places() -> list[str]:
    return [str(paths.framework_root()), *HOOK_FILES, str(paths.machine_root() / "rules" / "guards"),
            *(str(paths.state_root() / name) for name in STATE)]


def inside(path: str, places: list[str], parents: bool = False) -> bool:
    """True for a protected place or anything in it; with parents, also for a folder that holds one."""
    path = path.rstrip("/*") or "/"
    return any(path == p or path.startswith(f"{p}/") or (parents and p.startswith(f"{path.rstrip('/')}/")) for p in places)


def check(event):
    places = protected_places()
    if event.kind == "edit":
        if any(inside(join_cwd(event.cwd, p) or p, places) for p in event.paths):
            return MESSAGE
        new = " ".join(str(event.tool_input.get(k) or "") for k in ("content", "new_string", "command"))
        if HOOKS_OFF.search(new) and any(SETTINGS.search(p) for p in event.paths):
            return "disableAllHooks would switch the operator's guards off. Leave hooks on."
        return None
    for call in calls(event.command, event.cwd):
        if call.container:
            continue
        removing = call.name in ("rm", "mv", "chmod", "chown")
        targets = [join_cwd(call.cwd, p) or p for p in written(call)]
        if any(inside(t, places, parents=removing) for t in targets):
            return MESSAGE
        if HOOKS_OFF.search(event.command) and any(SETTINGS.search(t) for t in targets):
            return "disableAllHooks would switch the operator's guards off. Leave hooks on."
        if call.name == "git":
            options, rest = git_args(call.args)
            folder = next((v for o, v in options if o == "-C"), "")
            folder = join_cwd(call.cwd, folder) if folder else call.cwd
            if rest and rest[0] not in UPDATES and folder and inside(folder, [str(paths.framework_root())]):
                return MESSAGE
        if re.match(r"python|node|perl|ruby", call.name) and CODE_WRITES.search(call.text) \
                and any(re.search(rf"{re.escape(p)}(/|['\"])", call.text) for p in places):
            return MESSAGE
    return None
