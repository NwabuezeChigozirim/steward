"""The login gate (D104): Authelia, a light single-container gate with a password and a second factor.

config/gate.json:

    {"host": "auth.example.com", "project": "<coolify project uuid>", "environment": "production",
     "owner": "operator", "owner_email": "operator@example.com", "cpus": 0.5, "memory_mib": 128}

The cookie domain is the host without its first label, so one sign-in covers every gated app under it.
Authelia runs as the container steward-gate with its config, users file and SQLite database in
<state>/gate, and its three secrets as files in the secrets home. The owner's password is set by the operator
with `steward gate passwd`; it is stored only as a PBKDF2-SHA512 hash. Every gated request needs the owner's
password and a TOTP code (policy two_factor); everything else is denied.
"""

import base64
import contextlib
import hashlib
import json
import re
import secrets
import sqlite3
from pathlib import Path

from steward import paths
from steward import platform as pf
from steward.config import ConfigError, read_optional

KEYS = {"host", "project", "environment", "owner", "owner_email", "cpus", "memory_mib"}
CONTAINER = "steward-gate"
PORT = 9091
IMAGE = "authelia/authelia"
DEFAULT_PIN = "4.39.28"
MIDDLEWARE = "steward-gate"
SECRETS = {"gate-session-secret": "AUTHELIA_SESSION_SECRET_FILE",
           "gate-storage-key": "AUTHELIA_STORAGE_ENCRYPTION_KEY_FILE",
           "gate-reset-jwt-secret": "AUTHELIA_IDENTITY_VALIDATION_RESET_PASSWORD_JWT_SECRET_FILE"}
USER = re.compile(r"^[a-z][a-z0-9._-]{0,31}$")
ITERATIONS = 310000


def settings() -> dict:
    path = paths.config_file("gate")
    data = read_optional(path, KEYS)
    config = {"host": None, "project": None, "environment": "production", "owner": "operator", "owner_email": None,
              "cpus": 0.5, "memory_mib": 128, **data}
    if config["host"] is not None:
        config["host"] = pf.hostname(config["host"], f"{path}: host")
        if config["host"].count(".") < 2:
            raise ConfigError(f"{path}: host must be a name under a domain, such as auth.example.com")
    if not isinstance(config["owner"], str) or not USER.match(config["owner"]):
        raise ConfigError(f"{path}: owner is a user name: lowercase letters, digits, . _ and -")
    if config["owner_email"] is not None and (not isinstance(config["owner_email"], str) or "@" not in config["owner_email"]):
        raise ConfigError(f"{path}: owner_email must be an email address or null")
    if not isinstance(config["cpus"], (int, float)) or isinstance(config["cpus"], bool) or not 0.1 <= config["cpus"] <= 4:
        raise ConfigError(f"{path}: cpus must be a number from 0.1 to 4")
    if not isinstance(config["memory_mib"], int) or isinstance(config["memory_mib"], bool) or not 64 <= config["memory_mib"] <= 2048:
        raise ConfigError(f"{path}: memory_mib must be a whole number from 64 to 2048")
    return config


def require_ready(config: dict) -> None:
    missing = [k for k in ("host", "project") if not config[k]]
    if missing:
        raise ConfigError(f"set {', '.join(missing)} in {paths.config_file('gate')} (host is the sign-in page, "
                          "project the Coolify project uuid)")


def pin() -> str:
    try:
        return pf.settings()["pins"].get("authelia") or DEFAULT_PIN
    except ConfigError:
        return DEFAULT_PIN


def cookie_domain(host: str) -> str:
    return host.split(".", 1)[1]


def data_dir() -> Path:
    return paths.state_root() / "gate"


def users_file() -> Path:
    return data_dir() / "users.yml"


def _ab64(raw: bytes) -> str:
    return base64.b64encode(raw).decode().rstrip("=").replace("+", ".")


def hash_password(password: str, salt: bytes | None = None, iterations: int = ITERATIONS) -> str:
    """A PBKDF2-SHA512 hash in the crypt format Authelia reads ($pbkdf2-sha512$rounds$salt$key, adapted base64)."""
    if len(password) < 12:
        raise ConfigError("the password must be at least 12 characters")
    salt = salt or secrets.token_bytes(16)
    key = hashlib.pbkdf2_hmac("sha512", password.encode(), salt, iterations, 64)
    return f"$pbkdf2-sha512${iterations}${_ab64(salt)}${_ab64(key)}"


