# workspaces

Projects that are registered, versioned, pushed, unprivileged and tidy (D66-D68).

| Part | What it does |
|---|---|
| `.steward/project.json` | Per project: name, purpose, status (active or archived), owner, and whether a remote is required (with a reason when not). |
| `steward project new` | Creates the folder owned by the workspace account with Git, README, `.gitignore`, `AGENTS.md`, `project.json`, a first commit under the operator's identity, and a private GitHub repository. |
| `steward project register / remote / list` | Registers an existing folder; adds a private remote; lists projects with Git, remote, uncommitted and unpushed state. |
| `steward project sizes / clean` | Sizes with cache totals; `clean` lists rebuildable caches and deletes them only with `--confirm`. |
| `steward project fix-ownership / archive` | Gives a project back to the workspace account; archives to a checksummed tarball in the backup directory, then removes it (operator approval recorded). |
| Checks | `workspace-registry` (registered, Git, remote, no stale work) and `workspace-ownership` (default ACL, no files owned by others). |
| `install` | Installs the acl package if missing and sets the default ACL on the workspace root. |

Settings: `config/workspaces.json` (see `lib/steward/workspaces.py`).
