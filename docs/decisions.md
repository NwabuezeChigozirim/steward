# Decisions

The operator approved D1–D95. D33–D35 settle the design's open questions and narrow D15 and D30. D36–D39 add native agent plugins and to-dos. D40–D44 add the operator-decision standard. D45–D91 come from the capability reviews. D92–D95 come from the rebuild. They are the basis for the design the operator approved on 2026-11-23. Change one only with the operator's approval, and record the change here.

The operator approved D96–D99 on 2026-11-25. They narrow D4 and D93. D92, D94, and D95 stay as approved. `design.md` is the target those decisions produce.

D100, recorded on 2026-11-25, replaces the bootstrap sentence in D96. D99 stays.

D101, recorded on 2026-11-25, adds the operator sign-in walkthrough to bootstrap after the harness CLIs are installed. D100's install and apply sequence stay; sign-in comes before authorship and apply.

D102, recorded on 2026-11-25, keeps a machine's project hostname zone in that machine's repository. The framework accepts a host under `project_zone` and does not name the zone.

D103, recorded on 2026-11-26, narrows the Coolify sentence in D71. The dashboard is one declared public HTTPS host. Two-factor authentication stays. The tailnet is not required for Coolify. The exposure tailnet class stays.

"Operator" is the person who gives the agents their instructions. "Machine" is a server that Steward runs on.

## A. Goal and scope

| # | Decision |
|---|---|
| D1 | Build a portable framework that turns a machine into one the operator's agents run. The operator gives instructions; the agents set up what they need and do the work within enforced limits. |
| D2 | Support Claude Code, Codex and Cursor from the start. No dependence on one agent vendor. |
| D3 | Version 1 targets Linux servers only. macOS and Windows are out of scope. |
| D4 | Platform-neutral. The core requires one workload platform, one web entry point and one login gate. Coolify, Traefik and Authentik are the first plug-in for those slots. |
| D5 | Leave room for machine roles, such as a development machine and a hosting machine. Coordination between machines comes later. |
| D6 | Build privately, publish as open source later. The framework holds nothing personal: no domains, addresses, devices, projects or Git identities. Those live only in each machine's own repository. |
| D7 | The framework is about the environment: making the machine push every agent toward good results. Coding style and product workflow are out of scope. |

## B. Process

| # | Decision |
|---|---|
| D8 | Three phases: (1) review of the existing setup, done; (2) design, approved by the operator; (3) build in this workspace, then move the first machine onto Steward. |
| D9 | No changes to the first machine's live configuration until the design is approved. |
| D10 | Order of phase 2: this register, then the overview and governing principles, then the detailed design. |

## C. Where information lives

| # | Decision |
|---|---|
| D11 | Rules and intent are Markdown in Git, one small file per topic. The policy every agent loads at startup stays very short. |
| D12 | Current facts are read from the live machine by commands, not stored. Documents record only what cannot be observed: why, owner, intent, and things outside the machine. |
| D13 | Procedures become commands. Prose shrinks to "run X". |
| D14 | History lives in the Git log and short decision records, not in a state file. |
| D15 | Settings that scripts read live in small structured files in Git. |
| D16 | No retrieval database, no cloud database and no MCP server for now. Revisit when there are several machines. If structured data outgrows files, SQLite is the next step. |

## D. Enforcement

| # | Decision |
|---|---|
| D17 | Anything repeatable becomes code behind one CLI. The CLI lists its commands from a header in each one, with no separate list to fall out of date. Every command has `--help`, a dry run for anything that writes, verification of its result, and never prints secret values. |
| D18 | Enforcement ladder, strongest first: make it impossible; a hook that blocks it; a check that detects it; a command that does it the right way; a written rule, last, only for judgment calls. |
| D19 | Write a command or check on the second occurrence of a mistake. Secrets, exposure and destructive actions get one on the first. |

## E. Repeated-mistake loop

| # | Decision |
|---|---|
| D20 | One small logger, called from the hooks of every agent, writes redacted events to one shared log: blocked actions, failed commands, `doctor` findings and operator corrections. Mistakes count per machine, not per agent. The operator can add an entry by hand. |
| D21 | A scheduled agent run groups new entries into mistake types in a ledger. At two occurrences it drafts a fix with its ladder level and scope. The correct action becomes the command; the wrong action becomes the test the rule must catch. |
| D22 | The operator approves machine-wide fixes. Project fixes go into the project as a reviewable change. Every rule must fail on the real past mistake before it is accepted, and every rule can be switched off. |
| D23 | Scope is machine-wide (shared systems, or two or more projects), role, this machine only, or project. When unsure, start at project level and promote when the same type appears in a second project. |

## F. Organisation

| # | Decision |
|---|---|
| D24 | One fixed place for each kind of thing: framework code, machine settings, generated state, tools, secrets, backups and workspaces. Agent tools are installed only through the CLI, so every agent finds them. No loose files in the administrator's home directory. |
| D25 | One folder per capability, holding its policy text, commands, checks, and install and uninstall steps. Adding or removing a capability means adding or removing one folder. |

## G. pstack

