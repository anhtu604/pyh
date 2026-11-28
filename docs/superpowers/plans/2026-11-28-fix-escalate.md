# FIX.ESCALATE Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.
> Ở dự án này: mỗi gói giao một nhân viên (codex `gpt-6.2-sol` hoặc agy `gemini-4-neon-medium`) theo CLAUDE.md §3. Nhân viên **không commit**; dev lead đọc diff, chạy test, commit, squash-merge.

**Goal:** Xưởng chỉ hỏi bác sĩ việc chuyên môn. Lỗi kỹ thuật thành phiếu cho dev lead. Không agent, dựng hay chấm nào chạy lại khi không có gì mới.

**Architecture:** Một hàm `decide()` trong module mới `src/healthvideo/workflows/incidents.py` là chốt duy nhất cho mọi lần chạy, nhả chặn, thử lại và hỏi bác sĩ. Lỗi mang mã có cấu trúc (`Incident`) từ validator/renderer/agent tới chốt này. Validator TS (đúng schema Zod và điều kiện component của renderer) chạy sau storyboard và trước Remotion.

**Tech Stack:** Python 3.14 + Pydantic + pytest/Ruff; TypeScript + Zod + Vitest (Node 26.13, chạy TS bằng type-stripping có sẵn, không thêm dependency).

**Spec:** `docs/superpowers/specs/2026-11-28-fix-escalate-design.md` (đọc trước). Bằng chứng: `docs/superpowers/plans/evidence/2026-11-28-fix-escalate/`.

## Global Constraints

- Không đổi luật cổng duyệt, PIN, ngưỡng R5/Trạm 07/Trạm 12.
- PIN chỉ đi qua entry point kiểm PIN, không vào log/prompt/payload.
- `profiles/factory-playbook.yaml`, `profiles/doctor-feedback.yaml`, `profiles/factory-standards.yaml`: chỉ thêm mục, không sửa/xóa mục cũ.
- Không ghi đè approval cũ; xác minh approval cũ theo scheme đã ký.
- Không xóa lịch sử câu hỏi/phiếu/playbook.
- Không thêm dependency (Python hoặc npm). Dùng `pathlib.Path`.
- Không tách `dashboard.html`, `dashboard.py`, `produce.py`, `cli.py`.
- Mỗi file chỉ một gói sửa (bảng chủ file ở spec §6). Sửa file ngoài danh sách của gói mình là sai.
- Thời lượng clip dọc: chỉ một trần 5400 frame (180 s) gồm hook, outro, 90 frame CTA; không có cửa sổ nội dung (bác sĩ 28/11).
- Thử lại lỗi tạm thời: tối đa 3 lượt mỗi khóa, chờ 120 s, 600 s, 1800 s; hết lượt thì `ticket`.
- Ngân sách kỹ thuật: tối đa 2 lượt mỗi khóa cho lớp `deterministic_data`; hết lượt thì `ticket`.
- Lệnh kiểm (trong worktree):
  ```powershell
  $env:PYTHONPATH='src'; & 'E:\Protect Your Health\.venv\Scripts\python.exe' -m pytest -q
  & 'E:\Protect Your Health\.venv\Scripts\python.exe' -m ruff check src tests tools
  ```
  Video: `video\node_modules\.bin\vitest run` và `video\node_modules\.bin\tsc --noEmit`. Không chạy pytest cùng lúc với Vitest.

## Review Focus

1. **Câu hỏi chuyên môn thật bị chặn nhầm.**
   - Ca: pronunciation/tts_qa và stuck_issue Trạm 12 sau khi vai đúng đã hết ngân sách chất lượng.
   - Phải: vẫn ra `ask_doctor`.
   - Test: Task 1.2 `test_doctor_decision_classes_still_ask`.
2. **Dữ liệu cũ:** `leader-repair.yaml` có `playbook_auto_counts` dạng int, dạng dict `by_fault`, và key chuỗi tự do; `doctor-questions-history.yaml` cũ; phiếu cũ không có `incident_key`.
   - Phải: đọc được, không vỡ, map sang `legacy`.
   - Test: Task 1.3 `test_legacy_records_load`.
