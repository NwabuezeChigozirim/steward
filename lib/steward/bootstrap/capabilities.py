"""Set up each chosen capability: write the settings it needs, then run its install. Never overwrites a setting."""

import os
import platform as machine_platform
import pwd
import subprocess
import tempfile
from pathlib import Path

from steward import backups as bk
from steward import commandpath, install, live, machine, paths, tools
from steward import resources as res
from steward.bootstrap import answers, system
from steward.bootstrap.common import APPROVAL, fill, log, read_json, run, say, steward, write_json
from steward.config import ConfigError

RESTIC = {"version": "0.20.0", "x86_64": ("amd64", "0ccd9fa7885074a24603b051e01bf9bd8b5e45d6a1791e9d9887e9e9372107f7"),
          "aarch64": ("arm64", "1188daded239bccb5952a01d2ad33e77a0d3dc34f9d9fc1e7fdda618d44938ef")}
SSH = {"proto": "tcp", "port": 22, "why": "SSH: the operator's way in to this server"}
OWN_PORTS = [SSH, {"proto": "udp", "port": 68, "why": "DHCP: the server gets its own address from the provider"},
             {"proto": "udp", "port": 546, "why": "DHCP for IPv6: the server gets its own address from the provider"}]


def ready(name: str) -> bool:
    """Listed, and installed on this server. Restored settings list capabilities that were never installed here."""
    listed, known = paths.enabled_capabilities(), machine.set_up()
    if known is None and install.live():  # set up before this was recorded
        known = listed
    return name in listed and name in (known or [])


def enable(name: str, *extra: str) -> None:
    """One install. The agents' files are brought up to date once, at the end, not after each."""
    result = steward("capability", "enable", name, "--no-refresh", *extra, check=False, timeout=5400)
    if result.returncode != 0:
        raise ConfigError(f"{name} could not be set up: {(result.stderr.strip() or result.stdout.strip())[-800:]}")
    say(f"{name} is set up")


def declare_ports(ports: list[dict]) -> None:
    path = paths.config_file("exposure")
    data = fill(path, {"public": [], "hosts": []})
    declared = {(p.get("proto"), p.get("port")) for p in data["public"]}
    added = [p for p in ports if (p["proto"], p["port"]) not in declared]
    if added:
        data["public"] += added
        write_json(path, data)


# Settings each capability needs ----------------------------------------------------------------------------------

def prepare_workspaces(_config: dict) -> None:
    data = fill(paths.config_file("workspaces"), {"user": "projects"})
    root = paths.workspaces_root()
    if not root.is_dir():
        root.mkdir(parents=True, mode=0o755)
    if "github_owner" not in data:
        owner = run("gh", "api", "user", "--jq", ".login", check=False, timeout=60)
        if owner.returncode == 0 and owner.stdout.strip():
            write_json(paths.config_file("workspaces"), {**data, "github_owner": owner.stdout.strip()})


def after_workspaces(_config: dict) -> None:
    user = read_json(paths.config_file("workspaces")).get("user", "projects")
    root = paths.workspaces_root()
    account = pwd.getpwnam(user)
    if root.stat().st_uid != account.pw_uid and not any(root.iterdir()):
        os.chown(root, account.pw_uid, account.pw_gid)


def own_ports() -> list[dict]:
    """Ports the server itself needs and has open now: the way in, and how it gets its address."""
    open_now = {(l.proto, l.port) for l in live.listeners() if l.scope != "loopback"}
    return [p for p in OWN_PORTS if (p["proto"], p["port"]) in open_now]


def own_ports_declared() -> bool:
    declared = {(p.get("proto"), p.get("port")) for p in read_json(paths.config_file("exposure")).get("public", [])}
    return all((p["proto"], p["port"]) in declared for p in own_ports())


def prepare_exposure(_config: dict) -> None:
    declare_ports(own_ports())


def agent_slices() -> list[str]:
    """The sessions agents start from: root's, and the account that ran bootstrap with sudo."""
    uids = ["0"] + ([os.environ["SUDO_UID"]] if os.environ.get("SUDO_UID", "0").isdigit()
                    and os.environ.get("SUDO_UID", "0") != "0" else [])
    return [f"user-{uid}.slice" for uid in uids]


def prepare_resources(_config: dict) -> None:
    cores = os.cpu_count() or 1
    path = paths.config_file("resources")
    fill(path, {"containers": {"default": {"cpus": 1, "memory_mib": 1024}, "containers": {}},
                "agents": {"cpu_cores": max(1, round(cores * 2 / 3)), "memory_percent": 60, "cpu_weight": 50,
                           "services": [], "slices": agent_slices()},
                "run_defaults": {"cpus": min(2, cores), "memory_mib": run_memory()}})
    data = read_json(path)
    if data["agents"].get("cpu_cores", 1) > cores:  # settings restored from a bigger server
        data["agents"]["cpu_cores"] = max(1, round(cores * 2 / 3))
        write_json(path, data)


