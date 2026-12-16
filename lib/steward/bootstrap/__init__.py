"""steward bootstrap (D114): a new server becomes a finished Steward machine in one run.

It asks what the operator wants, then works through the steps below. Each step looks at the machine to see whether
it is already done, so running bootstrap again continues where it stopped and changes nothing that is in order. It
protects the server first, then installs the agents, then everything else that was chosen. It stops only for what
the operator must do, and it says it is finished only when a new run of steward doctor passes.
"""

import fcntl
import json
import os
import subprocess
import sys
from contextlib import contextmanager

from steward import machine, paths
from steward.bootstrap import answers, capabilities, harness, hosting, protect, repo, system
from steward.bootstrap.common import OperatorNeeded, Step, changed_paths, commit, log, run, say, state, steward
from steward.config import ConfigError

__all__ = ["OperatorNeeded", "Step", "STEPS", "answers", "execute", "status"]

STEPS = [
    Step("packages", "Packages and security updates", system.packages_done, system.packages_run, system.packages_plan),
    Step("memory", "Swap, and temporary files on disk", system.memory_done, system.memory_run, system.memory_plan),
    Step("github", "Sign in to GitHub to reach the saved settings", lambda _c: repo.github_signed_in(), repo.github_run,
         lambda _c: ["wait for you to sign in to GitHub"],
         lambda c: c["restore"] and not (paths.machine_root() / "machine.json").is_file()),
    Step("settings", "This server's settings and the operator's identity", repo.machine_done, repo.machine_run,
         repo.machine_plan),
    Step("agent-list", "The agents Steward controls", harness.listed_done, harness.listed_run, harness.listed_plan),
    Step("guards", "Rules, hooks and guards, tried out", harness.guards_done, harness.guards_run, harness.guards_plan),
    Step("early", "Declared ports and access", capabilities.step_done("early"), capabilities.step_run("early"),
         capabilities.step_plan("early"), capabilities.step_needed("early")),
    Step("access", "SSH by key only, and the firewall", protect.done, protect.step, protect.plan, protect.needed),
    Step("agents", "The agents' programs, in every terminal", harness.programs_done, harness.programs_run,
         harness.programs_plan),
    Step("sign-ins", "You sign in", harness.signins_done, harness.signins_run, harness.signins_plan),
    Step("docker", "Docker", system.docker_done, system.docker_run, system.docker_plan, system.docker_needed),
    Step("capabilities", "What this server should have", capabilities.step_done("main"), capabilities.step_run("main"),
         capabilities.step_plan("main"), capabilities.step_needed("main")),
    Step("coolify", "Coolify, for websites and apps", hosting.coolify_done, hosting.coolify_run, hosting.coolify_plan,
         hosting.needed),
    Step("web", "The web entry point", hosting.entry_done, hosting.entry_run, hosting.entry_plan, hosting.needed),
    Step("gate", "The login gate and file sharing", hosting.gate_done, hosting.gate_run, hosting.gate_plan,
         hosting.gate_needed),
    Step("backups", "Encrypted backups, tried out", capabilities.step_done("late"), capabilities.step_run("late"),
         capabilities.step_plan("late"), capabilities.step_needed("late")),
    Step("container-ports", "Containers behind the firewall", lambda _c: protect.docker_rules_done(),
         lambda _c: protect.sync_docker(), lambda _c: ["close every container port that is not declared"],
         protect.needed),
    Step("registry", "A record of every tool and package", capabilities.registered_done, capabilities.registered_run,
         lambda _c: ["record every tool and package with its reason"], lambda c: answers.has(c, "tools")),
    Step("wiring", "The agents' rules brought up to date", lambda _c: harness.wired(), harness.wiring_run,
         lambda _c: ["give every agent the rules of everything that was set up"]),
    Step("settings-copy", "The settings saved to GitHub", repo.backup_done, repo.backup_run, repo.backup_plan,
         repo.backup_needed),
]


