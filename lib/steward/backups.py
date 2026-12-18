"""Backups (D75-D78, D91): Git holds the code; restic holds only what cannot be rebuilt from it.

config/backups.json:

    {"repository": "/var/backups/steward/restic", "password_file": "backup-machine.key", "target_env": null,
     "keep": {"daily": 7, "weekly": 4, "monthly": 6},
     "jobs": [{"name": "shop-db", "type": "postgres", "container": "shop-postgres", "why": "orders"},
              {"name": "uploads", "type": "volume", "volume": "shop-uploads", "why": "customer files"},
              {"name": "secrets", "type": "files", "paths": ["/var/lib/steward/secrets"], "why": "credentials"},
              {"name": "platform", "type": "platform", "why": "Coolify and gate state"}],
     "rebuildable": [{"store": "registry-*", "why": "images rebuild from source"}]}

repository is a local path, sftp:host:/path or s3:https://host/bucket (restic's own forms). password_file and
target_env name files in the secrets home; target_env holds the target's KEY=value credentials. Every database
container and every volume is either covered by a job or matched by a rebuildable entry (a glob over volume
and container names); covering a database container covers its volumes.
"""

import fnmatch
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from steward import paths
from steward.config import ConfigError, read_optional

TOP_KEYS = {"repository", "password_file", "target_env", "keep", "jobs", "rebuildable"}
JOB_FIELDS = {"postgres": {"container"}, "mysql": {"container"}, "volume": {"volume"}, "files": {"paths"},
              "platform": set()}
KEEP_KEYS = ("daily", "weekly", "monthly")
NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")
TARGET_ENV_NAMES = re.compile(r"^(AWS_[A-Z_]+|B2_[A-Z_]+|AZURE_[A-Z_]+|GOOGLE_[A-Z_]+|OS_[A-Z_]+|RESTIC_[A-Z_]+)$")
DATABASE_IMAGES = ("postgres", "postgis", "mysql", "mariadb", "mongo", "redis", "valkey", "clickhouse")
ANONYMOUS = re.compile(r"^[0-9a-f]{64}$")


def default_repository() -> str:
    return str(paths.backups_root() / "restic")


def settings() -> dict:
    path = paths.config_file("backups")
    data = read_optional(path, TOP_KEYS)
    if not isinstance(data.get("keep", {}), dict):
        raise ConfigError(f"{path}: keep maps daily, weekly and monthly to whole numbers")
    config = {"repository": data.get("repository", default_repository()),
              "password_file": data.get("password_file", "backup-machine.key"),
              "target_env": data.get("target_env"), "keep": {"daily": 7, "weekly": 4, "monthly": 6, **data.get("keep", {})},
              "jobs": data.get("jobs", []), "rebuildable": data.get("rebuildable", [])}
    if not isinstance(config["repository"], str) or not (config["repository"].startswith(("/", "sftp:", "s3:", "b2:",
                                                                                         "rest:", "azure:", "gs:"))):
        raise ConfigError(f"{path}: repository must be an absolute path or a restic target such as sftp:... or s3:...")
    for key in ("password_file", "target_env"):
        value = config[key]
        if value is not None and (not isinstance(value, str) or "/" in value or not value):
            raise ConfigError(f"{path}: {key} is a file name in the secrets home")
    if set(config["keep"]) - set(KEEP_KEYS) or not all(
            isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 400 for v in config["keep"].values()):
        raise ConfigError(f"{path}: keep maps daily, weekly and monthly to whole numbers")
    if not isinstance(config["jobs"], list):
        raise ConfigError(f"{path}: jobs must be a list")
    names = set()
    for number, job in enumerate(config["jobs"], 1):
        where = f"{path}: job {number}"
        if not isinstance(job, dict) or job.get("type") not in JOB_FIELDS:
            raise ConfigError(f"{where}: type must be one of {', '.join(JOB_FIELDS)}")
        expected = {"name", "type", "why"} | JOB_FIELDS[job["type"]]
        if set(job) != expected:
            raise ConfigError(f"{where}: a {job['type']} job has exactly {', '.join(sorted(expected))}")
        if not isinstance(job["name"], str) or not NAME.match(job["name"]) or job["name"] in names:
            raise ConfigError(f"{where}: name must be unique, lowercase letters, digits and hyphens")
        names.add(job["name"])
        if not isinstance(job["why"], str) or not job["why"].strip():
            raise ConfigError(f"{where}: why must say what would be lost without it")
        for key in ("container", "volume"):
            if key in job and (not isinstance(job[key], str) or not job[key]):
                raise ConfigError(f"{where}: {key} must be a name")
        if "paths" in job and (not isinstance(job["paths"], list) or not job["paths"] or not all(
                isinstance(p, str) and p.startswith("/") for p in job["paths"])):
            raise ConfigError(f"{where}: paths must be a list of absolute paths")
    if not isinstance(config["rebuildable"], list) or not all(
            isinstance(r, dict) and set(r) == {"store", "why"} and isinstance(r["store"], str) and r["store"]
            and isinstance(r["why"], str) and r["why"].strip() for r in config["rebuildable"]):
        raise ConfigError(f"{path}: rebuildable must be a list of {{store, why}}")
    return config


