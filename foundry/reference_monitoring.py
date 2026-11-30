"""Operational refresh and publication status for vehicle reference snapshots."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from foundry.reference import (
    ReferenceSnapshot,
    read_reference_snapshot,
)
from foundry.reference_resolution import (
    VEHICLE_FROM_SOURCE,
    VEHICLE_MATCH_STATUS,
    VEHICLE_TO_SOURCE,
)
from tools.ontology_utils import find_module_files

REFRESH_LOG = Path("refresh") / "attempts.jsonl"
PROJECTION_LOG = Path("refresh") / "projection-receipts.jsonl"
REPO_ROOT = Path(__file__).resolve().parent.parent


def _now() -> datetime:
    return datetime.now(UTC)


def _timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed


def ontology_fingerprints() -> dict[str, str]:
    """Hash the registered ontology modules that affect reference semantics."""
    result = {}
    for path in find_module_files():
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        result[path.relative_to(REPO_ROOT).as_posix()] = digest
    return result


def _append_event(path: Path, event: dict) -> None:
    """Append one small JSON event while serializing concurrent local writers."""
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(event, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
    with path.open("a", encoding="utf-8") as file:
        fcntl.flock(file.fileno(), fcntl.LOCK_EX)
        file.write(line)
        file.flush()
        os.fsync(file.fileno())
        fcntl.flock(file.fileno(), fcntl.LOCK_UN)


def append_refresh_event(root: Path, event: dict) -> None:
    """Persist a refresh start or finish without source payloads or arguments."""
    _append_event(root / REFRESH_LOG, event)


def append_projection_receipt(root: Path, snapshot: ReferenceSnapshot, state: str) -> None:
    """Record the ontology baseline used when one source was promoted."""
    _append_event(
        root / PROJECTION_LOG,
        {
            "event": "projection",
            "recorded_at": _now().isoformat(),
            "source_id": snapshot.info.source_id,
            "snapshot_id": snapshot.info.id,
            "content_sha256": snapshot.info.content_sha256,
            "state": state,
            "ontology_sha256": ontology_fingerprints(),
        },
    )


def _read_jsonl(path: Path) -> tuple[list[dict], int]:
    if not path.is_file():
        return [], 0
    rows = []
    errors = 0
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            errors += 1
            continue
        if isinstance(item, dict):
            rows.append(item)
        else:
            errors += 1
    return rows, errors


def _latest_snapshots(root: Path) -> tuple[dict[str, ReferenceSnapshot], dict[str, dict]]:
    snapshots: dict[str, ReferenceSnapshot] = {}
    manifests = {}
    for manifest_path in sorted((root / "sources").glob("*/manifest.json")):
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        source_id = manifest.get("source_id")
        if not isinstance(source_id, str) or not source_id:
            raise ValueError(f"reference manifest has no source_id: {manifest_path}")
        snapshots[source_id] = read_reference_snapshot(root, source_id)
        manifests[source_id] = manifest
    return snapshots, manifests


def _latest_records(snapshots: dict[str, ReferenceSnapshot]) -> dict[str, object]:
    records = {}
    for snapshot in snapshots.values():
        for group in (snapshot.concepts, snapshot.entities, snapshot.assertions):
            for record in group:
                records[record.source_record_key] = record
    return records


def _snapshot_records(snapshot: ReferenceSnapshot) -> dict[str, object]:
    """Index one snapshot's typed source records by stable source key."""
    return {
        record.source_record_key: record
        for group in (snapshot.concepts, snapshot.entities, snapshot.assertions)
        for record in group
    }


def _semantic_hash(record: object) -> str:
    content = asdict(record)
    for field in (
        "source_record_key",
        "source_id",
        "source_version",
        "license_id",
        "license_url",
        "retrieved_at",
    ):
        content.pop(field, None)
    normalized = json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _previous_snapshots(root: Path, manifests: dict[str, dict]) -> dict[str, ReferenceSnapshot]:
    previous = {}
    for source_id, manifest in manifests.items():
        entries = manifest["snapshots"]
        latest_index = next(
            index for index, entry in enumerate(entries) if entry["id"] == manifest["latest"]
        )
        if latest_index:
            previous[source_id] = read_reference_snapshot(
                root, source_id, entries[latest_index - 1]["id"]
            )
    return previous


