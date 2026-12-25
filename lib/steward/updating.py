"""Installing updates (D120, second stage): a way back first, the update, its checks, and a rollback on failure.

The nightly run installs the updates `steward update check` marked auto, one batch at a time, in an order that
puts the parts everything else depends on last: Steward, global npm tools, downloaded tools, system packages,
Docker, the login gate, Coolify. Every batch is checked on its own (its version, plus no new failed service and
no container that stopped or became unhealthy). A batch that fails is rolled back and held at that version, so
the next night does not try it again; a newer release is tried as usual.

Backups go to /var/backups/steward/updates/<part>/: the newest two per part are kept, anything older than 14 days
goes, and the folder stays under 2 GiB. Nothing runs when the disk has less than 10% free.
"""

import bz2
import fcntl
import gzip
import hashlib
import json
import lzma
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from steward import events, paths, updates
from steward.config import ConfigError

KEEP_PER_PART = 2
KEEP_DAYS = 14
CAP_BYTES = 2 * 1024 ** 3
MIN_FREE = 0.10
APPROVAL = "operator's standing approval for nightly updates (D120)"
ORDER = ("steward", "npm", "tool", "apt", "docker", "authelia", "coolify")
DOCKER_PACKAGES = re.compile(r"^(docker-ce|docker-ce-cli|docker-ce-rootless-extras|docker-buildx-plugin|"
                             r"docker-compose-plugin|containerd\.io)$")
APT_ENV = {"DEBIAN_FRONTEND": "noninteractive", "NEEDRESTART_MODE": "l", "APT_LISTCHANGES_FRONTEND": "none"}


class Failed(Exception):
    """A batch did not pass its checks."""


def backup_root() -> Path:
    return paths.backups_root() / "updates"


def sh(command: list[str], timeout: int = 900, env: dict | None = None, check: bool = True) -> str:
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL,
                                env={**os.environ, **(env or {})})
    except (OSError, subprocess.TimeoutExpired) as error:
        raise Failed(f"{command[0]}: {error}") from None
    if check and result.returncode != 0:
        raise Failed(f"{' '.join(command[:4])} failed: {(result.stderr or result.stdout).strip()[-300:]}")
    return result.stdout


# Space ---------------------------------------------------------------------------------------------------------

def free_ratio(path: str = "/") -> float:
    usage = shutil.disk_usage(path)
    return usage.free / usage.total


def prune(now: float | None = None, root: Path | None = None) -> list[Path]:
    """Keep the newest two backups per part, drop the rest once older than 14 days, and stay under the cap."""
    root, now, removed = root or backup_root(), now or time.time(), []
    if not root.is_dir():
        return removed

    def remove(path: Path) -> None:
        shutil.rmtree(path) if path.is_dir() and not path.is_symlink() else path.unlink(missing_ok=True)
        removed.append(path)

    every = []
    for part in sorted(p for p in root.iterdir() if p.is_dir()):
        runs = sorted(part.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True)
        for index, run in enumerate(runs):
            if index >= KEEP_PER_PART or (index > 0 and now - run.stat().st_mtime > KEEP_DAYS * 86400):
                remove(run)
            else:
                every.append(run)

    def size(path: Path) -> int:
        return sum(f.stat().st_size for f in path.rglob("*") if f.is_file()) if path.is_dir() else path.stat().st_size
    total = sum(size(p) for p in every)
    for run in sorted(every, key=lambda p: p.stat().st_mtime):
        if total <= CAP_BYTES:
            break
        total -= size(run)
        remove(run)
    return removed


def backup_folder(part: str, stamp: str) -> Path:
    folder = backup_root() / part / stamp
    folder.mkdir(parents=True, exist_ok=True)
    folder.chmod(0o700)
    return folder


# Health around a batch -----------------------------------------------------------------------------------------

def snapshot() -> dict:
    """What must not get worse: failed services, containers running, containers in trouble."""
    from steward import health
    return {"failed": sorted(health.failed_units(set())), "running": lasting_containers(),
            "troubled": sorted(name for name, _ in health.troubled_containers())}


