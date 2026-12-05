# Liên kết thực thể và quan hệ

Tài liệu này mô tả hai thao tác trong Semantic Foundry và đánh giá một snapshot
thực tế vào ngày 2026-12-05. **Identity linking** xác định các bản ghi nguồn mô
tả cùng một thực thể. **Relation linking** lưu hoặc truy vấn một khẳng định có
chủ thể, vị từ, đối tượng và bằng chứng. Hai thao tác có thể nối tiếp nhau trong
cùng pipeline.

Danh mục rule, phép mining candidate và kết quả thực nghiệm được trình bày
trong [Mining rule liên kết](entity-linking-rule-mining.md).

```mermaid
flowchart LR
    A[Source record A] --> I[Identity resolution]
    B[Source record B] --> I
    I -->|MATCH| E[Canonical entity]
    I -->|REVIEW| Q[Review queue]
    E -->|assertion có nguồn và thời gian| R[Đối tượng của quan hệ]
    R --> K[Reference concept hoặc entity khác]
```

## 1. Liên kết để xác định cùng thực thể

Canonical entity có ID riêng. Mỗi bản ghi nguồn giữ source ID và source-record
key để giải thích nó được gắn với entity nào. Hệ thống lưu external ID theo
namespace, ví dụ `icao24`, `gleif-lei` hoặc `ais-mmsi`.

| Tình huống | Ví dụ minh họa | Quyết định hiện tại |
| --- | --- | --- |
| Source record đã được gắn | Nguồn A phát lại record `A:42`. | `MATCH` với canonical entity đã sở hữu record nếu không có xung đột. |
| Cùng ID authoritative | Hai feed báo cùng `icao24` cho aircraft. | `MATCH` nếu ID có đúng một chủ sở hữu và entity type phù hợp. |
| ID khác namespace | Một registry đưa IMO; registry khác đưa mã nội bộ, kèm hồ sơ chứng minh cả hai thuộc cùng tàu. | Có thể xác nhận bằng same-entity evidence. Nếu hai canonical entity đã tồn tại, dùng merge. |
| Tên giống hoặc ID tái sử dụng | Hai bản ghi tàu cùng tên hoặc cùng MMSI. | Tạo candidate `REVIEW`; kiểm tra thêm nguồn và thời gian. |
| ID authoritative mới, tên giống | Một QID mới có tên trùng entity đã tồn tại. | Có thể tạo `NEW` và giữ candidate để xem xét under-merge. |
| Bằng chứng mâu thuẫn | Source record đã gắn entity A, ID authoritative lại thuộc B. | `CONFLICT`; kiểm tra trước khi thay đổi identity. |
| Chắc chắn khác thực thể | Hai công ty trùng tên nhưng khác pháp nhân. | Giữ hai entity và có thể ghi `cannot-link`. |

Policy hiện đánh dấu `icao24`, `wikidata`, `gleif-lei` và một số namespace khác
là unique authoritative. `ais-mmsi` và namespace chưa khai báo mặc định chỉ
cung cấp candidate. Open Waters có `openwaters-vessel-key` là key theo nguồn,
kết hợp MMSI với IMO hoặc fingerprint của tên do nguồn báo. Exact alias, fuzzy
name và điểm Splink phục vụ tìm candidate; điểm không phải xác suất fact đúng.
Xem [ADR-0003](../adr/ADR-0003-identity-resolution.md) và
[OSINT source adapters](osint-ingestion.md).

Khi đã xác nhận hai canonical ID là cùng thực thể, lệnh
`tools/merge_entities.py` yêu cầu `survivor`, `duplicate`, evidence ID, source,
basis và người ghi nhận. Nó từ chối ID không tồn tại, entity type xung đột và
`cannot-link`; event `EntityMerged` ghi lại quyết định cùng các binding được
chuyển. Có thể ghi `EntitySplit` để hoàn tác merge trước đó. Split khôi phục
binding theo event merge, nhưng lịch sử vị trí đã gộp chưa tự phân vùng lại.
Xem [data và correction workflows](workflows.md).

