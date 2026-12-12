"""steward bootstrap (D96, with the core install from D100 and D101).

Installs Steward on a fresh machine, installs Claude Code, Codex, and Cursor when their CLIs are
missing, walks the operator through signing in to each harness, then installs the core enforcement:
agents.json, commit-authorship Git hooks, and steward apply --install. Running bootstrap is the
operator's approval for that install. It does not install packages, SSH changes, Docker, Tailscale,
or a hosting platform. Those run when the operator enables the capability that owns them. Each step
checks whether it is already done, so running bootstrap again continues where it stopped.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from steward import agents, gitpolicy, paths
from steward import secretsindex
from steward.config import ConfigError

EMAIL = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"
SETTING_KEYS = {"name", "operator_name", "operator_email"}
APPLY_APPROVAL = "steward bootstrap"
MAX_INSTALLER_BYTES = 2_000_000
# Cloudflare rejects urllib's default User-Agent on the Claude installer. curl's agent is the client
# the vendor's documented command uses.
INSTALLER_USER_AGENT = "curl/8.5.0"


class OperatorNeeded(Exception):
    """A step that only the operator can do; the message says how."""


@dataclass(frozen=True)
class Vendor:
    """One harness CLI and the vendor's documented installer. No Steward-chosen version (D100)."""

    name: str
    label: str
    url: str
    shell: str
    commands: tuple[str, ...]
    extra_env: tuple[tuple[str, str], ...] = ()

    def installed(self) -> bool:
        return any(command_path(command) for command in self.commands)


# The shell and URL are the vendor's documented install. extra_env is that vendor's documented
# switch for a root or non-interactive run, not a version pin.
VENDORS = (
    Vendor("claude-code", "Claude Code", "https://claude.ai/install.sh", "bash", ("claude",),
           (("CLAUDE_INSTALL_ALLOW_SUDO", "1"),)),
    Vendor("codex", "Codex", "https://chatgpt.com/codex/install.sh", "sh", ("codex",),
           (("CODEX_NON_INTERACTIVE", "true"),)),
    Vendor("cursor", "Cursor", "https://cursor.com/install", "bash", ("cursor-agent",)),
)
# The harnesses bootstrap installs. Steward knows more (agents.KNOWN_AGENTS); the operator adds those to
# agents.json, and running bootstrap again keeps them.
BOOTSTRAP_AGENTS = tuple(vendor.name for vendor in VENDORS)


@dataclass
class Step:
    name: str
    summary: str
    done: Callable[[dict], bool]
    run: Callable[[dict], None]
    preview: Callable[[dict], None]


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


def validated_settings(values: dict) -> dict:
    name = values.get("name") or values.get("--name")
    operator_name = values.get("operator_name") or values.get("--operator-name")
    operator_email = values.get("operator_email") or values.get("--operator-email")
    if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,40}", name or ""):
        raise ConfigError("--name must be lowercase words joined by hyphens")
    if not isinstance(operator_name, str) or not operator_name.strip():
        raise ConfigError("give the operator's Git name and email")
    if not isinstance(operator_email, str) or not re.fullmatch(EMAIL, operator_email):
        raise ConfigError("give the operator's Git name and email")
    return {"name": name, "operator_name": operator_name.strip(), "operator_email": operator_email}


def save_settings(values: dict) -> dict:
    data = validated_settings(values)
    path = settings_path()
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.chmod(path, 0o600)
    return data


def _git(root: Path, *args: str, check: bool = True, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=check, env=env)


def _identity_env(config: dict) -> dict:
    """The operator's identity, even when the surrounding environment names an agent."""
    env = dict(os.environ)
    env["GIT_AUTHOR_NAME"] = config["operator_name"]
    env["GIT_AUTHOR_EMAIL"] = config["operator_email"]
    env["GIT_COMMITTER_NAME"] = config["operator_name"]
    env["GIT_COMMITTER_EMAIL"] = config["operator_email"]
    return env


def _home_env() -> dict[str, str]:
    home = paths.admin_home()
    env = dict(os.environ)
    env["HOME"] = str(home)
    local_bin = str(home / ".local" / "bin")
    env["PATH"] = local_bin + os.pathsep + env.get("PATH", "")
    return env


def command_path(name: str) -> str | None:
    """The CLI, including the home bin directory the vendor installers use."""
    return shutil.which(name, path=_home_env()["PATH"])


def command_version(name: str) -> str:
    binary = command_path(name)
    if binary is None:
        return ""
    try:
        result = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=30,
                                env=_home_env())
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if result.returncode != 0:
        return ""
    lines = (result.stdout or result.stderr).strip().splitlines()
    return lines[0][:200] if lines else ""