def _crosswalk_drift(
    snapshots: dict[str, ReferenceSnapshot],
    previous: dict[str, ReferenceSnapshot],
    root: Path,
) -> dict:
    resolution = snapshots.get("urn:source:vehicle-reference-resolution")
    if resolution is None:
        return {
            "candidate_count": 0,
            "stale_candidate_count": 0,
            "dangling_candidate_count": 0,
            "refresh_required": False,
            "input_sources_after_resolution": [],
        }
    current_records = _latest_records(snapshots)
    previous_records = _latest_records(previous)
    current_snapshot_by_key = {
        record.source_record_key: snapshot
        for snapshot in snapshots.values()
        for record in (*snapshot.concepts, *snapshot.entities, *snapshot.assertions)
    }
    resolution_created_at = _timestamp(resolution.info.created_at)
    legacy_updated_inputs = sorted(
        source_id
        for source_id, snapshot in snapshots.items()
        if source_id != resolution.info.source_id
        and _timestamp(snapshot.info.created_at) > resolution_created_at
    )
    source_ids_by_subject: dict[str, dict[str, str]] = {}
    for assertion in resolution.assertions:
        if assertion.object_kind != "entity" or assertion.object_id is None:
            continue
        if assertion.predicate == VEHICLE_FROM_SOURCE:
            source_ids_by_subject.setdefault(assertion.subject, {})["source"] = assertion.object_id
        elif assertion.predicate == VEHICLE_TO_SOURCE:
            source_ids_by_subject.setdefault(assertion.subject, {})["target"] = assertion.object_id
    candidate_rows = [
        assertion
        for assertion in resolution.assertions
        if assertion.predicate == VEHICLE_MATCH_STATUS and assertion.literal_value == "candidate"
    ]
    stale = 0
    dangling = 0
    updated_inputs: set[str] = set()
    baseline_cache: dict[tuple[str, str], dict[str, object] | None] = {}
    for assertion in candidate_rows:
        keys = (
            assertion.evidence_locator.split("|", maxsplit=1) if assertion.evidence_locator else []
        )
        if len(keys) != 2 or any(key not in current_records for key in keys):
            dangling += 1
            stale += 1
            continue

        recorded_inputs = {qualifier.name: qualifier.value for qualifier in assertion.qualifiers}
        recorded_source_snapshot = recorded_inputs.get("sourceSnapshotId")
        recorded_target_snapshot = recorded_inputs.get("targetSnapshotId")
        pair_sources = source_ids_by_subject.get(assertion.subject, {})
        has_snapshot_ids = bool(recorded_source_snapshot and recorded_target_snapshot)
        changed = False
        if has_snapshot_ids and set(pair_sources) == {"source", "target"}:
            for role, recorded_snapshot_id in (
                ("source", recorded_source_snapshot),
                ("target", recorded_target_snapshot),
            ):
                input_source_id = pair_sources[role]
                current_snapshot = snapshots.get(input_source_id)
                if current_snapshot is None:
                    changed = True
                    continue
                if current_snapshot.info.id != recorded_snapshot_id:
                    updated_inputs.add(input_source_id)
                cache_key = (input_source_id, recorded_snapshot_id)
                if cache_key not in baseline_cache:
                    try:
                        baseline_snapshot = read_reference_snapshot(
                            root, input_source_id, recorded_snapshot_id
                        )
                    except (OSError, RuntimeError, ValueError):
                        baseline_cache[cache_key] = None
                    else:
                        baseline_cache[cache_key] = _snapshot_records(baseline_snapshot)
                baseline_records = baseline_cache[cache_key]
                if baseline_records is None:
                    changed = True
                    continue
                baseline_record = baseline_records.get(keys[0 if role == "source" else 1])
                if baseline_record is None or _semantic_hash(baseline_record) != _semantic_hash(
                    current_records[keys[0 if role == "source" else 1]]
                ):
                    changed = True
        else:
            # Crosswalks written before snapshot IDs were recorded use the
            # resolution snapshot timestamp as a conservative compatibility rule.
            inputs = set(pair_sources.values()) or set(legacy_updated_inputs)
            updated_inputs.update(
                source_id
                for source_id in inputs
                if source_id in snapshots
                and _timestamp(snapshots[source_id].info.created_at) > resolution_created_at
            )
            changed = any(
                key in previous_records
                and _semantic_hash(previous_records[key]) != _semantic_hash(current_records[key])
                and _timestamp(current_snapshot_by_key[key].info.created_at) > resolution_created_at
                for key in keys
            )
        if changed:
            stale += 1
    return {
        "candidate_count": len(candidate_rows),
        "stale_candidate_count": stale,
        "dangling_candidate_count": dangling,
        "input_sources_after_resolution": sorted(updated_inputs),
        "refresh_required": bool(stale or updated_inputs),
        "drift_rule": (
            "source or target record missing, changed after crosswalk generation, "
            "or any input source snapshot was refreshed later"
        ),
    }


