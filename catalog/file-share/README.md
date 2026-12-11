# file-share

Share any file (documents, APKs, archives…) for download from the internet, in three modes (D105):

| Mode | Who can download |
|---|---|
| `public` | anyone with the link |
| `code` | anyone with the link **and** the code Steward generates (shown once, stored hashed) |
| `private` | only the gate's owner, after signing in through the login gate (`/me`) |

```sh
steward share add ./app-release.apk --mode code --why "Beta build for the test group"
steward share list
steward share revoke <id>
```

Shares expire after 7 days by default (`--days`, `--until`, `--permanent`). Files are at most 500 MiB.
Each download is logged (time, address, result) for 30 days, and `list` shows the count.

Settings are in `config/file-share.json` (see `lib/steward/fileshare.py`): `host` and `project` (the Coolify
project uuid) are required. Install builds the small image `steward-files` from `server/`, creates the Coolify
app with `/var/lib/steward/file-share` and the cookie key mounted, routes the host with the security headers
and `/me` through `steward-gate`, declares the host public with `/me` as a private path, and installs a daily
timer that deletes old download logs. Uninstall stops the app and removes the route; the files stay.

Wrong codes are limited to 5 per address per share (50 from everyone) in 15 minutes.
