# Installing Steward with `steward bootstrap`

`steward bootstrap` installs Steward on a fresh machine and wires the harnesses that are already there (D96, D99). Run it again at any time. It continues at the first step that is not done.

It does not install packages, change SSH, install Docker or Tailscale, or install a hosting platform. Enable the capability that owns that work when you want it.

## On the machine

```
steward bootstrap start --name lab --operator-name "<your Git name>" --operator-email <your Git email>
```

The name and email are written only into the machine repository, in `config/identity.json`.

## Steps

| Step | What it does |
|---|---|
| machine | Creates `/etc/steward`, the operator identity, an empty secrets index, and the first commit |
| harnesses | Writes `agents.json` for Claude Code, Codex, and Cursor only where each one is installed |
| doctor | Runs `steward doctor` and records the result |

Claude Code counts as installed when `~/.claude` exists. Codex counts when `~/.codex` exists. Cursor counts when `~/.cursor` exists or `cursor-agent` or `cursor` is on `PATH`.
