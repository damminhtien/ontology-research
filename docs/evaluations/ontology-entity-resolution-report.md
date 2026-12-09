# Ontology-aware entity-resolution evaluation report

## Executive summary

This report records the first reproducible execution of the ontology-aware
entity-resolution evaluation framework. It answers the requested questions only
for the local VehicleReference-ER-Bench v1 fixture and the separately audited
FEBRL4/Splink protocol. The external WDC, Geographic Settlements, OpenEA,
DBP2.0, OpenSanctions, and WDC Block datasets are represented by versioned
manifests but were not claimed as executed results because their archives,
licenses, access requirements, or exact checksums were not all locally pinned.

The reusable metric contract already exposes Hits@1/5/10, mean reciprocal rank,
open-world alignment precision/recall, correct unmatched rejection, and
interpolated p50/p95/p99 latency. These metrics are available for future
OpenEA/DBP2.0 and scalability adapters but are not presented as executed
external results in this report.

On the 27-record fixture, O1 is the first ontology configuration that changes
the operating point: test precision rises from 0.200 for O0 to 0.333 while
recall remains 0.667, over-merge rate falls from 0.25 to 0.20, and the
independent cannot-link violation count falls from 1 to 0. O2 through O7 and
all O7 leave-one-component-out runs are identical on this fixture. That is an
implementation result and a useful regression signal, not evidence that
taxonomy, relations, time, or evidence quality improve ER in general.

The robustness runs show both a benefit and a limit. Under the fixture’s
conflicting-source perturbation, O7 has precision 0.429 and F1 0.600 versus O0
precision 0.250 and F1 0.400. Under ambiguous names and increased candidate
density, both configurations reach precision and recall 0.000. The framework
therefore supports the required conclusion that ontology can reduce a known
false-merge mode while still failing under insufficient discriminating evidence.

No ontology-aware mechanism was integrated into the production identity
service. The implementation is an evaluation boundary around the existing
resolver, assertions, provenance, merge/split, SHACL, and event contracts.

## Provenance and execution boundary

The committed fixture report is
[`vehicle-reference-er-v1.json`](../../benchmarks/entity_resolution/reports/vehicle-reference-er-v1.json).
The flat table and plots are
[`vehicle-reference-er-v1.csv`](../../benchmarks/entity_resolution/reports/vehicle-reference-er-v1.csv),
[`pareto.svg`](figures/vehicle-reference-er-v1-pareto.svg), and
[`precision-recall.svg`](figures/vehicle-reference-er-v1-precision-recall.svg).

The report records:

| Field | Value |
| --- | --- |
| Framework result commit | `591295ae4b562c27d883d43ee45a802693e03762` |
| Ontology/SHACL fingerprint | `fca96b37968bde65afa36dee500c1c9cc349b95cfde22c2d7725624d8502adda` |
| Dataset | `vehicle-reference-er-bench-v1` |
| Dataset records / labels / gold clusters | 27 / 17 / 19 |
| Label sources | manually verified gold and synthetic adversarial |
| Seeds | 42, 43, 44, 45, 46 |
| Threshold target | precision >= 0.95 on validation, then locked for test |
| Bootstrap resamples | 2,000 deterministic resamples |
| Runtime | Python 3.13.16, macOS arm64, 12 logical CPUs |
| Optional dependencies | Splink unavailable in the project environment; `psutil` unavailable for the new runner |

The existing isolated Splink report is generated under
`build/splink-evaluation/report.json` and records its own provenance. Its
committed evaluator revision is `927edf4d962c07890a18488f8758ca27b48f5f6b`;
its environment is Splink 5.0.0, DuckDB 2.0.0, psutil 7.2.2, Python 3.13,
macOS arm64, 12 logical CPUs, and 64 GiB reported physical memory.
The committed copy is
[`febrl4-splink-v1.json`](../../benchmarks/entity_resolution/reports/febrl4-splink-v1.json).

## Dataset characteristics and limitations

The local domain fixture contains civilian vessels, aircraft, organizations,
vehicle families, concrete models, temporal identifier reassignment, duplicate
names, multilingual names, contradictory attributes, incompatible types,
cannot-link labels, a transitive false-merge chain, and records without a valid
counterpart. Features are stored separately from labels and cluster truth.
Gold rationales do not expose the identifiers or ontology constraints used by
the scorer.

FEBRL4 is locally available through the pinned Splink dataset revision
`75876d806d9eff72072d21878150ee50a96d5f41`. The two files were verified with
SHA-256 values recorded in
[`febrl4.json`](../../benchmarks/entity_resolution/manifests/febrl4.json).
The existing Splink protocol uses entity-disjoint 60/20/20 splits and keeps
trusted identifiers out of the controlled name-only comparison.

