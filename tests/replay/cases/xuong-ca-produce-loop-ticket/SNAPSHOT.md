# Ảnh chụp hoc-xuong-ca-nuot-ngay-nam-com-to-cach-chua-meo-hay-tu-day-x

- Slug `hoc-xuong-ca-nuot-ngay-nam-com-to-cach-chua-meo-hay-tu-day-x`, revision `002`
- Thời điểm `2026-12-03T02:36:57.691248+00:00`, commit `908ee8ca36ce54a68babd43cf5009cbcd1f64150`
- Station: `produce` / `repair` (trạng thái `production_in_progress`)
- Lý do blocked: `Chờ dev lead sửa code: Revision 002 lặp ở produce vì nhánh trả sớm của _produce_v2_inner coi bản dựng xem trước có contact sheet và báo cáo hình đã xử lý là có thể tái sử dụng, dù`
- Câu hỏi/phiếu đang mở: phiếu dev `hoc-xuong-ca-nuot-ngay-nam-com-to-cach-chua-meo-hay-tu-day-x-6f647c6fb6da.yaml` (`status: open`, `station: repair`, `code: legacy:vượt số bước`); không có câu hỏi bác sĩ

Triệu chứng thật: Revision 002 lặp vô ích ở `produce` đến khi vượt số bước do nhánh trả sớm trong `_produce_v2_inner` coi bản dựng xem trước có thể tái sử dụng. Bộ sửa chữa đã chuyển thành phiếu dev mở chờ dev lead sửa code.

File văn bản giữ nguyên byte, trừ hàng đợi được lọc theo slug. File lớn dùng XZ. Chỉ mục dựng và đường dẫn dài dùng tên lưu riêng trong replay.json. Replay khôi phục mtime và tạo stub rỗng cho media và tệp evidence chỉ lưu digest. Hàm SHA-256 trong test trả digest đo tại nguồn cho đúng stub còn nguyên. Hồ sơ duyệt và các phép đối chiếu digest giữ nguyên.
