"""Record-level change reports for normalized reference snapshots."""

from __future__ import annotations

from foundry.reference import (
    ReferenceConcept,
    ReferenceLabel,
    ReferenceSnapshot,
    ReferenceSnapshotInfo,
)
from foundry.reference_diff import diff_reference_snapshots

SOURCE_ID = "urn:source:reference-diff-test"
LICENSE_ID = "CC0-1.0"
LICENSE_URL = "https://creativecommons.org/publicdomain/zero/1.0/"


def _concept(key: str, code: str, label: str, version: str) -> ReferenceConcept:
    return ReferenceConcept(
        source_record_key=key,
        source_id=SOURCE_ID,
        source_version=version,
        license_id=LICENSE_ID,
        license_url=LICENSE_URL,
        retrieved_at="2026-11-24T00:00:00Z",
        concept_id=f"urn:reference-diff:{key}",
        scheme_id="urn:reference-diff:scheme",
        code=code,
        labels=(ReferenceLabel("en", label),),
    )


def _snapshot(snapshot_id: str, version: str, concepts: tuple[ReferenceConcept, ...]):
    info = ReferenceSnapshotInfo(
        id=snapshot_id,
        created_at="2026-11-24T00:00:00Z",
        source_id=SOURCE_ID,
        source_version=version,
        license_id=LICENSE_ID,
        license_url=LICENSE_URL,
        paths={},
        rows={"concepts": len(concepts), "entities": 0, "assertions": 0},
        content_sha256="0" * 64,
    )
    return ReferenceSnapshot(info, concepts, (), ())


def test_diff_reports_added_removed_and_changed_keys_without_source_values():
    previous = _snapshot(
        "snapshot-1",
        "v1",
        (_concept("same", "70", "Cargo", "v1"), _concept("removed", "80", "Tanker", "v1")),
    )
    current = _snapshot(
        "snapshot-2",
        "v2",
        (_concept("same", "70", "Cargo ship", "v2"), _concept("added", "90", "Other", "v2")),
    )

    result = diff_reference_snapshots(previous, current)
    concepts = result["changes"]["concepts"]

    assert concepts["counts"] == {"added": 1, "removed": 1, "changed": 1}
    assert concepts["added"][0]["source_record_key"] == "added"
    assert concepts["removed"][0]["source_record_key"] == "removed"
    assert concepts["changed"][0]["source_record_key"] == "same"
    assert "Cargo ship" not in str(result)


def test_first_snapshot_is_reported_as_all_added():
    current = _snapshot("snapshot-1", "v1", (_concept("new", "70", "Cargo", "v1"),))

    result = diff_reference_snapshots(None, current)

    assert result["previous_snapshot_id"] is None
    assert result["changes"]["concepts"]["counts"]["added"] == 1


def test_diff_rejects_snapshots_from_different_sources():
    previous = _snapshot("snapshot-1", "v1", ())
    current = _snapshot("snapshot-2", "v2", ())
    current = ReferenceSnapshot(
        ReferenceSnapshotInfo(**{**current.info.__dict__, "source_id": "urn:source:other"}),
        (),
        (),
        (),
    )

    try:
        diff_reference_snapshots(previous, current)
    except ValueError as exc:
        assert "same source_id" in str(exc)
    else:
        raise AssertionError("cross-source snapshot diff must fail")
