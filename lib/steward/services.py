"""Steward-owned services on Coolify (D104, D105): the gate and the file server.

A service is a Coolify image app with a fixed container name, CPU and memory ceilings, host folders or files
mounted in, no Coolify domain, and a Steward route file that carries the security headers, as weekly-report
does. Everything here is idempotent: running an install again finds the app by name and only fills in what is
missing. Coolify records hold secrets, so nothing here prints them.
"""

import json
import subprocess
import time
from pathlib import Path

from steward import exposure, paths, safeapply
from steward import platform as pf
from steward.config import ConfigError


def find_app(api: pf.Coolify, name: str) -> str | None:
    for app in api.applications():
        if app.get("name") == name:
            return app.get("uuid")
    return None


def ensure_app(api: pf.Coolify, *, name: str, image: str, tag: str, port: int, cpus: float, memory_mib: int,
               project: str, environment: str) -> tuple[str, bool]:
    """(uuid, created). The container is always called name, so routes can reach it as http://name:port."""
    uuid = find_app(api, name)
    created = uuid is None
    if created:
        servers = api.servers()
        if not servers:
            raise ConfigError("Coolify reports no server")
        uuid = api.create_image_app({"project_uuid": project, "server_uuid": servers[0]["uuid"],
                                     "environment_name": environment, "docker_registry_image_name": image,
                                     "docker_registry_image_tag": tag, "ports_exposes": str(port), "name": name,
                                     "domains": "", "instant_deploy": False, "limits_cpus": str(cpus),
                                     "limits_memory": f"{memory_mib}m"})
    # Coolify invents an sslip.io domain for a new app even when asked for none, and that domain is routed
    # straight to the container, around Steward's route and its gate. Clear it every time.
    api.update(uuid, {"docker_registry_image_tag": tag, "limits_cpus": str(cpus), "limits_memory": f"{memory_mib}m",
                      "is_consistent_container_name_enabled": True, "custom_internal_name": name, "domains": ""})
    if api.application(uuid).get("fqdn"):
        raise ConfigError(f"Coolify kept an automatic domain on {name}; clear it before deploying")
    return uuid, created


def ensure_mounts(api: pf.Coolify, uuid: str, mounts: list[tuple[Path, str, bool]]) -> list[str]:
    """mounts: (host path, container path, is_directory). Adds the ones Coolify does not have yet."""
    current = api.request("GET", f"/applications/{uuid}/storages") or {}
    files = current.get("file_storages", []) if isinstance(current, dict) else []
    have = {f.get("mount_path") for f in files}
    added = []
    for host, inside, directory in mounts:
        if inside in have:
            continue
        body = {"type": "file", "mount_path": inside, "fs_path": str(host)}
        body["is_directory" if directory else "is_host_file"] = True
        api.request("POST", f"/applications/{uuid}/storages", body)
        added.append(f"{host} -> {inside}")
    return added


def ensure_env(api: pf.Coolify, uuid: str, values: dict[str, str]) -> None:
    """Set plain (non-secret) environment variables. Secrets reach containers as mounted files only."""
    if values:
        api.request("PATCH", f"/applications/{uuid}/envs/bulk",
                    {"data": [{"key": k, "value": v, "is_preview": False} for k, v in values.items()]})


def container_ok(name: str, timeout: int = 180) -> list[str]:
    deadline = time.time() + timeout
    while True:
        out = subprocess.run(["docker", "inspect", "--format", "{{.State.Status}}|{{if .State.Health}}"
                              "{{.State.Health.Status}}{{end}}", name], capture_output=True, text=True)
        state, _, health = out.stdout.strip().partition("|")
        if state == "running" and health in ("", "healthy"):
            return []
        if time.time() > deadline:
            return [f"container {name} is {state or 'missing'}{' (' + health + ')' if health else ''}"]
        time.sleep(5)


def deploy(api: pf.Coolify, uuid: str, container: str) -> list[str]:
    status = api.wait(api.deploy(uuid))
    return [f"deployment {status}"] if status != "finished" else container_ok(container)