# The machine's data stores -------------------------------------------------------------------------------------

def inventory() -> dict:
    """{"volumes": [names], "containers": [{"name", "image", "volumes": [names]}]} from Docker."""
    volumes = subprocess.run(["docker", "volume", "ls", "-q"], capture_output=True, text=True, timeout=60)
    if volumes.returncode != 0:
        raise ConfigError(f"docker volume ls failed: {volumes.stderr.strip()[-200:]}")
    ids = subprocess.run(["docker", "ps", "-aq"], capture_output=True, text=True, timeout=60).stdout.split()
    containers = []
    if ids:
        details = json.loads(subprocess.run(["docker", "inspect", *ids], capture_output=True, text=True,
                                            timeout=120).stdout or "[]")
        for item in details:
            containers.append({"name": item["Name"].lstrip("/"), "image": item["Config"]["Image"],
                               "volumes": [m["Name"] for m in item.get("Mounts", []) if m.get("Type") == "volume"]})
    return {"volumes": volumes.stdout.split(), "containers": containers}


def is_database(image: str) -> bool:
    base = image.rsplit("/", 1)[-1].split(":", 1)[0].split("@", 1)[0]
    return base in DATABASE_IMAGES


def platform_containers() -> list[str]:
    from steward import platform as pf
    config = pf.settings()
    return [c for c in (config["coolify_db"],) if c]


def coverage(config: dict, stores: dict) -> list[tuple[str, str, str]]:
    """Findings (subject, problem, fix) for stores nobody declared and declarations that match nothing."""
    containers = {c["name"]: c for c in stores["containers"]}
    covered_containers, covered_volumes, problems = set(), set(), []
    for job in config["jobs"]:
        targets = [job["container"]] if job["type"] in ("postgres", "mysql") else \
            platform_containers() if job["type"] == "platform" else []
        for name in targets:
            if name not in containers:
                problems.append((f"backup job {job['name']}", f"names container {name}, which does not exist",
                                 "Correct the container name in config/backups.json, or remove the job"))
                continue
            covered_containers.add(name)
            covered_volumes.update(containers[name]["volumes"])
        if job["type"] == "volume":
            if job["volume"] not in stores["volumes"]:
                problems.append((f"backup job {job['name']}", f"names volume {job['volume']}, which does not exist",
                                 "Correct the volume name in config/backups.json, or remove the job"))
            covered_volumes.add(job["volume"])
    for entry in config["rebuildable"]:
        matched_containers = [n for n in containers if fnmatch.fnmatchcase(n, entry["store"])]
        matched_volumes = [v for v in stores["volumes"] if fnmatch.fnmatchcase(v, entry["store"])]
        if not matched_containers and not matched_volumes:
            problems.append((f"rebuildable {entry['store']}", "matches no container or volume",
                             "Remove the entry from config/backups.json"))
        for name in matched_containers:
            covered_containers.add(name)
            covered_volumes.update(containers[name]["volumes"])
        covered_volumes.update(matched_volumes)
    for name, container in sorted(containers.items()):
        if is_database(container["image"]) and name not in covered_containers:
            problems.append((f"database {name}", f"({container['image']}) has no backup job and is not declared rebuildable",
                             "Add a postgres or mysql job to config/backups.json, or a rebuildable entry with the reason"))
    attached = {v for c in containers.values() for v in c["volumes"]}
    unused_anonymous = [v for v in stores["volumes"] if ANONYMOUS.match(v) and v not in attached]
    for volume in sorted(stores["volumes"]):
        if volume in covered_volumes or volume in unused_anonymous:
            continue
        users = [n for n, c in containers.items() if volume in c["volumes"]]
        if users and all(is_database(containers[n]["image"]) for n in users):
            continue  # reported with its database
        problems.append((f"volume {volume}", f"(used by {', '.join(users) or 'no container'}) has no backup job and is "
                         "not declared rebuildable",
                         "Add a volume job, or a rebuildable entry saying why it can be rebuilt"))
    if unused_anonymous:
        problems.append((f"{len(unused_anonymous)} unnamed volumes", "are used by no container",
                         "Check them (docker volume ls -f dangling=true), then ask the operator before removing them"))
    return problems


