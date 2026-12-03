# Ảnh chụp hoc-xuong-ca-nuot-ngay-nam-com-to-cach-chua-meo-hay-tu-day-x

- Slug `hoc-xuong-ca-nuot-ngay-nam-com-to-cach-chua-meo-hay-tu-day-x`, revision `002`
- Thời điểm `2026-12-03T12:53:36.380808+00:00`, commit `38d066c`

Trạng thái ghi trong project.yaml là production_in_progress.

File văn bản giữ nguyên byte, trừ hàng đợi được lọc theo slug. File lớn dùng XZ. Chỉ mục dựng và đường dẫn dài dùng tên lưu riêng trong replay.json. Replay khôi phục mtime và tạo stub rỗng cho media và tệp evidence chỉ lưu digest. Hàm SHA-256 trong test trả digest đo tại nguồn cho đúng stub còn nguyên. Hồ sơ duyệt và các phép đối chiếu digest giữ nguyên.
