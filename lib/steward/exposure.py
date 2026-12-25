"""Exposure (D58-D61): what is reachable from outside, and whether the live routes match it.

config/exposure.json:

    {"public": [{"proto": "tcp", "port": 443, "why": "...", "until": null}],
     "hosts": [{"host": "app.example.com", "class": "private", "why": "...", "owner": "...", "until": null,
                "open_paths": [{"path": "/api", "why": "token-protected API"}],
                "private_paths": ["/admin"], "headers": true}],
     "gate_middleware": "steward-gate", "gate_paths": [],
     "gate_login_host": "auth.example.com",
     "tailnet_middleware": "steward-tailnet", "headers_middleware": "steward-headers"}

Classes: public (anyone), private (behind the login gate), tailnet (Tailscale addresses only).
"""

import json
import re
import ssl
import subprocess
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import date
import os
from pathlib import Path

from steward import miniyaml, paths, todos
from steward.config import ConfigError, read_optional

CLASSES = ("public", "private", "tailnet")
TOP_KEYS = {"public", "hosts", "gate_middleware", "gate_paths", "gate_login_host", "tailnet_middleware",
            "headers_middleware"}
HOST_KEYS = {"host", "class", "why", "owner", "until", "open_paths", "private_paths", "headers"}
AUTO_HOST = re.compile(r"^[a-z0-9]{20,}\.|\.sslip\.io$|\.nip\.io$")


def _date_or_none(value, where: str):
    if value is None:
        return None
    try:
        return todos.parse_date(value)
    except (todos.TodoError, TypeError) as error:
        raise ConfigError(f"{where}: until must be a date YYYY-MM-DD or null") from error


