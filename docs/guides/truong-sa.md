# TS-17 · Tám can nước trên phiếu đến muộn

Lúc 10 giờ ngày 18/9/2025, nhân viên trực bờ chuẩn bị chốt sổ cấp nước cho
các tàu dân sự ngoài khơi đảo Trường Sa. Tàu tiếp vận Hải Đăng 01 báo đã giao
hết 20 can nước ngọt, mỗi can 20 lít. Trên màn hình chỉ có một phiếu ký nhận
12 can. Nếu nhập tám can còn lại theo dòng trực mới nhất, đội nghề cá sẽ bị
tính cả 400 lít.

> **Bài tập mô phỏng.** Toàn bộ tên tàu, tổ chức, chứng từ, lời thoại, thời tiết
> và mốc giờ đều hư cấu. Các giờ trong bài theo UTC+7. Kịch bản chạy ngoại tuyến.

## Hồ sơ chuyến đi

| Đội vận hành | Hai tàu trong danh bạ chuyến | Tài liệu cần đối chiếu |
|---|---|---|
| Tiếp vận Hải Đăng | HD-01 Hải Đăng 01, HD-02 Hải Đăng 02 | Hai dòng xuất nước của HD-01 |
| Nghề cá Bình Minh | BM-01 Bình Minh 01, BM-02 Hải Âu 02 | Phiếu PA/61 và dòng trực CA2/37 |
| Khảo sát Lam Hải | LH-01 Lam Hải 01, LH-02 Hải Âu II | Phiếu PL/09 đồng bộ muộn |

Danh bạ dùng mã nội bộ theo chuyến. Khi đọc qua máy, cả **Hải Âu 02** và
**Hải Âu II** đều thành “Hải Âu hai”. HD-02 và LH-01 có tên trong danh bạ
nhưng không có chứng từ tham gia hai lần bàn giao.

## Ca sáng

**05:40 ngày 16/9.** Camera tại cầu hàng số 3 ghi nhận hai khay gồm 12 và
8 can. Nhãn tàu nhận nằm ngoài phần ảnh đọc được. Ca trực dùng ảnh này để
đối chiếu tổng số can tại bến.

**06:50–07:39 ngày 18/9.** Mây che 84% ô ảnh vệ tinh. Radar thời tiết ghi
nhận mưa rào trong vùng. Bản tin thời tiết không gian ở mức yên tĩnh.
Mẫu đánh giá chất lượng GNSS quá thưa để kết luận có nhiễu định vị.

**08:05–08:18.** HD-01 giao khay niêm phong `N-431`. Dòng sổ `D/17/41`
ghi 12 can. Lúc 08:32, phiếu `PA/61` từ BM-01 về đến bờ. Nhân viên khớp
niêm phong, số lượng và mã tàu trong danh bạ rồi duyệt lô TS17-A lúc 08:40.

**09:02–09:12.** HD-01 bàn giao khay `N-432` gồm 8 can. Dòng `D/17/42`
về bờ lúc 09:15. Một phút sau, ca trực nghe được một đoạn ngắn.

> “Hải Âu hai nhận đủ tám can. Mã tàu… [mất tiếng].”

Lúc 09:19, người trực nghĩ đây là tàu thứ hai của đội vừa nhận khay đầu
nên điền `BM-02` vào dòng `CA2/37`. Khi rà danh bạ,
điều phối viên tìm thấy hai tàu dùng tên gọi đó. Cả BM-02 và LH-02 đều có
bản tin AIS trong vùng. Không có bản tin nào ghi nhận ai ký nhận nước.

**10:00.** Ca sáng chốt 240 lít cho Bình Minh và giữ 160 lít chờ đối chiếu.
Tám can đã được ghi ở sổ giao. Câu hỏi còn mở là đội nào nhận chúng.

## Ca chiều

**13:40.** Phiếu `PL/09` ký lúc 09:12 mới đồng bộ về bờ. Trên phiếu có
mã `LH-02`, niêm phong `N-432` và số lượng 8 can. Chênh lệch giữa giờ ký
và giờ nhận hồ sơ là 4 giờ 28 phút. Phiếu khớp với một dòng sổ giao, nhưng
mã tàu khác mã người trực đã điền.

**14:05.** Trong bài tập, người duyệt chấp nhận phiếu ký nhận sau khi đối
chiếu danh bạ và sổ giao. Dòng `CA2/37` vẫn giữ nguyên để bàn giao ca sau.
Hai tàu cùng tên gọi vẫn có hai hồ sơ riêng.

| Lô | Bên giao | Bên nhận đã duyệt | Chứng từ | Số nước |
|---|---|---|---|---:|
| TS17-A | Hải Đăng · HD-01 | Bình Minh · BM-01 | D/17/41 và PA/61 | 12 × 20 = 240 lít |
| TS17-B | Hải Đăng · HD-01 | Lam Hải · LH-02 | D/17/42 và PL/09 | 8 × 20 = 160 lít |

