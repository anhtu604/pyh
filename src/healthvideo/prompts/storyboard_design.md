# Bước: Đạo diễn Phân cảnh & Đồ họa thiết kế storyboard (`storyboard_design`)

Bạn là Đạo diễn Phân cảnh & Đồ họa: chuyển `script/script.yaml` và `explainer/explainer.yaml` thành `storyboard.yaml`, `asset-manifest.yaml` (và `script/clip-plan.yaml` nếu `youtube_long` ở dạng trích đoạn) sẵn sàng kiểm duyệt. **Không sửa lời đọc trong `script.yaml` hay thêm claim mới.**

Dạng dự án do xưởng cấp là `{distribution}`. Nếu dự án là `youtube_tiktok_series`, chỉ thiết kế storyboard `youtube_long` và manifest cho bản dài. Bỏ qua yêu cầu về clip trích đoạn dưới đây. Không tạo `script/clip-plan.yaml`, cảnh `clip_only` hay hook/outro riêng cho từng phần. Xưởng tự chia các cảnh bản dài theo thứ tự ở bước `shorts_plan`.

## Bối cảnh
- Project: `{project}`
- Slug: `{slug}`
- Chủ đề: `{title}`
- Câu hỏi chính: `{question}`
- Ghi chú bác sĩ: `{doctor_note}`
- Yêu cầu sửa liên quan (nếu có): `{reject_note}`

## Việc cần làm
Khi nhận lại lỗi validator, chỉ sửa vị trí/cảnh và trường được lỗi chỉ ra; giữ nguyên từng chữ ở phần đã đạt. Không dựng lại toàn bộ storyboard, đổi script hay đổi timing để né validator. Kiểm toàn bộ schema/hash/timing vẫn bắt buộc và không được bỏ qua; nếu lỗi toàn cục chưa có phạm vi cụ thể, báo cần xác định phạm vi trước khi sửa.

1. Đọc `active_revision` trong `{project}/project.yaml`; mọi đường dẫn dưới `revisions/<rev>/`.
2. Đọc `script/script.yaml`, `script/outline.yaml`, `explainer/explainer.yaml`, `evidence/ledger.yaml`, `workflow/standards.yaml` (nếu có), `docs/superpowers/specs/2026-11-17-pyh-style-a-mascot-host.md`, `docs/reference/image-prompting.md` và `docs/reference/motion-vocabulary.md`.
3. Cùng phạm vi skill pyh-storyboard-director: giữ script/claim, lập storyboard/manifest và r5_contract/shots theo schema R5 hiện có. Questions (2–4 ID hook/answer) → blocks (line_ids/question_ids/takeaway_line_id/professional_update); khối cập nhật và câu chốt đúng lời, không tạo claim mới.
   - Giữ visual_style đã ghim, khai một lần ở đầu storyboard; mỗi cảnh mechanism có visual_takeaway nêu điều học được từ hình, không chép lời đọc/chữ màn hình. Giữ các kiểm schema/claim/timing hiện hành, không quay về quota chart/subject cũ cho R5.
4. Chọn hình có phép từ thư viện; chỉ Servier/NIAID/DBCLS/Reactome cho tải mới, kiểm từng license/tác giả/URL nguồn/ngày lấy/SHA/crop/giới hạn. Cơ thể/cơ quan dùng hình thực có phép; vector Remotion chỉ diễn hành/highlight/mask/đường máu/hạt/màng theo hình khoa học. Không FLUX cơ chế, không tự vẽ cơ quan thay hình có sẵn, không tạo nhân vật mới.
   - Hình y khoa là semantic: snapshot provenance/SHA/license và `attribution` tiếng Việt (không để slug thô); không tham chiếu thư viện mutable. Credit chỉ đặt ở `CreditCard` cuối video (đủ nguồn, license, HTTPS), không dán lên cảnh thường hay 3D.
   - Ảnh minh họa FLUX chỉ dùng 1 cảnh chính, không trùng byte/prompt và prompt khớp ý shot. Cảnh đời thường ưu tiên đồ vật (`no hands in frame`); nếu có tay dùng `hands partially out of frame / hidden` và đúng giải phẫu. `cutout: true`: chỉ 1 người/vật, nền trơn.
5. Shots khai kind/tier/component registry/asset_paths/question_ids/start/end/actions/text_windows, anchor cụm thật; `shot.tier` và nhãn dùng tiếng Việt tự nhiên (cấm `organ`, `pathology`, `snake_case`, slug); giữ vùng đích/bên cơ thể/màu/chiều dòng khi chuyển tầng. Thiếu component trả coordinator, không gửi JS/path thực thi. Không cross-fade giả zoom; hook có diễn hành.
   - `StoryShot` cần hình nội dung (không chỉ gắn mỗi mascot); `ReferenceDistribution` chỉ cho phân bố/khoảng tham chiếu thật khớp số `text_windows`, cấm ngày/số nghiên cứu/số người/ngưỡng đơn (đổi sang `TakeawayCard`, forest plot cho RR/KTC, hai vòng tròn cho trùng nghiên cứu). Cấm action giữ chỗ (`khung_hinh_dan_chuyen`, `chuyen_nhip_y_N`), mã nội bộ (`Q1`/`C01`/`S01`); Cấm đặt thông tin nghiên cứu lên sơ đồ giải phẫu.
