import re

from steward import gitpolicy
from steward.shell import calls, git_args, written

NAME = "git-bypass"
SUMMARY = "Git hooks cannot be skipped and commits use only the operator's identity"
KINDS = {"shell", "edit"}

CODE_WRITES = re.compile(r"write|open\(|unlink|remove|rename|symlink|chmod|copy|>|\brm\b|\bmv\b|\btee\b")
CONFIG_REDIRECT = re.compile(r"^GIT_CONFIG(_GLOBAL|_SYSTEM|_NOSYSTEM)?=")
FIX = "Commits on this machine are the operator's and go through Steward's hooks; commit normally."
MANAGED = f"The Git hooks and the system Git configuration are managed by Steward. {FIX}"


def protected(text: str) -> bool:
    return str(gitpolicy.hooks_dir()) in text or "/etc/gitconfig" in text


def foreign(email: str, allowed: list[str]) -> bool:
    if gitpolicy.AGENT_EMAIL.search(email):
        return True
    return bool(allowed) and email.strip("<> ").lower() not in allowed


def check_variable(word: str, allowed: list[str]) -> str | None:
    match = re.match(r"^GIT_(AUTHOR|COMMITTER)_EMAIL=(.*)$", word)
    if match and foreign(match.group(2), allowed):
        return f"Setting GIT_{match.group(1)}_EMAIL to another identity is not allowed. {FIX}"
    match = re.match(r"^GIT_(AUTHOR|COMMITTER)_NAME=(.*)$", word)
    if match and gitpolicy.AGENT_NAME.match(match.group(2)):
        return f"Setting GIT_{match.group(1)}_NAME to an agent name is not allowed. {FIX}"
    return None


def check_config(words: list[str], allowed: list[str]) -> str | None:
    """git config: reading any key is fine; changing the hooks path or the identity is not."""
    flags = [w for w in words if w.startswith("-")]
    keys = [w for w in words if not w.startswith("-")]
    if any(f.startswith(("--get", "--list")) or f == "-l" for f in flags) or keys[:1] in (["get"], ["list"]):
        return None
    removing = any(f.startswith(("--unset", "--remove-section")) for f in flags) or keys[:1] == ["unset"]
    if keys[:1] in (["set"], ["unset"]):
        keys = keys[1:]
    if not keys or (len(keys) == 1 and not removing):
        return None
    if keys[0] == "core.hookspath":
        return f"core.hooksPath is managed by Steward; changing it skips the authorship hooks. {FIX}"
    if keys[0] == "user.email" and len(keys) > 1 and foreign(keys[1], allowed):
        return f"user.email may only be one of the operator's emails. {FIX}"
    if keys[0] == "user.name" and len(keys) > 1 and gitpolicy.AGENT_NAME.match(" ".join(keys[1:])):
        return f"user.name may not be an agent name. {FIX}"
    return None


def check_git(call, allowed: list[str]) -> str | None:
    options, rest = git_args(call.args)
    for option, value in options:
        value = value.lower()
        if option in ("-c", "--config-env") and value.startswith("core.hookspath"):
            return f"Redirecting core.hooksPath skips the authorship hooks. {FIX}"
        if option == "-c" and value.startswith("user.email=") and foreign(value.split("=", 1)[1], allowed):
            return f"Committing as another identity is not allowed. {FIX}"
    if any(CONFIG_REDIRECT.match(a) for a in call.assigns):
        return f"Pointing Git at another configuration skips the authorship hooks. {FIX}"
    lowered = [a.lower() for a in rest]
    for index, arg in enumerate(lowered):
        author = arg.split("=", 1)[1] if arg.startswith("--author=") else \
            lowered[index + 1] if arg == "--author" and index + 1 < len(lowered) and lowered[0] == "commit" else ""
        if author and foreign(author.split("<")[-1], allowed):
            return f"Committing with another author is not allowed. {FIX}"
    if lowered[:1] == ["push"] and "--no-verify" in lowered:
        return "git push --no-verify skips the pre-push authorship check. It needs the operator's explicit instruction."
    if lowered[:1] == ["config"]:
        return check_config(lowered[1:], allowed)
    return None


def check(event):
    if event.kind == "edit":
        return MANAGED if any(protected(p) for p in event.paths) else None
    if "git" not in event.command.lower() and not protected(event.command):
        return None
    allowed = gitpolicy.allowed_emails()
    for call in calls(event.command, event.cwd):
        for word in call.assigns + (call.args if call.name == "export" else []):
            problem = check_variable(word, allowed)
            if not problem and call.name == "export" and CONFIG_REDIRECT.match(word):
                problem = f"Pointing Git at another configuration skips the authorship hooks. {FIX}"
            if problem:
                return problem
        if call.name == "git":
            problem = check_git(call, allowed)
            if problem:
                return problem
        if any(protected(p) for p in written(call)):
            return MANAGED
        if call.text and re.match(r"python|node|perl|ruby", call.name) and protected(call.text) \
                and CODE_WRITES.search(call.text):
            return MANAGED
    return None
