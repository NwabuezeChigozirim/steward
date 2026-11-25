"""steward bootstrap (D93): a fresh Ubuntu 24.04 becomes a Steward machine in re-runnable steps.

Each step knows whether it is already done, so running bootstrap again continues where it stopped. Steps
marked for the operator stop the run and say exactly what to do (sign-ins, which only the operator does).
Settings given on the first run are kept in <state>/bootstrap/settings.json.

Pins (D70, D80): the agents' versions below were current on the first machine. Coolify's installer always
installs the current stable release; bootstrap records what it installed as the pin and turns auto-update off.
"""

import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from steward import paths
from steward.config import ConfigError

PACKAGES = ["git", "python3", "age", "acl", "ufw", "fail2ban", "unattended-upgrades", "jq", "curl",
            "ca-certificates", "gnupg", "gh", "openssh-server"]
CLAUDE_VERSION = "2.1.304"
CODEX = {"version": "0.160.0", "sha256": "306865417d4ee7a927785852910a527f41e1e159add390ac5ae3accb67d44a13",
         "url": "https://github.com/openai/codex/releases/download/rust-v0.160.0/codex-x86_64-unknown-linux-musl.tar.gz"}
COOLIFY_INSTALLER = "https://cdn.coollabs.io/coolify/install.sh"
CAPABILITIES = ["commit-authorship", "secrets", "access", "exposure", "resource-limits", "workspaces", "tools",
                "health", "coolify", "traefik", "authentik", "private-web", "mistake-loop"]
SETTING_KEYS = {"name", "domain", "gate_host", "coolify_host", "operator_name", "operator_email", "github_owner",
                "operator_user"}
AUTH_HEADERS = ["X-authentik-username", "X-authentik-groups", "X-authentik-entitlements", "X-authentik-email",
                "X-authentik-name", "X-authentik-uid", "X-authentik-jwt", "X-authentik-meta-jwks",
                "X-authentik-meta-outpost", "X-authentik-meta-provider", "X-authentik-meta-app",
                "X-authentik-meta-version"]


class OperatorNeeded(Exception):
    """A step that only the operator can do; the message says how."""


@dataclass
class Step:
    name: str
    summary: str
    done: Callable[[dict], bool]
    run: Callable[[dict], None]


# Helpers -------------------------------------------------------------------------------------------------------

def state() -> Path:
    folder = paths.state_root() / "bootstrap"
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    return folder


def log(message: str) -> None:
    with open(state() / "log.txt", "a", encoding="utf-8") as handle:
        handle.write(f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} {message}\n")


def sh(*command: str, env: dict | None = None, timeout: int = 1800, check: bool = True,
       input_text: str | None = None) -> subprocess.CompletedProcess:
    log("run: " + " ".join(command)[:300])
    result = subprocess.run(list(command), capture_output=True, text=True, timeout=timeout, input=input_text,
                            env=dict(os.environ, DEBIAN_FRONTEND="noninteractive", **(env or {})))
    if check and result.returncode != 0:
        raise ConfigError(f"{' '.join(command)[:120]} failed: {(result.stderr or result.stdout).strip()[-400:]}")
    return result


