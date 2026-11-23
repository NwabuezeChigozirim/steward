# Steward overview

Approved by the operator on 2026-11-23.

## What Steward is

Steward is a framework that turns a Linux server into a machine that AI agents run on the operator's behalf. The operator says what they want. The agents set up what is needed, do the work and report back. The machine is built so that the easy way for an agent to do something is also the right way.

It works with Claude Code, Codex and Cursor. It does not depend on one hosting stack. It holds nothing personal, so anyone can install it on their own server.

## The problem it solves

Giving agents root on a server works, but only as well as the rules they are given. Written rules are followed or not, get mixed with notes about one particular machine, grow with history, and must be rebuilt by hand on every new server. The same mistakes recur because the fix is usually another paragraph instead of a change that makes the mistake impossible.

Steward replaces the pile of prose with an environment: the machine enforces the rules, tested commands do the repeatable work, and repeated mistakes become new rules.

## How it fits together

| Part | What it is |
|---|---|
| Core | A short policy every agent loads at startup, and the governing principles below |
| `steward` CLI | The single entry point. `steward help` lists every command, check and tool on the machine. |
| Capabilities | One folder per capability, holding its policy text, commands, checks, and install and uninstall steps. A capability can fill a platform slot: workloads, web entry point or login gate. |
| Roles | Sets of capabilities for a kind of machine, such as `dev` or `host` |
| Agent adapters | Generate each agent's startup rules, hooks, skills and MCP settings from one list, so the agents do not drift apart |
| Machine repository | One Git repository per machine, holding only what that machine has: settings, decisions, backlog, the index of secret locations, and its own rules |
| `steward doctor` | Checks the live machine against the rules, on a timer |
| Mistake loop | Hooks log mistakes from every agent; a daily review groups them; on the second occurrence a fix is proposed as a pull request; the operator merges it; it is enforced |

The life of a machine: **install** Steward on a fresh server from Git and its secrets, **check** it with `doctor`, **operate** it through `steward`, **learn** from repeated mistakes, and **prune** what is no longer needed.

## Governing principles

### I. The environment does the work

1. **The machine teaches.** Agents copy what they see. A clean, conventional machine produces good work without being told; a messy one spreads its mess.
2. **Enforce first, explain last.** If something must never happen, make it impossible, block it or detect it. Written rules are only for judgment calls, because nothing stops an agent that skips them.
3. **Code for the repeatable, agents for judgment.** Anything mechanical becomes a tested command that every agent reuses. Agents spend their thinking on what needs thought.
4. **A repeated mistake becomes structure.** On the second occurrence it becomes a check, hook or command, proven against the real mistake. Secrets, exposure and destructive actions get this on the first occurrence.
5. **One place for everything, one way to do each thing.** Every tool, secret, backup and workspace has a fixed home. Each task has one supported path through `steward`.

### II. The truth is on the machine

6. **Read the live state, do not store it.** Facts about the machine come from the machine. Documents record only what cannot be observed.
7. **Small, sharp context.** The rules loaded at startup stay short. Everything else is loaded when needed. Commands print the answer, not a document to read.
8. **Garden as much as you plant.** Every rule, document and command keeps earning its place. When a mistake can no longer happen, its written warning is deleted. History lives in Git.
9. **Portable by construction.** The framework holds nothing personal. Anything specific to one machine lives in that machine's repository. Any machine can be rebuilt from Git and its secrets.

### III. The human stays in charge

10. **The operator decides, agents operate.** A request approves the supporting work needed to complete it. Agents always stop for destructive or irreversible steps, credential changes, anything that could move money, and work beyond the request. Machine-wide rules change only through pull requests the operator merges.
11. **Safe by default.** Nothing is exposed unless declared. Every job has resource limits. Changes are reversible. Agents inspect before changing and leave alone what they did not start.
12. **Proven, not claimed.** A change is done when its result has been checked and recorded. Reports say what was verified, what was not, and what is uncertain.
13. **Same rules for every agent.** One source of truth, wired into each agent by the same generator, with one shared mistake log.
14. **A human is accountable.** Commits are authored by the operator. Secrets never appear in files, logs or transcripts.

## What changes

| Before | With Steward |
|---|---|
| Rules are prose that agents may follow | The machine enforces rules; prose is the last resort |
| Each fix is another paragraph | Each repeated mistake becomes a check, proven against the real mistake |
| Agents work out procedures again each time | One tested command, shared by all agents |
| A state file tries to describe the machine | The machine is asked directly; documents keep only the why |
| Documents only grow | Rules and documents are pruned when they stop earning their place |
| Tools are scattered | Tools are installed through `steward` and listed in one place |
| Each agent is wired by hand | Wiring is generated from one list for all agents |
| A new server means rebuilding | Install, run `doctor`, done |

## What Steward is not

- **Not a security sandbox.** Hooks and checks guide agents and catch mistakes. They do not replace operating-system permissions.
- **Not an agent orchestrator or a hosting platform.** It shapes the environment that agents and platforms run in.
- **Not a coding-style guide.** Project conventions belong to each project. Steward gives them a place to live and a loop to learn from.