**Ý nghĩa của bằng chứng:** mã thuộc các namespace khác nhau không tự chứng minh
cùng identity. Một crosswalk từ registry hoặc hồ sơ nguồn có thể hỗ trợ quyết
định nếu gắn đúng thực thể và thời gian. Hệ thống kiểm tra cấu trúc evidence và
ràng buộc identity; người dùng phải đánh giá nội dung chứng cứ.

## 2. Liên kết bằng một quan hệ

Một assertion chứa subject, predicate, object, nguồn, evidence và valid-time khi
có. Subject và object giữ identity riêng nếu là hai entity khác nhau. Quan hệ
thay đổi theo thời gian được ghi thành các assertion có khoảng hiệu lực, không
ghi đè lịch sử.

| Quan hệ | Ví dụ | Điều kiện hoặc kết quả |
| --- | --- | --- |
| `core:locatedAt` | Tàu A được nguồn báo ở vị trí L lúc T. | Assertion có object kind `location`, source và thời gian quan sát. |
| `vehicle:reportedClassificationCode` | Tàu A báo AIS code `70`. | Lưu literal và evidence chứa scheme. Query tra `(scheme, code)` để trả concept ITU. |
| `vehicle:hasModel` | Airframe A có hồ sơ xác nhận model A320-214. | Cần assertion có nguồn. Code type tự nó không tạo assertion model. |
| `vehicle:hasDesignClass` | Tàu A được tài liệu đóng tàu xác nhận thuộc design class X. | Class tham chiếu và tàu cá thể giữ identity riêng. |
| `vehicle:belongsToFamily` | Một aircraft model thuộc một family. | Liên kết giữa reference entities ở mức model và family. |
| `vehicle:operatedBy`, `vehicle:ownedBy` | Tàu A do tổ chức B vận hành, tổ chức C sở hữu. | Organization cần được resolve; quan hệ có thể có thời gian hiệu lực và nguồn riêng. |
| Crosswalk candidate | Một AIS type concept có tên tương tự concept Wikidata, hoặc ICAO designator tương tự tên model. | Lưu candidate, nguồn, hai snapshot và lý do. Candidate chưa xác lập đồng nhất hay model của một cá thể. |

