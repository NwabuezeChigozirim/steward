# toolbox

One shared image holds the tools agents use all the time (D106). It is built once and stored once; every use
starts a container from it that is removed when the command ends.

| Part | What it does |
|---|---|
| Recipe | `toolbox/base.dockerfile` here (a base pinned by digest), then every enabled capability's `toolbox/*.dockerfile`, then the machine's own `<machine repository>/toolbox/*.dockerfile`. Fragments add RUN and ENV only; every download is checked with `sha256sum -c`. Headers `# @tool name version`, `# @purpose`, `# @command` say what each adds. |
| Image | `steward-toolbox:<first 12 hex of the recipe's SHA-256>`. A changed recipe is a new image; the previous one is kept for rollback, older ones are removed. |
| Shims | Each `@command` gets `/opt/steward-tools/toolbox/bin/<command>`, linked into `/usr/local/bin`. It runs `steward toolbox exec <command>`. A name already taken on the host is refused. |
| Containers | `--rm`, as the workspace account, workspace root mounted at the same path, shared home `/var/lib/steward/toolbox/home`, no capabilities, no new privileges, CPU, memory, process and /tmp ceilings, network from settings. Never `/root`, the secrets home or the Docker socket. |
| `steward toolbox` | `status`, `list`, `build`, `run [--network none|bridge|project:SLUG] -- <command>`, `shell`, `prune`. |
| Project network | `--network project:<slug>` joins the default network of a registered, active project's own Compose stack, found by its Compose labels, for that run only; never from the settings or `STEWARD_TOOLBOX_NETWORK`. Refused when none of its containers is running. Recorded as an event. |
| Check | `toolbox-image`: the recipe is valid, its image is built, and the shims are in place. |

Settings: `config/toolbox.json`, all optional:
`{"network": "bridge", "cpus": 2, "memory_mib": 3072, "pids": 1024, "tmp_mib": 2048}`.
