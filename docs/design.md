# Steward design

Status: approved by the operator on 2026-11-25, including D96–D99. D1–D95 stay in force except where D96 narrows D4 and D93. The 14 governing principles in `overview.md` are unchanged. `command-standard.md` still governs every command and check.

The revision is a lean core that is native to Claude Code, Codex, and Cursor. The core is what every Steward machine runs. A capability is optional, and a machine turns it on by name.

## 1. Two repositories

| Repository | Holds | Lives at |
|---|---|---|
| Framework (this one) | Core, catalog, adapters, templates, tests | `/opt/steward` |
| Machine repository, one per machine | What only that machine has | `/etc/steward` |

A machine is rebuilt from these two repositories plus its secrets (principle 9). The framework holds nothing personal. A test fails if it does.

Language: Python 3.11 or later, standard library only. Tests are `python3 -m unittest discover -s tests`. Settings files are JSON (D35): one object, no duplicate keys, unknown keys rejected, and an optional `"_note"`.

## 2. Where things live

One fixed place for each kind of thing (D24). The machine repository can override a path.

| Kind | Location | In Git |
|---|---|---|
| Framework | `/opt/steward/` | framework repository |
| Machine settings | `/etc/steward/` | machine repository |
| Generated policy, rendered plugins, check results | `/var/lib/steward/` | no, rebuilt by `steward apply` |
| Event log and mistake ledger | `/var/lib/steward/events/`, `/var/lib/steward/ledger/` | no |
| Secret files | `/var/lib/steward/secrets/` (directory 0700, files 0600) | never |
| Agent tools | `/opt/steward-tools/<tool>/` | the tool list is generated from each `tool.json` |
| Backups | `/var/backups/steward/<source>/` | no |
| Scratch | `/var/tmp/steward/` | no |
| Project workspaces | `/home/projects/<slug>/` | each project's own repository |

The tools, backups, and workspace homes are reserved by D24. The core creates the secrets home, because principle 14 needs it. The other homes are created by the capability that uses them.

## 3. The core

This is D96.

The core is small because anything mechanical that only some machines need is a capability. The core still has to enforce the principles that are true on every machine: the operator decides (10), nothing is exposed unless declared (11), one source for every agent (13), and a human is accountable for commits and secrets (14).

```
bin/steward                  # finds and runs commands
bin/steward-hook             # the only program a harness hook runs
lib/steward/                 # shared helpers
  hookrun.py                 # session line, logging, guard result
  hookio.py                  # one event shape for every harness
  guards.py                  # load and run guards
core/
  policy.md                  # the short always-loaded policy
  commands/                  # the commands below
  checks/                    # the core checks below
  guards/                    # the core guards below
  skills/                    # steward, todo, operator-decisions
  slash-commands.json        # /todo, /doctor, /status
catalog/<name>/              # general capabilities (section 4)
adapters/                    # one directory per harness (section 6)
templates/
tests/
docs/
```

### Commands

`steward help` builds its listing from command headers (D17). `command-standard.md` is the rule for headers, dry run, exit codes, and the check protocol.

| Command | Does |
|---|---|
| `help` | Lists commands, checks, guards, and capabilities |
| `status` | Prints live facts. It does not read a stored description of the machine |
| `doctor` | Runs the core checks, the checks of enabled capabilities, and the machine's own checks |
| `apply` | Renders and installs the harness files. `--check` and `--dry-run` change nothing |
| `bootstrap` | The one fresh-machine install (section 7) |
| `todo` | Machine and project to-dos (D37–D39) |
| `decisions` | The kept-decision register (D40–D44) |
| `mistake` | Adds one redacted mistake by hand |
| `review` | The daily mistake-loop review (D20–D23, D30–D31) |
| `hook` | Dry-runs a guard decision. Harness hooks call `steward-hook`, because exit 2 there means "block" and exit 2 from the CLI means usage |
| `mcp-run` | Starts one local MCP server. It reads secret values at launch and writes none into a harness file. HTTP servers are not started here |
| `new command` | Writes a command from the template |
| `capability` | `list`, `enable`, `disable`, `new`, `check` |
| `secret` | `list`, `where`, `add`, `exposed`, `rotated`, `retire`. Values are never printed |

