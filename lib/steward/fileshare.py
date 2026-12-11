"""File sharing (D105): files downloadable from the internet by link, by link and code, or only by the owner.

config/file-share.json:

    {"host": "files.example.com", "project": "<coolify project uuid>", "environment": "production",
     "max_mib": 500, "default_days": 7, "max_days": 365, "log_days": 30, "cpus": 0.5, "memory_mib": 128}

Everything lives in <state>/file-share, which the file server (container steward-files) mounts at /data:

    files/<id>/<name>        a copy of the shared file (the original is never touched)
    shares.json              one record per share; codes only as scrypt hashes
    downloads/<date>.jsonl   one line per download attempt: time, address, share id, result

Modes: public (anyone with the link), code (the link and a code Steward generates), private (only the gate's
owner: /me is routed through the login gate). A share stops being served when it expires or is revoked; its
copy is deleted only by `steward share purge`, with the operator's approval.
"""

import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

from steward import paths, todos
from steward import platform as pf
from steward.config import ConfigError, read_optional

KEYS = {"host", "project", "environment", "max_mib", "default_days", "max_days", "log_days", "cpus", "memory_mib"}
MODES = ("public", "code", "private")
CONTAINER = "steward-files"
IMAGE = "steward-files"
PORT = 8080
COOKIE_SECRET = "file-share-cookie-key"
RECORD_KEYS = {"id", "token", "name", "mode", "code_hash", "size", "sha256", "source", "why", "by", "created",
               "expires", "revoked"}
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
ID = re.compile(r"^[a-f0-9]{8}$")


def settings() -> dict:
    path = paths.config_file("file-share")
    data = read_optional(path, KEYS)
    config = {"host": None, "project": None, "environment": "production", "max_mib": 500, "default_days": 7,
              "max_days": 365, "log_days": 30, "cpus": 0.5, "memory_mib": 128, **data}
    if config["host"] is not None:
        config["host"] = pf.hostname(config["host"], f"{path}: host")
    for key, low, high in (("max_mib", 1, 10240), ("default_days", 1, 3650), ("max_days", 1, 3650),
                           ("log_days", 1, 365), ("memory_mib", 64, 2048)):
        if not isinstance(config[key], int) or isinstance(config[key], bool) or not low <= config[key] <= high:
            raise ConfigError(f"{path}: {key} must be a whole number from {low} to {high}")
    if config["default_days"] > config["max_days"]:
        raise ConfigError(f"{path}: default_days cannot be more than max_days")
    if not isinstance(config["cpus"], (int, float)) or isinstance(config["cpus"], bool) or not 0.1 <= config["cpus"] <= 4:
        raise ConfigError(f"{path}: cpus must be a number from 0.1 to 4")
    return config


def require_ready(config: dict) -> None:
    missing = [k for k in ("host", "project") if not config[k]]
    if missing:
        raise ConfigError(f"set {', '.join(missing)} in {paths.config_file('file-share')} (host serves the links, "
                          "project is the Coolify project uuid)")


def root() -> Path:
    return paths.state_root() / "file-share"


def shares_file() -> Path:
    return root() / "shares.json"


def downloads_dir() -> Path:
    return root() / "downloads"


def now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def stamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


# Codes ---------------------------------------------------------------------------------------------------------

def new_code() -> str:
    raw = "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
    return f"{raw[:4]}-{raw[4:]}"