def _text(value, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{where} must be non-empty text")
    return value


def load() -> dict:
    path = paths.config_file("exposure")
    data = read_optional(path, TOP_KEYS)
    ports = []
    for number, item in enumerate(data.get("public", []) if isinstance(data.get("public", []), list) else [None], 1):
        where = f"{path}: public entry {number}"
        if not isinstance(item, dict) or not {"proto", "port", "why"} <= set(item) <= {"proto", "port", "why", "until"}:
            raise ConfigError(f"{where} must have proto, port, why and optionally until")
        if item["proto"] not in ("tcp", "udp") or not isinstance(item["port"], int) or isinstance(item["port"], bool) \
                or not 1 <= item["port"] <= 65535:
            raise ConfigError(f"{where}: proto must be tcp or udp and port a number from 1 to 65535")
        ports.append({"proto": item["proto"], "port": item["port"], "why": _text(item["why"], f"{where}: why"),
                      "until": _date_or_none(item.get("until"), where)})
    hosts = []
    raw_hosts = data.get("hosts", [])
    if not isinstance(raw_hosts, list):
        raise ConfigError(f"{path}: hosts must be a list")
    for number, item in enumerate(raw_hosts, 1):
        where = f"{path}: host entry {number}"
        if not isinstance(item, dict) or not {"host", "class", "why", "owner"} <= set(item) or set(item) - HOST_KEYS:
            raise ConfigError(f"{where} must have host, class, why, owner and only {', '.join(sorted(HOST_KEYS))}")
        if item["class"] not in CLASSES:
            raise ConfigError(f"{where}: class must be one of {', '.join(CLASSES)}")
        open_paths = item.get("open_paths", [])
        if not isinstance(open_paths, list) or not all(
                isinstance(p, dict) and set(p) == {"path", "why"} and str(p["path"]).startswith("/") for p in open_paths):
            raise ConfigError(f"{where}: open_paths must be a list of {{path, why}} with paths starting with /")
        private_paths = item.get("private_paths", [])
        if not isinstance(private_paths, list) or not all(isinstance(p, str) and p.startswith("/") for p in private_paths):
            raise ConfigError(f"{where}: private_paths must be a list of paths starting with /")
        if item["class"] != "private" and open_paths:
            raise ConfigError(f"{where}: open_paths only applies to private hosts")
        if item["class"] != "public" and private_paths:
            raise ConfigError(f"{where}: private_paths only applies to public hosts")
        if not isinstance(item.get("headers", True), bool):
            raise ConfigError(f"{where}: headers must be true or false")
        hosts.append({"host": _text(item["host"], f"{where}: host").lower(), "class": item["class"],
                      "why": _text(item["why"], f"{where}: why"), "owner": _text(item["owner"], f"{where}: owner"),
                      "until": _date_or_none(item.get("until"), where), "open_paths": open_paths,
                      "private_paths": private_paths, "headers": item.get("headers", True)})
    if "artifact-delivery" in paths.enabled_capabilities():
        from steward import artifacts
        for host, share_path, why in artifacts.active_share_paths():
            for entry in hosts:
                if entry["host"] == host and entry["class"] == "private":
                    entry["open_paths"] = [*entry["open_paths"], {"path": share_path.rstrip("/"), "why": why}]
    names = [h["host"] for h in hosts]
    duplicates = sorted({n for n in names if names.count(n) > 1})
    if duplicates:
        raise ConfigError(f"{path}: hosts declared twice: {', '.join(duplicates)}")
    return {"ports": ports, "hosts": hosts,
            "gate": data.get("gate_middleware", "steward-gate"),
            "gate_paths": data.get("gate_paths", []),
            "gate_login_host": data.get("gate_login_host"),
            "tailnet": data.get("tailnet_middleware", "steward-tailnet"),
            "headers": data.get("headers_middleware", "steward-headers")}


@dataclass
class Route:
    name: str
    source: str
    hosts: list[str]
    paths: list[str]
    entrypoints: list[str]
    middlewares: list[str]
    priority: int
    service: str = ""

    def has(self, middleware: str) -> bool:
        return any(m.split("@")[0] == middleware for m in self.middlewares)

    @property
    def https(self) -> bool:
        return not self.entrypoints or any(e in ("https", "websecure") for e in self.entrypoints)

    @property
    def redirect_only(self) -> bool:
        return not self.https and any("redirect" in m for m in self.middlewares)


def _route(name: str, source: str, rule: str, entrypoints, middlewares, priority, service: str = "") -> Route:
    hosts = [h.lower() for h in re.findall(r"Host\(`([^`]+)`\)", rule)]
    route_paths = re.findall(r"PathPrefix\(`([^`]+)`\)", rule) + re.findall(r"Path\(`([^`]+)`\)", rule)
    if isinstance(entrypoints, str):
        entrypoints = [e.strip() for e in entrypoints.split(",") if e.strip()]
    if isinstance(middlewares, str):
        middlewares = [m.strip() for m in middlewares.split(",") if m.strip()]
    try:
        priority = int(priority) if priority not in (None, "") else len(rule)
    except ValueError:
        priority = len(rule)
    return Route(name, source, hosts, route_paths, list(entrypoints or []), list(middlewares or []), priority,
                 str(service or ""))


def traefik_dynamic_dir() -> Path:
    return Path(os.environ.get("STEWARD_TRAEFIK_DYNAMIC", "/data/coolify/proxy/dynamic"))


def routes_from_files(directory: Path) -> tuple[list[Route], list[str]]:
    found, problems = [], []
    for path in sorted(directory.glob("*.y*ml")):
        try:
            data = miniyaml.loads(path.read_text(encoding="utf-8")) or {}
        except (miniyaml.YamlError, OSError) as error:
            problems.append(f"{path}: {error}")
            continue
        routers = ((data.get("http") or {}).get("routers") or {}) if isinstance(data, dict) else {}
        for name, router in routers.items():
            if isinstance(router, dict) and router.get("rule"):
                found.append(_route(name, f"file:{path.name}", str(router["rule"]), router.get("entryPoints"),
                                    router.get("middlewares"), router.get("priority"), router.get("service")))
    return found, problems


def routes_from_labels(labels_by_container: dict[str, dict]) -> list[Route]:
    found = []
    for container, labels in labels_by_container.items():
        if (labels or {}).get("traefik.enable") != "true":
            continue
        routers: dict[str, dict] = {}
        for key, value in labels.items():
            match = re.match(r"^traefik\.http\.routers\.([^.]+)\.(rule|entrypoints|middlewares|priority|service)$", key, re.I)
            if match:
                routers.setdefault(match.group(1), {})[match.group(2).lower()] = value
        for name, router in routers.items():
            if router.get("rule"):
                found.append(_route(name, f"container:{container}", router["rule"], router.get("entrypoints"),
                                    router.get("middlewares"), router.get("priority"), router.get("service")))
    return found


def live_routes() -> tuple[list[Route], list[str]]:
    ids = subprocess.run(["docker", "ps", "-q"], capture_output=True, text=True).stdout.split()
    labels = {}
    if ids:
        output = subprocess.run(["docker", "inspect", "--format", "{{json .Name}}|{{json .Config.Labels}}", *ids],
                                capture_output=True, text=True).stdout
        for line in output.splitlines():
            name, _, value = line.partition("|")
            labels[json.loads(name).lstrip("/")] = json.loads(value) or {}
    file_routes, problems = routes_from_files(traefik_dynamic_dir())
    return routes_from_labels(labels) + file_routes, problems


def _covers(outer: list[str], inner: list[str]) -> bool:
    """Whether a router for the outer paths catches every inner path. A router without paths catches everything."""
    if not outer:
        return True
    if not inner:
        return False
    return all(any(i.startswith(o.rstrip("/")) for o in outer) for i in inner)


def evaluate(config: dict, routes: list[Route], today: date) -> list[tuple[str, str, str]]:
    """(subject, problem, fix) for every way the live routes differ from the declarations."""
    problems = []
    declared = {h["host"]: h for h in config["hosts"]}
    routed: dict[str, list[Route]] = {}
    for route in routes:
        for host in route.hosts:
            routed.setdefault(host, []).append(route)
    for host, host_routes in sorted(routed.items()):
        if host not in declared:
            hint = " It looks like an automatically generated hostname." if AUTO_HOST.search(host) else ""
            problems.append((host, f"is routed but not declared in exposure.json.{hint}",
                             "Declare it with its class (private by default), or remove the route"))
    for host, entry in sorted(declared.items()):
        host_routes = [r for r in routed.get(host, []) if r.https and not r.redirect_only]
        if not routed.get(host):
            problems.append((host, "is declared but nothing routes to it", "Remove it from exposure.json"))
            continue
        if entry["until"] and entry["until"] < today:
            problems.append((host, f"its {entry['class']} exposure expired on {entry['until'].isoformat()}",
                             "Close it, or renew it with a new until date and a reason"))
        if entry["class"] == "private":
            allowed = [p["path"] for p in entry["open_paths"]] + list(config["gate_paths"])
            for route in host_routes:
                if route.has(config["gate"]):
                    continue
                if allowed and route.paths and _covers(allowed, route.paths):
                    continue
                shadowed = any(g.has(config["gate"]) and g.priority > route.priority and _covers(g.paths, route.paths)
                               for g in host_routes)
                if not shadowed:
                    problems.append((host, f"router {route.name} ({route.source}) serves "
                                     f"{', '.join(route.paths) or 'every path'} without the login gate",
                                     f"Add the {config['gate']} middleware, or declare the path in open_paths with a reason"))
        elif entry["class"] == "tailnet":
            for route in host_routes:
                if not route.has(config["tailnet"]):
                    problems.append((host, f"router {route.name} is not limited to Tailscale addresses",
                                     f"Add the {config['tailnet']} middleware"))
        else:
            for private_path in entry["private_paths"]:
                gated = [r for r in host_routes if r.has(config["gate"]) and r.paths and _covers(r.paths, [private_path])]
                if not gated:
                    problems.append((host, f"{private_path} is meant to be behind the login gate but no gated router "
                                     "covers it", f"Add a router for {private_path} with the {config['gate']} middleware "
                                     "and a higher priority"))
            if entry["headers"]:
                for route in host_routes:
                    if not route.has(config["headers"]) and not route.has(config["gate"]):
                        problems.append((host, f"router {route.name} does not add the security headers",
                                         f"Add the {config['headers']} middleware, or set headers to false with a reason "
                                         "in why"))
    for port in config["ports"]:
        if port["until"] and port["until"] < today:
            problems.append((f"{port['proto']} {port['port']}", f"its public exposure expired on {port['until']}",
                             "Close the port, or renew it with a new until date"))
    return problems


def render_middlewares() -> str:
    """The middlewares Steward owns in Traefik's dynamic directory (steward.yaml)."""
    return ("# Steward exposure middlewares (D60, D61). Generated by steward exposure middlewares; do not edit.\n"
            "http:\n  middlewares:\n"
            "    steward-headers:\n      headers:\n        stsSeconds: 31536000\n        frameDeny: true\n"
            "        contentTypeNosniff: true\n        referrerPolicy: strict-origin-when-cross-origin\n"
            "    steward-tailnet:\n      ipAllowList:\n        sourceRange:\n          - 100.64.0.0/10\n"
            "          - fd7a:115c:a1e0::/48\n          - 127.0.0.1/32\n")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def probe(url: str, headers: dict | None = None, timeout: int = 10) -> tuple[int | None, str, str]:
    """Request a URL from this machine, as an outsider: no cookies, no redirects followed.
    Returns (status, location, error)."""
    opener = urllib.request.build_opener(_NoRedirect, urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    request = urllib.request.Request(url, headers={"User-Agent": "steward-exposure-check", **(headers or {})})
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status, response.headers.get("Location", ""), ""
    except urllib.error.HTTPError as error:
        return error.code, error.headers.get("Location", ""), ""
    except (urllib.error.URLError, OSError) as error:
        return None, "", str(getattr(error, "reason", error))


def outside_problems(config: dict) -> list[tuple[str, str, str]]:
    problems = []
    for entry in config["hosts"]:
        url = f"https://{entry['host']}/"
        status, location, error = probe(url)
        if entry["class"] == "public":
            if status is None:
                problems.append((entry["host"], f"does not answer over HTTPS: {error}",
                                 "Check the app, its route and its certificate"))
            elif status >= 500:
                problems.append((entry["host"], f"answers {status}", "Check the app's health"))
        if entry["class"] in ("private", "tailnet"):
            status, location, error = probe(f"http://{entry['host']}/")
            if status is not None and status < 300:
                problems.append((entry["host"], f"answered {status} over plain HTTP instead of redirecting",
                                 "Make the HTTP route redirect to HTTPS"))
        if entry["class"] == "private":
            for label, extra in (("", {}), (" with a forged identity header", {"Remote-User": "operator", "Remote-Groups": "owners"})):
                status, location, error = probe(url, extra)
                gated = status in (301, 302, 303, 307, 401, 403) and (
                    status in (401, 403) or not config["gate_login_host"] or config["gate_login_host"] in location)
                if not gated:
                    problems.append((entry["host"], f"answered {status or error}{label} instead of sending visitors "
                                     "to the login gate", "Restore the gate middleware on every route for this host"))
                    break
        elif entry["class"] == "tailnet":
            status, location, error = probe(url)
            if status is not None and status < 400:
                problems.append((entry["host"], f"answered {status} from a public address but is tailnet-only",
                                 f"Add the {config['tailnet']} middleware"))
    return problems
