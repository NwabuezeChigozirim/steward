"""Artifact delivery (D89): published files with a record and an expiry, and share links that expire.

config/artifacts.json:

    {"library": "/home/projects/agent-library", "url": "https://library.example.com", "owner": "projects",
     "default_days": 30, "share_service": "https-0-<app-uuid>@docker", "share_max_hours": 168}

Records live in the state directory: artifacts/records/<project>/<name>.json with project, name, source,
sha256, size, by, at, why, expires (a date, or null to keep). A share hard-links one file into
<library>/_share/<token>/ and adds a proxy route without the login gate for exactly that folder until it
expires; shares.json lists them, and the exposure checks accept only shares that have not expired.
"""

import hashlib
import json
import os
import pwd
import re
import secrets
import shutil
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

from steward import paths, todos
from steward.config import ConfigError, read_optional

KEYS = {"library", "url", "owner", "default_days", "share_service", "share_max_hours"}
SLUG = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
SHARE_DIR = "_share"
RECORD_KEYS = {"project", "name", "source", "sha256", "size", "by", "at", "why", "expires"}


def settings() -> dict:
    path = paths.config_file("artifacts")
    data = read_optional(path, KEYS)
    config = {"library": "/home/projects/agent-library", "url": None, "owner": "projects", "default_days": 30,
              "share_service": None, "share_max_hours": 168, **data}
    if not isinstance(config["library"], str) or not config["library"].startswith("/"):
        raise ConfigError(f"{path}: library must be an absolute path")
    if config["url"] is not None and (not isinstance(config["url"], str) or not config["url"].startswith("https://")):
        raise ConfigError(f"{path}: url must be the library's https address")
    for key, low, high in (("default_days", 1, 3650), ("share_max_hours", 1, 720)):
        if not isinstance(config[key], int) or isinstance(config[key], bool) or not low <= config[key] <= high:
            raise ConfigError(f"{path}: {key} must be a whole number from {low} to {high}")
    if config["share_service"] is not None and (not isinstance(config["share_service"], str) or "@" not in config["share_service"]):
        raise ConfigError(f"{path}: share_service is the library's proxy service, such as https-0-<uuid>@docker")
    config["library"] = Path(config["library"])
    return config


def state_dir() -> Path:
    return paths.state_root() / "artifacts"


def record_path(project: str, name: str) -> Path:
    return state_dir() / "records" / project / f"{name}.json"


def check_names(project: str, name: str) -> None:
    if not SLUG.match(project):
        raise ConfigError("the project slug uses lowercase letters, digits, _ and -")
    if not name or name.startswith(".") or "/" in name or "\n" in name or name == SHARE_DIR:
        raise ConfigError("the download name must be one visible file name")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _chown(path: Path, owner: str) -> None:
    if os.geteuid() == 0:
        account = pwd.getpwnam(owner)
        os.chown(path, account.pw_uid, account.pw_gid)


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(json.dumps(data, indent=2) + "\n")
    os.chmod(temporary, 0o600)
    os.replace(temporary, path)


