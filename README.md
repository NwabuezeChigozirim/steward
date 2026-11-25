# Steward

Steward turns a Linux server into a machine that AI agents (Claude Code, Codex, Cursor) run on the operator's behalf. The operator gives instructions; the agents do the work inside an environment that enforces the rules, offers tested commands for repeatable work, and turns repeated mistakes into new rules.

Status: build steps 1–5 of 9 done, and step 6 (capabilities) under way: commit-authorship, secrets, access, exposure, resource-limits, workspaces, tools, health, the hosting platform (coolify, traefik, authentik, private-web), backups and artifact-delivery are built, and step 7 (`steward review`, the mistake loop) is done. The skills and device-testing capabilities and the fresh-machine test are skipped until the operator asks for them. the CLI skeleton (`help`, `new-command`, header validation), the read-only `status` and `doctor` with eight checks, `steward todo`, `steward apply --check`, which renders each agent's policy, hooks and native plugin and reports drift without installing anything, and the hook layer: seven guards, the mistake log, the session to-do hint, the answer log and kept decisions. See `docs/design.md`, section 13.

## Documents

| File | Contents |
|---|---|
| [docs/overview.md](docs/overview.md) | What Steward is, how it fits together, and its 14 governing principles. Approved. |
| [docs/decisions.md](docs/decisions.md) | The approved decisions D1–D44. |
| [docs/design.md](docs/design.md) | The detailed design: layout, CLI, capabilities, adapters, mistake loop, core policy, build order, migration. Approved. |
| [docs/agent-hooks.md](docs/agent-hooks.md) | What Claude Code, Codex and Cursor really do with hooks, verified on this machine. |
| [docs/command-standard.md](docs/command-standard.md) | How to write a `steward` command or doctor check: header, rules, exit codes, check protocol. |

## Try it

Python 3.11 or later, standard library only.

```sh
bin/steward help
bin/steward help new command
sudo bin/steward status      # live facts; some need root
sudo bin/steward doctor      # read-only checks; exit 1 when something is wrong
bin/steward todo --help      # to-dos for the machine or a project
sudo bin/steward apply --check --keep /tmp/staged   # what Steward would install for each agent
STEWARD_ETC=/tmp/example-etc bin/steward new command show-ports --summary "List listening ports" --writes no --risk low --dry-run
```

`STEWARD_ETC` points at the machine repository (default `/etc/steward`). Steward is not installed on any machine yet.

## Tests

```sh
python3 -m unittest discover -s tests
```

`tests/test_repository.py` fails if the framework holds an IP address, an email address, or any word from the private-word list at `$STEWARD_PRIVATE_WORDS` (default `/etc/steward/private-words`, one word per line, kept outside this repository).

## Rules for this repository

- Nothing personal goes into it: no domains, addresses, devices, project names or Git identities. Those belong in a machine repository.
- Commits are authored by the operator, with no agent attribution.
