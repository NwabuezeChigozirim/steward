"""Guards: checks that block an agent's action before it runs (design section 7).

A guard is one Python file in core/guards/, capabilities/<name>/guards/ or the machine repository's
rules/guards/. It defines:

    NAME = "<file name without .py>"
    SUMMARY = "<one line, capital first, no full stop>"
    KINDS = {"shell", "edit", "question", "mcp", "other"}   # tool kinds it looks at
    def check(event) -> str | None:                          # a denial message that names the right way, or None

Guards guide agents and catch mistakes; they are not a security boundary.
"""

import importlib.util
from dataclasses import dataclass, field
from pathlib import Path

from steward import paths
from steward.commands import name_problems, summary_problems
from steward.hookio import HookEvent

TOOL_KINDS = {"shell", "edit", "question", "mcp", "other"}


@dataclass
class Guard:
    name: str
    path: Path
    source: str
    summary: str = ""
    kinds: set = field(default_factory=set)
    check: object = None
    problems: list[str] = field(default_factory=list)

    @property
    def valid(self) -> bool:
        return not self.problems


def guard_roots() -> list[tuple[str, Path]]:
    roots = [("machine", paths.machine_root() / "rules" / "guards")]
    capabilities = paths.framework_root() / "capabilities"
    if capabilities.is_dir():
        for capability in sorted(p for p in capabilities.iterdir() if p.is_dir()):
            roots.append((f"capability:{capability.name}", capability / "guards"))
    roots.append(("core", paths.framework_root() / "core" / "guards"))
    return roots


def load(path: Path, source: str) -> Guard:
    guard = Guard(name=path.stem, path=path, source=source)
    guard.problems += name_problems(path.stem)
    try:
        spec = importlib.util.spec_from_file_location(f"steward_guard_{path.stem.replace('-', '_')}", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    except Exception as error:  # a broken guard must not break the hook
        guard.problems.append(f"cannot load: {type(error).__name__}: {error}")
        return guard
    if getattr(module, "NAME", None) != path.stem:
        guard.problems.append(f"NAME must be '{path.stem}'")
    guard.summary = getattr(module, "SUMMARY", "")
    guard.problems += summary_problems(guard.summary) if isinstance(guard.summary, str) else ["SUMMARY must be text"]
    kinds = getattr(module, "KINDS", None)
    if not isinstance(kinds, (set, frozenset)) or not kinds or not kinds <= TOOL_KINDS:
        guard.problems.append(f"KINDS must be a non-empty set drawn from {sorted(TOOL_KINDS)}")
    else:
        guard.kinds = set(kinds)
    guard.check = getattr(module, "check", None)
    if not callable(guard.check):
        guard.problems.append("check(event) must be defined")
    return guard


def discover() -> list[Guard]:
    found = []
    for source, directory in guard_roots():
        if directory.is_dir():
            for path in sorted(directory.glob("*.py")):
                if not path.name.startswith(("_", ".")):
                    found.append(load(path, source))
    return found


def evaluate(event: HookEvent, guards: list[Guard]) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """Return (denials, errors), each a list of (guard name, message)."""
    denials, errors = [], []
    for guard in guards:
        if not guard.valid:
            errors.append((guard.name, "; ".join(guard.problems)))
            continue
        if event.kind not in guard.kinds:
            continue
        try:
            message = guard.check(event)
        except Exception as error:
            errors.append((guard.name, f"{type(error).__name__}: {error}"))
            continue
        if message:
            denials.append((guard.name, message))
    return denials, errors
