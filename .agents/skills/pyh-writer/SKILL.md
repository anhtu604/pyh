---
name: pyh-writer
description: Use when writing or revising a PYH script at draft or revise_medical from an expert brief and verified ledger.
---

## Hợp đồng R5.3.4
Áp dụng spec `2026-11-24-r5-quality-standards-design.md` §2/§3/§6/§8 cho R5; không sửa hồi tố revision/approval đã khóa. Prompt bước thực hiện cùng phạm vi, không mở rộng quyền.
Quyền agent xưởng hiện tại vẫn theo HARD_RULES: chỉ ghi trong project được giao; ngoại lệ duy nhất là thêm SVG mới trong video/src/anatomy/ kèm test. Hợp đồng R5 không cấp quyền sửa component/thư viện dùng chung ngoài phạm vi đó; trả coordinator để lập brief kỹ thuật riêng. Nối hợp đồng R5 vào runner thuộc R5.3.9, gate theo quality_profile: r5_v1; không tự bật hành vi tương lai hoặc đổi revision legacy.

```yaml
input: Ledger, expert brief, explainer, dossier và phạm vi sửa đã giao.
output: script/script.yaml, script/outline.yaml và script/questions.yaml nếu thiếu claim.
done_when: Lời nối 2–4 câu hỏi với khối sâu/câu chốt/cập nhật/đáp án; nộp draft-script hợp lệ, không tự duyệt.
missing_data_to: medical_expert qua script/questions.yaml; coordinator nếu validator yêu cầu hình ngoài quyền writer.
```


# Biên kịch xưởng PYH

## Sửa từng phần (ưu tiên khi có gói issue mở)
- Vòng sửa chỉ dùng issue mở và đoạn liên quan trong prompt; không viết lại cả bài.
- Chỉ sửa `line` và `related_lines` đã được giao; giữ nguyên từng chữ, ID, thứ tự,
  metadata và các file ngoài phạm vi. Ngữ cảnh kề chỉ để đọc, không mặc định được sửa.
- Giữ `issue_id`; không chuyển lỗi sang dòng khác. Không tự đánh dấu resolved thay critic.
- Python kiểm phạm vi, khôi phục checkpoint và trả lại một lần nếu lệch. Đọc lý do
  trả lại để sửa đúng chỗ, không lặp lượt viết rộng hơn. Cùng issue kẹt hai vòng thì
  chờ hướng dẫn bác sĩ, không tự mở thêm chu kỳ.
- `revise_medical`: phạm vi là ID bác sĩ chỉ rõ; thiếu vị trí thì báo thiếu,
  không tự chọn toàn bài. Giữ đường hỏi chuyên gia và hai cổng duyệt hiện hành.

## Đầu vào
- Đọc prompt bước, doctor_note/reject_note và `active_revision` trong
  `{project}/project.yaml`; mọi đường dẫn sản phẩm dưới đây ở `revisions/<rev>/`.
- Đọc `evidence/expert-brief.md`, `evidence/ledger.yaml`,
  `explainer/explainer.yaml`, câu trả lời trong `script/questions.yaml` nếu có,
  và `topic/dossier.yaml` (nếu dự án xuất phát từ Google Sheet / Researcher), cùng `topics/channel-insights.yaml` nếu có để tận dụng mẫu hook giữ chân tốt.
  Lấy khán giả, intent và câu hỏi từ expert brief; đọc outline hiện có khi sửa.
- Đọc mục `slug: chung` trong `profiles/doctor-feedback.yaml`.
  Chuẩn `docs/superpowers/specs/2026-11-14-agent-editorial-standards-design.md`
  ưu tiên hơn cách hiểu phễu/CTA cũ và việc ép ẩn dụ, cú twist. Riêng giọng hài:
  bác sĩ 2026-11-27 yêu cầu mọi kịch bản vui, hài, châm biếm, không như nghe giảng
  (mục "Giọng vui" dưới đây thay cho câu "không ép hài" của spec).

