# exposure

Everything reachable from outside is declared and checked (D58-D61).

| Part | What it does |
|---|---|
| `exposure.json` (machine repository) | Public ports (proto, port, why, optional until) and web hosts: class `public`, `private` (behind the login gate) or `tailnet` (Tailscale addresses only), why, owner, optional until, `open_paths` for private hosts (for example a token-protected `/api`), `private_paths` for public hosts (for example `/admin`), and `headers`. |
| `checks/exposure-routes` | Reads the proxy's routes from container labels and dynamic files and works out, by priority as the proxy does, which router serves each host and path. Reports undeclared hosts (flagging automatically generated hostnames), ungated private paths, tailnet hosts open to everyone, public hosts without the security headers or with ungated private paths, and expired exposures. |
| `checks/exposure-outside` | Requests every host as an outsider: private hosts must redirect to the login gate (also with a forged identity header), tailnet hosts must refuse a public address, public hosts must answer over valid HTTPS. |
| `steward exposure status / verify / middlewares` | The table and differences; the outside check on demand; writing Steward's `steward-headers` and `steward-tailnet` middlewares into the proxy with safe-apply. |

Proxy files are read with a strict YAML-subset reader that refuses anything it does not understand.
Private by default (D59) is enforced when apps are created, by the hosting platform capability.