3. **Exception không rõ** (KeyError trong motion, OSError lạ).
   - Phải: `code_defect` → phiếu; không `transient`, không hỏi bác sĩ.
   - Test: Task 1.1 `test_unknown_exception_is_code_defect`.
4. **Bác sĩ trả lời rồi lỗi y hệt quay lại.**
   - Phải: không tạo câu mới; chỉ đính bằng chứng; đúng một lượt chạy sau câu trả lời.
   - Test: Task 1.2 `test_answer_grants_exactly_one_run`, Task 1.4 `test_retry_answer_does_not_create_new_question`.
5. **Hai worker (runner và repair worker) cùng nhận một sự cố.**
   - Phải: chỉ một bên chạy.
   - Test: Task 1.3 `test_incident_claim_is_exclusive`.

---

## Interfaces dùng chung (P1 viết đầu tiên, các gói khác chỉ đọc)

File: `src/healthvideo/workflows/incidents.py`. Bản mô tả kèm: `docs/superpowers/plans/2026-11-28-fix-escalate-interfaces.md`, do P1 ghi lại đúng chữ ký thật sau Task 1.1.

```python
Klass = Literal['code_defect', 'deterministic_data', 'transient', 'content_quality', 'doctor_decision']
Action = Literal['run', 'skip_no_change', 'wait_dependency', 'route_to_owner', 'ticket', 'ask_doctor', 'retry_after']

@dataclass(frozen=True)
class Target:
    file: str | None = None      # tương đối trong revision, hoặc 'src/...'/'video/...'
    scene: str | None = None
    shot: str | None = None
    clip: str | None = None
    field: str | None = None

@dataclass(frozen=True)
class Incident:
    revision: str
    station: str                 # tên bước như runner dùng: 'produce', 'storyboard_design', 'product_review', ...
    code: str                    # 'zod.too_small', 'r5.visual_gap', 'scope.locked', 'agent.no_output', 'timeout', 'legacy:<chuẩn hóa>'
    target: Target
    input_hash: str              # '' nếu không tính được
    klass: Klass
    message: str = ''
    evidence: tuple[str, ...] = ()
    def key(self) -> str: ...    # sha256(revision|station|code|target|input_hash); KHÔNG gồm message/evidence

@dataclass(frozen=True)
class Decision:
    action: Action
    reason: str                  # một câu tiếng Việt, ghi vào activity.jsonl
    owner_role: str | None = None
    retry_at: datetime | None = None
    missing: tuple[str, ...] = ()

class IncidentError(Exception):  # lỗi mang Incident; mọi gói raise/bắt cái này
    def __init__(self, incident: Incident): ...

def classify_exception(exc: BaseException, *, revision: str, station: str, input_hash: str = '') -> Incident: ...
def normalize_legacy_reason(text: str) -> str: ...   # ID cảnh/shot/clip, hash ≥12 hex, số → <id>/<h>/<n>
def decide(root: Path, slug: str, incident: Incident, *, role: str | None = None,
           writable: Callable[[Target], bool] | None = None,
           missing_inputs: Sequence[str] = ()) -> Decision: ...
def record_attempt(root: Path, slug: str, incident: Incident, outcome: str) -> None: ...
def record_release(root: Path, slug: str, incident_key: str,
                   why: Literal['input_changed', 'ticket_fixed', 'doctor_decision', 'new_evidence']) -> None: ...
def open_ticket(root: Path, slug: str, incident: Incident, *, cause: str, files: Sequence[str] = ()) -> Path: ...  # dedup theo key
def close_ticket(root: Path, ticket_id: str, *, commit: str) -> None: ...
def open_tickets(root: Path) -> list[dict[str, Any]]: ...
```