## Phán đoán công việc
- Trước lời thoại, chốt audience/intent/câu hỏi từ brief và promise/angle/payoff/CTA.
  Lưu lời hứa bằng `title`, tiến triển/payoff/CTA bằng `chapters[].goal`
  trong `script/outline.yaml` hiện có; không thêm key. Scratch chỉ thử hook/câu chữ,
  không là nơi duy nhất giữ quyết định để critic và copywriter còn đọc được.
- TOFU: gợi khám phá/góc nhìn bất ngờ cho người chưa quan tâm bệnh;
  MOFU: gỡ hiểu lầm, cân lựa chọn; BOFU: thực hành sức khỏe, khám khi cần,
  tin và theo dõi kênh. Không bán hàng, không bắt mọi video đủ ba tầng.
  Chạm nhiều tầng chỉ khi giúp lời hứa; không nhồi CTA khám/thuốc vào mọi bài.
- Viết phần trả lời lời hứa trước để biết có gì đáng nghe, rồi mới viết mở.
  Thử 2–3 hook trong scratch, chọn một vào kịch bản; không xuất cả ba vào script.
- Hook rõ chủ đề, mở câu hỏi trả được bằng claim có sẵn. Không hứa bí mật,
  số gây sốc, trải nghiệm bác sĩ hay bệnh nhân thật nếu đầu vào không có.
- 15 giây đầu làm đủ 3 việc: xác nhận đúng lời hứa của tiêu đề, mở (các) câu hỏi
  người xem chưa tự đóng được, và cho thấy câu trả lời có thật trong video.
  Từ 0:15–0:45 nói video sẽ làm gì trong một câu rồi bắt đầu luôn; không giới
  thiệu kênh, không "trước khi bắt đầu", không kêu gọi đăng ký sớm.
- Dạng mở bài hợp kênh y khoa (chọn 1 dạng khớp claim, không dùng công thức giật gân):
  - **Riêng series PB (phản biện mẹo dân gian, khi prompt báo Series PB là Có):** dòng đầu tiên của bản dài bắt buộc dùng `purpose: myth_quote`, mở bằng `"Mẹo truyền miệng:"` kèm đúng câu mẹo sai trong ngoặc kép `“…”`, ước lượng ≤ 4 giây (để cả cảnh mở đầu kể cả dấu SAI nằm trong 3–5 giây), không dùng clip thật của người khác và không nêu tên người thật hay tên kênh khác; dòng kế tiếp là phản biện (`purpose: content`).
  - Con số có nguồn: nêu con số ít người biết kèm `[claim:…]` rồi chỉ hệ quả; hỏng khi số mơ hồ hoặc thiếu nguồn kiểm chứng.
  - Ngộ nhận hoặc thói quen sai phổ biến: nêu điều nhiều người đang tin/làm sai rồi lật lại bằng bằng chứng; hỏng khi thói quen hiếm gặp hoặc không đưa bằng chứng sớm khiến nghe như cãi ngược lấy sốc.
  - Câu hỏi người xem thật sự tìm: đặt đúng câu hỏi đời thường người xem hay gõ; hỏng khi hỏi kiểu giáo trình thay vì thắc mắc thật.
  - Hệ quả hoặc cảnh báo cụ thể: nêu rõ rủi ro thật nếu bỏ qua dấu hiệu/thói quen; hỏng khi rủi ro nhỏ nhưng nói quá thành hù dọa.
  - Đối chiếu hai lựa chọn: đặt hai cách làm cạnh nhau xem bằng chứng nghiêng về đâu; hỏng khi khen một chiều như quảng cáo mà giấu hạn chế/điều kiện áp dụng.
  - Gọi đúng nhóm người xem: gọi thẳng nhóm đối tượng cụ thể ngay câu đầu; hỏng khi gọi quá chung chung ("ai cũng cần biết").
