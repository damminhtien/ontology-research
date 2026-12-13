# Nạp OSINT quanh Việt Nam và Biển Đông

`tools/ingest_osint_region.py` chạy đúng mười adapter theo vùng. Registry còn có
các nguồn tham chiếu/định danh và lane archive riêng; bảng dưới đây liệt kê các
nguồn liên quan đến profile Việt Nam–Biển Đông.

## Danh mục nguồn

| Nguồn | Dữ liệu dùng trong MVP | Truy cập |
| --- | --- | --- |
| Wikidata | QID, tên, alias và crosswalk LEI có kiểm tra | Không cần key; `ingest_osint_sample.py` / `ingest_wikidata.py` |
| GLEIF | Legal Entity Identifier và tên pháp lý | Không cần key; `ingest_osint_sample.py` |
| Wikipedia tiếng Anh | Revision tài liệu và câu quan hệ công ty tường minh | Không cần key; `ingest_osint_sample.py` |
| [OpenSky Network](https://opensky-network.org/data/api) | Snapshot vị trí aircraft | Công khai; chạy `--source opensky` |
| [ADSB.lol](https://api.adsb.lol/docs) | Vị trí ADS-B trong vòng 250 hải lý quanh trung tâm Biển Đông | Không cần key cho feed công khai; chạy `--source adsb-lol` |
| [adsb.fi](https://github.com/adsbfi/opendata) | Vị trí ADS-B qua API v3 trong vòng 250 hải lý | API công khai; chạy `--source adsb-fi` |
| [Open Waters AIS](https://openwaters.io/api/ais/) | Tên tàu, cờ và vị trí AIS theo timestamp; archive snapshot có thể replay vào event log | `make openwaters-vessel-crawl`, sau đó `make openwaters-vessel-ingest` |
| [GDELT 2.0 Events](https://www.gdeltproject.org/data.html#documentation) | Sự kiện báo chí đã mã hóa và ActionGeo | Công khai; chạy `--source gdelt` |
| [AISStream](https://aisstream.io/documentation) | PositionReport trực tiếp | Cần `AISSTREAM_API_KEY` |
| [OpenStreetMap Overpass](https://wiki.openstreetmap.org/wiki/Overpass_API) | Feature cảng/harbour có tag phù hợp | Công khai; chạy `--source openstreetmap` |
| [USGS Earthquake Catalog](https://earthquake.usgs.gov/fdsnws/event/1/) | Feed GeoJSON động đất tuần gần nhất | Công khai; chạy `--source usgs-earthquakes` |
| [NASA FIRMS](https://firms.modaps.eosdis.nasa.gov/api/area) | Phát hiện nhiệt VIIRS NOAA-20 | Cần `FIRMS_MAP_KEY` |
| [Global Fishing Watch](https://globalfishingwatch.org/our-apis/documentation/) | Fishing events trong polygon và cửa sổ ngày | Cần `GFW_API_ACCESS_TOKEN` và quyền dataset |
| [GDACS](https://www.gdacs.org/gdacsapi/swagger/index.html) | GeoJSON alert episodes được truy vấn theo polygon WKT | Public API, mặc định 4 ngày; chạy `--source gdacs` |

Đây là các đầu mối dữ liệu riêng, không khẳng định có cùng số phép đo độc lập.
OpenSky, ADSB.lol và adsb.fi đều phân phối trạng thái aircraft từ mạng thu ADS-B
nên có thể cùng báo cáo một máy bay hoặc dùng các đầu thu chồng lặp. AISStream
và Open Waters có thể cùng dựa trên AIS; Global Fishing Watch và GDACS là sản
phẩm phân tích tổng hợp. Giữ provider, thời gian và cách tạo dữ liệu trong
provenance; không xem các feed này là xác nhận độc lập của cùng một sự kiện.

## Vùng thu thập

AOI mặc định là hình chữ nhật từ 0° đến 25° vĩ Bắc và 98° đến 122° kinh Đông.
Đây là bộ lọc không gian, không phải biên giới quốc gia hay tuyên bố chủ quyền.
Mapper kiểm tra tọa độ lại sau khi nhận response.

## Cách dùng

Chạy mười adapter vùng có thể dùng trong môi trường hiện tại:

```bash
.venv/bin/python tools/ingest_osint_region.py \
  --source all \
  --max-records 200
```

Nguồn thiếu credential được ghi là `skipped`; các nguồn công khai vẫn chạy.
Đặt key trong environment nếu cần bật các nguồn tùy chọn:

```bash
export AISSTREAM_API_KEY='...'
export FIRMS_MAP_KEY='...'
export GFW_API_ACCESS_TOKEN='...'
```

Chạy một nguồn riêng bằng `--source opensky`, `adsb-lol`, `adsb-fi`, `gdelt`, `aisstream`,
`openstreetmap`, `usgs-earthquakes`, `nasa-firms` hoặc `global-fishing-watch`.
Có thể chọn thêm `gdacs` để lấy public event feed hiện tại.
GFW lấy cửa sổ 7 ngày, kết thúc trước ba ngày gần nhất; NASA FIRMS lấy một
ngày UTC đã hoàn tất. Cửa sổ ngày được ghim trong `run-config.json` để retry
cùng `--run-id` không đổi phạm vi. Dùng run ID mới để tạo snapshot mới.

AISStream cần WebSocket client tùy chọn:

```bash
.venv/bin/pip install -r requirements-osint.txt
```

## Kịch bản hợp nhất 10 nguồn: đánh giá bất thường quanh cảng

### Tình huống và mục tiêu

Giả định một nhóm phân tích nhận được tín hiệu bất thường tại thời điểm `T0`
trong AOI Việt Nam–Biển Đông: có thể là một trận động đất, một cảnh báo thiên
tai, một điểm nóng nhiệt hoặc một cụm hoạt động hàng hải/không lưu khác thường.
Mục tiêu không phải là kết luận ngay nguyên nhân, mà là tạo một hồ sơ bằng chứng
để trả lời bốn câu hỏi:

1. Khu vực bị ảnh hưởng có cảng hoặc hạ tầng hàng hải nào cần xem xét?
2. Trong cùng cửa sổ thời gian, có hoạt động tàu, hoạt động đánh bắt hoặc máy
   bay nào được ghi nhận không?
3. Có dấu hiệu nhiệt hoặc cảnh báo thiên tai nào được các nhà cung cấp báo cáo không?
4. Có báo cáo công khai nào giúp đặt các quan sát vào bối cảnh không?

Đây là tình huống giả định để liên kết dữ liệu, không phải khẳng định một sự
kiện đang xảy ra. Kết quả cuối là một hồ sơ điều tra có provenance; nó không tự
động biến các báo cáo thành sự kiện đã xác minh, không suy ra thiệt hại và không
gộp danh tính chỉ vì tên hoặc tọa độ gần nhau.

### Mười nguồn và mục tiêu sử dụng

Bảng dưới đây dùng đúng mười `source_id` trong tuple `requested` của
`tools/ingest_osint_region.py` khi chạy `--source all`.

| # | Nguồn (`source_id`) | Mục tiêu trong tình huống | Liên kết phân tích |
|---:|---|---|---|
| 1 | OpenStreetMap (`openstreetmap`) | Lập lớp bối cảnh: cảng/harbour, tọa độ và locator của feature | Xác định hạ tầng `P` gần vùng quan tâm; tag không chứng minh chủ sở hữu hay operator |
| 2 | USGS Earthquake Catalog (`usgs-earthquakes`) | Tạo hoặc kiểm tra trigger động đất với magnitude, thời gian và tọa độ do catalog báo cáo | Gợi ý `T0` và vùng ảnh hưởng; không suy ra thiệt hại |
| 3 | GDACS (`gdacs`) | Bổ sung alert episode, loại sự kiện, mức cảnh báo và centroid | So sánh với trigger USGS theo không gian/thời gian; hai provider vẫn giữ riêng |
| 4 | NASA FIRMS (`nasa-firms`) | Tìm hotspot VIIRS trong AOI | Kiểm tra dấu hiệu nhiệt gần `P` và quanh `T0`; hotspot không tự xác nhận cháy mặt đất |
| 5 | AISStream (`aisstream`) | Thu nhận PositionReport trực tiếp của tàu | Tạo lớp hoạt động hàng hải tức thời; timestamp của feed không đủ để dựng valid time tuyệt đối |
| 6 | Global Fishing Watch (`global-fishing-watch`) | Bổ sung fishing event và metadata tàu từ mô hình AIS | Đánh giá hoạt động đánh bắt trong cửa sổ; đây là model output, không phải ground truth |
| 7 | OpenSky Network (`opensky`) | Lấy trạng thái aircraft có `icao24`, tọa độ và `time_position` | Tạo location assertion của máy bay trong cửa sổ quan sát |
| 8 | ADSB.lol (`adsb-lol`) | Lấy một snapshot ADS-B thứ hai trong vùng | Đối chiếu provider cho cùng namespace `icao24`, không xem là xác nhận độc lập |
| 9 | adsb.fi (`adsb-fi`) | Lấy một snapshot ADS-B thứ ba trong vùng | Bổ sung độ phủ/độ mới của quan sát aircraft, vẫn giữ source record riêng |
| 10 | GDELT Events (`gdelt-events`) | Lấy event báo chí, ActionGeo và URL nguồn | Đặt các quan sát vào bối cảnh truyền thông; report không phải sự kiện đã xác minh |

Open Waters AIS không nằm trong mười nguồn của kịch bản này. Nó là pipeline
replay archive riêng (`tools/ingest_openwaters_vessels.py`), phù hợp để bổ sung
snapshot tàu có thể replay nhưng không thuộc lần chạy `--source all` của
`ingest_osint_region.py`.

### Luồng liên kết

Gọi `P` là tập feature cảng/harbour từ OpenStreetMap, `H` là các trigger hoặc
alert từ USGS và GDACS, và `W` là cửa sổ thời gian quanh `T0`. Luồng phân tích
được tổ chức như sau:

```text
USGS/GDACS ── trigger H ──┐
                          ├── P: cảng/harbour từ OpenStreetMap
NASA FIRMS ── hotspot ────┘             │
                                       ├── AISStream: tàu trực tiếp
Global Fishing Watch ── fishing event ──┤
                                       ├── OpenSky + ADSB.lol + adsb.fi: aircraft
GDELT ── report/ActionGeo ─────────────┘
```

Một lần chạy được đọc theo các bước:

1. **Khoanh vùng trigger.** Lấy `H` từ USGS/GDACS, giữ nguyên thời gian, tọa
   độ, loại sự kiện, magnitude hoặc alert level của từng provider. Nếu hai nguồn
   cùng chỉ về một khu vực, đó là liên kết bằng chứng theo không gian/thời gian,
   không phải phép gộp hai event.
2. **Gắn hạ tầng.** Dùng các feature `P` trong AOI để tạo danh sách cảng/harbour
   cần kiểm tra. Geometries và OSM locator được giữ làm bối cảnh, không nâng cấp
   tag thành thuộc tính ownership.
3. **Đọc hoạt động trên biển.** Đặt các document AISStream và fishing event của
   GFW vào `P × W`. Hai nguồn có mục tiêu khác nhau và đều giữ source-record
   identity; không gộp tàu chỉ từ tên, MMSI, vị trí gần nhau hoặc fishing event ID.
4. **Đọc hoạt động trên không.** Liên kết OpenSky, ADSB.lol và adsb.fi bằng
   namespace `icao24` khi identifier hợp lệ. Một aircraft có thể xuất hiện ở
   nhiều provider, nên các bản ghi được đối chiếu và deduplicate theo chính sách
   identity nhưng không được đếm như ba phép đo độc lập.
5. **Bổ sung dấu hiệu và bối cảnh.** So khớp hotspot FIRMS với `P × W`; đặt
   GDELT report và `ActionGeo` cạnh các quan sát để analyst đọc nguồn gốc. Cả hai
   chỉ là bằng chứng nguồn, không tự tạo assertion về cháy, thiệt hại hoặc danh
   tính tổ chức.
6. **Tạo hồ sơ điều tra.** Xuất một bảng kết quả gồm `source_id`, source record
   key, source-reported time, retrieval time, tọa độ, locator, snapshot/content
   hash và trạng thái nguồn `complete`, `limited`, `skipped` hoặc `error`; các
   liên kết phân tích chưa được adjudicate mang trạng thái `candidate` hoặc
   `review_required`.
   Raw response, checkpoint, `run-config.json` và `summary.json` vẫn nằm dưới
   crawl run; các assertion/document hợp lệ đi vào event log chung.

### Chạy kịch bản

```bash
RUN_ID=osint-port-anomaly-20261211
.venv/bin/python tools/ingest_osint_region.py \
  --source all \
  --run-id "$RUN_ID" \
  --max-records 200 \
  --duration-seconds 15
```

Nguồn cần credential mà môi trường chưa có sẽ được ghi `skipped`; không coi việc
thiếu một feed là bằng chứng phủ định. Ba biến môi trường tùy chọn là
`AISSTREAM_API_KEY`, `FIRMS_MAP_KEY` và `GFW_API_ACCESS_TOKEN`. Sau khi chạy,
analyst kiểm tra `summary.json`, từng checkpoint và event log để biết chính xác
nguồn nào đã tạo quan sát, nguồn nào bị giới hạn, và nguồn nào chưa chạy.

### Tiêu chí đầu ra

Kịch bản đạt mục tiêu khi hồ sơ có đủ mười source ID, mỗi dòng liên kết được với
AOI/cửa sổ thời gian và provenance tương ứng, đồng thời trả lời được:

- cảng/harbour nào nằm trong vùng cần xem xét;
- hoạt động tàu, đánh bắt và aircraft nào được quan sát;
- trigger, alert hoặc hotspot nào chỉ là tín hiệu cần xác minh;
- report công khai nào có thể đọc để bổ sung bối cảnh.

Mọi liên kết không có identifier đáng tin cậy phải dừng ở mức candidate hoặc
`review_required`. Chỉ sau khi identity policy và analyst adjudication chấp nhận
thì một liên kết mới được promotion thành canonical assertion.

## Mở rộng đa cảm biến công khai

Để bổ sung radar, tác chiến điện tử, không gian vũ trụ, ảnh vệ tinh và camera,
kịch bản có thể thêm các nguồn công khai sau. Phạm vi này chỉ dùng tín hiệu thời
tiết, GNSS, quỹ đạo, ảnh Trái Đất và ảnh đường phố được công bố; không thu thập
radar quân sự, intercept RF, dữ liệu chỉ huy hoặc camera riêng tư.

| Nhóm | Nguồn | Trạng thái trong repository | Mục tiêu sử dụng | Quy tắc diễn giải |
|---|---|---|---|---|
| Radar thời tiết | [RainViewer Weather Radar API](https://www.rainviewer.com/api.html) (`rainviewer-radar`) | Đã có lớp ontology + fixture; chưa có adapter runtime | Lấy frame/tile mưa gần `P × W` để phân biệt điều kiện thời tiết, mây mưa và nhiễu quan sát | Coverage phụ thuộc khu vực và provider gốc; lưu frame time, coverage và URL, không coi echo là object hay hoạt động bất thường |
| Radar hạ tầng số | Cloudflare Radar (`cloudflare-radar`) | Đã có lớp ontology và `config/worldmonitor_sources.json`; cần token | Bổ sung outage annotation hoặc gián đoạn kết nối quanh vùng điều tra | Đây là radar mạng, không phải radar vật lý và không chứng minh nguyên nhân outage |
| Tác chiến điện tử — proxy GNSS | GPSJam (`gpsjam`) | Đã có lớp ontology và `config/worldmonitor_sources.json` | Đánh dấu ô H3 có dấu hiệu suy giảm độ chính xác định vị được suy ra từ báo cáo ADS-B | Chỉ là aggregate về **khả năng** nhiễu GNSS; không định vị emitter, không phân biệt jamming/spoofing và không phải phép đo RF trực tiếp |
| Không gian — thời tiết vũ trụ | [NOAA SWPC JSON](https://services.swpc.noaa.gov/json/) (`noaa-swpc`) | Đã có lớp ontology + fixture; chưa có adapter runtime | Ghi Kp, solar-wind và cảnh báo địa từ làm biến ngoại sinh khi đánh giá tín hiệu GNSS | Có thể giải thích điều kiện không gian rộng, nhưng không chứng minh nhiễu cục bộ tại AOI |
| Không gian — quỹ đạo | [CelesTrak GP data](https://celestrak.org/NORAD/documentation/gp-data-formats.php) (`celestrak-active`) | Đã có lớp ontology và `config/worldmonitor_sources.json` | Tính cửa sổ pass/footprint của vật thể quỹ đạo để đặt ảnh vệ tinh hoặc quan sát vào bối cảnh | GP/TLE là phần tử quỹ đạo; không phải quan sát tasking, payload, ý định hoặc danh tính hoạt động |
| Ảnh vệ tinh quang học/radar | [Copernicus Data Space APIs](https://dataspace.copernicus.eu/analyse/apis) (`copernicus-sentinel`) | Đã có lớp ontology + fixture; cần adapter STAC/Sentinel Hub | Tìm scene Sentinel-1/2 trước–sau `T0`, footprint, acquisition time, cloud metadata và asset URL | Giữ product ID, processing level, footprint, acquisition time, cloud/mask và license; không suy ra thay đổi từ một ảnh chưa kiểm định |
| Ảnh vệ tinh nhanh | [NASA Worldview/GIBS](https://nasa-gibs.github.io/gibs-api-docs/access-basics/) (`nasa-gibs`) | Đã có lớp ontology + fixture; cần adapter tile/imagery | Bổ sung lớp ảnh nhanh để xem mây, khói, hotspot hoặc thay đổi bề mặt ở mức bối cảnh | GIBS là visualization/imagery service; lưu layer, projection, thời gian ảnh và URL, không coi quicklook là bằng chứng độ phân giải cao |
| Camera đường phố | [KartaView](https://kartaview.org/doc) (`kartaview`) | Đã có lớp ontology + fixture; chưa có adapter runtime | Kiểm tra hình ảnh đường phố công khai gần cảng, tuyến tiếp cận hoặc hạ tầng trên bờ | Ảnh crowdsourced có độ phủ và thời gian không đồng đều; giữ capture time, tọa độ, sequence, contributor/license; không nhận diện người/biển số mặc định |
| Camera đường phố | [Mapillary API](https://help.mapillary.com/hc/en-us/articles/360010234680-Accessing-imagery-and-data-through-the-Mapillary-API) (`mapillary`) | Đã có lớp ontology + fixture; cần access token và adapter ảnh | Bổ sung ảnh geotagged và metadata/detection công khai quanh `P` | Chỉ dùng ảnh được công bố trong API và tuân thủ quyền sử dụng/riêng tư; visual similarity chỉ tạo candidate, không tự merge entity |

`nasa-firms` trong mười nguồn ban đầu vẫn có giá trị riêng: nó là dòng hotspot
VIIRS đã chuẩn hóa, không thay thế cho catalog ảnh vệ tinh. Tương tự, `gpsjam`
và `noaa-swpc` nên được đọc cùng nhau như một cặp “tín hiệu nhiễu GNSS + điều
kiện không gian”, không phải bằng chứng kết luận về một hoạt động tác chiến điện
tử.

### Cách nối các cảm biến mới vào hồ sơ

Với cùng cảng hoặc khu vực quan tâm `P` và cửa sổ `W`, analyst bổ sung các lớp:

```text
P × W
├── R: radar thời tiết / radar hạ tầng số
├── E: GPSJam + NOAA SWPC, chỉ là tín hiệu và điều kiện nền
├── S: CelesTrak pass context
├── I: Sentinel / NASA GIBS scene metadata và imagery asset
└── C: KartaView / Mapillary public street imagery
```

Một hồ sơ mở rộng nên ghi thêm:

- `modality`: `weather_radar`, `network_radar`, `gnss_interference_proxy`,
  `space_weather`, `orbital_context`, `satellite_imagery` hoặc `public_camera`;
- `acquired_at` hoặc `captured_at`, tách khỏi `retrieved_at`;
- `footprint`/`bbox`, độ phân giải hoặc zoom, cloud/mask nếu nguồn có;
- `source_record_key`, product/scene/image ID, URL, content hash và license;
- `interpretation_status`: `context_only`, `candidate`, `review_required` hoặc
  `corroborated` sau khi có đánh giá độc lập.

Không dùng visual similarity, cùng khung giờ hoặc cùng tọa độ để tự động gộp
platform/person/vessel. Ảnh vệ tinh, radar và camera chỉ tạo observation/evidence
source-scoped; canonical assertion cần đi qua identity policy và review như các
nguồn ban đầu.

### Ranh giới triển khai hiện tại

`tools/crawl_worldmonitor_sources.py` hiện chuẩn hóa `rss`, `json`, `csv` và
`html`; nó chưa phải binary imagery/radar-tile client. Vì vậy, các nguồn đánh dấu
“đề xuất” cần một adapter riêng để:

1. lưu raw bytes hoặc STAC/scene metadata content-addressed;
2. ghi checksum, acquisition/capture time, footprint, attribution và quyền sử
   dụng;
3. tạo asset/document evidence trước khi tạo observation;
4. có fixture offline và test cho thiếu coverage, cloud/mask, token và giới hạn
   kích thước.

Phần mở rộng này không làm thay đổi mười nguồn chạy bởi
`tools/ingest_osint_region.py --source all`; nó tạo một lớp bổ sung có thể triển
khai dần mà không làm lẫn nguồn đã chạy với nguồn mới chỉ có thiết kế.

## Mô hình ontology cho hợp nhất đa miền

Vocabulary đã được triển khai trong `ontology/domain/multisensor.ttl`. Module này
import `core`, `sensor`, `tracking` và `assertion`, nhưng không sửa semantic
kernel. Fixture offline tương ứng là `benchmarks/datasets/multisensor_fusion.ttl`.

### Các lớp trừu tượng và lớp kế thừa

Các nguồn tương đồng dùng chung một cây lớp để adapter mới chỉ cần khai báo lớp
con và giữ cùng hợp đồng provenance:

```text
ObservationSource
├── TelemetrySource
│   ├── MaritimeTelemetrySource
│   └── AviationTelemetrySource
├── RadarSource
│   ├── WeatherRadarSource
│   └── NetworkRadarSource
├── ContextSource
│   ├── GnssInterferenceProxySource
│   └── SpaceSource
│       ├── SpaceWeatherSource
│       └── OrbitalDataSource
└── ImageSource
    ├── SatelliteSource
    │   ├── SatelliteImagerySource
    │   └── SatelliteDetectionSource
    └── PublicCameraSource
```

Các quan sát dùng cây tương ứng: `MultisensorObservation` là lớp chung của
`TelemetryObservation`, `RadarObservation`, `ContextObservation` và
`ImageObservation`. `SpaceContextObservation` gom các quan sát
`SpaceWeatherObservation` và `OrbitalObservation`; các lớp lá gồm
`MaritimePositionObservation`,
`AviationPositionObservation`, `WeatherRadarObservation`,
`NetworkRadarObservation`, `GnssInterferenceObservation`,
`SpaceWeatherObservation`, `OrbitalObservation`,
`SatelliteImageryObservation`, `SatelliteDetectionObservation` và
`PublicCameraObservation`.

### Quan hệ với thực thể và sản phẩm hợp nhất

- `MultisensorObservation` kế thừa `core:Observation`, dùng `core:observes` để
  trỏ tới `core:Entity` như cảng, tàu, aircraft hoặc AOI. `core:atTime` là thời
  gian quan sát; `multisensor:hasFootprint` là footprint của nguồn và không
  thay thế thực thể được quan sát.
- `multisensor:reportedBy` nối observation với `ObservationSource`, còn
  `core:hasSource` giữ provenance generic. `sourceId`, `sourceUri` và
  `sourceRecordKey` giữ định danh source-scoped; không dùng tên hoặc tọa độ để
  tự tạo canonical identity.
- `ObservationAsset` có các lớp con `RadarTileAsset`, `SatelliteSceneAsset` và
  `CameraImageAsset`. `capturedAt`/`retrievedAt`, `contentHash`, license và
  `assetSource` được lưu riêng, tránh nhầm thời gian lấy dữ liệu với thời gian
  thế giới được quan sát.
- `FusionAssessment` là `core:InformationObject`, nối tối thiểu hai
  observation qua `usesObservation`, tối thiểu hai source qua `usesSource`, và
  một hoặc nhiều thực thể qua `aboutEntity`. Đây là sản phẩm phân tích có thể
  review; nó không phải entity và không tự thực hiện merge.
- Sau review, `supportsAssertion` có thể nối assessment với
  `assertion:Assertion`. Assertion vẫn giữ valid-time, recorded-time và
  provenance riêng; observation/asset không biến thành bằng chứng độc lập chỉ
  vì cùng thời gian hoặc cùng vị trí.

Fixture đã thể hiện cùng lúc các miền maritime, aviation và infrastructure/
location: AIS quan sát tàu, OpenSky quan sát aircraft, radar/GNSS/space-weather
đặt bối cảnh, còn Sentinel/GIBS/FIRMS/KartaView/Mapillary bổ sung lớp ảnh hoặc
phát hiện. `FusionAssessment` nối các quan sát đó quanh cảng Cam Ranh để kiểm
tra hợp nhất đa miền offline.

### Xem ba hồ sơ trên console {#case-studies}

Sau khi chạy `make console`, mở [Hồ sơ tình huống](http://127.0.0.1:8787/#/case-studies).
Chọn một mốc trong **Diễn biến** và mở từng bản ghi để xem thời điểm, số liệu,
chủ thể phát ngôn và tài liệu gốc. **Đối chiếu** dùng các truy vấn SPARQL của
từng hồ sơ. **Thực thể** cho phép đi theo quan hệ hai chiều. **Nguồn dữ liệu**
hỗ trợ tìm kiếm tiếng Việt không dấu, mã phiếu và giá trị quan sát.

Mở [Bản đồ tại mốc thứ tư của hồ sơ Quảng Nam](http://127.0.0.1:8787/#/case-studies?case=quang-nam-2023&tab=map&step=4)
để xem hai vị trí gặp nạn. Chọn dấu của hồ sơ khác để đổi tình huống.
Nhấn **Phát diễn biến**, kéo thanh thời gian hoặc chọn một mốc. Ở tốc độ 1×,
mỗi mốc kéo dài 4 giây bất kể khoảng cách thời gian thực. Tham số `step` đếm
từ 1 và được giữ khi chuyển giữa **Diễn biến** và **Bản đồ**.

Chọn một nút để tạm dừng, xem chiều quan hệ và đọc các bản ghi liên quan.
Đồ thị mặc định dùng cả tư liệu công bố sau sự kiện. **Chỉ nguồn đã công bố**
lọc đồ thị và bằng chứng theo thời điểm đang xem, giữ nguyên phần tường thuật
và bản đồ hồi cứu. Nếu mốc có giờ cụ thể mà tài liệu chỉ ghi cùng ngày, giờ
công bố được coi là chưa rõ. Mốc chỉ ghi ngày bao gồm cả ngày đó theo giờ
địa phương. Trong [bài tập TS-17](http://127.0.0.1:8787/#/case-studies?case=ts-17&tab=map&step=6),
phiếu về bờ lúc 13:40 ghi mã LH-02. Chỉ từ mốc duyệt 14:05 đồ thị mới có
quan hệ `participatesIn` từ Hải Âu II đến TS17-B.

Đường bờ biển [Natural Earth qua World Atlas](https://github.com/topojson/world-atlas)
được đóng gói cùng giao diện. Hai điểm gặp nạn theo [Vietnam MRCC](https://www.vmrcc.gov.vn/tin-tuc/02-tau-ca-bi-chim-huy-dong-toi-da-luc-luong-tim-kiem-13-ngu-dan-con-mat-tich-1400.html).
[Núi Thành](https://www.wikidata.org/wiki/Q724739) và [bãi cạn Scarborough](https://amti.csis.org/scarborough-shoal/)
là điểm tham chiếu địa danh. Vùng minh họa và địa điểm mô phỏng của TS-17
có nhãn riêng. Bản đồ không nội suy hành trình tàu giữa các mốc.

| API chỉ đọc | Dữ liệu trả về |
|---|---|
| `GET /api/case-studies` | Danh sách hồ sơ, điểm đại diện và cờ mô phỏng |
| `GET /api/case-studies/{id}` | Địa điểm, diễn biến, đồ thị từng mốc, bằng chứng, đánh giá và bảng số liệu |
| `GET /api/case-studies/{id}/rdf` | Tệp Turtle gốc của hồ sơ |

Các mã hồ sơ là `scarborough-2024`, `quang-nam-2023` và `ts-17`. Mỗi thư mục
dữ liệu có tệp `story.json` nối từng mốc diễn biến với mã bản ghi cục bộ.
Mỗi mốc có thời điểm `at`, danh sách địa điểm `places` và thực thể liên quan
`related`. API tạo `frame.links` từ các bản ghi, chọn quan hệ RDF cho
`frame.relations` và gắn trạng thái thời gian từng bản ghi vào `frame.timing`.
Bốn tài liệu đọc thêm ở hai vụ việc có thật nằm ngoài số nguồn trong đồ thị
và ngoài tệp RDF tải xuống. API lưu chi tiết trong bộ nhớ đến khi khởi động
lại console. Việc xem hồ sơ không ghi vào nhật ký vận hành.

[Vụ đối đầu tại Scarborough tháng 2/2024](guides/scarborough-2024.md) dùng
14 nguồn để đối chiếu ảnh hàng rào nổi, lời kể trái ngược của Philippines và
Trung Quốc về tàu 3002 và kết quả hai chuyến tiếp tế. Hồ sơ ghi rõ vì sao
dữ liệu radar, GNSS và thời tiết không gian chỉ giúp kiểm tra bối cảnh.

[Hồ sơ cứu nạn tháng 10/2023](guides/quang-nam-2023.md) liên kết hai tàu cá
Quảng Nam gặp nạn với các tàu ứng cứu qua 11 tài liệu từ 10 nguồn. Hồ sơ giữ
riêng số người được cứu, số người chuyển tàu và số người về bờ.

[Kịch bản TS-17 ngoài khơi đảo Trường Sa](guides/truong-sa.md) dùng riêng mười
nguồn mô phỏng để đối chiếu hai lần bàn giao nước giữa ba đội tàu dân sự.
Có thể chạy lại từng ca trực để xem một phiếu đến trễ thay đổi kết quả thế nào.

Các ràng buộc SHACL trong `shapes/domain_shapes.ttl` bắt buộc source ID/URI,
observation time, source record key, footprint, asset hash/license và tối thiểu
hai observation cùng hai source cho một fusion assessment. Vì vậy lớp trừu tượng có
thể mở rộng cho adapter mới nhưng không làm mất provenance hoặc biến proxy EW
thành kết luận tác chiến điện tử.

## Semantics và giới hạn

- **OpenSky:** Chỉ vector hợp lệ, mới, có ICAO24 và `time_position` tạo
  assertion vị trí theo khoảng nửa mở một giây. ICAO24 được dùng làm định danh
  aircraft chung giữa các feed; callsign chỉ là metadata.
- **ADSB.lol / adsb.fi:** Mỗi adapter lấy một vòng tròn 250 hải lý quanh
  12.5°N, 110°E rồi lọc lại theo AOI. `seen_pos` (giây trước `now`, Unix ms)
  xác định valid time; thiếu thời gian, tọa độ hoặc ICAO24 hợp lệ thì bỏ qua.
  Cả ba feed dùng namespace `icao24`, vì [ICAO quy định địa chỉ Mode S 24-bit
  được phân bổ độc quyền cho từng aircraft](https://www.icao.int/WACAF/Documents/APIRG/APIRG%2026/EN/WPs-ENG/APIRG26%20WP03F12%20-%20App.%20Guidelines%20for%20ICAO%2024%20Bits%20Adresses%20Assignment.pdf);
  ICAO cũng lưu ý địa chỉ cũ có thể được trả lại khi đăng ký thay đổi.
  Nếu có bằng chứng tái cấp gây nhầm danh tính, sửa bằng event split có kiểm
  toán. Các feed vẫn không phải xác nhận độc lập của vị trí.
- **GDELT:** Tải export mới nhất theo `lastupdate.txt` và kiểm tra MD5. ActionGeo
  là vị trí do GDELT geocode; GlobalEventID/CAMEO/SOURCEURL được lưu thành
  source report, không phải sự kiện đã xác minh.
- **AISStream:** Frame hợp lệ trong AOI được lưu như document. Timestamp chỉ có
  giây trong phút nên không dựng `valid time` tuyệt đối. Feed live không có
  replay bền vững.
- **Open Waters AIS:** Snapshot tàu được replay từ raw archive; `seen` là valid
  time và tên/cờ được giữ làm metadata nguồn của đúng điểm đó. MMSI có thể được
  tái sử dụng nên canonical key dùng MMSI kèm IMO khi có, nếu không dùng
  fingerprint tên được báo cáo; không merge qua các nguồn khác.
- **OpenStreetMap:** Chỉ lấy object gắn tag cảng/harbour đã chọn. Way/relation
  dùng tâm hình học do Overpass trả về. AOI được chia bốn tile, checkpoint từng
  tile; giới hạn `--max-records` có thể làm run kết thúc ở trạng thái `limited`
  trước khi quét hết vùng. Tag không chứng minh operator, ownership hoặc danh
  tính tổ chức.
- **USGS:** Weekly GeoJSON được lọc tại máy chạy. Magnitude, status, thời gian
  và tọa độ giữ nguyên là báo cáo catalog; không suy ra thiệt hại hay tác động.
- **NASA FIRMS:** Lưu từng dòng VIIRS có tọa độ trong AOI. Detected hotspot
  không tự xác nhận cháy tại mặt đất. Key chỉ xuất hiện trong request URL trong
  bộ nhớ; không ghi vào URI, fingerprint, log hay archive.
- **Global Fishing Watch:** Lưu fishing event ID, thời gian, vị trí và metadata
  tàu trong response. Event là AIS-derived model output, không phải ground
  truth hoặc bằng chứng identity. Token chỉ gửi qua `Authorization` header.
- **GDACS:** Lưu alert episode ID, loại sự kiện, mức cảnh báo, thời gian và tọa
  độ centroid do nhà cung cấp báo cáo. API lọc event theo giao cắt vùng; mapper
  chỉ nhận centroid trong AOI. Alert không xác nhận độc lập mức độ tác động.

OpenSky, ADSB.lol và adsb.fi tạo location assertion có source/time sau khi qua
kiểm tra vùng và freshness. Ba nguồn dùng chung namespace `icao24`, do đó snapshot
của cùng aircraft được gắn vào một canonical entity; source-record key vẫn giữ
riêng từng provider. Các nguồn báo cáo còn lại đăng ký `DocumentRegistered` và
được deduplicate theo source-record key cùng content hash. Chúng chưa được gắn
vào một entity domain khi mapper không cung cấp identifier đủ tin cậy; không
suy ra liên kết từ tên, tiêu đề, vị trí gần nhau hoặc nội dung tự do. Open Waters
vessel snapshots dùng một ingestion command riêng vì mỗi feature đã mang cả vị
trí lẫn trường nhận dạng AIS có timestamp.

Event mới được ghi vào production event log chung, mặc định
`~/Data/ontology-research/data/production.jsonl`. Raw response, checkpoint,
`run-config.json` và `summary.json` vẫn nằm theo từng crawl run ngoài repo:

```text
~/Data/ontology-research/data/crawl-runs/osint-vietnam-scs/<run-id>/
├── checkpoints/
├── raw/
├── run-config.json
└── summary.json
```

Log từng run từ các lần crawl cũ được giữ nguyên làm dữ liệu lịch sử. Chạy
`.venv/bin/python tools/consolidate_osint_runs.py --dry-run` để kiểm tra trước,
sau đó bỏ `--dry-run` để replay chúng vào production log. Tool đọc lại snapshot
ADS-B đã archive để khôi phục các record từng bị đưa vào review do namespace cũ.
Manifest kết quả nằm ở crawl root, ngoài Git.

Mỗi nguồn có checkpoint riêng; page chỉ được đánh dấu hoàn tất sau khi raw
snapshot đã archive và mọi mapped document/assertion đã được commit vào event
log chung. Dữ liệu
chỉ là snapshot theo vùng và giới hạn response; không cam kết bao phủ toàn bộ
vận tải biển, cảng, cháy hoặc sự kiện an ninh.
