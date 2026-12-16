"""Resource limits (D62-D65): container ceilings, the agent slice, bounded host jobs, pressure and right-sizing.

config/resources.json:

    {"containers": {"default": {"cpus": 1, "memory_mib": 1024},
                    "containers": {"<container name>": {"cpus": 2, "memory_mib": 1536}},
                    "resources": {"<coolify.resourceName>": {...}},
                    "services": {"<coolify.resourceName>:<compose service>": {...}}},
     "agents": {"cpu_cores": 4, "memory_percent": 60, "cpu_weight": 50,
                "services": ["remote-agent.service"], "slices": ["user-0.slice"]},
     "run_defaults": {"cpus": 2, "memory_mib": 2048},
     "pressure": {"memory_percent": 80, "swap_percent": 50}}
"""

import json
import math
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from steward import paths
from steward.config import ConfigError, read_optional

FIELDS = ('{"id":{{json .Id}},"name":{{json .Name}},"labels":{{json .Config.Labels}},'
          '"nano":{{json .HostConfig.NanoCpus}},"quota":{{json .HostConfig.CpuQuota}},'
          '"period":{{json .HostConfig.CpuPeriod}},"memory":{{json .HostConfig.Memory}},"pid":{{json .State.Pid}}}')
AGENT_SLICE = "steward-agents.slice"
MIB = 1024 ** 2


def _limits(value, where: str) -> dict:
    if not isinstance(value, dict) or set(value) != {"cpus", "memory_mib"}:
        raise ConfigError(f"{where} must have exactly cpus and memory_mib")
    if not isinstance(value["cpus"], (int, float)) or isinstance(value["cpus"], bool) or value["cpus"] <= 0:
        raise ConfigError(f"{where}: cpus must be a positive number")
    if not isinstance(value["memory_mib"], int) or isinstance(value["memory_mib"], bool) or value["memory_mib"] < 64:
        raise ConfigError(f"{where}: memory_mib must be a whole number of at least 64")
    return value


def load() -> dict:
    path = paths.config_file("resources")
    data = read_optional(path, {"containers", "agents", "run_defaults", "pressure"})
    containers = data.get("containers", {"default": {"cpus": 1, "memory_mib": 1024}})
    if not isinstance(containers, dict) or set(containers) - {"default", "containers", "resources", "services"}:
        raise ConfigError(f"{path}: containers has only default, containers, resources and services")
    _limits(containers.get("default", {"cpus": 1, "memory_mib": 1024}), f"{path}: containers.default")
    for section in ("containers", "resources", "services"):
        for key, value in (containers.get(section) or {}).items():
            _limits(value, f"{path}: containers.{section}.{key}")
    agents = data.get("agents", {})
    allowed = {"cpu_cores", "memory_percent", "cpu_weight", "services", "slices"}
    if not isinstance(agents, dict) or set(agents) - allowed:
        raise ConfigError(f"{path}: agents may only set {', '.join(sorted(allowed))}")
    agents = {"cpu_cores": 4, "memory_percent": 60, "cpu_weight": 50, "services": [], "slices": [], **agents}
    if not (isinstance(agents["cpu_cores"], (int, float)) and 0 < agents["cpu_cores"] <= (os.cpu_count() or 1)):
        raise ConfigError(f"{path}: agents.cpu_cores must be between 0 and the number of cores")
    if not (isinstance(agents["memory_percent"], int) and 10 <= agents["memory_percent"] <= 90):
        raise ConfigError(f"{path}: agents.memory_percent must be a whole number from 10 to 90")
    if not (isinstance(agents["cpu_weight"], int) and 1 <= agents["cpu_weight"] <= 10000):
        raise ConfigError(f"{path}: agents.cpu_weight must be from 1 to 10000 (production containers use 100)")
    for key, suffix in (("services", ".service"), ("slices", ".slice")):
        if not isinstance(agents[key], list) or not all(isinstance(u, str) and u.endswith(suffix) for u in agents[key]):
            raise ConfigError(f"{path}: agents.{key} must be a list of {suffix} unit names")
    run_defaults = _limits(data.get("run_defaults", {"cpus": 2, "memory_mib": 2048}), f"{path}: run_defaults")
    pressure = {"memory_percent": 80, "swap_percent": 50, **data.get("pressure", {})}
    return {"containers": {"default": containers.get("default", {"cpus": 1, "memory_mib": 1024}),
                           "containers": containers.get("containers") or {},
                           "resources": containers.get("resources") or {},
                           "services": containers.get("services") or {}},
            "agents": agents, "run_defaults": run_defaults, "pressure": pressure}


