# Ontology-aware entity-resolution evaluation report

## Executive summary

This report records the reproducible execution of the ontology-aware
entity-resolution evaluation framework on the local VehicleReference-ER-Bench
v1 fixture, the separately audited FEBRL4/Splink protocol, the hard
record-linkage datasets (WDC Products and Geographic Settlements), the WDC
Block blocking benchmark, bounded OpenEA D-W-15K-V2 and D-W-100K-V2
graph-alignment runs, and the DBP2.0 open-world alignment run. The detailed
hard-dataset report is
[`ontology-entity-resolution-hard-datasets-report.md`](ontology-entity-resolution-hard-datasets-report.md).
DBP2.0 is now executed with its explicit linked/unlinked split files.
OpenSanctions remains access-controlled and is not claimed as an executed
result.

The reusable metric contract already exposes Hits@1/5/10, mean reciprocal rank,
open-world alignment precision/recall, correct unmatched rejection, and
interpolated p50/p95/p99 latency. OpenEA uses the closed-world alignment
subset; DBP2.0 uses explicit unmatched outcomes and reports open-world
rejection separately.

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

The hard-dataset execution produced a negative ontology result. O0 and O1--O7
are identical on both WDC Products and Geographic Settlements because those
released records do not contain independent record-level semantic assertions
that can be used without leaking cluster truth. This is evidence about the
available inputs, not a general rejection of ontology-aware ER.

## Provenance and execution boundary

