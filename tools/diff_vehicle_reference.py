#!/usr/bin/env python3
"""Compare normalized records in two source-scoped reference snapshots."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if REPO_ROOT.as_posix() not in sys.path:
    sys.path.insert(0, REPO_ROOT.as_posix())

from foundry.reference import (  # noqa: E402
    default_reference_root,
    read_reference_manifest,
    read_reference_snapshot,
)
from foundry.reference_diff import diff_reference_snapshots  # noqa: E402


def build_report(
    *, root: Path, source_id: str, from_snapshot: str | None, to_snapshot: str | None
) -> dict:
    """Load verified snapshots and compute a record-keyed change report."""
    manifest = read_reference_manifest(root, source_id)
    entries = manifest["snapshots"]
    latest_id = manifest["latest"]
    latest_index = next(index for index, entry in enumerate(entries) if entry["id"] == latest_id)
    target_id = to_snapshot or latest_id
    if from_snapshot is None:
        previous_id = entries[latest_index - 1]["id"] if latest_index else None
    else:
        previous_id = from_snapshot
    previous = (
        read_reference_snapshot(root, source_id, previous_id) if previous_id is not None else None
    )
    current = read_reference_snapshot(root, source_id, target_id)
    return {
        "report_version": 1,
        "generated_at": datetime.now(UTC).isoformat(),
        "diff": diff_reference_snapshots(previous, current),
    }


def main() -> int:
    """Print or save the latest source snapshot diff."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=default_reference_root())
    parser.add_argument("--source-id", required=True)
    parser.add_argument("--from-snapshot", help="default: snapshot before the current latest")
    parser.add_argument("--to-snapshot", help="default: current latest snapshot")
    parser.add_argument("--output", type=Path, help="write JSON report to this path")
    args = parser.parse_args()
    try:
        report = build_report(
            root=args.root.expanduser().resolve(),
            source_id=args.source_id,
            from_snapshot=args.from_snapshot,
            to_snapshot=args.to_snapshot,
        )
    except (OSError, RuntimeError, ValueError, StopIteration) as exc:
        parser.error(str(exc))
    encoded = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.output:
        args.output.expanduser().resolve().write_text(encoded, encoding="utf-8")
        print(f"wrote {args.output}")
    else:
        print(encoded, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
