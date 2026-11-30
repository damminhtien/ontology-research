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
| 1 | **Scale ladder** 10M entity / 100M edge → 100M / 1B | L1 retest ngày 2026-11-26 đạt 15,101 events/s (72.85 s cho 1.1M event), vượt gate 10,000; half-rate drift −2.41%, checkpoint nhất quán sau tail append. L2 post-COPY, L3–L4 chưa đo; kết quả L2 pre-COPY vẫn lịch sử, assertion write chiếm 45.1% trong profile prefix. Xem `requirements/scale_targets.md`. |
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

Đây là lộ trình triển khai theo hướng **maritime-first, aviation-second,
shared core**: xây kho tri thức tham chiếu
cho loại, dòng, model, biến thể và đặc tính phương tiện, rồi liên kết từng
phương tiện cụ thể từ dữ liệu OSINT. Không cần thu thập mọi tàu và máy bay trên
thế giới trước khi phát hành sản phẩm đầu tiên.

Kế hoạch tái sử dụng event schema v6, PostgreSQL identity/read-model adapters,
transaction checkpoint, `QueryService`, identity policies, SHACL và reference
lane trong snapshot lịch sử ở §1. Commit `722e666` đã bổ sung lịch sử danh tính
tàu từ AIS và tra cứu registry theo yêu cầu cho tàu và máy bay. Bước 7 sẽ nối
các entity đó với Reference KG bằng assertion có bằng chứng.

**Trạng thái ngày 2026-11-28:** Giai đoạn 0–6 đã triển khai Reference KG MVP
trên local stack. Còn mở: Entity 360 production, gold set độc lập, benchmark
production và lần chạy weekly refresh đầu tiên; LaunchAgent đã được nạp lịch
thứ Hai 03:15 giờ địa phương. Default reference root hiện có năm nguồn: ITU
(109 concepts), Wikidata (2.339 records), FAA
(5.122 records), DOC 8643 mirror (2.614 concepts, 23.200 assertions) và
resolution (103.635 assertions). Tổng 137.019 records đã được promote vào
PostgreSQL `ontology_research`; projection pending = 0, stale/dangling crosswalk
= 0 và status CLI exit 0. Preflight vượt 51 CQs, SHACL và dependency DAG. Năm
route smoke test trả HTTP 200; candidate page p95 là 3,596 ms trên 14.805
candidates (10 warm-up, 51 đo). Đây là phép đo local, một client trong tiến
trình, không phải TCP hay tải đồng thời. Dump reference trước crosswalk refresh
đã restore thử thành công và counts khớp baseline.

Wikidata có 18 quantity statements thuộc 6 aircraft models và 3 quantity
statements cho ship design class Q1061474; các claim giữ unit, statement
locator và qualifiers. FAA `ACFTREF.txt` kiểm tra toàn bộ bảng 94.239 mã, còn
snapshot giữ mẫu ổn định 500 model, 559 manufacturer codes và 30 code concepts.
Crosswalk snapshot hiện có 101 AIS, 1.957 FAA và 12.747 mirror-to-Wikidata
candidates (14.805 tổng); tất cả vẫn chờ review và chưa có accepted mapping.
Mirror được pin tại commit
`eedae034d2bc17f51da68d62faffe08cfc428329`; payload ghi lần fetch upstream
2026-11-13. Đây là source bên thứ ba, không phải export do ICAO phát hành;
license metadata được giữ là `NOASSERTION` theo yêu cầu tiếp tục triển khai.

Bước 7 có API lịch sử owner/operator có phân trang, nhưng chưa xác minh trên
feed OSINT production. Bước 8 có pilot A/B/C trên fixture và benchmark
PostgreSQL adapter synthetic 10K/100K; gold set độc lập và phép đo production
traffic chưa có. Bước 9 có refresh, diff, preflight và status tooling; refresh
vẫn chạy thủ công. Hai builder mới nhất đều thành công; status xác nhận mọi
projection và crosswalk current, exit code 0. Append-only log vẫn giữ hai lỗi
và hai lần interruption trước đó.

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

| Giai đoạn | Công việc | Deliverable | Trạng thái |
|---|---|---|---|
| 0 | Baseline và scope | Đặc tả workload, fixture offline và 51 CQ trong bộ kiểm tra chung | Hoàn tất |
| 1 | Thiết kế ontology | Vehicle semantic model và SHACL | Hoàn tất |
| 2 | Thiết kế reference schema | Versioned source records | Hoàn tất |
| 3 | Nạp maritime taxonomy | AIS concepts và Wikidata ship types/design classes | 109 AIS concepts, 500 ship-type concepts, 500 design classes và 101 AIS-to-Wikidata ship-type review candidates |
| 4 | Nạp aviation taxonomy | Wikidata aircraft families/models, FAA make/model/series và ICAO designators | 500 Wikidata families/models; FAA snapshot có 500 model mẫu, 559 manufacturer codes, 30 code concepts; DOC 8643 mirror có 2.614 concepts và 23.200 assertions trong default root và PostgreSQL projection; direct official API vẫn cần API key |
| 5 | Entity/model resolution | Candidate crosswalk và review queue | 101 AIS-to-Wikidata, 1.957 FAA-to-Wikidata và 12.747 mirror-to-Wikidata candidates đang chờ review; chưa có accepted mapping |
| 6 | Reference KG query engine | QueryService, PostgreSQL projection và API | Năm nguồn, 137.019 records đã project; 14.805 candidates; năm route probes trả 200; candidate page p95 3,596 ms trên TestClient |
| 7 | Liên kết dữ liệu OSINT | Entity enrichment | API và fixture hỗ trợ lịch sử operator/owner, classification và model kèm provenance; archive replay đã qua; production log chưa có vehicle assertions nên tích hợp Entity 360 production còn chờ |
| 8 | Validation và benchmarking | Quality report và ablation | Pilot A/B/C, 51 CQ, synthetic PostgreSQL 100K, archive-backed TestClient và loopback TCP với 10 clients đã đo; gold độc lập và traffic production còn chờ |
| 9 | Scale và production | Versioned update pipeline | Snapshot diff, preflight, PostgreSQL promotion và status tooling đã có; weekly LaunchAgent đã nạp, lần chạy đầu và benchmark production/API còn chờ |

