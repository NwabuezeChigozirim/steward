"""Coolify install, operator steps, and the checks that name the same fixes.

The operator picks the pin at enable. Install uses that exact version and leaves auto-update off.
The agent token is full permission, including root, delete, and read:sensitive. That widens the
blast radius and was an explicit operator choice. One file, coolify-api.token, serves the API and MCP.
"""

import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path

from steward import agents, events, exposure, live, paths, todos
from steward import platform as pf
from steward import secretsindex as index
from steward.config import ConfigError

INSTALL_URL = "https://cdn.coollabs.io/coolify/install.sh"
TOKEN_FILE = "coolify-api.token"
TOKEN_NAME = "coolify-api"
BEARER_ENV = "COOLIFY_TOKEN"
TOKEN_DAYS = 90
EXPIRY_WARN_DAYS = 14
RECOVERY = "operator recreates in Coolify UI"
USED_BY = ("coolify API", "coolify MCP")
DOCKER_NOTE = "Steward did not pin Docker. Coolify's installer may install Docker when none is present."
VERIFIED = (
    "Downloaded the official install script over HTTPS from https://cdn.coollabs.io/coolify/install.sh. "
    "Coolify publishes no checksum for that script. Steward did not pipe the download into a shell."
)
LOOPBACK_MCP = "http://127.0.0.1:8000/mcp"
PIN = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+([.-][0-9A-Za-z]+)*$")
EXPIRY_NOTE = re.compile(r"expires:\s*(\d{4}-\d{2}-\d{2})")
SCRIPT_MARKERS = ("install_docker", "cdn.coollabs.io/coolify")
TOKEN_NOTE = (
    "Full permission, including root, delete, and read:sensitive. "
    "This widens the blast radius and was an explicit operator choice. "
    f"The first token expires in {TOKEN_DAYS} days."
)

FIX = {
    "pin": (
        "Pick the Coolify version and re-run: steward capability enable coolify --pin <version>. "
        "Install uses that exact version. Do not install latest."
    ),
    "disk": (
        "/data is not a directory. Fix the disk layout, then re-run "
        "steward capability enable coolify --pin <version>."
    ),
    "install": (
        "Run as root: steward capability enable coolify --pin <version>. "
        "The installer may install Docker if none is present. Steward does not pin Docker. "
        "Do not install latest."
    ),
    "mismatch": (
        "Coolify is running {running}, not the pinned {pin}. Do not reinstall over it. "
        "Update with steward platform update coolify --to {pin} --operator-approved \"...\", "
        "or confirm the running version with steward capability enable coolify --pin {running}."
    ),
    "database": (
        "Coolify's database did not answer. Start the Coolify containers, then re-run "
        "steward capability enable coolify --pin <version>."
    ),
    "admin": (
        "Create the Coolify admin account in the Coolify UI. "
        "Steward does not invent credentials or open the browser."
    ),
    "two_factor": "The operator enables two-factor authentication in Coolify: Profile, Two-factor authentication.",
    "mcp": (
        "In Coolify, open Settings, Advanced, and set MCP server to Enabled. "
        "Then open Team, General, and set MCP server to Enabled. Steward does not skip this check."
    ),
    "token": (
        "Create one API token in the Coolify UI (Keys & Tokens, API tokens) with full permission, "
        "including root, delete, and read:sensitive. That widens the blast radius and was an explicit "
        f"operator choice. Set the expiry to {TOKEN_DAYS} days. Store it as {TOKEN_FILE} in the secrets home "
        "and index it: steward secret add coolify-api --kind file --location coolify-api.token "
        "--recovery \"operator recreates in Coolify UI\" --used-by \"coolify API\" --used-by \"coolify MCP\" "
        "--note \"expires: YYYY-MM-DD\". One file serves the API and MCP."
    ),
    "expiry": (
        f"The Coolify token expires within {EXPIRY_WARN_DAYS} days or has expired. "
        "The operator recreates it in the Coolify UI with a new 90-day expiry, replaces coolify-api.token, "
        "and sets expires: YYYY-MM-DD on the secret note."
    ),
    "project": "Create the first project in the Coolify UI.",
    "agents": (
        "Bootstrap has not written agents.json. Run steward bootstrap, then "
        "steward capability enable coolify --pin <version>."
    ),
    "wiring": (
        "Re-run steward capability enable coolify --pin <version> so agents.json has one coolify HTTP entry "
        "(url and secret_env for the bearer, no token value). Then run "
        "steward apply --install --operator-approved \"enable coolify\" to generate it into "
        "Claude Code, Codex, and Cursor."
    ),
    "allowed_ips": (
        "Clear Coolify Allowed IPs. An empty list means anywhere, so the public admin host is reachable. "
        "Two-factor authentication is the control. Do not restrict the list to the tailnet."
    ),
    "admin_host": (
        "Set coolify_admin_host in config/platform.json to the public HTTPS hostname, "
        "and declare that same host as class public in exposure.json."
    ),
    "connection": (
        "Check that Coolify runs (steward platform status) and that coolify-api.token is the token shown as active in "
        "Coolify under Keys & Tokens. If it was replaced there, the operator recreates it and replaces the file."
    ),
    "docker_note": (
        "Record that Steward did not pin Docker. Re-run steward capability enable coolify --pin <version>."
    ),
}


