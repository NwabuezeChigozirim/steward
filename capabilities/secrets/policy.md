## Secrets
- Every secret is in the index: `steward secret list`, `steward secret where <name>`. File secrets live only in
  the secrets home. Add new ones with `steward secret add` (use `--generate` to create a value without seeing it).
- When a secret is printed, pasted or leaked, run `steward secret exposed <name> --how "<what happened>"`.
  Rotating it is a credential change: the operator decides when.
