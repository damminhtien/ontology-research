#!/usr/bin/env python3
"""Evaluate reported Open Waters AIS codes against a pinned ITU Table 51 gold set."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import platform
import re
import sys
import unicodedata
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if REPO_ROOT.as_posix() not in sys.path:
    sys.path.insert(0, REPO_ROOT.as_posix())

from foundry.events import EVENT_TYPE_ASSERTION_MADE, EventLog  # noqa: E402
from foundry.paths import production_event_log_path, reference_path  # noqa: E402
from foundry.provenance import normalize_source_id  # noqa: E402
from foundry.reference import read_reference_snapshot  # noqa: E402
from foundry.reference_query import MemoryReferenceReadModel  # noqa: E402
from foundry.reference_sources.ais_types import (  # noqa: E402
    AIS_GROUP_SCHEME_ID,
    AIS_SCHEME_ID,
    ITU_SOURCE_ID,
    ITU_SOURCE_VERSION,
)
from foundry.vehicle_enrichment import VEHICLE_REPORTED_CLASSIFICATION_CODE  # noqa: E402

GOLD_PATH = (
    REPO_ROOT
    / "benchmarks"
    / "datasets"
    / "vehicle_reference"
    / "gold"
    / "ais-itu-r-m1371-6-table51.csv"
)
DEFAULT_OUTPUT = (
    REPO_ROOT / "benchmarks" / "evaluations" / "reports" / "vehicle-reference-gold-v1.json"
)
OPENWATERS_SOURCE_ID = normalize_source_id("openwaters-vessels-vn-scs")
TABLE_51_CODES = tuple(f"{number:02d}" for number in range(1, 100))
MAPPING_ACCURACY_TARGET = 0.98
PROVENANCE_COVERAGE_TARGET = 1.0


@dataclass(frozen=True)
class GoldLabel:
    """One independently transcribed AIS codebook row."""

    code: str
    category: str
    label: str

    @property
    def concept_id(self) -> str:
        """Return the canonical concept identifier expected for this code."""
        return f"{AIS_SCHEME_ID}#{self.code}"

    @property
    def broader_id(self) -> str:
        """Return the category concept identifier expected by the codebook."""
        return f"{AIS_GROUP_SCHEME_ID}#{_slug(self.category)}"


def _slug(value: str) -> str:
    """Match the stable identifier convention used for source group concepts."""
    normalized = value.casefold().replace("(", "").replace(")", "")
    slug = re.sub(r"[^a-z0-9]+", "-", normalized).strip("-")
    if not slug:
        raise ValueError(f"cannot create stable category identifier for {value!r}")
    return slug


def read_gold_labels(path: Path = GOLD_PATH) -> dict[str, GoldLabel]:
    """Load and validate the complete, code-unique Table 51 gold set."""
    rows: dict[str, GoldLabel] = {}
    with path.open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream)
        if reader.fieldnames != ["code", "category", "label"]:
            raise ValueError(f"{path} must have code,category,label columns")
        for line_number, raw in enumerate(reader, start=2):
            code = (raw.get("code") or "").strip()
            category = (raw.get("category") or "").strip()
            label = (raw.get("label") or "").strip()
            if not re.fullmatch(r"(?:0[1-9]|[1-9]\d)", code):
                raise ValueError(f"{path}:{line_number}: invalid Table 51 code {code!r}")
            if not category or not label:
                raise ValueError(f"{path}:{line_number}: category and label are required")
            if code in rows:
                raise ValueError(f"{path}:{line_number}: duplicate Table 51 code {code}")
            rows[code] = GoldLabel(code=code, category=category, label=label)
    if set(rows) != set(TABLE_51_CODES):
        missing = sorted(set(TABLE_51_CODES) - set(rows))
        extra = sorted(set(rows) - set(TABLE_51_CODES))
        raise ValueError(
            f"{path} must contain Table 51 codes 01-99 (missing={missing}, extra={extra})"
        )
    return rows


def _normalize_label(value: object) -> str:
    """Normalize typographic spacing while preserving the label's words."""
    text = unicodedata.normalize("NFKC", str(value)).casefold()
    text = re.sub(r"[\u2010-\u2015\u2212]", "-", text)
    text = re.sub(r"\s+([,.;:])", r"\1", text)
    return " ".join(text.split())


