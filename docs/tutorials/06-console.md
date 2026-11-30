# Tutorial 06 — Console UI

!!! info "Thời lượng ước tính"
    15 phút. Nên hoàn thành các tutorial 03–05 trước.

## Khởi động

```bash
make console        # uvicorn tại :8787
```

Yêu cầu Node.js 24 trở lên. `make console` cài dependencies bằng npm khi cần,
typecheck và build giao diện React/Vite trước khi khởi động FastAPI. Mở
<http://127.0.0.1:8787>. React Router giữ các URL `#/...` cũ; các màn hình hiện
dùng bridge để tiếp tục chạy renderer hiện có trong `foundry/console/static/views/`.
Các màn hình monitor đọc projection và trạng thái từ logic trong `foundry/` và
`tools/`; tab Admin có các thao tác ghi được bảo vệ bằng same-origin HttpOnly
session hoặc bearer token.

Để phát triển giao diện với HMR, chạy backend bằng `make console`, rồi chạy
`npm run dev --prefix foundry/console/frontend` ở cửa sổ terminal khác và mở
<http://127.0.0.1:5173>. Vite chuyển tiếp `/api` sang backend loopback.

## Dashboard — health tổng quan

6 health cards:

- **Version check** — PASS/FAIL từ SemVer registry
- **Dependency DAG** — có vòng lặp hay import ngược chiều không
- **CQ regression** — 51 executable competency queries pass/fail (41 legacy + 10 Vehicle Reference)
- **Worst stability** — module kém ổn định nhất
- **Projection** — số event đang chờ, apply latency gần nhất và số entity có location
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

## Bản đồ dữ liệu không gian

Tab bản đồ (`#/map`) gửi viewport bounds để PostgreSQL lọc candidate qua coordinate index trước khi đọc provenance. Mỗi thực thể chỉ hiện quan sát mới nhất; nếu có nhiều tọa độ ở cùng thời điểm, bản đồ giữ các vị trí đó và đánh dấu xung đột. Popup hiển thị thời điểm nguồn quan sát, thời điểm ghi nhận, source IDs và assertion IDs. Kết quả giới hạn ở 5.000 feature mỗi lượt; khi vượt giới hạn, giao diện yêu cầu phóng to bản đồ.

Các điểm là **quan sát được báo cáo lần cuối**, không phải telemetry trực tiếp. Giao diện không dựng trạng thái tàu, tốc độ, hướng đi, lịch sử di chuyển, căn cứ, vùng EEZ hay hành lang hàng hải khi projection không có dữ liệu nguồn tương ứng. Khi không có tọa độ đủ provenance, bản đồ để trống và báo trạng thái đó.

Lớp nền OpenStreetMap cung cấp bản đồ tham chiếu; lớp GeoServer hiển thị các feature OpenStreetMap đã nạp vào PostGIS. Nhấp vào feature OSM mở các thuộc tính và nguồn có trong projection.

## Ontology graph và địa cầu nguồn

Tab Universe (`#/universe`) có hai chế độ. Graph dựng node từ class/property được khai báo và liên kết từ các axiom trong module Turtle. Node ID là IRI thật; label và comment lấy từ ontology khi có.

Globe hiển thị các điểm từ cùng projection vị trí với bản đồ 2D. Không có đường bay hoặc quan hệ địa lý nào được tự dựng. Nếu không có quan sát tọa độ có source, globe chỉ hiện quả cầu nền và thông báo trạng thái trống.

## Admin — Trung tâm quản trị và hiệu chỉnh toàn diện

Tab **Admin** (`#/admin`) là cổng điều hành tập trung với thiết kế hiện đại và 7 phân hệ chuyên sâu:

1. **Review Queue (Xử lý hàng đợi duyệt)**:
   - Danh sách thẻ thực thể chưa phân giải hoặc trùng lặp tiềm năng (`ResolutionReviewQueued`).
   - Nút thao tác nhanh: Merge Entity (gộp thực thể), Dismiss (bỏ qua), Cannot-Link (ghi nhận ràng buộc cấm gộp).
2. **Merge & Split Studio (Studio gộp & tách thực thể trực quan)**:
   - Ô tìm kiếm chọn thực thể sống (Survivor vs Duplicate) với dropdown gợi ý tức thì (typeahead autocomplete).
   - **Phân tích tác động trước khi gộp (Pre-Flight Impact Analysis)**: Tính toán số lượng alias sẽ chuyển, external IDs, bán kính tác động (blast radius) và cảnh báo xung đột kiểu hoặc vị trí trước khi ghi.
   - Thao tác Split (hoàn tác gộp) và dòng thời gian lịch sử các thao tác gộp/tách trong quá khứ kèm nút hoàn tác nhanh 1-click.
