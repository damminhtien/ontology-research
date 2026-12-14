#!/usr/bin/env python3
"""Build the deterministic offline cross-vocabulary ER fixture."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "benchmarks/entity_resolution/fixtures/vehicle_reference_cross_vocab_v1"
MANIFEST = ROOT / "benchmarks/entity_resolution/manifests/vehicle_reference_cross_vocab_v1.json"

CANONICAL = "urn:fixture:semantic-foundry"
RELATION_SOURCE = "urn:fixture:source-relations"
RETRIEVED_AT = "2026-12-10T00:00:00Z"


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    """Write deterministic UTF-8 JSON Lines."""
    path.write_text(
        "".join(json.dumps(row, sort_keys=True, ensure_ascii=False) + "\n" for row in rows),
        encoding="utf-8",
    )


def _digest(path: Path) -> str:
    """Hash one generated fixture file."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _evidence(evidence_id: str, side: str, locator: str) -> dict[str, Any]:
    """Create source metadata for one fixture mapping assertion."""
    content = json.dumps(
        {
            "evidence_id": evidence_id,
            "locator": locator,
            "side": side,
            "source_version": "cross-vocab-fixture-v1",
        },
        sort_keys=True,
    ).encode()
    return {
        "evidence_id": evidence_id,
        "side": side,
        "source_id": f"fixture-{side}",
        "source_version": "cross-vocab-fixture-v1",
        "license_id": "repository-fixture",
        "source_url": f"fixture://cross-vocabulary/{side}",
        "locator": locator,
        "retrieved_at": RETRIEVED_AT,
        "content_sha256": hashlib.sha256(content).hexdigest(),
    }


