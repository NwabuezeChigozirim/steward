"""The hosting platform (D70-D73, D102): Coolify (workloads), Traefik (web entry point), Authentik (login gate).

config/platform.json:

    {"coolify_api": "http://127.0.0.1:8000/api/v1", "coolify_token": "coolify-api.token",
     "coolify_mcp_url": "http://127.0.0.1:8000/mcp",
     "coolify_container": "coolify", "coolify_db": "coolify-db", "proxy_container": "coolify-proxy",
     "proxy_compose": "/data/coolify/proxy/docker-compose.yml",
     "authentik_server": "authentik-server-...", "authentik_db": "postgresql-...",
     "pins": {"coolify": "4.7.6", "traefik": "v3.6", "authentik": "2025.10.3"},
     "gate_users": ["operator"],
     "coolify_allowed_ips": ["127.0.0.1", "::1", "100.64.0.0/10", "fd7a:115c:a1e0::/48"],
     "docker_note": null, "coolify_install_verified": null, "project_zone": "apps.example.com"}

coolify_token names a file in the secrets home. API responses are reduced to SAFE_FIELDS before anything
else sees them, because Coolify's records carry webhook secrets and passwords.

project_zone is optional and personal: it lives only in the machine repository. When it is set, a new
project app is one short name under that zone. The wildcard is already in DNS. Leave it unset when the
machine has no such zone.
"""

import json
import re
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

from steward import agents, paths
from steward.config import ConfigError, read_optional

KEYS = {"coolify_api", "coolify_token", "coolify_mcp_url", "coolify_container", "coolify_db", "proxy_container",
        "proxy_compose", "authentik_server", "authentik_db", "pins", "gate_users", "coolify_allowed_ips",
        "docker_note", "coolify_install_verified", "project_zone"}
# Localhost and the Tailscale CGNAT ranges. An empty Coolify allowlist means anywhere, which is not this list.
DEFAULT_ALLOWED_IPS = ["127.0.0.1", "::1", "100.64.0.0/10", "fd7a:115c:a1e0::/48"]
LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
SAFE_FIELDS = ("uuid", "name", "fqdn", "docker_registry_image_name", "docker_registry_image_tag", "status",
               "limits_cpus", "limits_memory", "ports_exposes", "ports_mappings", "health_check_enabled",
               "deployment_uuid", "resource_uuid", "message", "environment_id")
COMPONENTS = ("coolify", "traefik", "authentik")


def settings() -> dict:
    path = paths.config_file("platform")
    data = read_optional(path, KEYS)
    defaults = {"coolify_api": "http://127.0.0.1:8000/api/v1", "coolify_token": "coolify-api.token",
                "coolify_mcp_url": "", "coolify_container": "coolify", "coolify_db": "coolify-db",
                "proxy_container": "coolify-proxy", "proxy_compose": "/data/coolify/proxy/docker-compose.yml",
                "authentik_server": None, "authentik_db": None, "pins": {}, "gate_users": [],
                "coolify_allowed_ips": list(DEFAULT_ALLOWED_IPS), "docker_note": None,
                "coolify_install_verified": None, "project_zone": None}
    data = {**defaults, **data}
    if not isinstance(data["pins"], dict) or set(data["pins"]) - set(COMPONENTS) or not all(
            isinstance(v, str) and v for v in data["pins"].values()):
        raise ConfigError(f"{path}: pins maps {', '.join(COMPONENTS)} to versions")
    if not isinstance(data["gate_users"], list) or not all(isinstance(u, str) for u in data["gate_users"]):
        raise ConfigError(f"{path}: gate_users must be a list of user names")
    if "/" in data["coolify_token"]:
        raise ConfigError(f"{path}: coolify_token is a file name in the secrets home")
    if data["coolify_mcp_url"] and not agents.valid_http_mcp_url(data["coolify_mcp_url"]):
        raise ConfigError(f"{path}: coolify_mcp_url must be https://<host>/mcp or http://loopback/mcp")
    ips = data["coolify_allowed_ips"]
    if not isinstance(ips, list) or not ips or not all(isinstance(item, str) and item.strip() for item in ips):
        raise ConfigError(f"{path}: coolify_allowed_ips must be a list of addresses or CIDRs")
    for key in ("docker_note", "coolify_install_verified"):
        if data[key] is not None and (not isinstance(data[key], str) or not data[key].strip()):
            raise ConfigError(f"{path}: {key} must be text or null")
    if data["project_zone"] is not None:
        data["project_zone"] = hostname(data["project_zone"], f"{path}: project_zone")
        if "." not in data["project_zone"]:
            raise ConfigError(f"{path}: project_zone must be a domain of at least two labels, such as apps.example.com")
    return data


def hostname(value, where: str) -> str:
    """A DNS hostname: lowercase, no scheme, port, path, or wildcard."""
    if not isinstance(value, str):
        raise ConfigError(f"{where} must be a hostname")
    name = value.strip().lower().rstrip(".")
    labels = name.split(".") if name else []
    if not labels or any(not LABEL.match(label) for label in labels):
        raise ConfigError(f"{where} must be a hostname, with no scheme, port, path, or wildcard")
    return name


