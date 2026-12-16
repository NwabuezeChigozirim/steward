import fnmatch
import os
import re

from steward import paths
from steward.shell import calls, compose_args, join_cwd

NAME = "secret-output"
SUMMARY = "Commands must not print secret values into the transcript"
KINDS = {"shell", "read"}

SECRET_NAMES = ("*.env", ".env", ".env.*", "*.token", "*.key", "*.jks", "*.p12", "*.pfx", "id_rsa", "id_ecdsa",
                "id_ed25519", "credentials.json", ".credentials.json", "auth.json", "hosts.yml")
TEMPLATES = (".example", ".sample", ".template", ".dist")
PRINTERS = {"cat", "less", "more", "head", "tail", "bat", "batcat", "nl", "strings", "xxd", "od", "hexdump", "base64",
            "jq", "yq", "cut", "sort", "uniq", "tac", "rev", "column", "paste", "diff"}
# The first plain argument of these is a pattern or script, not a file.
SEARCHERS = {"grep", "egrep", "fgrep", "rg", "ag", "sed", "awk", "gawk", "mawk"}
SCRIPT_OPTIONS = {"-e", "-f", "--regexp", "--file", "--expression"}
VALUE_OPTIONS = {"-A", "-B", "-C", "-m", "-F", "-v", "-d", "-g", "-t", "--include", "--exclude", "--glob", "--type"}
SECRET_VARIABLE = re.compile(r"(?i)token|secret|passw|credential|private|api_?key|_key$|^key$|_url$|dsn|cookie|auth")
QUIET_SEARCH = re.compile(r"-[a-zA-Z]*[cqlL][a-zA-Z]*|--(count|quiet|silent|files-with-matches|files-without-match)")
MASK = re.compile(r"^s(.)=\.\*\$?\1")
NAMES_ONLY = re.compile(r"\^(\[[\w-]+\][*+]?)+=?")
SCREEN = {"/dev/stdout", "/dev/stderr", "/dev/tty"}

FILE = ("This prints a file that holds secrets. Read secret values only inside the command that uses them, never to "
        "the screen. To see which names a file sets, run: cut -d= -f1 <file>")
ENVIRONMENT = ("Printing the whole environment shows tokens, including other agents' session tokens. "
               "Check one variable's presence instead: test -n \"$NAME\" && echo set")


def secret_path(word: str, cwd: str = "") -> bool:
    if word.startswith("-"):
        return False
    name = os.path.basename(word.rstrip("/"))
    if name.endswith(TEMPLATES):
        return False
    if str(paths.secrets_root()) in word or join_cwd(cwd, word).startswith(f"{paths.secrets_root()}/"):
        return True
    return name in (".env*", ".env.*") or any(fnmatch.fnmatch(name, pattern) for pattern in SECRET_NAMES)


def files(call) -> list[str]:
    """The files a printing command reads, leaving out search patterns and scripts."""
    if call.name in PRINTERS:
        return call.reads + [a for a in call.args if not a.startswith("-")]
    if call.name not in SEARCHERS or (call.name == "sed" and any(re.match(r"-[a-zA-Z]*i", a) for a in call.args)):
        return []
    plain, index, scripted = [], 0, False
    while index < len(call.args):
        word = call.args[index]
        if word in SCRIPT_OPTIONS and not (word == "-f" and call.name in ("rg", "ag")):
            scripted = True
            index += 2
        elif word in VALUE_OPTIONS and not (word == "-v" and "awk" not in call.name) \
                and not (word == "-F" and "awk" not in call.name):
            index += 2
        else:
            if not word.startswith("-"):
                plain.append(word)
            index += 1
    return call.reads + (plain if scripted else plain[1:])


def hides_values(call) -> bool:
    """True for a command that shows only names, counts or checksums of what it reads."""
    args = call.args
    if call.name in ("wc", "sha256sum", "sha1sum", "md5sum", "cksum"):
        return True
    if call.name == "cut":
        joined = " ".join(args)
        return bool(re.search(r"-d\s*=", joined) and re.search(r"-f\s*1(?![\d,-])", joined))
    if call.name in ("grep", "egrep", "fgrep", "rg"):
        only = any(re.fullmatch(r"-[a-zA-Z]*o[a-zA-Z]*|--only-matching", a) for a in args)
        return any(QUIET_SEARCH.fullmatch(a) for a in args) or (only and any(NAMES_ONLY.fullmatch(a) for a in args))
    if call.name == "sed":
        return any(MASK.match(a) for a in args)
    if call.name in ("awk", "gawk", "mawk"):
        return "-F=" in args and any(re.fullmatch(r"\s*\{\s*print \$1\s*\}\s*", a) for a in args)
    return False


def shown(call) -> bool:
    """Whether what the command prints can reach the transcript with its values."""
    if hides_values(call) or any(hides_values(stage) for stage in call.stages):
        return False
    if any(path not in SCREEN for path in ([call, *call.stages][-1]).writes):
        return False
    # $(...) hands the value to another command, which is the right way to use it, unless that command prints it.
    return not call.inside or call.inside in ("echo", "printf")


def check_call(call) -> str | None:
    name, args = call.name, call.args
    if name == "steward" and args[:1] == ["mcp-headers"]:
        return ("steward mcp-headers prints a bearer token for the harness. Do not run it. "
                "The harness reads it itself. Use the MCP tools or a steward command.")
    if name in ("docker", "podman") and (args[:1] == ["inspect"] or args[:2] == ["container", "inspect"]):
        formats = [a for i, a in enumerate(args) if a.startswith("--format=") or args[i - 1:i] in (["-f"], ["--format"])]
        environment = any(re.search(r"\.Config(\.Env)?\s*\}|json \.\s*\}", f) for f in formats)
        if not formats or (environment and shown(call)):
            return ("docker inspect prints each container's environment, which holds secrets. "
                    "Use: docker inspect --format '{{json .State}}' <container> (pick the fields you need), "
                    "or steward status.")
    compose = compose_args(name, args)
    if compose and compose[0] == "config" and not any(
            a in ("--no-interpolate", "--services", "--images", "--volumes", "--profiles", "--hash", "-q", "--quiet")
            for a in compose):
        return "docker compose config prints environment values. Use: docker compose config --no-interpolate"
    if not shown(call):
        return None
    if (name in ("env", "printenv", "set") and not args) or (name in ("export", "declare") and args in (["-p"], ["-x"])):
        if call.container:
            return ("Printing a container's environment shows its secrets. Check one variable's presence instead: "
                    "docker exec <container> sh -c 'test -n \"$NAME\" && echo set'")
        return ENVIRONMENT
    if name == "printenv" and any(SECRET_VARIABLE.search(a) for a in args):
        return "This prints a secret value. Check that it is present instead: test -n \"$NAME\" && echo set"
    if any(secret_path(f, call.cwd) for f in files(call)):
        return FILE
    return None


def check(event):
    if event.kind == "read":
        if event.tool_input.get("output_mode") in ("files_with_matches", "count"):
            return None
        return FILE if any(secret_path(p, event.cwd) for p in event.paths) else None
    for call in calls(event.command, event.cwd):
        problem = check_call(call)
        if problem:
            return problem
    return None
