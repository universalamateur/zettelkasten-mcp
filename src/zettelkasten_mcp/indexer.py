"""Frontmatter parsing, markdown stripping, vault traversal, and Ollama embedding.

This module holds pure transformations. It does not talk to ChromaDB; wiring
lives in :mod:`zettelkasten_mcp.server`.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import frontmatter
import ollama
from markdown_it import MarkdownIt
from pydantic import ValidationError

from zettelkasten_mcp.config import Settings
from zettelkasten_mcp.models import Note, NoteType

_MD = MarkdownIt("commonmark")


class InvalidNote(Exception):
    """Raised when a file cannot be parsed into a valid :class:`Note`."""

    def __init__(self, path: Path, reason: str) -> None:
        self.path = path
        self.reason = reason
        super().__init__(f"{path}: {reason}")


def compute_hash(raw: str) -> str:
    """Return a stable SHA-256 hex digest of raw file contents."""
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def strip_markdown(text: str) -> str:
    """Strip markdown formatting, preserving plain text and code content.

    Used to produce clean input for the embedding model. Wikilinks and inline
    code are kept as their raw text.
    """
    parts: list[str] = []
    for token in _MD.parse(text):
        if token.type == "inline" and token.children:
            for child in token.children:
                if child.type in ("text", "code_inline"):
                    parts.append(child.content)
        elif token.type in ("code_block", "fence"):
            parts.append(token.content)
    return "\n".join(p for p in parts if p).strip()


def _coerce_date(value: object, field: str, path: Path) -> date:
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError as exc:
            raise InvalidNote(path, f"invalid {field}: {value!r}") from exc
    raise InvalidNote(path, f"missing or invalid {field}")


def parse_note(path: Path) -> Note:
    """Parse a single markdown file into a :class:`Note`.

    Raises :class:`InvalidNote` if frontmatter is missing or does not satisfy
    the schema.
    """
    raw = path.read_text(encoding="utf-8")
    post = frontmatter.loads(raw)
    meta = post.metadata or {}
    if not meta:
        raise InvalidNote(path, "missing frontmatter")

    required = ("id", "type", "tags", "created", "source")
    missing = [k for k in required if k not in meta]
    if missing:
        raise InvalidNote(path, f"missing required fields: {', '.join(missing)}")

    try:
        note_type = NoteType(meta["type"])
    except ValueError as exc:
        raise InvalidNote(path, f"invalid type: {meta['type']!r}") from exc

    created = _coerce_date(meta["created"], "created", path)
    updated = _coerce_date(meta["updated"], "updated", path) if meta.get("updated") else None

    tags = meta["tags"]
    related = meta.get("related", [])
    if not isinstance(tags, list) or not isinstance(related, list):
        raise InvalidNote(path, "tags and related must be lists")
    try:
        return Note(
            id=str(meta["id"]),
            type=note_type,
            tags=tags,
            created=created,
            source=str(meta["source"]),
            updated=updated,
            related=related,
            body=strip_markdown(post.content),
            path=path.resolve(),
            content_hash=compute_hash(raw),
        )
    except ValidationError as exc:
        raise InvalidNote(path, f"schema validation failed: {exc.errors()[0]['msg']}") from exc


def vault_roots(settings: Settings) -> list[Path]:
    """Resolve the active allow-list, keeping optional roots absent on first use."""
    vault = settings.vault_path.resolve(strict=True)
    if not vault.is_dir():
        raise NotADirectoryError(str(vault))
    roots = set()
    for name in settings.index_dirs:
        rel = Path(name)
        if rel.is_absolute() or ".." in rel.parts:
            raise ValueError(f"Expected a vault-relative directory: {name}")
        if set(rel.parts).intersection(settings.skip_dirs):
            continue
        root = vault / rel
        try:
            resolved = root.resolve(strict=True)
        except FileNotFoundError:
            continue
        if resolved != root or not root.is_dir():
            raise ValueError(f"Expected a real directory inside the vault: {root}")
        roots.add(root)
    if not roots:
        raise ValueError(f"No active index directories under {vault}")
    return sorted(roots)


def _raise_walk_error(error: OSError) -> None:
    raise error


def iter_vault_files(settings: Settings) -> Iterator[Path]:
    """Walk allowed roots without silently ignoring traversal errors or following links."""
    skip = set(settings.skip_dirs)
    for root in vault_roots(settings):
        for directory, dirs, files in root.walk(on_error=_raise_walk_error):
            dirs[:] = [name for name in dirs if name not in skip]
            for name in files:
                if name in skip:
                    continue
                path = directory / name
                if path.is_symlink():
                    raise ValueError(f"Refusing symbolic link in index scope: {path}")
                if name.endswith(".md"):
                    if not path.is_file():
                        raise ValueError(f"Expected a regular markdown file: {path}")
                    yield path


def embed_text(text: str, settings: Settings) -> list[float]:
    """Generate an embedding for ``text`` via Ollama.

    Returns the raw float vector. Dimensionality depends on
    ``settings.embedding_model``.
    """
    client = ollama.Client(host=settings.ollama_url)
    response = client.embeddings(model=settings.embedding_model, prompt=text)
    return list(response["embedding"])
