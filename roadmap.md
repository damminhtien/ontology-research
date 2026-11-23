# Lộ trình Semantic Foundry

> Truy vấn vận hành dùng read model có index. Truy vấn ngữ nghĩa dùng ontology
> và SPARQL.

Tài liệu này ghi trạng thái đã triển khai và thứ tự công việc còn lại. Kiến trúc
hiện tại được mô tả trong `docs/architecture.md`.

---

## 1. Snapshot ngày 2026-11-16

Snapshot code dựa trên commit `af6a7fb`. `make check` chạy local với PostgreSQL
test database đã cấu hình: 564 passed, 10 skipped. GitHub Actions cũng đã hoàn
thành bốn check `check`, `ontology-conformance`, `build` và `deploy` cho commit
này.

| Thành phần | Trạng thái | Bằng chứng trong repo |
|---|---|---|
| Event log | ✅ | `foundry/events.py` — JSONL phân đoạn, lock, fsync, tail recovery, sequence metadata bền vững, idempotency theo batch và upcaster; schema v6 nhận 13 event type |
| Identity registry | ✅ | `foundry/identity.py`, `foundry/postgres.py` — tách source-record identity khỏi canonical identity; hỗ trợ evidence tường minh, cannot-link và store in-memory/PostgreSQL |
| Ingestion | ✅ | `foundry/ingestion.py` — kiểm tra SHACL cho reference, tracking, document và correction lanes |
| Read model | ✅ | `foundry/projector.py`, `foundry/postgres_readmodel.py` — replay streaming, checkpoint giao dịch, idempotency theo event và projection PostgreSQL có index |
| Lake | ✅ | `foundry/lake.py` — Parquet+zstd, truy vấn theo manifest, khử trùng lặp theo event ID và compaction |
| Assertion | ✅ | `foundry/assertions.py` — valid-time nửa mở, recorded time, lineage source record, evidence span, supersession và retraction |
| Extraction | ✅ | `foundry/extraction.py` — `PatternExtractor` xác định và `LlmExtractor` có thể thay thế; candidate không tự mint entity |
| Reference lane | ✅ | `foundry/reference.py` và `wd.iter_entities` — phân trang theo QID, snapshot có version |
| Tracking | ✅ | `foundry/tracking.py` — sensor, observation event, `ObservationResult` riêng cho vị trí và measurement có kiểu, track; domain SHACL validation |
| Query service | ✅ | `foundry/query_service.py` — truy vấn PostgreSQL cho lookup, thời gian, quan hệ và provenance; có phân trang, timeout và traversal giới hạn |
| Adapter truy vấn ngữ nghĩa | ✅, đường đánh giá | 41 CQ dùng cùng expected results trên RDFLib, Oxigraph và Jena |
| Console | ✅ | `foundry/console/` — FastAPI + SPA; provenance read có scope, write cần token và được audit trong event log |
| Governance | ✅ | `tools/manage_ontology.py` — SemVer registry, semantic diff, blast radius và preflight ảnh hưởng tới data/API/index |
| Competency queries | ✅ | 41 case bắt buộc với dataset và expected rows cố định, bao gồm temporal, provenance, contradiction, correction, identity và tracking |
| Benchmark | ✅ | Có baseline micro/E2E in-memory; `make query-adapter-eval` so sánh kết quả của PostgreSQL và Oxigraph trên cùng workload. Thời gian của hai adapter không phải phép đo engine tương đương |
| Ontology | ✅ | 7 module, 31 lớp và 78 thuộc tính; xem `docs/guides/ontology-status.md` |

Core giữ vocabulary dùng chung giữa các domain. Term đặc thù nằm trong module có
version. Migration MAJOR cần preflight với nguồn dữ liệu authoritative và các
consumer downstream.

**Snapshot production lịch sử (2026-09-02)**: 24.217 canonical entity từ
Wikidata (nhãn Việt–Anh) và 47.628 event trong production log. Log không nằm
trong repo; cần đo lại trước khi dùng các số này làm trạng thái hiện tại.

**Accepted event types (13)**: `EntityCreated`, `EntityMerged`, `EntitySplit`,
`ExternalIdBound`, `SourceRecordMatched`, `EntityCannotLinkAsserted`,
`ResolutionReviewQueued`, `DocumentRegistered`, `AssertionMade`,
`AssertionSuperseded`, `SensorRegistered`, `ObservationRecorded` và
`TrackObserved`.

