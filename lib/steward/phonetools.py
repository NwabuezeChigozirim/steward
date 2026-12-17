"""What agents do on the linked phone (D117): install builds, open apps, read logs, look at the screen, tap and type.

Every command goes through the link's container and the connection the watcher keeps. Deleting, uninstalling,
clearing app data, restarting the phone or cutting its network needs the operator's approval, written with
--operator-approved; the rest the operator allowed agents to do on their own (2026-12-16).
"""

import json
import re
import shlex
import shutil
import subprocess
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ElementTree
from datetime import datetime
from pathlib import Path

from steward import events, paths, phone
from steward.config import ConfigError

APK_LIMIT = 1024 * 1024 * 1024
SCREEN_DAYS = 3
KEEP_APKS = 3
EXPO_API = "https://api.expo.dev/graphql"
EXPO_TOKEN = "expo-access-token"
CLIENT = {"User-Agent": "steward-phone/1"}  # Expo's front door refuses Python's default client name
FINAL = ("FINISHED", "ERRORED", "CANCELED")
KEYS = {"back": 4, "home": 3, "enter": 66, "recent": 187, "tab": 61, "delete": 67, "up": 19, "down": 20, "left": 21,
        "right": 22, "wake": 224, "menu": 82, "search": 84, "escape": 111, "power": 26}
# What needs the operator: it deletes something, or cuts the phone off from the link.
NEEDS_OPERATOR = re.compile(
    r"(^|[\s;&|(`])(rm|rmdir|unlink|shred|truncate|dd|mkfs[.\w]*|wipe|reboot|recovery|sm\s+partition)(\s|$)"
    r"|\bpm\s+(uninstall|clear|remove-user|disable(-user)?|reset-permissions)\b"
    r"|\bcmd\s+(package\s+(uninstall|clear)|wifi\s+set-wifi-enabled\s+disabled|connectivity\s+airplane-mode\s+enable)\b"
    r"|\b(content|settings)\s+delete\b|\bsvc\s+(wifi|data|power)\b|MASTER_CLEAR|\blogcat\b[^;&|]*\s-c\b"
    r"|\badb\s+(usb|tcpip)\b|\bsetprop\s+(service\.adb|persist\.adb)")


def apk_dir() -> Path:
    return phone.state_dir() / "apks"


def screen_dir() -> Path:
    return phone.state_dir() / "screens"


def serial() -> str:
    """The connected phone, connecting first when needed."""
    link = phone.last()
    if phone.paused():
        raise ConfigError("the phone link is paused by the operator (steward phone resume)")
    if not phone.still_online(link):
        link = phone.save(phone.reconnect(phone.settings()))
    if link["state"] != "online":
        raise ConfigError(f"the phone is not connected: {phone.SAYS[link['state']]}. {phone.FIX.get(link['state'], '')}"
                          .strip())
    return link["serial"]


def adb(*args: str, timeout: int = 30) -> subprocess.CompletedProcess:
    return phone.inside("adb", "-s", serial(), *args, timeout=timeout)


def shell(command: str, timeout: int = 30) -> str:
    result = adb("shell", command, timeout=timeout)
    if result.returncode == 124:
        raise ConfigError("the phone did not answer in time")
    return result.stdout


def raw(*args: str, timeout: int = 60) -> bytes:
    """Bytes from the phone, such as a screenshot."""
    command = ["docker", "exec", phone.CONTAINER, "adb", "-s", serial(), *args]
    try:
        return subprocess.run(command, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL).stdout
    except subprocess.TimeoutExpired:
        raise ConfigError("the phone did not answer in time") from None


def needs_operator(command: str) -> bool:
    return bool(NEEDS_OPERATOR.search(command))


def run_shell(command: str, approved: str | None) -> subprocess.CompletedProcess:
    if needs_operator(command) and not (approved or "").strip():
        raise ConfigError("this deletes something on the operator's phone or cuts it off from the link. Ask the "
                          "operator, then add --operator-approved \"<what they said>\"")
    if needs_operator(command):
        events.record_anywhere("manual", "phone", f"phone shell with approval: {command[:200]}", approved=approved)
    return adb("shell", command, timeout=120)


def locked() -> bool:
    output = shell("dumpsys window | grep -E 'mDreamingLockscreen|isKeyguardShowing|mShowingLockscreen'")
    return bool(re.search(r"(mDreamingLockscreen|isKeyguardShowing|mShowingLockscreen)=true", output))


