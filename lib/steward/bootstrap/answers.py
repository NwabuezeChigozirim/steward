"""What the operator wants from this machine, asked once and kept in <state>/bootstrap/settings.json.

Bootstrap asks everything it can at the start, so the long part runs without anyone watching. Each answer has a
default, and on a machine that is already set up the defaults are what it has now.
"""

import json
import os
import re
import socket
from typing import Callable

from steward import agents, machine, paths
from steward import platform as pf
from steward.bootstrap import common
from steward.bootstrap.common import read_json, state, write_json
from steward.config import ConfigError

EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
NAME = re.compile(r"^[a-z][a-z0-9-]{0,40}$")
REPO = re.compile(r"^[A-Za-z0-9-]+/[A-Za-z0-9._-]+$")

AGENT_LABELS = {"claude-code": "Claude Code", "codex": "Codex", "grok": "Grok", "cursor": "Cursor"}
DEFAULT_AGENTS = ["claude-code", "codex", "grok"]
RECOMMENDED = ["workspaces", "exposure", "resource-limits", "tools", "health", "access", "toolbox", "backups"]
HOSTING = ["coolify", "traefik", "authelia", "file-share"]
EXTRAS = ["reverse-engineering", "private-web", "phone"]
# Installed in this order: each one's needs come before it, and backups last so they cover everything.
ORDER = ["workspaces", "exposure", "resource-limits", "tools", "health", "access", "toolbox", "reverse-engineering",
         "coolify", "traefik", "authelia", "file-share", "private-web", "phone",
         "backups"]
# What bootstrap's own setup of a capability uses, beyond the capability's own requires.
ALSO = {"access": ["exposure"], "backups": ["tools"], "coolify": ["exposure", "resource-limits"],
        "toolbox": ["workspaces"]}

DEFAULTS = {"name": None, "operator_name": None, "operator_email": None, "agents": DEFAULT_AGENTS,
            "capabilities": RECOMMENDED, "domain": None, "secure_access": True, "settings_backup": True,
            "settings_repo": None, "restore": False, "coolify_version": None}


def path():
    return state() / "settings.json"


def with_needs(names: list[str]) -> list[str]:
    """The names plus everything they need, in install order."""
    chosen, queue = [], list(names)
    while queue:
        name = queue.pop(0)
        if name in chosen:
            continue
        chosen.append(name)
        queue += ALSO.get(name, [])
        root = paths.capability_root(name)
        if root is not None:
            queue += read_json(root / "capability.json").get("requires", [])
    return sorted(chosen, key=lambda n: (ORDER.index(n) if n in ORDER else len(ORDER), n))


def validated(values: dict) -> dict:
    data = {**DEFAULTS, **{k: v for k, v in values.items() if v is not None or k not in DEFAULTS}}
    unknown = sorted(set(data) - set(DEFAULTS))
    if unknown:
        raise ConfigError(f"unknown bootstrap settings: {', '.join(unknown)}")
    if not isinstance(data["name"], str) or not NAME.match(data["name"]):
        raise ConfigError("--name must be lowercase words joined by hyphens")
    for key in ("secure_access", "settings_backup", "restore"):
        if not isinstance(data[key], bool):
            raise ConfigError(f"{key} must be true or false")
    if not data["restore"]:
        if not isinstance(data["operator_name"], str) or not data["operator_name"].strip() \
                or not isinstance(data["operator_email"], str) or not EMAIL.match(data["operator_email"]):
            raise ConfigError("give the operator's Git name and email")
        data["operator_name"] = data["operator_name"].strip()
    if data["settings_repo"] is not None and not (isinstance(data["settings_repo"], str)
                                                  and REPO.match(data["settings_repo"])):
        raise ConfigError("the settings repository is written owner/name")
    if data["restore"] and not data["settings_repo"]:
        raise ConfigError("restoring needs the settings repository, written owner/name")
    if data["restore"]:
        data["settings_backup"] = True
    for key, known in (("agents", agents.KNOWN_AGENTS), ("capabilities", machine.all_capabilities())):
        names = data[key]
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            raise ConfigError(f"{key} must be a list of names")
        wrong = sorted(set(names) - set(known))
        if wrong:
            raise ConfigError(f"no {key[:-1].replace('ie', 'y') if key == 'capabilities' else 'agent'} named "
                              f"{', '.join(wrong)} (known: {', '.join(known)})")
        data[key] = list(dict.fromkeys(names))
    if not data["agents"] and not data["restore"]:
        raise ConfigError("choose at least one agent")
    if data["secure_access"] and "access" not in data["capabilities"]:
        data["capabilities"].append("access")  # it keeps SSH, the firewall and the list of keys in order
    data["capabilities"] = with_needs(data["capabilities"])
    if data["domain"] is not None:
        data["domain"] = pf.hostname(data["domain"], "the domain")
        if "." not in data["domain"]:
            raise ConfigError("the domain must be a full one, such as example.com")
    if "coolify" in data["capabilities"] and not data["domain"] and not known_domain():
        raise ConfigError("hosting websites and apps needs a domain: --domain example.com")
    return data


