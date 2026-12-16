"""Turn each agent's hook input into one common shape, and answer in each agent's format.

The shapes come from docs/agent-hooks.md: verified live for Codex and Cursor, documented for Claude Code.
"""

import json
import re
from dataclasses import dataclass, field

AGENTS = ("claude-code", "codex", "cursor", "grok")
EVENTS = ("session-start", "prompt", "before-tool", "after-tool", "tool-failed", "stop", "session-end")

SHELL_TOOLS = {"Bash", "Shell", "exec_command", "shell", "run_terminal_command", "Monitor", "monitor"}
EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit", "apply_patch", "Delete", "StrReplace",
              "search_replace", "hashline_edit", "write"}
READ_TOOLS = {"Read", "read_file", "Grep", "grep"}
QUESTION_TOOLS = {"AskUserQuestion", "request_user_input", "request_user_input_async", "AskQuestion", "askQuestion",
                  "ask_user_question"}
PATH_KEYS = ("file_path", "path", "target_file", "filePath", "notebook_path")
TERMINAL = re.compile(r"(?i)terminal|shell")
PATCH_FILE = re.compile(r"^\*\*\* (?:Add|Update|Delete) File: (.+)$", re.M)


@dataclass
class HookEvent:
    agent: str
    event: str
    raw: dict
    tool: str = ""
    kind: str = "other"
    command: str = ""
    paths: list[str] = field(default_factory=list)
    prompt: str = ""
    cwd: str = ""
    session: str = ""
    tool_input: dict = field(default_factory=dict)
    tool_output: object = None


def tool_kind(name: str) -> str:
    if name in SHELL_TOOLS:
        return "shell"
    if name in EDIT_TOOLS:
        return "edit"
    if name in READ_TOOLS:
        return "read"
    if name in QUESTION_TOOLS:
        return "question"
    if name.startswith(("mcp__", "MCP:")):
        return "mcp"
    return "other"


def parse(agent: str, event: str, text: str) -> HookEvent:
    raw = json.loads(text) if text.strip() else {}
    if not isinstance(raw, dict):
        raw = {}
    tool = raw.get("tool_name") or ""
    tool_input = raw.get("tool_input") if isinstance(raw.get("tool_input"), dict) else {}
    cwd = raw.get("cwd") or ""
    if not cwd and raw.get("workspace_roots"):
        cwd = raw["workspace_roots"][0]
    hook = HookEvent(agent=agent, event=event, raw=raw, tool=tool, kind=tool_kind(tool), cwd=cwd,
                     session=str(raw.get("session_id") or raw.get("conversation_id") or ""),
                     prompt=raw.get("prompt") or "", tool_input=tool_input,
                     tool_output=raw.get("tool_response", raw.get("tool_output", raw.get("toolResult"))))
    command = tool_input.get("command")
    if hook.kind in ("mcp", "other") and isinstance(command, str) and TERMINAL.search(tool):
        hook.kind = "shell"
    if hook.kind == "shell" and isinstance(command, str):
        hook.command = command
    if tool == "apply_patch" and isinstance(command, str):
        hook.paths = PATCH_FILE.findall(command)
    else:
        hook.paths = [tool_input[k] for k in PATH_KEYS if isinstance(tool_input.get(k), str)]
    return hook


def context_output(agent: str, event: str, text: str) -> str:
    """What a hook prints to add text to the agent's context at session start."""
    if agent == "cursor":
        return json.dumps({"additional_context": text})
    if agent == "grok":
        # Grok reads only a top-level systemMessage from SessionStart and observe-only events.
        return json.dumps({"systemMessage": text})
    name = "SessionStart" if event == "session-start" else "UserPromptSubmit"
    return json.dumps({"hookSpecificOutput": {"hookEventName": name, "additionalContext": text}})
