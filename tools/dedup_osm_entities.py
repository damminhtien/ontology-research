"""Build a deterministic canonical-location projection for named OSM features.

The command never deletes rows from ``osm.features``.  Without ``--apply`` it
only computes a bounded dry-run report.  Applying a result replaces the
derived rows for the selected dataset inside one PostgreSQL transaction.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import deque
from collections.abc import Iterator
from concurrent.futures import ProcessPoolExecutor
from datetime import UTC, datetime
from itertools import chain
from multiprocessing import get_context
from pathlib import Path
from typing import Any

import psycopg

REPO_ROOT = Path(__file__).resolve().parents[1]
if REPO_ROOT.as_posix() not in sys.path:
    sys.path.insert(0, REPO_ROOT.as_posix())

from import_osm_geofabrik import _atomic_json  # noqa: E402

from foundry.osm_dedup import (  # noqa: E402
    ALGORITHM_VERSION,
    AUTO_LINK_THRESHOLD,
    MAX_BLOCK_SIZE,
    OSMFeature,
    PairDecision,
    canonical_location_id,
    cluster_auto_links,
    display_name,
    identity_value,
    score_pair,
)

_STAGING_TABLE = "_osm_geo_dedup_features"
_DECISION_STAGING_TABLE = "_osm_geo_dedup_decisions"
_CANDIDATE_BATCH_SIZE = 5_000
_SCORE_BATCH_SIZE = 2_048
_MAX_PENDING_SCORE_BATCHES = 2
_DEDUP_WORK_MEM = "256MB"


def _feature_sql() -> str:
    """Return the bounded feature staging query."""
    return f"""
        CREATE TEMP TABLE {_STAGING_TABLE} ON COMMIT DROP AS
        SELECT dataset_id,
               feature_iri,
               osm_type,
               osm_id,
               tags,
               lower(regexp_replace(coalesce(tags->>'name', ''), '[^[:alnum:]]+', ' ', 'g'))
                   AS name_key,
               lower(regexp_replace(coalesce(tags->>'wikidata', ''), '[^[:alnum:]]+', '', 'g'))
                   AS wikidata_key,
               lower(regexp_replace(
                   coalesce(tags->>'website', tags->>'contact:website', ''),
                   '[^[:alnum:]]+', '', 'g'
               )) AS website_key,
               regexp_replace(
                   coalesce(tags->>'phone', tags->>'contact:phone', ''),
                   '\\D+', '', 'g'
               ) AS phone_key,
               lower(regexp_replace(
                   concat_ws('|', tags->>'addr:housenumber', tags->>'addr:street',
                             tags->>'addr:city', tags->>'addr:postcode'),
                   '[^[:alnum:]]+', ' ', 'g'
               )) AS address_key,
               ST_X(ST_Centroid(geom)) AS longitude,
               ST_Y(ST_Centroid(geom)) AS latitude,
               floor(ST_X(ST_Centroid(geom)) / 0.01)::bigint AS cell_x,
               floor(ST_Y(ST_Centroid(geom)) / 0.01)::bigint AS cell_y
         FROM osm.ontology_features
         WHERE dataset_id = %s
           AND tags ? 'name'
           AND nullif(btrim(tags->>'name'), '') IS NOT NULL
    """


def _candidate_sql() -> str:
    """Return the indexed candidate-pair query."""
    return f"""
        WITH blocks AS (
            SELECT feature_iri,
                   'name:' || name_key || ':' || (cell_x + dx)::text || ':' || (cell_y + dy)::text
                       AS block_key
              FROM {_STAGING_TABLE}
              CROSS JOIN generate_series(-1, 1) AS x(dx)
              CROSS JOIN generate_series(-1, 1) AS y(dy)
             WHERE name_key <> '' AND cell_x IS NOT NULL AND cell_y IS NOT NULL
            UNION ALL
            SELECT feature_iri, 'name:' || name_key || ':none'
              FROM {_STAGING_TABLE}
             WHERE name_key <> '' AND (cell_x IS NULL OR cell_y IS NULL)
            UNION ALL
            SELECT feature_iri, 'wikidata:' || wikidata_key
              FROM {_STAGING_TABLE}
             WHERE wikidata_key <> ''
            UNION ALL
            SELECT feature_iri, 'website:' || website_key
              FROM {_STAGING_TABLE}
             WHERE website_key <> ''
            UNION ALL
            SELECT feature_iri, 'phone:' || phone_key
              FROM {_STAGING_TABLE}
             WHERE phone_key <> ''
            UNION ALL
            SELECT feature_iri, 'address:' || address_key
              FROM {_STAGING_TABLE}
             WHERE address_key <> ''
        ),
        bounded AS (
            SELECT feature_iri,
                   block_key,
                   count(*) OVER (PARTITION BY block_key) AS block_size
              FROM blocks
        ),
        pairs AS (
            SELECT DISTINCT a.feature_iri AS left_iri, b.feature_iri AS right_iri
              FROM bounded a
              JOIN bounded b ON b.block_key = a.block_key
                            AND a.feature_iri < b.feature_iri
             WHERE a.block_size <= %s AND b.block_size <= %s
        )
        SELECT left_row.feature_iri,
               left_row.osm_type,
               left_row.osm_id,
               left_row.tags,
               left_row.longitude,
               left_row.latitude,
               right_row.feature_iri,
               right_row.osm_type,
               right_row.osm_id,
               right_row.tags,
               right_row.longitude,
               right_row.latitude
          FROM pairs
          JOIN {_STAGING_TABLE} left_row ON left_row.feature_iri = pairs.left_iri
          JOIN {_STAGING_TABLE} right_row ON right_row.feature_iri = pairs.right_iri
    """


def _feature_from_row(values: tuple[Any, ...], offset: int = 0) -> OSMFeature:
    """Convert one six-column staging row into a pure feature record."""
    return OSMFeature(
        feature_iri=values[offset],
        osm_type=values[offset + 1],
        osm_id=abs(values[offset + 2]),
        tags=values[offset + 3] or {},
        longitude=values[offset + 4],
        latitude=values[offset + 5],
    )


def _create_projection_tables(connection: psycopg.Connection[Any]) -> None:
    """Create the derived OSM canonical-location tables if needed."""
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS osm.geo_entities (
            dataset_id text NOT NULL REFERENCES osm.dataset(dataset_id),
            canonical_id text NOT NULL,
            entity_type text NOT NULL CHECK (entity_type = 'Location'),
            display_name text NOT NULL,
            identity_scheme text,
            identity_value text,
            anchor_osm_type text NOT NULL,
            anchor_osm_id bigint NOT NULL,
            algorithm_version text NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (dataset_id, canonical_id)
        )
        """
    )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS osm.geo_entity_links (
            dataset_id text NOT NULL,
            osm_type text NOT NULL,
            osm_id bigint NOT NULL,
            feature_iri text NOT NULL,
            canonical_id text NOT NULL,
            score numeric(7, 6) NOT NULL CHECK (score >= 0 AND score <= 1),
            method text NOT NULL,
            evidence_json jsonb NOT NULL,
            algorithm_version text NOT NULL,
            PRIMARY KEY (dataset_id, osm_type, osm_id),
            UNIQUE (dataset_id, feature_iri),
            FOREIGN KEY (dataset_id, canonical_id)
                REFERENCES osm.geo_entities(dataset_id, canonical_id)
        )
        """
    )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS osm.geo_entity_candidates (
            dataset_id text NOT NULL REFERENCES osm.dataset(dataset_id),
            left_osm_type text NOT NULL,
            left_osm_id bigint NOT NULL,
            right_osm_type text NOT NULL,
            right_osm_id bigint NOT NULL,
            left_feature_iri text NOT NULL,
            right_feature_iri text NOT NULL,
            score numeric(7, 6) NOT NULL CHECK (score >= 0 AND score <= 1),
            decision text NOT NULL CHECK (decision IN ('REVIEW', 'BLOCKED')),
            evidence_json jsonb NOT NULL,
            algorithm_version text NOT NULL,
            PRIMARY KEY (
                dataset_id,
                left_osm_type,
                left_osm_id,
                right_osm_type,
                right_osm_id
            )
        )
        """
    )
    connection.execute(
        """
        CREATE INDEX IF NOT EXISTS geo_entity_links_canonical_idx
            ON osm.geo_entity_links (dataset_id, canonical_id)
        """
    )


