# Tutorial 06 — Console UI

!!! info "Thời lượng ước tính"
    15 phút. Nên hoàn thành các tutorial 03–05 trước.

## Khởi động

```bash
make seed-console   # dữ liệu demo (bỏ qua nếu đã chạy)
make console        # uvicorn tại :8787
```

Mở <http://127.0.0.1:8787>. Console là SPA vanilla JS, không cần build chain.
Các màn hình monitor đọc projection và trạng thái từ logic trong `foundry/` và
`tools/`; tab Admin có các thao tác ghi được bảo vệ bằng bearer token.

## Dashboard — health tổng quan

6 health cards:

- **Version check** — PASS/FAIL từ SemVer registry
- **Dependency DAG** — có vòng lặp hay import ngược chiều không
- **CQ regression** — 41 executable competency queries pass/fail
- **Worst stability** — module kém ổn định nhất
- **Projection** — số entities + projection lag so SLO 5s
- **Events logged** — tổng events theo type

Bên dưới: bảng modules (version, classes/props, last release) và bảng stability
với meter bars.

## Explorer — duyệt ontology

- Cây hierarchy D3 collapsible (Entity → Agent/PhysicalObject/Event…)
- Click node → panel chi tiết: comment, parents, properties (kind + range),
  blast radius badge
- Ô search (`/` để focus) lọc class và property realtime

## Versions — governance trực quan

- **Pending release**: changes chưa release + suggested bump + badge status
- **Diff**: chọn 2 phiên bản đã release → bảng changes màu theo severity
- **Release history**: timeline với migration notes
- Nút "Copy CLI command" — ghi release vẫn qua CLI (có review), không qua UI

## Impact — blast radius theo term

Gõ tên term (autocomplete từ model) → BR score + danh sách modules/queries/
applications bị ảnh hưởng.

## Data Monitor — data plane

- Event log: stats theo type + 20 events gần nhất
- SHACL validation gate trên ontology modules và benchmark datasets, qua mọi shape file
- Competency queries: pass/fail từng query

## Crawl Control — cấu hình và theo dõi ingest

Tab **Crawl Control** chạy lại pipeline regional hiện có qua
`tools/ingest_osint_region.py`; connector, mapper, checkpoint và raw archive
không bị thay thế. Có thể chọn một trong 10 nguồn regional hoặc chạy lần lượt
tất cả nguồn, rồi giới hạn số record mỗi nguồn và thời lượng AISStream.
Trang tự làm mới trạng thái, log và kết quả từng nguồn mỗi 5 giây.

Crawl root là `FOUNDRY_CRAWL_ROOT` nếu biến này được đặt; nếu không, service
dùng `$FOUNDRY_DATA_ROOT/data/crawl-runs`, với data root mặc định
`~/Data/ontology-research`. Cấu hình và log nằm trong
`<crawl-root>/crawler-service/`; raw snapshots nằm trong
`<crawl-root>/osint-vietnam-scs/`. Mỗi run có thư mục riêng và summary. Một
run đang chạy sẽ chặn lệnh start tiếp theo; có thể dừng từ tab này hoặc khi
console shutdown.

`GET /api/crawler/state` chỉ trả trạng thái, hợp đồng nguồn và cờ cho biết
credential đã cấu hình; nó không trả giá trị secret. `make console` tự tạo
`FOUNDRY_CONSOLE_TOKEN` ngẫu nhiên nếu chưa có, lưu file quyền `0600` tại
`$FOUNDRY_DATA_ROOT/secrets/console-token` (mặc định
`~/Data/ontology-research/secrets/console-token`) và chỉ bind vào loopback.
Crawler UI tự nhận phiên browser qua cookie `HttpOnly`; token không được gửi về
JavaScript. Có thể đặt `FOUNDRY_CONSOLE_TOKEN` trước khi chạy để dùng giá trị
quản lý sẵn. API vẫn nhận bearer token cho các client trực tiếp. Đặt
`AISSTREAM_API_KEY`, `FIRMS_MAP_KEY` và/hoặc `GFW_API_ACCESS_TOKEN` trong môi
trường của tiến trình console khi dùng các nguồn tương ứng. Log được lọc các
credential đã cấu hình trước khi ghi ra đĩa.

Trang Crawl Control hiển thị mapped records, event count, tốc độ quan sát,
thời lượng, exit code, trạng thái từng nguồn, số entity/document/position,
review/skipped, snapshot hash, loại event và log của từng run. Tổng mapped
records cộng theo nguồn; crawl lại có thể chứa record nguồn đã thấy trước đó.

Các connector hiện tại gọi API/feeds có cấu trúc và giữ mapping/provenance của
repo. Chưa thêm framework crawler HTML riêng; Scrapy phù hợp khi cần spider các
website, còn pipeline hiện tại không cần thay connector bằng nó.

## Bản đồ tác chiến 2D — Geospatial Tactical Map

Tab **Tactical Map** (`#/map`) cung cấp giao diện bản đồ tác chiến thời gian thực:

