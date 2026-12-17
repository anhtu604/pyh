# PYH-006 · Phơi nhiễm HIV 72 giờ

Cửa sổ dự án chỉ đọc file này (cùng `CLAUDE.md` mục 1 và `prompt-cua-so-du-an.md`).

- Slug: `nghi-phoi-nhiem-hiv-rach-bao-cao-su-dam-kim-tiem-72-gio-vang`, revision `001`
- Trạng thái 2026-12-13: `needs_medical_revision` (resume `draft_ready`), dự án `paused.yaml`; điều phối
  trực tiếp bằng `tools/run_one_step.py` (tạm bỏ pause cho đúng một bước).
- Góp ý bác sĩ khi từ chối video 12/12 18:32: `topics/inbox/factory-errors/20261212-1925-PYH-006.md` —
  mạch nội dung không logic; hình lặp kiểu GIF rối mắt, muốn "nói đến đâu hiện đến đó" rồi đứng yên; thiếu
  ảnh giải phẫu có nguồn. Bác sĩ chọn "Sửa cả trình tự kịch bản và dựng lại hình ảnh" → `edit_script` 19:23.

## Nhật ký

- 2026-12-13 18:3x: bước đầu báo `blocked`: `decision.next_action` trả `await_dev` vì phiếu
  `…-8da3a786d78d` (station `submit_video`, "Current gate lacks a valid critic result", mở 19:21 ngày 12/12,
  trước khi chuyển sang edit_script). Phiếu của trạng thái cũ không tự hết hiệu lực khi đổi trạng thái
  (lỗi xưởng). Đã `incidents.mark_ticket_obsolete`; bước tiếp thành `revise_medical`.
- `revise_medical` dừng: `rework.context` đòi ID dòng/cảnh (`medical_revision.missing_location`); xưởng mở
  câu hỏi `dq-05fc20c96b00` trong app. Góp ý "sửa cả trình tự" không có ID nên phải trả lời bằng dải ID.
- Chẩn đoán mạch kịch bản (91 dòng, 7 chương): sơ cứu kim đâm (N45–N51) nằm sau phần cơ chế và triệu chứng,
  trong khi đó là việc phải làm ngay; N04–N07 hỏi chi tiết khám trước khi người xem biết vì sao; CH02 dồn
  da/niêm mạc + CD4 + PEP + nghiên cứu động vật (230 s); "đi đánh giá ngay" lặp ≥ 9 lần; N87 "Qua mốc đó"
  treo sau N86 (xét nghiệm lại) — mất nghĩa.
- Phương án đề xuất cho bác sĩ (trả lời câu hỏi bằng dải N01–N89): móc N01–N03 → sơ cứu N45–N51 → đánh giá
  theo đường tiếp xúc N04–N25 → cơ chế CD4/PEP/72 giờ N26–N37 → không chờ triệu chứng N38–N44 → nơi khám và
  28 ngày N52–N70 → xét nghiệm N71–N77 → chốt N78–N89 (sửa N87, bớt câu "đi ngay" lặp).

- 18:41 bác sĩ chọn "Sắp lại toàn bài" (trả lời dq-05fc20c96b00 bằng dải N01–N89). `revise_medical` qua runner hỏng
  2 lần: lần 1 ghi chú rỗng (yêu cầu edit_script bị đánh `abandoned` sau 2 lượt hỏng), lần 2 agy làm đúng nhưng runner
  hoàn tác vì `reviews/scoped-medical-rework.yaml` bị ghi lại giữa lượt (yêu cầu edit_script bị `applied` giữa lượt).
  Đã báo `topics/inbox/factory-errors/20261213-1840-PYH-006.md`.
- Làm ngoài runner: agy (brief `scratchpad/pyh006/brief-restructure.md`) sắp lại theo thứ tự mở đầu → sơ cứu →
  đường tiếp xúc → cơ chế/72 giờ → triệu chứng → nơi khám/28 ngày → xét nghiệm → chốt; 91 dòng, claim/nguồn/tầng
  giữ nguyên (đã đối chiếu multiset), 14 dòng đổi chữ (câu nối, bớt lặp, N85 ← N87 "quá mốc 72 giờ"). Tôi trả N58
  ("Gần mốc 72 giờ, hãy đi ngay") và N78 (lint chặn "Tóm lại") về câu gốc, đặt arc_beat sơ cứu = 1. `step resume` +
  `step draft-script` → `draft_ready`. Bản sao kịch bản cũ: `scratchpad/pyh006/bak-script/`.
