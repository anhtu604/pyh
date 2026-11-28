# Báo cáo FIX.ESCALATE P1

Worktree `fix/esc-p1`, điểm xuất phát `090045a`. Đã thực hiện Task 1.1 → 1.2 → 1.3 → 1.4. Giao diện được ghi và cờ `report-p1-interfaces-ready.txt` được tạo sau khi 7 test của Task 1.1 đạt.

## Tệp thay đổi

| Khu vực | Tệp |
|---|---|
| Quyết định và phân loại | `src/healthvideo/workflows/incidents.py`, `src/healthvideo/failures.py` |
| Thử lại, chẩn đoán và sổ định hướng | `src/healthvideo/workflows/production_retry.py`, `repair_service.py`, `playbook.py` |
| Câu hỏi và các vòng chấm | `src/healthvideo/workflows/doctor_questions.py`, `review_budget.py` |
| App và CLI | `src/healthvideo/workflows/dashboard_operations.py`, `dashboard.py`, `src/healthvideo/cli.py` |
| Hồ sơ | `profiles/factory-playbook.yaml` thêm cuối tệp mục `PB-007` thay thế `PB-004` đến `PB-006` |
| Test | `tests/workflows/test_incidents.py`, `test_dashboard.py`, `test_dashboard_operations.py`, `test_doctor_questions.py`, `test_playbook.py`, `test_production_retry.py`, `test_repair_service.py`, `test_review_budget.py`, `tests/test_cli.py` |
| Bàn giao | `docs/superpowers/plans/2026-11-28-fix-escalate-interfaces.md`, `report-p1-interfaces-ready.txt`, `report-p1-codex.md` |

## Kiểm theo từng task

| Task | Test | Kết quả |
|---|---|---|
| 1.1 | `test_key_ignores_message_and_evidence`, `test_key_changes_with_input_hash`, `test_normalize_legacy_reason`, `test_classify_zod_render_error_is_deterministic`, `test_unknown_exception_is_code_defect`, `test_timeout_is_transient`, `test_valueerror_domain_is_deterministic` | 7 đạt |
| 1.2 | `test_same_key_after_failure_skips`, `test_release_reasons_grant_one_run` (4 lý do), `test_deterministic_never_retry_after`, `test_transient_backoff`, `test_scope_route`, `test_missing_inputs_wait`, `test_answer_grants_exactly_one_run`, `test_technical_budget_two_then_ticket`, `test_doctor_decision_classes_still_ask` (5 mã), `test_unclassified_defaults_to_ticket` | 17 đạt |
| 1.3 | `test_open_ticket_dedups_by_key`, `test_close_ticket_releases_once`, `test_legacy_records_load`, `test_incident_claim_is_exclusive`, `test_cli_ticket_close` | 5 đạt |
| 1.4 | `test_ch01_zod_not_rerendered`, `test_retry_answer_does_not_create_new_question`, `test_technical_failure_does_not_consume_quality_budget`, `test_code_defect_opens_ticket_not_question`, `test_doctor_retry_button_records_release`, `test_api_dev_tickets`, `test_diagnosis_reused_same_key` | 7 đạt |

Các ca bổ sung kiểm việc cấp đúng một lượt sau khi đóng phiếu, giữ một câu hỏi Trạm 12 khi số vòng thay đổi, giữ hồ sơ phiếu khi tái phát, và chuyển lỗi tạm thời thành phiếu sau ba lượt thử lại. Nhóm hồi quy P1 chọn theo tên đạt 96 test. Lượt chạy tám tệp test P1 đạt 320 test. Lượt kiểm bảy tệp lõi sau các vá cuối đạt 174 test. Lượt kiểm tương thích cho sự cố, thao tác dashboard và phiếu QA giọng đạt 51 test.

## Quyết định triển khai