Giai đoạn 0–6 tạo **Reference KG MVP**. Sau khi bộ CQ ở Bước 0 ổn định,
chốt ontology và contract trước khi nạp dữ liệu. Chạy kiểm tra semantic và
provenance sau từng nguồn. Khi maritime qua các kiểm tra này, dùng lại cùng
contract cho aviation. Giữ bộ gold của Bước 0 làm regression gate khi đưa API
ra ở Bước 6. Giai đoạn 7–9 nối entity OSINT, đo hiệu quả trên tập đánh giá
riêng và đưa pipeline vào vận hành production.

#### Các bước triển khai

##### Bước 0 — Xác định workload và đóng băng baseline

Tạo `requirements/vehicle_reference_cqs.md` với 10 competency questions (CQ):

| ID | Query và nhóm | Kết quả cần khóa trong gold data |
|---|---|---|
| VR-01 | Tra mã theo scheme (Q1) | Mã AIS trả concept phân loại. Mã aircraft type designator trả candidate kèm nguồn OpenFlights. Sai scheme hoặc thiếu mã trả `unknown`. |
| VR-02 | Liệt kê model của aircraft family (Q2) | Chỉ trả model có liên kết được ghi nhận với family đã hỏi. |
| VR-03 | Tra manufacturer của model (Q2) | Trả manufacturer có assertion trực tiếp. Model thiếu bằng chứng cho kết quả rỗng. |
| VR-04 | Tra thông số có bằng chứng (Q5) | Trả giá trị, đơn vị, nguồn và locator. Loại khỏi kết quả các giá trị thiếu bằng chứng. |
| VR-05 | Tra design class của vessel (Q2) | Trả class khi có quan hệ tường minh. Vessel chỉ có mã AIS cho kết quả rỗng. |
| VR-06 | Tra crosswalk giữa hai nguồn (Q2) | Trả cặp source record, mức tương ứng và căn cứ. Ca trùng nhãn thiếu bằng chứng chỉ là candidate. |
| VR-07 | Đọc lịch sử classification (Q4) | Trả các khoảng hiệu lực `[from, to)` cùng nguồn. Tại `to`, khoảng đang xét đã hết hiệu lực. |
| VR-08 | Phân biệt model, type và individual (Q1) | Ba loại record có ID và vai trò riêng, kể cả khi dùng chung nhãn. |
| VR-09 | Tìm model chưa resolve (Q1) | Trả source record ở trạng thái unresolved. Loại các record đã resolve khỏi kết quả. |
| VR-10 | Tìm nguồn mâu thuẫn về thông số (Q5) | Trả cả hai giá trị và nguồn cho cùng subject, thuộc tính, ngữ cảnh và thời gian giao nhau. Hai giá trị bằng nhau sau đổi đơn vị hoặc thuộc hai khoảng rời nhau không tạo mâu thuẫn. |

Mỗi CQ ghi input, biến và hàng kết quả vàng, nguồn, SLO thiết kế theo nhóm
và ca âm. Dùng snapshot hoặc record nguồn đã ghim để duyệt kết quả vàng trước
khi chạy truy vấn. Khi một spec có nhiều input, gắn ID cho từng ca trong
`VALUES` để xác định ca nào trả kết quả và ca nào trả rỗng. Giai đoạn 0
nghiệm thu tính đúng đắn của câu trả lời. Đo SLO API trên read model ở Bước 6.

**Nguồn fixture offline.** Mỗi mẫu lưu URL, phiên bản hoặc revision, locator
tới record/statement, ngày thu thập và SHA-256 của trích đoạn đã lưu. Giữ
statement reference gốc nếu có. Xuất xứ của record và bằng chứng cho claim
là hai trường riêng.

