# Quy trình làm video gọn (bản nháp, ghi trong lúc làm thật)

Bắt đầu 2026-12-06 khi bác sĩ tạm dừng xưởng: "coi như chưa có xưởng". Tài liệu này ghi quy trình mà dev lead
dùng để đưa từng video tới sản phẩm, và chỉ ghi những gì đã chạy được trên dự án thật. Mỗi lần làm một bước, cập nhật
mục tương ứng: lệnh đã dùng, mất bao lâu, chỗ vướng, cách gỡ.

## Nguyên tắc

1. **Một người cầm lái mỗi dự án.** Dev lead quyết bước kế tiếp, giao một agent làm, đọc kết quả, chạy bộ kiểm, rồi
   mới sang bước sau. Không có vòng tự thử lại, không có ngân sách lượt chấm, không có phiếu tự mở.
2. **Kiểm trước khi agent kết thúc lượt, bằng đúng bộ kiểm của cổng.** Agent tự chạy
   `healthvideo validate <slug> --step <bước>` và chỉ nộp khi đạt. Một bộ kiểm, một định nghĩa "đạt".
3. **Lỗi thì sửa gốc một lần, không lặp.** Hai lần cùng lỗi ở một bước: dừng, đọc nguyên nhân, sửa nội dung hoặc sửa
   mã, không giao lại y nguyên.
4. **Thiếu nguyên liệu thì làm nguyên liệu trước.** Chủ đề mới cần hình giải phẫu chưa có: dựng thành phần trước khi
   viết storyboard, không để storyboard mượn hình chủ đề khác.
5. **Hai cổng của bác sĩ giữ nguyên.** Duyệt y khoa sau kịch bản/storyboard, duyệt video sau khi dựng; PIN chỉ bác sĩ
   nhập. Chỉ hỏi bác sĩ về y khoa, cách đọc, và hai cổng.
6. **Làm tuần tự từng dự án qua bước nặng** (dựng video), song song chỉ ở bước nhẹ khác tệp.

## Các bước (khung, sẽ điền lệnh thật khi làm)

| # | Bước | Ai làm | Lệnh/đầu ra | Kiểm |
| --- | --- | --- | --- | --- |
| 1 | Chọn chủ đề, câu hỏi người xem | bác sĩ + dev lead | `healthvideo topic add` | — |
| 2 | Nghiên cứu, sổ bằng chứng | codex Sol | `evidence/ledger.yaml` | nguồn thật, không bịa PMID/DOI |
| 3 | Kịch bản | codex Sol | `script/script.yaml` | `validate --step draft` |
| 4 | Kiểm thư viện hình cho chủ đề | dev lead | `anatomy_subject_candidates` theo lời đọc | thiếu → bước 4b |
| 4b | Dựng thành phần giải phẫu thiếu | agy | `video/src/anatomy/*` | vitest, tsc, ảnh tĩnh |
| 5 | Storyboard | agy Neon | `storyboard/storyboard.yaml` | `validate --step storyboard_design` |
| 6 | Cổng y khoa | bác sĩ (PIN) | app | — |
| 7 | Dựng video | dev lead | `healthvideo produce <slug>` | video-qa, contact sheet |
| 8 | Chấm sản phẩm, sửa đúng điểm bị nêu | agy Carbon chấm, Neon sửa | `reviews/product/*` | sửa chỉ điểm bị nêu |
| 9 | Cổng video | bác sĩ (PIN) | app | — |
| 10 | Đóng gói, đăng | dev lead | `healthvideo package <slug>` | — |

## Chỗ xưởng đã làm phức tạp hóa (để không lặp lại)

Ghi từ các lần kẹt 2026-12-06:

- **Phiếu chết:** lỗi được đẩy thành phiếu kỹ thuật thiếu tệp chẩn đoán, không ai nhặt; dự án đứng im không báo
  (PYH-002/004/006). Quy trình gọn: không có phiếu tự động, lỗi về thẳng dev lead.
- **Hai bộ kiểm khác nhau cho cùng cổng:** trong lượt sửa so hash toàn phần, sau lượt mới đồng bộ phần trình bày → agent
  sửa đúng vẫn bị chặn, phải hoàn nguyên (PYH-002). Quy trình gọn: một hàm kiểm duy nhất (`verify_approval_hashes` +
  bất biến trường khóa).
