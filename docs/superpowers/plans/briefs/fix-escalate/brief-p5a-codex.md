# Brief FIX.ESCALATE P5a (codex `gpt-6.2-sol`): góp ý cổng có vị trí, hash phát âm

## Nơi làm
`E:\Protect Your Health\.worktrees\esc-p5a`, nhánh `fix/esc-p5a`, cắt từ `master` **sau khi P1+P2 đã gộp**.

## Việc
1. Task 5.1 của kế hoạch (cả 4 test).
2. Task 5.2, **chỉ 3 test**: `test_new_approval_records_hash_scheme`, `test_old_approval_verifies_with_old_scheme`, `test_mismatch_names_file_and_entries`.
3. Spec §5.5 (kế hoạch chưa ghi test): snapshot cách đọc đã duyệt theo revision; chỉ hash các mục mà văn bản thực sự đem tổng hợp (cả clip) dùng tới. Test `test_pronunciation_hash_covers_only_synthesized_text`.
4. Payload cổng cấp `line_ids`, `scene_ids` dạng `[{id, excerpt}]`; `dashboard.html` (P6) đã đọc đúng tên này. Xem request P6 gửi lên trong `dashboard.html` và nhận đúng trường.

## Được sửa (dưới `src/healthvideo/`) và test của chúng
`workflows/decision_card.py`, `dashboard.py`, `rework.py`, `telegram_bot.py`, `cli.py` (chỉ phần reject), `workflows/gate_review.py`, `domain/gate_review.py`, `tts/pronunciation.py`.
Không sửa `dashboard.html`. Không ghi đè approval cũ.

## Đạt khi
pytest toàn bộ và Ruff sạch.

## Báo cáo
`report-p5a-codex.md` ở gốc worktree.

## Quy tắc cứng
- Không bịa. Không vượt cổng duyệt; PIN chỉ bác sĩ gõ, không vào log/prompt/payload.
- `profiles/factory-playbook.yaml`, `doctor-feedback.yaml`, `factory-standards.yaml`: chỉ thêm, không sửa/xóa mục cũ.
- Dùng `pathlib.Path`. Không thêm dependency. Không gọi NCBI. Không in `.env`.
- **KHÔNG commit.** Không chạy xưởng, không gọi agent/TTS/Remotion thật.

## Đọc trước
- `docs/superpowers/specs/2026-11-28-fix-escalate-design.md`
- `docs/superpowers/plans/2026-11-28-fix-escalate.md` (Global Constraints, Review Focus, Interfaces, Task của mình)
- `docs/superpowers/plans/2026-11-28-fix-escalate-interfaces.md` (chữ ký thật do P1 viết; ưu tiên hơn khối Interfaces trong kế hoạch)

## Lệnh kiểm (bắt buộc)
```powershell
$env:PYTHONPATH='src'; & 'E:\Protect Your Health\.venv\Scripts\python.exe' -m pytest -q
& 'E:\Protect Your Health\.venv\Scripts\python.exe' -m ruff check src tests tools
```
Không chạy pytest cùng lúc với Vitest. Đừng dừng lại hỏi.
Cần sửa file ngoài danh sách thì ghi đề xuất vào báo cáo, không sửa.