def lasting_containers() -> list[str]:
    """Running containers that Docker starts again by itself. One that is removed when it ends, or has no restart
    policy, is a single job (a toolbox command, a test run): it ends on its own and says nothing about an update."""
    names = sh(["docker", "ps", "--format", "{{.Names}}"], 60, check=False).split()
    lasting = []
    for name in names:  # one at a time: a container that ends meanwhile must not hide the others
        policy = sh(["docker", "inspect", "--type", "container", "--format",
                     "{{.HostConfig.AutoRemove}} {{.HostConfig.RestartPolicy.Name}}", name], 60, check=False).split()
        if len(policy) == 2 and policy[0] == "false" and policy[1] != "no":
            lasting.append(name)
    return sorted(lasting)


def worse(before: dict, after: dict) -> list[str]:
    problems = [f"{u} failed" for u in after["failed"] if u not in before["failed"]]
    problems += [f"container {c} stopped" for c in before["running"] if c not in after["running"]]
    problems += [f"container {c} is unhealthy or restarting" for c in after["troubled"] if c not in before["troubled"]]
    return problems


def settle(before: dict, seconds: int = 180, step: int = 15, look=snapshot) -> list[str]:
    """Containers take a while to come back after Docker or Coolify restarts: give them time before judging."""
    deadline, problems = time.time() + seconds, []
    while True:
        problems = worse(before, look())
        if not problems or time.time() > deadline:
            return problems
        time.sleep(step)


def doctor_passes(*names: str) -> list[str]:
    output = sh(["/opt/steward/bin/steward" if Path("/opt/steward/bin/steward").exists() else "steward", "doctor",
                 "--json", *names], 300, check=False)
    try:
        results = json.loads(output)["results"]
    except (ValueError, KeyError):
        return [f"doctor {' '.join(names)} gave no result"]
    return [f"{r['check']}: {f['subject']} {f['problem']}" for r in results if r["status"] in ("fail", "error")
            for f in r.get("findings") or [{"subject": "", "problem": r["status"]}]]


# Batches -------------------------------------------------------------------------------------------------------

def part_of(item: dict) -> str:
    if item["kind"] == "apt":
        return "docker" if DOCKER_PACKAGES.match(item["name"]) else "apt"
    if item["kind"] == "platform":
        return item["name"]
    return item["kind"]


def batches(items: list[dict]) -> list[tuple[str, list[dict]]]:
    """apt and Docker packages go together (apt resolves them as one); everything else one at a time."""
    grouped = []
    for part in ORDER:
        chosen = [i for i in items if part_of(i) == part]
        if part in ("apt", "docker"):
            grouped += [(part, chosen)] if chosen else []
        else:
            grouped += [(part, [i]) for i in chosen]
    return grouped


class Batch:
    """prepare() saves the way back, apply() updates, verify() raises Failed, rollback() restores."""

    def __init__(self, part: str, items: list[dict], folder: Path):
        self.part, self.items, self.folder = part, items, folder

    def prepare(self) -> None: ...

    def apply(self) -> None: ...

    def verify(self) -> None: ...

    def rollback(self) -> None: ...


