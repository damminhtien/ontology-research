#!/usr/bin/env python3
"""Run the unified, offline-first ontology-aware ER evaluation protocol."""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if REPO_ROOT.as_posix() not in sys.path:
    sys.path.insert(0, REPO_ROOT.as_posix())

from foundry.evaluation.entity_resolution.alignment_runner import (  # noqa: E402
    run_alignment_experiment,
    write_alignment_csv,
    write_alignment_svg,
)
from foundry.evaluation.entity_resolution.baselines import adapter_status  # noqa: E402
from foundry.evaluation.entity_resolution.datasets import (  # noqa: E402
    DatasetUnavailable,
    list_manifests,
    load_named_dataset,
    read_manifest,
)
from foundry.evaluation.entity_resolution.dbp2_runner import (  # noqa: E402
    run_dbp2_experiment,
    write_dbp2_csv,
    write_dbp2_svg,
)
from foundry.evaluation.entity_resolution.ontology_features import AblationLevel  # noqa: E402
from foundry.evaluation.entity_resolution.plots import (  # noqa: E402
    write_pareto_svg,
    write_pr_svg,
)
from foundry.evaluation.entity_resolution.runner import (  # noqa: E402
    DEFAULT_FEBRL4_DIRECTORY,
    DEFAULT_MANIFEST_DIRECTORY,
    EvaluationConfig,
    compact_report,
    run_named_experiment,
    run_named_robustness_experiments,
)
from foundry.evaluation.entity_resolution.wdc_block import (  # noqa: E402
    run_wdc_block_experiment,
    write_wdc_block_csv,
    write_wdc_block_svg,
)


def _parse_seeds(value: str) -> tuple[int, ...]:
    """Parse a comma-separated non-empty seed list."""
    seeds = tuple(int(item.strip()) for item in value.split(",") if item.strip())
    if not seeds:
        raise argparse.ArgumentTypeError("at least one seed is required")
    return seeds


