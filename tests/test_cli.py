"""Tests for :mod:`zettelkasten_mcp.cli`.

Uses ``typer.testing.CliRunner`` to drive the Typer app without a subprocess.

Covers:

* ``version`` prints the installed version and exits cleanly.
* ``--help`` lists every registered subcommand.
* ``ingest --vault PATH`` runs the ingest pipeline against ``PATH`` and emits
  a JSON :class:`IngestReport`.
* ``status --vault PATH`` emits a JSON :class:`StatusReport` with the expected
  totals against the sample vault.
* The ``--vault`` option sets ``ZETTELKASTEN_VAULT_PATH`` for the duration of
  the subcommand.

The ``patched_ollama`` fixture is used wherever the pipeline would otherwise
hit the network; Chroma state is kept in an ephemeral temp directory via
``tmp_path``.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from zettelkasten_mcp import __version__
from zettelkasten_mcp.cli import app

runner = CliRunner()


def _copy_vault(src: Path, dst: Path) -> Path:
    shutil.copytree(src, dst)
    return dst


def test_version_command() -> None:
    result = runner.invoke(app, ["version"])
    assert result.exit_code == 0
    assert __version__ in result.stdout


def test_help_lists_subcommands() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for cmd in ("version", "serve", "ingest", "status"):
        assert cmd in result.stdout


@pytest.mark.usefixtures("patched_ollama")
def test_ingest_with_vault_option(sample_vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault_copy = _copy_vault(sample_vault, tmp_path / "vault")
    monkeypatch.setenv("ZETTELKASTEN_CHROMA_PATH", str(tmp_path / "chroma"))

    result = runner.invoke(app, ["ingest", "--vault", str(vault_copy), "--full"])

    assert result.exit_code == 0, result.stdout
    payload = json.loads(result.stdout)
    assert payload["indexed"] == 7
    assert payload["errors"] == []


@pytest.mark.usefixtures("patched_ollama")
def test_status_reports_expected_totals(sample_vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault_copy = _copy_vault(sample_vault, tmp_path / "vault")
    monkeypatch.setenv("ZETTELKASTEN_CHROMA_PATH", str(tmp_path / "chroma"))

    # Seed the index before asking for status.
    ingest_result = runner.invoke(app, ["ingest", "--vault", str(vault_copy), "--full"])
    assert ingest_result.exit_code == 0, ingest_result.stdout

    status_result = runner.invoke(app, ["status", "--vault", str(vault_copy)])
    assert status_result.exit_code == 0, status_result.stdout

    payload = json.loads(status_result.stdout)
    assert payload["total_indexed"] == 7
    assert payload["by_type"] == {"permanent": 4, "literature": 2, "index": 1}
    assert payload["coverage_gaps"] == []


def test_ingest_without_vault_uses_env(
    sample_vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, patched_ollama  # noqa: ARG001
) -> None:
    """Without ``--vault``, the CLI falls back to ``ZETTELKASTEN_VAULT_PATH``."""
    vault_copy = _copy_vault(sample_vault, tmp_path / "vault")
    monkeypatch.setenv("ZETTELKASTEN_VAULT_PATH", str(vault_copy))
    monkeypatch.setenv("ZETTELKASTEN_CHROMA_PATH", str(tmp_path / "chroma"))

    result = runner.invoke(app, ["ingest", "--full"])
    assert result.exit_code == 0, result.stdout
    payload = json.loads(result.stdout)
    assert payload["indexed"] == 7


def test_ingest_failure_returns_json_and_exits_nonzero(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ZETTELKASTEN_VAULT_PATH", str(tmp_path / "missing"))
    monkeypatch.setenv("ZETTELKASTEN_CHROMA_PATH", str(tmp_path / "db"))
    result = runner.invoke(app, ["ingest"])
    assert result.exit_code == 1
    assert "missing" in json.loads(result.stdout)["errors"][0]
    assert not (tmp_path / "db").exists()


@pytest.mark.usefixtures("patched_ollama")
def test_partial_ingest_reports_failure(sample_vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = _copy_vault(sample_vault, tmp_path / "vault")
    (vault / "notes/broken.md").write_text("no frontmatter")
    monkeypatch.setenv("ZETTELKASTEN_VAULT_PATH", str(vault))
    monkeypatch.setenv("ZETTELKASTEN_CHROMA_PATH", str(tmp_path / "db"))
    result = runner.invoke(app, ["ingest"])
    assert result.exit_code == 1
    data = json.loads(result.stdout)
    assert data["indexed"] == 7 and data["skipped"] == 1
    assert "broken.md" in data["errors"][0]
    assert not (tmp_path / "db/last_ingest.json").exists()


@pytest.mark.usefixtures("patched_ollama")
def test_full_flag_and_override_are_scoped(sample_vault, tmp_path, monkeypatch):
    import os

    original = str(tmp_path / "other")
    monkeypatch.setenv("ZETTELKASTEN_VAULT_PATH", original)
    monkeypatch.setenv("ZETTELKASTEN_CHROMA_PATH", str(tmp_path / "db"))
    for options, expected in [([], 7), ([], 0), (["--full"], 7)]:
        result = runner.invoke(app, ["ingest", "--vault", str(sample_vault), *options])
        assert result.exit_code == 0, result.stdout
        assert json.loads(result.stdout)["indexed"] == expected
        assert os.environ["ZETTELKASTEN_VAULT_PATH"] == original
    result = runner.invoke(app, ["status", "--vault", str(sample_vault)])
    assert json.loads(result.stdout)["last_ingest_succeeded"] is True
    assert os.environ["ZETTELKASTEN_VAULT_PATH"] == original


@pytest.mark.usefixtures("patched_ollama")
def test_cli_requires_exact_empty_root_confirmation(sample_vault, tmp_path, monkeypatch):
    vault = _copy_vault(sample_vault, tmp_path / "vault")
    db = tmp_path / "db"
    monkeypatch.setenv("ZETTELKASTEN_VAULT_PATH", str(vault))
    monkeypatch.setenv("ZETTELKASTEN_CHROMA_PATH", str(db))
    assert runner.invoke(app, ["ingest"]).exit_code == 0
    marker = db / "last_ingest.json"
    previous = marker.read_bytes()
    (vault / "notes").rename(vault / "unmounted")
    (vault / "notes").mkdir()
    for args in [[], ["--full"], ["--allow-empty-root", "literature"]]:
        failed = runner.invoke(app, ["ingest", *args])
        assert failed.exit_code == 1 and "notes" in json.loads(failed.stdout)["errors"][0]
        state = json.loads(runner.invoke(app, ["status"]).stdout)
        assert state["total_indexed"] == 7 and state["last_ingest_succeeded"] is False
        assert len(state["coverage_gaps"]) == 4
        assert marker.read_bytes() == previous
    assert runner.invoke(app, ["ingest", "--allow-empty-root", "notes"]).exit_code == 0
    assert json.loads(runner.invoke(app, ["status"]).stdout)["total_indexed"] == 3


def test_serve_override_is_scoped(sample_vault, tmp_path, monkeypatch):
    from zettelkasten_mcp import server

    monkeypatch.setenv("ZETTELKASTEN_VAULT_PATH", str(tmp_path))
    previous = server._get_settings()
    captured = []
    monkeypatch.setattr(server.mcp, "run", lambda: captured.append(server._get_settings().vault_path))
    result = runner.invoke(app, ["serve", "--vault", str(sample_vault)])
    assert result.exit_code == 0
    assert captured == [sample_vault]
    assert server._get_settings() is previous
