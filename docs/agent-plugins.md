# Agent plugins: verified behaviour

What the three harnesses load as a plugin, a skill, a command, and an MCP server, as the adapters rely on it. "Verified" means read in the vendor's current documentation or in the vendor's own authoring skill on 2026-11-25. "Live" means run on this machine. None of the three CLIs is installed here, so nothing in this file was re-run in a live session.

The authoring skills that were installed for this work, and then followed:

| Harness | Skill | Where it was installed |
|---|---|---|
| Claude Code | `plugin-dev` (plugin-structure, command-development, skill-development, mcp-integration) and `skill-creator` | `~/.claude/plugins/plugin-dev` and `~/.claude/plugins/skill-creator`, from `anthropics/claude-plugins-official` |
| Codex | `plugin-creator` and `skill-creator` | `~/.agents/skills/plugin-creator` and `~/.agents/skills/skill-creator`, from `openai/skills` |
| Cursor | `create-plugin` (`create-plugin-scaffold`, `review-plugin-submission`) | `~/.cursor/plugins/local/create-plugin`, from `cursor/plugins` |

## What each adapter writes

| Piece | Claude Code | Codex | Cursor |
|---|---|---|---|
| Manifest | `.claude-plugin/plugin.json`, with `license` `MIT` | Root `plugin.json` (Agent Plugins schema) and `.codex-plugin/plugin.json` (the file `plugin-creator` requires) | `.cursor-plugin/plugin.json` |
| Skills | `skills/<name>/SKILL.md`, frontmatter `name` and `description` only | The same | The same |
| Commands | `commands/<name>.md` with `name` and `description` | A skill, because Codex plugins have no slash commands. A command whose name is already a skill is `skills/<name>-command/SKILL.md` | `commands/<name>.md` with `name` and `description` |
| Subagents | `agents/<name>.md` with `name` and `description` | `agents/<name>.md`. Codex does not load that directory; the file is there so the same subagent is in the tree | `agents/<name>.md` with `name` and `description` |
| MCP | `.mcp.json` with an `mcpServers` object. A local server's command is `steward mcp-run`. An HTTP server is `type` `http`, the url, and `headersHelper` set to `steward mcp-headers` | `mcp.json`. A local server is `type` `stdio` and the same launcher. An HTTP server is `type` `streamable-http` with `http_headers_helper` set to `steward mcp-headers`. The manifest points `mcpServers` at `./mcp.json` | `mcp.json` with `mcpServers`. A local server uses the same launcher. An HTTP server is the url and `Authorization: Bearer ${env:VAR}` |
| README | At least 40 words: what it does, how to use it, and that it sends nothing off the machine | Not required by `plugin-creator` | Required by `create-plugin-scaffold`: purpose, install, and components |

Hooks stay in the enforcement layer (managed settings, `requirements.toml`, `/etc/cursor/hooks.json`). They are not copied into the plugin. Disabling the plugin does not turn them off (D36).

## Verified from vendor documents

- Claude Code, Linux: managed policy `/etc/claude-code/CLAUDE.md`. Managed settings `/etc/claude-code/managed-settings.json` and `managed-settings.d/*.json`. A user or project `disableAllHooks` does not turn off managed hooks. Plugin MCP uses `.mcp.json` with an `mcpServers` wrapper (the current MCP document). The `mcp-integration` skill's example is a flat object; the document Claude Code loads is the wrapper, and the adapter follows the document. An HTTP server in that file uses `type` `http`. `${VAR}` in its headers is read from Claude Code's own environment, which a session-start hook cannot set, so the adapter uses `headersHelper` with `steward mcp-headers`. Verified live on 2.1.354: a plugin's server connects through the helper with no bearer variable set.
- Codex streamable HTTP, as read from the Codex config types: `url` plus `http_headers_helper`, a local command that prints a JSON header object. The adapter points that helper at `steward mcp-headers`, which reads the secrets-home file. The token is not in `mcp.json`.
- Cursor MCP config interpolation, as read from the Cursor MCP document: `${env:NAME}` in `headers`. The adapter writes `Bearer ${env:VAR}`. Session start supplies the variable from the secrets file. The token is not in `mcp.json`.
- Claude Code plugin directory: a README of at least 40 words, not counting words inside code blocks, and a `LICENSE` file or a `license` field. `claude plugin validate` checks the manifest. It does not check the README or the license. With `--strict`, a missing version, description, or author fails. The framework license is MIT (D98), and the generated manifest sets `license` to `MIT`.
- Codex packaging: root `plugin.json` with `$schema` `https://agent-plugins.org/schemas/1.0.0/plugin.schema.json`, `skills/`, and `mcp.json` with a transport `type`. `plugin-creator` also requires `.codex-plugin/plugin.json` and a marketplace entry with `policy.installation`, `policy.authentication`, and `category`. `defaultPrompt` is at most three strings of at most 128 characters. Skill frontmatter that Codex reads for triggering is `name` and `description`.
- Cursor: Linux enterprise hooks are `/etc/cursor/hooks.json`. A deny from any source wins. A local plugin is a real directory at `~/.cursor/plugins/local/<name>` with `.cursor-plugin/plugin.json`. A symlink there whose target is outside that directory is not loaded, so `apply` copies the tree. Commands and skills need `name` and `description` frontmatter.

## Not verified live

- `claude plugin validate` and `claude --plugin-dir`. `claude` is not installed.
- Codex loading `.codex-plugin/plugin.json` or `mcp.json`. `codex` is not installed.
- Cursor loading the local plugin. `cursor` and `cursor-agent` are not installed.
- Whether Cursor fires `preToolUse` for `AskQuestion`, and whether Codex fires it for `request_user_input`. That remains as recorded in `docs/agent-hooks.md`.
