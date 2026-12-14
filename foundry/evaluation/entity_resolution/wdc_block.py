"""Bounded candidate-generation evaluation for the WDC Block benchmark."""

from __future__ import annotations

import html
import resource
import sys
import time
from collections import defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from foundry.evaluation.entity_resolution.baselines import score_baseline
from foundry.evaluation.entity_resolution.metrics import candidate_metrics
from foundry.evaluation.entity_resolution.protocols import Candidate, EvaluationDataset, PairKey
from foundry.evaluation.entity_resolution.runner import (
    _environment,
    _git_sha,
    _ontology_fingerprint,
)
from foundry.evaluation.entity_resolution.statistical_tests import bootstrap_estimate
from foundry.identity import normalize_name

DEFAULT_WDC_BLOCK_METHODS = ("B2", "B5", "O0", "O1", "O2", "O3", "O4", "O5", "O6", "O7")


def _peak_rss_mb() -> float:
    """Return process peak RSS in MiB on macOS and Linux."""
    value = float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    return value / (1024 * 1024) if sys.platform == "darwin" else value / 1024


def _tokens(record: Any) -> frozenset[str]:
    """Build blocking tokens from non-gold product attributes only."""
    values = (
        record.attributes.get("name"),
        record.attributes.get("brand"),
        record.attributes.get("description"),
        record.attributes.get("price"),
        record.attributes.get("priceCurrency"),
    )
    tokens: set[str] = set()
    for value in values:
        if value in (None, ""):
            continue
        tokens.update(token for token in normalize_name(str(value)).split() if len(token) >= 3)
    return frozenset(tokens)


def _build_index(
    right_records: Sequence[Any],
    *,
    max_posting_size: int,
) -> tuple[Mapping[str, tuple[str, ...]], dict[str, int]]:
    """Build an inverted token index with a deterministic common-token cap."""
    if max_posting_size < 1:
        raise ValueError("max_posting_size must be positive")
    postings: dict[str, set[str]] = defaultdict(set)
    for record in right_records:
        for token in _tokens(record):
            postings[token].add(record.record_id)
    retained = {
        token: tuple(sorted(record_ids))
        for token, record_ids in postings.items()
        if len(record_ids) <= max_posting_size
    }
    return retained, {
        "token_count": len(postings),
        "retained_token_count": len(retained),
        "dropped_token_count": len(postings) - len(retained),
        "largest_retained_posting": max((len(value) for value in retained.values()), default=0),
    }


def _candidate_ids(
    record: Any,
    index: Mapping[str, tuple[str, ...]],
    *,
    max_candidates_per_source: int,
) -> tuple[tuple[str, int], ...]:
    """Return top-k right IDs ranked by shared blocking-token count."""
    if max_candidates_per_source < 1:
        raise ValueError("max_candidates_per_source must be positive")
    evidence: dict[str, int] = defaultdict(int)
    for token in _tokens(record):
        for target_id in index.get(token, ()):
            evidence[target_id] += 1
    ordered = sorted(evidence.items(), key=lambda item: (-item[1], item[0]))
    return tuple(ordered[:max_candidates_per_source])


def _generate_candidates(
    method: str,
    left_records: Sequence[Any],
    right_index: Mapping[str, Any],
    token_index: Mapping[str, tuple[str, ...]],
    *,
    max_candidates_per_source: int,
) -> tuple[Candidate, ...]:
    """Generate a bounded candidate set and score it with one conventional method."""
    candidates: list[Candidate] = []
    for left in left_records:
        for right_id, shared_tokens in _candidate_ids(
            left,
            token_index,
            max_candidates_per_source=max_candidates_per_source,
        ):
            right = right_index[right_id]
            score, features, evidence = score_baseline(method, left, right)
            features["blocking_token_overlap"] = min(1.0, shared_tokens / 10.0)
            candidates.append(
                Candidate(
                    left.record_id,
                    right.record_id,
                    score,
                    method,
                    features=features,
                    evidence=(*evidence, "bounded_token_block"),
                )
            )
    return tuple(candidates)


def _estimate_candidate_recall(
    candidates: Sequence[Candidate],
    truth_pairs: Sequence[PairKey],
    *,
    resamples: int,
) -> dict[str, Any]:
    """Bootstrap candidate recall over independent labeled test pairs."""
    candidate_pairs = {candidate.pair for candidate in candidates}
    values = [float(pair in candidate_pairs) for pair in truth_pairs]
    return bootstrap_estimate(values, seed=42, resamples=resamples).to_dict()