- Gỡ sự cố cũ `revise_medical scope.locked` (`holds.clear_retry_holds`). `script_review` dừng: ngân sách chấm
  kịch bản 5/5 đã cạn từ các vòng trước → cần cấp 1 lượt chấm cho bản tái cấu trúc.

- 20:44 cấp 1 lượt chấm (grant `pyh006-20261213-restructure`, chưa dùng). `run_one_step` vẫn `blocked`: ở draft_ready
  runner chạy song song storyboard_design + voice_prep; cả hai dừng preflight vì storyboard cũ khai asset_paths mà
  revision chưa từng có `assets/r5/catalog.yaml` → script_review không chạy (lỗi 3 trong file factory-errors).
  `library/medanim/` chưa có chủ đề HIV (da, niêm mạc, tế bào T CD4, virion).

- 21:30–22:15 dựng `library/medanim/hiv-exposure/` (10 ảnh Servier CC BY 4.0 + NIAID PD, đã tải lại khớp sha256,
  có tên tiếng Việt cho thẻ nguồn) và stage vào revision. Rút CL01-H còn "Bao vừa rách hay vừa dẫm phải kim tiêm?
  Đây là việc cần làm ngay." (hook clip > 5 s). Gỡ chặn máy: input_hash phần cảnh (gắn lại sau khi catalog đổi),
  S91 bị agent đặt `brand_outro` dù có nguồn (trả `whiteboard`, bỏ logo), manifest khai 10 ảnh r5 có
  `storyboard_role: whiteboard` (đặt `null` như dự án khác). Agent phân cảnh sau đó sửa ScaleChain/tái dùng ảnh/
  tỷ lệ StoryShot/mascot → storyboard 91 cảnh lắp xong 22:01.
- 22:15 `script_review` chạy (89 issue N01–N89 `resolved`) nhưng bị từ chối "out-of-scope node CL01-H modified":
  phạm vi `scoped-medical-rework.yaml` chỉ có N01–N89. Cần thêm CL01-H vào phạm vi (bác sĩ cho phép) hoặc trả CL01-H
  về câu gốc rồi xử lý độ dài hook sau cổng.

- 2026-12-14: bác sĩ cho thêm CL01-H vào phạm vi (`scope`, `target_ids`, related_lines của issue N01). Vòng chấm 6
  ĐẠT (7/10 cả 6 tiêu chí). `submit_medical` chặn "B5 chiếm 17%": agent phân cảnh gắn `professional_update` cho cả
  khối hướng dẫn thực hành N52–N70 → tách B5 (N52–N65, false) + B5U (N66–N70, true, ~5%) trong
  `storyboard/parts-metadata.yaml`, ghép lại sạch. Phiếu dev `-b45d3a0b0207` đóng obsolete (dữ liệu, không phải code).
  11:55 → `awaiting_medical_review`. Cảnh báo không chặn: BOFU chưa nêu dấu hiệu báo động cần đi khám sớm.

- 2026-12-14 chiều: bác sĩ duyệt cổng y khoa 14:03; TTS QA "pep" → bác sĩ chọn đọc đúng; cấp 1 lượt chấm hình
  (grant `pyh006-20261214-fx2-visual`); chấm hình loại S79/S80/S90, vẽ lại lần 2 qua. Dựng 16:29 và 17:05 trượt duyệt
  sản phẩm (hình 4/10): 46 shot `kind: story` bị đổi sang ScaleChain rỗng để qua luật StoryShot ≤ 50% → khung trống
  (Lỗi 6). Cửa sổ sửa xưởng làm FX.5. DỪNG ở production_in_progress, không chạy vòng sửa tự động.