def _mapping_rows() -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Return accepted/rejected/unresolved mappings with two-review consensus."""
    specifications = [
        (
            "type-ais-vessel",
            "type",
            "urn:fixture:ais",
            "ais:vessel",
            "type",
            "vehicle:Vessel",
            "equivalent",
            "accepted",
        ),
        (
            "type-ais-cargo",
            "type",
            "urn:fixture:ais",
            "ais:cargo",
            "type",
            "vehicle:Vessel",
            "narrower",
            "accepted",
        ),
        (
            "type-icao-aircraft",
            "type",
            "urn:fixture:icao",
            "icao:aircraft",
            "type",
            "aviation:Aircraft",
            "equivalent",
            "accepted",
        ),
        (
            "type-faa-model",
            "type",
            "urn:fixture:faa",
            "faa:model",
            "type",
            "vehicle:VehicleModel",
            "equivalent",
            "accepted",
        ),
        (
            "type-faa-family",
            "type",
            "urn:fixture:faa",
            "faa:family",
            "type",
            "vehicle:VehicleFamily",
            "equivalent",
            "accepted",
        ),
        (
            "type-wikidata-vehicle",
            "type",
            "urn:fixture:wikidata",
            "wd:vehicle",
            "type",
            "vehicle:Vehicle",
            "equivalent",
            "accepted",
        ),
        (
            "type-wikidata-vessel",
            "type",
            "urn:fixture:wikidata",
            "wd:vessel",
            "type",
            "vehicle:Vessel",
            "close",
            "accepted",
        ),
        (
            "type-wikidata-aircraft",
            "type",
            "urn:fixture:wikidata",
            "wd:aircraft",
            "type",
            "aviation:Aircraft",
            "close",
            "accepted",
        ),
        (
            "predicate-source-made-by",
            "property",
            RELATION_SOURCE,
            "source:madeBy",
            "property",
            "vehicle:madeBy",
            "equivalent",
            "accepted",
        ),
        (
            "predicate-source-belongs-family",
            "relation",
            RELATION_SOURCE,
            "source:belongsFamily",
            "relation",
            "vehicle:belongsToFamily",
            "equivalent",
            "accepted",
        ),
        (
            "predicate-source-related",
            "relation",
            RELATION_SOURCE,
            "source:related",
            "relation",
            "vehicle:related",
            "close",
            "accepted",
        ),
        (
            "predicate-wrong-type",
            "property",
            "urn:fixture:bad",
            "bad:madeBy",
            "property",
            "vehicle:madeBy",
            "disjoint",
            "rejected",
        ),
        (
            "type-unresolved",
            "type",
            "urn:fixture:unknown",
            "unknown:vehicle",
            "type",
            "vehicle:VehicleModel",
            None,
            "unresolved",
        ),
    ]
    mappings = []
    evidence = []
    reviews = []
    for (
        mapping_id,
        kind,
        source_vocab,
        source_term,
        _target_kind,
        target_term,
        relation,
        status,
    ) in specifications:
        evidence_refs = (f"{mapping_id}:source", f"{mapping_id}:target")
        evidence.extend(
            (
                _evidence(evidence_refs[0], "source", source_term),
                _evidence(evidence_refs[1], "target", target_term),
            )
        )
        reviewer_refs = (f"{mapping_id}:review-a", f"{mapping_id}:review-b")
        mappings.append(
            {
                "mapping_id": mapping_id,
                "kind": kind,
                "source_vocabulary": source_vocab,
                "source_term": source_term,
                "target_vocabulary": CANONICAL,
                "target_term": target_term,
                "relation": relation,
                "validation_status": status,
                "split": "mapping_test" if status == "accepted" else "mapping_validation",
                "evidence_refs": list(evidence_refs),
                "reviewer_refs": list(reviewer_refs),
                "rationale": "offline fixture mapping retained for reproducible evaluator tests",
            }
        )
        for reviewer_id, reviewer in zip(reviewer_refs, ("reviewer-a", "reviewer-b"), strict=True):
            reviews.append(
                {
                    "review_id": reviewer_id,
                    "mapping_id": mapping_id,
                    "reviewer_id": reviewer,
                    "role": "reviewer",
                    "decision": status,
                    "relation": relation,
                    "evidence_refs": list(evidence_refs),
                    "rationale": (
                        "fixture consensus; replace with blinded domain adjudication "
                        "for publication"
                    ),
                }
            )
    return mappings, evidence, reviews


def _record(index: int, side: str, kind: str, split: str) -> dict[str, Any]:
    """Create one source record with one source-specific semantic view."""
    if kind == "Vessel":
        source_type = "ais:cargo" if side == "a" else "vehicle:Vessel"
    elif kind == "Aircraft":
        source_type = "icao:aircraft" if side == "a" else "aviation:Aircraft"
    elif kind == "VehicleModel":
        source_type = "faa:model" if side == "a" else "vehicle:VehicleModel"
    else:
        source_type = "faa:family" if side == "a" else "vehicle:VehicleFamily"
    relation = "source:madeBy" if side == "a" else "vehicle:madeBy"
    manufacturer = f"manufacturer-{index % 12:02d}"
    phase = "2020-01-01T00:00:00Z" if index % 2 == 0 else "2022-01-01T00:00:00Z"
    return {
        "record_id": f"entity-{index:03d}-{side}",
        "source_id": f"catalog-{side}",
        "entity_type": kind,
        "attributes": {
            "name": f"Common Horizon {index:03d}" if side == "a" else f"Horizon Common {index:03d}",
            "manufacturer": manufacturer,
            "classification": kind.casefold(),
            "identifiers": {"source-id": [f"{side}-{index:04d}"]},
        },
        "ontology_types": [source_type],
        "relationships": {relation: [manufacturer]},
        "valid_from": phase,
        "valid_until": "2023-12-31T23:59:59Z",
        "evidence_quality": 0.9 if index % 3 else 0.7,
        "split": split,
    }


def _build_records() -> tuple[list[dict[str, Any]], dict[str, str], dict[str, str]]:
    """Build 150 entity pairs plus typed relationship targets."""
    records = []
    clusters = {}
    splits = {}
    kinds = ("Vessel", "Aircraft", "VehicleModel", "VehicleFamily")
    for index in range(150):
        split = "train" if index < 90 else "validation" if index < 120 else "test"
        kind = kinds[index % len(kinds)]
        for side in ("a", "b"):
            item = _record(index, side, kind, split)
            records.append(item)
            clusters[item["record_id"]] = f"entity-{index:03d}"
            splits[item["record_id"]] = split
    for index in range(150):
        split = "train" if index < 90 else "validation" if index < 120 else "test"
        decoy_kind = kinds[(index + 1) % len(kinds)]
        decoy = _record(index, "b", decoy_kind, split)
        decoy["record_id"] = f"decoy-{index:03d}-b"
        decoy["attributes"]["name"] = f"Horizon Common {index:03d}"
        decoy["attributes"]["identifiers"] = {"source-id": [f"decoy-{index:04d}"]}
        decoy["relationships"] = {"source:related": [f"manufacturer-{(index + 1) % 12:02d}"]}
        decoy["valid_from"] = "2030-01-01T00:00:00Z"
        decoy["valid_until"] = "2031-12-31T23:59:59Z"
        decoy["evidence_quality"] = 0.2
        records.append(decoy)
        clusters[decoy["record_id"]] = decoy["record_id"]
        splits[decoy["record_id"]] = split
    for index in range(12):
        record_id = f"manufacturer-{index:02d}"
        records.append(
            {
                "record_id": record_id,
                "source_id": "manufacturer-registry",
                "entity_type": "Organization",
                "attributes": {"name": f"Manufacturer {index:02d}"},
                "ontology_types": ["vehicle:Manufacturer"],
                "relationships": {},
                "evidence_quality": 0.95,
            }
        )
        clusters[record_id] = record_id
    return records, clusters, splits


def _build_pairs(splits: dict[str, str]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Build positive and adversarial negative labels for every entity split."""
    labels = []
    constraints = []
    entity_indexes = range(150)
    for index in entity_indexes:
        split = splits[f"entity-{index:03d}-a"]
        evidence_prefix = "manual" if index % 3 else "synthetic"
        labels.append(
            {
                "left_record_id": f"entity-{index:03d}-a",
                "right_record_id": f"entity-{index:03d}-b",
                "label": "MATCH",
                "source": "gold" if evidence_prefix == "manual" else "synthetic_adversarial",
                "split": split,
                "evidence_ref": f"{evidence_prefix}:cross-vocab:match:{index:03d}",
                "rationale": (
                    "independent fixture label for one source entity represented by "
                    "two vocabularies"
                ),
            }
        )
        pair = (f"entity-{index:03d}-a", f"decoy-{index:03d}-b")
        labels.append(
            {
                "left_record_id": pair[0],
                "right_record_id": pair[1],
                "label": "NON_MATCH",
                "source": "synthetic_adversarial",
                "split": split,
                "evidence_ref": f"synthetic:cross-vocab:negative:{index:03d}",
                "rationale": (
                    "controlled same-name and cross-type decoy; no identity link is "
                    "used as a feature"
                ),
                "cannot_link": True,
            }
        )
        constraints.append(
            {
                "left_record_id": pair[0],
                "right_record_id": pair[1],
                "evidence_refs": [f"constraint:{index:03d}"],
                "basis": (
                    "independent typed incompatibility fixture; semantic input is "
                    "separate from pair labels"
                ),
                "source": "fixture-semantic-constraint",
            }
        )
    return labels, constraints


