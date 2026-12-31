# Local RAG setup

End-to-end walkthrough to get a working local RAG pipeline with
zettelkasten-mcp. No paid APIs, no data leaves your machine.

## 1. Install Ollama

Ollama is the local embedding runtime.

```bash
# macOS
brew install ollama

# Linux
curl -fsSL https://ollama.com/install.sh | sh
```

Start the daemon (macOS: the Homebrew cask launches it automatically; Linux
runs it as a systemd service). Verify:

```bash
curl http://localhost:11434/api/tags
```

## 2. Pull an embedding model

Default is [`nomic-embed-text`](https://ollama.com/library/nomic-embed-text)
— 768-dim, Apache-2.0 licensed, ~275 MB.

```bash
ollama pull nomic-embed-text
```

Any Ollama embedding model works; override with `ZETTELKASTEN_EMBEDDING_MODEL`.

Use a separate index directory for each embedding model. When replacing
a model under the same name, follow the rebuild steps below as well.

## 3. Install zettelkasten-mcp

From a source checkout, use Python 3.12 and Poetry 2. Run the following in a fresh shell.
Keep the old application environment and its original index together for rollback.

```bash
poetry install
poetry run zettelkasten-mcp version
```

## 4. Configure

Set both paths before starting the CLI or MCP server. For the synthetic example,
choose a new empty directory outside your vault. For a permanent vault use a new
persistent directory you control.

```bash
export ZETTELKASTEN_VAULT_PATH="$PWD/tests/fixtures/sample_vault"
export ZETTELKASTEN_CHROMA_PATH="$(mktemp -d)"
```

All variables (see [`.env.example`](../.env.example)):

| Variable | Default |
|---|---|
| `ZETTELKASTEN_VAULT_PATH` | _(required)_ |
| `ZETTELKASTEN_CHROMA_PATH` | `~/.local/share/zettelkasten-rag` |
| `ZETTELKASTEN_OLLAMA_URL` | `http://localhost:11434` |
| `ZETTELKASTEN_EMBEDDING_MODEL` | `nomic-embed-text` |
| `ZETTELKASTEN_INDEX_DIRS` | `notes,literature,indexes` |
| `ZETTELKASTEN_SKIP_DIRS` | `journals,Customer,.git,artifacts` |

The CLI reads `.env` in its working directory. Both directory lists accept
comma-separated names or JSON arrays of strings. Keep the Ollama URL local
if note text must stay on this machine.

## 5. First ingest

### Upgrading an existing index

1. Stop the previous server. Keep its environment, settings and index directory for rollback.
2. Select a fresh directory as in step 4. An existing database without a matching
   `index_identity.json` is refused before Chroma can run migrations. Do not copy
   markers between indexes. Earlier versions, including indexes without numeric
   date metadata, require a rebuild.
3. Build from the original Markdown files. Check the report, counts, coverage
   and a known search before changing the MCP client.
4. Configure the client with the new executable and both paths. Restart it and
   verify the search again. To roll back, stop the new server and restore the old
   executable, settings and directory together.

The index records its schema, resolved vault path, model name, active index roots
and skip list. Restore missing mounts first. A deliberate change in scope,
including a newly present root, requires a fresh directory. Rebuild when changing
the underlying model even if its name stays the same.

```bash
poetry run zettelkasten-mcp ingest --full
```

Expected output:

```json
{
  "errors": [],
  "indexed": 7,
  "skipped": 0,
  "updated": 0
}
```

(Counts depend on your vault.)

Check health:

```bash
poetry run zettelkasten-mcp status
```

For the fixture, expect seven notes, `last_ingest_succeeded: true` and an empty
`coverage_gaps` list. See the [status fields](API.md#status). Verify that
`search(query="atomic notes", since="2026-03-02")` returns `atomic-notes`
and a later date returns no results.

## 6. Incremental ingest

Run one writer per index. A clean run updates changed content, repairs paths
after renames and prunes missing IDs. Per-note failures keep valid updates,
skip pruning and return exit code 1. Fix the problem and retry.

```bash
poetry run zettelkasten-mcp ingest
```

A missing root, an empty vault, duplicate IDs and a complete replacement
of the ID set block writes to notes, even with `--full`. If a previously
populated root is empty, check its mount and synchronisation first. Only
after verifying an intentional deletion, confirm each empty root by its
vault-relative name on the CLI, for example
`poetry run zettelkasten-mcp ingest --allow-empty-root notes`.
This authorises deletion of the missing records in that root. The MCP tool
cannot give this confirmation. An entirely empty scan remains blocked.

## 7. Wire it into an MCP client

See [`docs/MCP-CLIENTS.md`](MCP-CLIENTS.md) for Claude Desktop, Claude Code,
Cursor, and generic stdio configuration.

## Troubleshooting

**`Error: [Errno 61] Connection refused`**
Ollama isn't running. `brew services start ollama` (macOS) or
`systemctl --user start ollama`.

**`errors: ["<path>: missing frontmatter"]`**
The file at `<path>` has no YAML frontmatter block. Either add one or exclude
the directory via `ZETTELKASTEN_SKIP_DIRS`.

**`errors: ["<path>: invalid type: 'fleeting'"]`**
`type` must be one of `permanent | literature | project | index`. This is
enforced by `.rag/schema.yaml` and `NoteType` — see [`AGENTS.md`](../AGENTS.md).

**Huge memory use on ingest**
ChromaDB is in-process. Very large vaults (>50k notes) may need explicit
memory configuration — not yet tested at that scale.

**Results look irrelevant**
Try a different embedding model. `nomic-embed-text` is a good default, but
domain-specific models (e.g. `mxbai-embed-large`) may rank differently. After
switching models, use a fresh directory as described in step 5.
