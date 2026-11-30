"""Join source-reported vehicle type signals to versioned reference data."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from copy import deepcopy
from typing import Protocol

from foundry.namespaces import require_absolute_iri

VEHICLE_NS = "https://damminhtien.github.io/ontology-research/ontology/middle/vehicle#"
VEHICLE_HAS_MODEL = f"{VEHICLE_NS}hasModel"
VEHICLE_OPERATED_BY = f"{VEHICLE_NS}operatedBy"
VEHICLE_OWNED_BY = f"{VEHICLE_NS}ownedBy"
VEHICLE_REPORTED_CLASSIFICATION_CODE = f"{VEHICLE_NS}reportedClassificationCode"
TYPE_FIELDS = frozenset({"ship_type", "aircraft_type"})


class VehicleReferenceLookup(Protocol):
    """Read-only operations needed to enrich source-reported vehicle signals."""

    def vehicle_identifier(self, scheme_id: str, code: str) -> dict:
        """Return exact scheme-scoped concepts and candidate crosswalks."""
        ...

    def vehicle_model(self, model_id: str) -> dict | None:
        """Return one source-backed model record."""
        ...


def vehicle_reference_enrichment(
    assertions: Iterable[Mapping[str, object]], lookup: VehicleReferenceLookup
) -> dict:
    """Resolve declared type schemes and preserve all model links as candidates.

    A raw ``ship_type`` or ``aircraft_type`` string without a scheme remains
    unresolved. Exact scheme/code matches identify a classification concept;
    any concept-to-model crosswalk remains a candidate and never assigns a model
    to the individual vehicle.
    """
    classifications: list[dict] = []
    asserted_models: list[dict] = []
    candidates_by_id: dict[str, dict] = {}
    assertion_records = tuple(assertions)
    explicit_signals: set[tuple[str, str, str, str]] = set()
    model_cache: dict[str, dict | None] = {}
    identifier_cache: dict[tuple[str, str], dict] = {}

    def cached_model(model_id: str) -> dict | None:
        if model_id not in model_cache:
            model_cache[model_id] = lookup.vehicle_model(model_id)
        value = model_cache[model_id]
        return deepcopy(value) if value is not None else None

    def cached_identifier(scheme_id: str, code: str) -> dict:
        key = (scheme_id, code)
        if key not in identifier_cache:
            identifier_cache[key] = lookup.vehicle_identifier(scheme_id, code)
        return deepcopy(identifier_cache[key])

    for assertion in assertion_records:
        if assertion.get("predicate_iri") != VEHICLE_REPORTED_CLASSIFICATION_CODE:
            continue
        evidence_items = assertion.get("evidence")
        if not isinstance(evidence_items, (list, tuple)):
            continue
        for evidence in evidence_items:
            if not isinstance(evidence, Mapping):
                continue
            raw_signals = evidence.get("reported_classifications")
            if not isinstance(raw_signals, (list, tuple)):
                continue
            for raw_signal in raw_signals:
                signal = _signal_payload(raw_signal)
                object_value = assertion.get("object")
                object_code = (
                    object_value.get("value")
                    if isinstance(object_value, Mapping) and object_value.get("kind") == "literal"
                    else None
                )
                if signal is None or signal["code"] != object_code:
                    continue
                explicit_signals.update(_signal_source_keys(signal["field"], assertion, evidence))

    for assertion in assertion_records:
        assertion_id = str(assertion.get("assertion_id", ""))
        predicate = assertion.get("predicate_iri")
        object_value = assertion.get("object")
        if (
            predicate == VEHICLE_HAS_MODEL
            and isinstance(object_value, Mapping)
            and object_value.get("kind") == "entity"
            and isinstance(object_value.get("value"), str)
        ):
            model_id = object_value["value"]
            asserted_models.append(
                {
                    "model_id": model_id,
                    "model": cached_model(model_id),
                    "assertion_id": assertion_id,
                    "valid_from": assertion.get("valid_from"),
                    "valid_until": assertion.get("valid_until"),
                    "source_ids": assertion.get("source_ids", []),
                    "evidence": assertion.get("evidence", []),
                }
            )

        evidence_items = assertion.get("evidence")
        if not isinstance(evidence_items, (list, tuple)):
            continue
        for evidence in evidence_items:
            if not isinstance(evidence, Mapping):
                continue
            raw_signals = evidence.get("reported_classifications")
            if predicate == VEHICLE_REPORTED_CLASSIFICATION_CODE and isinstance(
                raw_signals, (list, tuple)
            ):
                object_code = (
                    object_value.get("value")
                    if isinstance(object_value, Mapping) and object_value.get("kind") == "literal"
                    else None
                )
                for raw_signal in raw_signals:
                    signal = _signal_payload(raw_signal)
                    if signal is None or signal["code"] != object_code:
                        continue
                    result = _resolve_signal(signal, cached_identifier)
                    result.update(_assertion_context(assertion, evidence))
                    classifications.append(result)

            raw_identity = evidence.get("reported_identity")
            if not isinstance(raw_identity, Mapping):
                continue
            for field in sorted(TYPE_FIELDS):
                code = raw_identity.get(field)
                if not isinstance(code, (str, int)) or isinstance(code, bool):
                    continue
                normalized_code = str(code).strip()
                if not normalized_code:
                    continue
                if explicit_signals.intersection(_signal_source_keys(field, assertion, evidence)):
                    continue
                classifications.append(
                    {
                        "field": field,
                        "scheme_id": None,
                        "code": normalized_code,
                        "status": "unresolved",
                        "reason": "the source record does not declare a classification scheme",
                        "concepts": [],
                        "model_candidates": [],
                        **_assertion_context(assertion, evidence),
                    }
                )

    for classification in classifications:
        for candidate in classification["model_candidates"]:
            candidate_id = candidate["crosswalk_id"]
            match = {
                field: classification.get(field)
                for field in (
                    "field",
                    "scheme_id",
                    "code",
                    "assertion_id",
                    "valid_from",
                    "valid_until",
                    "source_ids",
                    "evidence",
                )
            }
            aggregate = candidates_by_id.setdefault(candidate_id, {**candidate, "matches": []})
            if match not in aggregate["matches"]:
                aggregate["matches"].append(match)

    classifications.sort(
        key=lambda row: (
            str(row.get("valid_from") or ""),
            str(row.get("assertion_id") or ""),
            str(row.get("field") or ""),
            str(row.get("code") or ""),
        )
    )
    asserted_models.sort(key=lambda row: (str(row.get("valid_from") or ""), row["model_id"]))
    model_candidates = tuple(candidates_by_id[key] for key in sorted(candidates_by_id))
    return {
        "classifications": classifications,
        "asserted_models": asserted_models,
        "model_candidates": model_candidates,
        "unresolved_count": sum(row["status"] == "unresolved" for row in classifications),
    }


def _signal_payload(value: object) -> dict | None:
    if not isinstance(value, Mapping):
        return None
    field = value.get("field")
    code = value.get("code")
    scheme_id = value.get("scheme_id")
    if (
        not isinstance(field, str)
        or not field.strip()
        or not isinstance(code, str)
        or not code.strip()
        or not isinstance(scheme_id, str)
    ):
        return None
    try:
        normalized_scheme = require_absolute_iri(scheme_id, "scheme_id")
    except ValueError:
        return None
    return {"field": field.strip(), "scheme_id": normalized_scheme, "code": code.strip()}


def _resolve_signal(signal: dict, identifier_lookup: Callable[[str, str], dict]) -> dict:
    result = identifier_lookup(signal["scheme_id"], signal["code"])
    concepts = list(result.get("concepts") or ())
    concept_ids = {item.get("concept_id") for item in concepts if isinstance(item, Mapping)}
    concept_ids.discard(None)
    status = (
        "unresolved" if not concept_ids else "resolved" if len(concept_ids) == 1 else "ambiguous"
    )
    reason = None
    if status == "unresolved":
        reason = "no reference concept has this exact scheme and code"

    model_candidates = []
    for crosswalk in result.get("crosswalks") or ():
        if not isinstance(crosswalk, Mapping):
            continue
        crosswalk_id = crosswalk.get("crosswalk_id")
        target = crosswalk.get("target_entity")
        if not isinstance(crosswalk_id, str) or not isinstance(target, str):
            continue
        model_candidates.append(
            {
                "crosswalk_id": crosswalk_id,
                "model_id": target,
                "status": crosswalk.get("match_status", "candidate"),
                "mapping_basis": crosswalk.get("mapping_basis"),
                "assigned_to_vehicle": False,
            }
        )
    model_candidates.sort(key=lambda row: (row["model_id"], row["crosswalk_id"]))
    return {
        **signal,
        "status": status,
        "reason": reason,
        "concepts": concepts,
        "model_candidates": model_candidates,
    }


def _assertion_context(assertion: Mapping[str, object], evidence: Mapping[str, object]) -> dict:
    return {
        "assertion_id": assertion.get("assertion_id"),
        "valid_from": assertion.get("valid_from"),
        "valid_until": assertion.get("valid_until"),
        "source_ids": list(assertion.get("source_ids") or ())
        if isinstance(assertion.get("source_ids"), (list, tuple))
        else [],
        "evidence": [dict(evidence)],
    }


def _source_ids(assertion: Mapping[str, object], evidence: Mapping[str, object]) -> tuple[str, ...]:
    source_ids: list[str] = []
    evidence_source = evidence.get("source_id")
    if isinstance(evidence_source, str) and evidence_source:
        source_ids.append(evidence_source)
    assertion_sources = assertion.get("source_ids")
    if isinstance(assertion_sources, (list, tuple)):
        source_ids.extend(
            source_id for source_id in assertion_sources if isinstance(source_id, str) and source_id
        )
    return tuple(dict.fromkeys(source_ids)) or ("",)


def _signal_source_keys(
    field: str, assertion: Mapping[str, object], evidence: Mapping[str, object]
) -> set[tuple[str, str, str, str]]:
    valid_from = assertion.get("valid_from")
    locator = evidence.get("locator")
    return {
        (
            field,
            source_id,
            valid_from if isinstance(valid_from, str) else "",
            locator if isinstance(locator, str) else "",
        )
        for source_id in _source_ids(assertion, evidence)
    }
