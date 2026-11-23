# commit-authorship

Makes every commit, tag and push on the machine the operator's (decisions D45-D47).

| Part | What it does |
|---|---|
| `hooks/_dispatch` | Installed system-wide through `core.hooksPath`. `prepare-commit-msg` removes agent attribution lines and logs each removal; `commit-msg` rejects attribution left in the message and any author or committer that is not one of the operator's identities; `pre-push` checks every outgoing commit (not yet on any remote) and annotated tag. Then it hands over to the repository's own hook. |
| `install` / `uninstall` | Copy the hooks to `/usr/local/lib/steward-git-hooks` and set the system Git configuration: the hooks path, the operator's name and email, `user.useConfigOnly = true`, and `steward.allowedEmail` for each of the operator's emails. `--dry-run` shows the changes. |
| `guards/git-bypass.py` | Blocks redirecting or skipping the hooks and identity overrides to anyone else. |
| `checks/commit-authorship` | The hooks are installed and unchanged, the system settings are in place, and no workspace repository overrides the hooks path or uses another identity. |

Settings: `config/identity.json` in the machine repository:

```json
{"name": "Operator Name", "email": "operator@example.com", "other_emails": ["operator@example.org"]}
```

Commits made elsewhere (for example by cloud agents on GitHub) are outside these hooks; see the parked to-dos.
