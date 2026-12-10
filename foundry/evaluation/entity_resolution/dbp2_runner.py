"""Open-world DBP2.0 graph-alignment evaluation."""

from __future__ import annotations

import html
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from foundry.evaluation.entity_resolution.alignment import (
    AlignmentDataset,
    OpenWorldAlignmentDataset,
)
from foundry.evaluation.entity_resolution.alignment_runner import (
    DEFAULT_ALIGNMENT_METHODS,
    _build_token_index,
    _candidate_ids,
    _environment,
    _git_sha,
    _ontology_fingerprint,
    _peak_rss_mb,
    _score,
    _tokens,
)
from foundry.evaluation.entity_resolution.metrics import alignment_metrics, latency_metrics
from foundry.evaluation.entity_resolution.statistical_tests import bootstrap_estimate

OPEN_WORLD_DIRECTIONS = ("left_to_right", "right_to_left")
_METRIC_PATHS = {
    "hits_at_1": ("hits_at", "1"),
    "hits_at_5": ("hits_at", "5"),
    "hits_at_10": ("hits_at", "10"),
    "mean_reciprocal_rank": ("mean_reciprocal_rank",),
    "open_world_precision": ("open_world_precision",),
    "open_world_recall": ("open_world_recall",),
    "unmatched_rejection_rate": ("unmatched_rejection_rate",),
}


def _candidate_statistics(
    gold_targets: Mapping[str, str | None],
    source_index: Mapping[str, Any],
    target_records: Sequence[Any],
    *,
    max_posting_size: int,
    max_candidates_per_source: int,
) -> tuple[dict[str, Any], Mapping[str, frozenset[str]]]:
    """Measure retrieval over linked sources without treating absence as truth."""
    index, index_statistics = _build_token_index(
        target_records,
        max_posting_size=max_posting_size,
    )
    counts = []
    linked_sources = [source for source, target in gold_targets.items() if target is not None]
    unlinked_sources = [source for source, target in gold_targets.items() if target is None]
    linked_hits = 0
    unlinked_with_candidates = 0
    started = time.perf_counter()
    for source_id in sorted(gold_targets):
        candidates = _candidate_ids(
            source_index[source_id],
            index,
            max_candidates_per_source=max_candidates_per_source,
        )
        counts.append(len(candidates))
        target = gold_targets[source_id]
        if target is not None:
            linked_hits += target in candidates
        elif candidates:
            unlinked_with_candidates += 1
    elapsed = time.perf_counter() - started
    source_count = len(gold_targets)
    possible_pairs = len(source_index) * len(target_records)
    return (
        {
            **index_statistics,
            "candidate_recall": linked_hits / len(linked_sources) if linked_sources else None,
            "source_count": source_count,
            "linked_source_count": len(linked_sources),
            "unlinked_source_count": len(unlinked_sources),
            "candidate_count": sum(counts),
            "mean_candidates_per_source": sum(counts) / source_count if source_count else 0.0,
            "max_candidates_per_source_observed": max(counts, default=0),
            "unlinked_sources_with_candidates": unlinked_with_candidates,
            "unlinked_candidate_rate": (
                unlinked_with_candidates / len(unlinked_sources) if unlinked_sources else None
            ),
            "reduction_ratio": (1.0 - sum(counts) / possible_pairs if possible_pairs else None),
            "max_posting_size": max_posting_size,
            "max_candidates_per_source": max_candidates_per_source,
            "elapsed_seconds": elapsed,
            "throughput_sources_per_second": source_count / elapsed if elapsed else None,
        },
        index,
    )


