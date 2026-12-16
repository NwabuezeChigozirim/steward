import re

from steward import paths, sessions
from steward.shell import calls, git_args, join_cwd, written

NAME = "recount"
SUMMARY = "Nothing changes while a recount waits for the operator's go-ahead"
KINDS = {"shell", "edit", "mcp"}

SCRATCH = re.compile(r"^(/tmp|/var/tmp|/dev)(/|$)|/\.claude/(plans|projects)/")
CODE_WRITES = re.compile(r"write_text|write_bytes|\.write\(|open\([^)]*['\"][wax]|unlink|rmtree|shutil\.(move|copy)|"
                         r"os\.(remove|rename|replace)|writeFile|appendFile")
GIT_READS = {"status", "log", "diff", "show", "fetch", "ls-files", "ls-tree", "ls-remote", "rev-parse", "rev-list",
             "blame", "grep", "describe", "cat-file", "shortlog", "reflog", "merge-base", "config", "remote", "branch",
             "help", "version", "check-ignore", "worktree", "stash", "tag", "for-each-ref", "name-rev", "var"}
GIT_LIST_ONLY = {"branch", "tag", "stash", "worktree", "remote"}
DOCKER_WRITES = {"run", "create", "start", "stop", "restart", "kill", "rm", "rmi", "build", "pull", "push", "cp",
                 "rename", "update", "commit", "load", "import", "tag", "up", "down", "prune", "connect", "disconnect"}
PACKAGES = {"npm", "pnpm", "yarn", "bun", "pip", "pip3", "pipx", "uv", "apt", "apt-get", "dpkg", "snap", "cargo", "gem"}
PACKAGE_WRITES = {"install", "i", "ci", "add", "remove", "rm", "uninstall", "update", "upgrade", "publish", "purge",
                  "link", "sync", "-i"}
GH_WRITES = {"create", "merge", "edit", "close", "reopen", "comment", "review", "delete", "ready", "set", "run", "rerun",
             "cancel", "upload", "archive", "rename", "enable", "disable"}
STEWARD_WRITES = {"new", "create", "deploy", "add", "archive", "clean", "enable", "disable", "update", "build", "open",
                  "purge", "revoke", "remove", "propose", "apply", "fix-ownership", "register", "set", "--install"}
STEWARD_FREE = {"todo", "decisions", "mistake", "help", "status", "doctor"}
MCP_READS = re.compile(r"(?i)(^|[_-])(get|list|search|read|find|query|describe|fetch|inspect|view|show|status|docs|guide|"
                       r"check|preview)([_-]|$)")
MCP_WRITES = re.compile(r"(?i)(^|[_-])(create|update|delete|remove|apply|deploy|write|destructive|insert|send|merge|pause|"
                        r"restore|reset|rebase|publish|edit|reply|upload|submit|cancel|run|start|stop|install|set)([_-]|$)")
SQL_READ = re.compile(r"(?is)^\s*(select|with|show|explain|table)\b(?!.*\b(insert|update|delete|drop|alter|truncate)\b)")

MESSAGE = ("The operator gave an instruction to recount first, and has not given the go-ahead yet. Reading and "
           "investigating are open; changing things is not. Finish looking, then reply with a short recount under the "
           "heading \"My understanding\" and wait for their reply. Scratch files in /tmp are fine.")


def scratch(cwd: str, path: str) -> bool:
    path = join_cwd(cwd, path) or path
    return bool(SCRATCH.search(path)) and not path.startswith((f"{paths.workspaces_root()}/", f"{paths.machine_root()}/"))


def changes(call) -> bool:
    """True when a command changes files, Git, packages, containers, services or something outside."""
    name, args = call.name, call.args
    plain = [a for a in args if not a.startswith("-")]
    first = plain[0] if plain else ""
    targets = written(call) + (plain if name in ("mkdir", "touch", "rmdir") else [])
    if not call.container and any(not scratch(call.cwd, p) for p in targets if "$" not in p):
        return True
    if name == "git":
        rest = git_args(args)[1]
        words = [a for a in rest[1:] if not a.startswith("-")]
        if rest[:1] and rest[0] not in GIT_READS:
            return True
        if rest[:1] == ["config"]:
            return len(words) > 1 and words[0] not in ("get", "list")
        return bool(rest) and rest[0] in GIT_LIST_ONLY and bool(words) and words[0] not in ("list", "show", "get-url")
    if name in ("docker", "docker-compose", "podman"):
        return any(a in DOCKER_WRITES for a in plain[:4]) and first not in ("inspect", "logs", "ps", "exec")
    if name in PACKAGES:
        return bool(set(args[:3]) & PACKAGE_WRITES)
    if name == "gh":
        method = " ".join(args)
        return (first == "api" and bool(re.search(r"(-X|--method)[ =]?(POST|PUT|PATCH|DELETE)|(^| )(-f|-F|--field|--input)\b",
                                                  method))) or (len(plain) > 1 and plain[1] in GH_WRITES)
    if name == "systemctl":
        return first in ("start", "stop", "restart", "reload", "enable", "disable", "mask", "unmask", "daemon-reload")
    if name in ("curl", "wget"):
        text = " ".join(args)
        return bool(re.search(r"(-X|--request)[ =]?(POST|PUT|PATCH|DELETE)|(^| )(-d|--data\S*|-F|--form\S*|-T)\b", text)) \
            and not re.search(r"//(localhost|127\.0\.0\.1)\b", text)
    if name == "steward":
        return first not in STEWARD_FREE and bool(set(args[:3]) & STEWARD_WRITES)
    if re.match(r"python|node|perl|ruby", name):
        return bool(CODE_WRITES.search(call.text)) and "/tmp/" not in call.text
    return name in ("kill", "pkill", "killall", "reboot", "shutdown", "crontab", "ufw") and "-l" not in args


def check(event):
    if not sessions.load(event.agent, event.session)["waiting"]:
        return None
    if event.kind == "edit":
        return None if event.paths and all(scratch(event.cwd, p) for p in event.paths) else MESSAGE
    if event.kind == "mcp":
        server, _, tool = event.tool.removeprefix("mcp__").removeprefix("MCP:").rpartition("__")
        if server.startswith("ccd_"):  # Claude Code's own window, not an outside service
            return None
        query = event.tool_input.get("query") or event.tool_input.get("sql")
        if tool.endswith("execute_sql") and isinstance(query, str):
            return None if SQL_READ.match(query) else MESSAGE
        return MESSAGE if MCP_WRITES.search(tool) and not MCP_READS.search(tool) else None
    return MESSAGE if any(changes(call) for call in calls(event.command, event.cwd)) else None
