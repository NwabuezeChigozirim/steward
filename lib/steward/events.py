"""The shared mistake log (design section 11): one redacted JSON line per event, for every agent."""

import json
import os
import time
from pathlib import Path

from steward import paths
from steward.redact import redact

KINDS = ("blocked", "override", "tool-failed", "correction", "manual", "hook-error")


def events_root() -> Path:
    return paths.state_root() / "events"


def record(kind: str, agent: str, summary: str, *, guard: str | None = None, cwd: str = "",
           session: str = "") -> dict:
    if kind not in KINDS:
        raise ValueError(f"unknown event kind {kind}")
    entry = {"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "kind": kind, "agent": agent,
             "guard": guard, "summary": redact(summary), "cwd": redact(cwd, 160), "session": session[:64]}
    root = events_root()
    root.mkdir(parents=True, exist_ok=True)
    os.chmod(root, 0o700)
    path = root / f"{time.strftime('%Y-%m', time.gmtime())}.jsonl"
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry


def read_all() -> list[dict]:
    root = events_root()
    entries = []
    if root.is_dir():
        for path in sorted(root.glob("*.jsonl")):
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    entries.append(json.loads(line))
    return entries


def record_anywhere(kind: str, agent: str, summary: str, **fields) -> None:
    """Record an event; when the event log is not writable (a hook run by an unprivileged account),
    send it to the system journal with the tag steward-event instead. Never raises."""
    import subprocess
    try:
        record(kind, agent, summary, **fields)
    except OSError:
        entry = json.dumps({"kind": kind, "agent": agent, "summary": redact(summary), **fields})
        try:
            subprocess.run(["logger", "-t", "steward-event", entry], timeout=5, check=False)
        except (OSError, subprocess.SubprocessError):
            pass