def blank_state(**over) -> dict:
    state = {
        "pin": "", "root": False, "disk_ok": True, "running": None, "db_up": False, "users": 0,
        "users_without_2fa": [], "mcp_enabled": None, "team_mcp_off": False, "projects": None,
        "token_file": False, "token_indexed": False, "expiry_known": False, "expiry_near": False,
        "expiry_problem": "", "agents_json": False, "mcp_entry_ok": False, "allowed_ips_bad": False,
        "admin_host_problem": "", "mcp_problem": "",
        "docker_note": False, "installed": False,
    }
    state.update(over)
    return state


def parse_pin(text: str) -> str:
    if text == "latest" or not PIN.match(text):
        raise ConfigError(f"pin must be an exact Coolify version such as 4.7.6, not {text!r}. Do not install latest.")
    return text


def mcp_url(config: dict) -> str:
    return config["coolify_mcp_url"] or LOOPBACK_MCP


def allowed_ips_bad(text: str | None) -> bool:
    """True when Coolify restricts the admin URL. An empty list means anywhere (D103)."""
    return bool(text and text.strip())


def admin_host_problem(config: dict) -> str:
    """Empty when coolify_admin_host is set and declared public. Otherwise the problem text."""
    host = config.get("coolify_admin_host")
    if not host:
        return "is not set"
    try:
        declared = exposure.load()["hosts"]
    except ConfigError as error:
        return str(error)
    match = next((item for item in declared if item["host"] == host), None)
    if match is None:
        return f"{host} is not declared in exposure.json"
    if match["class"] != "public":
        return f"{host} is declared {match['class']}, not public"
    return ""


def note_expiry(notes: str) -> date | None:
    match = EXPIRY_NOTE.search(notes or "")
    if not match:
        return None
    try:
        return todos.parse_date(match.group(1))
    except todos.TodoError:
        return None


def expiry_status(when: date | None) -> tuple[bool, bool, str]:
    """Return (known, near_or_past, problem). Near means within EXPIRY_WARN_DAYS."""
    if when is None:
        return False, False, ""
    left = (when - todos.today()).days
    if left < 0:
        return True, True, f"expired on {when.isoformat()}"
    if left <= EXPIRY_WARN_DAYS:
        return True, True, f"expires on {when.isoformat()} (within {EXPIRY_WARN_DAYS} days)"
    return True, False, ""


