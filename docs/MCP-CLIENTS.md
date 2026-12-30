# MCP client configuration

zettelkasten-mcp speaks MCP over stdio. Any MCP-compliant client can launch
it as a subprocess. Below are working configurations for the common ones.

> Complete the [source installation and migration checks](RAG-SETUP.md#5-first-ingest)
> before starting the client. Use the executable path printed by
> `poetry run which zettelkasten-mcp` and the same two absolute paths used during ingest.
> Search returns note snippets and absolute paths to the client.

## Claude Desktop

Edit `~/Library/Application Support/Claude/claude_desktop_config.json` (macOS)
or `%APPDATA%\Claude\claude_desktop_config.json` (Windows):

```json
{
  "mcpServers": {
    "zettelkasten": {
      "command": "zettelkasten-mcp",
      "args": ["serve"],
      "env": {
        "ZETTELKASTEN_VAULT_PATH": "/Users/you/vault",
        "ZETTELKASTEN_CHROMA_PATH": "/Users/you/.local/share/vault-v2"
      }
    }
  }
}
```

Restart Claude Desktop. The tools (`search`, `ingest`, `status`,
`health_check`) appear in the slash-menu under the zettelkasten server.

## Claude Code

Add to `~/.claude/mcp.json` or the project-local `.mcp.json`:

```json
{
  "mcpServers": {
    "zettelkasten": {
      "command": "zettelkasten-mcp",
      "args": ["serve"],
      "env": {
        "ZETTELKASTEN_VAULT_PATH": "/Users/you/vault",
        "ZETTELKASTEN_CHROMA_PATH": "/Users/you/.local/share/vault-v2"
      }
    }
  }
}
```

Reload with `/mcp reload` or restart the session.

## Cursor

Cursor reads `~/.cursor/mcp.json`:

```json
{
  "mcpServers": {
    "zettelkasten": {
      "command": "zettelkasten-mcp",
      "args": ["serve"],
      "env": {
        "ZETTELKASTEN_VAULT_PATH": "/Users/you/vault",
        "ZETTELKASTEN_CHROMA_PATH": "/Users/you/.local/share/vault-v2"
      }
    }
  }
}
```

## Generic stdio client

Any MCP client that supports stdio can launch:

```bash
zettelkasten-mcp serve
```

with both paths set in the environment. The server talks JSON-RPC
over stdin/stdout per the MCP spec.

## Passing a different vault per invocation

The CLI respects `--vault` on `serve`, `ingest` and `status`:

```bash
ZETTELKASTEN_CHROMA_PATH=/path/to/other-index zettelkasten-mcp serve --vault /path/to/other-vault
```

The override applies to this invocation only. The process environment stays unchanged.

## Running multiple vaults

Each vault needs its own Chroma directory, otherwise collections collide:

```json
{
  "mcpServers": {
    "vault-work": {
      "command": "zettelkasten-mcp",
      "args": ["serve"],
      "env": {
        "ZETTELKASTEN_VAULT_PATH": "/Users/you/work-vault",
        "ZETTELKASTEN_CHROMA_PATH": "/Users/you/.zettelkasten/work-chroma"
      }
    },
    "vault-personal": {
      "command": "zettelkasten-mcp",
      "args": ["serve"],
      "env": {
        "ZETTELKASTEN_VAULT_PATH": "/Users/you/personal-vault",
        "ZETTELKASTEN_CHROMA_PATH": "/Users/you/.zettelkasten/personal-chroma"
      }
    }
  }
}
```

## Verifying the connection

Call `health_check` from the client — it returns
`"OK (zettelkasten-mcp v0.1.0)"` without touching Ollama or Chroma, which
makes it a safe probe.
