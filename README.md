# Steward

Steward turns a Linux server into a machine that AI agents (Claude Code, Codex, Cursor) run on the operator's behalf. The operator gives instructions; the agents do the work inside an environment that enforces the rules, offers tested commands for repeatable work, and turns repeated mistakes into new rules.

Status: design. No code yet.

## Documents

| File | Contents |
|---|---|
| [docs/overview.md](docs/overview.md) | What Steward is, how it fits together, and its 14 governing principles. Approved. |
| [docs/decisions.md](docs/decisions.md) | The approved decisions D1–D32. |
| [docs/design.md](docs/design.md) | The detailed design: layout, CLI, capabilities, adapters, mistake loop, core policy, build order, migration. Draft for review. |

## Rules for this repository

- Nothing personal goes into it: no domains, addresses, devices, project names or Git identities. Those belong in a machine repository.
- Commits are authored by the operator, with no agent attribution.
