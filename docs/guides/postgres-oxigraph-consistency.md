# PostgreSQL and Oxigraph consistency model

## Decision

PostgreSQL/PostGIS serves operational queries. Oxigraph serves graph queries as
a rebuildable RDF projection. Neither store accepts independent writes from the
API. The active snapshot registry in PostgreSQL identifies which immutable data
version both query paths should use.

The source of truth depends on the data lane:

- A Geofabrik OSM snapshot is identified by its immutable PBF files and source
  manifest. PostgreSQL holds its indexed operational representation; Oxigraph
  is derived from that same snapshot.
- Canonical identities, assertions, and corrections remain authoritative in the
  append-only event log. PostgreSQL read models and Oxigraph event projections
  are disposable and replayable.

This keeps OSM map features as source records. A feature becomes linked to a
canonical entity only through explicit identity evidence.

## Shared version and identifiers

Every built snapshot carries the same manifest fields in PostgreSQL, the RDF
artifact, and the Oxigraph store:

| Field | Purpose |
|---|---|
| `dataset_id` | Stable name for one assembled source snapshot |
| `source_sha256` | Fingerprint of the merged PBF input |
| `feature_iri` | Stable OSM IRI derived from object type and OSM ID |
| `rdf_sha256` | Fingerprint of the serialized RDF projection |
| `profile_version` | Mapping rules used to create the RDF |
| `ontology_versions` | Ontology modules and versions used by the mapping |
| `feature_count`, `quad_count` | Cross-store validation totals |

OSM triples for one version go in a named graph such as
`urn:graph:osm:geofabrik-scs-261120`. Source and snapshot provenance use the
same IRIs in PostgreSQL metadata and RDF. Replication sequence numbers remain
scoped to their feed URL; the three Geofabrik regional feeds do not share one
global sequence.

The current OSM tables hold one imported dataset and the view joins them to
`osm.dataset`. Supporting retained versions requires adding `dataset_id` to
the feature storage and indexes, then routing the view through an active
snapshot pointer.

## Full snapshot publication

Build candidates separately from the active data and publish only after both
store paths pass validation:

1. Archive and hash the source PBFs. Register the candidate `dataset_id`, source
   hash, common replication timestamp, and per-feed sequence numbers.
2. Load PostgreSQL staging tables and build their indexes. Compare object and
   geometry counts with the PBF; run geometry and uniqueness checks.
3. Stream the staging rows to a deterministic N-Quads artifact. Record its
   hash, profile and ontology versions, feature count, and quad count.
4. Bulk-load Oxigraph into a temporary versioned directory. Flush it, reopen it
   read-only, compare its quad count and source hash with the manifest, and
   exercise required queries.
5. In one PostgreSQL transaction, mark the candidate ready and update the
   singleton `active_snapshot` pointer to its `dataset_id`. The immutable
   Oxigraph directory is addressed by that same ID and RDF hash.
6. Keep the prior version until the new version has passed query checks and the
   retention period has elapsed. A failed candidate never changes the active
   pointer.

The registry should contain one row per candidate, with separate PostgreSQL,
RDF-export, and Oxigraph statuses. Suggested states are `building`, `ready`,
`failed`, and `deferred`; an Oxigraph capacity decision can therefore leave the
PostgreSQL snapshot ready while semantic queries report that its RDF store is
not available.

PostgreSQL is the publication coordinator because there is no transaction that
atomically commits across PostgreSQL and Oxigraph. Build and validate Oxigraph
first; then commit the active pointer in PostgreSQL. Query requests pin the
`dataset_id` read from that pointer and use only the matching store version.
Never combine the newest PostgreSQL snapshot with an older Oxigraph store.

## Incremental updates

The current OSM loader uses full PBF snapshots, so an outbox is not needed for
this import. If the repository later applies OSM replication diffs directly,
store each feed's checkpoint separately and commit the PostgreSQL change and
outbox row in the same transaction:

```text
replication diff
  -> validate and prepare change
  -> PostgreSQL feature update + durable outbox row + feed checkpoint
  -> Oxigraph projection worker
  -> verify applied watermark
```

Each outbox row needs a stable `event_id`, its feed, sequence, snapshot ID,
operation (`upsert` or `delete`), and enough source data to rebuild the feature
subgraph. The worker applies batches idempotently and advances its own
`consumer_id` checkpoint only after Oxigraph has flushed the batch. A retry
after a crash may replay an event, so an upsert replaces that feature's current
subgraph and a delete removes it; neither operation adds duplicate triples.
For a batch that must not be visible partially, write to a new named graph or
candidate store and publish its version only after verification.

Canonical event-log projections keep their existing event sequence and
transactional PostgreSQL checkpoint. That sequence is independent of OSM feed
sequences. A rebuild replays the event log and creates a new Oxigraph snapshot;
it does not edit identity state by reading RDF back into PostgreSQL.

## Query use

`QueryService` routes entity lookup, identity, temporal relations, evidence,
filters, and geometry to PostgreSQL. It routes bounded graph exploration and
SPARQL to Oxigraph. Results crossing the two paths carry the pinned
`dataset_id` and join by exact `feature_iri` or an explicit canonical identity
link. Names and locations are not cross-store join keys.

When Oxigraph is absent or behind, operational PostgreSQL queries can continue
against their active snapshot. Semantic query responses must report the missing
or stale snapshot clearly; they must not silently use a different version.

## Current capacity and implementation gap

The current import has 931,849,204 OSM primitives in PostgreSQL. A stratified
10,700-feature RDF sample projects to about 70.4 GB of compressed N-Quads. A
112,700-quad Oxigraph sample projects to about 1.60 TiB after optimization,
above the approximately 796 GiB free when measured. The full Oxigraph copy is
therefore deferred for this machine; PostgreSQL remains the full operational
store and the compressed RDF artifact remains the rebuild input.

The no-downtime publication flow above is a target design, not current
behavior. The importer keeps one `osm` dataset; `--replace-existing` drops the
existing `osm` and `osm_middle` schemas before rebuilding them. A failed
replacement therefore cannot roll back to the previous OSM snapshot. The
PostgreSQL snapshot registry and `active_snapshot` pointer have not been
implemented yet. Add staged/versioned feature storage before relying on
automatic replacement or incremental synchronization.

`tools/load_osm_oxigraph.py` already builds a temporary content-addressed store,
checks the quad count, and publishes it under a content-addressed name. It does
not yet reopen the store read-only after loading. `foundry/oxigraph_snapshot.py`
already fingerprints its event-log input, reopens its store read-only, and
publishes a `CURRENT` pointer after validation. The missing piece is
coordination: a shared snapshot registry, version-aware PostgreSQL feature
rows, and a query-service check that both adapters use the same active
`dataset_id`.

## Acceptance checks

- PostgreSQL, RDF, and Oxigraph manifests name the same source hash,
  `dataset_id`, profile, and ontology versions.
- Full snapshot object and geometry counts match the source PBF; exported
  feature and quad counts match their manifests.
- Reopening the Oxigraph store preserves its count and required query results.
- A failed build leaves the previous active snapshot usable in both query paths.
- A restart or retry reuses or rebuilds the same immutable snapshot without
  changing canonical identities or duplicating RDF statements.
- Query responses disclose their snapshot ID and refuse cross-version joins.
