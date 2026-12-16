import re

from steward import exposure
from steward.config import ConfigError
from steward.shell import approved, calls

NAME = "public-port"
SUMMARY = "Containers publish no port on public addresses unless it is declared public"
KINDS = {"shell"}
OVERRIDABLE = True


def declared() -> set[tuple[str, int]]:
    try:
        return {(d["proto"], d["port"]) for d in exposure.load()["ports"]}
    except ConfigError:
        return set()


def published(args: list[str]) -> list[str]:
    values = []
    for index, word in enumerate(args):
        if word in ("-p", "--publish") and index + 1 < len(args):
            values.append(args[index + 1])
        elif word.startswith("--publish="):
            values.append(word.split("=", 1)[1])
        elif re.fullmatch(r"-[dit]+p", word) and index + 1 < len(args):
            values.append(args[index + 1])
        elif re.fullmatch(r"-p\S+", word):
            values.append(word[2:])
    return values


def check(event):
    if approved(event.command, NAME):
        return None
    public = declared()
    for call in calls(event.command, event.cwd):
        name, args = call.name, call.args
        if args[:1] == ["container"]:
            args = args[1:]
        if name not in ("docker", "podman") or not args or args[0] not in ("run", "create"):
            continue
        if "-P" in args or "--publish-all" in args:
            return "--publish-all exposes every port on all addresses. Publish only what you need, on 127.0.0.1."
        if {"--network=host", "--net=host"} & set(args) or any(
                a in ("--network", "--net") and args[i + 1:i + 2] == ["host"] for i, a in enumerate(args)):
            return ("Host networking exposes every port the container opens. Use a Docker network and publish "
                    "only declared ports.")
        for value in published(args):
            spec, _, proto = value.partition("/")
            parts = spec.rsplit(":", 2) if not spec.startswith("[") else [spec]
            host_ip = parts[0] if len(parts) == 3 else ""
            host_port = parts[-2] if len(parts) >= 2 else ""
            if host_ip in ("127.0.0.1", "::1", "[::1]", "localhost"):
                continue
            if host_port.isdigit() and (proto or "tcp", int(host_port)) in public:
                continue
            return (f"-p {value} publishes on all addresses, and a Docker-published port ignores the firewall. "
                    "Use -p 127.0.0.1:<host>:<container>, or declare the port in config/exposure.json with a "
                    f"reason. If the operator approved this exact command, run it prefixed with "
                    f"STEWARD_APPROVED={NAME}; the override is logged.")
    return None
