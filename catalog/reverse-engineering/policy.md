## Reverse engineering
- Study shipped software with REA: its MCP server (`rea`) or the `rea` command, both run in the shared toolbox.
  Follow the reverse-engineer-anything skill.
- Work inside a registered project. Bring each target in with `steward re add <project> <file> --why "..."`;
  toolbox containers see only the project workspaces.
- REA's rules of use apply (`/opt/steward/catalog/reverse-engineering/REA-DISCLAIMER.md`): only software the
  operator owns or is authorised to examine. No circumventing DRM, licence checks, anti-cheat or access controls,
  and no copying proprietary code or assets. Rebuild from what you learned, in your own code.
- When it is unclear whether the operator may analyse a target, ask before opening it.