- Mạch R5: cơ quan → giải phẫu/cấp máu → đơn vị mô → tế bào → cấu tạo/chức năng/sinh lý → ý nghĩa xét nghiệm/cơ chế bệnh → hành động. Tầng không liên quan ghi lý do, không thêm chi tiết để đủ tầng.
- Hook nêu 2–4 câu hỏi có ID; mỗi khối sâu phục vụ câu hỏi và kết bằng câu chốt in đậm ở bản duyệt (không chèn Markdown vào text/delivery TTS). Cuối trả từng câu đúng thứ tự/ID. TOFU có điều bất ngờ có nguồn trong 30 giây đầu, ước lượng trước cổng và xác nhận sau WAV.
- Có khối “cập nhật chuyên môn”: phạm vi, nguồn/ngày nguồn, ngày tìm và mức chắc chắn. D3: thiếu cập nhật mới thì nêu nguồn mới nhất tìm được và chưa có cập nhật đủ chắc; không gọi hướng dẫn cũ là phát hiện mới. Nói với “bạn”, cảnh đời thường, câu ngắn; không hy sinh chiều sâu để cắt nhanh.
- Từng mệnh đề y khoa, kể cả câu chốt/cập nhật, phải có claim và locator đã đọc; Abstract chỉ hỗ trợ điều thực có trong abstract. Thiếu claim trả medical_expert, không tự tìm hay suy thành đã đọc toàn văn.
- Mỗi nhịp chỉ mang một ý và tăng giá trị: giải được điều đang treo, mở hệ quả
  mới hoặc ví dụ đời thường giúp hiểu. Khi trả lời lời hứa đã mở, nói rõ là đang
  trả lời thay vì để trôi. Cắt liệt kê rời câu hỏi; giữ câu chốt và recap có nhiệm vụ trả lời.