def operator_findings(state: dict, assume_unseen: bool = False) -> list[dict]:
    """Findings whose fix text install also prints. assume_unseen lists steps before Coolify is up."""
    db = dict(state)
    if assume_unseen and not state["db_up"]:
        db.update(db_up=True, users=0, users_without_2fa=["unseen"], mcp_enabled=False, team_mcp_off=False,
                  projects=0, allowed_ips_bad=False)
    found = []

    def add(subject: str, problem: str, fix: str) -> None:
        found.append({"subject": subject, "problem": problem, "fix": fix})

    if db["db_up"]:
        if db["users"] == 0:
            add("coolify admin", "has no account", FIX["admin"])
        if db["users"] == 0 or db["users_without_2fa"]:
            add("coolify 2FA", "is not enabled for every account", FIX["two_factor"])
        if db["mcp_enabled"] is not True or db["team_mcp_off"]:
            add("coolify MCP", "is not enabled on the instance and the team", FIX["mcp"])
        if db["projects"] == 0:
            add("coolify project", "has no project yet", FIX["project"])
        if db["allowed_ips_bad"]:
            add("coolify allowed IPs", "restrict the public admin URL", FIX["allowed_ips"])
    if state.get("admin_host_problem"):
        add("coolify admin host", state["admin_host_problem"], FIX["admin_host"])
    if not state["token_file"] or not state["token_indexed"] or not state["expiry_known"]:
        add("coolify-api token", "is missing, not indexed, or has no expiry date on record", FIX["token"])
    elif state["expiry_near"]:
        add("coolify-api token", state["expiry_problem"], FIX["expiry"])
    if not state["agents_json"]:
        add("agents.json", "is missing, so the Coolify MCP entry cannot be written", FIX["agents"])
    elif not state["mcp_entry_ok"]:
        add("coolify MCP entry", "is not the HTTP entry for this machine", FIX["wiring"])
    if state["installed"] and not state["docker_note"]:
        add("docker", "is not recorded as unpinned by Steward", FIX["docker_note"])
    return found


def blockers(state: dict) -> list[str]:
    """Preconditions that stop install before it changes the machine."""
    if not state["pin"]:
        return [FIX["pin"]]
    steps = []
    if not state["disk_ok"]:
        steps.append(FIX["disk"])
    if state["running"] is None and not state["root"]:
        steps.append(FIX["install"])
    if state["running"] not in (None, state["pin"]):
        steps.append(FIX["mismatch"].format(running=state["running"], pin=state["pin"]))
    return steps


def missing_steps(state: dict, assume_unseen: bool = False) -> list[str]:
    steps = blockers(state)
    if state["running"] not in (None, state["pin"]) or not state["pin"]:
        return steps
    if state["installed"] and not state["db_up"]:
        steps.append(FIX["database"])
    for item in operator_findings(state, assume_unseen=assume_unseen):
        if item["fix"] not in steps:
            steps.append(item["fix"])
    return steps


def format_stop(pin: str, steps: list[str]) -> str:
    version = pin or "<version>"
    lines = [f"coolify: stopped. Finish these steps, then re-run steward capability enable coolify --pin {version}"]
    lines += [f"  {number}. {step}" for number, step in enumerate(steps, 1)]
    return "\n".join(lines)


def would_lines(pin: str, script: Path) -> list[str]:
    return [
        f"Would download {INSTALL_URL} and run: bash {script} {pin}",
        "Would set AUTOUPDATE=false. Would not install latest and would not turn auto-update on.",
        f"Would set pins.coolify to {pin}.",
        f"Would record: {DOCKER_NOTE}",
        "Would clear Allowed IPs so the declared public admin host is reachable.",
        f"Would point the coolify MCP entry at {LOOPBACK_MCP}.",
    ]


def script_ok(body: bytes) -> bool:
    text = body.decode("utf-8", errors="replace")
    return all(marker in text for marker in SCRIPT_MARKERS) and len(body) < 2_000_000


def fetch_script(url: str = INSTALL_URL) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "steward"})
    with urllib.request.urlopen(request, timeout=60) as response:
        body = response.read(2_000_000)
    if not script_ok(body):
        raise ConfigError("the download is not Coolify's official install script")
    return body


def installer_env(base: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ if base is None else base)
    env["AUTOUPDATE"] = "false"
    # Coolify logs in to its own server as $USER, which is empty outside a login session.
    env["USER"] = env["LOGNAME"] = "root"
    return env


def run_installer(script: Path, pin: str) -> None:
    """Run the downloaded script with the exact pin. Never passes latest."""
    if not PIN.match(pin):
        raise ConfigError(f"refusing to run the installer without an exact pin, not {pin!r}")
    result = subprocess.run(["bash", str(script), pin], env=installer_env(), timeout=1800)
    if result.returncode != 0:
        raise ConfigError(f"Coolify installer exited {result.returncode}")


