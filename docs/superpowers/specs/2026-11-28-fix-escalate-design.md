# FIX.ESCALATE — Xưởng chỉ hỏi bác sĩ việc chuyên môn, không chạy lại vô ích

Ngày: 2026-11-28. Người duyệt: bác sĩ. Dev lead: Claude.
Bằng chứng (chép từ scratchpad vào repo): `docs/superpowers/plans/evidence/2026-11-28-fix-escalate/`, gồm:
- `report-escalate-rootcause.md` (họ A–G);
- `report-escalate-loops.md` (vòng lặp);
- `inventory.md` (163 câu hỏi).

## 1. Vì sao làm

Từ 20/11 đến 28/11:
- Xưởng hỏi bác sĩ 163 câu. Chỉ khoảng 14 câu cần phán đoán chuyên môn (cách đọc, nghe thử, chất lượng hình), còn lại là lỗi kỹ thuật bị đẩy thành `repair/escalation`.
- Có 519 lượt agent (khoảng 34 triệu token ghi nhận trên 252 lượt có số). 118 lượt không tạo tiến triển; 63 lượt chắc chắn thuộc sáu kiểu vòng lặp.
- PYH-002 dựng hỏng 10 lần với cùng một lỗi tất định.

Bác sĩ (28/11): "tôi muốn giải quyết triệt để"; chọn Cách 1 (chốt chung cùng kiểm sớm).

**Gốc chung:** có năm đường có thể cho chạy lại, nhả chặn hoặc hỏi bác sĩ, mỗi đường tự quyết theo cách riêng:
1. runner;
2. playbook;
3. repair_service / leader;
4. nút của bác sĩ trong `dashboard_operations`;
5. `production_retry`.

Không có chốt chung hỏi "lần này có gì mới không, có đúng người sửa không, có phải việc của bác sĩ không".

Thêm hai gốc khác:
- Nhiều quy tắc chỉ bộ dựng TS biết, hoặc chỉ kiểm sau khi có giọng thật, nên lỗi lộ muộn.
- Chữ ký sự cố bị tính cả số lần thử và số câu đã trả lời, nên mỗi lần bác sĩ bấm "thử lại" lại sinh một câu hỏi mới cho cùng lỗi.

## 2. Mục tiêu, không làm, phản mục tiêu

**Mục tiêu**
1. Bác sĩ chỉ nhận câu hỏi thuộc lớp `doctor_decision`: cổng y khoa/video, cách đọc và nghe thử, chất lượng nội dung vẫn kẹt sau khi đã sửa đúng vai, lựa chọn chỉ bác sĩ quyết được. Mỗi sự cố mở nhiều nhất một câu.
2. Lỗi code thành phiếu cho dev lead, có dedup. Dự án hiện "Chờ sửa kỹ thuật" trong app, không hỏi bác sĩ.
3. Không agent nào được gọi, không dựng nào chạy lại, khi đầu vào liên quan và chữ ký lỗi trùng lần hỏng trước (trừ khi có lý do mới được ghi lại).
4. Lỗi dữ liệu/hợp đồng của bộ dựng bị bắt ngay sau storyboard bằng **đúng** schema Zod và điều kiện component của renderer, không đợi lúc dựng.
5. Lỗi kỹ thuật không ăn ngân sách kiểm định chất lượng.

**Không làm**
- Không đổi luật cổng duyệt, PIN, ngưỡng chất lượng R5/Trạm 07/Trạm 12.
- Không tách `dashboard.html`, `dashboard.py`, `produce.py`, `cli.py`, không gộp `factory.py`/`runner.py`/`factory_deps.py` hay ba agent chấm (CLAUDE.md §4).
- Không thêm dependency.
- Không dựng framework frontend.

**Phản mục tiêu (làm thế này là hỏng, dù số câu hỏi giảm)**
- Giảm câu hỏi bằng cách nới ngưỡng, tự duyệt, hoặc nuốt lỗi.
- Giấu lỗi kỹ thuật: dự án đứng mà app không nói vì sao.
- Chặn cả câu hỏi chuyên môn thật (cách đọc, hình kẹt sau 2 vòng sửa đúng vai).
- Sửa hash/approval cũ cho "khớp".
- Xóa lịch sử câu hỏi, phiếu, playbook.