| # | Decision |
|---|---|
| D26 | Take only the parts of pstack the framework needs, not the whole package. pstack is MIT-licensed; copied parts keep its copyright notice. |
| D27 | Leave any existing full pstack installation on the first machine alone until the migration. |
| D28 | The parts taken are the skills `correct`, `reflect` and `recall`, and the principles "encode lessons in structure", "build the lever", "prove it works", "make operations idempotent" and "fix root causes". They are adapted to work the same on all three agents. |

## H. Settled open items

| # | Decision |
|---|---|
| D29 | The framework is called Steward and its CLI `steward`. Check that the name is available on GitHub and npm before the public release. |
| D30 | Machine-wide fixes are approved by pull request; merging is the approval. Agents must not be able to merge their own proposals. |
| D31 | The scheduled review runs daily and is skipped when nothing is new. Proposals reach the operator as one digest. |
| D32 | Testing on a fresh machine, including binding Docker ports to the loopback address by default, happens in phase 3. The operator chooses the test method then; a paid test server needs the operator's approval. |

## I. Design questions settled

| # | Decision |
|---|---|
| D33 | Self-merge protection (D30) in two stages: a guard blocks agents from merging rule proposals during the build; before the mistake loop goes live, agents get their own GitHub account and rules sit in a protected repository that needs the operator's approval. Check whether a private protected repository needs a paid GitHub plan. |
| D34 | The agent that runs the daily review is a setting in `agents.json`. The default is Claude Code. |
| D35 | Settings files are JSON (narrows D15), chosen because it is strict: a malformed file fails instead of being half-read, which forces agents to write it correctly. Each file may carry a `"_note"` field for a human explanation, and `steward doctor` validates every file's shape. The same preference applies throughout Steward: reject what is malformed, require explicit values. |

## J. Agent plugins and to-dos

| # | Decision |
|---|---|
| D36 | Each agent gets Steward in two layers generated from one core. The enforcement layer (policy, guard hooks, mistake logger) is installed at the strongest machine-level place the agent offers, so disabling a plugin cannot turn it off. The experience layer (skills, slash commands, subagents, MCP) is a native plugin per agent, optimised for that agent's plugin system. The plugins are generated, never edited by hand. |
| D37 | To-dos are stored as one JSON file per to-do, changed only through `steward todo`. A guard blocks direct edits and `doctor` validates every file. They replace the single backlog file. |
| D38 | Machine-wide to-dos live in the machine repository; project to-dos live inside the project's own repository, in `.steward/todo/`. |
| D39 | Reminders come as one line added at the start of every agent session, listing open and due to-dos. No reminder channel outside chat for now. A to-do stays context, not an instruction. |

## K. Operator decisions

| # | Decision |
|---|---|
| D40 | How agents ask the operator is enforced, not only taught: a guard on the agent's question tool rejects malformed questions, a hook records every answer, a `doctor` check validates kept decisions, and each agent's plugin carries the skill. |
| D41 | Two tiers of record. Every answer goes to a temporary local answer log, deleted after 30 days. Only decisions that a future agent would otherwise redo, reverse or re-ask are kept permanently, so the register stays small (principle 8). |
| D42 | Each option shows its pros, its cons, and how easy it is to undo. A recommended option comes first with its reason. An unclear answer is asked again, never guessed. |
| D43 | Agents ask only for the operator's decisions: high or critical risk, hard to undo, money, credentials, scope, taste, or anything the operator said they want to decide. Otherwise they choose the sensible default and say so. |
| D44 | Kept decisions are one JSON file each, with a generated register (`steward decisions`). This replaces D14's Markdown decision records. |

## L. Capability reviews

Each capability is reviewed before it is built (operator, 2026-11-23): what it does today, its weaknesses, upgrades and security hardening. The build follows these decisions; capabilities are built one at a time after every review is done.

### commit-authorship

