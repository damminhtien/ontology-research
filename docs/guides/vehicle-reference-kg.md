# Vehicle Reference KG

The Vehicle Reference KG stores source-backed vessel and aircraft taxonomies,
models and specifications on the Phase 1 ontology and Phase 2 reference
contracts. Maritime classification was added in Phase 3; bounded aviation
family/model ingestion and ICAO designator import were added in Phase 4.

## Build a bounded snapshot

```bash
.venv/bin/python tools/build_maritime_reference.py \
  --source all \
  --page-size 500 \
  --max-records 500
```

The default root is `$FOUNDRY_REFERENCE_ROOT` or
`~/Data/ontology-research/data/reference`. `--max-records` is a separate cap
for each Wikidata taxonomy: ship types and ship classes. The command does not
fetch individual vessels. To parse an already downloaded ITU document, pass
`--ais-source-path /path/to/M.1371-6.docx`; the parser still records the
canonical ITU source URL and exact bytes.

Wikidata pages are limited to 500 taxonomy items and 32 MiB per response;
`--max-records` is capped at 10,000 items per taxonomy. Normalized Parquet
snapshots are staged and written in bounded batches, and snapshot replay checks
the content hash while reading bounded batches.

After fetching, rebuild the normalized snapshot from the newest complete raw
Wikidata batch without network access with
`.venv/bin/python tools/build_maritime_reference.py --source wikidata --from-raw`.

If a refresh was interrupted after archiving only some taxonomy pages, recover
the newest available page prefix for each taxonomy with
`.venv/bin/python tools/build_maritime_reference.py --source wikidata --from-raw --allow-partial-raw`.
This merges by stable source record key, retains each page's retrieval time, and
does not claim that the taxonomy is complete. It also retains older records
from other or earlier taxonomy pages. The current merge path is additive; it
does not infer deletions from an incomplete page prefix. Review snapshot diffs
before removing previously accepted records.

The maritime and aviation builders share the Wikidata source manifest and merge
by stable source record key so updating one domain cannot erase records from the
other. Explicit source removals still require review.

## Source mappings

| Source record | Reference contract | Meaning retained |
|---|---|---|
| AIS Table 51 values `01`–`99` | `ReferenceConcept` | Scheme-scoped vessel functional classifications |
| AIS field value `0` | `ReferenceConcept` | “Not available or no ship”; it is not a vessel model |
| Table 51 headings | `ReferenceConcept` in a separate group scheme | Broader classification headings, not AIS field codes |
| Wikidata ship type, Q2235308 | `ReferenceConcept` | Source-identified type concept; P279 parents become broader IDs |
| Wikidata ship class, Q559026 | `ReferenceEntity(entity_kind="design_class")` | Design-class reference entity; P279 and P176 are preserved relations |
| Wikidata manufacturer referenced by P176 | `ReferenceEntity(entity_kind="manufacturer")` | Manufacturer ID and labels when available |
| FAA make/model/series code | `ReferenceConcept` plus model `ReferenceEntity` | FAA-scoped identifier eligible for candidate-only matching |
| FAA aircraft, engine, category and certification codes | `ReferenceConcept` | Separate scheme-scoped codes; labels are not inferred |
| FAA engine count, seats, weight class and speed | `ReferenceAssertion` | Typed source values with field locator and reported unit |

Every row keeps a stable source record key, source version, retrieval time and
license metadata. A code such as AIS `80` stays a classification concept. It
does not assert a tanker subtype, vessel model or class for any individual
vessel. Crosswalk decisions require the Phase 5 matching policy and evidence.

## Raw snapshots and licensing

Exact ITU DOCX, Wikidata SPARQL JSON response, and FAA `ACFTREF.txt` bytes are
written to `<reference-root>/raw/sources/`. For FAA ZIP input, the importer
opens and archives only `ACFTREF.txt`; it never extracts other registry
members. The versioned manifest records source URL,
content type, source version, retrieval time, license fields and SHA-256.
Repeated requests with the same bytes and request metadata are idempotent.
`read_raw_snapshot()` verifies the stored hash before returning bytes.
The Wikidata adapter spaces queries at least one minute apart and observes a
server-provided `Retry-After` interval after a rate limit.

