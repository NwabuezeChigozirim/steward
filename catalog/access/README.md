# access

SSH hardening, key and account inventory, safe firewall changes, fail2ban and login watching (D53-D55, D57).

| Part | What it does |
|---|---|
| `steward ssh status / apply` | The SSH profile (keys only, root by key, no X11, local forwarding only, 3 attempts, 30-second login window), written as `01-steward-ssh.conf` so cloud-init's files cannot override it. `apply` uses safe-apply: backup, `sshd -t`, automatic revert, reload, then proof that password login is refused and a fresh key login works, before the revert is cancelled. |
| `steward firewall allow / deny / limit` | UFW changes with a reason, the operator's approval recorded, an automatic revert, and a check that SSH still answers. |
| `steward firewall docker-sync` | Rebuilds the `DOCKER-USER` chain so Docker-published ports answer from outside only when declared public in `exposure.json`. Test on a fresh machine first (D32). |
| `steward access inventory / logins` | Who can log in and with which keys; new login sources since the last acknowledgement. |
| `guards/raw-firewall.py` | Blocks direct `ufw`, `iptables`, `nft` changes, stopping firewall or SSH services, and editing SSH, firewall, sudo or authorized-key files. |
| Checks | `access-ssh` (live settings match the profile), `access-inventory` (no unknown keys or privileged accounts), `access-firewall` (UFW on; SSH rate-limited unless it takes keys only and fail2ban runs; fail2ban and the login watcher running). |
| `install` | Login watcher timer, fail2ban with an sshd jail when enabled, the Docker firewall boot unit (off until first use). It changes no SSH or firewall rule. |

Settings: `config/access.json` (see `lib/steward/access.py`). New-login alerts go to the event log and the session line until an outside channel is chosen.
