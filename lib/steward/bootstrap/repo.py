"""This server's settings: the repository at /etc/steward, and its private copy on GitHub (D95)."""

import os
import shutil

from steward import fileshare, gate, machine, paths, secretsindex
from steward.bootstrap.common import (OperatorNeeded, changed_paths, commit, git, read_json, run, say, write_json)
from steward.config import ConfigError

FOLDERS = ("config", "commands", "rules/checks", "rules/guards", "rules/policy", "decisions", "todo", "notes",
           "capabilities")
GITHUB_LOGIN = ("GitHub:\n"
                "    gh auth login --hostname github.com --git-protocol https --web\n"
                "    Open the page it names, enter the code it shows, and approve.\n"
                "    Confirm with: gh auth status")
HELPER = ("-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential")


# GitHub ----------------------------------------------------------------------------------------------------------

def github_signed_in() -> bool:
    return run("gh", "auth", "status", "--hostname", "github.com", check=False, timeout=60).returncode == 0


def github_run(_config: dict) -> None:
    if not github_signed_in():
        raise OperatorNeeded("Sign in to GitHub, where this server's saved settings are. In a second terminal, run:\n\n"
                             f"  {GITHUB_LOGIN}")


# The repository on this server -----------------------------------------------------------------------------------

def machine_done(config: dict) -> bool:
    root = paths.machine_root()
    if not (root / ".git").is_dir() or not (root / "machine.json").is_file() or not secretsindex.index_file().is_file():
        return False
    identity = read_json(paths.config_file("identity"))
    if git("rev-parse", "--verify", "HEAD", check=False).returncode != 0 or not identity:
        return False
    return config["restore"] or (identity.get("name") == config["operator_name"]
                                 and identity.get("email") == config["operator_email"])


def machine_run(config: dict) -> None:
    root = paths.machine_root()
    if not (root / "machine.json").is_file():
        # Nothing here was installed on this server yet, whatever restored settings may list.
        machine.save_set_up([])
        if config["restore"]:
            restore(config)
    for folder in FOLDERS:
        (root / folder).mkdir(parents=True, exist_ok=True)
    if not (root / "machine.json").is_file():
        write_json(root / "machine.json", {"name": config["name"], "capabilities": []})
    set_identity(config)
    secretsindex.ensure_home()
    if not secretsindex.index_file().is_file():
        secretsindex.save([])
    if not (root / ".git").is_dir():
        run("git", "init", "-q", "-b", "main", str(root))
    identity = read_json(paths.config_file("identity"))
    git("config", "user.name", identity["name"])
    git("config", "user.email", identity["email"])
    if git("rev-parse", "--verify", "HEAD", check=False).returncode != 0:
        commit(config, "Start this server's Steward settings")
        say(f"created {root}")


def set_identity(config: dict) -> None:
    """Record who the operator is. A corrected name or email keeps the old address as an allowed one."""
    path = paths.config_file("identity")
    current = read_json(path)
    if config["restore"] and current.get("name") and current.get("email"):
        return
    if not config["operator_name"] or not config["operator_email"]:
        raise ConfigError("the saved settings name no operator; run steward bootstrap start with your name and email")
    others = [e for e in current.get("other_emails", []) if e != config["operator_email"]]
    old = current.get("email")
    if old and old != config["operator_email"] and old not in others:
        others.append(old)
    wanted = {**current, "name": config["operator_name"], "email": config["operator_email"], "other_emails": others}
    if wanted != current:
        write_json(path, wanted)


def restore(config: dict) -> None:
    root = paths.machine_root()
    if root.exists() and any(root.iterdir()):
        raise ConfigError(f"{root} already has files; move them away before restoring settings into it")
    if not (shutil.which("gh") and github_signed_in()):
        raise OperatorNeeded(f"Sign in to GitHub first:\n\n  {GITHUB_LOGIN}")
    result = run("gh", "repo", "clone", config["settings_repo"], str(root), check=False, timeout=300)
    if result.returncode != 0:
        raise ConfigError(f"could not read {config['settings_repo']}: {result.stderr.strip()[-300:]}")
    if not (root / "machine.json").is_file():
        shutil.rmtree(root)
        raise ConfigError(f"{config['settings_repo']} does not hold Steward settings (no machine.json)")
    os.chmod(root, 0o755)
    forget_remade_secrets()
    say(f"restored the settings from {config['settings_repo']}")


