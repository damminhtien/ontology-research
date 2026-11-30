#!/usr/bin/env python3
"""Refresh, validate and project the scheduled vehicle reference sources."""

from __future__ import annotations

import argparse
import fcntl
import json
import math
import os
import shlex
import signal
import subprocess
import sys
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if REPO_ROOT.as_posix() not in sys.path:
    sys.path.insert(0, REPO_ROOT.as_posix())

from foundry.reference import default_reference_root  # noqa: E402
from foundry.reference_resolution import REFERENCE_RESOLUTION_SOURCE_ID  # noqa: E402

DEFAULT_DATABASE_URL = "postgresql:///ontology_research"
AIS_SOURCE_ID = "urn:source:itu-r-m1371"
FAA_SOURCE_ID = "urn:source:faa-aircraft-reference"
ICAO_SOURCE_IDS = (
    "urn:source:icao-doc8643",
    "urn:source:icao-doc8643-mirror-github",
)
WIKIDATA_SOURCE_ID = "urn:source:wikidata"
WIKIDATA_SHIP_TYPE_SCHEME_ID = "urn:vehicle:scheme:wikidata:ship-type"


def _available_sources(root: Path) -> set[str]:
    """Read source IDs from normalized manifests without loading source records."""
    sources = set()
    for path in sorted((root / "sources").glob("*/manifest.json")):
        try:
            manifest = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"cannot read reference manifest {path}: {exc}") from exc
        source_id = manifest.get("source_id") if isinstance(manifest, dict) else None
        if not isinstance(source_id, str) or not source_id:
            raise ValueError(f"reference manifest has no source_id: {path}")
        sources.add(source_id)
    return sources


def _refresh_command(
    python: str,
    root: Path,
    builder: str,
    builder_args: list[str],
) -> list[str]:
    return [
        python,
        str(REPO_ROOT / "tools" / "refresh_vehicle_reference.py"),
        "--builder",
        builder,
        "--root",
        str(root),
        "--",
        *builder_args,
    ]


def build_update_commands(
    *,
    python: str,
    root: Path,
    database_url: str,
    available_sources: set[str],
    max_records: int,
    timeout: float,
    retries: int,
    backoff_seconds: float,
) -> list[list[str]]:
    """Build the bounded weekly refresh, crosswalk, diff and promotion commands."""
    common_args = [
        "--timeout",
        str(timeout),
        "--retries",
        str(retries),
        "--backoff-seconds",
        str(backoff_seconds),
    ]
    commands = [
        _refresh_command(
            python,
            root,
            "maritime",
            ["--source", "wikidata", "--max-records", str(max_records), *common_args],
        ),
        _refresh_command(
            python,
            root,
            "aviation",
            ["--source", "wikidata", "--max-records", str(max_records), *common_args],
        ),
        _refresh_command(
            python,
            root,
            "specifications",
            ["--max-entities", "25", *common_args],
        ),
    ]

    if AIS_SOURCE_ID in available_sources:
        commands.append(
            [
                python,
                str(REPO_ROOT / "tools" / "build_reference_crosswalks.py"),
                "--root",
                str(root),
                "--source-id",
                AIS_SOURCE_ID,
                "--target-id",
                "wikidata",
                "--target-kind",
                "concept",
                "--target-scheme-id",
                WIKIDATA_SHIP_TYPE_SCHEME_ID,
            ]
        )
    for source_id in (FAA_SOURCE_ID, *ICAO_SOURCE_IDS):
        if source_id not in available_sources:
            continue
        commands.append(
            [
                python,
                str(REPO_ROOT / "tools" / "build_reference_crosswalks.py"),
                "--root",
                str(root),
                "--source-id",
                source_id,
                "--target-id",
                "wikidata",
                "--target-kind",
                "vehicle-model",
            ]
        )

    cycle_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:6]
    report_dir = root / "reports" / "vehicle-reference"
    for source_id in (WIKIDATA_SOURCE_ID, REFERENCE_RESOLUTION_SOURCE_ID):
        if source_id == REFERENCE_RESOLUTION_SOURCE_ID and not any(
            any("build_reference_crosswalks.py" in argument for argument in command)
            for command in commands[3:]
        ):
            continue
        commands.append(
            [
                python,
                str(REPO_ROOT / "tools" / "diff_vehicle_reference.py"),
                "--root",
                str(root),
                "--source-id",
                source_id,
                "--output",
                str(report_dir / f"{cycle_id}-{source_id.rsplit(':', 1)[-1]}.json"),
            ]
        )

    commands.extend(
        [
            [
                python,
                str(REPO_ROOT / "tools" / "project_vehicle_reference.py"),
                "--root",
                str(root),
                "--database-url",
                database_url,
            ],
            [
                python,
                str(REPO_ROOT / "tools" / "vehicle_reference_status.py"),
                "--root",
                str(root),
                "--output",
                str(report_dir / "status-latest.json"),
            ],
        ]
    )
    return commands


def _display_command(command: list[str]) -> str:
    """Avoid exposing database credentials in scheduler output."""
    visible = list(command)
    if "--database-url" in visible:
        index = visible.index("--database-url") + 1
        if index < len(visible):
            visible[index] = "<configured database URL>"
    return shlex.join(visible)


