"""Installing what `steward apply` renders (design section 8): the enforcement layer at each agent's
machine-level locations and the native plugin for each agent.

Existing files are backed up before they are replaced. STEWARD_INSTALL_ROOT prefixes every absolute target,
for tests and for preparing a machine image.
"""

import json
import os
import shutil
import time
from pathlib import Path

from steward import paths, render


def install_root() -> Path:
    return Path(os.environ.get("STEWARD_INSTALL_ROOT", "/"))


def live_path(target: str) -> Path:
    return install_root() / target.lstrip("/")


def live() -> bool:
    """True when the agents on this machine run on the files apply installed. A command pointed at another
    machine repository (a test, a trial) must never rewrite the real ones."""
    here = "STEWARD_INSTALL_ROOT" in os.environ or paths.machine_root() == Path("/etc/steward")
    return here and live_path(render.POLICY_TARGET).is_file()


def backup_dir() -> Path:
    return paths.backups_root() / "apply" / time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())


def _backup(path: Path, folder: Path) -> None:
    if not (path.exists() or path.is_symlink()):
        return
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o700)  # copies keep their own modes, so the folder keeps them private
    copy = folder / str(path).lstrip("/")
    copy.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        os.symlink(os.readlink(path), copy)
    elif path.is_dir():
        shutil.copytree(path, copy, symlinks=True)
    else:
        shutil.copy2(path, copy)


def _write(path: Path, content: str, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.steward-tmp")
    temporary.write_text(content, encoding="utf-8")
    os.chmod(temporary, mode)
    if path.is_symlink() or path.is_dir():
        path.unlink() if path.is_symlink() else shutil.rmtree(path)
    os.replace(temporary, path)


def enforcement(artifacts: list[render.Artifact], folder: Path) -> list[str]:
    """Write every artifact that has a live target; returns what changed."""
    changed = []
    for artifact in artifacts:
        if artifact.target is None:
            continue
        state, _ = render.live_state(render.Artifact(**{**artifact.__dict__, "target": str(live_path(artifact.target))}))
        if state == "same":
            continue
        path = live_path(artifact.target)
        _backup(path, folder)
        if artifact.link is not None:
            if path.exists() or path.is_symlink():
                path.unlink() if not path.is_dir() or path.is_symlink() else shutil.rmtree(path)
            path.parent.mkdir(parents=True, exist_ok=True)
            os.symlink(artifact.link, path)
        else:
            _write(path, artifact.content)
        changed.append(artifact.target)
    return changed


def plugins(artifacts: list[render.Artifact], agents_list: list[str], home: Path, folder: Path) -> list[str]:
    """Stage each agent's plugin tree under the state directory and register it where the agent looks."""
    store = live_path(str(paths.state_root() / "plugins"))
    staged = [a for a in artifacts if a.target is None and a.staged.startswith("plugins/")]
    if store.exists():
        _backup(store, folder)
        shutil.rmtree(store)
    render.write_tree(staged, store.parent)
    home = live_path(str(home))
    done = []
    if "claude-code" in agents_list:
        settings_path = home / ".claude" / "settings.json"
        try:
            settings = json.loads(settings_path.read_text(encoding="utf-8")) if settings_path.is_file() else {}
        except ValueError:
            raise ValueError(f"{settings_path} is not valid JSON; fix it before installing") from None
        _backup(settings_path, folder)
        market = str(paths.state_root() / "plugins" / "claude-code")
        settings.setdefault("extraKnownMarketplaces", {})["steward-local"] = {
            "source": {"source": "directory", "path": market}}
        settings.setdefault("enabledPlugins", {})["steward@steward-local"] = True
        _write(settings_path, json.dumps(settings, indent=2) + "\n", 0o600)
        done.append(f"claude-code: marketplace steward-local at {market}, plugin enabled")
    for agent, target in (("codex", home / ".codex" / "plugins" / "cache" / "steward-local" / "steward"),
                          ("cursor", home / ".cursor" / "plugins" / "local" / "steward")):
        if agent not in agents_list:
            continue
        _backup(target, folder)
        if target.exists():
            shutil.rmtree(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(store / agent / "steward", target)
        done.append(f"{agent}: plugin copied to {target}")
    return done