Lưu trữ:
- Lịch sử sự cố: `topics/logs/<slug>/incidents.yaml` (chỉ thêm; mỗi mục `{key, incident, attempts:[{at, outcome}], releases:[{at, why}], decision}`).
- Phiếu: `topics/dev-tickets/<slug>-<key[:12]>.yaml` với `{incident_key, slug, revision, station, code, target, klass, cause, files, evidence, status: open|fixed|wontfix, opened_at, fixed_by, fixed_at}`. Phiếu tên kiểu cũ vẫn đọc được.

API cho app (P1, trong `dashboard.py`). P6 làm đúng theo JSON này:
- `GET /api/dev-tickets` → `{"open": [{"id", "slug", "code", "summary", "opened_at"}], "count": n}`.
- Trong payload project hiện có thêm: `"awaiting_dev": {"ticket_id", "summary", "opened_at"} | null`.
- Payload cổng có thêm `"line_ids": [...]`, `"scene_ids": [...]` kèm trích đoạn (P5 cấp ở đợt 2; P6 dựng UI theo tên này).

Validator TS (P3). P4 gọi:
- `node --experimental-strip-types video/scripts/validate-render-input.ts <file.json>...`. Nếu import không đuôi làm type-stripping không chạy được, P3 chọn cách khác không thêm dependency và ghi vào file giao diện.
- stdout: `{"ok": bool, "issues": [{"file", "path", "scene_id", "shot_id", "clip_id", "code", "message"}]}`.
- Exit 0 khi `ok`, 1 khi có issue, 2 khi đọc file lỗi.
- `code` dạng `zod.<zod issue code>` hoặc `component.<Component>.<rule>`.

---

## Đợt 1 (song song): P1 codex, P3 agy, P6 agy

### Task 1.1 (P1): Mô hình sự cố và khóa

**Files:**
- Create: `src/healthvideo/workflows/incidents.py`, `docs/superpowers/plans/2026-11-28-fix-escalate-interfaces.md`
- Test: `tests/workflows/test_incidents.py`

**Interfaces:** Produces toàn bộ khối Interfaces.

- [ ] **Step 1: Test hỏng**
  - `test_key_ignores_message_and_evidence`: hai Incident chỉ khác `message`/`evidence` → `key()` bằng nhau.
  - `test_key_changes_with_input_hash`: khác `input_hash` → khác key.
  - `test_normalize_legacy_reason`: chuỗi "Scene S19 shot S19_SH01 frame [211,399): visual gap exceeds 6s" và "Scene S04 shot S04_SH01 frame [215,298): visual gap exceeds 6s" chuẩn hóa ra cùng kết quả.
  - `test_classify_zod_render_error_is_deterministic`: `RuntimeError('Chunk CH01 render failed')` có `__cause__` là `IncidentError` code `zod.too_small` → `deterministic_data`.
  - `test_unknown_exception_is_code_defect`: `KeyError('S36')` → `code_defect`.
  - `test_timeout_is_transient`: `subprocess.TimeoutExpired` → `transient`.
  - `test_valueerror_domain_is_deterministic`: `ValueError('M6.4 final scene must be nonmedical brand_outro')` → `deterministic_data`.
- [ ] **Step 2:** `pytest tests/workflows/test_incidents.py -q` → FAIL (module chưa có).
- [ ] **Step 3:** Viết dataclass, `key()`, `normalize_legacy_reason`, `classify_exception`. Tín hiệu transient dùng `_TRANSIENT_ERROR_PATTERNS` của `production_retry.py:36` (import, không chép).
- [ ] **Step 4:** Test qua.
- [ ] **Step 5:** Ghi file giao diện với chữ ký thật. Báo dev lead ngay (file `report-p1-interfaces-ready.txt` ở gốc worktree) để mở P6.

### Task 1.2 (P1): `decide()` với Q1–Q8

**Files:** Modify `src/healthvideo/workflows/incidents.py`; Test `tests/workflows/test_incidents.py`.

**Interfaces:** Consumes Task 1.1. Produces `decide`, `record_attempt`, `record_release`.