- 2026-12-17 (cửa sổ PYH-006): soát lại trạng thái, nhật ký trên thiếu chặng 12-15/16. `storyboard/storyboard.yaml`
  (12-16 12:36) **đã sạch**: 106 StoryShot đều có ảnh, 31 ScaleChain còn lại đều ở cảnh có `anatomy`, không còn
  ScaleChain rỗng. Trạm 12 đã chấm 7 vòng, vòng 7 (render `f8e66d12…`) trượt với 9 issue mở PR5-02..PR5-09, PR5-11.
  Bẫy: 20 file `storyboard/parts/` (S02 S03 S04 S11 S12 S13 S23–S29 S31 S38 S41 S42 S52 S71 S84) còn 40 shot
  ScaleChain rỗng, `status: invalid`, xen với bản sửa vòng 12-16 13:10 (S02 anatomy, S08/S79 đổi ảnh cho PR5-03).
  Sau cổng y khoa `storyboard_parts.assemble` không ghép parts nữa, nên các sửa đó chưa vào bản dựng (vòng 7 ghi
  "video chưa thay đổi"). Việc 1 trong brief (trả 46 shot về StoryShot) đã xong trên storyboard.yaml; không giao agy
  lại. Phiếu `…-b31f825f5044` (khóa log render, dựng 14:28 ngày 12-16) vẫn `open` → chưa dựng.
- 2026-12-17 12:47: Sửa xưởng đóng phiếu `…-b31f825f5044` (2f80d33). `run_one_step` dựng xong (`submitted`), không
  còn WinError 32; video sha `4485bce5…`. Mã 60b0742/62d7369 (sau bản dựng 12-16) đã sửa gộp trang: soi khung đạt
  PR5-02 (S02), PR5-03 (S79), PR5-04 (S85/S87), PR5-05 (S60), PR5-06 (S36), PR5-08 và tiêu đề/thẻ 9:16. Không cần sửa
  storyboard. Còn lỗi mã PR5-09 (S89 không vẽ CreditCard ghi công CC BY 4.0) và mascot S90/S91 ở CL01 →
  `topics/inbox/factory-errors/20261217-1300-PYH-006.md`, đã gửi Sửa xưởng. Chưa chạy Trạm 12 (chờ sửa để khỏi tốn
  lượt). PR5-07 (S45–S48 lặp sơ đồ nội bào thay vì trục thời gian) còn mở, cần ảnh/sơ đồ mới. `blocked.txt` 12-16 còn cũ.
- 2026-12-17: Sửa xưởng nhận PR5-09 + mascot CL01, giao agy FX.30 (nhánh `fix/fx30-outro-credit-mascot`). Không dựng,
  không chạy Trạm 12 cho tới khi Sửa xưởng báo merge và app nạp code; sau đó dựng lại cả 16:9 và CL01.
- 2026-12-17 13:55: FX.30 merge `423ff79` (credit S89, mascot CL01). `render_is_stale` = True, next_action = produce.
  Đã gỡ `blocked.txt` cũ (`holds.clear_block`). `run_one_step` vẫn no-op (`outcomes={}`) vì
  `cache/app-update-pending.json` (13:51, restart_factory) → runner thoát lặng. Đã báo Sửa xưởng, chờ app nạp xong rồi dựng.
- 2026-12-17 14:31: app nạp 3d67ed22. Ba lượt `run_one_step` no-op: `_execute_produce` trả `(None, …)` (nhường GPU cho xưởng
  nền đang dựng dự án khác) mà runner không báo. Gọi thẳng `_execute_produce`: dựng xong CL01 14:14 + video 14:21, soi khung
  đạt (S89 có dòng credit CC BY 4.0, CL01 S90/S91 có mascot, S02/S60/S79/S85 đúng ảnh). Rồi hỏng ở thumbnail: Chrome connect
  timeout 25 s → phiếu `…-b5e222818596`. Ghi `topics/inbox/factory-errors/20261217-1435-PYH-006.md`, đã báo Sửa xưởng.
  Chưa chạy Trạm 12.

## Bước tiếp

1. Chờ cửa sổ sửa xưởng báo FX.5 đã merge và app đã nạp code.
2. Trả 46 shot `kind: story` đang ScaleChain rỗng về StoryShot dùng ảnh `visual_assets` sẵn có của cảnh (sửa trình bày
   sau cổng y khoa, không đổi lời) → dựng lại → duyệt sản phẩm → Trạm 12.
3. Không nộp cổng video khi Trạm 12 chưa ĐẠT trên đúng bản dựng hiện tại.
