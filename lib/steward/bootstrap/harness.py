"""The agents: guards first, then their programs, their commands in every terminal, and the operator's sign-ins."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from steward import agents, commandpath, gitpolicy, paths
from steward.bootstrap import answers, repo
from steward.bootstrap.common import APPROVAL, OperatorNeeded, log, read_json, run, say, steward, write_json
from steward.config import ConfigError

MAX_INSTALLER_BYTES = 2_000_000
# Cloudflare rejects urllib's default User-Agent on the Claude installer. curl's agent is the client
# the vendor's documented command uses.
INSTALLER_USER_AGENT = "curl/8.5.0"


@dataclass(frozen=True)
class Vendor:
    """One agent's program, its maker's documented installer, and the sign-in its maker documents for a server.
    No Steward-chosen version (D100): each keeps itself up to date (D81)."""

    name: str
    url: str
    shell: str
    sign_in: str
    extra_env: tuple[tuple[str, str], ...] = ()

    @property
    def label(self) -> str:
        return answers.AGENT_LABELS[self.name]

    @property
    def command(self) -> str:
        return commandpath.AGENT_COMMANDS[self.name]

    def binary(self) -> str | None:
        found = commandpath.home_command(self.command)
        return str(found) if found else shutil.which(self.command, path=commandpath.SYSTEM_PATH)

    def installed(self) -> bool:
        return self.binary() is not None


VENDORS = (
    Vendor("claude-code", "https://claude.ai/install.sh", "bash",
           "claude auth login\n    Open the page it names and paste back the code.\n    Confirm with: claude auth status",
           (("CLAUDE_INSTALL_ALLOW_SUDO", "1"),)),
    Vendor("codex", "https://chatgpt.com/codex/install.sh", "sh",
           "codex login --device-auth\n    Open the page it names and enter the code.\n"
           "    Confirm with: codex login status", (("CODEX_NON_INTERACTIVE", "true"),)),
    Vendor("grok", "https://x.ai/cli/install.sh", "bash",
           "grok login --device-auth\n    Open the page it names and enter the code.\n    Confirm with: grok models"),
    Vendor("cursor", "https://cursor.com/install", "bash",
           "NO_OPEN_BROWSER=1 cursor-agent login\n    Open the page it names.\n    Confirm with: cursor-agent status"),
)


def chosen(config: dict) -> list[Vendor]:
    names = answers.chosen_agents(config)
    return [vendor for vendor in VENDORS if vendor.name in names]


# agents.json -----------------------------------------------------------------------------------------------------

def listed_done(config: dict) -> bool:
    try:
        loaded = agents.load()
    except ConfigError:
        return False
    return (paths.machine_root() / "agents.json").is_file() and set(answers.chosen_agents(config)) <= set(loaded.agents)


def listed_run(config: dict) -> None:
    path = paths.machine_root() / "agents.json"
    data = read_json(path)
    names = answers.chosen_agents(config)
    skills = [s for s in data.get("skills") or [] if s in agents.core_skills()] or agents.core_skills()
    review = data.get("review_agent")
    if review not in names:
        review = "claude-code" if "claude-code" in names else names[0]
    write_json(path, {**data, "agents": names, "skills": skills, "review_agent": review, "mcp": data.get("mcp") or {}})
    agents.load()


def listed_plan(config: dict) -> list[str]:
    return ["list the agents Steward controls: " + ", ".join(v.label for v in chosen(config))]


# Guards ----------------------------------------------------------------------------------------------------------

def authorship_installed() -> bool:
    try:
        identity = gitpolicy.load_identity()
    except ConfigError:
        return False
    target = gitpolicy.hooks_dir()
    wanted = {"core.hooksPath": str(target), "user.name": identity["name"], "user.email": identity["email"],
              "user.useConfigOnly": "true"}
    try:
        scripts = (target / "_dispatch").read_text(encoding="utf-8") == gitpolicy.rendered_dispatch() \
            and (target / "_delegate").read_text(encoding="utf-8") == gitpolicy.delegate_script()
    except OSError:
        return False
    emails = [identity["email"], *identity["other_emails"]]
    return scripts and all(gitpolicy.system_get(key) == [value] for key, value in wanted.items()) \
        and sorted(gitpolicy.allowed_emails()) == sorted(e.lower() for e in emails)


def wired() -> bool:
    return steward("apply", "--check", check=False).returncode == 0


def guard_failures(names: list[str]) -> list[str]:
    """Try two forbidden things for real: an agent's tool call through its hook, and a commit signed by an agent.
    Empty when Steward stopped both. Neither can do harm: the first is only described to the hook, and the
    second happens in a scratch repository."""
    failures = []
    hook = str(paths.framework_root() / "bin" / "steward-hook")
    for name in names:
        call = {"tool_name": "Bash", "cwd": "/", "session_id": "steward-bootstrap",
                "tool_input": {"command": "git commit --no-verify -m test"}}
        result = run(hook, "--agent", name, "before-tool", "--dry-run", check=False, input_text=json.dumps(call),
                     timeout=60)
        if not result.stdout.startswith("would block ("):
            failures.append(f"the guards did not stop a forbidden action by {answers.AGENT_LABELS[name]}")
    with tempfile.TemporaryDirectory(prefix="steward-guard-") as scratch:
        run("git", "init", "-q", scratch)
        (Path(scratch) / "file").write_text("test\n")
        run("git", "-C", scratch, "add", "file")
        agent = {"GIT_AUTHOR_NAME": "Claude", "GIT_AUTHOR_EMAIL": "noreply" + "@anthropic.com"}
        if run("git", "-C", scratch, "commit", "-q", "-m", "test", check=False, env=agent).returncode == 0:
            failures.append("Git accepted a commit made in an agent's name")
        run("git", "-C", scratch, "commit", "-q", "-m", "test\n\nCo-Authored-By: Claude <noreply" + "@anthropic.com>",
            check=False)
        if gitpolicy.has_attribution(run("git", "-C", scratch, "log", "-1", "--format=%B", check=False).stdout):
            failures.append("Git kept an agent's credit line in a commit")
    return failures


def guards_done(config: dict) -> bool:
    return authorship_installed() and wired() and not guard_failures(answers.chosen_agents(config))


def guards_run(config: dict) -> None:
    if not authorship_installed():
        run(sys.executable, str(paths.framework_root() / "core" / "install" / "commit-authorship"))
    if not wired():
        wire()
    failures = guard_failures(answers.chosen_agents(config))
    if failures:
        raise ConfigError("the guards are installed but do not work: " + "; ".join(failures))
    say("guards are on: a forbidden action and an agent's commit were both tried, and both were stopped")


def wire() -> None:
    result = steward("apply", "--install", "--operator-approved", APPROVAL, check=False, timeout=600)
    log(f"apply --install exit {result.returncode}")
    if result.returncode != 0:
        raise ConfigError("the agents' rules, hooks and plugins could not be installed: "
                          + (result.stderr.strip() or result.stdout.strip())[-600:])


def guards_plan(config: dict) -> list[str]:
    return ["install the commit rules in Git", "install the policy, hooks and guards for "
            + ", ".join(v.label for v in chosen(config)), "try two forbidden actions and check that both are stopped"]


def wiring_run(_config: dict) -> None:
    wire()
    if not wired():
        detail = steward("apply", "--check", check=False).stdout.strip()[-600:]
        raise ConfigError(f"the agents' setup still differs from Steward's: {detail}")


# Programs --------------------------------------------------------------------------------------------------------

def vendor_env(vendor: Vendor) -> dict[str, str]:
    """A plain login environment. The home command folder must not be on PATH here: an installer that finds it
    there says it is already set up and leaves the operator's terminals without the command (D114)."""
    return {"HOME": str(paths.admin_home()), "PATH": commandpath.SYSTEM_PATH, "SHELL": "/bin/bash", "USER": "root",
            "LOGNAME": "root", "LANG": os.environ.get("LANG", "C.UTF-8"), "TERM": "dumb", **dict(vendor.extra_env)}


