# workspaces

Projects that are registered, versioned, pushed, unprivileged and tidy (D66-D68).

| Part | What it does |
|---|---|
| `.steward/project.json` | Per project: name, purpose, status (active or archived), owner, and whether a remote is required (with a reason when not). |
| `steward project new` | Creates the folder owned by the workspace account with Git, README, `.gitignore`, `AGENTS.md`, `project.json`, a first commit under the operator's identity, and a private GitHub repository. |
| `steward project register / remote / list` | Registers an existing folder; adds a private remote; lists projects with Git, remote, uncommitted and unpushed state. |
| `steward project sizes / clean` | Sizes with cache totals; `clean` lists rebuildable caches and deletes them only with `--confirm`. |
| `steward project group` | Marks a folder that only holds several repositories; each of them is then checked for a remote and for stale work. |
| `steward project fix-ownership / archive` | Gives a project back to the workspace account; archives to a checksummed tarball in the backup directory, then removes it (operator approval recorded). |
| Checks | `workspace-registry` (registered, Git, remote, no stale work), `workspace-ownership` (default ACL, no files the workspace account cannot edit), and `workspace-git` (Git works in every repository, nested ones and worktrees included). |
| `install` | Installs the acl package if missing and sets the default ACL on the workspace root, and adds `<workspace root>/*` to `safe.directory` in the system Git configuration, so Git works whoever owns a project (D108). `uninstall` removes that exception. |

Settings: `config/workspaces.json` (see `lib/steward/workspaces.py`).
