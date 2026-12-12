# reverse-engineering

Study binaries, APKs, packaged and Electron apps, and firmware, and rebuild from what you learn, with
[REA](https://github.com/morluto/rea) (Reverse Engineer Anything, MIT) (D107). Everything runs in the shared
toolbox, so nothing is installed per project or on the host.

| Part | What it does |
|---|---|
| `toolbox/rea.dockerfile` | Node 22.24.0 (checksum) and `rea-agents` 7.1.0 from npm: the `rea` command and MCP server. |
| `toolbox/ghidra.dockerfile` | Ghidra 12.2 (checksum), `GHIDRA_INSTALL_DIR` for REA, and `ghidra-headless`. Its JDK 25 comes from the toolbox base. |
| `toolbox/jadx.dockerfile` | The headless JADX engine 0.8.0 REA pins for Android, and Apktool 3.0.3 (both by checksum). |
| `mcp.json` | Registers REA's MCP server for every agent through `steward apply`. |
| `skills/reverse-engineer-anything` | REA's official skill and references, byte-for-byte from the package (`UPSTREAM.json`). |
| `steward re` | `add <project> <file> --why` copies a target into the project's `targets/` and records it in `targets/MANIFEST.json`; `list`; `doctor [provider]` runs REA's readiness check. |
| Check | `rea-skill`: the vendored skill matches `UPSTREAM.json`, and its version matches the toolbox's REA. |

REA's rules of use are in `REA-DISCLAIMER.md`; its licence is `REA-LICENSE`.

To update REA: change the version in `toolbox/rea.dockerfile`, vendor the new package's `skills/` and
`DISCLAIMER.md` with fresh hashes in `UPSTREAM.json`, then `steward toolbox build` and `steward apply`.