# Apps --------------------------------------------------------------------------------------------------------

def store_apk(source: Path) -> Path:
    """A copy of the APK where the link's container can read it; the newest few are kept."""
    if not source.is_file() or source.is_symlink():
        raise ConfigError(f"{source} is not a regular file")
    with open(source, "rb") as handle:
        magic = handle.read(2)
    if source.stat().st_size > APK_LIMIT or magic != b"PK":
        raise ConfigError(f"{source} is not an APK (an APK is a zip file under 1 GiB)")
    apk_dir().mkdir(parents=True, exist_ok=True)
    target = apk_dir() / f"{int(time.time())}-{re.sub(r'[^A-Za-z0-9._-]', '_', source.name)}"
    if source.parent.resolve() == apk_dir().resolve():
        source.replace(target)  # a download of ours: move it, a large build is not worth two copies
    else:
        shutil.copyfile(source, target)
    for old in sorted(apk_dir().glob("*.apk"), key=lambda p: p.stat().st_mtime)[:-KEEP_APKS]:
        old.unlink()
    return target


def install_seconds(size: int) -> int:
    """Time for the file to reach the phone even at 100 KB/s, as through a slow relay, plus two minutes for the
    phone, which may ask the operator first."""
    return min(120 + size // (100 * 1024), 3600)


def install(source: Path, say=print) -> str:
    stored = store_apk(source)
    size = stored.stat().st_size
    if size > 20 * 1024 * 1024:
        say(f"  sending {size // (1024 * 1024)} MB to the phone; then it may ask on its screen to allow the install")
    result = adb("install", "-r", f"/apks/{stored.name}", timeout=install_seconds(size))
    said = (result.stdout + result.stderr).strip()
    if "Success" not in said:
        hint = ""
        if result.returncode == 124:
            hint = (" The file may still have been on its way (see steward phone status for a slow relay), or the "
                    "phone waited for a tap on its screen.")
        elif "INSTALL_FAILED_USER_RESTRICTED" in said:
            hint = (" The phone refused: on Xiaomi, switch on Developer options > Install via USB, and allow the "
                    "prompt on the screen.")
        elif "INSTALL_FAILED_UPDATE_INCOMPATIBLE" in said:
            hint = (" The installed copy is signed with another key; replacing it means uninstalling it first, which "
                    "deletes its data and needs the operator.")
        raise ConfigError(f"install failed: {said.splitlines()[-1] if said else 'no answer'}.{hint}")
    events.record_anywhere("manual", "phone", f"installed {source.name} on the phone")
    return stored.name


def check_package(name: str) -> str:
    if not re.fullmatch(r"[A-Za-z][\w]*(\.[A-Za-z_][\w]*)+", name):
        raise ConfigError(f"{name} is not an app id such as com.example.app")
    return name


def open_app(package: str) -> None:
    said = shell(f"monkey -p {check_package(package)} -c android.intent.category.LAUNCHER 1")
    if "No activities found" in said or "monkey aborted" in said.lower():
        raise ConfigError(f"{package} is not installed, or has nothing to open")


def close_app(package: str) -> None:
    shell(f"am force-stop {check_package(package)}")


def running(package: str) -> str:
    return shell(f"pidof {check_package(package)}").strip()


def logs(package: str | None, lines: int, crashes: bool, since: str | None = None) -> str:
    if crashes:
        return shell(f"logcat -d -b crash {'-T ' + shlex.quote(since) if since else f'-t {lines}'}", timeout=60)
    pid = running(package).split()[0] if package and running(package) else ""
    if package and not pid:
        raise ConfigError(f"{package} is not running; open it first, or read --crashes")
    return shell(f"logcat -d -t {lines}{f' --pid {pid}' if pid else ''}", timeout=60)


def device_time() -> str:
    """The phone's clock, in the form logcat -T takes."""
    return shell("date '+%Y-%m-%d %H:%M:%S.000'").strip()


# The screen --------------------------------------------------------------------------------------------------

def screenshot() -> Path:
    data = raw("exec-out", "screencap", "-p")
    if not data.startswith(b"\x89PNG"):
        raise ConfigError("the phone sent no picture" + (" (the screen is locked)" if locked() else ""))
    screen_dir().mkdir(mode=0o700, parents=True, exist_ok=True)
    for old in screen_dir().glob("*.png"):
        if time.time() - old.stat().st_mtime > SCREEN_DAYS * 86400:
            old.unlink()
    path = screen_dir() / f"{datetime.now().strftime('%Y%m%d-%H%M%S')}.png"
    path.write_bytes(data)
    path.chmod(0o600)
    return path


def parse_ui(xml: str) -> list[dict]:
    """The screen's elements that say something or can be tapped, with their centres."""
    start = xml.find("<?xml")
    end = xml.rfind("</hierarchy>")
    if start < 0 or end < 0:
        raise ConfigError("the phone gave no description of its screen")
    found = []
    for node in ElementTree.fromstring(xml[start:end + len("</hierarchy>")]).iter("node"):
        text, label = node.get("text", ""), node.get("content-desc", "")
        clickable = node.get("clickable") == "true" or node.get("long-clickable") == "true"
        box = re.findall(r"\d+", node.get("bounds", ""))
        if len(box) != 4 or not (text or label or clickable):
            continue
        x1, y1, x2, y2 = map(int, box)
        found.append({"text": text, "label": label, "id": node.get("resource-id", "").split("/")[-1],
                      "x": (x1 + x2) // 2, "y": (y1 + y2) // 2, "tap": clickable,
                      "edit": node.get("class", "").endswith("EditText"), "on": node.get("checked") == "true"})
    return found


def ui() -> list[dict]:
    output = shell("uiautomator dump /dev/tty", timeout=60)
    if "<hierarchy" not in output:
        output = shell("uiautomator dump /data/local/tmp/steward-ui.xml >/dev/null && cat /data/local/tmp/steward-ui.xml "
                       "&& rm -f /data/local/tmp/steward-ui.xml", timeout=60)
    return parse_ui(output)


def find(elements: list[dict], words: str) -> dict:
    wanted = words.strip().lower()
    for match in (lambda e: wanted in (e["text"].lower(), e["label"].lower()),
                  lambda e: wanted in e["text"].lower() or wanted in e["label"].lower(), lambda e: wanted == e["id"].lower()):
        hits = [e for e in elements if match(e)]
        if hits:
            return next((e for e in hits if e["tap"]), hits[0])
    raise ConfigError(f"nothing on the screen says '{words}'; run steward phone ui to see what is there")


def tap(x: int, y: int) -> None:
    shell(f"input tap {int(x)} {int(y)}")


def swipe(x1: int, y1: int, x2: int, y2: int, ms: int) -> None:
    shell(f"input swipe {int(x1)} {int(y1)} {int(x2)} {int(y2)} {int(ms)}")


def type_text(text: str) -> None:
    """input text cannot take spaces; %s stands for one (so the two characters %s cannot be typed as such)."""
    if not text or any(ord(c) > 126 or ord(c) < 32 for c in text):
        raise ConfigError("type takes plain keyboard characters (no emoji or line breaks); use key enter for a new line")
    for part in re.findall(r".{1,80}", text):
        shell("input text " + shlex.quote(part.replace(" ", "%s")))


def key(name: str) -> None:
    if name not in KEYS:
        raise ConfigError(f"keys: {', '.join(KEYS)}")
    shell(f"input keyevent {KEYS[name]}")


# Builds from Expo (EAS) --------------------------------------------------------------------------------------

def project(folder: Path) -> dict:
    """The Expo project id and Android app id of an app folder, from app.json or app.config.*."""
    for name in ("app.json", "app.config.ts", "app.config.js", "app.config.json"):
        path = folder / name
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        if name.endswith(".json"):
            expo = json.loads(text).get("expo", json.loads(text))
            found = {"project": ((expo.get("extra") or {}).get("eas") or {}).get("projectId"),
                     "package": (expo.get("android") or {}).get("package")}
        else:
            ids = re.search(r"projectId\s*:[^\n]*?['\"]([0-9a-f]{8}-[0-9a-f-]{27})['\"]", text)
            package = re.search(r"\bpackage\s*:\s*['\"]([\w.]+)['\"]", text)  # iOS says bundleIdentifier
            found = {"project": ids and ids.group(1), "package": package and package.group(1)}
        if found["project"] and found["package"]:
            return found
    raise ConfigError(f"{folder} has no Expo project id and Android package in app.json or app.config.*")


def expo(query: str, variables: dict) -> dict:
    token_file = paths.secrets_root() / EXPO_TOKEN
    try:
        token = token_file.read_text(encoding="utf-8").strip()
    except OSError:
        raise ConfigError(f"no Expo token: add one with steward secret add {EXPO_TOKEN} --kind file ...") from None
    request = urllib.request.Request(EXPO_API, json.dumps({"query": query, "variables": variables}).encode(),
                                     {"Content-Type": "application/json", "Authorization": f"Bearer {token}", **CLIENT})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            data = json.load(response)
    except (urllib.error.URLError, ValueError, TimeoutError) as error:
        raise ConfigError(f"Expo did not answer: {getattr(error, 'code', '')} {getattr(error, 'reason', error)}") from None
    if data.get("errors"):
        raise ConfigError("Expo: " + "; ".join(e.get("message", "")[:200] for e in data["errors"]))
    return data["data"]


BUILDS = """query($id: String!, $limit: Int!) { app { byId(appId: $id) { builds(offset: 0, limit: $limit,
  filter: {platform: ANDROID}) { id status buildProfile appVersion appBuildVersion createdAt completedAt gitCommitHash
  artifacts { buildUrl } } } } }"""


def builds(project_id: str, limit: int = 10) -> list[dict]:
    return expo(BUILDS, {"id": project_id, "limit": limit})["app"]["byId"]["builds"]


def choose(found: list[dict], build_id: str | None, wait: bool) -> dict:
    """The build to install: the one named, the newest one still running when waiting, or the newest finished APK."""
    if build_id:
        match = [b for b in found if b["id"].startswith(build_id)]
        if not match:
            raise ConfigError(f"no Android build {build_id} among the latest {len(found)}")
        return match[0]
    if wait and found and found[0]["status"] not in FINAL:
        return found[0]
    done = [b for b in found if b["status"] == "FINISHED" and ((b.get("artifacts") or {}).get("buildUrl") or "")
            .endswith(".apk")]
    if not done:
        raise ConfigError("no finished Android build that installs (an .apk) among the latest; build one with the "
                          "preview profile")
    return done[0]


def wait_for(project_id: str, build: dict, minutes: int, say=print) -> dict:
    deadline, seen = time.time() + minutes * 60, None
    while build["status"] not in FINAL:
        if build["status"] != seen:
            say(f"  build {build['id'][:8]}: {build['status'].lower().replace('_', ' ')}")
            seen = build["status"]
        if time.time() > deadline:
            raise ConfigError(f"build {build['id'][:8]} was not finished after {minutes} minutes")
        time.sleep(30)
        build = next(b for b in builds(project_id, 10) if b["id"] == build["id"])
    if build["status"] != "FINISHED":
        raise ConfigError(f"build {build['id'][:8]} {build['status'].lower()}: see it on expo.dev")
    return build


def download(build: dict) -> Path:
    url = (build.get("artifacts") or {}).get("buildUrl") or ""
    if not url.startswith("https://") or not url.endswith(".apk"):
        raise ConfigError(f"build {build['id'][:8]} has no APK to install (an .aab is for the store only)")
    apk_dir().mkdir(parents=True, exist_ok=True)
    target = apk_dir() / f"expo-{build['id'][:8]}.apk.part"
    with urllib.request.urlopen(urllib.request.Request(url, headers=CLIENT), timeout=600) as response, \
            open(target, "wb") as out:
        while chunk := response.read(1 << 20):
            out.write(chunk)
            if out.tell() > APK_LIMIT:
                raise ConfigError("the download is larger than 1 GiB")
    final = target.with_suffix("")
    target.replace(final)
    return final


def try_build(package: str, seconds: int = 20) -> dict:
    """Open the app, wait, then report whether it still runs, what crashed, and how the screen looks."""
    since = device_time()
    close_app(package)
    open_app(package)
    time.sleep(seconds)
    alive = bool(running(package))
    crashes = shell(f"logcat -d -b crash -T {shlex.quote(since)}", timeout=60)
    ours = [l for l in crashes.splitlines() if package in l or "FATAL" in l]
    result = {"running": alive, "crash": "\n".join(crashes.splitlines()[:40]) if ours else ""}
    try:
        result["screenshot"] = str(screenshot())
    except ConfigError as error:
        result["screenshot"] = f"none: {error}"
    return result
