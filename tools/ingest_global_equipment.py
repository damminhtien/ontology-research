"""Archive and normalize the first global equipment source adapters."""

from __future__ import annotations

import argparse
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if REPO_ROOT.as_posix() not in sys.path:
    sys.path.insert(0, REPO_ROOT.as_posix())

from foundry.reference import (  # noqa: E402
    ReferenceAssertion,
    ReferenceConcept,
    ReferenceEntity,
    default_reference_root,
    write_reference_snapshot,
)
from foundry.reference import ReferenceError as ReferenceLaneError  # noqa: E402
from foundry.reference_sources.faa_aircraft import (  # noqa: E402
    FAA_SOURCE_ID,
    FaaAircraftReferenceError,
    import_faa_acftref_file,
)
from foundry.reference_sources.global_equipment import (  # noqa: E402
    EUROPEANA_LICENSE_ID,
    EUROPEANA_LICENSE_URL,
    EUROPEANA_SOURCE_ID,
    EUROPEANA_SOURCE_URL,
    NHTSA_VPIC_LICENSE_ID,
    NHTSA_VPIC_SOURCE_ID,
    OPENDRONELIST_LICENSE_ID,
    OPENDRONELIST_LICENSE_URL,
    OPENDRONELIST_RAW_URL,
    OPENDRONELIST_SOURCE_ID,
    OPENDRONELIST_SOURCE_URL,
    OPENDRONELIST_SOURCE_VERSION,
    SMITHSONIAN_LICENSE_ID,
    SMITHSONIAN_LICENSE_URL,
    SMITHSONIAN_SOURCE_ID,
    SMITHSONIAN_SOURCE_URL,
    GlobalEquipmentSourceError,
    build_europeana_search_url,
    build_nhtsa_vpic_url,
    build_smithsonian_search_url,
    fetch_source_bytes,
    parse_europeana_search_json,
    parse_nhtsa_vpic_json,
    parse_opendronelist_csv,
    parse_smithsonian_search_json,
)
from foundry.reference_sources.linked_data import (  # noqa: E402
    DBPEDIA_LICENSE_ID,
    DBPEDIA_LICENSE_URL,
    DBPEDIA_SOURCE_ID,
    DBPEDIA_SOURCE_URL,
    DBPEDIA_SOURCE_VERSION,
    EMSA_CISE_LICENSE_ID,
    EMSA_CISE_SOURCE_ID,
    EMSA_CISE_SOURCE_URL,
    EMSA_CISE_SOURCE_VERSION,
    ICST_COM_LICENSE_ID,
    ICST_COM_SOURCE_ID,
    ICST_COM_SOURCE_URL,
    ICST_COM_SOURCE_VERSION,
    LinkedDataSourceError,
    build_dbpedia_sparql_url,
    parse_dbpedia_sparql_json,
    parse_skos_rdf,
    parse_xml_schema_vocabulary,
)
from foundry.reference_sources.raw import RawSnapshotError, write_raw_snapshot  # noqa: E402

FAA_SOURCE_VERSION = "faa-acftref-local"
NHTSA_SOURCE_VERSION = "nhtsa-vpic-api-v1"
SMITHSONIAN_SOURCE_VERSION = "smithsonian-edan-api-v1"

NormalizedRecord = ReferenceConcept | ReferenceEntity | ReferenceAssertion


def _retrieved_at(value: str | None) -> str:
    """Return an explicit retrieval timestamp for a reproducible run."""
    if value:
        return value
    return datetime.now(UTC).isoformat()


