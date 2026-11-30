"""Disk-backed semantic query projection lifecycle tests."""

from __future__ import annotations

from pathlib import Path

from foundry.console.api import semantic
from foundry.semantic_query import SemanticQueryService


def test_semantic_cache_uses_disk_store_and_retires_replaced_projection(
    benchmark_graph, monkeypatch, tmp_path: Path
):
    source = tmp_path / "semantic.nt"
    benchmark_graph.serialize(destination=source.as_posix(), format="nt", encoding="utf-8")
    monkeypatch.setenv("FOUNDRY_SEMANTIC_QUERY_DATA", source.as_posix())
    monkeypatch.setenv("FOUNDRY_SEMANTIC_QUERY_CACHE_DIR", (tmp_path / "cache").as_posix())
    semantic.reset_cache()

    try:
        with semantic._semantic_graph() as store:
            first_entry = semantic._graph_cache
            first_directory = Path(first_entry.temporary_directory.name)
            first = SemanticQueryService(store).query(
                "Where was https://data.example/entity/patrol-03 at 2026-08-05T00:00:00Z?"
            )
            assert type(store).__module__ == "pyoxigraph"
            assert first["rows"][0][0]["value"] == "Phu Quoc"
            assert first_directory.is_dir()

        with source.open("a", encoding="utf-8") as handle:
            handle.write("\n# new projection fingerprint\n")

        with semantic._semantic_graph() as replacement:
            second_entry = semantic._graph_cache
            second = SemanticQueryService(replacement).query(
                "Where was https://data.example/entity/patrol-03 at 2026-08-05T00:00:00Z?"
            )
            assert second["rows"] == first["rows"]
            assert second_entry is not first_entry

        assert first_entry.store is None
        assert not first_directory.exists()
    finally:
        semantic.reset_cache()