- [ ] **Step 1: Test hỏng** (root là `tmp_path`):
  - `test_same_key_after_failure_skips` (Q1): `record_attempt(...,'failed')` rồi `decide` → `skip_no_change`.
  - `test_release_reasons_grant_one_run` (Q1 a–d): mỗi `why` của `record_release` → `decide` đầu tiên `run`; failed tiếp → `skip_no_change`.
  - `test_deterministic_never_retry_after` (Q2): `deterministic_data` không bao giờ `retry_after`.
  - `test_transient_backoff` (Q2): failed transient lần 1/2/3 → `retry_after` cách 120/600/1800 s; lần 4 → `ticket`.
  - `test_scope_route` (Q3): `writable` trả False.
    - Target `storyboard/storyboard.yaml` → `route_to_owner`, `owner_role='storyboard_director'`.
    - Target `video/src/...` → `ticket`.
    - Target `script/script.yaml` khi cổng y khoa đã duyệt → `ask_doctor`.
  - `test_missing_inputs_wait` (Q4): `missing_inputs=('assets/r5/catalog.yaml',)` → `wait_dependency`, `missing` khớp.
  - `test_answer_grants_exactly_one_run` (Q5): `record_release(...,'doctor_decision')` → một `run`; failed → `skip_no_change`; key không đổi.
  - `test_technical_budget_two_then_ticket` (Q7): `deterministic_data` failed 2 lần với `input_hash` khác nhau trên cùng (revision, station, code, target) → lần 3 `ticket`.
  - `test_doctor_decision_classes_still_ask`: `doctor_decision` → `ask_doctor`; `content_quality` còn ngân sách → `run`.
  - `test_unclassified_defaults_to_ticket`: `code_defect` → `ticket`, không bao giờ `ask_doctor`.
- [ ] **Step 2:** Chạy → FAIL.
- [ ] **Step 3:** Viết `decide`:
  - Thứ tự kiểm: Q4 → Q3 → Q1 → Q2/Q7 → klass.
  - Lưu `incidents.yaml` bằng `write_yaml_atomic` có sẵn.
  - Q7 đếm theo `(revision, station, code, target)`, bỏ `input_hash`; Q1 theo key đầy đủ.
  - Bảng vai chủ target: `storyboard/*` → `storyboard_director`, `script/*` → `writer`, `posts/shorts-plan.yaml` → `editor`. Lấy từ quyền ghi hiện có của các bước trong `runner.py`/`company.yaml`; không tự đặt vai mới.
- [ ] **Step 4:** Test qua.

### Task 1.3 (P1): Phiếu kỹ thuật, dữ liệu cũ, độc quyền

**Files:**
- Modify: `incidents.py`, `src/healthvideo/workflows/repair_service.py:1952-1977` (dùng `open_ticket`), `src/healthvideo/cli.py` (chỉ thêm lệnh `ticket list|close`).
- Test: `tests/workflows/test_incidents.py`, `tests/test_cli.py` (chỉ thêm test lệnh ticket).

- [ ] **Step 1: Test hỏng**
  - `test_open_ticket_dedups_by_key`: gọi 2 lần cùng Incident → cùng một file, `evidence` gộp.
  - `test_close_ticket_releases_once`: `close_ticket(id, commit='abc1234')` → `status: fixed`, `fixed_by: abc1234`; `decide` → `run` đúng một lần.
  - `test_legacy_records_load`: fixture `leader-repair.yaml` có `playbook_auto_counts` int, dict `by_fault`, key chuỗi; phiếu cũ `20261128T112404-<slug>.yaml` không có `incident_key` → `open_tickets` trả cả phiếu cũ, không exception.
  - `test_incident_claim_is_exclusive`: hai lần claim cùng key trên cùng slug → lần hai bị từ chối. Dùng cơ chế khóa file có process token sẵn có (như `factory.py:239`); không thêm thư viện.
  - `test_cli_ticket_close`: `healthvideo ticket close <id> --commit abc1234` → exit 0, phiếu `fixed`.
