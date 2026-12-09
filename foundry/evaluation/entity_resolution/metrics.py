"""Accuracy, candidate, clustering, fusion, and selective-risk metrics."""

from __future__ import annotations

import itertools
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from typing import Any

from foundry.evaluation.entity_resolution.protocols import (
    Candidate,
    Decision,
    PairKey,
    Prediction,
    canonical_pair,
)


def _f_score(precision: float | None, recall: float | None, beta: float) -> float | None:
    """Compute an F-score while preserving undefined empty cases."""
    if precision is None or recall is None or precision + recall == 0.0:
        return 0.0 if precision == 0.0 and recall == 0.0 else None
    beta_squared = beta * beta
    return (1.0 + beta_squared) * precision * recall / (beta_squared * precision + recall)


def _confusion(
    predicted_pairs: Collection[PairKey],
    truth_pairs: Collection[PairKey],
    universe: Collection[PairKey],
) -> tuple[int, int, int, int]:
    """Return true-positive, false-positive, false-negative, true-negative counts."""
    predicted = set(predicted_pairs)
    truth = set(truth_pairs)
    all_pairs = set(universe) | predicted | truth
    true_positive = len(predicted & truth)
    false_positive = len(predicted - truth)
    false_negative = len(truth - predicted)
    true_negative = len(all_pairs - predicted - truth)
    return true_positive, false_positive, false_negative, true_negative


def _pr_curve(
    scores: Sequence[tuple[float, bool]],
) -> tuple[list[dict[str, float | int]], float | None]:
    """Build a descending-threshold PR curve in one sorted sweep."""
    if not scores:
        return [], None
    ordered = sorted(scores, key=lambda item: -item[0])
    actual_positive = sum(label for _, label in ordered)
    points: list[dict[str, float | int]] = []
    previous_recall = 0.0
    area = 0.0
    true_positive = 0
    false_positive = 0
    index = 0
    while index < len(ordered):
        threshold = ordered[index][0]
        while index < len(ordered) and ordered[index][0] == threshold:
            if ordered[index][1]:
                true_positive += 1
            else:
                false_positive += 1
            index += 1
        predicted = true_positive + false_positive
        precision = true_positive / predicted if predicted else 1.0
        recall = true_positive / actual_positive if actual_positive else None
        if recall is None:
            continue
        area += max(0.0, recall - previous_recall) * precision
        previous_recall = max(previous_recall, recall)
        points.append(
            {
                "threshold": threshold,
                "precision": precision,
                "recall": recall,
                "predicted_positives": predicted,
            }
        )
    return points, area if points else None


def _recall_at_precision(curve: Sequence[Mapping[str, float | int]], target: float) -> float | None:
    """Return the best observed recall whose precision meets a target."""
    eligible = [float(point["recall"]) for point in curve if float(point["precision"]) >= target]
    return max(eligible) if eligible else None


def _precision_at_recall(curve: Sequence[Mapping[str, float | int]], target: float) -> float | None:
    """Return the best observed precision whose recall meets a target."""
    eligible = [float(point["precision"]) for point in curve if float(point["recall"]) >= target]
    return max(eligible) if eligible else None


def pairwise_metrics(
    predictions: Iterable[Prediction],
    truth_pairs: Collection[PairKey],
    *,
    universe: Iterable[PairKey] | None = None,
    precision_targets: Sequence[float] = (0.95, 0.99, 0.999),
) -> dict[str, Any]:
    """Compute precision-first pair metrics with an explicit evaluation universe."""
    prediction_list = tuple(predictions)
    predicted_pairs = {
        prediction.pair for prediction in prediction_list if prediction.decision == Decision.MATCH
    }
    score_by_pair = {prediction.pair: prediction.score for prediction in prediction_list}
    all_pairs = set(universe or ()) | set(truth_pairs) | set(score_by_pair)
    true_positive, false_positive, false_negative, true_negative = _confusion(
        predicted_pairs, truth_pairs, all_pairs
    )
    predicted_count = true_positive + false_positive
    actual_count = true_positive + false_negative
    precision = true_positive / predicted_count if predicted_count else None
    recall = true_positive / actual_count if actual_count else None
    curve, auprc = _pr_curve(
        [(score_by_pair.get(pair, 0.0), pair in truth_pairs) for pair in sorted(all_pairs)]
    )
    review_count = sum(prediction.decision == Decision.REVIEW for prediction in prediction_list)
    conflict_count = sum(prediction.decision == Decision.CONFLICT for prediction in prediction_list)
    return {
        "true_positives": true_positive,
        "false_positives": false_positive,
        "false_negatives": false_negative,
        "true_negatives": true_negative,
        "predicted_matches": predicted_count,
        "actual_matches": actual_count,
        "precision": precision,
        "recall": recall,
        "f1": _f_score(precision, recall, 1.0),
        "f0_5": _f_score(precision, recall, 0.5),
        "auprc": auprc,
        "recall_at_fixed_precision": {
            str(target): _recall_at_precision(curve, target) for target in precision_targets
        },
        "precision_at_fixed_recall": {
            str(target): _precision_at_recall(curve, target) for target in (0.5, 0.8, 0.95)
        },
        "abstention_rate": (
            (review_count + conflict_count) / len(prediction_list) if prediction_list else 0.0
        ),
        "review_count": review_count,
        "conflict_count": conflict_count,
        "evaluated_pairs": len(all_pairs),
        "pr_curve": curve,
    }


