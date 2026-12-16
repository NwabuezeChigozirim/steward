"""The server itself: packages and security updates, memory, and Docker."""

import os
import re
import shutil
import time
from pathlib import Path

from steward import live, paths
from steward.bootstrap import answers, common
from steward.bootstrap.common import have, log, read_json, run, say, state, write_json
from steward.config import ConfigError

GIB = 1024 ** 3
BASE_PACKAGES = {
    "git": "Steward, its settings and every project are Git repositories",
    "python3": "Steward itself runs on it",
    "curl": "the agents' own installers use it",
    "ca-certificates": "checks the certificates of every download",
    "iproute2": "Steward reads open ports with ss",
    "openssh-client": "reads SSH keys and proves that a key login works",
    "unattended-upgrades": "installs security updates by itself",
    "gh": "signs in to GitHub and keeps projects and settings there",
}
CAPABILITY_PACKAGES = {
    "workspaces": {"acl": "keeps project files editable by the workspace account"},
    "access": {"openssh-server": "the way in to this server", "ufw": "the firewall",
               "fail2ban": "bans addresses that guess SSH passwords"},
    "backups": {"age": "encrypts the operator's own backup key"},
}
DOCKER_PACKAGES = {
    "docker-ce": "runs apps and the toolbox", "docker-ce-cli": "Docker's command",
    "containerd.io": "Docker's container runtime", "docker-buildx-plugin": "builds images",
    "docker-compose-plugin": "runs apps made of several containers",
}
COOLIFY_PACKAGES = {name: "Coolify's installer adds it and its upgrades use it" for name in ("jq", "openssl", "wget")}
NEEDS_DOCKER = ("toolbox", "coolify")
AUTO_UPGRADES = 'APT::Periodic::Update-Package-Lists "1";\nAPT::Periodic::Unattended-Upgrade "1";\n'
APT = ("apt-get", "-o", "DPkg::Lock::Timeout=900", "-y", "-q")
LOCK_WAIT = 1800  # a new server installs its own updates first, and holds apt's locks while it does


def etc(path: str) -> Path:
    return Path(os.environ.get("STEWARD_SYSTEM_ROOT", "/")) / path.lstrip("/")


# Packages --------------------------------------------------------------------------------------------------------

def apt(*args: str) -> None:
    when_free(*APT, *args)


def when_free(*command: str) -> None:
    """Run a package command, waiting for whatever else holds apt. apt's own timeout covers only one of its locks."""
    deadline, told = time.monotonic() + LOCK_WAIT, False
    while True:
        result = run(*command, check=False, timeout=3600)
        if result.returncode == 0:
            return
        output = (result.stderr.strip() or result.stdout.strip())[-600:]
        if not re.search(r"could not (get lock|be acquired)", output, re.I) or time.monotonic() > deadline:
            raise ConfigError(f"{command[0]} failed: {output}")
        if not told:
            say("waiting for the server's own updates to finish")
            told = True
        time.sleep(10)


def packages(config: dict) -> dict[str, str]:
    wanted = dict(BASE_PACKAGES)
    for name in answers.chosen(config):
        wanted.update(CAPABILITY_PACKAGES.get(name, {}))
    return wanted


def installed(package: str) -> bool:
    return run("dpkg-query", "-W", "-f=${Status}", package, check=False).stdout.endswith(" installed")


def image_packages() -> list[str]:
    """Packages that were on the server before bootstrap added any."""
    path = state() / "image-packages.json"
    if not path.is_file():
        names = sorted(run("apt-mark", "showmanual", check=False).stdout.split())
        if common.looking_only:
            return names
        write_json(path, {"packages": names})
    return read_json(path)["packages"]


def packages_done(config: dict) -> bool:
    auto = etc("/etc/apt/apt.conf.d/20auto-upgrades")
    return all(installed(p) for p in packages(config)) and (state() / "first-updates").is_file() \
        and auto.is_file() and 'Unattended-Upgrade "1"' in auto.read_text()


def packages_run(config: dict) -> None:
    if not have("apt-get"):
        raise ConfigError("bootstrap sets up Ubuntu and Debian servers; this one has no apt-get")
    image_packages()
    missing = [p for p in packages(config) if not installed(p)]
    apt("update")
    if missing:
        say("installing " + ", ".join(missing))
        apt("install", *missing)
    auto = etc("/etc/apt/apt.conf.d/20auto-upgrades")
    auto.parent.mkdir(parents=True, exist_ok=True)
    auto.write_text(AUTO_UPGRADES)
    if not (state() / "first-updates").is_file():
        say("installing waiting security updates; this can take a few minutes")
        when_free("unattended-upgrade")
        (state() / "first-updates").touch()


def packages_plan(config: dict) -> list[str]:
    missing = [p for p in packages(config) if not installed(p)]
    return [f"install {', '.join(missing)}" if missing else "every package is already installed",
            "install waiting security updates and keep installing them automatically"]


# Memory ----------------------------------------------------------------------------------------------------------

