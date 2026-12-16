# Agent hooks: verified behaviour

What the three agents actually do with hooks, as the adapters and `steward hook` rely on it. "Verified" means seen in a live run or read in the installed agent's own code; "documented" means only the vendor's docs say so.

Versions studied on 2026-11-23: Claude Code 2.1.304, Codex CLI 0.160.0, Cursor CLI 2026.10.01.

## How the tests were run

Each agent ran one short non-interactive session in a throwaway folder, with hooks defined only for that run (Cursor: the folder's own `.cursor/hooks.json`; Codex: `-c hooks.<Event>=...` with `--dangerously-bypass-hook-trust`). A logging hook recorded every input. The `SessionStart` hook returned a code word; the `before-tool` hook blocked `touch blocked-by-hook` with exit code 2 and a message on stderr. No user or system configuration was changed.

## Results

| | Claude Code | Codex | Cursor |
|---|---|---|---|
| Machine-wide hook place | `/etc/claude-code/managed-settings.json` and `managed-settings.d/*.json` (documented) | `[hooks]` in `/etc/codex/requirements.toml`: path present in the binary, managed and trusted by policy (documented) | `/etc/cursor/hooks.json` (verified in code: first source loaded, before team, user and project) |
| Can a user turn it off | No: only managed `disableAllHooks` disables managed hooks (documented) | No when `[features] hooks = true` is in `requirements.toml` (documented) | No setting found in the CLI code; only deleting the file |
| Session start adds context | `hookSpecificOutput.additionalContext` or plain stdout (documented) | Verified: `{"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "..."}}` | Verified: `{"additional_context": "..."}` |
| Block a tool call | Exit 2, reason on stderr (documented) | Verified: exit 2, the stderr message reaches the agent | Verified: exit 2, the stderr message reaches the agent, even with `--force` |
| Prompt event | `UserPromptSubmit` (documented) | Verified: `UserPromptSubmit` with `prompt` | `beforeSubmitPrompt` **did not fire in print mode (`-p`)** |
| After a tool | `PostToolUse`, `PostToolUseFailure` | Verified: `PostToolUse` with `tool_response`, only for calls that ran; no failure event | Verified: `postToolUse` with `tool_output` (JSON text with `exitCode`); `postToolUseFailure` with `failure_type` such as `permission_denied` |
| Shell tool name | `Bash` | `Bash` (edits are `apply_patch`) | `Shell` (others: `Read`, `Write`, `Delete`, `Grep`, `Task`, `MCP:<tool>`) |
| Question tool | `AskUserQuestion`; `PreToolUse` fires for it (documented) | `request_user_input`: one to three questions with options, recommended first; only in some modes, not in `exec` | `AskQuestion` exists in the CLI; whether `preToolUse` fires for it is not verified |
| Session end | `SessionEnd` | Verified: `SessionEnd` with `reason` | Verified: `sessionEnd` with `reason`, `final_status` |

## Inputs worth knowing

- **Common fields.** Codex: `session_id`, `turn_id`, `transcript_path`, `cwd`, `hook_event_name`, `model`, `permission_mode`. Cursor: `conversation_id`, `session_id`, `hook_event_name`, `cursor_version`, `workspace_roots`, `transcript_path`, and `user_email`, which Steward must never log.
- **Tool input.** Codex: `tool_input.command` for `Bash`. Cursor: `tool_input.command`, `tool_input.cwd` (may be empty), `tool_input.timeout`; the top-level `cwd` may also be empty, so use `workspace_roots`.
- **Environment.** A hook inherits the environment of whatever started the agent, including other agents' session tokens when one agent starts another. Steward never logs environment values, and identifies the agent from `--agent`, never from environment variables.
- **Codex background agent.** Codex runs its own memory-writing agent (working directory `~/.codex/memories`), and the hooks fire for it too. Guards apply to it like any session; the logger records the working directory so its events can be told apart.
- **Cursor also loads Claude Code's hooks** from `~/.claude/settings.json` and a project's `.claude/settings*.json`, translating event and tool names. It does not load `/etc/claude-code`, so Steward's Claude hooks do not run twice inside Cursor. Cursor removes a Claude hook whose command equals one of its own.
- **Failure handling.** All three treat a crashed or timed-out hook as "carry on" by default. Cursor offers `failClosed: true` per hook. Steward keeps the default, so a broken `steward hook` cannot stop every agent at once; tests and `doctor` keep the hook healthy.

## Not verified

- Claude Code's managed hooks in a live run (documented only; Steward's own sessions run under this machine's current setup).
- Codex loading hooks from `/etc/codex/requirements.toml` in a live run, since that means writing a system file; it happens during the migration.
- Whether Cursor fires `preToolUse` for `AskQuestion`, and Codex for `request_user_input`.

## Codex, seen again on 2026-12-15 (0.177.3)

A live `codex exec` run loaded the hooks from `/etc/codex/requirements.toml` and blocked `cat .env` with the guard's message. Commands run inside Codex's `exec` tool (`tools.exec_command`) reach the hook as `Bash`. Questions also come through `request_user_input_async`, with a `title` and optional plain-text options; whether its hook fires was not tested.

## Claude Code, seen again on 2026-12-16 (2.1.348)

- **Prompt.** `UserPromptSubmit` text returned as `additionalContext` reaches the model. The vendor's docs say the event also fires for subagent reports, messages from other sessions and scheduled prompts, so Steward ignores text the operator did not type.
- **Stop.** The input has `last_assistant_message`, `stop_hook_active` and `background_tasks`. Exit 2 makes the agent continue with the message on stderr (documented). Saving the recount from `last_assistant_message` was seen live.
- **Recount, live.** In a throwaway repository a 90-word instruction led to a recount and no change; "Alright, go" released it, and the final report followed the recount's points. That run used `claude -p`, where the recount is normally off, with `STEWARD_RECOUNT=on`.
- **Broken hook.** A hook can set `onFailure: "block"` (documented, from 2.1.295). Steward keeps the default (D109).

## Grok Build (added 2026-12-12, grok 1.0.100)

Documented in the CLI's own user guide (`~/.grok/docs/user-guide/10-hooks.md`, `12-project-rules.md`, `09-plugins.md`, `26-config-reference.md`) and checked with `grok inspect` against a scratch `GROK_HOME`; not yet seen in a live session.

- **Machine-wide place.** `/etc/grok/requirements.toml`, root-owned. Its `[[hooks.<Event>]]` are enforced: a user cannot disable them and they run before folder trust. The same file sets `[paths] extra_rule_dirs` (the policy, loaded in every folder, trusted or not) and `[plugins] paths` (the steward plugin, enabled). Grok refuses to start when this file does not parse, so the adapter parses it before install.
- **Input.** camelCase keys plus Claude's snake_case aliases (`session_id`, `tool_name`, `tool_input`, `tool_response`), so `hookio.parse` reads it unchanged. Tool names: `run_terminal_command` and `monitor` (shell, `command`), `read_file` and `grep` (reads), `search_replace`, `hashline_edit`, `write` (edits), `ask_user_question`; MCP tools are `server__tool`.
- **Block a tool call.** Exit 2, first stderr line is the reason (as Claude Code).
- **Session start.** Only a top-level `systemMessage` is read; there is no context or environment injection. The guide describes `systemMessage` as a message that is shown, and a live run on 2026-12-16 agreed: the to-do line was shown to the operator and was absent from the model's chat history.
- **Failures.** A command that exits non-zero arrives in `PostToolUse` with `toolResult.exit_code`; `PostToolUseFailure` is only for calls that never ran.
- **Live run, 2026-12-16.** `cat .env` through `run_terminal_command` was blocked with the guard's message, and `echo hello` ran. The same `cat .env` through `monitor` ran: its hook fired, but Steward did not yet treat `monitor` as a shell tool. D109 closes that; the fix was checked by replaying the call, not in a second live run.
- **Broken hook.** Grok lets the call run unless the handler sets `failClosed`. Steward keeps the default (D109).
- **Compatibility scans.** Grok also reads `~/.claude/settings.json` and `~/.cursor/hooks.json`. Steward writes Claude's and Cursor's hooks under `/etc`, which Grok does not read, so Steward hooks do not run twice.
- **MCP.** The plugin's `.mcp.json` uses `headersHelper` with `steward mcp-headers`, as Codex does, so no token or bearer variable is needed in Grok's environment.
