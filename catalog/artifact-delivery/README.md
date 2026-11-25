# artifact-delivery

Library files with a publish record and expiry, and share links that expire.

Settings are in `config/artifacts.json` (see `lib/steward/artifacts.py`). Share links need `url` and
`share_service` (the library app's proxy service, for example `https-0-<uuid>@docker`). A share hard-links the
file into `_share/<random token>/` and adds a proxy route without the login gate for exactly that folder; the
exposure checks accept it only until it expires, and a timer removes it every ten minutes.