- [ ] **Step 2–4:** FAIL → viết → PASS.

### Task 1.4 (P1): Nối mọi đường vào `decide`

**Files:** Modify:
- `src/healthvideo/workflows/repair_service.py`:
  - `_escalate_to_supervisor` 1606;
  - playbook 1286–1472;
  - nhả hold 1007–1034, 1157–1199;
  - chẩn đoán 1544–1603, 1857–1878;
  - fingerprint 1624–1645: bỏ số lần thử và số câu đã trả lời.
- `workflows/playbook.py`.
- `workflows/doctor_questions.py:267–278` (dedup theo `incident_key`).
- `workflows/review_budget.py:90–110` (chỉ trừ khi report hợp lệ có hash).
- `workflows/production_retry.py:71–76, 210–234` (dùng `classify_exception`; không mặc định transient).
- `src/healthvideo/failures.py`.
- `workflows/dashboard_operations.py:511–529` (nút bác sĩ gọi `record_release(...,'doctor_decision')`, không tự nhả).
- `workflows/dashboard.py` (chỉ thêm `GET /api/dev-tickets` và trường `awaiting_dev`).
- Thêm mục cuối `profiles/factory-playbook.yaml` đánh dấu `supersedes` cho luật trùng chức năng.

Tests: file test của từng module.

- [ ] **Step 1: Test hỏng tái hiện ca thật**
  - `test_ch01_zod_not_rerendered`: render lỗi `zod.too_small` liên tiếp → không có `transient`, không dựng lại khi storyboard không đổi; sự cố đi `route_to_owner` hoặc `ticket`.
  - `test_retry_answer_does_not_create_new_question`: trả lời "thử lại" rồi cùng lỗi quay lại → không tạo câu mới.
  - `test_technical_failure_does_not_consume_quality_budget`: lượt critic lỗi CLI → `review_budget` không tăng.
  - `test_code_defect_opens_ticket_not_question`: chẩn đoán `action: repair` → phiếu mở, `awaiting_dev`, không có `doctor-question.yaml`.
  - `test_doctor_retry_button_records_release`: nút "Cho phép xử lý / thử sửa thêm 1 chu kỳ" → một `record_release('doctor_decision')`; vẫn cấp 1 vòng review như 5b97de1.
  - `test_api_dev_tickets`: `GET /api/dev-tickets` trả đúng JSON ở khối Interfaces.
  - `test_diagnosis_reused_same_key` (Q8): sự cố cùng key đã có `diagnosis.yaml` → không gọi repair engineer lần nữa, dùng lại kết luận.
- [ ] **Step 2–4:** FAIL → viết → PASS. Chạy `tests/workflows -q`.
- [ ] **Step 5:** pytest toàn bộ + Ruff sạch. Báo cáo `report-p1-codex.md` ở gốc worktree.

### Task 3.1 (P3 agy): Tách điều kiện component thành hàm thuần

**Files:**
- Create: `video/src/validation/componentRules.ts`
- Modify: `video/src/scenes/R5ShotScene.tsx` (failShot dùng hàm mới), `video/src/medanim/R5LiverLeakSignature.tsx`
- Test: `video/src/validation/componentRules.test.ts`

**Interfaces:** Produces `checkShot(shot, ctx): RuleIssue[]`, `RuleIssue = {code: string; message: string; scene_id: string; shot_id: string}`; `ctx` gồm `r5Assets` đã lọc và text windows của shot.

- [ ] **Step 1: Test hỏng**
  - Mỗi luật một test:
    - ZoomChain thiếu tier / `asset_paths: []` / không label và không action;
    - ScaleChain không tier và không `scale_bar`;
    - TakeawayCard không `takeaway`/`question`;
    - CreditCard không có asset metadata (ca PYH-002 S43);
    - R5LiverLeakSignature thiếu clock/mốc action;
    - VnLabSheet; ReferenceDistribution; StoryShot.
  - Shot hợp lệ → `[]`.
