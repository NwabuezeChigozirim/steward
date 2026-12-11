"""Steward file server (D105). Standard library only; runs as the container steward-files.

/s/<token>      public shares download at once; code shares ask for the code first
/me/            the owner's list of every active share (routed through the login gate)
/me/<id>        the owner downloads any active share
/healthz        health check

It only reads /data/shares.json and /data/files, and appends to /data/downloads. Settings come from the
environment: OWNER (the gate user allowed on /me), KEY_FILE (secret for signing code cookies).
"""

import hashlib
import hmac
import html
import json
import mimetypes
import os
import re
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote

DATA = Path(os.environ.get("DATA", "/data"))
OWNER = os.environ.get("OWNER", "operator")
HOST = os.environ.get("HOST", "")
KEY = Path(os.environ.get("KEY_FILE", "/secrets/file-share-cookie-key")).read_bytes().strip() \
    if Path(os.environ.get("KEY_FILE", "/secrets/file-share-cookie-key")).is_file() else os.urandom(32)
ATTEMPTS, WINDOW, COOKIE_SECONDS = 5, 15 * 60, 3600
TOKEN = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
ID = re.compile(r"^[a-f0-9]{8}$")
mimetypes.add_type("application/vnd.android.package-archive", ".apk")
_failures: dict[tuple[str, str], list[float]] = {}
_lock = threading.Lock()
_cache: dict = {"mtime": None, "records": []}

PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex">
<title>{title}</title><style>
body{{font:16px/1.5 system-ui,sans-serif;max-width:36rem;margin:12vh auto;padding:0 1.25rem;color:#1f2328}}
h1{{font-size:1.25rem;margin:0 0 .25rem;word-break:break-all}} p.meta{{color:#59636e;margin:0 0 1.5rem}}
input{{font:inherit;font-size:1.25rem;letter-spacing:.15em;padding:.5rem .75rem;width:10rem;text-transform:uppercase}}
button,a.button{{font:inherit;padding:.55rem 1.1rem;border:0;border-radius:6px;background:#1f6feb;color:#fff;
text-decoration:none;cursor:pointer}} .error{{color:#cf222e}} table{{border-collapse:collapse;width:100%}}
td{{padding:.4rem .5rem;border-bottom:1px solid #d1d9e0;vertical-align:top}} td.n{{word-break:break-all}}
@media (prefers-color-scheme:dark){{body{{background:#0d1117;color:#e6edf3}}p.meta{{color:#9198a1}}
td{{border-color:#3d444d}}}}
</style></head><body>{body}</body></html>"""


def now() -> datetime:
    return datetime.now(timezone.utc)


def records() -> list[dict]:
    path = DATA / "shares.json"
    try:
        mtime = path.stat().st_mtime_ns
    except FileNotFoundError:
        return []
    with _lock:
        if _cache["mtime"] != mtime:
            try:
                _cache["records"] = json.loads(path.read_text())
                _cache["mtime"] = mtime
            except ValueError:
                pass
        return list(_cache["records"])


def active(record: dict) -> bool:
    if record.get("revoked"):
        return False
    expires = record.get("expires")
    return not expires or datetime.strptime(expires, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) > now()


def size_text(size: int) -> str:
    for unit in ("bytes", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "bytes" else f"{size:.1f} {unit}"
        size /= 1024
    return ""


def check_code(code: str, stored: str) -> bool:
    try:
        _, n, r, p, salt, digest = stored.split("$")
        normal = re.sub(r"[^A-Z0-9]", "", code.upper()).encode()
        got = hashlib.scrypt(normal, salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p), dklen=len(digest) // 2)
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(got.hex(), digest)


def sign(share_id: str, token: str, until: int) -> str:
    mac = hmac.new(KEY, f"{share_id}|{token}|{until}".encode(), hashlib.sha256).hexdigest()
    return f"{until}.{mac}"


def cookie_ok(value: str, share_id: str, token: str) -> bool:
    until, _, mac = value.partition(".")
    if not until.isdigit() or int(until) < time.time():
        return False
    return hmac.compare_digest(sign(share_id, token, int(until)), value)


def limited(address: str, share_id: str) -> bool:
    """5 wrong codes per address per share, and 50 per share from everyone, in 15 minutes."""
    cutoff = time.time() - WINDOW
    with _lock:
        for key in ((address, share_id), ("*", share_id)):
            _failures[key] = [t for t in _failures.get(key, []) if t > cutoff]
        return len(_failures[(address, share_id)]) >= ATTEMPTS or len(_failures[("*", share_id)]) >= ATTEMPTS * 10


def failed(address: str, share_id: str) -> None:
    with _lock:
        for key in ((address, share_id), ("*", share_id)):
            _failures.setdefault(key, []).append(time.time())


class Handler(BaseHTTPRequestHandler):
    server_version = "steward-files"
    sys_version = ""

    def log_message(self, *args):  # the download log below is the record; no per-request noise
        pass

    def address(self) -> str:
        # Traefik appends the real client address last; anything before it came from the client and can be forged.
        forwarded = self.headers.get("X-Forwarded-For", "")
        return (forwarded.split(",")[-1].strip() if forwarded else self.client_address[0])[:64]

    def record(self, share_id: str, result: str) -> None:
        folder = DATA / "downloads"
        folder.mkdir(exist_ok=True)
        line = json.dumps({"at": now().strftime("%Y-%m-%dT%H:%M:%SZ"), "ip": self.address(), "id": share_id,
                           "result": result, "agent": self.headers.get("User-Agent", "")[:120]})
        with open(folder / f"{now():%Y-%m-%d}.jsonl", "a") as handle:
            handle.write(line + "\n")

    def page(self, status: int, title: str, body: str, headers: dict | None = None) -> None:
        data = PAGE.format(title=html.escape(title), body=body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def gone(self) -> None:
        self.page(410, "Link no longer available", "<h1>This link is no longer available</h1>"
                  "<p class=meta>It has expired or was withdrawn. Ask the person who sent it for a new one.</p>")

    def missing(self) -> None:
        self.page(404, "Not found", "<h1>Not found</h1>")

    def send_file(self, record: dict) -> None:
        path = DATA / "files" / record["id"] / record["name"]
        if not path.is_file():
            self.record(record["id"], "missing")
            return self.missing()
        kind = mimetypes.guess_type(record["name"])[0] or "application/octet-stream"
        ascii_name = re.sub(r'[^A-Za-z0-9._ -]', "_", record["name"])
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(path.stat().st_size))
        self.send_header("Content-Disposition", f"attachment; filename=\"{ascii_name}\"; "
                                                f"filename*=UTF-8''{quote(record['name'])}")
        self.send_header("Cache-Control", "private, no-store")
        self.send_header("X-Robots-Tag", "noindex")
        self.end_headers()
        if self.command == "HEAD":
            return
        try:
            with open(path, "rb") as handle:
                while chunk := handle.read(1 << 16):
                    self.wfile.write(chunk)
            self.record(record["id"], "sent")
        except (BrokenPipeError, ConnectionResetError):
            self.record(record["id"], "interrupted")

    def code_form(self, record: dict, error: str = "", status: int = 200) -> None:
        body = (f"<h1>{html.escape(record['name'])}</h1><p class=meta>{size_text(record['size'])} · enter the code "
                "you were given to download</p>"
                + (f"<p class=error>{html.escape(error)}</p>" if error else "")
                + "<form method=post><input name=code autocomplete=off autofocus required maxlength=12 "
                "placeholder=XXXX-XXXX> <button>Download</button></form>")
        self.page(status, record["name"], body)

    def by_token(self, token: str) -> dict | None:
        if not TOKEN.match(token):
            return None
        return next((r for r in records() if r.get("token") == token and r.get("mode") in ("public", "code")), None)

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/healthz":
            return self.page(200, "ok", "ok")
        if path == "/":
            return self.page(200, "Files", "<h1>Files</h1><p class=meta>Open the link you were sent.</p>")
        if path.startswith("/s/"):
            record = self.by_token(path[3:].strip("/"))
            if not record:
                return self.missing()
            if not active(record):
                return self.gone()
            if record["mode"] == "public":
                return self.send_file(record)
            cookie = re.search(rf"(?:^|;\s*)fs_{record['id']}=([0-9]+\.[0-9a-f]+)", self.headers.get("Cookie", ""))
            if cookie and cookie_ok(cookie.group(1), record["id"], record["token"]):
                return self.send_file(record)
            return self.code_form(record)
        if path == "/me" or path.startswith("/me/"):
            return self.owner(path)
        return self.missing()

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        record = self.by_token(path[3:].strip("/")) if path.startswith("/s/") else None
        if not record or record["mode"] != "code":
            return self.missing()
        if not active(record):
            return self.gone()
        if limited(self.address(), record["id"]):
            self.record(record["id"], "rate-limited")
            return self.code_form(record, "Too many wrong codes. Try again in 15 minutes.", 429)
        length = min(int(self.headers.get("Content-Length") or 0), 256)
        code = parse_qs(self.rfile.read(length).decode(errors="replace")).get("code", [""])[0]
        if not check_code(code, record.get("code_hash") or ""):
            failed(self.address(), record["id"])
            self.record(record["id"], "wrong-code")
            return self.code_form(record, "That code is not right.", 403)
        until = int(time.time()) + COOKIE_SECONDS
        cookie = (f"fs_{record['id']}={sign(record['id'], record['token'], until)}; Max-Age={COOKIE_SECONDS}; "
                  f"Path=/s/{record['token']}; HttpOnly; Secure; SameSite=Lax")
        self.send_response(303)
        self.send_header("Location", f"/s/{record['token']}")
        self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def owner(self, path: str) -> None:
        # The /me router runs through the login gate, which sets Remote-User; anything else is refused.
        # Only through the gated router: the configured host over https. Any other way in (an automatic domain,
        # plain http) is refused even with a Remote-User header, because only the gate may set that header.
        via_gate = (not HOST or (self.headers.get("X-Forwarded-Host", "").split(":")[0] == HOST
                                 and self.headers.get("X-Forwarded-Proto") == "https"))
        if not via_gate or self.headers.get("Remote-User") != OWNER:
            return self.page(401, "Sign in", "<h1>Sign in required</h1>")
        rest = path[len("/me"):].strip("/")
        live = [r for r in records() if active(r)]
        if rest:
            record = next((r for r in live if r.get("id") == rest), None) if ID.match(rest) else None
            return self.send_file(record) if record else self.missing()
        rows = "".join(
            f"<tr><td class=n><a href=\"/me/{r['id']}\">{html.escape(r['name'])}</a><br><small>"
            f"{html.escape(r.get('why', ''))}</small></td><td>{r['mode']}</td><td>{size_text(r['size'])}</td>"
            f"<td>{html.escape((r.get('expires') or 'never')[:10])}</td></tr>" for r in live)
        self.page(200, "Your files", "<h1>Your files</h1><p class=meta>Every active share, any mode.</p>"
                  f"<table>{rows or '<tr><td>Nothing shared.</td></tr>'}</table>")


if __name__ == "__main__":
    ThreadingHTTPServer.daemon_threads = True
    ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", "8080"))), Handler).serve_forever()
