## Coolify
- Create apps with `steward app create` (private by default) and deploy with `steward app deploy`, which rolls back on
  failure. Never print Coolify API responses whole: they carry secrets.
- Platform updates only with `steward platform update` and the operator's approval.