def precision_coverage_curve(
    predictions: Iterable[Prediction],
    truth_pairs: Collection[PairKey],
    *,
    universe: Iterable[PairKey] | None = None,
) -> list[dict[str, float | int]]:
    """Return selective precision/risk points as score coverage increases."""
    prediction_list = tuple(predictions)
    all_pairs = set(universe or ()) | set(truth_pairs) | {item.pair for item in prediction_list}
    by_pair = {item.pair: item for item in prediction_list}
    ordered = sorted(
        all_pairs,
        key=lambda pair: (
            -by_pair.get(pair, Prediction(*pair, 0.0, Decision.REVIEW, "coverage")).score,
            pair,
        ),
    )
    positives = set(truth_pairs)
    points = []
    true_positive = 0
    for count, pair in enumerate(ordered, start=1):
        true_positive += pair in positives
        precision = true_positive / count
        points.append(
            {
                "coverage": count / len(ordered) if ordered else 0.0,
                "precision": precision,
                "risk": 1.0 - precision,
                "accepted_pairs": count,
            }
        )
    return points


def candidate_metrics(
    candidates: Iterable[Candidate],
    truth_pairs: Collection[PairKey],
    *,
    left_record_ids: Collection[str],
    right_record_ids: Collection[str],
    possible_pair_count: int | None = None,
    recall_at_k: Sequence[int] = (1, 5, 10),
    elapsed_seconds: float | None = None,
    peak_rss_bytes: int | None = None,
) -> dict[str, Any]:
    """Measure candidate recall, top-k recall, reduction, and resource cost."""
    candidate_list = tuple(candidates)
    candidate_pairs = {candidate.pair for candidate in candidate_list}
    truth = set(truth_pairs)
    left_set = set(left_record_ids)
    right_set = set(right_record_ids)
    inferred_possible_pairs = (
        len(left_set) * (len(left_set) - 1) // 2
        if left_set == right_set
        else len(left_set) * len(right_set)
    )
    possible_pairs = (
        possible_pair_count if possible_pair_count is not None else inferred_possible_pairs
    )
    by_left: dict[str, list[Candidate]] = defaultdict(list)
    for candidate in candidate_list:
        left, right = candidate.pair
        if left in left_set:
            by_left[left].append(candidate)
        elif right in left_set:
            by_left[right].append(candidate)
    true_by_left: dict[str, set[PairKey]] = defaultdict(set)
    for pair in truth:
        left, right = pair
        if left in left_set:
            true_by_left[left].add(pair)
        elif right in left_set:
            true_by_left[right].add(pair)
    result: dict[str, Any] = {
        "candidate_pairs": len(candidate_pairs),
        "true_pairs": len(truth),
        "candidate_recall": len(candidate_pairs & truth) / len(truth) if truth else None,
        "reduction_ratio": 1.0 - len(candidate_pairs) / possible_pairs if possible_pairs else None,
        "candidates_per_source_record": len(candidate_pairs) / len(left_set) if left_set else 0.0,
        "candidate_generation_throughput": (
            len(candidate_pairs) / elapsed_seconds
            if elapsed_seconds is not None and elapsed_seconds > 0
            else None
        ),
        "peak_rss_bytes": peak_rss_bytes,
    }
    for k in recall_at_k:
        hits = 0
        for left, true_pairs in true_by_left.items():
            ordered = sorted(by_left.get(left, ()), key=lambda item: (-item.score, item.pair))[:k]
            if true_pairs & {candidate.pair for candidate in ordered}:
                hits += 1
        result[f"recall_at_{k}"] = hits / len(true_by_left) if true_by_left else None
    return result


