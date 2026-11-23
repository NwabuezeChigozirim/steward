import os
from pathlib import Path


def framework_root() -> Path:
    override = os.environ.get("STEWARD_HOME")
    if override:
        return Path(override)
    return Path(__file__).resolve().parents[2]


def machine_root() -> Path:
    return Path(os.environ.get("STEWARD_ETC", "/etc/steward"))


def command_roots() -> list[tuple[str, Path]]:
    roots = [("machine", machine_root() / "commands")]
    capabilities = framework_root() / "capabilities"
    if capabilities.is_dir():
        for capability in sorted(p for p in capabilities.iterdir() if p.is_dir()):
            roots.append((f"capability:{capability.name}", capability / "commands"))
    roots.append(("core", framework_root() / "core" / "commands"))
    return roots
