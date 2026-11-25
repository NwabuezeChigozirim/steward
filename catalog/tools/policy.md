## Tools
- Install tools only with `steward tool add` (pinned version and SHA-256, or a signed apt/npm source) and register
  existing ones with `steward tool register`. `steward tool list` shows what every agent can use.
- Never pipe a download into a shell. System packages need a reason on the allowed list.