def _psql(config: dict, query: str) -> list[list[str]] | None:
    try:
        return pf.psql(config["coolify_db"], query)
    except (ConfigError, OSError):
        return None


def _cell(config: dict, query: str) -> str | None:
    rows = _psql(config, query)
    if rows is None:
        return None
    if not rows or not rows[0]:
        return ""
    return rows[0][0]


def _token_expiry_from_db(config: dict) -> date | None:
    path = paths.secrets_root() / config["coolify_token"]
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    head, separator, _rest = text.partition("|")
    if not separator or not head.isdigit():
        return None
    raw = _cell(config, f"select expires_at from personal_access_tokens where id = {int(head)}")
    if not raw:
        return None
    day = raw[:10]
    try:
        return todos.parse_date(day)
    except todos.TodoError:
        return None


def _team_mcp_column(config: dict) -> str:
    column = _cell(config,
                   "select column_name from information_schema.columns "
                   "where table_schema = 'public' and table_name = 'teams' and column_name like '%mcp%'")
    return column if column and re.fullmatch(r"[a-z_]+", column) else ""


def _team_mcp_off(config: dict) -> bool:
    column = _team_mcp_column(config)
    if not column:
        return False
    count = _cell(config, f"select count(*) from teams where {column} is not true")
    return bool(count and count not in {"0", "f"})


def _indexed_token() -> tuple[bool, dict | None]:
    if not index.index_file().is_file():
        return False, None
    try:
        entries = index.load()
    except index.SecretError:
        return True, None
    for entry in entries:
        if entry["kind"] == "file" and entry["location"] == TOKEN_FILE and entry["status"] != "retired":
            return True, entry
    return True, None


def _mcp_entry_ok(config: dict) -> tuple[bool, bool]:
    path = paths.machine_root() / "agents.json"
    if not path.is_file():
        return False, False
    try:
        loaded = agents.load()
    except ConfigError:
        return True, False
    wanted = mcp_url(config)
    for server in loaded.mcp:
        if server.name != "coolify":
            continue
        ok = server.url == wanted and not server.command and server.secret_env == {BEARER_ENV: TOKEN_FILE}
        return True, ok
    return True, False


def collect_state(config: dict, pin: str = "") -> dict:
    token_path = paths.secrets_root() / config["coolify_token"]
    index_exists, entry = _indexed_token()
    note_date = note_expiry(entry["notes"]) if entry else None
    try:
        running = pf.image_tag(config["coolify_container"])
    except OSError:
        running = None
    db_marker = _cell(config, "select 1") if running else None
    db_up = db_marker not in (None, "")
    users = _cell(config, "select count(*) from users") if db_up else None
    missing_2fa: list[str] = []
    if db_up:
        rows = _psql(config, "select email from users where two_factor_confirmed_at is null") or []
        missing_2fa = [row[0].split("@")[0] for row in rows if row and row[0]]
    mcp_flag = _cell(config, "select is_mcp_server_enabled from instance_settings") if db_up else None
    allowed = _cell(config, "select allowed_ips from instance_settings") if db_up else None
    projects = _cell(config, "select count(*) from projects") if db_up else None
    db_expiry = _token_expiry_from_db(config) if db_up and token_path.is_file() else None
    known, near, problem = expiry_status(db_expiry or note_date)
    agents_present, entry_ok = _mcp_entry_ok(config)
    state = blank_state(
        pin=pin or config["pins"].get("coolify") or "",
        root=live.is_root(),
        disk_ok=not Path("/data").is_file(),
        running=running,
        db_up=db_up,
        users=int(users) if users and users.isdigit() else -1,
        users_without_2fa=missing_2fa,
        mcp_enabled=True if mcp_flag == "t" else (False if mcp_flag is not None else None),
        team_mcp_off=_team_mcp_off(config) if db_up else False,
        projects=int(projects) if projects and projects.isdigit() else None,
        token_file=token_path.is_file() and token_path.stat().st_size > 0,
        token_indexed=entry is not None and RECOVERY in entry["recovery"] and set(USED_BY) <= set(entry["used_by"]),
        expiry_known=known,
        expiry_near=near,
        expiry_problem=problem,
        agents_json=agents_present,
        mcp_entry_ok=entry_ok,
        allowed_ips_bad=allowed_ips_bad(allowed),
        admin_host_problem=admin_host_problem(config),
        docker_note=DOCKER_NOTE in (config.get("docker_note") or ""),
        installed=running is not None,
    )
    if not index_exists and state["token_file"]:
        state["token_indexed"] = False
    if state["token_file"] and state["mcp_enabled"] and not state["team_mcp_off"]:
        state["mcp_problem"] = mcp_problem(mcp_url(config), token_path)
    return state


