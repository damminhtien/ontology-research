# Data Catalog

Quality results are scoped to the checks actually run. Missing required
checks, including semantic validation for unsupported formats and unverified
checksums, produce `incomplete`; an empty dataset is `not_evaluated`. File
SHA-256 checks run only for objects explicitly marked with a file-level hash,
with a 128 MiB evaluation limit. Current v2 reference snapshots within that
limit are also checked against their logical content hash. That hash is not
treated as an individual Parquet file hash.
Older saved quality reports are marked `legacy_unverified` and require
reevaluation under the current policy; their historical results are retained.

The PostgreSQL source collector reports OSM counts from the last validated
import metadata, not a live count of the large OSM table. It reports exact
vehicle-reference concept, entity, and assertion counts and canonical entity
and assertion counts at their respective read transactions. Relation sizes
include indexes, whose bytes are also reported separately.
OSM storage size includes active, retained previous, and staging schemas;
primitive counts describe only the active snapshot.
The external Geofabrik artifact tree is inventoried separately, including
PBF and flat-node files. File sizes are logical bytes; allocated disk blocks
are recorded per file. Hard links are counted once within that tree. A bounded
scan, inaccessible entry, or skipped symlink makes its total unknown.
The artifact inventory is a filesystem scan, not an atomic filesystem snapshot.
Unavailable databases retain unknown sizes rather than contributing zero.
Event-log sizes cover all indexed segments. Saved log checkpoints describe
observed watermarks, not independently archived copies of the log.

Profiles use bounded head/middle/tail windows when supported, or a prefix
otherwise. Both are disclosed as nonrepresentative; they cannot establish
population accuracy. Source freshness remains unknown without a machine-readable
freshness threshold. The production dashboard reports fixture SHACL separately.

Run a bounded SHACL evaluation of the canonical event-log RDF projection with:

```bash
.venv/bin/python tools/validate_canonical_production.py
```

The report is stored outside Git under `quality/canonical-shacl.json`. It
records the event watermark and content hash, the ontology/shape and projection
implementation hash, skipped event types, and aggregated violations. It is
marked stale when the log watermark, segment metadata, or validation contract
changes. The quick dashboard freshness check does not rehash the whole log.
This validates the canonical RDF projection, including historical assertions; it does
not validate OSM primitives, reference snapshots, or the entire production
estate. A conformant canonical projection therefore leaves overall production
validation incomplete. Logs over 64 MiB require an explicit `--max-bytes` and
enough memory for the RDF graph and SHACL engine.

An assertion's `entity` or `location` object kind is preserved as an RDF type.
Unnamed coordinate locations are valid; countries and administrative regions
still require a name. This avoids inventing names from location identifiers.

Data Catalog là projection metadata có thể dựng lại từ các storage hiện có. Nó
giúp tìm asset, xem preview có giới hạn, kiểm tra storage và truy vết quan hệ
giữa source, event log, read model, Parquet Lake, ontology và RDF snapshot.
Event log vẫn là lịch sử vận hành có thẩm quyền; manifest vẫn là danh sách file
Parquet có thẩm quyền. Catalog không ghi hoặc dọn dữ liệu gốc.

## Mở giao diện

```bash
make console
```

Mở <http://127.0.0.1:8787>, chọn **Data Catalog** ở mục Data Management. Console
dùng React Router cho khung ứng dụng và giữ renderer hiện tại của Catalog qua
frontend bridge. Build frontend được chạy trong lệnh `make console`.

Catalog SQLite mặc định nằm dưới `$FOUNDRY_DATA_ROOT/catalog/catalog.sqlite3`
(data root mặc định là `~/Data/ontology-research`). Lần đọc đầu tiên tự tạo
projection nếu catalog trống hoặc khác contract version. Có thể yêu cầu refresh
từ nút **Refresh metadata** hoặc `POST /api/v1/catalog/refresh`. Refresh gom
metadata từ collectors rồi thay projection trong một transaction; nếu collector
lỗi, projection trước đó được giữ nguyên. Refresh hiện dựng lại toàn projection,
chưa phải incremental delta giữa hai lần chạy.