def _returned_concept(
    query: MemoryReferenceReadModel, code: str, expected: GoldLabel
) -> tuple[dict | None, bool]:
    """Return the unique exact lookup row and whether it matches the gold row."""
    response = query.vehicle_identifier(AIS_SCHEME_ID, code)
    concepts = response.get("concepts", [])
    concept = concepts[0] if len(concepts) == 1 else None
    if concept is None:
        return None, False
    english_labels = [
        label.get("value")
        for label in concept.get("labels", [])
        if isinstance(label, Mapping) and label.get("language", "").casefold() == "en"
    ]
    actual_label = english_labels[0] if len(english_labels) == 1 else None
    expected_broader = expected.broader_id
    exact_match = (
        concept.get("concept_id") == expected.concept_id
        and concept.get("scheme_id") == AIS_SCHEME_ID
        and concept.get("code") == expected.code
        and concept.get("source_id") == ITU_SOURCE_ID
        and concept.get("source_version") == ITU_SOURCE_VERSION
        and actual_label is not None
        and _normalize_label(actual_label) == _normalize_label(expected.label)
        and concept.get("broader_ids") == [expected_broader]
    )
    return concept, exact_match


def _matching_assertions(events: Iterable, source_id: str) -> Iterable[dict]:
    """Select active source assertions for the reported classification code."""
    for event in events:
        if event.event_type != EVENT_TYPE_ASSERTION_MADE:
            continue
        payload = event.payload
        if payload.get("predicate_iri") != VEHICLE_REPORTED_CLASSIFICATION_CODE:
            continue
        if source_id not in payload.get("source_ids", ()):
            continue
        if payload.get("status", "asserted") != "asserted":
            continue
        yield payload


def _assertion_signal(payload: Mapping[str, object]) -> tuple[str | None, str | None, bool]:
    """Read the unique source scheme/code signal attached to an assertion."""
    object_value = payload.get("object")
    code = (
        str(object_value.get("value"))
        if isinstance(object_value, Mapping)
        and object_value.get("kind") == "literal"
        and object_value.get("value") is not None
        else None
    )
    pairs: set[tuple[str | None, str | None]] = set()
    fields: set[str | None] = set()
    evidence_items = payload.get("evidence")
    if isinstance(evidence_items, (list, tuple)):
        for evidence in evidence_items:
            if not isinstance(evidence, Mapping):
                continue
            raw_signals = evidence.get("reported_classifications")
            if not isinstance(raw_signals, (list, tuple)):
                continue
            for signal in raw_signals:
                if not isinstance(signal, Mapping):
                    continue
                pairs.add((signal.get("scheme_id"), signal.get("code")))
                fields.add(signal.get("field"))
    if len(pairs) != 1:
        return code, None, False
    scheme_id, signal_code = next(iter(pairs))
    consistent = scheme_id == AIS_SCHEME_ID and signal_code == code and fields == {"ship_type"}
    return code, scheme_id, consistent


def _has_complete_provenance(payload: Mapping[str, object], source_id: str) -> bool:
    evidence_items = payload.get("evidence")
    if not isinstance(evidence_items, (list, tuple)):
        return False
    return any(
        isinstance(evidence, Mapping)
        and evidence.get("source_id") == source_id
        and isinstance(evidence.get("locator"), str)
        and bool(evidence["locator"].strip())
        for evidence in evidence_items
    )


def _taxonomy_results(
    query: MemoryReferenceReadModel, gold: Mapping[str, GoldLabel]
) -> dict[str, dict]:
    results = {}
    for code, expected in gold.items():
        concept, correct = _returned_concept(query, code, expected)
        labels = concept.get("labels", []) if concept else []
        english_labels = [
            label.get("value")
            for label in labels
            if isinstance(label, Mapping) and label.get("language", "").casefold() == "en"
        ]
        results[code] = {
            "exact_match": correct,
            "returned_concept_id": concept.get("concept_id") if concept else None,
            "returned_label": english_labels[0] if len(english_labels) == 1 else None,
        }
    return results


