# mistake-loop

Daily review that turns repeated agent mistakes into proposed rules (design section 11).

The hooks log events (blocked actions, failed commands, corrections, `steward mistake`). Each night
`steward review run --propose` sends the new ones to the review agent named in `agents.json`, which sorts them
into mistake types; Steward checks the answer strictly and does the counting in the ledger
(`/var/lib/steward/ledger/`). A type seen twice, or once for secrets, exposure or destruction, gets a proposal:
the agent writes the fix on a branch, Steward verifies it (a guard must block the real past mistake and allow
the right action), commits it as the operator's change, and opens a draft pull request when the repository is
on GitHub. `steward review digest` lists what waits for the operator.

Until the agents have their own GitHub account and the rules a protected repository (D33), the `self-merge`
guard is what stops an agent from merging a proposal.