def containers() -> list[dict]:
    if shutil.which("docker") is None:  # a machine without Docker has no containers to limit
        return []
    ids = subprocess.run(["docker", "ps", "-q"], capture_output=True, text=True, timeout=30).stdout.split()
    if not ids:
        return []
    output = subprocess.run(["docker", "inspect", "--format", FIELDS, *ids], capture_output=True, text=True,
                            timeout=60).stdout
    result = []
    for line in output.splitlines():
        record = json.loads(line)
        record["name"] = record["name"].lstrip("/")
        record["labels"] = record["labels"] or {}
        result.append(record)
    return result


def actual_cpu(record: dict) -> int:
    if record.get("nano"):
        return record["nano"]
    if (record.get("quota") or 0) > 0:
        return int(record["quota"] / (record.get("period") or 100000) * 1e9)
    return 0


def budget_key(record: dict, budgets: dict) -> tuple[str, dict | None]:
    resource = record["labels"].get("coolify.resourceName", "")
    service = record["labels"].get("com.docker.compose.service", "")
    for section, key in (("containers", record["name"]), ("services", f"{resource}:{service}"), ("resources", resource)):
        if key and key in budgets[section]:
            return f"{section}:{key}", budgets[section][key]
    return f"default:{record['name']}", None


def desired(record: dict, budgets: dict) -> tuple[int, int]:
    _, limits = budget_key(record, budgets)
    if limits:
        return int(limits["cpus"] * 1e9), limits["memory_mib"] * MIB
    default = budgets["default"]
    return (actual_cpu(record) or int(default["cpus"] * 1e9), record.get("memory") or default["memory_mib"] * MIB)


def memory_current(pid: int) -> int | None:
    try:
        line = next(l for l in Path(f"/proc/{pid}/cgroup").read_text().splitlines() if l.startswith("0:"))
        return int(Path("/sys/fs/cgroup" + line.split(":", 2)[2], "memory.current").read_text())
    except (OSError, StopIteration, ValueError):
        return None


def safe_memory_change(current: int | None, old: int, new: int) -> bool:
    """Refuse lowering or adding a memory ceiling to below 125% of what the container uses now."""
    if new == old or current is None:
        return True
    return current <= new * 0.8


