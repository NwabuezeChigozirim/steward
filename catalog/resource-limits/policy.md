## Resources
- Run builds, installs and test suites through `steward run -- <command>` (bigger budget: `--cpus N --memory 4G`).
- Container budgets live in config/resources.json. `steward limits suggest` proposes changes from real usage;
  changing a budget or the agent ceiling is the operator's decision.