def normalise_code(code: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", code.upper())


def hash_code(code: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(normalise_code(code).encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return f"scrypt$16384$8$1${salt.hex()}${digest.hex()}"


def check_code(code: str, stored: str) -> bool:
    try:
        _, n, r, p, salt, digest = stored.split("$")
        got = hashlib.scrypt(normalise_code(code).encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p),
                             dklen=len(digest) // 2)
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(got.hex(), digest)


# Records -------------------------------------------------------------------------------------------------------

def shares() -> list[dict]:
    try:
        data = json.loads(shares_file().read_text())
    except FileNotFoundError:
        return []
    except ValueError:
        raise ConfigError(f"{shares_file()} is not readable JSON") from None
    if not isinstance(data, list) or not all(isinstance(s, dict) and set(s) == RECORD_KEYS for s in data):
        raise ConfigError(f"{shares_file()}: every share has exactly {', '.join(sorted(RECORD_KEYS))}")
    return data


def save(records: list[dict]) -> None:
    folder = root()
    folder.mkdir(parents=True, exist_ok=True)
    temporary = shares_file().with_name(".shares.json.tmp")
    temporary.write_text(json.dumps(records, indent=2) + "\n")
    os.chmod(temporary, 0o644)
    os.replace(temporary, shares_file())


def find(share_id: str) -> dict:
    for record in shares():
        if record["id"] == share_id:
            return record
    raise ConfigError(f"no share with id {share_id} (steward share list)")


def state(record: dict, at: datetime | None = None) -> str:
    if record["revoked"]:
        return "revoked"
    if record["expires"] and parse(record["expires"]) <= (at or now()):
        return "expired"
    return "active"


def link(config: dict, record: dict) -> str:
    if record["mode"] == "private":
        return f"https://{config['host']}/me/{record['id']}"
    return f"https://{config['host']}/s/{record['token']}"


def expiry(config: dict, days: int | None, until: str | None, permanent: bool, start: datetime | None = None) -> str | None:
    start = start or now()
    if permanent:
        return None
    if until:
        try:
            end = datetime.strptime(until, "%Y-%m-%d").replace(tzinfo=timezone.utc) + timedelta(days=1)
        except ValueError:
            raise ConfigError("--until takes a date such as 2027-01-31") from None
    else:
        days = config["default_days"] if days is None else days
        if not 1 <= days <= config["max_days"]:
            raise ConfigError(f"--days must be from 1 to {config['max_days']}")
        end = start + timedelta(days=days)
    if end <= start:
        raise ConfigError("the expiry must be in the future")
    if end > start + timedelta(days=config["max_days"] + 1):
        raise ConfigError(f"a share lasts at most {config['max_days']} days; use --permanent to keep it")
    return stamp(end)


def check_name(name: str) -> None:
    if not name or name.startswith(".") or "/" in name or "\\" in name or any(ord(c) < 32 for c in name) \
            or len(name) > 200:
        raise ConfigError("the download name must be one visible file name of at most 200 characters")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def add(config: dict, source: Path, mode: str, why: str, name: str | None = None, expires: str | None = None) -> tuple[dict, str | None]:
    """Copy one regular file in and record a share. Returns (record, code); the code exists only here."""
    if mode not in MODES:
        raise ConfigError(f"--mode must be one of {', '.join(MODES)}")
    if not why.strip():
        raise ConfigError("say what the file is and who it is for (--why)")
    if source.is_symlink() or not source.is_file():
        raise ConfigError(f"{source} must be a regular file, not a folder or a symlink")
    size = source.stat().st_size
    if size > config["max_mib"] * 1024 * 1024:
        raise ConfigError(f"{source} is {size / 1048576:.0f} MiB; the limit is {config['max_mib']} MiB")
    name = name or source.name
    check_name(name)
    records = shares()
    share_id = secrets.token_hex(4)
    while any(r["id"] == share_id for r in records):
        share_id = secrets.token_hex(4)
    folder = root() / "files" / share_id
    folder.mkdir(parents=True)
    for directory in (root(), root() / "files", folder):
        os.chmod(directory, 0o755)
    target = folder / name
    temporary = folder / ".upload"
    shutil.copyfile(source, temporary)
    os.chmod(temporary, 0o644)
    os.replace(temporary, target)
    code = new_code() if mode == "code" else None
    record = {"id": share_id, "token": secrets.token_urlsafe(18), "name": name, "mode": mode,
              "code_hash": hash_code(code) if code else None, "size": size, "sha256": sha256(target),
              "source": str(source.resolve()), "why": why.strip(), "by": todos.current_agent(), "created": stamp(now()),
              "expires": expires, "revoked": False}
    save(records + [record])
    return record, code


def update(share_id: str, **fields) -> dict:
    records = shares()
    for record in records:
        if record["id"] == share_id:
            record.update(fields)
            save(records)
            return record
    raise ConfigError(f"no share with id {share_id} (steward share list)")


def recode(share_id: str) -> tuple[dict, str]:
    record = find(share_id)
    if record["mode"] != "code":
        raise ConfigError(f"share {share_id} is {record['mode']}, not a code share")
    code = new_code()
    return update(share_id, code_hash=hash_code(code), token=secrets.token_urlsafe(18)), code


def purge(share_id: str) -> None:
    """Delete the stored copy and the record. Only for shares that no longer serve; the operator approves."""
    record = find(share_id)
    if state(record) == "active":
        raise ConfigError(f"share {share_id} is still active; revoke it first (steward share revoke {share_id})")
    folder = root() / "files" / share_id
    if folder.is_dir():
        shutil.rmtree(folder)
    save([r for r in shares() if r["id"] != share_id])


# Downloads -----------------------------------------------------------------------------------------------------

def downloads(share_id: str | None = None) -> list[dict]:
    rows = []
    folder = downloads_dir()
    if not folder.is_dir():
        return rows
    for path in sorted(folder.glob("*.jsonl")):
        for line in path.read_text(errors="replace").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and (share_id is None or row.get("id") == share_id):
                rows.append(row)
    return rows


def counts() -> dict[str, int]:
    found: dict[str, int] = {}
    for row in downloads():
        if row.get("result") == "sent":
            found[row.get("id", "")] = found.get(row.get("id", ""), 0) + 1
    return found


def prune_logs(config: dict, today: datetime | None = None) -> list[Path]:
    cutoff = ((today or now()) - timedelta(days=config["log_days"])).strftime("%Y-%m-%d")
    folder = downloads_dir()
    gone = [p for p in folder.glob("*.jsonl") if p.stem < cutoff] if folder.is_dir() else []
    for path in gone:
        path.unlink()
    return gone


def orphans() -> list[Path]:
    known = {r["id"] for r in shares()}
    folder = root() / "files"
    return sorted(p for p in folder.iterdir() if p.name not in known) if folder.is_dir() else []


def route(config: dict, gate_middleware: str = "steward-gate") -> str:
    from steward import services
    return ("# Steward file sharing (D105). Written by the file-share capability; removed by its uninstall.\n"
            + services.route_yaml(
                [{"name": "steward-files", "host": config["host"], "service": "steward-files"},
                 {"name": "steward-files-owner", "host": config["host"], "path": "/me", "service": "steward-files",
                  "priority": 200, "middlewares": [f"{gate_middleware}@file", "steward-headers"]}],
                {"steward-files": f"http://{CONTAINER}:{PORT}"}))
