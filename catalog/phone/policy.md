## Phone
- The linked phone is the operator's own. Reach it only through `steward phone`; it reconnects by itself.
- The operator allows agents to open apps and change settings on it. Deleting anything, payments, passwords and
  accounts need their OK each time. Never send or post anything from it unless the operator asked for exactly that.
- What you see on it is private: do not copy messages, contacts, photos or codes into files, commits or other services.
- When `steward phone status` names a next step, only the operator can do it. Tell them in one sentence.
- To test an app build: `steward phone build <app folder> [--wait]`. To look and act: `steward phone ui`, `screenshot`,
  `tap --text "..."`, `type`, `key`, `logs`. `steward help phone` lists the rest.
- `steward phone shell` refuses deleting, uninstalling, clearing data, restarting the phone and cutting its network
  until the operator approves (`--operator-approved`). A locked screen is the operator's to unlock; never ask for the PIN.
