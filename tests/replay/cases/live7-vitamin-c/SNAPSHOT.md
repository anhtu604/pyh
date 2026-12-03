# Ảnh chụp uong-1-vien-c-sui-moi-ngay-tang-de-khang-hay-tu-nuoi-soi-can

- Slug `uong-1-vien-c-sui-moi-ngay-tang-de-khang-hay-tu-nuoi-soi-can`, revision `001`
- Thời điểm `2026-12-03T12:53:36.381000+00:00`, commit `38d066c`

Trạng thái ghi trong project.yaml là production_in_progress.

File văn bản giữ nguyên byte, trừ hàng đợi được lọc theo slug. File lớn dùng XZ. Chỉ mục dựng và đường dẫn dài dùng tên lưu riêng trong replay.json. Replay khôi phục mtime và tạo stub rỗng cho media và tệp evidence chỉ lưu digest. Hàm SHA-256 trong test trả digest đo tại nguồn cho đúng stub còn nguyên. Hồ sơ duyệt và các phép đối chiếu digest giữ nguyên.