| Nguồn | Phần mẫu và quyền sử dụng |
|---|---|
| [Wikidata](https://www.wikidata.org/wiki/Wikidata:Licensing) | Trích dữ liệu cấu trúc CC0 theo QID và revision cho model, family, manufacturer, design class và thông số. |
| [ITU-R M.1371-6 (02/2026)](https://www.itu.int/rec/R-REC-M.1371-6-202602-I/en) | Giữ một tập nhỏ các mã AIS và nhãn chuẩn hóa, dẫn chiếu bảng trong đúng phiên bản. Dùng tài liệu tải miễn phí để đối chiếu. Fixture chỉ chứa các mã và mô tả ngắn cần kiểm thử. |
| [OpenFlights `planes.dat`](https://beta.openflights.org/data.php) | Ghim commit và dùng một trích đoạn nhỏ cho mã aircraft type designator. Ghi attribution và [ODbL/DBCL](https://github.com/jpatokal/openflights/blob/master/data/LICENSE) riêng cho trích đoạn. OpenFlights dẫn xuất dữ liệu máy bay từ Wikipedia và lưu ý GFDL có thể áp dụng. Trước khi đưa vào Git, ghi căn cứ phân phối cho các trường được chọn. Mọi mapping từ mẫu này mang nguồn OpenFlights và trạng thái candidate trừ khi có bằng chứng bổ sung. |

Tạo ca biên về lịch sử, unresolved và mâu thuẫn từ dữ liệu nền đã ghim. Gắn
nhãn `synthetic` và nguồn kiểm thử cho các bản ghi thêm hoặc sửa để có thể
phân biệt với assertion có thật. Fixture dùng riêng trong benchmark. Luồng
test chỉ đọc dữ liệu local. Dữ liệu từ API chính thức của ICAO thuộc phạm vi
nguồn production ở Bước 4 sau khi quyền sử dụng được xác nhận.

**Tích hợp bộ CQ.** Đăng ký `VR-01`–`VR-10` là `Required` trong
`requirements/competency_questions.md`. Thêm mỗi CQ một SPARQL query và một
expected-result spec trong cấu trúc benchmark hiện tại. Dùng danh sách ID
`Required` làm nguồn chung để các cổng kiểm tra xác nhận thiếu, trùng, thừa
ID và báo tổng số. Cập nhật tài liệu phân biệt 41 CQ hiện hữu và 51 CQ của
bộ mở rộng.

Giữ chung suite và chạy hai đồ thị đầu vào. CQ hiện hữu tiếp tục đọc ontology
và seed datasets hiện tại. Các CQ `VR-*` đọc fixture ở thư mục con
`benchmarks/datasets/vehicle_reference/` với namespace benchmark riêng. Dùng
cùng quy tắc chọn đồ thị theo nhóm ID cho runner, pytest, `make quality`, Jena
ARQ và Oxigraph. Console CQ monitor dùng runner mặc định nên cũng nhận đủ 51
kết quả. Cách này giữ baseline của `CQ-012`, vốn đếm trên mọi lớp có nhãn trong
đồ thị đầu vào. Ontology và SHACL cho domain phương tiện bắt đầu ở Bước 1.

**Hoàn thành khi:** 10 VR CQ có gold results chạy offline, gồm cả ca âm, và
41 CQ hiện hữu vẫn khớp expected rows đã commit. RDFLib, Jena ARQ và Oxigraph
đều trả đúng biến và rows cho 51/51 CQ. Chạy `make check`, `make conformance`,
`make oxigraph-eval` và `git diff --check`. Cung cấp đường chạy chỉ kiểm CQ
trên ba engine với dependencies và công cụ đã ghim được chuẩn bị sẵn. Chạy
đường này khi ngắt mạng để xác nhận fixture và runner hoạt động offline.
Các target conformance và evaluation hiện có thể tải công cụ khi chuẩn bị.
Ghi kết quả kiểm tra với commit của Giai đoạn 0.

##### Bước 1 — Thiết kế semantic model

Chỉ thêm các khái niệm ổn định, không tạo hàng trăm OWL class theo tên từng loại
phương tiện. Semantic model đã triển khai và phân biệt:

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

`Vehicle` kế thừa `core:Platform`; `Vessel` và `Aircraft` là các lớp vật lý
chuyên biệt. `VehicleModel`, `VehicleFamily` và `DesignClass` là
`core:Entity`; `TechnicalSpecification` và `Crosswalk` là
`core:InformationObject`. Các lớp reference được khai báo rời nhau với
`Vehicle`. Mã phân loại bên ngoài là SKOS concepts trong AIS và aircraft
designator schemes, không phải OWL classes theo từng mã
([W3C SKOS Reference](https://www.w3.org/TR/skos-reference/)).

Các quan hệ đã khai báo domain/range gồm `hasModel`, `belongsToFamily`,
`variantOf`, `hasDesignClass`, `hasFunctionalType`, `hasSpecification` và
`madeBy`; specification giữ raw decimal và unit IRI, còn assertion giữ nguồn,
evidence và valid-time. Crosswalk giữ identifier concept, target, trạng thái,
căn cứ mapping và nguồn hai phía. SHACL bắt buộc cấu trúc tối thiểu nhưng cho
phép thiếu model/classification khi chưa có bằng chứng. `hasModel` vẫn là quan
hệ giữa cá thể vật lý và model; nó không biểu diễn quan hệ phân lớp.

Files: `ontology/middle/vehicle.ttl`, `ontology/domain/maritime.ttl`,
`ontology/domain/aviation.ttl` và `shapes/vehicle_reference_shapes.ttl`.
**Nghiệm thu:** ROBOT OWL 2 DL/HermiT, design invariants, DAG, SemVer snapshots,
pySHACL/Jena, và 51 CQs trên RDFLib/Jena/Oxigraph.

**Kết quả kiểm chứng tại `dfee13f` (2026-11-24):**
`make vehicle-reference-check` và `make check` đều pass; suite có 807 passed,
18 skipped, và các SLO gates pass. `make conformance` xác nhận ROBOT OWL 2 DL,
HermiT, pySHACL/Jena và 51 CQs đồng nhất giữa RDFLib với Jena ARQ. Kết quả này
ghi nhận trạng thái local tại commit trên; `make conformance` không thay thế
kiểm chứng ba engine vì Oxigraph được chạy qua target riêng.

##### Bước 2 — Nâng cấp Reference Data Contract

`foundry/reference.py` trước đây chỉ có `ReferenceRecord` cho một số entity
Wikidata. Contract v2 đã bổ sung ba record contracts chuẩn hóa trong
`foundry/reference_contracts.py`:

| Contract | Nội dung tối thiểu |
|---|---|
| `ReferenceConcept` | `concept_id`, `scheme_id`, `code`, localized labels, `broader_ids`, source key/version/license |
| `ReferenceEntity` | source key, `entity_kind`, scoped external IDs, localized names, typed relations, source version/license |
| `ReferenceAssertion` | subject, predicate, typed object, unit, valid time, source key, evidence, qualifiers and license |

Các danh sách lồng nhau được lưu thành Parquet list/struct; không gộp contract
thành JSON blob hoặc đưa reference records vào event log. Snapshot v2 có các
bảng Parquet riêng cho concepts/entities/assertions, source-scoped manifest,
stable source record keys, source version, retrieval time, license metadata,
row counts và content SHA-256. Publication idempotent theo nội dung chuẩn hóa;
trùng key nhưng khác nội dung bị từ chối. Đọc được manifest và file Parquet v1
cũ; các snapshot Wikidata mới dùng schema v2. `VERSION` và
`CHANGELOG-DATA.md` ghi nhận migration `reference_lane` 1 → 2.

**Nghiệm thu:** round-trip ba contract, duplicate/conflict handling, metadata
provenance, idempotent replay, đọc fixture v1, `make check` và `make docs-build`.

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

**Implementation update (2026-11-25):** reference root hiện có 500 Wikidata
ship-type concepts và 500 ship design classes, cùng 109 ITU AIS concepts.
Crosswalk AIS-to-Wikidata tạo 21 candidate có provenance và tất cả vẫn chờ
human review. Bổ sung specification có nguồn Wikidata cho design class
`Q1061474` (`Invincible-class aircraft carrier`): 3 quantity claims về length,
width và speed được lưu trong snapshot
`snap-20261125T045143Z-91f812d4`, rồi promote vào PostgreSQL read model.
Classification AIS không được dùng để suy ra design class hay model.

##### Bước 4 — Xây Aviation Reference KG

Nạp aircraft family, model và manufacturer từ Wikidata trước; bổ sung ICAO
aircraft type designators khi đã xác nhận quyền sử dụng dữ liệu phù hợp. ICAO
cung cấp DOC 8643 qua API Data Service và yêu cầu API key. Phát hành aviation
theo phạm vi nguồn đã được duyệt. Mã chưa có mapping từ nguồn phù hợp giữ
trạng thái `unknown`. Mẫu OpenFlights ở Bước 0 chỉ kiểm thử contract cho mã
designator. FAA `ACFTREF.txt` đã được thêm làm nguồn model tham chiếu của Hoa
Kỳ; registration/owner/dealer tables không đi vào pipeline. ([ICAO Data Service](https://www.icao.int/api-data-service-2), [DOC 8643](https://www.icao.int/operational-safety/doc-8643-aircraft-type-designators), [FAA aircraft database](https://www.faa.gov/licenses_certificates/aircraft_certification/aircraft_registry/releasable_aircraft_download/index.cfm))

Giữ riêng các khái niệm sau:

- Aircraft family, ví dụ A320 family.
- Aircraft model/variant, ví dụ A320-214.
- Aircraft type designator, mã nhận dạng loại theo quy ước ICAO.
- Aircraft instance, airframe cụ thể có serial/registration theo thời gian.

**Hoàn thành khi:** tra từ type designator hoặc model name trả về model
candidates, family, manufacturer và độ chắc chắn của từng mapping.

**Implementation update (2026-11-27):** `foundry/reference_sources/wikidata_vehicle_specs.py`
và `tools/build_vehicle_specifications.py` dùng Wikidata Action API để fetch
bounded claims; mặc định tối đa 25, giới hạn 50 reference entities mỗi request.
Lựa chọn `--entity-kind design_class` hỗ trợ ship design classes song song với
`vehicle_model`. Ontology `vehicle:hasSpecification` có domain `core:Entity`,
SHACL giới hạn quan hệ này vào model hoặc design class, và API cung cấp route
`/design-classes/{id}/specifications`. Thay đổi domain được quản lý bằng MAJOR
release vehicle 1.0.0. Sáu property quantity về length, height, width,
wingspan, speed và mass được giữ dưới dạng
assertions có amount, unit, statement ID, rank, bounds, qualifiers và raw
response replay. Lần ingest live đầu tiên lấy 50 model từ snapshot hiện tại,
nhận 18 statements thuộc 6 model. Đây là claims do Wikidata báo cáo, chưa phải
engineering measurements đã được xác minh độc lập.

Một GitHub mirror công khai được nạp thành source riêng bằng
`--source icao-mirror`. Nó lưu raw payload, pin commit và embedded `fetchedAt`;
`license_id=NOASSERTION` được giữ trong provenance. Mirror không phải export do
ICAO phát hành; mọi crosswalk từ đó chỉ là candidate. Snapshot có 2.614
designators và 23.200 assertions, đã được thêm vào default reference root và
PostgreSQL API read model. Các 12.747 crosswalks mirror-to-Wikidata vẫn chờ
review.

FAA bổ sung qua `foundry/reference_sources/faa_aircraft.py` và
`tools/build_faa_reference.py`. ZIP adapter chỉ mở `ACFTREF.txt`, giữ nguyên
FAA code namespace, tạo manufacturer aliases theo FAA prefix, và không nạp
registration/owner/dealer tables. Snapshot mặc định lấy mẫu 500 model ổn định
bằng thứ tự SHA-256; giới hạn hiện tại là 5.000 vì Parquet writer còn
materialize records trong bộ nhớ. Lần build đầu từ mẫu 500 model tạo 1.637
candidate links; crosswalk refresh ngày 2026-11-27 tạo 1.957 links sau Wikidata
replay. Mọi link đều candidate-only. Đây là nguồn FAA cấp quốc gia,
không thay thế registry toàn cầu. ICAO DOC 8643 vẫn chờ export được cấp quyền.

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

**Triển khai:** `foundry/reference_resolution.py` dùng `IdentityService` ở chế
độ chỉ gợi ý cho concept-to-model candidates, nạp `vehicle_model` làm index
đích và tìm theo source code cùng labels. Với classification-to-classification
crosswalks, `propose_reference_concept_crosswalks` so nhãn đã chuẩn hóa trong
cùng ngôn ngữ; fuzzy candidates cần ít nhất hai token chung và Jaccard ≥ 0.5.
Cả hai đường đều chỉ ghi candidate, giữ ambiguity, và ghi source-record keys
của hai phía, mapping basis, candidate method, ranking score và
`reviewRequired=true`. Score là thứ hạng, không phải xác suất đúng. Các luồng
này không phát `SourceRecordMatched` hay sửa canonical identity.

Tạo review queue từ snapshot AIS và Wikidata ship types bằng:

```bash
.venv/bin/python tools/build_reference_crosswalks.py \
  --source-id itu-r-m1371 \
  --scheme-id urn:vehicle:scheme:ais:itu-r-m1371-6:2026-02 \
  --target-id wikidata \
  --target-kind concept \
  --target-scheme-id urn:vehicle:scheme:wikidata:ship-type
```

Với export DOC 8643 chính thức, dùng `--source-id icao-doc8643` và target mặc
định `wikidata`; tool nhận file export do người dùng cung cấp, không tải trực
tiếp từ API. Nguồn thay thế hiện có là public GitHub mirror, nạp bằng:

```bash
.venv/bin/python tools/build_aviation_reference.py \
  --source icao-mirror \
  --root /path/to/reference-staging
.venv/bin/python tools/build_reference_crosswalks.py \
  --root /path/to/reference-staging \
  --source-id icao-doc8643-mirror-github \
  --target-id wikidata \
  --target-kind vehicle-model
```

Mirror phải được xem là source độc lập, không phải dữ liệu do ICAO phát hành;
records giữ `NOASSERTION` license metadata và chỉ sinh candidate. Có thể chọn
snapshot cụ thể bằng `--source-snapshot`/`--target-snapshot`. Snapshot kết quả
nằm dưới source `vehicle-reference-resolution`; mỗi candidate ghi ID hai input
snapshots. Lần chạy thay nhóm candidate của đúng cặp nguồn đích và giữ nguyên
các cặp khác.
Nếu không tạo được candidate mới, snapshot cũ được giữ để status có thể báo
review khi input đã refresh. Drift monitoring so nội dung với đúng snapshot đã
dùng cho từng cặp, không đánh stale các cặp không liên quan.

**Hoàn tất implementation khi:** test offline chứng minh crosswalk candidate
giữa hai source, giữ ambiguity trong review queue, không tự resolve bằng nhãn
hay mã và ghi provenance đầy đủ. Default reference root hiện có 101 AIS-to-
Wikidata, 1.957 FAA-to-Wikidata và 12.747 mirror-to-Wikidata candidates; chưa
mapping nào được adjudicate, tất cả vẫn nằm trong review queue và không được
đưa vào canonical identity. Direct official ICAO export vẫn cần API key.

##### Bước 6 — Xây Reference Query API

Mở rộng `foundry/query_service.py`, không tạo query engine mới. Các endpoint
dự kiến:

```text
GET /api/v1/reference/vehicle-types
GET /api/v1/reference/models/{id}
GET /api/v1/reference/models/{id}/variants
GET /api/v1/reference/models/{id}/specifications
GET /api/v1/reference/design-classes/{id}/specifications
GET /api/v1/reference/identifiers/{scheme}/{code}
GET /api/v1/reference/models/{id}/evidence
GET /api/v1/reference/crosswalks
```

Dùng PostgreSQL read model cho hot lookups; dùng RDF/SPARQL với Oxigraph
snapshot hiện có để kiểm semantic queries và interoperability. Thêm index theo
`scheme + code`, `model_id`, `family_id`, `manufacturer_id` và quan hệ phân cấp
đã materialize.

**Triển khai:** `QueryService` nhận thêm reference adapter và giữ chung giới hạn
page/timeout. `MemoryReferenceReadModel` phục vụ snapshot local/offline;
`PostgresVehicleReferenceReadModel` truy vấn index SQL cho production. Migration
`004_vehicle_reference_read_model.sql` tạo typed projections và indexes theo
scheme/code, model ID, source relation và assertion subject/predicate.
`tools/project_vehicle_reference.py` promote từng snapshot trong một transaction
và idempotent theo snapshot ID/hash. API ở `foundry/console/api/reference.py`
phục vụ type, model, variants, specifications, exact scheme/code, evidence và
crosswalks dưới `/api/v1/reference`. Provenance fields theo source scope hiện
có; model variants chỉ trả khi có quan hệ `vehicle:variantOf` tường minh.

Smoke test mới dùng HTTP `TestClient` với PostgreSQL adapter đã project:
`GET /api/v1/reference/models/Q1034995/specifications` trả HTTP 200 và 9
assertion rows; ba value assertions có amount, unit IRI, Wikidata source và
statement evidence locator.

**Performance update (2026-11-27):** `MemoryReferenceReadModel` now builds
scheme/code, entity ID, external identifier, variant, assertion-subject and
crosswalk indexes when a snapshot changes; paged endpoints render only the
requested page. Normalized snapshot replay and partial Wikidata refresh read
Parquet in bounded batches, with content-hash verification during full replay.
Wikidata page size, response bytes and records per taxonomy now have explicit
upper bounds. The local API fallback rejects snapshots above 25,000 records and
requires the indexed PostgreSQL projection for larger data. `make check` passes;
the 100K exact-lookup result is reported separately in Phase 8 and this change
does not measure snapshot load memory or production API latency.

Kiểm tra semantics tiếp tục qua bộ competency queries RDF/Oxigraph hiện có;
API không chạy SPARQL trên từng request. Offline tests bao phủ query/service/API
với source snapshots nhỏ; PostgreSQL integration test cũng xác nhận migration,
promotion, idempotency và indexed lookups trên test database riêng. Trước khi
publish mirror, FAA còn pending và resolution snapshot cũ; sau khi nạp lại
crosswalk theo mirror snapshot mới, status ngày 2026-11-27 cho thấy năm source
đều projected, pending 0 và stale 0.

**Staging PostgreSQL probe (2026-11-27):** mirror aviation, Wikidata và
mirror-to-Wikidata candidate snapshot được chiếu vào temporary PostgreSQL 18.7
loopback database, tổng cộng 117.382 records. Exact B738 type lookup trả một
kết quả; PostgreSQL adapter p95 là 0.628 ms sau 10 warm-up và 51 lần đo.
FastAPI TestClient trả HTTP 200: exact lookup p95 2.013 ms, còn candidate page
(12.747 total) p95 56.828 ms. Temporary database đã xóa sau phép đo; kết quả
không đại diện production traffic, TCP latency hoặc concurrent load. Report:
`benchmarks/evaluations/reports/vehicle-reference-staging-postgres-v1.json`.

**Full global-reference staging probe (2026-11-27):** staging root riêng gồm
ITU, Wikidata, FAA, DOC 8643 mirror và crosswalk snapshot, tổng cộng 134.219
records. Preflight vượt 51 CQs, SHACL và dependency DAG; có 14.405 crosswalks,
tất cả vẫn ở trạng thái candidate (21 AIS, 1.637 FAA và 12.747 mirror). Năm
route TestClient cho AIS code 70, designator B738, FAA code 05624FY, Wikidata
model Q1034982 và một candidate page đều trả HTTP 200; p95 lần lượt là
1,741 ms, 1,481 ms, 1,447 ms, 1,326 ms và 72,085 ms. Các số đo dùng temporary
PostgreSQL 18.7, một client trong tiến trình, 10 warm-up và 51 lần đo; không đo
TCP, tải đồng thời hay production. Database tạm đã xóa và default reference
root/application database không bị thay đổi. Xem
`benchmarks/evaluations/reports/vehicle-reference-global-staging-postgres-v1.json`.

**Crosswalk pagination optimization (2026-11-27):** query plan ban đầu ước lượng
4 candidate nhưng thực tế đọc 14.405 crosswalks, rồi dò status riêng từng hàng.
Migration 007 thêm partial indexes theo typed crosswalk và match status;
preflight cấm assertion `matchStatus` đứng ngoài typed crosswalk. Với cùng năm
snapshot, candidate page TestClient p95 giảm từ 72,085 ms xuống 14,477 ms trên
các temporary PostgreSQL 18.7 clusters riêng. Xem
`benchmarks/evaluations/reports/vehicle-reference-crosswalk-index-v1.json`.

**Initial application projection (2026-11-27, 14:42 UTC):** mirror và
resolution snapshots được phát hành vào default reference root; crosswalks
được rebuild trước khi promote. PostgreSQL `ontology_research` có năm nguồn và
134.219 records; pending 0, stale crosswalk 0, 51 CQs/SHACL/DAG pass. Candidate
page p50/p95 là 2,325/2,478 ms với 14.405 candidates. Tại thời điểm đó status
CLI exit 1 vì maritime refresh mới nhất đang `interrupted`, dù projection và
crosswalk đều current. Xem report v1 để giữ nguyên số đo ban đầu.

**Current application projection (2026-11-27, 15:55 UTC):** offline replay của
maritime Wikidata thành công; ba source-to-Wikidata crosswalks được rebuild theo
snapshot mới. `ontology_research` có năm nguồn và 137.019 records: 101 AIS,
1.957 FAA và 12.747 mirror candidates, tất cả candidate-only. Status hiện exit
0, projection pending 0, stale/dangling crosswalk 0; hai latest refreshes
succeeded. Bốn exact API smoke lookups và candidate page trả HTTP 200. Ngày
2026-11-28, sau khi khởi động lại PostgreSQL local, kiểm tra lại thấy 137.019
records, migration 008 applied, status exit 0 và cả năm API smoke routes vẫn HTTP
200. Dump trước crosswalk refresh cũng restore thành công vào test database độc lập,
khôi phục đúng 134.219 records và 14.405 candidate links.

Candidate page mới p50/p95 là 3,293/3,596 ms, 10 warm-up và 51 đo. Lần đo sau
refresh nhưng trước tối ưu và maintenance đạt p95 164,739 ms. Migration 008 thêm
MCV statistics cho `predicate_iri` và `literal_value`; query tổng trang dùng
`GROUP BY subject_id`, và publisher chạy `ANALYZE` sau promotion. Sau query rewrite
và `VACUUM ANALYZE` hai bảng reference được cập nhật, p95 còn 3,596 ms. Đây là
hiệu quả kết hợp của query change và maintenance; TestClient không đo TCP hay
tải đồng thời. Xem
`benchmarks/evaluations/reports/vehicle-reference-application-projection-v2.json`.

**Hoàn tất implementation khi:** API trả type/model/specification kèm nguồn,
phục vụ lookup có index PostgreSQL và giữ query contracts bounded. Local
application benchmark hiện đã có; production traffic benchmark và gold-set
accuracy vẫn là điều kiện nghiệm thu.

##### Bước 7 — Liên kết individual vehicles với Reference KG

Khi reference data sẵn sàng, tái sử dụng ingestion và entity đã có từ AIS,
ADS-B và tra cứu registry. Bắt đầu bằng replay trên một tập mẫu có QA trước
khi bật enrichment ở production. Giữ riêng thông tin do feed báo, kết quả
tra cứu registry hiện tại và assertion liên kết model/class có valid-time.
Ví dụ source record vessel gồm IMO, tên, AIS type, design class, operator
và source. Quy trình:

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

**Implementation update (2026-11-24):** `PositionRecord` accepts source-declared
classification signals, ingestion writes each as a separate
`vehicle:reportedClassificationCode` assertion with valid-time and provenance,
and `GET /api/v1/entities/{id}/vehicle-reference` performs exact scheme/code
lookups. The Open Waters mapper declares its documented vessel `type` field in
the AIS M.1371 scheme and preserves the raw report separately. Unscoped type
strings remain unresolved; model crosswalks remain candidates. The offline API
fixtures pass, and a local API smoke test joined a synthetic vehicle assertion
to the default ITU snapshot (109 concepts), resolving code `70` to “Cargo
ships, all ships of this type” with no model candidate. The default reference
root now also has bounded Wikidata snapshots. No model crosswalk has been
adjudicated, and ICAO data and a populated Entity 360 profile from production
OSINT remain unverified.

**Archived feed replay (2026-11-24):** A read-only audit of the three archived
Open Waters snapshots found 18,707 JSONL rows, 9,010 unique mapped positions
after deduplicating 9,192 repeated mapped rows, zero conflicting position IDs,
and 8,283 positions with scheme-declared AIS codes across 79 distinct codes.
One archived record was ingested into a temporary event log and queried through
the Entity Intelligence API (`TestClient`, HTTP 200). The exact AIS scheme/code
resolved to one ITU concept and returned source provenance; it produced no model
candidate and assigned no model to the individual vessel. The replay used the
in-memory identity service and wrote no production event log, PostgreSQL rows,
or lake data. This verifies the archived-source-to-API path only; it is not a
production feed integration or evidence of production Entity 360 coverage.

**Multi-record history replay (2026-11-24):** A second temporary replay selected
one source-local vessel identity with two unique observations five minutes apart.
The archive reported AIS code `70` at `2026-11-18T12:18:00Z` and `79` at
`2026-11-18T12:23:05Z`. The timeline API returned both classification
assertions with their valid-time intervals, Open Waters source ID, and one
evidence locator each. The vehicle-reference API resolved each code to one AIS
concept. The isolated log contained five events; the replay used in-memory
identity and projection and no PostgreSQL adapter. Production logs, database,
and lake were not touched. This verifies timeline plus current reference
enrichment for one archived source identity; operator/owner history and
production OSINT integration remain unverified.

**Owner/operator history API (2026-11-25):** Vehicle ontology 1.1.0 declares
`vehicle:operatedBy` and `vehicle:ownedBy` from a physical vehicle to a
`core:Organization`. SHACL checks the target type. Entity Intelligence now
returns independently paged owner and operator assertion histories, including
organization summaries, valid-time, source and evidence under source-scope
filtering. The general timeline also supports indexed filtering by absolute
predicate IRI. Synthetic API and query-adapter tests cover history paging,
valid-time and evidence visibility. A read-only count of the current production
event log (20,655 events, 10,523 `AssertionMade`) found no classification,
model, owner or operator predicates. The production log was not modified; a
source with explicit vehicle-to-organization evidence is still required to
verify production Entity 360 coverage.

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
| Vehicle Reference competency queries | 10/10 pass, nâng bộ CQ chung lên 51/51 |

Dùng tập gold độc lập với fixture kiểm thử và dữ liệu tinh chỉnh matcher.
Báo số mẫu và cách lấy mẫu theo domain, nguồn và mức phân loại. Giữ cùng tập
mẫu cho ba cấu hình. Báo riêng tỷ lệ unresolved và số false merge cùng số đo
precision, để thấy tác động của việc từ chối match khi thiếu bằng chứng.

Khi thiếu bằng chứng, `unknown` là kết quả hợp lệ; không ép coverage lên 100%
bằng suy đoán.

**Implementation update (2026-11-24):** `tools/evaluate_vehicle_reference.py`
and `make vehicle-reference-eval` implement an offline A/B/C CQ-row ablation.
The committed report records A=3/10, B=3/10 and C=10/10 exact CQ result sets;
B adds one source-backed candidate row. C returns all 23 expected rows with
row precision/recall 1.0 on the fixture. The exact scheme/code cases are 4/4;
the fixture's two synthetic conflict pairs are both detected; 6/7 assertions
marked `asserted` have evidence locators, with the incomplete synthetic case
reported explicitly. Snapshot replay produced zero duplicate logical rows.
The 2026-11-24 report measured exact lookup p95 at 2.447 ms over 51 runs on
100K concepts in the then-linear `MemoryReferenceReadModel`.

**Indexed lookup re-run (2026-11-27):** the same machine, Python version,
100K concepts and 51 lookup iterations measured index construction at
109.117 ms, p50 at 0.001292 ms, p95 at 0.002208 ms and p99 at 0.012292 ms.
The new measurement supersedes the prior lookup result and hashes the query
adapter source. It covers local lookups after index construction, not
PostgreSQL or HTTP/API latency. The report also records 41/41 legacy and
10/10 Vehicle Reference CQs on RDFLib. These are controlled fixture and local
adapter results, not
independent gold or production accuracy. A pinned ITU Table 51 codebook gold
set now verifies exact maritime code-to-concept mapping, but does not adjudicate
crosswalks or vessel particulars. Crosswalk precision, physical type
classification accuracy, global aviation accuracy and production API latency
remain unestimated. See `docs/evaluations/vehicle-reference-quality.md`.

**AIS codebook gold evaluation (2026-12-01):** manually transcribed the 99
ITU-R M.1371-6 Table 51 rows into
`benchmarks/datasets/vehicle_reference/gold/ais-itu-r-m1371-6-table51.csv`
and added `tools/evaluate_vehicle_reference_gold.py` plus
`make vehicle-reference-gold-eval`. On the current local event log, the check
matched 99/99 code concepts and 8,283/8,283 Open Waters classification
assertions across 79 codes; all 8,283 assertions had source locators. The
report is `benchmarks/evaluations/reports/vehicle-reference-gold-v1.json`.
This confirms codebook parsing/mapping only; source-reported type correctness,
crosswalk precision and external production traffic remain open.

##### Bước 9 — Scale và cập nhật tự động

Sau khi chứng minh semantic correctness:

- Thêm incremental refresh theo source version.
- Tạo snapshot diff gồm assertion added, removed và changed.
- Chạy SHACL, semantic consistency và CQ regression trước publication.
- Atomic promotion của reference snapshot và rebuildable read projection.
- Benchmark từ 10K lên 100K rồi 1M reference records; chỉ tăng tiếp khi có nhu cầu.
- Theo dõi source freshness, ingest failures, crosswalk drift và ontology change impact.

Chưa cần Kafka hoặc distributed graph cluster ở giai đoạn này.

**Implementation update (2026-11-25):** normalized snapshots remain immutable and
idempotent by source version and content hash. `tools/refresh_vehicle_reference.py`
wraps the maritime, aviation and specification builders and records start,
success, failure or interrupted attempts under the external reference root without
logging source payloads or arguments. `tools/diff_vehicle_reference.py` reports
added, removed and changed stable record keys with hashes. The project command
now validates snapshot provenance and candidate source/target links, runs all
51 RDFLib CQs, SHACL fixtures and the dependency DAG before migration or
projection. `--check-only` performs this preflight without connecting to
PostgreSQL. Each source projection still promotes in its own idempotent
transaction and writes an ontology-hash receipt. The status CLI reports source
freshness against a caller-provided threshold, refresh failures, stale
crosswalks, pending projections and ontology changes since the latest receipt.
`tools/run_vehicle_reference_update.py` now composes weekly bounded Wikidata
refreshes, up to 25 model specification refreshes, candidate crosswalk
regeneration for AIS, FAA and available ICAO sources, snapshot diff reports,
publication and a final status report. ITU remains edition-driven and is not
fetched weekly; ICAO is remapped only from a snapshot already in the reference
root. A file lock prevents overlapping runs.
`tools/manage_vehicle_reference_schedule.py` can install or remove a per-user
macOS LaunchAgent for Monday 03:15 local time; the job does not run immediately
when installed. Embedded database passwords are rejected.

**Scheduler activation (2026-11-28):** launchd now reports the weekly vehicle
reference LaunchAgent loaded for Monday 03:15 local time with `RunAtLoad=false`;
the service has not run yet, so the first scheduled pipeline result is pending.
Its dry-run contains the AIS, FAA and current ICAO mirror crosswalk rebuilds;
the source-ID omission found before installation was fixed in commit `8ff7ce2`.

**Status audit (2026-11-24):** `make vehicle-reference-check` passed with 51
competency queries, SHACL and dependency DAG checks. The status report shows
three current snapshots, zero pending projections and zero stale crosswalks.
Across nine logged refresh attempts, the latest maritime and aviation attempts
succeeded; two earlier attempts exited unsuccessfully and one was terminated by
SIGTERM. The status monitor now classifies negative subprocess exit codes as
interrupted. The append-only attempt log records exit codes but not the older
builder error output, so causes for those earlier failures cannot be recovered
from that log.

**Snapshot baseline (2026-11-25):** the default reference root then contained an
ITU M.1371-6 snapshot with 109
concepts and a Wikidata snapshot with 500 ship-type concepts, 500 ship design
classes, 500 aircraft families, 500 aircraft models and 255 manufacturers.
The Wikidata snapshot contains 2,327 records (500 concepts, 1,755 entities and
72 assertions) from archived raw pages and a bounded claims response at their
recorded retrieval times. Ship-class and aircraft-model records are present,
within the bounded 500-record cap for each taxonomy. The `--allow-partial-raw`
path remains available for recovery; Wikidata refreshes merge by stable source
key so refreshing one builder does not erase another taxonomy.

The first bounded Wikidata Action API specification batch covered 50 models
already in the snapshot. It normalized 18 quantity statements across 6 models
into 72 assertions and archived the response for offline replay. Values retain
their source units and statement locators; they are source claims, not
independently verified specifications.

The check-only gate passed. PostgreSQL migration 004 and projection were
applied to the local `ontology_research` database: ITU, Wikidata and the
resolution snapshot now project 2,583 records (609 concepts, 1,755 entities
and 219 assertions), with no pending projection. HTTP smoke tests
returned status 200 for a Wikidata ship-type code, an aircraft-model QID and
AIS code 80, with source attribution. A further exact lookup for AIS code 76
returned seven candidate links to Wikidata ship-type concepts. The console
needs `FOUNDRY_DATABASE_URL=postgresql:///ontology_research` to use the
PostgreSQL adapter; without it, the API selects the in-memory adapter.

An early WDQS query received HTTP 429 with a one-request-per-minute limit. The
adapter now spaces live requests by at least one minute and honors
`Retry-After`. Subsequent maritime and aviation refreshes each archived two
pages and completed successfully. A specifications request to WDQS also
received HTTP 429 and was stopped during its server-directed retry wait without
publishing a snapshot. The specifications adapter now uses the Wikidata
Action API; its bounded live batch completed with zero retries. A previous
bounded refresh was interrupted after 6m35s and remains in the append-only
refresh history. The 21 AIS-to-Wikidata candidates were refreshed against the
new Wikidata snapshot; none are stale or accepted mappings. ICAO designators
are now present through the pinned mirror, while direct official ICAO export,
independent gold data and representative HTTP/API benchmarks remain
outstanding. A local synthetic PostgreSQL adapter probe measured p95 4.122 ms
at 100K rows (51 runs, 10 warm-ups); the separate 100K in-process lookup p95
was 2.447 ms. The archive-backed PostgreSQL enrichment probe measured p95
9.370 ms (101 runs, 10 warm-ups) for one Open Waters AIS assertion against the
three projected reference snapshots; it returned one concept and one candidate
crosswalk without assigning a model. The FastAPI route using the PostgreSQL
reference adapter returned HTTP 200 and measured p95 14.350 ms through an
in-process `TestClient`. This excludes TCP and concurrent load and does not
estimate production accuracy. See
`benchmarks/evaluations/reports/vehicle-reference-enrichment-v1.json`. No 1M
scale result is claimed without representative data and demand.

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
