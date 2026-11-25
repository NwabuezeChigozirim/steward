"""steward bootstrap (D93, narrowed by D96).

Installs Steward on a fresh machine and wires the harnesses that are already installed (D99).
It does not install packages, SSH changes, Docker, Tailscale, or a hosting platform. Those run
when the operator enables the capability that owns them. Each step checks whether it is already
done, so running bootstrap again continues where it stopped.
"""

import json
import os
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from steward import agents, paths
from steward import secretsindex
from steward.config import ConfigError

EMAIL = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"
SETTING_KEYS = {"name", "operator_name", "operator_email"}


class OperatorNeeded(Exception):
    """A step that only the operator can do; the message says how."""


@dataclass
class Step:
    name: str
    summary: str
    done: Callable[[dict], bool]
    run: Callable[[dict], None]


def state() -> Path:
    folder = paths.state_root() / "bootstrap"
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    return folder


def log(message: str) -> None:
    with open(state() / "log.txt", "a", encoding="utf-8") as handle:
        handle.write(f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} {message}\n")


def settings_path() -> Path:
    return state() / "settings.json"


def settings() -> dict:
    path = settings_path()
    if not path.is_file():
        raise ConfigError("no bootstrap settings yet; run steward bootstrap start")
    data = json.loads(path.read_text(encoding="utf-8"))
    missing = sorted(SETTING_KEYS - set(data))
    if missing:
        raise ConfigError(f"bootstrap settings missing {', '.join(missing)}")
    return data


def save_settings(values: dict) -> dict:
    name = values.get("name") or values.get("--name")
    operator_name = values.get("operator_name") or values.get("--operator-name")
    operator_email = values.get("operator_email") or values.get("--operator-email")
    if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,40}", name or ""):
        raise ConfigError("--name must be lowercase words joined by hyphens")
    if not isinstance(operator_name, str) or not operator_name.strip():
        raise ConfigError("give the operator's Git name and email")
    if not isinstance(operator_email, str) or not re.fullmatch(EMAIL, operator_email):
        raise ConfigError("give the operator's Git name and email")
    data = {"name": name, "operator_name": operator_name.strip(), "operator_email": operator_email}
    path = settings_path()
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.chmod(path, 0o600)
    return data


def _git(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=check)


def machine_done(config: dict) -> bool:
    root = paths.machine_root()
    identity = paths.config_file("identity")
    if not (root / "machine.json").is_file() or not identity.is_file() or not (root / ".git").is_dir():
        return False
    log_result = _git(root, "log", "-1", "--format=%an", check=False)
    return log_result.returncode == 0 and log_result.stdout.strip() == config["operator_name"]


def machine_run(config: dict) -> None:
    root = paths.machine_root()
    for folder in ("config", "commands", "rules/checks", "rules/guards", "decisions", "todo", "notes", "capabilities"):
        (root / folder).mkdir(parents=True, exist_ok=True)
    machine = {"name": config["name"], "capabilities": []}
    (root / "machine.json").write_text(json.dumps(machine, indent=2) + "\n", encoding="utf-8")
    identity = {"name": config["operator_name"], "email": config["operator_email"], "other_emails": []}
    paths.config_file("identity").write_text(json.dumps(identity, indent=2) + "\n", encoding="utf-8")
    secretsindex.ensure_home()
    if not secretsindex.index_file().is_file():
        secretsindex.save([])
    if not (root / ".git").is_dir():
        _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.name", config["operator_name"])
    _git(root, "config", "user.email", config["operator_email"])
    _git(root, "add", "-A")
    if _git(root, "diff", "--cached", "--quiet", check=False).returncode != 0:
        _git(root, "commit", "-q", "-m", "Initial Steward machine repository")


def harness_done(_config: dict) -> bool:
    return (paths.machine_root() / "agents.json").is_file()


def harness_run(_config: dict) -> None:
    path = paths.machine_root() / "agents.json"
    if path.is_file():
        return
    chosen = agents.detected()
    review = "claude-code" if "claude-code" in chosen else (chosen[0] if chosen else "")
    path.write_text(json.dumps({
        "agents": chosen,
        "skills": agents.core_skills(),
        "review_agent": review,
        "mcp": {},
    }, indent=2) + "\n", encoding="utf-8")
    log(f"wired harnesses: {', '.join(chosen) if chosen else 'none installed'}")


def doctor_done(_config: dict) -> bool:
    return (state() / "doctor.txt").is_file()


def doctor_run(_config: dict) -> None:
    result = subprocess.run([str(paths.framework_root() / "bin" / "steward"), "doctor"],
                            capture_output=True, text=True)
    (state() / "doctor.txt").write_text(result.stdout + result.stderr, encoding="utf-8")
    log(f"doctor exit {result.returncode}")
    print(result.stdout, end="")
    if result.stderr:
        print(result.stderr, end="")


STEPS = [
    Step("machine", "Machine repository, operator identity, and the secrets index", machine_done, machine_run),
    Step("harnesses", "agents.json for the harnesses installed on this machine", harness_done, harness_run),
    Step("doctor", "steward doctor, reported and recorded", doctor_done, doctor_run),
]
