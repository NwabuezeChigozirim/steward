# Steward

Steward turns a Linux server into a machine that AI agents (Claude Code, Codex, Grok, Cursor) run on the operator's behalf. The operator gives instructions; the agents do the work inside an environment that enforces the rules, offers tested commands for repeatable work, and turns repeated mistakes into new rules.

The core is the CLI, the policy, the hook engine, to-dos, operator decisions, the mistake loop, commit-authorship, and the secrets index. Everything else is a capability in `catalog/`. A machine enables one by name. See `docs/design.md`.

## Set up a server

On a new Ubuntu 24.04 or Debian 12 server, or later, as root:

```sh
apt-get update && apt-get install -y git
git clone <this repository's address> /opt/steward
/opt/steward/install.sh
```

It asks what you want, sets all of it up, and stops only for what you must do yourself, such as signing in. See [docs/bootstrap.md](docs/bootstrap.md).

## Documents

| File | Contents |
|---|---|
| [docs/overview.md](docs/overview.md) | What Steward is, how it fits together, and its 14 governing principles. Approved. |
| [docs/decisions.md](docs/decisions.md) | The approved decisions, from D1. |
| [docs/design.md](docs/design.md) | The design: core, capabilities, harnesses, install. Approved. |
| [docs/agent-hooks.md](docs/agent-hooks.md) | What Claude Code, Codex and Cursor do with hooks. |
| [docs/agent-plugins.md](docs/agent-plugins.md) | What the three harnesses load as a plugin, skill, command, and MCP server. |
| [docs/command-standard.md](docs/command-standard.md) | How to write a `steward` command or doctor check: header, rules, exit codes, check protocol. |
| [docs/bootstrap.md](docs/bootstrap.md) | How `steward bootstrap` sets up a server, and how to rebuild one. |

## Try it

Python 3.11 or later, standard library only.

```sh
bin/steward help
bin/steward help new command
sudo bin/steward status      # live facts; some need root
sudo bin/steward doctor      # read-only checks; exit 1 when something is wrong
bin/steward todo --help      # to-dos for the machine or a project
sudo bin/steward apply --check --keep /tmp/staged   # policy, hooks, and plugins for installed harnesses
bin/steward capability --help
STEWARD_ETC=/tmp/example-etc bin/steward new command show-ports --summary "List listening ports" --writes no --risk low --dry-run
```

`STEWARD_ETC` points at the machine repository (default `/etc/steward`).

## Tests

```sh
python3 -m unittest discover -s tests
```

`tests/test_repository.py` fails if the framework holds an IP address, an email address, or any word from the private-word list at `$STEWARD_PRIVATE_WORDS` (default `/etc/steward/private-words`, one word per line, kept outside this repository).

## Rules for this repository

- Nothing personal goes into it: no domains, addresses, devices, project names or Git identities. Those belong in a machine repository.
- Commits are authored by the operator, with no agent attribution.
