# Setting up a server with `steward bootstrap`

`steward bootstrap` turns a new Ubuntu or Debian server into a finished Steward machine in one run (D114). When it says it is finished, everything you chose is installed, configured and checked.

## Start

On the new server, as root:

```sh
apt-get update && apt-get install -y git
git clone <this repository's address> /opt/steward
/opt/steward/install.sh
```

`install.sh` installs Python if it is missing, makes `steward` work everywhere, and starts bootstrap. Bootstrap asks its questions first and then works by itself. Ubuntu 24.04 or Debian 12 is the oldest version it supports, because Steward needs Python 3.11.

To see the plan without changing anything, add `--dry-run` to `steward bootstrap start` with your answers as options.

## What it asks

| Question | Default |
|---|---|
| Is this a rebuild, with your settings saved on GitHub? | No |
| A name for the server, and your Git name and email | The server's name; none for yours |
| Which agents: Claude Code, Codex, Grok, Cursor | The first three |
| What the server should have | workspaces, exposure, resource-limits, tools, health, access, toolbox, backups |
| Host websites and apps, and the domain | No. Yes adds Coolify, Traefik, the Authelia login gate and file sharing |
| Extras: reverse-engineering, private-web | No |
| Protect access: SSH by key only, and the firewall | Yes |
| Save the settings to a private GitHub repository | Yes |

Every answer is also an option of `steward bootstrap start`, for a run without a terminal. `steward help bootstrap` lists them. On a server that is already set up, the defaults are what it has now.

## What it does, in order

| Step | What happens |
|---|---|
| Packages | Git, GitHub's command and what the chosen capabilities need. Waiting security updates are installed, and later ones install themselves. |
| Memory | Swap sized to the server (2 to 10 GiB, at most a fifth of the free disk). Temporary files move from memory to disk. |
| Settings | `/etc/steward` is created, or restored from GitHub, with you as its author. |
| Agent list | `agents.json` names the agents you chose. |
| Guards | Commit rules, policy, hooks and guards. Then two forbidden things are tried, and both must be stopped. |
| Ports and access | What may be reached from outside is written down, and who may log in. |
| SSH and firewall | Password login is turned off, but only after a login with your key has been seen from another computer. The firewall goes on. Each change undoes itself if SSH stops answering. |
| Agents | Each agent's own installer runs. Its command is linked into `/usr/local/bin` and tried in a new terminal and in a script. |
| Sign-ins | It waits while you sign in. |
| Docker | Only when something chosen needs it, from Docker's signed repository. |
| Capabilities | Each one gets its settings and is installed. |
| Coolify, web entry point, login gate | Only with hosting. Coolify's own ports stay on the server itself, also after its upgrades. |
| Backups | The first backup is made and read back. |
| Container ports | Ports of containers that you did not declare are closed from outside. Docker opens them around the firewall otherwise. |
| Registry | Every tool and package is recorded with its reason. |
| Wiring | The agents get the rules of everything that was set up. |
| Settings copy | The settings go to a private GitHub repository. |
| Doctor | A new `steward doctor` run. Bootstrap says it is finished only when that passes. |

The server is protected before agents or apps are put on it.

## What only you can do

Bootstrap stops for these, says exactly what to do, and continues when you press Enter. Without a terminal it exits with code 3, and the next run continues there.

- Log in once with your SSH key.
- Sign in to each agent and to GitHub. Bootstrap prints the maker's own command and never sees a password or token of theirs (D101).
- With hosting: the domain's DNS record, Coolify's first account with its second factor, its API token, and the login gate's password. Coolify's token is typed into a hidden prompt and goes straight to the secrets home.

## Running it again

Run `steward bootstrap` again at any time. Each step looks at the server, not at a note that it ran once. What is in order is left alone, and settings you changed are kept. `steward bootstrap status` shows what is done. To change an answer, run `steward bootstrap start` with that option.

## Rebuilding a server

Answer yes to the first question, or run `/opt/steward/install.sh start --name <name> --restore --settings-repo <owner>/<repository>`. Bootstrap restores the settings and installs everything they list. Secrets are never in that repository: it makes new ones where it can, and names the ones you have to bring back.

## When it stops with an error

It names the step and the reason. The details are in `/var/lib/steward/bootstrap/log.txt`, and the last doctor report is in `doctor.txt` beside it. Fix the cause and run it again.

## Limits

- It expects SSH on port 22 and refuses to change access on another port.
- Backups stay on the same server until you choose a second place for them.
- The only private network it sets up is the phone link's own (`phone`); signing in to Tailscale and pairing stay with you.