def run_memory() -> int:
    """Half the memory for one build or install, between 512 MiB and 2 GiB."""
    return max(512, min(2048, live.host()["memory_total"] // res.MIB // 2))


def after_resources(_config: dict) -> None:
    steward("agent-limits", "apply", "--operator-approved", APPROVAL)


def limits_ready() -> bool:
    agents = res.load()["agents"]
    return all(p.is_file() and p.read_text() == text for p, text in res.agent_slice_files(agents).items())


def prepare_tools(config: dict) -> None:
    path = paths.config_file("host-packages")
    data = fill(path, {"allowed": []})
    listed = {entry["name"] for entry in data["allowed"]}
    added = [{"name": n, "why": why} for n, why in sorted(system.host_package_reasons(config).items()) if n not in listed]
    if added:
        data["allowed"] += added
        write_json(path, data)


def after_tools(_config: dict) -> None:
    """Restored settings list tools that are not on this server: install each again, the same version and checksum."""
    entries, _ = tools.load_all()
    for entry in entries:
        location = Path(entry["location"])
        if entry["kind"] != "download" or location.exists():
            continue
        record = tools.registry_dir() / f"{entry['name']}.json"
        saved = record.read_text(encoding="utf-8")
        record.unlink()  # tool add refuses a name that is listed
        commands = [word for command, target in entry["commands"].items()
                    for word in ("--command", f"{command}={Path(target).relative_to(location)}")]
        for command in entry["commands"]:  # a link that leads nowhere would be refused too
            link = tools.bin_dir() / command
            if link.is_symlink() and not link.exists():
                link.unlink()
        result = steward("tool", "add", entry["name"], "--version", entry["version"], "--purpose", entry["purpose"],
                         "--url", entry["source"], "--sha256", entry["sha256"], *commands, check=False)
        if result.returncode != 0:
            record.write_text(saved, encoding="utf-8")
            raise ConfigError(f"{entry['name']} from the saved settings could not be installed again: "
                              f"{result.stderr.strip()[-300:]}")
        say(f"installed {entry['name']} {entry['version']} again")


def prepare_access(config: dict) -> None:
    from steward.bootstrap import protect
    protect.record_inventory(restored=config["restore"] and not ready("access"))


def prepare_toolbox(_config: dict) -> None:
    cores, memory = os.cpu_count() or 1, live.host()["memory_total"] // res.MIB
    if cores < 2 or memory < 6000:
        fill(paths.config_file("toolbox"), {"cpus": float(min(2, cores)), "memory_mib": max(1024, min(3072, memory // 2))})


def prepare_backups(config: dict) -> None:
    try:
        bk.restic_binary()
    except ConfigError:
        arch = RESTIC.get(machine_platform.machine())
        if arch is None:
            raise ConfigError(f"no tested restic build for {machine_platform.machine()}; leave backups out") from None
        name = f"restic_{RESTIC['version']}_linux_{arch[0]}"
        steward("tool", "add", "restic", "--version", RESTIC["version"], "--purpose", "backup engine", "--command",
                f"restic={name}", "--sha256", arch[1], "--url",
                f"https://github.com/restic/restic/releases/download/v{RESTIC['version']}/{name}.bz2")
    path = paths.config_file("backups")
    data = fill(path, {"jobs": [], "rebuildable": []})
    jobs = [{"name": "steward", "type": "files", "paths": [str(paths.machine_root()), str(paths.secrets_root())],
             "why": "this server's settings and its secrets, which no repository holds"}]
    rebuildable = []
    if ready("coolify"):
        jobs.append({"name": "platform", "type": "platform", "why": "Coolify's database and its key: every app's setup"})
        rebuildable.append({"store": "coolify-redis", "why": "Coolify's cache and queue, which it fills again"})
    if ready("authelia"):
        jobs.append({"name": "gate", "type": "files", "paths": [str(paths.state_root() / "gate")],
                     "why": "the login gate's owner, password hash and second factor"})
    names = {job["name"] for job in data["jobs"]}
    stores = {entry["store"] for entry in data["rebuildable"]}
    data["jobs"] += [job for job in jobs if job["name"] not in names]
    data["rebuildable"] += [entry for entry in rebuildable if entry["store"] not in stores]
    write_json(path, data)


def operator_keys() -> list[str]:
    """The operator's own SSH public keys for root, of the kinds age can encrypt to."""
    path = paths.admin_home() / ".ssh" / "authorized_keys"
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    return [line.strip() for line in lines if line.startswith(("ssh-ed25519 ", "ssh-rsa "))
            and not line.rstrip().endswith("coolify")]


def issue_operator_key() -> None:
    """A second key that opens the backups without this server, locked to the operator's SSH key (D76)."""
    keys = operator_keys()
    if (paths.secrets_root() / "backup-operator-key.age").exists() or not keys:
        return
    with tempfile.NamedTemporaryFile("w", suffix=".pub") as handle:
        handle.write(keys[0] + "\n")
        handle.flush()
        steward("backup", "operator-key", "--recipient", handle.name, "--operator-approved", APPROVAL)


def after_backups(_config: dict) -> None:
    """A backup nobody restored is a hope. Make one, and read it back."""
    issue_operator_key()
    steward("backup", "run", timeout=3600)
    with tempfile.TemporaryDirectory(prefix="steward-restore-") as folder:
        target = Path(folder) / "restored"
        steward("backup", "restore", "steward", "--to", str(target))
        saved = next(target.rglob("machine.json"), None)
        if saved is None or saved.read_bytes() != (paths.machine_root() / "machine.json").read_bytes():
            raise ConfigError("the first backup was made, but reading it back did not give the same settings")
    say("the first backup was made and read back")


def register_tools(_config: dict) -> None:
    """Every command on the shared PATH has an entry saying where it came from and how it updates."""
    entries, _ = tools.load_all()
    claimed = set(tools.registered_targets(entries))
    from steward.bootstrap import harness
    rows = [("steward", "steward", paths.framework_root(), "its Git repository",
             f"git -C {paths.framework_root()} pull, then steward apply --install", "runs this server")]
    rows += [(v.name, v.command, Path(v.binary() or "/").parent, v.url, "it updates itself", f"the {v.label} agent")
             for v in harness.VENDORS if v.installed() and v.name in answers.chosen_agents(_config)]
    directory = tools.bin_dir()
    for name, command, location, source, update, purpose in rows:
        targets = {command: str(commandpath.wanted([]).get(command) or (location / command))} if name == "steward" \
            else {command: str(location / command)}
        if directory.is_dir():  # an installer may link a second name for the same program
            for link in directory.iterdir():
                if link.is_symlink() and link.name not in claimed and Path(os.readlink(link)).parent == location:
                    targets[link.name] = os.readlink(link)
        if set(targets) <= claimed or any(e["name"] == name for e in entries):
            continue
        tools.save({"name": name, "version": "keeps itself up to date" if name != "steward" else "main",
                    "source": source, "sha256": None, "kind": "existing", "purpose": purpose,
                    "installed_by": "steward bootstrap", "installed": today(), "update": update, "users": "root",
                    "location": str(location), "commands": targets})
    if Path("/opt/containerd").is_dir() and not any(e["name"] == "containerd" for e in entries):
        tools.save({"name": "containerd", "version": "from its package", "source": "Docker's apt repository",
                    "sha256": None, "kind": "apt", "purpose": "Docker's container runtime keeps files here",
                    "installed_by": "steward bootstrap", "installed": today(), "update": "apt-get upgrade",
                    "users": "root", "location": "/opt/containerd", "commands": {}})


def today() -> str:
    from steward import todos
    return todos.today().isoformat()


PREPARE = {"workspaces": prepare_workspaces, "exposure": prepare_exposure, "resource-limits": prepare_resources,
           "tools": prepare_tools, "access": prepare_access, "toolbox": prepare_toolbox, "backups": prepare_backups}
AFTER = {"workspaces": after_workspaces, "tools": after_tools, "resource-limits": after_resources, "backups": after_backups}


def set_up(config: dict, name: str) -> None:
    if name in PREPARE:
        PREPARE[name](config)
    log(f"set up {name}")
    enable(name)
    if name in AFTER:
        AFTER[name](config)


# The steps -------------------------------------------------------------------------------------------------------

def group(config: dict, which: str) -> list[str]:
    """exposure and access come early, so the server is protected before anything else is installed on it."""
    names = answers.chosen(config)
    early = [n for n in names if n in ("exposure", "access")]
    late = [n for n in names if n == "backups"]
    if which == "early":
        return early
    if which == "late":
        return late
    return [n for n in names if n not in early + late + answers.HOSTING + ["private-web"]]


def step_done(which: str):
    def done(config: dict) -> bool:
        names = group(config, which)
        return all(ready(n) for n in names) and ("resource-limits" not in names or limits_ready()) \
            and ("exposure" not in names or own_ports_declared())
    return done


def step_run(which: str):
    def go(config: dict) -> None:
        for name in group(config, which):
            if not ready(name):
                set_up(config, name)
            elif name == "resource-limits" and not limits_ready():
                after_resources(config)
            elif name == "exposure":
                prepare_exposure(config)
    return go


def step_plan(which: str):
    return lambda config: [f"set up {n}" for n in group(config, which) if not ready(n)] or ["everything is already set up"]


def step_needed(which: str):
    return lambda config: bool(group(config, which))


def registered_done(config: dict) -> bool:
    """The registry and the package list change whenever a step installs something, so they come last."""
    if not answers.has(config, "tools"):
        return True
    entries, problems = tools.load_all()
    if problems:
        return False
    allowed = tools.allowed_packages()
    known = {entry["name"] for entry in entries}
    return all(name in allowed for name in system.host_package_reasons(config)) and "steward" in known \
        and all(a in known for a in answers.chosen_agents(config)) and not tools.unregistered_commands(entries) \
        and ("containerd" in known or not Path("/opt/containerd").is_dir())


def registered_run(config: dict) -> None:
    prepare_tools(config)
    register_tools(config)


def command_exists(name: str) -> bool:
    return subprocess.run(["sh", "-c", f"command -v {name}"], capture_output=True).returncode == 0
