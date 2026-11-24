## Backups
- Code is backed up by pushing it to its remote. Never back up dependencies, images or build output.
- Every new database or volume gets a backup job in config/backups.json, or a `rebuildable` entry saying why
  it can be rebuilt. Check with `steward backup stores`.
- Restore only into an empty folder (`steward backup restore`), never over live data.
- Do not leave dumps lying around: put them in the backup home or delete them with the operator's OK.