## Phạm vi quyền truy cập

Catalog dùng provenance scope hiện có. Cấu hình
`FOUNDRY_PROVENANCE_TOKENS` bằng JSON map từ bearer token tới danh sách source
ID. `"*"` cấp quyền all-source cho token quản trị. Caller không có token chỉ
thấy ontology module và RDF dataset công khai; source-scoped token chỉ thấy
asset và lineage tương ứng. Nút refresh yêu cầu all-source scope. Danh sách
source hiển thị license và redistribution policy lấy từ contract; sự hiện diện
của dữ liệu không được hiểu là quyền tái phân phối.

Các ví dụ cấu hình scope hiện có trong
[Console tutorial](../tutorials/06-console.md). Đặt token trong môi trường chạy
console, không lưu token trong repository hoặc metadata catalog.

## API v1

Các endpoint nằm dưới `/api/v1/catalog`. Response dùng `api_version: "v1"`
cho inventory, preview, storage, coverage, refresh và lineage.

| Endpoint | Chức năng |
| --- | --- |
| `GET /assets` | Tìm kiếm, filter, sort và phân trang asset; mặc định 50, tối đa 200. |
| `GET /assets/{asset_id}/detail` | Metadata, storage objects, profile, snapshots, quality history, lineage và ontology coverage. |
| `GET` hoặc `POST /assets/{asset_id}/profile` | Tạo hoặc đọc profile cache theo dataset version. |
| `GET /assets/{asset_id}/preview` | Preview bounded; mặc định 100, tối đa 500 dòng, offset tối đa 10 triệu (Oxigraph tối đa 100.000). |
| `GET` hoặc `POST /assets/{asset_id}/quality` | Chạy physical, structural và semantic checks có giới hạn. |
| `GET /assets/{asset_id}/lineage` | Duyệt lineage upstream/downstream với depth tối đa 6. |
| `GET /sources` và `GET /sources/runs` | Contract nguồn và lịch sử từ Crawl Control hiện có. |
| `GET /storage` | Storage theo backend, layer, format, source, partition, dataset và snapshot. |
| `GET /ontology-coverage` | Mapping khai báo, semantic term quan sát được, unknown terms và coverage policy. |
| `GET /snapshots/compare` | So sánh aggregate metadata của hai snapshot cùng dataset. |
| `POST /refresh` | Làm mới projection; yêu cầu all-source scope. |

`GET /assets` hỗ trợ `q`, `asset_type`, `data_layer`, `source_id`,
`storage_backend`, `data_format`, `schema_version`, `freshness_status`,
`quality_status`, dải record/size, thời gian cập nhật, `sort_by`, `sort_dir`,
`limit` và `offset`. Search dùng SQLite FTS5 trigram khi không có filter chọn
lọc; với source/type filter, truy vấn dùng metadata text cùng B-tree filter để
tránh materialize mọi hit FTS trước khi áp dụng scope. Từ khóa ngắn cũng dùng
metadata text và ký tự wildcard của LIKE được hiểu theo nghĩa literal. Sort key
là whitelist cố định và luôn thêm `asset_id` để cho thứ tự ổn định.

Preview hỗ trợ các đường đọc đã đăng ký: event JSONL, raw archive manifest,
Parquet/reference Parquet, PostgreSQL hoặc SQLite read model, Turtle triples và
Oxigraph snapshot triples. Filter/sort được báo rõ phạm vi trong response;
Parquet filter là bounded scan, sort chỉ ổn định trong page đã đọc. Path phải là
`catalog://` trong storage root đã cấu hình. SQL, shell command và path tùy ý
không được nhận từ preview API. Payload provenance bị lọc theo scope trước khi
trả về.

## Metadata collectors