def _read_path(path: Path) -> bytes:
    """Read one local source payload without silently accepting an empty file."""
    try:
        payload = path.expanduser().resolve().read_bytes()
    except OSError as exc:
        raise GlobalEquipmentSourceError(f"cannot read source path {path}: {exc}") from exc
    if not payload:
        raise GlobalEquipmentSourceError(f"source path {path} is empty")
    return payload


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source",
        required=True,
        choices=(
            "faa",
            "opendronelist",
            "nhtsa-vpic",
            "smithsonian",
            "europeana",
            "icst-com",
            "emsa-cise",
            "dbpedia",
        ),
    )
    parser.add_argument("--path", type=Path, help="read a previously downloaded source payload")
    parser.add_argument("--root", type=Path, default=default_reference_root())
    parser.add_argument("--source-version")
    parser.add_argument("--retrieved-at")
    parser.add_argument("--max-records", type=int, default=10_000)
    parser.add_argument("--max-models", type=int, default=500)
    parser.add_argument(
        "--endpoint-kind",
        choices=("makes", "models"),
        default="makes",
        help="vPIC endpoint to fetch or replay",
    )
    parser.add_argument("--make-id", help="vPIC make ID required for --endpoint-kind models")
    parser.add_argument("--query", default="aircraft", help="Smithsonian EDAN search query")
    parser.add_argument(
        "--sparql-query",
        help="bounded SELECT query for --source dbpedia; local payloads use --path",
    )
    parser.add_argument(
        "--url",
        help="explicit URL for an archived linked-data payload; prefer --path for replay",
    )
    parser.add_argument(
        "--rdf-format",
        choices=("turtle", "xml", "json-ld", "nt", "n3", "trig"),
        help="RDF serialization for --source icst-com",
    )
    parser.add_argument("--scheme-id", help="source vocabulary scheme IRI")
    parser.add_argument(
        "--entity-kind",
        default="equipment_model",
        choices=("vehicle_model", "vehicle_family", "equipment_model", "physical_asset", "system"),
        help="reference entity kind for --source dbpedia",
    )
    parser.add_argument(
        "--api-key",
        help="Smithsonian or Europeana API key; prefer the matching environment variable",
    )
    parser.add_argument("--rows", type=int, default=100)
    parser.add_argument("--timeout", type=float, default=60.0)
    return parser


def _non_faa_input(args: argparse.Namespace) -> tuple[bytes, str, str, str]:
    """Resolve one non-FAA payload and its source metadata."""
    if args.source in {"icst-com", "emsa-cise", "dbpedia"}:
        defaults = {
            "icst-com": (ICST_COM_SOURCE_VERSION, ICST_COM_SOURCE_URL, "application/rdf+xml"),
            "emsa-cise": (EMSA_CISE_SOURCE_VERSION, EMSA_CISE_SOURCE_URL, "application/xml"),
            "dbpedia": (
                DBPEDIA_SOURCE_VERSION,
                DBPEDIA_SOURCE_URL,
                "application/sparql-results+json",
            ),
        }
        source_version, default_url, content_type = defaults[args.source]
        source_url = args.url or default_url
        if args.path:
            return (
                _read_path(args.path),
                args.source_version or source_version,
                source_url,
                content_type,
            )
        if args.source == "dbpedia":
            if not args.sparql_query:
                raise GlobalEquipmentSourceError(
                    "DBpedia fetch requires --path, --url or --sparql-query"
                )
            request_url = build_dbpedia_sparql_url(
                endpoint=source_url,
                query=args.sparql_query,
                max_rows=args.rows,
            )
        elif args.url:
            request_url = args.url
        else:
            raise GlobalEquipmentSourceError(f"{args.source} fetch requires --path or --url")
        return (
            fetch_source_bytes(request_url, timeout=args.timeout),
            args.source_version or source_version,
            request_url,
            content_type,
        )

    if args.source == "opendronelist":
        source_version = args.source_version or OPENDRONELIST_SOURCE_VERSION
        source_url = OPENDRONELIST_SOURCE_URL if args.path else OPENDRONELIST_RAW_URL
        content_type = "text/csv"
        payload = (
            _read_path(args.path)
            if args.path
            else fetch_source_bytes(source_url, timeout=args.timeout)
        )
        return payload, source_version, source_url, content_type

    if args.source == "nhtsa-vpic":
        source_url = build_nhtsa_vpic_url(
            endpoint_kind=args.endpoint_kind,
            make_id=args.make_id,
        )
        source_version = args.source_version or (
            f"{NHTSA_SOURCE_VERSION}:{args.endpoint_kind}"
            + (f":{args.make_id}" if args.make_id else "")
        )
        payload = (
            _read_path(args.path)
            if args.path
            else fetch_source_bytes(source_url, timeout=args.timeout)
        )
        return payload, source_version, source_url, "application/json"

    if args.source == "europeana":
        api_key = args.api_key or os.environ.get("EUROPEANA_API_KEY")
        if args.path:
            return (
                _read_path(args.path),
                args.source_version or f"europeana-records-api-v2:{args.query}",
                EUROPEANA_SOURCE_URL,
                "application/json",
            )
        if not api_key:
            raise GlobalEquipmentSourceError(
                "Europeana fetch requires --api-key or EUROPEANA_API_KEY"
            )
        request_url = build_europeana_search_url(
            query=args.query,
            api_key=api_key,
            rows=args.rows,
        )
        payload = fetch_source_bytes(request_url, timeout=args.timeout)
        return (
            payload,
            args.source_version or f"europeana-records-api-v2:{args.query}",
            EUROPEANA_SOURCE_URL,
            "application/json",
        )

    api_key = args.api_key or os.environ.get("SMITHSONIAN_API_KEY")
    if args.path:
        source_version = args.source_version or SMITHSONIAN_SOURCE_VERSION
        return _read_path(args.path), source_version, SMITHSONIAN_SOURCE_URL, "application/json"
    if not api_key:
        raise GlobalEquipmentSourceError(
            "Smithsonian fetch requires --api-key or SMITHSONIAN_API_KEY"
        )
    request_url = build_smithsonian_search_url(
        query=args.query,
        api_key=api_key,
        rows=args.rows,
    )
    payload = fetch_source_bytes(request_url, timeout=args.timeout)
    return (
        payload,
        args.source_version or f"{SMITHSONIAN_SOURCE_VERSION}:{args.query}",
        SMITHSONIAN_SOURCE_URL,
        "application/json",
    )


