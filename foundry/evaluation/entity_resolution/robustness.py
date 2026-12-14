"""Deterministic robustness perturbations for entity-resolution experiments."""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from foundry.evaluation.entity_resolution.ontology_features import (
    OntologyContext,
)
from foundry.evaluation.entity_resolution.protocols import (
    EntityRecord,
    EvaluationDataset,
)


@dataclass(frozen=True)
class RobustnessSpec:
    """One controlled perturbation and its expected stress condition."""

    scenario_id: str
    description: str
    target: str


ROBUSTNESS_SPECS = (
    RobustnessSpec("missing_attributes", "Remove non-identifier attributes", "record features"),
    RobustnessSpec("typographical_errors", "Corrupt selected display names", "lexical features"),
    RobustnessSpec("multilingual_aliases", "Replace selected names with transliterations", "names"),
    RobustnessSpec("ambiguous_names", "Give selected records a shared surface name", "names"),
    RobustnessSpec(
        "identifier_corruption", "Corrupt selected identifier values", "identifier features"
    ),
    RobustnessSpec(
        "conflicting_source_records", "Introduce contradictory source attributes", "attributes"
    ),
    RobustnessSpec(
        "incomplete_ontology_coverage", "Remove selected ontology assertions", "ontology features"
    ),
    RobustnessSpec(
        "incorrect_ontology_mappings", "Replace one mapping with an incorrect alignment", "mappings"
    ),
    RobustnessSpec(
        "increasing_candidate_density", "Collapse blocking names into a common block", "blocking"
    ),
)


def _selected(index: int, seed: int) -> bool:
    """Select a stable, non-empty subset without changing gold labels."""
    return (index + seed) % 3 == 0


def _copy_attributes(record: EntityRecord) -> dict[str, Any]:
    """Copy nested identifier values before applying a feature perturbation."""
    attributes = dict(record.attributes)
    identifiers = attributes.get("identifiers")
    if isinstance(identifiers, Mapping):
        attributes["identifiers"] = {
            str(source): list(values) if isinstance(values, (list, tuple, set)) else [values]
            for source, values in identifiers.items()
        }
    return attributes


def _transliterate(value: str) -> str:
    """Return a deterministic Latin transliteration proxy for fixture stress tests."""
    normalized = unicodedata.normalize("NFKD", value)
    return "".join(character for character in normalized if not unicodedata.combining(character))


def _typo(value: str) -> str:
    """Apply one deterministic local typographical error."""
    if len(value) < 4:
        return value + "x"
    return value[: len(value) // 2] + value[len(value) // 2 + 1 :]


def perturb_dataset(
    dataset: EvaluationDataset,
    scenario_id: str,
    *,
    seed: int = 42,
) -> EvaluationDataset:
    """Return a feature-perturbed dataset while preserving independent gold."""
    known = {spec.scenario_id for spec in ROBUSTNESS_SPECS}
    if scenario_id not in known:
        raise ValueError(f"unknown robustness scenario: {scenario_id}")
    records: list[EntityRecord] = []
    for index, record in enumerate(dataset.records):
        if scenario_id == "incorrect_ontology_mappings":
            records.append(record)
            continue
        if not _selected(index, seed):
            records.append(record)
            continue
        attributes = _copy_attributes(record)
        name = str(attributes.get("name", ""))
        if scenario_id == "missing_attributes":
            for field in ("country", "manufacturer", "classification", "family", "variant"):
                attributes.pop(field, None)
        elif scenario_id == "typographical_errors":
            if name:
                attributes["name"] = _typo(name)
        elif scenario_id == "multilingual_aliases":
            if name:
                attributes["name"] = _transliterate(name)
        elif scenario_id == "ambiguous_names":
            attributes["name"] = "COMMON ENTITY"
        elif scenario_id == "identifier_corruption":
            identifiers = attributes.get("identifiers", {})
            if isinstance(identifiers, Mapping):
                attributes["identifiers"] = {
                    source: [f"{value}X" for value in values]
                    for source, values in identifiers.items()
                }
        elif scenario_id == "conflicting_source_records":
            if "manufacturer" in attributes:
                attributes["manufacturer"] = f"Conflicting {attributes['manufacturer']}"
            attributes["country"] = "ZZ"
        elif scenario_id == "incomplete_ontology_coverage":
            records.append(
                replace(
                    record,
                    attributes=attributes,
                    ontology_types=(),
                    relationships={},
                )
            )
            continue
        elif scenario_id == "increasing_candidate_density":
            attributes["name"] = "COMMON BLOCK"
        records.append(replace(record, attributes=attributes))
    return replace(dataset, records=tuple(records))


def perturb_context(
    context: OntologyContext, scenario_id: str, dataset: EvaluationDataset
) -> OntologyContext:
    """Return the context perturbation paired with a robustness scenario."""
    context = replace(context, record_index=dataset.record_index)
    if scenario_id != "incorrect_ontology_mappings":
        return context
    alignments = dict(context.concept_alignments)
    alignments["Vessel"] = ("Aircraft",)
    return replace(context, concept_alignments=alignments)


def _summary(report: Mapping[str, Any]) -> dict[str, Any]:
    """Keep robustness reports compact while retaining per-seed outcomes."""
    results = {}
    for method, payload in report["results"].items():
        runs = []
        for run in payload["runs"]:
            pairwise = run["test"]["pairwise"]
            candidate = run["test"]["candidate"]
            clustering = run["test"]["clustering"]
            runs.append(
                {
                    "precision": pairwise["precision"],
                    "recall": pairwise["recall"],
                    "candidate_recall": candidate["candidate_recall"],
                    "over_merge_rate": clustering["over_merge_rate"],
                    "cannot_link_violations": clustering["cannot_link_violations"],
                }
            )
        results[method] = {"aggregate": payload["aggregate"], "runs": runs}
    return results


def run_robustness_experiments(
    dataset: EvaluationDataset,
    *,
    config: Any,
    seeds: Sequence[int],
    ontology_context: OntologyContext,
) -> dict[str, Any]:
    """Run all deterministic robustness scenarios without leave-one-out expansion."""
    from dataclasses import replace as dataclass_replace

    from foundry.evaluation.entity_resolution.runner import run_experiment

    scenario_results: dict[str, Any] = {}
    robustness_config = dataclass_replace(config, include_leave_one_out=False)
    for spec in ROBUSTNESS_SPECS:
        perturbed = perturb_dataset(dataset, spec.scenario_id, seed=seeds[0])
        context = perturb_context(ontology_context, spec.scenario_id, perturbed)
        report = run_experiment(
            perturbed,
            config=robustness_config,
            seeds=seeds,
            ontology_context=context,
        )
        scenario_results[spec.scenario_id] = {
            "description": spec.description,
            "target": spec.target,
            "seed": seeds[0],
            "results": _summary(report),
        }
    note = (
        "Gold labels, clusters, and split assignments are unchanged; only "
        "feature inputs or mappings are perturbed."
    )
    return {
        "protocol_version": 1,
        "scenarios": scenario_results,
        "note": note,
    }
