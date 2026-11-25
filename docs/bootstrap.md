# Rebuilding a machine with `steward bootstrap`

`steward bootstrap` turns a freshly installed Ubuntu 24.04 server into a Steward machine (D93). Every step
checks whether it is already done, so you can run it again at any time and it continues where it stopped.

## Before you reinstall

- Everything on the server is deleted. Code survives only if it is pushed to its remote.
- In your provider's panel, choose **Ubuntu 24.04** and add **your SSH public key**. Contabo keeps the IP
  address on a reinstall, so the existing DNS records keep working.

## On the new server

Log in as root with your key, then:

```
apt-get update && apt-get install -y git gh python3
gh auth login                       # GitHub.com, HTTPS, log in with a browser
gh repo clone <owner>/steward /opt/steward
/opt/steward/bin/steward bootstrap start --name lab --domain lab.example.com \
    --operator-name "<your Git name>" --operator-email <your Git email> --github-owner <owner>
```

The run stops when it needs you and says exactly what to do:

1. **Sign-ins**, right after the agents are installed: GitHub, Claude Code, Codex and Cursor. From then on you
   can start `claude` and say "continue steward bootstrap"; the agent runs the rest and fixes what fails.
2. **Tailscale**: run `tailscale up` and open the link.

Then run `steward bootstrap` again (or let the agent do it) until it reports that `steward doctor` passes.

## Steps

| Step | What it does |
|---|---|
| base | Updates, automatic security patches, base packages, the `projects` account |
| operator-key | Confirms your SSH key is authorised before anything touches SSH |
| agents | Claude Code (pinned), Codex (pinned, checksum verified), Cursor |
| sign-ins | Waits for your sign-ins |
| machine-repo | `/etc/steward` with this machine's settings, committed under your name |
| access | Commit authorship, the secrets home, SSH hardening (with automatic revert), the firewall |
| tailscale | Tailscale from its signed repository; waits for your sign-in |
| docker | Docker from its signed repository; published ports bind to 127.0.0.1 unless stated |
| coolify | Coolify with auto-update off, its dashboard and realtime ports on 127.0.0.1 only, an API token in the secrets home, the proxy on ports 80 and 443 |
| gate | Authentik as a Coolify service, its admin password set before the login host is routed, the Coolify dashboard behind the gate, versions recorded as pins |
| machine-remote | The machine repository pushed to a new private GitHub repository |
| capabilities | Every capability enabled; the agents' policy, hooks and plugins installed |
| doctor | `steward doctor` passes |

## Passwords

Generated passwords are written to the secrets home (`/var/lib/steward/secrets/`, root only) and never printed:
`coolify-admin.password` and `authentik-admin.password` (user `akadmin`). Read them over SSH when you first sign
in, then enrol an authenticator app in Authentik and turn on two-factor login in Coolify.

## Known limits

- Coolify's installer always installs the current stable release; bootstrap records that version as the pin.
- The bootstrap was built against the first machine's live setup and first runs on the rebuilt machine.
  Expect to fix a step or two there; every step can be re-run.