def version(vendor: Vendor) -> str:
    binary = vendor.binary()
    if binary is None:
        return ""
    try:
        result = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=60,
                                stdin=subprocess.DEVNULL, env=vendor_env(vendor))
    except (OSError, subprocess.TimeoutExpired):
        return ""
    lines = (result.stdout.strip() or result.stderr.strip()).splitlines()
    return lines[0][:200] if result.returncode == 0 and lines else ""


def fetch_script(url: str) -> str:
    """Download one vendor installer. The body is the script the vendor's curl command runs."""
    request = urllib.request.Request(url, headers={"User-Agent": INSTALLER_USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            raw = response.read(MAX_INSTALLER_BYTES + 1)
    except (urllib.error.URLError, OSError) as error:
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


def install(vendor: Vendor) -> None:
    script = fetch_script(vendor.url)
    print(f"  installing {vendor.label} from {vendor.url}", flush=True)
    log(f"install {vendor.name} from {vendor.url}")
    with tempfile.TemporaryDirectory(prefix="steward-bootstrap-") as folder:
        path = Path(folder) / "install.sh"
        path.write_text(script, encoding="utf-8")
        try:
            result = subprocess.run([vendor.shell, str(path)], capture_output=True, text=True, timeout=1200,
                                    stdin=subprocess.DEVNULL, env=vendor_env(vendor), cwd=folder)
        except subprocess.TimeoutExpired as error:
            raise ConfigError(f"{vendor.label}'s installer timed out") from error
    if result.returncode != 0:
        detail = (result.stderr.strip() or result.stdout.strip())[-400:]
        raise ConfigError(f"{vendor.label}'s installer exited {result.returncode}" + (f": {detail}" if detail else ""))
    if not vendor.installed():
        raise ConfigError(f"{vendor.label}'s installer finished, but {vendor.command} is not in the usual places")


def programs_done(config: dict) -> bool:
    return all(vendor.installed() for vendor in chosen(config)) and not commandpath.problems()


def programs_run(config: dict) -> None:
    for vendor in chosen(config):
        if not vendor.installed():
            install(vendor)
        found = version(vendor)
        if not found:
            raise ConfigError(f"{vendor.label} is installed, but {vendor.command} --version failed")
        say(f"{vendor.label}: {found}")
    for step in commandpath.fix([vendor.name for vendor in chosen(config)]):
        log(step)
    problems = commandpath.problems()
    if problems:
        raise ConfigError("not every command works in a new terminal: "
                          + "; ".join(f"{name} {problem}" for name, problem in problems))
    say("a brand-new terminal and a script both find " + ", ".join(commandpath.wanted()))


def programs_plan(config: dict) -> list[str]:
    lines = [f"keep {v.label}, already installed" if v.installed() else f"install {v.label} with {v.shell} from {v.url}"
             for v in chosen(config)]
    return lines + ["make steward and each of them work in every new terminal, and check it in one"]


# Sign-ins --------------------------------------------------------------------------------------------------------

def unsigned(config: dict) -> list[str]:
    missing = [f"{v.label}:\n    {v.sign_in}" for v in chosen(config) if not agents.signed_in(v.name)]
    if config["settings_backup"] and not repo.github_signed_in():
        missing.append(repo.GITHUB_LOGIN)
    return missing


def signins_done(config: dict) -> bool:
    return not unsigned(config)


def signins_run(config: dict) -> None:
    missing = unsigned(config)
    if missing:
        raise OperatorNeeded("Sign in to each of these yourself, in a second terminal. Never paste a token or a "
                             "login file into a chat.\n\n  " + "\n\n  ".join(missing))


def signins_plan(config: dict) -> list[str]:
    names = [v.label for v in chosen(config) if not agents.signed_in(v.name)]
    if config["settings_backup"] and not repo.github_signed_in():
        names.append("GitHub")
    return [f"wait for you to sign in to {', '.join(names)}" if names else "nothing: you are signed in everywhere"]
