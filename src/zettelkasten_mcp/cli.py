"""Typer CLI with subcommands: serve, ingest, status."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

import typer

from zettelkasten_mcp import __version__
from zettelkasten_mcp.config import Settings, get_settings

app = typer.Typer(
    name="zettelkasten-mcp",
    help="MCP server for semantic search over markdown vaults with YAML frontmatter.",
    no_args_is_help=True,
    add_completion=False,
)


def _print_json(payload: dict) -> None:
    typer.echo(json.dumps(payload, indent=2, sort_keys=True, default=str))


def _load_settings(vault: Optional[Path]) -> Settings:
    return Settings(vault_path=vault) if vault is not None else get_settings()


@app.command()
def version() -> None:
    """Print the installed zettelkasten-mcp version."""
    typer.echo(__version__)


@app.command()
def serve(
    vault: Optional[Path] = typer.Option(None, "--vault", help="Override ZETTELKASTEN_VAULT_PATH."),
) -> None:
    """Start the MCP server over stdio."""
    settings = _load_settings(vault)
    from zettelkasten_mcp.server import main as serve_main

    serve_main(settings)


@app.command()
def ingest(
    vault: Optional[Path] = typer.Option(None, "--vault", help="Override ZETTELKASTEN_VAULT_PATH."),
    allow_empty_root: Optional[list[str]] = typer.Option(
        None, "--allow-empty-root", help="Confirm an intentionally emptied vault-relative root. Repeat per root."
    ),
    full: bool = typer.Option(False, "--full", help="Re-embed all notes with the same safety checks."),
) -> None:
    """Run an ingest (incremental by default, full reindex with --full)."""
    settings = _load_settings(vault)
    # Local import so `zettelkasten-mcp --help` stays fast and does not need
    # Chroma / Ollama importable at CLI introspection time.
    from zettelkasten_mcp.server import run_ingest

    report = run_ingest(settings, full=full, allow_empty_roots=tuple(allow_empty_root or ()))
    _print_json(report.model_dump())
    if report.errors:
        raise typer.Exit(1)


@app.command()
def status(
    vault: Optional[Path] = typer.Option(None, "--vault", help="Override ZETTELKASTEN_VAULT_PATH."),
) -> None:
    """Print index health and coverage gaps as JSON."""
    settings = _load_settings(vault)
    from zettelkasten_mcp.server import build_status
    from zettelkasten_mcp.store import ChromaStore

    try:
        _print_json(build_status(settings, ChromaStore(settings)))
    except (OSError, ValueError) as exc:
        _print_json({"errors": [str(exc)]})
        raise typer.Exit(1) from exc


if __name__ == "__main__":
    app()
