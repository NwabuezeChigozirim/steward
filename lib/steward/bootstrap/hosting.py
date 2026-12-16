"""Hosting websites and apps: Coolify, its web entry point, the login gate and file sharing.

The operator does four things here, and only they can: the Coolify account with its second factor, the API token,
the DNS records, and the login gate's password. Everything around those is done for them.
"""

import getpass
import ipaddress
import json
import re
import socket
import sys
import time
import urllib.request
from pathlib import Path

from steward import coolify, exposure, gate, paths, secretsindex, services
from steward import platform as pf
from steward.bootstrap import answers, capabilities, protect
from steward.bootstrap.common import OperatorNeeded, fill, read_json, run, say, steward, write_json
from steward.config import ConfigError

VERSIONS_URL = "https://cdn.coollabs.io/coolify/versions.json"
WEB_PORTS = [{"proto": "tcp", "port": 80, "why": "HTTP: certificates and the redirect to HTTPS"},
             {"proto": "tcp", "port": 443, "why": "HTTPS for every website and app"},
             {"proto": "udp", "port": 443, "why": "HTTPS over HTTP/3"}]
BUDGETS = {"coolify": (2.0, 1024), "coolify-db": (1.0, 384), "coolify-redis": (0.5, 256),
           "coolify-proxy": (1.0, 512), "coolify-sentinel": (0.5, 256)}
ADMIN_ROUTE = "coolify-admin"
PROJECT = "platform"


def needed(config: dict) -> bool:
    return answers.has(config, "coolify")


def domain(config: dict) -> str:
    found = answers.known_domain() or config["domain"]
    if not found:
        raise ConfigError("hosting websites and apps needs a domain: steward bootstrap start --domain example.com")
    return found


def host_names(config: dict) -> dict[str, str]:
    names = {"coolify": f"coolify.{domain(config)}"}
    if answers.has(config, "authelia"):
        names["gate"] = f"auth.{domain(config)}"
    if answers.has(config, "file-share"):
        names["file-share"] = f"files.{domain(config)}"
    for key, file, field in (("coolify", "platform", "coolify_admin_host"), ("gate", "gate", "host"),
                             ("file-share", "file-share", "host")):
        saved = read_json(paths.config_file(file)).get(field)
        if saved and key in names:
            names[key] = saved
    return names


# Coolify ---------------------------------------------------------------------------------------------------------