def run_wdc_block_experiment(
    dataset: EvaluationDataset,
    *,
    methods: Sequence[str] = DEFAULT_WDC_BLOCK_METHODS,
    max_posting_size: int = 200,
    max_candidates_per_source: int = 50,
    bootstrap_resamples: int = 2_000,
) -> dict[str, Any]:
    """Run blocking recall/reduction metrics without restricting candidates to labels."""
    if not methods:
        raise ValueError("at least one WDC Block method is required")
    unknown = set(methods) - set(DEFAULT_WDC_BLOCK_METHODS)
    if unknown:
        raise ValueError(f"unsupported WDC Block methods: {sorted(unknown)}")
    started = time.perf_counter()
    left_records = tuple(record for record in dataset.records if record.source_id.endswith("-a"))
    right_records = tuple(record for record in dataset.records if record.source_id.endswith("-b"))
    if not left_records or not right_records:
        raise ValueError("WDC Block requires non-empty table A and table B")
    right_index = {record.record_id: record for record in right_records}
    index_started = time.perf_counter()
    token_index, _index_statistics = _build_index(
        right_records,
        max_posting_size=max_posting_size,
    )
    index_elapsed = time.perf_counter() - index_started
    test_labels = dataset.labels_for_split("test")
    truth_pairs = tuple(label.pair for label in test_labels if label.label.value == "MATCH")
    possible_pairs = len(left_records) * len(right_records)
    executed = {method for method in methods if method in {"B2", "B5", "O0"}}
    results: dict[str, Any] = {}
    shared_candidates: dict[str, tuple[Candidate, ...]] = {}
    generation_elapsed: dict[str, float] = {}
    for method in ("B2", "B5"):
        if method not in executed and not (method == "B5" and "O0" in executed):
            continue
        generation_started = time.perf_counter()
        shared_candidates[method] = _generate_candidates(
            method,
            left_records,
            right_index,
            token_index,
            max_candidates_per_source=max_candidates_per_source,
        )
        generation_elapsed[method] = time.perf_counter() - generation_started
    for method in methods:
        source_method = "B5" if method == "O0" else method
        if method in {"B2", "B5", "O0"}:
            candidates = shared_candidates[source_method]
            metrics = candidate_metrics(
                candidates,
                truth_pairs,
                left_record_ids=[record.record_id for record in left_records],
                right_record_ids=[record.record_id for record in right_records],
                possible_pair_count=possible_pairs,
                elapsed_seconds=generation_elapsed[source_method],
            )
            metrics["candidate_recall_estimate"] = _estimate_candidate_recall(
                candidates,
                truth_pairs,
                resamples=bootstrap_resamples,
            )
            results[method] = {
                "status": "executed",
                "source_method": source_method,
                "candidate_generation": metrics,
                "index_elapsed_seconds": index_elapsed,
                "generation_elapsed_seconds": generation_elapsed[source_method],
                "ontology_components": [],
                "equivalence_note": (
                    "O0 is the no-ontology control using the B5 feature path."
                    if method == "O0"
                    else None
                ),
            }
            continue
        results[method] = {
            "status": "not_identifiable",
            "source_method": None,
            "candidate_generation": None,
            "reason": (
                "WDC Block supplies product attributes and blocking labels but no validated "
                "ontology assertions or cross-vocabulary mapping; this semantic ablation "
                "is not identifiable and was not executed."
            ),
            "ontology_components": [
                "type_compatibility",
                "taxonomic_similarity",
                "domain_range_compatibility",
                "relational_consistency",
                "temporal_compatibility",
                "constraint_compatibility",
                "evidence_quality",
            ],
        }
    return {
        "report_version": 1,
        "metadata": {
            "git_commit_sha": _git_sha(),
            "ontology_contract_sha256": _ontology_fingerprint(),
            "dataset_manifest": dict(dataset.manifest),
            "environment": _environment(),
            "random_seed": 0,
            "wall_time_seconds": time.perf_counter() - started,
            "peak_rss_mb": _peak_rss_mb(),
        },
        "protocol": {
            "track": "blocking",
            "candidate_set_is_full_cross_source_index": True,
            "max_posting_size": max_posting_size,
            "max_candidates_per_source": max_candidates_per_source,
            "bootstrap_resamples": bootstrap_resamples,
            "randomness": "none; deterministic token and ID ordering",
            "gold_cluster_ids_in_features": False,
            "ontology_ablation_status": (
                "O0 is executed as the no-ontology B5 control; O1-O7 are not_identifiable "
                "because WDC Block has no validated ontology mapping"
            ),
        },
        "dataset": {
            "name": dataset.name,
            "version": dataset.version,
            "table_a_records": len(left_records),
            "table_b_records": len(right_records),
            "test_positive_pairs": len(truth_pairs),
            "test_labeled_pairs": len(test_labels),
            "cartesian_pairs": possible_pairs,
        },
        "results": results,
    }


