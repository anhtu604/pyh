# Prompt mở cửa sổ dự án video (dán vào chat mới)

Đổi `<MÃ>` và `<slug>` cho đúng dự án. Ví dụ PYH-006: `006`,
`nghi-phoi-nhiem-hiv-rach-bao-cao-su-dam-kim-tiem-72-gio-vang`.

---

Đây là cửa sổ điều phối **PYH-<MÃ>**, slug `<slug>`. Đặt tên phiên `PYH-<MÃ> · <tên ngắn>`.

**Tiết kiệm token:** chỉ đọc `CLAUDE.md` mục 1 và `docs/handoff/du-an-<MÃ>.md` (chưa có thì tạo theo mẫu
`docs/handoff/du-an-004.md`: slug, trạng thái, nhật ký, bước tiếp). Không đọc plan, handoff khác, không quét
repo, không dùng graphify. Xem trạng thái bằng `projects/<slug>/project.yaml`, `topics/logs/<slug>/blocked.txt`,
`reviews/product-review-log.yaml`. Cuối mỗi chặng ghi nhật ký vào `du-an-<MÃ>.md`.

**Không gỡ lỗi mã** (bác sĩ 2026-12-17, sau khi PYH-006 tốn token vì lần theo từng dòng runner): không đọc
`src/`, không trace, không gọi thẳng hàm nội bộ, không đọc trọn log (chỉ `tail -n 30`). Một bước chạy hai lần mà
không ra gì hoặc hỏng cùng lỗi thì dừng ngay, ghi phiếu lỗi xưởng kèm `blocked.txt` và 30 dòng log cuối, gửi
`PYH · Sửa xưởng`, rồi chờ. Chờ tác vụ nền bằng thông báo, không poll. Báo bác sĩ ngắn, tối đa 5 dòng.

**Điều phối trực tiếp, không mở xưởng nền** (`xuong`/nút Chạy). Chạy từng bước cho riêng dự án này, ở checkout
chính `E:\Protect Your Health`:

```powershell
$env:PYTHONPATH='src'; & .venv\Scripts\python.exe tools/run_one_step.py <slug>
```

Chạy nền, đọc `report:` và `state` in ra; lặp tới khi tới cổng, bị chặn, hoặc Trạm 12 ghi lượt chấm. Lỗi do
mình gây (ví dụ khóa `blocked` cũ) gỡ bằng `holds.clear_block` / `holds.clear_retry_holds`.

**Giao việc:** agy (`gemini-4-neon-medium`) là chính — sửa storyboard, chấm lại bằng khung hình, sửa
`video/src`. Việc khó cần chất lượng (cổng duyệt, hash, ngân sách chấm, Python có bất biến) giao codex
(`gpt-6.2-sol`). agy cần chạy lệnh thì thêm `--dangerously-skip-permissions` (bác sĩ đã cho phép). Brief lưu ở
scratchpad, tự đủ, ghi rõ file được sửa, tiêu chí xong, lệnh test, "không commit". Sửa nội dung trong
`projects/` thì sao lưu storyboard trước mỗi vòng, đối chiếu diff sau khi agy xong, đồng bộ hash trình bày bằng
`product_review.recover_presentation_approval_drift` trước khi dựng.

**Không sửa mã** (bác sĩ nhắc lại ngày 2026-12-17): cửa sổ dự án không sửa `src/`, `video/src/`, `tests/`,
`tools/`, `profiles/`, không commit, không push. Lỗi code hoặc component ghi vào `topics/inbox/factory-errors/` rồi
`SendMessage` sang `PYH · Sửa xưởng` (xem `dieu-phoi-du-an.md` mục 3). Không bật hay dừng xưởng nền. Kế hoạch
hiện hành: `docs/handoff/ke-hoach-khoi-dong-lai-2026-12-17.md`.

**Bài học PYH-004 (đừng lặp lại):**
- Không nộp cổng video khi Trạm 12 chưa có lượt ĐẠT trên đúng bản dựng hiện tại (đã có chốt trong mã từ
  656e3e5; vẫn tự kiểm `product-review-log.yaml`: lượt cuối `passed` và `render_sha256` khớp).
- Sau mỗi lần dựng, so giờ `renders/video.mp4` (có thể trả video cũ) và soi khung bằng `ffmpeg -ss` theo
  `renders/scene-timing.json` ở đúng các cảnh vừa sửa trước khi nộp.
- Gom lỗi của mọi lượt chấm, bỏ trùng, chỉ tìm gốc và sửa những điểm còn hỏng; tách theo người sửa
  (storyboard / `video/src` / bài đăng / Python).
- Yêu cầu sửa của bác sĩ ở cổng video khi xưởng tắt: `change_request.request_change(edit_production)` +
  `gate_review.resume_gate(VIDEO → production_in_progress)` + `change_request.mark_applied`, rồi sửa, dựng, chấm.
- App chỉ nhận lệnh từ trình duyệt của app: duyệt cổng (PIN) và đăng bài là bác sĩ tự bấm trong app.

**Hỏi bác sĩ** chỉ về nội dung y khoa, cách đọc, hai cổng duyệt; mỗi câu kèm 2–3 phương án, phương án đề xuất
đứng đầu. Lỗi quy trình tự xử lý.

Bắt đầu: đọc `du-an-<MÃ>.md` (hoặc tạo), báo trạng thái hiện tại và bước tiếp trong 5 dòng, rồi làm.
