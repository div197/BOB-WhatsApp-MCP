# Coding-Agent & MCP Client Integrations

**BOB WhatsApp MCP** uses one universal entrypoint (`bob-whatsapp-mcp`) supporting both `stdio` (default) and `streamable-http`.

## Guided or Per-Client Setup

Run automatic detection across all installed hosts, or configure clients individually:

```sh
bob-whatsapp onboard --client auto --toolset core          # Detect & register installed clients
bob-whatsapp setup --client antigravity --toolset core
bob-whatsapp setup --client claude-code --toolset core
bob-whatsapp setup --client claude-desktop --toolset core
bob-whatsapp setup --client codex --toolset core
bob-whatsapp setup --client gemini --toolset core
bob-whatsapp setup --client cursor --toolset core
bob-whatsapp setup --client windsurf --toolset core
bob-whatsapp setup --client vscode --workspace /path/to/repo --toolset core
```

Inspect changes safely before writing with `--dry-run`, or remove only the `bob-whatsapp-mcp` entry with `--remove`.

- Prefer `--toolset progressive` (14 schemas upfront: 12 daily tools + lazy `discover_whatsapp_tools` / `invoke_governed_tool`) on hosts with smaller tool-budget limits.
- When `setup` runs, it automatically writes the resolved absolute path of `bob-whatsapp-mcp` so GUI desktop apps on macOS and Windows launch reliably even when Finder/Desktop sessions lack interactive shell `PATH` hooks.

## Host Config Locations

| Client | Configuration Path / Mechanism |
|---|---|
| Antigravity | `~/.gemini/config/mcp_config.json` (or `~/.gemini/antigravity/mcp_config.json`) |
| Claude Code | `claude mcp add --scope user` or `~/.claude.json` |
| Claude Desktop | `~/Library/Application Support/Claude/claude_desktop_config.json` (macOS), `%APPDATA%\Claude\claude_desktop_config.json` (Windows), `~/.config/Claude/claude_desktop_config.json` (Linux) |
| Codex CLI | `codex mcp add` + copies `skills/bob-whatsapp-operator` into `~/.codex/skills/` |
| Gemini CLI | `gemini mcp add --scope user` or `~/.gemini/settings.json` |
| Cursor | `~/.cursor/mcp.json` |
| Windsurf | `~/.codeium/windsurf/mcp_config.json` |
| VS Code Copilot | `<workspace>/.vscode/mcp.json` |

## Manual Configuration Examples

### Claude Desktop / Cursor / Windsurf / Antigravity
```json
{
  "mcpServers": {
    "bob-whatsapp-mcp": {
      "command": "bob-whatsapp-mcp",
      "args": ["--toolset", "core", "--auto-bridge"]
    }
  }
}
```

### VS Code (`.vscode/mcp.json`)
```json
{
  "servers": {
    "bob-whatsapp-mcp": {
      "type": "stdio",
      "command": "bob-whatsapp-mcp",
      "args": ["--toolset", "core", "--auto-bridge"]
    }
  }
}
```

### Streamable HTTP (Docker / Remote / Headless)
```sh
BOB_WHATSAPP_HTTP_TOKEN="$(openssl rand -hex 32)" \
BOB_WHATSAPP_ALLOWED_ORIGINS="https://your-host.example" \
  bob-whatsapp serve --transport streamable-http --host 127.0.0.1 --port 8765 --auto-bridge
```
Binding beyond `127.0.0.1` requires `--bearer-token` or `BOB_WHATSAPP_HTTP_TOKEN`. Set `BOB_WHATSAPP_ALLOWED_ORIGINS` (comma-separated origins) when browser-based MCP clients connect so unauthorized `Origin` headers receive HTTP `403`.