## 3. Ràng buộc

- Quy tắc cứng CLAUDE.md §1:
  - không vượt cổng;
  - PIN chỉ bác sĩ gõ;
  - `profiles/factory-playbook.yaml`, `doctor-feedback.yaml`, `factory-standards.yaml` chỉ thêm, không sửa/xóa mục cũ;
  - dùng `pathlib`;
  - test và Ruff trước commit;
  - không gọi NCBI.
- Hash project cũ phải xác minh được theo scheme đã ký.
- Xưởng không gọi Claude CLI trực tiếp.
- Hai nhân viên không sửa cùng một file cùng lúc. Mỗi file có đúng một chủ trong đợt này, kể cả test của file đó.
- Xưởng dừng trong suốt đợt sửa. Chỉ bật lại sau khi nghiệm thu (mục 8).

## 4. Cách làm đã chọn và các cách đã loại

| Cách | Nội dung | Đánh đổi | Kết luận |
|---|---|---|---|
| **1. Chốt chung + kiểm sớm** | Một hàm quyết định cho mọi lần chạy/nhả chặn/hỏi; phiếu kỹ thuật; kiểm quyền, checkpoint, tái dùng kết quả chấm; validator Zod chạy sau storyboard | Khoảng 6 gói, vài ngày; chạm nhiều file | **Bác sĩ chọn 28/11** |
| 2. Chỉ chặn hỏi và chặn lặp | Chỉ chốt chung + phiếu | Nhanh, nhưng lỗi vẫn lộ muộn, phiếu nhiều, xưởng đứng chờ dev lead thường xuyên | Loại: không triệt để |
| 3. Vá từng chỗ (cách đã làm tới nay) | Sửa từng đường gọi khi gặp | Mỗi lần vá lộ đường thứ năm chưa vá | Loại: chính là nguyên nhân tình trạng hiện tại |

## 5. Thiết kế

### 5.1 Sự cố và khóa sự cố (lõi, gói P1)

Một **sự cố** là một lỗi có cấu trúc:

```yaml
incident:
  revision: '002'
  station: produce            # storyboard_design | product_review | ...
  code: zod.too_small         # r5.visual_gap | scope.locked | agent.no_output | timeout | ...
  target: {file: storyboard/storyboard.yaml, scene: S21, shot: null, clip: null, field: source_card.journal}
  input_hash: <sha256 các đầu vào trực tiếp của target, không phải cả revision>
  klass: code_defect          # deterministic_data | transient | content_quality | doctor_decision
  evidence: [topics/logs/render/<ts>.log]
```

**Khóa sự cố** = `revision + station + code + target + input_hash`. Khóa **không** gồm:
- số lần thử;
- số câu đã trả lời;
- timestamp;
- guidance;
- thông điệp tự do (đã chuẩn hóa ID/frame/số).

Lỗi cũ chỉ có chuỗi thì chuẩn hóa chuỗi làm `code` và đánh dấu `legacy`.

**Phân lớp**:

| Lớp | Khi nào | Đi đâu |
|---|---|---|
| `code_defect` | Chẩn đoán `action: repair` cần sửa `src/` hoặc `video/`; lỗi hợp đồng giữa hai phía; exception không phải lỗi dữ liệu | Phiếu `topics/dev-tickets/`, dedup theo khóa; dự án `awaiting_dev`; app hiện "Chờ sửa kỹ thuật: <tóm tắt>" |
| `deterministic_data` | Validator/schema/QA báo lỗi ở dữ liệu project mà một vai có quyền sửa đúng target | Giao đúng vai chủ target (Q3); tính ngân sách kỹ thuật |
| `transient` | Chỉ khi có tín hiệu cụ thể: timeout, mạng, HTTP 429/5xx, hết hạn mức, tiến trình chết không có lỗi cấu trúc | Thử lại có backoff, ngân sách riêng theo khóa |
| `content_quality` | Critic (Trạm 07/12) chấm chưa đạt với report hợp lệ đã gắn hash đầu vào | Vòng sửa chất lượng như hiện nay, ngân sách chất lượng |
| `doctor_decision` | Cổng; cách đọc/nghe thử; chất lượng vẫn kẹt sau khi vai đúng đã sửa hết ngân sách chất lượng; mở lại nội dung đã khóa bởi cổng; chọn phạm vi chỉ bác sĩ quyết được | Một câu hỏi duy nhất cho khóa đó |

