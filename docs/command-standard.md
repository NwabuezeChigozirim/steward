# Command standard

Every `steward` command is one executable file. Start a new one with:

```sh
steward new command <name> --summary "<text>" --writes yes|no --risk low|medium|high|critical
```

## Where commands live

| Source | Directory |
|---|---|
| Machine | `/etc/steward/commands/` (machine repository) |
| Capability | `catalog/<name>/commands/` or the machine repository's `capabilities/<name>/commands/` |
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

## Doctor checks

A doctor check is also one executable file with a header, in `core/checks/`, `catalog/<name>/checks/`, the machine repository's `capabilities/<name>/checks/`, or its `rules/checks/`. Its header has `@check` (equal to the file name), `@summary`, an optional `@needs`, an optional `@severity`, and a description of what is checked. `@severity` is `urgent` (someone could get in, a secret is out, or the machine is about to stop working), `normal` (the default) or `minor` (tidiness). Doctor lists urgent problems first, and the session line names them. It has no `@writes` or `@risk`: a check never changes anything.

A check talks to `steward doctor` in one strict way:

| Situation | Exit | Output |
|---|---|---|
| Everything is fine | 0 | nothing |
| Problems found | 1 | one JSON object per line on stdout: `{"subject": "...", "problem": "...", "fix": "..."}`, all three as non-empty text and no other keys |
| Cannot run here (tool missing, root needed) | 3 | the reason on stderr |

Anything else marks the check as broken, and `steward doctor` fails: output on a pass, exit 1 with no finding, a line that is not JSON, a finding with missing or extra keys, any other exit code, or more than 60 seconds. Every finding names the fix, so the agent reading it knows the right way without asking. Python checks use `finding()` and `skip()` from `steward.checks`.

Checks read settings from the machine repository's `config/<name>.json`. Settings files are read strictly: one JSON object, no duplicate keys, no unknown keys, and an optional `"_note"` text.

## Guards

A guard blocks an agent's action before it runs. It is one Python file in `core/guards/`, `catalog/<name>/guards/`, the machine repository's `capabilities/<name>/guards/`, or its `rules/guards/`, with:

```python
NAME = "public-port"                      # equals the file name without .py
SUMMARY = "Containers publish no port on public addresses unless it is declared public"
KINDS = {"shell"}                         # tool kinds it looks at: shell, edit, read, question, mcp, other
OVERRIDABLE = True                        # optional; see below

def check(event):                         # a steward.hookio.HookEvent
    return None                           # or a denial message that names the right way
```

`steward help` lists guards and `doctor` (`headers-valid`) validates them. A guard that cannot load or raises is skipped and logged as a `hook-error`; the other guards still run.

Every agent's hooks call `bin/steward-hook`, not `steward hook`, because exit code 2 means "block" to the agents and the dispatcher uses 2 for usage errors. `steward-hook` exits 2 only for a guard's denial; anything that goes wrong exits 1, which the agents treat as "carry on". Test a decision with `steward hook --agent <agent> before-tool --dry-run < input.json`.

**Operator-approved overrides.** A guard with `OVERRIDABLE = True` (today `destructive` and `public-port`) lets a command through when it starts with `STEWARD_APPROVED=<guard>`. This is for an action the operator approved in the conversation. The override is logged as its own event, so the daily review can check that an approval exists. The other guards cannot be overridden.
