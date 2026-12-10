# CLI reference

Toàn bộ lệnh CLI của repo. Chạy từ root repo với `.venv/` đã setup (`make setup`).

## Ontology management — `tools/manage_ontology.py`

| Lệnh | Chức năng |
|------|-----------|
| `stats` | Đếm classes/object-props/data-props theo module |
| `diff OLD NEW` | Semantic diff giữa 2 file .ttl, phân loại severity |
| `check-versions` | Enforce SemVer nhất quán với release registry (chạy trong `make check`) |
| `release MODULE [--migration TEXT] [--dry-run]` | Ghi release; MAJOR bắt buộc `--migration` |
| `blast-radius TERM` | Đếm consumers theo 3 lớp: modules/queries/applications |
| `stability` | `Stability(m) = 1 − N_breaking/N_releases` theo module |
| `migrate MODULE` | Sinh SPARQL Update migration cho thay đổi breaking |
| `align add SOURCE TARGET --source-type TYPE --target-type TYPE [--mode {reference,export}] [--relation REL] [--predicate IRI] [--evidence IRI] [--verified-identity] [--note TEXT]` | Ghi alignment đã được kiểm tra kiểu; mapping RDF cần predicate và evidence |
| `align list` / `align check` | Liệt kê hoặc validate alignment registry |
| `report` | Sinh markdown registry report vào `build/` |
| `new-module NAME --layer middle\|domain` | Scaffold module mới với header chuẩn |

## Validation & invariants

| Lệnh | Chức năng |
|------|-----------|
| `.venv/bin/python tools/validate.py --shapes FILE --data FILE` | SHACL validation, exit ≠ 0 nếu vi phạm |
| `.venv/bin/python tools/check_dependency_dag.py` | Check DAG import core ← middle ← domain |
| `make profile-check` | Validate Vietnam profile mappings and affiliation fixture against shared ontology terms |

## Benchmark & SLO

| Lệnh | Chức năng |
|------|-----------|
| `.venv/bin/python tools/benchmark.py [--scale N] [--observations N] [--runs N]` | Synthetic benchmark → `build/benchmark-report.json` |
| `.venv/bin/python tools/check_slo.py` | SLO regression gate (1.2× baseline + SLO tuyệt đối) |
| `.venv/bin/python tools/check_slo.py --generate-baseline` | Cập nhật `benchmarks/baseline.json` |
| `.venv/bin/python tools/benchmark_e2e.py [--entities N] [--iterations N]` | E2E benchmark theo stage (ingest qua SHACL → lake → projector → lake query) → `build/benchmark-e2e-report.json` |
| `.venv/bin/python tools/benchmark_e2e.py --check` | Gate E2E: floor tuyệt đối theo stage + floor tỷ lệ 1/1.5 so với baseline (`benchmarks/baseline-e2e.json`) |
| `.venv/bin/python tools/benchmark_e2e.py --generate-baseline` | Cập nhật baseline e2e (cùng `--entities` với gate) |
| `.venv/bin/python tools/evaluate_entity_resolution.py --dataset DATASET [--data-directory PATH] [--output PATH] [--csv-output PATH]` | Chạy ER hoặc graph-alignment benchmark theo manifest; OpenEA dùng `--alignment-max-posting-size` và `--alignment-max-candidates`, fail-closed khi archive/checksum thiếu |
| `make vehicle-reference-postgres-benchmark [REFERENCE_POSTGRES_BENCHMARK_ARGS="--scales 10000 100000"]` | Đo exact lookup của PostgreSQL vehicle-reference adapter trên dữ liệu synthetic trong schema tạm; xóa schema sau khi chạy và ghi JSON report |
| `make vehicle-reference-enrichment-benchmark [REFERENCE_ENRICHMENT_BENCHMARK_ARGS="--runs 101"]` | Đo enrichment PostgreSQL read-only trên một record Open Waters archive, event log tạm; ghi snapshot và archive hashes cùng JSON report |
| `make vehicle-reference-gold-eval [REFERENCE_GOLD_EVAL_ARGS="--snapshot-id ID"]` | Đối chiếu mã AIS trong event log cấu hình với gold set ITU Table 51 độc lập với parser; ghi metric exact mapping và provenance, không đo độ đúng loại tàu thực tế |