`review` and `secret` are core commands under this proposal. Today `review` lives in the `mistake-loop` capability and `secret` lives in the `secrets` capability. Folding them in is part of D96.

### Policy

`core/policy.md` is the whole always-loaded policy. Each enabled capability appends its `policy.md`, in name order. The machine repository's `rules/policy/*.md` is appended after that, in file-name order, so a machine rule can tighten a capability rule. Personal facts, including hostnames, belong in those files and in `config/`, not in the catalog. The proposed text is the current policy with one change: it no longer tells the agent to install tools with `steward tool add`. That sentence moves into the tools capability, which is optional, and the core policy must not name a command that may be absent. The ceilings sentence stays, because it is principle 11. `core/policy.md` is unchanged until this revision is approved and the build starts.

### Hook engine

Every harness hook runs `bin/steward-hook --agent <harness> <event>`. `hookio.py` turns that harness's payload into one event. `guards.py` loads the guards and runs those whose `KINDS` include the event. `hookrun.py` writes the redacted event, adds the session line, and returns the result. A denial exits 2. Anything that goes wrong exits 1, which all three harnesses treat as carry on. A guard that cannot load is skipped and logged. Guards are a guide, not a security boundary (overview).

Core guards:

| Guard | Blocks |
|---|---|
| `destructive` | Volume deletion, `rm -rf` on data paths, restores that replace grants |
| `secret-output` | Commands that print environments, secret files, or raw platform responses |
| `attribution` | Agent attribution in commits, tags, and pull requests, and `--no-verify` |
| `git-bypass` | Hook-path overrides, identity overrides, and edits to the installed Git hooks. This moves in with commit-authorship |
| `public-port` | Publishing a container port on a public address unless that port is declared |
| `self-merge` | An agent merging a mistake-loop pull request (D30) |
| `todo-files` | Direct edits of to-do files (D37) |
| `decision-format` | A malformed question to the operator (D40, D42) |
| `recount` | Changes while a recount waits for the operator's go-ahead (D110) |
| `steward-files` | Changes to the installed framework, the hook settings and Steward's records (D113) |

`public-port` reads the machine's port declaration and fails closed when that file is missing or invalid. The exposure capability extends the same file with hosts, classes, and routes. The guard stays in the core so principle 11 holds on a machine that has not enabled exposure.

`destructive` and `public-port` stay overridable with `STEWARD_APPROVED=<guard>`, and the override is logged. The other guards are not overridable.

### Checks

A check follows the protocol in `command-standard.md`. `doctor` runs three sets: the core checks, the checks of each enabled capability, and the machine repository's `rules/checks/`. "Core checks only" means the framework ships no other checks in `core/checks/`.

| Check | Looks at |
|---|---|
| `headers-valid` | Command, check, and guard headers |
| `machine-repository` | The machine repository exists, is a clean Git tree, and its JSON is valid |
| `home-layout` | No loose files at the top of the administrator's home (D24) |
| `public-listeners` | Listeners on non-loopback addresses match the declared public ports |
| `secret-file-modes` | Secret-bearing files are not group-readable or world-readable, and the secrets home is 0700 |
| `secrets-index` | The index matches the secrets home. Moves in with the secrets capability |
| `todos-valid` | Every to-do file |
| `decisions-valid` | Every kept decision |
| `mistake-review` | The nightly review is installed, succeeds and is not late (D112) |
| `agent-wiring` | The enforcement layer for each enabled harness is present |
| `commit-authorship` | Git identity and the installed hooks match the machine repository. Moves in with commit-authorship |

`container-limits` moves to the resource-limits capability. It runs when that capability is enabled.

### What else is core

To-dos, operator decisions, and the mistake loop stay in the core. They are how the machine remembers, asks, and learns (principles 4 and 8, D20–D23, D37–D44). The mistake loop's timer is installed by `apply`, because the loop is no longer a capability. The review does nothing when there is no new event (D31).

Commit-authorship stays in the core. Principle 14 says commits are authored by the operator. The Git hooks are the enforcement Git itself runs (D45–D47). The operator's name and email live in the machine repository's `config/identity.json`. The framework has no Git identity.

