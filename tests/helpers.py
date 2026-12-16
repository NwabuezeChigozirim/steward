import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STEWARD = ROOT / "bin" / "steward"
sys.path.insert(0, str(ROOT / "lib"))
# steward run points STEWARD_HOME at the installed copy; the tests are about this one.
os.environ.pop("STEWARD_HOME", None)

VALID_HEADER = """#!/usr/bin/env bash
# @command  {name}
# @summary  Show something useful
# @writes   no
# @risk     low
#
# Usage: steward {name}
echo "ran {name} $*"
"""

CHECK_HEADER = """#!/usr/bin/env bash
# @check    {name}
# @summary  Check something for the tests
#
# A test check.
"""


class Machine:
    """A temporary machine repository with its own commands directory."""

    def __init__(self):
        self._dir = tempfile.TemporaryDirectory()
        self.etc = Path(self._dir.name) / "etc"
        self.etc.mkdir()
        self.commands = self.etc / "commands"
        self.commands.mkdir()
        self.checks = self.etc / "rules" / "checks"
        self.home = Path(self._dir.name) / "home"
        self.home.mkdir()
        self.state = Path(self._dir.name) / "state"
        self.backups = Path(self._dir.name) / "backups"
        self.workspaces = Path(self._dir.name) / "workspaces"
        self.workspaces.mkdir()

    def add_check(self, name: str, body: str) -> Path:
        self.checks.mkdir(parents=True, exist_ok=True)
        path = self.checks / name
        path.write_text(CHECK_HEADER.format(name=name) + body, encoding="utf-8")
        path.chmod(0o755)
        return path

    def config(self, name: str, text: str) -> Path:
        path = self.etc / "config" / f"{name}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def add(self, name: str, content: str | None = None, executable: bool = True) -> Path:
        path = self.commands / name
        path.write_text(content if content is not None else VALID_HEADER.format(name=name), encoding="utf-8")
        path.chmod(0o755 if executable else 0o644)
        return path

    def run(self, *args: str, cwd: Path | None = None, extra_env: dict | None = None) -> subprocess.CompletedProcess:
        env = dict(os.environ, STEWARD_ETC=str(self.etc), STEWARD_ADMIN_HOME=str(self.home),
                   STEWARD_STATE=str(self.state), STEWARD_BACKUPS=str(self.backups),
                   STEWARD_WORKSPACES=str(self.workspaces))
        env.pop("STEWARD_HOME", None)
        env.update(extra_env or {})
        return subprocess.run([str(STEWARD), *args], capture_output=True, text=True, env=env, timeout=30,
                              cwd=str(cwd) if cwd else None)

    def close(self):
        self._dir.cleanup()
