# Brief FIX.ESCALATE P4 (agy `gemini-4-neon-medium`): kiểm sớm bằng validator TS, parity, trần clip

## Nơi làm
`E:\Protect Your Health\.worktrees\esc-p4`, nhánh `fix/esc-p4`, cắt từ `master` **sau khi P1+P2 đã gộp**.
Dev lead tạo junction `video\node_modules` tới checkout chính; không xóa, không `pnpm install`.

## Việc
1. Task 4.1 và Task 4.2 của kế hoạch.
2. Spec §5.3 "R5 đo giọng thật" (kế hoạch chưa ghi test): giữ nguyên ngưỡng lúc thật; precheck ước lượng dùng biên hẹp hơn đủ để sai số ước lượng ±10% vẫn qua lúc thật. Viết test `test_estimated_r5_precheck_uses_margin`. Lỗi lúc thật là `deterministic_data`, giao `storyboard_director` đúng cảnh/shot.
3. Trần clip duy nhất 5400 frame (180 s, gồm hook, outro, CTA). Không có cửa sổ thời lượng nội dung (bác sĩ 28/11).
4. Lỗi đường dẫn (`FileNotFoundError`/`OSError`) trong `render/remotion.py`: `IncidentError` ghi thao tác, source/dest, độ dài path.

Validator: `node --experimental-strip-types video/scripts/validate-render-input.ts <json>...`, exit 0 ok / 1 có issue / 2 đọc lỗi.

## Được sửa (dưới `src/healthvideo/`) và test của chúng
`workflows/draft.py`, `produce.py`, `long_form.py`, `render/input.py`, `render/quality.py`, `render/chunked.py`, `render/remotion.py`, `domain/quality_standards.py`, `domain/clip_plan.py`, `domain/storyboard.py`, `domain/hook_outro.py`.
Không sửa `video/`, `runner.py`, `gate_review.py`, `dashboard.py`.

## Đạt khi
pytest toàn bộ và Ruff sạch; storyboard có `CreditCard` không có asset bị chặn ở precheck mà không gọi Remotion.

## Báo cáo
`report-p4-agy.md` ở gốc worktree.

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