Lỗi chưa phân lớp được thì mặc định `code_defect` (phiếu cho dev lead), **không** mặc định hỏi bác sĩ.

### 5.2 Hàm quyết định chung

Một hàm Python duy nhất, ví dụ `decide(job, history) -> Decision`. Tên và module do builder chọn; ưu tiên đặt cạnh mã hiện có. Kết quả là một trong:
- `run`
- `skip_no_change`
- `wait_dependency`
- `route_to_owner(role)`
- `ticket`
- `ask_doctor`
- `retry_after(t)`

Mỗi quyết định ghi kèm một dòng lý do vào `activity.jsonl`.

**Mọi** đường dưới đây phải gọi hàm này trước khi làm. Không đường nào được tự nhả chặn hay tự hỏi.

| Đường | File hiện tại |
|---|---|
| runner trước khi gọi agent và trước khi dựng | `workflows/runner.py` |
| playbook tự xử lý | `workflows/playbook.py`, `repair_service.py:1286–1472` |
| leader/repair worker, nhả hold, chẩn đoán | `workflows/repair_service.py` |
| nút bác sĩ "thử thêm", "giao làm lại" | `workflows/dashboard_operations.py`, `dashboard.py` |
| hàng chờ thử lại sau lỗi dựng | `workflows/production_retry.py` |
| tạo câu hỏi bác sĩ | `workflows/doctor_questions.py` |

**Quy tắc của hàm** (mỗi quy tắc phải có test):

- **Q1 Không đổi thì không chạy.** Lần hỏng trước cùng khóa đã có, và kể từ đó không có cái nào sau đây, thì trả `skip_no_change`:
  - (a) `input_hash` của target đổi;
  - (b) phiếu kỹ thuật được đóng kèm commit;
  - (c) quyết định của bác sĩ đã áp dụng;
  - (d) bằng chứng mới được ghi.
  Áp cho agent, dựng, chấm, chẩn đoán.
- **Q2 Lỗi tất định không phải tạm thời.** ZodError, lỗi validator, `ValueError` của domain, lỗi scope và lỗi hash khóa không bao giờ thành `transient`. Exception không rõ thì là `code_defect`, không phải `transient`. Hiện `production_retry.py:71–76` coi mọi thứ ngoài `ValueError` là transient; phải đảo lại.
- **Q3 Kiểm quyền trước khi gọi.** Tính giao giữa target của sự cố và quyền ghi của vai ở revision hiện hành (danh sách file/cảnh được phép theo khóa y khoa và phạm vi sửa).
  - Giao rỗng thì `route_to_owner` vai có quyền.
  - Không vai nào có quyền: nếu target là `src/`/`video/` thì `ticket`; nếu target là nội dung đã khóa bởi cổng thì `ask_doctor`.
- **Q4 Đủ đầu vào mới gọi.** Bước có điều kiện tiên quyết (file bắt buộc, handoff Shorts, duyệt còn hiệu lực) thì kiểm trước. Thiếu thì trả `wait_dependency` với tên thứ còn thiếu, không gọi agent.
- **Q5 Câu trả lời không đổi khóa.** Trả lời câu hỏi chỉ thêm `decision` vào lịch sử sự cố. Khóa giữ nguyên; câu hỏi đóng; Q1(c) cho đúng một lượt chạy.
- **Q6 Một câu hỏi cho một khóa.** Đã có câu mở hoặc đã trả lời cho khóa thì không tạo câu mới, chỉ đính bằng chứng mới vào câu/sự cố cũ.
- **Q7 Ngân sách tách lớp.** Ngân sách chất lượng (`review_budget.py`) chỉ trừ khi critic nộp report hợp lệ đã gắn hash đầu vào. Lượt agent hỏng, lượt sửa định dạng report, lượt hết giờ tính vào ngân sách kỹ thuật theo khóa: tối đa 2 lượt mỗi khóa; hết thì `ticket`, không hỏi bác sĩ. Cấp thêm ngân sách không bỏ qua Q1–Q4.
- **Q8 Tái dùng kết quả.**
  - Chấm lại cùng hash gói critic đọc và cùng phiên bản tiêu chí thì trả kết quả cũ, không gọi critic, không trừ lượt. Ngoại lệ: dev lead/bác sĩ yêu cầu chấm lại có ghi lý do.
  - Chẩn đoán cùng khóa thì dùng lại kết luận đã có.
