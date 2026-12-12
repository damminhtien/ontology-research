export const statusNames: Record<string,string> = {
  corroborated: "Có đối chứng", review_required: "Cần đối chiếu", rejected: "Đã loại",
  context_only: "Bối cảnh", candidate: "Ứng viên", unmatched: "Chưa khớp",
};

export const metrics: Record<string,string> = {
  expulsionClaim: "Tuyên bố đã đẩy tàu đi", barrierReported: "Ghi nhận hàng rào",
  aisDisruptionReported: "Báo gián đoạn AIS", obstructionReported: "Báo bị cản trở",
  count_good_aircraft: "Máy bay định vị tốt", count_bad_aircraft: "Máy bay định vị kém",
  absoluteOrbit: "Quỹ đạo", coversReferencePoint: "Chứa điểm tham chiếu", granule: "Mã sản phẩm",
  dieselLitres: "Dầu diesel (lít)", boats: "Tàu cá", radioExchanges: "Lượt trao đổi vô tuyến",
  hostedSurvivors: "Người đang ở trên tàu", passengers: "Người về bờ", missing: "Mất tích",
  otherPassengers: "Người đi cùng", aboard: "Người trên tàu", survivors: "Sống sót",
  rescued: "Được cứu", deceased: "Tử vong", plannedSurvivors: "Dự kiến đón",
  reportedPassengers: "Tổng theo báo cáo", firstGroup: "Đợt đầu", secondGroup: "Đợt hai",
  forecast: "Dự báo", canCount: "Số can", litresPerCan: "Lít mỗi can", seal: "Niêm phong",
  heardName: "Tên nghe được", recipientCode: "Mã bên nhận", enteredCode: "Mã ghi sổ",
  cloudCover: "Mây che (%)", rain: "Mưa", summary: "Tổng quan", sampleQuality: "Cỡ mẫu",
};

const terms: Record<string,string> = {
  true: "Có", false: "Không", quiet: "Yên tĩnh", sparse: "Thưa", showers: "Mưa rào",
};
export function displayValue(value: string | number) {
  if (Object.hasOwn(terms, value)) return terms[value];
  if (typeof value === "number" || /^\d+(\.\d+)?$/.test(value)) return Number(value).toLocaleString("vi-VN");
  return value || "—";
}

export const timeRoles: Record<string,string> = {
  publication: "Đăng tin", issue: "Phát bản tin", cutoff: "Chốt số liệu", incident: "Gặp nạn",
  reported_time: "Giờ theo báo cáo", event: "Sự kiện", scene_start: "Bắt đầu cảnh",
  window_start: "Đầu kỳ", granule_start: "Bắt đầu sản phẩm",
};

export const relations: Record<string,string> = {
  operates: "vận hành", partOf: "thuộc", hasParticipant: "có sự tham gia của",
  participatesIn: "tham gia", locatedAt: "diễn ra tại", describes: "mô tả",
};

export const entityTypes: Record<string,string> = {
  Organization: "Tổ chức", Vessel: "Tàu", Activity: "Hoạt động", Event: "Sự kiện",
  Location: "Địa điểm", Facility: "Cơ sở", Country: "Quốc gia", PhysicalObject: "Vật thể",
  InformationObject: "Tài liệu",
};