- Tích hợp **Leaflet** với lớp nền tối màu CartoDB Dark Matter và lớp không gian OpenStreetMap.
- Hiển thị vị trí thực thể hải quân, tàu tuần tra (`Platform`, ví dụ Patrol Vessel Alpha, Maritime Cutter Bravo, KN 290, CSB 8001) với vector hướng di chuyển (`heading_deg`), tốc độ (`speed_knots`), cờ trạng thái và mã nhận dạng MMSI/IMO.
- **Phát lại quỹ đạo lịch sử (Trajectory Playback)**: Thanh trượt thời gian tương tác với nút Play/Pause, chọn tốc độ (1x, 2x, 5x) cho phép theo dõi tàu di chuyển dọc theo các điểm ghi nhận (waypoints) trong quá khứ.
- Lớp căn cứ chiến lược, cảng biển và trạm radar ven biển (Cam Ranh, Đà Nẵng, Hải Phòng, Vũng Tàu, Quy Nhơn, Trường Sa, Song Tử Tây).
- Vùng đặc quyền kinh tế (EEZ) Việt Nam và hành lang hàng hải quốc tế trên Biển Đông.
- Ngăn trượt thông tin viễn thám (Inspector Drawer) hiển thị chi tiết khi nhấp vào thực thể, kèm liên kết nhanh tới Entity 360° và Admin Merge.

## Vũ trụ tri thức 3D — 3D Universe & Tactical Globe

Tab **3D Universe** (`#/universe`) trực quan hóa ontology và dữ liệu không gian 3 chiều:

- **Mode 1: 3D Force-Directed Knowledge Graph**:
  - Dựng bằng Three.js và 3D Force Graph qua WebGL.
  - Trực quan hóa toàn bộ 36 lớp ontology (Core, Middle, Tracking, Sensor, Location, OSM), các thuộc tính và thực thể đang hoạt động.
  - Phân loại màu sắc theo miền nghiệp vụ, hiệu ứng luồng hạt (particle flow) trên các liên kết quan hệ (`locatedAt`, `observedBy`, `subClassOf`, `homePort`).
  - Hỗ trợ xoay 3D (Orbit), phóng to thu nhỏ (Zoom), tự động xoay (Auto-rotation) và nhấp chọn để camera bay tới (Fly-to) nốt được chọn cùng bảng điều khiển HUD hiển thị quan hệ.
- **Mode 2: 3D Tactical Globe**:
  - Quả địa cầu Trái Đất 3D với khí quyển phát sáng, lưới kinh vĩ độ và các điểm ghim 3D (3D pins).
  - Các đường cong Bezier 3D (3D flight/telemetry arcs) kết nối các căn cứ hải quân đất liền ra các đảo tiền đồn trên Biển Đông.

## Admin — Trung tâm quản trị và hiệu chỉnh toàn diện

Tab **Admin** (`#/admin`) là cổng điều hành tập trung với thiết kế hiện đại và 7 phân hệ chuyên sâu:

1. **Review Queue (Xử lý hàng đợi duyệt)**:
   - Danh sách thẻ thực thể chưa phân giải hoặc trùng lặp tiềm năng (`ResolutionReviewQueued`).
   - Nút thao tác nhanh: Merge Entity (gộp thực thể), Dismiss (bỏ qua), Cannot-Link (ghi nhận ràng buộc cấm gộp).
2. **Merge & Split Studio (Studio gộp & tách thực thể trực quan)**:
   - Ô tìm kiếm chọn thực thể sống (Survivor vs Duplicate) với dropdown gợi ý tức thì (typeahead autocomplete).
   - **Phân tích tác động trước khi gộp (Pre-Flight Impact Analysis)**: Tính toán số lượng alias sẽ chuyển, external IDs, bán kính tác động (blast radius) và cảnh báo xung đột kiểu hoặc vị trí trước khi ghi.
   - Thao tác Split (hoàn tác gộp) và dòng thời gian lịch sử các thao tác gộp/tách trong quá khứ kèm nút hoàn tác nhanh 1-click.
3. **Geospatial Tracker**: Bản đồ tác chiến thu nhỏ tích hợp trực tiếp trong trang quản trị.
4. **3D Universe Preview**: Cửa sổ xem trước không gian tri thức 3 chiều.
5. **SHACL & Quality Suite**: Chạy bộ kiểm thử SHACL và 41 Competency Queries trực tiếp từ giao diện với thống kê vi phạm chi tiết và thời gian thực thi mili-giây.
6. **Audit Stream (Luồng sự kiện kiểm toán)**: Truy vấn trực tiếp các sự kiện trên append-only log với bộ lọc theo loại sự kiện và tìm kiếm toàn văn payload JSON.
7. **Maintenance & Replay (Bảo trì hệ thống)**: Xóa bộ nhớ cache read-model trong RAM, kích hoạt Replay projection toàn diện, và chạy External ID Backfill.