def _write_csv(report: dict, output_path: Path) -> None:
    """Write one row per method and aggregate metric."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    for method, payload in sorted(report["results"].items()):
        for metric, estimate in sorted(payload.get("aggregate", {}).items()):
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
                }
            )
    with output_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]) if rows else ["dataset"])
        writer.writeheader()
        writer.writerows(rows)


def _list_datasets(directory: Path) -> int:
    """Print manifest inventory without touching raw data."""
    for manifest in list_manifests(directory):
        print(f"{manifest.name}\t{manifest.version}\t{manifest.status}")
    for method, status in sorted(adapter_status().items()):
        print(f"adapter:{method}\t{status['dependency']}\t{status['status']}")
    return 0


def _main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", default="vehicle_reference_er_bench")
    parser.add_argument("--manifest-directory", type=Path, default=DEFAULT_MANIFEST_DIRECTORY)
    parser.add_argument("--febrl4-directory", type=Path, default=DEFAULT_FEBRL4_DIRECTORY)
    parser.add_argument(
        "--data-directory",
        type=Path,
        default=None,
        help="directory containing extracted external benchmark files",
    )
    parser.add_argument("--output", type=Path, default=None)
    parser.add_argument("--csv-output", type=Path, default=None)
    parser.add_argument("--pareto-svg", type=Path, default=None)
    parser.add_argument("--pr-svg", type=Path, default=None)
    parser.add_argument("--alignment-svg", type=Path, default=None)
    parser.add_argument("--dbp2-svg", type=Path, default=None)
    parser.add_argument("--wdc-block-svg", type=Path, default=None)
    parser.add_argument("--alignment-top-k", type=int, default=10)
    parser.add_argument("--alignment-max-posting-size", type=int, default=1_000)
    parser.add_argument("--alignment-max-candidates", type=int, default=1_000)
    parser.add_argument("--dbp2-max-posting-size", type=int, default=5_000)
    parser.add_argument("--dbp2-max-candidates", type=int, default=200)
    parser.add_argument("--wdc-block-max-posting-size", type=int, default=200)
    parser.add_argument("--wdc-block-k", type=int, default=50)
    parser.add_argument("--seeds", type=_parse_seeds, default=(42, 43, 44, 45, 46))
    parser.add_argument("--precision-target", type=float, default=0.95)
    parser.add_argument("--bootstrap-resamples", type=int, default=2_000)
    parser.add_argument(
        "--compact-report",
        action="store_true",
        help="omit repeated per-pair payloads and sample dense curves in JSON",
    )
    parser.add_argument("--baseline-method", choices=("B2", "B5"), default="B2")
    parser.add_argument(
        "--candidate-mode",
        choices=("shared", "end_to_end"),
        default="end_to_end",
        help="share candidates for matching-only comparisons or measure end-to-end generation",
    )
    parser.add_argument(
        "--feature-matched-control",
        action="store_true",
        help="run FM0 with ontology inputs encoded as ordinary structured features",
    )
    parser.add_argument(
        "--leave-one-out",
        action="store_true",
        help="run O7 leave-one-component-out ablations in addition to O0-O7",
    )
    parser.add_argument(
        "--robustness",
        action="store_true",
        help="run deterministic feature and ontology perturbation scenarios",
    )
    parser.add_argument("--list-datasets", action="store_true")
    args = parser.parse_args()
    if args.list_datasets:
        return _list_datasets(args.manifest_directory)
    default_root = REPO_ROOT / "build" / "entity-resolution" / args.dataset
    output = args.output or default_root / "report.json"
    csv_output = args.csv_output or default_root / "report.csv"
    manifest_path = args.manifest_directory / f"{args.dataset}.json"
    try:
        loader = read_manifest(manifest_path).raw.get("loader")
        is_alignment_dataset = isinstance(loader, dict) and loader.get("kind") == "openea_alignment"
        is_dbp2_dataset = isinstance(loader, dict) and loader.get("kind") == "dbp2_alignment"
        is_wdc_block_dataset = isinstance(loader, dict) and loader.get("kind") == "wdc_block"
    except DatasetUnavailable as exc:
        parser.error(str(exc))
    if is_alignment_dataset:
        try:
            dataset = load_named_dataset(
                args.dataset,
                manifest_directory=args.manifest_directory,
                data_directory=args.data_directory,
            )
            if not hasattr(dataset, "folds"):
                raise ValueError(f"{args.dataset} did not load as an alignment dataset")
            report = run_alignment_experiment(
                dataset,
                top_k=args.alignment_top_k,
                max_posting_size=args.alignment_max_posting_size,
                max_candidates_per_source=args.alignment_max_candidates,
                bootstrap_resamples=args.bootstrap_resamples,
            )
        except (DatasetUnavailable, ValueError) as exc:
            parser.error(str(exc))
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        write_alignment_csv(report, csv_output)
        alignment_svg = args.alignment_svg or default_root / "alignment.svg"
        write_alignment_svg(report, alignment_svg)
        print(f"wrote {output}")
        for method, payload in sorted(report["results"].items()):
            aggregate = payload["aggregate"]
            if not aggregate:
                print(f"{method}: status={payload['status']}")
                continue
            print(
                f"{method}: hits@1={aggregate['hits_at_1']['mean']!s} "
                f"mrr={aggregate['mean_reciprocal_rank']['mean']!s} "
                f"candidate_recall={aggregate['candidate_recall']['mean']!s}"
            )
        return 0
    if is_dbp2_dataset:
        try:
            dataset = load_named_dataset(
                args.dataset,
                manifest_directory=args.manifest_directory,
                data_directory=args.data_directory,
            )
            if not hasattr(dataset, "settings"):
                raise ValueError(f"{args.dataset} did not load as an open-world alignment dataset")
            report = run_dbp2_experiment(
                dataset,
                top_k=args.alignment_top_k,
                max_posting_size=args.dbp2_max_posting_size,
                max_candidates_per_source=args.dbp2_max_candidates,
                bootstrap_resamples=args.bootstrap_resamples,
            )
        except (DatasetUnavailable, ValueError) as exc:
            parser.error(str(exc))
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        write_dbp2_csv(report, csv_output)
        dbp2_svg = args.dbp2_svg or default_root / "alignment.svg"
        write_dbp2_svg(report, dbp2_svg)
        print(f"wrote {output}")
        for method, payload in sorted(report["results"].items()):
            aggregate = payload["aggregate"]
            if not aggregate:
                print(f"{method}: status={payload['status']}")
                continue
            print(
                f"{method}: hits@1={aggregate['hits_at_1']['mean']!s} "
                f"mrr={aggregate['mean_reciprocal_rank']['mean']!s} "
                f"open_world_precision={aggregate['open_world_precision']['mean']!s} "
                f"unmatched_rejection={aggregate['unmatched_rejection_rate']['mean']!s}"
            )
        return 0
    if is_wdc_block_dataset:
        try:
            dataset = load_named_dataset(
                args.dataset,
                manifest_directory=args.manifest_directory,
                data_directory=args.data_directory,
            )
            if not hasattr(dataset, "labels_for_split"):
                raise ValueError(f"{args.dataset} did not load as an ER dataset")
            report = run_wdc_block_experiment(
                dataset,
                max_posting_size=args.wdc_block_max_posting_size,
                max_candidates_per_source=args.wdc_block_k,
                bootstrap_resamples=args.bootstrap_resamples,
            )
        except (DatasetUnavailable, ValueError) as exc:
            parser.error(str(exc))
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        write_wdc_block_csv(report, csv_output)
        wdc_block_svg = args.wdc_block_svg or default_root / "blocking.svg"
        write_wdc_block_svg(report, wdc_block_svg)
        print(f"wrote {output}")
        for method, payload in sorted(report["results"].items()):
            metrics = payload.get("candidate_generation")
            if not metrics:
                print(f"{method}: status={payload['status']}")
                continue
            print(
                f"{method}: candidate_recall={metrics['candidate_recall']!s} "
                f"reduction_ratio={metrics['reduction_ratio']!s} "
                f"candidate_pairs={metrics['candidate_pairs']!s}"
            )
        return 0
    pareto_svg = args.pareto_svg or default_root / "pareto.svg"
    pr_svg = args.pr_svg or default_root / "precision-recall.svg"
    config = EvaluationConfig(
        baseline_method=args.baseline_method,
        ontology_levels=tuple(AblationLevel),
        precision_target=args.precision_target,
        bootstrap_resamples=args.bootstrap_resamples,
        include_leave_one_out=args.leave_one_out,
        candidate_mode=args.candidate_mode,
        feature_matched_control=args.feature_matched_control,
    )
    try:
        report = run_named_experiment(
            args.dataset,
            manifest_directory=args.manifest_directory,
            febrl4_directory=args.febrl4_directory,
            data_directory=args.data_directory,
            config=config,
            seeds=args.seeds,
        )
        if args.robustness:
            report["robustness"] = run_named_robustness_experiments(
                args.dataset,
                manifest_directory=args.manifest_directory,
                febrl4_directory=args.febrl4_directory,
                data_directory=args.data_directory,
                config=config,
                seeds=args.seeds,
            )
    except (DatasetUnavailable, ValueError) as exc:
        parser.error(str(exc))
    output.parent.mkdir(parents=True, exist_ok=True)
    serialized = compact_report(report) if args.compact_report else report
    output.write_text(json.dumps(serialized, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    _write_csv(report, csv_output)
    write_pareto_svg(report, pareto_svg)
    write_pr_svg(report, pr_svg)
    print(f"wrote {output}")
    for method, payload in sorted(report["results"].items()):
        if payload.get("status") != "executed" and not payload.get("runs"):
            print(f"{method}: status={payload.get('status', 'unknown')}")
            continue
        run = payload["runs"][-1]
        pairwise = run["test"]["pairwise"]
        clustering = run["test"]["clustering"]
        print(
            f"{method}: precision={pairwise['precision']!s} recall={pairwise['recall']!s} "
            f"candidate_recall={run['test']['candidate']['candidate_recall']!s} "
            f"over_merge_rate={clustering['over_merge_rate']!s} "
            f"cannot_link_violations={clustering['cannot_link_violations']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