class Apt(Batch):
    def prepare(self):
        self.saved = {}
        for item in self.items:
            name, old = item["name"], item["current"]
            cached = sorted(Path("/var/cache/apt/archives").glob(f"{name}_{old.split(':')[-1]}_*.deb"))
            if cached:
                shutil.copy2(cached[0], self.folder / cached[0].name)
            else:
                result = subprocess.run(["apt-get", "download", f"{name}={old}"], cwd=self.folder, capture_output=True,
                                        text=True, timeout=300)
                if result.returncode != 0:
                    continue
            found = sorted(self.folder.glob(f"{name}_*.deb"))
            if found:
                self.saved[name] = found[0]
        # No way back, no update: such a package waits for the operator instead.
        self.skipped = [i for i in self.items if i["name"] not in self.saved]
        self.items = [i for i in self.items if i["name"] in self.saved]

    def apply(self):
        if self.items:
            sh(["apt-get", "install", "-y", "--only-upgrade", "-o", "Dpkg::Options::=--force-confold",
                *[f"{i['name']}={i['latest']}" for i in self.items]], 1800, APT_ENV)

    def verify(self):
        for item in self.items:
            now = sh(["dpkg-query", "-W", "-f=${Version}", item["name"]], 30, check=False).strip()
            if now != item["latest"]:
                raise Failed(f"{item['name']} is at {now or 'nothing'}, not {item['latest']}")

    def rollback(self):
        if self.saved:
            sh(["apt-get", "install", "-y", "--allow-downgrades", "-o", "Dpkg::Options::=--force-confold",
                *[str(p) for name, p in self.saved.items() if any(i["name"] == name for i in self.items)]], 1800, APT_ENV)


class Npm(Batch):
    def apply(self):
        item = self.items[0]
        sh(["npm", "install", "-g", "--no-fund", "--no-audit", f"{item['name']}@{item['latest']}"], 900)

    def installed(self) -> str:
        data = json.loads(sh(["npm", "ls", "-g", "--depth=0", "--json"], 120, check=False) or "{}")
        return ((data.get("dependencies") or {}).get(self.items[0]["name"]) or {}).get("version", "")

    def verify(self):
        if self.installed() != self.items[0]["latest"]:
            raise Failed(f"npm reports {self.installed() or 'nothing'} for {self.items[0]['name']}")

    def rollback(self):
        item = self.items[0]
        sh(["npm", "install", "-g", "--no-fund", "--no-audit", f"{item['name']}@{item['current']}"], 900)


def checksum_for(repo: str, tag: str, filename: str) -> str:
    """The published SHA-256 of a release file, from the release's checksum file. No checksum, no update."""
    release = json.loads(sh(["gh", "api", f"repos/{repo}/releases/tags/{tag}"], 60))
    for asset in release.get("assets", []):
        name = asset["name"].lower()
        if "sha256" in name or "checksum" in name:
            with urllib.request.urlopen(urllib.request.Request(asset["browser_download_url"], headers=updates.CLIENT),
                                        timeout=60) as response:
                for line in response.read(2_000_000).decode("utf-8", "replace").splitlines():
                    parts = line.split()
                    if len(parts) >= 2 and parts[-1].lstrip("*") == filename and re.fullmatch(r"[0-9a-f]{64}", parts[0]):
                        return parts[0]
    raise Failed(f"{repo} {tag} publishes no SHA-256 for {filename}")


def unpack(archive: Path, target: Path) -> None:
    name = archive.name.lower()
    if name.endswith((".tar.gz", ".tgz", ".tar.xz", ".tar.bz2", ".tar")):
        with tarfile.open(archive) as bundle:
            bundle.extractall(target, filter="data")
    elif name.endswith(".zip"):
        with zipfile.ZipFile(archive) as bundle:
            for member in bundle.namelist():
                if not str((target / member).resolve()).startswith(str(target.resolve())):
                    raise Failed(f"{member} would land outside the tool folder")
            bundle.extractall(target)
    elif name.endswith((".bz2", ".gz", ".xz")):
        opener = {"bz2": bz2.open, "gz": gzip.open, "xz": lzma.open}[name.rsplit(".", 1)[1]]
        with opener(archive) as source, open(target / archive.name.rsplit(".", 1)[0], "wb") as out:
            shutil.copyfileobj(source, out)
    else:
        shutil.copy2(archive, target / archive.name)


