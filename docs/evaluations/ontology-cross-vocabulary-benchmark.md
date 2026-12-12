# Validated cross-vocabulary benchmark for O1–O7

This document defines the small offline benchmark that makes the ontology
ablation levels identifiable. It is an engineering and regression fixture,
not a publication-grade human adjudication set. Its purpose is to prevent an
O1–O7 run from silently claiming a component effect when the relevant
semantic input is absent or constant.

The benchmark is loaded as vehicle_reference_cross_vocab_v1. Its versioned
manifest is
benchmarks/entity_resolution/manifests/vehicle_reference_cross_vocab_v1.json;
the reproducible generator is
tools/build_entity_resolution_cross_vocab_fixture.py. Raw external data is
not needed and no identity links are committed as model features.

## What is validated

The catalog contains 13 cross-vocabulary candidates:

* 11 accepted mappings, each with source-side and target-side evidence;
* one explicitly rejected mapping;
* one unresolved mapping that remains outside the runtime context;
* two independent reviewer decisions per mapping;
* separate schema assertions for taxonomy, domain/range, and disjointness;
* independently evidenced record-level cannot-links for the adversarial
  negative pairs.

The catalog is represented by typed contracts in
foundry/evaluation/entity_resolution/mappings.py. A resolved mapping is not
accepted unless it has two distinct primary reviewers whose decisions agree,
or an arbitrator resolves the disagreement. Every cited evidence item has
source/version/license/locator/retrieval metadata and a SHA-256 digest. A
resolved mapping must cite both vocabulary sides. Rejected and unresolved
items remain auditable but cannot contribute semantic features.

The fixture consensus is deterministic fixture:// evidence generated for
offline tests. It is deliberately labelled as engineering validation in the
manifest. Before using the benchmark for a research claim, replace the
fixture evidence with blinded, domain-qualified review and record the
reviewer identities, source snapshots, licenses, and adjudication log.

## Records, splits, and labels

The fixture has 462 records:

| Population | Count | Role |
| --- | ---: | --- |
| Cross-vocabulary entity pairs | 300 | 150 positive pairs across AIS/ICAO/FAA/Wikidata-like vocabularies |
| Negative-only decoys | 150 | one hard negative per entity; never a positive counterpart |
| Manufacturer support records | 12 | typed targets for relationship and range checks |

The 300 pair labels are split by entity index into 90 train, 30 validation, and
30 test entities. The test split contains 30 MATCH and 30 NON_MATCH pairs.
Positive labels connect the two source views of the same fixture entity.
Negative labels connect each source view to a same-name, source-specific
decoy. Decoys are singleton gold clusters and are not used in the mapping
catalog. This makes temporal, relationship, evidence-quality, and
domain/range probes observable without changing the semantic features of a
positive counterpart.

Labels are stored separately from records and mapping evidence. The leakage
validator rejects mapping metadata derived from identity links or benchmark
labels, rejects label evidence references reused by mapping evidence, and
rejects benchmark-label as a hard-constraint basis.

## Identifiability gate

assess_identifiability() runs before O-level execution. For every component it
checks:

1. minimum test, positive, and negative case counts;
2. minimum number of non-neutral feature values;
3. required accepted mapping coverage;
4. for this fixture, a minimum absolute difference between the positive and
   negative feature means (class_contrast >= 0.05).

The gate is fail-closed: if a catalog is present and a cumulative component
does not satisfy its requirements, the corresponding O-level is emitted as
not_identifiable and is not executed. This is distinct from a measured
quality failure.

The current generated fixture has the following class contrasts on the test
labels:

| Level | Component | MATCH mean | NON_MATCH mean | Contrast |
| --- | --- | ---: | ---: | ---: |
| O1 | type compatibility | 1.000 | 0.250 | 0.750 |
| O2 | taxonomic similarity | 0.773 | 0.183 | 0.590 |
| O3 | domain/range compatibility | 1.000 | 0.750 | 0.250 |
| O4 | relational consistency | 1.000 | 0.150 | 0.850 |
| O5 | temporal compatibility | 1.000 | 0.000 | 1.000 |
| O6 | constraint compatibility | 1.000 | 0.000 | 1.000 |
| O7 | evidence quality | 0.833 | 0.517 | 0.317 |

These are feature-coverage diagnostics, not estimates of causal improvement.
The labels are independent fixture labels and are never used to create
accepted mappings or runtime identity links.

## Controlled comparisons

The benchmark supports three distinct comparisons:

* O0 versus O1–O7 with --candidate-mode shared: the same candidate universe is
  used to isolate matching and clustering behavior;
* FM0: accepted mappings are supplied as ordinary structured signals without
  taxonomy closure, domain/range reasoning, temporal logic, or hard semantic
  constraints; this controls for the benefit of additional information;
