"""Record-keyed diffs between normalized vehicle reference snapshots."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict

from foundry.reference import ReferenceSnapshot
from foundry.reference_contracts import ReferenceAssertion, ReferenceConcept, ReferenceEntity

_GROUPS = {
    "concepts": "concepts",
    "entities": "entities",
    "assertions": "assertions",
}


def _record_hash(record: ReferenceConcept | ReferenceEntity | ReferenceAssertion) -> str:
    payload = json.dumps(asdict(record), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _keyed_records(records) -> dict[str, ReferenceConcept | ReferenceEntity | ReferenceAssertion]:
    keyed = {record.source_record_key: record for record in records}
    if len(keyed) != len(records):
        raise ValueError("snapshot contains duplicate source_record_key values")
    return keyed


def diff_reference_snapshots(
    previous: ReferenceSnapshot | None,
    current: ReferenceSnapshot,
) -> dict:
    """Summarize added, removed and changed records without copying source values."""
    if previous is not None and previous.info.source_id != current.info.source_id:
        raise ValueError("reference snapshots must have the same source_id")

    changes = {}
    for group, attribute in _GROUPS.items():
        old_records = _keyed_records(getattr(previous, attribute)) if previous else {}
        new_records = _keyed_records(getattr(current, attribute))
        old_keys, new_keys = set(old_records), set(new_records)
        added = [
            {"source_record_key": key, "content_sha256": _record_hash(new_records[key])}
            for key in sorted(new_keys - old_keys)
        ]
        removed = [
            {"source_record_key": key, "content_sha256": _record_hash(old_records[key])}
            for key in sorted(old_keys - new_keys)
        ]
        changed = [
            {
                "source_record_key": key,
                "previous_sha256": _record_hash(old_records[key]),
                "current_sha256": _record_hash(new_records[key]),
            }
            for key in sorted(old_keys & new_keys)
            if _record_hash(old_records[key]) != _record_hash(new_records[key])
        ]
        changes[group] = {
            "added": added,
            "removed": removed,
            "changed": changed,
            "counts": {"added": len(added), "removed": len(removed), "changed": len(changed)},
        }

    return {
        "source_id": current.info.source_id,
        "previous_snapshot_id": previous.info.id if previous else None,
        "current_snapshot_id": current.info.id,
        "previous_source_version": previous.info.source_version if previous else None,
        "current_source_version": current.info.source_version,
        "previous_content_sha256": previous.info.content_sha256 if previous else None,
        "current_content_sha256": current.info.content_sha256,
        "changes": changes,
    }
