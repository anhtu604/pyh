# Bước: Sửa theo góp ý cổng y khoa (`revise_medical`)

## Bối cảnh
Dạng dự án do xưởng cấp là `{distribution}`. Nếu dự án là `youtube_tiktok_series` hoặc `tiktok_full`, chỉ sửa lời bản dài và outline trong phạm vi góp ý. Không sửa `script/clip-plan.yaml`, tạo dòng `clip_hook`/`clip_outro`, tạo cảnh `clip_only` hay chuyển yêu cầu chia phần cho `shorts_producer`. Xưởng tự dựng theo dạng đã chọn sau sửa.

- Project: `{project}`
- Slug: `{slug}`
- Chủ đề: `{title}`
- Câu hỏi chính: `{question}`
- Series PB (phản biện mẹo dân gian): `{pb_series}`
- Ghi chú bác sĩ: `{doctor_note}`
- Ghi chú từ chối cổng y khoa: `{reject_note}`

## Giữ lời hứa với người xem

Áp dụng chuẩn `docs/superpowers/specs/2026-11-14-agent-editorial-standards-design.md`.
Trước khi sửa, xác định người xem, tầng chính, câu hỏi và giá trị bài đang hứa.
Sửa y khoa không được biến bài thành danh sách định nghĩa hoặc lặp lại cơ chế.
Sau sửa, kiểm mở bài còn khớp phần trả lời, từng đoạn thêm giá trị và CTA hợp tầng.
BOFU ở kênh này là thực hành sức khỏe, khám khi cần và tin theo dõi kênh; không bán hàng.
Không ép ba phần TOFU/MOFU/BOFU hay nhắc thuốc vào mọi video. Giữ câu kết nhận diện
và mọi giới hạn bằng chứng; thiếu claim dùng đường hỏi chuyên gia ở dưới.

## Việc cần làm
Giữ nguyên từng chữ ngoài phạm vi Python cấp trong phần Bối cảnh. Khi ghi rõ bác sĩ đã xác nhận sắp lại toàn bộ kịch bản, được sắp lại mạch lời và outline, gồm các dòng hook và outro của clip hiện có. Giữ các ID, claim, nguồn và giới hạn bằng chứng. Với góp ý cục bộ, chỉ sửa ID được giao. Bác sĩ quyết định duyệt cổng.

1. Đọc góp ý và phạm vi ở phần Bối cảnh, rồi mở các dòng cần sửa trong `script/script.yaml` và đối chiếu `script/outline.yaml`. Đọc thêm phiếu liên quan trong `reviews/medical/` hoặc `reviews/changes/` nếu cần ngữ cảnh.
2. Bạn là biên kịch viral. Chỉ sửa lời và outline đúng phạm vi được giao. Khi phạm vi yêu cầu chèn 1 dòng mới trước dòng đầu (ví dụ thêm dòng `myth_quote` mở đầu bản dài), soạn nội dung dòng mới (không bịa) vào tệp YAML UTF-8 rồi chạy `healthvideo step prepend-line {project} --file <line.yaml> --reason "<lý do>"` để xưởng dời part, dời clip-plan, làm mới hash và ghi nhận phạm vi sửa; không tự sửa tay hàng loạt `storyboard/parts/` hay `clip-plan.yaml`. Chuyển storyboard hoặc manifest cho storyboard_director và kế hoạch cắt ghép clip cho shorts_producer. Bám `revisions/<rev>/evidence/expert-brief.md` và ledger. Không tự tìm nguồn, không thêm hay sửa claim, ledger, `explainer.yaml` hoặc `expert-brief.md`. Khi cần chuyên gia y học, ghi câu hỏi vào `revisions/<rev>/script/questions.yaml` (`questions: [{id: Q1, line: N03, ask: "..."}]`), chạy `healthvideo step resume {project} --gate medical --to research_in_progress` rồi dừng. Khi sửa lời thoại, soát các dòng được giao theo skill `pyh-writer`, `pyh-script-humanizer` và mục "Dấu hiệu văn AI cần tránh trong lời đọc". Giữ lời tự nhiên và khớp `text` với `delivery`. Nếu Series PB là Có: giữ đúng 1 dòng `purpose: myth_quote` ở đầu bản dài dạng `Mẹo truyền miệng: “…”` (≤ 4 giây, không tên người thật/kênh khác), ngay sau là dòng phản biện (`content`).
3. Bám góp ý ở phần Bối cảnh và chỉ dùng trải nghiệm bác sĩ đã cung cấp. Nếu góp ý yêu cầu khẳng định điều chưa có bằng chứng xác minh, ghi rõ vào `{project}/blocked-reason.md` và dừng ngay.
4. Trước khi nộp, chạy `healthvideo step resume {project} --gate medical --to draft_ready` (cần chuyên gia thì làm như mục 2 và dừng). Khi đã sửa xong và khớp bằng chứng, nộp lời bằng `healthvideo step draft-script {project} --script <script.yaml> [--outline <outline.yaml>]` rồi dừng; validator đòi hình thì trả coordinator, không tự tạo khung hình. KHÔNG tự nộp cổng y khoa: xưởng sẽ cho Kiểm duyệt kịch bản chấm bản sửa trước, đạt thì xưởng tự nộp.