def _create_decision_staging_table(connection: psycopg.Connection[Any]) -> None:
    """Create the transaction-local sink for review and blocked candidates."""
    connection.execute(
        f"""
        CREATE TEMP TABLE {_DECISION_STAGING_TABLE} (
            dataset_id text NOT NULL,
            left_osm_type text NOT NULL,
            left_osm_id bigint NOT NULL,
            right_osm_type text NOT NULL,
            right_osm_id bigint NOT NULL,
            left_feature_iri text NOT NULL,
            right_feature_iri text NOT NULL,
            score numeric(7, 6) NOT NULL,
            decision text NOT NULL,
            evidence_json jsonb NOT NULL,
            algorithm_version text NOT NULL
        ) ON COMMIT DROP
        """
    )


def _iter_candidate_rows(
    connection: psycopg.Connection[Any], max_block_size: int
) -> Iterator[tuple[OSMFeature, OSMFeature]]:
    """Stream bounded candidate pairs from the temporary feature table."""
    with connection.cursor(name="osm_geo_dedup_candidates") as cursor:
        cursor.itersize = 1_000
        cursor.execute(_candidate_sql(), (max_block_size, max_block_size))
        while rows := cursor.fetchmany(1_000):
            for row in rows:
                yield _feature_from_row(row), _feature_from_row(row, 6)


