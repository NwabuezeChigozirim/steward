# Command standard

Every `steward` command is one executable file. Start a new one with:

```sh
steward new command <name> --summary "<text>" --writes yes|no --risk low|medium|high|critical
```

## Where commands live

| Source | Directory |
|---|---|
| Machine | `/etc/steward/commands/` (machine repository) |
| Capability | `capabilities/<name>/commands/` |
| Core | `core/commands/` |

A name may exist only once across all three. A duplicate makes both unusable until one is renamed.

## The header

The header starts on the line after `#!` and lists its fields first:

```bash
#!/usr/bin/env bash
# @command  show-ports
# @summary  List listening ports and whether each is declared public
# @writes   no
# @risk     low
# @needs    exposure
#
# Usage: steward show-ports [--json]
#
# What the command checks, what it prints or changes, and what a nonzero exit means.
```

| Field | Required | Rule |
|---|---|---|
| `@command` | yes | Equals the file name: lowercase words joined by single hyphens, at most 40 characters, no extension |
| `@summary` | yes | One line, at most 80 characters, starts with a capital letter, no full stop |
| `@writes` | yes | `yes` if the command changes anything, otherwise `no` |
| `@risk` | yes | `low`, `medium`, `high` or `critical`, using the policy's risk levels |
| `@needs` | no | Capability names the command depends on, separated by spaces |

Any other field is an error. The description follows the fields and must contain a line starting with `Usage:`. A command that still holds the template's "Replace this paragraph" text is listed as unfinished, and `steward help --check` fails until it is written.

An invalid command does not run. `steward help --check` lists every problem.

## What every command does

1. `--help` is answered by `steward` from the header, so the command never sees it.
2. Check prerequisites before changing anything; refuse with a clear reason.
3. If `@writes yes`: support `--dry-run`, which shows the change and makes none.
4. Back up before overwriting.
5. Verify the result, then report it.
6. Roll back on failure.
7. Running it again is safe.
8. Never print a secret value.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Done, or the check passed |
| 1 | Failed, or the check found a problem |
| 2 | Usage error: unknown command or option, invalid header |
| 3 | Refused: a precondition is not met |

## Calling commands

`steward <name> [args]` runs a command. A two-word form also works: `steward new command` runs `new-command`. When both `tool` and `tool-add` exist, `steward tool add` runs `tool-add`.

Commands receive `STEWARD_HOME` (framework), `STEWARD_ETC` (machine repository), `STEWARD_COMMAND` (their own name), and a `PYTHONPATH` that lets Python commands `import steward`.
