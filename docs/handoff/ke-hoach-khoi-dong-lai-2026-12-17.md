# Kế hoạch khởi động lại sau tạm dừng 2026-12-17

Tiếp theo `tam-dung-2026-12-17.md`. Giữ đúng mô hình cửa sổ bác sĩ chọn ngày 2026-12-12, nhắc lại ngày 2026-12-17.

## 1. Hai loại cửa sổ, không lấn sang nhau

| | Cửa sổ dự án `PYH-<mã> · <tên>` | Cửa sổ `PYH · Sửa xưởng` |
| --- | --- | --- |
| Số lượng | Mỗi dự án một cửa sổ; chạy cùng lúc **tối đa 2** (quota agy/codex, trần ảnh mỗi ngày) | Đúng một |
| Được làm | Chạy từng bước bằng `tools/run_one_step.py <slug>`; sửa nội dung trong `projects/<slug>/` (kịch bản trước cổng, storyboard); giao agy/codex việc nội dung; hỏi bác sĩ câu y khoa, cách đọc; báo cổng duyệt | Sửa `src/`, `video/src/`, `tests/`, `tools/`, `profiles/`; merge vào `master`; đóng phiếu dev; dọn worktree; commit `docs/handoff/*` |
| Không làm | Sửa code, commit, push, bật/dừng xưởng nền, điều phối dự án khác | Điều phối dự án, sửa nội dung dự án, trả lời thay bác sĩ |
| Ghi chép | Nhật ký trong `docs/handoff/du-an-<mã>.md` | `docs/handoff/sua-xuong.md`, `docs/progress.yaml` |
| Đọc gì | `CLAUDE.md` mục 1, `prompt-cua-so-du-an.md`, `du-an-<mã>.md` | `CLAUDE.md` mục 1 và 3, `sua-xuong.md`, file này |

Cách hai bên liên lạc:

- Lỗi xưởng đi một chiều: cửa sổ dự án ghi `topics/inbox/factory-errors/<thời gian>-<mã>.md` rồi `SendMessage`
  sang `PYH · Sửa xưởng`. Cửa sổ sửa xưởng trả lời bằng commit và việc cần làm tiếp ("thử lại bước", "tiếp tục").
- Đổi `video/src` làm mọi dự án dựng lại. Trước khi merge, cửa sổ sửa xưởng báo các cửa sổ dự án đang ở bước
  dựng hoặc chờ cổng video. Chỉ merge khi không dự án nào đang ở giữa "dựng xong" và "bác sĩ duyệt video".
- **Xưởng nền (`xuong`) và dev-loop tắt suốt giai đoạn này.** Mỗi cửa sổ dự án chạy dự án của mình từng bước.
  Nhờ vậy PYH-007 và PB-N01 (chưa có cờ tạm dừng riêng) không tự chạy.

## 2. Bác sĩ quyết một lần, trước giai đoạn 1

1. Push 19 commit `master` lên `origin/main`: (a) push ngay (đề xuất); (b) để sau.
2. PYH-007 đã hết 5/5 lượt chấm kịch bản: (a) cấp thêm 2 lượt để sửa SR1-09 ở S17, S32, S33 (đề xuất);
   (b) chấp nhận bản hiện tại.
3. Sửa ZoomChain/R5ShotScene PR8-05/06/07 và màu #D8574B PR8-14 (đổi `video/src`): (a) làm ở giai đoạn 3,
   sau khi PYH-006 qua cổng video (đề xuất); (b) làm ngay, chấp nhận PYH-006 dựng lại.
4. Dọn khoảng 90 worktree: (a) cửa sổ sửa xưởng lập danh sách để bác sĩ duyệt (đề xuất); (b) chưa dọn.

**Bác sĩ trả lời ngày 2026-12-17: chọn (a) cả 4 câu.** Đã push `master` lên `origin/main` cùng ngày.

## 3. Giai đoạn 1: ba cửa sổ chạy song song

**`PYH · Sửa xưởng`**, theo thứ tự:

1. Phiếu `…-b31f825f5044` (`PermissionError` khóa file log render của PYH-006). PYH-006 sắp dựng lại nên việc
   này đi đầu. Tìm gốc: hai tiến trình cùng ghi một log, hay log còn bị app hoặc tiến trình mồ côi giữ.
2. FX.24: giao lại agy `gemini-4-neon-xhigh` bằng brief cũ, nhánh `fix/fx24-action-frames`, worktree
   `E:\pyh-fx24`. Nghiệm thu trên FX.16 và FX.18b S21–S24.
3. Ba việc còn treo ở `sua-xuong.md` mục 4: agy treo 900 s khi kiểm hình; lượt kiểm hình chạy sau khi hết
   ngân sách; part S13–S15 của PYH-001 còn subject cũ.
4. Dọn `progress.yaml`: kiểm 3D.6, 3D.41, 3D.48 rồi chuyển `done`; viết lại note của 4.2 và 4.3.
5. Dọn worktree theo danh sách bác sĩ đã duyệt (`rmdir` junction `node_modules` trước).

**`PYH-006 · Phơi nhiễm HIV`** (gần đích nhất):

1. Trả 46 shot `kind: story` đang ScaleChain rỗng về StoryShot, dùng `visual_assets` sẵn có. Đây là sửa trình
   bày sau cổng y khoa, không đổi lời, làm được ngay mà không cần chờ phiếu khóa log.
2. Dựng lại sau khi cửa sổ sửa xưởng báo đã sửa phiếu khóa log. Soi khung các cảnh vừa sửa.
3. Duyệt sản phẩm, Trạm 12 ĐẠT trên đúng bản dựng, rồi báo bác sĩ duyệt video.

**`PB-N01 · Than giải độc`**:

1. Sửa kịch bản theo MythOpener (FX.23), quay lại cổng y khoa, báo bác sĩ duyệt.
2. Sau cổng y khoa: dựng, kiểm, Trạm 12, cổng video.

## 4. Giai đoạn 2: lần lượt từng dự án, tối đa 2 cửa sổ cùng lúc

Mở cửa sổ mới khi một trong hai cửa sổ đang chạy tới cổng chờ bác sĩ, hoặc đã xong.

1. PYH-007, theo quyết định 2 ở mục 2. File bàn giao: `du-an-007.md`.
2. PB-N02: thêm MythOpener rồi nộp cổng y khoa, dùng lại bài học của PB-N01.
3. PB-D01, PB-D02, PB-D03 (đã `evidence_ready`, chờ viết kịch bản), rồi PB-N03.

## 5. Giai đoạn 3: thay đổi `video/src` dùng chung

Cửa sổ sửa xưởng làm các mục `status: ready` trong `topics/feedback.yaml` (PR8-05/06/07, PR8-14). Merge
theo luật ở mục 1: sau khi PYH-006 qua cổng video, trước khi dự án kế tiếp dựng.

## 6. Giai đoạn 4: xem lại việc bật xưởng nền

Chỉ đề xuất với bác sĩ khi đủ ba điều kiện: một dự án đi từ hàng đợi tới `packaged` mà không phát sinh lỗi
xưởng mới; hộp thư lỗi trống; FX.24 và phiếu khóa log đã đóng. Dev-loop bật sau xưởng nền, theo `sua-xuong.md`.

## 7. Việc riêng của bác sĩ

PYH-001 đến PYH-004 đã `packaged`. Bác sĩ đăng trong app khi muốn, không cần mở cửa sổ nào.