def _iter_candidate_batches(
    connection: psycopg.Connection[Any], max_block_size: int
) -> Iterator[list[tuple[OSMFeature, OSMFeature]]]:
    """Group the candidate cursor into bounded batches for worker processes."""
    batch: list[tuple[OSMFeature, OSMFeature]] = []
    for pair in _iter_candidate_rows(connection, max_block_size):
        batch.append(pair)
        if len(batch) >= _SCORE_BATCH_SIZE:
            yield batch
            batch = []
    if batch:
        yield batch


def _score_batch(
    pairs: list[tuple[OSMFeature, OSMFeature]],
) -> list[tuple[OSMFeature, OSMFeature, PairDecision]]:
    """Score one candidate batch in a worker process."""
    return [(left, right, score_pair(left, right)) for left, right in pairs]


def _iter_scored_batches(
    connection: psycopg.Connection[Any], max_block_size: int, workers: int
) -> Iterator[list[tuple[OSMFeature, OSMFeature, PairDecision]]]:
    """Score candidate batches concurrently while bounding in-flight memory."""
    candidate_batches = _iter_candidate_batches(connection, max_block_size)
    if workers == 1:
        for batch in candidate_batches:
            yield _score_batch(batch)
        return

    pending = deque()
    max_pending = workers * _MAX_PENDING_SCORE_BATCHES
    with ProcessPoolExecutor(max_workers=workers, mp_context=get_context("spawn")) as executor:
        for batch in candidate_batches:
            pending.append(executor.submit(_score_batch, batch))
            if len(pending) >= max_pending:
                yield pending.popleft().result()
        while pending:
            yield pending.popleft().result()


def _iter_identity_components(
    connection: psycopg.Connection[Any],
) -> Iterator[tuple[OSMFeature, ...]]:
    """Stream authoritative Wikidata groups, including oversized blocks."""
    query = f"""
        SELECT feature_iri, osm_type, osm_id, tags, longitude, latitude, wikidata_key
          FROM {_STAGING_TABLE}
         WHERE wikidata_key <> ''
         ORDER BY wikidata_key, feature_iri
    """
    with connection.cursor(name="osm_geo_dedup_identity") as cursor:
        cursor.itersize = 1_000
        cursor.execute(query)
        current_key: str | None = None
        members: list[OSMFeature] = []
        while rows := cursor.fetchmany(1_000):
            for row in rows:
                feature = _feature_from_row(row)
                identity_key = row[6]
                if current_key is not None and identity_key != current_key:
                    if len(members) > 1:
                        yield tuple(members)
                    members = []
                current_key = identity_key
                members.append(feature)
        if len(members) > 1:
            yield tuple(members)


