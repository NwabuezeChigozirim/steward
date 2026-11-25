# Steward design

Status: approved by the operator on 2026-11-23. Built on `decisions.md` (D1–D35) and `overview.md`.

Sections:

1. Two repositories
2. Where things live on a machine
3. The framework repository
4. Capabilities and roles
5. The machine repository
6. The `steward` CLI
7. Enforcement: guards, checks, paved commands
8. Agent adapters
9. To-dos
10. Operator decisions
11. The mistake loop
12. The core policy (draft text)
13. Build order
14. Moving the first machine onto Steward
15. Open design questions

## 1. Two repositories

| Repository | Holds | Visibility | Lives at |
|---|---|---|---|
| `steward` (this one) | The framework: core policy, CLI, capabilities, adapters, adapted skills, templates, tests | Private now, public later (D6) | `/opt/steward` on each machine |
| Machine repository, one per machine | What only that machine has: which role and capabilities, their settings, notes on what cannot be observed, decisions, machine-wide to-dos, secret-location index, machine-only rules | Always private | `/etc/steward` on that machine |

A machine is rebuilt from these two repositories plus its secrets (principle 9). Nothing in `steward` names a person, domain, address or device; a test fails if it does.

## 2. Where things live on a machine

One fixed place for each kind of thing (D24). These are defaults; the machine repository can override a path.

| Kind | Location | Owner and mode | In Git |
|---|---|---|---|
| Framework | `/opt/steward/` | root, read-only to agents by convention; changed by pull request | `steward` repository |
| Machine settings and notes | `/etc/steward/` | root | machine repository |
| Generated files (rendered policy, check results, caches) | `/var/lib/steward/` | root | no, rebuilt by `steward apply` |
| Event log and mistake ledger | `/var/lib/steward/events/`, `/var/lib/steward/ledger/` | root, 0600 | no (may hold redacted evidence) |
| Secrets | `/var/lib/steward/secrets/` | root, 0700 directory, 0600 files | never; the password manager is the recovery root |
| Agent tools | `/opt/steward-tools/<tool>/`, with a `tool.json` in each and links in `/usr/local/bin` | root | the tool list is generated from the `tool.json` files |
| Backups | `/var/backups/steward/<source>/` | root, 0600 | no |
| Scratch for agents | `/var/tmp/steward/` | root | no, cleaned by age |
| Project workspaces | `/home/projects/<slug>/` | unprivileged `projects` account | each project's own repository |

`steward doctor` reports anything that breaks this layout: unknown files at the top of `/root`, secrets outside the secrets directory, a secret file inside a Git tree, tools on the PATH with no `tool.json`, backups outside the backup directory.

## 3. The framework repository

```
steward/
  README.md
  LICENSE, NOTICE              # NOTICE keeps the pstack MIT notice (D26)
  bin/steward                  # entry point: finds and runs commands
  lib/steward/                 # shared Python helpers (config, output, redaction, events)
  core/
    policy.md                  # the short always-loaded policy (section 12)
    principles.md              # the 14 governing principles
    commands/                  # built-in commands: help, status, doctor, apply, ...
    checks/                    # built-in doctor checks (layout, wiring, secrets)
    guards/                    # built-in guards (secret output, attribution, ...)
  capabilities/
    <name>/                    # section 4
  roles/
    dev.json
    host.json
  adapters/
    claude-code/
    codex/
    cursor/
  skills/                      # adapted pstack skills and principles (D28)
  templates/
    machine/                   # skeleton of a new machine repository
    command                    # skeleton used by `steward new command`
  tests/
  docs/
```

Language: Python 3.11 or later, standard library only. Ubuntu 24.04 and Debian 12 ship it, so a fresh server needs nothing installed before Steward runs. Individual commands may be Bash or Python. Settings files are JSON (D35): Python reads it with no extra packages, and it is strict. JSON has no comments, so every settings file may carry a `"_note"` field for a short human explanation, and `steward doctor` validates each file against its expected shape so a syntax mistake fails loudly.

