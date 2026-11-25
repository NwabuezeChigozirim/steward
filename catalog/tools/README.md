# tools

One registry for every agent tool, pinned and verified installs, and an allowed host-package list (D79-D82).

| Part | What it does |
|---|---|
| `tools/<name>.json` (machine repository) | Name, version, source, SHA-256, kind (download, apt, npm, existing), purpose, who installed it and when, how to update it, who may run it, location, and the commands it provides. |
| `steward tool add` | Downloads over https, refuses on a SHA-256 mismatch, unpacks safely into `/opt/steward-tools/<name>/<version>`, links commands into `/usr/local/bin`. `--apt` installs from signed repositories and adds the package to the allowed list; `--npm` needs an exact version. |
| `steward tool register / list / info / remove / outdated` | Registers tools where they are; lists; removes with the operator's approval recorded; reports pending system, npm and tool updates. |
| `guards/pipe-to-shell.py` | Blocks `curl ... | sh` and its variants. |
| Checks | `tools-registry` (valid entries, links and files present, no unregistered commands on the PATH or tool folders under `/opt`) and `host-packages` (manually installed packages are on the allowed list). |

Settings: `config/host-packages.json`, `{"allowed": [{"name": "git", "why": "..."}]}`.