def _blocking_stats(connection: psycopg.Connection[Any], max_block_size: int) -> dict[str, int]:
    """Return feature and oversized-block counts for the current staging table."""
    feature_count = connection.execute(f"SELECT count(*) FROM {_STAGING_TABLE}").fetchone()[0]
    block_count = connection.execute(
        f"""
        WITH blocks AS (
            SELECT 'name:' || name_key || ':' || cell_x::text || ':' || cell_y::text AS block_key
              FROM {_STAGING_TABLE}
             WHERE name_key <> '' AND cell_x IS NOT NULL AND cell_y IS NOT NULL
            UNION ALL
            SELECT 'wikidata:' || wikidata_key FROM {_STAGING_TABLE} WHERE wikidata_key <> ''
            UNION ALL
            SELECT 'website:' || website_key FROM {_STAGING_TABLE} WHERE website_key <> ''
            UNION ALL
            SELECT 'phone:' || phone_key FROM {_STAGING_TABLE} WHERE phone_key <> ''
            UNION ALL
            SELECT 'address:' || address_key FROM {_STAGING_TABLE} WHERE address_key <> ''
        )
        SELECT count(*) FROM (SELECT block_key FROM blocks GROUP BY block_key) grouped
        """
    ).fetchone()[0]
    oversized_blocks = connection.execute(
        f"""
        WITH blocks AS (
            SELECT 'name:' || name_key || ':' || cell_x::text || ':' || cell_y::text AS block_key
              FROM {_STAGING_TABLE}
             WHERE name_key <> '' AND cell_x IS NOT NULL AND cell_y IS NOT NULL
            UNION ALL
            SELECT 'wikidata:' || wikidata_key FROM {_STAGING_TABLE} WHERE wikidata_key <> ''
            UNION ALL
            SELECT 'website:' || website_key FROM {_STAGING_TABLE} WHERE website_key <> ''
            UNION ALL
            SELECT 'phone:' || phone_key FROM {_STAGING_TABLE} WHERE phone_key <> ''
            UNION ALL
            SELECT 'address:' || address_key FROM {_STAGING_TABLE} WHERE address_key <> ''
        )
        SELECT count(*) FROM (
            SELECT block_key FROM blocks GROUP BY block_key HAVING count(*) > %s
        ) grouped
        """,
        (max_block_size,),
    ).fetchone()[0]
    return {
        "feature_count": feature_count,
        "block_count": block_count,
        "oversized_blocks": oversized_blocks,
    }


def _merge_components(
    component_groups: Iterator[tuple[OSMFeature, ...]] | tuple[tuple[OSMFeature, ...], ...],
) -> tuple[tuple[OSMFeature, ...], ...]:
    """Merge overlapping auto-link and authoritative-identity components."""
    parent: dict[str, str] = {}
    features: dict[str, OSMFeature] = {}

    def find(key: str) -> str:
        root = key
        while parent[root] != root:
            root = parent[root]
        while parent[key] != key:
            next_key = parent[key]
            parent[key] = root
            key = next_key
        return root

    def union(left: str, right: str) -> None:
        left_root = find(left)
        right_root = find(right)
        if left_root != right_root:
            parent[right_root] = left_root

    for members in component_groups:
        if len(members) < 2:
            continue
        first_key = members[0].source_key
        for feature in members:
            features[feature.source_key] = feature
            parent.setdefault(feature.source_key, feature.source_key)
            union(first_key, feature.source_key)

    grouped: dict[str, list[OSMFeature]] = {}
    for feature in features.values():
        grouped.setdefault(find(feature.source_key), []).append(feature)
    return tuple(
        tuple(sorted(members, key=lambda feature: feature.source_key))
        for members in sorted(grouped.values(), key=lambda values: values[0].source_key)
    )


