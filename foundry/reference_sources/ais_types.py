"""AIS ship-type vocabulary extraction from ITU-R M.1371-6."""

from __future__ import annotations

import re
import time
import urllib.error
import urllib.request
import zipfile
from datetime import UTC, datetime
from io import BytesIO
from xml.etree import ElementTree

from foundry.provenance import normalize_source_id, stable_source_record_key
from foundry.reference import ReferenceConcept, ReferenceLabel

ITU_SOURCE_ID = normalize_source_id("itu-r-m1371")
ITU_SOURCE_URL = (
    "https://www.itu.int/dms_pubrec/itu-r/rec/m/R-REC-M.1371-6-202602-I%21%21MSW-E.docx"
)
ITU_SOURCE_VERSION = "ITU-R M.1371-6 (02/2026)"
ITU_LICENSE_ID = "NOASSERTION"
ITU_LICENSE_URL = "https://www.itu.int/en/about/Pages/terms-of-use.aspx"
ITU_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
AIS_SCHEME_ID = "urn:vehicle:scheme:ais:itu-r-m1371-6:2026-02"
AIS_GROUP_SCHEME_ID = f"{AIS_SCHEME_ID}:groups"
_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_W = {"w": _W_NS}


class AISSourceError(RuntimeError):
    """Raised when the ITU source cannot be fetched or parsed safely."""


def _get_bytes(url: str, timeout: float) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "ontology-research/0.1"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            content = response.read()
    except (urllib.error.URLError, TimeoutError) as exc:
        raise AISSourceError(f"ITU source is unreachable: {exc}") from exc
    if not content:
        raise AISSourceError("ITU source returned an empty payload")
    return content


def fetch_itu_recommendation(*, timeout: float = 60.0, retries: int = 2) -> bytes:
    """Fetch the official M.1371-6 DOCX with bounded retries."""
    last_error: Exception | None = None
    for attempt in range(retries + 1):
        try:
            return _get_bytes(ITU_SOURCE_URL, timeout)
        except AISSourceError as exc:
            last_error = exc
            if attempt == retries:
                break
            time.sleep(float(attempt + 1))
    raise AISSourceError(f"ITU fetch failed after {retries + 1} attempts: {last_error}")


def _table_rows(table: ElementTree.Element) -> list[list[str]]:
    """Extract normalized cell text from a WordprocessingML table."""
    rows: list[list[str]] = []
    for row in table.findall("./w:tr", _W):
        cells: list[str] = []
        for cell in row.findall("./w:tc", _W):
            text = "".join(node.text or "" for node in cell.findall(".//w:t", _W))
            cells.append(" ".join(text.split()))
        rows.append(cells)
    return rows


def _heading_slug(label: str) -> str:
    """Return a stable slug for one source heading."""
    normalized = label.casefold().replace("(", "").replace(")", "")
    slug = re.sub(r"[^a-z0-9]+", "-", normalized).strip("-")
    if not slug:
        raise AISSourceError(f"cannot create stable heading identifier for {label!r}")
    return slug


def _concept_source_record_key(record_id: str) -> str:
    return stable_source_record_key(ITU_SOURCE_ID, f"table-51:{record_id}")


def parse_ais_ship_type_concepts(
    content: bytes, *, retrieved_at: str | None = None
) -> tuple[ReferenceConcept, ...]:
    """Parse Table 51 and the AIS field's unavailable value into concepts.

    Table headings become broader concepts in a separate grouping scheme.
    Numeric codes remain classification concepts; no vessel model or subtype
    is inferred from a code.
    """
    try:
        with zipfile.ZipFile(BytesIO(content)) as archive:
            document = ElementTree.fromstring(archive.read("word/document.xml"))
    except (zipfile.BadZipFile, KeyError, ElementTree.ParseError) as exc:
        raise AISSourceError("ITU payload is not a readable Word document") from exc

    tables = document.findall(".//w:tbl", _W)
    start_index = None
    for index, table in enumerate(tables):
        rows = _table_rows(table)
        if rows and rows[0][:2] == ["Identifier No.", "Type of ship"]:
            start_index = index
            break
    if start_index is None:
        raise AISSourceError("ITU document does not contain AIS Table 51")

    fetched_at = retrieved_at or datetime.now(UTC).isoformat()
    groups: dict[str, ReferenceConcept] = {}
    code_rows: dict[str, tuple[str, str]] = {}
    active_heading: str | None = None
    for table in tables[start_index:]:
        rows = _table_rows(table)
        if rows and rows[0][:1] == ["Parameter"]:
            break
        for cells in rows:
            if not cells:
                continue
            first = cells[0].strip()
            second = cells[1].strip() if len(cells) > 1 else ""
            if first == "Identifier No.":
                continue
            if re.fullmatch(r"\d{2}", first):
                if first in code_rows:
                    raise AISSourceError(f"duplicate AIS Table 51 code {first}")
                if not second:
                    raise AISSourceError(f"AIS Table 51 code {first} has no label")
                code_rows[first] = (second, active_heading or "")
                continue
            if first and not second:
                active_heading = first
                slug = _heading_slug(first)
                group_id = f"{AIS_GROUP_SCHEME_ID}#{slug}"
                groups.setdefault(
                    slug,
                    ReferenceConcept(
                        source_record_key=_concept_source_record_key(f"group:{slug}"),
                        source_id=ITU_SOURCE_ID,
                        source_version=ITU_SOURCE_VERSION,
                        license_id=ITU_LICENSE_ID,
                        license_url=ITU_LICENSE_URL,
                        retrieved_at=fetched_at,
                        concept_id=group_id,
                        scheme_id=AIS_GROUP_SCHEME_ID,
                        code=f"group:{slug}",
                        labels=(ReferenceLabel(language="en", value=first),),
                    ),
                )

    expected_codes = {f"{number:02d}" for number in range(1, 100)}
    actual_codes = set(code_rows)
    if actual_codes != expected_codes:
        missing = sorted(expected_codes - actual_codes)
        extra = sorted(actual_codes - expected_codes)
        raise AISSourceError(
            f"AIS Table 51 must contain codes 01-99 (missing={missing}, extra={extra})"
        )

    records = list(groups.values())
    for code, (label, heading) in sorted(code_rows.items()):
        broader_ids: tuple[str, ...] = ()
        if heading:
            broader_ids = (f"{AIS_GROUP_SCHEME_ID}#{_heading_slug(heading)}",)
        records.append(
            ReferenceConcept(
                source_record_key=_concept_source_record_key(f"code:{code}"),
                source_id=ITU_SOURCE_ID,
                source_version=ITU_SOURCE_VERSION,
                license_id=ITU_LICENSE_ID,
                license_url=ITU_LICENSE_URL,
                retrieved_at=fetched_at,
                concept_id=f"{AIS_SCHEME_ID}#{code}",
                scheme_id=AIS_SCHEME_ID,
                code=code,
                labels=(ReferenceLabel(language="en", value=label),),
                broader_ids=broader_ids,
            )
        )

    records.append(
        ReferenceConcept(
            source_record_key=_concept_source_record_key("field-value:0"),
            source_id=ITU_SOURCE_ID,
            source_version=ITU_SOURCE_VERSION,
            license_id=ITU_LICENSE_ID,
            license_url=ITU_LICENSE_URL,
            retrieved_at=fetched_at,
            concept_id=f"{AIS_SCHEME_ID}#0",
            scheme_id=AIS_SCHEME_ID,
            code="0",
            labels=(ReferenceLabel(language="en", value="Not available or no ship (default)"),),
        )
    )
    return tuple(sorted(records, key=lambda record: (record.scheme_id, record.code)))
