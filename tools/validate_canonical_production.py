#!/usr/bin/env python3
"""Validate a bounded canonical event-log RDF projection against SHACL."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if ROOT.as_posix() not in sys.path:
    sys.path.insert(0, ROOT.as_posix())

from foundry.events import EventLog  # noqa: E402
from foundry.paths import data_root, production_event_log_path  # noqa: E402
from foundry.production_validation import validate_canonical_projection  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--event-log", type=Path, default=production_event_log_path())
    parser.add_argument(
        "--output", type=Path, default=data_root() / "quality" / "canonical-shacl.json"
    )
    parser.add_argument("--max-bytes", type=int, default=64 * 1024 * 1024)
    args = parser.parse_args()
    protected = {args.event_log.resolve()}
    protected.update(
        Path(path).resolve() for path, _size, _mtime in EventLog(args.event_log).fingerprint()
    )
    if args.output.resolve() in protected:
        parser.error("output must not replace the event log or its segments")
    report = validate_canonical_projection(args.event_log, max_bytes=args.max_bytes)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=args.output.parent, delete=False
    ) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(report, stream, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(args.output)
    finally:
        temporary.unlink(missing_ok=True)
    print(f"canonical projection: {report['status']}, {report['violation_count']} violations")
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