- Lượt đặt chỗ của critic được giữ trong sổ để khôi phục sau gián đoạn. Vòng chất lượng chỉ tăng khi người nhận đã xác thực báo cáo và gắn hash đầu vào. Các mục lịch sử cũ vẫn đọc được.
- Trạng thái hiển thị thử lại dùng phép đọc không sử dụng quyền chạy. Đường thực thi giữ khóa theo sự cố trước khi quyết định. Phiếu đóng ghi một lần quyền thử lại, kể cả khi gửi lại lệnh đóng cùng SHA.
- Các lỗi cũ có cấu trúc chưa đủ dùng mã `legacy:`, lấy đầu vào từ đích nhận diện được hoặc từ gói dựng của revision hiện hành. Chẩn đoán cũ và mới lưu trong log dự án. Phiếu mới dẫn tới chẩn đoán chứa danh sách test và brief qua `evidence`.
- Các luật thử lại storyboard `PB-004` đến `PB-006` được thay bằng kiểm đầu vào và lịch sử sự cố. Việc tự thử lại chung khi thiếu luật bị bỏ. Lỗi tạm thời có tín hiệu xác định vẫn được thử sau 120, 600 và 1.800 giây.
- Phạm vi câu hỏi chuyên môn gồm phát âm, nghe QA, nội dung bị kẹt và quyết định thuộc cổng. Câu hỏi kỹ thuật cũ được lưu vào lịch sử khi repair worker chuyển lỗi tương ứng sang phiếu. Luồng PIN hiện có và ngưỡng chất lượng giữ nguyên.
- `RTK.md` vắng ở worktree và checkout chính. Đã dùng các chỉ dẫn AGENTS được cung cấp, bàn giao và thiết kế đã lưu trong repo.

## Bàn giao ngoài phạm vi P1

- P2 nối `runner.py` với `claim_incident`, `decide` và `record_attempt` ngay quanh lượt gọi agent, dựng và chấm. Cùng gói xử lý tái dùng báo cáo theo đầu vào và tiêu chí, checkpoint, kết quả có cấu trúc và quyền ghi cụ thể theo bước.
- P4 truyền `IncidentError` xuyên chuỗi dựng với đích và mã từ validator. Chuỗi lỗi cũ không còn nguyên nhân có cấu trúc được xử lý theo đường tương thích `legacy:`.
- P5/P6 bổ sung vị trí góp ý cổng và phần hiển thị phiếu từ hợp đồng hiện có. P1 chỉ thêm route `GET /api/dev-tickets` và trường `awaiting_dev` trong payload dashboard.

| Test ngoài phạm vi | Đề xuất cập nhật |
|---|---|
| `tests/e2e/test_r5_quality_offline.py`, `tests/workflows/test_review_redo.py` | Lấp ngân sách bằng báo cáo hợp lệ đã gắn hash. Mỗi báo cáo đã xác thực tính một vòng, theo cả đường sửa định dạng. |
| `tests/workflows/test_runner.py` | Kiểm sổ đặt chỗ trước lượt gọi, rồi kiểm ngân sách chất lượng và kỹ thuật độc lập sau khi P2 nối runner. Đường gọi trực tiếp trong fixture hiện vẫn có thể gọi lại critic nhiều lần sau lỗi. |
| `tests/workflows/test_run_queue.py` | Dùng artifact thuộc đúng revision và đúng đích để kiểm quyền chạy lại. Kiểm lần thử thứ ba ở mốc 1.800 giây. |
| `tests/workflows/test_product_review.py` | Ca R5 tất định đã cạn ngân sách kiểm `awaiting_dev` và phiếu kỹ thuật. |
| `tests/workflows/test_tts_qa.py`, `test_factory_recovery.py`, `test_m3_incidents.py` | Ca cùng sự cố kiểm giữ một câu sau khi bác sĩ đã trả lời. Ca khôi phục bản cũ có thể tạo fixture chứa thẻ trùng từ trước để vẫn kiểm việc lưu lịch sử. |
| `tests/workflows/test_m3b_incidents.py` | Kiểm tên `<slug>-<key[:12]>.yaml`, `opened_at` và đọc `tests`/brief từ chẩn đoán được dẫn trong phiếu. |
| `tests/workflows/test_adopt_r5.py` | Kiểm các marker chặn cũ đã được dọn và xác nhận sổ sự cố, lịch sử câu hỏi được giữ lại. |

## Kiểm toàn repo

- `PYTHONPATH=src`, Python từ `E:\Protect Your Health\.venv`, `pytest -q` lần gần nhất đạt **3.395**, hỏng **19**, bỏ qua **4** trong 638,24 giây. Lượt này bắt đầu trước các vá tương thích cuối.
- Chạy lại đúng 19 ca hỏng trên mã cuối cho kết quả **4 đạt, 15 hỏng**. Hai ca thao tác dashboard và hai ca nhả chặn TTS từ hồ sơ cũ đã đạt. 15 ca còn lại nằm trong các tệp của bảng bàn giao, gồm bốn ca kiểm runner trước khi P2 nối ngân sách kỹ thuật.
- `ruff check src tests tools` và `git diff --check` đạt.

Worktree chưa có commit mới. Không bật xưởng hoặc chạy Vitest, NCBI, agent, TTS hay Remotion thật.
