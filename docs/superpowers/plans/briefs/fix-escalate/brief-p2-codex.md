# Brief FIX.ESCALATE P2 (codex `gpt-6.2-sol`): runner nối chốt quyết định, checkpoint, tái dùng kết quả chấm

## Nơi làm
`E:\Protect Your Health\.worktrees\esc-p1`, nhánh `fix/esc-p1` (đã có P1, commit `1bbfdaf`). Dev lead chạy `git merge master` trong worktree trước khi giao.
P1 và P2 gộp vào `master` cùng nhau.

## Việc
1. Task 2.1 và Task 2.2 của kế hoạch.
2. Nối `runner.py`: `claim_incident` → `decide` → `record_attempt` ngay quanh mọi lượt gọi agent, dựng và chấm.
3. Sửa đúng 15 test đang hỏng theo bảng "Bàn giao ngoài phạm vi P1" trong `docs/superpowers/plans/evidence/2026-11-28-fix-escalate/report-p1-codex.md`. Không nới assert để test qua: mỗi test phải kiểm hành vi mới theo spec.

## Được sửa
- Dưới `src/healthvideo/`: `workflows/runner.py`, `agents.py`, `workflows/product_review.py`, `script_review.py`, `scoped_review.py`, `storyboard_design.py`, `storyboard_parts.py`, `shorts_plan.py`, `expert.py`.
- `prompts/*.md`, test của các file trên, và các file test trong danh sách 15.
- Nếu một trong 15 test chỉ sửa được bằng cách đổi code P1 (`incidents.py`, `repair_service.py`...), được sửa đúng chỗ đó và ghi rõ lý do.

## Đạt khi
pytest toàn bộ không còn test hỏng, Ruff sạch.

## Báo cáo
`report-p2-codex.md` ở gốc worktree: file sửa, từng test Task 2.1–2.2, cách xử lý từng test trong 15, số pytest.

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