## Data plane

| Lệnh | Chức năng |
|------|-----------|
| `.venv/bin/python tools/seed_console_data.py [--force]` | Seed event log demo qua ingestion pipeline thật |
| `.venv/bin/python tools/ingest_wikidata.py [--class QID] [--limit N] [--timeout S] [--from-lane] [--log PATH] [--lake PATH] [--no-lake]` | Nạp entity từ Wikidata: mặc định fetch SPARQL trực tiếp hoặc đọc snapshot Parquet với `--from-lane`. Không có PostgreSQL thì registry dựng từ log; có PostgreSQL thì projector phải theo kịp log trước khi ingest. Stable source-record key và external ID giúp dedupe khi chạy lại |
| `.venv/bin/python tools/ingest_osint_sample.py [--run-id ID] [--root PATH] [--qids QID,...] [--lei LEI] [--wiki-title TITLE]` | Chạy mẫu bounded Wikidata → GLEIF crosswalk → tài liệu Wikipedia. Raw archive, checkpoints và event log được cô lập dưới crawl root ngoài repo; xem [OSINT source adapters](osint-ingestion.md) |
| `.venv/bin/python tools/ingest_osint_region.py [--source all\|opensky\|adsb-lol\|adsb-fi\|gdelt\|aisstream\|openstreetmap\|usgs-earthquakes\|nasa-firms\|global-fishing-watch\|gdacs] [--run-id ID] [--event-log PATH] [--duration-seconds N] [--max-records N]` | Thu thập mười nguồn theo vùng quanh Việt Nam/Biển Đông; run artifacts tách riêng, còn assertion và document ghi vào production event log chung. Chi tiết ở [Vietnam-SCS OSINT ingestion](../osint-vietnam-scs.md) |
| `.venv/bin/python tools/consolidate_osint_runs.py [--root PATH] [--event-log PATH] [--dry-run]` | Replay các crawl log cũ vào canonical production log, khử trùng document/source record và phục hồi aircraft observations từ raw snapshots. |
| `.venv/bin/python tools/ingest_openwaters_vessels.py [--input-root PATH] [--log PATH] [--dry-run] [--no-lake]` | Nạp snapshot Open Waters AIS đã archive thành location assertions; bảo toàn tên/cờ theo thời điểm và không merge bằng MMSI qua nguồn khác. |
| `.venv/bin/python tools/ingest_tracking_feed.py --feed feed.jsonl [--log PATH] [--lake PATH]` | Nạp feed AIS JSONL vào tracking vertical: platform resolve theo MMSI, sensor theo serial, observation/track qua domain SHACL |
| `.venv/bin/python tools/build_reference_lane.py --class QID [--page-size N] [--max-records N] [--timeout S] [--root PATH]` | Fetch Wikidata (cursor paging theo QID) → snapshot typed Parquet versioned, có source key, source version, license và manifest |
| `make global-equipment-ingest GLOBAL_EQUIPMENT_ARGS='--source ...'` | Archive and normalize FAA, OpenDroneList, NHTSA vPIC, Smithsonian, Europeana, ICST-COM, EMSA CISE, or DBpedia payloads; linked-data sources require a bounded local payload or explicit URL/query, and all records retain source-level provenance |
| `make global-equipment-documents GLOBAL_EQUIPMENT_DOCUMENT_ARGS='--source wikipedia-dump|sipri-arms-transfers|unroca --path ...'` | Archive bounded Wikipedia XML or authorized SIPRI/UNROCA JSON/CSV manifests as document evidence; optionally register `DocumentRegistered` events in an explicitly supplied log, never canonical equipment identity |
| `.venv/bin/python tools/build_maritime_reference.py [--source ais\|wikidata\|all] [--page-size N] [--max-records N] [--timeout S] [--retries N] [--backoff-seconds S] [--root PATH] [--ais-source-path DOCX] [--from-raw] [--allow-partial-raw]` | Build AIS classification concepts and bounded Wikidata ship-type/design-class references; raw source responses are archived for offline replay |
| `.venv/bin/python tools/build_aviation_reference.py [--source wikidata\|icao\|icao-mirror\|all] [--page-size N] [--max-records N] [--timeout S] [--retries N] [--backoff-seconds S] [--root PATH] [--from-raw] [--allow-partial-raw] [--icao-file PATH --icao-source-version VERSION] [--icao-from-raw] [--mirror-from-raw]` | Build Wikidata aircraft families/models, import an authorized ICAO DOC 8643 export, or fetch a pinned public GitHub mirror as a separate provisional source with `NOASSERTION` license metadata; archives raw bytes and keeps designators as concepts |
| `make faa-reference FAA_REFERENCE_ARGS='--path ZIP_OR_TXT [--max-models N]'` | Read only FAA `ACFTREF.txt`, archive those exact bytes, and build a bounded, source-versioned model/manufacturer snapshot; `--from-raw` replays the archived table |
| `.venv/bin/python tools/build_reference_crosswalks.py [--root PATH] [--source-id ID] [--source-snapshot ID] [--target-id ID] [--target-snapshot ID] [--scheme-id IRI] [--target-kind vehicle-model\|concept] [--target-scheme-id IRI]` | Build candidate-only model or classification-concept crosswalks; replaces only the selected source/target pair and preserves other review queues |
| `make vehicle-reference-specs [REFERENCE_SPEC_ARGS='--max-models N']` | Fetch a bounded set of Wikidata vehicle-model quantities through the Action API or replay the latest archived response; preserves raw values, units, statement IDs and qualifiers |
| `.venv/bin/python tools/project_vehicle_reference.py [--root PATH] [--source-id ID ...] [--database-url DSN]` | Promote latest normalized reference snapshots atomically into the indexed PostgreSQL read model; uses `FOUNDRY_DATABASE_URL` by default |
| `.venv/bin/python tools/measure_wikidata.py [--counts QID,...] [--batches QID:LIMIT,...] [--delay S] [--out PATH]` | Đo số lượng / kích thước batch Wikidata; cần network tới Wikidata |
| `.venv/bin/python tools/merge_entities.py --survivor ID --duplicate ID --evidence-id EVIDENCE_ID --evidence-source SOURCE --evidence-basis BASIS --recorded-by ACTOR [--reason TEXT] [--log PATH] [--lake PATH]` | Ghi correction `EntityMerged` cho hai canonical entity đã xác minh bằng same-entity evidence. PostgreSQL projector phải theo kịp log trước khi chạy. Exit 1 nếu merge bị từ chối |
| `.venv/bin/python tools/split_entity.py --survivor ID --duplicate ID [--reason TEXT]` | Undo một merge đã ghi: restore set đọc từ `EntityMerged`; append `EntitySplit` |
| `.venv/bin/python tools/backfill_external_ids.py [--log PATH] [--no-lake]` | Khôi phục QID binding của log cũ (quy ước `source_id: wikidata:QID`) thành `ExternalIdBound` events; idempotent |
| `.venv/bin/python tools/import_events.py --src PATH --dst PATH [--skip N] [--dry-run]` | Copy events giữa hai log, re-stamp sequence theo log nhận (event_id giữ nguyên) |
| `.venv/bin/python tools/export_rdf.py --event-log PATH --profile {canonical-v1,interop-v1} --output PATH [--geometry CSV] [--context-index PATH]` | Stream offline event log thành TriG với SQLite reference index; xem [RDF export profiles](rdf-export.md) |
| `make osm-import [OSM_IMPORT_ARGS="--snapshot-date YYMMDD"]` | Tải extract Geofabrik China, Taiwan, và South-East Asia; xác minh checksum; nhập toàn bộ primitive vào PostgreSQL/PostGIS tablespace dưới data root |
| `make osm-dedup OSM_MANIFEST=PATH [OSM_DEDUP_ARGS="--apply --workers N"]` | Tính hoặc áp dụng canonical geo-entity links cho các OSM feature có tên; giữ nguyên source primitives, ghi candidate evidence và score batches trên các CPU workers |
| `make osm-rdf-export OSM_MANIFEST=PATH` | Stream PostGIS projection thành RDF N-Quads nén |
| `make osm-oxigraph-load OSM_MANIFEST=PATH` | Nạp RDF đầy đủ vào Oxigraph persistent store dưới data root; xác minh số quad |
| `make oxigraph-test` | Kiểm tra atomic publication, read-only reopen và full rebuild trong môi trường riêng |
| `make oxigraph-eval` | So sánh 51 CQ; đo query engine Oxigraph/TDB2 và HTTP service Fuseki thành hai nhóm riêng ở 10K, 100K entity; xem [Oxigraph snapshot evaluation](oxigraph-evaluation.md) |
| `make oxigraph-cq JENA_HOME=...` | Chạy 51 CQ trên RDFLib, Oxigraph và Jena ARQ bằng Jena cài sẵn và dependency đã cache |
| `make query-adapter-eval QUERY_ADAPTER_ARGS="--event-log PATH --snapshot-root PATH"` | So sánh kết quả operational lookup, as-of relationship và provenance giữa PostgreSQL `QueryService` và Oxigraph trên cùng workload; xem [OSINT query contract](https://github.com/damminhtien/ontology-research/blob/main/requirements/osint_queries.md) |
| `make rdf-export-eval` | Đo bounded-memory TriG export ở 1M và 10M events; xem [RDF export profiles](rdf-export.md) |
| `make splink-fetch` | Tải hai file FEBRL4 theo revision và SHA-256 đã pin vào `build/` |
| `make splink-test` | Chạy test đánh giá resolver/Splink trong môi trường Splink 5 riêng |
| `make splink-eval` | Đánh giá production và controlled name-only resolver/Splink trên synthetic + FEBRL4; xem [Splink evaluation](splink-evaluation.md) |

## Visualization & Console

| Lệnh | Chức năng |
|------|-----------|
| `make visualize-ontology` | Sinh `build/ontology.html` (D3) + `ontology.mmd` (Mermaid) |
| `make console` | Console UI tại <http://127.0.0.1:8787> |
| `make benchmark` | Benchmark mặc định (scale 1000 × 3 observations) |

## Documentation site

| Lệnh | Chức năng |
|------|-----------|
| `make docs-setup` | Cài mkdocs-material vào `.venv` |
| `make docs-serve` | Live-reload tại <http://127.0.0.1:8000> |
| `make docs-build` | Build strict vào `site/` (CI chạy bước này) |

## Make targets tổng hợp

| Target | Bao gồm |
|--------|---------|
| `make setup` | Tạo `.venv` + cài `requirements.txt` |
| `make ci-check` | `lint` + ontology design + quality + versions + alignment + SHACL validation + DAG + tests; gate nhanh dùng trong GitHub CI |
| `make check` | `make ci-check` + SLO và benchmark timing; gate đầy đủ để chạy local |
| `make conformance` | OWL 2 DL và consistency của ontology closure (TBox) với ROBOT/HermiT; Jena/pySHACL trên canonical và interop fixtures tốt/xấu; 51 CQ và W3C RDFC-1.0. Chạy độc lập với `make check` |
| `make fmt` | `ruff check --fix` + `ruff format` |
