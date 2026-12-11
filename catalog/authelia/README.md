# authelia

The login gate: Authelia, one small container (`steward-gate`, about 55 MiB) with a users file and SQLite.
It replaced Authentik as Steward's gate (D104).

Settings are in `config/gate.json` (see `lib/steward/gate.py`): `host` (the sign-in page, for example
`auth.example.com`), `project` (the Coolify project uuid), and optionally `owner`, `owner_email`, `cpus`,
`memory_mib`. The cookie domain is the host without its first label, so one sign-in covers every gated app
under it.

Install generates three secrets into the secrets home (`gate-session-secret`, `gate-storage-key`,
`gate-reset-jwt-secret`), writes the config into `/var/lib/steward/gate`, creates the Coolify app with those
mounted, routes the sign-in page with the security headers, defines the forwardAuth middleware `steward-gate`,
declares the sign-in host public and points exposure.json's gate settings at it.

Then the operator, in their own terminal:

1. `steward gate passwd` sets the owner's password (stored as a PBKDF2-SHA512 hash).
2. Sign in at `https://<host>` and add an authenticator app; `steward gate code` shows the one-time code
   Authelia sends to confirm it (there is no mail server, so it writes it to a file).

Uninstall stops the app and removes the route and the declarations; data and secrets stay.
