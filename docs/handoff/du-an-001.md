# PYH-001: Ăn gạo lứt muối mè để "bỏ đói" ung thư

Bàn giao ngày 2026-12-12, khoảng 09:30. Cửa sổ dự án làm theo `docs/handoff/dieu-phoi-du-an.md`.
Tên phiên: **`PYH-001 · Gạo lứt muối mè`**.

## Dự án

- Slug: `an-gao-lut-muoi-me-de-bo-doi-ung-thu-tu-chua-lanh-hay-tu-day`
- Revision đang làm: `004`
- Trạng thái: `production_in_progress`, đã qua cổng y khoa.
  - Đích kế tiếp là cổng duyệt video (`awaiting_video_review`).
  - Sau đó là đóng gói, rồi đăng khi bác sĩ yêu cầu.
- Bản dựng mới nhất: `revisions/004/renders/video.mp4`, dựng lúc 08:38, dài 8 phút 42 giây.

## Đã xong trong ngày 2026-12-12

- Bác sĩ yêu cầu "Đổi như S13": S14 và S15 đổi sơ đồ cũ "Cơ xương → Máu → Khối u"
  (`muscle_tumor_amino_acid_balance`) sang sơ đồ của S13 (`muscle_protein_turnover`). Lời đọc và
  claim giữ nguyên.
- Thay đổi đi qua `revise_production`. Mã băm của bản duyệt y khoa được đồng bộ theo đường chỉ đổi
  phần trình bày.
- Bản dựng 08:38 đã qua kiểm hình; kiểm hình không còn dừng an toàn ở S14/S15.

## Việc đang dở

- **Ngân sách kiểm hình:** đã dùng 6/6 lượt. Lượt cuối từ chối 4 hình:
  - S25: cái cân thiếu kim.
  - S31: hai bìa hồ sơ trống, không diễn đạt ý "dùng chung nghiên cứu nhưng đo hai nhóm kết cục
    khác nhau". Thêm ruy-băng sát mép.
  - S35 và S41: tay nhân vật bị cắt ở mép bàn.
- **Sửa 4 hình:** lúc 09:03 xưởng tự giao storyboard_director (`revise_product`) sửa 4 hình trên.
- **Kiểm hình lại:** lúc 09:23 lại có một lượt kiểm hình (agy). Cửa sổ sửa xưởng đang xem lượt này
  có hợp lệ không, vì ngân sách đã hết.
- **Xưởng nền đã dừng** theo yêu cầu bác sĩ, sau khi lượt kiểm này xong. Cửa sổ dự án bật lại
  bằng `healthvideo xuong --background` khi bắt đầu điều phối. Nếu bác sĩ chưa muốn chạy dự án
  khác, tạm dừng các dự án khác qua app trước.

## Điều cần nhớ

- Hình trình bày còn lỗi sau khi hết ngân sách kiểm thì hiện thành **cảnh báo** ở cổng video, không
  chặn dự án (quyết định 2026-12-10). Chỉ lỗi y khoa và bản dựng hỏng mới chặn.
- Agy kiểm hình hay quá giờ 900 giây, sau đó codex làm thay. Đây là lỗi đã biết; chỉ gửi lại cho
  cửa sổ sửa xưởng nếu codex cũng hỏng.
- Bác sĩ góp ý bằng chat trong app. Nếu bác sĩ nói rõ "không đổi claim" mà đề xuất vẫn là
  `edit_script`, thì đó là lỗi xưởng (đã sửa ở 6b7ac36). Không xác nhận đề xuất đó.