def _component_rows(
    components: tuple[tuple[OSMFeature, ...], ...],
    auto_decisions: list[tuple[OSMFeature, OSMFeature, PairDecision]],
    dataset_id: str,
) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]]]:
    """Build canonical-entity and feature-link rows from accepted components."""
    best_decisions: dict[str, PairDecision] = {}

    def decision_key(decision: PairDecision) -> tuple[Any, ...]:
        return (
            decision.score,
            decision.method,
            tuple(sorted(decision.signals.items())),
            decision.conflicts,
        )

    for left, right, decision in auto_decisions:
        for feature in (left, right):
            previous = best_decisions.get(feature.source_key)
            if previous is None or decision_key(decision) > decision_key(previous):
                best_decisions[feature.source_key] = decision

    entity_rows: list[tuple[Any, ...]] = []
    link_rows: list[tuple[Any, ...]] = []
    for members in components:
        canonical_id = canonical_location_id(members)
        scheme, value = identity_value(members)
        anchor = min(members, key=lambda feature: feature.source_key)
        entity_rows.append(
            (
                dataset_id,
                canonical_id,
                display_name(members),
                scheme,
                value,
                anchor.osm_type,
                anchor.osm_id,
                ALGORITHM_VERSION,
            )
        )
        member_iris = [feature.feature_iri for feature in members]
        for feature in members:
            decision = best_decisions.get(
                feature.source_key,
                PairDecision(
                    score=1.0,
                    method="authoritative_identifier",
                    auto_link=True,
                    signals={"wikidata": 1.0},
                ),
            )
            evidence = decision.evidence()
            evidence["component_size"] = len(members)
            evidence["component_features"] = member_iris
            link_rows.append(
                (
                    dataset_id,
                    feature.osm_type,
                    feature.osm_id,
                    feature.feature_iri,
                    canonical_id,
                    decision.score,
                    decision.method,
                    json.dumps(evidence, ensure_ascii=False, sort_keys=True),
                    ALGORITHM_VERSION,
                )
            )
    return entity_rows, link_rows


def _candidate_row(
    left: OSMFeature,
    right: OSMFeature,
    decision: PairDecision,
    dataset_id: str,
) -> tuple[Any, ...]:
    """Build one review row for the transaction-local candidate sink."""
    decision_name = "BLOCKED" if decision.conflicts else "REVIEW"
    ordered_left, ordered_right = sorted((left, right), key=lambda feature: feature.source_key)
    return (
        dataset_id,
        ordered_left.osm_type,
        ordered_left.osm_id,
        ordered_right.osm_type,
        ordered_right.osm_id,
        ordered_left.feature_iri,
        ordered_right.feature_iri,
        decision.score,
        decision_name,
        json.dumps(decision.evidence(), ensure_ascii=False, sort_keys=True),
        ALGORITHM_VERSION,
    )


def _insert_candidate_rows(
    connection: psycopg.Connection[Any], rows: list[tuple[Any, ...]]
) -> None:
    """Flush a bounded batch of review rows into the transaction-local sink."""
    if not rows:
        return
    with connection.cursor() as cursor:
        cursor.executemany(
            f"""
            INSERT INTO {_DECISION_STAGING_TABLE}
                (dataset_id, left_osm_type, left_osm_id, right_osm_type, right_osm_id,
                 left_feature_iri, right_feature_iri, score, decision, evidence_json,
                 algorithm_version)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s)
            """,
            rows,
        )