def reconcile(budgets: dict, records: list[dict], apply: bool) -> list[dict]:
    actions = []
    for record in records:
        cpu, memory = desired(record, budgets)
        if actual_cpu(record) == cpu and record.get("memory") == memory:
            continue
        action = {"container": record["name"], "cpus": cpu / 1e9, "memory_mib": memory // MIB, "result": "needed"}
        if apply:
            current = memory_current(record.get("pid") or 0)
            if not safe_memory_change(current, record.get("memory") or 0, memory):
                action["result"] = "refused: current memory exceeds 80% of the new ceiling; review the budget"
            else:
                update = ["docker", "update"]
                if actual_cpu(record) != cpu:
                    update += (["--cpu-period", "100000", "--cpu-quota", str(int(cpu / 1e9 * 100000))]
                               if (record.get("quota") or 0) > 0 else ["--cpus", str(cpu / 1e9)])
                if record.get("memory") != memory:
                    update += ["--memory", str(memory), "--memory-swap", str(memory * 2)]
                result = subprocess.run([*update, record["id"]], capture_output=True, text=True, timeout=60)
                action["result"] = "updated" if result.returncode == 0 else f"failed: {result.stderr.strip()[-200:]}"
        actions.append(action)
    return actions


def agent_slice_files(agents: dict) -> dict[Path, str]:
    units = Path(os.environ.get("STEWARD_SYSTEMD_DIR", "/etc/systemd/system"))
    body = (f"CPUQuota={int(agents['cpu_cores'] * 100)}%\nMemoryMax={agents['memory_percent']}%\n"
            f"CPUWeight={agents['cpu_weight']}\n")
    files = {units / AGENT_SLICE: f"[Unit]\nDescription=Steward: AI agent sessions and their jobs (D62)\n\n[Slice]\n{body}"}
    for slice_name in agents["slices"]:
        files[units / f"{slice_name}.d" / "50-steward.conf"] = f"# Steward agent ceiling (D62)\n[Slice]\n{body}"
    for service in agents["services"]:
        files[units / f"{service}.d" / "50-steward-slice.conf"] = (
            f"# Steward (D62): run in the agent slice; takes effect at the service's next restart\n"
            f"[Service]\nSlice={AGENT_SLICE}\n")
    return files


def slice_limits(name: str) -> dict:
    path = Path("/sys/fs/cgroup") / name
    if name.startswith("user-") and name != "user.slice":
        path = Path("/sys/fs/cgroup/user.slice") / name
    try:
        return {"cpu.max": (path / "cpu.max").read_text().strip(), "memory.max": (path / "memory.max").read_text().strip(),
                "cpu.weight": (path / "cpu.weight").read_text().strip(),
                "memory.current": int((path / "memory.current").read_text())}
    except OSError:
        return {}


def expected_cgroup(agents: dict, total_memory: int) -> dict:
    return {"cpu.max": f"{int(agents['cpu_cores'] * 100000)} 100000",
            "memory.max": agents["memory_percent"] * total_memory // 100, "cpu.weight": str(agents["cpu_weight"])}


def total_memory() -> int:
    with open("/proc/meminfo", encoding="utf-8") as handle:
        for line in handle:
            if line.startswith("MemTotal:"):
                return int(line.split()[1]) * 1024
    return 0


def parse_size(text: str) -> int:
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([KMGT]?)i?B?", text.strip(), re.I)
    if not match:
        raise ValueError(f"'{text}' is not a size like 512M or 2G")
    factor = {"": 1, "K": 1024, "M": MIB, "G": 1024 ** 3, "T": 1024 ** 4}[match.group(2).upper()]
    return int(float(match.group(1)) * factor)


def samples_dir() -> Path:
    return paths.state_root() / "resources" / "samples"


def record_sample(records: list[dict], stats: dict[str, dict], budgets: dict, now: float | None = None) -> Path:
    directory = samples_dir()
    directory.mkdir(parents=True, exist_ok=True)
    os.chmod(directory.parent, 0o700)
    stamp = time.gmtime(now or time.time())
    path = directory / f"{time.strftime('%Y-%m-%d', stamp)}.jsonl"
    with open(path, "a", encoding="utf-8") as handle:
        for record in records:
            usage = stats.get(record["name"])
            if usage:
                key, _ = budget_key(record, budgets)
                handle.write(json.dumps({"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", stamp), "key": key,
                                         "cpu": usage["cpu"], "memory": usage["memory"]}) + "\n")
    for old in sorted(directory.glob("*.jsonl"))[:-14]:
        old.unlink()
    return path


def suggestions(samples: list[dict], records: list[dict], budgets: dict) -> list[dict]:
    """Propose ceilings from observed peaks: memory peak x1.3 rounded up to 64 MiB, CPU peak x1.5 rounded up to
    0.25 cores. Only keys with at least 12 samples, and only where the change is worth making."""
    peaks: dict[str, dict] = {}
    for sample in samples:
        peak = peaks.setdefault(sample["key"], {"cpu": 0.0, "memory": 0, "count": 0})
        peak["cpu"] = max(peak["cpu"], sample["cpu"])
        peak["memory"] = max(peak["memory"], sample["memory"])
        peak["count"] += 1
    current = {budget_key(r, budgets)[0]: (actual_cpu(r) / 1e9, (r.get("memory") or 0) // MIB) for r in records}
    proposals = []
    for key, peak in sorted(peaks.items()):
        if peak["count"] < 12 or key not in current:
            continue
        memory = max(64, math.ceil(peak["memory"] * 1.3 / MIB / 64) * 64)
        cpus = max(0.25, math.ceil(peak["cpu"] * 1.5 * 4) / 4)
        now_cpu, now_memory = current[key]
        if abs(memory - now_memory) > max(64, now_memory * 0.2) or abs(cpus - now_cpu) >= 0.5:
            proposals.append({"key": key, "cpus": cpus, "memory_mib": memory, "now_cpus": now_cpu,
                              "now_memory_mib": now_memory, "peak_memory_mib": peak["memory"] // MIB,
                              "peak_cpus": round(peak["cpu"], 2), "samples": peak["count"]})
    return proposals


def docker_stats() -> dict[str, dict]:
    if shutil.which("docker") is None:
        return {}
    output = subprocess.run(["docker", "stats", "--no-stream", "--format", "{{.Name}}|{{.CPUPerc}}|{{.MemUsage}}"],
                            capture_output=True, text=True, timeout=60).stdout
    stats = {}
    for line in output.splitlines():
        name, cpu, memory = line.split("|")
        try:
            stats[name] = {"cpu": float(cpu.rstrip("%")) / 100, "memory": parse_size(memory.split("/")[0].strip())}
        except ValueError:
            continue
    return stats


def oom_kills(since: str = "24 hours ago") -> list[str]:
    output = subprocess.run(["journalctl", "-k", "--since", since, "--no-pager", "-o", "cat"], capture_output=True,
                            text=True, timeout=30).stdout
    return re.findall(r"oom-kill:.*?task=([^,\s]+)", output)