The secrets index stays in the core, as `secrets.json` in the machine repository (D49–D51). It records name, kind, location, who uses it, how to recover it, and status. It never holds a value. The secrets home is the only place a file secret is stored. The items D52 already deferred stay deferred.

The three core skills ship in every plugin. Their frontmatter is `name` and `description` only, so one file loads in every harness. The adapted pstack skills (D28) are optional skills named in `agents.json` when they are added. They are not part of this core.

## 4. Capabilities

A capability is one folder (D25).

```
<name>/
  capability.json     # name, summary, requires, settings, optional slot
  policy.md           # a few lines, appended when the capability is enabled
  README.md
  install             # executable, idempotent, accepts --dry-run
  uninstall           # executable, idempotent, accepts --dry-run
  commands/           # optional
  checks/             # optional
  guards/             # optional
```

`capability.json` uses the keys `name`, `summary`, `requires`, and `settings`. `name` equals the folder name. `requires` and `settings` are lists. `slot` is optional and is one of `workloads`, `ingress`, or `gate`. Any other key is an error. A machine enables at most one capability per slot. The core does not require any slot to be filled. That is the narrowing of D4 inside D96. The slot rule itself stays.

`settings` names files in the machine repository's `config/` directory. Commands and checks read those files and refuse unknown keys.

`install` and `uninstall` follow the command standard's exit codes. They are safe to run again. `--dry-run` changes nothing. They never print a secret value.

`steward capability check` validates this contract. `steward capability new <name>` writes a folder that passes the check. Without `--machine` it writes into the framework catalog, because a general capability is a framework change. With `--machine` it writes into the machine repository.

`steward capability enable <name>` runs that folder's `install`, then adds the name to `machine.json`. `disable` runs `uninstall`, then removes the name. Neither command rewrites harness files. `steward apply` is the only writer of those files, and installing them still needs the operator's approval.

### Where a capability lives

This is D97. The split:

| Kind | Where | Why |
|---|---|---|
| General | `catalog/<name>` in the framework | One source for every machine (principle 13). Enable records the name and does not copy the folder |
| Machine-specific | `/etc/steward/capabilities/<name>` | It must not enter the framework (principle 9) |

Discovery order for commands, checks, and guards:

1. The machine repository's `commands/` and `rules/`.
2. Each enabled capability in the machine repository.
3. Each enabled capability in the catalog.
4. The core.

The generator reads the same enabled set when it appends policy, then appends `rules/policy/*.md` from the machine repository. A name that exists in both the machine repository and the catalog is an error, reported by `doctor` and by `capability check`. A command name used twice is an error.

## 5. The machine repository

```
/etc/steward/
  machine.json              # name, capabilities, optional role, path overrides
  agents.json               # harnesses, skills, review agent, MCP servers (section 6)
  secrets.json              # index of secret locations; never a value
  config/<capability>.json
  capabilities/<name>/      # machine-specific capabilities
  notes/                    # only what cannot be observed
  decisions/                # kept decisions, one JSON file each
  rules/checks/             # checks from the mistake loop
  rules/guards/
  rules/policy/             # machine rules, appended to the rendered policy
  commands/
  todo/
```

There is no state file. `steward status` prints the live facts (principle 6).

`machine.json` requires `name` and `capabilities`. `role` becomes optional under D96. A role is a named list of catalog capabilities the machine may keep. It is a label and a preset, not a second way to enable capabilities. Bootstrap does not apply a role. D5 leaves room for roles and does not require one.

`agents.json` is strict when it exists. Its keys are `agents`, `skills`, `review_agent`, and `mcp`. `review_agent` is one of the listed harnesses. When the file is missing, D99 wires only the harnesses that are installed: Claude Code when `~/.claude` exists, Codex when `~/.codex` exists, and Cursor when `~/.cursor` exists or `cursor-agent` or `cursor` is on `PATH`. The review agent is Claude Code when that harness is among them, otherwise the first one that is installed.

`secret_env` on an MCP server maps an environment variable to a file name in the secrets home. A local server has `command` (an absolute path) and optional `args`; `mcp-run` reads `secret_env` at launch. An HTTP server has `url` instead of `command`, and exactly one `secret_env` entry for the bearer. The url is `https://<host>/mcp`, or `http://` on loopback. Adapters write the url and the variable name into each harness. They do not write the token. An enabled capability may also ship local servers, with no secrets, in its own `mcp.json` (D106); `agents.json` wins a name clash, and `mcp-run` starts both kinds.

