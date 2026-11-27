"""Indexed in-process read adapter for normalized vehicle reference snapshots."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import asdict
from typing import Any
from urllib.parse import quote

from foundry.provenance import normalize_source_id
from foundry.query_service import QueryPage
from foundry.reference import ReferenceSnapshot
from foundry.reference_contracts import (
    ReferenceAssertion,
    ReferenceConcept,
    ReferenceEntity,
)
from foundry.reference_resolution import (
    RDF_TYPE,
    VEHICLE_CROSSWALK,
    VEHICLE_FROM_SOURCE,
    VEHICLE_MAPPING_BASIS,
    VEHICLE_MATCH_STATUS,
    VEHICLE_NS,
    VEHICLE_SOURCE_IDENTIFIER,
    VEHICLE_TARGET_ENTITY,
    VEHICLE_TO_SOURCE,
    WIKIDATA_ENTITY_BASE,
    reference_entity_iri,
)

WIKIDATA_SOURCE_ID = normalize_source_id("wikidata")
VEHICLE_VARIANT_OF = f"{VEHICLE_NS}variantOf"
VEHICLE_HAS_SPECIFICATION = f"{VEHICLE_NS}hasSpecification"


class MemoryReferenceReadModel:
    """Replaceable source snapshots with deterministic indexed lookup behavior.

    This adapter serves local development and offline tests. Production API
    requests can use the PostgreSQL adapter over the same QueryService contract.
    """

    def __init__(self, snapshots: Iterable[ReferenceSnapshot] = ()) -> None:
        """Initialize the current source-scoped read projection."""
        self._snapshots_by_source: dict[str, ReferenceSnapshot] = {}
        for snapshot in snapshots:
            self._snapshots_by_source[snapshot.info.source_id] = snapshot
        self._rebuild_indexes()

    @contextmanager
    def query_timeout(self, timeout_ms: int) -> Iterator[None]:
        """Match the read-adapter contract; in-memory lookups are synchronous."""
        del timeout_ms
        yield None

    def replace_snapshot(self, snapshot: ReferenceSnapshot) -> None:
        """Atomically expose one verified latest snapshot for its source."""
        self._snapshots_by_source[snapshot.info.source_id] = snapshot
        self._rebuild_indexes()

    def _rebuild_indexes(self) -> None:
        """Build immutable query indexes once per snapshot replacement."""
        snapshots = tuple(
            self._snapshots_by_source[key] for key in sorted(self._snapshots_by_source)
        )
        concepts = [concept for snapshot in snapshots for concept in snapshot.concepts]
        concepts.sort(key=lambda row: (row.scheme_id, row.code, row.source_id))
        concepts_by_scheme: dict[str, list[ReferenceConcept]] = defaultdict(list)
        concepts_by_code: dict[str, list[ReferenceConcept]] = defaultdict(list)
        concepts_by_scheme_code: dict[tuple[str, str], list[ReferenceConcept]] = defaultdict(list)
        for concept in concepts:
            concepts_by_scheme[concept.scheme_id].append(concept)
            concepts_by_code[concept.code].append(concept)
            concepts_by_scheme_code[(concept.scheme_id, concept.code)].append(concept)

        entities_by_id: dict[str, list[ReferenceEntity]] = defaultdict(list)
        models_by_id: dict[str, list[ReferenceEntity]] = defaultdict(list)
        entities_by_identifier: dict[tuple[str, str], list[ReferenceEntity]] = defaultdict(list)
        variant_ids_by_target: dict[str, set[str]] = defaultdict(set)
        assertions_by_subject: dict[str, list[ReferenceAssertion]] = defaultdict(list)
        assertions = [assertion for snapshot in snapshots for assertion in snapshot.assertions]

        for snapshot in snapshots:
            for entity in snapshot.entities:
                entity_id = reference_entity_iri(entity)
                entities_by_id[entity_id].append(entity)
                if entity.entity_kind == "vehicle_model":
                    models_by_id[entity_id].append(entity)
                    for relation in entity.relations:
                        if relation.predicate_iri == VEHICLE_VARIANT_OF:
                            variant_ids_by_target[
                                _relation_target_iri(entity, relation.target_id)
                            ].add(entity_id)
                for identifier in entity.external_ids:
                    entities_by_identifier[(identifier.scheme_id, identifier.identifier)].append(
                        entity
                    )

        for assertion in assertions:
            assertions_by_subject[assertion.subject].append(assertion)
            if (
                assertion.predicate == VEHICLE_VARIANT_OF
                and assertion.object_kind == "entity"
                and assertion.object_id
            ):
                variant_ids_by_target[assertion.object_id].add(assertion.subject)

        crosswalks = sorted(
            self._build_crosswalks(assertions),
            key=lambda row: (row.get("match_status", ""), row["crosswalk_id"]),
        )
        crosswalks_by_source: dict[str, list[dict]] = defaultdict(list)
        crosswalks_by_target: dict[str, list[dict]] = defaultdict(list)
        crosswalks_by_status: dict[str, list[dict]] = defaultdict(list)
        for crosswalk in crosswalks:
            source_identifier = crosswalk.get("source_identifier")
            target_entity = crosswalk.get("target_entity")
            status = crosswalk.get("match_status")
            if isinstance(source_identifier, str):
                crosswalks_by_source[source_identifier].append(crosswalk)
            if isinstance(target_entity, str):
                crosswalks_by_target[target_entity].append(crosswalk)
            if isinstance(status, str):
                crosswalks_by_status[status].append(crosswalk)

        self._concepts = tuple(concepts)
        self._concepts_by_scheme = concepts_by_scheme
        self._concepts_by_code = concepts_by_code
        self._concepts_by_scheme_code = concepts_by_scheme_code
        self._entities_by_id_index = entities_by_id
        self._models_by_id_index = models_by_id
        self._entities_by_identifier = entities_by_identifier
        self._variant_ids_by_target = variant_ids_by_target
        self._assertions_by_subject = assertions_by_subject
        self._crosswalk_rows = crosswalks
        self._crosswalks_by_source = crosswalks_by_source
        self._crosswalks_by_target = crosswalks_by_target
        self._crosswalks_by_status = crosswalks_by_status

    def vehicle_types_page(
        self, *, scheme_id: str | None, code: str | None, limit: int, offset: int
    ) -> QueryPage[dict]:
        """Filter taxonomy concepts by exact scheme and code."""
        if scheme_id is not None and code is not None:
            matches = self._concepts_by_scheme_code.get((scheme_id, code), ())
        elif scheme_id is not None:
            matches = self._concepts_by_scheme.get(scheme_id, ())
        elif code is not None:
            matches = self._concepts_by_code.get(code, ())
        else:
            matches = self._concepts
        return _page(matches, limit, offset, render=_concept_payload)

    def vehicle_model(self, model_id: str) -> dict | None:
        """Find one model and merge its source-backed names and relations."""
        models = self._models_by_id_index.get(model_id, ())
        if not models:
            return None
        return _combine_models(model_id, models)

    def vehicle_model_variants_page(
        self, model_id: str, *, limit: int, offset: int
    ) -> QueryPage[dict]:
        """Find models linked by an explicit vehicle variant predicate."""
        variant_ids = tuple(
            entity_id
            for entity_id in sorted(self._variant_ids_by_target.get(model_id, set()))
            if entity_id in self._models_by_id_index
        )
        return _page(
            variant_ids,
            limit,
            offset,
            render=lambda entity_id: _combine_models(
                entity_id, self._models_by_id_index[entity_id]
            ),
        )

    def vehicle_reference_specifications_page(
        self, entity_id: str, *, limit: int, offset: int
    ) -> QueryPage[dict]:
        """Return assertions attached to a reference entity or its specification nodes."""
        linked_subjects = {entity_id}
        for entity in self._entities_by_id_index.get(entity_id, ()):
            for relation in entity.relations:
                target_id = _relation_target_iri(entity, relation.target_id)
                if relation.predicate_iri == VEHICLE_HAS_SPECIFICATION:
                    linked_subjects.add(target_id)
        for assertion in self._assertions_by_subject.get(entity_id, ()):
            if (
                assertion.predicate == VEHICLE_HAS_SPECIFICATION
                and assertion.object_kind == "entity"
                and assertion.object_id
            ):
                linked_subjects.add(assertion.object_id)
        matching_assertions = []
        for subject in linked_subjects:
            matching_assertions.extend(
                assertion
                for assertion in self._assertions_by_subject.get(subject, ())
                if assertion.predicate != VEHICLE_HAS_SPECIFICATION
            )
        matching_assertions.sort(
            key=lambda row: (row.subject, row.predicate, row.source_id, row.source_record_key)
        )
        return _page(matching_assertions, limit, offset, render=_assertion_payload)

    def vehicle_model_specifications_page(
        self, model_id: str, *, limit: int, offset: int
    ) -> QueryPage[dict]:
        """Backward-compatible model specification lookup."""
        return self.vehicle_reference_specifications_page(model_id, limit=limit, offset=offset)

    def vehicle_identifier(self, scheme_id: str, code: str) -> dict:
        """Return exact concept, entity and related crosswalk records."""
        concepts = [
            _concept_payload(concept)
            for concept in self._concepts_by_scheme_code.get((scheme_id, code), ())
        ]
        entities = [
            _entity_payload(entity)
            for entity in self._entities_by_identifier.get((scheme_id, code), ())
        ]
        concepts.sort(key=lambda row: (row["source_id"], row["source_record_key"]))
        entities.sort(key=lambda row: (row["entity_id"], row["source_id"]))
        concept_ids = {concept["concept_id"] for concept in concepts}
        crosswalks = [
            crosswalk
            for concept_id in sorted(concept_ids)
            for crosswalk in self._crosswalks_by_source.get(concept_id, ())
        ]
        return {
            "scheme_id": scheme_id,
            "code": code,
            "concepts": concepts,
            "entities": entities,
            "crosswalks": crosswalks,
        }

    def vehicle_model_evidence_page(
        self, model_id: str, *, limit: int, offset: int
    ) -> QueryPage[dict]:
        """Return entity, assertion and candidate-crosswalk provenance."""
        evidence: list[tuple[str, str, object]] = []
        for model in self._models_by_id_index.get(model_id, ()):
            evidence.append(("entity", model.source_record_key, model))
        for assertion in self._assertions_by_subject.get(model_id, ()):
            evidence.append(("assertion", assertion.source_record_key, assertion))
        for crosswalk in self._crosswalks_by_target.get(model_id, ()):
            evidence.append(("crosswalk", "", crosswalk))
        evidence.sort(key=lambda item: (item[0], item[1]))

        def render_evidence(item: tuple[str, str, object]) -> dict:
            record_type, _key, record = item
            if record_type == "entity":
                payload = _entity_payload(record)
            elif record_type == "assertion":
                payload = _assertion_payload(record)
            else:
                payload = record
            return {"record_type": record_type, "record": payload}

        return _page(evidence, limit, offset, render=render_evidence)

    def vehicle_crosswalks_page(
        self, *, status: str | None, limit: int, offset: int
    ) -> QueryPage[dict]:
        """List crosswalk groups with an optional exact status filter."""
        crosswalks = (
            self._crosswalk_rows if status is None else self._crosswalks_by_status.get(status, ())
        )
        return _page(crosswalks, limit, offset)

    @staticmethod
    def _build_crosswalks(assertions: Iterable[ReferenceAssertion]) -> tuple[dict, ...]:
        """Group crosswalk assertions once when a snapshot is replaced."""
        groups: dict[str, list[ReferenceAssertion]] = defaultdict(list)
        for assertion in assertions:
            groups[assertion.subject].append(assertion)
        results = []
        for subject, assertions in sorted(groups.items()):
            predicates = {assertion.predicate for assertion in assertions}
            if RDF_TYPE not in predicates:
                continue
            if not any(
                assertion.predicate == RDF_TYPE and assertion.object_id == VEHICLE_CROSSWALK
                for assertion in assertions
            ):
                continue
            row: dict[str, Any] = {"crosswalk_id": subject, "assertions": []}
            property_names = {
                VEHICLE_SOURCE_IDENTIFIER: "source_identifier",
                VEHICLE_TARGET_ENTITY: "target_entity",
                VEHICLE_MATCH_STATUS: "match_status",
                VEHICLE_MAPPING_BASIS: "mapping_basis",
                VEHICLE_FROM_SOURCE: "from_source",
                VEHICLE_TO_SOURCE: "to_source",
            }
            for assertion in assertions:
                key = property_names.get(assertion.predicate)
                if key:
                    row[key] = (
                        assertion.object_id
                        if assertion.object_kind == "entity"
                        else assertion.literal_value
                    )
                    if assertion.qualifiers:
                        row["review"] = [asdict(value) for value in assertion.qualifiers]
                row["assertions"].append(_assertion_payload(assertion))
            results.append(row)
        return tuple(results)


def _concept_payload(concept: ReferenceConcept) -> dict:
    return {
        "concept_id": concept.concept_id,
        "scheme_id": concept.scheme_id,
        "code": concept.code,
        "labels": [asdict(label) for label in concept.labels],
        "broader_ids": list(concept.broader_ids),
        **_source_payload(concept),
    }


def _entity_payload(entity: ReferenceEntity) -> dict:
    return {
        "entity_id": reference_entity_iri(entity),
        "entity_kind": entity.entity_kind,
        "names": [asdict(label) for label in entity.names],
        "external_ids": [asdict(identifier) for identifier in entity.external_ids],
        "relations": [
            {
                "predicate_iri": relation.predicate_iri,
                "target_id": _relation_target_iri(entity, relation.target_id),
            }
            for relation in entity.relations
        ],
        **_source_payload(entity),
    }


def _combine_models(model_id: str, models: Iterable[ReferenceEntity]) -> dict:
    rows = tuple(models)
    names = sorted({(label.language, label.value) for model in rows for label in model.names})
    identifiers = sorted(
        {
            (identifier.scheme_id, identifier.identifier)
            for model in rows
            for identifier in model.external_ids
        }
    )
    relations = sorted(
        {
            (
                relation.predicate_iri,
                _relation_target_iri(model, relation.target_id),
            )
            for model in rows
            for relation in model.relations
        }
    )
    return {
        "entity_id": model_id,
        "entity_kind": "vehicle_model",
        "names": [{"language": language, "value": value} for language, value in names],
        "external_ids": [
            {"scheme_id": scheme, "identifier": value} for scheme, value in identifiers
        ],
        "relations": [
            {"predicate_iri": predicate, "target_id": target} for predicate, target in relations
        ],
        "source_records": [_source_payload(model) for model in rows],
    }


def _assertion_payload(assertion: ReferenceAssertion) -> dict:
    value = assertion.object_id if assertion.object_kind == "entity" else assertion.literal_value
    return {
        "source_record_key": assertion.source_record_key,
        "subject": assertion.subject,
        "predicate_iri": assertion.predicate,
        "object": {
            "kind": assertion.object_kind,
            "value": value,
            "datatype_iri": assertion.datatype_iri,
            "language": assertion.language,
            "unit_iri": assertion.unit_iri,
        },
        "valid_from": assertion.valid_from,
        "valid_until": assertion.valid_until,
        "evidence_locator": assertion.evidence_locator,
        "evidence_text": assertion.evidence_text,
        "qualifiers": [asdict(qualifier) for qualifier in assertion.qualifiers],
        **_source_payload(assertion),
    }


def _source_payload(record: ReferenceConcept | ReferenceEntity | ReferenceAssertion) -> dict:
    return {
        "source_id": record.source_id,
        "source_record_key": record.source_record_key,
        "source_version": record.source_version,
        "license_id": record.license_id,
        "license_url": record.license_url,
        "retrieved_at": record.retrieved_at,
    }


def _relation_target_iri(entity: ReferenceEntity, target_id: str) -> str:
    if entity.source_id == WIKIDATA_SOURCE_ID and target_id.startswith("Q"):
        return f"{WIKIDATA_ENTITY_BASE}{quote(target_id, safe='')}"
    return target_id


def _page[T](
    items: Sequence[T],
    limit: int,
    offset: int,
    *,
    render: Callable[[T], dict] | None = None,
) -> QueryPage[dict]:
    selected = items[offset : offset + limit]
    page_items = tuple(render(item) if render is not None else item for item in selected)
    return QueryPage(
        items=page_items,
        total=len(items),
        limit=limit,
        offset=offset,
        has_more=offset + len(page_items) < len(items),
    )
