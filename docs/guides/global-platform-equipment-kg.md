# Global Platform and Equipment Knowledge Graph

This module is the reusable reference-data lane for civilian and military
platforms, equipment, and engineered systems. It is designed for entity
resolution, OSINT, data fusion, and GeoAnalytics. It is not a flat catalogue
of specifications and it does not promote a source label directly into a
canonical entity.

## Architecture

Every source follows the same boundary:

```text
source adapter
    -> immutable raw snapshot
    -> typed normalized records
    -> schema and source-quality validation
    -> candidate crosswalk / entity-resolution review
    -> canonical assertions and downstream projections
```

The adapter only parses a supplied payload. The CLI archives the exact bytes
before publishing the normalized snapshot. This keeps a run replayable when a
mapping rule changes, a source corrects a row, or an entity-resolution policy
is reevaluated. A source record key is stable for the source-local record; a
new source version keeps the old assertion available instead of overwriting
it.

Normalized snapshots use the existing reference lane:

```text
<reference-root>/raw/sources/<source-hash>/manifest.json
<reference-root>/raw/sources/<source-hash>/<raw-snapshot>.<ext>
<reference-root>/sources/<source-hash>/manifest.json
<reference-root>/sources/<source-hash>/<snapshot>/concepts.parquet
<reference-root>/sources/<source-hash>/<snapshot>/entities.parquet
<reference-root>/sources/<source-hash>/<snapshot>/assertions.parquet
```

The raw and normalized manifests retain source version, license fields,
retrieval time, source URL and SHA-256 content identity. Repeating the same
payload with the same metadata is idempotent.

## Entity model

The core distinguishes catalogue levels from physical instances:

| Level | Reference representation | Example |
|---|---|---|
| Product family | `ReferenceEntity` or canonical `equipment:ProductFamily` | Boeing 737 |
| Product model | `ReferenceEntity(entity_kind="equipment_model")` or `vehicle_model` where the source is vehicle-specific | Boeing 737-800 |
| Product variant | `equipment:ProductVariant` linked with `equipment:variantOf` | Boeing 737-800BCF |
| Physical asset | `ReferenceEntity(entity_kind="physical_asset")` | A museum aircraft record |
| Manufacturer | `ReferenceEntity(entity_kind="manufacturer")` | Boeing |
| Classification | `ReferenceConcept` plus an assertion | Multirotor, FAA aircraft type |
| Source record | Source-qualified row/response identity | One EDAN row or vPIC response row |
| Assertion | `ReferenceAssertion` | “Model has camera”, with locator and license |

The unmanned dimension is orthogonal to the air, ground, and maritime
dimensions. The platform module therefore provides `UAV`, `UGV`, `USV`,
`UnmannedSystem`, `GroundVehicle`, and `MaritimeVehicle` without duplicating a
separate model hierarchy for every operating domain.

Numeric source fields are represented as a `equipment:Specification` assertion
bundle with a kind, decimal value, and unit. This preserves the difference
between a reported value and a canonical normalized measurement. Boolean source
fields and model year are typed assertions. Conflicting values from different
source versions remain separate assertions and can be arbitrated downstream.

## Implemented initial source set