- **Khôi phục checkpoint đè mã dùng chung:** lượt sửa nội dung chụp cả `video/src`, khôi phục làm mất thành phần vừa gộp
  (PYH-001/002/006). Quy trình gọn: agent nội dung chỉ ghi trong thư mục revision; mã dùng chung chỉ đổi qua nhánh.
- **Ngân sách lượt chấm cạn rồi dừng:** 10/10 lượt chấm với 10 lỗi trộn ba người phụ trách (PYH-004). Quy trình gọn: dev
  lead tách lỗi theo người sửa ngay sau lần chấm đầu.
- **Chủ đề mới không có hình:** nhóm `cd4_hiv` có từ khóa nhưng không có thành phần; storyboard mượn hình gout, bị chặn
  92 lượt (PYH-006). Quy trình gọn: bước 4 trước storyboard.
- **Mô hình chậm làm chẩn đoán:** agy Carbon hết giờ 2×10 phút trong khi codex Terra xong 1,5 phút. Quy trình gọn: chọn
  mô hình theo đo thực tế, không theo bậc.
- **Tiến trình cũ ghi lỗi sau khi mã đã sửa:** xưởng chạy mã cũ mở phiếu "bản duyệt không hiện hành" ngay trước khi khởi
  động lại; mã mới kiểm thì đạt (PYH-001). Quy trình gọn: không có tiến trình nền giữ mã cũ.

- **Shot giữ chỗ máy sinh lọt qua bộ kiểm:** storyboard của cả 5 dự án có action `khung_hinh_dan_chuyen` /
  `chuyen_nhip_y_N` và 16 cảnh PYH-001 chỉ dùng `ReferenceDistribution` không dữ liệu; bộ kiểm còn đòi RD có chữ nên
  khuyến khích dùng sai. Quy trình gọn: dev lead soi danh sách component theo cảnh trước khi dựng (một lệnh đếm), và
  bộ kiểm chặn chuỗi giữ chỗ (3D.35).

## Nhật ký làm thật

(Mỗi dự án một mục: bước, lệnh, thời gian, vướng, cách gỡ.)

### PYH-001 — gạo lứt muối mè
- 2026-12-06 17:36: lần dựng cuối do xưởng khởi chạy trước khi tạm dừng; chờ kết quả.
- 18:10: video revision 004 dựng xong (8:42). Chấm sản phẩm vòng 3 chưa đạt: 8 lỗi, tách theo người sửa ngay —
  mã dùng chung (phụ đề 9:16 lấn 22% dưới, cảnh kết R5 mất logo) → agy 3D.34; trình bày storyboard (16 cảnh
  ReferenceDistribution, đứng hình S10/S14, mascot chiếm khung, nhãn S10) → codex sửa trong thư mục revision.
- 18:14: duyệt và gộp 3D.33 (nhãn ZoomChain, nhãn tầng tiếng Việt, phụ đề, màu oxalat, ảnh bìa): tự chạy vitest 587,
  tsc, pytest 384, ruff, soi ảnh tĩnh trước khi gộp. Mất ~10 phút.
- 18:2x: codex hết hạn mức sau 2 phút (chưa sửa gì, so với bản sao lưu) → giao agy Neon cùng brief. agy xong ~25 phút:
  0 ReferenceDistribution, 0 action giữ chỗ, StoryShot 49%, bất biến y khoa đạt. Dev lead tự kiểm thêm: mọi số trên
  màn hình có trong lời đọc (đọc thành chữ), trường khóa giống bản sao lưu từng byte, clip giữ nguyên.
- Đồng bộ hash trình bày: `product_review.recover_presentation_approval_drift(<project>)` (tự kiểm trường khóa rồi mới
  ghi) → `validate --step storyboard_design` đạt. Lệnh `produce` qua CLI không tự đồng bộ, phải gọi trước.
- Trước khi dựng: `produce --tts` mặc định `silent`, phải ghi `--tts vibi`. `produce` đọc từ điển phát âm đang dùng,
  không đọc snapshot của revision: đối chiếu mục từ điển đổi với lời đọc để chắc chắn dùng lại cache, không tốn credit.