- **Q9 Hết giờ thì làm tiếp.** Bước nhiều phần (storyboard theo gói) lưu checkpoint đã kiểm ở biên từng phần, gắn hash đầu vào và phiên bản hợp đồng. Lượt sau chỉ làm phần thiếu/sai. Hai lượt liền không thêm phần nào thì `ticket`.
- **Q10 Agent trả kết quả có cấu trúc.** Runner nhận `submitted | waiting_dependency | returned_out_of_scope | blocked_with_reason | submission_rejected` kèm bằng chứng, rồi đưa vào `decide`. "Agent không làm đổi trạng thái" không còn là lỗi chung chung. Ví dụ:
  - research dừng có `blocked-reason.md` là `blocked_with_reason`;
  - writer được bảo giữ nguyên script là `submitted` không đổi, không phải lần viết lại thất bại.

**Phiếu kỹ thuật.** Dùng đường có sẵn `topics/dev-tickets/` (`repair_service.py:1952–1977`), thêm:
- dedup theo khóa (một phiếu mở cho một khóa);
- trường `incident_key`, `klass`, `status: open|fixed|wontfix`, `fixed_by: <commit>`.

Dev lead đóng phiếu kèm commit thì Q1(b) cho đúng một lượt chạy có kiểm soát. Có lệnh CLI để dev lead đóng phiếu (tên do builder chọn, ví dụ `healthvideo ticket close <id> --commit <sha>`).

**Dữ liệu cũ.** Sự cố, câu hỏi, phiếu và `leader-repair.yaml` hiện có phải đọc được, ánh xạ sang khóa mới (`legacy`). Các câu hỏi mở hiện tại của PYH-001/002/004 được phân lớp lại khi xưởng bật: câu kỹ thuật chuyển thành phiếu và đóng câu hỏi kèm ghi chú, không xóa lịch sử.

**Playbook.** `profiles/factory-playbook.yaml` chỉ thêm. Luật cũ trùng chức năng với hàm chung thì thêm mục mới đánh dấu thay thế (ví dụ `supersedes: PB-0xx`); mã bỏ qua luật bị thay thế.

### 5.3 Kiểm sớm bằng đúng validator của bộ dựng (gói P3 agy, P4 codex)

- **P3 (agy):**
  - Thêm điểm vào `video/scripts/validate-render-input.ts`: đọc một hoặc nhiều file render-input JSON (UTF-8), gọi đúng `RenderInputSchema.safeParse` ở `video/src/types.ts`, rồi chạy các hàm thuần kiểm điều kiện component.
  - Tách các điều kiện component ra khỏi `R5ShotScene.tsx` / `R5LiverLeakSignature.tsx` thành hàm thuần dùng chung cho renderer và validator, gồm `failShot` của ZoomChain, ScaleChain, TakeawayCard, CreditCard (cần asset metadata), R5LiverLeakSignature (clock/mốc action), VnLabSheet, ReferenceDistribution, StoryShot.
  - In JSON `{ok, issues:[{path, scene_id, shot_id, clip_id, code, message}]}`; mã thoát khác 0 khi có issue.
  - Không Remotion, không trình duyệt, không audio.
  - Không thêm dependency: dùng type-stripping của Node 26 hoặc công cụ đã có trong `video/node_modules`. Builder chọn, ghi lý do.
  - Có test Vitest cho validator và cho từng hàm điều kiện.
- **P4 (codex):**
  - Sau `storyboard_design` (trước khi nộp cổng y khoa), dựng render-input **ước lượng** bằng cùng serializer với lúc dựng (`render/input.py::build_render_input`), từ storyboard đã retime/resolve và audio placeholder hợp lệ, cho video dài và từng clip. Gọi validator P3.
  - Lỗi thành sự cố `deterministic_data`, target là cảnh/shot, giao `storyboard_director`.
  - Sau alignment thật, trước Remotion, chạy lại trên props thật. Lỗi thì không gọi Remotion.
  - `render/chunked.py` và `long_form.py` không bọc mất lỗi gốc: lỗi Remotion mang mã cấu trúc tới `decide` (Q2).
