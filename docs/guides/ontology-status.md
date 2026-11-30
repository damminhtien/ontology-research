# Trạng thái và đánh giá ontology

Báo cáo này tổng hợp kết quả từ `tools/manage_ontology.py stats`, `stability`,
`blast-radius` và `report`, cùng usage audit trên `foundry/`, `shapes/` và
`benchmarks/queries`. Chạy `make quality` để tạo lại các phép đo schema, focus
node của SHACL và kết quả CQ; xem [phương pháp đánh giá](ontology-quality.md).

## 1. Inventory: 11 module, 48 class declarations, 105 thuộc tính

| Module | Version | Classes | Object properties | Datatype properties | Dùng bởi production code |
|--------|-----|--------:|----------:|-----------:|--------------------------|
| core | 2.1.0 | 19 | 24 | 10 | mọi module (kernel) |
| middle/assertion | 2.0.0 | 3 | 7 | 15 | `foundry/assertions.py`, `ingestion.py` |
| middle/identity | 1.0.0 | 2 | 1 | 3 | `foundry/identity_rdf.py` (Identifier, unresolved references) |
| middle/location | 0.1.0 | 2 | 0 | 0 | Country, AdministrativeRegion |
| middle/organization | 0.2.0 | 0 | 2 | 0 | `foundry/public_sources.py` (`subsidiaryOf`) |
| middle/vehicle | 1.0.0 | 8 | 12 | 4 | Vehicle Reference ontology, SHACL and CQ fixture |
| domain/aviation | 0.1.0 | 1 | 0 | 0 | Aircraft semantic model |
| domain/maritime | 0.1.0 | 1 | 0 | 0 | Vessel and AIS scheme model |
| domain/openstreetmap | 0.1.0 | 7 | 4 | 6 | Geofabrik PostGIS/RDF projection |
| domain/sensor | 0.1.0 | 1 | 2 | 0 | `foundry/tracking.py` |
| domain/tracking | 1.0.0 | 4 | 7 | 8 | `foundry/tracking.py`, `readmodel.py` |

`middle/assertion` tách `Assertion` khỏi `core:Event`: `Assertion` là một
`core:InformationObject`, còn `AssertionMade` là event tạo assertion. Module
này khai báo `assertion:predicate`, `assertion:literalValue`, correction links
và evidence. Location facts dùng cùng lớp assertion. Module tracking có
`ObservationResult` cho vị trí sensor và measurement có kiểu; identity có
`Identifier` để nối scheme, value và entity. Inventory được kiểm tra bằng
`tools/manage_ontology.py stats` ngày 2026-11-24. Class declarations include
the external GeoSPARQL and SKOS signatures required by the OWL 2 DL profile.

Vehicle Reference keeps physical `Vehicle` resources under `core:Platform`;
models, families and design classes are reference entities, while
specifications and crosswalks are information objects. AIS and aircraft type
codes remain scheme-scoped SKOS concepts. Each new module has an initial
`0.1.0` registry baseline; `middle/vehicle` is now at `1.0.0` after broadening
the specification relation domain to shared reference entities with SHACL
constraints for models and design classes.

Namespace frozen (ADR-0008), freeze guards trong CI; SemVer registry +
`check-versions` xanh. `tools/manage_ontology.py stability` hiện báo:

| Module | Stability | Breaking / releases | Trạng thái |
|---|---:|---:|---|
| core | 0.3333 | 2 / 3 | dưới ngưỡng 0.99 |
| aviation | 1.0 | 0 / 2 | đạt ngưỡng |
| maritime | 1.0 | 0 / 1 | đạt ngưỡng |
| assertion | 0.6667 | 1 / 3 | dưới ngưỡng 0.95 |
| sensor | 1.0 | 0 / 1 | đạt ngưỡng |
| tracking | 1.0 | 0 / 2 | đạt ngưỡng |
| identity | 0.5 | 1 / 2 | dưới ngưỡng 0.95 |
| location | 1.0 | 0 / 1 | đạt ngưỡng |
| organization | 1.0 | 0 / 1 | đạt ngưỡng |
| vehicle | 0.6667 | 1 / 3 | dưới ngưỡng 0.95 |

Bốn module dưới ngưỡng là cảnh báo governance được báo bởi công cụ; chạy lại
`stability` sau mỗi release để cập nhật trạng thái.