def render_users(owner: str, email: str | None, password_hash: str | None) -> str:
    """The file users backend. Without a password the owner is disabled and the hash is a random one nobody knows."""
    disabled = password_hash is None
    password_hash = password_hash or hash_password(secrets.token_urlsafe(32))
    return ("# Steward gate users (D104). Written by steward gate passwd; do not edit by hand.\nusers:\n"
            f"  {owner}:\n    displayname: \"{owner}\"\n    password: \"{password_hash}\"\n"
            f"    email: \"{email or owner + '@localhost'}\"\n    groups:\n      - owners\n"
            f"    disabled: {'true' if disabled else 'false'}\n")


def owner_enabled(owner: str) -> bool:
    try:
        text = users_file().read_text()
    except OSError:
        return False
    return f"  {owner}:" in text and "disabled: false" in text


def render_config(config: dict) -> str:
    """configuration.yml. Secrets are not in it: they arrive as *_FILE variables pointing at mounted files."""
    host, domain = config["host"], cookie_domain(config["host"])
    return f"""# Steward login gate (D104). Generated by the authelia capability install; do not edit by hand.
server:
  address: 'tcp://:{PORT}/'
log:
  level: 'info'
theme: 'auto'
totp:
  issuer: '{host}'
authentication_backend:
  password_reset:
    disable: true
  file:
    path: '/config/users.yml'
    watch: true
access_control:
  default_policy: 'deny'
  rules:
    - domain: '*.{domain}'
      policy: 'two_factor'
      subject: 'group:owners'
session:
  cookies:
    - domain: '{domain}'
      authelia_url: 'https://{host}'
      inactivity: '1h'
      expiration: '12h'
      remember_me: '1M'
regulation:
  max_retries: 5
  find_time: '2m'
  ban_time: '15m'
storage:
  local:
    path: '/config/db.sqlite3'
notifier:
  filesystem:
    filename: '/config/notification.txt'
"""


def secret_mounts() -> list[tuple[Path, str, bool]]:
    return [(paths.secrets_root() / name, f"/secrets/{name}", False) for name in SECRETS]


def environment() -> dict[str, str]:
    return {variable: f"/secrets/{name}" for name, variable in SECRETS.items()}


def totp_enrolled(owner: str) -> bool | None:
    """True when the owner has a TOTP device or passkey; None when the database is not there yet."""
    database = data_dir() / "db.sqlite3"
    if not database.is_file():
        return None
    try:
        with contextlib.closing(sqlite3.connect(f"file:{database}?mode=ro", uri=True)) as db:
            totp = db.execute("select count(*) from totp_configurations where username = ?", (owner,)).fetchone()[0]
            keys = db.execute("select count(*) from webauthn_credentials where username = ?", (owner,)).fetchone()[0]
    except sqlite3.Error:
        return None
    return bool(totp or keys)


def route(config: dict) -> str:
    """The sign-in page's routers and the forwardAuth middleware every gated router uses (steward-gate@file)."""
    from steward import services
    service = f"http://{CONTAINER}:{PORT}"
    middleware = (f"    {MIDDLEWARE}:\n      forwardAuth:\n        address: {service}/api/authz/forward-auth\n"
                  "        trustForwardHeader: true\n        authResponseHeaders:\n          - Remote-User\n"
                  "          - Remote-Groups\n          - Remote-Email\n          - Remote-Name\n")
    return ("# Steward login gate (D104). Written by the authelia capability; removed by its uninstall.\n"
            + services.route_yaml([{"name": "steward-gate-portal", "host": config["host"], "service": "steward-gate"}],
                                  {"steward-gate": service}, middleware))


def exposure_settings(config: dict) -> dict:
    return {"gate_middleware": MIDDLEWARE, "gate_paths": [], "gate_login_host": config["host"]}


def set_exposure_gate(config: dict) -> bool:
    path = paths.config_file("exposure")
    data = json.loads(path.read_text()) if path.exists() else {}
    wanted = exposure_settings(config)
    if all(data.get(k) == v for k, v in wanted.items()):
        return False
    data.update(wanted)
    path.write_text(json.dumps(data, indent=2) + "\n")
    return True
