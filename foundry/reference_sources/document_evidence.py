"""Bounded document-evidence adapters for equipment research sources."""

from __future__ import annotations

import bz2
import csv
import gzip
import io
import json
import re
import urllib.parse
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime

from foundry.provenance import content_sha256, normalize_source_id, stable_source_record_key

WIKIPEDIA_DUMP_SOURCE_ID = normalize_source_id("wikipedia-dump")
WIKIPEDIA_DUMP_SOURCE_URL = "https://dumps.wikimedia.org"
WIKIPEDIA_DUMP_SOURCE_VERSION = "mediawiki-xml-dump"
WIKIPEDIA_DUMP_LICENSE_ID = "CC-BY-SA-4.0-GFDL"
WIKIPEDIA_DUMP_LICENSE_URL = "https://creativecommons.org/licenses/by-sa/4.0/"

SIPRI_SOURCE_ID = normalize_source_id("sipri-arms-transfers")
SIPRI_SOURCE_URL = "https://www.sipri.org/databases/armstransfers"
SIPRI_SOURCE_VERSION = "sipri-authorized-export"
SIPRI_LICENSE_ID = "NOASSERTION"

UNROCA_SOURCE_ID = normalize_source_id("unroca")
UNROCA_SOURCE_URL = "https://www.unroca.org"
UNROCA_SOURCE_VERSION = "unroca-authorized-report"
UNROCA_LICENSE_ID = "NOASSERTION"

MAX_SOURCE_BYTES = 64 * 1024 * 1024
MAX_EXPANDED_BYTES = 256 * 1024 * 1024
MAX_PAGE_TEXT_BYTES = 8 * 1024 * 1024
MAX_DOCUMENTS = 100_000
_HTTP_IRI = re.compile(r"^https?://[^\s]+$")


class DocumentEvidenceError(ValueError):
    """Raised when an evidence payload cannot be safely normalized."""


@dataclass(frozen=True)
class DocumentEvidence:
    """One source document version retained without canonical identity claims."""

    source_id: str
    source_version: str
    license_id: str
    license_url: str | None
    retrieved_at: str
    record_id: str
    source_record_key: str
    uri: str
    title: str
    content_hash: str
    text: str = ""
    revision_id: str = ""
    revision_timestamp: str = ""

    def __post_init__(self) -> None:
        """Validate stable document metadata and normalize source identity."""
        object.__setattr__(self, "source_id", normalize_source_id(self.source_id))
        for field in (
            "source_version",
            "license_id",
            "record_id",
            "source_record_key",
            "uri",
            "title",
            "content_hash",
        ):
            value = getattr(self, field)
            if not isinstance(value, str) or not value.strip():
                raise DocumentEvidenceError(f"{field} must be a non-empty string")
            object.__setattr__(
                self, field, " ".join(value.split()) if field != "uri" else value.strip()
            )
        if not _HTTP_IRI.fullmatch(self.uri):
            raise DocumentEvidenceError("uri must be an absolute HTTP(S) IRI")
        if self.license_url is not None and not _HTTP_IRI.fullmatch(self.license_url):
            raise DocumentEvidenceError("license_url must be an absolute HTTP(S) IRI")
        try:
            retrieved = datetime.fromisoformat(self.retrieved_at.replace("Z", "+00:00"))
        except ValueError as exc:
            raise DocumentEvidenceError("retrieved_at must be ISO 8601") from exc
        if retrieved.tzinfo is None:
            raise DocumentEvidenceError("retrieved_at must include a timezone")
        if not isinstance(self.text, str):
            raise DocumentEvidenceError("text must be a string")
        if not isinstance(self.revision_id, str) or not isinstance(self.revision_timestamp, str):
            raise DocumentEvidenceError("revision metadata must be strings")
        if self.revision_timestamp:
            try:
                timestamp = datetime.fromisoformat(self.revision_timestamp.replace("Z", "+00:00"))
            except ValueError as exc:
                raise DocumentEvidenceError("revision_timestamp must be ISO 8601") from exc
            if timestamp.tzinfo is None:
                raise DocumentEvidenceError("revision_timestamp must include a timezone")

    def as_json(self, *, include_text: bool = False) -> dict[str, object]:
        """Serialize metadata for an external replay manifest."""
        payload = asdict(self)
        if not include_text:
            payload.pop("text", None)
        return payload


def _bounded(content: bytes, *, label: str) -> bytes:
    """Validate compressed or plain source bytes before parsing."""
    if not isinstance(content, bytes) or not content:
        raise DocumentEvidenceError(f"{label} payload must be non-empty bytes")
    if len(content) > MAX_SOURCE_BYTES:
        raise DocumentEvidenceError(f"{label} payload exceeds the {MAX_SOURCE_BYTES}-byte limit")
    return content