3. **Geospatial Tracker**: Bản đồ thu nhỏ các vị trí có source và timestamp trong projection.
4. **3D Universe Preview**: Cửa sổ xem trước không gian tri thức 3 chiều.
5. **SHACL & Quality Suite**: Chạy bộ kiểm thử SHACL và 51 Competency Queries trực tiếp từ giao diện với thống kê vi phạm chi tiết và thời gian thực thi mili-giây.
6. **Audit Stream (Luồng sự kiện kiểm toán)**: Truy vấn trực tiếp các sự kiện trên append-only log với bộ lọc theo loại sự kiện và tìm kiếm toàn văn payload JSON.
7. **Maintenance & Replay (Bảo trì hệ thống)**: Xóa bộ nhớ cache read-model trong RAM, kích hoạt Replay projection toàn diện, và chạy External ID Backfill.

Các thao tác Admin mặc định đọc và ghi `$FOUNDRY_ADMIN_LOG`, mặc định là
`~/Data/ontology-research/data/production.jsonl`. Chúng không dùng event log
demo `~/Data/ontology-research/data/events.jsonl`. `data/` trong repo chỉ là
symlink tương thích ở local setup. Cấu hình PostgreSQL projector trong
[hướng dẫn vận hành](../guides/postgres-readmodel.md).
Chỉ dùng Console write operations khi đã trỏ tới log phù hợp.

Event monitor và operational projection mặc định đọc production event log. Nếu
cần một log khác cho môi trường cô lập, đặt rõ `FOUNDRY_EVENT_LOG`; console không
tự chuyển sang event log demo. `make seed-console` chỉ tạo dữ liệu fixture riêng
và không được nạp vào giao diện mặc định.

## Projection — read model

- Cards read-model stats, backlog event và apply latency
- Bảng freshness của dữ liệu theo source
- Biểu đồ D3: p95 latency vs SLO (xanh/vàng theo ngưỡng)
- Bảng p50/p95/p99 đầy đủ từ `build/benchmark-report.json`
  (chạy `make benchmark` nếu chưa có)
- Operational query API gọi `QueryService` qua adapter PostgreSQL; xem
  [OSINT query contract](https://github.com/damminhtien/ontology-research/blob/main/requirements/osint_queries.md) để biết 10 query
  paths và các giới hạn.

## Semantic Query — câu hỏi qua CQ đã đăng ký

Tab **Semantic Query** hỗ trợ vị trí tại một thời điểm, lịch sử membership và
nguồn của assertion. Nhập canonical entity/assertion IRI và ngày ISO hoặc
timestamp có timezone. Planner mặc
định gọi Qwen `qwen3.5:35b-mlx` qua Ollama ở `127.0.0.1:11434`; model chỉ chọn
một CQ ID và không sinh SPARQL. Khi Ollama chưa chạy hoặc trả lỗi, phrase map
Việt/Anh xử lý câu hỏi phù hợp. Đổi model bằng `FOUNDRY_SEMANTIC_QUERY_MODEL`
và endpoint bằng `FOUNDRY_OLLAMA_BASE_URL`.

Để chạy trên RDF projection, đặt `FOUNDRY_SEMANTIC_QUERY_DATA` thành một file
RDF hoặc thư mục chứa file RDF trước khi khởi động Console. Endpoint chỉ đọc
projection đã cấu hình; các file được nạp streaming vào Oxigraph store trên đĩa,
không tạo object graph RDFLib giữ toàn bộ projection trong RAM. Cache tạm nằm ở
thư mục hệ thống tạm thời; đặt `FOUNDRY_SEMANTIC_QUERY_CACHE_DIR` để chuyển nó
sang volume khác.
Không cấu hình biến này thì tab vẫn hiển thị catalog và báo projection chưa
được cấu hình khi chạy câu hỏi.

## Khám phá REST API

Mọi view đều gọi REST endpoint — dùng trực tiếp được:

```bash
curl -s http://127.0.0.1:8787/api/projection
```

Response gồm số event trong log và checkpoint, số event còn chờ projection,
latency của event áp dụng gần nhất, cùng thời điểm và tuổi của event source gần
nhất đã được projector xử lý. Backlog và apply latency đo trạng thái projector;
source freshness đo độ mới của dữ liệu đã ghi nhận, không dùng chung một SLO.

```bash
curl -s 'http://127.0.0.1:8787/api/projection/lookup?name=Patrol+Vessel+01'
```

Kết quả có canonical ID, entity type và name của từng match; ID và danh sách
match thay đổi theo event log.

Admin audit stream trả event mới nhất qua index của event log. Tìm kiếm payload
đọc tối đa 10.000 event gần nhất; response đặt `truncated=true` và trả
`scan_limit` nếu chạm giới hạn. Khi đó các match cũ hơn có thể chưa được quét;
thu hẹp bằng event type hoặc từ khóa để giảm phạm vi.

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
