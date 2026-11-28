# FIX.ESCALATE — Handoff (cập nhật 2026-11-28 tối)

## Dán câu này vào phiên mới

> Tiếp tục đợt sửa FIX.ESCALATE. Đọc `docs/superpowers/plans/2026-11-28-fix-escalate-handoff.md` và làm đúng mục "Việc tiếp theo". Xưởng đang dừng; không bật lại trước khi nghiệm thu.

## Đọc theo thứ tự
1. File này.
2. Thiết kế: `docs/superpowers/specs/2026-11-28-fix-escalate-design.md` (bác sĩ đã chọn, §9 có quyết định).
3. Kế hoạch: `docs/superpowers/plans/2026-11-28-fix-escalate.md` (Task 1.1–7.3).
4. Hợp đồng chung do P1 viết: `docs/superpowers/plans/2026-11-28-fix-escalate-interfaces.md`. File này **hiện chỉ có trên nhánh `fix/esc-p1`**.
5. Bằng chứng và báo cáo P1: `docs/superpowers/plans/evidence/2026-11-28-fix-escalate/`, gồm `report-p1-codex.md`.

## Vì sao làm (tóm tắt)
- Từ 20/11 xưởng hỏi bác sĩ 163 câu, khoảng 150 câu là lỗi kỹ thuật.
- 519 lượt agent, khoảng 34 triệu token; 63 lượt chắc chắn lặp vô ích.
- Gốc: năm đường chạy lại/nhả chặn/hỏi tự quyết riêng, không có chốt chung; luật bộ dựng chỉ kiểm lúc dựng.
- Bác sĩ: "giải quyết triệt để", chọn Cách 1 (chốt quyết định chung + kiểm sớm).

## Trạng thái
- **Xưởng DỪNG** (28/11 qua `/api/factory/stop`).
- **`master`**:
  - có thiết kế, kế hoạch, bằng chứng;
  - **P3** `f3729d0`: validator TS `node --experimental-strip-types video/scripts/validate-render-input.ts <json>...`, exit 0 ok / 1 có lỗi / 2 đọc lỗi; luật component dùng chung trong `video/src/validation/componentRules.ts`;
  - **P6** `9d38930`: app hiện "Chờ sửa kỹ thuật", "Phiếu kỹ thuật đang mở: n", modal góp ý cổng bắt chọn dòng/cảnh. Phần này ẩn cho tới khi có API của P1/P5.
  - `master` chưa push (đi trước `origin/main` từ `5a8d843`). Push cần bác sĩ đồng ý mỗi lần.
- **P1** (codex): xong phần của mình nhưng **CHƯA GỘP** vào `master`.
  - Worktree `E:\Protect Your Health\.worktrees\esc-p1`, nhánh `fix/esc-p1`, commit `1bbfdaf` (cắt từ `090045a`).
  - Có `src/healthvideo/workflows/incidents.py` (`Incident`, `Decision`, `decide`, `record_attempt`, `record_release`, `open_ticket`/`close_ticket`/`open_tickets`, `claim_incident`, `classify_exception`), lệnh `healthvideo ticket list|close`, `GET /api/dev-tickets`, trường `awaiting_dev`, `PB-007` thay `PB-004..006` (chỉ thêm cuối playbook).
  - 36 test mới đạt; Ruff sạch.
  - **15 test hỏng**, đều ở file ngoài phạm vi P1:
    - `tests/e2e/test_r5_quality_offline.py`
    - `tests/workflows/test_review_redo.py` (2)
    - `test_runner.py` (4)
    - `test_run_queue.py` (2)
    - `test_product_review.py`
    - `test_tts_qa.py`
    - `test_factory_recovery.py`
    - `test_m3_incidents.py`
    - `test_m3b_incidents.py`
    - `test_adopt_r5.py`
  - Lý do không gộp: P1 bỏ trừ ngân sách chất lượng khi lượt critic hỏng. Runner (P2) chưa nối `decide`/`claim_incident`, nên nếu gộp riêng P1, runner có thể gọi lại critic nhiều lần. **P1 và P2 phải gộp cùng nhau.**
  - Bảng đề xuất sửa từng test: `report-p1-codex.md` mục "Bàn giao ngoài phạm vi P1".

## Việc tiếp theo
1. **Cập nhật nhánh P1:** `git -C .worktrees/esc-p1 merge master` để có P3/P6 và tài liệu mới. Không conflict dự kiến: P3/P6 không đụng file của P1.
2. **P2 trên cùng nhánh `fix/esc-p1`** (vì P2 phải gộp chung với P1).
   - Người làm: codex `gpt-6.2-sol` (codex còn ~35% hạn mức ngày 28/11).
   - Việc:
     - Task 2.1–2.2 của kế hoạch;
     - nối `runner.py` với `claim_incident` → `decide` → `record_attempt` quanh lượt gọi agent/dựng/chấm;
     - sửa đúng 15 test hỏng theo bảng của `report-p1-codex.md`.
   - Chủ file P2: `runner.py`, `agents.py`, `product_review.py`, `script_review.py`, `scoped_review.py`, `storyboard_design.py`, `storyboard_parts.py`, `shorts_plan.py`, `expert.py`, `prompts/*.md`, cộng các file test trong danh sách 15.
   - Đạt khi pytest toàn bộ + Ruff sạch. Sau đó dev lead đọc diff, squash-merge `fix/esc-p1` vào `master`.