Collectors hiện có: source registry/Crawl Control, raw archive, append-only
event log, manifest Parquet Lake và partition, canonical read model, ontology
module, Turtle benchmark/reference dataset và Oxigraph snapshot. Logical asset
được lưu riêng với storage object; object trùng location được gộp khi tính tổng
storage. Số chưa biết được trả `null` hoặc trạng thái `unknown`, không biến thành
0. Parquet inventory kết hợp manifest snapshot với append journal mà không đọc
Parquet data pages hoặc dựng event-ID index. Quét tìm file Parquet ngoài manifest
có giới hạn số file/thư mục.

Các hồ sơ source lấy từ `config/source_registry.json`; contract metadata được
lọc trước khi lưu và response public không bao gồm filesystem path nội bộ. Lịch
sử run lấy từ Crawl Control, không khởi chạy crawler mới. Collector báo freshness
`unknown` nếu registry không có freshness threshold máy đọc được.

## Feature acceptance

Đây là phạm vi thực tế của implementation; các mục partial là giới hạn đã biết,
không phải số liệu hoặc hành vi được suy đoán.

| # | Feature | Trạng thái | Đã có | Còn thiếu |
| --- | --- | --- | --- | --- |
| 01 | Universal Asset Inventory | Partial | Logical asset và physical object tách riêng; nhiều storage layer; missing/unavailable/unknown; bounded phát hiện file lake ngoài manifest. | Không tự dò mọi thư mục tùy ý; collector coverage phụ thuộc các root và registry hiện tại. Shared storage được gộp theo location key; không có identity cross-backend tổng quát. |
| 02 | Search & Discovery | Implemented | FTS5/indexed metadata, structured filters, whitelist sorting, pagination, active result count; URL giữ truy vấn và asset đang mở. | Chưa có filter UI/API riêng cho mọi ontology class/property; freshness policy còn unknown khi chưa có threshold. |
| 03 | Dataset Detail & Profiling | Partial | Detail view, schema, profile cache theo version, null/distinct/top values, numeric summary, quantile/histogram, timestamp range và duplicate count khi contract khai báo unique key. | Profile lấy sample tối đa 500; không traverse nested JSON; không tính mọi thống kê chính xác cho dataset lớn; không có async worker. |
| 04 | Data Preview & Exploration | Partial | Bounded preview cho event JSONL, raw archive, Parquet, read model, Turtle và Oxigraph; chọn cột, typed filters cho read model, provenance redaction, byte/row/time/path bounds. | Chưa có text-document renderer, JSON tree, export endpoint, canonical-ID deep link tới Entity 360°, hay record-level detail drawer. |
| 05 | Source Management & Contracts | Partial | Source registry, license/policy, schema and mapping text, freshness policy, run history từ Crawl Control, token scope. | Connector/mapping executable version và checkpoint chỉ có khi run metadata cung cấp; disabled state và freshness policy evaluation chưa được chuẩn hóa. |
| 06 | Storage & Partitions | Partial | Manifest metadata, rows/bytes, partitions, min/max timestamps, disk capacity của volume, daily growth samples, missing/unregistered/small-file candidates, file SHA-256 khi object có hash và logical hash của reference snapshot v2. | Disk capacity là toàn volume, không phải dung lượng riêng của ứng dụng; checksum chỉ được xác minh trong giới hạn kích thước và không thay thế manifest history; growth bắt đầu tích lũy sau refresh; không chạy compaction/cleanup. |
| 07 | Ontology Coverage & Mapping | Partial | Canonical ontology IRIs, declared vs observed terms, field mappings, unmapped fields, unknown terms, read-model entity/assertion counts. | RDF scan giới hạn 10 file/20 MiB; required-property coverage luôn `unknown` cho tới khi có policy; chưa có term-to-dataset detail navigation hoặc inferred-vs-explicit provenance đầy đủ. |
| 08 | Snapshot & Versions | Partial | Ontology/reference/raw/RDF snapshots khi nguồn có metadata; so sánh record count, bytes, schema, ontology và checksum cùng dataset. | So sánh chỉ aggregate metadata; Parquet event lake chưa có manifest history; không có record-level diff/rollback. |
| 09 | Data Quality & Integrity | Partial | Missing object, manifest metadata, bounded checksum checks, declared schema, required/non-null và datatype trên preview sample; bounded SHACL cho Turtle dataset và canonical event-log projection; report history có rule/version/scope/time/denominator. | Identity/orphan/contradiction/provenance/temporal checks chưa bao phủ toàn bộ production estate; structural scan vẫn bounded; không tự sửa dữ liệu. |
| 10 | Lineage & Dependencies | Partial | Evidence-backed dataset edges, bounded BFS, source visibility trên node/edge, SVG graph và bảng quan hệ. | Lineage chưa đầy đủ cho mọi mapping/run/record; record-level lineage và impact analysis toàn graph chưa có. |

