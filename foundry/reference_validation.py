"""Pre-publication checks for normalized vehicle reference snapshots."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable

from foundry.provenance import normalize_source_id
from foundry.reference import ReferenceSnapshot
from foundry.reference_contracts import ReferenceAssertion, ReferenceConcept, ReferenceEntity
from foundry.reference_resolution import (
    RDF_TYPE,
    REFERENCE_RESOLUTION_SOURCE_ID,
    VEHICLE_CROSSWALK,
    VEHICLE_FROM_SOURCE,
    VEHICLE_MAPPING_BASIS,
    VEHICLE_MATCH_STATUS,
    VEHICLE_SOURCE_IDENTIFIER,
    VEHICLE_TARGET_ENTITY,
    VEHICLE_TO_SOURCE,
    reference_entity_iri,
)

_CROSSWALK_PREDICATES = {
    RDF_TYPE,
    VEHICLE_SOURCE_IDENTIFIER,
    VEHICLE_TARGET_ENTITY,
    VEHICLE_MATCH_STATUS,
    VEHICLE_MAPPING_BASIS,
    VEHICLE_FROM_SOURCE,
    VEHICLE_TO_SOURCE,
}


class ReferenceValidationError(ValueError):
    """Raised when a source snapshot batch is unsafe to publish."""


def _snapshot_records(snapshot: ReferenceSnapshot):
    return (*snapshot.concepts, *snapshot.entities, *snapshot.assertions)


def _index_crosswalks(
    assertions: Iterable[ReferenceAssertion],
) -> dict[str, list[ReferenceAssertion]]:
    groups: dict[str, list[ReferenceAssertion]] = defaultdict(list)
    rows = tuple(assertions)
    crosswalk_ids = {
        assertion.subject
        for assertion in rows
        if assertion.predicate == RDF_TYPE and assertion.object_id == VEHICLE_CROSSWALK
    }
    for assertion in rows:
        if assertion.subject in crosswalk_ids:
            groups[assertion.subject].append(assertion)
    return groups


def validate_reference_snapshot_batch(snapshots: Iterable[ReferenceSnapshot]) -> None:
    """Validate provenance and candidate links before a projection is promoted."""
    batch = tuple(snapshots)
    errors: list[str] = []
    source_ids = [snapshot.info.source_id for snapshot in batch]
    if len(source_ids) != len(set(source_ids)):
        errors.append("snapshot batch contains more than one snapshot for a source_id")

    source_records: dict[str, ReferenceConcept | ReferenceEntity | ReferenceAssertion] = {}
    concepts_by_id: dict[str, ReferenceConcept] = {}
    models_by_id: dict[str, ReferenceEntity] = {}
    all_assertions: list[ReferenceAssertion] = []

    for snapshot in batch:
        info = snapshot.info
        actual_counts = {
            "concepts": len(snapshot.concepts),
            "entities": len(snapshot.entities),
            "assertions": len(snapshot.assertions),
        }
        if actual_counts != info.rows:
            errors.append(f"{info.source_id}: manifest row counts do not match the snapshot")
        for record in _snapshot_records(snapshot):
            if (
                record.source_id != info.source_id
                or record.source_version != info.source_version
                or record.license_id != info.license_id
                or record.license_url != info.license_url
            ):
                errors.append(
                    f"{info.source_id}: source metadata mismatch for {record.source_record_key}"
                )
            if record.source_record_key in source_records:
                errors.append(f"duplicate source record key: {record.source_record_key}")
            source_records[record.source_record_key] = record
        for concept in snapshot.concepts:
            if concept.concept_id in concepts_by_id:
                errors.append(f"duplicate concept id: {concept.concept_id}")
            concepts_by_id[concept.concept_id] = concept
        for entity in snapshot.entities:
            if entity.entity_kind == "vehicle_model":
                entity_id = reference_entity_iri(entity)
                if entity_id in models_by_id:
                    errors.append(f"duplicate vehicle model id: {entity_id}")
                models_by_id[entity_id] = entity
        all_assertions.extend(snapshot.assertions)

    for assertion in all_assertions:
        if not assertion.evidence_locator or not assertion.evidence_locator.strip():
            errors.append(f"assertion {assertion.source_record_key} has no evidence locator")

    typed_crosswalk_ids = {
        assertion.subject
        for assertion in all_assertions
        if assertion.predicate == RDF_TYPE and assertion.object_id == VEHICLE_CROSSWALK
    }
    status_subject_ids = {
        assertion.subject
        for assertion in all_assertions
        if assertion.predicate == VEHICLE_MATCH_STATUS
    }
    for subject_id in sorted(status_subject_ids - typed_crosswalk_ids):
        errors.append(f"matchStatus assertion {subject_id} is not attached to a typed crosswalk")

    for crosswalk_id, rows in _index_crosswalks(all_assertions).items():
        by_predicate: dict[str, list[ReferenceAssertion]] = defaultdict(list)
        for row in rows:
            by_predicate[row.predicate].append(row)
        if set(by_predicate) != _CROSSWALK_PREDICATES or any(
            len(values) != 1 for values in by_predicate.values()
        ):
            errors.append(f"crosswalk {crosswalk_id} does not have exactly one complete field set")
            continue
        if any(
            row.source_id != normalize_source_id(REFERENCE_RESOLUTION_SOURCE_ID) for row in rows
        ):
            errors.append(f"crosswalk {crosswalk_id} is not scoped to the resolution source")

        source_ref = by_predicate[VEHICLE_SOURCE_IDENTIFIER][0]
        target_link = by_predicate[VEHICLE_TARGET_ENTITY][0]
        from_ref = by_predicate[VEHICLE_FROM_SOURCE][0]
        to_ref = by_predicate[VEHICLE_TO_SOURCE][0]
        status = by_predicate[VEHICLE_MATCH_STATUS][0]
        concept = concepts_by_id.get(source_ref.object_id or "")
        target_concept = concepts_by_id.get(target_link.object_id or "")
        target_model = models_by_id.get(target_link.object_id or "")
        target = target_concept or target_model
        if concept is None:
            errors.append(f"crosswalk {crosswalk_id} references an unknown source concept")
        if target is None:
            errors.append(f"crosswalk {crosswalk_id} references an unknown target concept or model")
        if source_ref.object_kind != "entity" or target_link.object_kind != "entity":
            errors.append(f"crosswalk {crosswalk_id} source and target must be entity references")
        if from_ref.object_id != (concept.source_id if concept else None):
            errors.append(f"crosswalk {crosswalk_id} source namespace does not match its concept")
        if to_ref.object_id != (target.source_id if target else None):
            errors.append(f"crosswalk {crosswalk_id} target namespace does not match its target")
        if concept is not None and target is not None and concept.source_id == target.source_id:
            errors.append(f"crosswalk {crosswalk_id} source and target must be different sources")
        if status.object_kind != "literal" or status.literal_value != "candidate":
            errors.append(f"crosswalk {crosswalk_id} must remain candidate-only")
        if not any(
            qualifier.name == "reviewRequired" and qualifier.value == "true"
            for qualifier in status.qualifiers
        ):
            errors.append(f"crosswalk {crosswalk_id} must require review")

        evidence_keys = {
            tuple(row.evidence_locator.split("|", maxsplit=1))
            for row in rows
            if row.evidence_locator
        }
        if len(evidence_keys) != 1 or not all(
            len(keys) == 2
            and concept is not None
            and target is not None
            and keys[0] == concept.source_record_key
            and keys[1] == target.source_record_key
            for keys in evidence_keys
        ):
            errors.append(
                f"crosswalk {crosswalk_id} evidence does not identify both source records"
            )

    if errors:
        raise ReferenceValidationError(
            "vehicle reference preflight failed:\n- " + "\n- ".join(errors)
        )