def _pairwise_partition_metrics(
    predicted_clusters: Mapping[str, str],
    truth_clusters: Mapping[str, str],
    record_ids: Collection[str],
) -> dict[str, float | int | None]:
    """Score two partitions using pairwise co-membership."""
    pairs = list(itertools.combinations(sorted(record_ids), 2))
    predicted = {
        pair for pair in pairs if predicted_clusters[pair[0]] == predicted_clusters[pair[1]]
    }
    truth = {pair for pair in pairs if truth_clusters[pair[0]] == truth_clusters[pair[1]]}
    tp, fp, fn, tn = _confusion(predicted, truth, pairs)
    precision = tp / (tp + fp) if tp + fp else None
    recall = tp / (tp + fn) if tp + fn else None
    return {
        "true_positives": tp,
        "false_positives": fp,
        "false_negatives": fn,
        "true_negatives": tn,
        "precision": precision,
        "recall": recall,
        "f1": _f_score(precision, recall, 1.0),
    }


def clustering_metrics(
    predicted_clusters: Mapping[str, str],
    truth_clusters: Mapping[str, str],
    *,
    predictions: Iterable[Prediction] = (),
    cannot_link_pairs: Collection[PairKey] = (),
) -> dict[str, Any]:
    """Measure final partition quality, contamination, and transitive errors."""
    record_ids = set(truth_clusters)
    if set(predicted_clusters) != record_ids:
        raise ValueError("predicted and gold cluster maps must cover the same records")
    pairwise = _pairwise_partition_metrics(predicted_clusters, truth_clusters, record_ids)
    predicted_members: dict[str, set[str]] = defaultdict(set)
    truth_members: dict[str, set[str]] = defaultdict(set)
    for record_id in sorted(record_ids):
        predicted_members[predicted_clusters[record_id]].add(record_id)
        truth_members[truth_clusters[record_id]].add(record_id)
    b3_precision = []
    b3_recall = []
    for record_id in sorted(record_ids):
        predicted = predicted_members[predicted_clusters[record_id]]
        truth = truth_members[truth_clusters[record_id]]
        overlap = len(predicted & truth)
        b3_precision.append(overlap / len(predicted))
        b3_recall.append(overlap / len(truth))
    contaminated = [
        len({truth_clusters[record_id] for record_id in members})
        for members in predicted_members.values()
        if len(members) > 1
    ]
    split_truth = sum(
        len({predicted_clusters[record_id] for record_id in members}) > 1
        for members in truth_members.values()
    )
    cannot_link_violations = sum(
        predicted_clusters[left] == predicted_clusters[right] for left, right in cannot_link_pairs
    )
    direct_pairs = {
        prediction.pair for prediction in predictions if prediction.decision == Decision.MATCH
    }
    false_cluster_pairs = {
        canonical_pair(left, right)
        for left, right in itertools.combinations(sorted(record_ids), 2)
        if predicted_clusters[left] == predicted_clusters[right]
        and truth_clusters[left] != truth_clusters[right]
    }
    return {
        "pairwise": pairwise,
        "b3_precision": sum(b3_precision) / len(b3_precision) if b3_precision else None,
        "b3_recall": sum(b3_recall) / len(b3_recall) if b3_recall else None,
        "b3_f1": _f_score(
            sum(b3_precision) / len(b3_precision) if b3_precision else None,
            sum(b3_recall) / len(b3_recall) if b3_recall else None,
            1.0,
        ),
        "exact_cluster_recovery": sorted(sorted(members) for members in predicted_members.values())
        == sorted(sorted(members) for members in truth_members.values()),
        "over_merge_rate": (
            sum(value > 1 for value in contaminated) / len(predicted_members)
            if predicted_members
            else 0.0
        ),
        "under_merge_rate": split_truth / len(truth_members) if truth_members else 0.0,
        "cannot_link_violations": cannot_link_violations,
        "largest_contaminated_cluster": max(contaminated, default=1),
        "incorrect_pairwise_co_memberships_from_transitive_merges": len(
            false_cluster_pairs - direct_pairs
        ),
        "predicted_cluster_count": len(predicted_members),
        "gold_cluster_count": len(truth_members),
    }


