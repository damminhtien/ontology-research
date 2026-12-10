"""Deterministic evaluation runner for graph-alignment benchmark releases."""

from __future__ import annotations

import html
import math
import resource
import sys
import time
from collections import defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from foundry.evaluation.entity_resolution.alignment import AlignmentDataset, AlignmentLink
from foundry.evaluation.entity_resolution.metrics import alignment_metrics, latency_metrics
from foundry.evaluation.entity_resolution.runner import (
    _environment,
    _git_sha,
    _ontology_fingerprint,
)
from foundry.evaluation.entity_resolution.statistical_tests import bootstrap_estimate

DEFAULT_ALIGNMENT_METHODS = (
    "B2",
    "B5",
    "O0",
    "O1",
    "O2",
    "O3",
    "O4",
    "O5",
    "O6",
    "O7",
)


def _peak_rss_mb() -> float:
    """Return process peak RSS in MiB on macOS and Linux."""
    value = float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    return value / (1024 * 1024) if sys.platform == "darwin" else value / 1024


def _percentile(values: Sequence[float], fraction: float) -> float | None:
    """Return an interpolated percentile for a non-empty numeric sequence."""
    if not values:
        return None
    ordered = sorted(float(value) for value in values)
    position = (len(ordered) - 1) * fraction
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def _tokens(record: Any) -> frozenset[str]:
    """Read parser-produced lexical features without interpreting graph truth."""
    values = record.attributes.get("alignment_tokens")
    if values is None:
        values = record.attributes.get("attribute_tokens", ())
    return frozenset(str(value) for value in values)


def _jaccard(left: frozenset[str], right: frozenset[str]) -> float:
    """Return a neutral score for missing lexical evidence."""
    if not left or not right:
        return 0.5
    return len(left & right) / len(left | right)


def _attribute_similarity(
    left: Any,
    right: Any,
    token_features: Mapping[str, frozenset[str]] | None = None,
) -> float:
    """Compare predicate-agnostic literal tokens for the B2 baseline."""
    if token_features is None:
        return _jaccard(_tokens(left), _tokens(right))
    return _jaccard(token_features[left.record_id], token_features[right.record_id])


def _degree_similarity(left: Any, right: Any) -> float:
    """Compare graph degree as a conventional structured feature."""
    left_degree = max(0, int(left.attributes.get("relation_degree", 0)))
    right_degree = max(0, int(right.attributes.get("relation_degree", 0)))
    return 1.0 / (1.0 + abs(math.log1p(left_degree) - math.log1p(right_degree)))


def _score(
    method: str,
    left: Any,
    right: Any,
    token_features: Mapping[str, frozenset[str]],
) -> float:
    """Score one candidate using a conventional feature-matched baseline."""
    attribute = _attribute_similarity(left, right, token_features)
    if method == "B2":
        return attribute
    if method == "B5" or method.startswith("O"):
        return 0.85 * attribute + 0.15 * _degree_similarity(left, right)
    raise ValueError(f"unsupported alignment method: {method}")


def _build_token_index(
    records: Sequence[Any],
    *,
    max_posting_size: int,
) -> tuple[Mapping[str, frozenset[str]], dict[str, int]]:
    """Build a bounded token index and drop overly common tokens."""
    if max_posting_size < 1:
        raise ValueError("max_posting_size must be positive")
    postings: dict[str, set[str]] = defaultdict(set)
    for record in records:
        for token in _tokens(record):
            postings[token].add(record.record_id)
    retained = {
        token: frozenset(record_ids)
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
    index: Mapping[str, frozenset[str]],
    *,
    tokens: frozenset[str] | None = None,
    max_candidates_per_source: int,
) -> tuple[str, ...]:
    """Return deterministic, bounded candidate IDs for one source entity."""
    if max_candidates_per_source < 1:
        raise ValueError("max_candidates_per_source must be positive")
    evidence: dict[str, int] = defaultdict(int)
    for token in tokens if tokens is not None else _tokens(record):
        for target_id in index.get(token, ()):
            evidence[target_id] += 1
    ordered = sorted(evidence, key=lambda target: (-evidence[target], target))
    return tuple(ordered[:max_candidates_per_source])


