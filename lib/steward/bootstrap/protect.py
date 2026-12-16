"""Access to the server: a key-only SSH login, the firewall, and who may log in (D53 to D55)."""

import os
import re
import shutil
from pathlib import Path

from steward import access, paths, safeapply
from steward.bootstrap import answers, capabilities
from steward.bootstrap.common import APPROVAL, OperatorNeeded, fill, have, read_json, run, say, steward, write_json
from steward.config import ConfigError

SSH_PORT = 22


def needed(config: dict) -> bool:
    return config["secure_access"] and answers.has(config, "access")


# Who may log in --------------------------------------------------------------------------------------------------

def record_inventory(restored: bool = False) -> None:
    """Write the accounts and keys that exist now into config/access.json. Adding only: an entry the operator wrote
    stays. On a rebuild, keys that were on the old server are dropped, because they are not on this one."""
    path = paths.config_file("access")
    data = fill(path, {"fail2ban": True, "keys": [], "accounts": [], "known_login_sources": []})
    found = access.login_accounts()
    names = {entry["name"] for entry in data["accounts"]}
    have_keys = {(entry["user"], entry["fingerprint"]) for entry in data["keys"]}
    present = set()
    for account in found:
        if account["name"] not in names:
            data["accounts"].append({"name": account["name"], "purpose": "administrator account present when Steward "
                                                                        "was installed"})
        for fingerprint, comment in account["keys"]:
            present.add((account["name"], fingerprint))
            if (account["name"], fingerprint) in have_keys:
                continue
            coolify = comment.endswith("coolify")
            data["keys"].append({"user": account["name"], "fingerprint": fingerprint,
                                 "owner": "Coolify" if coolify else "operator",
                                 "purpose": "Coolify manages this server over SSH" if coolify else
                                 f"login key present when Steward was installed ({comment or 'no comment'})"})
    if restored:
        data["keys"] = [k for k in data["keys"] if (k["user"], k["fingerprint"]) in present]
        here = {account["name"] for account in found}
        data["accounts"] = [a for a in data["accounts"] if a["name"] in here]
    write_json(path, data)
    access.settings()


def key_logins() -> set[str]:
    """Administrator accounts that a key has really been used for, from another machine."""
    journal = run("journalctl", "-t", "sshd", "-t", "sshd-session", "--no-pager", "-o", "cat", check=False).stdout
    admins = {"root", *access.sudo_users()}
    return {login["user"] for login in access.parse_logins(journal)
            if login["method"] == "publickey" and login["user"] in admins and not access.known_source(login["source"], [])}


def require_key_login() -> None:
    if key_logins():
        return
    raise OperatorNeeded(
        "Before password login is turned off, log in once with your SSH key, so you cannot be locked out.\n"
        "Keep this terminal open.\n\n"
        "  1. On your own computer, if you have no key yet: ssh-keygen -t ed25519\n"
        "  2. Copy it here: ssh-copy-id root@<this server>\n"
        "  3. Log in with it in a second terminal: ssh -o PasswordAuthentication=no root@<this server>\n\n"
        "To leave SSH and the firewall as they are: steward bootstrap start --no-secure-access")


# SSH and firewall ------------------------------------------------------------------------------------------------

def ssh_ports() -> set[int]:
    value = run("sshd", "-T", check=False).stdout
    return {int(p) for p in re.findall(r"^port (\d+)$", value, re.M)}


def ssh_done() -> bool:
    try:
        return have("sshd") and not access.profile_differences(access.settings()["ssh"], access.sshd_effective())
    except ConfigError:
        return False


def firewall_status() -> str:
    return run("ufw", "status", check=False).stdout if have("ufw") else ""


def firewall_done() -> bool:
    status = firewall_status()
    return "Status: active" in status and (access.ufw_ssh_limited(status)
                                           or not access.ssh_limit_needed(access.settings()))


def docker_rules_done() -> bool:
    """Docker opens its own ports around the firewall, so it has rules of its own: only declared ones answer."""
    if not have("docker") or not answers_docker():
        return True
    rules = run("iptables", "-S", "DOCKER-USER", check=False).stdout
    wanted = [f"--ctorigdstport {port} " for _proto, port in access.declared_public()]
    return "-j DROP" in rules and all(w in rules for w in wanted) \
        and run("systemctl", "is-enabled", "steward-docker-firewall.service", check=False).stdout.strip() == "enabled"


