import fnmatch
import os

from steward import paths
from steward.shell import program, segments

NAME = "secret-output"
SUMMARY = "Commands must not print secret values into the transcript"
KINDS = {"shell"}

SECRET_NAMES = ("*.env", ".env", ".env.*", "*.token", "*.key", "*.jks", "*.p12", "*.pfx", "id_rsa", "id_ecdsa",
                "id_ed25519", "credentials.json", ".credentials.json", "auth.json", "hosts.yml")
TEMPLATES = (".example", ".sample", ".template", ".dist")
PRINTERS = {"cat", "less", "more", "head", "tail", "bat", "batcat", "nl", "strings", "xxd", "od", "base64", "jq",
            "grep"}


def secret_path(word: str) -> bool:
    if word.startswith("-"):
        return False
    name = os.path.basename(word.rstrip("/"))
    if name.endswith(TEMPLATES):
        return False
    if str(paths.secrets_root()) in word:
        return True
    return any(fnmatch.fnmatch(name, pattern) for pattern in SECRET_NAMES)


def check(event):
    for words in segments(event.command):
        name, args = program(words)
        if name == "steward" and args[:1] == ["mcp-headers"]:
            return ("steward mcp-headers prints a bearer token for the harness. Do not run it. "
                    "The harness reads it itself. Use the MCP tools or a steward command.")
        if name == "docker" and args[:1] == ["inspect"] and not any(
                a in ("-f", "--format") or a.startswith("--format=") for a in args):
            return ("docker inspect prints each container's environment, which holds secrets. "
                    "Use: docker inspect --format '{{json .State}}' <container> (pick the fields you need), "
                    "or steward status.")
        if name == "docker" and args[:2] == ["compose", "config"] and "--no-interpolate" not in args:
            return "docker compose config prints environment values. Use: docker compose config --no-interpolate"
        if name == "docker" and "exec" in args[:2] and any(a in ("env", "printenv") for a in args[2:]):
            return ("Printing a container's environment shows its secrets. Check one variable's presence instead: "
                    "docker exec <container> sh -c 'test -n \"$NAME\" && echo set'")
        if name in ("env", "printenv") and not args:
            return ("Printing the whole environment shows tokens, including other agents' session tokens. "
                    "Check one variable's presence instead: test -n \"$NAME\" && echo set")
        if name in PRINTERS and any(secret_path(a) for a in args):
            return ("This prints a file that holds secrets. Read secret values only inside the command that uses "
                    "them, never to the screen; to see what a file contains, list its key names without values.")
    return None
