## Artifact library
- Publish files the operator needs on another device with `steward artifact publish <project> <file> --why "..."`.
  Never publish credentials, private data or whole folders.
- A share link (`steward artifact share`) opens one file to anyone with the link until it expires; use it only
  when the operator asks.