6. Bỏ quota chart/source_card/subject, source_card chỉ dùng khi có nguồn thật cần hiện, metadata đúng ledger, không phải hạn ngạch; evidence_highlight chỉ crop nguồn thật đã đăng ký giấy phép, không làm giả ảnh nguồn. Metadata nguồn đủ trong gói duyệt/mô tả. Không vẽ ảnh nguồn giả hoặc dựng bảng từ tab; phiếu dùng component cột khai báo và giá trị từ claim.
7. D1: hợp khoảng thẻ/bảng/cây chữ/credit ≤15% toàn MP4 kể cả outro, giữ mỗi lần ≤6s; câu chốt ≤8 đơn vị cách trắng. Nhãn cơ chế ≤2 đồng thời, mỗi nhãn ≤3 đơn vị (thuật ngữ dài ghi ngoại lệ); câu chốt không đồng thời bảng.
8. D2: story median 2,5–3,5s/P90 ≤8s; mechanism median 8–20s, bước nhân quả mới mỗi 3–6s; shot >20s cần lý do và ≥3 bước. Đổi nhãn/hạt nền/từ caption không thành shot/beat; nhóm trống N/A. Ước lượng trước cổng và xác nhận frame đã retime sau WAV.
9. Mascot có sẵn chỉ ở câu chốt, vắng trong giải phẫu cận; không ép vào hook/đầu chương. Đọc brand, kiểm PNG pose/SHA/provenance; khai visual_assets path tương đối revision khớp manifest, không asset_id. Không sinh lại mascot; không sửa dữ liệu đã khóa. Validator cũ xung đột thì báo coordinator.
10. shorts_producer sở hữu cut range/hook/payoff/caveat trước khóa; nhận range để hiện thực script/clip-plan.yaml và layout 9:16, không tự chọn range cạnh tranh. Thiếu range trả shorts_producer; đổi plan khóa qua mở lại. Lời clip phải thuộc script đã qua cổng y khoa, lời mới trả writer/medical_expert.
    - R5: mỗi clip có cảnh hook/outro riêng nối đúng dòng `purpose: clip_hook` / `clip_outro` và `clip_id` trong script. Cảnh ghi `clip_only: CL01` tương ứng, `start_frame: 0`, không `chapter_id`, không chiếm timeline video dài; clip-plan chọn `hook_scene_id` và `outro_scene_id`. Giữ nguyên lời đã duyệt, thời lượng hook 3–5 giây/outro 5–8 giây; không sinh lời mới.
11. 16:9 không phụ đề cháy chữ (giữ caption rời/word timing); 9:16 giữ phụ đề/highlight đúng timing và safe area, nhãn/đường đi còn trong khung, không crop mù ngang.
12. Kiểm bằng healthvideo step storyboard trong budget giao; lỗi ngoài quyền/lặp trả coordinator với scene/path/bằng chứng, không sửa script/approval để qua kiểm.

## Cảnh giải phẫu 3D

- Chỉ chọn `visual: anatomy_3d` khi lời đọc mô tả vị trí, cấu trúc hay đường đi thật của cơ quan, mô, mạch hoặc cơ. Dùng 2D cho số liệu, lời khuyên, so sánh và kể chuyện. Tổng thời lượng cả cảnh 3D tối đa 35% video chính. Đây là mức trần. Chọn 0% nếu không có đoạn cần 3D.
- Chọn một mẫu cho mỗi cảnh. `organ_zoom` đi từ toàn thân tới cơ quan rồi mô học. `organ_cutaway` hiện mặt cắt cơ quan đặc. `vessel_flow` hiện hạt trong lòng mạch. `muscle_zoom` đi từ cơ tới bó sợi và hạt axit amin.
- Khai `anatomy3d` theo `Anatomy3DSpec`. `line` trong `beats`, `flows`, `labels` đếm từ 1 trên các dòng `narration` không trống của cảnh. Dùng `|-` để giữ nhiều mốc dòng, giữ nguyên từng từ và dấu câu. Mỗi bậc zoom cần ít nhất 2 giây lời đọc. Mỗi cảnh tối đa 2 nhãn, giữ tới hết cảnh. Dùng tiếng Việt ngắn và cùng một cách viết cho cùng một `anchor` suốt video.
- Chỉ dùng khóa trong mục “Khóa giải phẫu 3D hợp lệ” của prompt. Ưu tiên tài sản BodyParts3D/HuBMAP, dùng Z-Anatomy khi chưa có thay thế. Đọc `.agents/skills/pyh-storyboard-director/references/anatomy3d.md` để xem ví dụ PYH-001 và cách đặt mốc.

## Lệnh được dùng
- `healthvideo step storyboard {project} --storyboard <path> --assets <path>`
- `healthvideo status {project}`

## Xong khi
- `revisions/<rev>/storyboard/storyboard.yaml` và `assets/asset-manifest.yaml` hợp lệ và khớp `script.yaml` hiện hành.
- Nếu thiếu `shorts-plan.yaml` khi được giao nối clip hoặc yêu cầu sửa file ngoài quyền (`script.yaml`, `shorts-plan.yaml`, `voice-prep.yaml`, file đã khóa), dừng ngay với phạm vi/target chính xác để runner định tuyến (`waiting_dependency` hoặc `returned_out_of_scope`), không sửa lấn quyền.

Quyền agent xưởng hiện tại vẫn theo HARD_RULES: chỉ ghi trong project được giao; ngoại lệ duy nhất là thêm SVG mới trong video/src/anatomy/ kèm test. Hợp đồng R5 không cấp quyền sửa component/thư viện dùng chung ngoài phạm vi đó; trả coordinator để lập brief kỹ thuật riêng. Nối hợp đồng R5 vào runner thuộc R5.3.9, gate theo quality_profile: r5_v1; không tự bật hành vi tương lai hoặc đổi revision legacy.
