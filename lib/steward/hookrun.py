"""The logic behind every agent hook. Called by bin/steward-hook (what the agents run) and by steward hook.

Exit 2 means "block" to every agent, so this module returns 2 only for a guard's denial. Anything
else that goes wrong returns 1, which all three agents treat as "carry on".
"""

import json
import os
import re
import sys

from steward import agents, decisions, events, guards, paths, review, secretsindex, todos
from steward.hookio import AGENTS, EVENTS, context_output, parse
from steward.shell import approved

BLOCK = 2
CORRECTION = re.compile(
    r"(?i)(^\s*(no|nope|stop|wrong|undo|revert)\b|^\s*(don'?t|do not)\b|\bthat'?s (not|wrong)\b|\bnot what i\b|"
    r"\bi (told|said|asked) you\b|\bwhy (did|are) you\b|\byou (shouldn'?t|didn'?t|should not)\b)")


def todo_summary(cwd: str = "") -> str:
    parts = []
    open_items, due = 0, 0
    for scope in todos.all_scopes():
        items, _ = todos.scan(scope)
        for todo in items:
            if todo.data["status"] == "open":
                open_items += 1
                due += todo.due
    if open_items:
        parts.append(f"{open_items} open to-dos" + (f", {due} due" if due else "") + ": steward todo list --all")
    last = paths.state_root() / "doctor" / "last.json"
    if last.is_file():
        import json as _json
        import time as _time
        try:
            record = _json.loads(last.read_text())
            hours = int((_time.time() - record["time"]) // 3600)
            problems = record["counts"].get("fail", 0) + record["counts"].get("error", 0)
            if problems:
                names = ", ".join(p["check"] for p in record["problems"][:4])
                parts.append(f"doctor ({hours}h ago): {problems} checks found problems ({names}): steward doctor")
            if hours > 24:
                parts.append(f"doctor has not run for {hours} hours")
        except (ValueError, KeyError, OSError):
            pass
    after_reboot = paths.state_root() / "health" / "post-reboot.json"
    if after_reboot.is_file():
        try:
            import json as _json
            result = _json.loads(after_reboot.read_text())
            if result.get("problems"):
                parts.append(f"after the last reboot: {len(result['problems'])} problems: steward reboot --status")
        except (ValueError, OSError):
            pass
    try:
        waiting = [e for e in review.ledger().values() if e["status"] in ("proposed", "broken")]
    except Exception:  # the session line must never fail
        waiting = []
    if waiting:
        parts.append(f"{len(waiting)} rule proposals wait for the operator: steward review digest")
    if secretsindex.index_file().is_file():
        try:
            owed = len(secretsindex.owed(secretsindex.load()))
        except secretsindex.SecretError:
            owed = 0
            parts.append("the secrets index is invalid: steward doctor secrets-index")
        if owed:
            parts.append(f"{owed} secrets owe a rotation: steward secret list --exposed")
    if "exposure" in paths.enabled_capabilities():
        from steward import exposure
        try:
            config = exposure.load()
            today = todos.today()
            expired = [h for h in config["hosts"] + config["ports"] if h["until"] and h["until"] < today]
            if expired:
                parts.append(f"{len(expired)} exposures past their until date: steward exposure status")
        except Exception:
            parts.append("exposure.json is invalid: steward exposure status")
    if "workspaces" in paths.enabled_capabilities() and cwd:
        from pathlib import Path
        from steward import workspaces
        try:
            relative = Path(cwd).resolve().relative_to(paths.workspaces_root().resolve())
            project = paths.workspaces_root() / relative.parts[0]
            config = workspaces.settings()
            state = workspaces.git_state(project)
            notes = []
            if (state.get("uncommitted_days") or 0) > config["stale_days"]:
                notes.append(f"uncommitted work {int(state['uncommitted_days'])} days old")
            if (state.get("unpushed_days") or 0) > config["stale_days"]:
                notes.append(f"{state['unpushed']} commits unpushed for {int(state['unpushed_days'])} days")
            if notes:
                parts.append(f"this project ({project.name}) has " + " and ".join(notes))
        except (ValueError, IndexError, OSError, Exception):
            pass
    if "access" in paths.enabled_capabilities():
        from steward import access
        new_sources = len(access.load_seen().get("unacknowledged", []))
        if new_sources:
            parts.append(f"{new_sources} SSH logins from new addresses: steward access logins")
    return ("Steward: " + "; ".join(parts)) if parts else ""


def session_start(agent: str, event, dry_run: bool) -> int:
    if not dry_run:
        decisions.prune_answers()
        env_file = os.environ.get("CLAUDE_ENV_FILE") if agent == "claude-code" else None
        if env_file:
            with open(env_file, "a", encoding="utf-8") as handle:
                handle.write(f"export STEWARD_AGENT={agent}\n")
                handle.writelines(agents.claude_bearer_exports())
    summary = todo_summary(event.cwd)
    if agent == "cursor":
        env = {"STEWARD_AGENT": agent}
        if not dry_run:
            env.update(agents.bearer_values())
        output = {"env": env}
        if summary:
            output["additional_context"] = summary
        print(json.dumps(output))
    elif summary:
        print(context_output(agent, "session-start", summary))
    return 0


def before_tool(agent: str, event, dry_run: bool) -> int:
    found = guards.discover()
    denials, errors = guards.evaluate(event, found)
    if not dry_run:
        for name, problem in errors:
            events.record("hook-error", agent, f"guard {name}: {problem}", guard=name, cwd=event.cwd,
                          session=event.session)
        for guard in found:
            if guard.valid and event.kind == "shell" and approved(event.command, guard.name):
                events.record("override", agent, event.command, guard=guard.name, cwd=event.cwd,
                              session=event.session)
    if not denials:
        if dry_run:
            print("allow")
        return 0
    name, message = denials[0]
    if dry_run:
        print(f"would block ({name}): {message}")
        return 0
    events.record("blocked", agent, f"{event.tool}: {event.command or ' '.join(event.paths)}", guard=name,
                  cwd=event.cwd, session=event.session)
    print(f"Blocked by Steward guard '{name}': {message}", file=sys.stderr)
    return BLOCK


def after_tool(agent: str, event, dry_run: bool) -> int:
    if event.kind == "question" and not dry_run:
        decisions.record_answer(agent, event.session, event.tool_input, event.tool_output)
    # Cursor and Grok report a command that failed here; only a call that never ran reaches tool-failed.
    if agent in ("cursor", "grok") and event.kind == "shell":
        result = event.tool_output
        try:
            result = json.loads(result) if isinstance(result, str) else result
            code = result.get("exitCode", result.get("exit_code"))
        except (ValueError, AttributeError):
            code = None
        if code not in (None, 0) and not dry_run:
            events.record("tool-failed", agent, f"exit {code}: {event.command}", cwd=event.cwd,
                          session=event.session)
    return 0


def tool_failed(agent: str, event, dry_run: bool) -> int:
    error = str(event.raw.get("error_message") or event.raw.get("error") or "")
    if error.startswith("Hook blocked") or dry_run:
        return 0
    events.record("tool-failed", agent, f"{event.tool}: {event.command or ' '.join(event.paths)} -> {error}",
                  cwd=event.cwd, session=event.session)
    return 0


def prompt(agent: str, event, dry_run: bool) -> int:
    if event.prompt and CORRECTION.search(event.prompt[:400]) and not dry_run:
        events.record("correction", agent, event.prompt, cwd=event.cwd, session=event.session)
    return 0


HANDLERS = {"session-start": session_start, "prompt": prompt, "before-tool": before_tool,
            "after-tool": after_tool, "tool-failed": tool_failed, "session-end": lambda a, e, d: 0}


def main(args: list[str]) -> int:
    dry_run = "--dry-run" in args
    args = [a for a in args if a != "--dry-run"]
    if len(args) != 3 or args[0] != "--agent" or args[1] not in AGENTS or args[2] not in EVENTS:
        print("steward hook: usage: steward hook --agent claude-code|codex|cursor|grok <event> [--dry-run]",
              file=sys.stderr)
        return 1
    agent, name = args[1], args[2]
    try:
        event = parse(agent, name, sys.stdin.read())
        return HANDLERS[name](agent, event, dry_run)
    except Exception as error:
        try:
            events.record("hook-error", agent, f"{name}: {type(error).__name__}: {error}")
        except Exception:
            pass
        print(f"steward hook: internal error, allowing: {type(error).__name__}", file=sys.stderr)
        return 1

