## Commit authorship
- Every commit, tag and pull request on this machine is the operator's. Never add agent attribution or set an
  agent identity; the Git hooks remove attribution, reject other identities, and check every push.
- Never skip or redirect the hooks (`--no-verify`, `-c core.hooksPath=`, identity overrides); a guard blocks it.