class Tool(Batch):
    def prepare(self):
        from steward import tools
        item = self.items[0]
        self.file = tools.registry_dir() / f"{item['name']}.json"
        self.old = json.loads(self.file.read_text(encoding="utf-8"))
        shutil.copy2(self.file, self.folder / self.file.name)

    def apply(self):
        from steward import tools
        item, old = self.items[0], self.old
        repo = re.match(r"https://github\.com/([^/]+/[^/]+)/releases/download/([^/]+)/", old["source"])
        if not repo:
            raise Failed("only GitHub release downloads update by themselves")
        url = old["source"].replace(old["version"], item["latest"])
        tag = repo.group(2).replace(old["version"], item["latest"])
        filename = url.rsplit("/", 1)[1]
        expected = checksum_for(repo.group(1), tag, filename)
        location = Path(old["location"].replace(old["version"], item["latest"]))
        with tempfile.TemporaryDirectory() as work:
            archive = Path(work) / filename
            with urllib.request.urlopen(urllib.request.Request(url, headers=updates.CLIENT), timeout=600) as response, \
                    open(archive, "wb") as out:
                shutil.copyfileobj(response, out)
            if hashlib.sha256(archive.read_bytes()).hexdigest() != expected:
                raise Failed(f"{filename} does not match its published SHA-256")
            location.mkdir(parents=True, exist_ok=True)
            unpack(archive, location)
        commands = {c: t.replace(old["version"], item["latest"]) for c, t in old["commands"].items()}
        for target in commands.values():
            if not Path(target).is_file():
                raise Failed(f"the new release has no {target}")
            os.chmod(target, 0o755)
        self.link(commands)
        tools.save({**old, "version": item["latest"], "source": url, "sha256": expected, "location": str(location),
                    "commands": commands, "installed": datetime.now().date().isoformat(), "installed_by": "steward-update"})

    def link(self, commands: dict) -> None:
        from steward import tools
        for command, target in commands.items():
            link = tools.bin_dir() / command
            link.unlink(missing_ok=True)
            link.symlink_to(target)

    def verify(self):
        from steward import tools
        for command in self.old["commands"]:
            result = subprocess.run([str(tools.bin_dir() / command), "version"], capture_output=True, text=True,
                                    timeout=30)
            if self.items[0]["latest"] not in result.stdout + result.stderr:
                result = subprocess.run([str(tools.bin_dir() / command), "--version"], capture_output=True, text=True,
                                        timeout=30)
            if self.items[0]["latest"] not in result.stdout + result.stderr:
                raise Failed(f"{command} does not report version {self.items[0]['latest']}")

    def rollback(self):
        self.link(self.old["commands"])
        shutil.copy2(self.folder / self.file.name, self.file)


class Steward(Batch):
    def prepare(self):
        self.root = paths.framework_root()
        if sh(["git", "-C", str(self.root), "status", "--porcelain"], 60).strip():
            raise Failed(f"{self.root} has local changes; Steward updates only a clean checkout")
        self.old = sh(["git", "-C", str(self.root), "rev-parse", "HEAD"], 60).strip()
        (self.folder / "commit").write_text(self.old + "\n")

    def install(self):
        sh([str(self.root / "bin" / "steward"), "apply", "--install", "--operator-approved", APPROVAL], 900)

    def apply(self):
        sh(["git", "-C", str(self.root), "pull", "--quiet", "--ff-only", "origin", "main"], 300)
        self.install()

    def verify(self):
        said = sh([str(self.root / "bin" / "steward"), "apply", "--check"], 300, check=False)
        if "0 differences" not in said or " 0 validation problems" not in said:
            raise Failed("steward apply --check: " + said.strip().splitlines()[-1][:200] if said.strip() else "no answer")
        problems = doctor_passes("agent-wiring", "headers-valid", "commands-found")
        if problems:
            raise Failed("; ".join(problems[:4]))

    def rollback(self):
        sh(["git", "-C", str(self.root), "reset", "--quiet", "--hard", self.old], 120)
        self.install()