* --candidate-mode end_to_end: candidate generation and ontology-aware
  filtering are measured together.

The complete configuration also runs leave-one-component-out variants
(O7-LOO-*). Thresholds are tuned on validation only under the configured
precision target and then evaluated on the entity-disjoint test split.

## Reproduction

Run the complete local benchmark, including five fixed seeds and the
leave-one-out study:

    ENTITY_RESOLUTION_CROSS_VOCAB_ARGS='--seeds 42,43,44,45,46 --bootstrap-resamples 1000' \
      make entity-resolution-cross-vocab

Equivalent direct invocation:

    .venv/bin/python tools/build_entity_resolution_cross_vocab_fixture.py
    .venv/bin/python tools/evaluate_entity_resolution.py \
      --dataset vehicle_reference_cross_vocab_v1 \
      --candidate-mode shared \
      --feature-matched-control \
      --leave-one-out \
      --seeds 42,43,44,45,46 \
      --bootstrap-resamples 1000 \
      --compact-report \
      --output benchmarks/entity_resolution/reports/vehicle-reference-cross-vocab-v1.json \
      --csv-output benchmarks/entity_resolution/reports/vehicle-reference-cross-vocab-v1.csv \
      --pareto-svg docs/evaluations/figures/vehicle-reference-cross-vocab-v1-pareto.svg \
      --pr-svg docs/evaluations/figures/vehicle-reference-cross-vocab-v1-pr.svg

The committed machine-readable artifacts are:

* benchmarks/entity_resolution/reports/vehicle-reference-cross-vocab-v1.json
* benchmarks/entity_resolution/reports/vehicle-reference-cross-vocab-v1.csv
* docs/evaluations/figures/vehicle-reference-cross-vocab-v1-pareto.svg
* docs/evaluations/figures/vehicle-reference-cross-vocab-v1-pr.svg

Each report records the source Git SHA, ontology contract fingerprint,
dataset manifest and checksums, mapping-catalog fingerprint, configuration,
seed list, Python/package versions, and hardware details.

## Observed fixture result

The five-seed run used the shared 4,005-pair test candidate universe and a
validation precision target of 0.95. All methods were deterministic across the
five seeds, so the seed standard deviation and bootstrap intervals are
zero-width; this does not provide population-level uncertainty.

| Method | Precision | Recall | F1 | Over-merge rate | Cannot-link violations |
| --- | ---: | ---: | ---: | ---: | ---: |
| B2 | 1.000 | 1.000 | 1.000 | 0.000 | 0 |
| FM0 | 1.000 | 0.733 | 0.846 | 0.000 | 0 |
| O0 | 1.000 | 1.000 | 1.000 | 0.000 | 0 |
| O1 | 1.000 | 1.000 | 1.000 | 0.000 | 0 |
| O2 | 1.000 | 0.467 | 0.636 | 0.000 | 0 |
| O3 | 1.000 | 0.467 | 0.636 | 0.000 | 0 |
| O4 | 1.000 | 0.467 | 0.636 | 0.000 | 0 |
| O5 | 1.000 | 0.467 | 0.636 | 0.000 | 0 |
| O6 | 1.000 | 0.467 | 0.636 | 0.000 | 0 |
| O7 | 1.000 | 0.467 | 0.636 | 0.000 | 0 |

On this constructed fixture, the ontology-aware cumulative score did not
improve over O0. Adding the O2 taxonomic component caused the locked
precision-first threshold to abstain on more true pairs, reducing recall.
This is a valid negative result and demonstrates why identifiability and
precision-constrained operating points are required. It is not evidence that
ontology is generally harmful: the fixture is small, deterministic, and
contains deliberately separable probes.

The LOO run removed the observed taxonomic component effect:
O7-LOO-taxonomic_similarity returned precision 1.000, recall 1.000, and F1
1.000; the other O7 LOO configurations matched O7 on this fixture. That
result identifies sensitivity in this protocol, but not a production
recommendation.

## Extension to harder external datasets

The same catalog contract can be attached to WDC Products, Geographic
Settlements, OpenEA, DBP2.0, and OpenSanctions only after mappings are
constructed from source snapshots that are independent of the entity-alignment
ground truth. Each external manifest must provide:

* source URL, version, checksum, license, and retrieval date;
* source- and target-side evidence for every resolved mapping;
* two blinded reviewers and an arbitration record for disagreement;
* explicit status for rejected and unresolved mappings;
* schema assertions and record-level hard constraints with separate evidence;
* mapping-disjoint train/validation/test partitions where mappings are tuned;
* a leakage audit showing that alignment links are not mapping evidence.

Until those artifacts exist, the external benchmark remains a scale or
conventional-ER control and its O1–O7 result must be reported as
not_identifiable, not as a failed ontology experiment or a positive claim.