def _candidate_statistics(
    dataset: AlignmentDataset,
    test_links: Sequence[AlignmentLink],
    index: Mapping[str, frozenset[str]],
    *,
    left_index: Mapping[str, Any],
    token_features: Mapping[str, frozenset[str]],
    max_candidates_per_source: int,
    index_statistics: Mapping[str, int],
) -> dict[str, Any]:
    """Measure retrieval recall and bounded candidate density."""
    counts: list[int] = []
    hits = 0
    capped_sources = 0
    started = time.perf_counter()
    for left_id, right_id in test_links:
        candidates = _candidate_ids(
            left_index[left_id],
            index,
            tokens=token_features[left_id],
            max_candidates_per_source=max_candidates_per_source,
        )
        counts.append(len(candidates))
        hits += right_id in candidates
        capped_sources += len(candidates) == max_candidates_per_source
    elapsed = time.perf_counter() - started
    return {
        **index_statistics,
        "candidate_recall": hits / len(test_links) if test_links else None,
        "source_count": len(test_links),
        "candidate_count": sum(counts),
        "mean_candidates_per_source": (sum(counts) / len(counts) if counts else None),
        "p95_candidates_per_source": _percentile(counts, 0.95),
        "max_candidates_per_source_observed": max(counts, default=0),
        "capped_source_count": capped_sources,
        "max_candidates_per_source": max_candidates_per_source,
        "elapsed_seconds": elapsed,
        "throughput_sources_per_second": len(test_links) / elapsed if elapsed else None,
    }