class Gate(Batch):
    def prepare(self):
        self.path = paths.config_file("platform")
        shutil.copy2(self.path, self.folder / "platform.json")

    def pin(self, version: str) -> None:
        data = json.loads(self.path.read_text(encoding="utf-8"))
        data.setdefault("pins", {})["authelia"] = version
        self.path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    def install(self):
        sh([str(paths.framework_root() / "bin" / "steward"), "capability", "enable", "authelia"], 1200)

    def apply(self):
        self.pin(self.items[0]["latest"])
        self.install()

    def verify(self):
        from steward import platform as pf
        running = pf.running_versions(pf.settings()).get("authelia")
        if running != self.items[0]["latest"]:
            raise Failed(f"the gate runs {running}, not {self.items[0]['latest']}")
        problems = doctor_passes("gate-logins")
        if problems:
            raise Failed("; ".join(problems[:4]))

    def rollback(self):
        shutil.copy2(self.folder / "platform.json", self.path)
        self.install()


class Coolify(Batch):
    def prepare(self):
        from steward import platform as pf
        self.config = pf.settings()
        self.dump = self.folder / "coolify-db.dump"
        with open(self.dump, "wb") as handle:
            done = subprocess.run(["docker", "exec", self.config["coolify_db"], "pg_dump", "-U", "coolify", "-Fc",
                                   "coolify"], stdout=handle, stderr=subprocess.PIPE, timeout=900)
        if done.returncode != 0 or self.dump.stat().st_size == 0:
            raise Failed("could not back up Coolify's database")
        self.dump.chmod(0o600)
        shutil.copy2(paths.config_file("platform"), self.folder / "platform.json")

    def apply(self):
        sh([str(paths.framework_root() / "bin" / "steward"), "platform", "update", "coolify", "--to",
            self.items[0]["latest"], "--operator-approved", APPROVAL], 3600)

    def verify(self):
        problems = doctor_passes("coolify-admin", "coolify-mcp")
        if problems:
            raise Failed("; ".join(problems[:4]))

    def rollback(self):
        from steward import coolify
        coolify.keep_ports_private()
        sh(["bash", "/data/coolify/source/upgrade.sh", self.items[0]["current"]], 3600)
        db = self.config["coolify_db"]
        subprocess.run(["docker", "exec", "-i", db, "pg_restore", "-U", "coolify", "-d", "coolify", "--clean",
                        "--if-exists"], stdin=open(self.dump, "rb"), capture_output=True, timeout=1800)
        sh(["docker", "restart", self.config["coolify_container"]], 300, check=False)
        shutil.copy2(self.folder / "platform.json", paths.config_file("platform"))


KINDS = {"steward": Steward, "npm": Npm, "tool": Tool, "apt": Apt, "docker": Apt, "authelia": Gate, "coolify": Coolify}


# The run -------------------------------------------------------------------------------------------------------

def hold_failed(item: dict, why: str) -> None:
    path = paths.config_file("updates")
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    data.setdefault("hold", {})[item["id"]] = {"version": item["latest"], "why": f"failed {datetime.now().date()}: "
                                                                               f"{why[:200]}; rolled back"}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def run_batch(part: str, items: list[dict], stamp: str, look=snapshot, settle_seconds: int = 180) -> list[dict]:
    """One batch from start to end; returns an outcome per item and never raises."""
    folder = backup_folder(part, stamp)
    batch = KINDS[part](part, items, folder)
    outcomes = []
    try:
        batch.prepare()
    except (Failed, OSError, ConfigError, ValueError, subprocess.SubprocessError) as error:
        return [{"id": i["id"], "result": "skipped", "why": f"no way back: {error}"} for i in items]
    for item in getattr(batch, "skipped", []):
        outcomes.append({"id": item["id"], "result": "skipped", "why": "no copy of the installed version to go back to"})
    if not batch.items:
        return outcomes
    before = look()
    try:
        batch.apply()
        batch.verify()
        problems = settle(before, settle_seconds, look=look)
        if problems:
            raise Failed("; ".join(problems[:4]))
    except (Failed, OSError, ConfigError, ValueError, subprocess.SubprocessError) as error:
        why = str(error)[:300]
        try:
            batch.rollback()
            back = settle(before, settle_seconds, look=look)
            undone = "rolled back" + (f", but still: {'; '.join(back[:3])}" if back else "")
        except (Failed, OSError, ConfigError, ValueError, subprocess.SubprocessError) as again:
            undone = f"ROLLBACK FAILED: {str(again)[:200]}"
        for item in batch.items:
            hold_failed(item, why)
            outcomes.append({"id": item["id"], "result": "failed", "why": why, "undo": undone})
        return outcomes
    return outcomes + [{"id": i["id"], "result": "installed", "from": i["current"], "to": i["latest"]}
                       for i in batch.items]


