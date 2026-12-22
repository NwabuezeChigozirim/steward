"""The shared toolbox (D106): one image with the tools agents use all the time, run in throwaway containers.

The image is built from a recipe: the toolbox capability's base fragment, then every enabled capability's
toolbox/*.dockerfile, then the machine's own <machine repository>/toolbox/*.dockerfile. Each fragment says what it
adds in its header:

    # @tool     ghidra 12.2
    # @purpose  Native disassembly and decompilation for REA
    # @command  analyzeHeadless

The image tag is the first 12 hex characters of the recipe's SHA-256, so a changed recipe is a new image. Each
command a fragment names gets a shim in /opt/steward-tools/toolbox/bin, linked into /usr/local/bin, that runs
`steward toolbox exec <command>`: a container that is removed when the command ends, running as the workspace
account, with the workspace root mounted at the same path, one shared home for caches and tool state, no
capabilities, and the CPU, memory and process ceilings from config/toolbox.json. It never mounts /root, the
secrets home, or the Docker socket.

The network is bridge or none, from config/toolbox.json. A run may instead ask for `project:<slug>` (D-20261222-cddy):
the default network of a registered, active project's own Compose stack, so a tool such as a browser can reach that
project's development servers. It is asked for one run at a time with --network, never by the settings or by
STEWARD_TOOLBOX_NETWORK (which could stay exported and widen every later run), and it joins that one network only.
"""

import hashlib
import json
import os
import pwd
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from steward import paths
from steward.config import ConfigError, read_optional

REPOSITORY = "steward-toolbox"
LABEL = "steward.toolbox"
RUN_LABEL = "steward.toolbox.run"
NETWORKS = ("bridge", "none")
PROJECT_NETWORK = re.compile(r"^project:([a-z0-9][a-z0-9_-]{0,62})$")
HOME_IN_CONTAINER = "/toolbox-home"
DEFAULTS = {"network": "bridge", "cpus": 2.0, "memory_mib": 3072, "pids": 1024, "tmp_mib": 2048}
HEADER = re.compile(r"^#\s*@(tool|purpose|command)\s+(.+?)\s*$")
COMMAND_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$")
PASS_ENV = re.compile(r"^(REA|GHIDRA|JADX)_[A-Z0-9_]+$")
FORBIDDEN = re.compile(r"^\s*(FROM|COPY|ADD|USER|ENTRYPOINT|VOLUME|EXPOSE)\b", re.I | re.M)
DOWNLOAD = re.compile(r"\b(curl|wget)\s+(-|https?://)")


@dataclass
class Fragment:
    source: str          # capability name, "machine", or "toolbox" for the base
    path: Path
    text: str
    tools: list[dict] = field(default_factory=list)   # {"name", "version", "purpose"}
    commands: list[str] = field(default_factory=list)


def settings() -> dict:
    path = paths.config_file("toolbox")
    data = read_optional(path, set(DEFAULTS))
    merged = {**DEFAULTS, **data}
    if merged["network"] not in NETWORKS:
        raise ConfigError(f"{path}: network must be one of {', '.join(NETWORKS)}")
    cpus = merged["cpus"]
    if isinstance(cpus, bool) or not isinstance(cpus, (int, float)) or not 0.1 <= cpus <= 64:
        raise ConfigError(f"{path}: cpus must be a number from 0.1 to 64")
    for key, low, high in (("memory_mib", 256, 262144), ("pids", 64, 65536), ("tmp_mib", 64, 65536)):
        value = merged[key]
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise ConfigError(f"{path}: {key} must be a whole number from {low} to {high}")
    return merged


def shim_dir() -> Path:
    return Path(os.environ.get("STEWARD_TOOLS_ROOT", "/opt/steward-tools")) / "toolbox" / "bin"


def bin_dir() -> Path:
    return Path(os.environ.get("STEWARD_BIN_DIR", "/usr/local/bin"))


def state_dir() -> Path:
    return paths.state_root() / "toolbox"


def home_dir() -> Path:
    return state_dir() / "home"


def current_file() -> Path:
    return state_dir() / "current.json"


def base_fragment() -> Path:
    return paths.catalog_dir() / "toolbox" / "toolbox" / "base.dockerfile"


