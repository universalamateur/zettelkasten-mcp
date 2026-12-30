"""Tests for :mod:`zettelkasten_mcp.server`.

Focus is on :func:`run_ingest` — the reusable pipeline that backs both the
``ingest`` MCP tool and the ``zettelkasten-mcp ingest`` CLI command. Tests run
against an isolated Chroma client and a patched Ollama client so no external
services are required.

Covers:

* First-run ingest across the default sample vault (expect 7 indexed).
* Incremental ingest: second run with unchanged files is a no-op.
* ``full=True`` re-embeds every file regardless of hash.
* Edits are detected via content_hash and counted as ``updated``.
* Orphan deletion: files removed from disk are dropped from the index.
* Invalid notes are reported in ``errors`` and counted as ``skipped``.
* ``last_ingest.json`` is written only after successful runs.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from zettelkasten_mcp.config import Settings
from zettelkasten_mcp.server import run_ingest
from zettelkasten_mcp.store import ChromaStore


def _copy_vault(src: Path, dst: Path) -> Path:
    """Copy the sample vault to a writable temp location."""
    shutil.copytree(src, dst)
    return dst


def _store(settings: Settings, chroma_client) -> ChromaStore:
    return ChromaStore(settings, client=chroma_client)


def _writable_settings(sample_vault: Path, tmp_path: Path) -> Settings:
    vault_copy = _copy_vault(sample_vault, tmp_path / "vault")
    return Settings(vault_path=vault_copy, chroma_path=tmp_path / "chroma")  # type: ignore[call-arg]


@pytest.mark.usefixtures("patched_ollama")
def test_run_ingest_first_pass(sample_vault: Path, tmp_path: Path, chroma_client) -> None:
    s = _writable_settings(sample_vault, tmp_path)
    store = _store(s, chroma_client)

    report = run_ingest(s, store, full=False)

    assert report.indexed == 7, report
    assert report.updated == 0
    assert report.skipped == 0
    assert report.errors == []
    assert store.indexed_ids() == {
        "atomic-notes",
        "semantic-search",
        "ollama-embeddings",
        "chromadb-basics",
        "ahrens-2017-how-to-take-smart-notes",
        "kleppmann-2019-local-first-software",
        "rag-pipeline",
    }


@pytest.mark.usefixtures("patched_ollama")
def test_run_ingest_is_incremental(sample_vault: Path, tmp_path: Path, chroma_client) -> None:
    s = _writable_settings(sample_vault, tmp_path)
    store = _store(s, chroma_client)

    run_ingest(s, store, full=False)
    second = run_ingest(s, store, full=False)

    # Nothing changed on disk → nothing to do.
    assert second.indexed == 0
    assert second.updated == 0
    assert second.skipped == 0
    assert second.errors == []


@pytest.mark.usefixtures("patched_ollama")
def test_run_ingest_full_rebuilds_everything(sample_vault: Path, tmp_path: Path, chroma_client) -> None:
    s = _writable_settings(sample_vault, tmp_path)
    store = _store(s, chroma_client)

    run_ingest(s, store, full=False)
    rebuild = run_ingest(s, store, full=True)

    # full=True ignores hashes — everything is re-embedded and counted as
    # ``updated`` (existing_hash is None from run_ingest's perspective, so it
    # falls through the ``existing_hash is None`` branch and counts as
    # indexed). We accept either interpretation because both semantically
    # reflect "touched every file".
    assert rebuild.indexed + rebuild.updated == 7
    assert rebuild.errors == []


@pytest.mark.usefixtures("patched_ollama")
def test_run_ingest_detects_edits(sample_vault: Path, tmp_path: Path, chroma_client) -> None:
    s = _writable_settings(sample_vault, tmp_path)
    store = _store(s, chroma_client)

    run_ingest(s, store, full=False)

    # Edit one file so its content_hash changes.
    target = s.vault_path / "notes" / "atomic-notes.md"
    target.write_text(target.read_text(encoding="utf-8") + "\n\nEdit.\n", encoding="utf-8")

    report = run_ingest(s, store, full=False)
    assert report.updated == 1
    assert report.indexed == 0
    assert report.errors == []


@pytest.mark.usefixtures("patched_ollama")
def test_run_ingest_removes_orphans(sample_vault: Path, tmp_path: Path, chroma_client) -> None:
    s = _writable_settings(sample_vault, tmp_path)
    store = _store(s, chroma_client)

    run_ingest(s, store, full=False)
    assert "atomic-notes" in store.indexed_ids()

    # Delete a file on disk and run again.
    (s.vault_path / "notes" / "atomic-notes.md").unlink()
    run_ingest(s, store, full=False)

    assert "atomic-notes" not in store.indexed_ids()
    assert len(store.indexed_ids()) == 6


@pytest.mark.usefixtures("patched_ollama")
def test_run_ingest_skips_invalid_notes(sample_vault: Path, tmp_path: Path, chroma_client) -> None:
    s = _writable_settings(sample_vault, tmp_path)

    # Drop a bad-frontmatter file into ``notes/`` where it will be picked up.
    bad = s.vault_path / "notes" / "broken.md"
    bad.write_text("---\nid: broken\ntype: fleeting\n---\nbroken\n", encoding="utf-8")

    store = _store(s, chroma_client)
    report = run_ingest(s, store, full=False)

    assert report.skipped == 1
    assert any("broken.md" in err for err in report.errors)
    # Valid notes still indexed normally.
    assert report.indexed == 7


@pytest.mark.usefixtures("patched_ollama")
def test_run_ingest_writes_last_ingest(sample_vault: Path, tmp_path: Path, chroma_client) -> None:
    s = _writable_settings(sample_vault, tmp_path)
    store = _store(s, chroma_client)

    run_ingest(s, store, full=False)

    marker = s.chroma_path / "last_ingest.json"
    assert marker.exists()
    payload = json.loads(marker.read_text(encoding="utf-8"))
    assert "timestamp" in payload


@pytest.fixture
def seeded(sample_vault: Path, tmp_path: Path, patched_ollama) -> tuple[Settings, ChromaStore, bytes]:
    settings = _writable_settings(sample_vault, tmp_path)
    store = ChromaStore(settings)
    assert run_ingest(settings, store).indexed == 7
    return settings, store, (settings.chroma_path / "last_ingest.json").read_bytes()


@pytest.mark.parametrize(
    "case", ["missing", "empty", "lost-root", "other-vault", "model", "scope", "link", "disjoint", "duplicate"]
)
def test_failed_preflight_preserves_index(seeded, case: str, tmp_path: Path) -> None:
    settings, store, stamp = seeded
    vault = settings.vault_path
    target = vault / "notes/atomic-notes.md"
    original = store.get_hash("atomic-notes")
    target.write_text(target.read_text() + "\nChanged")
    if case == "missing":
        vault.rename(tmp_path / "unmounted")
    elif case == "empty":
        for path in vault.rglob("*.md"):
            path.unlink()
    elif case == "disjoint":
        for path in vault.rglob("*.md"):
            path.write_text(path.read_text().replace("id: ", "id: new-"))
    elif case == "lost-root":
        (vault / "literature").rename(vault / "moved")
    elif case == "other-vault":
        settings.vault_path = _copy_vault(vault, tmp_path / "other")
    elif case == "model":
        settings.embedding_model = "other"
    elif case == "scope":
        settings.index_dirs = ["notes"]
    elif case == "link":
        (vault / "notes/link.md").symlink_to(vault / "README.md")
    else:
        shutil.copyfile(target, vault / "notes/duplicate.md")

    report = run_ingest(settings, full=True)
    assert report.errors and report.indexed == report.updated == 0
    assert len(store.indexed_ids()) == 7
    assert store.get_hash("atomic-notes") == original
    assert (settings.chroma_path / "last_ingest.json").read_bytes() == stamp


@pytest.mark.parametrize("failure", ["parse", "yaml", "embed", "upsert"])
def test_partial_ingest_keeps_updates_and_defers_orphans(seeded, failure: str, monkeypatch: pytest.MonkeyPatch) -> None:
    from zettelkasten_mcp import server

    settings, store, stamp = seeded
    notes = settings.vault_path / "notes"
    (notes / "atomic-notes.md").unlink()
    bad = notes / "chromadb-basics.md"
    good = notes / "semantic-search.md"
    old_hash = store.get_hash("chromadb-basics")
    original = bad.read_text()
    good.write_text(good.read_text() + "\nValid edit")
    bad.write_text("invalid" if failure == "parse" else original + "\nFail this note")
    if failure == "yaml":
        bad.write_text("---\nid: [invalid\n---\nbody")
    embed = server.embed_text
    upsert = store.upsert

    def selective_embed(body, config):
        if "Fail this note" in body:
            raise ConnectionError("model offline")
        return embed(body, config)

    def selective_upsert(note, vector):
        if note.path == bad:
            raise OSError("store unavailable")
        upsert(note, vector)

    with monkeypatch.context() as patch:
        if failure == "embed":
            patch.setattr(server, "embed_text", selective_embed)
        elif failure == "upsert":
            patch.setattr(store, "upsert", selective_upsert)
        report = run_ingest(settings, store)
    assert report.updated == 1 and len(report.errors) == 1
    assert bad.name in report.errors[0]
    assert store.get_hash("chromadb-basics") == old_hash
    assert len(store.indexed_ids()) == 7
    marker = settings.chroma_path / "last_ingest.json"
    assert marker.read_bytes() == stamp

    bad.write_text(original)
    retry = run_ingest(settings, store)
    assert retry.errors == [] and retry.updated == 0
    assert "atomic-notes" not in store.indexed_ids()
    assert marker.read_bytes() != stamp


def test_scan_failure_after_one_file(seeded, monkeypatch: pytest.MonkeyPatch) -> None:
    settings, store, stamp = seeded

    def interrupted(config):
        yield config.vault_path / "notes/atomic-notes.md"
        raise PermissionError("unreadable directory")

    monkeypatch.setattr("zettelkasten_mcp.server.iter_vault_files", interrupted)
    report = run_ingest(settings, store, full=True)
    assert "unreadable directory" in report.errors[0]
    assert report.indexed == 0 and len(store.indexed_ids()) == 7
    assert (settings.chroma_path / "last_ingest.json").read_bytes() == stamp


def test_unbound_collection_is_preserved(settings: Settings, chroma_client) -> None:
    legacy = chroma_client.get_or_create_collection(name="vault")
    legacy.upsert(ids=["original"], embeddings=[[1.0, 0.0]])
    report = run_ingest(settings)
    assert "new ZETTELKASTEN_CHROMA_PATH" in report.errors[0]
    assert legacy.get()["ids"] == ["original"]
    assert not (settings.chroma_path / "last_ingest.json").exists()


def test_failed_prune_keeps_success_time(seeded, monkeypatch: pytest.MonkeyPatch) -> None:
    settings, store, stamp = seeded
    (settings.vault_path / "notes/atomic-notes.md").unlink()

    def fail_delete(note_id):
        raise OSError("delete failed")

    monkeypatch.setattr(store, "delete", fail_delete)
    report = run_ingest(settings, store)
    assert "delete failed" in report.errors[0]
    assert (settings.chroma_path / "last_ingest.json").read_bytes() == stamp


def test_failed_timestamp_replace_preserves_previous_success(seeded, monkeypatch: pytest.MonkeyPatch) -> None:
    settings, store, stamp = seeded

    def fail_replace(source, dest):
        raise OSError("cannot replace timestamp")

    monkeypatch.setattr(Path, "replace", fail_replace)
    report = run_ingest(settings, store)
    assert "cannot replace timestamp" in report.errors[0]
    assert (settings.chroma_path / "last_ingest.json").read_bytes() == stamp


@pytest.mark.parametrize("marker", [None, "invalid", "{}"])
def test_preflight_never_opens_unrecognised_database(settings, monkeypatch, marker):
    from zettelkasten_mcp import server

    db = settings.chroma_path
    db.mkdir()
    (db / "chroma.sqlite3").write_bytes(b"synthetic legacy data")
    if marker is not None:
        (db / "index_identity.json").write_text(marker)

    def unexpected_open(*args, **kwargs):
        pytest.fail("Chroma must not open an unrecognised index")

    monkeypatch.setattr("zettelkasten_mcp.store.chromadb.PersistentClient", unexpected_open)
    assert "new ZETTELKASTEN_CHROMA_PATH" in run_ingest(settings).errors[0]
    monkeypatch.setattr(server, "_settings", settings)
    with pytest.raises(server.ToolError, match="new ZETTELKASTEN_CHROMA_PATH"):
        server._get_store()
    assert sorted(p.name for p in db.iterdir()) == ["chroma.sqlite3"] + (["index_identity.json"] if marker else [])


def test_rename_updates_path_without_embedding(seeded, monkeypatch):
    from zettelkasten_mcp.server import build_status

    settings, store, _ = seeded
    original = settings.vault_path / "notes/atomic-notes.md"
    moved = original.rename(original.with_name("renamed.md"))
    assert build_status(settings, store)["coverage_gaps"] == [{"path": str(moved), "reason": "stale-path"}]
    monkeypatch.setattr("zettelkasten_mcp.server.embed_text", lambda *_: pytest.fail("unchanged content"))
    result = run_ingest(settings, store)
    assert not result.errors and result.updated == 1
    assert store.sources()["atomic-notes"][0] == moved
    assert not build_status(settings, store)["coverage_gaps"]


def test_status_distinguishes_stale_and_unreadable_notes(seeded, monkeypatch):
    from zettelkasten_mcp.server import build_status

    settings, store, stamp = seeded
    path = settings.vault_path / "notes/atomic-notes.md"
    original = path.read_text()
    path.write_text(original + " edit")

    def offline(*args):
        raise ConnectionError("offline")

    with monkeypatch.context() as patch:
        patch.setattr("zettelkasten_mcp.server.embed_text", offline)
        assert run_ingest(settings, store).errors
    state = build_status(settings, store)
    assert state["last_ingest_succeeded"] is False
    assert state["coverage_gaps"] == [{"path": str(path), "reason": "stale-content"}]
    assert (settings.chroma_path / "last_ingest.json").read_bytes() == stamp
    path.write_text("---\nid: [broken\n---\nbody")
    assert build_status(settings, store)["coverage_gaps"][0]["reason"].startswith("parse-error")
    path.write_text(original)
    assert run_ingest(settings, store).errors == []
    state = build_status(settings, store)
    assert state["last_ingest_succeeded"] is True and not state["coverage_gaps"]


def test_all_emptied_roots_must_match_and_total_wipe_stays_blocked(seeded):
    settings, store, stamp = seeded
    for name in ("notes", "indexes"):
        for note in (settings.vault_path / name).glob("*.md"):
            note.unlink()
    assert run_ingest(settings, store, allow_empty_roots=("notes",)).errors
    assert len(store.indexed_ids()) == 7
    assert not run_ingest(settings, store, allow_empty_roots=("indexes", "notes")).errors
    assert len(store.indexed_ids()) == 2
    for note in (settings.vault_path / "literature").glob("*.md"):
        note.unlink()
    assert run_ingest(settings, store, full=True, allow_empty_roots=("literature",)).errors
    assert len(store.indexed_ids()) == 2
