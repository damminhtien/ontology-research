# Vehicle Reference quality evaluation

## Scope

The current report is a controlled offline pilot over the Phase 0 Vehicle
Reference competency-query fixture. That fixture combines pinned source rows
with clearly marked synthetic cases for ambiguity, history, evidence and
conflicting specifications. It is useful for checking query behavior and
pipeline invariants; it is not an independently adjudicated gold set and does
not estimate global maritime or aviation accuracy.

## Independent AIS codebook evaluation (2026-12-01)

`benchmarks/datasets/vehicle_reference/gold/ais-itu-r-m1371-6-table51.csv`
contains all 99 Table 51 identifiers, labels and category headings, manually
transcribed from the official ITU-R M.1371-6 (02/2026) PDF. It is separate
from the project DOCX parser output, while using the same authority and
edition. This measures parsing and exact code-to-concept mapping; it does not
provide a second-source adjudication of the ITU standard or validate the type
reported for any physical vessel.

The evaluation on 2026-12-01 compared the current ITU snapshot with all active
Open Waters `vehicle:reportedClassificationCode` assertions in the configured
local event log. The read model returned the expected identifier, label and
category for all 99 gold codes. Among 8,283 source assertions spanning 79
distinct codes, 8,283 mapped exactly to the pinned ITU concept (100%), and all
8,283 had source evidence with a locator (100%). The check verifies that each
assertion's scheme and code signal agrees with its literal code and the exact
scheme-scoped lookup. It does not test whether Open Waters reported the right
type for the vessel.

The reproducible report is
`benchmarks/evaluations/reports/vehicle-reference-gold-v1.json`. Run it with
`make vehicle-reference-gold-eval`; the command reads the configured local
event log and reference root. Use `REFERENCE_GOLD_EVAL_ARGS` to pass
`--event-log`, `--reference-root`, `--snapshot-id`, `--gold` or `--output`.
The report contains only aggregate counts, AIS codes, public ITU labels,
snapshot provenance and a digest of the evaluated assertion fields; it does
not expose vessel or entity identifiers.

This result closes the codebook mapping check for the observed AIS values. The
independently adjudicated crosswalk precision target and physical vessel type
classification accuracy remain unmeasured. Candidate links remain review-only.

## Crosswalk and physical-vessel review (2026-12-02)

The adjudication queue pins the 2026-11-30 resolution snapshot and its input
snapshots. It contains all 25 AIS candidates, all 17 ICAO alias candidates,
and 300 seeded samples from each of the 1,957 FAA and 12,730 ICAO fuzzy
candidates. Each queue item includes the source and target records without
the matching score. Two independent reviewers and, when needed, an arbitrator
must provide their own evidence before a candidate can be scored.

The physical-vessel cohort contains 1,630 distinct checksum-valid IMO numbers
from the archived Open Waters observations at event checkpoint 28,938. The
most recent observation for each IMO is selected before registry evidence is
seen. The review queue omits the predicted group. Accuracy is calculated for
independently confirmed cargo, tanker and passenger labels, counting unknown
predictions as incorrect. Archived records with inconsistent copies of the
same position are excluded from cohort selection.

The aggregate report at
`benchmarks/evaluations/reports/vehicle-reference-adjudication-v1.json`
currently records 642 candidates awaiting review and 1,630 vessels without
accepted registry evidence. Both accuracy results are therefore unmeasured.
The public THETIS-MRV 2025 export was retrieved, but its 2025 reporting
period alone does not establish a vessel type in the 2026 observation period.

The local queue lives outside the repository under
`~/Data/ontology-research/evaluations/vehicle-reference-adjudication-v1`.
Run `make vehicle-reference-reviews REFERENCE_REVIEW_ARGS='score'` after adding
review files. See `tools/vehicle_reference_reviews.md` for the record format,
adjudication rules and reproduction commands.

## Ablation