## 6. The canonical model

One description of Steward is rendered into each harness by that harness's adapter (principle 13, D36). Adapters are the only files that know a vendor's paths and file names. When a vendor changes a format, only that adapter changes.

The model has six parts:

| Part | Shape |
|---|---|
| Policy | One Markdown document: the core policy, then each enabled capability's `policy.md`, then the machine repository's `rules/policy/*.md` |
| Hooks | Six events: `session-start`, `prompt`, `before-tool`, `after-tool`, `tool-failed`, `session-end`. Each is a command, `steward-hook --agent <harness> <event>`, and a timeout. A harness with no matching event omits it, and `agent-wiring` reports the gap |
| Skills | `skills/<name>/SKILL.md` with `name` and `description` only |
| Commands | A name, a summary, the `steward` command to run, and an argument hint. The core list is `/todo`, `/doctor`, and `/status`. A capability does not add a slash command; its work is a `steward` command |
| MCP | One entry per server in `agents.json`. A local command is started through `steward mcp-run`. An HTTP entry is a url plus `secret_env` for the bearer, generated into each harness with no token value in the plugin |
| Plugin identity | Name `steward`, the framework version, a description, and author name Steward |

The enforcement layer is the policy and the hooks, installed where the harness cannot turn them off by disabling a plugin (D36). The experience layer is the native plugin: skills, commands, and MCP.

The generated Claude Code plugin carries a README of at least 40 words and `"license": "MIT"` (D98). The framework `LICENSE` is the MIT license.

### Per-harness map

| Canonical | Claude Code | Codex | Cursor |
|---|---|---|---|
| Policy | `/etc/claude-code/CLAUDE.md`, the managed policy file, imports the rendered policy | `~/.codex/AGENTS.md` links to the rendered policy. No machine-wide policy file is known | `/AGENTS.md` links to the rendered policy, and `~/.cursor/rules/00-steward.mdc` holds a generated copy with `alwaysApply: true` |
| Hooks | `SessionStart`, `UserPromptSubmit`, `PreToolUse`, `PostToolUse`, `PostToolUseFailure`, `SessionEnd` in `/etc/claude-code/managed-settings.d/50-steward.json` | The same events except the failure event, in `/etc/codex/requirements.toml`, with `[features] hooks = true` | `sessionStart`, `beforeSubmitPrompt`, `preToolUse`, `postToolUse`, `postToolUseFailure`, `sessionEnd` in `/etc/cursor/hooks.json`, version 1 |
| Skills | `skills/<name>/SKILL.md` in the plugin | `skills/<name>/SKILL.md` in the plugin | `skills/<name>/SKILL.md` in the plugin |
| Commands | `commands/<name>.md` | Rendered as skills. The packaging docs describe skills, not slash commands | `commands/<name>.md` |
| MCP | `.mcp.json`. Local: command `steward mcp-run`. HTTP: `type` `http`, `url`, header `Bearer ${VAR}` | `mcp.json`. Local: `type` `stdio` and `steward mcp-run`. HTTP: `type` `streamable-http`, `url`, `http_headers_helper` `steward mcp-headers` | `mcp.json`. Local: command `steward mcp-run`. HTTP: `url`, header `Bearer ${env:VAR}` |
| Manifest | `.claude-plugin/plugin.json` in a local marketplace | Root `plugin.json` with the Agent Plugins schema, plus `.agents/plugins/marketplace.json` | `.cursor-plugin/plugin.json` |
| Installed at | Marketplace registered in `~/.claude/settings.json` as `steward@steward-local` | A copy under `~/.codex/plugins/cache/steward-local/steward` | A copy under `~/.cursor/plugins/local/steward` |

`apply` copies the Cursor plugin into that local directory. Cursor skips a symlink there whose target sits outside the directory.

`apply` writes only paths it owns. It backs up what it replaces. `--check` reports drift and exits 1 when something differs or validation fails. `--dry-run` reports the same and exits 1 only when validation fails. `--keep <dir>` keeps the rendered tree. `--install` writes, and it requires the operator's approval. `steward bootstrap` supplies that approval when it runs `steward apply --install`, because running bootstrap is the approval (D100).