OVERRIDE = """# Written by Steward (D114). Coolify reads this file at every install and upgrade.
# Its dashboard and live-update ports answer only on this server; people use the dashboard's own web address.
services:
  coolify:
    ports: !override
      - "127.0.0.1:${APP_PORT:-8000}:8080"
      - "127.0.0.1:${REVERB_PORT:-${SOKETI_PORT:-6001}}:6001"
      - "127.0.0.1:6002:6002"
"""


def override_file() -> Path:
    return Path(os.environ.get("STEWARD_COOLIFY_SOURCE", "/data/coolify/source")) / "docker-compose.custom.yml"


def keep_ports_private() -> bool:
    """Put Coolify's own ports on loopback, in the file its upgrades keep. Returns True when it wrote the file.
    A file someone else wrote is left alone unless it would publish nothing privately."""
    path = override_file()
    if path.is_file():
        if "127.0.0.1:" in path.read_text(encoding="utf-8"):
            return False
        raise ConfigError(f"{path} has its own changes and does not keep Coolify's ports on 127.0.0.1; add these "
                          f"lines to it, then run this again:\n{OVERRIDE}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(OVERRIDE, encoding="utf-8")
    path.chmod(0o600)
    return True


def enable_api_and_mcp(config: dict) -> None:
    """Turn on Coolify's API and MCP server. Both stay on loopback and need the operator's token."""
    if _psql(config, "update instance_settings set is_api_enabled = true, is_mcp_server_enabled = true") is None:
        raise ConfigError("could not turn on Coolify's API and MCP server")
    column = _team_mcp_column(config)
    if column and _psql(config, f"update teams set {column} = true") is None:
        raise ConfigError("could not turn on MCP for the Coolify team")


def write_platform(pin: str, verified: bool) -> dict:
    path = paths.config_file("platform")
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: must contain one JSON object")
    pins = data.get("pins") if isinstance(data.get("pins"), dict) else {}
    pins["coolify"] = pin
    data["pins"] = pins
    data.setdefault("coolify_token", TOKEN_FILE)
    data.setdefault("coolify_api", "http://127.0.0.1:8000/api/v1")
    data.setdefault("coolify_mcp_url", LOOPBACK_MCP)
    data["coolify_allowed_ips"] = []
    data["docker_note"] = DOCKER_NOTE
    if verified:
        data["coolify_install_verified"] = VERIFIED
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)
    return pf.settings()


def store_script(body: bytes) -> Path:
    directory = paths.state_root() / "coolify"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "install.sh"
    path.write_bytes(body)
    path.chmod(0o700)
    return path


def enforce_instance(config: dict) -> None:
    if _psql(config, "update instance_settings set is_auto_update_enabled = false") is None:
        raise ConfigError("could not turn Coolify auto-update off")
    if _psql(config, "update instance_settings set allowed_ips = ''") is None:
        raise ConfigError("could not clear Coolify allowed IPs")
    flag = _cell(config, "select is_auto_update_enabled from instance_settings")
    allowed = _cell(config, "select allowed_ips from instance_settings")
    if flag != "f":
        raise ConfigError("Coolify auto-update is still on")
    if allowed_ips_bad(allowed):
        raise ConfigError("Coolify allowed IPs are not empty")
    try:
        events.record_anywhere("manual", todos.current_agent(),
                               "Coolify auto-update off; allowed IPs cleared so the public admin host is reachable")
    except (OSError, ValueError):
        pass


def upsert_mcp(config: dict) -> None:
    path = paths.machine_root() / "agents.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    mcp = data.get("mcp")
    if not isinstance(mcp, dict):
        raise ConfigError(f"{path}: mcp must be an object")
    mcp["coolify"] = {"url": mcp_url(config), "secret_env": {BEARER_ENV: TOKEN_FILE}}
    data["mcp"] = mcp
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)
    agents.load()


