"""Updates for everything on the machine (D120): find them, sort them, and (from the next stage) apply them.

One list covers system packages, global npm tools, registered downloads, the platform (Coolify, the gate),
Steward itself, the version pins in Steward's own container recipes, and MCP servers started with npx.
Each source returns items; an item is sorted into security, patch, minor or major. The operator chose
(2026-12-17): security fixes, patches and minor updates install by themselves at night; a major update waits
for the operator; the apps' own packages are only reported.
"""

import json
import re
import subprocess
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from steward import paths
from steward.config import ConfigError, read_optional

LEVELS = ("security", "patch", "minor", "major")
KEYS = {"_note", "window", "auto", "hold"}
CLIENT = {"User-Agent": "steward-update/1"}
COOLIFY_VERSIONS = "https://cdn.coollabs.io/coolify/versions.json"
# Version pins inside Steward's own recipes: the file, the pin, and where its newest version is published.
RECIPE_PINS = (
    ("tailscale", "catalog/phone/link/Dockerfile", r"tailscale/tailscale:v(\d+\.\d+\.\d+)", "github:tailscale/tailscale"),
    ("rea-agents", "catalog/reverse-engineering/toolbox/rea.dockerfile", r"rea-agents@(\d+\.\d+\.\d+)", "npm:rea-agents"),
)
BASE_IMAGE = re.compile(r"^FROM\s+([\w./-]+):([\w.-]+)@(sha256:[0-9a-f]{64})", re.M)


def settings() -> dict:
    path = paths.config_file("updates")
    config = {"window": "03:00", "auto": ["security", "patch", "minor"], "hold": {}, **read_optional(path, KEYS)}
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(config["window"])):
        raise ConfigError(f"{path}: window must be a time HH:MM")
    if not isinstance(config["auto"], list) or not set(config["auto"]) <= set(LEVELS):
        raise ConfigError(f"{path}: auto must be a list drawn from {', '.join(LEVELS)}")
    hold = config["hold"]
    if not isinstance(hold, dict) or not all(isinstance(v, dict) and isinstance(v.get("why"), str) and v["why"].strip()
                                             for v in hold.values()):
        raise ConfigError(f'{path}: hold maps an update id to {{"why": "...", "version": "..." or absent}}')
    return config


def state_dir() -> Path:
    return paths.state_root() / "updates"


# Versions ------------------------------------------------------------------------------------------------------

def numbers(version: str) -> list[int]:
    """The leading release numbers: '5:29.10.2-1~ubuntu' -> [29, 10, 2]; 'v1.106.7' -> [1, 106, 7]."""
    text = re.sub(r"^\d+:", "", version.strip()).lstrip("vV")
    match = re.match(r"\d+(\.\d+)*", text)
    return [int(n) for n in match.group(0).split(".")] if match else []


def level(current: str, latest: str) -> str | None:
    """How big the step is, or None when there is nothing newer. Same release numbers but a different text
    (a distribution's rebuild such as 3.2.1ubuntu0.1 -> 0.2) counts as a patch."""
    old, new = numbers(current), numbers(latest)
    if not old or not new:
        return "patch" if current != latest else None
    width = max(len(old), len(new), 3)
    old, new = old + [0] * (width - len(old)), new + [0] * (width - len(new))
    if new < old:
        return None
    if new == old:
        return "patch" if current != latest else None
    if new[0] != old[0]:
        return "major"
    # Before 1.0 a minor step may break things, as semantic versioning allows.
    if new[1] != old[1]:
        return "major" if old[0] == 0 else "minor"
    return "patch"


def item(kind: str, name: str, current: str, latest: str, how: str, found_level: str | None = None) -> dict | None:
    step = found_level or level(current, latest)
    if not step:
        return None
    return {"id": f"{kind}:{name}", "kind": kind, "name": name, "current": current, "latest": latest,
            "level": step, "how": how}


# Sources -------------------------------------------------------------------------------------------------------

def run(command: list[str], timeout: int = 120) -> str:
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ConfigError(f"{command[0]} failed: {error}") from None
    if result.returncode != 0:
        raise ConfigError(f"{' '.join(command[:3])} failed: {(result.stderr or result.stdout).strip()[-200:]}")
    return result.stdout


def fetch_json(url: str) -> object:
    with urllib.request.urlopen(urllib.request.Request(url, headers=CLIENT), timeout=30) as response:
        return json.load(response)


