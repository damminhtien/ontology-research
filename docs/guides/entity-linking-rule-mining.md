# Mining rule liên kết cùng thực thể

Bộ công cụ này áp dụng **22 giả thuyết rule được thiết kế theo ontology và
trường dữ liệu nguồn**, sau đó thống kê các tổ hợp rule cùng xuất hiện trên
những cặp bản ghi. Đây là candidate mining có giám sát bởi các mẫu định sẵn,
không phải học rule tự động từ ground truth. Một rule tạo cặp `REVIEW`, không
phát event, xác lập `owl:sameAs`, tạo quan hệ hay hợp nhất thực thể.

Tài liệu [Entity linking và quan hệ](entity-linking.md) trình bày sự khác nhau
giữa cùng thực thể và liên kết bằng quan hệ. Ví dụ `core:partOf`,
`organization:subordinateTo`, `vehicle:hasModel`, cùng operator hoặc cùng vị
trí **không** tự chứng minh hai đầu mút là một thực thể. Rule LR15 dùng vị trí
cha như một thuộc tính để tìm candidate, không đồng nhất vị trí con với cha.

## Danh mục rule

Mỗi rule yêu cầu mọi trường được liệt kê đều có giá trị; so sánh exact sau khi
chuẩn hóa tên, country và namespace. Mọi cặp phải có cùng `entity_type` khai
báo; `Aircraft` và `Vessel` không được ghép với nhau. Các trường như IMO,
MMSI, serial và tên nhà sản xuất là **tín hiệu từ nguồn**, không hàm ý rằng
ontology đã khai báo từng trường là một predicate. Namespace mã, nguồn,
ngữ cảnh thời gian và bằng chứng phải được kiểm tra khi xét duyệt.

| Rule | Phạm vi | Các trường trùng nhau để tạo candidate |
| --- | --- | --- |
| LR01 | Bản ghi nguồn | `source_id`, `record_id` |
| LR02 | Định danh | `identifier_scheme`, `identifier_value`; namespace authoritative theo policy mặc định |
| LR03 | Định danh | `identifier_scheme`, `identifier_value`; namespace chỉ tạo candidate |
| LR04 | Thực thể | `entity_type`, tên chuẩn hóa |
| LR05 | Thực thể | `entity_type`, tên chuẩn hóa, quốc gia |
| LR06 | Vessel | IMO, tên chuẩn hóa |
| LR07 | Vessel | IMO, MMSI |
| LR08 | Vessel | MMSI, tên chuẩn hóa, quốc gia |
| LR09 | Aircraft | ICAO24, registration |
| LR10 | Aircraft | manufacturer, serial |
| LR11 | Aircraft | registration, serial |
| LR12 | Organization | LEI, tên chuẩn hóa |
| LR13 | Organization | registry, quốc gia, registration |
| LR14 | Sensor | manufacturer, serial |
| LR15 | Country hoặc AdministrativeRegion | `entity_type`, tên, vị trí cha |
| LR16 | Track | `source_id`, track ID |
| LR17 | VehicleModel | manufacturer, model code |
| LR18 | SKOS concept | scheme ID, code |
| LR19 | OSM feature | loại OSM element, OSM ID |
| LR20 | Document | `source_id`, document ID |
| LR21 | Observation | `source_id`, observation ID, thời điểm |
| LR22 | SKOS concept | ngôn ngữ, nhãn chuẩn hóa |

LR02 tham chiếu policy mặc định; khi sử dụng các cấu hình identity tùy biến,
phải tự đối chiếu policy runtime. Một mã authoritative trong scope này vẫn
chưa được tự động merge, vì cần kiểm tra scope, hiệu lực, xung đột và bằng
chứng. LR18 chỉ so sánh code trong cùng scheme; LR22 chỉ là gợi ý nhãn, không
chứng minh các concept ở hai scheme tương đương. LR16 và LR21 tìm cùng track
hoặc observation, không kết luận các platform liên quan là một.

## Kết quả trên snapshot hiện có

Lần chạy 05/12/2026 dùng event log đến checkpoint **28.938**, cùng snapshot
ITU-R, Wikidata, FAA và ICAO mirror được ghi ID và hash trong report. Đầu vào
gồm **24.424 phiên bản bản ghi**: identity events, evidence `reported_identity`
của Open Waters và các reference record. Phiên bản bản ghi không đồng nghĩa với
thực thể duy nhất.

| Chỉ số | Số lượng |
| --- | ---: |
| Cặp bản ghi ứng viên duy nhất | 3.242 |
| Hai event mang cùng entity ID được ghi | 2.251 |
| Hai event mang entity ID được ghi khác nhau | 438 |
| Ít nhất một phía không có entity ID trong đầu vào | 553 |
| Rule có ít nhất một cặp hỗ trợ | 8 / 22 |
| Tổ hợp 2–3 rule có từ 2 cặp hỗ trợ | 24 |