def _rank_method(
    method: str,
    gold_targets: Mapping[str, str | None],
    source_index: Mapping[str, Any],
    target_index: Mapping[str, Any],
    index: Mapping[str, frozenset[str]],
    token_features: Mapping[str, frozenset[str]],
    *,
    top_k: int,
    max_candidates_per_source: int,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Rank one method for linked and explicitly unmatched source entities."""
    ranked: dict[str, tuple[str, ...]] = {}
    latency_samples = []
    started = time.perf_counter()
    for source_id in sorted(gold_targets):
        source_started = time.perf_counter()
        source = source_index[source_id]
        candidate_ids = _candidate_ids(
            source,
            index,
            max_candidates_per_source=max_candidates_per_source,
        )
        scored = sorted(
            (
                (
                    _score(
                        method,
                        source,
                        target_index[target_id],
                        token_features,
                    ),
                    target_id,
                )
                for target_id in candidate_ids
            ),
            key=lambda item: (-item[0], item[1]),
        )
        ranked[source_id] = tuple(target_id for _, target_id in scored[:top_k])
        latency_samples.append(time.perf_counter() - source_started)
    elapsed = time.perf_counter() - started
    return (
        alignment_metrics(ranked, gold_targets, hits_at=(1, 5, 10)),
        {
            "elapsed_seconds": elapsed,
            "throughput_sources_per_second": len(gold_targets) / elapsed if elapsed else None,
            **latency_metrics(latency_samples),
        },
    )


def _aggregate(
    fold_results: Sequence[Mapping[str, Any]],
    *,
    bootstrap_resamples: int,
) -> dict[str, Any]:
    """Summarize one setting/direction at fold level."""
    result: dict[str, Any] = {}
    for name, path in _METRIC_PATHS.items():
        values = []
        for fold in fold_results:
            value: Any = fold["alignment"]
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


def _run_direction(
    dataset: AlignmentDataset,
    *,
    direction: str,
    methods: Sequence[str],
    top_k: int,
    max_posting_size: int,
    max_candidates_per_source: int,
    bootstrap_resamples: int,
) -> dict[str, Any]:
    """Evaluate one setting in one direction across its official split."""
    source_records = dataset.left_records if direction == "left_to_right" else dataset.right_records
    target_records = dataset.right_records if direction == "left_to_right" else dataset.left_records
    source_index = dataset.left_index if direction == "left_to_right" else dataset.right_index
    target_index = dataset.right_index if direction == "left_to_right" else dataset.left_index
    fold_results = []
    for fold_number in sorted(dataset.folds):
        gold_targets = dataset.split_outcomes(fold_number, "test", direction=direction)
        candidate_generation, index = _candidate_statistics(
            gold_targets,
            source_index,
            target_records,
            max_posting_size=max_posting_size,
            max_candidates_per_source=max_candidates_per_source,
        )
        token_features = {
            record.record_id: _tokens(record) for record in (*source_records, *target_records)
        }
        method_results: dict[str, Any] = {}
        for method in ("B2", "B5"):
            if method in methods or (method == "B5" and "O0" in methods):
                metrics, timing = _rank_method(
                    method,
                    gold_targets,
                    source_index,
                    target_index,
                    index,
                    token_features,
                    top_k=top_k,
                    max_candidates_per_source=max_candidates_per_source,
                )
                method_results[method] = {
                    "status": "executed",
                    "source_method": method,
                    "alignment": metrics,
                    "timing": timing,
                    "ontology_components": [],
                }
        for method in methods:
            if method == "O0":
                method_results[method] = {
                    **method_results["B5"],
                    "source_method": "B5",
                    "equivalence_note": "O0 is the no-ontology control using the B5 feature path.",
                }
            elif method not in {"B2", "B5"}:
                method_results[method] = {
                    "status": "not_identifiable",
                    "source_method": None,
                    "reason": (
                        "DBP2.0 supplies no validated cross-vocabulary ontology mapping; "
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
                    "test_linked_sources": sum(
                        target is not None for target in gold_targets.values()
                    ),
                    "test_unlinked_sources": sum(
                        target is None for target in gold_targets.values()
                    ),
                },
                "candidate_generation": candidate_generation,
                "methods": method_results,
            }
        )

    results = {}
    for method in methods:
        if method_results[method]["status"] == "not_identifiable":
            results[method] = {
                "status": "not_identifiable",
                "folds": [
                    {
                        "fold": fold["fold"],
                        "status": "not_identifiable",
                        "reason": fold["methods"][method]["reason"],
                    }
                    for fold in fold_results
                ],
                "aggregate": {},
            }
            continue
        method_folds = [
            {
                "fold": fold["fold"],
                "counts": fold["counts"],
                "candidate_generation": fold["candidate_generation"],
                "alignment": fold["methods"][method]["alignment"],
                "timing": fold["methods"][method]["timing"],
                "status": fold["methods"][method]["status"],
            }
            for fold in fold_results
        ]
        results[method] = {
            "status": "executed",
            "folds": method_folds,
            "aggregate": _aggregate(
                method_folds,
                bootstrap_resamples=bootstrap_resamples,
            ),
        }
    return {"direction": direction, "results": results}


def run_dbp2_experiment(
    dataset: OpenWorldAlignmentDataset,
    *,
    methods: Sequence[str] = DEFAULT_ALIGNMENT_METHODS,
    top_k: int = 10,
    max_posting_size: int = 5_000,
    max_candidates_per_source: int = 200,
    bootstrap_resamples: int = 2_000,
) -> dict[str, Any]:
    """Run bounded open-world alignment over all DBP2.0 settings and directions."""
    if not methods:
        raise ValueError("at least one alignment method is required")
    unknown = set(methods) - set(DEFAULT_ALIGNMENT_METHODS)
    if unknown:
        raise ValueError(f"unsupported alignment methods: {sorted(unknown)}")
    started = time.perf_counter()
    direction_results: dict[str, dict[str, dict[str, Any]]] = {}
    for setting, setting_dataset in sorted(dataset.settings.items()):
        direction_results[setting] = {}
        for direction in OPEN_WORLD_DIRECTIONS:
            direction_results[setting][direction] = _run_direction(
                setting_dataset,
                direction=direction,
                methods=methods,
                top_k=top_k,
                max_posting_size=max_posting_size,
                max_candidates_per_source=max_candidates_per_source,
                bootstrap_resamples=bootstrap_resamples,
            )

    results: dict[str, Any] = {}
    for method in methods:
        executed_folds = []
        settings_payload: dict[str, Any] = {}
        for setting, directions in direction_results.items():
            settings_payload[setting] = {}
            for direction, payload in directions.items():
                method_payload = payload["results"][method]
                settings_payload[setting][direction] = method_payload
                if method_payload["status"] == "executed":
                    executed_folds.extend(method_payload["folds"])
        results[method] = {
            "status": "executed" if executed_folds else "not_identifiable",
            "settings": settings_payload,
            "aggregate": (
                _aggregate(executed_folds, bootstrap_resamples=bootstrap_resamples)
                if executed_folds
                else {}
            ),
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
            "track": "open_world_knowledge_graph_alignment",
            "settings": sorted(dataset.settings),
            "directions": list(OPEN_WORLD_DIRECTIONS),
            "candidate_set_shared_by_matching_methods": True,
            "max_posting_size": max_posting_size,
            "max_candidates_per_source": max_candidates_per_source,
            "top_k": top_k,
            "bootstrap_resamples": bootstrap_resamples,
            "randomness": "none; deterministic lexical ordering and fixed split files",
            "alignment_links_in_features": False,
            "unlinked_entities_in_features": False,
            "unmatched_gold_semantics": (
                "explicit split unlinked entity lists only; absence of an alignment link "
                "is never treated as unmatched truth"
            ),
            "ontology_ablation_status": (
                "O0 is executed as the no-ontology B5 control; O1-O7 are not_identifiable "
                "and not executed because no validated cross-vocabulary ontology mapping "
                "is supplied"
            ),
        },
        "dataset": {
            "name": dataset.name,
            "version": dataset.version,
            "settings": {
                setting: {
                    "left_record_count": len(setting_dataset.left_records),
                    "right_record_count": len(setting_dataset.right_records),
                    "alignment_link_count": len(setting_dataset.links),
                    "fold_count": len(setting_dataset.folds),
                }
                for setting, setting_dataset in sorted(dataset.settings.items())
            },
        },
        "results": results,
    }


def write_dbp2_csv(report: Mapping[str, Any], output_path: Path) -> None:
    """Write setting/direction/method aggregate rows for DBP2.0."""
    import csv

    output_path.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    for method, payload in sorted(report["results"].items()):
        for setting, directions in sorted(payload.get("settings", {}).items()):
            for direction, direction_payload in sorted(directions.items()):
                for metric, estimate in sorted(direction_payload.get("aggregate", {}).items()):
                    interval = estimate["confidence_interval_95"] or (None, None)
                    rows.append(
                        {
                            "dataset": report["dataset"]["name"],
                            "dataset_version": report["dataset"]["version"],
                            "setting": setting,
                            "direction": direction,
                            "method": method,
                            "metric": metric,
                            "mean": estimate["mean"],
                            "standard_deviation": estimate["standard_deviation"],
                            "ci95_lower": interval[0],
                            "ci95_upper": interval[1],
                            "sample_size": estimate["sample_size"],
                            "git_commit_sha": report["metadata"]["git_commit_sha"],
                            "ontology_contract_sha256": report["metadata"][
                                "ontology_contract_sha256"
                            ],
                        }
                    )
    with output_path.open("w", newline="", encoding="utf-8") as handle:
        fieldnames = list(rows[0]) if rows else ["dataset"]
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def write_dbp2_svg(report: Mapping[str, Any], output_path: Path) -> None:
    """Write a compact Hits@1/MRR plot for the macro open-world result."""
    width, height = 980, 620
    left, right, top, bottom = 95, 900, 80, 530
    colors = ["#1565c0", "#2e7d32", "#ef6c00", "#6a1b9a", "#00838f"]
    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}">',
        "<style>text{font-family:system-ui,sans-serif;fill:#263238} "
        ".axis{stroke:#455a64;stroke-width:1}.grid{stroke:#cfd8dc;stroke-width:1} "
        ".legend{font-size:12px}</style>",
        '<text x="55" y="35" font-size="18" font-weight="600">'
        "DBP2.0 open-world alignment performance</text>",
    ]
    for tick in range(0, 6):
        value = tick / 5
        x = left + value * (right - left)
        y = bottom - value * (bottom - top)
        lines.extend(
            [
                f'<line class="grid" x1="{x:.1f}" y1="{top}" x2="{x:.1f}" y2="{bottom}"/>',
                f'<line class="grid" x1="{left}" y1="{y:.1f}" x2="{right}" y2="{y:.1f}"/>',
                f'<text x="{x - 8:.1f}" y="{bottom + 22}" font-size="12">{value:.1f}</text>',
                f'<text x="{left - 30}" y="{y + 4:.1f}" font-size="12">{value:.1f}</text>',
            ]
        )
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
        aggregate = payload.get("aggregate", {})
        hits = aggregate.get("hits_at_1", {}).get("mean")
        mrr = aggregate.get("mean_reciprocal_rank", {}).get("mean")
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
