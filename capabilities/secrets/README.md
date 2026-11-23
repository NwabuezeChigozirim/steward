# secrets

A checked index of every secret, one home for secret files, and rotations tracked after an exposure (D49-D51).

| Part | What it does |
|---|---|
| `secrets.json` (machine repository) | One entry per secret: name, kind (`file`, `app-env`, `external`, `agent-login`), location, used by, recovery, status (`ok`, `exposed`, `retired`), exposures, last rotation, rotation to-do. Never a value. |
| `/var/lib/steward/secrets/` | The secrets home: root, 0700; files 0600. |
| `steward secret` | `list`, `where`, `add` (with `--generate` or `--import`), `exposed`, `rotated`, `retire`. Values are never printed. |
| `checks/secrets-index` | Index valid; listed files exist with safe ownership and mode; no unlisted files in the home; every exposed secret reported until rotated. |
| Session line | Every agent session starts with the number of secrets owed a rotation, next to the to-do line. |

Existing secrets move into the home during the migration, one at a time, with their users switched over (D51).
