# Ảnh chụp an-gao-lut-muoi-me-de-bo-doi-ung-thu-tu-chua-lanh-hay-tu-day

- Slug `an-gao-lut-muoi-me-de-bo-doi-ung-thu-tu-chua-lanh-hay-tu-day`, revision `003`
- Thời điểm `2026-12-03T02:36:40.759709+00:00`, commit `908ee8ca36ce54a68babd43cf5009cbcd1f64150`
- Station: `product_review` (trạng thái `production_in_progress`; bộ canh `/api/state` báo `stalls.kind: dung_yen`, `station: produce` từ `2026-12-02T16:36:08+00:00`)
- Lý do blocked: `agent omniroute thất bại ở bước product_review` (log `20261202T165119786548-omniroute.log`)
- Câu hỏi/phiếu đang mở: không có câu hỏi bác sĩ và không có phiếu dev mở

Triệu chứng thật: Dự án ở `production_in_progress` bị chặn do agent `omniroute` thất bại ở bước `product_review`, hẹn thử lại lúc `2026-12-02T16:58:31+00:00` nhưng xưởng dừng nên bộ canh báo đứng yên (`dung_yen`). Không có phiếu dev hay câu hỏi bác sĩ nào đang mở.

File văn bản giữ nguyên byte, trừ hàng đợi được lọc theo slug. File lớn dùng XZ. Chỉ mục dựng và đường dẫn dài dùng tên lưu riêng trong replay.json. Replay khôi phục mtime và tạo stub rỗng cho media và tệp evidence chỉ lưu digest. Hàm SHA-256 trong test trả digest đo tại nguồn cho đúng stub còn nguyên. Hồ sơ duyệt và các phép đối chiếu digest giữ nguyên.