- **Lệch hợp đồng còn lại** (báo cáo A, bảng 6 nhóm):
  - `source_card.year/pmid/doi`;
  - whitespace trong đường dẫn media;
  - `license_url`;
  - `stat_gauge.value` chữ số ASCII;
  - alias `visual_takeaway`.
  Python siết lại bằng TS trừ khi TS sai rõ ràng. Có test parity: cùng một payload qua Pydantic và validator TS phải cho cùng kết quả. `journal` đã sửa ở 11e69ca.
- **Thời lượng clip:** ba nơi dùng ba khoảng khác nhau:
  - precheck: 1980–4860 frame;
  - kế hoạch Shorts: 1800–2700;
  - clip thường: 1800–5400.
  Gom về một nguồn chung trong `domain/clip_plan.py`; precheck và lúc dựng dùng cùng hằng số và cùng 90 frame CTA. Khoảng nào đúng: mục 9.
- **R5 đo giọng thật** (22 câu): giữ ngưỡng. Precheck ước lượng dùng biên an toàn hẹp hơn đủ để ±10% sai số ước lượng vẫn qua lúc thật (như P1.2 cũ làm cho ngân sách hình). Lúc thật vẫn hỏng thì lỗi là `deterministic_data` giao storyboard_director với đúng cảnh/shot. Không dựng lại khi storyboard chưa đổi (Q1).

### 5.4 Góp ý y khoa phải có vị trí (gói P5 codex, P6 agy)

- **Server (P5):** mọi điểm nhận góp ý cổng (app, Telegram, CLI reject) kiểm ID dòng/cảnh **có thật** trong revision trước khi ghi phiếu (hiện chỉ kiểm regex ở `decision_card.py:128–132`). Không hợp lệ thì trả lỗi ngay cho người nhập, không ghi rejection.
- **Phiếu cũ thiếu vị trí:** hỏi bổ sung **một** lần (Q6), giữ audit trail.
- **Giao diện (P6):** modal từ chối/góp ý cho chọn ID dòng/cảnh hợp lệ kèm trích đoạn, báo lỗi ngay tại ô. Ô "Ý khác" không được gửi khi trống vị trí.

### 5.5 Hash phát âm và approval cũ (gói P5 codex)

- Approval mới ghi `hash_scheme` (phiên bản). Xác minh approval cũ theo scheme của nó; không ghi đè approval.
- Snapshot cách đọc đã duyệt theo revision; chỉ hash các mục mà văn bản thực sự đem tổng hợp (cả clip) dùng tới.
- Khi lệch, hiện đúng file và mục lệch, đi luồng PIN hiện có.

### 5.6 Tài sản/hình (gói P5 codex)

- Preflight trả đích stage/asset ID trước khi storyboard tạo shot dùng hình.
- Catalog vắng là hợp lệ khi không shot nào khai `asset_paths`; đọc catalog có điều kiện.
- CreditCard ở revision không dùng tài sản ngoài: validator P3 báo sớm, storyboard chọn component khác.
- `FileNotFoundError [WinError 3]`: chưa rõ gốc. Ghi traceback kèm thao tác, source/dest, độ dài path vào phiếu để lần sau chẩn đoán được (`code_defect`).

### 5.7 Hiển thị trong app (gói P6 agy)

- Dự án `awaiting_dev` hiện nhãn "Chờ sửa kỹ thuật" kèm một câu tóm tắt và ngày mở phiếu. Không có nút cho bác sĩ.
- Trang chủ có đếm phiếu kỹ thuật đang mở.
- Câu hỏi bác sĩ chỉ hiện lớp `doctor_decision`.

## 6. Chia gói và chủ file

Mỗi file đúng một chủ. Test của file nào thì chủ file đó viết.

