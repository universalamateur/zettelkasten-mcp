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
from zettelkasten_mcp.indexer import InvalidNote, embed_text, iter_vault_files, parse_note, vault_roots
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


def _scan(settings: Settings) -> tuple[dict[str, Note], list[CoverageGap]]:
    """Use the same diagnostics for ingestion and status, without quoting parser input."""
    notes: dict[str, Note] = {}
    gaps: list[CoverageGap] = []
    for path in iter_vault_files(settings):
        try:
            note = parse_note(path)
        except InvalidNote as exc:
            reason = f"parse-error: {exc.reason}"
        except OSError as exc:
            reason = f"read-error: {exc}"
        except Exception as exc:
            reason = f"parse-error: {type(exc).__name__}"
        else:
            if note.id not in notes:
                notes[note.id] = note
                continue
            reason = f"duplicate-id: {note.id} also in {notes[note.id].path}"
        gaps.append(CoverageGap(path=str(path), reason=reason))
    return notes, gaps


def _emptied_roots(settings: Settings, indexed: dict[str, tuple[Path, str]], notes: dict[str, Note]) -> set[str]:
    """An empty mount point can look like a deliberate deletion of every note."""
    vault = settings.vault_path.resolve(strict=True)
    return {
        str(root.relative_to(vault))
        for root in vault_roots(settings)
        if any(path.is_relative_to(root) for path, _ in indexed.values())
        and not any(note.path.is_relative_to(root) for note in notes.values())
    }


def run_ingest(
    settings: Settings,
    store: ChromaStore | None = None,
    *,
    full: bool = False,
    allow_empty_roots: tuple[str, ...] = (),
) -> IngestReport:
    """Apply valid updates. Only a complete, nonempty pass may remove orphans."""
    report = IngestReport()
    try:
        # Validate the directory before opening Chroma or marking a write attempt.
        if store is None:
            store = ChromaStore(settings)
        else:
            store.check_identity(settings)
        settings.chroma_path.mkdir(parents=True, exist_ok=True)
        incomplete = settings.chroma_path / "ingest_incomplete"
        incomplete.touch()
        notes, gaps = _scan(settings)
        report.errors = [f"{gap.path}: {gap.reason}" for gap in gaps]
        report.skipped = sum(gap.reason.startswith("parse-error:") for gap in gaps)
        if any(gap.reason.startswith("duplicate-id:") for gap in gaps):
            return report
        if not notes:
            if not report.errors:
                report.errors.append("No markdown notes found. Check the vault and index directories.")
            return report

        store.check_identity(settings)
        indexed = store.sources()
        if indexed and indexed.keys().isdisjoint(notes):
            raise ValueError("No IDs match the existing index. Rebuild in a new ZETTELKASTEN_CHROMA_PATH.")
        if not report.errors:
            emptied = _emptied_roots(settings, indexed, notes)
            if set(allow_empty_roots) != emptied:
                raise ValueError(
                    f"Previously populated roots now empty: {sorted(emptied)}. Restore them or supply "
                    "--allow-empty-root once per intentionally emptied root."
                )
        for note in notes.values():
            existing = indexed.get(note.id)
            try:
                if not full and existing and existing[1] == note.content_hash:
                    if existing[0] != note.path:
                        store.update_path(note)
                        report.updated += 1
                    continue
                store.upsert(note, embed_text(note.body, settings))
            except Exception as exc:
                report.errors.append(f"{note.path}: {type(exc).__name__}: {exc}")
                continue
            if full or existing is None:
                report.indexed += 1
            else:
                report.updated += 1

        if not report.errors:
            store.check_identity(settings)
            for orphan_id in indexed.keys() - notes.keys():
                store.delete(orphan_id)
            _write_last_ingest(settings, datetime.now())
            incomplete.unlink()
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
    try:
        return build_status(_get_settings(), _get_store())
    except (OSError, ValueError) as exc:
        raise ToolError(str(exc)) from exc


def build_status(settings: Settings, store: ChromaStore) -> dict:
    """Compare stored source paths and hashes against the current vault."""
    total, by_type, by_tag = store.stats()
    indexed = store.sources()
    notes, gaps = _scan(settings)
    for note in notes.values():
        stored = indexed.get(note.id)
        if stored is None:
            gaps.append(CoverageGap(path=str(note.path), reason="unindexed"))
        elif stored[1] != note.content_hash:
            gaps.append(CoverageGap(path=str(note.path), reason="stale-content"))
        elif stored[0] != note.path:
            gaps.append(CoverageGap(path=str(note.path), reason="stale-path"))

    problem_paths = {gap.path for gap in gaps}
    for key in sorted(indexed.keys() - notes.keys()):
        path = str(indexed[key][0])
        if path not in problem_paths:
            gaps.append(CoverageGap(path=path, reason="missing-source"))

    last = _read_last_ingest(settings)
    incomplete = (settings.chroma_path / "ingest_incomplete").exists()
    report = StatusReport(
        total_indexed=total,
        last_ingest=last,
        last_ingest_succeeded=False if incomplete else (True if last else None),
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


def main(settings: Settings | None = None) -> None:
    """Start the MCP server with settings scoped to this invocation."""
    global _settings, _store
    previous = _settings, _store
    _settings, _store = settings, None
    try:
        mcp.run()
    finally:
        _settings, _store = previous


if __name__ == "__main__":
    main()
