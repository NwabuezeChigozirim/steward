"""Commit authorship rules shared by the Git hooks, the guards and the checks (D45-D47).

The operator's identities live in the system Git configuration, written there by the commit-authorship
installer from the machine repository's config/identity.json:

    [user] name = ..., email = ..., useConfigOnly = true
    [steward] allowedEmail = <each of the operator's emails>
"""

import os
import re
import subprocess
from pathlib import Path

from steward import paths
from steward.config import ConfigError, read_object

ATTRIBUTION_LINE = re.compile(
    r"^[\s'\"]*co-authored-by:[^\n]*(claude|cursor|codex|copilot|devin|anthropic\.com|openai\.com|cursoragent)[^\n]*$"
    r"|^[^\n]*generated with[\s\[]*(claude code|cursor|codex|copilot)[^\n]*$",
    re.I | re.M)
AGENT_NAME = re.compile(r"^(claude|cursor|codex|copilot|devin|cursor agent)([\s-]+(agent|code|bot))?$", re.I)
AGENT_EMAIL = re.compile(r"@(anthropic|cursor|openai)\.com$|cursoragent|@users\.noreply\.cursor\.com$", re.I)


def strip_attribution(message: str) -> tuple[str, list[str]]:
    """Remove agent attribution lines. Returns the new message and the lines removed."""
    removed = [m.group(0).strip() for m in ATTRIBUTION_LINE.finditer(message)]
    if not removed:
        return message, []
    cleaned = ATTRIBUTION_LINE.sub("", message)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).rstrip() + "\n"
    return cleaned, removed


def has_attribution(text: str) -> bool:
    return ATTRIBUTION_LINE.search(text) is not None


def allowed_emails() -> list[str]:
    """The operator's emails from the system Git configuration; empty when not installed."""
    result = subprocess.run(["git", "config", "--system", "--get-all", "steward.allowedEmail"],
                            capture_output=True, text=True)
    return [line.strip().lower() for line in result.stdout.splitlines() if line.strip()]


def split_ident(ident: str) -> tuple[str, str]:
    name, _, rest = ident.partition(" <")
    return name.strip(), rest.split(">", 1)[0].strip()


def identity_problem(name: str, email: str, allowed: list[str]) -> str | None:
    if AGENT_NAME.match(name.strip()) or AGENT_EMAIL.search(email):
        return f"'{name} <{email}>' is an agent identity"
    if allowed and email.lower() not in allowed:
        return f"'{name} <{email}>' is not one of the operator's identities ({', '.join(allowed)})"
    return None


HOOK_NAMES = ("applypatch-msg", "commit-msg", "fsmonitor-watchman", "post-applypatch", "post-checkout", "post-commit",
              "post-index-change", "post-merge", "post-receive", "post-rewrite", "post-update", "pre-applypatch",
              "pre-auto-gc", "pre-commit", "pre-merge-commit", "pre-push", "pre-rebase", "pre-receive",
              "prepare-commit-msg", "proc-receive", "push-to-checkout", "reference-transaction", "sendemail-validate",
              "update")
CHECKED_HOOKS = ("prepare-commit-msg", "commit-msg", "pre-push")
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def hooks_dir() -> Path:
    return Path(os.environ.get("STEWARD_GIT_HOOKS_DIR", "/usr/local/lib/steward-git-hooks"))


def load_identity() -> dict:
    """The operator's identity from config/identity.json: name, email and other_emails."""
    path = paths.config_file("identity")
    if not path.exists():
        raise ConfigError(f"{path} does not exist; it names the operator's Git identity")
    data = read_object(path, {"name", "email", "other_emails"})
    if not isinstance(data.get("name"), str) or not data["name"].strip():
        raise ConfigError(f"{path}: name must be text")
    others = data.get("other_emails", [])
    emails = [data.get("email")] + (others if isinstance(others, list) else [None])
    if not all(isinstance(e, str) and EMAIL.match(e) for e in emails):
        raise ConfigError(f"{path}: email and other_emails must be email addresses")
    if is_agent_identity(data["name"], emails):
        raise ConfigError(f"{path}: the operator identity cannot be an agent identity")
    return {"name": data["name"].strip(), "email": data["email"], "other_emails": others}


def is_agent_identity(name: str, emails: list[str]) -> bool:
    return bool(AGENT_NAME.match(name.strip())) or any(AGENT_EMAIL.search(e) for e in emails)


def rendered_dispatch() -> str:
    template = (paths.framework_root() / "capabilities" / "commit-authorship" / "hooks" / "_dispatch").read_text()
    return template.replace("@STEWARD_LIB@", str(paths.framework_root() / "lib"))


def delegate_script() -> str:
    return (paths.framework_root() / "capabilities" / "commit-authorship" / "hooks" / "_delegate").read_text()


def hook_target(name: str) -> str:
    return "_dispatch" if name in CHECKED_HOOKS else "_delegate"


def system_get(key: str, all_values: bool = False) -> list[str]:
    flag = "--get-all" if all_values else "--get"
    result = subprocess.run(["git", "config", "--system", flag, key], capture_output=True, text=True)
    return [line for line in result.stdout.splitlines() if line]
