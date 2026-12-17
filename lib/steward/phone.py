"""The phone link (D116): the operator's Android phone over Tailscale, for wireless debugging.

config/phone.json, all optional:

    {"device": "my-phone", "fixed_port": 5555, "direct_port": null, "cpus": 0.5, "memory_mib": 384}

device is the phone's name in Tailscale; without it, the only Android device there is used. fixed_port keeps the
phone reachable on mobile data and across Wi-Fi changes until it restarts; null uses wireless debugging alone.
direct_port publishes Tailscale's UDP port, declared public, so server and phone can talk directly instead of
through Tailscale's relays, which can be slow; it needs steward firewall docker-sync after the install.

The container steward-phone holds Tailscale and adb. Nothing else on the server is on the Tailscale network, no port
is published, and it refuses every incoming connection. Both identities live in the secrets home: losing the adb key
means pairing again.

Android opens wireless debugging on a new random port each time it is switched on, and switches it off at a restart.
So the watcher tries the fixed port, then looks for the random one, and from there sets the fixed port again.
"""

import json
import re
import subprocess
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from steward import events, paths
from steward.config import ConfigError, read_optional

KEYS = {"device", "fixed_port", "direct_port", "cpus", "memory_mib"}
CONTAINER = "steward-phone"
IMAGE = "steward-phone"
NETWORK = "steward-phone"
WATCHER = "steward-phone-watch.service"
# Where Linux, and so Android, takes random ports from.
RANDOM_PORTS = (30000, 60999)
# Wireless debugging on Android 14 to 16 could be entered without pairing before this patch (CVE-2026-0073).
SAFE_PATCH = "2026-05-01"
SECRETS = {"phone-tailscale": "Sign in again: steward phone signin", "phone-adb": "Pair the phone again: steward phone pair"}

SAYS = {
    "online": "connected",
    "away": "not reachable: the phone is off, has no network, or Tailscale is off on it",
    "debugging-off": "reachable, but debugging is off",
    "needs-pairing": "debugging is on, but the phone does not know this server",
    "needs-approval": "the phone is asking whether to allow this server",
    "signed-out": "this server is not signed in to Tailscale",
    "no-phone": "no Android phone in Tailscale yet",
    "paused": "paused by the operator",
    "down": "the link is not running",
}
FIX = {
    "debugging-off": "On the phone, with Wi-Fi on: Settings > Developer options > Wireless debugging, switch it on",
    "needs-pairing": "On the phone: Wireless debugging > Pair device with pairing code. Then: steward phone pair <code>",
    "needs-approval": "On the phone: tick 'Always allow from this computer' and tap Allow",
    "signed-out": "Run: steward phone signin, and open the address it gives",
    "no-phone": "Install Tailscale on the phone and sign in to the same account. With several phones, set device in config/phone.json",
    "down": "Run: steward capability enable phone",
}


@dataclass
class Link:
    state: str
    detail: str = ""
    serial: str = ""


def settings() -> dict:
    path = paths.config_file("phone")
    config = {"device": None, "fixed_port": 5555, "direct_port": None, "cpus": 0.5, "memory_mib": 384, **read_optional(path, KEYS)}
    if config["device"] is not None and (not isinstance(config["device"], str)
                                         or not re.match(r"^[A-Za-z0-9][A-Za-z0-9-]{0,62}$", config["device"])):
        raise ConfigError(f"{path}: device must be the phone's name in Tailscale")
    port = config["fixed_port"]
    if port is not None and (not isinstance(port, int) or isinstance(port, bool) or not 1024 <= port < RANDOM_PORTS[0]):
        raise ConfigError(f"{path}: fixed_port must be from 1024 to {RANDOM_PORTS[0] - 1}, or null")
    direct = config["direct_port"]
    if direct is not None and (not isinstance(direct, int) or isinstance(direct, bool) or not 1024 <= direct <= 65535):
        raise ConfigError(f"{path}: direct_port must be a UDP port from 1024 to 65535, or null")
    if not isinstance(config["cpus"], (int, float)) or isinstance(config["cpus"], bool) or not 0.1 <= config["cpus"] <= 4:
        raise ConfigError(f"{path}: cpus must be a number from 0.1 to 4")
    if not isinstance(config["memory_mib"], int) or isinstance(config["memory_mib"], bool) \
            or not 128 <= config["memory_mib"] <= 2048:
        raise ConfigError(f"{path}: memory_mib must be a whole number from 128 to 2048")
    return config


