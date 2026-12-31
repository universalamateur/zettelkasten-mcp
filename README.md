# zettelkasten-mcp

![Project logo](./logo.png)

[GitLab](https://gitlab.com/universalamateur1/zettelkasten-mcp) · [GitHub](https://github.com/universalamateur/zettelkasten-mcp)

> **Status:** Alpha. Core ingest / search / status functionality implemented and tested. See [CHANGELOG.md](CHANGELOG.md).

MCP server for semantic search over markdown vaults with YAML frontmatter. Local RAG pipeline using [Ollama](https://ollama.com/) for embeddings and [ChromaDB](https://www.trychroma.com/) for vector storage. 100% FOSS, local-first, works offline.

## What this is

A [Model Context Protocol](https://modelcontextprotocol.io/) server that exposes a markdown vault (Obsidian, Zettelkasten, plain folder of `.md` files) as a semantic search resource for any MCP client (Claude Code, Claude Desktop, Cursor, etc.).

Indexed files need [YAML frontmatter](#frontmatter-contract). Search returns snippets and absolute paths to the calling client.

## MCP Tools

| Tool | Purpose |
|---|---|
| `search(query, tags?, type?, since?, limit=10)` | Semantic search with metadata filters |
| `ingest(path?, full=false)` | Incremental or full reindex |
| `status()` | Index health, counts by type/tag, coverage gaps |
| `health_check()` | Liveness probe returning version string |

See [`docs/API.md`](docs/API.md) for full tool contracts.

## CLI

```bash
zettelkasten-mcp version                # Print installed version
zettelkasten-mcp serve                  # Start MCP server (stdio)
zettelkasten-mcp ingest                 # Incremental ingest
zettelkasten-mcp ingest --full          # Full reindex
zettelkasten-mcp status                 # Print index stats as JSON
zettelkasten-mcp ingest --vault PATH    # Override vault path for this run
```

**Upgrading?** Leave the old directory unopened. Before starting any command that accesses the index, set
`ZETTELKASTEN_CHROMA_PATH` to a new one. Each collection now records its
vault, embedding model name and active directory scope. See the
[rebuild instructions](docs/RAG-SETUP.md#5-first-ingest).

Check `errors` after ingest. The CLI exits with code 1 on a failed or partial
run. Valid edits can succeed while deletions wait for a clean run.

## Quick start

Use a source checkout, Python 3.12, Poetry 2 and a running local Ollama server.
The lockfile pins the development environment. The example creates an isolated
index for seven synthetic notes.

```bash
git clone https://gitlab.com/universalamateur1/zettelkasten-mcp.git
cd zettelkasten-mcp
poetry install
ollama pull nomic-embed-text
export ZETTELKASTEN_VAULT_PATH="$PWD/tests/fixtures/sample_vault"
export ZETTELKASTEN_CHROMA_PATH="$(mktemp -d)"
poetry run zettelkasten-mcp ingest --full
poetry run zettelkasten-mcp status
poetry run zettelkasten-mcp ingest
```

Expect seven indexed notes, no coverage gaps and zero changes on the second run.
Start the stdio server with `poetry run zettelkasten-mcp serve` in the same shell.
A search for `atomic notes` with `since="2026-03-02"` should return only `atomic-notes`.

Full local-RAG setup walkthrough: [`docs/RAG-SETUP.md`](docs/RAG-SETUP.md).
MCP client wiring (Claude Desktop, Claude Code, Cursor): [`docs/MCP-CLIENTS.md`](docs/MCP-CLIENTS.md).

## Configuration

All variables prefix with `ZETTELKASTEN_`. See [`.env.example`](.env.example) for the full list.

| Variable | Default | Purpose |
|---|---|---|
| `ZETTELKASTEN_VAULT_PATH` | _(required)_ | Root of the markdown vault |
| `ZETTELKASTEN_CHROMA_PATH` | `~/.local/share/zettelkasten-rag` | Persisted vector DB location |
| `ZETTELKASTEN_OLLAMA_URL` | `http://localhost:11434` | Ollama HTTP endpoint |
| `ZETTELKASTEN_EMBEDDING_MODEL` | `nomic-embed-text` | Embedding model name |
| `ZETTELKASTEN_INDEX_DIRS` | `notes,literature,indexes` | Vault subdirs to index (CSV or JSON array) |
| `ZETTELKASTEN_SKIP_DIRS` | `journals,Customer,.git,artifacts` | Subdirs to skip (CSV or JSON array) |

## Frontmatter contract

Each indexed markdown file must carry YAML frontmatter matching this shape:

```yaml
---
id: kebab-case-id           # required, stable and unique within the vault
type: permanent              # required; one of: permanent | literature | project | index
tags: [zettelkasten, rag]    # required; non-empty list
created: 2026-04-17          # required; ISO-8601 date
source: internal             # required; journal path, project number, or URL
updated: 2026-04-17          # optional; used for ``since`` filter
related: [other-id]          # optional; list of related note ids
---
```

Full schema lives in [`tests/fixtures/sample_vault/.rag/schema.yaml`](tests/fixtures/sample_vault/.rag/schema.yaml); the sample vault itself (7 indexed synthetic notes) is a ready-to-use seed.

## Architecture

Six modules with narrow responsibilities — see [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md):

* `config.py` — Pydantic `Settings` (env + `.env`)
* `models.py` — `Note`, `SearchResult`, `IngestReport`, `StatusReport`
* `indexer.py` — frontmatter parse, markdown strip, vault walk, Ollama embed
* `store.py` — ChromaDB upsert / query / stats
* `server.py` — FastMCP tools + `run_ingest` pipeline
* `cli.py` — Typer subcommands

## Development

```bash
poetry install
poetry run pytest
poetry run black --check src tests
poetry run mypy src
```

Contribution guide: [`CONTRIBUTING.md`](CONTRIBUTING.md). Security policy: [`SECURITY.md`](SECURITY.md). Agent / LLM contributors should read [`AGENTS.md`](AGENTS.md) first — it is the public SSOT for this project's rules.

## License

MIT. See [LICENSE](LICENSE).