- [ ] **Step 2:** `video\node_modules\.bin\vitest run src/validation` → FAIL.
- [ ] **Step 3:** Chép đúng logic hiện có ở `R5ShotScene.tsx:64–75,336–365` và `R5LiverLeakSignature.tsx:161–207`, không đổi luật. Renderer gọi `checkShot`; còn issue thì `failShot` như cũ.
- [ ] **Step 4:** Vitest toàn bộ + `tsc --noEmit` sạch; test dựng hiện có vẫn qua.

### Task 3.2 (P3 agy): Điểm vào validate-render-input

**Files:**
- Create: `video/scripts/validate-render-input.ts`, `video/src/validation/validateRenderInput.ts` (hàm `validateRenderInput(json: unknown, file: string): {ok: boolean; issues: Issue[]}`)
- Test: `video/src/validation/validateRenderInput.test.ts`

- [ ] **Step 1: Test hỏng**
  - payload hợp lệ → `ok: true`;
  - `source_card.year: 0` → issue `zod.too_small` có `scene_id` đúng;
  - CreditCard thiếu asset → `component.CreditCard.<rule>`;
  - file không đọc được → exit 2 (gọi script bằng `execFileSync('node', ...)`).
- [ ] **Step 2–4:** FAIL → viết → PASS.
- [ ] **Step 5:** Ghi lệnh chạy chính xác vào file giao diện (mục Validator TS) và `report-p3-agy.md`.

### Task 6.1 (P6 agy): App hiển thị "Chờ sửa kỹ thuật" và góp ý có vị trí

**Files:** Modify `src/healthvideo/workflows/dashboard.html`.

**Interfaces:** Consumes JSON `GET /api/dev-tickets`, trường `awaiting_dev`, `line_ids`/`scene_ids` (khối Interfaces). Khi API chưa có, UI không lỗi và ẩn phần đó.

- [ ] **Step 1:** Thẻ dự án có `awaiting_dev` hiện nhãn "Chờ sửa kỹ thuật" + tóm tắt + ngày, không nút hành động. Trang chủ hiện "Phiếu kỹ thuật đang mở: n".
- [ ] **Step 2:** Modal từ chối/góp ý cổng:
  - chọn một hoặc nhiều ID dòng/cảnh kèm trích đoạn;
  - nút gửi khóa khi chưa chọn vị trí;
  - lỗi server hiện ngay dưới ô.
- [ ] **Step 3:** Mở app (cổng 8765), kiểm không lỗi console, chụp ảnh hai màn hình. Dùng skill `impeccable`, giữ phong cách hiện có, không thêm thư viện.

---

## Đợt 2 (sau khi P1 merge; ba worktree codex song song): P2, P4, P5

### Task 2.1 (P2): Kết quả agent có cấu trúc (Q10), kiểm quyền/đầu vào trước khi gọi (Q3, Q4)

**Files:**
- Modify: `src/healthvideo/workflows/runner.py` (835, 1043–1071, 1107–1151, 2135–2148, 2260–2274), `src/healthvideo/agents.py`, `workflows/shorts_plan.py`, `workflows/expert.py`, `prompts/storyboard_design.md`, `prompts/revise_production.md`, `prompts/research.md`.
- Test: `tests/workflows/test_runner*.py` và test của từng module.

**Interfaces:**
- Consumes: `decide`, `Incident`, `record_attempt`.
- Produces: `AgentOutcome = Literal['submitted', 'waiting_dependency', 'returned_out_of_scope', 'blocked_with_reason', 'submission_rejected']` trong `runner.py`.

- [ ] **Step 1: Test hỏng**
  - `test_research_blocked_reason_is_not_missing_output`;
  - `test_writer_keep_script_is_submitted_unchanged` (ca gạo 26/11);
  - `test_out_of_scope_target_routes_before_invoke`: không gọi agent khi `writable` rỗng (ca PYH-002 CH06 S43 giao editor);
  - `test_missing_shorts_handoff_waits` (Q4, ca 24 lượt storyboard thiếu bàn giao);
  - `test_shorts_plan_waits_for_current_approval`.
