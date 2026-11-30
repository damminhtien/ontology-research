"""Constrained natural-language planning for registered semantic queries."""

from __future__ import annotations

import os
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from rdflib import Dataset

from foundry.console.api.provenance_access import ProvenanceScope, provenance_scope
from foundry.semantic_query import (
    IntentSelector,
    KeywordIntentSelector,
    SemanticQueryService,
    load_vietnam_profile,
)

router = APIRouter(prefix="/v1/semantic", tags=["semantic queries"])


@dataclass
class _GraphCacheEntry:
    """One disk-backed RDF projection and its active query lease count."""

    store: Any
    temporary_directory: tempfile.TemporaryDirectory
    fingerprint: tuple[tuple[str, int, int, int], ...]
    active_queries: int = 0
    retired: bool = False


_graph_cache: _GraphCacheEntry | None = None
_graph_lock = threading.Lock()
_RDF_FORMATS = {
    ".n3": "n3",
    ".nt": "nt",
    ".nq": "nquads",
    ".trig": "trig",
    ".ttl": "turtle",
}


class SemanticQueryRequest(BaseModel):
    """Question request; raw SPARQL fields are rejected."""

    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=2_000)
    limit: int = Field(default=25, ge=1, le=100)
    offset: int = Field(default=0, ge=0, le=100_000)


def _dataset_paths() -> tuple[Path, ...]:
    configured = os.environ.get("FOUNDRY_SEMANTIC_QUERY_DATA")
    if not configured:
        raise HTTPException(
            status_code=503,
            detail=(
                "Semantic RDF data is not configured. Set FOUNDRY_SEMANTIC_QUERY_DATA "
                "to an RDF file or directory; operational PostgreSQL queries are separate."
            ),
        )
    root = Path(configured).expanduser().resolve()
    if root.is_file():
        paths = [root]
    elif root.is_dir():
        paths = sorted(
            path.resolve()
            for path in root.rglob("*")
            if path.is_file() and path.suffix.lower() in _RDF_FORMATS
        )
    else:
        raise HTTPException(status_code=503, detail="Configured semantic RDF path is missing.")
    if not paths:
        raise HTTPException(
            status_code=503,
            detail="Configured path contains no supported RDF files.",
        )
    unsupported = [path.name for path in paths if path.suffix.lower() not in _RDF_FORMATS]
    if unsupported:
        raise HTTPException(
            status_code=415,
            detail="Semantic RDF path must use .ttl, .trig, .n3, .nt, or .nq.",
        )
    return tuple(paths)


def _dataset_fingerprint(paths: tuple[Path, ...]) -> tuple[tuple[str, int, int, int], ...]:
    """Detect in-place edits and atomic file replacement without reading full files."""
    result = []
    for path in paths:
        stat = path.stat()
        result.append((path.as_posix(), stat.st_size, stat.st_mtime_ns, stat.st_ino))
    return tuple(result)


def _cleanup_graph_entry(entry: _GraphCacheEntry) -> None:
    """Close an unused Oxigraph store before removing its temporary files."""
    entry.store = None
    entry.temporary_directory.cleanup()


def _load_semantic_store(
    paths: tuple[Path, ...],
    fingerprint: tuple[tuple[str, int, int, int], ...],
) -> _GraphCacheEntry:
    """Build a disk-backed Oxigraph index without materializing RDFLib terms."""
    from pyoxigraph import RdfFormat, Store

    format_by_extension = {
        ".n3": RdfFormat.N3,
        ".nt": RdfFormat.N_TRIPLES,
        ".nq": RdfFormat.N_QUADS,
        ".trig": RdfFormat.TRIG,
        ".ttl": RdfFormat.TURTLE,
    }
    configured_cache = os.environ.get("FOUNDRY_SEMANTIC_QUERY_CACHE_DIR")
    cache_parent = Path(configured_cache).expanduser() if configured_cache else None
    if cache_parent is not None:
        cache_parent.mkdir(parents=True, exist_ok=True)
    temporary_directory = tempfile.TemporaryDirectory(
        prefix="foundry-semantic-query-",
        dir=cache_parent,
    )
    try:
        store = Store(temporary_directory.name)
        for path in paths:
            store.bulk_load(path=path.as_posix(), format=format_by_extension[path.suffix.lower()])
        store.optimize()
    except Exception:
        temporary_directory.cleanup()
        raise
    return _GraphCacheEntry(store, temporary_directory, fingerprint)