`LocationObserved` chỉ còn là dạng event lịch sử được upcast v3→v4 thành
`AssertionMade(predicate_iri=core:locatedAt)`; producer mới không phát type này.
`ObservationRecorded` tạo observation event và `tracking:ObservationResult`
riêng biệt để lưu vị trí đo được cùng measurement có kiểu dữ liệu.

`AffiliationAssessed` đã bị loại khỏi contract; affiliation mới dùng
`AssertionMade` với predicate phù hợp (xem `CHANGELOG-DATA.md`).

Mười ADR nằm trong `docs/adr/`. Bảng triển khai theo commit ở
`docs/architecture.md` §6.

---

## 2. Phase đã hoàn thành

| Phase | Phạm vi đã ship |
|-------|-----------------|
| **0** — Engineering contract | requirements, scale targets, SLO baseline, CQ harness |
| **1** — Semantic kernel | `core.ttl` (19 lớp / 34 thuộc tính), SHACL và CI; CQ contract có 41 case chạy được |
| **2** — Production ingestion | Event schema v6, identity precision-first, predicate compatibility, SHACL gate, bốn data lane và document extraction; LLM chỉ tạo đề xuất |
| **3** — Read model (CQRS) | Projector có checkpoint và idempotency theo event, Console, benchmark latency và SLO gate |
| **4** — Domain vertical | Location, organization, sensor và tracking modules; domain SHACL và ingestion mapping |
| **5** | SemVer registry, blast radius, stability, migration/alignment; merge/split/review/backfill/import; Document/Assertion; reference lane; streaming projector; identity store boundary; Console write có token và audit |
| **6, nền tảng** | Provenance access, PostgreSQL identity/read model, bounded `QueryService` và hợp đồng đánh giá query adapter |
| **7 — Vietnam profile và semantic query** | `profiles/vietnam/profile.json` tái sử dụng lớp/quan hệ chung; affiliation SHACL phân biệt membership, role và participation; Console chạy ba CQ đã đăng ký qua Qwen trên Ollama local, có phrase fallback. Kiểm tra bằng `make profile-check` và query API tests. |

Kiến trúc nền B1–B8 theo `docs/architecture.md` §4: log transport bền vững
(§4.1), projector sequence-ordered (§4.3), lake manifest-authoritative (§4.4),
review queue bền vững và un-merge (§4.5), IdentityStore boundary, reference
lane (§4.6), unresolved identity SHACL (§4.7) và benchmark E2E (§4.8) đều đã
triển khai. Bảng commit mapping ở `docs/architecture.md` §6.

---

## 3. Backlog có thứ tự

### 3.1 Nền tảng query vận hành đã hoàn thành

Identity và read model nay có adapter PostgreSQL; projector lưu checkpoint cùng
projection writes trong transaction. `QueryService` cung cấp operational query
với pagination, timeout và giới hạn traversal. 41 CQ vẫn là hợp đồng cho đường
SPARQL; so sánh PostgreSQL với Oxigraph kiểm tra kết quả trên cùng workload,
còn số đo latency không được xem là engine-only comparison.

### 3.2 Phase 6 — Scale và federation

| # | Việc | Ghi chú |
|---|------|---------|
| 1 | **Scale ladder** 10M entity / 100M edge → 100M / 1B | L0 đạt 10,243 events/s; L1 sau COPY ledger đạt 9,557, vẫn dưới gate 10,000. L2 pre-COPY đạt 5,846 và giảm 29.74% giữa hai nửa; chưa đo lại trên code mới. Query/recovery/checkpoint gates đạt ở các run. L3–L4 chưa đo; assertion write vẫn chiếm 45.1% profile prefix. Xem `requirements/scale_targets.md`. |
| 2 | **Federation** theo domain KG và query layer | Nhiều domain KG cùng tuân thủ `core`, `middle` và semantic contracts |
| 3 | **Multi-writer log** | Chưa triển khai; chỉ thiết kế khi benchmark cho thấy single-writer là giới hạn |
| 4 | **Vector candidate generation** | Có thể bổ sung candidate generation; mọi match vẫn cần evidence và review policy hiện hành |

### 3.3 Phase 7 — Vietnam profile và AI

