"""What every bootstrap step shares: running commands, the log, settings files, and commits as the operator."""

import json
import os
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from steward import paths
from steward.config import ConfigError

APPROVAL = "steward bootstrap"
looking_only = False  # a dry run or a status: not even the log is written


class OperatorNeeded(Exception):
    """Something only the operator can do; the message says how. The step runs again afterwards."""


@dataclass(frozen=True)
class Step:
    """done must look at the machine itself, never at a note that the step once ran."""

    name: str
    summary: str
    done: Callable[[dict], bool]
    run: Callable[[dict], None]
    plan: Callable[[dict], list[str]]
    needed: Callable[[dict], bool] = lambda _config: True


def state() -> Path:
    folder = paths.state_root() / "bootstrap"
    if looking_only:
        return folder
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    return folder


def look_only() -> None:
    global looking_only
    looking_only = True


def log(message: str) -> None:
    if looking_only:
        return
    with open(state() / "log.txt", "a", encoding="utf-8") as handle:
        handle.write(f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} {message}\n")


def say(message: str) -> None:
    print(f"  {message}", flush=True)
    log(message)


def have(command: str) -> bool:
    return shutil.which(command) is not None


def run(*command: str, check: bool = True, timeout: int = 1800, env: dict | None = None,
        input_text: str | None = None) -> subprocess.CompletedProcess:
    """Run one command quietly. Its last lines are in the error when it fails."""
    log("run: " + " ".join(command)[:300])
    try:
        result = subprocess.run(list(command), capture_output=True, text=True, timeout=timeout, input=input_text,
                                env={**os.environ, "DEBIAN_FRONTEND": "noninteractive", "NEEDRESTART_SUSPEND": "1",
                                     **(env or {})})
    except FileNotFoundError:
        if check:
            raise ConfigError(f"{command[0]} is not installed") from None
        return subprocess.CompletedProcess(command, 127, "", f"{command[0]} is not installed")
    except subprocess.TimeoutExpired:
        raise ConfigError(f"{' '.join(command)[:120]} did not finish within {timeout} seconds") from None
    if check and result.returncode != 0:
        detail = (result.stderr.strip() or result.stdout.strip())[-600:]
        raise ConfigError(f"{' '.join(command)[:120]} failed: {detail or 'exit ' + str(result.returncode)}")
    return result


def steward(*args: str, check: bool = True, timeout: int = 1800) -> subprocess.CompletedProcess:
    return run(str(paths.framework_root() / "bin" / "steward"), *args, check=check, timeout=timeout)


def read_json(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise ConfigError(f"{path}: invalid JSON at line {error.lineno}; fix it and run bootstrap again") from error
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: must contain one JSON object")
    return data


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.steward-tmp")
    temporary.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.chmod(temporary, 0o644)
    os.replace(temporary, path)


def fill(path: Path, defaults: dict) -> dict:
    """Add the keys a settings file does not have yet. What the operator set is never changed."""
    data = read_json(path)
    added = {k: v for k, v in defaults.items() if k not in data}
    if added or not path.is_file():
        data.update(added)
        write_json(path, data)
    return data


# The settings repository -----------------------------------------------------------------------------------------

def git(*args: str, check: bool = True, env: dict | None = None, timeout: int = 300) -> subprocess.CompletedProcess:
    return run("git", "-C", str(paths.machine_root()), *args, check=check, env=env, timeout=timeout)


def changed_paths() -> set[str]:
    if not (paths.machine_root() / ".git").is_dir():
        return set()
    output = git("status", "--porcelain", "-z", "--untracked-files=all", "--no-renames", check=False).stdout
    return {record[3:] for record in output.split("\0") if len(record) > 3}


def commit(config: dict, message: str, leave: set[str] = frozenset()) -> bool:
    """Commit what bootstrap changed, as the operator. leave holds changes that were there before it ran."""
    mine = sorted(changed_paths() - set(leave))
    if not mine:
        return False
    identity = read_json(paths.config_file("identity"))
    name = identity.get("name") or config["operator_name"]
    email = identity.get("email") or config["operator_email"]
    who = {"GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": email, "GIT_COMMITTER_NAME": name, "GIT_COMMITTER_EMAIL": email}
    git("add", "-A", "--", *mine)
    git("commit", "-q", "-m", message, "--", *mine, env=who)
    return True
