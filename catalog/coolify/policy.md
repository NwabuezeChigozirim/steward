## Coolify
- Create apps with `steward app create` (private by default) and deploy with `steward app deploy`, which rolls back on failure. Use `steward platform` for pins, status, and updates. Use Coolify MCP to explore what is running. If a Steward command exists for the step, use it.
- Never print Coolify API or MCP responses whole: they carry secrets. Do not SSH to change state the API or MCP can change. Stop for irreversible or credential work.
- The agent token is full permission, including root, delete, and read:sensitive. That widens the blast radius and was an explicit operator choice.
- One file, `coolify-api.token`, serves the API and MCP. The operator recreates it in the Coolify UI. The first token expires in 90 days.
- Platform updates only with `steward platform update` and the operator's approval. Auto-update stays off.
- The dashboard and `/mcp` stay on the private or tailnet HTTPS host, or on loopback for an agent on this machine. Allowed IPs stay localhost and the tailnet. Do not publish a public admin URL.