## 4. Capabilities and roles

A capability is one folder that holds everything it needs (D25):

```
capabilities/private-web/
  capability.json        # name, summary, slot it fills (if any), what it requires, settings it takes
  policy.md              # a few lines added to the agents' policy when enabled
  commands/              # e.g. add-private-app
  checks/                # e.g. every route marked private carries the login gate
  guards/                # e.g. refuse a route change that drops the gate
  install                # idempotent; --check reports drift
  uninstall
  README.md
```

Platform slots (D4): `workloads`, `ingress` and `gate`. A capability can fill one slot. The first set is `coolify` (workloads), `traefik` (ingress) and `authentik` (gate). A machine enables at most one capability per slot. Capabilities that need a slot, such as `private-web`, call it through a small slot interface (`deploy`, `route`, `protect`), not the platform directly. Someone using a different platform writes a capability for the slot and keeps everything above it.

The capabilities were reviewed one by one before building; `decisions.md` section L (D45–D90) is the authority on what each one does. First capabilities, taken from what the first machine already does, plus four added in the review (`secrets`, `access`, `tools`, `health`):

| Capability | Does | Slot |
|---|---|---|
| `commit-authorship` | System-wide Git hook: no agent attribution, no agent identity | none |
| `resource-limits` | CPU and memory ceilings for containers and host jobs; reconcile timer | none |
| `exposure` | No public ports unless declared; declared public ports listed in settings | none |
| `workspaces` | Unprivileged project account and workspace layout | none |
| `coolify` | Workload platform | workloads |
| `traefik` | Web entry point | ingress |
| `authentik` | Login gate | gate |
| `private-web` | PUBLIC-WEB / PRIVATE-WEB classification for web apps | uses all three slots |
| `artifact-delivery` | Publish files for the operator to download on another device | uses ingress and gate |
| `device-testing` | Android test phone over Tailscale | none |
| `backups` | Scheduled backups into the backup directory, with freshness checks | none |
| `mistake-loop` | Logger, daily review, ledger, pull requests (section 11) | none |
| `decisions` | How agents ask the operator; answer log and kept decisions (section 10) | none |

Roles are lists of capabilities with default settings:

```json
{
  "_note": "roles/host.json: a machine that hosts live products",
  "capabilities": ["commit-authorship", "resource-limits", "exposure", "backups",
                   "mistake-loop", "coolify", "traefik", "authentik", "private-web"]
}
```

`dev` adds `workspaces`, `artifact-delivery` and `device-testing` and leaves the hosting capabilities optional. A machine picks a role and can add or remove capabilities.

## 5. The machine repository

```
/etc/steward/
  machine.json        # name, role, extra or removed capabilities, slot choices,
                      # operator Git identity, path overrides
  agents.json         # which agents, skills and MCP servers (section 8)
  config/<capability>.json   # settings per capability: budgets, public ports, domains
  notes/              # one small file per topic, only what cannot be observed:
                      # why a choice was made, who owns what, things outside the machine
  decisions/          # kept decisions, one JSON file each (section 10)
  rules/              # this machine's own guards and checks from the mistake loop
  commands/           # this machine's own commands
  secrets.md          # index: secret name -> location; never a value
  todo/               # machine-wide to-dos, one JSON file each (section 9)
```

There is no state file. `steward status` prints the live facts instead (section 6). Notes are limited to topics that cannot be observed; a check flags notes that repeat a fact a command can read, such as a list of open ports.

## 6. The `steward` CLI

Every command is a file with a header. `steward help` builds its listing from these headers, so there is no separate list to fall out of date (D17).

```bash
#!/usr/bin/env bash
# @command  add-private-app
# @summary  Create a web app that only the operator can open after signing in
# @writes   yes        # yes: must support --dry-run
# @risk     medium     # low | medium | high | critical, from the policy's levels
# @needs    coolify traefik authentik
```

Rules for every command, carried over from the first machine's earlier command standard:

1. `--help` prints the header comment.
2. Check prerequisites before changing anything, and refuse with a clear reason.
3. `--dry-run` for anything that writes: show the change, make none.
4. Back up before overwriting.
5. Verify the result, then report it. A command that reports success without checking fails review.
6. Roll back on failure.
7. Idempotent: running it again is safe.
8. Never print a secret value. Read secrets at the point of use.

Commands are found in this order: machine `commands/`, enabled capabilities, then core. A name used twice is an error caught by `steward doctor`.

Built-in commands:

| Command | Does |
|---|---|
| `steward help [topic]` | Lists commands, checks, tools and capabilities; `help <capability>` shows its policy and commands |
| `steward status` | Live facts: host, OS, allowed versus installed host packages, containers with their limits, public listeners, routes and their class, timers, tools, recent `doctor` result |
| `steward doctor` | Runs every check; nonzero when something is wrong; also runs on a timer |
| `steward apply [--check]` | Brings the machine in line with the two repositories: capabilities, adapters, hooks, timers. `--check` changes nothing and reports drift |
| `steward capability enable/disable <name>` | Runs the capability's install or uninstall, updates `machine.json` |
| `steward tool add/list/remove` | Installs an agent tool into `/opt/steward-tools` with its `tool.json` and PATH link |
| `steward secret where <name>` | Prints where a secret is kept, never its value |
| `steward new command <name>` | Writes a command from the template, in the machine or a capability |
| `steward mistake "<text>"` | Adds an entry to the mistake log by hand |
| `steward rule list/disable <id>` | Lists rules from the mistake loop; switches one off |
| `steward todo add/list/show/note/snooze/done/drop/reopen/summary` | Manages to-dos (section 9) |
| `steward decisions [keep <answer-id>]` | Shows kept decisions; keeps an answered question as a decision (section 10) |

## 7. Enforcement: guards, checks, paved commands

This follows the ladder in D18.

**Make it impossible** where the machine allows it. Example: Docker publishes ports on `127.0.0.1` unless a port is declared public. This needs a fresh-machine test (D32), because the web entry point must then publish 80 and 443 explicitly.

**Guards** block an action before it runs. Every agent's hooks call one entry point, `steward hook <event>`, with the action in a common shape:

```json
{"agent": "codex", "event": "before-command", "command": "docker inspect app-web", "cwd": "/root"}
```

The guard answers allow, or deny with a message that names the right way:

```
Blocked: docker inspect prints container environment, which holds secrets.
Use: steward inspect <container>   (same output, secret values hidden)
```

Starting guards, each from a real incident or a rule the first machine already enforces:

| Guard | Blocks | Why |
|---|---|---|
| `secret-output` | `docker inspect` without `--format`, printing environment or secret files, raw platform API responses | Credentials were printed into transcripts at least three times |
| `attribution` | Commits, tags and pull requests with agent attribution; `--no-verify` | Commit-authorship rule (Git hook stays as a second layer) |
| `public-port` | Publishing a container port on all addresses unless declared public | Exposure rule |
| `destructive` | Volume deletion, `rm -rf` on data paths, restores that replace grants (`pg_restore --clean`) | Data loss; one restore silently widened database grants |
| `self-merge` | An agent merging a mistake-loop pull request | D30 |

Guards are a guide, not a security boundary: an agent can still reach the same result another way. `doctor` catches what slips through.

**Checks** detect problems after the fact. `steward doctor` runs them on demand and on a timer. Starting checks:

- Public listeners match the declared public ports.
- Every route marked private carries the login gate.
- Every container has CPU and memory ceilings.
- Installed host packages match the allowed list.
- Agent wiring matches `agents.json` in both layers, and the enforcement layer is not disabled (`agent-wiring`).
- Every to-do file is valid (`todos-valid`).
- Every tool on the PATH has a `tool.json`.
- Layout: no unknown files at the top of `/root`; secrets only in the secrets directory and never in a Git tree; backups only in the backup directory and not stale.
- The machine repository has no old uncommitted changes.
- Guards are wired into every enabled agent.