def _rank_method(
    method: str,
    dataset: AlignmentDataset,
    test_links: Sequence[AlignmentLink],
    index: Mapping[str, frozenset[str]],
    *,
    left_index: Mapping[str, Any],
    right_index: Mapping[str, Any],
    token_features: Mapping[str, frozenset[str]],
    top_k: int,
    max_candidates_per_source: int,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Rank one method on an identical candidate set."""
    if top_k < 1:
        raise ValueError("top_k must be positive")
    ranked: dict[str, tuple[str, ...]] = {}
    gold = dict(test_links)
    latency_samples = []
    started = time.perf_counter()
    for left_id, _ in test_links:
        source_started = time.perf_counter()
        left = left_index[left_id]
        candidate_ids = _candidate_ids(
            left,
            index,
            tokens=token_features[left_id],
            max_candidates_per_source=max_candidates_per_source,
        )
        scored = sorted(
            (
                (_score(method, left, right_index[right_id], token_features), right_id)
                for right_id in candidate_ids
            ),
            key=lambda item: (-item[0], item[1]),
        )
        ranked[left_id] = tuple(right_id for _, right_id in scored[:top_k])
        latency_samples.append(time.perf_counter() - source_started)
    elapsed = time.perf_counter() - started
    metrics = alignment_metrics(ranked, gold, hits_at=(1, 5, 10))
    timing = {
        "elapsed_seconds": elapsed,
        "throughput_sources_per_second": len(test_links) / elapsed if elapsed else None,
        **latency_metrics(latency_samples),
    }
    return metrics, timing


def _aggregate(
    fold_results: Sequence[Mapping[str, Any]],
    method: str,
    *,
    bootstrap_resamples: int,
) -> dict[str, Any]:
    """Summarize fold-level estimates without treating pairs as independent folds."""
    paths = {
        "hits_at_1": ("alignment", "hits_at", "1"),
        "hits_at_5": ("alignment", "hits_at", "5"),
        "hits_at_10": ("alignment", "hits_at", "10"),
        "mean_reciprocal_rank": ("alignment", "mean_reciprocal_rank"),
    }
    result: dict[str, Any] = {}
    for name, path in paths.items():
        values = []
        for fold in fold_results:
            value: Any = fold["methods"][method]
            for part in path:
                value = value[part]
            if value is not None:
                values.append(float(value))
        result[name] = bootstrap_estimate(
            values,
            seed=42,
            resamples=bootstrap_resamples,
        ).to_dict()
    candidate_values = [
        float(fold["candidate_generation"]["candidate_recall"])
        for fold in fold_results
        if fold["candidate_generation"]["candidate_recall"] is not None
    ]
    result["candidate_recall"] = bootstrap_estimate(
        candidate_values,
        seed=42,
        resamples=bootstrap_resamples,
    ).to_dict()
    return result


def run_alignment_experiment(
    dataset: AlignmentDataset,
    *,
    methods: Sequence[str] = DEFAULT_ALIGNMENT_METHODS,
    top_k: int = 10,
    max_posting_size: int = 1_000,
    max_candidates_per_source: int = 1_000,
    bootstrap_resamples: int = 2_000,
) -> dict[str, Any]:
    """Run official-fold alignment metrics with a shared bounded candidate set."""
    if not methods:
        raise ValueError("at least one alignment method is required")
    unknown = set(methods) - set(DEFAULT_ALIGNMENT_METHODS)
    if unknown:
        raise ValueError(f"unsupported alignment methods: {sorted(unknown)}")
    started = time.perf_counter()
    left_records = dataset.left_records
    right_records = dataset.right_records
    left_index = dataset.left_index
    right_index = dataset.right_index
    token_features = {
        record.record_id: _tokens(record) for record in (*left_records, *right_records)
    }
    index, index_statistics = _build_token_index(
        right_records,
        max_posting_size=max_posting_size,
    )
    fold_results: list[dict[str, Any]] = []
    for fold_number in sorted(dataset.folds):
        test_links = dataset.split_links(fold_number, "test")
        candidate_generation = _candidate_statistics(
            dataset,
            test_links,
            index,
            max_candidates_per_source=max_candidates_per_source,
            left_index=left_index,
            token_features=token_features,
            index_statistics=index_statistics,
        )
        method_results: dict[str, Any] = {}
        base_results: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
        for method in ("B2", "B5"):
            if method in methods or (method == "B5" and "O0" in methods):
                base_results[method] = _rank_method(
                    method,
                    dataset,
                    test_links,
                    index,
                    left_index=left_index,
                    right_index=right_index,
                    token_features=token_features,
                    top_k=top_k,
                    max_candidates_per_source=max_candidates_per_source,
                )
        for method in methods:
            if method in {"B2", "B5"}:
                metrics, timing = base_results[method]
                method_results[method] = {
                    "status": "executed",
                    "source_method": method,
                    "alignment": metrics,
                    "timing": timing,
                    "ontology_components": [],
                }
                continue
            if method == "O0":
                metrics, timing = base_results["B5"]
                method_results[method] = {
                    "status": "executed",
                    "source_method": "B5",
                    "alignment": metrics,
                    "timing": timing,
                    "ontology_components": [],
                    "equivalence_note": "O0 is the no-ontology control using the B5 feature path.",
                }
                continue
            method_results[method] = {
                "status": "not_identifiable",
                "source_method": None,
                "reason": (
                    "OpenEA v2.0 provides no validated cross-vocabulary ontology mapping; "
                    "this semantic ablation is not identifiable and was not executed."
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
        fold_results.append(
            {
                "fold": fold_number,
                "counts": {
                    "train_links": len(dataset.split_links(fold_number, "train")),
                    "validation_links": len(dataset.split_links(fold_number, "validation")),
                    "test_links": len(test_links),
                },
                "candidate_generation": candidate_generation,
                "methods": method_results,
            }
        )

    executed_methods = {method for method in methods if method in {"B2", "B5", "O0"}}
    aggregate = {
        method: (
            _aggregate(
                fold_results,
                method,
                bootstrap_resamples=bootstrap_resamples,
            )
            if method in executed_methods
            else {}
        )
        for method in methods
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
            "track": "knowledge_graph_alignment",
            "official_folds": sorted(dataset.folds),
            "candidate_set_shared_by_matching_methods": True,
            "max_posting_size": max_posting_size,
            "max_candidates_per_source": max_candidates_per_source,
            "top_k": top_k,
            "bootstrap_resamples": bootstrap_resamples,
            "randomness": "none; deterministic lexical ordering and fixed fold files",
            "alignment_links_in_features": False,
            "open_world_rejection": (
                "not evaluated; OpenEA D-W-15K-V2 official links define a closed-world "
                "alignment test and do not provide unmatched gold outcomes"
            ),
            "ontology_ablation_status": (
                "O0 is executed as the no-ontology B5 control; O1-O7 are not_identifiable "
                "and not executed because no validated cross-vocabulary ontology mapping "
                "is supplied"
            ),
            "unavailable_conventional_methods": {
                "B0": "no authoritative cross-graph identifier is supplied",
                "B1": "v2.0 encoding intentionally removes name bias",
                "B3": "record-linkage model is not a graph-alignment implementation",
                "B4": "embedding dependency/model checkpoint is not frozen in this run",
            },
        },
        "dataset": {
            "name": dataset.name,
            "version": dataset.version,
            "left_record_count": len(left_records),
            "right_record_count": len(right_records),
            "alignment_link_count": len(dataset.links),
            "fold_count": len(dataset.folds),
        },
        "results": {
            method: {
                "folds": [
                    (
                        {
                            "fold": fold["fold"],
                            "alignment": fold["methods"][method]["alignment"],
                            "candidate_generation": fold["candidate_generation"],
                            "timing": fold["methods"][method]["timing"],
                            "status": fold["methods"][method]["status"],
                        }
                        if fold["methods"][method]["status"] == "executed"
                        else {
                            "fold": fold["fold"],
                            "status": fold["methods"][method]["status"],
                            "reason": fold["methods"][method]["reason"],
                        }
                    )
                    for fold in fold_results
                ],
                "aggregate": aggregate[method],
                "status": ("executed" if method in executed_methods else "not_identifiable"),
            }
            for method in methods
        },
    }


def write_alignment_csv(report: Mapping[str, Any], output_path: Path) -> None:
    """Write one machine-readable aggregate row per method and metric."""
    import csv

    output_path.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    for method, payload in sorted(report["results"].items()):
        if not payload.get("aggregate"):
            continue
        for metric, estimate in sorted(payload["aggregate"].items()):
            interval = estimate["confidence_interval_95"] or (None, None)
            rows.append(
                {
                    "dataset": report["dataset"]["name"],
                    "dataset_version": report["dataset"]["version"],
                    "method": method,
                    "metric": metric,
                    "mean": estimate["mean"],
                    "standard_deviation": estimate["standard_deviation"],
                    "ci95_lower": interval[0],
                    "ci95_upper": interval[1],
                    "sample_size": estimate["sample_size"],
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


def write_alignment_svg(report: Mapping[str, Any], output_path: Path) -> None:
    """Write a portable Hits@1/MRR comparison plot."""
    width, height = 980, 620
    left, right, top, bottom = 95, 900, 80, 530
    colors = ["#1565c0", "#2e7d32", "#ef6c00", "#6a1b9a", "#00838f", "#c62828"]
    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}">',
        "<style>text{font-family:system-ui,sans-serif;fill:#263238} "
        ".axis{stroke:#455a64;stroke-width:1}.grid{stroke:#cfd8dc;stroke-width:1} "
        ".legend{font-size:12px}</style>",
        '<text x="55" y="35" font-size="18" font-weight="600">'
        "OpenEA alignment performance by method</text>",
    ]
    for tick in range(0, 6):
        value = tick / 5
        x = left + value * (right - left)
        y = bottom - value * (bottom - top)
        lines.append(f'<line class="grid" x1="{x:.1f}" y1="{top}" x2="{x:.1f}" y2="{bottom}"/>')
        lines.append(f'<line class="grid" x1="{left}" y1="{y:.1f}" x2="{right}" y2="{y:.1f}"/>')
        lines.append(f'<text x="{x - 8:.1f}" y="{bottom + 22}" font-size="12">{value:.1f}</text>')
        lines.append(f'<text x="{left - 30}" y="{y + 4:.1f}" font-size="12">{value:.1f}</text>')
    lines.extend(
        [
            f'<line class="axis" x1="{left}" y1="{bottom}" x2="{right}" y2="{bottom}"/>',
            f'<line class="axis" x1="{left}" y1="{top}" x2="{left}" y2="{bottom}"/>',
            f'<text x="{(left + right) / 2 - 30}" y="{height - 20}" font-size="14">Hits@1</text>',
            (
                f'<text x="20" y="{(top + bottom) / 2}" font-size="14" '
                f'transform="rotate(-90 20 {(top + bottom) / 2})">MRR</text>'
            ),
        ]
    )
    for index, (method, payload) in enumerate(sorted(report["results"].items())):
        if payload.get("status") != "executed":
            continue
        aggregate = payload["aggregate"]
        hits = aggregate["hits_at_1"]["mean"]
        mrr = aggregate["mean_reciprocal_rank"]["mean"]
        if hits is None or mrr is None:
            continue
        x = left + float(hits) * (right - left)
        y = bottom - float(mrr) * (bottom - top)
        color = colors[index % len(colors)]
        lines.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="5" fill="{color}"/>')
        lines.append(
            f'<text x="{x + 8:.1f}" y="{y + 4:.1f}" class="legend">{html.escape(method)}</text>'
        )
    lines.append("</svg>")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
