# Coding-Agent & MCP Client Integrations

**BOB WhatsApp MCP** uses one universal entrypoint (`bob-whatsapp-mcp`) supporting both `stdio` (default) and `streamable-http`.

## One-Command Auto-Setup

```sh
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
BOB_WHATSAPP_HTTP_TOKEN="replace-with-strong-secret" \
  bob-whatsapp serve --transport streamable-http --host 127.0.0.1 --port 8765 --auto-bridge
```
Binding beyond `127.0.0.1` requires `--bearer-token` or `BOB_WHATSAPP_HTTP_TOKEN`.