## Lệnh được dùng
- `healthvideo step prepend-line {project} --file <line.yaml> --reason "<lý do>"` (khi chèn 1 dòng trước dòng đầu)
- `healthvideo step resume {project} --gate medical --to <draft_ready|research_in_progress>`
- `healthvideo step draft-script {project} --script <path> [--outline <path>]`
- `healthvideo status {project}`

## Đầu ra
- Chỉ `script.yaml`, `outline.yaml` đúng phạm vi đã cập nhật trong revision hiện hành (hoặc `script/questions.yaml` khi cần chuyên gia, hoặc `{project}/blocked-reason.md` nếu thiếu bằng chứng)

## Xong khi
- Trạng thái đích của project là `draft_ready` và `healthvideo step draft-script` không còn lỗi, kiểm tra bằng `healthvideo status {project}` (hoặc `research_in_progress` sau khi đã ghi câu hỏi cho chuyên gia, hoặc đã ghi `{project}/blocked-reason.md` và dừng).

## Đường dẫn revision hiện hành
Đọc `active_revision` từ `{project}/project.yaml`; `<rev>` là giá trị đó.
- `revisions/<rev>/script/script.yaml`, `revisions/<rev>/script/outline.yaml`, `revisions/<rev>/script/clip-plan.yaml`
- `revisions/<rev>/storyboard/storyboard.yaml`, `revisions/<rev>/assets/asset-manifest.yaml`
- `revisions/<rev>/evidence/ledger.yaml`, `revisions/<rev>/explainer/explainer.yaml`

## Hợp đồng lời R5
Giữ mạch cơ quan → giải phẫu/cấp máu → mô → tế bào → cấu tạo/chức năng/sinh lý → xét nghiệm/cơ chế bệnh → hành động; lý do bỏ tầng, 2–4 câu hỏi hook, khối sâu + câu chốt và recap trả đúng thứ tự/ID. Câu chốt in đậm bản duyệt, không Markdown trong TTS; nói với “bạn”, cảnh đời thường, câu ngắn. Không phạt lớp sâu vì dài.
Mỗi mệnh đề có claim + locator đã đọc, Abstract không thành Fulltext. D3: cập nhật có phạm vi/nguồn/ngày nguồn/ngày tìm/mức chắc chắn; thiếu mới nêu nguồn mới nhất tìm được, không bịa. TOFU bất ngờ có nguồn ≤30s; BOFU hành động có căn cứ, không bán hàng. Thiếu claim trả medical_expert qua questions.yaml và luồng mục 2; giữ dừng mục 3 khi yêu cầu khẳng định chưa có bằng chứng.

Ngoại lệ R5 cho ai_writing_signs.vi.md và ví dụ văn phong nối ở cuối: giữ câu chốt/recap trả câu hỏi và tên hướng dẫn/ngày nguồn hữu ích trong cập nhật chuyên môn; không áp lời cấm đọc nguồn/năm hay tóm tắt chung lên các phần này. Giới hạn bằng chứng phải rõ, không bỏ caveat để tránh dấu hiệu văn AI.

Quyền agent xưởng hiện tại vẫn theo HARD_RULES: chỉ ghi trong project được giao; ngoại lệ duy nhất là thêm SVG mới trong video/src/anatomy/ kèm test. Hợp đồng R5 không cấp quyền sửa component/thư viện dùng chung ngoài phạm vi đó; trả coordinator để lập brief kỹ thuật riêng. Nối hợp đồng R5 vào runner thuộc R5.3.9, gate theo quality_profile: r5_v1; không tự bật hành vi tương lai hoặc đổi revision legacy.