| Configuration | Data included |
| --- | --- |
| A | Pinned source facts and exact scheme/code lookups; synthetic records and crosswalks removed |
| B | A plus the source-backed model crosswalk candidate |
| C | Complete CQ graph, including provenance, unresolved cases, valid-time history and synthetic mutations |

The harness compares each returned row as a multiset against the CQ expected
rows. The current measured report is
`benchmarks/evaluations/reports/vehicle-reference-pilot-v1.json`.
The report records fixture-level precision/recall, per-query exact matches,
provenance completeness, contradiction detection, idempotent snapshot replay
and exact lookup latency. It labels the lookup boundary as
`MemoryReferenceReadModel`; it does not measure HTTP or PostgreSQL latency.

In the committed pilot, A and B each match 3/10 complete CQ result sets; B
adds one source-backed candidate row over A. C matches 10/10, with row
precision and recall of 1.0 against this fixture. The exact scheme/code
workload matches 4/4 positive and negative cases. The synthetic conflict query
returns both expected pairs. Six of seven fixture assertions marked `asserted`
have source and evidence locators; the remaining synthetic mutation is
deliberately incomplete and is reported for review. The unresolved control rate
is 1/2 synthetic records. None of those fixture rates estimates production
quality.

The pilot also records the full RDFLib CQ regression: 41 legacy and 10 Vehicle
Reference CQs. Passing this suite establishes compatibility with its committed
expected rows; it does not establish source factual accuracy.

The 2026-11-24 linear-scan run returned p95 2.447 ms over 51 measurements.
After building query indexes once per snapshot replacement, the 2026-11-27 run
returned p50 0.001292 ms, p95 0.002208 ms, and p99 0.012292 ms over the same
100K-record, 51-measurement workload on the same macOS and Python environment.
Building the in-memory indexes took 109.117 ms. The new report supersedes the
old lookup numbers and includes a hash of `foundry/reference_query.py`. These
figures measure local exact lookup after index construction; PostgreSQL and
HTTP/API latency were not measured by this run.

## PostgreSQL adapter scale probe

`tools/benchmark_vehicle_reference_postgres.py` measures an exact
scheme-and-code lookup through `PostgresVehicleReferenceReadModel` at 10K and
100K synthetic concept rows. The 2026-11-24 local run used PostgreSQL 18.7,
10 warm-up queries and 51 measured queries per scale. The 100K lookup returned
p50 3.709 ms and p95 4.122 ms; at 10K, p50 was 3.779 ms and p95 was 4.167 ms.
The committed measurement is
`benchmarks/evaluations/reports/vehicle-reference-postgres-v1.json`.

The script creates an isolated temporary schema, loads synthetic concepts,
runs the adapter query, then drops that schema. The result includes per-call
database connection overhead. It does not measure the HTTP/API path or lookup
latency on the current Wikidata and ITU snapshot rows, and it says nothing
about crosswalk precision or factual accuracy.

## Archived Open Waters enrichment probe

`make vehicle-reference-enrichment-benchmark` replays one archived Open Waters
position into a temporary event log, then repeatedly calls the same
`vehicle_reference_enrichment` service used by the Entity Intelligence route
with the read-only PostgreSQL adapter. The run on 2026-11-24 used PostgreSQL
18.7, 10 warm-ups and 101 measurements. It resolved one AIS concept and
returned one model crosswalk candidate without assigning a model. Enrichment
latency was p50 8.888 ms and p95 9.370 ms, including PostgreSQL connections,
queries and Python result assembly. The benchmark also called the complete
FastAPI route with an in-process `TestClient` using the PostgreSQL reference
adapter and a temporary in-memory entity projection; route latency was p50
11.481 ms and p95 14.350 ms. Responses returned HTTP 200 with source provenance
and left the model unassigned. TestClient includes ASGI routing and response
serialization, but not TCP transport or concurrent request load.

