"""The logic behind every agent hook. Called by bin/steward-hook (what the agents run) and by steward hook.

Exit 2 means "block" to every agent, so this module returns 2 only for a guard's denial. Anything
else that goes wrong returns 1, which all three agents treat as "carry on".
"""

import json
import os
import re
import sys
import time

from steward import (agents, decisions, events, finish, guards, habits, paths, recount, review, rules, secretsindex,
                     sessions, todos)
from steward.hookio import AGENTS, EVENTS, context_output, parse
from steward.redact import scrub
from steward.shell import approved, calls, join_cwd, written

BLOCK = 2
CORRECTION = re.compile(
    r"(?i)(^\s*(no|nope|stop|wrong|undo|revert)\b|^\s*(don'?t|do not)\b|\bthat'?s (not|wrong)\b|\bnot what i\b|"
    r"\bi (told|said|asked) you\b|\bwhy (did|are) you\b|\bwhy (didn'?t|aren'?t|haven'?t) you\b|"
    r"\byou (shouldn'?t|didn'?t|should not|should(n'?t)? have|were supposed|keep|kept|forgot|missed|ignored|misunder\w+)\b|"
    r"^\W*i (don'?t|do not|didn'?t) (like|want|ask|mean)\b|\bthat is wrong\b|\bi (already|never) (told|said|asked)\b|"
    r"\b(happened|happening|done this|same (mistake|issue|problem|thing)) (again|multiple times|many times|before)\b)")
CORRECTED = ("Steward: this message may be correcting something you did. If it is, put it right, and log what went wrong "
             "and the right way with steward mistake \"<...>\". If it is not, ignore this note.")
# Codex and Claude Code put a prompt hook's text in front of the model; Cursor and Grok drop it.
READS_PROMPT_CONTEXT = ("claude-code", "codex")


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
    try:
        repeated = len(habits.due(habits.load()))
        late = review.overdue()
    except Exception:
        repeated, late = 0, ""
    if repeated:
        parts.append(f"{repeated} things the operator keeps asking for could be built in, tell them: steward review digest")
    if late:
        parts.append(f"{late}: steward doctor mistake-review")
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
        sessions.prune()
        habits.prune()
        env_file = os.environ.get("CLAUDE_ENV_FILE") if agent == "claude-code" else None
        if env_file:
            with open(env_file, "a", encoding="utf-8") as handle:
                handle.write(f"export STEWARD_AGENT={agent}\n")
                handle.writelines(agents.claude_bearer_exports())
    summary = todo_summary(event.cwd)
    state = sessions.load(agent, event.session)
    if event.raw.get("source") == "compact" and not dry_run:  # the rules it read may not have survived the summary
        with sessions.change(agent, event.session) as saved:
            saved["rules"] = []
    if agent in READS_PROMPT_CONTEXT and event.raw.get("source") in ("compact", "resume"):
        if state["waiting"] and state["brief"]:
            summary += f"\n\n{recount.WAITING}\n\n{state['brief']}"
        elif state["agreed"]:
            summary += f"\n\n{recount.AGREED}{state['agreed']}"
        summary = summary.strip()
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


def unseen_rules(agent: str, event, dry_run: bool) -> str:
    """The rules this tool call needs and the session has not seen, marked as seen. A subagent starts without them."""
    if not event.session:
        return ""  # nothing could remember that they were shown, so they would be shown for ever
    using, asking = rules.used(event)
    if not using and not asking:
        return ""
    who = str(event.raw.get("agent_id") or "")
    with sessions.change(agent, "" if dry_run else event.session) as state:
        missing = {name for name in using - asking if f"{who}/{name}" not in state["rules"]}
        state["rules"] = sorted({*state["rules"], *(f"{who}/{name}" for name in using | asking)})
    return rules.first_use(missing) if missing else ""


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
        unseen = unseen_rules(agent, event, dry_run)
        if dry_run:
            print(f"would show rules first: {unseen}" if unseen else "allow")
        elif unseen:  # not a mistake, so nothing is logged
            print(unseen, file=sys.stderr)
            return BLOCK
        return 0
    name, message = denials[0]
    if dry_run:
        print(f"would block ({name}): {message}")
        return 0
    events.record("blocked", agent, f"{event.tool}: {event.command or ' '.join(event.paths)}", guard=name,
                  cwd=event.cwd, session=event.session)
    print(f"Blocked by Steward guard '{name}': {message}", file=sys.stderr)
    return BLOCK


