"""Safe-apply (D53, D57): change files that could lock everyone out, with an automatic way back.

1. back up every file that will change
2. write the new contents
3. validate (for example `sshd -t`); on failure restore at once
4. arm a revert that restores the backups after N seconds unless cancelled (a systemd timer)
5. apply (for example reload ssh)
6. verify the real behaviour; on failure restore at once
7. cancel the revert: the change stays

Commands are lists of argv lists, so callers and tests choose what runs.
"""

import os
import shlex
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from steward import paths


@dataclass
class Plan:
    name: str
    files: dict[Path, str | None]
    validate: list[list[str]] = field(default_factory=list)
    apply: list[list[str]] = field(default_factory=list)
    restore_commands: list[list[str]] = field(default_factory=list)
    verify: Callable[[], list[str]] | None = None
    revert_after: int = 300


@dataclass
class Outcome:
    ok: bool
    steps: list[str]
    backup: Path | None = None


def describe(plan: Plan) -> list[str]:
    lines = []
    for path, content in plan.files.items():
        current = path.read_text(encoding="utf-8") if path.is_file() else None
        if content is None:
            lines.append(f"remove {path}" if current is not None else f"leave {path} absent")
        elif current == content:
            lines.append(f"keep {path} (unchanged)")
        else:
            lines.append(f"{'write' if current is None else 'replace'} {path}:")
            lines += [f"    {line}" for line in content.splitlines()]
    lines += [f"validate: {shlex.join(c)}" for c in plan.validate]
    lines.append(f"arm automatic revert after {plan.revert_after} seconds")
    lines += [f"apply: {shlex.join(c)}" for c in plan.apply]
    lines.append("verify, then cancel the revert")
    return lines


def _run(commands: list[list[str]]) -> str | None:
    for command in commands:
        result = subprocess.run(command, capture_output=True, text=True, timeout=120)
        if result.returncode != 0:
            return f"{shlex.join(command)} failed: {(result.stderr or result.stdout).strip()[-300:]}"
    return None


def _restore_script(plan: Plan, backup: Path) -> Path:
    lines = ["#!/bin/sh", f"# Steward safe-apply revert for {plan.name}"]
    for path in plan.files:
        saved = backup / "files" / path.relative_to("/") if path.is_absolute() else backup / "files" / path
        if saved.exists():
            lines.append(f"cp -p {shlex.quote(str(saved))} {shlex.quote(str(path))}")
        else:
            lines.append(f"rm -f {shlex.quote(str(path))}")
    lines += [shlex.join(c) for c in plan.restore_commands]
    script = backup / "revert.sh"
    script.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.chmod(script, 0o700)
    return script


def run(plan: Plan, arm: Callable[[Path, int], str | None] | None = None,
        disarm: Callable[[], None] | None = None) -> Outcome:
    """Apply a plan. `arm(script, seconds)` schedules the revert and returns an error or None;
    the default uses a systemd timer named steward-revert-<name>."""
    unit = f"steward-revert-{plan.name}"
    arm = arm or (lambda script, seconds: _run([["systemd-run", "--quiet", f"--unit={unit}",
                                                  f"--on-active={seconds}", str(script)]]))
    disarm = disarm or (lambda: subprocess.run(["systemctl", "stop", f"{unit}.timer"], capture_output=True))
    steps = []
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    backup = paths.backups_root() / "safe-apply" / f"{plan.name}-{stamp}-{os.getpid()}-{time.monotonic_ns() % 100000}"
    backup.mkdir(parents=True, exist_ok=False)
    os.chmod(backup, 0o700)
    for path in plan.files:
        if path.is_file():
            saved = backup / "files" / (path.relative_to("/") if path.is_absolute() else path)
            saved.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, saved)
    script = _restore_script(plan, backup)
    steps.append(f"backed up to {backup}")

    def restore(reason: str) -> Outcome:
        subprocess.run([str(script)], capture_output=True, timeout=120)
        steps.append(f"restored the previous state: {reason}")
        return Outcome(False, steps, backup)

    for path, content in plan.files.items():
        if content is None:
            path.unlink(missing_ok=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_name(f".{path.name}.steward-new")
            temporary.write_text(content, encoding="utf-8")
            if path.exists():
                shutil.copymode(path, temporary)
            os.replace(temporary, path)
    steps.append(f"wrote {len(plan.files)} file(s)")
    problem = _run(plan.validate)
    if problem:
        return restore(problem)
    steps.append("validated")
    problem = arm(script, plan.revert_after)
    if problem:
        return restore(f"could not arm the automatic revert ({problem}); not applying without a way back")
    steps.append(f"automatic revert armed for {plan.revert_after} seconds")
    problem = _run(plan.apply)
    if problem:
        disarm()
        return restore(problem)
    steps.append("applied")
    try:
        failures = plan.verify() if plan.verify else []
    except Exception as error:  # a check that breaks has not shown that the change is safe
        failures = [f"the check itself failed ({type(error).__name__}: {str(error)[:200]})"]
    if failures:
        disarm()
        return restore("verification failed: " + "; ".join(failures))
    disarm()
    steps.append("verified; automatic revert cancelled")
    return Outcome(True, steps, backup)