The archived input contained 18,707 JSONL rows, zero invalid JSON rows, 9,010
unique mapped positions and 9,192 repeated mapped rows, with no conflicting
position IDs. Of those positions, 8,283 carried typed AIS codes covering 79
distinct codes. The probe reads three current PostgreSQL snapshots: ITU-R
M.1371, vehicle-reference crosswalks and Wikidata. The report records each
snapshot ID and hash plus the three archive hashes at
`benchmarks/evaluations/reports/vehicle-reference-enrichment-v1.json`. The
benchmark forces PostgreSQL read-only mode and uses only a temporary event log;
it does not ingest the archive into production storage.

This is a source-backed integration and single-signal latency probe, not a
representative distribution or a production API benchmark. Its p95 is not an
accuracy estimate and does not replace the independent human gold set.

## Initial DOC 8643 mirror staging probe

Before publishing to the default root, the aviation builder fetched the public
[tedtop/icao-aircraft-types dataset](https://github.com/tedtop/icao-aircraft-types/blob/eedae034d2bc17f51da68d62faffe08cfc428329/data/types.json)
from pinned commit `eedae034d2bc17f51da68d62faffe08cfc428329`. The mirror says
its upstream is ICAO's aircraft-types endpoint; its embedded `fetchedAt` is
2026-11-13, so retrieval on Nov 27 does not mean the underlying data was fresh
on that date. This is a third-party mirror, not an ICAO-issued export. Its data
license is recorded as `NOASSERTION`.

The initial staged snapshot contained 2,614 designator concepts and 23,200 field
assertions. A comparison with the current Wikidata snapshot generated 12,747
candidate crosswalks (89,229 typed assertions) in 7.0 seconds. Every mapping
remained `candidate` and required review; these counts do not indicate precision
or accepted identity links. At this point the staged files lived under
`/Users/macbook/Data/ontology-research/data/reference-staging/icao-doc8643-mirror`,
separate from the application reference root. The full source exceeds the
25,000-record in-memory fallback limit, and the application PostgreSQL service
was unavailable during this run, so the source was outside the application
read model at that point. A temporary PostgreSQL 18.7 cluster projected the
three staged snapshots (117,382 records total): the mirror source took 1.686 s,
Wikidata 0.200 s and the crosswalk snapshot 7.014 s. It then returned B738 in
one row.

On the same temporary cluster, 51 adapter lookups after 10 warm-ups measured
p50 0.434 ms and p95 0.628 ms. In-process FastAPI `TestClient` probes measured
the exact type route at p50 1.723 ms/p95 2.013 ms and a one-row candidate page
at p50 56.450 ms/p95 56.828 ms over 12,747 total candidates. Both routes
returned HTTP 200 and kept candidate status. These measurements used one local
client, without TCP transport or concurrent load; they are not production SLO
results. The temporary database was removed after the run. The reproducible
snapshot IDs, row counts, query boundary and source hashes are recorded in
`benchmarks/evaluations/reports/vehicle-reference-staging-postgres-v1.json`.

## Full global-reference staging probe

On 2026-11-27, a separate staging root combined the current ITU, Wikidata and
FAA snapshots with the pinned aviation mirror, then rebuilt the mirror
crosswalks while preserving existing AIS and FAA review groups. Publication
preflight passed all 51 competency queries, SHACL validation and the dependency
DAG. The combined snapshots contain 134,219 records and 14,405 candidate-only
crosswalks: 21 AIS-to-Wikidata, 1,637 FAA-to-Wikidata and 12,747 mirror-to-
Wikidata. No mapping was accepted.

A temporary PostgreSQL 18.7 projection took 8.737 seconds across the five
source snapshots. FastAPI `TestClient` queries returned HTTP 200 for AIS code
70 (p95 1.741 ms), ICAO designator B738 (1.481 ms), FAA code 05624FY
(1.447 ms), Wikidata model Q1034982 (1.326 ms), and a one-row candidate page
over all 14,405 candidates (72.085 ms). Each p95 used 10 warm-ups and 51
measurements with nearest-rank calculation. The temporary cluster was removed.
This single-client in-process probe excludes TCP transport, concurrent load
and production data; it demonstrates that the shared PostgreSQL/API path can
serve both maritime and aviation reference sources. The snapshot IDs, hashes,
projection times and individual route measurements are in
`benchmarks/evaluations/reports/vehicle-reference-global-staging-postgres-v1.json`.

The initial candidate-page p95 was 72.085 ms. Its PostgreSQL count plan
underestimated the 14,405 matching crosswalks as four rows and checked the
status index once per crosswalk. Migration 007 adds partial indexes for typed
crosswalks and review status; preflight now also requires every `matchStatus`
assertion to belong to a typed crosswalk. On the same five snapshot versions,
a follow-up temporary PostgreSQL/TestClient run measured p50 13.743 ms and p95
14.477 ms for the one-row candidate page, a 79.9% p95 reduction. The before and
after runs used separate temporary clusters, without TCP, concurrent load or
production data. Results and code hashes are in
`benchmarks/evaluations/reports/vehicle-reference-crosswalk-index-v1.json`.

## Initial default application projection

At the initial publication on 2026-11-27, the pinned mirror snapshot and a
resolution snapshot were added to the default reference root. The local
application database `ontology_research` projected five sources and 134,219
records. Publication preflight passed 51 competency queries, SHACL and the
dependency DAG; projection pending count and stale crosswalk count were both
zero. Four exact AIS, mirror, FAA and Wikidata model smoke queries returned
HTTP 200.

The one-row candidate page returned all 14,405 candidate mappings in the total
count, returned one candidate, and measured p50 2.325 ms/p95 2.478 ms over 10
warm-ups and 51 `TestClient` requests. This is a local in-process measurement
against the persistent application PostgreSQL database. It excludes TCP and
concurrent traffic. At capture time the status CLI exited nonzero because the
latest maritime refresh attempt was interrupted; pending projection and stale
crosswalk counts were zero. The append-only log contained two failures and two
interruptions. A backup of the prior reference tables and manifests is
recorded in the report:
`benchmarks/evaluations/reports/vehicle-reference-application-projection-v1.json`.

## Current projection and crosswalk pagination

The offline maritime replay completed on 2026-11-27, and all three
source-to-Wikidata crosswalk groups were rebuilt against the new Wikidata
snapshot. The default application database now projects five sources and
137,019 records. The resolution snapshot contains 14,805 candidate-only
crosswalks: 101 AIS, 1,957 FAA and 12,747 DOC 8643 mirror mappings. None have
been accepted. Projection pending, stale crosswalk and dangling candidate
counts are all zero; all 51 CQs, SHACL and dependency DAG checks passed.

The grouped crosswalk count query and PostgreSQL MCV statistics are now applied.
The publisher refreshes query-planner statistics after a changed promotion.
After the query rewrite and targeted `VACUUM ANALYZE`, the candidate page
measured p50 3.293 ms/p95 3.596 ms (10 warm-ups, 51 requests, nearest-rank
percentiles). A same-database measurement before those changes was p95 164.739
ms; the reduction combines the SQL rewrite with database maintenance. The
reported API timing uses one in-process `TestClient`; it does not cover TCP,
concurrent clients or production traffic. The current status CLI exits 0; the
append-only log still records two earlier failures and two interruptions. The
snapshot IDs, hashes, API smoke results, query plan, backup and limits are in
`benchmarks/evaluations/reports/vehicle-reference-application-projection-v2.json`.
A 2026-11-28 recheck after restarting PostgreSQL confirmed the same record and
candidate counts, clean status, and HTTP 200 for all five smoke routes. The prior
reference dump also restored into an isolated test database with its recorded
134,219-row and 14,405-candidate counts.

Crosswalk precision and physical classification accuracy remain unestimated:
the codebook gold set checks ITU parsing and mapping, while a `candidate`
crosswalk remains a review state rather than an accepted identity. The report
also surfaces incomplete fixture assertions instead of treating missing
evidence as a correctly sourced fact. The 14,805 current candidate count
records review work, not measured precision. Human adjudication of crosswalks,
verified vessel particulars, and representative production traffic are still
needed to measure those outcomes and production latency.

## TCP loopback and concurrent HTTP probe

`tools/benchmark_vehicle_reference_http.py` measures the exact AIS code `70`
lookup and one-row candidate crosswalk page over TCP loopback. It runs each route
with one worker and with the configured concurrent worker count, validates HTTP
200 and response shape, and records nearest-rank p50/p95/p99 latency plus
throughput. The benchmark refuses non-loopback hosts and sends only GET
requests. It uses the API's configured PostgreSQL read model, but remains a
local service benchmark rather than representative external production traffic.

Start the API in one terminal with the local application database:

```sh
FOUNDRY_DATABASE_URL=postgresql:///ontology_research \
  .venv/bin/uvicorn foundry.console.app:app --host 127.0.0.1 --port 8765
```

Then run the default workload in another terminal:

```sh
make vehicle-reference-http-benchmark
```

The default report path is
`benchmarks/evaluations/reports/vehicle-reference-http-tcp-v1.json`.

The 2026-11-28 run used the local `ontology_research` projection. The status
report checked at 10:42 UTC showed 137,019 projected records and 14,805
candidate crosswalks. This benchmark sent 10 warm-ups and 51 measured requests
per worker and route; the concurrent case used 10 workers. All requests returned
HTTP 200. The AIS lookup returned one concept, and the candidate page reported
14,805 rows. Percentiles use nearest-rank calculation.

| Route | Workers | Requests | p50 (ms) | p95 (ms) | p99 (ms) | Requests/s |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| AIS code `70` lookup | 1 | 51 | 1.910 | 5.085 | 8.890 | 427.45 |
| AIS code `70` lookup | 10 | 510 | 10.577 | 16.837 | 25.662 | 884.19 |
| Candidate page, limit 1 | 1 | 51 | 3.224 | 3.802 | 4.074 | 303.42 |
| Candidate page, limit 1 | 10 | 510 | 9.589 | 13.604 | 26.153 | 978.77 |

This measures HTTP over TCP loopback with connection reuse against the current
local PostgreSQL read model. It covers concurrent requests over the reference
projection, but does not represent an external network, load balancer or
observed production traffic. The benchmark report records the request parameters
and response sizes.

A second local run on 2026-11-30 used the current 14,729-candidate projection,
10 warm-ups and 51 measured requests per worker and route. At 10 concurrent
workers, the AIS lookup reached p95 12.677 ms and 1,006.32 requests/s; the
one-row candidate page reached p95 18.579 ms and 726.28 requests/s. At one
worker, their p95 values were 3.942 ms and 11.001 ms. The complete results are
in `benchmarks/evaluations/reports/vehicle-reference-http-tcp-2026-11-30.json`.
These remain loopback measurements, not external production traffic.

## Design targets

These are acceptance targets, not current results:

| Metric | Initial target |
| --- | ---: |
| Adjudicated reference crosswalk precision | ≥ 99% |
| Vehicle type classification accuracy | ≥ 98% |
| Provenance coverage for accepted assertions | 100% |
| Duplicate logical rows after replay | 0 |
| Exact lookup p95 at 100K reference records | < 100 ms |
| Legacy competency queries | 41/41 |
| Vehicle Reference competency queries | 10/10 |

## Reproduce

Run the offline pilot and write its report to the committed benchmark path:

```sh
make vehicle-reference-eval
```

The CQ evaluator is offline. Its report includes checksums for the source
fixture, queries, expected results, relevant ontology files and evaluator
code. The separate AIS gold evaluator checks exact mapping against the pinned
ITU codebook and records the local assertion population without entity IDs.
The PostgreSQL scale probe is synthetic. The loopback HTTP benchmark measures
the local PostgreSQL projection. External production traffic, crosswalk
precision and physical vessel type accuracy remain unmeasured.