def project_host(zone: str | None, host: str) -> str:
    """The host a new project app is served on.

    With no project zone, the host is unchanged apart from surrounding whitespace. With a zone, it must be
    one short name under that zone. The wildcard for the zone is already in DNS.
    """
    if not isinstance(host, str) or not host.strip():
        raise ConfigError("host must be a hostname")
    if not zone:
        return host.strip()
    zone = hostname(zone, "project_zone")
    try:
        name = hostname(host, "host")
    except ConfigError:
        name = ""
    label, separator, rest = name.partition(".")
    if separator and rest == zone and LABEL.match(label):
        return name
    raise ConfigError(
        f"host {host.strip()} is outside the project zone {zone}. "
        f"Choose a short name and pass --host <name>.{zone}. "
        "Do not buy a domain and do not use any other hostname. The wildcard is already in DNS.")


def safe(record: dict) -> dict:
    return {k: record[k] for k in SAFE_FIELDS if k in record}


class Coolify:
    def __init__(self, config: dict):
        self.base = config["coolify_api"].rstrip("/")
        token_file = paths.secrets_root() / config["coolify_token"]
        try:
            self._token = token_file.read_text(encoding="utf-8").strip()
        except OSError as error:
            raise ConfigError(f"cannot read the Coolify API token file {token_file}: {error.strerror}") from error

    def request(self, method: str, path: str, body: dict | None = None):
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(f"{self.base}{path}", data=data, method=method,
                                         headers={"Authorization": f"Bearer {self._token}",
                                                  "Content-Type": "application/json", "Accept": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                text = response.read().decode() or "null"
        except urllib.error.HTTPError as error:
            raise ConfigError(f"Coolify API {method} {path} answered {error.code}") from None
        except (urllib.error.URLError, OSError) as error:
            raise ConfigError(f"Coolify API {method} {path} failed: {getattr(error, 'reason', error)}") from None
        if path == "/version":
            # Coolify 4.7 answers with a bare version such as 4.7.6, which is not JSON.
            try:
                text = json.loads(text)
            except json.JSONDecodeError:
                text = text.strip()
            return str(text)
        result = json.loads(text)
        if isinstance(result, list):
            return [safe(r) if isinstance(r, dict) else r for r in result]
        if isinstance(result, dict) and isinstance(result.get("deployments"), list):
            return {"deployments": [safe(d) for d in result["deployments"]]}
        return safe(result) if isinstance(result, dict) else result

    def version(self) -> str:
        return self.request("GET", "/version")

    def servers(self) -> list[dict]:
        return self.request("GET", "/servers")

    def create_image_app(self, body: dict) -> str:
        result = self.request("POST", "/applications/dockerimage", body)
        if not isinstance(result, dict) or not result.get("uuid"):
            raise ConfigError("Coolify did not return the new application's uuid")
        return result["uuid"]

    def applications(self) -> list[dict]:
        return self.request("GET", "/applications")

    def application(self, uuid: str) -> dict:
        return self.request("GET", f"/applications/{uuid}")

    def update(self, uuid: str, fields: dict) -> None:
        self.request("PATCH", f"/applications/{uuid}", fields)

    def deploy(self, uuid: str) -> str:
        result = self.request("GET", f"/deploy?uuid={uuid}&force=false")
        deployments = result.get("deployments") if isinstance(result, dict) else None
        if not deployments or not deployments[0].get("deployment_uuid"):
            raise ConfigError("Coolify did not return a deployment id")
        return deployments[0]["deployment_uuid"]

    def deployment_status(self, deployment: str) -> str:
        result = self.request("GET", f"/deployments/{deployment}")
        return (result or {}).get("status", "unknown") if isinstance(result, dict) else "unknown"

    def wait(self, deployment: str, timeout: int = 900, interval: int = 10) -> str:
        deadline = time.time() + timeout
        while time.time() < deadline:
            status = self.deployment_status(deployment)
            if status in ("finished", "failed", "cancelled-by-user", "cancelled"):
                return status
            time.sleep(interval)
        return "timeout"


def deploy_with_rollback(api: Coolify, uuid: str, tag: str, check) -> tuple[bool, list[str]]:
    """Switch an image app to tag and deploy; check(app) lists problems. On failure switch back and deploy again."""
    app = api.application(uuid)
    previous = app.get("docker_registry_image_tag")
    steps = [f"{app.get('name')}: {previous} -> {tag}"]
    api.update(uuid, {"docker_registry_image_tag": tag})
    status = api.wait(api.deploy(uuid))
    problems = [f"deployment {status}"] if status != "finished" else check(app)
    if not problems:
        steps.append("deployed, healthy and answering")
        return True, steps
    steps.append("failed: " + "; ".join(problems))
    if previous and previous != tag:
        api.update(uuid, {"docker_registry_image_tag": previous})
        back = api.wait(api.deploy(uuid))
        steps.append(f"rolled back to {previous}: deployment {back}" +
                     ("" if back == "finished" and not check(app) else "; CHECK BY HAND"))
    return False, steps


def psql(container: str, query: str) -> list[list[str]]:
    """Run a read query in a database container as its own user; rows split on |."""
    user = subprocess.run(["docker", "exec", container, "sh", "-c", "echo $POSTGRES_USER"], capture_output=True,
                          text=True).stdout.strip() or "postgres"
    database = subprocess.run(["docker", "exec", container, "sh", "-c", "echo $POSTGRES_DB"], capture_output=True,
                              text=True).stdout.strip() or user
    result = subprocess.run(["docker", "exec", container, "psql", "-U", user, "-d", database, "-tAc", query],
                            capture_output=True, text=True, timeout=60)
    if result.returncode != 0:
        raise ConfigError(f"query in {container} failed: {result.stderr.strip()[-200:]}")
    return [line.split("|") for line in result.stdout.splitlines() if line.strip()]


def authentik_shell(config: dict, script: str, env: dict[str, str]) -> str:
    if not config["authentik_server"]:
        raise ConfigError("authentik_server is not set in config/platform.json")
    flags = [item for key, value in env.items() for item in ("-e", f"{key}={value}")]
    result = subprocess.run(["docker", "exec", *flags, config["authentik_server"], "ak", "shell", "-c", script],
                            capture_output=True, text=True, timeout=180)
    if result.returncode != 0:
        raise ConfigError(f"ak shell failed: {(result.stderr or result.stdout).strip()[-300:]}")
    return result.stdout


def image_tag(container: str) -> str | None:
    result = subprocess.run(["docker", "inspect", "--format", "{{.Config.Image}}", container], capture_output=True,
                            text=True)
    image = result.stdout.strip()
    return image.rsplit(":", 1)[-1] if result.returncode == 0 and ":" in image else None


def running_versions(config: dict) -> dict[str, str | None]:
    return {"coolify": image_tag(config["coolify_container"]), "traefik": image_tag(config["proxy_container"]),
            "authentik": image_tag(config["authentik_server"]) if config["authentik_server"] else None}


def published_ports(container: str) -> list[tuple[str, str]]:
    result = subprocess.run(["docker", "inspect", "--format", "{{json .NetworkSettings.Ports}}", container],
                            capture_output=True, text=True)
    ports = json.loads(result.stdout or "null") or {}
    return [(b.get("HostIp") or "0.0.0.0", b.get("HostPort", "")) for bindings in ports.values() for b in bindings or []]


def private_web_labels(uuid: str, host: str, port: int, gate: str = "authentik-forward-auth@file",
                       outpost: str = "authentik-embedded-outpost@file", network: str = "coolify") -> str:
    """Traefik labels that make a Coolify image app PRIVATE-WEB behind the login gate. A faithful port of the
    first machine's proven private-web-labels.sh: every https router carries the gate, and the gate's own outpost
    path is routed to the outpost at a higher priority."""
    u, h = uuid, host
    lines = [
        "traefik.enable=true", f"traefik.docker.network={network}",
        "traefik.http.middlewares.gzip.compress=true",
        "traefik.http.middlewares.redirect-to-https.redirectscheme.scheme=https",
        f"traefik.http.routers.http-0-{u}.entryPoints=http",
        f"traefik.http.routers.http-0-{u}.middlewares=redirect-to-https",
        f"traefik.http.routers.http-0-{u}.rule=Host(`{h}`) && PathPrefix(`/`)",
        f"traefik.http.routers.http-0-{u}.service=http-0-{u}",
        f"traefik.http.routers.https-0-{u}.entryPoints=https",
        f"traefik.http.routers.https-0-{u}.middlewares=gzip,{gate}",
        f"traefik.http.routers.https-0-{u}.rule=Host(`{h}`) && PathPrefix(`/`)",
        f"traefik.http.routers.https-0-{u}.service=https-0-{u}",
        f"traefik.http.routers.https-0-{u}.tls=true",
        f"traefik.http.routers.https-0-{u}.tls.certresolver=letsencrypt",
        f"traefik.http.services.http-0-{u}.loadbalancer.server.port={port}",
        f"traefik.http.services.https-0-{u}.loadbalancer.server.port={port}",
        f"traefik.http.routers.outpost-http-{u}.entryPoints=http",
        f"traefik.http.routers.outpost-http-{u}.rule=Host(`{h}`) && PathPrefix(`/outpost.goauthentik.io/`)",
        f"traefik.http.routers.outpost-http-{u}.priority=100",
        f"traefik.http.routers.outpost-http-{u}.middlewares=redirect-to-https",
        f"traefik.http.routers.outpost-http-{u}.service={outpost}",
        f"traefik.http.routers.outpost-https-{u}.entryPoints=https",
        f"traefik.http.routers.outpost-https-{u}.rule=Host(`{h}`) && PathPrefix(`/outpost.goauthentik.io/`)",
        f"traefik.http.routers.outpost-https-{u}.priority=100",
        f"traefik.http.routers.outpost-https-{u}.tls=true",
        f"traefik.http.routers.outpost-https-{u}.tls.certresolver=letsencrypt",
        f"traefik.http.routers.outpost-https-{u}.service={outpost}",
    ]
    return "\n".join(lines) + "\n"


def access_log_dir() -> Path:
    return paths.state_root() / "platform" / "access"