- [ ] **Step 2–4:** FAIL → viết → PASS.

### Task 2.2 (P2): Checkpoint khi hết giờ (Q9), tái dùng kết quả chấm (Q8)

**Files:**
- Modify: `runner.py`, `workflows/storyboard_parts.py`, `workflows/storyboard_design.py`, `workflows/product_review.py` (212–222, 640–643, 860–900), `workflows/script_review.py`, `workflows/scoped_review.py` (143–165).
- Test: file test tương ứng.

- [ ] **Step 1: Test hỏng**
  - `test_timeout_resumes_missing_parts_only`;
  - `test_two_timeouts_without_progress_ticket`;
  - `test_same_bundle_hash_reuses_review` (ca gạo rev 003 vòng 3);
  - `test_explicit_rereview_with_reason_runs`;
  - `test_scope_diff_by_span_reports_first_node`: chỉ đổi thứ tự/serialize thì không báo vi phạm; đổi nội dung ngoài phạm vi thì báo đúng node đầu tiên.
- [ ] **Step 2–4:** FAIL → viết → PASS. pytest toàn bộ + Ruff.

### Task 4.1 (P4): Kiểm sớm bằng validator TS

**Files:**
- Modify: `src/healthvideo/workflows/draft.py`, `workflows/produce.py` (912–921: sau alignment, trước Remotion), `workflows/long_form.py` (363–376), `src/healthvideo/render/input.py`, `render/chunked.py` (267–271), `render/remotion.py`.
- Test: `tests/workflows/test_draft.py`, `tests/render/test_chunked.py`, `tests/workflows/test_produce.py`.

**Interfaces:**
- Consumes: Validator TS CLI, `IncidentError`.
- Produces: `validate_render_inputs(paths: Sequence[Path]) -> list[Incident]` trong `render/input.py`.

- [ ] **Step 1: Test hỏng**
  - `test_storyboard_precheck_runs_ts_validator`: storyboard có `source_card.year: 0` → precheck chặn, Incident `deterministic_data` target là cảnh;
  - `test_precheck_validates_each_clip`;
  - `test_real_props_validated_before_remotion`: validator lỗi → runner Remotion không được gọi;
  - `test_chunk_failure_keeps_structured_code`: lỗi Remotion → `IncidentError`, không chỉ còn `RuntimeError('Chunk ... render failed')`.
- [ ] **Step 2–4:** FAIL → viết → PASS. Gọi node bằng `subprocess` như `render/remotion.py` gọi Remotion, output ra file (bài học treo pipe).

### Task 4.2 (P4): Parity Python↔TS và trần clip

**Files:**
- Modify: `src/healthvideo/domain/storyboard.py` (78–91, 109–136, 209–229, 343–355), `domain/quality_standards.py` (180–189, 309–353), `domain/clip_plan.py` (18–19, 177–186, 205–210), `domain/hook_outro.py`, `render/quality.py`.
- Test: `tests/domain/test_parity_ts.py` (mới), `tests/domain/test_clip_plan.py`.

- [ ] **Step 1: Test hỏng**
  - `test_parity_cases`: kết quả Pydantic khớp validator TS (gọi CLI thật; bỏ qua có lý do nếu thiếu `video/node_modules`) trên bảng payload:
    - `year` 0/âm;
    - `pmid`/`doi` rỗng;
    - path có khoảng trắng;
    - `license_url` có khoảng trắng;
    - `stat_gauge.value` chữ số Unicode;
    - có cả `visual_takeaway` và `visualTakeaway`.
  - `test_clip_single_cap`: clip 5400 frame gồm CTA → đạt; 5401 → `deterministic_data`.
  - `test_clip_has_no_content_window`: clip 900 frame có nội dung ngoài hook/outro → đạt.
  - `test_legacy_approved_storyboard_still_loads`: storyboard đã duyệt của fixture cũ vẫn nạp được.
