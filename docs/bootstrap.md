# Installing Steward with `steward bootstrap`

`steward bootstrap` installs Steward on a fresh machine, installs Claude Code, Codex, and Cursor when those CLIs are missing, walks the operator through signing in to each harness, and installs the core enforcement (D100, D101). Run it again at any time. It continues at the first step that is not done.

Running bootstrap is the operator's approval for that install. It does not ask a second time.

It does not install packages, change SSH, install Docker or Tailscale, or install a hosting platform. Enable the capability that owns that work when you want it.

## On the machine

```
steward bootstrap start --name lab --operator-name "<your Git name>" --operator-email <your Git email>
```

Add `--dry-run` to see the changes without making them. The name and email are written only into the machine repository, in `config/identity.json`.

## Steps

| Step | What it does |
|---|---|
| machine | Creates `/etc/steward`, the operator identity, an empty secrets index, and the first commit |
| agents | Installs Claude Code, Codex, and Cursor when their CLIs are not already present |
| sign-ins | Detects whether each harness is signed in; when one is not, prints that vendor's login and waits for the operator |
| harnesses | Writes `agents.json` for those three harnesses, with Claude Code as the review agent |
| authorship | Installs the commit-authorship Git hooks and the system Git identity |
| apply | Runs `steward apply --install`, which writes the policy, the hook engine, the guards, and the three harness plugins |
| doctor | Runs `steward doctor`, prints the result, and keeps doctor's exit code |

Order after the CLIs exist is: sign-in walkthrough, then authorship, apply, and doctor. Writing `agents.json` sits between sign-in and authorship so apply can wire every harness. After sign-in there is no further manual step; bootstrap finishes the wiring itself.

The harness CLIs are installed with each vendor's documented installer, and bootstrap does not choose a version. It records the version the installer reports. Claude Code's installer is `https://claude.ai/install.sh`. Codex's is `https://chatgpt.com/codex/install.sh`. Cursor's is `https://cursor.com/install`.

If a CLI is still missing, bootstrap does not write `agents.json`. An empty file would be rejected by the loader. The directory is left without that file, and the command stops with an error.

### Sign-ins

Bootstrap never invents credentials, reads credential files, or pastes tokens into chat. It only runs each vendor's status command when one exists, and it prints the vendor's documented login for the operator to run.

| Harness | Status check | Login the operator runs |
|---|---|---|
| Claude Code | `claude auth status` | `claude auth login` (browser or paste-code flow) |
| Codex | `codex login status` | `codex login --device-auth` on a headless machine; or `codex login` when a local browser or SSH callback forward works |
| Cursor | `cursor-agent status` | `NO_OPEN_BROWSER=1 cursor-agent login`, then open the printed URL |

When a harness is not signed in, bootstrap raises `OperatorNeeded`, prints the steps above, and exits. Run `steward bootstrap` again after you finish those logins. Already-signed-in harnesses are skipped.

`steward doctor` decides whether bootstrap finished. Exit 0 means every check passed or was skipped. Any other exit stops bootstrap, and bootstrap does not say that doctor passed. A check that cannot run yet exits 3. Doctor treats that as skipped, and skips alone do not fail it. `agent-wiring` fails when a signed-in or otherwise installed harness is missing from `agents.json`, or when its policy, hooks, or plugin is not installed.

Claude Code counts as installed when `claude` is on `PATH` or in `~/.local/bin`. Codex counts when `codex` is there. Cursor counts when `cursor-agent` is there. `steward apply`, when `agents.json` is absent, still uses D99 and wires only the harnesses it can see.
