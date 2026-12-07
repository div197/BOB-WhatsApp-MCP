# Third-party notices

BOB WhatsApp MCP (`div197/BOB-WhatsApp-MCP`) builds upon and substantially extends the original WhatsApp MCP protocol bridge by Luke Harries (`lharries/whatsapp-mcp`), retained under the MIT License.

## Go bridge dependencies (`bridge/go.mod`)

- `go.mau.fi/whatsmeow` — MPL-2.0
- `modernc.org/sqlite` — BSD-3-Clause (pure-Go SQLite + FTS5, `CGO_ENABLED=0`)
- `github.com/mdp/qrterminal` — MIT
- `github.com/mattn/go-isatty` — MIT
- `google.golang.org/protobuf` — BSD-3-Clause
- `rsc.io/qr` — BSD-3-Clause

## Python MCP server dependencies (`pyproject.toml`)

- `mcp` (Model Context Protocol Python SDK) — MIT
- `httpx` — BSD-3-Clause
- `requests` — Apache-2.0
- `cryptography` — Apache-2.0 OR BSD-3-Clause
- `uvicorn` — BSD-3-Clause

Exact pinned dependency graphs are maintained in `bridge/go.mod`, `bridge/go.sum`, and `uv.lock`.
