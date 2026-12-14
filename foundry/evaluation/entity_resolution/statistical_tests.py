"""Deterministic, dependency-light uncertainty estimates for benchmark runs."""

from __future__ import annotations

import math
import random
import statistics
from collections.abc import Callable, Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class Estimate:
    """Point estimate, dispersion, and percentile bootstrap interval."""

    mean: float | None
    standard_deviation: float | None
    confidence_interval_95: tuple[float, float] | None
    sample_size: int
    resamples: int

    def to_dict(self) -> dict[str, float | int | list[float] | None]:
        """Serialize the estimate for JSON/CSV reports."""
        return {
            "mean": self.mean,
            "standard_deviation": self.standard_deviation,
            "confidence_interval_95": (
                list(self.confidence_interval_95)
                if self.confidence_interval_95 is not None
                else None
            ),
            "sample_size": self.sample_size,
            "resamples": self.resamples,
        }


def _percentile(values: Sequence[float], fraction: float) -> float:
    """Return a linearly interpolated percentile for a non-empty sequence."""
    if not values:
        raise ValueError("percentile requires at least one value")
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def bootstrap_estimate(
    values: Sequence[float],
    *,
    seed: int = 42,
    resamples: int = 2_000,
    statistic: Callable[[Sequence[float]], float] = statistics.mean,
) -> Estimate:
    """Estimate a mean and a deterministic percentile bootstrap interval."""
    if resamples < 1:
        raise ValueError("resamples must be positive")
    if not values:
        return Estimate(None, None, None, 0, resamples)
    observed = float(statistic(values))
    standard_deviation = statistics.stdev(values) if len(values) > 1 else 0.0
    rng = random.Random(seed)
    bootstrapped = [
        float(statistic([values[rng.randrange(len(values))] for _ in values]))
        for _ in range(resamples)
    ]
    return Estimate(
        observed,
        standard_deviation,
        (_percentile(bootstrapped, 0.025), _percentile(bootstrapped, 0.975)),
        len(values),
        resamples,
    )


def paired_bootstrap_difference(
    left: Sequence[float],
    right: Sequence[float],
    *,
    seed: int = 42,
    resamples: int = 2_000,
) -> Estimate:
    """Estimate a paired difference, preserving the experimental unit."""
    if len(left) != len(right):
        raise ValueError("paired samples must have equal length")
    differences = [float(a) - float(b) for a, b in zip(left, right, strict=True)]
    return bootstrap_estimate(differences, seed=seed, resamples=resamples)


def cluster_bootstrap(
    groups: dict[str, Sequence[float]],
    *,
    seed: int = 42,
    resamples: int = 2_000,
) -> Estimate:
    """Bootstrap cluster-level means so large clusters do not dominate silently."""
    if not groups:
        return bootstrap_estimate((), seed=seed, resamples=resamples)
    names = sorted(groups)

    def cluster_mean(values: Sequence[float]) -> float:
        return statistics.mean(values)

    rng = random.Random(seed)
    observed = [float(statistics.mean(groups[name])) for name in names if groups[name]]
    if not observed:
        return bootstrap_estimate((), seed=seed, resamples=resamples)
    draws = []
    for _ in range(resamples):
        selected = [groups[names[rng.randrange(len(names))]] for _ in names]
        draws.append(statistics.mean(cluster_mean(group) for group in selected if group))
    return Estimate(
        float(statistics.mean(observed)),
        statistics.stdev(observed) if len(observed) > 1 else 0.0,
        (_percentile(draws, 0.025), _percentile(draws, 0.975)),
        len(observed),
        resamples,
    )