def stable_version() -> str:
    request = urllib.request.Request(VERSIONS_URL, headers={"User-Agent": "steward"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            version = json.loads(response.read(1_000_000))["stable"]["coolify"]["version"]
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise ConfigError(f"could not read Coolify's current version from {VERSIONS_URL}: {error}") from error
    return coolify.parse_pin(version)


def coolify_done(_config: dict) -> bool:
    if not capabilities.ready("coolify"):
        return False
    return not coolify.missing_steps(coolify.collect_state(pf.settings()))


def coolify_run(config: dict) -> None:
    hosts = host_names(config)
    data = fill(paths.config_file("platform"), {"coolify_admin_host": hosts["coolify"], "pins": {}})
    capabilities.declare_ports(WEB_PORTS)
    services.declare_host({"host": hosts["coolify"], "class": "public", "owner": "operator",
                           "why": "Coolify's dashboard, behind its own account and second factor"})
    set_budgets()
    pin = data["pins"].get("coolify") or config["coolify_version"] or stable_version()
    if pf.image_tag("coolify") is None:
        say(f"installing Coolify {pin}; this takes several minutes")
    # The install stops with exit 3 while a step of the operator's is open; what is open is read below.
    result = steward("capability", "enable", "coolify", "--pin", pin, "--no-refresh", check=False, timeout=5400)
    if result.returncode not in (0, 3):
        raise ConfigError(f"Coolify could not be set up: {(result.stderr.strip() or result.stdout.strip())[-800:]}")
    settings = pf.settings()
    state = coolify.collect_state(settings)
    if state["running"] is None:
        raise ConfigError(f"Coolify is not running: {result.stdout.strip()[-800:]}")
    coolify.enable_api_and_mcp(settings)
    protect_coolify(config)
    need_account(coolify.collect_state(settings))
    need_token(settings)
    ensure_project(pf.Coolify(settings))
    if result.returncode != 0:
        capabilities.enable("coolify", "--pin", pin)


def protect_coolify(config: dict) -> None:
    """Coolify's containers just appeared: close their ports from outside, and let Coolify reach this server."""
    if not protect.needed(config):
        return
    protect.allow_container_ssh("coolify")
    protect.sync_docker()
    protect.record_inventory()


def set_budgets() -> None:
    path = paths.config_file("resources")
    data = read_json(path)
    named = data.setdefault("containers", {}).setdefault("containers", {})
    added = {name: {"cpus": cpus, "memory_mib": mib} for name, (cpus, mib) in BUDGETS.items() if name not in named}
    if added:
        named.update(added)
        write_json(path, data)


def need_account(state: dict) -> None:
    if state["users"] > 0 and not state["users_without_2fa"]:
        return
    first = "Create the first account: it is the administrator." if state["users"] <= 0 else \
        "Sign in with your Coolify account."
    raise OperatorNeeded(
        "Set up your Coolify account. Its dashboard is not on the internet yet, so nobody can do this before you.\n\n"
        "  1. On your own computer, run: ssh -L 8000:127.0.0.1:8000 root@<this server>\n"
        f"  2. Open http://localhost:8000 there. {first}\n"
        "  3. Turn on two-factor authentication: Profile, Two-factor authentication.\n"
        "  4. Create an API token: Keys & Tokens, API tokens. Choose root permission and a 90-day expiry.\n"
        "     Keep the token at hand: bootstrap asks for it next.")


def need_token(settings: dict) -> None:
    path = paths.secrets_root() / coolify.TOKEN_FILE
    if not path.is_file():
        if not sys.stdin.isatty():
            raise OperatorNeeded(
                "Coolify's API token is needed. Create it in Coolify (Keys & Tokens, API tokens; root permission,\n"
                "90-day expiry). Then run steward bootstrap in your own terminal: it asks for the token without\n"
                "showing it. Never paste it into a chat.")
        token = getpass.getpass("  Paste the Coolify API token (it is not shown): ").strip()
        if not re.fullmatch(r"\d+\|[A-Za-z0-9]{20,}", token):
            raise OperatorNeeded("That is not a Coolify API token: one looks like a number, a bar, then letters and "
                                 "digits. Copy it again from Keys & Tokens, API tokens.")
        secretsindex.write_secret_file(coolify.TOKEN_FILE, token)
        try:
            servers = pf.Coolify(settings).servers()
        except ConfigError as error:
            path.unlink()
            raise OperatorNeeded(f"Coolify refused that token ({error}). Create a new one with root permission.") from None
        if not servers:
            path.unlink()
            raise OperatorNeeded("That token cannot see this server, so it belongs to another team. In Coolify, switch "
                                 "to the Root Team at the top left, and create the token there.")
        say("the Coolify token works and is stored in the secrets home")
    coolify.ensure_token_index()


def ensure_project(api: pf.Coolify) -> str:
    """The Coolify project for Steward's own services; returns its uuid."""
    projects = api.request("GET", "/projects") or []
    for project in projects:
        if project.get("name") == PROJECT:
            return project["uuid"]
    made = api.request("POST", "/projects", {"name": PROJECT, "description": "Steward's login gate and file sharing"})
    return made["uuid"]


def coolify_plan(config: dict) -> list[str]:
    return [f"install Coolify {config['coolify_version'] or '(the current stable version)'}, its own ports private "
            "also after upgrades", "wait for you to create its account, second factor and API token"]


# The web entry point ---------------------------------------------------------------------------------------------

def public_addresses() -> set[str]:
    """This server's own addresses that the internet can reach. Empty behind a provider's address translation."""
    output = run("ip", "-o", "addr", "show", "scope", "global", check=False).stdout
    mine = {m.split("/")[0] for m in re.findall(r"inet6? (\S+)", output)}
    return {a for a in mine if ipaddress.ip_address(a).is_global}


def resolved(host: str) -> set[str]:
    try:
        return {info[4][0] for info in socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)}
    except OSError:
        return set()


def dns_problems(config: dict) -> list[str]:
    """Hosts whose name does not lead here yet. Behind a provider's address translation the server cannot know its
    public address, so there any answer is accepted and the certificate check decides."""
    public = public_addresses()
    problems = []
    for host in host_names(config).values():
        found = resolved(host)
        if not found:
            problems.append(f"{host} has no DNS record")
        elif public and not found & public:
            problems.append(f"{host} leads to {', '.join(sorted(found))}, which is not this server")
    return problems


def require_dns(config: dict) -> None:
    problems = dns_problems(config)
    if not problems:
        return
    address = next((a for a in sorted(public_addresses()) if ":" not in a), "this server's public address")
    raise OperatorNeeded("Your domain does not lead to this server yet:\n\n  " + "\n  ".join(problems)
                         + f"\n\n  At your domain's DNS provider, add:  *.{domain(config)}  type A  {address}\n"
                         "  It can take a few minutes to spread.")


def entry_done(_config: dict) -> bool:
    dynamic = exposure.traefik_dynamic_dir()
    return capabilities.ready("traefik") and (dynamic / "steward.yaml").is_file() \
        and services.route_file(ADMIN_ROUTE).is_file() and not proxy_extra_port()


def proxy_compose() -> Path:
    return Path(pf.settings()["proxy_compose"])


def proxy_extra_port() -> bool:
    """Traefik's own control port, which Coolify publishes and nothing here uses."""
    path = proxy_compose()
    return path.is_file() and re.search(r"^\s*- ['\"]?8080:8080['\"]?\s*$", path.read_text(), re.M) is not None


def entry_run(config: dict) -> None:
    require_dns(config)
    start_proxy()
    if not capabilities.ready("traefik"):
        capabilities.enable("traefik")
    headers = exposure.traefik_dynamic_dir() / "steward.yaml"
    if not headers.is_file():
        headers.write_text(exposure.render_middlewares(), encoding="utf-8")
    if not services.route_file(ADMIN_ROUTE).is_file():
        host = host_names(config)["coolify"]
        outcome = services.apply_route(ADMIN_ROUTE, services.route_yaml(
            [{"name": ADMIN_ROUTE, "host": host, "service": ADMIN_ROUTE}], {ADMIN_ROUTE: "http://coolify:8080"}), [host])
        if not outcome.ok:
            raise ConfigError(f"https://{host} did not answer correctly from outside, so its route was taken back: "
                              + outcome.steps[-1])
        say(f"Coolify's dashboard is at https://{host}")
    protect_coolify(config)


def start_proxy() -> None:
    if pf.image_tag("coolify-proxy") is None:
        run("docker", "exec", "coolify", "php", "artisan", "tinker", "--execute",
            "App\\Actions\\Proxy\\StartProxy::run(App\\Models\\Server::find(0), async: false);", timeout=900)
        deadline = time.time() + 300
        while pf.image_tag("coolify-proxy") is None or not proxy_compose().is_file():
            if time.time() > deadline:
                raise ConfigError("Coolify's web entry point (coolify-proxy) did not start")
            time.sleep(5)
    if proxy_extra_port():
        path = proxy_compose()
        text = re.sub(r"^\s*- ['\"]?8080:8080['\"]?\s*\n", "", path.read_text(), flags=re.M)
        path.write_text(text)
        run("docker", "compose", "-f", str(path), "up", "-d", timeout=600)


def entry_plan(config: dict) -> list[str]:
    return ["check that " + ", ".join(host_names(config).values()) + " lead to this server",
            "start the web entry point and put Coolify's dashboard on its own HTTPS address"]


# The login gate and file sharing ---------------------------------------------------------------------------------

def gate_needed(config: dict) -> bool:
    return needed(config) and answers.has(config, "authelia")


def gate_done(config: dict) -> bool:
    names = [n for n in ("authelia", "file-share", "private-web") if answers.has(config, n)]
    owner = gate.settings()["owner"]
    return all(capabilities.ready(n) for n in names) and gate.owner_enabled(owner) and bool(gate.totp_enrolled(owner))


def gate_run(config: dict) -> None:
    hosts = host_names(config)
    api = pf.Coolify(pf.settings())
    project = ensure_project(api)
    projects = {p.get("uuid") for p in api.request("GET", "/projects") or []}
    for name, key in (("authelia", "gate"), ("file-share", "file-share")):
        if not answers.has(config, name) or capabilities.ready(name):
            continue
        path = paths.config_file(key)
        data = fill(path, {"host": hosts[key], "project": project, "environment": "production"})
        if key == "gate" and not data.get("owner_email"):
            data["owner_email"] = read_json(paths.config_file("identity")).get("email")
        if data["project"] not in projects:  # settings restored from another Coolify
            data["project"] = project
        write_json(path, data)
        capabilities.enable(name)
    if answers.has(config, "private-web") and not capabilities.ready("private-web"):
        capabilities.enable("private-web")
    protect_coolify(config)
    need_gate_owner(hosts["gate"])


def need_gate_owner(host: str) -> None:
    owner = gate.settings()["owner"]
    if not gate.owner_enabled(owner):
        raise OperatorNeeded("Set the password for your login gate. In a second terminal, run:\n\n  steward gate passwd\n\n"
                             f"Then open https://{host}, sign in as {owner}, and add an authenticator app.\n"
                             "For the confirmation code, run: steward gate code")
    if not gate.totp_enrolled(owner):
        raise OperatorNeeded(f"Open https://{host}, sign in as {owner}, and add an authenticator app.\n"
                             "For the confirmation code, run in a second terminal: steward gate code")


def gate_plan(config: dict) -> list[str]:
    hosts = host_names(config)
    lines = [f"start the login gate at https://{hosts['gate']}"]
    if "file-share" in hosts:
        lines.append(f"start file sharing at https://{hosts['file-share']}")
    return lines + ["wait for you to set the gate's password and second factor"]