**Paved commands** make the right way the easy way, for example `steward inspect`, `steward add-private-app`, `steward restore-database`.

## 8. Agent adapters

`/etc/steward/agents.json` is the one list:

```json
{
  "agents": ["claude-code", "codex", "cursor"],
  "skills": ["correct", "reflect", "recall"],
  "review_agent": "claude-code",
  "mcp": {
    "rea": { "command": "/usr/local/bin/rea" },
    "hostinger": {
      "command": "/usr/local/bin/hostinger-api-mcp",
      "secret_env": { "HOSTINGER_API_TOKEN": "hostinger-api.token" }
    }
  }
}
```

`skills` names skills from `steward/skills`, plus any the machine adds. `secret_env` maps an environment variable to a file name in the secrets directory; the value is read at launch and never written into an agent's settings file. `review_agent` picks the agent that runs the daily review (D34).

Each agent gets Steward in two layers (D36), both generated from the same core by `steward apply`.

**Enforcement layer.** The rendered policy, the hooks that call `steward hook`, and the mistake logger. It is installed at the strongest machine-level place each agent offers, so it stays on when a plugin is disabled.

| | Claude Code | Codex | Cursor |
|---|---|---|---|
| Policy | `/etc/claude-code/CLAUDE.md` (managed memory) imports the rendered policy | `~/.codex/AGENTS.md` links to it (no machine-wide place exists) | `/AGENTS.md` link, and `~/.cursor/rules/00-steward.mdc` holding a generated copy |
| Hooks to `steward hook` | `SessionStart`, `UserPromptSubmit`, `PreToolUse`, `PostToolUse`, `PostToolUseFailure`, `SessionEnd` in the drop-in `/etc/claude-code/managed-settings.d/50-steward.json`; users cannot disable managed hooks | The same events minus `PostToolUseFailure`, as managed `[hooks]` in `/etc/codex/requirements.toml` with `[features] hooks = true`, trusted by policy and not switchable off by a user | `sessionStart`, `beforeSubmitPrompt`, `preToolUse`, `postToolUse`, `postToolUseFailure`, `sessionEnd` in `/etc/cursor/hooks.json`; a deny from any source wins |

Where an agent has no machine-level place that a user cannot switch off, a `doctor` check (`agent-wiring`) reports a missing or disabled enforcement layer.

**Experience layer.** A native plugin per agent: Claude Code (`claude plugin`), Codex (`codex plugin`) and Cursor (local plugin with `plugin.json`). It holds the skills (D28), slash commands such as `/todo`, `/doctor` and `/status`, subagents where the agent supports them, and the MCP servers from `agents.json`.

```
adapters/
  claude-code/   template: plugin manifest, how skills, commands, subagents and hooks map to Claude Code
  codex/         template: the same for Codex
  cursor/        template: the same for Cursor
```

The three plugins are generated from the core and the enabled capabilities, never edited by hand, so they cannot drift apart (principle 13). Each template maps the core onto that agent's features, using only behaviour verified in `docs/agent-hooks.md` or the vendor's docs; when a vendor changes its plugin format, only its template changes. Every slash command calls a `steward` command, so the behaviour is the same in every agent. Codex plugins have no slash commands, so each becomes a skill there. MCP servers are started through `steward mcp-run <name>`, which reads secrets at launch, so no secret value is written into any agent's settings (built in step 5). Generated plugins are validated with the agent's own tools where they exist (`claude plugin details` for token cost, `claude plugin eval` for behaviour).

The rendered policy is `/var/lib/steward/AGENTS.md`: the core policy followed by the `policy.md` of each enabled capability. Adapters change only a block they mark as their own in an existing file and leave the operator's other settings alone. `steward apply --check` reports drift in both layers. An agent that lacks a hook event falls back to the next level down: the matching `doctor` check catches the mistake after the fact.

The adapted skills (D28) need no Cursor-only models or subagent types. Where an agent has a better native form, such as a subagent, its template uses it.