# restic --------------------------------------------------------------------------------------------------------

def restic_binary() -> str:
    binary = os.environ.get("STEWARD_RESTIC") or shutil.which("restic")
    if not binary:
        raise ConfigError("restic is not installed; install it with steward tool add (see the backups README)")
    return binary


def target_env(config: dict) -> dict[str, str]:
    """Environment for restic: repository, password file and the target's credentials (never printed)."""
    env = {"RESTIC_REPOSITORY": config["repository"],
           "RESTIC_PASSWORD_FILE": str(paths.secrets_root() / config["password_file"])}
    if config["target_env"]:
        source = paths.secrets_root() / config["target_env"]
        try:
            lines = source.read_text(encoding="utf-8").splitlines()
        except OSError as error:
            raise ConfigError(f"cannot read {source}: {error.strerror}") from None
        for number, line in enumerate(lines, 1):
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            key, sep, value = line.partition("=")
            if not sep or not TARGET_ENV_NAMES.match(key.strip()):
                raise ConfigError(f"{source} line {number}: expected KEY=value with a restic target variable name")
            env[key.strip()] = value.strip()
    return env


def restic(config: dict, *args: str, timeout: int = 6 * 3600, password_file: str | None = None,
           ) -> subprocess.CompletedProcess:
    env = dict(os.environ, **target_env(config))
    if password_file:
        env["RESTIC_PASSWORD_FILE"] = password_file
    if not env.get("RESTIC_CACHE_DIR"):
        # The nightly service starts without HOME, and restic then refuses to run at all (2026-12-17 and 18).
        env["RESTIC_CACHE_DIR"] = str(cache_dir())
    return subprocess.run([restic_binary(), *args], capture_output=True, text=True, env=env, timeout=timeout)


def cache_dir() -> Path:
    """restic's cache: rebuildable, so it lives under /var/cache, not in the backups."""
    folder = Path(os.environ.get("STEWARD_RESTIC_CACHE", "/var/cache/steward/restic"))
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    return folder


def host_name() -> str:
    try:
        return json.loads((paths.machine_root() / "machine.json").read_text())["name"]
    except (OSError, ValueError, KeyError):
        return "steward"


def dump_command(kind: str, container: str) -> list[str]:
    """A command that writes a full logical dump of the database in container to stdout, using the
    container's own credentials from its environment (they never leave the container)."""
    if kind == "postgres":
        script = 'exec pg_dumpall --clean --if-exists -U "${POSTGRES_USER:-postgres}"'
    else:
        script = ('p="${MYSQL_ROOT_PASSWORD:-$MARIADB_ROOT_PASSWORD}"; d=$(command -v mariadb-dump || command -v '
                  'mysqldump); MYSQL_PWD="$p" exec "$d" -uroot --all-databases --single-transaction --routines')
    return ["docker", "exec", container, "sh", "-c", script]


def volume_path(volume: str) -> str:
    result = subprocess.run(["docker", "volume", "inspect", "--format", "{{.Mountpoint}}", volume],
                            capture_output=True, text=True, timeout=30)
    if result.returncode != 0 or not result.stdout.strip():
        raise ConfigError(f"volume {volume} not found")
    return result.stdout.strip()