def evaluate_gold_set(
    *,
    events: Iterable,
    query: MemoryReferenceReadModel,
    gold: Mapping[str, GoldLabel],
    source_id: str = OPENWATERS_SOURCE_ID,
) -> dict:
    """Compare source-reported codes and reference lookups with the pinned gold."""
    assertion_counts: Counter[str] = Counter()
    correct_counts: Counter[str] = Counter()
    signal_consistent_counts: Counter[str] = Counter()
    provenance_counts: Counter[str] = Counter()
    observation_digest = hashlib.sha256()
    total = correct = signal_consistent = provenance_complete = 0

    for payload in _matching_assertions(events, source_id):
        total += 1
        code, scheme_id, signal_consistent_for_row = _assertion_signal(payload)
        display_code = code if code is not None else "<missing>"
        assertion_counts[display_code] += 1
        signal_consistent += int(signal_consistent_for_row)
        signal_consistent_counts[display_code] += int(signal_consistent_for_row)
        has_provenance = _has_complete_provenance(payload, source_id)
        provenance_complete += int(has_provenance)
        provenance_counts[display_code] += int(has_provenance)

        expected = gold.get(code) if code is not None else None
        _concept, concept_matches_gold = (
            _returned_concept(query, code, expected) if expected is not None else (None, False)
        )
        row_correct = bool(
            expected is not None and signal_consistent_for_row and concept_matches_gold
        )
        correct += int(row_correct)
        correct_counts[display_code] += int(row_correct)

        digest_row = {
            "code": code,
            "scheme_id": scheme_id,
            "signal_consistent": signal_consistent_for_row,
            "mapping_correct": row_correct,
            "provenance_complete": has_provenance,
        }
        observation_digest.update(
            json.dumps(digest_row, sort_keys=True, separators=(",", ":")).encode("utf-8")
        )
        observation_digest.update(b"\n")

    taxonomy = _taxonomy_results(query, gold)
    taxonomy_correct = sum(result["exact_match"] for result in taxonomy.values())
    observed_codes = sorted(code for code in assertion_counts if code != "<missing>")
    code_results = []
    for code in sorted(assertion_counts):
        taxonomy_result = taxonomy.get(code, {})
        expected = gold.get(code)
        code_results.append(
            {
                "code": code,
                "assertions": assertion_counts[code],
                "correct_mappings": correct_counts[code],
                "signal_consistent_assertions": signal_consistent_counts[code],
                "provenance_complete_assertions": provenance_counts[code],
                "gold_label": expected.label if expected else None,
                "returned_concept_id": taxonomy_result.get("returned_concept_id"),
                "returned_label": taxonomy_result.get("returned_label"),
                "reference_concept_matches_gold": taxonomy_result.get("exact_match", False),
            }
        )

    mapping_accuracy = correct / total if total else None
    provenance_coverage = provenance_complete / total if total else None
    taxonomy_coverage = taxonomy_correct / len(gold) if gold else None
    return {
        "population": {
            "source_id": source_id,
            "predicate_iri": VEHICLE_REPORTED_CLASSIFICATION_CODE,
            "assertions": total,
            "distinct_codes": len(observed_codes),
            "observed_codes": observed_codes,
            "observation_sha256": observation_digest.hexdigest(),
        },
        "reference_taxonomy": {
            "codes_in_gold": len(gold),
            "exact_code_to_concept_matches": taxonomy_correct,
            "exact_match_rate": taxonomy_coverage,
            "target": 1.0,
            "target_met": taxonomy_coverage == 1.0,
        },
        "reported_code_mapping": {
            "correct_assertions": correct,
            "incorrect_assertions": total - correct,
            "accuracy": mapping_accuracy,
            "target": MAPPING_ACCURACY_TARGET,
            "target_met": (
                mapping_accuracy is not None and mapping_accuracy >= MAPPING_ACCURACY_TARGET
            ),
            "signal_consistent_assertions": signal_consistent,
            "signal_consistency": signal_consistent / total if total else None,
            "scope": (
                "exact mapping from the source-reported AIS code to the pinned ITU concept; "
                "does not validate the source's code against the vessel's physical type"
            ),
        },
        "provenance": {
            "complete_assertions": provenance_complete,
            "incomplete_assertions": total - provenance_complete,
            "coverage": provenance_coverage,
            "target": PROVENANCE_COVERAGE_TARGET,
            "target_met": provenance_coverage == PROVENANCE_COVERAGE_TARGET,
        },
        "by_code": code_results,
    }


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def run_evaluation(
    *,
    event_log: Path,
    reference_root: Path,
    gold_path: Path,
    output: Path,
    snapshot_id: str | None = None,
) -> dict:
    """Load pinned inputs, run the gold comparison, and write a portable report."""
    gold = read_gold_labels(gold_path)
    snapshot = read_reference_snapshot(reference_root, ITU_SOURCE_ID, snapshot_id)
    if snapshot.info.source_version != ITU_SOURCE_VERSION:
        raise ValueError(
            f"ITU snapshot version is {snapshot.info.source_version!r}; "
            f"expected {ITU_SOURCE_VERSION!r}"
        )
    query = MemoryReferenceReadModel([snapshot])
    metrics = evaluate_gold_set(events=EventLog(event_log).iter_all(), query=query, gold=gold)
    checks_passed = all(
        (
            metrics["reference_taxonomy"]["target_met"],
            metrics["reported_code_mapping"]["target_met"],
            metrics["reported_code_mapping"]["signal_consistency"] == 1.0,
            metrics["provenance"]["target_met"],
            metrics["population"]["assertions"] > 0,
        )
    )
    report = {
        "report_version": 1,
        "generated_at": datetime.now(UTC).isoformat(),
        "status": "pass" if checks_passed else "fail",
        "scope": {
            "gold_set": "manual transcription of official ITU-R M.1371-6 (02/2026), Table 51",
            "gold_set_independence": (
                "transcribed from the official PDF, not generated by the project DOCX parser; "
                "same ITU authority and edition, so this checks parser and mapping consistency"
            ),
            "limitations": [
                "does not verify that a source-reported AIS code matches a vessel's physical type",
                "does not estimate global vessel classification accuracy",
                "does not estimate crosswalk precision; all candidate links remain review-only",
                "covers Open Waters assertions in the configured local event log, not all vessels",
            ],
        },
        "environment": {
            "python": platform.python_version(),
            "platform": platform.platform(),
        },
        "gold_input": {
            "file": gold_path.name,
            "sha256": _sha256_file(gold_path),
            "code_count": len(gold),
            "source": "ITU-R M.1371-6 (02/2026), Table 51, pp. 111-115",
            "source_url": (
                "https://www.itu.int/dms_pubrec/itu-r/rec/m/R-REC-M.1371-6-202602-I%21%21PDF-E.pdf"
            ),
        },
        "reference_snapshot": {
            "snapshot_id": snapshot.info.id,
            "source_id": snapshot.info.source_id,
            "source_version": snapshot.info.source_version,
            "content_sha256": snapshot.info.content_sha256,
            "code_concepts": sum(
                concept.scheme_id == AIS_SCHEME_ID for concept in snapshot.concepts
            ),
        },
        "event_log": {"file": event_log.name},
        **metrics,
        "crosswalk_precision": {
            "value": None,
            "status": "not measured",
            "reason": "no independently adjudicated source-to-target crosswalk pairs are available",
        },
        "physical_vessel_classification_accuracy": {
            "value": None,
            "status": "not measured",
            "reason": "the gold set validates the ITU codebook, not vessel particulars",
        },
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return report


def main() -> int:
    """Run the independent codebook evaluation against configured local data."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--event-log", type=Path, default=production_event_log_path())
    parser.add_argument("--reference-root", type=Path, default=reference_path())
    parser.add_argument("--gold", type=Path, default=GOLD_PATH)
    parser.add_argument("--snapshot-id")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    try:
        report = run_evaluation(
            event_log=args.event_log.expanduser(),
            reference_root=args.reference_root.expanduser(),
            gold_path=args.gold,
            output=args.output,
            snapshot_id=args.snapshot_id,
        )
    except (FileNotFoundError, ValueError) as exc:
        parser.error(str(exc))
    mapping = report["reported_code_mapping"]
    provenance = report["provenance"]
    taxonomy = report["reference_taxonomy"]
    population = report["population"]
    print(
        f"{report['status']}: ITU concepts={taxonomy['exact_code_to_concept_matches']}/"
        f"{taxonomy['codes_in_gold']}; source assertions={population['assertions']}; "
        f"reported-code mapping={mapping['correct_assertions']}/{population['assertions']} "
        f"({mapping['accuracy']:.3%}); provenance={provenance['coverage']:.3%}; "
        f"codes={population['distinct_codes']}"
    )
    print(f"wrote {args.output}")
    return 0 if report["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