- 18:48 dựng lại xong; hết đứng hình S10/S14, cảnh kết có logo. Dev lead tự soi khung (không có lệnh chấm sản phẩm
  ngoài xưởng): còn lỗi bố cục 9:16 (ZoomChain tràn, nhãn 3D nhỏ, ghi công cắt, thẻ lơ lửng) → agy 3D.36, và 5 cảnh
  đặt thông tin nghiên cứu lên sơ đồ cơ chế → agy sửa storyboard vòng 2. Cả hai xong ~20 phút, chạy song song khác tệp.
- Đồng bộ hash lần hai hỏng vì không có bản gốc khớp hash (3D.37): gỡ bằng `save_repair_checkpoint` với bản sao lưu
  trước vòng 2. Bài học: sao lưu storyboard trước MỖI vòng sửa, không chỉ vòng đầu.
- Tự sửa nhãn "Tóm tắt Q1/Q2/Q3" (mã câu hỏi nội bộ lọt ra màn hình) — thêm vào 3D.35 để bộ kiểm chặn mã nội bộ.
- Bẫy: `produce` lần hai in "Rendered video" nhưng không dựng lại, vì `reviews/visual/candidates.yaml` của bản dựng
  trước còn chờ duyệt hình nội bộ → trả video cũ. Luôn so giờ sửa của `renders/video.mp4` sau khi dựng. Gỡ: chuyển
  `candidates.yaml` cũ sang sao lưu rồi dựng lại (cổng bác sĩ không liên quan).
- 19:40 lượt xưởng 1 (bác sĩ cho chạy từng lượt): đạo diễn hình giữ ảnh bát cơm, loại ảnh bàn ăn (khối trừu tượng),
  cấp prompt mới. Ngay sau đó ba lỗi điều phối (3D.39): chờ cập nhật app bị ghi thành lỗi → mở chẩn đoán; app tự cập
  nhật và tự bật xưởng liên tục; xưởng chạy lại duyệt hình và xóa kết quả vừa có. Gỡ: `xuong --stop`, dừng các tiến
  trình mồ côi (art_director, repair_service), khôi phục `visual-review.yaml` từ `topics/logs/<slug>/review-artifacts/`,
  rồi `produce` tay. Bài học: sau mỗi lượt kiểm `healthvideo status` (PID xưởng nền) và `.agent-running`.
- Cách tìm gốc nhanh: rút khung bằng `ffmpeg -ss <giây>` theo `renders/scene-timing.json`, đếm component theo cảnh
  bằng một đoạn Python đọc `storyboard.yaml`.

### PYH-002 — hóc xương cá
- Chờ: sửa ảnh minh họa S01_SH04 (bị chặn bởi bộ kiểm trong lượt, đang sửa ở 3D.31).

### PYH-004 — C sủi
- 2026-12-06 ~18:00: đọc vòng chấm 10 (`reviews/product-review-log.yaml`), tách 10 lỗi theo người sửa trong 5 phút:
  storyboard (S19–S21, S04, S03/S11/S15, S16–S18/S24, S15 mascot) → codex sửa thẳng trong revision; mã dùng chung
  (ZoomChain, nhãn tầng, nhãn tuần tự, phụ đề 9:16, màu oxalat, ảnh bìa) → agy nhánh 3D.33; mốc chương bài đăng → sau
  lần dựng cuối. Sao lưu storyboard ở `cache/backup-pyh004-*` trước khi sửa.
- Bài học: tệp nhật ký chấm 4,3 MB và sổ ngân sách 5,2 MB cho một video; prompt sửa của xưởng cấm gần như mọi thứ nên
  agent chỉ còn "trả điều phối viên". Quy trình gọn: một brief ngắn nêu đúng tệp được sửa và bất biến y khoa phải giữ,
  agent tự kiểm bằng hàm bất biến trước khi xong.

### PYH-006 — HIV/PEP
- 2026-12-06 17:50: thiếu hình giải phẫu chủ đề; agy dựng bộ thành phần CD4/HIV/PEP/niêm mạc (3D.32).