Wikidata structured data is CC0 under the [Wikidata licensing policy](https://www.wikidata.org/wiki/Wikidata:Licensing).
For ITU, the snapshot records `NOASSERTION` and links to the [ITU terms of use](https://www.itu.int/en/about/Pages/terms-of-use.aspx); a downloadable recommendation is not treated as permission to redistribute it.

The initial implementation fetches a bounded reference slice. Completeness,
cross-source mappings, specifications from additional trusted sources and
individual vessel enrichment remain separate work items; unresolved mappings
stay unresolved.

## Aviation reference data

Fetch bounded Wikidata aircraft families and models with their source-reported
manufacturer and `P279` relations:

```bash
.venv/bin/python tools/build_aviation_reference.py \
  --source wikidata \
  --page-size 500 \
  --max-records 500
```

The record cap applies independently to aircraft families and models. Families
are stored as `ReferenceEntity(entity_kind="vehicle_family")`, models as
`ReferenceEntity(entity_kind="vehicle_model")`, and referenced manufacturers
as `ReferenceEntity(entity_kind="manufacturer")`. The adapter preserves
Wikidata identifiers, labels, `P279` parents and `P176` manufacturer relations;
it does not create individual aircraft records. This follows the
[Wikidata aviation property guidance](https://www.wikidata.org/wiki/Wikidata:WikiProject_Aviation/Properties)
for the distinct aircraft-family, aircraft-model and individual-aircraft types.

ICAO DOC 8643 designators can be imported from a CSV or JSON export obtained
under the caller's authorized access:

```bash
.venv/bin/python tools/build_aviation_reference.py \
  --source icao \
  --icao-file /path/to/doc8643.csv \
  --icao-source-version 2026-11
```

The importer records each designator as a `ReferenceConcept` and source fields
such as manufacturer code, model name, engine count and wake turbulence
category as typed `ReferenceAssertion` records. Raw export bytes are archived
for integrity checking and offline replay. ICAO states that DOC 8643 designates
aircraft types commonly receiving air traffic services and that downloadable
data is accessed through its [API Data Service](https://www.icao.int/api-data-service-2).
No license is inferred, so snapshots use `NOASSERTION` until the source terms
for a specific export are established. `--icao-from-raw` replays the latest
archived export.

An ICAO designator is a classification identifier, not an authoritative
crosswalk to a specific Wikidata model or variant. The importer keeps the code
and its ICAO properties source-scoped; Phase 5 owns any evidence-based model
resolution.

The [FAA releasable aircraft database](https://www.faa.gov/licenses_certificates/aircraft_certification/aircraft_registry/releasable_aircraft_download/index.cfm)
provides `ACFTREF.txt`, a U.S. make/model/series reference table. Import a local
FAA ZIP or the extracted table:

```bash
make faa-reference FAA_REFERENCE_ARGS='--path /path/to/ReleasableAircraft.zip'
make faa-reference FAA_REFERENCE_ARGS='--from-raw'
```

The default snapshot selects 500 model codes deterministically by SHA-256
order while validating the complete table and collecting its source code
schemes. `--max-models` can raise the sample to 5,000. The source version comes
from the `ACFTREF.txt` date unless explicitly supplied. Each make/model/series
code remains in its FAA identifier namespace and is also represented as a
source concept so the existing review queue can compare FAA models with
Wikidata models. Manufacturer entities use the FAA three-character
manufacturer code; alternate names for a code are preserved as source labels.
`TYPE-ACFT`, `TYPE-ENG`, `AC-CAT` and `BUILD-CERT-IND` remain separate code
concepts. Engine and seat counts are integers; `AC-WEIGHT` stays a weight-class
code; positive `SPEED` values carry the international mile-per-hour unit.
Zero-filled count and speed values mean unavailable and are omitted. The type
certificate holder field is not normalized.

Only `ACFTREF.txt` is opened and its exact bytes are archived. The source license
is recorded as `NOASSERTION`; the importer does not infer a redistribution
right. The importer caps the bounded model sample at 5,000 records while still
validating the complete source table and collecting its classification codes.
This is not a completeness claim. FAA model matches to Wikidata remain
candidate-only and require review. FAA registration, owner and dealer tables
are not ingested.

## Candidate crosswalks

For aircraft designators to Wikidata model candidates, build a review queue:

```bash
.venv/bin/python tools/build_reference_crosswalks.py \
  --source-id icao-doc8643 \
  --target-id wikidata
```

For FAA make/model/series identifiers, select the corresponding source scheme:

```bash
.venv/bin/python tools/build_reference_crosswalks.py \
  --source-id faa-aircraft-reference \
  --scheme-id 'https://damminhtien.github.io/ontology-research/ontology/domain/aviation#faaMakeModelSeriesCodes' \
  --target-id wikidata
```

The command reads the latest snapshots by default. Use `--source-snapshot` or
`--target-snapshot` to pin specific versions, and `--scheme-id` to limit the
source concepts. The resolver compares each concept code and its labels with
Wikidata `vehicle_model` aliases and identifiers. Every identifier scheme is
candidate-only for this operation, including schemes that have authoritative
identity policies elsewhere.

For AIS ship classifications to Wikidata ship-type concepts, compare labels
within their schemes:

```bash
.venv/bin/python tools/build_reference_crosswalks.py \
  --source-id itu-r-m1371 \
  --scheme-id urn:vehicle:scheme:ais:itu-r-m1371-6:2026-02 \
  --target-id wikidata \
  --target-kind concept \
  --target-scheme-id urn:vehicle:scheme:wikidata:ship-type
```

Concept matching uses same-language normalized labels and token Jaccard
similarity. Fuzzy suggestions require at least two shared tokens and a score of
0.5 or higher. Exact and fuzzy results both stay `candidate` with
`reviewRequired=true`; codes from different namespaces are never equated by
string equality. Design classes remain a separate entity kind and are not
treated as ship-type concepts or vessel models.

The output source `vehicle-reference-resolution` stores seven typed assertions
per candidate: its source concept, target model or concept, `candidate` status,
mapping basis and both source IDs. The status assertion carries a ranking score,
method and `reviewRequired=true`; the score is not a match probability.
Ambiguous labels produce all matching targets, and unmatched concepts do not
produce a crosswalk. The tool does not append identity events or merge entities.
Each candidate records both input snapshot IDs. A run replaces only the selected
source/target pair and preserves candidate groups for other pairs. If a run finds
no candidates, it leaves the existing snapshot intact; status monitoring reports
whether a later input snapshot needs the old candidates reviewed. Repeated runs
over unchanged snapshots are idempotent.

The CLI requires both source manifests before it can publish mappings. Offline
fixtures exercise candidate generation, ambiguity, unresolved records and
snapshot replay without network access.

## Technical specifications

Add source-reported quantities for a bounded set of Wikidata vehicle models or
design classes:

```bash
make vehicle-reference-specs \
  REFERENCE_SPEC_ARGS='--entity-kind design_class --max-entities 25'
```

Use `--entity-kind vehicle_model` (the default) or `design_class`. Select an
explicit sample with repeated `--entity-qid QID` arguments; `--model-qid` and
`--max-models` remain accepted aliases. The command queries only entities of
the selected kind already present in the latest Wikidata snapshot, archives
the raw [Wikidata Action API response](https://www.mediawiki.org/wiki/API:Presenting_Wikidata_knowledge),
then merges typed assertion records into that source-scoped snapshot.
`--from-raw` replays the latest archived specification response without network
access. The default batch is 25 entities; the hard cap is 50 per request. When
passing explicit QIDs, set `--max-entities` to at least the selected count.

The initial property set is intentionally small:

| Kind | Wikidata property |
| --- | --- |
| Length | [P2043](https://www.wikidata.org/wiki/Property:P2043) |
| Height | [P2048](https://www.wikidata.org/wiki/Property:P2048) |
| Width | [P2049](https://www.wikidata.org/wiki/Property:P2049) |
| Wingspan | [P2050](https://www.wikidata.org/wiki/Property:P2050) |
| Speed | [P2052](https://www.wikidata.org/wiki/Property:P2052) |
| Mass | [P2067](https://www.wikidata.org/wiki/Property:P2067) |

Each statement becomes a model- or design-class-to-specification link plus
kind and quantity assertions, with a unit assertion when Wikidata reports a
unit. `vehicle:hasSpecification` has the shared `core:Entity` domain, while
SHACL accepts this relation only on `VehicleModel` and `DesignClass` resources.
The source amount and unit are kept as reported; statement IRI, rank, quantity
bounds and statement qualifiers remain available as provenance. Values with
different units or qualifiers are not collapsed into a single normalized
number. The adapter reports source claims; it does not establish that Wikidata
claims are authoritative measurements.

## Query API and PostgreSQL projection

When PostgreSQL is configured, project the latest normalized snapshots into its
rebuildable reference read model:

```bash
FOUNDRY_DATABASE_URL=postgresql:///ontology_research \
  .venv/bin/python tools/project_vehicle_reference.py
```

The command uses `FOUNDRY_DATABASE_URL` and discovers all source manifests.
Use `--source-id wikidata --source-id icao-doc8643` to project only selected
sources. Promotion replaces one source projection atomically and repeats are
idempotent. The Parquet snapshots remain the versioned source of truth.

The console exposes bounded reference lookups under `/api/v1/reference`:

```text
GET /api/v1/reference/vehicle-types?scheme_id=...&code=...
GET /api/v1/reference/models/{QID}
GET /api/v1/reference/models/{QID}/variants
GET /api/v1/reference/models/{QID}/specifications
GET /api/v1/reference/design-classes/{QID}/specifications
GET /api/v1/reference/identifiers/icao/{code}
GET /api/v1/reference/identifiers?scheme_id={IRI}&code={code}
GET /api/v1/reference/models/{QID}/evidence
GET /api/v1/reference/crosswalks?status=candidate
```

The identifier route accepts the `ais`, `ais-groups`, `icao` and `wikidata`
scheme aliases; the query form accepts the full scheme IRI. Model IDs can be
Wikidata QIDs or absolute entity IRIs. Variant results require an explicit
`vehicle:variantOf` relation. Exact scheme and code lookups do not compare
codes across registries. Local runs without PostgreSQL read the latest
normalized snapshot manifests through the same `QueryService` contract.
When `FOUNDRY_DATABASE_URL` is set, the console uses the PostgreSQL projection
instead of the in-memory adapter. The local in-memory API refuses snapshots
over 25,000 total records; configure `FOUNDRY_DATABASE_URL` for larger datasets.

PostgreSQL indexes cover `(scheme_id, code)`, model IDs, relation targets, and
assertion `(subject, predicate)` pairs. Read endpoints use the source-scoped
provenance policy already used by the OSINT API. RDF/Oxigraph competency query
checks remain the semantic interoperability gate; the reference API does not
run SPARQL per request.

Measure exact lookups at 10K and 100K rows with the local PostgreSQL adapter:

```bash
make vehicle-reference-postgres-benchmark \
  DATABASE_URL=postgresql:///ontology_research
```

The benchmark creates a uniquely named temporary schema, loads synthetic
scheme-scoped concepts, measures adapter lookups and drops that schema. It
writes `benchmarks/evaluations/reports/vehicle-reference-postgres-v1.json`.
This measures the local adapter boundary, not HTTP/API latency, source quality
or performance on production reference records.

To measure the enrichment service against one archived Open Waters AIS signal
and the current PostgreSQL projection, run:

```bash
make vehicle-reference-enrichment-benchmark \
  DATABASE_URL=postgresql:///ontology_research
```

This command forces PostgreSQL read-only mode, writes only a temporary event
log, and records archive/reference snapshot hashes in
`benchmarks/evaluations/reports/vehicle-reference-enrichment-v1.json`. It
measures both direct enrichment and the FastAPI route through an in-process
TestClient using the PostgreSQL reference adapter. It does not measure TCP
transport, concurrent load or classification accuracy.

## Refresh, diff and publication checks

Refresh one domain through the tracked wrapper. It forwards arguments to the
existing source builder and records start/finish status under
`<reference-root>/refresh/attempts.jsonl`; source payloads and arguments are not
copied to the log.

```bash
make vehicle-reference-refresh \
  REFERENCE_REFRESH_ARGS='--builder maritime -- --source all --max-records 500'
make vehicle-reference-refresh \
  REFERENCE_REFRESH_ARGS='--builder aviation -- --source wikidata --max-records 500'
```

The builders keep raw bytes and normalized, source-scoped snapshots with
source versions and hashes. Repeating identical normalized input reuses its
snapshot. To inspect added, removed and changed stable record keys between the
previous and current snapshot:

```bash
make vehicle-reference-diff REFERENCE_DIFF_ARGS='--source-id wikidata'
```

The JSON diff reports record keys and hashes, without copying source values.
For freshness, refresh outcomes, crosswalk input drift and ontology fingerprints:

```bash
make vehicle-reference-status REFERENCE_STATUS_ARGS='--max-age-hours 720'
```

No universal refresh cadence is assumed; pass a threshold that matches the
source's update schedule. Failure counts cover refreshes run through the
wrapper. Crosswalk drift compares source and model records with the previous
normalized snapshots and reports if any taxonomy/model input was refreshed
after the crosswalk snapshot. The status report also compares each latest
normalized snapshot with the projection receipt to surface a pending or stale
read model.
Ontology fingerprints are compared with the latest projection receipt. The
weekly pipeline and per-source cadence are described below.

The status report marks an attempt with no finish event or a negative signal
exit code as `interrupted`; a positive nonzero exit code is `failed`.

### Weekly update pipeline

The bounded public-source refresh runs weekly on Monday at 03:15 in the
machine's local timezone. It refreshes maritime and aviation Wikidata records,
refreshes up to 25 vehicle-model specification records, rebuilds the AIS to
Wikidata concept crosswalk, and rebuilds FAA and available official or mirror
ICAO designator crosswalks to Wikidata vehicle models. It writes
record-key/hash diffs and a latest status report under
`<reference-root>/reports/vehicle-reference/`.
The pipeline then runs the existing snapshot validation, 51 competency queries,
SHACL fixtures and DAG check before PostgreSQL projection. A failed refresh,
crosswalk build, publication preflight or status check stops the run; source
snapshots already fetched remain visible as pending until a successful retry.
The whole scheduled run has a two-hour deadline by default
(`--pipeline-timeout-seconds` accepts up to 24 hours). Expiry stops the command
and its child process group, so a stalled fetch or builder cannot leave an
overlapping weekly job running. Each HTTP request also has its own timeout;
Wikidata retry delays above 300 seconds fail the run and wait for a later
scheduled attempt.

The ITU AIS vocabulary is edition-driven and is not fetched every week. Add a
new normalized ITU snapshot when a new standard edition is available; the next
weekly pipeline run will rebuild its candidate crosswalk. ICAO data is likewise
only remapped from a snapshot already in the reference root. The schedule does
not fetch ICAO data or mark candidate mappings accepted.

Preview the exact commands without network or database writes, then inspect the
LaunchAgent configuration:

```bash
make vehicle-reference-update REFERENCE_UPDATE_ARGS='--dry-run'
make vehicle-reference-schedule
```

Install or remove the per-user macOS LaunchAgent with:

```bash
make vehicle-reference-schedule REFERENCE_SCHEDULE_ARGS='--install'
make vehicle-reference-schedule REFERENCE_SCHEDULE_ARGS='--uninstall'
```

Installation uses the project's `.venv` interpreter and the local
`postgresql:///ontology_research` socket DSN by default. It refuses DSNs with
embedded passwords. The job runs only in the user's LaunchAgent session; logs
are written to `~/Library/Logs/SemanticFoundry/`. Installation does not run a
refresh immediately. The schedule can be adjusted with `--weekday`, `--hour`
and `--minute` when invoking the schedule tool.

Before a PostgreSQL write, run the standalone publication gate:

```bash
make vehicle-reference-check
```

It verifies normalized record metadata and evidence locators, crosswalk source
and target links, all 51 RDFLib CQs, SHACL fixtures and the dependency DAG. The
project command runs the same gate before migrating or writing to PostgreSQL;
each source snapshot replacement remains atomic and idempotent in its own
transaction. Projection receipts record the ontology module hashes used for
the gate. A multi-source run promotes sources sequentially, each in its own
transaction.

## Individual-vehicle enrichment

`openwaters-vessels-vn-scs` maps `properties.type` from `kind=vessel` records
to the versioned AIS M.1371 scheme. The [Open Waters API contract](https://openwaters.io/api/ais/)
defines this property as an ITU ship/cargo type code; other feature kinds are
filtered before mapping. Numeric codes 1–99 are canonicalized to two digits,
and code `0` remains `0`. The original value remains in the raw reported
identity evidence. Invalid values stay as reported metadata and do not create
a typed classification assertion.

`ingest_position()` stores the typed value as a separate
`vehicle:reportedClassificationCode` assertion with the position valid-time,
source and locator. Its evidence carries the field name, scheme IRI and exact
code. The location assertion keeps the source-reported value independently.
Other source adapters can supply `VehicleClassificationSignal` only when the
source contract declares its scheme explicitly.

The Entity Intelligence API joins these assertions to the latest local
reference projection:

```text
GET /api/v1/entities/{entity_id}/vehicle-reference?limit=100&offset=0
```

The response contains `classifications`, directly asserted `hasModel` links in
`asserted_models`, deduplicated `model_candidates`, `unresolved_count`, and the
timeline page fields. It also returns separately paged `operator_history` and
`owner_history` collections. Each relationship includes its assertion ID,
organization target when projected, valid-time interval, source IDs and evidence
locators subject to the existing source grant. Their pagination is independent
through `operator_limit`/`operator_offset` and `owner_limit`/`owner_offset`. A
classification resolves only by exact scheme IRI and code. A crosswalk to a
model remains a candidate with `assigned_to_vehicle: false`; the endpoint
never turns a type code into an individual model assignment. Unscoped
`ship_type` and `aircraft_type` reports
remain unresolved.

The shared timeline endpoint accepts an optional absolute `predicate_iri` and
uses the read-model subject/predicate index. This supports bounded history
queries for `vehicle:operatedBy` and `vehicle:ownedBy`, including superseded
assertions and their evidence. These properties require organization targets;
source-reported organization names are not promoted to canonical relations
without resolving an organization entity and retaining source evidence.

The default reference root contains an ITU AIS snapshot with 109 concepts and
bounded Wikidata ship and aircraft taxonomy snapshots; it has no ICAO DOC 8643
snapshot. A local API smoke test with a synthetic vehicle assertion resolved
AIS code `70` to “Cargo ships, all ships of this type” and returned no model
candidate. An isolated replay also mapped one archived Open Waters record into
a temporary event log and queried the Entity Intelligence API: it returned
HTTP 200, one exact-scheme AIS concept and source provenance, with no model
candidate or individual model assignment. The three archives contain 18,707
JSONL rows; 9,010 unique positions mapped, of which 8,283 carried typed AIS
codes across 79 codes. Neither replay touched production storage. These checks
verify scheme-scoped lookup and the archived-source-to-API path; they do not
establish production vehicle coverage, an adjudicated model crosswalk or a
populated Entity 360 profile from live OSINT records.