| # | Việc | Ghi chú |
|---|------|---------|
| 1 | `profiles/vietnam/` — VN là **profile**, không phải ontology riêng | Hoàn thành: `profiles/vietnam/profile.json` ánh xạ tới `location:Country`, `location:AdministrativeRegion`, `core:Platform` và các lớp chung. Không thêm lớp Vietnam-specific; Q881 là external reference. |
| 2 | **Membership/affiliation lane** | Hoàn thành: generic `AssertionMade` với `memberOf`, `hasRole` hoặc `participatesIn`; profile SHACL kiểm tra object type và cấm role reclassify agent. |
| 3 | **AI semantic query interface** | Hoàn thành: Console `/api/v1/semantic/query` dùng Qwen qua Ollama local để chọn CQ-018/027/047, bind IRI/dateTime có kiểu và chỉ chạy SELECT trong catalog; phrase map offline làm fallback. |

### 3.4 Giải phóng nợ ontology (review mỗi milestone)

21 reserved terms trong core (participation/role, capability/quality,
mereology, temporal boundary) được giữ tới khi Phase 6/7 chốt thiết kế; xóa term
cần MAJOR release. Chi tiết:
`docs/guides/ontology-status.md` §2.

### 3.5 Kế hoạch triển khai Global Vehicle Reference Knowledge Graph

Đây là kế hoạch đề xuất, chưa phải phạm vi đã triển khai. Hướng thực hiện là
**maritime-first, aviation-second, shared core**: xây kho tri thức tham chiếu
cho loại, dòng, model, biến thể và đặc tính phương tiện, rồi liên kết từng
phương tiện cụ thể từ dữ liệu OSINT. Không cần thu thập mọi tàu và máy bay trên
thế giới trước khi phát hành sản phẩm đầu tiên.

Kế hoạch dựa trên nền tảng đã có trong snapshot §1 ngày 2026-11-16: event
schema v6, PostgreSQL identity/read-model adapters, transaction checkpoint,
`QueryService`, identity policies, SHACL và reference lane. Snapshot đó ghi nhận
564 test passed, 10 skipped. Không xây lại các thành phần nền này; mở rộng
reference lane, ontology, nguồn dữ liệu và truy vấn theo domain phương tiện.

#### Kiến trúc đích

```text
Global reference sources
  Wikidata · AIS classification · ICAO · FAA · registries
                         │
                         ▼
Reference data pipeline: Fetch → Raw snapshot → Normalize → Crosswalk → Validate
                         │
                         ▼
Semantic Foundry shared contracts
  Identity · Assertions · Provenance · Event log · SHACL
             ┌───────────┴───────────┐
             ▼                       ▼
      Global Reference KG       OSINT Entity KG
      type/model/family/         individual vehicle,
      maker/specification       identity/operator/evidence
             └───────────┬───────────┘
                         ▼
Entity intelligence and semantic query API
  classification · enrichment · relation search · evidence
```

Reference KG và OSINT Entity KG dùng chung hợp đồng identity, assertion và
provenance, nhưng có ingestion, versioning và read projection độc lập theo
domain. Dùng chung cơ chế canonical identity không làm cho identity của model
trở thành identity của một tàu hoặc airframe cụ thể.

#### Roadmap tổng thể

| Giai đoạn | Công việc | Deliverable |
|---|---|---|
| 0 | Baseline và scope | Reference KG specification |
| 1 | Thiết kế ontology | Vehicle semantic model và SHACL |
| 2 | Thiết kế reference schema | Versioned source records |
| 3 | Nạp maritime taxonomy | Vessel types và design classes |
| 4 | Nạp aviation taxonomy | Aircraft families và models |
| 5 | Entity/model resolution | Crosswalk và identity linking |
| 6 | Reference KG query engine | Graph và search API |
| 7 | Liên kết dữ liệu OSINT | Entity enrichment |
| 8 | Validation và benchmarking | Quality report và ablation |
| 9 | Scale và production | Versioned update pipeline |

Giai đoạn 0–6 tạo **Reference KG MVP**; giai đoạn 7–9 đưa reference data vào
ứng dụng OSINT và vận hành production.

#### Các bước triển khai

##### Bước 0 — Xác định workload và đóng băng baseline

Tạo `requirements/vehicle_reference_cqs.md` với 10 competency questions (CQ):

| ID | Query cần hỗ trợ |
|---|---|
| VR-01 | Tìm loại phương tiện từ mã AIS hoặc ICAO |
| VR-02 | Liệt kê các model thuộc một aircraft family |
| VR-03 | Tìm manufacturer của một model |
| VR-04 | Truy xuất thông số kỹ thuật kèm nguồn chứng minh |
| VR-05 | Xác định vessel thuộc design class nào |
| VR-06 | Mapping một model giữa hai nguồn |
| VR-07 | Truy vấn lịch sử thay đổi classification |
| VR-08 | Phân biệt model, type và individual vehicle |
| VR-09 | Tìm các model chưa resolve được |
| VR-10 | Liệt kê các nguồn mâu thuẫn về cùng một thông số |

