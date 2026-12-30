"""FastMCP server exposing search, ingest, and status tools."""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from zettelkasten_mcp import __version__
from zettelkasten_mcp.config import Settings, get_settings
from zettelkasten_mcp.indexer import InvalidNote, embed_text, iter_vault_files, parse_note
from zettelkasten_mcp.models import CoverageGap, IngestReport, Note, SearchResult, StatusReport
from zettelkasten_mcp.store import ChromaStore

mcp: FastMCP = FastMCP("zettelkasten-mcp")

_LAST_INGEST_FILE = "last_ingest.json"


# ---------------------------------------------------------------------------
# lazy, process-local settings and store so tools can be called independently
# ---------------------------------------------------------------------------


_settings: Settings | None = None
_store: ChromaStore | None = None


def _get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = get_settings()
    return _settings


def _get_store() -> ChromaStore:
    global _store
    try:
        if _store is None:
            _store = ChromaStore(_get_settings())
        else:
            _store.check_identity(_get_settings())
    except (OSError, ValueError) as exc:
        raise ToolError(str(exc)) from exc
    return _store


def _last_ingest_path(settings: Settings) -> Path:
    return settings.chroma_path / _LAST_INGEST_FILE


def _read_last_ingest(settings: Settings) -> datetime | None:
    path = _last_ingest_path(settings)
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        return datetime.fromisoformat(payload["timestamp"])
    except (KeyError, TypeError, ValueError, OSError):
        return None


def _write_last_ingest(settings: Settings, moment: datetime) -> None:
    path = _last_ingest_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete_on_close=False) as tmp:
        json.dump({"timestamp": moment.isoformat()}, tmp)
        tmp.close()
        Path(tmp.name).replace(path)


# ---------------------------------------------------------------------------
# core ingest pipeline (library function, also reused by the CLI)
# ---------------------------------------------------------------------------


def _scan(settings: Settings, report: IngestReport) -> dict[str, Note]:
    """Resolve duplicate IDs before any upsert, including on a full rebuild."""
    notes: dict[str, Note] = {}
    for path in iter_vault_files(settings):
        try:
            note = parse_note(path)
        except InvalidNote as exc:
            report.skipped += 1
            report.errors.append(str(exc))
            continue
        except OSError as exc:
            report.errors.append(f"{path}: {exc}")
            continue
        except Exception as exc:
            # Parser exceptions can contain lines of private note text.
            report.errors.append(f"{path}: cannot parse note ({type(exc).__name__})")
            continue
        if note.id in notes:
            raise ValueError(f"Duplicate ID {note.id!r}: {notes[note.id].path} and {path}")
        notes[note.id] = note
    return notes


def run_ingest(settings: Settings, store: ChromaStore | None = None, *, full: bool = False) -> IngestReport:
    """Apply valid updates. Only a complete, nonempty pass may remove orphans."""
    report = IngestReport()
    try:
        notes = _scan(settings, report)
        if not notes:
            if not report.errors:
                report.errors.append("No markdown notes found. Check the vault and index directories.")
            return report

        if store is None:
            store = ChromaStore(settings)
        else:
            store.check_identity(settings)
        indexed = store.indexed_ids()
        if indexed and indexed.isdisjoint(notes):
            raise ValueError("No IDs match the existing index. Rebuild in a new ZETTELKASTEN_CHROMA_PATH.")
        for note in notes.values():
            try:
                existing_hash = None if full else store.get_hash(note.id)
                if existing_hash == note.content_hash:
                    continue
                store.upsert(note, embed_text(note.body, settings))
            except Exception as exc:
                report.errors.append(f"{note.path}: {type(exc).__name__}: {exc}")
                continue
            if existing_hash is None:
                report.indexed += 1
            else:
                report.updated += 1

        if not report.errors:
            store.check_identity(settings)
            for orphan_id in indexed - notes.keys():
                store.delete(orphan_id)
            _write_last_ingest(settings, datetime.now())
    except Exception as exc:
        report.errors.append(f"{type(exc).__name__}: {exc}")
    return report


# ---------------------------------------------------------------------------
# MCP tools
# ---------------------------------------------------------------------------


@mcp.tool
def search(
    query: str,
    tags: list[str] | None = None,
    type: str | None = None,
    since: str | None = None,
    limit: int = 10,
) -> list[dict]:
    """Semantic search over the indexed vault.

    Args:
        query: Natural-language query text.
        tags: Require all listed tags on returned notes.
        type: Filter by note type (permanent, literature, project, index).
        since: ISO date (YYYY-MM-DD); only notes updated on/after this date.
        limit: Maximum results to return (default 10).

    Returns:
        Ranked list of matches with id, type, tags, score, snippet, path.
    """
    settings = _get_settings()
    store = _get_store()

    since_date: date | None = None
    if since:
        try:
            since_date = date.fromisoformat(since)
        except ValueError as exc:
            raise ToolError(f"invalid since date: {since!r}") from exc

    try:
        embedding = embed_text(query, settings)
    except Exception as exc:  # noqa: BLE001
        raise ToolError(f"embedding failed: {exc}") from exc

    results: list[SearchResult] = store.query(
        embedding,
        type_=type,
        tags=tags,
        since=since_date,
        limit=limit,
    )
    return [r.model_dump() for r in results]


@mcp.tool
def ingest(path: str | None = None, full: bool = False) -> dict:
    """Run an incremental ingest, or a full reindex when ``full`` is true.

    Args:
        path: Reserved for future use (single-file / directory ingest).
        full: Re-embed all notes with the same safety checks.

    Returns:
        Check errors even when some updates succeeded. Failed runs keep the previous success time.
    """
    if path is not None:
        raise ToolError("path-scoped ingest is not implemented yet; use full=true for now")
    report = run_ingest(_get_settings(), _store, full=full)
    return report.model_dump()


@mcp.tool
def status() -> dict:
    """Report index health, counts by type/tag, and coverage gaps.

    Returns:
        StatusReport with total_indexed, last_ingest, by_type, by_tag, coverage_gaps.
    """
    settings = _get_settings()
    store = _get_store()

    total, by_type, by_tag = store.stats()
    indexed_ids = store.indexed_ids()

    gaps: list[CoverageGap] = []
    seen: set[str] = set()
    for note_path in iter_vault_files(settings):
        try:
            note = parse_note(note_path)
        except InvalidNote as exc:
            gaps.append(CoverageGap(path=str(note_path), reason=f"parse-error: {exc.reason}"))
            continue
        except OSError as exc:
            gaps.append(CoverageGap(path=str(note_path), reason=f"read-error: {exc}"))
            continue
        if note.id in seen:
            gaps.append(CoverageGap(path=str(note_path), reason=f"duplicate-id: {note.id}"))
        seen.add(note.id)
        if note.id not in indexed_ids:
            gaps.append(CoverageGap(path=str(note_path), reason="unindexed"))

    report = StatusReport(
        total_indexed=total,
        last_ingest=_read_last_ingest(settings),
        by_type=by_type,
        by_tag=by_tag,
        coverage_gaps=gaps,
    )
    return report.model_dump(mode="json")


@mcp.tool
def health_check() -> str:
    """Return a simple liveness string with the server version."""
    return f"OK (zettelkasten-mcp v{__version__})"


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------


def main() -> None:
    """Start the MCP server over stdio."""
    mcp.run()


if __name__ == "__main__":
    main()
