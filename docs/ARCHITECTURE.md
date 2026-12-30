# Architecture

Six narrow modules. Each has one job. Layers only depend downward.

```
cli.py ──────────────────────┐
                             ▼
                         server.py ◀── MCP stdio transport
                             │
              ┌──────────────┼──────────────┐
              ▼              ▼              ▼
          indexer.py     store.py       models.py
              │              │              ▲
              ▼              ▼              │
         ollama / fs   chromadb      (Pydantic types)
                             │
                             ▼
                         config.py (Settings)
```

## Module responsibilities

### `config.py`

Pydantic `Settings` — single source of runtime config. Loads from
environment variables (prefix `ZETTELKASTEN_`) with optional `.env`. Validators
expand `~` on path fields and accept CSV and JSON arrays for the
`index_dirs` / `skip_dirs` fields. The CLI passes explicit vault overrides directly to `Settings`.

### `models.py`

Pure data classes. No I/O, no config reads.

* `NoteType` — `permanent | literature | project | index`
* `Note` — parsed markdown file with frontmatter, body, path, content_hash
* `SearchResult` — one row returned by `search`
* `IngestReport` — counts + errors from `ingest`
* `CoverageGap`, `StatusReport` — health output from `status`

### `indexer.py`

Pure transformations. No network side effects except `embed_text`:

* `compute_hash(raw)` — SHA-256 of raw file contents. Drives incremental
  ingest.
* `strip_markdown(text)` — markdown-it-py token stream; keeps text, inline
  code, and code fences; drops heading/emphasis/link syntax. Output is what
  the embedding model sees.
* `parse_note(path)` — read file → split frontmatter → validate required
  fields → coerce types → build `Note`. Raises `InvalidNote(path, reason)`
  on any failure with a specific, stable reason string.
* `iter_vault_files(settings)` — walks `settings.index_dirs` under
  `settings.vault_path`, drops any path whose relative segments hit
  `settings.skip_dirs`. The active roots form part of the index identity.
  Directory walk errors propagate to the caller.
* `embed_text(text, settings)` — one Ollama HTTP call per invocation.

### `store.py`

Thin facade over a persistent ChromaDB collection. Tags are stored as a
pipe-delimited blob (`|a|b|c|`) in metadata.

* `upsert(note, embedding)` — idempotent by `note.id`.
* `get_hash(note_id)` — read the stored `content_hash` for incremental
  ingest decisions. `None` if the id is absent.
* `delete(note_id)` — remove one id.
* `query(embedding, type_, tags, since, limit)` — vector search. `type`
  and `since` translate to server-side Chroma metadata filters; `tags`
  filtering is client-side (set subset check) after overfetching `limit*5`
  candidates.
* `stats()` — returns `(total, by_type, by_tag)` by scanning all metadata.
* `sources()` — source path and content hash by ID for coverage and orphan detection.

Before starting Chroma, verify the local identity marker or initialise an empty
directory. Then check the identity in the collection itself. Numeric
`updated_day` stores the ordinal date of the last update or creation for
inclusive range queries. The ISO string remains available for inspection. Tests inject a separate
temporary `chromadb.PersistentClient` per test to avoid shared state.

### `server.py`

Wires everything together. Module-level `_settings` / `_store` are lazy
singletons so MCP tool invocations don't re-open Chroma on every call.

`run_ingest(settings, store, full)` is the reusable pipeline — both the
`ingest` MCP tool and the `zettelkasten-mcp ingest` CLI call it:

1. Check index ownership and mark the attempt incomplete. Scan in memory to catch duplicate IDs.
2. Check scope, ID overlap and previously populated roots. Reject empty scans.
3. Embed and upsert changed notes, or all valid notes on a full run.
   Collect individual failures in `errors`.
4. Only after a clean pass, recheck the scope and delete missing IDs.
   Atomically replace `last_ingest.json` and clear the incomplete marker after success.

MCP tools:

* `search` — wraps `embed_text` + `store.query`.
* `ingest` — wraps `run_ingest`.
* `status` — combines `store.stats()` with a walk of the vault to surface
  coverage gaps.
* `health_check` — returns version string; no side effects.

### `cli.py`

Typer subcommands: `version`, `serve`, `ingest`, `status`. Imports server
module lazily per-command so `--help` stays fast. `--vault PATH` overrides
`ZETTELKASTEN_VAULT_PATH` for the current invocation.

## Cross-cutting decisions

### Incremental ingest via content hash

Git is not a dependency. `compute_hash(raw_file_bytes)` produces a stable
SHA-256 that changes on any byte-level edit. That's sufficient signal for
"does this need to be re-embedded?" and keeps the tool usable on non-git
vaults.

### Tags in a pipe-delimited blob

Storing `|tag-a|tag-b|` and doing client-side subset checks keeps
implementation simple and is fast enough — a Zettelkasten is thousands of
notes, not millions, so overfetching `limit*5` and filtering in Python is
negligible.

### Module-level caches reset between tests

`server._settings` / `_store` are cached for production performance. The test
suite autouses a fixture that resets them before and after every test so
settings changes via `monkeypatch.setenv` actually take effect.

### No hidden I/O

* `config.py` reads env / `.env`. That is its job.
* `indexer.embed_text` is the only function that calls Ollama.
* `store.py` is the only module that touches Chroma.
* Everything else is pure.

This keeps each module independently testable and makes failure attribution
trivial — a broken embedding path can only live in `indexer.embed_text`; a
broken persistence call can only live in `store.py`.
