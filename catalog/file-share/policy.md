## File sharing
- Share a file with `steward share add <file> --mode public|code|private --why "..."`. Use public or code only
  for files the operator asked to share with others; default to private when unsure.
- Never share credentials, keys, `.env` files, backups or whole folders.
- A code is shown once: pass it to the operator straight away and do not store it anywhere.
- Deleting a stored copy (`steward share purge`) needs the operator's approval; `revoke` stops a link at once.