The committed fixture report is
[`vehicle-reference-er-v1.json`](https://github.com/damminhtien/ontology-research/blob/main/benchmarks/entity_resolution/reports/vehicle-reference-er-v1.json).
The flat table and plots are
[`vehicle-reference-er-v1.csv`](https://github.com/damminhtien/ontology-research/blob/main/benchmarks/entity_resolution/reports/vehicle-reference-er-v1.csv),
[`pareto.svg`](figures/vehicle-reference-er-v1-pareto.svg), and
[`precision-recall.svg`](figures/vehicle-reference-er-v1-precision-recall.svg).

The hard-dataset machine-readable reports are
[`wdc-products-80cc-100un-v1.json`](https://github.com/damminhtien/ontology-research/blob/main/benchmarks/entity_resolution/reports/wdc-products-80cc-100un-v1.json)
and
[`geographic-settlements-v1.json`](https://github.com/damminhtien/ontology-research/blob/main/benchmarks/entity_resolution/reports/geographic-settlements-v1.json).
Their complete interpretation, source checksums, limitations, and result
tables are in
[`ontology-entity-resolution-hard-datasets-report.md`](ontology-entity-resolution-hard-datasets-report.md).

The table below describes the committed local fixture execution. The two hard
external-dataset executions have separate provenance in the linked report so a
fixture result cannot be mistaken for an external result.

The report records:

| Field | Value |
| --- | --- |
| Fixture result commit | `591295ae4b562c27d883d43ee45a802693e03762` |
| Hard-dataset result commit | `f20d3766887b2e7dc0f4d26fb02abe694257274c` |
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
[`febrl4-splink-v1.json`](https://github.com/damminhtien/ontology-research/blob/main/benchmarks/entity_resolution/reports/febrl4-splink-v1.json).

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
[`febrl4.json`](https://github.com/damminhtien/ontology-research/blob/main/benchmarks/entity_resolution/manifests/febrl4.json).
The existing Splink protocol uses entity-disjoint 60/20/20 splits and keeps
trusted identifiers out of the controlled name-only comparison.

The WDC Products and Geographic Settlements manifests now include the exact
official archive checksums, extracted-file checksums, preprocessing policy, and
loader status. WDC uses the publisher's official sampled pair universe. GeoSet
has no official split, so the framework records its stable-hash entity-disjoint
split and the one normalized singleton overlap. Both label sources remain
silver because this run did not independently adjudicate the publisher truth.
The complete hard-dataset results are reported separately rather than pooled
with the fixture or FEBRL4.

The remaining source references were checked against the official benchmark
pages for [OpenEA](https://github.com/nju-websoft/OpenEA), and
[OpenSanctions labeled pairs](https://www.opensanctions.org/docs/opensource/pairs/).
OpenEA D-W-15K-V2 and D-W-100K-V2 are integrated through the same
checksum-pinned external-data loader. WDC Block small/train_l is integrated
through a full-table blocking loader. DBP2.0's Figshare archive, three-setting
loader, and explicit unmatched evaluation are integrated. OpenSanctions still
requires its access-controlled release and adjudication protocol.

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

## Hard external dataset results

The first difficult external integrations are WDC Products and Geographic
Settlements. The table reports test-set means over five fixed seeds; `B³ F1`
is the final-partition metric. WDC uses the publisher's official sampled pair
universe, while GeoSet uses the framework's entity-disjoint split and
cross-source candidate scope.

| Dataset | Method | Precision | Recall | B³ F1 | Candidate recall | Over-merge rate |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| WDC Products | B2 | 0.210 | 0.502 | 0.561 | 1.000 | 0.331 |
| WDC Products | O0/O7 | 0.220 | 0.284 | 0.660 | 1.000 | 0.204 |
| Geographic Settlements | B2 | 0.929 | 0.770 | 0.915 | 0.988 | 0.050 |
| Geographic Settlements | O0/O7 | 0.933 | 0.746 | 0.918 | 0.988 | 0.049 |

O0 through O7 are identical on both datasets. The available records contain
publisher labels and source/provenance fields, but no independent record-level
type, taxonomy, relation, or temporal assertions that can be used without
leaking cluster truth. This is a negative result for these inputs, not evidence
that ontology-aware resolution is ineffective in general. See the
[hard-dataset report](ontology-entity-resolution-hard-datasets-report.md) for
full tables, checksums, plots, runtime, and hypothesis-level failure criteria.

## WDC Block blocking benchmark

The WDC Block `small/train_l` archive was verified outside Git against archive
SHA-256
`78a18ef26866d0979a8d3d802b52e74cdfcd96c52ce97e04375c9f830a3c39d3`.
It contains 5,000 records in each table, 4,500 labeled test pairs, and a
25,000,000-pair Cartesian product. The loader indexes the full table-B
vocabulary before consulting labels; this is intentionally different from the
sampled-pair universe used by WDC Products. The official split files repeat
133 labeled pairs across development and test, so the loader records raw split
counts and assigns duplicate pairs to the test split first.

The run used a 200-record maximum posting size, `k=50` candidates per table-A
record, and 2,000 bootstrap resamples over the 500 positive test pairs. The
interval is pair-level uncertainty for the sampled positives, not a claim that
the 25M Cartesian pairs were independently labeled.

| Method | Candidate recall (95% CI) | Recall@1 | Recall@5 | Recall@10 | Reduction ratio | Candidate pairs | Status |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| B2 | 0.840 (0.808--0.872) | 0.076 | 0.462 | 0.606 | 0.99007 | 248,194 | executed |
| B5 | 0.840 (0.808--0.872) | 0.074 | 0.456 | 0.604 | 0.99007 | 248,194 | executed |
| O0 | 0.840 (0.808--0.872) | 0.074 | 0.456 | 0.604 | 0.99007 | 248,194 | executed; equivalent to B5 control |
| O1--O7 | — | — | — | — | — | — | not identifiable; no ontology mapping |

B2 and B5 share exactly the same candidate set and therefore have identical
blocking recall and reduction. The graph-aware score does not add ontology
information here; it changes only the ranking of candidates slightly. The run
measured 60.283 seconds wall time and 379.42 MiB peak RSS on the recorded
macOS arm64 host, with provenance commit
`b4aca4846e0038e249858b9cb6256c059a3101f2`, ontology fingerprint
`fca96b37968bde65afa36dee500c1c9cc349b95cfde22c2d7725624d8502adda`, and
random seed `0`. Machine-readable JSON/CSV and the SVG are versioned at
`benchmarks/entity_resolution/reports/wdc-block-small-train-l.*` and
`docs/evaluations/figures/wdc-block-small-train-l-blocking.svg`.

## OpenEA D-W-15K-V2 graph alignment

The OpenEA D-W-15K-V2 archive was verified outside Git against the manifest
SHA-256 `37adcaf4a7ed33530a39b637da7329e891456bfc89557d8b1ac307c67eb8f5bc`.
The loader parsed both graphs, the 15,000 official one-to-one links, and all
five official `721_5fold` train/validation/test partitions. Alignment links
are kept outside graph features, and the report records the source archive,
observed file checksums, code commit, ontology fingerprint, and environment.

The reproducible run used `--alignment-max-posting-size 1000`,
`--alignment-max-candidates 1000`, `--alignment-top-k 10`, and 2,000 bootstrap
resamples. The runner measured 173.114 seconds wall time and 272.00 MiB peak
RSS on the recorded macOS arm64 host. The report was generated at commit
`d3cef7609733af273731d8a4c06bcddd8384af8f` with ontology fingerprint
`fca96b37968bde65afa36dee500c1c9cc349b95cfde22c2d7725624d8502adda` and
produced these five-fold means:

| Method | Hits@1 | MRR | Candidate recall | Status |
| --- | ---: | ---: | ---: | --- |
| B2 | 0.130 | 0.165 | 0.431 | executed |
| B5 | 0.133 | 0.166 | 0.431 | executed |
| O0 | 0.133 | 0.166 | 0.431 | executed; equivalent to B5 control |
| O1--O7 | — | — | — | not identifiable; no validated cross-vocabulary mapping |

This is a graph-alignment measurement, not an open-world ER result. OpenEA
does not provide unmatched gold outcomes for this release, so unmatched
rejection, open-world precision/recall, and an ontology improvement claim are
not reported. The O1--O7 rows are intentionally not executed: copying B5
metrics into semantic ablation rows would overstate what the data identifies.
The machine-readable JSON/CSV and SVG are versioned at
`benchmarks/entity_resolution/reports/openea-d-w-15k-v2.*` and
`docs/evaluations/figures/openea-d-w-15k-v2-alignment.svg`; the raw archive
remains outside Git.

## OpenEA D-W-100K-V2 graph alignment

The same verified OpenEA v2.0 archive was evaluated on the larger D-W-100K-V2
subset. It contains 100,000 DBpedia records, 100,000 Wikidata records, and
100,000 official links, with five link-disjoint 20,000/10,000/70,000
train/validation/test folds. The archive SHA-256 is the same
`37adcaf4a7ed33530a39b637da7329e891456bfc89557d8b1ac307c67eb8f5bc`; raw
files remain outside Git and their per-file hashes are recorded in the
versioned manifest.

The run used the same bounded candidate caps and 2,000 bootstrap resamples as
the 15K experiment. The bootstrap intervals below are fold-level uncertainty
summaries (`n=5`), not a claim of independent uncertainty for every aligned
pair.
The report was generated at commit
`ec821d3dba9b459c01dfbcddf4a44fbeac68ed70`, with ontology/SHACL fingerprint
`fca96b37968bde65afa36dee500c1c9cc349b95cfde22c2d7725624d8502adda`, random
seed `0`, Python `3.13.16`, and the recorded macOS arm64 host; the JSON
artifact contains the complete software and hardware metadata.

| Method | Hits@1 (95% CI) | Hits@5 | Hits@10 | MRR (95% CI) | Candidate recall | Status |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| B2 | 0.161 (0.161--0.162) | 0.224 | 0.250 | 0.188 (0.188--0.189) | 0.416 | executed |
| B5 | 0.163 (0.162--0.163) | 0.225 | 0.251 | 0.190 (0.189--0.190) | 0.416 | executed |
| O0 | 0.163 (0.162--0.163) | 0.225 | 0.251 | 0.190 (0.189--0.190) | 0.416 | executed; equivalent to B5 control |
| O1--O7 | — | — | — | — | — | not identifiable; no validated cross-vocabulary mapping |

B5/O0 changes ranking slightly relative to B2 through the graph-degree feature,
but the candidate set is identical. This is therefore not evidence of an
ontology contribution. As with D-W-15K-V2, the release has no validated
DBpedia--Wikidata concept mapping and no unmatched gold outcomes, so O1--O7,
open-world rejection, and an ontology improvement claim remain unmeasured.
The JSON/CSV and SVG are versioned at
`benchmarks/entity_resolution/reports/openea-d-w-100k-v2.*` and
`docs/evaluations/figures/openea-d-w-100k-v2-alignment.svg`.

## DBP2.0 open-world graph alignment

The DBP2.0 Figshare archive was verified outside Git against archive SHA-256
`293854472c472920f2a5056cf8a4bfbe26664f547b2008d97a57b14d1fbebd0d`. The
checksum-pinned loader parses the `fr_en`, `ja_en`, and `zh_en` settings, their
relation graphs, official alignment links, and separate train/validation/test
unlinked-entity files for both graph directions. It never infers unmatched
truth from the absence of a link and never places alignment or unlinked lists
in record features.

The run used `--dbp2-max-posting-size 1000`, `--dbp2-max-candidates 50`,
`--alignment-top-k 10`, and 2,000 bootstrap resamples. Each setting has one
official 30%/20%/50% train/validation/test split, so the macro intervals below
are over six setting-direction observations, not independent per-entity
intervals. The report was generated at commit
`558b518ed95216530bdfa5605c219e13d82381a7`, with ontology/SHACL fingerprint
`fca96b37968bde65afa36dee500c1c9cc349b95cfde22c2d7725624d8502adda`, random
seed `0`, 13.115 seconds measured runner wall time, and 1,335.81 MiB peak RSS
on the recorded macOS arm64 host.

| Method | Hits@1 | MRR | Open-world precision | Open-world recall | Unmatched rejection | Candidate recall | Status |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| B2 | 0.000084 | 0.000152 | 0.001268 | 0.000084 | 0.985504 | 0.000810 | executed |
| B5 | 0.000076 | 0.000141 | 0.001226 | 0.000076 | 0.985504 | 0.000810 | executed |
| O0 | 0.000076 | 0.000141 | 0.001226 | 0.000076 | 0.985504 | 0.000810 | executed; equivalent to B5 control |
| O1--O7 | — | — | — | — | — | — | not identifiable; no validated cross-vocabulary mapping |

The relation-only baseline is intentionally a hard failure case: anonymized
relation identifiers provide very little cross-graph lexical overlap. Candidate
recall ranged from `0.000145` to `0.002109` across the six directions. The high
unmatched-rejection rate therefore coexists with almost no linked recall; it is
not evidence of a useful resolver. There is no validated DBpedia language-
vocabulary ontology mapping in the release, so O1--O7 are not measured rather
than filled with guessed semantics. Machine-readable JSON/CSV and the plot are
versioned at `benchmarks/entity_resolution/reports/dbp2-v0.*` and
`docs/evaluations/figures/dbp2-v0-alignment.svg`; the 48.7 MiB archive and
extracted files remain outside Git.

## Quality versus computational cost

The fixture run is small and completes quickly. The common FEBRL4 runner’s
105.95-second single-seed measurement shows why scalability is a first-class
hypothesis rather than a presumed benefit. The runner now avoids quadratic
threshold and PR-curve rescans, reuses its record index, and validates cluster
constraints incrementally. The OpenEA runner additionally reports candidate
stage wall time, throughput, p50/p95/p99 per-source latency, and peak RSS with
the standard-library resource interface. The isolated Splink evaluator
provides its own runtime and peak RSS for the P0 baseline.

The hard-dataset runs took 78.51 seconds for WDC Products and 78.28 seconds
for Geographic Settlements on the recorded macOS arm64 host. The OpenEA
15K alignment runner measured 173.114 seconds and 272.00 MiB peak RSS, with
mean candidate-generation recall 0.431 and a 1,000-candidate source cap. The
100K run measured 961.972 seconds and 1,424.16 MiB peak RSS; its mean
candidate-generation recall was 0.416, with a mean of about 451 candidates per
source and the same 1,000-candidate cap. B5 scoring was roughly 20% slower
than B2 on the 100K run, while candidate generation was shared. Because O0 is
only the B5 control and O1--O7 are not identifiable on either OpenEA release,
there is no measured ontology quality gain against which to justify semantic
overhead. WDC's official pair universe is not a blocking experiment; GeoSet's
cross-source blocking achieved candidate recall 0.988 with a 0.986 reduction
ratio. WDC Block's full-table blocker achieved candidate recall 0.840 at a
0.99007 reduction ratio with k=50, but the small configuration is not evidence
that the large 200-billion-pair release will fit the same memory or latency
budget. DBP2.0 adds the explicit open-world control: its relation-only
baseline measured 0.000810 candidate recall at 1,335.81 MiB peak RSS. This is a
failure-mode measurement, not a reason to introduce ontology mappings without
validation. OpenSanctions remains unexecuted, so no pooled scalability claim is
made across graph, product, and sanctions tasks.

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
4. Treat WDC Products, GeoSet, WDC Block, both OpenEA scales, and DBP2.0 as
   dataset-specific controls. Complete the OpenSanctions access/adjudication
   protocol before estimating pooled effect sizes.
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

# WDC Block small/train_l: full-table blocking with k=50
.venv/bin/python tools/evaluate_entity_resolution.py \
  --dataset wdc_block \
  --data-directory /private/tmp/ontology-research-wdc-block \
  --wdc-block-max-posting-size 200 \
  --wdc-block-k 50 \
  --bootstrap-resamples 2000 \
  --output benchmarks/entity_resolution/reports/wdc-block-small-train-l.json \
  --csv-output benchmarks/entity_resolution/reports/wdc-block-small-train-l.csv \
  --wdc-block-svg docs/evaluations/figures/wdc-block-small-train-l-blocking.svg

# OpenEA D-W-15K-V2: five official folds
.venv/bin/python tools/evaluate_entity_resolution.py \
  --dataset openea_d_w_15k_v2 \
  --data-directory /private/tmp/ontology-research-openea-v2/OpenEA_dataset_v2.0/D_W_15K_V2 \
  --alignment-max-posting-size 1000 \
  --alignment-max-candidates 1000 \
  --alignment-top-k 10 \
  --bootstrap-resamples 2000 \
  --output benchmarks/entity_resolution/reports/openea-d-w-15k-v2.json \
  --csv-output benchmarks/entity_resolution/reports/openea-d-w-15k-v2.csv \
  --alignment-svg docs/evaluations/figures/openea-d-w-15k-v2-alignment.svg

# OpenEA D-W-100K-V2: five official folds
.venv/bin/python tools/evaluate_entity_resolution.py \
  --dataset openea_d_w_100k_v2 \
  --data-directory /private/tmp/ontology-research-openea-v2-100k/OpenEA_dataset_v2.0/D_W_100K_V2 \
  --alignment-max-posting-size 1000 \
  --alignment-max-candidates 1000 \
  --alignment-top-k 10 \
  --bootstrap-resamples 2000 \
  --output benchmarks/entity_resolution/reports/openea-d-w-100k-v2.json \
  --csv-output benchmarks/entity_resolution/reports/openea-d-w-100k-v2.csv \
  --alignment-svg docs/evaluations/figures/openea-d-w-100k-v2-alignment.svg

# DBP2.0: all three settings, both directions, explicit unmatched truth
.venv/bin/python tools/evaluate_entity_resolution.py \
  --dataset dbp2_v0 \
  --data-directory /private/tmp/ontology-research-dbp2/DBP2.0 \
  --dbp2-max-posting-size 1000 \
  --dbp2-max-candidates 50 \
  --alignment-top-k 10 \
  --bootstrap-resamples 2000 \
  --output benchmarks/entity_resolution/reports/dbp2-v0.json \
  --csv-output benchmarks/entity_resolution/reports/dbp2-v0.csv \
  --dbp2-svg docs/evaluations/figures/dbp2-v0-alignment.svg
```

The hard-dataset download, checksum, and execution commands are in
[`ontology-entity-resolution-hard-datasets-report.md`](ontology-entity-resolution-hard-datasets-report.md).
They read the verified archives from `/private/tmp` and fail closed if a file
is missing or its checksum does not match. OpenEA, WDC Block, and DBP2.0 are
integrated through the same offline, checksum-pinned boundary. OpenSanctions
remains access-gated.
No raw external dataset is committed by this evaluation.