## 9. To-dos

To-dos replace the single backlog file (D37–D39).

**Storage.** One JSON file per to-do. Machine-wide to-dos are in the machine repository's `todo/`; project to-dos are in the project repository's `.steward/todo/`, so they travel with the project. One file per item means two agents adding at once never clash.

```json
{
  "id": "T-20261123-7k2q",
  "title": "Close the public ports that bypass the login gate",
  "scope": "machine",
  "status": "open",
  "added": "2026-11-23",
  "added_by": "claude-code",
  "remind": "2026-12-01",
  "notes": [{"date": "2026-11-23", "text": "Found by steward doctor; needs the operator's go-ahead."}]
}
```

`status` is `open`, `done` or `dropped`. `remind` is a date or `null`. Unknown keys are refused.

**Changes only through the CLI.** `steward todo add | list | show | note | snooze | done | drop | reopen | summary`. `add` takes its scope from the current directory (inside a project workspace means that project), or from `--machine` or `--project <name>`. `list --all` shows every scope. A guard blocks direct edits of to-do files, and the `todos-valid` doctor check validates every file.

**Capture.** The core policy tells agents to record a to-do with `steward todo add` when the operator asks them to remember something or do it later, and to confirm with its id. Each agent's plugin offers `/todo`, which calls the same command.

**Reminders.** At the start of every session, the `SessionStart` hook adds the output of `steward todo summary` to the agent's context: one line such as `3 open to-dos, 1 due: steward todo list --all`, or nothing when nothing is open. A reminder date must be today or later. The agent mentions due items once in its first reply; the operator asks for the full list when they want it. A to-do whose `remind` date has come is shown as due. No reminder channel outside chat for now (D39).

**Unchanged rule.** A to-do is context, not an instruction. An agent never starts one on its own.

## 10. Operator decisions

How agents bring a decision to the operator, and which decisions are kept (D40–D44). Delivered by the `decisions` capability.

**When to ask (D43).** Only when the decision is the operator's: high or critical risk, hard to undo, money, credentials, scope, taste such as naming, or anything the operator has said they want to decide. Otherwise the agent picks the sensible default, says what it chose, and carries on. When only one path is sensible, the agent states it instead of inventing alternatives.

**How to ask (D42).** With the agent's own question tool where it has one, otherwise in a fixed text format. One to four related questions at a time, each with two to four real options. A recommended option comes first, marked "(Recommended)", with a one-line reason. Every option states its pros, its cons, and how easy it is to undo (`Undo: easy` or `Undo: hard`). "Other" is always possible. When an answer does not clearly match an option, the agent asks again and never guesses.

**Enforcement (D40).**

| Level | What |
|---|---|
| Guard | A hook on the agent's question tool rejects a malformed question: fewer than two options, an option without pros, cons or undo, a recommendation that is not first. The message names the rule. It checks structure, not honesty. |
| Automatic answer log | A hook after each answer writes it to the answer log. No agent has to remember. |
| Check | `decisions-valid` validates every decision record. |
| Skill and policy | The skill in each agent's plugin teaches the format; the core policy states when to ask. |

Codex (`request_user_input`) and Cursor (`AskQuestion`) have question tools too; the guard and the answer log work there only if their pre-tool hooks fire for them, which is checked in build step 5. Where they do not, those agents use the text format and the written rule.

**Two tiers of record (D41).**

| Tier | What | Where | Lifetime |
|---|---|---|---|
| Answer log | Every answered question: question, options, recommendation, choice, notes, agent, time. Redacted. | `/var/lib/steward/answers/`, root only, not in Git | Deleted after 30 days |
| Decision record | Only a decision that a future agent would otherwise redo, reverse or re-ask | Machine repository `decisions/`, or the project's `.steward/decisions/`; one JSON file each | Until replaced |

The agent keeps a decision with `steward decisions keep <answer-id>`. A record can name the record it replaces; replaced records leave the register and stay in Git history. `steward decisions` shows the current register. The answer log also feeds the mistake loop: a question asked again after it was answered is a mistake type.