def declare_host(entry: dict) -> bool:
    """Add or replace one host in exposure.json. Returns True when the file changed."""
    path = paths.config_file("exposure")
    data = json.loads(path.read_text()) if path.exists() else {}
    hosts = data.setdefault("hosts", [])
    old = next((h for h in hosts if h.get("host") == entry["host"]), None)
    if old == entry:
        return False
    if old:
        hosts[hosts.index(old)] = entry
    else:
        hosts.append(entry)
    path.write_text(json.dumps(data, indent=2) + "\n")
    exposure.load()
    return True


def undeclare_host(host: str) -> bool:
    path = paths.config_file("exposure")
    if not path.exists():
        return False
    data = json.loads(path.read_text())
    before = len(data.get("hosts", []))
    data["hosts"] = [h for h in data.get("hosts", []) if h.get("host") != host]
    if len(data["hosts"]) == before:
        return False
    path.write_text(json.dumps(data, indent=2) + "\n")
    return True


def ensure_budget(container: str, cpus: float, memory_mib: int) -> bool:
    """Name the service's ceiling in resources.json so the reconcile timer keeps it, not the default."""
    path = paths.config_file("resources")
    if not path.exists():
        return False
    data = json.loads(path.read_text())
    named = data.setdefault("containers", {}).setdefault("containers", {})
    if container in named:
        return False
    named[container] = {"cpus": cpus, "memory_mib": memory_mib}
    path.write_text(json.dumps(data, indent=2) + "\n")
    return True


def route_file(name: str) -> Path:
    return exposure.traefik_dynamic_dir() / f"steward-route-{name}.yaml"


def apply_route(name: str, content: str | None, hosts: list[str], dry_run: bool = False) -> safeapply.Outcome | list[str]:
    """Install (or with content None remove) a Steward route file with safe-apply, verifying from outside only
    the hosts this route serves, so an unrelated broken app does not roll back this change."""
    def check() -> list[str]:
        try:
            config = exposure.load()
        except ConfigError as error:
            return [str(error)]
        mine = [h for h in config["hosts"] if h["host"] in hosts]
        return [f"{s}: {p}" for s, p, _ in exposure.outside_problems({**config, "hosts": mine})]

    def verify() -> list[str]:
        # The proxy reloads route files a few seconds after they change, and a new host answers with the proxy's
        # self-signed certificate until Let's Encrypt has issued its own. Keep checking before rolling back.
        deadline = time.time() + 150
        while True:
            problems = check()
            if not problems or time.time() > deadline:
                return problems
            time.sleep(10)
    plan = safeapply.Plan(name=f"route-{name}", files={route_file(name): content}, verify=verify, revert_after=300)
    if dry_run:
        return safeapply.describe(plan)
    return safeapply.run(plan)


def route_yaml(routers: list[dict], services: dict[str, str], middlewares: str = "") -> str:
    """A whole Traefik dynamic file. Each router dict has name, host, service and optionally path (a PathPrefix),
    priority and middlewares (default steward-headers). Every router gets an http twin that redirects to https,
    with a redirect middleware named after the router, so two route files never define the same name."""
    out = ["http:", "  routers:"]
    redirects = []
    for r in routers:
        rule = f"Host(`{r['host']}`)" + (f" && PathPrefix(`{r['path']}`)" if r.get("path") else "")
        priority = r.get("priority", 100)
        mids = list(r.get("middlewares", ["steward-headers"]))
        out += [f"    {r['name']}:", f"      rule: {rule}", "      entryPoints:", "        - https",
                f"      service: {r['service']}"]
        if mids:
            out += ["      middlewares:"] + [f"        - {m}" for m in mids]
        out += ["      tls:", "        certResolver: letsencrypt", f"      priority: {priority}",
                f"    {r['name']}-http:", f"      rule: {rule}", "      entryPoints:", "        - http",
                f"      service: {r['service']}", "      middlewares:", f"        - {r['name']}-redirect",
                f"      priority: {priority}"]
        redirects.append(f"    {r['name']}-redirect:\n      redirectScheme:\n        scheme: https\n"
                         "        permanent: true\n")
    out.append("  services:")
    for name, url in services.items():
        out += [f"    {name}:", "      loadBalancer:", "        servers:", f"          - url: {url}",
                "        passHostHeader: true"]
    return "\n".join(out) + "\n  middlewares:\n" + "".join(redirects) + middlewares