def semantic_fusion_metrics(
    predicted_assertions: Iterable[Mapping[str, Any]],
    gold_assertions: Collection[tuple[str, str, str]],
    *,
    semantic_violations: int = 0,
    contradiction_true_positives: int = 0,
    contradiction_false_positives: int = 0,
    contradiction_false_negatives: int = 0,
    provenance_preserved: bool | None = None,
    replay_consistent: bool | None = None,
) -> dict[str, Any]:
    """Score fused assertions without treating SHACL conformance as identity proof."""
    predicted_keys = {
        (str(item["subject"]), str(item["predicate"]), str(item["object"]))
        for item in predicted_assertions
    }
    gold = set(gold_assertions)
    true_positive = len(predicted_keys & gold)
    false_positive = len(predicted_keys - gold)
    false_negative = len(gold - predicted_keys)
    precision = true_positive / len(predicted_keys) if predicted_keys else None
    recall = true_positive / len(gold) if gold else None
    contradiction_precision = (
        contradiction_true_positives
        / (contradiction_true_positives + contradiction_false_positives)
        if contradiction_true_positives + contradiction_false_positives
        else None
    )
    contradiction_recall = (
        contradiction_true_positives
        / (contradiction_true_positives + contradiction_false_negatives)
        if contradiction_true_positives + contradiction_false_negatives
        else None
    )
    return {
        "gold_assertion_true_positives": true_positive,
        "gold_assertion_false_positives": false_positive,
        "gold_assertion_false_negatives": false_negative,
        "gold_assertion_precision": precision,
        "gold_assertion_recall": recall,
        "semantic_constraint_violations": semantic_violations,
        "contradiction_detection_precision": contradiction_precision,
        "contradiction_detection_recall": contradiction_recall,
        "provenance_preserved": provenance_preserved,
        "deterministic_replay_consistent": replay_consistent,
    }


def alignment_metrics(
    ranked_targets: Mapping[str, Sequence[str]],
    gold_targets: Mapping[str, str | None],
    *,
    hits_at: Sequence[int] = (1, 5, 10),
) -> dict[str, Any]:
    """Measure closed- and open-world knowledge-graph alignment quality."""
    if set(ranked_targets) - set(gold_targets):
        raise ValueError("ranked alignment sources must have gold outcomes")
    matched_sources = [source for source, target in gold_targets.items() if target is not None]
    unmatched_sources = [source for source, target in gold_targets.items() if target is None]
    reciprocal_ranks = []
    hits: dict[str, float | None] = {}
    for k in hits_at:
        if k < 1:
            raise ValueError("alignment hit cutoffs must be positive")
        hits[str(k)] = (
            sum(
                gold_targets[source] in tuple(ranked_targets.get(source, ()))[:k]
                for source in matched_sources
            )
            / len(matched_sources)
            if matched_sources
            else None
        )
    for source in matched_sources:
        gold = gold_targets[source]
        ranked = tuple(ranked_targets.get(source, ()))
        try:
            reciprocal_ranks.append(1.0 / (ranked.index(gold) + 1))
        except ValueError:
            reciprocal_ranks.append(0.0)
    predicted_matches = sum(bool(ranked_targets.get(source, ())) for source in gold_targets)
    true_positive = sum(
        bool(ranked_targets.get(source, ())) and ranked_targets[source][0] == gold_targets[source]
        for source in matched_sources
    )
    false_positive = sum(bool(ranked_targets.get(source, ())) for source in unmatched_sources)
    false_negative = len(matched_sources) - true_positive
    correct_rejections = sum(not ranked_targets.get(source, ()) for source in unmatched_sources)
    return {
        "hits_at": hits,
        "mean_reciprocal_rank": (
            sum(reciprocal_ranks) / len(reciprocal_ranks) if reciprocal_ranks else None
        ),
        "open_world_true_positives": true_positive,
        "open_world_false_positives": false_positive,
        "open_world_false_negatives": false_negative,
        "open_world_precision": (true_positive / predicted_matches if predicted_matches else None),
        "open_world_recall": true_positive / len(matched_sources) if matched_sources else None,
        "unmatched_entities": len(unmatched_sources),
        "correct_unmatched_rejections": correct_rejections,
        "unmatched_rejection_rate": (
            correct_rejections / len(unmatched_sources) if unmatched_sources else None
        ),
    }


def latency_metrics(samples_seconds: Sequence[float]) -> dict[str, float | int | None]:
    """Return p50/p95/p99 latency in milliseconds for measured operations."""
    if any(sample < 0.0 for sample in samples_seconds):
        raise ValueError("latency samples cannot be negative")
    if not samples_seconds:
        return {"sample_count": 0, "p50_ms": None, "p95_ms": None, "p99_ms": None}
    ordered = sorted(float(sample) for sample in samples_seconds)

    def percentile(fraction: float) -> float:
        position = (len(ordered) - 1) * fraction
        lower = int(position)
        upper = min(lower + 1, len(ordered) - 1)
        weight = position - lower
        return (ordered[lower] + weight * (ordered[upper] - ordered[lower])) * 1000.0

    return {
        "sample_count": len(ordered),
        "p50_ms": percentile(0.50),
        "p95_ms": percentile(0.95),
        "p99_ms": percentile(0.99),
    }
