"""Indexed in-process read adapter for normalized vehicle reference snapshots."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Iterator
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
            self.replace_snapshot(snapshot)

    @contextmanager
    def query_timeout(self, timeout_ms: int) -> Iterator[None]:
        """Match the read-adapter contract; in-memory lookups are synchronous."""
        del timeout_ms
        yield None

    def replace_snapshot(self, snapshot: ReferenceSnapshot) -> None:
        """Atomically expose one verified latest snapshot for its source."""
        self._snapshots_by_source[snapshot.info.source_id] = snapshot

    def vehicle_types_page(
        self, *, scheme_id: str | None, code: str | None, limit: int, offset: int
    ) -> QueryPage[dict]:
        """Filter taxonomy concepts by exact scheme and code."""
        concepts = [
            _concept_payload(concept)
            for snapshot in self._current_snapshots()
            for concept in snapshot.concepts
            if (scheme_id is None or concept.scheme_id == scheme_id)
            and (code is None or concept.code == code)
        ]
        concepts.sort(key=lambda row: (row["scheme_id"], row["code"], row["source_id"]))
        return _page(concepts, limit, offset)

    def vehicle_model(self, model_id: str) -> dict | None:
        """Find one model and merge its source-backed names and relations."""
        models = self._models_by_id().get(model_id, ())
        if not models:
            return None
        return _combine_models(model_id, models)

    def vehicle_model_variants_page(
        self, model_id: str, *, limit: int, offset: int
    ) -> QueryPage[dict]:
        """Find models linked by an explicit vehicle variant predicate."""
        models = self._all_models()
        variant_ids: set[str] = set()
        models_by_id = self._models_by_id()
        for model in models:
            for relation in model.relations:
                target_id = _relation_target_iri(model, relation.target_id)
                if relation.predicate_iri == VEHICLE_VARIANT_OF and target_id == model_id:
                    variant_ids.add(reference_entity_iri(model))
        for assertion in self._all_assertions():
            if (
                assertion.predicate == VEHICLE_VARIANT_OF
                and assertion.object_kind == "entity"
                and assertion.object_id == model_id
            ):
                variant_ids.add(assertion.subject)
        variants = [
            _combine_models(entity_id, models_by_id[entity_id])
            for entity_id in sorted(variant_ids)
            if entity_id in models_by_id
        ]
        return _page(variants, limit, offset)

    def vehicle_reference_specifications_page(
        self, entity_id: str, *, limit: int, offset: int
    ) -> QueryPage[dict]:
        """Return assertions attached to a reference entity or its specification nodes."""
        linked_subjects = {entity_id}
        for entity in self._all_entities_by_id().get(entity_id, ()):
            for relation in entity.relations:
                target_id = _relation_target_iri(entity, relation.target_id)
                if relation.predicate_iri == VEHICLE_HAS_SPECIFICATION:
                    linked_subjects.add(target_id)
        for assertion in self._all_assertions():
            if (
                assertion.subject == entity_id
                and assertion.predicate == VEHICLE_HAS_SPECIFICATION
                and assertion.object_kind == "entity"
                and assertion.object_id
            ):
                linked_subjects.add(assertion.object_id)
        assertions = [
            _assertion_payload(assertion)
            for assertion in self._all_assertions()
            if assertion.subject in linked_subjects
            and assertion.predicate != VEHICLE_HAS_SPECIFICATION
        ]
        assertions.sort(key=lambda row: (row["subject"], row["predicate_iri"], row["source_id"]))
        return _page(assertions, limit, offset)

    def vehicle_model_specifications_page(
        self, model_id: str, *, limit: int, offset: int
    ) -> QueryPage[dict]:
        """Backward-compatible model specification lookup."""
        return self.vehicle_reference_specifications_page(model_id, limit=limit, offset=offset)

    def vehicle_identifier(self, scheme_id: str, code: str) -> dict:
        """Return exact concept, entity and related crosswalk records."""
        concepts = [
            _concept_payload(concept)
            for snapshot in self._current_snapshots()
            for concept in snapshot.concepts
            if concept.scheme_id == scheme_id and concept.code == code
        ]
        entities = [
            _entity_payload(entity)
            for entity in self._all_entities()
            if any(
                identifier.scheme_id == scheme_id and identifier.identifier == code
                for identifier in entity.external_ids
            )
        ]
        concepts.sort(key=lambda row: (row["source_id"], row["source_record_key"]))
        entities.sort(key=lambda row: (row["entity_id"], row["source_id"]))
        concept_ids = {concept["concept_id"] for concept in concepts}
        crosswalks = [
            crosswalk
            for crosswalk in self._crosswalks()
            if crosswalk.get("source_identifier") in concept_ids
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
        evidence: list[dict] = []
        for model in self._models_by_id().get(model_id, ()):
            evidence.append({"record_type": "entity", "record": _entity_payload(model)})
        for assertion in self._all_assertions():
            if assertion.subject == model_id:
                evidence.append(
                    {"record_type": "assertion", "record": _assertion_payload(assertion)}
                )
        for crosswalk in self._crosswalks():
            if crosswalk.get("target_entity") == model_id:
                evidence.append({"record_type": "crosswalk", "record": crosswalk})
        evidence.sort(
            key=lambda item: (
                item["record_type"],
                item["record"].get("source_record_key", item["record"].get("subject", "")),
            )
        )
        return _page(evidence, limit, offset)

    def vehicle_crosswalks_page(
        self, *, status: str | None, limit: int, offset: int
    ) -> QueryPage[dict]:
        """List crosswalk groups with an optional exact status filter."""
        crosswalks = [
            crosswalk
            for crosswalk in self._crosswalks()
            if status is None or crosswalk.get("match_status") == status
        ]
        crosswalks.sort(key=lambda row: (row.get("match_status", ""), row["crosswalk_id"]))
        return _page(crosswalks, limit, offset)

    def _current_snapshots(self) -> tuple[ReferenceSnapshot, ...]:
        return tuple(self._snapshots_by_source[key] for key in sorted(self._snapshots_by_source))

    def _all_entities(self) -> tuple[ReferenceEntity, ...]:
        return tuple(
            entity for snapshot in self._current_snapshots() for entity in snapshot.entities
        )

    def _all_models(self) -> tuple[ReferenceEntity, ...]:
        return tuple(
            entity for entity in self._all_entities() if entity.entity_kind == "vehicle_model"
        )

    def _all_assertions(self) -> tuple[ReferenceAssertion, ...]:
        return tuple(
            assertion for snapshot in self._current_snapshots() for assertion in snapshot.assertions
        )

    def _all_entities_by_id(self) -> dict[str, list[ReferenceEntity]]:
        result: dict[str, list[ReferenceEntity]] = defaultdict(list)
        for entity in self._all_entities():
            result[reference_entity_iri(entity)].append(entity)
        return result

    def _models_by_id(self) -> dict[str, list[ReferenceEntity]]:
        result: dict[str, list[ReferenceEntity]] = defaultdict(list)
        for model in self._all_models():
            result[reference_entity_iri(model)].append(model)
        return result

    def _crosswalks(self) -> tuple[dict, ...]:
        groups: dict[str, list[ReferenceAssertion]] = defaultdict(list)
        for assertion in self._all_assertions():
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


def _page(items: list[dict], limit: int, offset: int) -> QueryPage[dict]:
    page_items = tuple(items[offset : offset + limit])
    return QueryPage(
        items=page_items,
        total=len(items),
        limit=limit,
        offset=offset,
        has_more=offset + len(page_items) < len(items),
    )