def is_done(step: Step, config: dict) -> bool:
    try:
        return step.done(config)
    except (ConfigError, OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        log(f"{step.name}: not done ({type(error).__name__}: {error})")
        return False


def adopt() -> None:
    """A machine set up before capabilities were recorded: what it lists was installed here."""
    from steward import install
    if machine.set_up() is None and install.live() and (paths.machine_root() / "machine.json").is_file():
        machine.save_set_up(paths.enabled_capabilities())


@contextmanager
def only_one():
    """Two runs at once would install the same things twice."""
    with open(state() / "lock", "w", encoding="utf-8") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ConfigError("another steward bootstrap is running; wait for it, or stop that one first") from None
        yield


def execute(config: dict, pause=None) -> None:
    with only_one():
        _execute(config, pause)


def run_next(config: dict, seen: set[str], others: set[str], pause) -> bool:
    """Do the first step that is not done. The list is read again each time, because restored settings add steps
    and packages that come before steps already reached. Returns False when every step is done."""
    wanted = [step for step in STEPS if step.needed(config)]
    for number, step in enumerate(wanted, 1):
        if step.name in seen:
            continue
        label = f"[{number}/{len(wanted)}] {step.summary}"
        if is_done(step, config):
            print(f"{label}: already done", flush=True)
            seen.add(step.name)
            continue
        print(label, flush=True)
        log(f"step {step.name} started")
        while True:
            try:
                step.run(config)
                break
            except OperatorNeeded as need:
                log(f"step {step.name} waits for the operator")
                if pause is None or not pause(str(need)):
                    raise
            finally:
                if (paths.machine_root() / ".git").is_dir() and step.name != "settings-copy":
                    commit(config, f"Bootstrap: {step.summary[0].lower()}{step.summary[1:]}", others)
        if not is_done(step, config):
            raise ConfigError(f"step {step.name} ran, but the server does not show the result; see "
                              f"{state() / 'log.txt'}")
        log(f"step {step.name} done")
        if step.name == "settings":
            seen.clear()  # what comes first may have changed
        seen.add(step.name)
        return True
    return False


def _execute(config: dict, pause) -> None:
    """Run every step that is needed and not done. pause(message) waits for the operator and returns False to stop;
    without it, bootstrap stops at the first thing only the operator can do."""
    adopt()
    others = changed_paths()  # what someone else left uncommitted is theirs to commit
    seen = set()
    while run_next(config, seen, others, pause):
        pass
    doctor()
    print("\nBootstrap finished: everything above is set up, and steward doctor passes.")
    for line in leftovers(config):
        print(f"  - {line}")


def doctor() -> None:
    """Always a new run: an earlier result says nothing about the machine as it is now."""
    print("Checking everything with steward doctor", flush=True)
    # A scheduled doctor run that failed halfway through the setup would otherwise count against this one.
    run("systemctl", "reset-failed", "steward-doctor.service", check=False)
    result = steward("doctor", "--record", check=False, timeout=1800)
    (state() / "doctor.txt").write_text(result.stdout + result.stderr, encoding="utf-8")
    log(f"doctor exit {result.returncode}")
    if result.returncode != 0:
        bad, keep = [], False
        for line in result.stdout.splitlines():
            if line[:6].strip() in ("PASS", "SKIP", "FAIL", "BROKEN"):
                keep = line[:6].strip() in ("FAIL", "BROKEN")
            if keep and line.strip():
                bad.append(line)
        raise ConfigError("every step ran, but steward doctor still finds problems, so this is not finished:\n"
                          + "\n".join(bad or [result.stderr.strip()[-600:]])
                          + "\nFix these, then run steward bootstrap again.")


def leftovers(config: dict) -> list[str]:
    """What is true about this machine that the operator should know now."""
    lines = []
    if os.path.exists("/var/run/reboot-required") or (system.tmp_in_memory() and system.tmp_moves_to_disk()):
        lines.append("Restart the server when it suits you: some updates take effect only then.")
    if answers.has(config, "backups"):
        repository = capabilities.bk.settings()["repository"]
        if repository.startswith("/"):
            lines.append("Backups are on this server only. Choose a second place for them when you can.")
    lost = repo.lost_secrets()
    if lost:
        lines.append("These secrets were not in the saved settings: " + "; ".join(lost))
    if not config["settings_backup"]:
        lines.append("The settings are on this server only.")
    if not config["secure_access"]:
        lines.append("SSH and the firewall were left as they were, at your choice.")
    return lines


def dry_run(config: dict) -> None:
    print("\n".join(f"  {line}" for line in answers.summary(config)))
    for step in (s for s in STEPS if s.needed(config)):
        if is_done(step, config):
            print(f"{step.summary}: already done")
            continue
        print(f"{step.summary}:")
        for line in step.plan(config):
            print(f"  would {line}" if not line.startswith(("keep", "nothing", "every")) else f"  {line}")
    print("Checking everything with steward doctor\nDry run: nothing was changed.")


def status(config: dict) -> list[tuple[str, bool]]:
    return [(step.summary, is_done(step, config)) for step in STEPS if step.needed(config)]


def pause_in_terminal(message: str) -> bool:
    print(f"\n{message}\n", flush=True)
    try:
        answer = input("Press Enter when that is done, or type q to stop and continue later: ")
    except EOFError:
        return False
    return not answer.strip().lower().startswith("q")


def interactive() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def doctor_text() -> str:
    path = state() / "doctor.txt"
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def as_json(config: dict) -> str:
    return json.dumps({"settings": config, "steps": [{"step": s, "done": d} for s, d in status(config)]}, indent=2)
