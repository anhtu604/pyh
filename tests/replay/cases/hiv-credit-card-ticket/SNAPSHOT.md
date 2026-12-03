# Ảnh chụp nghi-phoi-nhiem-hiv-rach-bao-cao-su-dam-kim-tiem-72-gio-vang

- Slug `nghi-phoi-nhiem-hiv-rach-bao-cao-su-dam-kim-tiem-72-gio-vang`, revision `001`
- Thời điểm `2026-12-03T02:37:05.806500+00:00`, commit `908ee8ca36ce54a68babd43cf5009cbcd1f64150`
- Station: `storyboard_design` (trạng thái `draft_ready`)
- Lý do blocked: `Chờ dev lead sửa code: Phiếu repair-5ed2ee43023f9e0b, revision 001. Bộ kiểm toàn storyboard từ chối đúng shot CreditCard ở S89/S89_SH01 vì shot không tham chiếu asset và bộ dựng không`
- Câu hỏi/phiếu đang mở: phiếu dev `nghi-phoi-nhiem-hiv-rach-bao-cao-su-dam-kim-tiem-72-gio-vang-604b61dd80c4.yaml` (`status: open`, `station: storyboard_design`, `code: runner.blocked`); không có câu hỏi bác sĩ

Triệu chứng thật: Revision 001 bị chặn ở `storyboard_design` vì shot `CreditCard` tại `S89/S89_SH01` thiếu metadata asset cần thiết. Khác với ảnh chụp cũ `cases/hiv` (dừng im lặng ở hold cũ), bản hiện tại đã có phiếu dev mở chờ dev lead sửa code.

File văn bản giữ nguyên byte, trừ hàng đợi được lọc theo slug. File lớn dùng XZ. Chỉ mục dựng và đường dẫn dài dùng tên lưu riêng trong replay.json. Replay khôi phục mtime và tạo stub rỗng cho media và tệp evidence chỉ lưu digest. Hàm SHA-256 trong test trả digest đo tại nguồn cho đúng stub còn nguyên. Hồ sơ duyệt và các phép đối chiếu digest giữ nguyên.