def parse(source: str, path: Path) -> Fragment:
    text = path.read_text(encoding="utf-8")
    fragment = Fragment(source, path, text)
    for line in text.splitlines():
        match = HEADER.match(line)
        if not match:
            continue
        key, value = match.groups()
        if key == "tool":
            name, _, version = value.partition(" ")
            fragment.tools.append({"name": name, "version": version.strip(), "purpose": ""})
        elif key == "purpose" and fragment.tools:
            fragment.tools[-1]["purpose"] = value
        elif key == "command":
            fragment.commands.append(value)
    return fragment


def fragment_problems(fragment: Fragment, base: bool = False) -> list[str]:
    where = f"{fragment.source}: {fragment.path.name}"
    problems = []
    if not fragment.tools or any(not t["version"] or not t["purpose"] for t in fragment.tools):
        problems.append(f"{where}: every '# @tool name version' needs a version and a '# @purpose' line after it")
    for command in fragment.commands:
        if not COMMAND_NAME.match(command):
            problems.append(f"{where}: '{command}' is not a plain command name")
    body = "\n".join(line for line in fragment.text.splitlines() if not line.lstrip().startswith("#"))
    if base:
        if not re.search(r"^\s*FROM\s+\S+@sha256:[0-9a-f]{64}\b", body, re.I | re.M):
            problems.append(f"{where}: the base must start FROM an image pinned by @sha256 digest")
    else:
        found = FORBIDDEN.search(body)
        if found:
            problems.append(f"{where}: a fragment may not use {found.group(1).upper()}; it only adds RUN and ENV")
    if DOWNLOAD.search(body) and "sha256sum" not in body:
        problems.append(f"{where}: every download must be checked with sha256sum -c")
    return problems


def fragments(including: tuple[str, ...] | list[str] = ()) -> list[Fragment]:
    """Base first, then enabled capabilities by name, then the machine's own, each sorted by file name.

    including names capabilities that are being enabled: their install builds the toolbox before
    machine.json lists them, so their fragments must count already."""
    capabilities = dict(paths.enabled_capability_dirs())
    for name in including:
        root = paths.capability_root(name)
        if root is None:
            raise ConfigError(f"no capability named {name}")
        capabilities[name] = root
    found = [parse("toolbox", base_fragment())]
    for name, capability in sorted(capabilities.items()):
        folder = capability / "toolbox"
        if folder.is_dir():
            for path in sorted(folder.glob("*.dockerfile")):
                if path.resolve() != base_fragment().resolve():
                    found.append(parse(name, path))
    machine = paths.machine_root() / "toolbox"
    if machine.is_dir():
        found += [parse("machine", path) for path in sorted(machine.glob("*.dockerfile"))]
    return found


def problems(found: list[Fragment] | None = None) -> list[str]:
    found = fragments() if found is None else found
    result = []
    owners: dict[str, str] = {}
    for index, fragment in enumerate(found):
        result += fragment_problems(fragment, base=index == 0)
        for command in fragment.commands:
            if command in owners:
                result.append(f"command {command} is named by both {owners[command]} and {fragment.source}")
            owners[command] = fragment.source
    return result


def recipe(found: list[Fragment]) -> str:
    parts = []
    for fragment in found:
        parts.append(f"# ---- {fragment.source}/{fragment.path.name}\n{fragment.text.rstrip()}\n")
    parts.append(f"LABEL {LABEL}=1\n")
    return "\n".join(parts)


def tag(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def image(text: str) -> str:
    return f"{REPOSITORY}:{tag(text)}"


def commands(found: list[Fragment]) -> dict[str, str]:
    return {command: fragment.source for fragment in found for command in fragment.commands}


def catalogue(found: list[Fragment]) -> list[dict]:
    rows = []
    for fragment in found:
        for tool in fragment.tools:
            rows.append({**tool, "from": fragment.source, "commands": fragment.commands})
    return rows


def current() -> dict:
    path = current_file()
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def save_current(data: dict) -> None:
    state_dir().mkdir(parents=True, exist_ok=True)
    temporary = current_file().with_suffix(".partial")
    temporary.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, current_file())


def account() -> tuple[int, int, str]:
    from steward import workspaces as ws
    user = ws.settings()["user"]
    try:
        entry = pwd.getpwnam(user)
    except KeyError as error:
        raise ConfigError(f"the workspace account {user} does not exist; install the workspaces capability") from error
    return entry.pw_uid, entry.pw_gid, user


