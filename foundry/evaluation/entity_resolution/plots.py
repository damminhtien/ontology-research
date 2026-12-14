"""Small dependency-free SVG plots for portable benchmark artifacts."""

from __future__ import annotations

import html
from collections.abc import Mapping
from pathlib import Path
from typing import Any


def _scale(value: float, low: float, high: float, start: float, end: float) -> float:
    """Map a value into a plotting coordinate."""
    if high == low:
        return (start + end) / 2
    return start + (value - low) / (high - low) * (end - start)


def _svg_header(title: str, width: int = 900, height: int = 560) -> list[str]:
    """Return a readable SVG scaffold."""
    return [
        (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" '
            f'height="{height}" viewBox="0 0 {width} {height}">'
        ),
        (
            "<style>text{font-family:system-ui,sans-serif;fill:#263238} "
            ".axis{stroke:#455a64;stroke-width:1} "
            ".grid{stroke:#cfd8dc;stroke-width:1} "
            ".line{fill:none;stroke-width:2} .legend{font-size:12px}</style>"
        ),
        f'<text x="50" y="30" font-size="18" font-weight="600">{html.escape(title)}</text>',
    ]


def write_pareto_svg(report: Mapping[str, Any], output_path: Path) -> None:
    """Plot test precision against recall, annotated by method."""
    width, height = 900, 560
    left, right, top, bottom = 80, 840, 70, 490
    colors = [
        "#1565c0",
        "#2e7d32",
        "#ef6c00",
        "#6a1b9a",
        "#00838f",
        "#c62828",
        "#37474f",
        "#ad1457",
    ]
    lines = _svg_header("Entity-resolution precision/recall operating points", width, height)
    for tick in range(0, 6):
        value = tick / 5
        x = _scale(value, 0, 1, left, right)
        y = _scale(value, 0, 1, bottom, top)
        lines.append(f'<line class="grid" x1="{x:.1f}" y1="{top}" x2="{x:.1f}" y2="{bottom}"/>')
        lines.append(f'<line class="grid" x1="{left}" y1="{y:.1f}" x2="{right}" y2="{y:.1f}"/>')
        lines.append(f'<text x="{x - 8:.1f}" y="{bottom + 22}" font-size="12">{value:.1f}</text>')
        lines.append(f'<text x="{left - 30}" y="{y + 4:.1f}" font-size="12">{value:.1f}</text>')
    lines.extend(
        [
            f'<line class="axis" x1="{left}" y1="{bottom}" x2="{right}" y2="{bottom}"/>',
            f'<line class="axis" x1="{left}" y1="{top}" x2="{left}" y2="{bottom}"/>',
            f'<text x="{(left + right) / 2 - 30}" y="{height - 18}" font-size="14">Recall</text>',
            (
                f'<text x="18" y="{(top + bottom) / 2}" font-size="14" '
                f'transform="rotate(-90 18 {(top + bottom) / 2})">Precision</text>'
            ),
        ]
    )
    for index, (method, payload) in enumerate(sorted(report.get("results", {}).items())):
        runs = payload.get("runs", [])
        if not runs:
            continue
        metrics = runs[-1]["test"]["pairwise"]
        precision = metrics.get("precision")
        recall = metrics.get("recall")
        if precision is None or recall is None:
            continue
        x = _scale(float(recall), 0, 1, left, right)
        y = _scale(float(precision), 0, 1, bottom, top)
        color = colors[index % len(colors)]
        lines.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="5" fill="{color}"/>')
        lines.append(
            f'<text x="{x + 8:.1f}" y="{y + 4:.1f}" class="legend">{html.escape(method)}</text>'
        )
    lines.append("</svg>")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_pr_svg(report: Mapping[str, Any], output_path: Path) -> None:
    """Plot validation-locked precision/recall curves for the main methods."""
    width, height = 900, 560
    left, right, top, bottom = 80, 840, 70, 490
    colors = [
        "#1565c0",
        "#2e7d32",
        "#ef6c00",
        "#6a1b9a",
        "#00838f",
        "#c62828",
        "#37474f",
        "#ad1457",
    ]
    lines = _svg_header("Entity-resolution precision-recall curves", width, height)
    for tick in range(0, 6):
        value = tick / 5
        x = _scale(value, 0, 1, left, right)
        y = _scale(value, 0, 1, bottom, top)
        lines.append(f'<line class="grid" x1="{x:.1f}" y1="{top}" x2="{x:.1f}" y2="{bottom}"/>')
        lines.append(f'<line class="grid" x1="{left}" y1="{y:.1f}" x2="{right}" y2="{y:.1f}"/>')
    lines.extend(
        [
            f'<line class="axis" x1="{left}" y1="{bottom}" x2="{right}" y2="{bottom}"/>',
            f'<line class="axis" x1="{left}" y1="{top}" x2="{left}" y2="{bottom}"/>',
            f'<text x="{(left + right) / 2 - 30}" y="{height - 18}" font-size="14">Recall</text>',
            (
                f'<text x="18" y="{(top + bottom) / 2}" font-size="14" '
                f'transform="rotate(-90 18 {(top + bottom) / 2})">Precision</text>'
            ),
        ]
    )
    for index, (method, payload) in enumerate(sorted(report.get("results", {}).items())):
        runs = payload.get("runs", [])
        if not runs:
            continue
        points = runs[-1]["test"]["pairwise"].get("pr_curve", [])
        if not points:
            continue
        color = colors[index % len(colors)]
        path = []
        for point in points:
            x = _scale(float(point["recall"]), 0, 1, left, right)
            y = _scale(float(point["precision"]), 0, 1, bottom, top)
            path.append(f"{'M' if not path else 'L'} {x:.1f} {y:.1f}")
        lines.append(f'<path class="line" stroke="{color}" d="{" ".join(path)}"/>')
        lines.append(
            f'<text x="{right - 105}" y="{top + 18 * (index + 1)}" '
            f'class="legend" fill="{color}">{html.escape(method)}</text>'
        )
    lines.append("</svg>")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
