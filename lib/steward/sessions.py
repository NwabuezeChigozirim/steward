"""What Steward remembers about one agent session between hook calls (D110, D111).

<state>/sessions/<agent>-<session>.json, readable only by root:

    {"waiting": false, "since": "", "brief": "", "agreed": "", "touched": ["/path", ...], "told": ["/path", ...],
     "rules": ["<agent id>/coolify", ...]}

waiting: a recount was asked for and the operator has not given the go-ahead. brief: the recount waiting for
that go-ahead. agreed: the last recount the operator approved. touched: files the agent changed. told: the
unfinished files it was already reminded about. rules: the on-demand rules each agent of the session has seen (D123).
"""

import contextlib
import fcntl
import json
import os
import re
import time
from pathlib import Path

from steward import paths

EMPTY = {"waiting": False, "since": "", "brief": "", "agreed": "", "touched": [], "told": [], "rules": []}
KEEP_DAYS = 30
MAX_PATHS = 300


def root() -> Path:
    return paths.state_root() / "sessions"


def _file(agent: str, session: str) -> Path:
    return root() / f"{agent}-{re.sub(r'[^A-Za-z0-9._-]', '_', session)[:80]}.json"


def load(agent: str, session: str) -> dict:
    """The session's state; the empty state when there is none or it cannot be read."""
    if not session:
        return dict(EMPTY)
    try:
        data = json.loads(_file(agent, session).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return dict(EMPTY)
    if not isinstance(data, dict):
        return dict(EMPTY)
    return {key: data[key] if isinstance(data.get(key), type(value)) else value for key, value in EMPTY.items()}


@contextlib.contextmanager
def change(agent: str, session: str):
    """Load, let the caller change, and save the state; hooks of parallel tool calls take turns."""
    if not session:
        yield dict(EMPTY)
        return
    root().mkdir(parents=True, exist_ok=True)
    os.chmod(root(), 0o700)
    path = _file(agent, session)
    with open(os.open(root() / ".lock", os.O_WRONLY | os.O_CREAT, 0o600), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = load(agent, session)
        before = json.dumps(state)
        yield state
        state["touched"], state["told"] = state["touched"][-MAX_PATHS:], state["told"][-MAX_PATHS:]
        if json.dumps(state) != before:
            temporary = path.with_name(f".{path.name}.tmp")
            with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as handle:
                json.dump(state, handle, ensure_ascii=False)
            os.replace(temporary, path)


def prune() -> None:
    cutoff = time.time() - KEEP_DAYS * 86400
    for path in root().glob("*.json") if root().is_dir() else []:
        with contextlib.suppress(OSError):
            if path.stat().st_mtime < cutoff:
                path.unlink()
