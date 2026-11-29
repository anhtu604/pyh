# Giao diện FIX.ESCALATE

Các kiểu và hàm dưới đây thuộc `healthvideo.workflows.incidents`. Task 1.1 cung cấp mô hình, khóa và bộ phân loại. Các hàm quyết định, lịch sử và phiếu được nối trong Task 1.2–1.3.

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
    def key(self) -> str: ...    # sha256(JSON chuẩn hóa của revision, station, code, target, input_hash); KHÔNG gồm message/evidence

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
def claim_incident(root: Path, slug: str, incident_key: str) -> Iterator[bool]: ...
def preview_decision(root: Path, slug: str, incident: Incident, *, now: datetime | None = None) -> Decision: ...
```

`claim_incident` là context manager. Tiến trình giữ khóa gọi `decide`, thực hiện công việc rồi ghi `record_attempt` trong cùng phạm vi khóa. Kết quả `False` báo tiến trình khác đang giữ khóa. `preview_decision` đọc chính sách thử lại để hiển thị trạng thái. Lượt chạy thực tế gọi `decide` để sử dụng quyền chạy một lần.

Tệp lưu trữ

- Lịch sử sự cố: `topics/logs/<slug>/incidents.yaml` (chỉ thêm; mỗi mục `{key, incident, attempts:[{at, outcome}], releases:[{at, why}], decision}`).
- Phiếu: `topics/dev-tickets/<slug>-<key[:12]>.yaml` với `{incident_key, slug, revision, station, code, target, klass, cause, files, evidence, status: open|fixed|wontfix, opened_at, fixed_by, fixed_at}`. Phiếu tên kiểu cũ vẫn đọc được.

API từ `dashboard.py` cho P6.
- `GET /api/dev-tickets` → `{"open": [{"id", "slug", "code", "summary", "opened_at"}], "count": n}`.
- Trong payload project hiện có thêm: `"awaiting_dev": {"ticket_id", "summary", "opened_at"} | null`.
- Payload cổng có thêm `"line_ids": [...]`, `"scene_ids": [...]` kèm trích đoạn (P5 cấp ở đợt 2; P6 dựng UI theo tên này).

Phiếu mới liên kết `diagnosis.yaml` qua `evidence`. Chẩn đoán lưu `tests` và `brief` đầy đủ. Phiếu cũ giữ nguyên các trường đã có. `ticket close` nhận SHA Git 7–40 ký tự hex. Đóng lại cùng phiếu với cùng SHA giữ nguyên quyền chạy đã cấp.

Lệnh dự kiến để P4 gọi validator TS của P3.
- `node --experimental-strip-types video/scripts/validate-render-input.ts <file.json>...`. Nếu import không đuôi làm type-stripping không chạy được, P3 chọn cách khác không thêm dependency và ghi vào file giao diện.
- stdout: `{"ok": bool, "issues": [{"file", "path", "scene_id", "shot_id", "clip_id", "code", "message"}]}`.
- Exit 0 khi `ok`, 1 khi có issue, 2 khi đọc file lỗi.
- `code` dạng `zod.<zod issue code>` hoặc `component.<Component>.<rule>`.
