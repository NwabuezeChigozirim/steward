# resource-limits

CPU and memory ceilings for containers, agent sessions and heavy host jobs, with pressure alerts and right-sizing (D62-D65).

| Part | What it does |
|---|---|
| `config/resources.json` | Container budgets (by container name, Coolify resource, or resource:compose service, with a default), the agent ceiling, `steward run` defaults, and pressure thresholds. |
| `steward limits reconcile` | Applies budgets to running containers without restarting them; refuses to lower memory below 125% of current use. A timer runs it every 30 seconds. |
| `steward limits sample / suggest / set` | Records usage every 5 minutes (14 days kept); proposes ceilings from real peaks (memory ×1.3, CPU ×1.5); `set` changes a budget with the operator's approval recorded. |
| `steward agent-limits apply` | `steward-agents.slice` and drop-ins for agent services and slices: a CPU quota, a memory ceiling and a lower CPU weight than production. Applied with safe-apply; refused when agents already use more than 80% of the new ceiling. |
| `steward run -- <command>` | Runs a build, install or test suite in a bounded systemd scope inside the agent slice. |
| `guards/unbounded-job.py` | Points builds, installs and test suites started without a ceiling to `steward run`. |
| Checks | `resource-pressure` (near memory ceiling, CPU pinned, out-of-memory kills, swap) and `agent-slice`. The core `container-limits` check covers containers with no ceiling at all. |

Container ceilings at creation are set by the hosting platform capability.