def ensure_token_index() -> None:
    if not index.index_file().exists():
        index.ensure_home()
        index.save([])
    entries = index.load()
    current = next((entry for entry in entries
                    if entry["kind"] == "file" and entry["location"] == TOKEN_FILE and entry["status"] != "retired"),
                   None)
    if current is None:
        if any(entry["name"] == TOKEN_NAME for entry in entries):
            raise ConfigError(f"the secrets index already uses the name {TOKEN_NAME} for a different secret")
        entries.append({
            "name": TOKEN_NAME, "kind": "file", "location": TOKEN_FILE, "used_by": list(USED_BY),
            "recovery": RECOVERY, "status": "ok", "added": todos.today().isoformat(), "exposures": [],
            "rotated": None, "rotation_todo": None, "notes": TOKEN_NOTE,
        })
    else:
        if RECOVERY not in current["recovery"]:
            current["recovery"] = RECOVERY
        for user in USED_BY:
            if user not in current["used_by"]:
                current["used_by"].append(user)
        if "widens the blast radius" not in current["notes"]:
            current["notes"] = (current["notes"] + " " + TOKEN_NOTE).strip()
    index.save(entries)


def wait_for_database(config: dict, timeout: int = 300) -> None:
    deadline = time.time() + timeout
    while True:
        if _cell(config, "select 1") not in (None, ""):
            return
        if time.time() > deadline:
            raise ConfigError("Coolify's database did not answer")
        time.sleep(5)


def remove_mcp_entry(dry_run: bool) -> int:
    path = paths.machine_root() / "agents.json"
    if not path.is_file():
        print("No agents.json. Coolify itself is left as it is.")
        return 0
    data = json.loads(path.read_text(encoding="utf-8"))
    mcp = data.get("mcp") if isinstance(data.get("mcp"), dict) else {}
    if "coolify" not in mcp:
        print("No coolify MCP entry. Coolify itself is left as it is.")
        return 0
    if dry_run:
        print("Would remove the coolify MCP entry from agents.json. Coolify itself stays.")
        return 0
    del mcp["coolify"]
    data["mcp"] = mcp
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)
    print("Removed the coolify MCP entry from agents.json. Coolify itself is left as it is.")
    return 0


def _finish(pin: str, state: dict, assume: bool, dry_run: bool, on_disk: bool) -> int:
    steps = missing_steps(state, assume_unseen=assume)
    if steps:
        if on_disk and not dry_run:
            print(f"Coolify {pin} is installed. Auto-update is off. {DOCKER_NOTE}")
        print(format_stop(pin, steps))
        return 3
    if dry_run:
        print(f"Coolify {pin} is ready. Enable would not reinstall it.")
        return 0
    print(f"Installed coolify {pin}. Auto-update is off. {DOCKER_NOTE} "
          "agents.json lists the coolify HTTP MCP entry. "
          "Run steward apply --install --operator-approved \"enable coolify\" "
          "to generate it into Claude Code, Codex, and Cursor. No token value is written there.")
    return 0


def wait_for_tag(config: dict, pin: str, timeout: int = 300) -> None:
    deadline = time.time() + timeout
    while True:
        try:
            if pf.image_tag(config["coolify_container"]) == pin:
                return
        except OSError:
            pass
        if time.time() > deadline:
            raise ConfigError(f"Coolify is not running {pin}. The pin was not changed to a different version.")
        time.sleep(5)