def publish(config: dict, project: str, source: Path, name: str, why: str, days: int | None,
            today: date | None = None) -> dict:
    """Copy one regular file into the library without replacing anything, and record it."""
    check_names(project, name)
    if not why.strip():
        raise ConfigError("say why the operator needs this file (--why)")
    if not source.is_file() or source.is_symlink():
        raise ConfigError(f"{source} must be a regular file, not a symlink")
    folder = config["library"] / project
    target = folder / name
    if target.exists() or record_path(project, name).exists():
        raise ConfigError(f"already published: {target}")
    for directory in (config["library"], folder):
        directory.mkdir(exist_ok=True)
        os.chmod(directory, 0o755)
        _chown(directory, config["owner"])
    temporary = folder / f".upload.{secrets.token_hex(6)}"
    try:
        shutil.copyfile(source, temporary)
        os.chmod(temporary, 0o644)
        _chown(temporary, config["owner"])
        os.link(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    today = today or todos.today()
    record = {"project": project, "name": name, "source": str(source.resolve()), "sha256": sha256(target),
              "size": target.stat().st_size, "by": todos.current_agent(), "at": today.isoformat(), "why": why.strip(),
              "expires": (today + timedelta(days=days)).isoformat() if days else None}
    _write_json(record_path(project, name), record)
    return record


def records() -> list[dict]:
    found = []
    for path in sorted((state_dir() / "records").glob("*/*.json")):
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            raise ConfigError(f"{path} is not readable JSON") from None
        if set(data) != RECORD_KEYS:
            raise ConfigError(f"{path}: a record has exactly {', '.join(sorted(RECORD_KEYS))}")
        found.append(data)
    return found


def find(reference: str) -> dict:
    project, _, name = reference.partition("/")
    check_names(project, name)
    path = record_path(project, name)
    if not path.is_file():
        raise ConfigError(f"no publish record for {reference}")
    return json.loads(path.read_text())


def adopt(config: dict, reference: str, why: str, days: int | None, today: date | None = None) -> dict:
    """Record a file that was published before records existed."""
    project, _, name = reference.partition("/")
    check_names(project, name)
    target = config["library"] / project / name
    if not target.is_file():
        raise ConfigError(f"{target} is not a published file")
    if record_path(project, name).exists():
        raise ConfigError(f"{reference} already has a record")
    today = today or todos.today()
    record = {"project": project, "name": name, "source": "unknown (published before records)",
              "sha256": sha256(target), "size": target.stat().st_size, "by": "unknown",
              "at": date.fromtimestamp(target.stat().st_mtime).isoformat(), "why": why.strip() or "unknown",
              "expires": (today + timedelta(days=days)).isoformat() if days else None}
    _write_json(record_path(project, name), record)
    return record


def extend(reference: str, days: int | None, today: date | None = None) -> dict:
    record = find(reference)
    record["expires"] = ((today or todos.today()) + timedelta(days=days)).isoformat() if days else None
    _write_json(record_path(record["project"], record["name"]), record)
    return record


def remove(config: dict, reference: str) -> None:
    record = find(reference)
    for share in [s for s in shares() if s["artifact"] == reference]:
        unshare(config, share["token"])
    (config["library"] / record["project"] / record["name"]).unlink(missing_ok=True)
    record_path(record["project"], record["name"]).unlink()


def expired(today: date | None = None) -> list[dict]:
    today = today or todos.today()
    return [r for r in records() if r["expires"] and date.fromisoformat(r["expires"]) < today]


def unrecorded(config: dict) -> list[Path]:
    library = config["library"]
    if not library.is_dir():
        return []
    known = {(r["project"], r["name"]) for r in records()}
    return sorted(p for p in library.glob("*/*") if p.is_file() and p.parent.name != SHARE_DIR
                  and not p.name.startswith(".") and (p.parent.name, p.name) not in known)


# Share links ---------------------------------------------------------------------------------------------------

def shares_file() -> Path:
    return state_dir() / "shares.json"


def shares() -> list[dict]:
    try:
        return json.loads(shares_file().read_text())
    except FileNotFoundError:
        return []
    except ValueError:
        raise ConfigError(f"{shares_file()} is not readable JSON") from None


def route_file(token: str) -> Path:
    from steward import exposure
    return exposure.traefik_dynamic_dir() / f"steward-share-{token}.yaml"


def share_host(config: dict) -> str:
    if not config["url"] or not config["share_service"]:
        raise ConfigError("set url and share_service in config/artifacts.json to make share links")
    return urlparse(config["url"]).hostname


def share(config: dict, reference: str, hours: int, now: float | None = None) -> dict:
    """Hard-link one published file into a random folder and route that folder without the gate."""
    record = find(reference)
    if not 1 <= hours <= config["share_max_hours"]:
        raise ConfigError(f"a share lasts from 1 to {config['share_max_hours']} hours")
    host = share_host(config)
    token = secrets.token_urlsafe(24).replace("-", "x").replace("_", "y")
    folder = config["library"] / SHARE_DIR / token
    (config["library"] / SHARE_DIR).mkdir(exist_ok=True)
    folder.mkdir()
    for directory in (config["library"] / SHARE_DIR, folder):
        os.chmod(directory, 0o755)
        _chown(directory, config["owner"])
    os.link(config["library"] / record["project"] / record["name"], folder / record["name"])
    now = now or time.time()
    entry = {"token": token, "artifact": reference, "host": host, "path": f"/{SHARE_DIR}/{token}/",
             "created": now, "expires": now + hours * 3600, "by": todos.current_agent()}
    route_file(token).write_text(
        f"# Steward share link for {reference}; removed when it expires.\nhttp:\n  routers:\n"
        f"    steward-share-{token}:\n      rule: Host(`{host}`) && PathPrefix(`{entry['path']}`)\n"
        f"      entryPoints:\n        - https\n      service: {config['share_service']}\n      priority: 20000\n"
        "      tls:\n        certResolver: letsencrypt\n")
    _write_json(shares_file(), shares() + [entry])
    return entry


def unshare(config: dict, token: str) -> None:
    remaining = [s for s in shares() if s["token"] != token]
    route_file(token).unlink(missing_ok=True)
    folder = config["library"] / SHARE_DIR / token
    if folder.is_dir():
        for item in folder.iterdir():
            item.unlink()
        folder.rmdir()
    _write_json(shares_file(), remaining)


def expire_shares(config: dict, now: float | None = None) -> list[dict]:
    now = now or time.time()
    gone = [s for s in shares() if s["expires"] <= now]
    for entry in gone:
        unshare(config, entry["token"])
    return gone


def active_share_paths(now: float | None = None) -> list[tuple[str, str, str]]:
    """(host, path, why) for shares that have not expired; the exposure checks allow exactly these."""
    now = now or time.time()
    try:
        current = shares()
    except ConfigError:
        return []
    return [(s["host"], s["path"], f"share link for {s['artifact']} until "
             f"{datetime.fromtimestamp(s['expires'], tz=timezone.utc):%Y-%m-%d %H:%M}Z")
            for s in current if s["expires"] > now]


def leftover_shares(config: dict, now: float | None = None) -> list[str]:
    """Share folders or route files that no active share explains."""
    from steward import exposure
    now = now or time.time()
    active = {s["token"] for s in shares() if s["expires"] > now}
    found = []
    share_root = config["library"] / SHARE_DIR
    if share_root.is_dir():
        found += [str(p) for p in share_root.iterdir() if p.name not in active]
    directory = exposure.traefik_dynamic_dir()
    if directory.is_dir():
        found += [str(p) for p in directory.glob("steward-share-*.yaml")
                  if p.name[len("steward-share-"):-5] not in active]
    return sorted(found)