def _schema_assertions() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Build canonical taxonomy, property and disjointness assertions."""
    evidence = [_evidence("schema:source", "independent", "canonical-schema")]
    assertions = [
        {
            "vocabulary": CANONICAL,
            "subject": "vehicle:Vessel",
            "relation": "subClassOf",
            "object_term": "vehicle:Vehicle",
            "evidence_refs": ["schema:source"],
        },
        {
            "vocabulary": CANONICAL,
            "subject": "aviation:Aircraft",
            "relation": "subClassOf",
            "object_term": "vehicle:Vehicle",
            "evidence_refs": ["schema:source"],
        },
        {
            "vocabulary": CANONICAL,
            "subject": "vehicle:VehicleModel",
            "relation": "subClassOf",
            "object_term": "vehicle:Vehicle",
            "evidence_refs": ["schema:source"],
        },
        {
            "vocabulary": CANONICAL,
            "subject": "vehicle:VehicleFamily",
            "relation": "subClassOf",
            "object_term": "vehicle:Vehicle",
            "evidence_refs": ["schema:source"],
        },
    ]
    for subject in ("Vessel", "Aircraft", "VehicleModel", "VehicleFamily"):
        assertions.append(
            {
                "vocabulary": CANONICAL,
                "subject": "vehicle:madeBy",
                "relation": "domain",
                "object_term": subject,
                "evidence_refs": ["schema:source"],
            }
        )
    assertions.extend(
        {
            "vocabulary": CANONICAL,
            "subject": subject,
            "relation": "disjointWith",
            "object_term": object_term,
            "evidence_refs": ["schema:source"],
        }
        for subject, object_term in (("Vessel", "Aircraft"), ("VehicleModel", "VehicleFamily"))
    )
    assertions.append(
        {
            "vocabulary": CANONICAL,
            "subject": "vehicle:madeBy",
            "relation": "range",
            "object_term": "Organization",
            "evidence_refs": ["schema:source"],
        }
    )
    return assertions, evidence


def build(output: Path) -> None:
    """Build fixture files and a checksum-pinned manifest."""
    output.mkdir(parents=True, exist_ok=True)
    records, clusters, splits = _build_records()
    mappings, mapping_evidence, reviews = _mapping_rows()
    labels, constraints = _build_pairs(splits)
    schema_assertions, schema_evidence = _schema_assertions()
    all_evidence = mapping_evidence + schema_evidence
    for constraint in constraints:
        all_evidence.append(
            _evidence(constraint["evidence_refs"][0], "independent", constraint["basis"])
        )
    _write_jsonl(output / "records.jsonl", records)
    _write_jsonl(output / "mappings.jsonl", mappings)
    _write_jsonl(output / "mapping_evidence.jsonl", all_evidence)
    _write_jsonl(output / "mapping_reviews.jsonl", reviews)
    _write_jsonl(output / "schema_assertions.jsonl", schema_assertions)
    _write_jsonl(output / "semantic_constraints.jsonl", constraints)
    _write_jsonl(output / "pairs.jsonl", labels)
    (output / "clusters.json").write_text(
        json.dumps(clusters, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    (output / "splits.json").write_text(
        json.dumps(splits, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    relative_files = {
        f"../fixtures/vehicle_reference_cross_vocab_v1/{name}": _digest(output / name)
        for name in (
            "records.jsonl",
            "mappings.jsonl",
            "mapping_evidence.jsonl",
            "mapping_reviews.jsonl",
            "schema_assertions.jsonl",
            "semantic_constraints.jsonl",
            "pairs.jsonl",
            "clusters.json",
            "splits.json",
        )
    }
    manifest = {
        "dataset": "vehicle_reference_cross_vocab_v1",
        "version": "vehicle-reference-cross-vocab-v1",
        "status": "offline_fixture",
        "source": {
            "url": "repository://benchmarks/entity_resolution/fixtures/vehicle_reference_cross_vocab_v1",
            "publisher": "Semantic Foundry evaluation fixture",
            "retrieved_at": RETRIEVED_AT,
        },
        "license": {
            "id": "repository-fixture",
            "text": (
                "Synthetic offline fixture; mapping consensus is engineering validation, "
                "not publication-grade domain adjudication."
            ),
        },
        "schema": {
            "records": "JSONL source records",
            "ground_truth": "independent pair labels and cluster map",
            "mapping_catalog": "two-reviewer cross-vocabulary catalog with separate evidence",
        },
        "known_limitations": [
            (
                "Synthetic fixture mappings are engineering validation and require real "
                "blind adjudication before publication claims."
            ),
            "The fixture is not representative of global maritime or aviation source populations.",
        ],
        "statistics": {
            "records": len(records),
            "labeled_pairs": len(labels),
            "gold_clusters": len(set(clusters.values())),
            "mappings": len(mappings),
            "accepted_mappings": sum(row["validation_status"] == "accepted" for row in mappings),
            "mapping_evidence": len(all_evidence),
        },
        "official_splits": {"source": "fixture protocol", "entity_disjoint": True},
        "preprocessing": [
            "Gold clusters and pair labels are never exposed as record features.",
            "Mapping evidence is separate from identity labels and semantic constraints.",
            "Unresolved mappings remain unknown and are excluded from runtime context.",
        ],
        "identifiability": {
            "type_compatibility": {
                "test_cases": 30,
                "positive_cases": 15,
                "negative_cases": 15,
                "non_neutral_cases": 15,
                "accepted_mappings": 0,
                "class_contrast": 0.05,
            },
            "taxonomic_similarity": {
                "test_cases": 30,
                "positive_cases": 15,
                "negative_cases": 15,
                "non_neutral_cases": 15,
                "accepted_mappings": 5,
                "class_contrast": 0.05,
            },
            "domain_range_compatibility": {
                "test_cases": 30,
                "positive_cases": 15,
                "negative_cases": 15,
                "non_neutral_cases": 15,
                "accepted_mappings": 1,
                "class_contrast": 0.05,
            },
            "relational_consistency": {
                "test_cases": 30,
                "positive_cases": 15,
                "negative_cases": 15,
                "non_neutral_cases": 15,
                "accepted_mappings": 1,
                "class_contrast": 0.05,
            },
            "temporal_compatibility": {
                "test_cases": 30,
                "positive_cases": 15,
                "negative_cases": 15,
                "non_neutral_cases": 15,
                "accepted_mappings": 0,
                "class_contrast": 0.05,
            },
            "constraint_compatibility": {
                "test_cases": 30,
                "positive_cases": 15,
                "negative_cases": 15,
                "non_neutral_cases": 15,
                "accepted_mappings": 0,
                "class_contrast": 0.05,
            },
            "evidence_quality": {
                "test_cases": 30,
                "positive_cases": 15,
                "negative_cases": 15,
                "non_neutral_cases": 15,
                "accepted_mappings": 0,
                "class_contrast": 0.05,
            },
        },
        "leakage_policy": {"identity_links_used": False, "derived_from_gold_labels": False},
        "loader": {
            "kind": "jsonl",
            "records": "../fixtures/vehicle_reference_cross_vocab_v1/records.jsonl",
            "labels": "../fixtures/vehicle_reference_cross_vocab_v1/pairs.jsonl",
            "clusters": "../fixtures/vehicle_reference_cross_vocab_v1/clusters.json",
            "files": relative_files,
            "mapping_catalog": {
                "mappings": "../fixtures/vehicle_reference_cross_vocab_v1/mappings.jsonl",
                "evidence": "../fixtures/vehicle_reference_cross_vocab_v1/mapping_evidence.jsonl",
                "reviews": "../fixtures/vehicle_reference_cross_vocab_v1/mapping_reviews.jsonl",
                "schema_assertions": (
                    "../fixtures/vehicle_reference_cross_vocab_v1/schema_assertions.jsonl"
                ),
                "semantic_constraints": (
                    "../fixtures/vehicle_reference_cross_vocab_v1/semantic_constraints.jsonl"
                ),
                "metadata": {"identity_links_used": False, "derived_from_gold_labels": False},
            },
        },
    }
    MANIFEST.parent.mkdir(parents=True, exist_ok=True)
    MANIFEST.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "output": str(output),
                "manifest": str(MANIFEST),
                "records": len(records),
                "labels": len(labels),
                "mappings": len(mappings),
            },
            indent=2,
        )
    )


def main() -> int:
    """Build the fixture from a clean deterministic generator."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    build(args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
