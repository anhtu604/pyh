# Ảnh chụp uong-1-vien-c-sui-moi-ngay-tang-de-khang-hay-tu-nuoi-soi-can

- Slug `uong-1-vien-c-sui-moi-ngay-tang-de-khang-hay-tu-nuoi-soi-can`, revision `001`
- Thời điểm `2026-12-03T02:37:07.377187+00:00`, commit `908ee8ca36ce54a68babd43cf5009cbcd1f64150`
- Station: `revise_product` (trạng thái `production_in_progress`)
- Lý do blocked: `blocked.txt` không tồn tại (trạng thái `production_in_progress`, đang chờ phiếu dev mở)
- Câu hỏi/phiếu đang mở: phiếu dev `uong-1-vien-c-sui-moi-ngay-tang-de-khang-hay-tu-nuoi-soi-can-560108d2c7bc.yaml` (`status: open`, `station: revise_product`, `code: dispatch`, target `storyboard/storyboard.yaml`); không có câu hỏi bác sĩ

Triệu chứng thật: Dự án ở `production_in_progress` không còn `blocked.txt`, nhưng đang dừng vì còn phiếu dev mở cho lỗi dispatch ở bước `revise_product` trên `storyboard/storyboard.yaml`.

File văn bản giữ nguyên byte, trừ hàng đợi được lọc theo slug. File lớn dùng XZ. Chỉ mục dựng và đường dẫn dài dùng tên lưu riêng trong replay.json. Replay khôi phục mtime và tạo stub rỗng cho media và tệp evidence chỉ lưu digest. Hàm SHA-256 trong test trả digest đo tại nguồn cho đúng stub còn nguyên. Hồ sơ duyệt và các phép đối chiếu digest giữ nguyên.
