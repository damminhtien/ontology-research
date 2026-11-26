#!/usr/bin/env python3
"""Run one source builder and record a payload-free refresh outcome."""

from __future__ import annotations

import argparse
import subprocess
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if REPO_ROOT.as_posix() not in sys.path:
    sys.path.insert(0, REPO_ROOT.as_posix())

from foundry.reference import default_reference_root  # noqa: E402
from foundry.reference_monitoring import append_refresh_event  # noqa: E402


def main() -> int:
    """Run one vehicle reference builder and record its outcome."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--builder", choices=("maritime", "aviation", "specifications"), required=True
    )
    parser.add_argument("--root", type=Path, default=default_reference_root())
    parser.add_argument(
        "builder_args",
        nargs=argparse.REMAINDER,
        help="arguments passed to the builder after --; --root is managed here",
    )
    args = parser.parse_args()
    forwarded = args.builder_args[1:] if args.builder_args[:1] == ["--"] else args.builder_args
    if any(argument == "--root" or argument.startswith("--root=") for argument in forwarded):
        parser.error("pass --root to this wrapper before --; do not override the refresh root")

    root = args.root.expanduser().resolve()
    builder_names = {
        "maritime": "build_maritime_reference.py",
        "aviation": "build_aviation_reference.py",
        "specifications": "build_vehicle_specifications.py",
    }
    builder_path = REPO_ROOT / "tools" / builder_names[args.builder]
    command = [sys.executable, str(builder_path), *forwarded, "--root", str(root)]
    attempt_id = str(uuid.uuid4())
    started_at = datetime.now(UTC).isoformat()
    append_refresh_event(
        root,
        {
            "event": "started",
            "attempt_id": attempt_id,
            "builder": args.builder,
            "recorded_at": started_at,
        },
    )

    try:
        result = subprocess.run(command, cwd=REPO_ROOT, check=False)
        exit_code = result.returncode
    except OSError as exc:
        print(f"could not start {args.builder} reference builder: {exc}", file=sys.stderr)
        exit_code = 127
    finished_at = datetime.now(UTC).isoformat()
    try:
        append_refresh_event(
            root,
            {
                "event": "finished",
                "attempt_id": attempt_id,
                "recorded_at": finished_at,
                "exit_code": exit_code,
            },
        )
    except OSError as exc:
        print(
            f"refresh ended with exit {exit_code}, but its completion log could not be "
            f"written: {exc}",
            file=sys.stderr,
        )
        return 1
    print(f"refresh builder={args.builder} exit={exit_code} attempt={attempt_id}")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