def _retrieved_at(value: str | None) -> str:
    """Return or validate a timezone-aware retrieval timestamp."""
    normalized = value or datetime.now(UTC).isoformat()
    try:
        timestamp = datetime.fromisoformat(normalized.replace("Z", "+00:00"))
    except ValueError as exc:
        raise DocumentEvidenceError("retrieved_at must be ISO 8601") from exc
    if timestamp.tzinfo is None:
        raise DocumentEvidenceError("retrieved_at must include a timezone")
    return normalized


def _limit(value: int, *, field: str, maximum: int) -> int:
    """Validate a positive bounded parser argument."""
    if isinstance(value, bool) or not 1 <= value <= maximum:
        raise DocumentEvidenceError(f"{field} must be between 1 and {maximum}")
    return value


def _text(value: object, *, field: str, required: bool = True) -> str:
    """Normalize one source text field."""
    if not isinstance(value, str):
        if required:
            raise DocumentEvidenceError(f"{field} must be a string")
        return ""
    normalized = " ".join(value.split())
    if required and not normalized:
        raise DocumentEvidenceError(f"{field} must be a non-empty string")
    return normalized


def _source_record(
    *,
    source_id: str,
    source_version: str,
    license_id: str,
    license_url: str | None,
    retrieved_at: str,
    record_id: str,
    uri: str,
    title: str,
    text: str,
    revision_id: str = "",
    revision_timestamp: str = "",
) -> DocumentEvidence:
    """Build one validated document-evidence record."""
    normalized_source = normalize_source_id(source_id)
    body_hash = content_sha256(text if text else f"{uri}\0{title}")
    return DocumentEvidence(
        source_id=normalized_source,
        source_version=source_version,
        license_id=license_id,
        license_url=license_url,
        retrieved_at=retrieved_at,
        record_id=record_id,
        source_record_key=stable_source_record_key(normalized_source, record_id),
        uri=uri,
        title=title,
        content_hash=body_hash,
        text=text,
        revision_id=revision_id,
        revision_timestamp=revision_timestamp,
    )


def _expanded_xml(content: bytes) -> bytes:
    """Expand one supported XML compression wrapper with an output bound."""
    if content.startswith(b"\x1f\x8b"):
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(content)) as stream:
                expanded = stream.read(MAX_EXPANDED_BYTES + 1)
        except OSError as exc:
            raise DocumentEvidenceError(f"gzip XML dump cannot be read: {exc}") from exc
    elif content.startswith(b"BZh"):
        try:
            decompressor = bz2.BZ2Decompressor()
            expanded = decompressor.decompress(content, max_length=MAX_EXPANDED_BYTES + 1)
        except OSError as exc:
            raise DocumentEvidenceError(f"bzip2 XML dump cannot be read: {exc}") from exc
    else:
        expanded = content
    if len(expanded) > MAX_EXPANDED_BYTES:
        raise DocumentEvidenceError(
            f"expanded XML dump exceeds the {MAX_EXPANDED_BYTES}-byte limit"
        )
    return expanded


def _local_name(tag: str) -> str:
    """Return the local name of a namespaced XML tag."""
    return tag.rsplit("}", 1)[-1]


def _child_text(element: ET.Element, name: str) -> str:
    """Find the first descendant with a local name and return compact text."""
    for child in element.iter():
        if _local_name(child.tag) == name:
            return " ".join((child.text or "").split())
    return ""


def _child_raw_text(element: ET.Element, name: str) -> str:
    """Find a descendant and preserve its text bytes as decoded Unicode."""
    for child in element.iter():
        if _local_name(child.tag) == name:
            return child.text or ""
    return ""


def parse_wikipedia_xml_dump(
    content: bytes,
    *,
    source_version: str,
    retrieved_at: str | None = None,
    license_id: str = WIKIPEDIA_DUMP_LICENSE_ID,
    license_url: str | None = WIKIPEDIA_DUMP_LICENSE_URL,
    source_uri: str = WIKIPEDIA_DUMP_SOURCE_URL,
    wiki: str = "en",
    max_documents: int = 1_000,
    max_text_bytes: int = MAX_PAGE_TEXT_BYTES,
) -> tuple[DocumentEvidence, ...]:
    """Stream bounded MediaWiki XML pages into document evidence."""
    payload = _expanded_xml(_bounded(content, label="Wikipedia XML dump"))
    limit = _limit(max_documents, field="max_documents", maximum=MAX_DOCUMENTS)
    text_limit = _limit(max_text_bytes, field="max_text_bytes", maximum=MAX_PAGE_TEXT_BYTES)
    if not re.fullmatch(r"[a-z][a-z0-9-]{1,15}", wiki):
        raise DocumentEvidenceError("wiki must be a normalized project code")
    retrieved = _retrieved_at(retrieved_at)
    records: list[DocumentEvidence] = []
    try:
        for _, page in ET.iterparse(io.BytesIO(payload), events=("end",)):
            if _local_name(page.tag) != "page":
                continue
            page_id = _child_text(page, "id")
            title = _child_text(page, "title")
            revision = next(
                (node for node in page.iter() if _local_name(node.tag) == "revision"),
                None,
            )
            revision_id = _child_text(revision, "id") if revision is not None else ""
            revision_timestamp = _child_text(revision, "timestamp") if revision is not None else ""
            text = _child_raw_text(revision, "text") if revision is not None else ""
            page.clear()
            if not page_id or not title or not revision_id or not revision_timestamp or not text:
                continue
            if len(text.encode("utf-8")) > text_limit:
                continue
            uri = f"https://{wiki}.wikipedia.org/wiki/{urllib.parse.quote(title.replace(' ', '_'))}"
            records.append(
                _source_record(
                    source_id=WIKIPEDIA_DUMP_SOURCE_ID,
                    source_version=source_version,
                    license_id=license_id,
                    license_url=license_url,
                    retrieved_at=retrieved,
                    record_id=f"page:{page_id}",
                    uri=uri,
                    title=title,
                    text=text,
                    revision_id=revision_id,
                    revision_timestamp=revision_timestamp,
                )
            )
            if len(records) >= limit:
                break
    except ET.ParseError as exc:
        raise DocumentEvidenceError(f"Wikipedia XML dump cannot be parsed: {exc}") from exc
    if not records:
        raise DocumentEvidenceError("Wikipedia XML dump contains no usable pages")
    return tuple(records)