def _refresh_attempts(root: Path) -> dict:
    events, malformed = _read_jsonl(root / REFRESH_LOG)
    attempts: dict[str, dict] = {}
    for event in events:
        attempt_id = event.get("attempt_id")
        if not isinstance(attempt_id, str):
            continue
        attempt = attempts.setdefault(attempt_id, {"attempt_id": attempt_id})
        if event.get("event") == "started":
            attempt.update(
                builder=event.get("builder"),
                started_at=event.get("recorded_at"),
                state="interrupted",
            )
        elif event.get("event") == "finished":
            exit_code = event.get("exit_code")
            if isinstance(exit_code, int) and not isinstance(exit_code, bool):
                state = (
                    "succeeded" if exit_code == 0 else "interrupted" if exit_code < 0 else "failed"
                )
            else:
                state = "failed"
            attempt.update(
                finished_at=event.get("recorded_at"),
                exit_code=exit_code,
                state=state,
            )
    ordered = sorted(attempts.values(), key=lambda item: item.get("started_at", ""), reverse=True)
    latest_by_builder = {}
    for attempt in ordered:
        latest_by_builder.setdefault(attempt.get("builder"), attempt)
    return {
        "attempt_count": len(attempts),
        "failed_count": sum(attempt["state"] == "failed" for attempt in attempts.values()),
        "interrupted_count": sum(
            attempt["state"] == "interrupted" for attempt in attempts.values()
        ),
        "malformed_log_rows": malformed,
        "latest_by_builder": latest_by_builder,
    }


def _source_freshness(
    snapshots: dict[str, ReferenceSnapshot], now: datetime, max_age_hours: float | None
) -> list[dict]:
    sources = []
    for source_id, snapshot in sorted(snapshots.items()):
        retrieved = [
            _timestamp(record.retrieved_at)
            for record in (*snapshot.concepts, *snapshot.entities, *snapshot.assertions)
        ]
        latest_retrieval = max(retrieved) if retrieved else _timestamp(snapshot.info.created_at)
        age_hours = (now - latest_retrieval).total_seconds() / 3600
        sources.append(
            {
                "source_id": source_id,
                "snapshot_id": snapshot.info.id,
                "source_version": snapshot.info.source_version,
                "retrieved_at": latest_retrieval.isoformat(),
                "age_hours": round(age_hours, 3),
                "rows": snapshot.info.rows,
                "content_sha256": snapshot.info.content_sha256,
                "max_age_hours": max_age_hours,
                "stale": age_hours > max_age_hours if max_age_hours is not None else None,
            }
        )
    return sources


def _ontology_impact(root: Path) -> dict:
    receipts, malformed = _read_jsonl(root / PROJECTION_LOG)
    receipts = [row for row in receipts if row.get("event") == "projection"]
    current = ontology_fingerprints()
    if not receipts:
        return {
            "baseline_available": False,
            "changed_modules": None,
            "current_sha256": current,
            "malformed_receipt_rows": malformed,
        }
    latest = max(receipts, key=lambda item: item.get("recorded_at", ""))
    baseline = latest.get("ontology_sha256", {})
    changed = sorted(
        path for path in set(current) | set(baseline) if current.get(path) != baseline.get(path)
    )
    return {
        "baseline_available": True,
        "baseline_recorded_at": latest.get("recorded_at"),
        "changed_modules": changed,
        "current_sha256": current,
        "malformed_receipt_rows": malformed,
    }


def _projection_status(root: Path, snapshots: dict[str, ReferenceSnapshot]) -> dict:
    events, malformed = _read_jsonl(root / PROJECTION_LOG)
    receipts = [row for row in events if row.get("event") == "projection"]
    latest_by_source = {}
    for receipt in receipts:
        source_id = receipt.get("source_id")
        if not isinstance(source_id, str):
            continue
        current = latest_by_source.get(source_id)
        if current is None or receipt.get("recorded_at", "") > current.get("recorded_at", ""):
            latest_by_source[source_id] = receipt

    sources = []
    for source_id, snapshot in sorted(snapshots.items()):
        receipt = latest_by_source.get(source_id)
        projected_id = receipt.get("snapshot_id") if receipt else None
        sources.append(
            {
                "source_id": source_id,
                "latest_snapshot_id": snapshot.info.id,
                "projected_snapshot_id": projected_id,
                "state": (
                    "unprojected"
                    if receipt is None
                    else "current"
                    if projected_id == snapshot.info.id
                    else "stale"
                ),
            }
        )
    return {
        "sources": sources,
        "pending_count": sum(source["state"] != "current" for source in sources),
        "malformed_receipt_rows": malformed,
    }


def build_reference_status(root: Path, *, max_age_hours: float | None = None) -> dict:
    """Build freshness, refresh, crosswalk drift and ontology-impact status."""
    snapshots, manifests = _latest_snapshots(root)
    previous = _previous_snapshots(root, manifests)
    return {
        "report_version": 1,
        "checked_at": _now().isoformat(),
        "reference_root": str(root),
        "sources": _source_freshness(snapshots, _now(), max_age_hours),
        "refresh_attempts": _refresh_attempts(root),
        "crosswalk_drift": _crosswalk_drift(snapshots, previous, root),
        "projection_status": _projection_status(root, snapshots),
        "ontology_impact": _ontology_impact(root),
        "scope": {
            "refresh_failures": (
                "tracked only for refreshes run through tools/refresh_vehicle_reference.py"
            ),
            "source_freshness": "based on latest normalized record retrieved_at",
            "ontology_impact": (
                "compares current module hashes with the latest successful projection receipt"
            ),
        },
    }
