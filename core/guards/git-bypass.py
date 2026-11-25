import re

from steward import gitpolicy
from steward.shell import program, segments

NAME = "git-bypass"
SUMMARY = "Git hooks cannot be skipped and commits use only the operator's identity"
KINDS = {"shell", "edit"}

WRITES = re.compile(r"(>|\brm\b|\bmv\b|\bcp\b|\btee\b|\bsed\s+-i|\bchmod\b|\bln\b|\binstall\b)")
FIX = "Commits on this machine are the operator's and go through Steward's hooks; commit normally."


def protected(text: str) -> bool:
    return str(gitpolicy.hooks_dir()) in text or "/etc/gitconfig" in text


def foreign(email: str, allowed: list[str]) -> bool:
    if gitpolicy.AGENT_EMAIL.search(email):
        return True
    return bool(allowed) and email.strip("<> ").lower() not in allowed


def check(event):
    if event.kind == "edit":
        if any(protected(p) for p in event.paths):
            return f"The Git hooks and the system Git configuration are managed by Steward. {FIX}"
        return None
    allowed = gitpolicy.allowed_emails()
    for words in segments(event.command):
        for word in words:
            match = re.match(r"^GIT_(AUTHOR|COMMITTER)_EMAIL=(.*)$", word)
            if match and foreign(match.group(2), allowed):
                return f"Setting GIT_{match.group(1)}_EMAIL to another identity is not allowed. {FIX}"
            match = re.match(r"^GIT_(AUTHOR|COMMITTER)_NAME=(.*)$", word)
            if match and gitpolicy.AGENT_NAME.match(match.group(2)):
                return f"Setting GIT_{match.group(1)}_NAME to an agent name is not allowed. {FIX}"
        name, args = program(words)
        if name != "git":
            continue
        lowered = [a.lower() for a in args]
        for index, arg in enumerate(lowered):
            value = lowered[index + 1] if index + 1 < len(lowered) else ""
            if arg == "-c" and value.startswith("core.hookspath"):
                return f"Redirecting core.hooksPath skips the authorship hooks. {FIX}"
            if arg == "-c" and value.startswith("user.email=") and foreign(value.split("=", 1)[1], allowed):
                return f"Committing as another identity is not allowed. {FIX}"
            if arg.startswith("--author=") and foreign(arg.split("<")[-1], allowed):
                return f"Committing with another author is not allowed. {FIX}"
        if lowered[:1] == ["push"] and "--no-verify" in lowered:
            return "git push --no-verify skips the pre-push authorship check. It needs the operator's explicit instruction."
        if lowered[:1] == ["config"]:
            keys = [a for a in lowered[1:] if not a.startswith("-")]
            if keys and keys[0] == "core.hookspath":
                return f"core.hooksPath is managed by Steward; changing it skips the authorship hooks. {FIX}"
            if keys and keys[0] == "user.email" and len(keys) > 1 and foreign(keys[1], allowed):
                return f"user.email may only be one of the operator's emails. {FIX}"
            if keys and keys[0] == "user.name" and len(keys) > 1 and gitpolicy.AGENT_NAME.match(" ".join(keys[1:])):
                return f"user.name may not be an agent name. {FIX}"
    if protected(event.command) and WRITES.search(event.command):
        return f"The Git hooks and the system Git configuration are managed by Steward. {FIX}"
    return None
