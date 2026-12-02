# Ảnh chụp critic-no-result

- Slug `critic-no-result`, revision `001`
- Thời điểm `2026-12-02T13:43:23.902873+00:00`, commit `2f177fb`

Bước `script_review` kết thúc mà thiếu báo cáo. Ca kiểm lượt chấm sau khi CLI stub trả về thành công.

File văn bản giữ nguyên byte, trừ hàng đợi được lọc theo slug. File lớn dùng XZ. Chỉ mục dựng và đường dẫn dài dùng tên lưu riêng trong replay.json. Replay khôi phục mtime và tạo stub rỗng cho media theo replay.json. Hàm SHA-256 trong test trả digest đo tại nguồn cho đúng stub còn nguyên. Hồ sơ duyệt và các phép đối chiếu digest giữ nguyên.

Ca tổng hợp từ fixture kiểm thử trong repo.