| Source | Adapter / command | Records retained | License policy |
|---|---|---|---|
| Wikidata | Existing aviation/maritime reference builders and lane | QID entities, labels, taxonomy, manufacturer relations, source assertions | CC0 metadata; retain revision/source provenance |
| FAA Aircraft Reference | `tools/build_faa_reference.py` and `--source faa` | Bounded make/model/series entities and source code concepts | `NOASSERTION`; preserve FAA terms and do not assume redistribution |
| OpenDroneList | `parse_opendronelist_csv`, `--source opendronelist` | Manufacturers, equipment models, class concepts, numeric specs, camera/toy flags | MIT as declared by the repository; pin the upstream commit |
| NHTSA vPIC | `parse_nhtsa_vpic_json`, `--source nhtsa-vpic` | US make/model entities and model-year assertions | `NOASSERTION`; public API access does not imply bulk redistribution |
| Smithsonian Open Access | `parse_smithsonian_search_json`, `--source smithsonian` | Eligible historical equipment records as physical-asset references | CC0/public-domain evidence required by default; retain per-item rights |
| Europeana | `parse_europeana_search_json`, `--source europeana` | Metadata-only historical equipment records as physical-asset references | CC0 for Europeana metadata; preserve each item's `edm:rights`; no media download |
| ICST-COM | `parse_skos_rdf`, `--source icst-com` | EU ship-type concepts, notation, labels and broader links | `NOASSERTION` until dataset asset terms are reviewed; retain EU Vocabularies attribution |
| EMSA CISE | `parse_xml_schema_vocabulary`, `--source emsa-cise` | CISE XML Schema element/type/enumeration vocabulary | `NOASSERTION`; retain EMSA/JRC source version and schema attribution |
| DBpedia | `parse_dbpedia_sparql_json`, `--source dbpedia` | Source resources, multilingual labels, abstracts and `owl:sameAs` evidence | Preserve DBpedia/Wikimedia attribution and share-alike obligations; enrichment only |

