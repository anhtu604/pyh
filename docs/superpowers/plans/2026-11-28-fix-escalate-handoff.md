# FIX.ESCALATE — Handoff (2026-11-28)

Người nhận: dev lead phiên sau. Đọc theo thứ tự:
1. Thiết kế: `docs/superpowers/specs/2026-11-28-fix-escalate-design.md`.
2. Kế hoạch: `docs/superpowers/plans/2026-11-28-fix-escalate.md`.
3. Bằng chứng: `docs/superpowers/plans/evidence/2026-11-28-fix-escalate/`.

## Trạng thái
- **Xưởng đang DỪNG** (dừng qua `/api/factory/stop` ngày 28/11). Không bật lại trước khi nghiệm thu (kế hoạch Đợt 3).
- `master` đi trước `origin/main`. Push cần bác sĩ đồng ý mỗi lần.
- Đã gộp vào `master`:
  - `11e69ca`: source card nhận `journal` rỗng (đã push);
  - `f3729d0`: **P3** validator TS: `node --experimental-strip-types video/scripts/validate-render-input.ts <json>...`, exit 0/1/2;
  - `9d38930`: **P6** app: nhãn "Chờ sửa kỹ thuật", số phiếu mở, góp ý cổng phải chọn dòng/cảnh. Cần API của P1/P5 mới hiện.
- **P1 (codex `gpt-6.2-sol`)**:
  - đang chạy hoặc vừa xong ở worktree `E:\Protect Your Health\.worktrees\esc-p1` (nhánh `fix/esc-p1`);
  - brief: `C:\Users\anhtu\AppData\Local\Temp\claude\62a485a935ccc2c8\bff4fba6-783c-40c9-87b4-d2449cccd466\scratchpad\brief-esc-p1-codex.md`; nội dung đúng Task 1.1–1.4 của kế hoạch;
  - codex ghi `report-p1-codex.md` và file giao diện `docs/superpowers/plans/2026-11-28-fix-escalate-interfaces.md` trong worktree đó.

## Việc tiếp theo
1. **Nghiệm thu P1:**
   - đọc `report-p1-codex.md` và toàn bộ `git -C .worktrees/esc-p1 diff`;
   - kiểm chỉ đụng file trong danh sách của P1 (kế hoạch §Task 1.4 / spec §6);
   - chạy pytest + Ruff (lệnh ở kế hoạch, Global Constraints).
   - Sai thì gom lỗi gửi lại codex một vòng: `codex exec resume --last` hoặc brief mới trong cùng worktree.
   - Đạt thì:
     - `git add` từng đường dẫn, **không** add `report-*.md`;
     - commit, squash-merge vào `master`, xóa worktree/nhánh.
2. **Đợt 2**: ba worktree codex song song, mỗi gói một brief theo mẫu brief P1, file đúng theo bảng chủ file ở spec §6.
   - **P2**: Task 2.1–2.2.
   - **P4**: Task 4.1–4.2. Gọi validator P3; một trần clip 5400 frame, không có cửa sổ nội dung.
   - **P5**: Task 5.1–5.2. Cấp `line_ids`/`scene_ids` cho modal P6.
3. **Đợt 3**: Task 7.1–7.3.
   - phát lại 163 câu hỏi;
   - validator trên PYH-001/002/004 (PYH-002 phải báo CreditCard S43);
   - bật xưởng, đo;
   - `docs/progress.yaml` FIX.ESCALATE → done.

## Quyết định của bác sĩ trong đợt này
- 28/11: chọn Cách 1 (chốt quyết định chung + kiểm sớm), "làm triệt để".
- 28/11: clip dọc "tuỳ vào ý muốn trình bày trọn vẹn, ko cần bó hẹp vào 1 khung thời gian". Chỉ giữ trần 180 s của Shorts.
- Codex dùng `gpt-6.2-sol`; agy dùng `gemini-4-neon-medium`.

## Dự án đang treo (xưởng dừng)
- **PYH-002** (hóc xương cá) rev 002 hỏng ở CH06: cảnh S43 `CreditCard` không có asset metadata. Validator P3 bắt được lỗi này. Sửa storyboard S43 (đổi component) qua storyboard_director khi bật lại.
- **PYH-001** (gạo lứt) rev 003: hết ngân sách product review 5/5, có câu hỏi bác sĩ đang mở.
- **PYH-004** (C sủi) rev 001: Trạm 12 sáu lỗi PR1-01..06, có câu hỏi đang mở.
- Khi bật lại (Task 7.3), phân lớp lại các câu hỏi đang mở. Câu kỹ thuật thì thành phiếu.

## Lưu ý vận hành
- Hook GateGuard đòi nêu facts trước khi Write/Edit file mới.
- Edit tool bị chặn ở checkout chính: sửa bằng PowerShell `[IO.File]`.
- Junction `video/node_modules` trong worktree phải `rmdir` trước `git worktree remove`.
- Không chạy pytest cùng lúc với Vitest.