def _manifest_rows(document: object) -> list[Mapping[str, object]]:
    """Extract document rows from an object or a ``documents`` envelope."""
    if isinstance(document, list):
        rows = document
    elif isinstance(document, Mapping):
        rows = document.get("documents")
    else:
        rows = None
    if not isinstance(rows, list) or not rows:
        raise DocumentEvidenceError("document manifest must contain a non-empty documents list")
    if any(not isinstance(row, Mapping) for row in rows):
        raise DocumentEvidenceError("document manifest rows must be objects")
    return rows  # type: ignore[return-value]


def parse_document_manifest_json(
    content: bytes,
    *,
    source_id: str,
    source_version: str,
    license_id: str,
    license_url: str | None = None,
    retrieved_at: str | None = None,
    max_documents: int = 10_000,
) -> tuple[DocumentEvidence, ...]:
    """Parse an authorized JSON document/row manifest without entity mapping."""
    payload = _bounded(content, label="document manifest")
    limit = _limit(max_documents, field="max_documents", maximum=MAX_DOCUMENTS)
    retrieved = _retrieved_at(retrieved_at)
    try:
        document = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DocumentEvidenceError("document manifest is not valid UTF-8 JSON") from exc
    rows = _manifest_rows(document)
    if len(rows) > limit:
        raise DocumentEvidenceError(f"document manifest exceeds the {limit}-row limit")
    records: list[DocumentEvidence] = []
    seen: dict[str, DocumentEvidence] = {}
    for index, row in enumerate(rows):
        record_id = _text(row.get("record_id", row.get("id")), field=f"row {index} record_id")
        title = _text(row.get("title"), field=f"row {index} title")
        uri = _text(row.get("uri", row.get("url")), field=f"row {index} uri")
        raw_text = row.get("text", row.get("content", ""))
        if not isinstance(raw_text, str):
            raise DocumentEvidenceError(f"row {index} text must be a string")
        text = raw_text
        item = _source_record(
            source_id=source_id,
            source_version=source_version,
            license_id=license_id,
            license_url=license_url,
            retrieved_at=_retrieved_at(str(row.get("retrieved_at")))
            if row.get("retrieved_at")
            else retrieved,
            record_id=record_id,
            uri=uri,
            title=title,
            text=text,
            revision_id=_text(row.get("revision_id", ""), field="revision_id", required=False),
            revision_timestamp=_text(
                row.get("revision_timestamp", ""), field="revision_timestamp", required=False
            ),
        )
        prior = seen.get(item.source_record_key)
        if prior is not None and prior != item:
            raise DocumentEvidenceError(f"conflicting duplicate record_id {record_id!r}")
        if prior is None:
            seen[item.source_record_key] = item
            records.append(item)
    if not records:
        raise DocumentEvidenceError("document manifest contains no usable records")
    return tuple(records)


def parse_document_manifest_csv(
    content: bytes,
    *,
    source_id: str,
    source_version: str,
    license_id: str,
    license_url: str | None = None,
    retrieved_at: str | None = None,
    max_documents: int = 10_000,
) -> tuple[DocumentEvidence, ...]:
    """Parse an authorized CSV document/row manifest."""
    payload = _bounded(content, label="document CSV")
    try:
        text = payload.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise DocumentEvidenceError("document CSV is not valid UTF-8") from exc
    rows = list(csv.DictReader(io.StringIO(text, newline="")))
    if not rows:
        raise DocumentEvidenceError("document CSV contains no rows")
    return parse_document_manifest_json(
        json.dumps({"documents": rows}).encode("utf-8"),
        source_id=source_id,
        source_version=source_version,
        license_id=license_id,
        license_url=license_url,
        retrieved_at=retrieved_at,
        max_documents=max_documents,
    )
