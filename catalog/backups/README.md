# backups

Encrypted backups of the data code cannot rebuild, with two keys and restores.

Git is the backup for code. This capability backs up only databases, app state in volumes, secrets and
platform state, with restic. Everything else is declared `rebuildable` in `config/backups.json`; see
`lib/steward/backups.py` for the format.

Setup:

1. Install restic, pinned and verified (the checksum is from restic's SHA256SUMS for 0.20.0):

   ```
   steward tool add restic --version 0.20.0 --purpose "backup engine" --command restic=restic_0.20.0_linux_amd64 \
     --url https://github.com/restic/restic/releases/download/v0.20.0/restic_0.20.0_linux_amd64.bz2 \
     --sha256 0ccd9fa7885074a24603b051e01bf9bd8b5e45d6a1791e9d9887e9e9372107f7
   ```

2. `steward capability enable backups`. It prepares the encrypted repository and the nightly timer.
3. `steward backup operator-key --recipient <operator's SSH public key>`.
4. Add jobs until `steward backup stores` is clean, then `steward backup run`.

`steward bootstrap` does all of this when backups are chosen.

Off-site: set `repository` to an `sftp:` or `s3:` target and put its credentials, as KEY=value lines, in a
file in the secrets home named by `target_env`. A paid target needs the operator's approval.