def _parse_non_faa(
    args: argparse.Namespace,
    payload: bytes,
    source_version: str,
    retrieved_at: str,
) -> tuple[NormalizedRecord, ...]:
    """Map one archived non-FAA payload into typed normalized records."""
    if args.source == "icst-com":
        return parse_skos_rdf(
            payload,
            source_id=ICST_COM_SOURCE_ID,
            source_version=source_version,
            license_id=ICST_COM_LICENSE_ID,
            retrieved_at=retrieved_at,
            source_uri=ICST_COM_SOURCE_URL,
            rdf_format=args.rdf_format,
            fallback_scheme_id=args.scheme_id or "urn:source:icst-com",
            max_concepts=args.max_records,
        )
    if args.source == "emsa-cise":
        return parse_xml_schema_vocabulary(
            payload,
            source_id=EMSA_CISE_SOURCE_ID,
            source_version=source_version,
            license_id=EMSA_CISE_LICENSE_ID,
            retrieved_at=retrieved_at,
            source_uri=EMSA_CISE_SOURCE_URL,
            scheme_id=args.scheme_id or "urn:source:emsa-cise",
            max_concepts=args.max_records,
        )
    if args.source == "dbpedia":
        return parse_dbpedia_sparql_json(
            payload,
            source_version=source_version,
            license_id=DBPEDIA_LICENSE_ID,
            license_url=DBPEDIA_LICENSE_URL,
            retrieved_at=retrieved_at,
            source_uri=DBPEDIA_SOURCE_URL,
            entity_kind=args.entity_kind,
            max_records=args.max_records,
        )
    if args.source == "opendronelist":
        return parse_opendronelist_csv(
            payload,
            source_version=source_version,
            retrieved_at=retrieved_at,
            max_records=args.max_records,
        )
    if args.source == "nhtsa-vpic":
        return parse_nhtsa_vpic_json(
            payload,
            source_version=source_version,
            endpoint_kind=args.endpoint_kind,
            retrieved_at=retrieved_at,
            max_records=args.max_records,
        )
    if args.source == "europeana":
        return parse_europeana_search_json(
            payload,
            source_version=source_version,
            retrieved_at=retrieved_at,
            max_records=args.max_records,
        )
    return parse_smithsonian_search_json(
        payload,
        source_version=source_version,
        retrieved_at=retrieved_at,
        max_records=args.max_records,
    )