def answers_docker() -> bool:
    return run("docker", "info", check=False, timeout=60).returncode == 0


def done(config: dict) -> bool:
    return capabilities.ready("access") and ssh_done() and firewall_done() and docker_rules_done()


def step(config: dict) -> None:
    if os.environ.get("STEWARD_SYSTEM_ROOT"):
        raise ConfigError("SSH and the firewall are not changed in a trial run")
    ports = ssh_ports()
    if ports and ports != {SSH_PORT}:
        raise ConfigError(f"SSH listens on {', '.join(map(str, sorted(ports)))}, and Steward's SSH and firewall checks "
                          f"know only port {SSH_PORT}. Nothing was changed. Use port {SSH_PORT}, or run steward "
                          "bootstrap start --no-secure-access")
    if not ssh_done():
        require_key_login()
        Path("/root/.ssh").mkdir(mode=0o700, exist_ok=True)
        steward("ssh", "apply", "--operator-approved", APPROVAL)
        say("SSH now takes keys only; a fresh key login was tried and works")
    if not firewall_done():
        turn_on_firewall()
        say("the firewall is on; SSH answers")
    sync_docker()


def turn_on_firewall() -> None:
    before = firewall_status()
    ssh_rule = ["ufw", "limit", f"{SSH_PORT}/tcp", "comment", "steward: SSH with a limit on repeated tries"] \
        if access.ssh_limit_needed(access.settings()) else \
        ["ufw", "allow", f"{SSH_PORT}/tcp", "comment", "steward: SSH takes keys only; fail2ban bans guessers"]
    apply = [["ufw", "default", "deny", "incoming"], ["ufw", "default", "allow", "outgoing"],
             ssh_rule,
             ["ufw", "--force", "enable"]]
    undo = [["ufw", "--force", "disable"]] if "Status: active" not in before else []

    def verify() -> list[str]:
        result = run("ssh-keyscan", "-T", "5", "-p", str(SSH_PORT), "127.0.0.1", check=False, timeout=30)
        return [] if result.stdout.strip() else ["SSH did not answer after the firewall was turned on"]

    outcome = safeapply.run(safeapply.Plan(name="firewall-on", files={}, apply=apply, restore_commands=undo,
                                           verify=verify))
    if not outcome.ok:
        raise ConfigError("the firewall was turned off again: " + outcome.steps[-1])


def sync_docker() -> None:
    if docker_rules_done():
        return
    steward("firewall", "docker-sync", "--operator-approved", APPROVAL)
    say("apps in containers are reachable from outside only on declared ports, also after updates and reboots")


def allow_container_ssh(container: str) -> None:
    """Coolify runs this server's deployments over SSH from its container, far more often than the SSH limit
    for strangers allows. Let exactly its own networks in, ahead of that limit."""
    if not have("ufw") or "Status: active" not in firewall_status():
        return
    names = run("docker", "inspect", "--format", "{{range $n, $_ := .NetworkSettings.Networks}}{{$n}} {{end}}",
                container).stdout.split()
    status = firewall_status()
    for name in names:
        subnets = run("docker", "network", "inspect", "--format", "{{range .IPAM.Config}}{{.Subnet}} {{end}}",
                      name).stdout.split()
        for subnet in subnets:
            if ":" in subnet or re.search(rf"^{SSH_PORT}/tcp\s+ALLOW\s+{re.escape(subnet)}", status, re.M):
                continue
            run("ufw", "prepend", "allow", "from", subnet, "to", "any", "port", str(SSH_PORT), "proto", "tcp",
                "comment", "steward: Coolify manages this server over SSH")
            sources = read_json(paths.config_file("access"))
            if subnet not in sources.get("known_login_sources", []):
                sources.setdefault("known_login_sources", []).append(subnet)
                write_json(paths.config_file("access"), sources)
            say("Coolify's own network may reach SSH")


def plan(_config: dict) -> list[str]:
    lines = ["turn off SSH password login, once a login with your key is proven"] if not ssh_done() else []
    lines += ["turn on the firewall, with SSH limited and open"] if not firewall_done() else []
    lines.append("make apps in containers reachable only on declared ports")
    return lines if shutil.which("sshd") else ["install SSH's server, then " + lines[0], *lines[1:]]
