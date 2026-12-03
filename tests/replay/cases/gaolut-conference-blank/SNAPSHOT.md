# Ảnh chụp an-gao-lut-muoi-me-de-bo-doi-ung-thu-tu-chua-lanh-hay-tu-day

- Slug `an-gao-lut-muoi-me-de-bo-doi-ung-thu-tu-chua-lanh-hay-tu-day`, revision `003`
- Thời điểm `2026-12-03T08:14:15.125720+00:00`, commit `1158dfe208501147bb08b4b723b4456f1bd2dc68`

Trạng thái ghi trong project.yaml là production_in_progress.

File văn bản giữ nguyên byte, trừ hàng đợi được lọc theo slug. File lớn dùng XZ. Chỉ mục dựng và đường dẫn dài dùng tên lưu riêng trong replay.json. Replay khôi phục mtime và tạo stub rỗng cho media và tệp evidence chỉ lưu digest. Hàm SHA-256 trong test trả digest đo tại nguồn cho đúng stub còn nguyên. Hồ sơ duyệt và các phép đối chiếu digest giữ nguyên.

Ca phát lại FIX.LIVE5 giữ các tệp của revision 003 và lược các revision trước.