def swap_wanted(memory: int, disk_free: int) -> int:
    """Swap in bytes: as much as the memory, from 2 to 10 GiB, and never more than a fifth of the free disk."""
    size = min(max(round(memory / GIB), 2), 10) * GIB
    return size if size <= disk_free / 5 else int(disk_free / 5 / GIB) * GIB


def can_swap() -> bool:
    """A container shares its host's memory and cannot have swap of its own."""
    return run("systemd-detect-virt", "--container", "--quiet", check=False).returncode != 0


def tmp_in_memory() -> bool:
    return run("findmnt", "-n", "-o", "FSTYPE", "--mountpoint", "/tmp", check=False).stdout.strip() == "tmpfs"


def tmp_moves_to_disk() -> bool:
    return run("systemctl", "is-enabled", "tmp.mount", check=False).stdout.strip() == "masked"


def swap_missing() -> int:
    facts = live.host()
    if facts["swap_total"] or not can_swap():
        return 0
    return swap_wanted(facts["memory_total"], facts["disk_free"])


def memory_done(_config: dict) -> bool:
    return not swap_missing() and (not tmp_in_memory() or tmp_moves_to_disk() or not can_swap())


def memory_run(_config: dict) -> None:
    size = swap_missing()
    if size:
        swapfile, fstab = etc("/swapfile"), etc("/etc/fstab")
        if swapfile.exists():
            raise ConfigError(f"{swapfile} exists but is not in use; turn it on with swapon, or move it away")
        run("fallocate", "-l", str(size), str(swapfile))
        os.chmod(swapfile, 0o600)
        run("mkswap", str(swapfile))
        run("swapon", str(swapfile))
        text = fstab.read_text() if fstab.is_file() else ""
        if not re.search(r"^/swapfile\s", text, re.M):
            fstab.write_text(text.rstrip("\n") + ("\n" if text.strip() else "") + "/swapfile none swap sw 0 0\n")
        say(f"added {size // GIB} GiB of swap")
    if tmp_in_memory() and not tmp_moves_to_disk() and can_swap():
        run("systemctl", "mask", "tmp.mount")
        say("/tmp moves from memory to disk at the next reboot")


def memory_plan(_config: dict) -> list[str]:
    size = swap_missing()
    lines = [f"add {size // GIB} GiB of swap" if size else "swap is already there, or not possible here"]
    if tmp_in_memory() and not tmp_moves_to_disk():
        lines.append("move /tmp from memory to disk at the next reboot")
    return lines


# Docker ----------------------------------------------------------------------------------------------------------

def docker_needed(config: dict) -> bool:
    return any(answers.has(config, name) for name in NEEDS_DOCKER)


def docker_done(_config: dict) -> bool:
    return have("docker") and run("docker", "info", check=False, timeout=60).returncode == 0 \
        and run("systemctl", "is-enabled", "docker.service", check=False).stdout.strip() == "enabled"


def docker_run(_config: dict) -> None:
    if not have("docker"):
        release = dict(line.split("=", 1) for line in Path("/etc/os-release").read_text().splitlines() if "=" in line)
        system = release.get("ID", "").strip('"')
        codename = release.get("VERSION_CODENAME", "").strip('"')
        if system not in ("ubuntu", "debian") or not codename:
            raise ConfigError("Docker's own packages are for Ubuntu and Debian; install Docker, then run bootstrap again")
        keyring = etc("/etc/apt/keyrings/docker.asc")
        keyring.parent.mkdir(parents=True, exist_ok=True)
        run("curl", "-fsSL", "--proto", "=https", "-o", str(keyring), f"https://download.docker.com/linux/{system}/gpg")
        os.chmod(keyring, 0o644)
        arch = run("dpkg", "--print-architecture").stdout.strip()
        etc("/etc/apt/sources.list.d/docker.list").write_text(
            f"deb [arch={arch} signed-by={keyring}] https://download.docker.com/linux/{system} {codename} stable\n")
        daemon = etc("/etc/docker/daemon.json")
        if not daemon.exists():  # logs never fill the disk
            write_json(daemon, {"log-driver": "json-file", "log-opts": {"max-size": "10m", "max-file": "3"}})
        say("installing Docker from Docker's signed repository")
        apt("update")
        apt("install", *DOCKER_PACKAGES)
    run("systemctl", "enable", "--now", "docker")


def docker_plan(_config: dict) -> list[str]:
    return ["install Docker from Docker's signed repository" if not have("docker") else "start Docker at every boot"]


def host_package_reasons(config: dict) -> dict[str, str]:
    reasons = {name: "came with the server's operating system image" for name in image_packages()}
    reasons.update(packages(config))
    if docker_needed(config):
        reasons.update(DOCKER_PACKAGES)
    if answers.has(config, "coolify"):
        reasons.update(COOLIFY_PACKAGES)
    log(f"host packages recorded: {len(reasons)}")
    return reasons


def free_disk() -> int:
    return shutil.disk_usage(str(paths.state_root()) if paths.state_root().exists() else "/").free