Các thao tác Admin mặc định đọc và ghi `$FOUNDRY_ADMIN_LOG`, mặc định là
`~/Data/ontology-research/data/production.jsonl`. Chúng không dùng event log
demo `~/Data/ontology-research/data/events.jsonl`. `data/` trong repo chỉ là
symlink tương thích ở local setup. Cấu hình PostgreSQL projector trong
[hướng dẫn vận hành](../guides/postgres-readmodel.md).
Chỉ dùng Console write operations khi đã trỏ tới log phù hợp.

Trong database mode, event monitor và operational projection cùng đọc production
log. Không cấu hình database thì console giữ demo log; `FOUNDRY_EVENT_LOG` ghi đè
log dùng cho monitor và local read-model scaffold.

## Projection — read model

- Cards read-model stats + projection lag
- Biểu đồ D3: p95 latency vs SLO (xanh/vàng theo ngưỡng)
- Bảng p50/p95/p99 đầy đủ từ `build/benchmark-report.json`
  (chạy `make benchmark` nếu chưa có)
- Operational query API gọi `QueryService` qua adapter PostgreSQL; xem
  [OSINT query contract](https://github.com/damminhtien/ontology-research/blob/main/requirements/osint_queries.md) để biết 10 query
  paths và các giới hạn.

## Semantic Query — câu hỏi qua CQ đã đăng ký

Tab **Semantic Query** hỗ trợ vị trí tại một thời điểm, lịch sử membership và
nguồn của assertion. Nhập canonical entity/assertion IRI; câu hỏi vị trí nhận
ngày ISO như `2026-08-05` (00:00 UTC) hoặc timestamp có timezone. Planner mặc
định gọi Qwen `qwen3.5:35b-mlx` qua Ollama ở `127.0.0.1:11434`; model chỉ chọn
một CQ ID và không sinh SPARQL. Khi Ollama chưa chạy hoặc trả lỗi, phrase map
Việt/Anh xử lý câu hỏi phù hợp. Đổi model bằng `FOUNDRY_SEMANTIC_QUERY_MODEL`
và endpoint bằng `FOUNDRY_OLLAMA_BASE_URL`.

Để chạy trên RDF projection, đặt `FOUNDRY_SEMANTIC_QUERY_DATA` thành một file
RDF hoặc thư mục chứa file RDF trước khi khởi động Console. Endpoint chỉ đọc
projection đã cấu hình; nó không tự replay event log vào graph trong RAM.
Không cấu hình biến này thì tab vẫn hiển thị catalog và báo projection chưa
được cấu hình khi chạy câu hỏi.

## Khám phá REST API

Mọi view đều gọi REST endpoint — dùng trực tiếp được:

```bash
curl -s http://127.0.0.1:8787/api/projection
```

Response gồm trạng thái projection, số entity/location, projection lag và thời
điểm event gần nhất. Giá trị phụ thuộc event log và trạng thái runtime hiện tại.

```bash
curl -s 'http://127.0.0.1:8787/api/projection/lookup?name=Patrol+Vessel+01'
```

Kết quả có canonical ID, entity type và name của từng match; ID và danh sách
match thay đổi theo event log.

## Quyền xem provenance

Read API trả dữ liệu projection; provenance bị ẩn khi request không có token
được cấp. Cấu hình riêng `FOUNDRY_PROVENANCE_TOKENS` là
JSON map từ bearer token tới source IDs được xem:

```bash
export FOUNDRY_PROVENANCE_TOKENS='{"reader-token":["urn:doc:123"]}'
curl -H 'Authorization: Bearer reader-token' \
  'http://127.0.0.1:8787/api/projection/entities/urn:entity:123'
```

Mỗi query chỉ trả source IDs nằm trong scope. Giá trị `"*"` cấp toàn bộ
provenance cho token đó. `/api/monitor/events/recent` áp dụng cùng scope và
không trả sự kiện `DocumentRegistered` của tài liệu ngoài scope. Token không
hợp lệ trả `401`; JSON cấu hình sai trả `503`. Đây là token đọc provenance,
tách biệt với `FOUNDRY_CONSOLE_TOKEN` cho Admin.

Swagger đầy đủ tại <http://127.0.0.1:8787/api/docs>.

!!! warning "Bảo mật"
    Các view monitor không cần đăng nhập; provenance chỉ hiển thị với bearer
    token có scope trong `FOUNDRY_PROVENANCE_TOKENS`. Admin operations cần
    `FOUNDRY_CONSOLE_TOKEN` và mặc định ghi vào production log. Bảo vệ cả hai
    loại token như secret và trỏ `$FOUNDRY_ADMIN_LOG` tới log phù hợp trước khi ghi.

## Bài tập

1. Theo [hướng dẫn PostgreSQL](../guides/postgres-readmodel.md), restart
   projector rồi xác nhận checkpoint và projection bắt kịp event log.
2. Dùng endpoint `/api/projection/entities/{id}/location/as-of?at=...` để hỏi
   "Vessel 01 ở đâu trước khi được quan sát lần đầu?"

## Kết quả

Console hiển thị trạng thái ontology, event log và read projection. Write
operations ghi event vào cùng event log; view không giữ một nguồn tri thức riêng.