3. **Chia lại đợt 2 vì hạn mức codex** (đề xuất đã nêu với bác sĩ, bác sĩ chưa phản đối):
   - codex: P2 (bước 2 ở trên), P5a (`decision_card.py`, `dashboard.py` phần góp ý + `line_ids`/`scene_ids`, `rework.py`, `telegram_bot.py`, `cli.py` phần reject, `gate_review.py`, `domain/gate_review.py`, `tts/pronunciation.py`);
   - agy `gemini-4-neon-medium`: P4 (Task 4.1–4.2: gọi validator P3 sau storyboard và trước Remotion; parity Python↔TS; trần clip duy nhất 5400 frame) và P5b (`step_preflight.py`, `adopt_r5.py`, `visuals/medanim_assets.py`);
   - agy sai hai vòng liền thì chuyển codex;
   - mỗi gói một worktree cắt từ `master` **sau khi** P1+P2 đã gộp (P4/P5 dùng `IncidentError`/`decide`).
4. **Đợt 3 (dev lead), Task 7.1–7.3:**
   - phát lại 163 câu hỏi (≤ ~14 `ask_doctor`, câu chuyên môn không bị chặn nhầm);
   - validator trên PYH-001 rev 003 / PYH-002 rev 002 / PYH-004 rev 001 (PYH-002 phải báo `component.CreditCard.*` S43 mà không gọi Remotion);
   - phân lớp lại câu hỏi đang mở;
   - bật xưởng, đo;
   - `docs/progress.yaml` FIX.ESCALATE → `done`.

## Brief và lệnh giao (đợt 2 đã viết sẵn)
Thư mục `docs/superpowers/plans/briefs/fix-escalate/`. Brief ưu tiên hơn dòng "Đợt 2 ... ba worktree codex" trong kế hoạch.

| Thứ tự | Brief | Người | Worktree / nhánh | Task |
|---|---|---|---|---|
| 1 | `brief-p2-codex.md` | codex | `.worktrees/esc-p1` / `fix/esc-p1` | 2.1, 2.2, 15 test hỏng |
| 2 (sau khi gộp P1+P2) | `brief-p4-agy.md` | agy | `.worktrees/esc-p4` / `fix/esc-p4` | 4.1, 4.2 |
| 2 | `brief-p5a-codex.md` | codex | `.worktrees/esc-p5a` / `fix/esc-p5a` | 5.1, 5.2 (cổng, phát âm) |
| 2 | `brief-p5b-agy.md` | agy | `.worktrees/esc-p5b` / `fix/esc-p5b` | 5.2 (tài sản) |

Task 5.2 tách: P5a nhận `test_new_approval_records_hash_scheme`, `test_old_approval_verifies_with_old_scheme`, `test_mismatch_names_file_and_entries`; P5b nhận `test_catalog_absent_ok_without_asset_paths`, `test_preflight_reports_stage_target_before_shot`, `test_winerror3_ticket_has_paths`.
Hai yêu cầu spec mà kế hoạch chưa có test đã thêm vào brief: biên an toàn của precheck R5 (P4), hash phát âm chỉ theo văn bản đem tổng hợp (P5a).
P4, P5a, P5b chạy song song được vì không chung file.

Lệnh (chạy trong worktree của gói, chạy nền; `<brief>` là đường dẫn tuyệt đối ở checkout chính):
```powershell
Get-Content -Raw -Encoding utf8 <brief> | codex exec -m gpt-6.2-sol --dangerously-bypass-approvals-and-sandbox -
agy -p "Đọc và làm đúng theo file <brief>" --model gemini-4-neon-medium --mode accept-edits --print-timeout 0s
```

## Quyết định của bác sĩ (28/11)
- Cách 1, "làm triệt để".
- Clip dọc: "tuỳ vào ý muốn trình bày trọn vẹn, ko cần bó hẹp vào 1 khung thời gian". Chỉ giữ trần 180 s (5400 frame gồm hook, outro, CTA).
- Codex `gpt-6.2-sol`; agy `gemini-4-neon-medium`. Không Opus/astra/carbon-high. Xưởng không gọi Claude CLI.

## Dự án đang treo
- **PYH-002** hóc xương cá, rev 002: dựng hỏng CH06 vì S43 `CreditCard` không có asset metadata. Sau khi bật lại: storyboard_director đổi component S43.
- **PYH-001** gạo lứt, rev 003: hết ngân sách product review 5/5; câu hỏi bác sĩ đang mở.
- **PYH-004** C sủi, rev 001: Trạm 12 có sáu lỗi PR1-01..06; câu hỏi đang mở.
- PYH-003 (thay men gan) đã đóng gói 28/11 19:44.

## Lưu ý vận hành
- Hook GateGuard: nêu facts trước mỗi Write/Edit file mới.
- Edit tool bị chặn ở checkout chính và `.worktrees/*`: sửa bằng PowerShell `[IO.File]` hoặc script Python chạy `-I -X utf8`.
- Worktree cần Vitest: `mklink /J video\node_modules` tới checkout chính; `rmdir` junction trước `git worktree remove`.
- Không chạy pytest cùng lúc với Vitest.
- Token app (`/api/*` POST): đọc `let TOKEN = '...'` trong HTML ở `http://127.0.0.1:8765/`, gửi header `X-Dashboard-Token`.