| Gói | Người | File (chủ duy nhất) | Phụ thuộc |
|---|---|---|---|
| **P1 Lõi quyết định, sự cố, phiếu, ngân sách** | codex `gpt-6.2-sol` | `workflows/repair_service.py`, `playbook.py`, `doctor_questions.py`, `review_budget.py`, `production_retry.py`, `failures.py`, `dashboard_operations.py`, module mới của `decide` nếu cần; thêm mục cuối `profiles/factory-playbook.yaml`; `cli.py` **chỉ lệnh ticket** | Không |
| **P2 Runner, kết quả agent, quyền, checkpoint, tái dùng chấm** | codex | `workflows/runner.py`, `agents.py`, `product_review.py`, `script_review.py`, `scoped_review.py`, `storyboard_design.py`, `storyboard_parts.py`, `shorts_plan.py`, `expert.py`, `prompts/*.md` | Giao diện `decide` của P1 |
| **P3 Validator TS** | agy `gemini-4-neon-medium` | `video/src/types.ts`, `video/src/scenes/R5ShotScene.tsx`, `video/src/medanim/R5LiverLeakSignature.tsx`, module hàm điều kiện mới trong `video/src/`, `video/scripts/validate-render-input.ts`, test TS | Không |
| **P4 Kiểm sớm phía Python, lỗi dựng có cấu trúc, parity** | codex | `workflows/draft.py`, `produce.py`, `long_form.py`, `render/input.py`, `render/quality.py`, `render/chunked.py`, `render/remotion.py`, `domain/quality_standards.py`, `domain/clip_plan.py`, `domain/storyboard.py`, `domain/hook_outro.py` | P3 (định dạng JSON), P1 (mã lỗi) |
| **P5 Cổng, góp ý có vị trí, phát âm, tài sản** | codex | `workflows/gate_review.py`, `domain/gate_review.py`, `tts/pronunciation.py`, `workflows/decision_card.py`, `dashboard.py`, `rework.py`, `telegram_bot.py`, `cli.py` phần reject, `workflows/step_preflight.py`, `adopt_r5.py`, `visuals/medanim_assets.py` | P1 (sự cố, Q6) |
| **P6 Giao diện** | agy | `workflows/dashboard.html` | API của P1/P5 (trường JSON thống nhất trước) |

Thứ tự:
1. **Đợt 1:** P1 (codex) cùng P3 và P6 (agy) chạy song song. P1 viết giao diện `decide`/`Incident` và mã lỗi chuẩn **trước tiên**, vào `docs/superpowers/plans/2026-11-28-fix-escalate-interfaces.md`, để các gói sau dùng chung.
2. **Đợt 2:** P2, P4, P5 (codex, ba worktree riêng, không chung file).
3. **Đợt 3:** dev lead tích hợp, chạy toàn bộ test, phát lại (mục 8).

Các file có hai chủ ở hai đợt (không chồng thời gian):
- `cli.py`: P1 sửa phần ticket ở đợt 1, P5 sửa phần reject ở đợt 2.
- `workflows/dashboard.py`: P1 thêm API đọc trạng thái `awaiting_dev` và danh sách phiếu ở đợt 1; P5 sửa phần nhận góp ý ở đợt 2.

Trạng thái `awaiting_dev` đã có sẵn (`repair_service.py:1737–1739`). P1 sở hữu việc chuyển vào và ra khỏi trạng thái này (ra khi phiếu đóng kèm commit). P1 ghi hợp đồng JSON của API trong file giao diện ngay đầu đợt 1, để P6 làm theo mà không phải chờ.

Mỗi gói một nhánh/worktree, một brief tự đủ. Dev lead đọc toàn bộ diff, chạy test, gom lỗi thành một vòng sửa gửi đúng người. Agy sai hai vòng liền thì chuyển codex.

## 7. Kiểm chứng trong từng gói

- Mỗi quy tắc Q1–Q10 có ít nhất một test tái hiện đúng ca thật trong báo cáo, ví dụ:
  - CH01 ZodError dựng lại 8 lần → Q1+Q2 chặn từ lần 2;
  - editor được giao lỗi schema dùng chung → Q3 ra `ticket`;
  - chấm vòng 3 cùng hash → Q8;
  - storyboard hết giờ 7 lần → Q9;
  - "Góp ý chưa có vị trí" 12 lần → 5.4 chặn lúc nhập;
  - trả lời "thử lại" tạo câu mới → Q5/Q6.
