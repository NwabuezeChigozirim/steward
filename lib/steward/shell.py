"""Split a shell command line into simple commands well enough for guards. It is a guide, not a parser."""

import os
import re
import shlex

SEPARATORS = re.compile(r"\s*(?:&&|\|\||;|\||\n)\s*")
WRAPPERS = {"sudo", "nohup", "time", "exec", "nice", "ionice", "stdbuf", "runuser", "timeout", "systemd-run"}


def segments(command: str) -> list[list[str]]:
    result = []
    for part in SEPARATORS.split(command):
        if not part.strip():
            continue
        try:
            words = shlex.split(part, comments=True)
        except ValueError:
            words = part.split()
        if words:
            result.append(words)
    return result


def program(words: list[str]) -> tuple[str, list[str]]:
    """Return the program name and its arguments, skipping wrappers and VAR=value prefixes."""
    index = 0
    while index < len(words):
        word = words[index]
        name = os.path.basename(word)
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", word):
            index += 1
        elif name in WRAPPERS:
            index += 1
            while index < len(words) and words[index].startswith("-"):
                index += 2 if words[index] in ("-u", "-p", "-s", "-k", "--property") else 1
        else:
            return name, words[index + 1:]
    return "", []


def approved(command: str, guard: str) -> bool:
    """True when the command starts with STEWARD_APPROVED=<guard>, the logged override for operator-approved actions."""
    return re.match(rf"^\s*STEWARD_APPROVED={re.escape(guard)}(\s|$)", command) is not None