Các model và concept được phục vụ bởi Reference KG. Individual vehicle và
assertion của nó nằm trong operational event log. Entity Intelligence nối hai
phía khi query và trả `classifications`, `asserted_models`, `model_candidates`,
`operator_history` và `owner_history` theo phạm vi nguồn được cấp. Xem
[Vehicle Reference KG](vehicle-reference-kg.md#individual-vehicle-enrichment).

Để xem một cặp canonical ID có cần review, gửi cặp đó tới endpoint bên dưới.
Endpoint này đánh giá cặp và trả quyết định, không thực hiện merge:

```http
POST /api/v1/identity/candidates
Content-Type: application/json

{
  "entity_id": "urn:world:entity:<id-a>",
  "candidate_entity_id": "urn:world:entity:<id-b>"
}
```

Để xem assertion và candidate reference của một vehicle, dùng
`GET /api/v1/entities/{entity_id}/vehicle-reference`. Evidence trong phản hồi
phụ thuộc quyền truy cập nguồn được cấu hình cho người gọi.

## 3. Đánh giá dữ liệu hiện tại

### Phạm vi và phương pháp

Lượt đọc ngày **2026-12-05** dùng event log production được cấu hình mặc định,
gồm cả segment đã quay vòng, đến sequence **28.938**. Event cuối được ghi lúc
2026-11-30 15:44:19 UTC. Đây là snapshot của dữ liệu đã thu thập; ngày đọc không
phải ngày cập nhật gần nhất của từng nguồn. Report ghi hash của toàn bộ event
stream sau chuẩn hóa và content hash của các snapshot tham chiếu.

Snapshot `urn:source:itu-r-m1371` là `snap-20261124T072658Z-1e43a21f`.
Snapshot crosswalk là `snap-20261130T153335Z-46080584`. Các số identity dưới đây
đếm event `EntityCreated` và `SourceRecordMatched` theo canonical ID ghi trong
event, không suy ra số thực thể vật lý đã được kiểm định. Số assertion theo
predicate đếm `AssertionMade`; phần AIS loại assertion đã supersede hoặc không
còn trạng thái `asserted`. Kết quả query AIS được tính lại bằng
`vehicle_reference_enrichment` và `MemoryReferenceReadModel` trên hai snapshot
nêu trên, không phải đo latency HTTP hoặc PostgreSQL.

### Kết quả identity

| Chỉ số tại checkpoint | Kết quả | Diễn giải |
| --- | ---: | --- |
| `EntityCreated` | 8.440 event | Số event tạo entity. |
| `SourceRecordMatched` | 407 event | 406 dựa trên source-record key, 1 dựa trên authoritative identifier. |
| Entity ID có ít nhất một match event | 406 | Một entity có hai match event. |
| Entity ID có identity event từ nhiều source | 1 | Quan sát trực tiếp trong event log; xem case aircraft bên dưới. |
| `ResolutionReviewQueued` / `ResolutionReviewResolved` | 264 / 264 | 264 resolution có action `dismiss`; không đồng nghĩa 264 cặp đã xác nhận cùng identity. |
| `EntityMerged` / `EntitySplit` | 0 / 0 | Không có event hai loại này trong production log đã đọc. |

Phân bố 407 match event theo nguồn gồm 394 OpenSky, 8 ADSB.lol, 3 ADSB.fi và
2 Open Waters. Số event có thể lặp trên cùng entity. Không có gold set độc lập
đủ nhãn đúng/sai trong snapshot này để ước lượng identity precision, recall
hoặc false-merge rate.

### Kết quả quan hệ và reference enrichment

| Chỉ số tại checkpoint | Kết quả | Diễn giải |
| --- | ---: | --- |
| `core:locatedAt` | 10.523 `AssertionMade` | Quan sát vị trí có object kind `location`. |
| `vehicle:reportedClassificationCode` | 8.283 active assertions, 79 code | Tất cả từ Open Waters trong snapshot này. |
| AIS trả đúng một concept theo scheme | 8.283 / 8.283 | Kết quả exact lookup trên hai snapshot được ghim. |
| AIS có source khớp evidence và locator | 8.283 / 8.283 | Kiểm tra đủ trường provenance, không kiểm chứng nội dung nguồn. |
| Code AIS có ít nhất một crosswalk candidate | 11 / 79 code đã resolve | Candidate phục vụ review; con số không đo precision. |
| `vehicle:hasModel`, `vehicle:operatedBy`, `vehicle:ownedBy` | 0 `AssertionMade` mỗi predicate | Production log này chưa chứng minh có model, owner hoặc operator history. |

Code `70` xuất hiện trong 2.696 assertion, `30` trong 2.151 và `80` trong 427.
Đây là số assertion, không phải số tàu duy nhất. Một số code mang nghĩa reserved;
resolve đúng entry ITU không biến chúng thành loại tàu cụ thể.

Gold codebook riêng đối chiếu được 99/99 entry ITU và 8.283/8.283 source-code
mapping tại lần chạy ngày 2026-12-01. Bộ gold được chép độc lập với parser nhưng
cùng phiên bản tiêu chuẩn ITU. Nó kiểm tra parsing và mapping. Tập đánh giá
ngày 2026-12-02 có 642 crosswalk candidate chờ review và 1.630 IMO chưa có hồ sơ
registry được chấp nhận cho thời điểm quan sát. Do đó crosswalk precision và
physical-vessel classification accuracy chưa đo được. Các report và phạm vi
chi tiết nằm tại [Vehicle Reference quality evaluation](../evaluations/vehicle-reference-quality.md).

## 4. Case study

### A. Cùng aircraft qua ADSB.fi và OpenSky

Một entity có chuỗi identity event sau trong production log:

| Sequence | Event | Nguồn | Bằng chứng ghi trong event |
| ---: | --- | --- | --- |
| 836 | `EntityCreated` | ADSB.fi | Tạo canonical entity từ source record có `icao24`. |
| 1.906 | `SourceRecordMatched` | ADSB.fi | `source_record`: cùng source-record key đã biết. |
| 3.003 | `SourceRecordMatched` | OpenSky | `authoritative_identifier`: cùng `icao24` trong namespace được policy tin cậy. |

Hai nguồn được nối tới cùng canonical ID. Đây là **một quan sát về hành vi của
resolver**, chưa phải phép đo precision hay kết luận rằng ICAO24 không bao giờ
được cấp lại. Khi có bằng chứng identifier đổi chủ, review và correction cần
xét thời gian của bản ghi.

### B. Hai định danh tổ chức qua Wikidata và GLEIF

Một pilot riêng, **không thuộc production log trong bảng trên**, đã nạp Wikidata
`Q2283` với tên `Microsoft`, ghi một `ExternalIdBound` theo mapping
`wikidata:P1278-to-gleif-lei`, rồi nhận record GLEIF có tên
`MICROSOFT CORPORATION`. Event `SourceRecordMatched` ghi evidence
`authoritative_identifier` trong namespace `gleif-lei` và trỏ đến cùng
canonical ID với record Wikidata. Bản ghi Wikidata hiện có thể tra tại
[Microsoft (Q2283)](https://www.wikidata.org/wiki/Q2283).

Pilot có một positive pair và không có negative pair được gán nhãn. Nó minh
họa đường đi của crosswalk và identity linking; không đủ để đo precision,
recall hoặc false-merge rate. Dataset và phương pháp được mô tả trong
[đánh giá chất lượng OSINT](../evaluations/osint-quality.md).

### C. Một observation Open Waters và concept AIS

Production event sequence **3.924** ghi `core:locatedAt` cho một vessel. Với cùng
subject và cùng interval 2026-11-05 12:24:54–12:24:55 UTC, event sequence
**20.658** ghi assertion `vehicle:reportedClassificationCode` với code `70`.
Evidence của cả hai giữ nguồn Open Waters; assertion code có locator.

Khi chạy enrichment trên snapshot ITU đã ghim, code `70` resolve thành
`urn:vehicle:scheme:ais:itu-r-m1371-6:2026-02#70`, concept cargo theo bảng ITU.
Kết quả của assertion này có **0 model được assert** và **0 model candidate**.
Concept là kết quả tra cứu lúc đọc; production event lưu literal code và
scheme trong evidence. Tài liệu chính thức là
[ITU-R M.1371-6 (02/2026)](https://www.itu.int/rec/R-REC-M.1371-6-202602-I/en).

Case cho thấy hai đường đi: vị trí là assertion quan hệ tới location, còn code
được nối sang concept tham chiếu khi query. Nó chưa kiểm chứng type thực tế của
tàu hoặc model của tàu.

## 5. Kiểm tra lại và giới hạn

Có thể tái lập audit với cùng event log và reference root. Dùng đường dẫn output
mới để giữ report lịch sử:

```bash
.venv/bin/python tools/audit_entity_linking.py \
  --log "$HOME/Data/ontology-research/data/production.jsonl" \
  --reference-root "$HOME/Data/ontology-research/data/reference" \
  --output /tmp/entity-linking-audit.json
```

Report lưu tại `benchmarks/evaluations/reports/entity-linking-audit-2026-12-05.json`.
Nếu checkpoint hoặc snapshot hash khác, các con số là snapshot mới và cần được
đối chiếu lại. Audit nhóm identity event theo ID ghi trong event; một log có
merge/split về sau cần replay redirect trước khi diễn giải số entity hiện tại.
Hai snapshot reference được đọc độc lập, vì vậy kiểm tra status pipeline và drift
trước khi coi chúng là một bộ publication đồng thời.

Đánh giá này xác minh đường đi và mức độ đầy đủ cấu trúc evidence ở snapshot
đã nêu. Cần nhãn độc lập và nguồn có thời gian phù hợp để đánh giá đúng/sai của
identity, quan hệ owner/operator, loại tàu thực tế và candidate crosswalk.