- Test parity Python↔TS (5.3).
- pytest toàn bộ, Ruff, Vitest toàn bộ, `tsc --noEmit` sạch. Không chạy pytest cùng lúc với Vitest.

## 8. Nghiệm thu đợt sửa (dev lead, trước khi bật xưởng)

1. **Phát lại lịch sử:** cho hàm `decide` chạy trên 163 câu hỏi và 519 lượt agent đã ghi (đọc log, không gọi agent). Báo cáo:
   - bao nhiêu câu sẽ còn là `ask_doctor` (mục tiêu ≤ khoảng 14, đúng nhóm chuyên môn);
   - bao nhiêu lượt bị `skip_no_change`/`route_to_owner`/`wait_dependency`;
   - liệt kê mọi câu chuyên môn thật bị chặn nhầm (mục tiêu 0).
2. **Validator TS** chạy trên storyboard thật của PYH-001/002/004. Phải bắt được lỗi CH06 CreditCard S43 của PYH-002 mà không dựng.
3. Bật xưởng cho PYH-001/002/004. Theo dõi đến khi mỗi dự án tới cổng tiếp theo hoặc `awaiting_dev`. Ghi số câu hỏi bác sĩ, số lượt agent, số lần dựng hỏng vào `note` của FIX.ESCALATE.
4. `docs/progress.yaml` FIX.ESCALATE thành `done` khi 1–3 đạt.

## 9. Để builder quyết / còn mở

- Tên module và hàm `decide`, cách lưu lịch sử sự cố (file theo dự án hay mở rộng `leader-repair.yaml`): builder quyết, miễn đọc được dữ liệu cũ.
- Cách chạy TS không thêm dependency: builder quyết.
- **Quyết định của dev lead (bác sĩ xem lại khi đọc):**
  - **Siết Python cho khớp TS không áp ngược lên dữ liệu đã duyệt.** Bản đã duyệt vẫn xác minh hash như cũ, không nạp lại bằng model mới để đánh giá lại. Nếu dữ liệu cũ vi phạm, validator trước khi dựng báo lỗi `deterministic_data`. Đó cũng là lỗi mà bộ dựng TS sẽ báo, chỉ sớm hơn, nên không có gì bị chặn thêm.
  - **Hash phát âm theo mục dùng tới** đã được bác sĩ đồng ý 28/11 (commit d9de166). P5 chỉ ghi phiên bản scheme và giữ xác minh bản cũ.
  - **Phát lại lịch sử (mục 8) là ước lượng:** không tính lại được `input_hash` của lượt cũ.
    - Khóa dùng các trường còn lại; hash file chỉ dùng khi log còn ghi.
    - Kết quả số lượt tránh được là cận dưới.
    - "0 câu chuyên môn bị chặn nhầm" kiểm trên khoảng 14 câu chuyên môn đã biết: tất cả phải còn `ask_doctor`.
  - **Thử lại lỗi tạm thời:** tối đa 3 lượt mỗi khóa, chờ 2, 10, 30 phút. Đây là ngân sách riêng, không chung với 2 lượt kỹ thuật của Q7. Hết lượt thì `ticket`.
  - Model codex là `gpt-6.2-sol` (bác sĩ 28/11: thay 6.1 ở mọi chỗ).
- **Thời lượng clip dọc 9:16 (bác sĩ 28/11):** "tùy vào ý muốn trình bày trọn vẹn, không cần bó hẹp vào 1 khung thời gian".
  - P4 bỏ các khoảng 60–90 / 66–162 / 60–180 giây làm luật chặn nội dung.
  - Chỉ giữ một trần kỹ thuật duy nhất trong `domain/clip_plan.py`: giới hạn nền tảng của Shorts, 180 giây (5400 frame, tính cả hook, outro và 90 frame CTA). Precheck, kế hoạch Shorts và lúc dựng dùng cùng hằng số này.
  - Độ dài cụ thể do biên kịch/đạo diễn chọn để ý được trình bày trọn vẹn.
  - Clip vượt trần là lỗi `deterministic_data` giao người lập kế hoạch clip.
  - Không có sàn tối thiểu ngoài việc clip phải có nội dung ngoài hook và outro.
