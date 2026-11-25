# Installing Steward with `steward bootstrap`

`steward bootstrap` installs Steward on a fresh machine, installs Claude Code, Codex, and Cursor when those CLIs are missing, and installs the core enforcement (D100). Run it again at any time. It continues at the first step that is not done.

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
| harnesses | Writes `agents.json` for those three harnesses, with Claude Code as the review agent |
| authorship | Installs the commit-authorship Git hooks and the system Git identity |
| apply | Runs `steward apply --install`, which writes the policy, the hook engine, the guards, and the three harness plugins |
| doctor | Runs `steward doctor`, prints the result, and keeps doctor's exit code |

The harness CLIs are installed with each vendor's documented installer, and bootstrap does not choose a version. It records the version the installer reports. Claude Code's installer is `https://claude.ai/install.sh`. Codex's is `https://chatgpt.com/codex/install.sh`. Cursor's is `https://cursor.com/install`.

If a CLI is still missing, bootstrap does not write `agents.json`. An empty file would be rejected by the loader. The directory is left without that file, and the command stops with an error.

`steward doctor` decides whether bootstrap finished. Exit 0 means every check passed or was skipped. Any other exit stops bootstrap, and bootstrap does not say that doctor passed. A check that cannot run yet exits 3. Doctor treats that as skipped, and skips alone do not fail it.

Claude Code counts as installed when `claude` is on `PATH` or in `~/.local/bin`. Codex counts when `codex` is there. Cursor counts when `cursor-agent` is there. `steward apply`, when `agents.json` is absent, still uses D99 and wires only the harnesses it can see.