| # | Decision |
|---|---|
| D45 | Attribution is removed automatically: a `prepare-commit-msg` hook strips agent attribution lines before the commit, `commit-msg` still rejects anything left, and every removal is logged to the mistake log. |
| D46 | The operator's identity is enforced everywhere: name and email set machine-wide for every account, `user.useConfigOnly` so Git never guesses an identity, and author and committer must be on the operator's allowed-identities list in the machine repository (with per-repository entries for the operator's other emails). |
| D47 | Loopholes closed: a `pre-push` hook scans every outgoing commit and annotated tag (author, committer, trailers); a guard blocks hook-path overrides, identity overrides with other identities, and edits to the installed hooks. |
| D48 | Saved for later as improvements (Steward project to-dos): signed commits, authorship beyond Git (files, manifests, image labels), a GitHub Action against cloud-agent commits, GitHub API and MCP coverage in the attribution guard, and an incoming-commit check. |

### secrets

| # | Decision |
|---|---|
| D49 | The secrets index is structured: `secrets.json` in the machine repository (name, location, used by, recovery entry, status), the `steward secret list / where / add / exposed / rotated / retire` commands, and a `doctor` check that every listed file exists with safe modes and every secret file is listed. Values are never stored in it. |
| D50 | An exposed secret is tracked until rotated: `steward secret exposed` marks it, logs the event and adds a rotation to-do with a reminder; the session-start line shows how many rotations are owed. |
| D51 | Secret files have one home, `/var/lib/steward/secrets/` (root, 0700 and 0600); existing ones move there during the migration, one at a time with their users updated. |
| D52 | Not chosen now: keeping secrets out of agent settings (MCP bridge), paste detection in prompts, and the transcript scan. Saved for later: an encrypted recovery export, rotation intervals with overdue alerts, and running agents as a non-root user. |

### access

| # | Decision |
|---|---|
| D53 | Steward manages SSH with a hardening profile: its own drop-in read first (keys only, root by key, no X11 forwarding, fewer attempts), applied with validation, a fresh-login test and automatic revert unless confirmed; `doctor` checks the live settings match. |
| D54 | Access protections: an inventory of authorized keys and login-capable accounts with owner and purpose, checked by `doctor`; UFW's built-in rate limit on SSH; Docker-aware firewall rules in `DOCKER-USER` that follow `exposure.json` (tested on a fresh machine first, D32); and `steward firewall allow / deny` with automatic rollback, always asking the operator first. |
| D55 | Also built now: fail2ban, and alerts on logins from new addresses. The alert needs a channel outside chat, which D39 deferred; the channel is chosen when this is built. |
| D56 | Saved for later: SSH reachable only over Tailscale. |
| D57a | Alerts (new SSH login sources, and later other urgent findings) go to the event log and the session line only; an outside channel is chosen later. |
| D57 | Applied on the first machine on 2026-11-23, at the operator's request and outside the build: SSH password login turned off with a keys-only drop-in read before cloud-init's, using the safe-apply steps (backup, validation, automatic revert, tests with password refused and key login working, then confirmation). This is the reference procedure for the SSH profile. |

### exposure

| # | Decision |
|---|---|
| D58 | `exposure.json` declares every public port and every web host, each with its class, reason, owner and an optional expiry date. Checks compare live listeners and routes with it; anything undeclared is a finding. |
| D59 | New web apps are private by default: behind the login gate unless declared public with a reason. Coolify's automatic hostname is cleared before the first deploy, and a check flags any auto-generated hostname. |
| D60 | Exposure upgrades: scheduled outside-in verification (private hosts must redirect to the login, also with a forged identity header; public hosts must answer with a valid certificate); expiring exposures flagged by `doctor` and the session line; a security-headers middleware on public routes (HSTS, frame protection, nosniff, referrer policy; opt-out per host with a reason); and path-level gating for public apps with private areas. |
| D61 | A third class, tailnet-only: routes that answer only to Tailscale addresses, for admin panels such as Coolify. The classes are public, private (behind the login gate) and tailnet. |

### resource-limits

| # | Decision |
|---|---|
| D62 | Agent sessions and everything they start run in one systemd slice with a generous ceiling (for example 4 of 6 cores and 60% of memory, set per machine) and lower CPU and memory priority than production containers. This replaces the first machine's rule against capping operator sessions, from the migration onward. |
| D63 | Heavy host jobs run through `steward run [--cpu N --mem SIZE] -- <command>`, a bounded scope with defaults; a guard points builds, installs and test suites started without it to `steward run`. |
| D64 | Resource upgrades: pressure alerts in `doctor` (containers above 80% of their memory ceiling, out-of-memory kills naming the app, CPU pinned at its ceiling, heavy swap use); right-sizing from a light usage sampler with `steward limits suggest`, applied only with the operator's approval; and ceilings set at creation by Steward's platform commands, with the reconcile timer kept as a backstop. |
| D65 | Not chosen: priority weights favouring production containers over agent work beyond the agent slice itself. |

### workspaces

| # | Decision |
|---|---|
| D66 | Every workspace has `.steward/project.json` (purpose, status active or archived, expected remote, backup policy). `steward new-project` creates the folder with Git, the operator's identity, a private GitHub remote, a `.gitignore`, a README and a project rules file pointing to Steward. `doctor` flags unregistered folders and active projects without Git, a remote, or pushed commits. |
| D67 | Default ACLs on the workspace root keep files created by root editable by the workspace account; `steward fix-ownership <project>` repairs existing files and `doctor` reports drift. |
| D68 | Workspace upgrades: stale-work alerts (uncommitted or unpushed work older than a set number of days, as a finding and a session-line reminder for that project); `steward project archive` (checksummed tarball in the backup directory, workspace removed only after the operator approves); and a disk report with `steward clean` for rebuildable caches, showing what would go first. |
| D69 | Not chosen: a check for secret-looking files committed in workspace repositories. |

### hosting platform (coolify, traefik, authelia (was authentik, D104), private-web)

| # | Decision |
|---|---|
| D70 | Platform versions are pinned: auto-update is off, and `steward platform update <component>` backs up, shows what changes, updates, verifies and records the version in the machine repository; `doctor` flags versions that fall behind. |
| D71 | Login protections: every login-gate account needs an authenticator app or passkey; each private app has an access policy naming who may open it (new apps default to the operator only); the Coolify admin account uses two-factor login; and admin dashboards are reachable only through their gated host or the tailnet class, never on a raw published port. `doctor` checks each of these. |
| D72 | Safe platform commands: `steward deploy` with a health wait and automatic rollback to the previous image; safe app creation (private by default, ceilings set, automatic domain cleared before the first deploy, verified from outside); Traefik changes only through Steward-owned files with backup, reload check and automatic rollback; and `steward gate open <host> --for <time>` that closes the gate again automatically. |
| D73 | Requests to private hosts are written to a rotated Traefik access log on the machine, with a retention limit because it holds IP addresses. |
| D74 | Not chosen: scoped, expiring API tokens. |

### backups

| # | Decision |
|---|---|
| D75 | Every data store is accounted for in `backups.json`: each database and volume has a backup job or an explicit "not needed" with a reason (cache, rebuildable). A check flags undeclared stores. Job types: database dump, volume archive, file paths, and platform (Coolify's database and master key, Authentik's database). |
| D76 | The engine is restic. Backups are encrypted so that two keys can open them: the operator's and a machine key in the secrets home, so the machine can restore itself and off-site copies are unreadable to anyone else. The restic repository password is tracked as a critical secret. |
| D77 | The off-site target is chosen when backups are built; until then backups stay on the machine. A paid target needs the operator's approval. |
| D78 | The scattered dumps and backup files are moved into the backup home or deleted after the operator approves each one, and `home-layout` keeps it that way. Not chosen: restore drills, freshness and integrity checks, and automatic snapshots before deploys and migrations. |
| D91 | Git is the backup for code: every project is pushed to its remote, and dependencies, images and build output are never backed up, because reinstalling them is quicker and cleaner. The backup job covers only what cannot be rebuilt from code: databases, uploaded files and app state in volumes, secrets, and platform state. Every other store is declared `rebuildable` with a reason. Refines D75 (operator, 2026-11-25). Until the operator picks an off-site target, backups stay on the machine; the operator's key is encrypted with age to the operator's SSH public key and published only with the operator's approval. |

### tools

| # | Decision |
|---|---|
| D79 | Every tool is registered: a `tool.json` per tool (name, version, source, checksum, purpose, installed by, update method, who may run it); `steward tool add / list / info / remove`; new tools install under `/opt/steward-tools/` with links in `/usr/local/bin`; `doctor` flags unregistered commands on the PATH and tools under `/opt`. Existing tools are registered where they are during the migration. |
| D80 | Installs are pinned and verified: `steward tool add` needs a pinned version plus a checksum or a signed source (apt repository, npm integrity); a guard blocks piping a download into a shell and points to `steward tool add`. |
| D81 | Updates: `steward tool outdated` lists pending updates for system packages, npm and registered tools, and updates run through a recording command. Agent CLIs keep their own automatic updates, with their versions recorded. |
| D82 | The allowed host packages become a JSON list checked by `doctor`, and each tool states whether the workspace account may run it, with links and permissions following. |

### health

| # | Decision |
|---|---|
| D83 | Health checks in `doctor`: disk and inode use with a "full in N days" forecast; failed systemd units (with a reviewed ignore list) and unhealthy or restart-looping containers; certificates within 21 days of expiry, clock synchronisation and journal size; pending security updates and how long a required reboot has been waiting. |
| D84 | `doctor` runs on a timer every few hours, keeps its latest result, and every agent session starts with one line summarising it next to the to-do line; `steward status` shows it. |
| D85 | `steward reboot` runs preflight checks, reboots at a time the operator chooses, then verifies containers are healthy and routes answer, and records the result. Always with the operator's approval. |
| D86 | Safe automatic fixes, logged: cap the system journal and remove dangling Docker images; never restart services. Not chosen: an outside uptime monitor. |

### skills

| # | Decision |
|---|---|
| D87 | `agents.json` lists the skills Steward renders for each agent, without enforcement: skills and plugins installed by other means are left alone and not checked. |
| D88 | No vetting of third-party skills and plugins. Not chosen: evals for Steward's own skills, project-level skills, and a keep-or-remove pass over existing skills during the migration. D27 and D28 still apply: the full pstack install is retired at migration and the adapted set ships with Steward. |

### artifact-delivery

| # | Decision |
|---|---|
| D89 | Each published artifact has a record (who, when, why, checksum, source path) and an expiry date; a check lists expired artifacts for removal with the operator's approval. Expiring share links let someone without a gate account download one file until the link expires. Not chosen: a secret scan before publishing. |

### device-testing

| # | Decision |
|---|---|
| D90 | Files arriving through the phone inbox are logged and old ones are flagged for removal; a command saves screenshots or screen recordings from a test run into the project's artifacts. Not chosen: a phone-safety guard, and limiting the capability to the dev role. |

### rebuild (operator, 2026-11-25)

| # | Decision |
|---|---|
| D92 | The first machine is wiped and rebuilt from a fresh OS with Steward. Nothing is carried over: code lives in its Git remotes, and all data, app state, secrets and sign-ins on the machine are given up. |
| D93 | `steward bootstrap` turns a fresh Ubuntu 24.04 into a Steward machine in re-runnable steps: base system and SSH hardening, Docker with containers bound to the loopback address by default, Tailscale, Coolify at a pinned version with its admin ports private, Authentik as the login gate with MFA, the three agents pinned, then Steward itself; it ends when `steward doctor` passes. The operator does every sign-in (device codes). It is built before the wipe and first runs on the rebuilt machine. |
| D94 | On the rebuilt machine the agents still run as root; a dedicated agent account stays a parked to-do. The same hostnames and the same platform (Coolify, Traefik, Authentik) are used. |
| D95 | Each machine's own settings repository is a private GitHub repository, so a machine's settings survive a wipe and rule proposals become real pull requests. |

## M. Lean core (operator, 2026-11-25)

D96 replaces the sentence in D4 that the core requires a workload platform, a web entry point, and a login gate. The core is the machinery every machine runs. A platform is a capability a machine enables. Slots stay, and a machine still enables at most one capability per slot, so a different platform still plugs in without a fork.

D96 also replaces the bootstrap sequence in D93. `steward bootstrap` installs Steward and wires the harnesses that are on the machine. Base packages, SSH hardening, Docker, Tailscale, Coolify, and Authentik stay specified as the capabilities that own them, and they run when that capability is enabled. D92, D94, and D95 are unchanged: the first machine is still rebuilt from Git and its secrets, agents still run as root, and that machine still uses Coolify, Traefik, and Authentik by enabling those capabilities. D100 replaces the bootstrap sentence in this paragraph.

| # | Decision |
|---|---|
| D96 | The core is the CLI (`help`, `status`, `doctor`, `apply`, `bootstrap`, `todo`, `decisions`, `mistake`, `review`, `hook`, `mcp-run`, `new command`, `capability`, `secret`), `core/policy.md`, the hook engine, the guards `destructive`, `secret-output`, `attribution`, `git-bypass`, `public-port`, `self-merge`, `todo-files`, and `decision-format`, the core checks (including `public-listeners`, `secrets-index`, and `commit-authorship`), the machine-repository layout, to-dos, operator decisions, the mistake loop, the harness generator, and one fresh-machine install. Commit-authorship, the mistake loop, and the full secrets index (`list`, `where`, `add`, `exposed`, `rotated`, `retire`, the secrets home, and `secrets-index`) are built in. These move to the optional catalog and are not dropped: `access`, `artifact-delivery`, `authentik`, `backups`, `coolify`, `exposure`, `health`, `private-web`, `resource-limits`, `tools`, `traefik`, `workspaces`. `doctor` stays in the core. `machine.json` keeps `name` and `capabilities`; `role` is optional. |
| D97 | General capabilities live in the framework at `catalog/<name>`. Machine-specific capabilities live in the machine repository at `capabilities/<name>`. `steward capability enable` records the name and does not copy the folder. The loader, guard discovery, check discovery, command discovery, and the generator read both places. A name in both places is an error. |
| D98 | The framework is MIT. The generated Claude Code plugin sets `"license": "MIT"` and includes a README of at least 40 words. |
| D99 | When `agents.json` is absent, `steward apply` wires only harnesses it can see: Claude Code when `~/.claude` exists, Codex when `~/.codex` exists, Cursor when `~/.cursor` exists or `cursor-agent` or `cursor` is on `PATH`. It does not wire all three. `agent-wiring` fails when a harness is installed and not wired. |

## N. Bootstrap installs the core and the harnesses (operator, 2026-11-25)

D100 replaces the sentence in D96 that `steward bootstrap` only installs Steward and wires the harnesses already on the machine. The rest of D96 stays: base packages, SSH hardening, Docker, Tailscale, Coolify, Authentik, and Traefik remain capabilities. D99 stays: when `agents.json` is absent, `steward apply` still wires only the harnesses it can see.

The repository has no pinned, checksummed install for Claude Code, Codex, or Cursor. Pins that once lived in bootstrap left with D96, and inventing a new pin would freeze a version the vendor did not ask Steward to freeze. D81 already says those CLIs keep their own updates. Bootstrap runs each vendor's documented installer, passes that vendor's documented switch for a root or non-interactive run, and records the version the CLI reports. It does not pass a version.

| # | Decision |
|---|---|
| D100 | `steward bootstrap` installs the core. It installs Claude Code, Codex, and Cursor when their CLIs are not already present, using the vendor installers (`https://claude.ai/install.sh` with bash, `https://chatgpt.com/codex/install.sh` with sh, `https://cursor.com/install` with bash) and no Steward-chosen version. It writes `agents.json` for those three harnesses, installs the commit-authorship Git hooks, and runs `steward apply --install`. Running bootstrap is the operator's approval for that install, so there is no second prompt. `steward doctor`'s exit code is the result, and bootstrap does not report success when doctor fails. When a harness CLI is missing, bootstrap does not write an `agents.json` the loader rejects. Base packages, SSH hardening, Docker, Tailscale, Coolify, Authentik, and Traefik are not installed. |

## O. Bootstrap walks the operator through harness sign-in (operator, 2026-11-25)

D101 narrows the gap left by D93's "the operator does every sign-in" after D96/D100 removed the old platform bootstrap. Installing the CLIs is not enough: agents need a signed-in session before the machine is ready. Bootstrap guides that sign-in and then finishes wiring with no further manual step.

| # | Decision |
|---|---|
| D101 | After `steward bootstrap` installs the Claude Code, Codex, and Cursor CLIs, it walks the operator through signing in to each one, then continues with `agents.json`, commit-authorship, `steward apply --install`, and `steward doctor`. It detects a signed-in session with that vendor's status command when possible (`claude auth status`, `codex login status`, `cursor-agent status`). When a harness is not signed in, bootstrap prints that vendor's documented login (Claude Code: `claude auth login`; Codex: `codex login --device-auth` on a headless machine, or `codex login`; Cursor: `NO_OPEN_BROWSER=1 cursor-agent login`), raises `OperatorNeeded`, and exits so a re-run continues. It does not invent credentials, read credential files, or paste tokens into chat. After every harness is signed in there is no further manual step: bootstrap writes `agents.json`, installs commit-authorship, runs `steward apply --install`, and runs doctor. `agent-wiring` fails when a signed-in or otherwise installed harness is not wired. |

## P. Project hostnames stay on the machine (operator, 2026-11-25)

The operator decided that a machine may already have a wildcard zone pointed at it, and that each project is served at a short name under that zone. The zone is personal (D6), so the framework does not name it. The machine records the zone in `config/platform.json` and the rule that names it in `rules/policy/`.

| # | Decision |
|---|---|
| D102 | When `config/platform.json` sets `project_zone`, `steward app create` accepts only a host that is one short name under that zone. It does not buy a domain and it does not call a DNS provider: the wildcard is already configured. The zone and the machine rule that names it live in the machine repository, which `steward apply` appends after capability policy. A machine with no `project_zone` is unchanged. |

## Q. Coolify admin is a public host (operator, 2026-11-26)

The operator reached Coolify at one public HTTPS hostname and protected it with Coolify two-factor authentication. Tailscale is not installed. D71's Coolify sentence, which sent admin dashboards through a gated host or the tailnet class, is too narrow for that choice. The exposure tailnet class stays for other hosts.

| # | Decision |
|---|---|
| D103 | The Coolify dashboard is the public HTTPS host named by `coolify_admin_host` in `config/platform.json`, declared `public` in `exposure.json`. Coolify two-factor authentication stays required. The Coolify API and MCP stay on loopback. Coolify's allowed-IP list is empty, which in Coolify means anywhere, so the public admin URL is reachable. The tailnet ranges are not written. The Coolify container publishes no port on a public address; those ports stay on `127.0.0.1`. `doctor` checks the host, the empty allowlist, two-factor authentication, and the raw ports. |

## R. Authelia replaces Authentik as the login gate (operator, 2026-12-11)

D104 replaces Authentik with Authelia wherever D4, D71, D72, D93, D96 and D100 name the login gate. The gate stays a capability in the `gate` slot, so the core is unchanged and another gate can still plug in.

| # | Decision |
|---|---|
| D104 | The login gate is Authelia, the catalog capability `authelia` in the `gate` slot; `catalog/authentik` is removed and stays in Git history. Authelia runs as one container, `steward-gate` (pinned in `config/platform.json` as `authelia`, about 55 MiB), with a users file and SQLite in `/var/lib/steward/gate` and three generated secrets in the secrets home. Its policy denies by default and asks the owner's password plus a TOTP code or passkey (`two_factor`) for every gated host. The forwardAuth middleware is `steward-gate@file`, which exposure.json's `gate_middleware` names; the sign-in page is a declared public host. Only the operator sets the password (`steward gate passwd`) or reads an enrolment code (`steward gate code`), both refused without a terminal; the hash is PBKDF2-SHA512. `steward gate open/close` keeps the D72 break-glass. D71's per-app access policy becomes the gate's single rule (the `owners` group) until a machine has more than one gate user. Not chosen: Authentik (Postgres and Redis, about 1.5 GB), Tinyauth (younger, fewer features), a login inside each app. |


## S. File sharing (operator, 2026-12-11)

| # | Decision |
|---|---|
| D105 | The catalog capability `file-share` serves files for download from the internet in three modes: `public` (anyone with an unguessable link), `code` (the link and an 8-character code Steward generates, shown once and stored as a scrypt hash; 5 wrong tries per address per share, 50 in all, per 15 minutes), and `private` (only the gate's owner, at `/me`, routed through `steward-gate`). Shares expire after 7 days unless `--days`, `--until` or `--permanent` says otherwise; files are at most 500 MiB; files are added from the command line by path and copied, never moved. One small standard-library server (`steward-files`, 0.5 CPU, 128 MiB) on one public host with `/me` declared a private path. Each download is logged (time, address, result) for 30 days and counted in `steward share list`. Revoking stops a link at once; deleting a stored copy (`steward share purge`) needs the operator's approval. Not chosen: an upload page, reusing `artifact-delivery` (it needs a gated library and has no codes), and the proxy access log (it keeps only private hosts). |

## T. A shared toolbox, and reverse engineering with REA (operator, 2026-12-12)

The operator wants everyday agent tools installed once, for every agent and project, instead of on the host or in
each project, and wants agents to study shipped software and rebuild from it with REA, using REA's own skill and
rules of use. The toolbox is general: reverse engineering is its first user.

| # | Decision |
|---|---|
| D106 | The catalog capability `toolbox` builds one shared image, `steward-toolbox:<first 12 hex of the recipe's SHA-256>`, from a recipe: its base fragment (Ubuntu 24.04 with Temurin JDK 25, pinned by digest), every enabled capability's `toolbox/*.dockerfile`, then the machine's own `<machine repository>/toolbox/*.dockerfile`. Fragments add RUN and ENV only, name what they add (`@tool`, `@purpose`, `@command`), and check every download with `sha256sum -c`. Each `@command` gets a shim in `/opt/steward-tools/toolbox/bin`, linked into `/usr/local/bin` unless the name is taken, that runs `steward toolbox exec`: a container removed when the command ends, as the workspace account, with the workspace root mounted at the same path and one shared home (`/var/lib/steward/toolbox/home`) for caches and tool state, no capabilities, no new privileges, and CPU, memory, process and /tmp ceilings from `config/toolbox.json` (2 CPUs, 3 GiB by default). It never mounts `/root`, the secrets home or the Docker socket. The network is on by default, the operator's choice so REA's live captures work; `none` is one setting or one variable away. The previous image is kept for rollback. A capability may now ship local MCP servers in `mcp.json` (no secrets; `agents.json` wins a name clash), and a skill may carry `references/*.md` and the `license` and `metadata` frontmatter keys. The `workspaces` install creates its system account when it is missing. Not chosen: installing tools on the host, a toolbox per project, one image per tool. |
| D107 | The catalog capability `reverse-engineering` (requires `toolbox` and `workspaces`) adds REA (`rea-agents` from npm, MIT) with Node 22, Ghidra 12.2, the headless JADX engine REA pins, and Apktool to the toolbox, registers REA's MCP server for every agent, and ships REA's official `reverse-engineer-anything` skill byte-for-byte from the same release (`UPSTREAM.json`, checked by `rea-skill`). REA's rules of use (its DISCLAIMER) are the capability's rules: only software the operator owns or is authorised to examine; no circumventing protection measures or copying proprietary code or assets. Targets enter a registered project with `steward re add`, which copies them into `targets/` (out of Git) and records each in `targets/MANIFEST.json`. Not chosen: a skill of Steward's own, REA's `setup` writing into each harness, Hopper or IDA (commercial). |
| D108 | Agents run as root, the operator's choice: the machine exists for agents and root access is required. Projects still belong to the workspace account, so `workspaces` adds `<workspace root>/*` to `safe.directory` in the system Git configuration; no agent needs its own exception or `-c safe.directory`. The `workspace-git` check runs plain Git in every repository, nested ones and worktrees included. `workspace-ownership` reports only files the workspace account cannot edit, because the default ACL (D67) already makes most root-created files editable. Accepted risk: a process running as the workspace account, such as a toolbox container, can write repository settings that Git then runs as root. Not chosen: agents as a non-root user; an exception per project; `safe.directory = *`. |
| D109 | Guards read a command line the way the shell does (`lib/steward/shell.py`): quotes, heredocs, pipes, `bash -c`, `$(...)`, wrappers, `steward run --` and `docker exec`. Text that is only data is never treated as a command, and a command hidden in another is. Guards cover every tool that runs a command or reads a file, not only the main shell tool. Claude Code's managed settings turn its own attribution off, so the attribution guard is a backstop. Guards stay a guide that catches mistakes, not a security boundary, and still fail open. Not chosen: blocking on any mention of a risky word; `failClosed` for Grok, because one broken hook would stop every tool call. |
| D110 | Recount first (operator, 2026-12-16). An instruction of 80 words or more, or any the operator asks to have recounted, is said back in the agent's own words and waits for the go-ahead. It is core, not a capability. The prompt hook asks for the recount and marks the session; the guard `recount` holds changes back, while reading stays open; a plain order or "go" releases it, a question or correction does not. The agreed recount is kept for the session, given back after compaction, and the agent reports against it. Pasted text does not count towards the length. `config/recount.json` sets the length. One-shot and review runs are left out, because nobody answers there. Not chosen: recounting every message, and a written rule alone, which an agent can forget. |
| D111 | When Claude Code ends its turn, the Stop hook checks the files that session changed. If some are not committed or not pushed and the agent did not say so, it is asked once to finish or to say so. It never demands a commit, because committing may need the operator's approval. Codex, Cursor and Grok are not wired to it yet. |
| D112 | The mistake loop had never run: design section 3 says `apply` installs its timer, and nothing did. `apply --install` now installs it, with the `HOME` and `PATH` the review agent needs. The check `mistake-review` and the session line report a review that is missing, failing or late. The loop also looked only for mistakes, so a request the operator kept repeating was invisible to it. Hooks now keep the operator's messages for about 90 days, secrets removed, readable only by root; the review sorts them into repeated requests and finds corrections the hook missed. A request seen three times in two sessions is suggested to the operator. Nothing is built from one without the operator. Only mistakes that nothing stopped count towards a proposed rule, so a working guard is not proposed again or called broken. |
| D113 | The guard `steward-files` keeps agents from changing the installed framework, the agents' hook settings, approved guards and Steward's own records. It has no override: changes go through the project and a merged pull request, and `git pull` in the installed copy stays open. |
| D114 | `steward bootstrap` finishes the machine, not only the core (operator, 2026-12-16). It asks what the operator wants, then installs packages, swap, the settings, guards, SSH and firewall protection, the agents, Docker, every chosen capability, hosting and backups, saves the settings to a private repository, and says it is finished only when a new doctor run passes. This replaces the core-only part of D96 and D100; D101 stays, and capabilities remain separate and optional. Every installed command must run from every terminal and script, so Steward links each agent's command into `/usr/local/bin`; the vendors' installers put it where only some terminals look. Enabling or disabling a capability now refreshes the agents' rules by itself. Coolify's own ports are kept on loopback in the one file its upgrades keep. Grok is one of the agents it installs. Not chosen: running the sign-ins, which are the operator's; an install script piped from the web, because it cannot be read first; agents that are not root (D108). |
| D115 | SSH gets UFW's rate limit only where passwords are still accepted or fail2ban is off. The limit counts successful logins too, so an editor or a phone app that opens several connections at once is locked out for a while; on a live server it would have refused 26 good logins in a month. With keys only and fail2ban there is nothing left to guess. |
| D116 | The catalog capability `phone` keeps a debugging link to the operator's Android phone (operator, 2026-12-16). Tailscale runs only inside the link's container, next to adb, so the server itself stays off the Tailscale network and the phone cannot reach it. The phone gets a fixed adb port, set again over wireless debugging after each phone restart, because Android's own port is random, needs Wi-Fi and closes on every change of network. Accepted risk: that port is open on every network the phone joins, for approved keys only. A phone restart needs the operator once. Not chosen: a helper app on the phone that would remove that step, kept as a to-do; reading the pairing code from the screen with an accessibility service; Tailscale on the host. |
| D117 | Agents use the linked phone through `steward phone` (operator, 2026-12-17): install an APK or the newest Expo (EAS) build of an app folder, open, close, logs, screenshots, the screen's elements with points to tap, tap, swipe, type, keys and a shell. As the operator chose, they may open apps and change settings on their own. Deleting, uninstalling, clearing data, restarting the phone or cutting its network needs `--operator-approved`, matched on the command before it reaches the phone. Builds are read from Expo's API with the token in the secrets home, not with the EAS CLI, so nothing is installed for it. Screenshots stay 3 days, readable by root only. Not chosen: an MCP server for the phone (the commands serve every agent the same way, behind the same guard), reading the screen with an accessibility service. |
| D118 | The phone link may publish Tailscale's UDP port (`direct_port`), declared public, so the server and the phone connect directly (operator, 2026-12-17). Through Tailscale's relay a 209 MB build reached the phone at about 0.24 MB/s, and installs timed out. An install now gets time by the size of the APK, and a downloaded build is moved, not copied. |
| D119 | A rule proposal's branch starts from the repository's main branch (origin's default, else main or master), not from what is checked out, and its pull request targets that branch (operator, 2026-12-17). The i4Smart-v2 proposal had been cut from a working branch and carried 31 unmerged commits, about 19,800 lines, that merging the rule would have brought in. `steward review dismiss` now also closes the proposal's draft pull request; the branch is left for the operator. |
| D120 | Updates are a core feature, `steward update`, for everything on the machine (operator, 2026-12-17): system packages, global npm tools, registered downloads, Coolify and the login gate, Steward itself, the pins in Steward's own container recipes, and MCP servers started with npx. Each update is sorted into security, patch, minor or major. As the operator chose: security fixes, patches and minor updates install by themselves nightly from 03:00, each with a backup, checks and automatic rollback; a major update waits for the operator as a proposal; Coolify and the gate are updated by Steward this way while Coolify's own self-update stays off (this replaces D70's "updates only on purpose"); the apps' own packages are only reported, never changed. Pins stay, as the last version that worked, and move forward by themselves; downloads are still verified. Built in stages: first the check (this stage), then installing with rollback, then holding back a failed version and having an agent look into it. |
| D121 | Installing updates (D120, second stage): `steward update run`, nightly at 03:00, checks and installs every auto update one batch at a time, in the order Steward, npm tools, downloaded tools, system packages, Docker, the gate, Coolify. Each batch first saves a way back (the previous .deb, the tool's registry entry, Steward's commit, the gate's pin, a dump of Coolify's database); an update with no way back is skipped. It is then checked: its own version and checks, and no new failed service and no container that stopped or became unhealthy (given 3 minutes to come back). A failed batch is rolled back and held at that version in `config/updates.json`, so a newer release is still tried. A tool download is installed only with the SHA-256 its release publishes. Changed pins are committed to the machine repository. Backups: two per part, at most 14 days, at most 2 GiB; nothing runs with less than 10% disk free (operator, 2026-12-18). `steward update install <id>` installs on demand; an update that waits for the operator needs `--operator-approved`. The coolify policy line now says Steward updates the platform nightly, and Coolify's own auto-update stays off. |
| D122 | restic gets a fixed cache folder, `/var/cache/steward/restic` (0700, rebuildable), through `RESTIC_CACHE_DIR`. The nightly backup service starts without HOME, and restic then refused to run at all: every nightly backup since the capability was installed failed (2026-12-17 and 18), while manual runs from a terminal worked. |
| D123 | The always-loaded policy is shorter without hiding anything (operator, 2026-12-25). It lists every enabled capability with its commands, its MCP servers and when to use it, and names the everyday tools. The rules of `coolify`, `phone`, `reverse-engineering`, `toolbox` and `file-share` load on demand: `steward help <name>` prints them, and because a written "read this first" can be skipped, the before-tool hook holds the first use in a session, shows the rules, and lets the repeated command through. A subagent and a compacted session see them again. It is not logged as a mistake and it fails open like the guards. Rules an agent needs without using a command of the capability (backups for a new database, exposure, workspaces) stay always loaded. |
