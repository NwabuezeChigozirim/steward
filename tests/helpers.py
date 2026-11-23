import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STEWARD = ROOT / "bin" / "steward"
sys.path.insert(0, str(ROOT / "lib"))

VALID_HEADER = """#!/usr/bin/env bash
# @command  {name}
# @summary  Show something useful
# @writes   no
# @risk     low
#
# Usage: steward {name}
echo "ran {name} $*"
"""


class Machine:
    """A temporary machine repository with its own commands directory."""

    def __init__(self):
        self._dir = tempfile.TemporaryDirectory()
        self.etc = Path(self._dir.name) / "etc"
        self.etc.mkdir()
        self.commands = self.etc / "commands"
        self.commands.mkdir()

    def add(self, name: str, content: str | None = None, executable: bool = True) -> Path:
        path = self.commands / name
        path.write_text(content if content is not None else VALID_HEADER.format(name=name), encoding="utf-8")
        path.chmod(0o755 if executable else 0o644)
        return path

    def run(self, *args: str) -> subprocess.CompletedProcess:
        env = dict(os.environ, STEWARD_ETC=str(self.etc))
        env.pop("STEWARD_HOME", None)
        return subprocess.run([str(STEWARD), *args], capture_output=True, text=True, env=env, timeout=30)

    def close(self):
        self._dir.cleanup()
