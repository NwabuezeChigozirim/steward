"""Read facts from the running machine. Nothing here changes anything, and nothing reads secret values."""

import ipaddress
import json
import os
import platform
import re
import shutil
import socket
import subprocess
from dataclasses import dataclass, field

DOCKER_FORMAT = (
    '{"id":{{json .Id}},"name":{{json .Name}},"image":{{json .Config.Image}},'
    '"state":{{json .State.Status}},"nano_cpus":{{json .HostConfig.NanoCpus}},'
    '"cpu_quota":{{json .HostConfig.CpuQuota}},"memory":{{json .HostConfig.Memory}},'
    '"ports":{{json .NetworkSettings.Ports}}}'
)


class Unavailable(Exception):
    """A fact cannot be read here, for example because a tool is missing or root is needed."""


def is_root() -> bool:
    return os.geteuid() == 0


def run(argv: list[str], timeout: int = 30) -> str:
    if shutil.which(argv[0]) is None:
        raise Unavailable(f"{argv[0]} is not installed")
    try:
        result = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as error:
        raise Unavailable(f"{argv[0]} did not answer within {timeout} seconds") from error
    if result.returncode != 0:
        message = result.stderr.strip().splitlines()[-1] if result.stderr.strip() else f"exit {result.returncode}"
        raise Unavailable(f"{' '.join(argv[:2])} failed: {message}")
    return result.stdout


@dataclass
class Listener:
    proto: str
    address: str
    port: int
    processes: list[str] = field(default_factory=list)

    @property
    def scope(self) -> str:
        if self.address in ("*", "0.0.0.0", "::"):
            return "all"
        try:
            return "loopback" if ipaddress.ip_address(self.address).is_loopback else "address"
        except ValueError:
            return "address"


def parse_ss(output: str) -> list[Listener]:
    merged: dict[tuple[str, str, int], Listener] = {}
    for line in output.splitlines():
        columns = line.split()
        if len(columns) < 5:
            continue
        proto, local = columns[0], columns[4]
        if proto not in ("tcp", "udp"):
            continue
        host, _, port = local.rpartition(":")
        if not port.isdigit():
            continue
        host = host.split("%", 1)[0].strip("[]")
        key = (proto, host, int(port))
        listener = merged.setdefault(key, Listener(proto, host, int(port)))
        for name in re.findall(r'\("([^"]+)",pid=', " ".join(columns[6:])):
            if name not in listener.processes:
                listener.processes.append(name)
    return sorted(merged.values(), key=lambda l: (l.port, l.proto, l.address))


def listeners() -> list[Listener]:
    return parse_ss(run(["ss", "-H", "-tulpn"]))


@dataclass
class Container:
    name: str
    image: str
    state: str
    nano_cpus: int
    cpu_quota: int
    memory: int
    published: list[tuple[str, str, str]]

    @property
    def has_cpu_ceiling(self) -> bool:
        return self.nano_cpus > 0 or self.cpu_quota > 0

    @property
    def has_memory_ceiling(self) -> bool:
        return self.memory > 0


def parse_container(record: dict) -> Container:
    published = []
    for container_port, bindings in (record.get("ports") or {}).items():
        for binding in bindings or []:
            published.append((binding.get("HostIp") or "0.0.0.0", binding.get("HostPort", ""), container_port))
    return Container(
        name=record["name"].lstrip("/"),
        image=record.get("image") or "",
        state=record.get("state") or "",
        nano_cpus=record.get("nano_cpus") or 0,
        cpu_quota=record.get("cpu_quota") or 0,
        memory=record.get("memory") or 0,
        published=published,
    )


def containers() -> list[Container]:
    ids = run(["docker", "ps", "-q"]).split()
    if not ids:
        return []
    output = run(["docker", "inspect", "--format", DOCKER_FORMAT, *ids])
    return sorted((parse_container(json.loads(line)) for line in output.splitlines() if line.strip()),
                  key=lambda c: c.name)


def timers() -> list[dict]:
    records = json.loads(run(["systemctl", "list-timers", "--all", "--output=json"]))
    return [{"unit": r.get("unit"), "activates": r.get("activates"),
             "next_us": r.get("next"), "last_us": r.get("last")} for r in records]


def _meminfo() -> dict[str, int]:
    values = {}
    with open("/proc/meminfo", encoding="utf-8") as handle:
        for line in handle:
            key, _, rest = line.partition(":")
            values[key] = int(rest.split()[0]) * 1024
    return values


def _os_name() -> str:
    try:
        with open("/etc/os-release", encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("PRETTY_NAME="):
                    return line.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    return platform.system()


def host() -> dict:
    memory = _meminfo()
    disk = shutil.disk_usage("/")
    with open("/proc/uptime", encoding="utf-8") as handle:
        uptime = float(handle.read().split()[0])
    return {
        "hostname": socket.gethostname(),
        "os": _os_name(),
        "kernel": platform.release(),
        "uptime_seconds": int(uptime),
        "cpus": os.cpu_count(),
        "load": [round(x, 2) for x in os.getloadavg()],
        "memory_total": memory.get("MemTotal", 0),
        "memory_available": memory.get("MemAvailable", 0),
        "swap_total": memory.get("SwapTotal", 0),
        "swap_free": memory.get("SwapFree", 0),
        "disk_total": disk.total,
        "disk_free": disk.free,
    }
