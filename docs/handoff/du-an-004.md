# PYH-004 · C sủi mỗi ngày

Cửa sổ dự án chỉ đọc file này (không cần đọc toàn bộ CLAUDE.md, plan hay handoff khác).

- Slug: `uong-1-vien-c-sui-moi-ngay-tang-de-khang-hay-tu-nuoi-soi-can`, revision `001`
- Trạng thái: `production_in_progress` (cổng y khoa đã qua). Dự án `paused.yaml` từ 12/12:
  điều phối trực tiếp, không qua xưởng nền (xưởng tắt).
- Cách chạy bước dựng: `healthvideo produce projects/<slug> --tts auto`, log ra
  `topics/logs/<slug>/<ngày>-produce-direct.log`.
- Bác sĩ 2026-12-13: không mở xưởng; điều phối trực tiếp trong cửa sổ dự án (gọi hàm/lệnh từng bước).
- Giao việc: agy (Neon) mặc định; codex chỉ việc khó cần chất lượng. Lỗi code gửi `PYH · Sửa xưởng`.

## Nhật ký

- 2026-12-12: bác sĩ chấm bản dựng (PR8-02…PR8-14). storyboard_director sửa S03–S34: nhãn tầng
  tiếng Việt, bỏ ảnh lặp, thêm 25 ảnh minh họa mới (D1 chữ thuần 45% → 3%); `revise_product`
  đạt. Phần ở `video/src/` (ZoomChain, phụ đề 9:16, màu oxalat, ảnh bìa) đã sửa ở 3D.33.
  Dựng lại chặn vì hết trần 90 lượt tạo ảnh/ngày của agy.
- 2026-12-13 14:45: chạy lại `produce` (trần ảnh đã sang ngày mới). 14:52 dựng xong: video 5:53,
  CL01 1:55, CL02 2:09, giọng Vibi bác sĩ; video-qa, motion, phát âm đạt (cảnh báo: mascot >35%,
  đứng hình 232.6–235.9 s). `next_product_action` = `submit_video` → đã nộp, trạng thái
  `awaiting_video_review`.
- 15:05 bác sĩ: đổi "Q1:…Q4:" thành "Câu 1:…4:". Đường làm khi xưởng tắt: `change_request.request_change`
  (edit_production) + `gate_review.resume_gate(VIDEO → production_in_progress)` + `mark_applied`; agy sửa
  9 dòng (storyboard.yaml + parts S31–S34); `recover_presentation_approval_drift`; `produce`; kiểm
  `next_product_action` = `submit_video` rồi `submit_video`. 15:21 dựng xong, nộp lại `awaiting_video_review`.
- 15:40 bác sĩ nhắc: chấm sản phẩm 10/10 lần đều CHƯA ĐẠT (hết lượt); bản 13/12 chưa được chấm lại mà
  `next_product_action` vẫn trả `submit_video` (nghi lỗi xưởng). Đang giao agy chấm lại 10 lỗi lần 10
  trên bản mới → `scratchpad/pyh004/rereview.md`. Bác sĩ chưa nên duyệt video cho tới khi chấm lại đạt.
- Lỗi còn mở sau lần chấm 10 (gộp từ PR1-xx lần 1–7): PR8-02 S19–S21 ReferenceDistribution;
  PR8-03 S04 hình không khớp lời (hệ tiết niệu); PR8-05 nhãn ZoomChain bị cắt cuối S04; PR8-06 nhãn tầng
  tiếng Anh/nhỏ; PR8-07 S04 sơ đồ tĩnh hiện sẵn 3 nhãn; PR8-08 S16–S18, S24 sơ đồ tĩnh lặp; PR8-09 mốc
  chương trong mô tả; PR8-10 ảnh bìa thiếu mascot + gradient; PR8-11 phụ đề 9:16 tô vàng từng từ;
  PR8-14 lệch chuẩn phong cách (màu oxalat đỏ…). Chi tiết: `scratchpad/pyh004/all-issues.yaml`.
- 17:00 sửa mã (master 9feb5d3): 656e3e5 không nộp bản chưa qua Trạm 12 (mỗi bản dựng mới sau khi cạn
  được một lượt kiểm lại); 042ef69 trang trình bày đổi tiêu đề theo cảnh, ý/CHỐT không hiện trước cảnh,
  thanh tầng đúng nhịp. Chạy từng bước bằng `scratchpad/pyh004/step_one.py` (gọi `runner._run_topic` once,
  nạp `.env`, tạm bỏ `paused.yaml`). 17:36 dựng lại; Trạm 12 lượt 11 ĐẠT (điểm 8–9); nộp
  `awaiting_video_review`. Cảnh báo còn: PR11-01 S29 dùng ảnh bàn rau của S28 thay vì
  `s29-supplement-bottle-calendar.png`; PR11-02 thẻ nguồn S35 "Trang 1/2" không thấy trang 2; PR11-03 khung
  trống <0,4 s ở vài điểm wipe; PR11-05 S01 thiếu mascot. Thẻ "Câu 2" (S32) trống thân ~3 s.
- 2026-12-13 tối: bác sĩ duyệt video; `healthvideo package` → `packaged`, gói ở `revisions/001/publish/`
  (video.mp4, clips/, thumbnail.png, posts.md, caption.txt, subtitles.vi.srt, sources.md). Chưa đăng; chỉ đăng
  khi bác sĩ yêu cầu.
- Còn để ý: sơ đồ vitamin C → oxalat lặp ~6 lần; mascot >35%.

## Bước tiếp

1. Chờ bác sĩ duyệt video trong app (PIN do bác sĩ nhập). Góp ý → gửi qua chat app, tách theo
   người sửa: storyboard → agy; `video/src` → cửa sổ sửa xưởng.
2. Duyệt xong → xưởng/`package` đóng gói; đăng chỉ khi bác sĩ yêu cầu.
3. Bẫy: sau mỗi lần `produce`, so giờ `renders/video.mp4` (có thể trả video cũ); lệnh dựng
   `produce --tts auto` ra giọng Vibi theo `profiles/voice.yaml`.