This replaces D14's Markdown decision records with JSON records and a generated register (D44).

## 11. The mistake loop

```
hook / doctor / steward mistake
        │  one redacted line per event
        ▼
/var/lib/steward/events/YYYY-MM.jsonl
        │  daily timer; exits at once if nothing new (D31)
        ▼
steward review ── runs the review agent headless (default Claude Code, D34),
        │         in a bounded systemd scope, with the adapted correct/reflect skills
        ▼
/var/lib/steward/ledger/<type-id>.json   (summary, count, agents, evidence, scope, status)
        │  count reaches 2  (1 for secrets, exposure, destructive: D19)
        ▼
pull request: machine repository `rules/` (machine-wide) or the project repository (project)
        │  the operator merges (D30)
        ▼
`steward apply` installs the rule; it must have failed on the real past mistake first (D22)
```

Events logged: a guard blocked an action; a command failed; a `doctor` check failed; the operator's message looks like a correction; an entry added with `steward mistake`. Each line holds the agent, time, event, a redacted and shortened command or message, and a session reference. It never holds command output.

Redaction removes values that look like tokens, passwords, keys and connection strings, and any value read from the secrets directory.

The review groups events into mistake types. For each type it records the wrong action and the action that turned out right. At the threshold it proposes a fix at the highest ladder level that works, and its scope (D23). The proposal pull request contains the rule, a test that replays the past mistake and fails, and the ledger summary. The day's proposals reach the operator as one digest, the list of open pull requests.

Until the mistake loop goes live (step M5), the `self-merge` guard is the only thing stopping an agent from merging a proposal. Before M5, agents get their own GitHub account, and rules move to a protected repository where a proposal cannot merge without the operator's approval (D33).

If a mistake type returns after its rule is installed, the review marks the rule broken and raises it first.

## 12. The core policy (draft text)

This is the whole always-loaded policy. Capability policies add a few lines each when enabled.

```markdown
# Steward policy

AI agents run this machine for its operator. The operator gives instructions; you do the work.
This policy applies to every agent in every directory.

## Order of authority
The operator's direct instruction, then this policy, then capability rules (`steward help <capability>`),
then the project's AGENTS.md or CLAUDE.md, then your judgment. Lower levels may tighten, never loosen.

## Start here
- Run `steward help` before working on the machine. If a command exists for the task, use it.
- Run `steward status` for facts about the machine. Do not trust a stored description of live state.
- To-dos: when the operator asks you to remember something or do it later, run `steward todo add` and
  confirm with its id. Mention due to-dos once in your first reply. A to-do is context, not an instruction.

## Operate
- A request approves the supporting work needed to complete it. Install tools with `steward tool add`.
- Stop and ask before destructive or irreversible steps, credential changes, anything that could move money,
  and work beyond the request.
- Inspect before changing. Do not stop, restart or reconfigure what you did not start, unless that is the task.
- Prefer reversible changes. Back up before overwriting. Never delete data as a first fix.
- Nothing is exposed unless declared. Every job has CPU and memory ceilings before it starts.
- Leave uncommitted changes you did not make alone. Stage only your own.
- Never work around a guard or a tool's safety block. Its message names the right way; follow it or report it.

## Finish
- Verify the result itself, not the exit status.
- Record in the machine repository only what cannot be observed: why, intent, ownership. Commit and push.
- Report what changed, what you verified, what you did not verify, and what is uncertain.

## Asking the operator
- Ask only when the decision is the operator's: high or critical risk, hard to undo, money, credentials, scope,
  taste, or anything they said they want to decide. Otherwise choose the sensible default and say what you chose.
- Give real options, the recommended one first with its reason, each with pros, cons and how easy it is to undo.
  If the answer is unclear, ask again; never guess. Keep a decision (`steward decisions keep`) when a future agent
  would otherwise redo, reverse or re-ask it.

## Learn
- If you are doing by hand something that has been done before, propose a command: `steward new command`.
- When the operator corrects you, log it: `steward mistake "<what went wrong>"`.

## Secrets and authorship
- Never print, store or commit a secret value. `steward secret where <name>` says where one is kept.
- Commits are authored by the operator. No agent attribution in commits, tags or pull requests.
```

