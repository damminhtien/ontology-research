"""Ontology-scoped identity candidate rules with no automatic identity mutation.

Rules discover review candidates from explicit record fields. A shared feature
is not same-entity evidence and no rule may emit a merge decision.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import combinations

from foundry.identity import DEFAULT_IDENTIFIER_POLICIES, normalize_name
from foundry.namespaces import CORE_LOCATED_AT


@dataclass(frozen=True)
class LinkingRule:
    """A blocked equality rule over an explicitly scoped record kind."""

    rule_id: str
    description: str
    kinds: frozenset[str]
    fields: tuple[str, ...]
    ontology_terms: tuple[str, ...]
    identifier_policy: str = "any"


RULES = (
    LinkingRule(
        "LR01",
        "Same source-record key",
        frozenset(),
        ("source_id", "record_id"),
        ("core:Entity", "assertion:sourceRecordKey"),
    ),
    LinkingRule(
        "LR02",
        "Same authoritative external identifier",
        frozenset(),
        ("identifier_scheme", "identifier_value"),
        ("identity:Identifier", "identity:identifies"),
        "authoritative",
    ),
    LinkingRule(
        "LR03",
        "Same candidate-only external identifier",
        frozenset(),
        ("identifier_scheme", "identifier_value"),
        ("identity:Identifier", "identity:identifies"),
        "candidate",
    ),
    LinkingRule(
        "LR04",
        "Same normalized name and entity type",
        frozenset(),
        ("entity_type", "name"),
        ("core:Entity", "core:name"),
    ),
    LinkingRule(
        "LR05",
        "Same name, type and country",
        frozenset(),
        ("entity_type", "name", "country"),
        ("core:Entity", "core:name", "location:Country"),
    ),
    LinkingRule(
        "LR06",
        "Vessel IMO and name",
        frozenset({"Vessel"}),
        ("imo", "name"),
        ("maritime:Vessel", "core:name"),
    ),
    LinkingRule(
        "LR07",
        "Vessel IMO and MMSI",
        frozenset({"Vessel"}),
        ("imo", "mmsi"),
        ("maritime:Vessel", "identity:Identifier"),
    ),
    LinkingRule(
        "LR08",
        "Vessel MMSI, name and country",
        frozenset({"Vessel"}),
        ("mmsi", "name", "country"),
        ("maritime:Vessel", "location:Country"),
    ),
    LinkingRule(
        "LR09",
        "Aircraft ICAO24 and registration",
        frozenset({"Aircraft"}),
        ("icao24", "registration"),
        ("aviation:Aircraft", "identity:Identifier"),
    ),
    LinkingRule(
        "LR10",
        "Aircraft manufacturer and serial",
        frozenset({"Aircraft"}),
        ("manufacturer", "serial"),
        ("aviation:Aircraft", "vehicle:Manufacturer"),
    ),
    LinkingRule(
        "LR11",
        "Aircraft registration and serial",
        frozenset({"Aircraft"}),
        ("registration", "serial"),
        ("aviation:Aircraft", "identity:Identifier"),
    ),
    LinkingRule(
        "LR12",
        "Organization LEI and name",
        frozenset({"Organization"}),
        ("lei", "name"),
        ("core:Organization", "core:name"),
    ),
    LinkingRule(
        "LR13",
        "Organization registry, country and identifier",
        frozenset({"Organization"}),
        ("registry", "country", "registration"),
        ("core:Organization", "identity:Identifier"),
    ),
    LinkingRule(
        "LR14",
        "Sensor manufacturer and serial",
        frozenset({"Sensor"}),
        ("manufacturer", "serial"),
        ("sensor:Sensor", "core:Artifact"),
    ),
    LinkingRule(
        "LR15",
        "Administrative location name and parent",
        frozenset({"Country", "AdministrativeRegion"}),
        ("entity_type", "name", "parent_id"),
        ("location:AdministrativeRegion", "core:partOf"),
    ),
    LinkingRule(
        "LR16",
        "Source-scoped track identifier",
        frozenset({"Track"}),
        ("source_id", "track_id"),
        ("tracking:Track", "tracking:hasTrackId"),
    ),
    LinkingRule(
        "LR17",
        "Reference model manufacturer and model code",
        frozenset({"VehicleModel"}),
        ("manufacturer", "model_code"),
        ("vehicle:VehicleModel", "vehicle:madeBy"),
    ),
    LinkingRule(
        "LR18",
        "Classification concept scheme and code",
        frozenset({"Concept"}),
        ("scheme_id", "code"),
        ("skos:Concept", "skos:ConceptScheme"),
    ),
    LinkingRule(
        "LR19",
        "OSM element type and ID",
        frozenset({"OSMFeature"}),
        ("osm_type", "osm_id"),
        ("osm:Feature", "osm:osmId"),
    ),
    LinkingRule(
        "LR20",
        "Document source and source record",
        frozenset({"Document"}),
        ("source_id", "document_id"),
        ("assertion:Document", "assertion:sourceRecordId"),
    ),
    LinkingRule(
        "LR21",
        "Observation source, observation ID and time",
        frozenset({"Observation"}),
        ("source_id", "observation_id", "observed_at"),
        ("core:Observation", "core:atTime"),
    ),
    LinkingRule(
        "LR22",
        "Classification concepts with the same language and normalized label",
        frozenset({"Concept"}),
        ("name_language", "name"),
        ("skos:Concept", "skos:prefLabel"),
    ),
)

_NAME_FIELDS = frozenset({"name", "manufacturer"})


def _key(record: dict, rule: LinkingRule) -> tuple[str, ...] | None:
    if rule.kinds and record.get("kind") not in rule.kinds:
        return None
    if rule.rule_id in {"LR04", "LR05"} and record.get("kind") == "Concept":
        return None
    if rule.identifier_policy != "any":
        policy = DEFAULT_IDENTIFIER_POLICIES.get(
            str(record.get("identifier_scheme", "")).casefold()
        )
        authoritative = policy is not None and policy.unique_authoritative
        if authoritative != (rule.identifier_policy == "authoritative"):
            return None
    values = []
    for field in rule.fields:
        value = record.get(field)
        if not isinstance(value, str) or not value.strip():
            return None
        value = value.strip()
        if field in _NAME_FIELDS:
            value = normalize_name(value)
        elif field in {"identifier_scheme", "country", "osm_type"}:
            value = value.casefold()
        if not value:
            return None
        values.append(value)
    # The registry treats entity type as an exact boundary, even for generic rules.
    entity_type = record.get("entity_type")
    if not isinstance(entity_type, str) or not entity_type.strip():
        return None
    return (entity_type.strip(), *values)


def mine_candidates(
    records: list[dict], *, max_block_size: int = 100, max_pairs: int = 100_000
) -> dict:
    """Apply indexed rules to records and report bounded review candidates.

    Records require unique ``record_id_hash``, entity type, source identity and
    evidence locator. Oversized blocks are counted and omitted from pair output.
    Candidates are unverified: no identity events or resolver decisions are made.
    """
    if max_block_size < 2 or max_pairs < 1:
        raise ValueError("max_block_size must be at least 2 and max_pairs must be positive")
    ids = set()
    for record in records:
        for field in ("record_id_hash", "entity_type", "source_id", "evidence_locator"):
            if not isinstance(record.get(field), str) or not record[field].strip():
                raise ValueError(f"record requires nonempty {field}")
        if record["record_id_hash"] in ids:
            raise ValueError("duplicate record_id_hash")
        ids.add(record["record_id_hash"])
    pairs: dict[tuple[str, str], dict] = {}
    stats = {}
    for rule in RULES:
        blocks: dict[tuple[str, ...], list[dict]] = defaultdict(list)
        for record in records:
            key = _key(record, rule)
            if key is not None:
                blocks[key].append(record)
        eligible = sum(map(len, blocks.values()))
        oversized = sum(1 for block in blocks.values() if len(block) > max_block_size)
        omitted_pairs = sum(
            len(block) * (len(block) - 1) // 2
            for block in blocks.values()
            if len(block) > max_block_size
        )
        emitted = 0
        for block in blocks.values():
            if len(block) > max_block_size:
                continue
            for left, right in combinations(sorted(block, key=lambda r: r["record_id_hash"]), 2):
                if {left.get("kind"), right.get("kind")} == {"Aircraft", "Vessel"}:
                    continue
                key = (left["record_id_hash"], right["record_id_hash"])
                if key not in pairs and len(pairs) >= max_pairs:
                    raise ValueError("candidate pair limit exceeded; narrow the input")
                entry = pairs.setdefault(
                    key,
                    {
                        "left_record": key[0],
                        "right_record": key[1],
                        "left_ref": left.get("record_ref"),
                        "right_ref": right.get("record_ref"),
                        "left_entity_id": left.get("recorded_entity_id"),
                        "right_entity_id": right.get("recorded_entity_id"),
                        "left_observed_at": left.get("observed_at"),
                        "right_observed_at": right.get("observed_at"),
                        "left_source": left["source_id"],
                        "right_source": right["source_id"],
                        "left_evidence": left["evidence_locator"],
                        "right_evidence": right["evidence_locator"],
                        "rule_ids": [],
                        "decision": "REVIEW",
                    },
                )
                entry["rule_ids"].append(rule.rule_id)
                emitted += 1
        stats[rule.rule_id] = {
            "description": rule.description,
            "ontology_terms": list(rule.ontology_terms),
            "eligible_records": eligible,
            "candidate_pairs": emitted,
            "oversized_blocks": oversized,
            "omitted_pairs_before_deduplication": omitted_pairs,
        }
    patterns: Counter[tuple[str, ...]] = Counter()
    for pair in pairs.values():
        for size in (2, 3):
            patterns.update(combinations(pair["rule_ids"], size))
    same = sum(
        bool(pair["left_entity_id"]) and pair["left_entity_id"] == pair["right_entity_id"]
        for pair in pairs.values()
    )
    distinct = sum(
        bool(pair["left_entity_id"])
        and bool(pair["right_entity_id"])
        and pair["left_entity_id"] != pair["right_entity_id"]
        for pair in pairs.values()
    )
    return {
        "rule_count": len(RULES),
        "records": len(records),
        "by_entity_type": dict(Counter(r["entity_type"] for r in records)),
        "rules": stats,
        "unique_candidate_pairs": len(pairs),
        "pairs_with_same_recorded_entity_id": same,
        "pairs_with_distinct_recorded_entity_ids": distinct,
        "pairs_with_missing_recorded_entity_id": len(pairs) - same - distinct,
        "cooccurring_rule_patterns": [
            {"rule_ids": list(rule_ids), "support_pairs": count}
            for rule_ids, count in sorted(patterns.items())
            if count >= 2
        ],
        "candidates": [pairs[key] for key in sorted(pairs)],
    }


def event_records(events) -> list[dict]:
    """Map identity events to source-backed record versions for offline mining."""
    records = []
    known_types = {}
    for event in events:
        payload = event.payload
        if event.event_type == "AssertionMade" and payload.get("predicate_iri") == CORE_LOCATED_AT:
            for evidence in payload.get("evidence") or ():
                if not isinstance(evidence, dict):
                    continue
                source = evidence.get("source_id")
                identity = evidence.get("reported_identity")
                locator = evidence.get("locator")
                if (
                    source != "urn:source:openwaters-vessels-vn-scs"
                    or not isinstance(identity, dict)
                    or not isinstance(locator, str)
                    or not locator.strip()
                ):
                    continue
                records.append(
                    {
                        "record_id_hash": hashlib.sha256(event.event_id.encode()).hexdigest(),
                        "record_ref": f"event:{event.event_id}",
                        "recorded_entity_id": payload.get("subject_id"),
                        "entity_type": "Platform",
                        "kind": "Vessel",
                        "source_id": source,
                        "evidence_locator": locator,
                        "name": str(identity.get("reported_name") or ""),
                        "country": str(identity.get("country_code") or ""),
                        "imo": str(identity.get("imo") or ""),
                        "mmsi": str(identity.get("mmsi") or ""),
                        "observed_at": str(payload.get("valid_from") or ""),
                    }
                )
            continue
        if event.event_type == "EntityCreated":
            known_types[payload.get("entity_id")] = payload.get("entity_type")
        if event.event_type not in {"EntityCreated", "SourceRecordMatched"}:
            continue
        source = payload.get("source_id")
        record_id = payload.get("source_record_id") or payload.get("record_id")
        entity_type = payload.get("entity_type") or known_types.get(payload.get("entity_id"))
        locator = payload.get("source_record_key")
        if not all(
            isinstance(value, str) and value.strip()
            for value in (source, record_id, entity_type, locator)
        ):
            continue
        external = payload.get("external_ids") or []
        # Each event is one record version; use an external ID only when unambiguous.
        identifier = external[0] if len(external) == 1 and isinstance(external[0], dict) else {}
        record = {
            "record_id_hash": hashlib.sha256(event.event_id.encode()).hexdigest(),
            "record_ref": f"event:{event.event_id}",
            "recorded_entity_id": payload.get("entity_id"),
            "entity_type": entity_type,
            "kind": entity_type,
            "source_id": source,
            "record_id": str(record_id),
            "evidence_locator": locator,
            "name": str(payload.get("name") or ""),
            "identifier_scheme": str(identifier.get("source") or ""),
            "identifier_value": str(identifier.get("external_id") or ""),
        }
        records.append(record)
    return records


def reference_records(snapshots) -> list[dict]:
    """Map concept and entity snapshots without inferring absent fields."""
    records = []
    kinds = {
        "vehicle_model": "VehicleModel",
        "vehicle_family": "VehicleFamily",
        "design_class": "DesignClass",
        "manufacturer": "Organization",
        "equipment_model": "ProductModel",
        "physical_asset": "PhysicalAsset",
        "system": "Equipment",
    }
    for snapshot in snapshots:
        for item in (*snapshot.concepts, *snapshot.entities):
            concept = hasattr(item, "concept_id")
            kind = "Concept" if concept else kinds.get(item.entity_kind, item.entity_kind)
            labels = item.labels if concept else item.names
            english = sorted({label.value for label in labels if label.language.casefold() == "en"})
            records.append(
                {
                    "record_id_hash": hashlib.sha256(
                        f"{snapshot.info.id}\0{item.source_record_key}".encode()
                    ).hexdigest(),
                    "entity_type": kind,
                    "kind": kind,
                    "record_ref": f"{snapshot.info.id}:{item.source_record_key}",
                    "source_id": item.source_id,
                    "record_id": item.source_record_key,
                    "evidence_locator": item.source_record_key,
                    "name": english[0] if len(english) == 1 else "",
                    "name_language": "en" if len(english) == 1 else "",
                    "scheme_id": item.scheme_id if concept else "",
                    "code": item.code if concept else "",
                }
            )
    return records


def candidate_fingerprint(candidates: list[dict]) -> str:
    """Hash deterministic candidate content for reproducibility."""
    content = json.dumps(candidates, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(content.encode()).hexdigest()