# Secrets that bootstrap makes again on a new server. Their values were never in the saved settings.
REMADE = {*gate.SECRETS, fileshare.COOKIE_SECRET, "backup-machine", "backup-operator-key", "coolify-api"}


def forget_remade_secrets() -> None:
    if secretsindex.index_file().is_file():
        secretsindex.save([e for e in secretsindex.load() if e["name"] not in REMADE
                           or (paths.secrets_root() / e["location"]).exists()])


def lost_secrets() -> list[str]:
    """Secrets the settings list that are not on this server: the operator has to bring them back."""
    try:
        entries = secretsindex.load()
    except secretsindex.SecretError:
        return []
    return [f"{e['name']} ({e['recovery']})" for e in entries if e["kind"] == "file" and e["status"] != "retired"
            and not (paths.secrets_root() / e["location"]).is_file()]


def machine_plan(config: dict) -> list[str]:
    root = paths.machine_root()
    if (root / "machine.json").is_file():
        return [f"keep the settings in {root}; record {config['operator_name'] or 'the saved identity'} as the operator"]
    if config["restore"]:
        return [f"restore {root} from {config['settings_repo']}"]
    return [f"create {root} for {config['name']}, with {config['operator_name']} as the operator"]


# The private copy on GitHub --------------------------------------------------------------------------------------

def remote() -> str:
    return git("remote", "get-url", "origin", check=False).stdout.strip()


def backup_needed(config: dict) -> bool:
    return config["settings_backup"]


def backup_done(_config: dict) -> bool:
    if not remote() or changed_paths():
        return False
    ahead = git("rev-list", "--count", "@{upstream}..HEAD", check=False)
    return ahead.returncode == 0 and ahead.stdout.strip() == "0"


def backup_run(config: dict) -> None:
    if not github_signed_in():
        raise OperatorNeeded(f"Sign in to GitHub, so the settings can be saved there:\n\n  {GITHUB_LOGIN}")
    if not remote():
        name = config["settings_repo"]
        if not name:
            owner = run("gh", "api", "user", "--jq", ".login").stdout.strip()
            name = f"{owner}/steward-machine-{read_json(paths.machine_root() / 'machine.json')['name']}"
        found = run("gh", "repo", "view", name, "--json", "visibility,isEmpty", "--jq",
                    '.visibility + " " + (.isEmpty | tostring)', check=False)
        if found.returncode != 0:
            run("gh", "repo", "create", name, "--private", "--description", "Steward settings for one server")
        elif found.stdout.split() != ["PRIVATE", "true"]:
            raise ConfigError(f"{name} on GitHub already holds something or is not private, and nothing there was "
                              "changed. To use what it holds, rebuild from it on a new server. To keep both, run "
                              "steward bootstrap start --settings-repo <owner>/<another name>")
        git("remote", "add", "origin", f"https://github.com/{name}.git")
    address = remote()
    if address.startswith("https://github.com/"):
        name = address.removeprefix("https://github.com/").removesuffix(".git")
        seen = run("gh", "repo", "view", name, "--json", "visibility", "--jq", ".visibility").stdout.strip()
        if seen != "PRIVATE":
            raise ConfigError(f"{name} is {seen.lower() or 'not readable'}; settings go only to a private repository")
    left = changed_paths()
    if left:
        raise ConfigError("these settings were changed by someone else and are not committed, so they are not saved: "
                          + ", ".join(sorted(left)[:8]) + ". Commit or undo them, then run bootstrap again")
    result = run("git", "-C", str(paths.machine_root()), *HELPER, "push", "-q", "-u", "origin", "HEAD", check=False,
                 timeout=300)
    if result.returncode != 0:
        raise ConfigError(f"could not save the settings to GitHub: {result.stderr.strip()[-400:]}")
    say(f"saved the settings to {address}")


def backup_plan(config: dict) -> list[str]:
    return [f"save the settings to the private GitHub repository "
            f"{config['settings_repo'] or '<you>/steward-machine-' + config['name']}"]
