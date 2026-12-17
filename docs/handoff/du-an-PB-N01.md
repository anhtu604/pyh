# PB-N01 · Than giải độc

Series Phản biện mẹo dân gian (PB). Mã `PB-D..` là video dài, `PB-N..` là video ngắn.
Danh sách series, desire hook và lý do chọn định dạng: `docs/content/2026-12-14-series-phan-bien-meo-dan-gian.md`.

## Dự án

- Slug: `dung-than-de-giai-doc-chua-benh-khi-nao-than-hoat-tinh-moi-co-ich`
- Định dạng: **ngắn**, bản dài ngắn nhất, tập trung clip TikTok 9:16. Distribution trong hàng đợi: `youtube_clips`.
- Thêm vào hàng đợi: 2026-12-14. Ghi chú cho người viết (định dạng, góc phản biện, desire hook,
  câu chốt) nằm ở `doctor_note` trong `topics/queue.yaml`.

## Ràng buộc nội dung

- Thứ tự mở đầu: câu phủ định mạnh → desire hook → một bằng chứng → câu chốt an toàn.
- Desire hook chỉ dùng mẫu "Gửi bạn" hoặc "Bạn có thể không?". Không bịa nhân vật, ca bệnh, lời
  chứng thực. Hook không hứa chữa khỏi.
- Không bịa nguồn; nguồn do agent nghiên cứu tìm qua Europe PMC.

## Nhật ký

- 2026-12-14: vào hàng đợi; xưởng nền đang chạy liên tục.

## Bước tiếp

- Xem trạng thái (`healthvideo status dung-than-de-giai-doc-chua-benh-khi-nao-than-hoat-tinh-moi-co-ich --json`), báo trong 5 dòng, rồi điều phối theo
  `docs/handoff/dieu-phoi-du-an.md`.

## Bàn giao từ cửa sổ cũ (2026-12-17 14:50)

- Rev 002 đã qua cổng y khoa lần 2 (bác sĩ duyệt 17/12): thêm N00 myth_quote "Uống than là giải sạch độc trong người." + S01 MythOpener bằng `step prepend-line` (FX.29), Trạm 07 ĐẠT lượt 3 (bác sĩ cấp 1 lượt).
- `renders/video.mp4` mới 14:11 (1080×1920, 460 s), S01 soi khung đúng (SAI đỏ ~2,5 s); chương sync 00:00…06:51. Visual review đã chạy 14:13–14:25 (`reviews/visual-review.yaml`, 1/3).
- Còn thiếu: clip `renders/clips/CL01.mp4`, `video-qa.json`, Trạm 12. Bước kế: `tools/run_one_step.py` khi không dự án nào đang dựng (lần 14:30 trả report rỗng, nghi GPU/khóa produce, FX.32); Trạm 12 có 1 lượt chấm lại ngoài ngân sách cho bản dựng mới.
- PB-N01 đang có `paused.yaml` (cửa sổ cũ tạm dừng vì xưởng nền 37920 bật lại khi app cập nhật 14:03). Lỗi đã báo: `topics/inbox/factory-errors/20261217-1300-PB-N01.md`, `20261217-1435-PB-N01.md`.