The external manifests preserve the intended release/version and known
limitations. The source references were checked against the official benchmark
pages for [WDC Products](https://webdatacommons.org/largescaleproductcorpus/wdc-products/),
[Geographic Settlements](https://pubs.dbs.uni-leipzig.de/index.php/research/projects/benchmark-datasets-for-entity-resolution),
[OpenEA](https://github.com/nju-websoft/OpenEA), and
[OpenSanctions labeled pairs](https://www.opensanctions.org/docs/opensource/pairs/).
Those references do not substitute for a local archive checksum or a license
review, so no external effect size is reported here.

## Methodology

The conventional track exposes B0 through B5. B0 uses only configured
authoritative identifiers; B1 uses normalized exact names; B2 combines
Jaro-Winkler, token, edit, and structured similarity; B5 adds graph context
without ontology reasoning. B3 is an adapter status for the existing Splink
evaluator, and B4 remains an optional embedding adapter when a model is
installed. The project environment does not silently fabricate either optional
method.

The cumulative ontology track is:

| Configuration | Added mechanism |
| --- | --- |
| O0 | B2 conventional features |
| O1 | type compatibility and explicit disjointness |
| O2 | taxonomy and cross-vocabulary alignment |
| O3 | property domain/range compatibility |
| O4 | relational/contextual consistency |
| O5 | valid-time compatibility |
| O6 | constraint-aware clustering |
| O7 | evidence quality and fusion bookkeeping |

Missing ontology information is neutral (`0.5`) under an open-world policy.
Only explicit disjointness and independently evidenced cannot-links are hard
constraints. SHACL conformance is recorded as a separate integrity property;
it is never treated as proof of an identity match.

Thresholds are selected on validation only. The test split is not used for
weight or threshold selection. Candidate recall and matching quality are
reported separately so a candidate-generation improvement is not confused with
a scoring improvement. Final clusters are evaluated, including transitive
co-memberships and cannot-link violations.

## Conventional and cumulative results

The following values are means over the five fixed seeds. The fixture methods
are deterministic, so the seed standard deviations and bootstrap intervals are
degenerate; this is explicitly recorded in the JSON and is not a substitute
for a large stochastic sample.

| Method | Precision | Recall | Candidate recall | Over-merge rate | Cannot-link violations |
| --- | ---: | ---: | ---: | ---: | ---: |
| B0 | n/a | 0.000 | 0.000 | 0.000 | 0 |
| B1 | 0.200 | 0.667 | 0.667 | 0.250 | 1 |
| B2 | 0.200 | 0.667 | 1.000 | 0.250 | 1 |
| B5 | 0.182 | 0.667 | 1.000 | 0.667 | 1 |
| O0 | 0.200 | 0.667 | 1.000 | 0.250 | 1 |
| O1 | 0.333 | 0.667 | 1.000 | 0.200 | 0 |
| O2 | 0.333 | 0.667 | 1.000 | 0.200 | 0 |
| O3 | 0.333 | 0.667 | 1.000 | 0.200 | 0 |
| O4 | 0.333 | 0.667 | 1.000 | 0.200 | 0 |
| O5 | 0.333 | 0.667 | 1.000 | 0.200 | 0 |
| O6 | 0.333 | 0.667 | 1.000 | 0.200 | 0 |
| O7 | 0.333 | 0.667 | 1.000 | 0.200 | 0 |

On this fixture, H1 is supported as a fixture-level observation: explicit type
compatibility removes the incompatible vessel/aircraft merge without reducing
test recall. H2 through H8 are inconclusive because the later components do not
change any measured operating point and the sample is too small for a reliable
effect estimate. No result supports integrating those later components into
production.

## Leave-one-component-out results

The complete O7 configuration was rerun seven times, each time excluding one
semantic score component. Common hard integrity safeguards remained enabled in
every configuration, so the experiment does not intentionally create unsafe
production-compatible methods merely to produce a larger contrast.

| Excluded O7 component | Precision | Recall | Over-merge rate | Cannot-link violations |
| --- | ---: | ---: | ---: | ---: |
| type compatibility | 0.333 | 0.667 | 0.200 | 0 |
| taxonomy | 0.333 | 0.667 | 0.200 | 0 |
| domain/range | 0.333 | 0.667 | 0.200 | 0 |
| relations/context | 0.333 | 0.667 | 0.200 | 0 |
| temporal compatibility | 0.333 | 0.667 | 0.200 | 0 |
| constraint compatibility | 0.333 | 0.667 | 0.200 | 0 |
| evidence quality | 0.333 | 0.667 | 0.200 | 0 |

The leave-one-out result is therefore a null result for component isolation on
this fixture. O1’s difference is caused by the cumulative type-aware candidate
and score path; the small test split cannot distinguish the later mechanisms.

## Robustness and failure cases

Each perturbation preserves the independent labels, clusters, and split
assignment. The report contains all nine scenarios and all conventional/O0–O7
methods. The compact comparison below shows O0 and O7 F1 and precision.

| Perturbation | O0 F1 | O7 F1 | O0 precision | O7 precision |
| --- | ---: | ---: | ---: | ---: |
| missing attributes | 0.286 | 0.600 | 0.182 | 0.429 |
| typographical errors | 0.286 | 0.444 | 0.182 | 0.333 |
| multilingual aliases | 0.308 | 0.444 | 0.200 | 0.333 |
| ambiguous names | 0.000 | 0.000 | 0.000 | 0.000 |
| identifier corruption | 0.308 | 0.444 | 0.200 | 0.333 |
| conflicting source records | 0.400 | 0.600 | 0.250 | 0.429 |
| incomplete ontology coverage | 0.308 | 0.444 | 0.200 | 0.333 |
| incorrect ontology mappings | 0.308 | 0.444 | 0.200 | 0.333 |
| increasing candidate density | 0.000 | 0.000 | 0.000 | 0.000 |

The ambiguous-name and candidate-density failures are important negative
controls: ontology cannot recover information that is absent or contradictory
to the gold identity. The incorrect-mapping scenario also prevents a claim that
semantic vocabulary alignment is automatically safe.

## FEBRL4/Splink baseline

The existing isolated evaluator was executed with `make splink-test` and
`make splink-eval` using an isolated `UV_CACHE_DIR`. The nine evaluator tests
passed. On the FEBRL4 test split:

| Method | Candidate recall | Precision | Recall | False suggestions |
| --- | ---: | ---: | ---: | ---: |
| Current resolver | 0.947 | 0.998 | 0.947 | 2 |
| Splink rerank on current candidates | 0.947 | 1.000 | 0.947 | 0 |
| Splink independent blocking | 0.951 | 0.999 | 0.950 | 1 |
| Resolver name-only | 0.927 | 0.636 | 0.574 | 328 |
| Splink name-only rerank | 0.927 | 0.878 | 0.713 | 99 |
| Splink name-only independent blocking | 0.484 | 0.980 | 0.482 | 10 |

These are results of the established FEBRL4/Splink protocol, not ontology
ablation results. The new common runner also completed one 10,000-record
FEBRL4 seed in 105.95 seconds after its dense-score and clustering paths were
made bounded. A five-seed full ontology run on FEBRL4 was not claimed because
the current common runner has no calibrated ontology context for that dataset
and the one-seed cost is already materially higher than the fixture run.

## Quality versus computational cost

The fixture run is small and completes quickly. The common FEBRL4 runner’s
105.95-second single-seed measurement shows why scalability is a first-class
hypothesis rather than a presumed benefit. The runner now avoids quadratic
threshold and PR-curve rescans, reuses its record index, and validates cluster
constraints incrementally. It still reports candidate-stage wall time and
throughput; `psutil` is unavailable in the project environment, so peak RSS for
the new runner is explicitly unavailable rather than fabricated. The isolated
Splink evaluator provides runtime and peak RSS for the P0 baseline.

The current Pareto plot is descriptive for the fixture only. Production
adoption must compare configurations at equal precision, recall, latency, and
review budgets, and must reject any configuration with nonzero cannot-link
violations.

## Threats to validity and recommendations

The fixture is small, manually curated, and partly synthetic. Its repeated
scores, deterministic seeds, and narrow domain do not support a publication
claim. FEBRL4 is synthetic and mostly closed-world. Graph alignment datasets
measure a related but different task. OpenSanctions labels and access semantics
change over time. External results must be run with official splits, entity or
source-disjoint controls, frozen ontology mappings, and dataset-specific
adjudication before pooling.

The defensible recommendations at this stage are:

1. Keep the existing authoritative-identifier, review, conflict, provenance,
   merge/split, and SHACL safeguards in the production path.
2. Treat explicit type incompatibility and independently evidenced cannot-links
   as candidate evaluation mechanisms, not as proof of identity.
3. Do not integrate taxonomy, relation, temporal, or evidence scoring based on
   this fixture; their leave-one-out effects are null here.
4. Complete the manifest-only external integrations and add independent
   reviewer adjudication for the domain benchmark before estimating effect
   sizes.
5. Require an equivalent-recall, precision-constrained Pareto comparison and a
   zero cannot-link violation result before a semantic mechanism can be
   considered for production.

## Reproduction commands

```bash
# Existing FEBRL4/Splink protocol
UV_CACHE_DIR=/private/tmp/ontology-research-uv-cache make splink-test
UV_CACHE_DIR=/private/tmp/ontology-research-uv-cache make splink-eval

# New offline fixture: cumulative, leave-one-out, robustness, CSV, and plots
.venv/bin/python tools/evaluate_entity_resolution.py \
  --dataset vehicle_reference_er_bench \
  --leave-one-out --robustness \
  --output benchmarks/entity_resolution/reports/vehicle-reference-er-v1.json \
  --csv-output benchmarks/entity_resolution/reports/vehicle-reference-er-v1.csv \
  --pareto-svg docs/evaluations/figures/vehicle-reference-er-v1-pareto.svg \
  --pr-svg docs/evaluations/figures/vehicle-reference-er-v1-precision-recall.svg
```

The external benchmark commands fail closed with a manifest status until their
official archives and checksums are locally available. No raw external dataset
is committed by this evaluation.