### What was verified for this map

Verified from vendor documentation on 2026-11-25. No harness CLI is installed in this workspace, so none of this was re-run in a live session. `claude plugin validate` did not run.

- Claude Code loads a managed policy from `/etc/claude-code/CLAUDE.md` on Linux, and managed settings from `/etc/claude-code/managed-settings.json` and `managed-settings.d/*.json`. A user or project `disableAllHooks` does not turn off managed hooks. The hook events in the table are still in the hooks reference. `claude plugin validate` checks the manifest. With `--strict`, a missing version, description, or author fails the check. A README of at least 40 words, not counting words in code blocks, and a `LICENSE` file or a `license` field are required to submit the plugin to Anthropic's directory. The plugin loads without them, and `claude plugin validate` does not check them. The plugin rendered today has neither.
- Codex plugin packaging uses a root `plugin.json` (`$schema` `https://agent-plugins.org/schemas/1.0.0/plugin.schema.json`), a `skills/` directory, and `mcp.json`. Marketplace entries carry an installation policy, an authentication policy, and a category. Current Codex config accepts hooks in `requirements.toml`.
- Cursor's Linux enterprise hook file is `/etc/cursor/hooks.json`. It is the highest-priority source, and a deny from any source wins. The events in the table are in the current hooks reference. A local plugin lives at `~/.cursor/plugins/local/<name>` with `.cursor-plugin/plugin.json`, and that format includes skills, commands, and `mcp.json`.

Carried from the current adapters and from `docs/agent-hooks.md` (verified 2026-11-23), and not re-checked against a live session or a newer vendor page in this pass:

- Codex policy at `~/.codex/AGENTS.md`, and the claim that Codex has no machine-wide policy file.
- The Cursor rule file `~/.cursor/rules/00-steward.mdc`.
- Hook payloads, exit code 2, and session-start context fields.
- Whether Cursor fires `preToolUse` for `AskQuestion`, and whether Codex fires it for `request_user_input`.

`docs/agent-plugins.md` and the adapter changes wait until this revision is approved.

## 7. Install

`steward bootstrap` is the one fresh-machine command. It is safe to run again. D100 replaces the part of D96 that stopped after wiring harnesses already on the machine. D101 adds the operator sign-in walkthrough after the CLIs are installed and before authorship and apply. D99 is unchanged: when `agents.json` is absent, `steward apply` still wires only the harnesses it can see.

1. Require Python 3.11 or later. The framework tree is already on the machine, at `/opt/steward` or at `STEWARD_HOME`.
2. Create `/etc/steward` when it is missing: `machine.json`, `config/`, `commands/`, `rules/checks/`, `rules/guards/`, `rules/policy/`, `decisions/`, `todo/`, `notes/`, `capabilities/`, and an empty `secrets.json`. Create `/var/lib/steward` and the secrets home at mode 0700. The operator's Git name and email go in `config/identity.json`, which is where commit-authorship reads them. Bootstrap refuses to invent them.
3. Install Claude Code, Codex, and Cursor when their CLIs are not already present. The installers are the vendors' documented scripts, with no Steward-chosen version: `https://claude.ai/install.sh`, `https://chatgpt.com/codex/install.sh`, and `https://cursor.com/install`. Bootstrap records the version each CLI reports.
4. Walk the operator through signing in to each harness (D101). Detect a signed-in session with that vendor's status command when possible. When a harness is not signed in, print that vendor's documented login, raise `OperatorNeeded`, and exit so a re-run continues. Bootstrap does not invent credentials, read credential files, or paste tokens.
5. Write `agents.json` for those three harnesses. The review agent is Claude Code. If a CLI is still missing, bootstrap writes no `agents.json` and stops, so the loader is not left a file it rejects.
6. Install the commit-authorship Git hooks from the identity in the machine repository.
7. Run `steward apply --install` for the harnesses in `agents.json`. That writes the policy, the hook engine, the guards, and the three harness plugins. Running bootstrap is the operator's approval for this install. Bootstrap passes it through and does not ask again. Apply runs after sign-in so every harness is wired with no further manual step.
8. Run `steward doctor` and print the result. Doctor's exit code is bootstrap's result. Exit 0 finishes the install. Any other exit stops bootstrap, and bootstrap does not say that doctor passed. A check that cannot run yet exits 3, which doctor treats as skipped, and skips alone do not fail doctor. `agent-wiring` fails when a signed-in or otherwise installed harness is not wired.