def changed_paths(event) -> list[str]:
    """Files in a project or the machine repository that this tool call wrote."""
    if event.kind == "edit":
        found = [join_cwd(event.cwd, p) for p in event.paths]
    elif event.kind == "shell":
        found = [join_cwd(call.cwd, p) for call in calls(event.command, event.cwd) if not call.container
                 for p in written(call)]
    else:
        return []
    roots = (f"{paths.workspaces_root()}/", f"{paths.machine_root()}/")
    return [p for p in found if p.startswith(roots)]


def approve(state: dict, text: str = "") -> None:
    state.update(waiting=False, agreed=text or state["brief"], brief="")


def after_tool(agent: str, event, dry_run: bool) -> int:
    if not dry_run:
        touched = changed_paths(event)
        if touched:
            with sessions.change(agent, event.session) as state:
                state["touched"] = [*(p for p in state["touched"] if p not in touched), *dict.fromkeys(touched)]
        if event.tool == "ExitPlanMode" and sessions.load(agent, event.session)["waiting"]:
            with sessions.change(agent, event.session) as state:  # approving a plan is a go-ahead
                approve(state, scrub(str(event.tool_input.get("plan") or ""))[:recount.BRIEF_LIMIT])
    if event.kind == "question" and not dry_run:
        entry = decisions.record_answer(agent, event.session, event.tool_input, event.tool_output)
        if any(recount.GO.search(q["answer"] or "") for q in entry["questions"]):
            with sessions.change(agent, event.session) as state:
                if state["waiting"] and state["brief"]:
                    approve(state)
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


def recount_step(agent: str, session: str, text: str, dry_run: bool) -> str:
    """Move the recount on with the operator's message; returns what to tell the agent."""
    if recount.off():
        return ""
    limit = recount.words_needed()
    with sessions.change(agent, "" if dry_run else session) as state:
        step = recount.read(text, state["waiting"], limit)
        if step == "start":
            state.update(waiting=True, since=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), brief="")
            return recount.START
        if step == "approved":
            approve(state)
            return recount.APPROVED
        if step == "skip":
            state.update(waiting=False, brief="")
        return recount.WAITING if step == "waiting" else ""


def prompt(agent: str, event, dry_run: bool) -> int:
    text = recount.typed(event.prompt)
    if not text or os.environ.get("STEWARD_REVIEW") or event.raw.get("agent_id"):
        return 0
    notes = []
    correction = CORRECTION.search(text[:1500])
    if correction:
        notes.append(CORRECTED)
        if not dry_run:
            start = max(0, correction.start() - 80)
            events.record("correction", agent, text[start:start + 1000], cwd=event.cwd, session=event.session)
    if not dry_run:
        habits.remember(agent, event.session, event.cwd, text)
    notes.append(recount_step(agent, event.session, text, dry_run))
    notes = [n for n in notes if n]
    if notes and agent in READS_PROMPT_CONTEXT:
        print(context_output(agent, "prompt", "\n\n".join(notes)))
    return 0


def stop(agent: str, event, dry_run: bool) -> int:
    """The agent wants to end its turn: keep its recount, or check that it finished its own changes."""
    if recount.off() or dry_run:
        return 0
    message = event.raw.get("last_assistant_message")
    message = message if isinstance(message, str) else ""
    tasks = event.raw.get("background_tasks")
    busy = any(not isinstance(t, dict) or t.get("status") in (None, "running", "pending")
               for t in (tasks if isinstance(tasks, list) else []))
    state = sessions.load(agent, event.session)
    if state["waiting"]:
        text = scrub(recount.brief(message))
        with sessions.change(agent, event.session) as state:
            if text:
                state["brief"] = text
            elif not state["brief"] and not busy:
                state["waiting"] = False  # it only had a question to answer
        return 0
    if busy or event.raw.get("stop_hook_active") or not state["touched"]:
        return 0
    files, unpushed = finish.unfinished(state["touched"])
    marks = files + [f"{repo} not pushed" for repo in unpushed]
    new = bool(set(marks) - set(state["told"]))
    with sessions.change(agent, event.session) as state:
        state["told"] = marks
        if not marks:
            state["touched"] = []
    if not new or finish.SAID.search(message):
        return 0
    print(finish.reminder(files, unpushed), file=sys.stderr)
    return BLOCK


HANDLERS = {"session-start": session_start, "prompt": prompt, "before-tool": before_tool,
            "after-tool": after_tool, "tool-failed": tool_failed, "stop": stop, "session-end": lambda a, e, d: 0}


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

