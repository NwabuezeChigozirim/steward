## Coolify
- Create apps with `steward app create` (private by default) and deploy with `steward app deploy`, which rolls back on failure. Use `steward platform` for pins, status, and updates. Use Coolify MCP to explore what is running. If a Steward command exists for the step, use it.
- When `project_zone` is set in config/platform.json, a new project is one short name under that zone. Do not buy a domain for it and do not serve it on any other hostname. The wildcard is already in DNS.
- Never print Coolify API or MCP responses whole: they carry secrets. Do not SSH to change state the API or MCP can change. Stop for irreversible or credential work.
- The agent token is full permission, including root, delete, and read:sensitive. That widens the blast radius and was an explicit operator choice.
- One file, `coolify-api.token`, serves the API and MCP. The operator recreates it in the Coolify UI. The first token expires in 90 days.
- Steward updates the platform nightly (`steward update`, D120): Coolify and the gate with a backup and automatic
  rollback, a major version only with the operator's approval. Coolify's own auto-update stays off. Update by hand only
  with `steward platform update` and the operator's approval.
- The dashboard is the public HTTPS host named by `coolify_admin_host`, declared public in exposure.json. Two-factor authentication stays on. The API and `/mcp` stay on loopback. Coolify's allowed-IP list stays empty. The Coolify container publishes no port on a public address.