@contextmanager
def _semantic_graph() -> Iterator[Any]:
    """Lease a cached disk-backed projection for one bounded query."""
    global _graph_cache
    paths = _dataset_paths()
    fingerprint = _dataset_fingerprint(paths)
    cleanup: _GraphCacheEntry | None = None
    with _graph_lock:
        if _graph_cache is None or _graph_cache.fingerprint != fingerprint:
            try:
                replacement = _load_semantic_store(paths, fingerprint)
            except Exception as exc:
                raise HTTPException(
                    status_code=422,
                    detail=f"Could not load semantic RDF data: {exc}",
                ) from exc
            current_paths = _dataset_paths()
            if current_paths != paths or _dataset_fingerprint(current_paths) != fingerprint:
                _cleanup_graph_entry(replacement)
                raise HTTPException(
                    status_code=503,
                    detail="Semantic RDF files changed while the query index was loading; retry.",
                )
            previous = _graph_cache
            _graph_cache = replacement
            if previous is not None:
                previous.retired = True
                if previous.active_queries == 0:
                    cleanup = previous
        entry = _graph_cache
        entry.active_queries += 1
    if cleanup is not None:
        _cleanup_graph_entry(cleanup)
    try:
        yield entry.store
    finally:
        with _graph_lock:
            entry.active_queries -= 1
            cleanup = entry if entry.retired and entry.active_queries == 0 else None
        if cleanup is not None:
            _cleanup_graph_entry(cleanup)


def _selector(request: Request) -> IntentSelector:
    selector = getattr(request.app.state, "semantic_intent_selector", None)
    return selector if selector is not None else KeywordIntentSelector()


def reset_cache() -> None:
    """Clear the graph cache for tests and local dataset replacement."""
    global _graph_cache
    with _graph_lock:
        entry = _graph_cache
        _graph_cache = None
        if entry is not None:
            entry.retired = True
            cleanup = entry if entry.active_queries == 0 else None
        else:
            cleanup = None
    if cleanup is not None:
        _cleanup_graph_entry(cleanup)


@router.get("/profile")
def get_profile() -> dict:
    """Return profile metadata without loading the optional RDF projection."""
    profile = load_vietnam_profile()
    return {
        "profile_id": profile["profile_id"],
        "name": profile["name"],
        "preferred_languages": profile["preferred_languages"],
        "area_of_interest": profile["area_of_interest"],
        "entity_type_mappings": profile["entity_type_mappings"],
        "relationship_mappings": profile["relationship_mappings"],
    }


@router.get("/templates")
def get_templates(request: Request) -> dict:
    """List supported query patterns and required bindings without sample records."""
    selector = _selector(request)
    service = SemanticQueryService(Dataset(), selector=selector)
    profile = load_vietnam_profile()
    templates = [
        {
            "id": template["id"],
            "label": template["label"],
            "required_bindings": template["required_bindings"],
        }
        for template in service.template_catalog()
    ]
    return {
        "profile_id": profile["profile_id"],
        "planner": getattr(selector, "name", "custom"),
        "templates": templates,
    }


@router.post("/query")
def ask_semantic_question(
    request: Request,
    payload: SemanticQueryRequest,
    scope: Annotated[ProvenanceScope, Depends(provenance_scope)],
) -> dict:
    """Run one bounded CQ selected from the profile's allowlisted catalog."""
    try:
        with _semantic_graph() as graph:
            service = SemanticQueryService(graph, selector=_selector(request))
            return service.query(
                payload.question,
                limit=payload.limit,
                offset=payload.offset,
                source_scope=scope,
            )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
