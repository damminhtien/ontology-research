# Hard-dataset ontology-aware entity-resolution report

## Scope and conclusion

This report records the first full execution of the common evaluation contract
on two harder external benchmarks:

* WDC Products, using the official 80% corner-case, large-development,
  100%-unseen test configuration;
* Geographic Settlements, using the Leipzig four-source clustering release and
  a deterministic entity-disjoint 60/20/20 split created by this framework.

The result is deliberately bounded. Neither dataset supplies enough trusted
record-level ontology information for the O1--O7 semantic components to add
evidence beyond the conventional features. O0 and O1--O7 are therefore
identical on both executions. This is a valid negative result: it shows that
ontology cannot improve a benchmark when the benchmark input does not contain
usable type, taxonomy, relation, or temporal assertions. It does not support a
general claim that ontology never helps.

The WDC test configuration is particularly difficult. At the validation-locked
operating point, the conventional B2 baseline reaches test precision 0.210 and
recall 0.502; the ontology-free O0 configuration reaches precision 0.220 and
recall 0.284. O0--O7 remain exactly equal. The official pair universe is
retained, so the 1.000 candidate recall is not an all-pairs claim.

On Geographic Settlements, B2 reaches precision 0.929, recall 0.770, and B³
F1 0.915 on the test partition. O0 reaches precision 0.933, recall 0.746,
and B³ F1 0.918; O7 is identical to O0. Candidate recall is 0.988 and the
final partition has a 0.049 over-merge rate. These are dataset-specific
baseline observations, not evidence of ontology benefit.

No experimental mechanism was integrated into the production identity service.

## Provenance and exact execution

| Field | Value |
| --- | --- |
| Code commit used by both reports | `f20d3766887b2e7dc0f4d26fb02abe694257274c` |
| Ontology/SHACL fingerprint | `fca96b37968bde65afa36dee500c1c9cc349b95cfde22c2d7725624d8502adda` |
| Seeds | `42, 43, 44, 45, 46` |
| Bootstrap resamples | `2,000` |
| Threshold policy | tune on validation only; maximize recall subject to precision >= 0.95 |
| Python/runtime | Python 3.13.16, macOS arm64, 12 logical CPUs |
| WDC wall time | 78.51 s |
| Geographic Settlements wall time | 78.28 s |
| Raw data policy | downloaded outside the repository; no raw archive committed |

Machine-readable reports:

* [`wdc-products-80cc-100un-v1.json`](https://github.com/damminhtien/ontology-research/blob/main/benchmarks/entity_resolution/reports/wdc-products-80cc-100un-v1.json)
* [`wdc-products-80cc-100un-v1.csv`](https://github.com/damminhtien/ontology-research/blob/main/benchmarks/entity_resolution/reports/wdc-products-80cc-100un-v1.csv)
* [`geographic-settlements-v1.json`](https://github.com/damminhtien/ontology-research/blob/main/benchmarks/entity_resolution/reports/geographic-settlements-v1.json)
* [`geographic-settlements-v1.csv`](https://github.com/damminhtien/ontology-research/blob/main/benchmarks/entity_resolution/reports/geographic-settlements-v1.csv)

The committed JSON files use the framework's compact serialization: scalar
metrics, per-seed summaries, decision counts, and at most 101 deterministic
points per curve are retained; repeated per-pair prediction payloads remain
available only in an explicitly requested full in-memory run.

Plots:

* WDC [Pareto](figures/wdc-products-80cc-100un-v1-pareto.svg) and [precision-recall](figures/wdc-products-80cc-100un-v1-pr.svg)
* Geographic Settlements [Pareto](figures/geographic-settlements-v1-pareto.svg) and [precision-recall](figures/geographic-settlements-v1-pr.svg)

## Dataset contracts

### WDC Products

The official [WDC Products benchmark](https://webdatacommons.org/largescaleproductcorpus/wdc-products/index.html)
describes 27 variants across corner-case density, development-set size, and
unseen test entities. The selected official archive is
[`80pair.zip`](https://data.dws.informatik.uni-mannheim.de/largescaleproductcorpus/data/wdc-products/80pair.zip).

| Property | Observed value |
| --- | --- |
| Archive SHA-256 | `b2044939cee5ea6f12148a2f3551508de3cb77660dfc91767c44daaf9d8a9c4a` |
| Selected variant | 80% corner cases, large development, 100% unseen test entities |
| Records | 4,841 offers across train/validation/test files |
| Pair labels | 28,835 (`19,835` train, `4,500` validation, `4,500` test) |
| Test labels | 500 positive, 4,000 negative |
| Evaluation universe | exactly the 4,500 official test pairs |
| Label status | silver: publisher-generated cluster/pair labels, not independently adjudicated here |

The loader maps `title` to the framework's display-name field and retains
description, brand, price, and currency. `cluster_id`, `pair_id`, and `label`
are never placed in record features. The loader verifies the extracted files,
rejects conflicting offer attributes or clusters, checks train/test offer
disjointness, and checks that the selected test entities are unseen in
development. The WDC official split allows the same product entity to have
different offers in train and validation; the leakage contract allows that
specific train/validation overlap while still rejecting test-entity overlap.

### Geographic Settlements

The official [Leipzig benchmark page](https://dbs.uni-leipzig.de/research/projects/benchmark-datasets-for-entity-resolution)
describes Geographic Settlements as a four-source dataset using DBpedia,
GeoNames, Freebase, and NYTimes. The downloaded archive is
[`geographicalSettelments.zip`](https://dbs.uni-leipzig.de/files/datasets/geographicalSettelments.zip)
and retains the publisher's filename spelling.

| Property | Observed value |
| --- | --- |
| Archive SHA-256 | `76a5b8d261607f6c77a9cd79eaf4b0bb60e8b4ebfad3802b4bd01a02d97cc02e` |
| Records | 3,054 |
| Source counts | DBpedia 774; Freebase 776; GeoNames 749; NYTimes 755 |
| Publisher cluster rows | 820 |
| Effective partition clusters | 819 |
| Positive cross-source links | 4,391 |
| Framework split | stable hash by cluster, seed 42, 60%/20%/20% |
| Label status | silver: publisher perfect-match mapping, not independently adjudicated here |

The raw source has one record (`geoset-4216`) in both a four-record cluster
and a singleton row. The loader deterministically retains the non-singleton
assignment, records the normalization in `observed_statistics`, and fails on
overlapping non-singleton clusters. This preserves a valid partition without
silently hiding the source anomaly.

The source has no publisher train/validation/test split. The framework creates
an entity-disjoint split by normalized cluster, keeps singleton records in the
partition, and generates only cross-source candidate pairs because each source
is duplicate-free by the benchmark design. Coordinates and labels are kept as
record-level features; cluster membership and `typeIntern` remain evaluation
truth and are not features.

## Results

All values below are means over the five fixed seeds. The implementation is
deterministic for these methods, so standard deviations and bootstrap intervals
are degenerate at the displayed values. This is reported by the JSON rather
than presented as stochastic evidence.

### WDC Products

| Method | Precision | Recall | F1 | Candidate recall | B³ F1 | Over-merge rate |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| B2 | 0.210 | 0.502 | 0.297 | 1.000 | 0.561 | 0.331 |
| B5 | 0.211 | 0.498 | 0.296 | 1.000 | 0.558 | 0.328 |
| O0 | 0.220 | 0.284 | 0.248 | 1.000 | 0.660 | 0.204 |
| O1 | 0.220 | 0.284 | 0.248 | 1.000 | 0.660 | 0.204 |
| O2 | 0.220 | 0.284 | 0.248 | 1.000 | 0.660 | 0.204 |
| O3 | 0.220 | 0.284 | 0.248 | 1.000 | 0.660 | 0.204 |
| O4 | 0.220 | 0.284 | 0.248 | 1.000 | 0.660 | 0.204 |
| O5 | 0.220 | 0.284 | 0.248 | 1.000 | 0.660 | 0.204 |
| O6 | 0.220 | 0.284 | 0.248 | 1.000 | 0.660 | 0.204 |
| O7 | 0.220 | 0.284 | 0.248 | 1.000 | 0.660 | 0.204 |

The official pair universe contains 4,500 pairs, so reduction ratio is 0.000
by definition for this pairwise task. This is not a blocking result. Candidate
generation and matching quality are intentionally separated: the benchmark
provides the pair universe, while the scorer evaluates whether the pair is a
match. The high over-merge rate and low unseen-test precision show that the
selected configuration is a genuinely difficult generalization test.

O0 through O7 are identical because every record is exposed as `Product` with
no trusted record-level taxonomy, cross-vocabulary mapping, relation, or valid
time assertion. Treating the publisher's `cluster_id` as ontology evidence
would be direct gold leakage, so it is correctly excluded.

### Geographic Settlements

| Method | Precision | Recall | F1 | Candidate recall | B³ F1 | Over-merge rate |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| B1 | 0.991 | 0.359 | 0.518 | 0.359 | 0.728 | 0.005 |
| B2 | 0.929 | 0.770 | 0.842 | 0.988 | 0.915 | 0.050 |
| B5 | 0.931 | 0.755 | 0.834 | 0.988 | 0.914 | 0.049 |
| O0 | 0.933 | 0.746 | 0.829 | 0.988 | 0.918 | 0.049 |
| O1 | 0.933 | 0.746 | 0.829 | 0.988 | 0.918 | 0.049 |
| O2 | 0.933 | 0.746 | 0.829 | 0.988 | 0.918 | 0.049 |
| O3 | 0.933 | 0.746 | 0.829 | 0.988 | 0.918 | 0.049 |
| O4 | 0.933 | 0.746 | 0.829 | 0.988 | 0.918 | 0.049 |
| O5 | 0.933 | 0.746 | 0.829 | 0.988 | 0.918 | 0.049 |
| O6 | 0.933 | 0.746 | 0.829 | 0.988 | 0.918 | 0.049 |
| O7 | 0.933 | 0.746 | 0.829 | 0.988 | 0.918 | 0.049 |

The test partition contains 674 records and 182 gold clusters. Candidate
generation produced 2,458 cross-source pairs, a 0.986 reduction ratio against
the cross-source pair denominator, while retaining 0.988 of the positive
links. The final partition had zero cannot-link violations; no explicit
cannot-link labels are supplied by this benchmark, so that zero is an
integrity observation, not a proof of semantic correctness.

As with WDC, O0--O7 are identical because the released records contain names,
coordinates, and source identity but no independent record-level ontology
types, taxonomy mappings, relation graph, or temporal assertions. The source
ontology URI identifies provenance (`dbpedia`, `geonames`, `freebase`, or
`nytimes`), not a semantic class sufficient to justify an ontology score.

## Hypothesis assessment on these datasets

| Hypothesis | Evidence from this execution | Status |
| --- | --- | --- |
| H1 type constraints reduce false positives | No trusted incompatible record types are supplied; O1 = O0 | Inconclusive / unsupported input |
| H2 hierarchy helps heterogeneous classifications | No record-level hierarchy or cross-vocabulary mapping is supplied | Inconclusive / unsupported input |
| H3 relations/context resolve ambiguity | No independent relation context is supplied | Inconclusive / unsupported input |
| H4 temporal constraints help changing identifiers | Neither benchmark supplies valid-time identity assertions | Inconclusive / unsupported input |
| H5 ontology-aware clustering prevents over-merging | O6 = O0; no explicit semantic cannot-links are available | Not supported |
| H6 ontology-aware fusion preserves semantics | No fusion assertion benchmark is supplied | Not evaluated |
| H7 ontology improves candidate generation | WDC uses official pairs; GeoSet candidate generation is lexical/cross-source and O0 = O7 | Not supported |
| H8 quality justifies overhead | No quality delta exists to justify added overhead | Not supported |

The correct next experiment is not to inject gold cluster identifiers as an
ontology feature. It is to select or construct a benchmark with independently
available semantic types, relations, taxonomy mappings, and temporal facts,
then run the same O0--O7 contract with a feature-matched non-ontology control.

## Reproduction

```bash
# Download and verify the two official archives outside Git.
mkdir -p /private/tmp/ontology-research-hard-datasets/wdc80pair
curl -L --fail --silent --show-error \
  https://data.dws.informatik.uni-mannheim.de/largescaleproductcorpus/data/wdc-products/80pair.zip \
  -o /private/tmp/ontology-research-hard-datasets/wdc80pair/80pair.zip
echo 'b2044939cee5ea6f12148a2f3551508de3cb77660dfc91767c44daaf9d8a9c4a  /private/tmp/ontology-research-hard-datasets/wdc80pair/80pair.zip' \
  | shasum -a 256 -c -
unzip -q -o /private/tmp/ontology-research-hard-datasets/wdc80pair/80pair.zip \
  -d /private/tmp/ontology-research-hard-datasets/wdc80pair

mkdir -p /private/tmp/ontology-research-hard-datasets/geographic_settlements
curl -L --fail --silent --show-error \
  https://dbs.uni-leipzig.de/files/datasets/geographicalSettelments.zip \
  -o /private/tmp/ontology-research-hard-datasets/geographic_settlements/geographicalSettelments.zip
echo '76a5b8d261607f6c77a9cd79eaf4b0bb60e8b4ebfad3802b4bd01a02d97cc02e  /private/tmp/ontology-research-hard-datasets/geographic_settlements/geographicalSettelments.zip' \
  | shasum -a 256 -c -
unzip -q -o /private/tmp/ontology-research-hard-datasets/geographic_settlements/geographicalSettelments.zip \
  -d /private/tmp/ontology-research-hard-datasets/geographic_settlements

.venv/bin/python tools/evaluate_entity_resolution.py \
  --dataset wdc_products \
  --data-directory /private/tmp/ontology-research-hard-datasets/wdc80pair \
  --seeds 42,43,44,45,46 --bootstrap-resamples 2000 --compact-report \
  --output benchmarks/entity_resolution/reports/wdc-products-80cc-100un-v1.json \
  --csv-output benchmarks/entity_resolution/reports/wdc-products-80cc-100un-v1.csv

.venv/bin/python tools/evaluate_entity_resolution.py \
  --dataset geographic_settlements \
  --data-directory /private/tmp/ontology-research-hard-datasets/geographic_settlements \
  --seeds 42,43,44,45,46 --bootstrap-resamples 2000 --compact-report \
  --output benchmarks/entity_resolution/reports/geographic-settlements-v1.json \
  --csv-output benchmarks/entity_resolution/reports/geographic-settlements-v1.csv
```

OpenEA D-W-15K-V2 and D-W-100K-V2 are now integrated and reported separately
as closed-world graph-alignment experiments. WDC Block small/train_l is also
integrated as a full-table blocking benchmark. DBP2.0 is integrated as an
open-world relation-only alignment control with explicit unmatched evaluation;
OpenSanctions remains access-controlled.
None of these datasets should be pooled with the WDC/GeoSet numbers because
their task semantics, licensing, or access model differs.