def fetch_script(url: str) -> str:
    """Download one vendor installer. The body is the script the vendor's curl command runs."""
    request = urllib.request.Request(url, headers={"User-Agent": INSTALLER_USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            raw = response.read(MAX_INSTALLER_BYTES + 1)
    except urllib.error.URLError as error:
        raise ConfigError(f"could not download {url}: {error}") from error
    if len(raw) > MAX_INSTALLER_BYTES:
        raise ConfigError(f"{url} is larger than an installer script")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ConfigError(f"{url} is not a text installer script") from error
    if not text.startswith("#!"):
        raise ConfigError(f"{url} did not return a shell script")
    return text


def run_vendor(vendor: Vendor) -> None:
    script = fetch_script(vendor.url)
    directory = Path(tempfile.mkdtemp(prefix="steward-bootstrap-"))
    path = directory / "install.sh"
    try:
        path.write_text(script, encoding="utf-8")
        os.chmod(path, 0o700)
        env = _home_env()
        env.update(dict(vendor.extra_env))
        log(f"install {vendor.name} from {vendor.url}")
        print(f"Installing {vendor.label} from {vendor.url}", flush=True)
        try:
            result = subprocess.run([vendor.shell, str(path)], capture_output=True, text=True, timeout=900, env=env)
        except subprocess.TimeoutExpired as error:
            raise ConfigError(f"{vendor.label} installer timed out") from error
    finally:
        shutil.rmtree(directory, ignore_errors=True)
    if result.stdout:
        print(result.stdout, end="" if result.stdout.endswith("\n") else "\n")
    if result.stderr:
        print(result.stderr, end="" if result.stderr.endswith("\n") else "\n", file=sys.stderr)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()[-400:]
        raise ConfigError(f"{vendor.label} installer exited {result.returncode}" + (f": {detail}" if detail else ""))
    if not vendor.installed():
        where = paths.admin_home() / ".local" / "bin"
        raise ConfigError(f"{vendor.label} installer finished, but {vendor.commands[0]} is not in {where} or on PATH")
    version = command_version(vendor.commands[0])
    if not version:
        raise ConfigError(f"{vendor.label} installed, but {vendor.commands[0]} --version failed")
    log(f"installed {vendor.name} {version}")
    print(f"{vendor.label}: {version}")


def _steward(*args: str, timeout: int = 180) -> subprocess.CompletedProcess:
    return subprocess.run([str(paths.framework_root() / "bin" / "steward"), *args],
                          capture_output=True, text=True, timeout=timeout)


def _show(result: subprocess.CompletedProcess) -> None:
    if result.stdout:
        print(result.stdout, end="" if result.stdout.endswith("\n") else "\n")
    if result.stderr:
        print(result.stderr, end="" if result.stderr.endswith("\n") else "\n", file=sys.stderr)


def _backup(path: Path) -> None:
    if not path.is_file():
        return
    folder = paths.backups_root() / "bootstrap" / time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    shutil.copy2(path, folder / path.name)


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.chmod(temporary, 0o644)
    os.replace(temporary, path)


def _restore(path: Path, previous: str | None) -> None:
    if previous is None:
        path.unlink(missing_ok=True)
        return
    path.write_text(previous, encoding="utf-8")


def _commit_machine(config: dict, message: str) -> None:
    root = paths.machine_root()
    if not (root / ".git").exists():
        return
    add = _git(root, "add", "-A", check=False)
    if add.returncode != 0:
        raise ConfigError(f"git add failed: {(add.stderr or '').strip()}")
    if _git(root, "diff", "--cached", "--quiet", check=False).returncode == 0:
        return
    commit = _git(root, "commit", "-q", "-m", message, check=False, env=_identity_env(config))
    if commit.returncode != 0:
        raise ConfigError(f"git commit failed: {(commit.stderr or commit.stdout).strip()}")


def machine_done(config: dict) -> bool:
    root = paths.machine_root()
    identity = paths.config_file("identity")
    if not (root / "machine.json").is_file() or not identity.is_file() or not (root / ".git").is_dir():
        return False
    log_result = _git(root, "log", "-1", "--format=%an", check=False)
    return log_result.returncode == 0 and log_result.stdout.strip() == config["operator_name"]


def machine_preview(config: dict) -> None:
    root = paths.machine_root()
    print(f"  Would create {root} for {config['name']} as {config['operator_name']}")
    print("  Would write config/identity.json, an empty secrets index, and the first commit")


def machine_run(config: dict) -> None:
    root = paths.machine_root()
    for folder in ("config", "commands", "rules/checks", "rules/guards", "rules/policy", "decisions", "todo", "notes",
                   "capabilities"):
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
    _commit_machine(config, "Initial Steward machine repository")


def agents_done(_config: dict) -> bool:
    return all(vendor.installed() for vendor in VENDORS)


def agents_preview(_config: dict) -> None:
    for vendor in VENDORS:
        if vendor.installed():
            print(f"  {vendor.label} is already installed")
        else:
            print(f"  Would install {vendor.label} with {vendor.shell} from {vendor.url}")


def agents_run(_config: dict) -> None:
    for vendor in VENDORS:
        if vendor.installed():
            version = command_version(vendor.commands[0])
            log(f"{vendor.name} already installed ({version or 'version unknown'})")
            print(f"{vendor.label}: already installed ({version or 'version unknown'})")
            continue
        run_vendor(vendor)


# Documented vendor login commands for a headless machine. Bootstrap never runs them, invents
# credentials, or reads credential files; the operator runs them and bootstrap re-checks (D101).
SIGN_INS = (
    ("claude-code", "Claude Code",
     "claude auth login\n"
     "    Complete the browser or paste-code flow the CLI prints.\n"
     "    Confirm with: claude auth status"),
    ("codex", "Codex",
     "codex login --device-auth\n"
     "    Open the URL it prints, sign in to ChatGPT, and enter the one-time code.\n"
     "    (Or run: codex login, when a local browser or SSH callback forward is available.)\n"
     "    Confirm with: codex login status"),
    ("cursor", "Cursor",
     "NO_OPEN_BROWSER=1 cursor-agent login\n"
     "    Open the URL it prints and complete sign-in in a browser.\n"
     "    Confirm with: cursor-agent status"),
)


def signins_done(_config: dict) -> bool:
    return all(agents.signed_in(name) for name, _label, _how in SIGN_INS)


def signins_preview(_config: dict) -> None:
    for name, label, how in SIGN_INS:
        if agents.signed_in(name):
            print(f"  {label}: already signed in")
        else:
            print(f"  Would wait for the operator to sign in to {label}:")
            print(f"    {how}")


def signins_run(_config: dict) -> None:
    missing = []
    for name, label, how in SIGN_INS:
        if agents.signed_in(name):
            log(f"{name} already signed in")
            print(f"{label}: already signed in")
            continue
        missing.append((label, how))
    if not missing:
        return
    lines = [
        "Sign in to each of these yourself, then run steward bootstrap again.",
        "Do not paste tokens or credential files into chat.",
        "",
    ]
    for label, how in missing:
        lines.append(f"{label}:")
        lines.append(f"  {how}")
        lines.append("")
    raise OperatorNeeded("\n".join(lines).rstrip())


def _agents_document(path: Path) -> dict:
    data = {"agents": list(BOOTSTRAP_AGENTS), "skills": agents.core_skills(),
            "review_agent": "claude-code", "mcp": {}}
    if not data["skills"]:
        raise ConfigError("the framework has no core skills to write into agents.json")
    if not path.is_file():
        return data
    try:
        current = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return data
    if not isinstance(current, dict):
        return data
    skills = current.get("skills")
    if isinstance(skills, list) and skills and all(isinstance(item, str) for item in skills):
        data["skills"] = skills
    listed = current.get("agents")
    if isinstance(listed, list):
        data["agents"] += [a for a in agents.KNOWN_AGENTS if a in listed and a not in data["agents"]]
    review = current.get("review_agent")
    if isinstance(review, str) and review in data["agents"]:
        data["review_agent"] = review
    mcp = current.get("mcp")
    if isinstance(mcp, dict):
        data["mcp"] = mcp
    return data


def harness_done(_config: dict) -> bool:
    path = paths.machine_root() / "agents.json"
    if not path.is_file():
        return False
    try:
        loaded = agents.load()
    except ConfigError:
        return False
    return set(BOOTSTRAP_AGENTS) <= set(loaded.agents) and loaded.review_agent in loaded.agents


def harness_preview(_config: dict) -> None:
    print("  Would write agents.json for claude-code, codex, and cursor, with Claude Code as the review agent")


def harness_run(config: dict) -> None:
    missing = [vendor.label for vendor in VENDORS if not vendor.installed()]
    if missing:
        raise ConfigError("agents.json was not written; not installed: " + ", ".join(missing))
    path = paths.machine_root() / "agents.json"
    previous = path.read_text(encoding="utf-8") if path.is_file() else None
    if previous is not None:
        _backup(path)
    try:
        _write_json(path, _agents_document(path))
        loaded = agents.load()
        if set(BOOTSTRAP_AGENTS) - set(loaded.agents) or loaded.review_agent not in loaded.agents:
            raise ConfigError("agents.json was written but the loader did not accept every harness")
        _commit_machine(config, "Record the harnesses bootstrap installed")
    except (ConfigError, OSError):
        _restore(path, previous)
        _git(paths.machine_root(), "reset", "-q", check=False)
        raise


def _authorship_installer() -> Path:
    return paths.framework_root() / "core" / "install" / "commit-authorship"


def authorship_done(_config: dict) -> bool:
    try:
        identity = gitpolicy.load_identity()
    except ConfigError:
        return False
    target = gitpolicy.hooks_dir()
    dispatch, delegate = target / "_dispatch", target / "_delegate"
    if gitpolicy.system_get("core.hooksPath") != [str(target)]:
        return False
    try:
        scripts_match = (dispatch.is_file() and delegate.is_file()
                         and dispatch.read_text(encoding="utf-8") == gitpolicy.rendered_dispatch()
                         and delegate.read_text(encoding="utf-8") == gitpolicy.delegate_script())
    except OSError:
        return False
    if not scripts_match:
        return False
    if gitpolicy.system_get("user.name") != [identity["name"]]:
        return False
    if gitpolicy.system_get("user.email") != [identity["email"]]:
        return False
    if gitpolicy.system_get("user.useConfigOnly") != ["true"]:
        return False
    expected = [identity["email"], *identity["other_emails"]]
    return sorted(gitpolicy.allowed_emails()) == sorted(email.lower() for email in expected)


def authorship_preview(_config: dict) -> None:
    print(f"  Would run {_authorship_installer()} to install the commit-authorship Git hooks")


def authorship_run(_config: dict) -> None:
    try:
        result = subprocess.run([sys.executable, str(_authorship_installer())], capture_output=True, text=True,
                                timeout=120)
    except subprocess.TimeoutExpired as error:
        raise ConfigError("commit-authorship installer timed out") from error
    _show(result)
    if result.returncode != 0:
        raise ConfigError(f"commit-authorship installer exited {result.returncode}")


def apply_done(_config: dict) -> bool:
    try:
        result = _steward("apply", "--check")
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def apply_preview(_config: dict) -> None:
    print(f'  Would run steward apply --install --operator-approved "{APPLY_APPROVAL}"')


def apply_run(_config: dict) -> None:
    try:
        result = _steward("apply", "--install", "--operator-approved", APPLY_APPROVAL, timeout=300)
    except subprocess.TimeoutExpired as error:
        raise ConfigError("steward apply --install timed out") from error
    _show(result)
    if result.returncode != 0:
        raise ConfigError(f"steward apply --install exited {result.returncode}")


def doctor_exit_path() -> Path:
    return state() / "doctor.exit"


def doctor_done(_config: dict) -> bool:
    path = doctor_exit_path()
    return path.is_file() and path.read_text(encoding="utf-8").strip() == "0"


def doctor_preview(_config: dict) -> None:
    print("  Would run steward doctor and stop without reporting success if it fails")


def doctor_run(_config: dict) -> None:
    try:
        result = _steward("doctor", timeout=300)
    except subprocess.TimeoutExpired as error:
        raise ConfigError("steward doctor timed out") from error
    (state() / "doctor.txt").write_text(result.stdout + result.stderr, encoding="utf-8")
    doctor_exit_path().write_text(f"{result.returncode}\n", encoding="utf-8")
    log(f"doctor exit {result.returncode}")
    _show(result)
    if result.returncode != 0:
        raise ConfigError(f"steward doctor exited {result.returncode}")


def execute(config: dict | None = None, dry_run: bool = False) -> None:
    config = settings() if config is None else config
    for step in STEPS:
        if step.done(config):
            if dry_run:
                print(f"== {step.name}: already done")
            continue
        print(f"== {step.name}: {step.summary}", flush=True)
        if dry_run:
            step.preview(config)
            continue
        log(f"step {step.name} started")
        step.run(config)
        if not step.done(config):
            raise ConfigError(f"step {step.name} ran but its result could not be confirmed; see "
                              f"{state() / 'log.txt'}")
        log(f"step {step.name} done")
    if dry_run:
        print("Dry run: nothing was changed.")
        return
    print("Bootstrap finished: every step is done and steward doctor passes.")


STEPS = [
    Step("machine", "Machine repository, operator identity, and the secrets index",
         machine_done, machine_run, machine_preview),
    Step("agents", "Claude Code, Codex, and Cursor, installed when missing",
         agents_done, agents_run, agents_preview),
    Step("sign-ins", "Operator signs in to Claude Code, Codex, and Cursor",
         signins_done, signins_run, signins_preview),
    Step("harnesses", "agents.json for Claude Code, Codex, and Cursor",
         harness_done, harness_run, harness_preview),
    Step("authorship", "Commit-authorship Git hooks and the system Git identity",
         authorship_done, authorship_run, authorship_preview),
    Step("apply", "Policy, hook engine, guards, and the three harness plugins",
         apply_done, apply_run, apply_preview),
    Step("doctor", "steward doctor, reported and recorded",
         doctor_done, doctor_run, doctor_preview),
]