## Hiệu năng và giới hạn

Benchmark tái lập dùng dữ liệu tổng hợp, không phải dữ liệu production. Lệnh
đầy đủ:

```bash
./.venv/bin/python tools/benchmark_data_catalog.py \
  --assets 100000 --rows 10000000 --calls 20 --concurrency 4 \
  --row-group-size 250000 \
  --output docs/evaluations/data-catalog-benchmark-2026-12-02.json
```

Script đo thời gian dựng 100.000 metadata assets và SQLite projection, concurrent
indexed search, Parquet write, first/middle/tail preview trên 10 triệu rows,
concurrent pages, sampled profile, warm cache và peak RSS. Trường
`catalog_index_build_seconds` bao gồm dựng descriptor benchmark cùng lúc ghi
projection. Kết quả cuối, workload và thông tin phần cứng nằm trong
[benchmark report](../evaluations/data-catalog-benchmark-2026-12-02.json); các
boolean `target_status` cho biết phép đo nào đạt ngưỡng search 200 ms hoặc first
page 1 giây. Số đo này chỉ đại diện máy chạy report.

Run ngày 2026-12-02 trên macOS 27.2.1 arm64, Python 3.13.16, SQLite 3.53.1,
PyArrow 26.0.1, 12 logical CPUs và 64 GiB RAM ghi nhận:

| Phép đo | Kết quả |
| --- | ---: |
| Build descriptor + projection, 100.000 assets | 5.961 s |
| Search, 20 calls, concurrency 4, p95 | 22.935 ms |
| Dataset detail, 20 calls, warm p95 | 30.778 ms |
| Parquet, 10.000.000 rows, write | 2.421 s |
| Preview first/middle/tail page p95, warm | 1.861 / 1.694 / 77.798 ms |
| 4 concurrent preview pages p95 | 79.617 ms |
| Sampled profile / cached profile | 3.228 / 0.131 ms |
| Peak process RSS | 350.95 MiB |

Search, dataset detail và first-page preview đạt ngưỡng đề xuất trên workload
này; cả bốn concurrent preview page đều trả đủ 100 rows. Tail page chậm hơn vì
đọc row group 250.000 rows cuối để lấy 100 rows cuối, nhưng vẫn dưới ngưỡng 1 giây.

Interactive path dùng index/manifest và page giới hạn. `LakeWriter.verify()`
đọc footer metadata để đối chiếu row count; `verify_contents()` là phép đọc toàn
bộ theo batch để phát hiện data page hỏng. `lake_query()` lấy result theo batch
và dừng bằng lỗi nếu vượt 10.000 rows. Event monitor lấy aggregate từ SQLite
sidecar index thay vì đọc từng JSONL event.

## Kiểm tra

```bash
make check
```

`make check` là cổng dự án cho lint, SHACL, DAG và pytest. Catalog regression
tests nằm tại `tests/test_catalog.py`, `tests/test_catalog_collectors.py`,
`tests/test_catalog_api.py`, `tests/test_catalog_sql_filters.py`; các bảo vệ
event/lake nằm trong `tests/test_events.py`, `tests/test_console_api.py` và
`tests/test_lake.py`. Frontend production build/typecheck thuộc
`make console-frontend-check`.