def steward(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return sh(str(paths.framework_root() / "bin" / "steward"), *args, check=check)


def download(url: str, target: Path, sha256: str | None = None) -> str:
    target.parent.mkdir(parents=True, exist_ok=True)
    # Cloudflare rejects urllib's default User-Agent on claude.ai/install.sh (HTTP 403).
    request = urllib.request.Request(url, headers={"User-Agent": "steward-bootstrap"})
    with urllib.request.urlopen(request, timeout=300) as response, open(target, "wb") as out:
        shutil.copyfileobj(response, out)
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    if sha256 and digest != sha256:
        target.unlink()
        raise ConfigError(f"{url} has checksum {digest}, expected {sha256}; refusing it")
    log(f"downloaded {url} sha256 {digest}")
    return digest


def secret_file(name: str) -> Path:
    return paths.secrets_root() / name


def write_secret(name: str, value: str) -> None:
    home = paths.secrets_root()
    home.mkdir(parents=True, exist_ok=True)
    os.chmod(home, 0o700)
    path = home / name
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(value.strip() + "\n")


def read_secret(name: str) -> str:
    return secret_file(name).read_text().strip()


def apt_installed(package: str) -> bool:
    return sh("dpkg-query", "-W", "-f=${Status}", package, check=False).stdout.endswith("installed")


def container(pattern: str) -> str | None:
    names = sh("docker", "ps", "--format", "{{.Names}}", check=False).stdout.split()
    return next((n for n in names if re.fullmatch(pattern, n)), None)


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def settings() -> dict:
    path = state() / "settings.json"
    if not path.is_file():
        raise ConfigError("no bootstrap settings yet: run steward bootstrap start with the settings (see --help)")
    data = json.loads(path.read_text())
    if set(data) != SETTING_KEYS:
        raise ConfigError(f"{path} must hold exactly {', '.join(sorted(SETTING_KEYS))}")
    return data


def save_settings(values: dict) -> dict:
    data = {"name": values["name"], "domain": values["domain"].lower(),
            "gate_host": values.get("gate_host") or f"auth.{values['domain'].lower()}",
            "coolify_host": values.get("coolify_host") or f"coolify.{values['domain'].lower()}",
            "operator_name": values["operator_name"], "operator_email": values["operator_email"],
            "github_owner": values["github_owner"], "operator_user": values.get("operator_user") or "operator"}
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,30}", data["name"]):
        raise ConfigError("--name is a short lowercase machine name")
    for key in ("domain", "gate_host", "coolify_host"):
        if not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", data[key]):
            raise ConfigError(f"{key} must be a host name")
    if "@" not in data["operator_email"] or not data["operator_name"].strip():
        raise ConfigError("give the operator's Git name and email")
    if not re.fullmatch(r"[A-Za-z0-9-]+", data["github_owner"]):
        raise ConfigError("--github-owner is a GitHub account name")
    write_json(state() / "settings.json", data)
    return data