def _run(command: list[str], *, deadline: float) -> int:
    print(f"$ {_display_command(command)}", flush=True)
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        print("vehicle reference update deadline reached before command start", file=sys.stderr)
        return 124

    started = time.monotonic()
    try:
        process = subprocess.Popen(command, cwd=REPO_ROOT, start_new_session=True)
    except OSError as exc:
        print(f"could not start vehicle reference command: {exc}", file=sys.stderr)
        return 127

    try:
        return_code = process.wait(timeout=max(0.0, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGTERM)
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait()
        elapsed = time.monotonic() - started
        print(f"command timed out after {elapsed:.1f}s; process group stopped", file=sys.stderr)
        return 124

    elapsed = time.monotonic() - started
    print(f"command exited {return_code} after {elapsed:.1f}s", flush=True)
    return return_code


@contextmanager
def _pipeline_lock(root: Path) -> Iterator[bool]:
    """Prevent a second scheduled run from overlapping a slow refresh."""
    lock_path = root / "refresh" / "pipeline.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a", encoding="utf-8") as lock_file:
        try:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def main() -> int:
    """Refresh sources, then validate and project available last-known-good snapshots."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=default_reference_root())
    parser.add_argument("--python", default=sys.executable, help="project Python interpreter")
    parser.add_argument(
        "--database-url",
        default=os.environ.get("FOUNDRY_DATABASE_URL", DEFAULT_DATABASE_URL),
    )
    parser.add_argument("--max-records", type=int, default=500)
    parser.add_argument("--timeout", type=float, default=60.0)
    parser.add_argument("--retries", type=int, default=2)
    parser.add_argument("--backoff-seconds", type=float, default=5.0)
    parser.add_argument("--pipeline-timeout-seconds", type=float, default=7_200.0)
    parser.add_argument("--dry-run", action="store_true", help="print commands without running")
    args = parser.parse_args()
    if (
        args.max_records < 1
        or not math.isfinite(args.timeout)
        or args.timeout <= 0
        or args.retries < 0
        or not math.isfinite(args.backoff_seconds)
        or args.backoff_seconds < 0
        or not math.isfinite(args.pipeline_timeout_seconds)
        or not 0 < args.pipeline_timeout_seconds <= 86_400
    ):
        parser.error(
            "record limit and request timeout must be positive; retry values nonnegative; "
            "pipeline timeout must be within 1 second and 24 hours"
        )

    root = args.root.expanduser().resolve()
    try:
        sources = _available_sources(root)
        commands = build_update_commands(
            python=args.python,
            root=root,
            database_url=args.database_url,
            available_sources=sources,
            max_records=args.max_records,
            timeout=args.timeout,
            retries=args.retries,
            backoff_seconds=args.backoff_seconds,
        )
    except (OSError, ValueError) as exc:
        parser.error(str(exc))

    if args.dry_run:
        for command in commands:
            print(_display_command(command))
        return 0

    deadline = time.monotonic() + args.pipeline_timeout_seconds
    with _pipeline_lock(root) as acquired:
        if not acquired:
            print("vehicle reference update already running; skipped", file=sys.stderr)
            return 75

        failed_builders = []
        for command in commands[:3]:
            if _run(command, deadline=deadline) != 0:
                failed_builders.append(command[command.index("--builder") + 1])
        if failed_builders:
            print(
                "source refresh failed for "
                f"{', '.join(failed_builders)}; checking last-known-good snapshots",
                file=sys.stderr,
            )

        try:
            refreshed_sources = _available_sources(root)
            if WIKIDATA_SOURCE_ID not in refreshed_sources:
                print("Wikidata source snapshot is missing after refresh", file=sys.stderr)
                return 1
            if AIS_SOURCE_ID not in refreshed_sources:
                print(
                    "AIS/ITU source snapshot is missing; seed an authorized standard edition "
                    "before scheduling promotion",
                    file=sys.stderr,
                )
                return 1
            commands = build_update_commands(
                python=args.python,
                root=root,
                database_url=args.database_url,
                available_sources=refreshed_sources,
                max_records=args.max_records,
                timeout=args.timeout,
                retries=args.retries,
                backoff_seconds=args.backoff_seconds,
            )
        except (OSError, ValueError) as exc:
            print(f"cannot inspect refreshed source manifests: {exc}", file=sys.stderr)
            return 1

        cursor = 3
        crosswalk_commands = []
        while cursor < len(commands) and "build_reference_crosswalks.py" in commands[cursor][1]:
            crosswalk_commands.append(commands[cursor])
            cursor += 1
        crosswalk_failures = sum(
            _run(command, deadline=deadline) != 0 for command in crosswalk_commands
        )
        if crosswalk_failures:
            print(f"crosswalk rebuild failed for {crosswalk_failures} pair(s)", file=sys.stderr)
            return 1

        if WIKIDATA_SOURCE_ID not in _available_sources(root):
            print("Wikidata source snapshot is missing after refresh", file=sys.stderr)
            return 1
        report_dir = root / "reports" / "vehicle-reference"
        report_dir.mkdir(parents=True, exist_ok=True)

        remaining = commands[cursor:]
        for command in remaining:
            result = _run(command, deadline=deadline)
            if result:
                return result
        if failed_builders:
            print(
                "current snapshots passed validation and were projected, but one or more "
                "source refreshes failed",
                file=sys.stderr,
            )
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