def shim_text(command: str) -> str:
    steward = paths.framework_root() / "bin" / "steward"
    return (f"#!/bin/sh\n# Generated by steward toolbox build: runs {command} in the shared toolbox (D106).\n"
            f"exec {steward} toolbox exec {command} \"$@\"\n")


def workdir(cwd: Path) -> Path:
    root = paths.workspaces_root().resolve()
    here = cwd.resolve()
    return here if here == root or root in here.parents else root


def network_choice(value: str) -> str:
    """A network a run may ask for: bridge, none, or project:<slug>. Checked again when the run starts."""
    if value not in NETWORKS and not PROJECT_NETWORK.match(value):
        raise ConfigError(f"network must be one of {', '.join(NETWORKS)}, or project:<slug>")
    return value


def docker_names(args: list[str], runner) -> list[str]:
    """The names a docker listing prints. A lookup that fails is an error, never an empty answer."""
    try:
        result = runner(["docker", *args], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ConfigError(f"could not ask Docker (docker {args[0]}): {error}") from error
    if result.returncode != 0:
        reason = result.stderr.strip() or f"exit status {result.returncode}"
        raise ConfigError(f"could not ask Docker (docker {args[0]}): {reason}")
    return result.stdout.split()


def project_network(slug: str, runner=subprocess.run) -> str:
    """The default network of a registered, active project's own Compose stack, by its labels.

    Refuses a folder that is not a registered project, an archived one, and a project with no container running on
    that network: Compose keeps the network after `docker compose stop`."""
    from steward import workspaces as ws
    folder = paths.workspaces_root() / slug
    if not ws.project_file(folder).is_file():
        raise ConfigError(f"{slug} is not a registered project (steward project list)")
    if ws.load_project(folder)["status"] != "active":
        raise ConfigError(f"{slug} is archived; a toolbox run joins only an active project's network")
    names = docker_names(["network", "ls", "--filter", f"label=com.docker.compose.project={slug}",
                          "--filter", "label=com.docker.compose.network=default", "--format", "{{.Name}}"], runner)
    if len(names) != 1:
        raise ConfigError(f"{slug} has no Compose stack with a default network; start its containers first"
                          if not names else f"{slug} has {len(names)} default networks; expected one")
    if not docker_names(["ps", "--filter", f"label=com.docker.compose.project={slug}",
                         "--filter", f"network={names[0]}", "--filter", "status=running",
                         "--format", "{{.Names}}"], runner):
        raise ConfigError(f"{slug} has no running container on {names[0]}; start its containers first")
    return names[0]


def docker_args(command: list[str], cwd: Path, config: dict, image_name: str, uid: int, gid: int,
                network: str | None = None, interactive: bool = True, tty: bool = False,
                environ: dict | None = None, runner=subprocess.run) -> list[str]:
    environ = os.environ if environ is None else environ
    from_environ = environ.get("STEWARD_TOOLBOX_NETWORK")
    if not network and from_environ and PROJECT_NETWORK.match(from_environ):
        raise ConfigError("STEWARD_TOOLBOX_NETWORK takes only " + " or ".join(NETWORKS) + "; ask for a project's "
                          f"network one run at a time: steward toolbox run --network {from_environ} -- <command>")
    network = network_choice(network or from_environ or config["network"])
    project = PROJECT_NETWORK.match(network)
    if project:
        network = project_network(project.group(1), runner)
    root = str(paths.workspaces_root().resolve())
    args = ["docker", "run", "--rm", "--init", "--label", f"{RUN_LABEL}=1",
            "--user", f"{uid}:{gid}", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--cpus", str(config["cpus"]), "--memory", f"{config['memory_mib']}m",
            "--memory-swap", f"{config['memory_mib']}m", "--pids-limit", str(config["pids"]),
            "--network", network, "--tmpfs", f"/tmp:rw,exec,nosuid,size={config['tmp_mib']}m",
            "-e", f"HOME={HOME_IN_CONTAINER}", "-e", "TERM=" + environ.get("TERM", "dumb"),
            "-v", f"{home_dir()}:{HOME_IN_CONTAINER}", "-v", f"{root}:{root}",
            "-w", str(workdir(cwd))]
    if interactive:
        args.append("-i")
    if tty:
        args.append("-t")
    for name in sorted(environ):
        if PASS_ENV.match(name):
            args += ["-e", name]
    return args + [image_name, *command]


def interactive_terminal() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()
