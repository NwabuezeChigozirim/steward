# health

Machine health, a scheduled doctor that briefs every session, verified reboots and safe automatic fixes (D83-D86).

| Part | What it does |
|---|---|
| `health-disk` | Root disk and inode use against thresholds, and a forecast of days until full from 30 days of samples. |
| `health-reboot` | Docker that does not start at boot, and running containers with no restart policy. |
| `health-services` | Failed systemd units (except those ignored with a reason) and unhealthy or restart-looping containers. |
| `health-certificates` | Certificates of every public and private host within `cert_days` of expiry, meaning renewal is failing. |
| `health-system` | Clock synchronised, journal under its cap, no waiting security updates, no reboot pending longer than `reboot_days`. |
| Scheduled doctor | `steward doctor --record` every 3 hours; `steward status` and every agent session's first line show the result. |
| `steward reboot` | Records running containers and how each host answers, reboots at the chosen time, and verifies after boot; problems reach the event log and `steward reboot --status`. Operator approval recorded. |
| `steward health fix` | Caps the journal and removes dangling images, daily; never restarts a service. |

Settings: `config/health.json` (see `lib/steward/health.py`).