def commit_settings(summary: str) -> str:
    root = paths.machine_root()
    if not (root / ".git").exists():
        return "the machine repository is not under Git"
    files = [f for f in ("config/platform.json", "config/updates.json", "tools") if (root / f).exists()]
    sh(["git", "-C", str(root), "add", "--", *files], 60)
    if not sh(["git", "-C", str(root), "diff", "--cached", "--name-only"], 60).strip():
        return ""
    sh(["git", "-C", str(root), "commit", "--quiet", "-m", summary], 120)
    pushed = subprocess.run(["git", "-C", str(root), "push", "--quiet"], capture_output=True, text=True, timeout=180)
    return "" if pushed.returncode == 0 else f"committed but not pushed: {pushed.stderr.strip()[-200:]}"


def run(only: list[str] | None = None, dry_run: bool = False, approved: str | None = None) -> dict:
    """The nightly run: check, then install every auto update. With only, install those ids, which may be updates
    that wait for the operator, and then only with their approval."""
    paths.state_root().mkdir(parents=True, exist_ok=True)
    lock = open(paths.state_root() / "update.lock", "a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise ConfigError("another update run is going on") from None
    result = updates.check()
    if only:
        chosen = [i for i in result["items"] if i["id"] in only]
        missing = set(only) - {i["id"] for i in chosen}
        if missing:
            raise ConfigError(f"no such update now: {', '.join(sorted(missing))} (see steward update)")
        if any(i["decision"] != "auto" for i in chosen) and not (approved or "").strip():
            raise ConfigError("these updates wait for the operator: add --operator-approved \"<what they said>\"")
        if any(i["kind"] in ("recipe", "base", "mcp") for i in chosen):
            raise ConfigError("recipe, base image and MCP pins change in files, not here (the next stage proposes them)")
    else:
        chosen = [i for i in result["items"] if i["decision"] == "auto"]
    plan = batches(chosen)
    if dry_run:
        return {"plan": [(part, [i["id"] for i in items]) for part, items in plan]}
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    report = {"started": stamp, "outcomes": [], "pruned": len(prune())}
    if free_ratio() < MIN_FREE:
        report["outcomes"] = [{"id": i["id"], "result": "skipped", "why": "less than 10% of the disk is free"}
                              for i in chosen]
    else:
        for part, items in plan:
            report["outcomes"] += run_batch(part, items, stamp)
    report["finished"] = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    done = [o for o in report["outcomes"] if o["result"] == "installed"]
    failed = [o for o in report["outcomes"] if o["result"] == "failed"]
    if done or failed:
        summary = (f"Updates {stamp[:8]}: {len(done)} installed, {len(failed)} rolled back and held"
                   + "".join(f"\n- {o['id']} {o.get('from', '')} -> {o.get('to', '')}" for o in done)
                   + "".join(f"\n- held {o['id']}: {o['why'][:120]}" for o in failed))
        report["settings"] = commit_settings(summary)
        events.record_anywhere("manual", "steward-update", f"{summary.splitlines()[0]}; approval: {approved or APPROVAL}")
    runs = updates.state_dir() / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    (runs / f"{stamp}.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    for old in sorted(runs.glob("*.json"))[:-60]:
        old.unlink()
    updates.check()  # what is left, for the doctor and steward update
    return report


def last_run() -> dict:
    runs = sorted((updates.state_dir() / "runs").glob("*.json"))
    try:
        return json.loads(runs[-1].read_text(encoding="utf-8")) if runs else {}
    except (OSError, ValueError):
        return {}