def steps(job: dict) -> list[tuple[str, str, list[str]]]:
    """What a job backs up, as (part, label, restic backup arguments); each part is its own snapshot."""
    if job["type"] in ("postgres", "mysql"):
        return [("dump", f"{job['container']} dump", ["--stdin-from-command", "--stdin-filename", f"{job['name']}.sql",
                                                     "--", *dump_command(job["type"], job["container"])])]
    if job["type"] == "volume":
        return [("volume", f"volume {job['volume']}", [volume_path(job["volume"])])]
    if job["type"] == "files":
        return [("files", "files", list(job["paths"]))]
    from steward import platform as pf
    config = pf.settings()
    found = [(f"dump-{c}", f"{c} dump", ["--stdin-from-command", "--stdin-filename", f"{c}.sql", "--",
                                         *dump_command("postgres", c)]) for c in platform_containers()]
    coolify_env = Path(config["proxy_compose"]).parent.parent / "source" / ".env"
    if coolify_env.exists():
        found.append(("files", "Coolify settings and app key", [str(coolify_env)]))
    return found


def run_job(config: dict, job: dict) -> list[str]:
    """Back up one job; returns problems (empty when every step made a snapshot)."""
    problems = []
    for part, label, arguments in steps(job):
        result = restic(config, "backup", "--quiet", "--json", "--host", host_name(), "--tag", "steward",
                        "--tag", f"job:{job['name']}", "--tag", f"part:{part}", *arguments)
        if result.returncode != 0:
            problems.append(f"{label}: {(result.stderr.strip().splitlines() or ['failed'])[-1][-300:]}")
    return problems


def forget(config: dict) -> subprocess.CompletedProcess:
    keep = [item for key in KEEP_KEYS for item in (f"--keep-{key}", str(config["keep"][key]))]
    return restic(config, "forget", "--quiet", "--prune", "--tag", "steward", "--group-by", "host,tags", *keep)


def tag(snapshot: dict, prefix: str) -> str | None:
    return next((t[len(prefix):] for t in snapshot.get("tags") or [] if t.startswith(prefix)), None)


def latest_parts(config: dict, job: str) -> dict[str, dict]:
    """The newest snapshot of each part of a job."""
    newest = {}
    for snapshot in snapshots(config, job):
        part = tag(snapshot, "part:") or "all"
        if part not in newest or snapshot["time"] > newest[part]["time"]:
            newest[part] = snapshot
    return newest


def snapshots(config: dict, job: str | None = None) -> list[dict]:
    arguments = ["snapshots", "--json", "--tag", f"job:{job}" if job else "steward"]
    result = restic(config, *arguments, timeout=600)
    if result.returncode != 0:
        raise ConfigError(f"restic snapshots failed: {(result.stderr.strip().splitlines() or [''])[-1][-300:]}")
    return json.loads(result.stdout or "[]")


# Loose backup files (D78) --------------------------------------------------------------------------------------

LOOSE_NAMES = re.compile(r"(\.(sql|dump|bak|age)(\.(gz|bz2|xz|zst))?$)|((backup|dump).*\.(tar|tgz|zip|gz|zst|xz)$)",
                         re.I)
SKIP_DIRS = {".git", "node_modules", ".cache", "__pycache__", "venv", ".venv", "site-packages"}


def loose_roots() -> list[tuple[Path, int]]:
    return [(paths.admin_home(), 4), (paths.workspaces_root(), 3), (Path("/tmp"), 1), (Path("/srv"), 2)]


def in_git(path: Path) -> bool:
    """Committed to a repository: part of a project's code, which Git keeps (D91), not a stray dump."""
    result = subprocess.run(["git", "-c", "safe.directory=*", "-C", str(path.parent), "ls-files", "--error-unmatch",
                             "--", path.name], capture_output=True, timeout=30)
    return result.returncode == 0


def loose_files(roots: list[tuple[Path, int]] | None = None) -> list[Path]:
    home = paths.backups_root().resolve()
    found = []
    for root, depth in roots or loose_roots():
        if not root.is_dir():
            continue
        base = len(root.parts)
        for directory, subdirectories, files in os.walk(root):
            current = Path(directory)
            if len(current.parts) - base >= depth:
                subdirectories[:] = []
            subdirectories[:] = [d for d in subdirectories if d not in SKIP_DIRS]
            if current.resolve() == home or home in current.resolve().parents:
                subdirectories[:] = []
                continue
            for name in files:
                if LOOSE_NAMES.search(name) and not in_git(current / name):
                    found.append(current / name)
    return sorted(set(found))
