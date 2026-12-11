# coolify

Workload platform: pinned versions, safe app creation, deploys with rollback.

Enable with `steward capability enable coolify --pin <version>`. That version is the pin install uses. Auto-update stays off. See `steward help` for commands and checks, and `lib/steward/platform.py` for settings (`config/platform.json`).
`project_zone` in that file, when set, is the only domain a new project app may use: one short name under it. The zone itself is personal and stays in the machine repository.
`coolify_admin_host` in that file is the public HTTPS hostname of the Coolify dashboard (D103). Declare the same host as `public` in `exposure.json`.