Mỗi CQ phải ghi input, expected results, provenance, SLO và negative cases.
**Hoàn thành khi:** cả 10 CQ có fixture và gold results; cả 41 CQ hiện hữu vẫn
pass sau khi workload mới được tích hợp.

##### Bước 1 — Thiết kế semantic model

Chỉ thêm các khái niệm ổn định, không tạo hàng trăm OWL class theo tên từng loại
phương tiện. Mô hình cần phân biệt:

```text
core:Platform
  └── vehicle:Vehicle
        ├── maritime:Vessel
        └── aviation:Aircraft

vehicle:VehicleModel · vehicle:VehicleFamily · vehicle:DesignClass
vehicle:TechnicalSpecification

skos:Concept
  ├── AIS ship-type concept
  └── aircraft-classification concept
```

`Vessel` và `Aircraft` là OWL classes cho phương tiện vật lý. `VehicleModel`,
`VehicleFamily` và `DesignClass` là reference entities; chúng không tự động là
subclass của phương tiện vật lý. Mã phân loại bên ngoài được biểu diễn bằng SKOS
concept schemes, phù hợp với việc mô hình hóa taxonomy và mappings giữa các
hệ thống ([W3C SKOS Reference](https://www.w3.org/TR/skos-reference/)).

Các quan hệ cần đánh giá gồm `hasModel`, `belongsToFamily`, `hasDesignClass`,
`hasFunctionalType`, `hasSpecification` và `madeBy`, với domain/range và SHACL
được khai báo rõ. Quan hệ `VesselInstance → hasModel → VesselModel` không phải
là quan hệ phân lớp `Vessel ⊑ Vehicle`; không dùng `rdfs:subClassOf` cho cả
hai ý nghĩa.

Files dự kiến: `ontology/middle/vehicle.ttl`,
`ontology/domain/maritime.ttl`, `ontology/domain/aviation.ttl`, SHACL shapes
tương ứng và fixtures. **Hoàn thành khi:** consistency, domain/range, DAG,
versioning và competency queries đều được kiểm tra.

##### Bước 2 — Nâng cấp Reference Data Contract

`foundry/reference.py` hiện có `ReferenceRecord` đủ cho một số entity Wikidata,
nhưng chưa mô tả model, family, type code, thuộc tính kỹ thuật, đơn vị,
qualifiers và provenance. Chuẩn hóa tối thiểu ba record contracts:

| Contract | Nội dung tối thiểu |
|---|---|
| `ReferenceConcept` | `concept_id`, `scheme_id`, `code`, `labels`, `broader_ids`, `source_record_key`, `source_version` |
| `ReferenceEntity` | `source_record_key`, `entity_kind`, `external_ids`, `names`, `relations`, `source_version` |
| `ReferenceAssertion` | `subject`, `predicate`, `object`, `unit`, `valid_time`, `source`, `evidence`, `qualifiers` |

Không gộp dữ liệu thành một JSON blob trong event log; từng loại cần schema
được normalize và validate. Yêu cầu bắt buộc: versioned Parquet snapshots,
stable source record keys, ingestion idempotent, metadata về license ở cấp
source và khả năng replay. Nếu đổi contract `reference_lane`, bump version theo
`VERSION` và ghi migration trong `CHANGELOG-DATA.md`.

**Hoàn thành khi:** ingest lại hai snapshot giống nhau không tạo duplicate
canonical knowledge; trường mới có migration và compatibility coverage.

##### Bước 3 — Xây Maritime Reference KG

Bắt đầu với Wikidata và AIS classification theo thứ tự:

1. Nạp vocabulary loại tàu.
2. Nạp design classes và quan hệ phân cấp.
3. Nạp manufacturer/shipbuilder reference entities khi nguồn có dữ liệu.
4. Nạp thuộc tính kỹ thuật có nguồn đáng tin cậy.
5. Xây crosswalk giữa mã AIS, Wikidata type và design class.

Wikidata có thể làm nguồn khởi đầu cho ship classes và ship types. Với AIS,
lưu code, concept label, phiên bản tiêu chuẩn và source attribution ([ITU-R
M.1371](https://www.itu.int/rec/R-REC-m.1371/en)). Không suy luận rằng `AIS type
80` tương đương tanker subtype hoặc một vessel model cụ thể; code chỉ cung cấp
classification ở mức mà nguồn hỗ trợ.

Files dự kiến: `foundry/reference_sources/wikidata_vehicles.py`,
`foundry/reference_sources/ais_types.py`,
`foundry/reference_mappers/maritime.py` và
`tools/build_maritime_reference.py`. **Hoàn thành khi:** tra cứu được vessel
types và design classes, tách classification khỏi model, và mọi quan hệ có
source attribution.

##### Bước 4 — Xây Aviation Reference KG

Nạp aircraft family, model và manufacturer từ Wikidata trước; bổ sung ICAO
aircraft type designators khi đã xác nhận quyền sử dụng dữ liệu phù hợp. ICAO
cung cấp DOC 8643 qua API Data Service và yêu cầu API key ([ICAO Data Service](https://www.icao.int/api-data-service-0), [DOC 8643](https://www.icao.int/operational-safety/doc-8643-aircraft-type-designators)). FAA registry có thể bổ sung crosswalk và individual aircraft tại Hoa Kỳ; đây không
phải registry toàn cầu ([FAA aircraft database](https://www.faa.gov/licenses_certificates/aircraft_certification/aircraft_registry/releasable_aircraft_download/index.cfm)).

Giữ riêng các khái niệm sau:

- Aircraft family, ví dụ A320 family.
- Aircraft model/variant, ví dụ A320-214.
- Aircraft type designator, mã nhận dạng loại theo quy ước ICAO.
- Aircraft instance, airframe cụ thể có serial/registration theo thời gian.

**Hoàn thành khi:** tra từ type designator hoặc model name trả về model
candidates, family, manufacturer và độ chắc chắn của từng mapping.

##### Bước 5 — Entity và Model Resolution

Dùng `IdentityService` và `SourceRecordMatched` hiện có, bổ sung policies cho
reference entities. Bất biến matching: hai entity cùng label không đồng nghĩa
cùng model. Model code chỉ authoritative trong namespace tương ứng; chuỗi mã
giống nhau từ hai registry khác nhau không tự động tương đương.

Ví dụ: `wikidata:Q…` là external ID; `icao:aircraft-type:…` là designator;
`ais:ship-type:80` là classification concept, không phải vessel identity;
`faa:registration:…` là identifier có thể cần valid-time history. Đánh giá
candidate matching bằng Splink trên domain gold data; chỉ đưa vào production
khi vượt baseline mà vẫn tuân thủ identity safety policy. Ambiguous cases đi
qua review queue, không tự merge model trùng tên.

**Hoàn thành khi:** có crosswalk ít nhất hai nguồn, review queue xử lý
ambiguity và không có false merge do trùng tên.

##### Bước 6 — Xây Reference Query API

Mở rộng `foundry/query_service.py`, không tạo query engine mới. Các endpoint
dự kiến:

```text
GET /api/v1/reference/vehicle-types
GET /api/v1/reference/models/{id}
GET /api/v1/reference/models/{id}/variants
GET /api/v1/reference/models/{id}/specifications
GET /api/v1/reference/identifiers/{scheme}/{code}
GET /api/v1/reference/models/{id}/evidence
GET /api/v1/reference/crosswalks
```

Dùng PostgreSQL read model cho hot lookups; dùng RDF/SPARQL với Oxigraph
snapshot hiện có để kiểm semantic queries và interoperability. Thêm index theo
`scheme + code`, `model_id`, `family_id`, `manufacturer_id` và quan hệ phân cấp
đã materialize.

**Hoàn thành khi:** API trả type/model/specification kèm nguồn mà không cần chạy
SPARQL trên mỗi request.

##### Bước 7 — Liên kết individual vehicles với Reference KG

Chỉ sau khi reference data sẵn sàng mới nạp các tàu/máy bay cụ thể từ registry
hoặc feed. Ví dụ source record vessel gồm IMO, tên, AIS type, design class,
operator và source. Quy trình:

1. Resolve canonical vessel identity.
2. Lưu `AIS type 80` như classification assertion.
3. Chỉ gắn design class/model khi có bằng chứng phù hợp.
4. Ghi relation operator kèm valid-time và nguồn.
5. Khi có nguồn mới, append assertion thay vì ghi đè lịch sử.

Với aircraft, áp dụng tương tự cho registration, serial number,
manufacturer/model và ICAO24; không coi các identifier này là bất biến theo
thời gian.

**Hoàn thành khi:** Entity 360° truy vấn được individual vehicle, loại/model
tham chiếu, lịch sử operator/owner và evidence.

##### Bước 8 — Đánh giá giá trị của Reference KG

So sánh ba cấu hình trên cùng gold set:

| Cấu hình | Nội dung |
|---|---|
| Baseline A | Raw source records và exact ID lookup |
| Baseline B | A + entity resolution |
| Proposed C | B + Reference KG và ontology constraints |

Đo precision/recall, classification accuracy, crosswalk coverage, evidence
completeness, contradictions detected, unresolved rate và p95 latency. Các mục
tiêu dưới đây là **design targets ban đầu**, không phải kết quả hiện có:

| Metric | Mục tiêu ban đầu |
|---|---|
| Reference crosswalk precision | ≥ 99% trên gold set |
| Type classification accuracy | ≥ 98% |
| Provenance coverage | 100% assertions reference được chấp nhận |
| Idempotent re-ingest | 0 duplicate logical records |
| Exact reference lookup p95 | < 100 ms với 100K reference records |
| Legacy competency queries | 41/41 pass |

Khi thiếu bằng chứng, `unknown` là kết quả hợp lệ; không ép coverage lên 100%
bằng suy đoán.

##### Bước 9 — Scale và cập nhật tự động

Sau khi chứng minh semantic correctness:

- Thêm incremental refresh theo source version.
- Tạo snapshot diff gồm assertion added, removed và changed.
- Chạy SHACL, semantic consistency và CQ regression trước publication.
- Atomic promotion của reference snapshot và rebuildable read projection.
- Benchmark từ 10K lên 100K rồi 1M reference records; chỉ tăng tiếp khi có nhu cầu.
- Theo dõi source freshness, ingest failures, crosswalk drift và ontology change impact.

Chưa cần Kafka hoặc distributed graph cluster ở giai đoạn này.

---

## 4. KPI cấp architecture

| # | KPI | Mục tiêu | Hiện tại |
|---|-----|----------|----------|
| 1 | Entity resolution error rate (false merge) | ≈ 0 | Chưa có phép đo production; adversarial tests kiểm tra không tự gộp chỉ theo tên |
| 2 | unresolved rate (nguồn có external ID) | < 1% | Snapshot lịch sử xấp xỉ 0%; cần đo lại trên log hiện hành |
| 3 | Query p95 (Q1 / Q-current / Q4) | 50 / 100 / 500 ms | Gate local đạt trên workload và môi trường đã cấu hình |
| 4 | Projection lag | < 5 s | Gate local đạt trên workload và môi trường đã cấu hình |
| 5 | Ingest E2E throughput | ≥ 20 event/s | Baseline đã commit: 85.8 event/s ở 60 entity (`benchmarks/baseline-e2e.json`) |
| 6 | Semantic stability | core > 0.99, domain > 0.95 | Ngày 2026-11-16: core 0.3333, assertion 0.6667 và identity 0.5 dưới ngưỡng; bốn module còn lại đạt 1.0 |

## 5. Rủi ro chính

| Rủi ro | Giảm thiểu |
|--------|-----------|
| LLM extraction false positive | Model score không phải xác suất fact đúng; candidate có provenance và đi qua validation/review |
| Under-merge tích luỹ (2 QID = 1 thực thể) | chấp nhận theo ADR-0006; repair bằng merge CLI + audit trail |
| Log single-writer giới hạn throughput | đo throughput trước khi thiết kế multi-writer; hiện chưa có multi-writer |
| Read model lỗi hoặc stale | rebuild PostgreSQL projection từ event log rồi kiểm tra checkpoint |
| Reserved terms thành dead weight | review mỗi Phase 6/7 milestone; xoá chỉ qua MAJOR release |

## 6. Quy ước cập nhật tài liệu này

- Snapshot §1 đồng bộ **mỗi milestone**: chạy `make check`; ghi test count theo
  ngày xác minh và events/entities kèm ngày, nguồn dữ liệu.
- Hoàn thành việc nào → chuyển sang §2 với một dòng bằng chứng (commit/file).
- Việc mới phát sinh → §3 theo đúng phase; **không** thêm status patchwork
  rải rác (nguyên nhân roadmap cũ rối).
- Đối tác tài liệu: `docs/architecture.md` (kiến trúc + redesign),
  `docs/guides/ontology-status.md` (đánh giá ontology),
  `docs/CHANGELOG.md` (release ontology tự sinh).
