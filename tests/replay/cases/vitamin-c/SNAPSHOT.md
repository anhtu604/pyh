# Ảnh chụp uong-1-vien-c-sui-moi-ngay-tang-de-khang-hay-tu-nuoi-soi-can

- Slug `uong-1-vien-c-sui-moi-ngay-tang-de-khang-hay-tu-nuoi-soi-can`, revision `001`
- Thời điểm `2026-12-02T13:53:06.686713+00:00`, commit `2f177fb769417630d2854f235a27af32cb3b7a70`

Chờ dev lead sửa code: Dựng lại đúng các cảnh các cảnh needs_asset đang báo needs_asset (production_in_progress, library) bằng asset/component đã có trong `library/medanim/` và `video/src/anatomy/library.json`; không đặt subject mới.

File văn bản giữ nguyên byte, trừ hàng đợi được lọc theo slug. File lớn dùng XZ. Chỉ mục dựng và đường dẫn dài dùng tên lưu riêng trong replay.json. Replay khôi phục mtime và tạo stub rỗng cho media và tệp evidence chỉ lưu digest. Hàm SHA-256 trong test trả digest đo tại nguồn cho đúng stub còn nguyên. Hồ sơ duyệt và các phép đối chiếu digest giữ nguyên.