def install(argv: list[str]) -> int:
    dry_run = "--dry-run" in argv
    words = [arg for arg in argv if arg != "--dry-run"]
    pin_arg = None
    if "--pin" in words:
        index_of = words.index("--pin")
        if index_of + 1 >= len(words):
            print("coolify: usage: install [--dry-run] --pin VERSION", file=sys.stderr)
            return 2
        pin_arg = words[index_of + 1]
        words = words[:index_of] + words[index_of + 2:]
    if words:
        print("coolify: usage: install [--dry-run] --pin VERSION", file=sys.stderr)
        return 2
    try:
        config = pf.settings()
        if pin_arg:
            pin = parse_pin(pin_arg)
        else:
            pin = config["pins"].get("coolify") or ""
            if pin:
                pin = parse_pin(pin)
        if not pin:
            print(format_stop("", [FIX["pin"]]))
            return 3
        state = collect_state(config, pin)
        script = paths.state_root() / "coolify" / "install.sh"
        if dry_run:
            if state["running"] is None:
                print("\n".join(would_lines(pin, script)))
            else:
                print(f"Would leave Coolify {pin} in place and repair Steward wiring only.")
            return _finish(pin, state, assume=state["running"] != pin, dry_run=True, on_disk=False)
        # Operator steps (admin, 2FA, MCP, token, project) need Coolify up, so they do not
        # block the first install. Real blockers do, and the printed list still names those steps.
        blocked = blockers(state)
        if blocked:
            print(format_stop(pin, missing_steps(state, assume_unseen=state["running"] != state["pin"])))
            return 3
        if state["running"] is not None and not state["db_up"]:
            print(format_stop(pin, missing_steps(state)))
            return 3
        verified = bool(config.get("coolify_install_verified"))
        if state["running"] is None:
            script = store_script(fetch_script())
            keep_ports_private()
            run_installer(script, pin)
            verified = True
        config = write_platform(pin, verified)
        if state["running"] is None:
            wait_for_tag(config, pin)
            wait_for_database(config)
        enforce_instance(config)
        if (paths.machine_root() / "agents.json").is_file():
            upsert_mcp(config)
        if (paths.secrets_root() / TOKEN_FILE).is_file():
            ensure_token_index()
        state = collect_state(pf.settings(), pin)
        return _finish(pin, state, assume=False, dry_run=False, on_disk=True)
    except ConfigError as error:
        print(f"coolify: {error}", file=sys.stderr)
        return 1
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError, index.SecretError) as error:
        print(f"coolify: {error}", file=sys.stderr)
        return 1


def ready() -> int:
    try:
        config = pf.settings()
    except ConfigError as error:
        print(f"steward platform: {error}", file=sys.stderr)
        return 3
    state = collect_state(config)
    steps = missing_steps(state, assume_unseen=False)
    if not steps:
        print(f"Coolify {state['pin']} is ready.")
        return 0
    print(format_stop(state["pin"], steps))
    return 3


def doctor_findings(state: dict) -> list[dict]:
    """Check findings. Fix strings are the install steps for the same conditions."""
    found = []
    if not state["pin"]:
        found.append({"subject": "coolify", "problem": "is not pinned", "fix": FIX["pin"]})
    elif state["running"] is None:
        found.append({"subject": "coolify", "problem": "is not installed", "fix": FIX["install"]})
    elif state["running"] != state["pin"]:
        found.append({"subject": "coolify", "problem": f"runs {state['running']} but is pinned to {state['pin']}",
                      "fix": FIX["mismatch"].format(running=state["running"], pin=state["pin"])})
    elif not state["db_up"]:
        found.append({"subject": "coolify database", "problem": "did not answer", "fix": FIX["database"]})
    found.extend(operator_findings(state, assume_unseen=False))
    if state["mcp_problem"]:
        found.append({"subject": "coolify MCP connection", "problem": state["mcp_problem"], "fix": FIX["connection"]})
    return found


def mcp_problem(url: str, token_path: Path, timeout: int = 10) -> str:
    """Open an MCP session the way an agent does. Empty when Coolify accepts it. Never includes the token or the
    reply, which can carry secrets."""
    body = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "steward", "version": "1"}}}
    try:
        request = urllib.request.Request(url, data=json.dumps(body).encode(), headers={
            "Authorization": f"Bearer {token_path.read_text(encoding='utf-8').strip()}",
            "Content-Type": "application/json", "Accept": "application/json, text/event-stream"})
        with urllib.request.urlopen(request, timeout=timeout):
            return ""
    except urllib.error.HTTPError as error:
        refused = " (the token is not accepted)" if error.code in (401, 403) else ""
        return f"answered HTTP {error.code}{refused}"
    except (OSError, ValueError) as error:
        return f"did not answer: {type(error).__name__}"