def _replace_projection(
    connection: psycopg.Connection[Any],
    dataset_id: str,
    entity_rows: list[tuple[Any, ...]],
    link_rows: list[tuple[Any, ...]],
) -> None:
    """Replace one dataset's derived projection inside the active transaction."""
    _create_projection_tables(connection)
    connection.execute("DELETE FROM osm.geo_entity_candidates WHERE dataset_id = %s", (dataset_id,))
    connection.execute("DELETE FROM osm.geo_entity_links WHERE dataset_id = %s", (dataset_id,))
    connection.execute("DELETE FROM osm.geo_entities WHERE dataset_id = %s", (dataset_id,))
    with connection.cursor() as cursor:
        cursor.executemany(
            """
            INSERT INTO osm.geo_entities
                (dataset_id, canonical_id, entity_type, display_name, identity_scheme,
                 identity_value, anchor_osm_type, anchor_osm_id, algorithm_version)
            VALUES (%s, %s, 'Location', %s, %s, %s, %s, %s, %s)
            """,
            entity_rows,
        )
        cursor.executemany(
            """
            INSERT INTO osm.geo_entity_links
                (dataset_id, osm_type, osm_id, feature_iri, canonical_id, score, method,
                 evidence_json, algorithm_version)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s)
            """,
            link_rows,
        )
    connection.execute(
        f"""
        INSERT INTO osm.geo_entity_candidates
            (dataset_id, left_osm_type, left_osm_id, right_osm_type, right_osm_id,
             left_feature_iri, right_feature_iri, score, decision, evidence_json,
             algorithm_version)
        SELECT dataset_id, left_osm_type, left_osm_id, right_osm_type, right_osm_id,
               left_feature_iri, right_feature_iri, score, decision, evidence_json,
               algorithm_version
          FROM {_DECISION_STAGING_TABLE}
        """
    )


def _configure_session(connection: psycopg.Connection[Any], workers: int) -> None:
    """Tune the transaction for the CPU and memory available to this run."""
    postgres_workers = min(workers, 8)
    connection.execute(
        "SELECT set_config('work_mem', %s, true)",
        (_DEDUP_WORK_MEM,),
    )
    connection.execute(
        "SELECT set_config('max_parallel_workers_per_gather', %s, true)",
        (str(postgres_workers),),
    )
    connection.execute(
        "SELECT set_config('max_parallel_workers', %s, true)",
        (str(postgres_workers),),
    )