def coolify_api(path: str, method: str = "GET", body: dict | None = None):
    request = urllib.request.Request(f"http://127.0.0.1:8000/api/v1{path}", method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": f"Bearer {read_secret('coolify-api.token')}",
                                              "Content-Type": "application/json", "Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.loads(response.read().decode() or "null")


def tinker(code: str) -> str:
    return sh("docker", "exec", "coolify", "php", "artisan", "tinker", "--execute", code, timeout=300).stdout.strip()


# Steps ---------------------------------------------------------------------------------------------------------

def base_done(_: dict) -> bool:
    return all(apt_installed(p) for p in PACKAGES) and Path("/home/projects").is_dir()


def base_run(_: dict) -> None:
    sh("apt-get", "update", "-q")
    sh("apt-get", "-y", "-q", "upgrade")
    sh("apt-get", "-y", "-q", "install", *PACKAGES)
    Path("/etc/apt/apt.conf.d/20auto-upgrades").write_text(
        'APT::Periodic::Update-Package-Lists "1";\nAPT::Periodic::Unattended-Upgrade "1";\n')
    if sh("id", "projects", check=False).returncode != 0:
        sh("useradd", "--create-home", "--home-dir", "/home/projects", "--shell", "/bin/bash", "projects")
    os.chmod("/home/projects", 0o750)


def key_done(_: dict) -> bool:
    keys = Path("/root/.ssh/authorized_keys")
    return keys.is_file() and any(l.startswith(("ssh-ed25519", "ssh-rsa", "ecdsa-", "sk-")) for l in keys.read_text().splitlines())


def key_run(_: dict) -> None:
    raise OperatorNeeded("No SSH key is authorised for root. Add your public key to /root/.ssh/authorized_keys "
                         "(or choose it when reinstalling), then run steward bootstrap again. Password login is "
                         "only turned off once a key works.")


def machine_done(_: dict) -> bool:
    return (paths.machine_root() / "machine.json").is_file() and (paths.machine_root() / ".git").is_dir()


def machine_run(config: dict) -> None:
    root = paths.machine_root()
    write_json(root / "machine.json", {"name": config["name"], "role": "host", "capabilities": []})
    from steward import agents
    write_json(root / "agents.json", {"agents": ["claude-code", "codex", "cursor"], "skills": agents.core_skills(),
                                      "review_agent": "claude-code", "mcp": {}})
    write_json(root / "config" / "identity.json", {"name": config["operator_name"], "email": config["operator_email"],
                                                   "other_emails": []})
    write_json(root / "config" / "workspaces.json", {"user": "projects", "github_owner": config["github_owner"]})
    write_json(root / "config" / "exposure.json", {
        "gate_login_host": config["gate_host"],
        "hosts": [{"host": config["gate_host"], "class": "public", "why": "the login gate itself",
                   "owner": "operator", "headers": False},
                  {"host": config["coolify_host"], "class": "private", "why": "Coolify dashboard",
                   "owner": "operator"}]})
    sh("git", "init", "-q", "-b", "main", str(root))
    sh("git", "-C", str(root), "config", "user.name", config["operator_name"])
    sh("git", "-C", str(root), "config", "user.email", config["operator_email"])
    sh("git", "-C", str(root), "add", "-A")
    sh("git", "-C", str(root), "commit", "-q", "-m", f"Start the machine repository for {config['name']}")


def access_done(_: dict) -> bool:
    status = sh("ufw", "status", check=False).stdout
    return "access" in paths.enabled_capabilities() and "Status: active" in status and "443/tcp" in status


def access_run(config: dict) -> None:
    git_identity(config)
    for name in ("commit-authorship", "secrets", "access"):
        if name not in paths.enabled_capabilities():
            steward("capability", "enable", name)
    steward("ssh", "apply", "--operator-approved", "bootstrap: the operator asked to rebuild with Steward (D93)")
    sh("ufw", "default", "deny", "incoming")
    sh("ufw", "default", "allow", "outgoing")
    for rule in (["limit", "22/tcp"], ["allow", "80/tcp"], ["allow", "443/tcp"], ["allow", "443/udp"]):
        sh("ufw", *rule)
    sh("ufw", "--force", "enable")


def git_identity(config: dict) -> None:
    sh("git", "config", "--global", "user.name", config["operator_name"])
    sh("git", "config", "--global", "user.email", config["operator_email"])


def docker_done(_: dict) -> bool:
    return apt_installed("docker-ce") and Path("/etc/docker/daemon.json").is_file()


def docker_run(_: dict) -> None:
    keyring = Path("/etc/apt/keyrings/docker.asc")
    download("https://download.docker.com/linux/ubuntu/gpg", keyring)
    os.chmod(keyring, 0o644)
    arch = sh("dpkg", "--print-architecture").stdout.strip()
    Path("/etc/apt/sources.list.d/docker.list").write_text(
        f"deb [arch={arch} signed-by={keyring}] https://download.docker.com/linux/ubuntu noble stable\n")
    daemon = Path("/etc/docker/daemon.json")
    write_json(daemon, {"ip": "127.0.0.1", "log-driver": "json-file", "log-opts": {"max-size": "10m", "max-file": "3"}})
    sh("apt-get", "update", "-q")
    sh("apt-get", "-y", "-q", "install", "docker-ce", "docker-ce-cli", "containerd.io", "docker-buildx-plugin",
       "docker-compose-plugin")
    sh("systemctl", "enable", "--now", "docker")


def tailscale_done(_: dict) -> bool:
    if not apt_installed("tailscale"):
        return False
    result = sh("tailscale", "status", "--json", check=False)
    return result.returncode == 0 and json.loads(result.stdout or "{}").get("BackendState") == "Running"


def tailscale_run(_: dict) -> None:
    if not apt_installed("tailscale"):
        keyring = Path("/usr/share/keyrings/tailscale-archive-keyring.gpg")
        download("https://pkgs.tailscale.com/stable/ubuntu/noble.noarmor.gpg", keyring)
        download("https://pkgs.tailscale.com/stable/ubuntu/noble.tailscale-keyring.list",
                 Path("/etc/apt/sources.list.d/tailscale.list"))
        sh("apt-get", "update", "-q")
        sh("apt-get", "-y", "-q", "install", "tailscale")
    raise OperatorNeeded("Sign this machine into your tailnet: run `tailscale up` and open the link it prints. "
                         "Then run steward bootstrap again.")


def coolify_done(_: dict) -> bool:
    return container("coolify") is not None and secret_file("coolify-api.token").is_file() \
        and container("coolify-proxy") is not None


def coolify_run(config: dict) -> None:
    if container("coolify") is None:
        source = Path("/data/coolify/source")
        source.mkdir(parents=True, exist_ok=True)
        # The dashboard and its realtime ports stay on the loopback address; people reach them through the gate.
        (source / "docker-compose.custom.yml").write_text(
            "services:\n  coolify:\n    ports: !override\n      - '127.0.0.1:8000:8080'\n"
            "  soketi:\n    ports: !override\n      - '127.0.0.1:6001:6001'\n      - '127.0.0.1:6002:6002'\n")
        if not secret_file("coolify-admin.password").is_file():
            # RootUserSeeder requires mixed case, a digit, and a symbol. token_urlsafe can be only alphanumeric.
            write_secret("coolify-admin.password", secrets.token_urlsafe(24) + "!Aa1")
        installer = state() / "coolify-install.sh"
        digest = download(COOLIFY_INSTALLER, installer)
        sh("bash", str(installer), timeout=3600,
           env={"AUTOUPDATE": "false", "ROOT_USERNAME": config["operator_user"],
                "ROOT_USER_EMAIL": config["operator_email"],
                "ROOT_USER_PASSWORD": read_secret("coolify-admin.password")})
        log(f"coolify installer sha256 {digest}")
    for _ in range(60):
        if sh("curl", "-fsS", "http://127.0.0.1:8000/api/health", check=False).returncode == 0:
            break
        time.sleep(5)
    else:
        raise ConfigError("Coolify did not answer on 127.0.0.1:8000 within five minutes")
    if not secret_file("coolify-api.token").is_file():
        token = tinker("echo App\\Models\\User::find(0)->createToken('steward', ['root'], null, 0)->plainTextToken;")
        if "|" not in token.splitlines()[-1]:
            raise ConfigError("could not create the Coolify API token")
        write_secret("coolify-api.token", token.splitlines()[-1])
    sh("docker", "exec", "coolify-db", "psql", "-U", "coolify", "-d", "coolify", "-c",
       "update instance_settings set is_auto_update_enabled = false, is_api_enabled = true")
    if container("coolify-proxy") is None:
        tinker("App\\Actions\\Proxy\\StartProxy::run(App\\Models\\Server::find(0), async: false);")
    proxy = Path("/data/coolify/proxy/docker-compose.yml")
    if proxy.is_file():
        text = proxy.read_text()
        fixed = (text.replace("- '80:80'", "- '0.0.0.0:80:80'").replace("- '443:443'\n", "- '0.0.0.0:443:443'\n")
                 .replace("- '443:443/udp'", "- '0.0.0.0:443:443/udp'").replace("      - '8080:8080'\n", ""))
        if fixed != text:
            proxy.write_text(fixed)
            sh("docker", "compose", "-f", str(proxy), "up", "-d")


def gate_done(config: dict) -> bool:
    return (Path(os.environ.get("STEWARD_TRAEFIK_DYNAMIC", "/data/coolify/proxy/dynamic")) / "steward-gate.yaml").is_file()


GATE_SCRIPT = """
import os
from authentik.core.models import Application, User
from authentik.flows.models import Flow
from authentik.outposts.models import Outpost
from authentik.policies.models import PolicyBinding
from authentik.providers.proxy.models import ProxyMode, ProxyProvider
admin = User.objects.get(username="akadmin")
admin.set_password(os.environ["ADMIN_PASSWORD"])
admin.save()
authorize = Flow.objects.get(slug="default-provider-authorization-implicit-consent")
invalidate = Flow.objects.get(slug="default-provider-invalidation-flow")
provider, _ = ProxyProvider.objects.update_or_create(name=os.environ["APP_SLUG"], defaults=dict(
    mode=ProxyMode.FORWARD_SINGLE, external_host=os.environ["APP_URL"], cookie_domain=os.environ["COOKIE_DOMAIN"],
    authorization_flow=authorize, invalidation_flow=invalidate))
app, _ = Application.objects.update_or_create(slug=os.environ["APP_SLUG"], defaults=dict(
    name=os.environ["APP_SLUG"], provider=provider))
PolicyBinding.objects.get_or_create(target=app, user=admin, defaults={"order": 0})
outpost = Outpost.objects.get(managed="goauthentik.io/outposts/embedded")
outpost.providers.add(provider)
settings = outpost.config
settings.authentik_host = os.environ["GATE_URL"]
outpost.config = settings
outpost.save()
print("gate ready")
"""


def gate_file(config: dict, server: str) -> str:
    gate, panel = config["gate_host"], config["coolify_host"]
    headers = "".join(f"          - {h}\n" for h in AUTH_HEADERS)
    tls = "      tls:\n        certResolver: letsencrypt\n"
    return (f"# Written by steward bootstrap (D93): the login gate and the Coolify dashboard behind it.\n"
            "http:\n  middlewares:\n    authentik-forward-auth:\n      forwardAuth:\n"
            f"        address: http://{server}:9000/outpost.goauthentik.io/auth/traefik\n"
            f"        trustForwardHeader: true\n        authResponseHeaders:\n{headers}"
            "    steward-redirect-https:\n      redirectScheme:\n        scheme: https\n"
            "  routers:\n"
            f"    steward-gate-http:\n      rule: Host(`{gate}`) || Host(`{panel}`)\n      entryPoints:\n        - http\n"
            "      middlewares:\n        - steward-redirect-https\n      service: authentik-embedded-outpost\n"
            f"    steward-gate:\n      rule: Host(`{gate}`)\n      entryPoints:\n        - https\n"
            f"      service: authentik-embedded-outpost\n{tls}"
            f"    steward-coolify-outpost:\n      rule: Host(`{panel}`) && PathPrefix(`/outpost.goauthentik.io/`)\n"
            f"      entryPoints:\n        - https\n      priority: 100\n      service: authentik-embedded-outpost\n{tls}"
            f"    steward-coolify:\n      rule: Host(`{panel}`)\n      entryPoints:\n        - https\n"
            f"      middlewares:\n        - authentik-forward-auth\n      service: steward-coolify\n{tls}"
            f"    steward-coolify-realtime:\n      rule: Host(`{panel}`) && PathPrefix(`/app`)\n      entryPoints:\n"
            f"        - https\n      priority: 90\n      middlewares:\n        - authentik-forward-auth\n"
            f"      service: steward-coolify-realtime\n{tls}"
            f"    steward-coolify-terminal:\n      rule: Host(`{panel}`) && PathPrefix(`/terminal/ws`)\n"
            f"      entryPoints:\n        - https\n      priority: 90\n      middlewares:\n"
            f"        - authentik-forward-auth\n      service: steward-coolify-terminal\n{tls}"
            "  services:\n"
            f"    authentik-embedded-outpost:\n      loadBalancer:\n        servers:\n          - url: http://{server}:9000\n"
            "    steward-coolify:\n      loadBalancer:\n        servers:\n          - url: http://coolify:8080\n"
            "    steward-coolify-realtime:\n      loadBalancer:\n        servers:\n          - url: http://coolify-realtime:6001\n"
            "    steward-coolify-terminal:\n      loadBalancer:\n        servers:\n          - url: http://coolify-realtime:6002\n")


def gate_run(config: dict) -> None:
    server = container(r"authentik-server-[a-z0-9]+")
    if server is None:
        servers = coolify_api("/servers")
        projects = [p for p in coolify_api("/projects") if p.get("name") == "platform"]
        project = projects[0]["uuid"] if projects else coolify_api("/projects", "POST", {"name": "platform"})["uuid"]
        coolify_api("/services", "POST", {"type": "authentik", "name": "authentik", "project_uuid": project,
                                          "environment_name": "production", "server_uuid": servers[0]["uuid"],
                                          "connect_to_docker_network": True, "instant_deploy": True})
        for _ in range(90):
            server = container(r"authentik-server-[a-z0-9]+")
            healthy = server and "healthy" in sh("docker", "ps", "--filter", f"name={server}", "--format",
                                                 "{{.Status}}", check=False).stdout
            if healthy:
                break
            time.sleep(10)
        else:
            raise ConfigError("Authentik did not become healthy within 15 minutes")
    # Authentik 2026 marks the container healthy before the bootstrap blueprint creates akadmin.
    for _ in range(60):
        ready = sh("docker", "exec", server, "ak", "shell", "-c",
                   "from authentik.core.models import User\n"
                   "print('akadmin-ready' if User.objects.filter(username='akadmin').exists() else 'akadmin-missing')",
                   check=False, timeout=120)
        if "akadmin-ready" in ready.stdout:
            break
        time.sleep(5)
    else:
        raise ConfigError("Authentik did not create the akadmin user")
    if not secret_file("authentik-admin.password").is_file():
        write_secret("authentik-admin.password", secrets.token_urlsafe(24))
    output = sh("docker", "exec", "-e", f"ADMIN_PASSWORD={read_secret('authentik-admin.password')}",
                "-e", "APP_SLUG=coolify", "-e", f"APP_URL=https://{config['coolify_host']}",
                "-e", f"COOKIE_DOMAIN={config['domain']}", "-e", f"GATE_URL=https://{config['gate_host']}",
                server, "ak", "shell", "-c", GATE_SCRIPT, timeout=300).stdout
    if "gate ready" not in output:
        raise ConfigError("configuring Authentik did not finish")
    database = container(r"postgresql-[a-z0-9]+")
    versions = {"coolify": tinker("echo config('constants.coolify.version');").splitlines()[-1],
                "traefik": sh("docker", "inspect", "--format", "{{.Config.Image}}", "coolify-proxy").stdout.strip().rsplit(":", 1)[-1],
                "authentik": sh("docker", "inspect", "--format", "{{.Config.Image}}", server).stdout.strip().rsplit(":", 1)[-1]}
    write_json(paths.config_file("platform"), {"authentik_server": server, "authentik_db": database, "pins": versions,
                                               "gate_users": ["akadmin"]})
    dynamic = Path(os.environ.get("STEWARD_TRAEFIK_DYNAMIC", "/data/coolify/proxy/dynamic"))
    (dynamic / "steward-gate.yaml").write_text(gate_file(config, server))


def agents_done(_: dict) -> bool:
    return all(shutil.which(c) for c in ("claude", "codex", "cursor-agent"))


def agents_run(_: dict) -> None:
    if not shutil.which("claude"):
        installer = state() / "claude-install.sh"
        download("https://claude.ai/install.sh", installer)
        sh("bash", str(installer), CLAUDE_VERSION, timeout=900)
    if not shutil.which("codex"):
        archive = state() / "codex.tar.gz"
        download(CODEX["url"], archive, CODEX["sha256"])
        folder = Path("/opt/steward-tools/codex") / CODEX["version"]
        folder.mkdir(parents=True, exist_ok=True)
        sh("tar", "-xzf", str(archive), "-C", str(folder))
        binary = next(folder.glob("codex*"))
        binary.chmod(0o755)
        link = Path("/usr/local/bin/codex")
        link.unlink(missing_ok=True)
        link.symlink_to(binary)
    if not shutil.which("cursor-agent"):
        installer = state() / "cursor-install.sh"
        download("https://cursor.com/install", installer)
        sh("bash", str(installer), timeout=900)
    for folder in (Path("/root/.local/bin"),):
        for name in ("claude", "cursor-agent"):
            source, link = folder / name, Path("/usr/local/bin") / name
            if source.exists() and not link.exists():
                link.symlink_to(source)


SIGN_INS = [("GitHub", ["gh", "auth", "status"], "gh auth login   (choose GitHub.com, HTTPS, log in with a browser)"),
            ("Claude Code", ["claude", "auth", "status"], "claude   (then /login)"),
            ("Codex", ["codex", "login", "status"], "codex login --device-auth"),
            ("Cursor", ["cursor-agent", "status"], "cursor-agent login")]


def signed_in(check: list[str]) -> bool:
    if not shutil.which(check[0]):
        return False
    result = sh(*check, check=False, timeout=60)
    # cursor-agent status exits 0 even when signed out; its text says which.
    return result.returncode == 0 and "Not logged in" not in result.stdout + result.stderr


def signins_done(_: dict) -> bool:
    return all(signed_in(check) for _, check, _ in SIGN_INS)


def signins_run(_: dict) -> None:
    missing = [f"  {name}: {how}" for name, check, how in SIGN_INS if not signed_in(check)]
    raise OperatorNeeded("Sign in to each of these yourself, then run steward bootstrap again:\n" + "\n".join(missing))


def remote_done(_: dict) -> bool:
    return bool(sh("git", "-C", str(paths.machine_root()), "remote", check=False).stdout.strip())


def remote_run(config: dict) -> None:
    repo = f"{config['github_owner']}/steward-machine-{config['name']}"
    if sh("gh", "repo", "view", repo, check=False).returncode != 0:
        sh("gh", "repo", "create", repo, "--private", "--description", f"Steward machine settings for {config['name']}")
    root = str(paths.machine_root())
    sh("git", "-C", root, "remote", "add", "origin", f"https://github.com/{repo}.git")
    sh("git", "-C", root, "-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential", "push",
       "-u", "origin", "main")


def capabilities_done(_: dict) -> bool:
    return set(CAPABILITIES) <= set(paths.enabled_capabilities())


def capabilities_run(_: dict) -> None:
    for name in CAPABILITIES:
        if name not in paths.enabled_capabilities():
            steward("capability", "enable", name)
    steward("apply", "--install", "--operator-approved", "bootstrap: the operator asked to rebuild with Steward (D93)")


def doctor_done(_: dict) -> bool:
    return (state() / "doctor-passed").is_file()


def doctor_run(_: dict) -> None:
    result = steward("doctor", "--record", check=False)
    if result.returncode != 0:
        raise ConfigError("steward doctor still finds problems:\n" + result.stdout[-3000:])
    (state() / "doctor-passed").write_text(time.strftime("%Y-%m-%dT%H:%M:%SZ\n", time.gmtime()))


STEPS = [
    Step("base", "System updates, automatic security patches, base packages and the projects account", base_done, base_run),
    Step("operator-key", "The operator's SSH key is authorised for root", key_done, key_run),
    Step("agents", "Claude Code, Codex and Cursor", agents_done, agents_run),
    Step("sign-ins", "The operator signs in to GitHub and each agent", signins_done, signins_run),
    Step("machine-repo", "The machine repository at /etc/steward with this machine's settings", machine_done, machine_run),
    Step("access", "Commit authorship, secrets, SSH hardening and the firewall", access_done, access_run),
    Step("tailscale", "Tailscale, signed in by the operator", tailscale_done, tailscale_run),
    Step("docker", "Docker from its signed repository, containers bound to 127.0.0.1 by default", docker_done, docker_run),
    Step("coolify", "Coolify with auto-update off, its dashboard ports private, an API token, the proxy", coolify_done, coolify_run),
    Step("gate", "Authentik as the login gate, Coolify's dashboard behind it, versions pinned", gate_done, gate_run),
    Step("machine-remote", "The machine repository on a private GitHub repository (D95)", remote_done, remote_run),
    Step("capabilities", "Every capability enabled and the agents' policy, hooks and plugins installed", capabilities_done, capabilities_run),
    Step("doctor", "steward doctor passes", doctor_done, doctor_run),
]