## 2. Thuật ngữ dự trữ và mức sử dụng

Kernel có 53 term. Usage audit ngày 2026-11-12 ghi nhận 32 term được code,
shape hoặc query đã phát hành tham chiếu. Đây là snapshot, chưa được tính lại
tự động. Các term chưa có consumer được giữ làm scaffold cho Phase 6–7:

| Nhóm | Thuật ngữ | Trạng thái |
|---|---|---|
| Participation / Role | `Activity`, `Role`, `hasRole`, `participatesIn` | Dùng trong Vietnam profile/fixture; `memberOf` dùng cho membership. `hasParticipant` là inverse chưa dùng trực tiếp. |
| Capability / Quality | `Capability`, `Quality`, `hasCapability` | Chưa có use case profile cụ thể; vẫn reserved. |
| Mereology | `hasPart`, `partOf`* (`connectedTo`, `dependsOn`, `controls`) | Chưa có federation workload; vẫn reserved. |
| Temporal boundaries | `startTime`, `endTime` | Valid-time assertions đủ cho Phase 7 affiliation; vẫn reserved cho State/Activity. |
| Thuộc tính phản chiếu | `observedBy`, `describedBy`, `hasLocation`, `hasMember`, `externalId` | Inverse/utility terms; giữ theo governance. Không khai báo predicate `playsRole`. |

Các term reserved còn lại được giữ theo governance; gỡ term cần MAJOR release.
Vietnam là profile trên ontology chung, không phải ontology/module mới.

## 3. Blast radius

Bảng dưới là kết quả audit ngày 2026-11-12; chạy lại lệnh để xem consumer hiện
tại.

| Thuật ngữ | BR | Thành phần sử dụng |
|---|----|-----------|
| `core:Platform` | 4 | core, sensor (modules) + ingestion, tracking (applications) |
| `tracking:Track` | 4 | tracking + ingestion, readmodel, tracking.py |
| `assertion:Assertion` | 3 | assertion module + assertions.py, ingestion.py |

Các phụ thuộc trong audit đi theo chiều core → middle → domain → applications.

## 4. SHACL coverage

| Shapes file | Target | Enforced ở |
|---|---|---|
| core_shapes.ttl | ObservationShape, NamedThingShape | pipeline gate + `make validate` |
| domain_shapes.ttl | TrackShape, ObservationResultShape, SensorShape | pipeline gate (tracking vertical) + `make validate` |
| assertion_shapes.ttl | AssertionShape, DocumentShape | pipeline gate (assertion lane) + `make validate` |
| identity_shapes.ttl | UnresolvedReferenceShape, IdentifierShape | pipeline gate (pending/identity) + `make validate` |
| osm_shapes.ttl | FeatureShape, WayShape, RelationShape | `make validate` |
| vehicle_reference_shapes.ttl | Vehicle, named reference entities, specifications and crosswalks | `make validate`, `make conformance` (pySHACL + Jena) |
| interop_shapes.ttl | PROV-O, SOSA, GeoSPARQL export constraints | `make conformance` trên export hợp lệ và fixture lỗi |
| profiles/vietnam/affiliation_shapes.ttl | Membership, role assignment, event participation | `make profile-check` với assertion SHACL và fixture có nguồn/evidence |

`make check` tạo quality report và kiểm tra canonical data contracts. Số liệu
focus node ngày 2026-11-16 là snapshot lịch sử. `make conformance` kiểm tra
export canonical, interop và Vehicle Reference bằng pySHACL và Jena, gồm
fixture hợp lệ và lỗi. Unit regressions bao phủ assertion, document, unresolved
reference, identifier, observation result và Vehicle Reference shapes. CQ contract
có 51 câu bắt buộc (41 legacy và 10 Vehicle Reference) trên workload cố định; xem
[Competency Questions](../generated/competency_questions.md).

## 5. Gaps & hành động

1. **Reserved terms (21)** — đánh dấu trong report này thay vì xoá; reviewed
   lại mỗi Phase 6/7 milestone.
2. **`core:externalId` chưa được dùng** — giá trị theo nguồn được biểu diễn
   thành tài nguyên `identity:Identifier`, thay vì literal trực tiếp trên
   entity; RDF mapper tạo chúng từ `EntityCreated` và `ExternalIdBound`. Giữ
   thuộc tính core dự trữ cho tới khi có quyết định tương thích rõ ràng.
