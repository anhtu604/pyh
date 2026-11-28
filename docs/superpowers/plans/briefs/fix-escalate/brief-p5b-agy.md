# Brief FIX.ESCALATE P5b (agy `gemini-4-neon-medium`): kiểm tài sản/hình trước khi phân cảnh dùng

## Nơi làm
`E:\Protect Your Health\.worktrees\esc-p5b`, nhánh `fix/esc-p5b`, cắt từ `master` **sau khi P1+P2 đã gộp**.

## Việc
Spec §5.6 và Task 5.2, **chỉ 3 test**: `test_catalog_absent_ok_without_asset_paths`, `test_preflight_reports_stage_target_before_shot`, `test_winerror3_ticket_has_paths` (chỉ đường lỗi nằm trong 3 file dưới; đường lỗi của `render/remotion.py` thuộc P4).
Không bịa `retrieved_at`, giấy phép hay SHA: thiếu chứng từ thì báo lỗi.

## Được sửa (dưới `src/healthvideo/`) và test của chúng
`workflows/step_preflight.py`, `workflows/adopt_r5.py`, `visuals/medanim_assets.py`.

## Đạt khi
pytest toàn bộ và Ruff sạch.

## Báo cáo
`report-p5b-agy.md` ở gốc worktree.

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