Bootstrap stops there. Base packages, SSH hardening, Docker, Tailscale, Coolify, the Authelia gate, and Traefik run when the operator enables the capability that owns them. That is the narrowing of D93 inside D96, which D100 keeps. D92, D94, and D95 stay. On the first machine, D94 still means enabling Coolify, Traefik, and the gate after bootstrap, by name. D104 made Authelia that gate in place of Authentik.


`steward apply` is how an existing machine is brought back in line. It renders the canonical model, validates it, and with `--install` writes the enforcement layer and the plugins.

## 8. Migration of existing capabilities

Nothing moves in this revision. After the operator answers section 9, each capability is moved once, in its own commit, and it has to pass the contract and its existing tests. Git history keeps every folder. A drop removes the folder from the tree and leaves it in history. No folder is rewritten to sneak past the contract.

`device-testing` is specified (D90) and is not in the tree. There is nothing to move. It stays a future catalog capability until the operator asks for it.

| Capability | Proposal | Reason |
|---|---|---|
| `access` | Move to the optional catalog | SSH, the firewall, and login watching are a machine profile (D53–D57). The core runs without them |
| `artifact-delivery` | Move to the optional catalog | Publishing files for download is a product feature (D89) and depends on the web stack |
| `authelia` (was `authentik`, D104) | Move to the optional catalog | It fills the gate slot (D4, D71, D104). The core does not require a login gate |
| `backups` | Move to the optional catalog | Restic and the backup ledger (D75–D78, D91) matter once a machine has data to protect |
| `commit-authorship` | Keep built in | Principle 14. Fold the hooks, the check, and `git-bypass` into the core |
| `coolify` | Move to the optional catalog | It fills the workloads slot. The core does not require a platform |
| `exposure` | Move to the optional catalog | Hosts, classes, outside-in checks, and middlewares (D58–D61) are the web half. `public-port` and `public-listeners` stay in the core |
| `health` | Move to the optional catalog | Disk, certificates, reboots, and the doctor timer (D83–D86) are the health capability. `doctor` itself stays in the core and still runs on demand |
| `mistake-loop` | Keep built in | The learn loop is the framework (D20–D23). Fold `review` and the timer into the core |
| `private-web` | Move to the optional catalog | It needs all three platform slots (D59) |
| `resource-limits` | Move to the optional catalog | Ceilings are per machine (D62–D65). `container-limits` and `unbounded-job` move with it. The core policy keeps the one-line rule, so principle 11 is written until the capability is enabled |
| `secrets` | Keep built in | Principle 14 and D49–D51 are one surface. Fold the index, the home, the commands, and `secrets-index` into the core. The index stores no values. D52 stays deferred |
| `toolbox` (D106) | In the optional catalog | One shared image of everyday agent tools, run in throwaway containers. Needs `workspaces` |
| `reverse-engineering` (D107) | In the optional catalog | REA, Ghidra, JADX and Apktool in the toolbox, REA's skill and MCP server for every agent |
| `tools` | Move to the optional catalog | The registry, pinned installs, and the package list (D79–D82) are optional. The reserved tool home stays |
| `traefik` | Move to the optional catalog | It fills the ingress slot |
| `workspaces` | Move to the optional catalog | The project account and the registry (D66–D68) are a machine choice. Project to-dos already travel inside the project |

Nothing is dropped. A drop would set aside an approved decision, and the operator did not drop any.

## 9. Answers recorded on 2026-11-25

The operator answered the four questions. The decisions are D96–D99.

1. The built-in list in section 3 and the classification in section 8 are confirmed. `resource-limits` stays in the catalog. The full secrets index stays in the core. Nothing is dropped.
2. Capabilities live in the framework catalog and in the machine repository, as section 4 says.
3. The license is MIT.
4. A machine with no `agents.json` wires only the harnesses D99 detects. It does not wire all three. That is `steward apply` when the file is absent. Bootstrap follows D100: it installs the three CLIs and writes `agents.json` for them.
