# Ảnh chụp uong-1-vien-c-sui-moi-ngay-tang-de-khang-hay-tu-nuoi-soi-can

- Slug `uong-1-vien-c-sui-moi-ngay-tang-de-khang-hay-tu-nuoi-soi-can`, revision `001`
- Thời điểm `2026-12-04T01:11:19.861551+00:00`, commit `d97f4352f2d69bb6b62eb06dfde9e477c1ca7d39`

Trạng thái ghi trong project.yaml là production_in_progress.

File văn bản giữ nguyên byte, trừ hàng đợi được lọc theo slug. File lớn dùng XZ. Chỉ mục dựng và đường dẫn dài dùng tên lưu riêng trong replay.json. Replay khôi phục mtime và tạo stub rỗng cho media và tệp evidence chỉ lưu digest. Hàm SHA-256 trong test trả digest đo tại nguồn cho đúng stub còn nguyên. Hồ sơ duyệt và các phép đối chiếu digest giữ nguyên.