- [ ] **Step 2–4:** FAIL → viết → PASS. `draft.py:146–155`, `long_form.py:247–266` và `clip_plan.py` đọc cùng một hằng số trong `clip_plan.py`.

### Task 5.1 (P5): Góp ý cổng có vị trí thật

**Files:**
- Modify: `src/healthvideo/workflows/decision_card.py` (128–132), `workflows/dashboard.py` (phần nhận góp ý và `line_ids`/`scene_ids` trong payload cổng), `workflows/rework.py` (87–115, 162–192), `workflows/telegram_bot.py`, `cli.py` (phần reject).
- Test: file test tương ứng.

- [ ] **Step 1: Test hỏng**
  - `test_reject_with_unknown_id_refused`: ID không có trong revision → trả lỗi, không ghi file rejection;
  - `test_reject_without_location_refused_all_entry_points` (app, Telegram, CLI);
  - `test_legacy_rejection_asks_once`;
  - `test_gate_payload_lists_valid_ids`.
- [ ] **Step 2–4:** FAIL → viết → PASS.

### Task 5.2 (P5): Scheme hash phát âm, tài sản

**Files:**
- Modify: `src/healthvideo/workflows/gate_review.py` (453–478), `domain/gate_review.py`, `src/healthvideo/tts/pronunciation.py`, `workflows/step_preflight.py` (61–78), `workflows/adopt_r5.py`, `src/healthvideo/visuals/medanim_assets.py`.
- Test: file test tương ứng.

- [ ] **Step 1: Test hỏng**
  - `test_new_approval_records_hash_scheme`;
  - `test_old_approval_verifies_with_old_scheme`: approval cũ hash toàn file vẫn hợp lệ khi file không đổi;
  - `test_mismatch_names_file_and_entries`;
  - `test_catalog_absent_ok_without_asset_paths`;
  - `test_preflight_reports_stage_target_before_shot`;
  - `test_winerror3_ticket_has_paths`: phiếu ghi thao tác, source/dest, độ dài path.
- [ ] **Step 2–4:** FAIL → viết → PASS. pytest toàn bộ + Ruff.

---

## Đợt 3: Tích hợp và nghiệm thu (dev lead)

### Task 7.1: Phát lại lịch sử

- [ ] Viết `tools/replay_incidents.py` (chỉ đọc):
  - đọc `topics/logs/*/doctor-questions-history.yaml` và `leader-repair.yaml` từ 20/11;
  - dựng Incident qua `normalize_legacy_reason`, `input_hash=''`;
  - gọi `decide` trên bản sao `topics` trong thư mục tạm.
- [ ] Kết quả đạt khi:
  - `ask_doctor` ≤ khoảng 14;
  - toàn bộ câu chuyên môn đã biết (pronunciation, tts_qa, stuck_issue) là `ask_doctor`;
  - ghi số `skip_no_change`/`route_to_owner`/`wait_dependency`/`ticket` (cận dưới).
- [ ] Ghi kết quả vào `note` FIX.ESCALATE.

### Task 7.2: Validator trên dự án thật

- [ ] Chạy precheck mới trên PYH-001 rev 003, PYH-002 rev 002, PYH-004 rev 001.
- [ ] Đạt khi: PYH-002 báo `component.CreditCard.*` ở S43 mà không gọi Remotion.

### Task 7.3: Bật xưởng và đo

- [ ] Phân lớp lại câu hỏi đang mở: câu kỹ thuật thành phiếu và đóng kèm ghi chú (không xóa lịch sử).
- [ ] Bật xưởng, theo dõi tới cổng tiếp theo hoặc `awaiting_dev`.
- [ ] Ghi số câu hỏi bác sĩ, số lượt agent, số lần dựng hỏng.
- [ ] `docs/progress.yaml` FIX.ESCALATE → `done`. Push cần bác sĩ đồng ý.