def load() -> dict:
    if not path().is_file():
        raise ConfigError("no bootstrap settings yet; run steward bootstrap in a terminal to answer its questions, "
                          "or steward bootstrap start (see steward help bootstrap)")
    data = read_json(path())
    if set(DEFAULTS) - set(data):
        raise ConfigError(f"{path()} is from an older bootstrap; run steward bootstrap start, which keeps what this "
                          "machine already has")
    return validated(data)


def save(values: dict) -> dict:
    data = validated(values)
    write_json(path(), data)
    os.chmod(path(), 0o600)
    return data


# What the machine has now ----------------------------------------------------------------------------------------

def known_domain() -> str | None:
    """The domain already in use, from the hosts in the platform, gate and file-share settings."""
    for name, key in (("platform", "coolify_admin_host"), ("gate", "host"), ("file-share", "host")):
        host = read_json(paths.config_file(name)).get(key)
        if isinstance(host, str) and host.count(".") >= 2:
            return host.split(".", 1)[1]
    return None


def chosen(config: dict) -> list[str]:
    """Capabilities to have on this machine: the operator's choice and what its settings already list."""
    known = set(machine.all_capabilities())
    return with_needs([n for n in [*config["capabilities"], *paths.enabled_capabilities()] if n in known])


def chosen_agents(config: dict) -> list[str]:
    listed = read_json(paths.machine_root() / "agents.json").get("agents") or []
    return [a for a in agents.KNOWN_AGENTS if a in config["agents"] or a in listed]


def has(config: dict, name: str) -> bool:
    return name in chosen(config)


def current() -> dict:
    """Defaults for the questions: earlier answers, then what the machine has."""
    data = dict(DEFAULTS)
    answered = read_json(path())
    data.update({k: v for k, v in answered.items() if k in DEFAULTS and v is not None})
    if (paths.machine_root() / "machine.json").is_file():
        data["name"] = read_json(paths.machine_root() / "machine.json").get("name") or data["name"]
        data["capabilities"] = paths.enabled_capabilities() or data["capabilities"]
        data["restore"] = False
        if "secure_access" not in answered:
            data["secure_access"] = "access" in data["capabilities"]
        if "settings_backup" not in answered:
            data["settings_backup"] = bool(common.git("remote", check=False).stdout.strip())
        data["domain"] = data["domain"] or known_domain()
    identity = read_json(paths.config_file("identity"))
    data["operator_name"] = identity.get("name") or data["operator_name"]
    data["operator_email"] = identity.get("email") or data["operator_email"]
    listed = read_json(paths.machine_root() / "agents.json").get("agents")
    if isinstance(listed, list) and listed:
        data["agents"] = [a for a in listed if a in agents.KNOWN_AGENTS]
    if not data["name"]:
        host = re.sub(r"[^a-z0-9-]+", "-", socket.gethostname().split(".")[0].lower()).strip("-")
        data["name"] = host if NAME.match(host) else "server"
    return data


# Asking ----------------------------------------------------------------------------------------------------------

Read = Callable[[str], str]


def _text(read: Read, question: str, default: str | None, check: Callable[[str], str | None]) -> str:
    while True:
        answer = read(f"{question}{f' [{default}]' if default else ''}: ").strip() or (default or "")
        problem = check(answer)
        if not problem:
            return answer
        print(f"  {problem}")


def _yes(read: Read, question: str, default: bool) -> bool:
    while True:
        answer = read(f"{question} [{'Y/n' if default else 'y/N'}]: ").strip().lower()
        if answer in ("", "y", "yes", "n", "no"):
            return default if not answer else answer.startswith("y")
        print("  Answer y or n.")


