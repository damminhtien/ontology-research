"""Content-addressed raw source snapshots for reference-data replay."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from foundry.provenance import normalize_source_id
from foundry.versioning import RAW_REFERENCE_MANIFEST_VERSION

RAW_MANIFEST = "manifest.json"


class RawSnapshotError(RuntimeError):
    """Raised when a raw source snapshot is missing or invalid."""


@dataclass(frozen=True)
class RawSnapshotInfo:
    """Metadata for one immutable raw source payload."""

    id: str
    source_id: str
    source_version: str
    source_url: str
    license_id: str
    license_url: str | None
    content_type: str
    retrieved_at: str
    path: str
    content_sha256: str
    created: bool = True


def _source_dir(root: Path, source_id: str) -> Path:
    digest = hashlib.sha256(source_id.encode("utf-8")).hexdigest()[:24]
    return root / "raw" / "sources" / digest


def _safe_path(root: Path, relative_path: str) -> Path:
    candidate = Path(relative_path)
    if candidate.is_absolute() or ".." in candidate.parts:
        raise RawSnapshotError(f"unsafe raw snapshot path {relative_path!r}")
    root_path = root.resolve()
    path = (root_path / candidate).resolve()
    if not path.is_relative_to(root_path):
        raise RawSnapshotError(f"unsafe raw snapshot path {relative_path!r}")
    return path


def _entry_info(entry: dict[str, object], *, created: bool = True) -> RawSnapshotInfo:
    return RawSnapshotInfo(
        id=str(entry["id"]),
        source_id=str(entry["source_id"]),
        source_version=str(entry["source_version"]),
        source_url=str(entry["source_url"]),
        license_id=str(entry["license_id"]),
        license_url=str(entry["license_url"]) if entry.get("license_url") else None,
        content_type=str(entry["content_type"]),
        retrieved_at=str(entry["retrieved_at"]),
        path=str(entry["path"]),
        content_sha256=str(entry["content_sha256"]),
        created=created,
    )


def write_raw_snapshot(
    content: bytes,
    *,
    root: Path,
    source_id: str,
    source_version: str,
    source_url: str,
    license_id: str,
    license_url: str | None,
    content_type: str,
    retrieved_at: str | None = None,
) -> RawSnapshotInfo:
    """Archive exact source bytes and publish them through a manifest."""
    if not isinstance(content, bytes) or not content:
        raise RawSnapshotError("raw source content must be non-empty bytes")
    normalized_source = normalize_source_id(source_id)
    for name, value in (
        ("source_version", source_version),
        ("source_url", source_url),
        ("license_id", license_id),
        ("content_type", content_type),
    ):
        if not isinstance(value, str) or not value.strip():
            raise RawSnapshotError(f"{name} must be a non-empty string")
    if license_url is not None and not isinstance(license_url, str):
        raise RawSnapshotError("license_url must be a string or None")

    created_at = retrieved_at or datetime.now(UTC).isoformat()
    digest = hashlib.sha256(content).hexdigest()
    metadata = json.dumps(
        [normalized_source, source_version, source_url, license_id, license_url, content_type],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    metadata_digest = hashlib.sha256(metadata.encode("utf-8")).hexdigest()[:8]
    snapshot_id = f"raw-{digest[:24]}-{metadata_digest}"
    suffix = {
        "application/json": ".json",
        "text/csv": ".csv",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    }.get(content_type, ".bin")
    source_dir = _source_dir(root, normalized_source)
    relative_path = (source_dir / f"{snapshot_id}{suffix}").relative_to(root).as_posix()
    manifest_path = source_dir / RAW_MANIFEST
    if manifest_path.exists():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise RawSnapshotError(f"corrupt raw source manifest at {manifest_path}") from exc
        if (
            not isinstance(manifest, dict)
            or manifest.get("schema_version") != RAW_REFERENCE_MANIFEST_VERSION
            or manifest.get("source_id") != normalized_source
            or not isinstance(manifest.get("snapshots"), list)
        ):
            raise RawSnapshotError(f"malformed raw source manifest at {manifest_path}")
        previous = [dict(entry) for entry in manifest["snapshots"] if isinstance(entry, dict)]
    else:
        previous = []

    for entry in previous:
        if (
            entry.get("content_sha256") == digest
            and entry.get("source_version") == source_version
            and entry.get("source_url") == source_url
            and entry.get("license_id") == license_id
            and entry.get("license_url") == license_url
            and entry.get("content_type") == content_type
        ):
            path = _safe_path(root, str(entry["path"]))
            if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                raise RawSnapshotError(f"registered raw snapshot is missing or corrupt: {path}")
            return _entry_info(entry, created=False)

    target = _safe_path(root, relative_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        if hashlib.sha256(target.read_bytes()).hexdigest() != digest:
            raise RawSnapshotError(f"content-addressed raw path has different bytes: {target}")
    else:
        temp = target.with_suffix(target.suffix + ".tmp")
        temp.write_bytes(content)
        temp.replace(target)

    entry = {
        "id": snapshot_id,
        "source_id": normalized_source,
        "source_version": source_version,
        "source_url": source_url,
        "license_id": license_id,
        "license_url": license_url,
        "content_type": content_type,
        "retrieved_at": created_at,
        "path": relative_path,
        "content_sha256": digest,
    }
    manifest = {
        "schema_version": RAW_REFERENCE_MANIFEST_VERSION,
        "source_id": normalized_source,
        "updated_at": datetime.now(UTC).isoformat(),
        "snapshots": [*previous, entry],
        "latest": snapshot_id,
    }
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    temp_manifest = manifest_path.with_name(f"{RAW_MANIFEST}.tmp")
    temp_manifest.write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")
    temp_manifest.replace(manifest_path)
    return _entry_info(entry)


def read_raw_snapshot(root: Path, source_id: str, snapshot_id: str) -> bytes:
    """Read a registered raw payload and verify its content digest."""
    normalized_source = normalize_source_id(source_id)
    manifest_path = _source_dir(root, normalized_source) / RAW_MANIFEST
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise RawSnapshotError(f"no raw source manifest for {normalized_source}") from exc
    except json.JSONDecodeError as exc:
        raise RawSnapshotError(f"corrupt raw source manifest at {manifest_path}") from exc
    if (
        not isinstance(manifest, dict)
        or manifest.get("schema_version") != RAW_REFERENCE_MANIFEST_VERSION
        or manifest.get("source_id") != normalized_source
        or not isinstance(manifest.get("snapshots"), list)
    ):
        raise RawSnapshotError(f"malformed raw source manifest at {manifest_path}")
    entry = next(
        (
            item
            for item in manifest["snapshots"]
            if isinstance(item, dict) and item.get("id") == snapshot_id
        ),
        None,
    )
    if entry is None:
        raise RawSnapshotError(f"raw snapshot {snapshot_id!r} is not registered")
    path = _safe_path(root, str(entry.get("path", "")))
    try:
        content = path.read_bytes()
    except OSError as exc:
        raise RawSnapshotError(f"cannot read raw snapshot at {path}") from exc
    if hashlib.sha256(content).hexdigest() != entry.get("content_sha256"):
        raise RawSnapshotError(f"raw snapshot content hash does not match: {path}")
    return content