def _summary(records: tuple[NormalizedRecord, ...]) -> str:
    """Summarize normalized row counts for the command result."""
    concepts = sum(isinstance(record, ReferenceConcept) for record in records)
    entities = sum(isinstance(record, ReferenceEntity) for record in records)
    assertions = sum(isinstance(record, ReferenceAssertion) for record in records)
    return f"{entities} entities, {concepts} concepts, {assertions} assertions"


def main() -> int:
    """Archive raw bytes before publishing a normalized reference snapshot."""
    parser = _parser()
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    if args.source == "faa" and not args.path:
        parser.error("--path is required for --source faa")
    if args.source == "nhtsa-vpic" and args.endpoint_kind == "models" and not args.make_id:
        parser.error("--make-id is required for vPIC models")

    root = args.root.expanduser().resolve()
    retrieval = _retrieved_at(args.retrieved_at)
    try:
        if args.source == "faa":
            records, raw_info = import_faa_acftref_file(
                path=args.path,
                root=root,
                source_version=args.source_version or FAA_SOURCE_VERSION,
                retrieved_at=retrieval,
                max_models=args.max_models,
            )
            source_id = FAA_SOURCE_ID
        else:
            payload, source_version, source_url, content_type = _non_faa_input(args)
            source_id = {
                "opendronelist": OPENDRONELIST_SOURCE_ID,
                "nhtsa-vpic": NHTSA_VPIC_SOURCE_ID,
                "smithsonian": SMITHSONIAN_SOURCE_ID,
                "europeana": EUROPEANA_SOURCE_ID,
                "icst-com": ICST_COM_SOURCE_ID,
                "emsa-cise": EMSA_CISE_SOURCE_ID,
                "dbpedia": DBPEDIA_SOURCE_ID,
            }[args.source]
            license_id = {
                "opendronelist": OPENDRONELIST_LICENSE_ID,
                "nhtsa-vpic": NHTSA_VPIC_LICENSE_ID,
                "smithsonian": SMITHSONIAN_LICENSE_ID,
                "europeana": EUROPEANA_LICENSE_ID,
                "icst-com": ICST_COM_LICENSE_ID,
                "emsa-cise": EMSA_CISE_LICENSE_ID,
                "dbpedia": DBPEDIA_LICENSE_ID,
            }[args.source]
            license_url = {
                "opendronelist": OPENDRONELIST_LICENSE_URL,
                "nhtsa-vpic": None,
                "smithsonian": SMITHSONIAN_LICENSE_URL,
                "europeana": EUROPEANA_LICENSE_URL,
                "icst-com": None,
                "emsa-cise": None,
                "dbpedia": DBPEDIA_LICENSE_URL,
            }[args.source]
            raw_info = write_raw_snapshot(
                payload,
                root=root,
                source_id=source_id,
                source_version=source_version,
                source_url=source_url,
                license_id=license_id,
                license_url=license_url,
                content_type=content_type,
                retrieved_at=retrieval,
            )
            records = _parse_non_faa(args, payload, source_version, retrieval)
        snapshot = write_reference_snapshot(records, root=root)
    except (
        FaaAircraftReferenceError,
        GlobalEquipmentSourceError,
        LinkedDataSourceError,
        OSError,
        ReferenceLaneError,
        RawSnapshotError,
        ValueError,
    ) as exc:
        parser.error(str(exc))

    print(
        f"{args.source}: {_summary(records)}; raw={raw_info.id}; "
        f"snapshot={snapshot.id}; source={source_id}; license={snapshot.license_id}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