def _pick(read: Read, question: str, options: list[tuple[str, str]], default: list[str]) -> list[str]:
    print(f"\n{question}")
    for number, (name, label) in enumerate(options, 1):
        print(f"  {number}. [{'x' if name in default else ' '}] {label}")
    while True:
        answer = read("Press Enter for the ones marked x, or type the numbers you want (such as 1,3): ").strip()
        if not answer:
            return [name for name, _ in options if name in default]
        words = answer.replace(",", " ").split()
        if all(w.isdigit() and 1 <= int(w) <= len(options) for w in words):
            return [options[int(w) - 1][0] for w in dict.fromkeys(words)]
        print(f"  Type numbers from 1 to {len(options)}.")


def ask(read: Read = input) -> dict:
    """Ask the operator everything bootstrap needs. Writes nothing."""
    data = current()
    fresh = not (paths.machine_root() / "machine.json").is_file()
    print("Steward sets up this server for your AI agents. A few questions, then it runs by itself.\n"
          "It stops only for things you must do yourself, such as signing in.\n")
    if fresh:
        data["restore"] = _yes(read, "Is this a rebuild, with your settings saved on GitHub?", False)
    if data["restore"]:
        data["settings_repo"] = _text(read, "The private settings repository (owner/name)", data["settings_repo"],
                                      lambda a: None if REPO.match(a) else "Write it as owner/name.")
        data.update(capabilities=[], agents=[])
    data["name"] = _text(read, "A short name for this server", data["name"],
                         lambda a: None if NAME.match(a) else "Use lowercase letters, digits and hyphens.")
    if not data["restore"]:
        data["operator_name"] = _text(read, "Your name on Git commits", data["operator_name"],
                                      lambda a: None if a else "Commits need a name.")
        data["operator_email"] = _text(read, "Your email on Git commits", data["operator_email"],
                                       lambda a: None if EMAIL.match(a) else "That is not an email address.")
        listed = list(AGENT_LABELS.items())
        data["agents"] = _pick(read, "Which agents should be installed?", listed, data["agents"])
        summaries = {n: machine.capability_info(n)["summary"] for n in [*RECOMMENDED, *EXTRAS]}
        before = data["capabilities"]
        other = [n for n in before if n not in {*RECOMMENDED, *HOSTING, *EXTRAS}]
        core = _pick(read, "What should this server have?", [(n, f"{n}: {summaries[n]}") for n in RECOMMENDED], before)
        hosting = _yes(read, "\nHost websites and apps here? (Coolify, its web entry point, a login gate, file sharing; "
                             "needs a domain)", "coolify" in before)
        if hosting:
            data["domain"] = _text(read, "The domain (apps get names under it, such as app.example.com)",
                                   data["domain"], _domain_problem)
        extras = [n for n in EXTRAS if (n != "private-web" or hosting)
                  and _yes(read, f"Also {n}? ({summaries[n]})", n in before)]
        data["capabilities"] = core + (HOSTING if hosting else []) + extras + other
    data["secure_access"] = _yes(
        read, "\nProtect access? Password login over SSH is turned off once a login with your key is proven to work,\n"
              "and the firewall closes every port you did not declare", data["secure_access"])
    if not data["restore"]:
        data["settings_backup"] = _yes(read, "Save this server's settings to a private GitHub repository?",
                                       data["settings_backup"])
    return validated(data)


def _domain_problem(answer: str) -> str | None:
    try:
        return None if "." in pf.hostname(answer, "the domain") else "Give the whole domain, such as example.com."
    except ConfigError as error:
        return str(error)


def summary(config: dict) -> list[str]:
    if config["restore"]:
        lines = [f"Rebuild {config['name']} from {config['settings_repo']}, with the agents and capabilities it lists"]
    else:
        lines = [f"Server {config['name']}, commits by {config['operator_name']}",
                 "Agents: " + ", ".join(AGENT_LABELS[a] for a in config["agents"]),
                 "Set up: " + ", ".join(config["capabilities"])]
    if config["domain"] and "coolify" in config["capabilities"]:
        lines.append(f"Web addresses under {config['domain']}")
    lines.append("SSH by key only, firewall on" if config["secure_access"] else "SSH and firewall left as they are")
    lines.append("Settings saved to a private GitHub repository" if config["settings_backup"]
                 else "Settings kept only on this server")
    return lines


def dumps(config: dict) -> str:
    return json.dumps(config, indent=2)