def inside(*command: str, timeout: int = 20) -> subprocess.CompletedProcess:
    """Run a command in the link's container. A hang counts as a failure: a phone can vanish at any moment."""
    try:
        return subprocess.run(["docker", "exec", CONTAINER, *command], capture_output=True, text=True, timeout=timeout,
                              stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(command, 124, "", "timed out")


# State on disk ------------------------------------------------------------------------------------------------

def state_dir() -> Path:
    return paths.state_root() / "phone"


def last() -> dict:
    try:
        return json.loads((state_dir() / "status.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save(link: Link, now: float | None = None) -> dict:
    """Record the link's state, and an event when it changed."""
    now = now or time.time()
    before = last()
    data = {**asdict(link), "kept": before.get("kept", False), "checked": now, "since": before.get("since", now) if before.get("state") == link.state else now,
            "last_online": now if link.state == "online" else before.get("last_online")}
    state_dir().mkdir(parents=True, exist_ok=True)
    temporary = state_dir() / "status.json.new"
    temporary.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    temporary.replace(state_dir() / "status.json")
    if before.get("state") != link.state:
        events.record_anywhere("manual", "phone", f"phone link: {SAYS[link.state]}")
    return data


def paused() -> bool:
    return (state_dir() / "paused").exists()


# Tailscale ----------------------------------------------------------------------------------------------------

def tailnet() -> dict | None:
    result = inside("tailscale", "status", "--json")
    try:
        return json.loads(result.stdout)
    except ValueError:
        return None


def names(peer: dict) -> set[str]:
    return {str(n).split(".")[0].lower() for n in (peer.get("HostName"), peer.get("DNSName")) if n}


def find_phone(status: dict, config: dict) -> dict | None:
    """The chosen phone, or the only Android device of the network."""
    peers = list((status.get("Peer") or {}).values())
    if config["device"]:
        return next((p for p in peers if config["device"].lower() in names(p)), None)
    phones = [p for p in peers if p.get("OS") == "android"]
    return phones[0] if len(phones) == 1 else None


def address(peer: dict) -> str | None:
    return next((ip for ip in peer.get("TailscaleIPs") or [] if ":" not in ip), None)


# adb ----------------------------------------------------------------------------------------------------------

def adb_state(serial: str) -> str:
    """What the adb server knows about a device: device, offline, unauthorized, or "" when it has none."""
    for line in inside("adb", "devices").stdout.splitlines()[1:]:
        name, _, state = line.partition("\t")
        if name == serial:
            return state.strip()
    return ""


def answers(serial: str) -> bool:
    """A real command, because adb can list a phone as connected long after it left."""
    result = inside("adb", "-s", serial, "shell", "echo", "steward", timeout=12)
    return result.returncode == 0 and result.stdout.strip() == "steward"


def connect(serial: str) -> str:
    """Connect afresh; "device" only when a command runs on the phone."""
    inside("adb", "disconnect", serial)
    said = inside("adb", "connect", serial, timeout=20).stdout.lower()
    state = adb_state(serial)
    if state == "device" and answers(serial):
        return "device"
    return "unauthorized" if "unauthorized" in state or "authenticate" in said else ""


def scan(ip: str) -> dict:
    result = inside("python3", "/opt/link/scan.py", ip, *map(str, RANDOM_PORTS), timeout=400)
    try:
        return json.loads(result.stdout)
    except ValueError:
        return {"tls": [], "plain": [], "other": []}


def fix_port(serial: str, ip: str, port: int) -> Link:
    """Ask the phone, over wireless debugging, to listen on the fixed port too."""
    inside("adb", "-s", serial, "tcpip", str(port))
    fixed = f"{ip}:{port}"
    state = ""
    for _ in range(4):
        time.sleep(2)
        state = connect(fixed)
        if state:
            break
    if state == "device":
        inside("adb", "disconnect", serial)
        return Link("online", "on the fixed port", fixed)
    if state == "unauthorized":
        return Link("needs-approval", "", fixed)
    if connect(serial) == "device":
        return Link("online", f"on wireless debugging only; the phone refused port {port}", serial)
    return Link("debugging-off", "the phone stopped answering while the fixed port was set")


def reconnect(config: dict) -> Link:
    """One pass: find the phone and connect to it, looking for the random port when the fixed one is closed."""
    if paused():
        return Link("paused")
    status = tailnet()
    if status is None:
        return Link("down")
    if status.get("BackendState") != "Running":
        return Link("signed-out")
    peer = find_phone(status, config)
    ip = address(peer) if peer else None
    if ip is None:
        return Link("no-phone")
    if not peer.get("Online"):
        return Link("away")
    waiting = fixed = None
    if config["fixed_port"]:
        fixed = f"{ip}:{config['fixed_port']}"
        state = connect(fixed)
        if state == "device":
            return Link("online", "on the fixed port", fixed)
        if state == "unauthorized":
            waiting = Link("needs-approval", "", fixed)
    before = last()
    known = before.get("serial", "")
    if before.get("state") == "online" and known.startswith(f"{ip}:") and known != fixed and connect(known) == "device":
        return fix_port(known, ip, config["fixed_port"]) if config["fixed_port"] else \
            Link("online", "on wireless debugging", known)
    if waiting:
        return waiting
    found = scan(ip)["tls"]
    for port in found:
        serial = f"{ip}:{port}"
        if connect(serial) == "device":
            return fix_port(serial, ip, config["fixed_port"]) if config["fixed_port"] else \
                Link("online", "on wireless debugging", serial)
    return Link("needs-pairing") if found else Link("debugging-off")


def still_online(link: dict) -> bool:
    """Cheap: asks only the adb server here, so a sleeping phone is not woken."""
    return link.get("state") == "online" and adb_state(link.get("serial", "")) == "device"


def reachable(config: dict) -> bool:
    """Tailscale sees the phone. Asks only Tailscale here."""
    status = tailnet() or {}
    peer = find_phone(status, config) if status.get("BackendState") == "Running" else None
    return bool(peer and peer.get("Online"))


def wait_for_operator(tries: int) -> int:
    """Seconds until the next try when only the operator can help: quick at first, then every 5 minutes, so the
    battery is spared and the phone is not asked again and again."""
    return min(30 * 2 ** min(tries, 4), 300)


class Watcher:
    """Decides, every few seconds, whether to leave the link alone, test it or reconnect."""

    def __init__(self, config: dict):
        self.config, self.tries, self.next_try = config, 0, 0.0

    def step(self, now: float) -> None:
        link = last()
        if not paused() and still_online(link):
            # A real command every 5 minutes: adb can call a phone connected long after it left.
            if now - link["checked"] < 300:
                return
            if now - health().get("checked", 0) > 1800:
                record_health(link["serial"], now)
            if answers(link["serial"]):
                save(Link("online", link["detail"], link["serial"]), now)
                return
        elif now < self.next_try:
            if not reachable(self.config):  # gone, perhaps restarting: try at once when it is back
                self.tries, self.next_try = 0, 0.0
                save(reconnect(self.config), now)
            return
        link = save(reconnect(self.config), now)
        state = link["state"]
        if state == "online" and not link.get("kept"):
            link["kept"] = keep_allowed(link["serial"])
            (state_dir() / "status.json").write_text(json.dumps(link, indent=2) + "\n", encoding="utf-8")
        if state in ("debugging-off", "needs-pairing", "needs-approval"):
            self.next_try, self.tries = now + wait_for_operator(self.tries), self.tries + 1
        else:
            self.tries, self.next_try = 0, 0.0


# What the operator and the checks see ----------------------------------------------------------------------------

def signin(wait: int = 30) -> str | None:
    """Start the sign-in and return the address the operator opens; None when already signed in."""
    status = tailnet()
    if status is None:
        raise ConfigError("the link is not running. " + FIX["down"])
    if status.get("BackendState") == "Running":
        return None
    subprocess.run(["docker", "exec", "-d", CONTAINER, "tailscale", "up", "--hostname", CONTAINER, "--shields-up",
                    "--accept-dns=false", "--accept-routes=false", "--netfilter-mode=off"], capture_output=True, timeout=20)
    for _ in range(wait):
        status = tailnet() or {}
        if status.get("AuthURL"):
            return status["AuthURL"]
        if status.get("BackendState") == "Running":
            return None
        time.sleep(1)
    raise ConfigError("Tailscale gave no sign-in address; try again in a minute")


def phone_address(config: dict) -> str:
    status = tailnet()
    peer = find_phone(status, config) if status and status.get("BackendState") == "Running" else None
    ip = address(peer) if peer else None
    if ip is None:
        raise ConfigError("the phone is not in Tailscale yet. " + FIX["signed-out" if not status or status.get(
            "BackendState") != "Running" else "no-phone"])
    return ip


def pair(config: dict, code: str, port: int | None = None, looks: int = 3) -> int:
    """Pair with the code on the phone's screen. Without a port, look for the pairing port: it is the open port that
    does not speak adb, and the screen may be opened a little after the command. Returns the port used."""
    if not re.fullmatch(r"\d{6}", code) or (port is not None and not 1024 <= port <= 65535):
        raise ConfigError("pairing needs the six-digit code from the phone's screen (and, if given, the port after the colon)")
    ip = phone_address(config)
    if port is not None:
        return pair_at(ip, port, code)
    tried: set[int] = set()
    for _ in range(looks):
        for candidate in scan(ip).get("other", []):
            if candidate in tried:
                continue
            tried.add(candidate)
            try:
                return pair_at(ip, candidate, code)
            except ConfigError as error:
                if "access rules" in str(error):
                    raise
        time.sleep(5)
    raise ConfigError("no pairing port answered. Open Wireless debugging > Pair device with pairing code on the phone, "
                      "keep it open, and run this again with the code it shows")


def pair_at(ip: str, port: int, code: str) -> int:
    result = inside("adb", "pair", f"{ip}:{port}", code, timeout=40)
    if result.returncode != 0 or "successfully paired" not in result.stdout.lower():
        if "timed out" in logs("2m"):
            raise ConfigError("the phone never answered. Tailscale's access rules probably keep this server from "
                              f"reaching it: allow {CONTAINER} to reach the phone on tcp 5555 and 30000-60999")
        said = (result.stdout + result.stderr).strip().splitlines()
        raise ConfigError(f"pairing failed ({said[-1] if said else 'no answer'}). Keep the pairing screen open and use "
                          "the port and code it shows now; they change each time")
    return port


def logs(since: str) -> str:
    """The link's own log; adb writes the real reason for a failure there, not to the command."""
    result = subprocess.run(["docker", "logs", "--since", since, CONTAINER], capture_output=True, text=True, timeout=30)
    return result.stdout + result.stderr


def keep_allowed(serial: str) -> bool:
    """Android forgets a computer after 7 days without use; 0 turns that off. Some brands refuse."""
    inside("adb", "-s", serial, "shell", "settings", "put", "global", "adb_allowed_connection_time", "0")
    return inside("adb", "-s", serial, "shell", "settings", "get", "global",
                  "adb_allowed_connection_time").stdout.strip() == "0"


def parse_info(output: str) -> dict:
    """The answer to INFO as plain facts."""
    sections = dict(re.findall(r"^== (\w+)\n(.*?)(?=^== |\Z)", output, re.S | re.M))
    battery = dict(re.findall(r"^\s*(level|status|temperature): (\d+)", sections.get("battery", ""), re.M))
    disk = (sections.get("storage", "").strip().splitlines() or [""])[-1].split()
    props = sections.get("build", "").splitlines() + [""] * 4
    return {"model": f"{props[0]} {props[1]}".strip(), "android": props[2], "patch": props[3],
            "battery": int(battery["level"]) if "level" in battery else None,
            "charging": battery.get("status") in ("2", "5"),
            "temperature": int(battery["temperature"]) / 10 if "temperature" in battery else None,
            "storage_free_gb": round(int(disk[3]) / 1048576, 1) if len(disk) > 3 and disk[3].isdigit() else None}


INFO = ("echo '== build'; getprop ro.product.manufacturer; getprop ro.product.model; getprop ro.build.version.release; "
        "getprop ro.build.version.security_patch; echo '== battery'; dumpsys battery; echo '== storage'; df -k /data")


def info(serial: str) -> dict:
    result = inside("adb", "-s", serial, "shell", INFO)
    if result.returncode != 0:
        raise ConfigError("the phone did not answer; run steward phone connect")
    return parse_info(result.stdout)


def health() -> dict:
    try:
        return json.loads((state_dir() / "health.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def record_health(serial: str, now: float | None = None) -> dict:
    """Battery, storage and version, read at most every 30 minutes, so the check can tell without waking the phone."""
    try:
        facts = {**info(serial), "checked": now or time.time()}
    except ConfigError:
        return {}
    (state_dir() / "health.json").write_text(json.dumps(facts, indent=2) + "\n", encoding="utf-8")
    return facts


def health_problems(facts: dict) -> list[tuple[str, str, str]]:
    problems = []
    if facts.get("storage_free_gb") is not None and facts["storage_free_gb"] < 2:
        problems.append(("phone storage", f"only {facts['storage_free_gb']} GB free", "Free space on the phone"))
    if facts.get("temperature") is not None and facts["temperature"] >= 45:
        problems.append(("phone battery", f"is at {facts['temperature']} °C", "Let the phone cool down"))
    if old_patch(facts.get("patch", "")):
        problems.append(("phone security update", f"is from {facts['patch']}: before May 2026 others could enter "
                         "wireless debugging without pairing", "Update the phone, or run: steward phone pause"))
    return problems


def old_patch(patch: str) -> bool:
    return bool(re.fullmatch(r"\d{4}-\d\d-\d\d", patch or "")) and patch < SAFE_PATCH


def key_expiries(status: dict, config: dict) -> list[tuple[str, str]]:
    """(who, date) for each side whose Tailscale sign-in runs out."""
    peer = find_phone(status, config)
    return [(who, node["KeyExpiry"][:10]) for who, node in (("this server", status.get("Self") or {}),
                                                            ("the phone", peer or {})) if node.get("KeyExpiry")]