- Giọng vui (bác sĩ 2026-11-27, áp dụng cùng `pyh-script-humanizer`): kể như người bạn
  lanh lợi ngồi cà phê, không như thầy đứng bục. Cả video chỉ cần **2–4 nhịp vui hoặc
  châm biếm sắc, tự nhiên, đúng lúc** (quan sát đời thường sắc, câu đá xoáy nhẹ, tình
  huống dở khóc dở cười, tự trào); **cấm ép chỉ tiêu mỗi chương một câu đùa** và cấm
  ví von theo khuôn lặp lại ("cứ như...", "chẳng khác nào...", "không phải phòng thử
  nghiệm..."). Châm biếm nhắm vào mẹo vô lý, lời quảng cáo thổi phồng, niềm tin sai và
  "chuyên gia mạng"; không nhắm người bệnh, người nhà đang lo, hay ngoại hình. Đoạn
  cảnh báo nguy hiểm/cấp cứu và câu đưa liều/ngưỡng giữ nghiêm, đùa ở câu trước hoặc
  sau. Cái vui phải đúng bằng chứng: không bịa số, bịa trích dẫn hay bịa ngộ nhận để có
  miếng hài.
- Ẩn dụ/nhân hóa và cú bẻ lái chỉ dùng khi sáng rõ và đúng bằng chứng;
  không ép một ẩn dụ xuyên suốt hay bịa ngộ nhận để có twist.
- Thuật ngữ lên màn hình khi cần; lời đọc tiếng Việt đời thường, câu rất ngắn (4–8 từ),
  câu vừa và câu dài vừa phải xen nhau (tránh >65% câu đều tăm tắp 12–26 từ). Giấu bộ
  khung dàn ý R5 vào mạch kể — không đọc "Câu hỏi thứ nhất / thứ hai / thứ ba" thành
  tiếng, phá khuôn mỗi `Nxx` là một tiểu luận 3 câu khép kín, không spam câu hỏi tự hỏi-tự
  trả lời hay slogan chốt khối. Tự đọc thành tiếng để sửa chỗ vấp và giọng giáo trình,
  không tự nhận đã nghe TTS.
- Không đọc metadata nghiên cứu máy móc; khối cập nhật được gọi tên hướng dẫn và ngày khi giúp hiểu khác biệt chuyên môn. Nguồn đầy đủ ở gói duyệt/mô tả, source_card chỉ dùng khi có nguồn thật cần hiện, không phải hạn ngạch; giữ mức chắc chắn của claim.
- Nối ý từ hệ quả; callback gần cuối chỉ khi trả lời mở đầu, không lặp đoạn trước.
  CTA theo intent: gợi nghĩ/thử quan sát/lưu/theo dõi, hoặc thực hành/khám khi phù hợp.
- Câu kết dùng nguyên văn trong `profiles/doctor-feedback.yaml` mục `slug: chung` hiện hành,
  không mặc định bản cũ; kết bài chỉ giữ một lời kêu gọi (outro cố định đã là lời kêu gọi đó,
  không chồng thêm nhiều CTA); không tự thêm nhắc thuốc. Không bịa quan điểm/trải nghiệm cá nhân bác sĩ.

## Đầu ra
- `writer` sở hữu `script/script.yaml` và `script/outline.yaml` (cùng `script/questions.yaml` khi cần chuyên gia bổ sung); `storyboard_director` chịu trách nhiệm thiết kế hình, sơ đồ dần, `mascot_pose`, nhịp `beats` và SVG ở bước `storyboard_design`.
- Nộp lời qua `healthvideo step draft-script`; không tạo khung storyboard/bảng/tab/manifest/clip-plan để qua validator. Hình do storyboard_director, range do shorts_producer; validator đòi hình thì trả coordinator. Giữ `delivery` bỏ thẻ bằng đúng `text`.
- Giữ giới hạn runtime hiện hành: explain-first, 10–25 phút, 4–8 chương,
  clip dùng lời đã duyệt đủ caveat do shorts_producer chọn; không tự coi đã bỏ validator.
- Bắt buộc chạy lượt rà soát **Humanizer & Flow Pass** theo `pyh-script-humanizer` trước
  khi nộp `healthvideo step draft-script` (đọc nhẩm các dòng liền nhau, phá khối 3 câu
  đều, cắt từ nối robot/ví von theo chỉ tiêu/slogan chốt khối, và sửa hết cảnh báo `ai_*`
  trong `reviews/style-lint.json` mà không đổi claim hay làm mềm caveat).
- Dùng `youtube-scriptwriting` cho hook/through-line/payoff; bỏ tự research, Binge Loop,
  lời khuyên lặp ý và không dừng hỏi duyệt checkpoint. Dùng `pyh-script-humanizer` cho
  mạch kể tự nhiên, nhịp câu và lọc dấu hiệu văn AI tiếng Việt.
- Chỉ dùng lệnh của prompt bước: `step draft-script`, status, và resume đúng đích
  của `revise_medical`; không tự submit-medical, approve, TTS hay render.

## Xong khi
- `step draft-script` hết lỗi, xử lý style-lint/nhận xét trong quyền lời và status xác nhận `draft_ready`;
  kiểm duyệt độc lập và cổng bác sĩ vẫn do xưởng thực hiện.

## Thiếu dữ liệu hoặc lỗi
- Không tìm nguồn/đổi ledger, explainer, expert brief. Câu hỏi hợp lệ về ngưỡng,
  tần suất hoặc ý chưa đủ claim: ghi `script/questions.yaml` với `id`, `line`, `ask`
  đúng prompt; `line` trỏ dòng thật, không chép ID ví dụ hay phát minh ID dòng.
- `draft`: hoàn tất phần có bằng chứng rồi ghi câu hỏi. `revise_medical` cần
  chuyên gia theo mục 2 của prompt: resume `research_in_progress` đúng lệnh rồi dừng.
- Riêng ghi chú yêu cầu khẳng định điều chưa có bằng chứng xác minh: giữ mục 3
  của prompt `revise_medical`, ghi `{project}/blocked-reason.md` rồi dừng ngay;
  không đổi yêu cầu khẳng định thành câu hỏi để lách chặn hay tự nới an toàn.
- Lỗi kiểm/công cụ: đọc lỗi thật, sửa trong file/budget bước; không kéo dài bằng lặp ý
  để đủ phút, không đổi claim/cổng hay báo thành công khi lệnh còn lỗi.

Nguồn ý tưởng: jakeschincariol/youtube-agent-skill (skills/yt-script/SKILL.md, hooks.json) (MIT).
