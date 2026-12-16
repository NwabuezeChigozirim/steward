"""Health (D83-D86): disk with a forecast, services, certificates, time, journal, patches, reboots, safe fixes.

config/health.json (all optional):

    {"disk_percent": 85, "inode_percent": 85, "forecast_days": 14, "cert_days": 21, "journal_max_mb": 500,
     "reboot_days": 7, "ignore_units": [{"name": "systemd-networkd-wait-online.service", "why": "..."}],
     "certificate_hosts": ["example.com"]}
"""

import json
import os
import shutil
import socket
import ssl
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

from steward import paths
from steward.config import ConfigError, read_optional

DEFAULTS = {"disk_percent": 85, "inode_percent": 85, "forecast_days": 14, "cert_days": 21, "journal_max_mb": 500,
            "reboot_days": 7, "ignore_units": [], "certificate_hosts": []}


def settings() -> dict:
    path = paths.config_file("health")
    data = {**DEFAULTS, **read_optional(path, set(DEFAULTS))}
    for key in ("disk_percent", "inode_percent"):
        if not isinstance(data[key], int) or not 50 <= data[key] <= 99:
            raise ConfigError(f"{path}: {key} must be a whole number from 50 to 99")
    for key in ("forecast_days", "cert_days", "journal_max_mb", "reboot_days"):
        if not isinstance(data[key], int) or isinstance(data[key], bool) or data[key] < 1:
            raise ConfigError(f"{path}: {key} must be a positive whole number")
    if not isinstance(data["ignore_units"], list) or not all(
            isinstance(u, dict) and set(u) == {"name", "why"} for u in data["ignore_units"]):
        raise ConfigError(f"{path}: ignore_units must be a list of {{name, why}}")
    if not isinstance(data["certificate_hosts"], list) or not all(isinstance(h, str) for h in data["certificate_hosts"]):
        raise ConfigError(f"{path}: certificate_hosts must be a list of host names")
    data["ignore_units"] = {u["name"] for u in data["ignore_units"]}
    return data


def state_dir() -> Path:
    directory = paths.state_root() / "health"
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def disk_usage(path: str = "/") -> dict:
    usage = shutil.disk_usage(path)
    stats = os.statvfs(path)
    inodes_used = (stats.f_files - stats.f_ffree) / stats.f_files * 100 if stats.f_files else 0.0
    return {"total": usage.total, "used": usage.used, "percent": usage.used / usage.total * 100,
            "inode_percent": inodes_used}


def record_disk(sample: dict, now: float | None = None) -> list[dict]:
    """Append a disk sample and return the last 30 days of samples."""
    path = state_dir() / "disk.jsonl"
    now = now or time.time()
    history = []
    if path.exists():
        history = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    history = [h for h in history if h["time"] > now - 30 * 86400]
    history.append({"time": now, "used": sample["used"], "total": sample["total"]})
    path.write_text("".join(json.dumps(h) + "\n" for h in history))
    return history


def days_until_full(history: list[dict]) -> float | None:
    """Linear forecast from the oldest and newest samples at least a day apart; None when not growing."""
    if len(history) < 2:
        return None
    first, last = history[0], history[-1]
    span = last["time"] - first["time"]
    if span < 86400 or last["used"] <= first["used"]:
        return None
    rate = (last["used"] - first["used"]) / span
    return (last["total"] - last["used"]) / rate / 86400


def failed_units(ignore: set[str]) -> list[str]:
    output = subprocess.run(["systemctl", "--failed", "--no-legend", "--plain"], capture_output=True, text=True,
                            timeout=30).stdout
    units = [line.split()[0] for line in output.splitlines() if line.strip()]
    return [u for u in units if u not in ignore and not u.startswith("run-u")]


def lost_at_reboot() -> list[tuple[str, str, str]]:
    """(subject, problem, fix) for Docker or a running container that would not come back after a reboot."""
    from steward import live
    ids = live.run(["docker", "ps", "-q"]).split()
    problems = []
    enabled = subprocess.run(["systemctl", "is-enabled", "docker.service"], capture_output=True, text=True, timeout=30)
    if enabled.stdout.strip() in ("disabled", "masked"):
        problems.append(("docker", "does not start at boot, so no container comes back",
                         "Run: systemctl enable docker"))
    if ids:
        output = live.run(["docker", "inspect", "--format",
                           "{{.Name}}|{{.HostConfig.RestartPolicy.Name}}|{{.HostConfig.AutoRemove}}", *ids])
        for line in sorted(output.splitlines()):
            name, policy, removed = line.lstrip("/").split("|")
            if removed != "true" and policy in ("", "no"):
                problems.append((name, "would not come back after a reboot (restart policy no)",
                                 f"Run: docker update --restart unless-stopped {name}, and set restart: "
                                 "unless-stopped where it is defined"))
    return problems


def troubled_containers() -> list[tuple[str, str]]:
    output = subprocess.run(["docker", "ps", "-a", "--format", "{{.Names}}|{{.Status}}|{{.State}}"],
                            capture_output=True, text=True, timeout=30).stdout
    problems = []
    for line in output.splitlines():
        name, status, state = line.split("|")
        if "(unhealthy)" in status:
            problems.append((name, "is unhealthy"))
        elif state == "restarting":
            problems.append((name, "is restarting in a loop"))
    return problems


def certificate_expiry(host: str, timeout: int = 10) -> datetime:
    context = ssl.create_default_context()
    with socket.create_connection((host, 443), timeout=timeout) as raw:
        with context.wrap_socket(raw, server_hostname=host) as tls:
            not_after = tls.getpeercert()["notAfter"]
    return datetime.fromtimestamp(ssl.cert_time_to_seconds(not_after), tz=timezone.utc)


def time_synchronised() -> bool:
    output = subprocess.run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"], capture_output=True,
                            text=True, timeout=10).stdout.strip()
    return output == "yes"


def journal_mb() -> int:
    output = subprocess.run(["journalctl", "--disk-usage"], capture_output=True, text=True, timeout=30).stdout
    for word in output.replace("(", " ").split():
        try:
            value = float(word[:-1])
        except ValueError:
            continue
        unit = word[-1].upper()
        if unit in "KMGT":
            return int(value * {"K": 1 / 1024, "M": 1, "G": 1024, "T": 1024 * 1024}[unit])
    return 0


def reboot_pending_days(now: float | None = None) -> float | None:
    flag = Path("/var/run/reboot-required")
    if not flag.exists():
        return None
    return ((now or time.time()) - flag.stat().st_mtime) / 86400


def security_updates() -> list[str]:
    output = subprocess.run(["apt", "list", "--upgradable"], capture_output=True, text=True, timeout=120).stdout
    return [line.split("/")[0] for line in output.splitlines() if "-security" in line]


def doctor_record_path() -> Path:
    return paths.state_root() / "doctor" / "last.json"


def last_doctor() -> dict | None:
    try:
        return json.loads(doctor_record_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
