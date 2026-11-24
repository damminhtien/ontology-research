#!/usr/bin/env python3
"""Report reference freshness, refresh outcomes, crosswalk drift and ontology changes."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if REPO_ROOT.as_posix() not in sys.path:
    sys.path.insert(0, REPO_ROOT.as_posix())

from foundry.reference import default_reference_root  # noqa: E402
from foundry.reference_monitoring import build_reference_status  # noqa: E402


def main() -> int:
    """Print or save a source-safe operational status report."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=default_reference_root())
    parser.add_argument(
        "--max-age-hours",
        type=float,
        help="optional freshness threshold; no universal cadence is assumed by default",
    )
    parser.add_argument("--output", type=Path, help="save the JSON report at this path")
    args = parser.parse_args()
    if args.max_age_hours is not None and args.max_age_hours <= 0:
        parser.error("--max-age-hours must be positive")
    root = args.root.expanduser().resolve()
    try:
        report = build_reference_status(root, max_age_hours=args.max_age_hours)
    except (OSError, RuntimeError, ValueError) as exc:
        parser.error(str(exc))

    encoded = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.output:
        output = args.output.expanduser().resolve()
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(encoded, encoding="utf-8")
        print(f"wrote {output}")
    else:
        print(encoded, end="")

    print(
        f"sources={len(report['sources'])} "
        f"refresh_failures={report['refresh_attempts']['failed_count']} "
        f"projection_pending={report['projection_status']['pending_count']} "
        f"crosswalk_stale={report['crosswalk_drift']['stale_candidate_count']}"
    )
    stale_sources = [source for source in report["sources"] if source["stale"]]
    failed_latest = [
        attempt
        for attempt in report["refresh_attempts"]["latest_by_builder"].values()
        if attempt["state"] != "succeeded"
    ]
    ontology_changed = report["ontology_impact"].get("changed_modules") or []
    has_log_errors = (
        report["refresh_attempts"]["malformed_log_rows"]
        or report["ontology_impact"]["malformed_receipt_rows"]
        or report["projection_status"]["malformed_receipt_rows"]
    )
    return int(
        bool(stale_sources)
        or bool(failed_latest)
        or bool(ontology_changed)
        or bool(report["crosswalk_drift"].get("refresh_required"))
        or bool(report["projection_status"]["pending_count"])
        or bool(has_log_errors)
    )


if __name__ == "__main__":
    raise SystemExit(main())
