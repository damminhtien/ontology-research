"""PostgreSQL read projection for versioned vehicle reference snapshots."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict

from foundry.postgres import PostgresDatabase
from foundry.query_service import QueryPage, QueryTimeoutError
from foundry.reference import ReferenceSnapshot
from foundry.reference_query import (
    VEHICLE_HAS_SPECIFICATION,
    VEHICLE_VARIANT_OF,
    _relation_target_iri,
)
from foundry.reference_resolution import (
    RDF_TYPE,
    VEHICLE_CROSSWALK,
    VEHICLE_FROM_SOURCE,
    VEHICLE_MAPPING_BASIS,
    VEHICLE_MATCH_STATUS,
    VEHICLE_SOURCE_IDENTIFIER,
    VEHICLE_TARGET_ENTITY,
    VEHICLE_TO_SOURCE,
    reference_entity_iri,
)


class PostgresVehicleReferenceReadModel:
    """Indexed latest-snapshot adapter used by the reference QueryService."""

    def __init__(self, database: PostgresDatabase) -> None:
        """Bind the reference projection to the operational database."""
        self.database = database

    @contextmanager
    def query_timeout(self, timeout_ms: int) -> Iterator[object]:
        """Apply a local statement timeout to reference queries."""
        try:
            import psycopg
        except ImportError as exc:
            raise RuntimeError("PostgreSQL storage requires psycopg") from exc
        with self.database.transaction() as connection:
            connection.execute(
                "SELECT set_config('statement_timeout', %s, true)", (f"{timeout_ms}ms",)
            )
            try:
                yield connection
            except psycopg.errors.QueryCanceled as exc:
                raise QueryTimeoutError(f"PostgreSQL query exceeded {timeout_ms} ms") from exc

    def replace_snapshot(self, snapshot: ReferenceSnapshot) -> bool:
        """Atomically replace one source projection from a verified Parquet snapshot."""
        from psycopg.types.json import Jsonb

        info = snapshot.info
        source_records = [*snapshot.concepts, *snapshot.entities, *snapshot.assertions]
        typed_rows = [
            (
                record.source_id,
                record.source_record_key,
                info.id,
                _record_type(record),
                record.source_version,
                record.license_id,
                record.license_url,
                record.retrieved_at,
                _record_fingerprint(record),
            )
            for record in source_records
        ]
        source_record_keys = [record.source_record_key for record in source_records]
        with self.database.transaction() as connection:
            current = connection.execute(
                "SELECT snapshot_id, content_sha256 FROM reference_snapshot_state "
                "WHERE source_id = %s",
                (info.source_id,),
            ).fetchone()
            if current == (info.id, info.content_sha256):
                return False

            existing_hashes = dict(
                connection.execute(
                    """SELECT source_record_key, record_sha256 FROM reference_source_records
                       WHERE source_id = %s""",
                    (info.source_id,),
                ).fetchall()
            )
            changed_record_keys = {
                row[1] for row in typed_rows if existing_hashes.get(row[1]) != row[8]
            }
            if source_record_keys:
                connection.execute(
                    """DELETE FROM reference_source_records
                       WHERE source_id = %s AND source_record_key <> ALL(%s)""",
                    (info.source_id, source_record_keys),
                )
            else:
                connection.execute(
                    "DELETE FROM reference_source_records WHERE source_id = %s",
                    (info.source_id,),
                )
            with connection.cursor() as cursor:
                if typed_rows:
                    cursor.executemany(
                        """INSERT INTO reference_source_records(
                               source_id, source_record_key, snapshot_id, record_type,
                               source_version, license_id, license_url, retrieved_at,
                               record_sha256
                           ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                           ON CONFLICT (source_id, source_record_key) DO UPDATE SET
                               snapshot_id = EXCLUDED.snapshot_id,
                               record_type = EXCLUDED.record_type,
                               source_version = EXCLUDED.source_version,
                               license_id = EXCLUDED.license_id,
                               license_url = EXCLUDED.license_url,
                               retrieved_at = EXCLUDED.retrieved_at,
                               record_sha256 = EXCLUDED.record_sha256
                           WHERE (reference_source_records.snapshot_id,
                                  reference_source_records.record_type,
                                  reference_source_records.source_version,
                                  reference_source_records.license_id,
                                  reference_source_records.license_url,
                                  reference_source_records.retrieved_at,
                                  reference_source_records.record_sha256)
                             IS DISTINCT FROM
                                 (EXCLUDED.snapshot_id, EXCLUDED.record_type,
                                  EXCLUDED.source_version, EXCLUDED.license_id,
                                  EXCLUDED.license_url, EXCLUDED.retrieved_at,
                                  EXCLUDED.record_sha256)""",
                        typed_rows,
                    )
                if changed_record_keys:
                    changed_keys = list(changed_record_keys)
                    for table in (
                        "reference_concepts",
                        "reference_entities",
                        "reference_assertions",
                    ):
                        connection.execute(
                            f"DELETE FROM {table} WHERE source_id = %s "
                            "AND source_record_key = ANY(%s)",
                            (info.source_id, changed_keys),
                        )
                changed_concepts = [
                    row for row in snapshot.concepts if row.source_record_key in changed_record_keys
                ]
                changed_entities = [
                    row for row in snapshot.entities if row.source_record_key in changed_record_keys
                ]
                changed_assertions = [
                    row
                    for row in snapshot.assertions
                    if row.source_record_key in changed_record_keys
                ]
                if changed_concepts:
                    cursor.executemany(
                        """INSERT INTO reference_concepts(
                               source_id, source_record_key, concept_id, scheme_id, code,
                               labels, broader_ids
                           ) VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                        [
                            (
                                row.source_id,
                                row.source_record_key,
                                row.concept_id,
                                row.scheme_id,
                                row.code,
                                Jsonb([asdict(label) for label in row.labels]),
                                list(row.broader_ids),
                            )
                            for row in changed_concepts
                        ],
                    )
                if changed_entities:
                    cursor.executemany(
                        """INSERT INTO reference_entities(
                               source_id, source_record_key, entity_id, entity_kind,
                               names, external_ids, relations
                           ) VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                        [
                            (
                                row.source_id,
                                row.source_record_key,
                                reference_entity_iri(row),
                                row.entity_kind,
                                Jsonb([asdict(label) for label in row.names]),
                                Jsonb([asdict(identifier) for identifier in row.external_ids]),
                                Jsonb(
                                    [
                                        {
                                            "predicate_iri": relation.predicate_iri,
                                            "target_id": _relation_target_iri(
                                                row, relation.target_id
                                            ),
                                        }
                                        for relation in row.relations
                                    ]
                                ),
                            )
                            for row in changed_entities
                        ],
                    )
                    cursor.executemany(
                        """INSERT INTO reference_entity_identifiers(
                               source_id, source_record_key, entity_id, scheme_id, identifier
                           ) VALUES (%s, %s, %s, %s, %s)""",
                        [
                            (
                                row.source_id,
                                row.source_record_key,
                                reference_entity_iri(row),
                                identifier.scheme_id,
                                identifier.identifier,
                            )
                            for row in changed_entities
                            for identifier in row.external_ids
                        ],
                    )
                    cursor.executemany(
                        """INSERT INTO reference_entity_relations(
                               source_id, source_record_key, subject_id, predicate_iri, target_id
                           ) VALUES (%s, %s, %s, %s, %s)""",
                        [
                            (
                                row.source_id,
                                row.source_record_key,
                                reference_entity_iri(row),
                                relation.predicate_iri,
                                _relation_target_iri(row, relation.target_id),
                            )
                            for row in changed_entities
                            for relation in row.relations
                        ],
                    )
                if changed_assertions:
                    cursor.executemany(
                        """INSERT INTO reference_assertions(
                               source_id, source_record_key, subject_id, predicate_iri,
                               object_kind, object_id, literal_value, datatype_iri, language,
                               unit_iri, valid_from, valid_until, evidence_locator, evidence_text,
                               qualifiers
                           ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                        [
                            (
                                row.source_id,
                                row.source_record_key,
                                row.subject,
                                row.predicate,
                                row.object_kind,
                                row.object_id,
                                row.literal_value,
                                row.datatype_iri,
                                row.language,
                                row.unit_iri,
                                row.valid_from,
                                row.valid_until,
                                row.evidence_locator,
                                row.evidence_text,
                                Jsonb([asdict(qualifier) for qualifier in row.qualifiers]),
                            )
                            for row in changed_assertions
                        ],
                    )
            connection.execute(
                """INSERT INTO reference_snapshot_state(
                       source_id, snapshot_id, source_version, content_sha256, promoted_at
                   ) VALUES (%s, %s, %s, %s, now())
                   ON CONFLICT (source_id) DO UPDATE SET
                       snapshot_id = EXCLUDED.snapshot_id,
                       source_version = EXCLUDED.source_version,
                       content_sha256 = EXCLUDED.content_sha256,
                       promoted_at = EXCLUDED.promoted_at""",
                (info.source_id, info.id, info.source_version, info.content_sha256),
            )
        return True

    def vehicle_types_page(
        self, *, scheme_id: str | None, code: str | None, limit: int, offset: int
    ) -> QueryPage[dict]:
        """Filter classification concepts by exact scheme and code."""
        where, params = _optional_filter(("c.scheme_id", scheme_id), ("c.code", code))
        return self._concept_page(where, params, limit, offset)

    def _concept_page(
        self, where: str, params: list[str], limit: int, offset: int
    ) -> QueryPage[dict]:
        with self.database.connection() as connection:
            total = connection.execute(
                f"SELECT count(*) FROM reference_concepts c JOIN reference_source_records s "
                f"USING (source_id, source_record_key) {where}",
                params,
            ).fetchone()[0]
            rows = connection.execute(
                """SELECT c.concept_id, c.scheme_id, c.code, c.labels, c.broader_ids,
                          s.source_id, s.source_record_key, s.source_version,
                          s.license_id, s.license_url, s.retrieved_at
                   FROM reference_concepts c JOIN reference_source_records s
                   USING (source_id, source_record_key) """
                + where
                + " ORDER BY c.scheme_id, c.code, s.source_id LIMIT %s OFFSET %s",
                [*params, limit, offset],
            ).fetchall()
        items = tuple(_concept_row(row) for row in rows)
        return _page(items, total, limit, offset)

    def vehicle_model(self, model_id: str) -> dict | None:
        """Read one model and merge its source-backed names and relations."""
        rows = self._model_rows([model_id])
        return rows[0] if rows else None

    def vehicle_model_variants_page(
        self, model_id: str, *, limit: int, offset: int
    ) -> QueryPage[dict]:
        """List model records with an explicit variant-of relation."""
        variant_query = """SELECT r.subject_id
                           FROM reference_entity_relations r
                           JOIN reference_entities e USING (source_id, source_record_key)
                           WHERE r.predicate_iri = %s AND r.target_id = %s
                             AND e.entity_kind = 'vehicle_model'
                           UNION
                           SELECT a.subject_id
                           FROM reference_assertions a
                           JOIN reference_entities e ON e.entity_id = a.subject_id
                           WHERE a.predicate_iri = %s AND a.object_kind = 'entity'
                             AND a.object_id = %s AND e.entity_kind = 'vehicle_model'"""
        params = (VEHICLE_VARIANT_OF, model_id, VEHICLE_VARIANT_OF, model_id)
        with self.database.connection() as connection:
            total = connection.execute(
                f"SELECT count(*) FROM ({variant_query}) AS variants",
                params,
            ).fetchone()[0]
            ids = connection.execute(
                f"SELECT subject_id FROM ({variant_query}) AS variants "
                "ORDER BY subject_id LIMIT %s OFFSET %s",
                (*params, limit, offset),
            ).fetchall()
        items = tuple(self._model_rows([row[0] for row in ids]))
        return _page(items, total, limit, offset)

    def vehicle_reference_specifications_page(
        self, entity_id: str, *, limit: int, offset: int
    ) -> QueryPage[dict]:
        """Read source assertions on a reference entity and linked specification nodes."""
        with self.database.connection() as connection:
            linked = connection.execute(
                """SELECT object_id FROM reference_assertions
                   WHERE subject_id = %s AND predicate_iri = %s AND object_kind = 'entity'
                   UNION
                   SELECT target_id FROM reference_entity_relations
                   WHERE subject_id = %s AND predicate_iri = %s""",
                (entity_id, VEHICLE_HAS_SPECIFICATION, entity_id, VEHICLE_HAS_SPECIFICATION),
            ).fetchall()
            subjects = [entity_id, *(row[0] for row in linked)]
            where = "subject_id = ANY(%s) AND predicate_iri <> %s"
            total = connection.execute(
                f"SELECT count(*) FROM reference_assertions WHERE {where}",
                (subjects, VEHICLE_HAS_SPECIFICATION),
            ).fetchone()[0]
            rows = connection.execute(
                f"""SELECT a.source_id, a.source_record_key, a.subject_id,
                           a.predicate_iri, a.object_kind, a.object_id, a.literal_value,
                           a.datatype_iri, a.language, a.unit_iri, a.valid_from,
                           a.valid_until, a.evidence_locator, a.evidence_text, a.qualifiers,
                           s.source_version, s.license_id, s.license_url, s.retrieved_at
                    FROM reference_assertions a JOIN reference_source_records s
                    USING (source_id, source_record_key) WHERE {where}
                    ORDER BY a.subject_id, a.predicate_iri, a.source_id
                    LIMIT %s OFFSET %s""",
                (subjects, VEHICLE_HAS_SPECIFICATION, limit, offset),
            ).fetchall()
        return _page(tuple(_assertion_row(row) for row in rows), total, limit, offset)

    def vehicle_model_specifications_page(
        self, model_id: str, *, limit: int, offset: int
    ) -> QueryPage[dict]:
        """Backward-compatible model specification lookup."""
        return self.vehicle_reference_specifications_page(model_id, limit=limit, offset=offset)

    def vehicle_identifier(self, scheme_id: str, code: str) -> dict:
        """Return exact scheme-scoped concept and entity matches."""
        concepts = self._concept_page(
            "WHERE c.scheme_id = %s AND c.code = %s", [scheme_id, code], 100, 0
        ).items
        with self.database.connection() as connection:
            entity_ids = connection.execute(
                """SELECT DISTINCT entity_id FROM reference_entity_identifiers
                   WHERE scheme_id = %s AND identifier = %s ORDER BY entity_id LIMIT 100""",
                (scheme_id, code),
            ).fetchall()
            concept_ids = [concept["concept_id"] for concept in concepts]
            crosswalk_ids = (
                connection.execute(
                    """SELECT DISTINCT subject_id FROM reference_assertions
                       WHERE predicate_iri = %s AND object_id = ANY(%s)
                       ORDER BY subject_id LIMIT 100""",
                    (VEHICLE_SOURCE_IDENTIFIER, concept_ids),
                ).fetchall()
                if concept_ids
                else []
            )
        return {
            "scheme_id": scheme_id,
            "code": code,
            "concepts": list(concepts),
            "entities": self._entity_rows([row[0] for row in entity_ids]),
            "crosswalks": self._crosswalk_rows([row[0] for row in crosswalk_ids]),
        }

    def vehicle_model_evidence_page(
        self, model_id: str, *, limit: int, offset: int
    ) -> QueryPage[dict]:
        """Page source records, direct assertions and crosswalk candidates."""
        evidence_query = """SELECT 'entity'::text AS record_type, e.source_record_key AS sort_key,
                                  e.source_id, e.source_record_key, NULL::text AS crosswalk_id
                           FROM reference_entities e
                           WHERE e.entity_id = %s AND e.entity_kind = 'vehicle_model'
                           UNION ALL
                           SELECT 'assertion', a.source_record_key, a.source_id,
                                  a.source_record_key, NULL::text
                           FROM reference_assertions a WHERE a.subject_id = %s
                           UNION
                           SELECT 'crosswalk', a.subject_id, NULL::text, NULL::text,
                                  a.subject_id
                           FROM reference_assertions a
                           WHERE a.predicate_iri = %s AND a.object_id = %s"""
        params = (model_id, model_id, VEHICLE_TARGET_ENTITY, model_id)
        with self.database.connection() as connection:
            total = connection.execute(
                f"SELECT count(*) FROM ({evidence_query}) AS evidence", params
            ).fetchone()[0]
            page_rows = connection.execute(
                f"""SELECT record_type, sort_key, source_id, source_record_key, crosswalk_id
                    FROM ({evidence_query}) AS evidence
                    ORDER BY record_type, sort_key, source_id NULLS FIRST,
                             source_record_key NULLS FIRST
                    LIMIT %s OFFSET %s""",
                (*params, limit, offset),
            ).fetchall()

        entity_keys = [(row[2], row[3]) for row in page_rows if row[0] == "entity"]
        assertion_keys = [(row[2], row[3]) for row in page_rows if row[0] == "assertion"]
        entity_records = self._entity_evidence_rows(entity_keys)
        assertion_records = self._assertion_evidence_rows(assertion_keys)
        crosswalk_records = {
            row["crosswalk_id"]: row
            for row in self._crosswalk_rows([row[4] for row in page_rows if row[0] == "crosswalk"])
        }
        evidence = []
        for record_type, _, source_id, record_key, crosswalk_id in page_rows:
            if record_type == "entity":
                record = entity_records[(source_id, record_key)]
            elif record_type == "assertion":
                record = assertion_records[(source_id, record_key)]
            else:
                record = crosswalk_records[crosswalk_id]
            evidence.append({"record_type": record_type, "record": record})
        return _page(tuple(evidence), total, limit, offset)

    def _entity_evidence_rows(self, keys: list[tuple[str, str]]) -> dict[tuple[str, str], dict]:
        """Hydrate only the model source records selected for one evidence page."""
        rows = self._select_reference_entity_records(keys)
        return {(row[5], row[6]): _combined_entity_rows(row[0], [row]) for row in rows}

    def _select_reference_entity_records(self, keys: list[tuple[str, str]]) -> list[tuple]:
        if not keys:
            return []
        source_ids, record_keys = zip(*keys, strict=True)
        with self.database.connection() as connection:
            return connection.execute(
                """SELECT e.entity_id, e.entity_kind, e.names, e.external_ids, e.relations,
                          s.source_id, s.source_record_key, s.source_version, s.license_id,
                          s.license_url, s.retrieved_at
                   FROM reference_entities e JOIN reference_source_records s
                   USING (source_id, source_record_key)
                   WHERE (e.source_id, e.source_record_key) IN (
                       SELECT source_id, source_record_key
                       FROM unnest(%s::text[], %s::text[])
                         AS requested(source_id, source_record_key)
                   )""",
                (list(source_ids), list(record_keys)),
            ).fetchall()

    def _assertion_evidence_rows(self, keys: list[tuple[str, str]]) -> dict[tuple[str, str], dict]:
        """Hydrate only the assertion source records selected for one evidence page."""
        if not keys:
            return {}
        source_ids, record_keys = zip(*keys, strict=True)
        with self.database.connection() as connection:
            rows = connection.execute(
                """SELECT a.source_id, a.source_record_key, a.subject_id, a.predicate_iri,
                          a.object_kind, a.object_id, a.literal_value, a.datatype_iri,
                          a.language, a.unit_iri, a.valid_from, a.valid_until,
                          a.evidence_locator, a.evidence_text, a.qualifiers,
                          s.source_version, s.license_id, s.license_url, s.retrieved_at
                   FROM reference_assertions a JOIN reference_source_records s
                   USING (source_id, source_record_key)
                   WHERE (a.source_id, a.source_record_key) IN (
                       SELECT source_id, source_record_key
                       FROM unnest(%s::text[], %s::text[])
                         AS requested(source_id, source_record_key)
                   )""",
                (list(source_ids), list(record_keys)),
            ).fetchall()
        return {(row[0], row[1]): _assertion_row(row) for row in rows}

    def vehicle_crosswalks_page(
        self, *, status: str | None, limit: int, offset: int
    ) -> QueryPage[dict]:
        """Page crosswalk records, optionally filtered by exact review status."""
        predicate = "predicate_iri = %s AND object_id = %s"
        params: list[object] = [RDF_TYPE, VEHICLE_CROSSWALK]
        if status is not None:
            # Snapshot preflight requires matchStatus assertions to belong to a
            # typed crosswalk, so this selective index can serve the whole query.
            predicate = "predicate_iri = %s AND literal_value = %s"
            params = [VEHICLE_MATCH_STATUS, status]
        with self.database.connection() as connection:
            total = connection.execute(
                f"""SELECT count(*) FROM (
                        SELECT subject_id FROM reference_assertions
                        WHERE {predicate}
                        GROUP BY subject_id
                    ) AS crosswalk_subjects""",
                params,
            ).fetchone()[0]
            ids = connection.execute(
                f"""SELECT DISTINCT subject_id FROM reference_assertions
                    WHERE {predicate}
                    ORDER BY subject_id LIMIT %s OFFSET %s""",
                [*params, limit, offset],
            ).fetchall()
        items = tuple(self._crosswalk_rows([row[0] for row in ids]))
        return _page(items, total, limit, offset)

    def _model_rows(self, model_ids: list[str]) -> list[dict]:
        """Read and combine indexed model rows for a bounded set of IDs."""
        return [
            entity
            for entity in self._entity_rows(model_ids)
            if entity["entity_kind"] == "vehicle_model"
        ]

    def _entity_rows(self, entity_ids: list[str]) -> list[dict]:
        """Read all indexed reference entity kinds for exact entity IDs."""
        if not entity_ids:
            return []
        with self.database.connection() as connection:
            rows = connection.execute(
                """SELECT e.entity_id, e.entity_kind, e.names, e.external_ids, e.relations,
                          s.source_id, s.source_record_key, s.source_version, s.license_id,
                          s.license_url, s.retrieved_at
                   FROM reference_entities e JOIN reference_source_records s
                   USING (source_id, source_record_key)
                   WHERE e.entity_id = ANY(%s)
                   ORDER BY e.entity_id, s.source_id, s.source_record_key""",
                (entity_ids,),
            ).fetchall()
        groups: dict[str, list[tuple]] = defaultdict(list)
        for row in rows:
            groups[row[0]].append(row)
        return [
            _combined_entity_rows(entity_id, group) for entity_id, group in sorted(groups.items())
        ]

    def _crosswalk_rows(self, crosswalk_ids: list[str]) -> list[dict]:
        if not crosswalk_ids:
            return []
        with self.database.connection() as connection:
            rows = connection.execute(
                """SELECT a.subject_id, a.predicate_iri, a.object_kind, a.object_id,
                          a.literal_value, a.qualifiers, a.source_id, a.source_record_key,
                          a.evidence_locator, a.evidence_text, s.source_version, s.license_id,
                          s.license_url, s.retrieved_at
                   FROM reference_assertions a JOIN reference_source_records s
                   USING (source_id, source_record_key)
                   WHERE a.subject_id = ANY(%s)
                   ORDER BY a.subject_id, a.predicate_iri, a.source_id""",
                (crosswalk_ids,),
            ).fetchall()
        groups: dict[str, list[tuple]] = defaultdict(list)
        for row in rows:
            groups[row[0]].append(row)
        return [_crosswalk_row(subject, records) for subject, records in sorted(groups.items())]


def _record_type(record: object) -> str:
    match record.__class__.__name__:
        case "ReferenceConcept":
            return "concept"
        case "ReferenceEntity":
            return "entity"
        case "ReferenceAssertion":
            return "assertion"
        case _:
            raise TypeError(f"unsupported reference record {type(record).__name__}")


def _record_fingerprint(record: object) -> str:
    """Hash semantic record content separately from snapshot freshness metadata."""
    payload = asdict(record)
    for metadata_key in (
        "source_record_key",
        "source_version",
        "license_id",
        "license_url",
        "retrieved_at",
    ):
        payload.pop(metadata_key, None)
    canonical = json.dumps(
        {"record_type": _record_type(record), "content": payload},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _optional_filter(*fields: tuple[str, str | None]) -> tuple[str, list[str]]:
    clauses = []
    params = []
    for field, value in fields:
        if value is not None:
            clauses.append(f"{field} = %s")
            params.append(value)
    return (f"WHERE {' AND '.join(clauses)}" if clauses else ""), params


def _page(items: tuple[dict, ...], total: int, limit: int, offset: int) -> QueryPage[dict]:
    return QueryPage(
        items=items,
        total=total,
        limit=limit,
        offset=offset,
        has_more=offset + len(items) < total,
    )


def _source_row(row: tuple) -> dict:
    return {
        "source_id": row[0],
        "source_record_key": row[1],
        "source_version": row[2],
        "license_id": row[3],
        "license_url": row[4],
        "retrieved_at": row[5],
    }


def _concept_row(row: tuple) -> dict:
    return {
        "concept_id": row[0],
        "scheme_id": row[1],
        "code": row[2],
        "labels": row[3],
        "broader_ids": row[4],
        "source_id": row[5],
        "source_record_key": row[6],
        "source_version": row[7],
        "license_id": row[8],
        "license_url": row[9],
        "retrieved_at": row[10],
    }


def _assertion_row(row: tuple) -> dict:
    return {
        "source_record_key": row[1],
        "subject": row[2],
        "predicate_iri": row[3],
        "object": {
            "kind": row[4],
            "value": row[5] if row[4] == "entity" else row[6],
            "datatype_iri": row[7],
            "language": row[8],
            "unit_iri": row[9],
        },
        "valid_from": row[10],
        "valid_until": row[11],
        "evidence_locator": row[12],
        "evidence_text": row[13],
        "qualifiers": row[14],
        "source_id": row[0],
        "source_version": row[15],
        "license_id": row[16],
        "license_url": row[17],
        "retrieved_at": row[18],
    }


def _combined_entity_rows(entity_id: str, rows: list[tuple]) -> dict:
    names = sorted({(name["language"], name["value"]) for row in rows for name in row[2]})
    identifiers = sorted(
        {
            (identifier["scheme_id"], identifier["identifier"])
            for row in rows
            for identifier in row[3]
        }
    )
    relations = sorted(
        {(relation["predicate_iri"], relation["target_id"]) for row in rows for relation in row[4]}
    )
    kinds = {row[1] for row in rows}
    return {
        "entity_id": entity_id,
        "entity_kind": next(iter(kinds)) if len(kinds) == 1 else "ambiguous",
        "names": [{"language": language, "value": value} for language, value in names],
        "external_ids": [
            {"scheme_id": scheme, "identifier": identifier} for scheme, identifier in identifiers
        ],
        "relations": [
            {"predicate_iri": predicate, "target_id": target} for predicate, target in relations
        ],
        "source_records": [_source_row(row[5:11]) for row in rows],
    }


def _crosswalk_row(subject: str, rows: list[tuple]) -> dict:
    properties = {
        VEHICLE_SOURCE_IDENTIFIER: "source_identifier",
        VEHICLE_TARGET_ENTITY: "target_entity",
        VEHICLE_MATCH_STATUS: "match_status",
        VEHICLE_MAPPING_BASIS: "mapping_basis",
        VEHICLE_FROM_SOURCE: "from_source",
        VEHICLE_TO_SOURCE: "to_source",
    }
    result = {"crosswalk_id": subject, "assertions": []}
    for row in rows:
        field = properties.get(row[1])
        if field is not None:
            result[field] = row[3] if row[2] == "entity" else row[4]
            if row[5]:
                result["review"] = row[5]
        result["assertions"].append(
            {
                "source_id": row[6],
                "source_record_key": row[7],
                "predicate_iri": row[1],
                "object_id": row[3],
                "literal_value": row[4],
                "qualifiers": row[5],
                "evidence_locator": row[8],
                "evidence_text": row[9],
                "source_version": row[10],
                "license_id": row[11],
                "license_url": row[12],
                "retrieved_at": row[13],
            }
        )
    return result