Entity ID ở đây là ID **trong payload lịch sử**, chưa được resolve qua các
merge/split về trạng thái hiện tại; các assertion bị supersede cũng chưa được
lọc. Các cặp có ID khác nhau là hàng chờ khảo sát, không phải 438 merge. Không
có ground truth độc lập trong phép chạy này, vì vậy không suy ra precision,
recall hay số lượng thực thể được xác định đúng. Các cặp cùng ID đã ghi cũng
không phải đề xuất merge. Nguồn AIS có thể chứa dữ liệu sai hoặc mã tái sử dụng.

| Rule có hỗ trợ | Số cặp | Cùng ID đã ghi | Khác ID đã ghi | Thiếu ID |
| --- | ---: | ---: | ---: | ---: |
| LR01 | 406 | 406 | 0 | 0 |
| LR02 | 408 | 408 | 0 | 0 |
| LR04 | 2.455 | 1.845 | 438 | 172 |
| LR05 | 2.060 | 1.838 | 222 | 0 |
| LR06 | 859 | 850 | 9 | 0 |
| LR07 | 852 | 852 | 0 | 0 |
| LR08 | 1.839 | 1.838 | 1 | 0 |
| LR22 | 381 | 0 | 0 | 381 |

Các cặp có thể thỏa nhiều rule; không cộng số cặp giữa các hàng. LR18 có
3.753 bản ghi đủ trường nhưng không có cặp. Những rule còn lại không có đủ
trường trong các adapter của lần chạy; điều đó không chứng minh rule đúng,
sai hoặc vô dụng trên nguồn khác.

Một số tổ hợp được khai thác, với support đếm trên cặp bản ghi:

| Tổ hợp | Support | Tổ hợp | Support |
| --- | ---: | --- | ---: |
| LR01 + LR02 | 406 | LR04 + LR05 | 2.060 |
| LR04 + LR06 | 859 | LR04 + LR07 | 850 |
| LR04 + LR08 | 1.839 | LR05 + LR06 | 852 |
| LR05 + LR07 | 850 | LR05 + LR08 | 1.839 |
| LR06 + LR07 | 850 | LR06 + LR08 | 850 |
| LR07 + LR08 | 850 | LR04 + LR05 + LR08 | 1.839 |

Danh sách đủ 24 tổ hợp và số liệu của mọi rule nằm trong
`benchmarks/evaluations/reports/entity-linking-rule-mining-2026-12-05.json`.
Các rule chia sẻ trường, nên support trùng lặp không phải các nguồn bằng chứng
độc lập và không biểu thị xác suất đúng.

### Hai candidate cần xem xét

- `event:63977a4b023a4a248a360f4b21efe255` và
  `event:8ce105deaf0746b0bafb86f818eeb494`: cùng tên và IMO do nguồn báo,
  nhưng MMSI, country và entity ID đã ghi khác nhau; thời điểm lần lượt là
  08/10 và 18/11/2026. Cần kiểm tra IMO với registry, lịch sử MMSI, quốc gia
  và thời gian trước khi đưa ra kết luận. Chưa có quyết định merge.
- `event:3cdb5833cfbf4365ac50be6dba37417b` và
  `event:8fefaf258ba0415186cc7568db0fe1bc`: cùng tên, MMSI và country do
  nguồn báo nhưng entity ID khác nhau; ít nhất một bản ghi thiếu IMO. Cần
  kiểm tra xem MMSI có được tái sử dụng hay nguồn tạo khóa khác nhau; chưa đủ
  cơ sở merge.

Các event reference cho phép truy xuất evidence; chúng không thay cho xác minh
nguồn độc lập. Trước mọi quyết định, kiểm tra `cannot-link`, xung đột loại,
thời gian hiệu lực, nguồn và chính sách identity, rồi dùng workflow review /
merge hiện có. Tool này không tự thực hiện những kiểm tra đó.

## Chạy lại

```bash
.venv/bin/python tools/mine_entity_linking_rules.py \
  --output /tmp/entity-linking-rule-report.json \
  --review-queue ~/Data/ontology-research/evaluations/entity-linking-rules-new/review-queue.jsonl
```

Report chỉ chứa số tổng hợp, hash và metadata snapshot. Review queue chứa ID,
nguồn và evidence locator; được tạo ngoài Git với quyền `0600` và không ghi đè
file đã tồn tại. Có thể dùng `--log`, `--reference-root`, `--max-block-size`
và `--max-pairs` để chọn đầu vào và giới hạn. Block vượt giới hạn bị bỏ qua
và thống kê riêng; nếu số cặp vượt ngưỡng, tool dừng thay vì trả kết quả cắt
cụt. Kết quả do đó không phải census đầy đủ. Chỉ số của các lần chạy chỉ so
sánh trực tiếp được khi snapshot, mapper và giới hạn tương thích.