## 13. Build order

Read-only parts come first, so they are useful on the first machine with no risk.

1. CLI skeleton: `help`, the command header standard, `new command`, tests. Done.
2. `status` and `doctor` with the first checks, read-only. Done.
3. `steward todo` and the `todos-valid` check. Useful on its own, and the first slash command the plugins carry. Done.
4. Adapters with `apply --check` only: render both layers and the three plugins into a staging directory, validate them, and report how they differ from the agents' current setup, without installing anything. Done. The core skills (`steward`, `todo`, `operator-decisions`) ship now; the adapted pstack skills (D28) are added in step 6.
5. `steward hook`, the logger, the guards, the session hint and the answer log, tested against recorded hook payloads from each agent; `steward decisions`. Done: seven guards, `bin/steward-hook`, `steward mistake`, `steward decisions`, `steward mcp-run`; checked in live Codex and Cursor sessions.
6. Capabilities, ported from the first machine's scripts and runbooks.
7. `steward review` and the pull-request flow. Done: the review agent only sorts events into types; Steward checks its answer strictly and counts; proposals are written in a separate worktree, verified (a guard must block the real past mistake), committed as the operator's change and opened as draft pull requests on GitHub. Tried with Claude Code headless.
8. Install on a fresh machine and prove that `apply` and `doctor` pass from zero (D32). Now `steward bootstrap` (D93, `docs/bootstrap.md`) and `steward apply --install`; the first run is the rebuilt first machine.
9. Move the first machine onto Steward (section 14).

Each step ends in a state that can be checked, and each is reviewed before the next.

## 14. Moving the first machine onto Steward

Every step has a way back. Steps that change shared agent configuration or live services are done only when the operator asks for that step.

| Step | What happens | Way back |
|---|---|---|
| M0 | Inventory, read-only: map every current file, script, timer, tool and doc to its Steward home | nothing to undo |
| M1 | Install Steward in check-only mode. `doctor` and `apply --check` report; nothing changes | remove `/opt/steward` |
| M2 | Create the machine repository from the current infrastructure repository. Policy moves to core plus capability policies; runbooks become commands or notes; the state file is dropped, with only facts that cannot be observed kept as notes; the secrets index and decisions move across. The old repository is kept as an archive | the old repository is untouched |
| M3 | Point the agents' loaders and hooks at Steward | restore the backed-up loader files |
| M4 | Register existing tools with `tool.json` where they are. Move a tool only when nothing depends on its path | delete the `tool.json` files |
| M5 | Set up the agents' own GitHub account and the protected rules repository (D33); turn on the guards, the `doctor` timer and the mistake loop | disable the timers and hooks |
| M6 | Replace the full pstack install with the adapted parts (D27); reconcile its drift; the operator decides what happens to uncommitted changes left by other sessions | restore the pstack backup |

## 15. Open design questions

1. **Policy text for Codex and Cursor.** Neither documents a machine-wide place for the policy text, only per-user locations (`~/.codex/AGENTS.md`, `~/.cursor/rules/`, `/AGENTS.md`). Their hooks do have machine-wide places (`/etc/codex/requirements.toml` and `/etc/cursor/hooks.json`). The `agent-wiring` check reports a removed policy file. The Cursor CLI has no setting to disable `/etc/cursor/hooks.json` (checked in its code).
2. **The license** for the public release (MIT or Apache-2.0), decided before publication.
3. **Question tools in Codex and Cursor.** Both have one (`request_user_input` in Codex, `AskQuestion` in Cursor). Whether their pre-tool hooks fire for it is checked in build step 5. See `docs/agent-hooks.md`.
4. **GitHub plan.** Whether protecting a private rules repository needs a paid plan, checked before step M5 (D33).