def github_latest(repo: str) -> str:
    try:
        return run(["gh", "api", f"repos/{repo}/releases/latest", "-q", ".tag_name"], 60).strip()
    except ConfigError:
        return str(fetch_json(f"https://api.github.com/repos/{repo}/releases/latest")["tag_name"])


def npm_latest(package: str) -> str:
    return run(["npm", "view", package, "version"], 60).strip()


def latest(source: str) -> str:
    kind, _, where = source.partition(":")
    return {"github": github_latest, "npm": npm_latest}[kind](where).lstrip("v")


APT_LINE = re.compile(r"^(?P<name>[^/\s]+)/(?P<origin>\S+) (?P<new>\S+) \S+ \[upgradable from: (?P<old>[^\]]+)\]")


def parse_apt(text: str) -> list[dict]:
    found = []
    for line in text.splitlines():
        match = APT_LINE.match(line.strip())
        if match:
            step = "security" if "-security" in match["origin"] else None
            entry = item("apt", match["name"], match["old"], match["new"], "apt-get install --only-upgrade", step)
            if entry:
                found.append(entry)
    return found


def from_apt() -> list[dict]:
    return parse_apt(run(["apt", "list", "--upgradable"]))


def from_npm() -> list[dict]:
    result = subprocess.run(["npm", "outdated", "-g", "--json"], capture_output=True, text=True, timeout=180)
    found = []
    for package, info in json.loads(result.stdout or "{}").items():
        entry = item("npm", package, str(info.get("current", "")), str(info.get("latest", "")),
                     f"npm install -g {package}@<version>")
        if entry:
            found.append(entry)
    return found


def from_tools() -> list[dict]:
    from steward import tools
    found = []
    for tool in tools.load_all()[0]:
        repo = re.match(r"https://github\.com/([^/]+/[^/]+)/releases/download/", tool.get("source", ""))
        if tool["kind"] == "download" and repo:
            entry = item("tool", tool["name"], tool["version"], latest(f"github:{repo.group(1)}"),
                         "steward tool add again with the new version and its SHA-256")
            if entry:
                found.append(entry)
    return found


def from_platform() -> list[dict]:
    from steward import platform as pf
    config, found = pf.settings(), []
    pinned = (config.get("pins") or {}).get("coolify")
    if pinned:
        versions = fetch_json(COOLIFY_VERSIONS)
        channels = versions.get("coolify", versions) if isinstance(versions, dict) else {}
        newest = max((str(v.get("version") if isinstance(v, dict) else v) for k, v in channels.items()
                      if re.fullmatch(r"v\d+", k)), key=numbers, default=None)
        entry = newest and item("platform", "coolify", pinned, newest, "steward platform update coolify --to <version>")
        if entry:
            found.append(entry)
    running = pf.running_versions(config).get("authelia")
    if running:
        entry = item("platform", "authelia", running, latest("github:authelia/authelia"),
                     "change the authelia pin and run the gate's install again")
        if entry:
            found.append(entry)
    return found


def from_steward() -> list[dict]:
    root = paths.framework_root()
    run(["git", "-C", str(root), "fetch", "--quiet", "origin"], 120)
    behind = run(["git", "-C", str(root), "rev-list", "--count", "HEAD..origin/main"]).strip()
    if behind in ("", "0"):
        return []
    here = run(["git", "-C", str(root), "rev-parse", "--short", "HEAD"]).strip()
    there = run(["git", "-C", str(root), "rev-parse", "--short", "origin/main"]).strip()
    return [{"id": "steward:steward", "kind": "steward", "name": "steward", "current": here, "latest": there,
             "level": "patch", "how": f"{behind} merged commits: git pull, then steward apply --install"}]


def from_recipes() -> list[dict]:
    root, found = paths.framework_root(), []
    for name, file, pattern, source in RECIPE_PINS:
        path = root / file
        match = path.is_file() and re.search(pattern, path.read_text(encoding="utf-8"))
        if match:
            entry = item("recipe", name, match.group(1), latest(source), f"change the pin in {file} (a Steward pull request)")
            if entry:
                found.append(entry)
    for path in sorted(root.glob("catalog/*/link/Dockerfile")) + sorted(root.glob("catalog/*/toolbox/*.dockerfile")):
        for image, tag, digest in BASE_IMAGE.findall(path.read_text(encoding="utf-8")):
            if image.startswith("tailscale/"):
                continue  # followed by version above
            now = run(["docker", "buildx", "imagetools", "inspect", f"{image}:{tag}", "--format",
                       "{{json .Manifest.Digest}}"], 90).strip().strip('"')
            if now.startswith("sha256:") and now != digest:
                # The same tag, rebuilt by its publisher: usually the base system's security fixes.
                found.append({"id": f"base:{image}:{tag}", "kind": "base", "name": f"{image}:{tag}",
                              "current": digest[:19], "latest": now[:19], "level": "patch",
                              "how": f"change the digest in {path.relative_to(root)} (a Steward pull request)"})
    return found