Hai lần giao nối ba đội qua HD-01. Hồ sơ không ghi nhận giao dịch trực tiếp
giữa Bình Minh và Lam Hải. Nếu chốt theo nhật ký liên lạc, tổng vẫn là
400 lít nhưng 160 lít sẽ được hạch toán sai đội.

## Mười nguồn trong đồ thị

| Nguồn mô phỏng | Dữ liệu dùng trong bài | Giới hạn khi đối chiếu |
|---|---|---|
| 1. Danh bạ chuyến | Sáu mã tàu, tên gọi, ba đội vận hành | Mã có phạm vi trong chuyến TS-17 |
| 2. Sổ giao HD-01 | Niêm phong, số can, dung tích | Ghi nhận phía giao |
| 3. Phiếu nhận | Hai phiếu có mã tàu, niêm phong, số can | Có thể đến sau giờ ký |
| 4. Nhật ký liên lạc | Tên nghe được và mã người trực điền | Tách `heardName` khỏi `enteredCode` |
| 5. AIS dân sự | Bốn bản tin đã lược tọa độ | Chỉ cho biết tàu có bản tin trong vùng |
| 6. Camera bến | Hai khay nước khi xuất hàng | Không đọc được bên nhận |
| 7. Radar thời tiết | Mưa rào trong vùng | Không có số đo riêng cho từng tàu |
| 8. Ảnh vệ tinh | Độ che phủ mây | Không đọc được số hiệu tàu |
| 9. Chỉ số chất lượng GNSS | Cỡ mẫu thưa | Không đủ căn cứ quy kết nhiễu |
| 10. Thời tiết không gian | Bản tin toàn cầu | Không xác định điều kiện trên từng tàu |

Bộ dữ liệu có một `core:Source` cho danh bạ và chín nguồn thuộc họ
`ObservationSource`. Ba `FusionAssessment` dùng danh bạ cùng 14 quan sát
từ chín nguồn còn lại. Ba bản ghi ảnh chỉ chứa mô tả mô phỏng. Mỗi
`contentHash` là SHA-256 của văn bản UTF-8 trong `rdfs:comment`, không kèm
ký tự xuống dòng.

## Chạy lại theo giờ nhận hồ sơ

Từ thư mục gốc của dự án, chạy cả ba thời điểm hoặc chọn một phút trong ngày
18/9. Lệnh chỉ đọc các tệp trong `benchmarks/datasets/truong_sa/`.

```bash
.venv/bin/python tools/replay_truong_sa.py
.venv/bin/python tools/replay_truong_sa.py --at 13:39
.venv/bin/python tools/replay_truong_sa.py --at 13:40 --evidence
```

| Giờ xem | Kết quả lô B | Tổng đã duyệt |
|---|---|---:|
| 10:00 | `unmatched` · Hai ứng viên, chưa có phiếu khớp | 240 lít |
| 13:40 | `review_required` · Có PL/09 cho LH-02, chờ duyệt | 240 lít |
| 14:05 | `corroborated` · Có quyết định duyệt cho LH-02 | 400 lít |

Trong `water_delivery.ttl`, mỗi đội là một `core:Organization` vận hành
các `maritime:Vessel` qua `core:operates`. Mỗi lần giao là một
`core:Activity` có tàu giao tại `core:hasParticipant`. Quan sát dùng
`core:atTime` cho lúc sự việc diễn ra. Kết quả quan sát, quyết định duyệt
và phát biểu về bên nhận có `core:recordedAt` riêng.

- `evidence.rq` sắp xếp bản ghi theo giờ về bờ. Tùy chọn `--evidence` hiển
  thị sổ này đến giờ `--at` đã chọn, mặc định đến 14:05.
- `candidates.rq` tra tên gọi trong danh bạ và đối chiếu bản tin theo vùng.
  Mã do người trực điền được hiển thị bên cạnh từng ứng viên.
- `deliveries.rq` ghép hai chứng từ theo niêm phong và số can trong cùng
  chuyến. Một mã trỏ đến hai tàu hoặc hai phiếu cùng niêm phong đều khiến
  lô hàng chờ đối chiếu. Khi có phiếu khớp, truy vấn kiểm tra quyết định
  duyệt và `assertion:Assertion` về quan hệ `core:participatesIn` của đúng
  tàu với đúng lần giao.
- Người duyệt và quyết định đã được mô phỏng trong dữ liệu mẫu. Truy vấn
  chỉ đọc các bằng chứng hiện có tại giờ xem. Chạy
  `.venv/bin/python -m pytest -q tests/test_truong_sa.py` để thử các trường
  hợp thay số can, sai niêm phong và trùng mã tàu.