def run_dedup(
    connection: psycopg.Connection[Any],
    dataset_id: str,
    *,
    apply: bool,
    max_block_size: int = MAX_BLOCK_SIZE,
    max_candidate_pairs: int = 100_000,
    workers: int | None = None,
) -> dict[str, Any]:
    """Run the OSM deduplication pass and optionally persist its projection."""
    if max_block_size < 2:
        raise ValueError("max_block_size must be at least 2")
    if max_candidate_pairs < 1:
        raise ValueError("max_candidate_pairs must be positive")
    workers = (os.cpu_count() or 1) if workers is None else workers
    if workers < 1:
        raise ValueError("workers must be positive")
    started = time.perf_counter()
    with connection.transaction():
        _configure_session(connection, workers)
        connection.execute(_feature_sql(), (dataset_id,))
        connection.execute(f"CREATE INDEX ON {_STAGING_TABLE} (name_key, cell_x, cell_y)")
        connection.execute(f"CREATE INDEX ON {_STAGING_TABLE} (wikidata_key)")
        connection.execute(f"CREATE INDEX ON {_STAGING_TABLE} (website_key)")
        connection.execute(f"CREATE INDEX ON {_STAGING_TABLE} (phone_key)")
        connection.execute(f"CREATE INDEX ON {_STAGING_TABLE} (address_key)")
        connection.execute(f"ANALYZE {_STAGING_TABLE}")
        blocking = _blocking_stats(connection, max_block_size)
        if apply:
            _create_decision_staging_table(connection)
        feature_map: dict[str, OSMFeature] = {}
        auto_decisions: list[tuple[OSMFeature, OSMFeature, PairDecision]] = []
        candidate_batch: list[tuple[Any, ...]] = []
        candidate_pair_count = 0
        auto_pair_count = 0
        blocked_pair_count = 0
        for scored_batch in _iter_scored_batches(connection, max_block_size, workers):
            for left, right, decision in scored_batch:
                if candidate_pair_count >= max_candidate_pairs:
                    raise RuntimeError(
                        f"candidate pair limit exceeded ({max_candidate_pairs}); "
                        "increase --max-candidate-pairs or narrow the dataset"
                    )
                candidate_pair_count += 1
                if decision.auto_link:
                    feature_map[left.source_key] = left
                    feature_map[right.source_key] = right
                    auto_decisions.append((left, right, decision))
                    auto_pair_count += 1
                else:
                    blocked_pair_count += bool(decision.conflicts)
                    if apply:
                        candidate_batch.append(_candidate_row(left, right, decision, dataset_id))
                        if len(candidate_batch) >= _CANDIDATE_BATCH_SIZE:
                            _insert_candidate_rows(connection, candidate_batch)
                            candidate_batch.clear()

        if apply:
            _insert_candidate_rows(connection, candidate_batch)

        auto_components = cluster_auto_links(feature_map, auto_decisions)
        identity_components = tuple(_iter_identity_components(connection))
        components = _merge_components(chain(auto_components, identity_components))
        entity_rows, link_rows = _component_rows(components, auto_decisions, dataset_id)
        if apply:
            _replace_projection(connection, dataset_id, entity_rows, link_rows)

    return {
        "dataset_id": dataset_id,
        "algorithm_version": ALGORITHM_VERSION,
        "threshold": AUTO_LINK_THRESHOLD,
        "applied": apply,
        "feature_count": blocking["feature_count"],
        "candidate_pair_count": candidate_pair_count,
        "auto_pair_count": auto_pair_count,
        "review_pair_count": candidate_pair_count - auto_pair_count,
        "blocked_pair_count": blocked_pair_count,
        "canonical_entity_count": len(entity_rows),
        "linked_feature_count": len(link_rows),
        "workers": workers,
        "blocking": blocking,
        "elapsed_seconds": round(time.perf_counter() - started, 3),
        "completed_at": datetime.now(UTC).isoformat(),
    }


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--database-url", default=None)
    parser.add_argument("--apply", action="store_true", help="persist the derived OSM projection")
    parser.add_argument("--report", type=Path)
    parser.add_argument("--max-block-size", type=int, default=MAX_BLOCK_SIZE)
    parser.add_argument("--max-candidate-pairs", type=int, default=100_000)
    parser.add_argument(
        "--workers",
        type=int,
        default=None,
        help="score candidate batches with this many worker processes (default: all CPUs)",
    )
    return parser.parse_args()


def main() -> int:
    """Run the OSM deduplication command."""
    args = _parse_args()
    manifest_path = args.manifest.expanduser().resolve()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("database_import", {}).get("status") != "complete":
        raise SystemExit("The manifest does not describe a completed PostgreSQL import.")
    dataset_id = manifest["dataset_id"]
    database_url = args.database_url or os.environ.get(
        "FOUNDRY_DATABASE_URL", "postgresql:///ontology_research"
    )
    report_path = args.report or manifest_path.parent / "dedup" / f"{dataset_id}.json"
    with psycopg.connect(database_url) as connection:
        result = run_dedup(
            connection,
            dataset_id,
            apply=args.apply,
            max_block_size=args.max_block_size,
            max_candidate_pairs=args.max_candidate_pairs,
            workers=args.workers,
        )
    report_path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_json(report_path, result)
    if args.apply:
        manifest["osm_dedup"] = {**result, "report_path": str(report_path)}
        _atomic_json(manifest_path, manifest)
    mode = "Applied" if args.apply else "Dry-run"
    print(
        f"{mode} OSM dedup: {result['canonical_entity_count']:,} canonical locations, "
        f"{result['linked_feature_count']:,} links, "
        f"{result['review_pair_count']:,} review candidates.\nReport: {report_path}"
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, RuntimeError, psycopg.Error) as exc:
        print(f"OSM dedup failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