The exact source registry entries are in
[`config/source_registry.json`](https://github.com/damminhtien/ontology-research/blob/main/config/source_registry.json). Source
IDs in the normalized lane are source-scoped IRIs such as
`urn:source:opendronelist`; they are not canonical IDs.

The source contracts are deliberately conservative:

- [Wikidata data formats](https://www.wikidata.org/wiki/Wikidata:Data_formats)
  and [licensing policy](https://www.wikidata.org/wiki/Wikidata:Licensing)
  define the structured API/data access and CC0 metadata policy.
- The [FAA releasable aircraft download](https://www.faa.gov/licenses_certificates/aircraft_certification/aircraft_registry/releasable_aircraft_download/index.cfm)
  publishes the make/model/series reference table and its refresh cadence.
- The [NHTSA vPIC API](https://vpic.nhtsa.dot.gov/api/) is an API for the
  bounded make/model lane; the resulting scope is primarily US registry data.
- [Smithsonian Open Access](https://www.si.edu/openaccess/faq) permits CC0
  use for eligible records/media, but item-level restrictions still govern
  individual records and images.
- [Europeana metadata terms](https://www.europeana.eu/eu/rights/terms-of-use)
  publish Europeana metadata under CC0, while digital-object rights remain
  item-specific and are communicated through `edm:rights`.
- [OpenDroneList](https://github.com/dronetag/opendronelist) is community data;
  the adapter records the pinned Git commit and treats its fields as
  source-reported reference data, not certification or safety evidence.
- [ICST-COM in EU Vocabularies](http://publications.europa.eu/resource/dataset/icst-com)
  is consumed as a source-scoped SKOS vocabulary. Its notation and broader
  links are retained; they do not become canonical vessel identities.
- [EMSA CISE technical specifications](https://emsa.europa.eu/technical-specifications.html)
  publish the CISE Data Model XML Schema. The adapter turns named schema
  declarations into reusable vocabulary concepts without treating schema
  names as equipment records.
- [DBpedia SPARQL](https://www.dbpedia.org/resources/sparql/) is a bounded
  enrichment lane. The public endpoint is subject to fair-use limits, and
  `owl:sameAs` is retained as evidence for review rather than automatic merge.
- [Wikimedia XML dumps](https://meta.wikimedia.org/wiki/Database_dumps) are
  streamed as page/revision documents. Text attribution and share-alike terms
  remain attached to the evidence manifest; media rights are not inferred.
- [SIPRI Arms Transfers](https://www.sipri.org/databases/armstransfers) and
  [UNROCA](https://www.unroca.org) are research/report evidence lanes. SIPRI
  commercial use requires authorization, so the repository contains only the
  adapter and source contract, not a copied arms-transfer dataset.

## Commands

All commands write outside the repository by default. Use a temporary root for
tests or an explicit persistent reference root for an ingestion run.

Replay a local OpenDroneList payload:

```bash
make global-equipment-ingest GLOBAL_EQUIPMENT_ARGS='\
  --source opendronelist \
  --path /path/to/list.csv \
  --root /path/to/reference'
```

Fetch the pinned OpenDroneList CSV:

```bash
make global-equipment-ingest GLOBAL_EQUIPMENT_ARGS='\
  --source opendronelist \
  --root "$HOME/Data/ontology-research/data/reference"'
```

Fetch the vPIC makes endpoint, or replay a saved response:

```bash
make global-equipment-ingest GLOBAL_EQUIPMENT_ARGS='\
  --source nhtsa-vpic --endpoint-kind makes'

make global-equipment-ingest GLOBAL_EQUIPMENT_ARGS='\
  --source nhtsa-vpic --endpoint-kind models --make-id 4482 \
  --path /path/to/vpic-models.json'
```

Fetch Smithsonian EDAN search results with a credential supplied at runtime:

```bash
export SMITHSONIAN_API_KEY='...'
make global-equipment-ingest GLOBAL_EQUIPMENT_ARGS='\
  --source smithsonian --query aircraft --rows 100'
```

Fetch Europeana metadata with a runtime API key:

```bash
export EUROPEANA_API_KEY='...'
make global-equipment-ingest GLOBAL_EQUIPMENT_ARGS='\
  --source europeana --query aircraft --rows 100'
```

The Europeana adapter calls the Search API and stores metadata only. Its
source-level license is CC0 for that metadata, while an `edm:rights` assertion
is retained for each result when supplied. Thumbnails and provider content are
not downloaded or cleared by this ingestion path; an API key is never written
to a raw manifest.

The Smithsonian raw manifest stores the public API base URL, not the query
string or API key. Keys must never be placed in source files, manifests,
fixtures, or shell-history-bearing documentation. For FAA, use the existing
bounded importer:

```bash
make global-equipment-ingest GLOBAL_EQUIPMENT_ARGS='\
  --source faa --path /path/to/ReleasableAircraft.zip --max-models 500'
```

Replay linked-data payloads from local files:

```bash
make global-equipment-ingest GLOBAL_EQUIPMENT_ARGS='\
  --source icst-com --path /path/to/icst-com.ttl --rdf-format turtle \
  --source-version eu-vocabularies-2009 --root /path/to/reference'

make global-equipment-ingest GLOBAL_EQUIPMENT_ARGS='\
  --source emsa-cise --path /path/to/cise-model.xsd \
  --source-version cise-data-model-1.5.3 --root /path/to/reference'

make global-equipment-ingest GLOBAL_EQUIPMENT_ARGS='\
  --source dbpedia --path /path/to/select-results.json \
  --source-version dbpedia-release-or-query-v1 --root /path/to/reference'
```

For DBpedia network access, pass an explicit bounded `--sparql-query`; the
adapter appends `LIMIT` when the query does not already contain one. CISE and
ICST-COM fetches require an explicit `--url` or local payload so the source
release is always pinned by the caller.

Register Wikipedia dump pages or authorized SIPRI/UNROCA document manifests as
evidence. The default output is an external JSONL manifest with text omitted;
`--include-text` is an explicit local-output choice. `--event-log` is also
explicit and writes only `DocumentRegistered` events, not canonical entity
bindings or inferred assertions:

```bash
make global-equipment-documents GLOBAL_EQUIPMENT_DOCUMENT_ARGS='\
  --source wikipedia-dump --path /path/to/enwiki.xml.bz2 \
  --source-version enwiki-20261201 --max-documents 100 \
  --root /path/to/reference'

make global-equipment-documents GLOBAL_EQUIPMENT_DOCUMENT_ARGS='\
  --source sipri-arms-transfers --path /path/to/authorized-export.json \
  --format json --source-version sipri-2025 --root /path/to/reference'
```

SIPRI and UNROCA default to `NOASSERTION`; `--allow-redistribution` fails
closed unless the caller supplies a cleared `--license-id`. The adapter keeps
source-reported uncertainty and identifiers, and every later entity link must
go through candidate review.

## Validation and entity resolution

The normalized records are checked at several boundaries:

1. Payload size, encoding, JSON/CSV shape, required identifiers, bounded row
   counts, numeric finiteness, boolean vocabulary, and source-local duplicate
   conflicts are checked by the adapter.
2. `ReferenceEntity` and `ReferenceAssertion` validate entity kinds, IRIs,
   typed literal forms, source metadata, and timezone-aware retrieval times.
3. `write_reference_snapshot` deduplicates by stable source-record key and
   publishes concepts, entities, and assertions atomically through a manifest.
4. RDF/SKOS, XML Schema and SPARQL JSON records use the same source-scoped
   contract; triple, row, concept and payload limits fail closed.
5. The ontology and SHACL checks validate the equipment vocabulary and the
   source-record/specification shapes.
6. Cross-source links remain candidates until the existing identity policy has
   accepted them. A matching manufacturer name or model label is not sufficient
   evidence for a canonical merge.

Build a candidate-only entity review between two normalized sources:

```bash
make global-equipment-entity-review GLOBAL_EQUIPMENT_REVIEW_ARGS='\
  --root /path/to/reference \
  --source-id opendronelist --source-kind equipment_model \
  --target-id wikidata --target-kind vehicle_model \
  --output /path/to/review/opendronelist-wikidata.json'
```

The report keeps both snapshot IDs and content hashes, source versions, source
record keys, labels, matching method, ranking score, and an evidence locator.
Exact normalized labels and bounded token-Jaccard matches are emitted as
`candidate` with `review_required=true`; the score is not a probability. The
command does not append identity events, accept a crosswalk, or merge entities.
It can therefore compare equipment models, vehicle models, physical assets, or
manufacturers by selecting the corresponding `--source-kind` and
`--target-kind` values. Existing source-scoped record diffs use the same
normalized snapshot contract:

```bash
make global-equipment-diff GLOBAL_EQUIPMENT_DIFF_ARGS='\
  --root /path/to/reference --source-id europeana'
```

The initial source adapters intentionally do not write the event log or a
canonical entity table. A later promotion job can consume the review report,
attach adjudicated evidence, and emit canonical assertions only after the
identity policy accepts them. The source payload and previous assertions
remain replayable while that review is pending.

## Scope and deferred sources

The first five sources validate the architecture across a structured global
graph, aircraft, UAV, ground vehicles, and historical equipment. They do not
establish global completeness:

- NHTSA vPIC is not a worldwide vehicle register.
- FAA data is a US aircraft reference table, not a global aircraft taxonomy.
- OpenDroneList is community-maintained and has uneven coverage.
- Smithsonian rights are item-specific; CC0 metadata does not automatically
  clear every image or derivative.
- Wikidata is a broad starting graph, not a sole source of truth.

The linked-data adapters now cover EMSA CISE, ICST-COM and DBpedia. Wikipedia
dumps and SIPRI/UNROCA remain document-evidence inputs: their source contracts
are registered, but their text/reports must be supplied as an authorized local
payload and are not converted into canonical model identity. Commercial
Janes/IISS material remains an authorized-input benchmark until redistribution
terms are explicit.

## KPI status

The user-proposed thresholds remain acceptance criteria, not measured results:

| Metric | Target | Current status |
|---|---:|---|
| Canonical entities | ≥ 10,000 | Not measured by this adapter slice |
| Taxonomy coverage | ≥ 95% | Requires a labelled scope and coverage denominator |
| Assertion provenance | 100% | Enforced for generated normalized assertions |
| Schema validation | ≥ 99% | Fixture and repository checks pass; production sample not measured |
| ER precision / recall | ≥ 98% / ≥ 90% | Requires an independent labelled gold set |
| Duplicate / orphan rate | < 1% / < 1% | Requires a promoted canonical graph |
| License tracking | 100% | Source metadata is mandatory; item-level rights remain source-specific |
| Idempotent ingestion | 100% | Covered by raw and normalized snapshot idempotency tests |

No claim of global count, ER precision/recall, or production completeness is
made until a labelled evaluation set and a real source refresh have been run.