NPX_PIN = re.compile(r"npx\s+(?:-y\s+)?((?:@[\w.-]+/)?[\w.-]+)@(\d+\.\d+\.\d+)")


def from_mcp() -> list[dict]:
    found, seen = [], set()
    for path in (paths.admin_home() / ".claude.json",):
        try:
            servers = json.loads(path.read_text(encoding="utf-8")).get("mcpServers") or {}
        except (OSError, ValueError):
            continue
        for name, server in servers.items():
            text = " ".join(str(a) for a in [server.get("command", ""), *(server.get("args") or [])])
            for package, version in NPX_PIN.findall(text):
                if package in seen:
                    continue
                seen.add(package)
                entry = item("mcp", package, version, npm_latest(package), f"change {package}@{version} in the {name} "
                             f"MCP server's settings ({path.name})")
                if entry:
                    found.append(entry)
    return found


SOURCES = {"apt": from_apt, "npm": from_npm, "tool": from_tools, "platform": from_platform, "steward": from_steward,
           "recipe": from_recipes, "mcp": from_mcp}


# The check -----------------------------------------------------------------------------------------------------

def decide(entry: dict, config: dict) -> str:
    """What happens to an update: auto (installs at night, from the next stage), ask (waits for the operator) or
    held (the operator holds it back)."""
    hold = config["hold"].get(entry["id"])
    if hold and hold.get("version") in (None, entry["latest"]):
        return "held"
    if entry["kind"] in ("recipe", "base"):
        return "ask"  # these pins live in Steward's own repository: a pull request the operator merges
    return "auto" if entry["level"] in config["auto"] else "ask"


def check(sources: dict = SOURCES) -> dict:
    config, items, errors = settings(), [], {}
    for name, source in sources.items():
        try:
            items.extend(source())
        except (ConfigError, OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
            errors[name] = str(error)[:300]
    known = {e["id"]: e for e in found().get("items", [])}
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for entry in items:
        entry["decision"] = decide(entry, config)
        before = known.get(entry["id"])
        entry["since"] = before["since"] if before and before.get("latest") == entry["latest"] else now
    result = {"checked": now, "items": sorted(items, key=lambda e: (LEVELS.index(e["level"]), e["id"])),
              "errors": errors}
    state_dir().mkdir(parents=True, exist_ok=True)
    (state_dir() / "found.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return result


def found() -> dict:
    try:
        return json.loads((state_dir() / "found.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def age_days(stamp: str, now: float | None = None) -> float:
    try:
        then = datetime.fromisoformat(stamp).timestamp()
    except (TypeError, ValueError):
        return 0.0
    return ((now or time.time()) - then) / 86400


def problems(result: dict, now: float | None = None) -> list[tuple[str, str, str]]:
    """What the doctor reports: a check that stopped running, sources that failed, security fixes left
    waiting, and majors waiting for the operator."""
    if not result:
        return [("updates", "have never been checked", "Run: steward update check")]
    found_problems = []
    if age_days(result.get("checked", ""), now) > 2:
        found_problems.append(("updates", f"were last checked {age_days(result['checked'], now):.0f} days ago",
                               "See systemctl status steward-update.timer, then run: steward update check"))
    for source, error in sorted(result.get("errors", {}).items()):
        found_problems.append((f"updates from {source}", f"could not be checked: {error[:160]}",
                               "Fix the cause, then run: steward update check"))
    for entry in result.get("items", []):
        if entry["level"] == "security" and entry["decision"] != "held" and age_days(entry["since"], now) > 2:
            found_problems.append((entry["id"], f"has a security fix waiting since {entry['since'][:10]}",
                                   "Install it, or hold it with: steward update hold <id> --why \"...\""))
    majors = [e for e in result.get("items", []) if e["decision"] == "ask" and e["level"] == "major"]
    if majors:
        found_problems.append(("major updates", f"{len(majors)} wait for the operator: "
                               + ", ".join(f"{e['name']} {e['latest']}" for e in majors[:6]),
                               "Show them with steward update; the operator decides each one"))
    return found_problems
