# Ảnh chụp uong-1-vien-c-sui-moi-ngay-tang-de-khang-hay-tu-nuoi-soi-can

- Slug `uong-1-vien-c-sui-moi-ngay-tang-de-khang-hay-tu-nuoi-soi-can`, revision `001`
- Thời điểm `2026-12-03T07:23:00.890317+00:00`, commit `f5504761c997f5527bb4eb6aca4b7381119ec866`

Trạng thái ghi trong project.yaml là production_in_progress.

Ảnh chụp lấy sau khi phiếu `f91d43e4a5ce` đã mở. Để phát lại thời điểm
dispatcher chọn việc, test bỏ phiếu và hướng dẫn ghi sau câu trả lời trên bản
sao tạm, phục hồi hold `needs_attention` từ journal và đối chiếu khóa sự cố
tính từ storyboard với `input_hash` của phiếu. Câu trả lời `dq-ebf49e1335bf`
và biên nhận đã tiêu thụ quyết định được lấy từ bản chụp.

File văn bản giữ nguyên byte, trừ hàng đợi được lọc theo slug. File lớn dùng XZ. Chỉ mục dựng và đường dẫn dài dùng tên lưu riêng trong replay.json. Replay khôi phục mtime và tạo stub rỗng cho media và tệp evidence chỉ lưu digest. Hàm SHA-256 trong test trả digest đo tại nguồn cho đúng stub còn nguyên. Hồ sơ duyệt và các phép đối chiếu digest giữ nguyên.
