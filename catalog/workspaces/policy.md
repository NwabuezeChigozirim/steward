## Workspaces
- Start projects with `steward project new <slug> --purpose "..."`; every project is registered, under Git, and
  pushed to a private remote unless it says why not. Commit and push work before leaving it.
- `steward project clean` removes rebuildable caches; archiving a project needs the operator's approval.
- Everything deployed comes back after a reboot by default: give every container that should keep running
  `restart: unless-stopped`.