def write_wdc_block_csv(report: Mapping[str, Any], output_path: Path) -> None:
    """Write one machine-readable aggregate row per blocking method and metric."""
    import csv

    output_path.parent.mkdir(parents=True, exist_ok=True)
    rows: list[dict[str, Any]] = []
    for method, payload in sorted(report["results"].items()):
        metrics = payload.get("candidate_generation")
        if not isinstance(metrics, Mapping):
            continue
        for metric in ("candidate_recall", "reduction_ratio", "candidate_pairs", "recall_at_1"):
            value = metrics.get(metric)
            if value is None:
                continue
            rows.append(
                {
                    "dataset": report["dataset"]["name"],
                    "dataset_version": report["dataset"]["version"],
                    "method": method,
                    "metric": metric,
                    "value": value,
                    "git_commit_sha": report["metadata"]["git_commit_sha"],
                    "ontology_contract_sha256": report["metadata"]["ontology_contract_sha256"],
                    "random_seed": report["metadata"]["random_seed"],
                }
            )
    with output_path.open("w", newline="", encoding="utf-8") as handle:
        fieldnames = list(rows[0]) if rows else ["dataset"]
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def write_wdc_block_svg(report: Mapping[str, Any], output_path: Path) -> None:
    """Write a portable candidate-recall/reduction comparison plot."""
    width, height = 980, 620
    left, right, top, bottom = 100, 900, 85, 520
    methods = [method for method in ("B2", "B5", "O0") if report["results"].get(method)]
    colors = {"B2": "#1565c0", "B5": "#2e7d32", "O0": "#ef6c00"}
    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}">',
        "<style>text{font-family:system-ui,sans-serif;fill:#263238} "
        ".axis{stroke:#455a64;stroke-width:1}.grid{stroke:#cfd8dc;stroke-width:1}</style>",
        '<text x="55" y="35" font-size="18" font-weight="600">WDC Block candidate quality</text>',
    ]
    for tick in range(6):
        value = tick / 5
        y = bottom - value * (bottom - top)
        lines.append(f'<line class="grid" x1="{left}" y1="{y:.1f}" x2="{right}" y2="{y:.1f}"/>')
        lines.append(f'<text x="{left - 32}" y="{y + 4:.1f}" font-size="12">{value:.1f}</text>')
    lines.extend(
        [
            f'<line class="axis" x1="{left}" y1="{bottom}" x2="{right}" y2="{bottom}"/>',
            f'<line class="axis" x1="{left}" y1="{top}" x2="{left}" y2="{bottom}"/>',
            f'<text x="{(left + right) / 2 - 55}" y="{height - 20}" font-size="14">method</text>',
            f'<text x="20" y="{(top + bottom) / 2}" font-size="14" '
            f'transform="rotate(-90 20 {(top + bottom) / 2})">metric</text>',
        ]
    )
    bar_width = 48
    group_width = (right - left) / max(1, len(methods))
    for index, method in enumerate(methods):
        metrics = report["results"][method]["candidate_generation"]
        x = left + group_width * (index + 0.5)
        for offset, key in ((-bar_width / 2 - 3, "candidate_recall"), (3, "reduction_ratio")):
            value = float(metrics.get(key) or 0.0)
            bar_x = x + offset
            bar_y = bottom - value * (bottom - top)
            lines.append(
                f'<rect x="{bar_x:.1f}" y="{bar_y:.1f}" width="{bar_width / 2:.1f}" '
                f'height="{bottom - bar_y:.1f}" fill="{colors[method]}" opacity="'
                f'{0.65 if key == "candidate_recall" else 0.35}"/>'
            )
        lines.append(
            f'<text x="{x - 10:.1f}" y="{bottom + 22}" font-size="12">{html.escape(method)}</text>'
        )
    lines.extend(
        [
            '<rect x="700" y="50" width="12" height="12" fill="#455a64" opacity="0.65"/>',
            '<text x="718" y="60" font-size="12">candidate recall</text>',
            '<rect x="820" y="50" width="12" height="12" fill="#455a64" opacity="0.35"/>',
            '<text x="838" y="60" font-size="12">reduction ratio</text>',
            "</svg>",
        ]
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
