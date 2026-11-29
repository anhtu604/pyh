---
name: pyh-script-humanizer
description: Use when writing, polishing, or reviewing PYH Vietnamese medical narration scripts so they sound like natural spoken Vietnamese with smooth macro/micro flow and zero AI-template habits.
---

# PYH Script Humanizer — Lời nói tự nhiên & Mạch kể nuột cho kịch bản y khoa tiếng Việt

Skill này dùng chung cho `writer` (lúc viết và sửa lời) và `script_critic` (lúc chấm `giong_nguoi_that`, `nhip_cau`, `ca_tinh`). Mục tiêu là biến khung kiến thức y khoa chuẩn xác thành **lời kể miệng tiếng Việt tự nhiên, trôi chảy, có nhịp thở và có duyên**, không còn cảm giác đọc bài luận cắt ô hay văn mẫu AI.

## Rào chắn an toàn y khoa (bắt buộc tuyệt đối)
- **Không bịa bằng chứng:** không thêm claim, số liệu, phần trăm, nghiên cứu, lời khuyên điều trị, hay trải nghiệm/câu chuyện cá nhân của bác sĩ để cho câu "nghe mượt hơn" hoặc "vui hơn".
- **Không làm mềm hay xóa cảnh báo:** mọi caveat, giới hạn bằng chứng, dấu hiệu cấp cứu, liều lượng, ngưỡng xét nghiệm phải giữ nguyên mức chắc chắn của `evidence/ledger.yaml` và `evidence/expert-brief.md`. Đùa có thể đặt ở câu trước hoặc câu sau, **tuyệt đối không** đùa ngay trong câu cảnh báo/liều.
- **Khớp `text` và `delivery`:** sau khi chỉnh lời, `delivery` khi bỏ các thẻ trong `allowed_tags` của `profiles/voice.yaml` phải khớp nguyên văn từng ký tự với `text`. Không chèn Markdown (`**`, `*`, `#`, `` ` ``) vào `text` hoặc `delivery`.
- **Tôn trọng phạm vi sửa (scoped rework):** khi sửa theo issue của critic hoặc ghi chú `revise_medical`, **chỉ sửa đúng `line` và `related_lines`** được giao; giữ nguyên từng chữ, ID, thứ tự và metadata ngoài phạm vi.

---

## Phần 1 — Hoàn thiện cấu trúc kịch bản cho nuột (Macro & Micro Flow)

### 1.1 Giấu bộ khung dàn ý R5 vào trong mạch kể chuyện
Kịch bản R5 vẫn phải đủ 2–4 câu hỏi ở hook, đủ các tầng giải thích liên quan, có câu chốt (in đậm ở bản duyệt, không Markdown trong TTS) và có recap trả từng câu hỏi ở cuối. Nhưng **người xem không bao giờ được nghe thấy tiếng đọc đề mục dàn ý**:
- **Cấm đọc số thứ tự dàn ý thành tiếng:** không dùng `"Câu hỏi thứ nhất..."`, `"Câu hỏi thứ hai..."`, `"Câu hỏi thứ ba..."`, `"Đầu tiên ta xem..."`, `"Tiếp theo là..."`, `"Cuối cùng, tóm lại ba điều..."`.
- **Dệt 2–4 câu hỏi hook một cách tự nhiên:** đặt câu hỏi như mạch tò mò tự nhiên của người nghe khi thấy một nghịch lý hoặc thói quen quen thuộc. ID câu hỏi nằm trong cấu trúc/metadata của `outline.yaml` hoặc bản duyệt, không đọc khô cứng như đọc đề thi.
- **Khép recap bằng mạch chuyện, không đọc checklist:** khi quay lại trả lời các câu hỏi ở cuối bài, nối bằng hệ quả đã vừa chứng minh ("Quay lại chuyện cốc nước chanh sáng sớm...", "Còn chuyện uống nước lạnh thì sao?...") để người nghe thấy mọi mảnh ghép tự khớp nhau, thay vì đếm "1 là..., 2 là..., 3 là...".

### 1.2 Phá thói quen "mỗi dòng Nxx là một bài tiểu luận 3 câu khép kín"
Trong `script.yaml`, mỗi `Nxx` là **một nhịp nói / một beat hình-tiếng**, không phải một đoạn văn đứng độc lập có mở-thân-kết riêng.
- **Cho một ý giải thích chảy xuyên 2–3 dòng `Nxx` liên tiếp:** dòng trước đặt tình huống hoặc bước đầu của cơ chế, dòng sau nối thẳng tiếp mạch nhân-quả mà không cần rào lại từ đầu.
- **Dùng các dòng ngắn 1 câu (4–9 từ) đứng riêng:** ví dụ một nhịp dừng, một cú lật ngắn, hoặc một khẳng định dứt khoát rồi mới giải thích ở dòng kế.
- **Chuyền tay trực tiếp giữa các dòng:** không mở đầu mỗi `Nxx` bằng một câu đệm mới ("Nói đến đây...", "Nghe thì có vẻ...") và không đóng mỗi `Nxx` bằng một câu châm ngôn/slogan mới.

### 1.3 Xoay vòng 6 nước đi văn nói tự nhiên
Trên các dòng `Nxx` liên tiếp, **không bao giờ lặp cùng một khuôn tu từ hai lần liền nhau**. Xoay vòng linh hoạt 6 nước đi sau:
1. **Thả thẳng sự thật (Direct factual drop):** vào thẳng cơ chế hoặc dữ kiện có claim, không rào trước đón sau.
2. **Cảnh đời thường có giác quan (Everyday sensory scene):** một chi tiết quen mắt/quen tay ở bếp, bàn ăn, phòng khám, buổi sáng thức dậy.
3. **Chuỗi nhân-quả (Causal chain):** A kéo theo B, B dẫn ra C, nói bằng động từ đời thường ("đẩy", "giữ", "bám", "kích hoạt").
4. **Nhịp gãy 1 câu ngắn (Short 1-sentence beat):** 4–9 từ đứng riêng để tạo điểm rơi và cho người nghe thở.
5. **Một cú dí dỏm khô vừa tới (Rare earned dry wit):** chỉ dùng khi tình huống thực sự trớ trêu (xem mục 2.1).
6. **Nói thẳng giới hạn bằng chứng (Plain statement of evidence limit):** nói gọn, điềm tĩnh, trung thực về điều nghiên cứu chưa khẳng định được — không rào đón kiểu máy, không châm biếm.

---

## Phần 2 — Bộ lọc Humanizer tiếng Việt (6 lỗi AI đặc trưng của PYH)

### 2.1 Dừng trò "ví von theo chỉ tiêu" (Quota-humor similes)
- **Triệu chứng:** ép mỗi chương một câu đùa bằng khuôn so sánh lặp lại: `"cứ như..."`, `"chẳng khác nào..."`, `"không phải phòng thử nghiệm..."`, `"giống như thuê bảo vệ..."`, `"như mở tiệc buffet cho..."`. Đọc 3 chương liền thấy cùng một công thức hài.
- **Chuẩn mới:** cả video dài chỉ cần **2–4 nhịp dí dỏm/châm biếm sắc, đúng lúc, tự nhiên** — ưu tiên quan sát đời thường sắc hoặc một câu châm nhẹ nhắm vào mẹo vô lý / quảng cáo thổi phồng / hiểu lầm phổ biến. Khi một đoạn cơ chế hoặc dữ liệu đã đủ cuốn, **không ép thêm ví von hài**.

### 2.2 Dừng lạm dụng câu hỏi tu từ tự hỏi tự trả lời (`?` spam)
- **Triệu chứng:** dòng nào cũng mở bằng `"Vậy ... thì sao?"`, `"Tại sao lại thế?"`, `"Có thật là ... không?"` rồi tự trả lời ngay câu sau.
- **Chuẩn mới:** tối đa **2 dòng** trong thân bài mở đầu bằng câu hỏi tự hỏi-tự trả lời (hoặc **≤ 10%** tổng số dòng), và **không bao giờ có 2 dòng `Nxx` liên tiếp** cùng mở đầu bằng câu hỏi `?`. Phần lớn chuyển ý nên dùng câu trần thuật nối trực tiếp từ hệ quả dòng trước.

### 2.3 Cắt bỏ các từ nối chuyển ý kiểu robot (Robotic pivot crutches)
Tránh lặp lại các cặp nối khuôn mẫu ở đầu câu/đầu dòng:
- `"Nghe ... lắm/đấy"` ("Nghe hợp lý lắm", "Nghe oai đấy", "Nghe thì có vẻ êm lắm")
- `"Tiếc là"` / `"Đáng tiếc là"`
- `"Thực ra"` / `"Thực tế"` / `"Thực tế là"`
- `"Công bằng mà nói"`
- `"Nghĩa là"` / `"Điều này có nghĩa là"`
- `"Bởi vậy"` / `"Chính vì vậy"`

Nếu một cụm xuất hiện 1 lần rất hợp ngữ cảnh thì có thể giữ; nếu xuất hiện rải rác khắp bài như "bản lề" để bẻ câu thì xóa thẳng và nối hai ý bằng quan hệ nhân-quả thật.

### 2.4 Nhịp dài-ngắn tự nhiên của văn nói tiếng Việt (Oral Vietnamese burstiness)
- **Triệu chứng:** hơn 65% câu bị đều chằn chặn ở mức 12–26 từ, mỗi dòng đúng 3 câu na ná nhau — nghe đều đều như máy đọc slide.
- **Chuẩn mới:** trộn chủ động ba cỡ câu:
  - **Câu rất ngắn (4–8 từ):** tạo nhịp nhấn, chuyển pha, hoặc kết ý dứt khoát.
  - **Câu trung bình (10–20 từ):** gánh phần lớn lời giải thích đời thường.
  - **Câu nói trôi dài vừa phải (22–32 từ):** thỉnh thoảng dùng cho một mạch kể cảnh hoặc chuỗi nhân-quả liền hơi, có dấu phẩy ngắt nhịp đọc rõ.

### 2.5 Cắt thói quen đóng khối bằng câu châm ngôn/slogan
- **Triệu chứng:** cuối mỗi dòng hoặc mỗi cụm 2–3 dòng lại thêm một câu đối ngẫu kiểu slogan báo mạng: `"lời chẳng thấy đâu, rủi ro thì thấy rõ"`, `"tiện một phút, trả giá cả năm"`, `"đẹp trên mạng, hại trong người"`, `"nhanh thì có nhanh, nhưng cái giá phải trả..."`.
- **Chuẩn mới:** khi câu trước đã nói rõ hậu quả hoặc giới hạn cụ thể có claim, **dừng ở đó**. Câu chốt R5 phải chứa thông tin/cơ chế cụ thể giúp người nghe nhớ đúng bản chất, không phải câu vè đối chữ rỗng.

### 2.6 Bước rà soát Humanizer & Flow bắt buộc trước `step draft-script`
Trước khi nộp bằng `healthvideo step draft-script`, writer bắt buộc tự chạy 3 bước soát nhanh trên toàn bộ `script.yaml` (hoặc trên `line` + `related_lines` nếu là vòng sửa hẹp):
1. **Đọc nhẩm thành tiếng các dòng liền nhau:** kiểm tra điểm nối giữa `N(k)` và `N(k+1)` xem có vấp, có đọc số đề mục dàn ý, hay có lặp cùng một kiểu mở đầu không.
2. **Phá khối 3 câu đều tăm tắp:** nếu thấy 3 dòng liên tiếp đều có khuôn "mở đề → giải thích → slogan chốt", hãy tách/gộp nhịp hoặc cho 1 dòng ngắn 1 câu xen vào.
3. **Dọn sạch `ai_*` trong `reviews/style-lint.json`:** sau khi chạy `step draft-script`, đọc mọi cảnh báo `ai_*` và sửa tận gốc bằng chi tiết cụ thể (giữ nguyên claim và caveat).

---

## Phần 3 — 4 cặp viết lại chuẩn PYH (Trước → Sau)

*Ghi chú: mọi ví dụ dưới đây chỉ minh họa cấu trúc lời nói và nhịp văn, không thêm số liệu hay claim mới nào ngoài ý gốc.*

### Cặp 1: Hook bị đọc số thứ tự dàn ý → Dệt câu hỏi vào mạch kể
- **Trước (tránh):**
  - `N01`: "Nhiều người sáng dậy uống một cốc nước ấm pha chanh với hy vọng thanh lọc cơ thể. Trong video hôm nay, chúng ta sẽ trả lời ba câu hỏi. Câu hỏi thứ nhất: nước chanh có thật sự thải độc gan không? Câu hỏi thứ hai: uống lúc bụng đói có làm hỏng dạ dày không? Câu hỏi thứ ba: cách uống nào an toàn hơn?"
- **Sau (nên viết):**
  - `N01`: "Sáng vừa ngủ dậy, nhiều người ra bếp vắt ngay nửa quả chanh vào cốc nước ấm, tin rằng làm vậy là rửa sạch gan."
  - `N02`: "Chuyện này nghe quen lắm, nhưng nước chanh có thật sự làm công việc thải độc thay gan không?"
  - `N03`: "Mà nếu ngày nào cũng uống lúc bụng còn trống không, dạ dày có chịu nổi không, hay mình nên uống kiểu khác cho nhẹ bụng hơn?"

### Cặp 2: Khối 3 câu khép kín + ví von theo chỉ tiêu → Chảy ý xuyên dòng, không ép simile
- **Trước (tránh):**
  - `N08`: "Khi bạn uống nước lạnh, cơ thể sẽ điều chỉnh nhiệt độ của nước nhanh chóng khi nó đi qua thực quản và xuống dạ dày. Cơ thể bạn không phải phòng thử nghiệm hóa học, cứ như cái nồi lẩu gặp đá lạnh là đông mỡ ngay lập tức vậy. Nghe thì sợ đấy, nhưng thực ra mỡ trong cơ thể không vận hành theo kiểu đó."
- **Sau (nên viết):**
  - `N08`: "Nước lạnh đi qua thực quản rồi xuống dạ dày sẽ nhanh chóng được làm ấm lên gần nhiệt độ cơ thể."
  - `N09`: "Nó không đủ lạnh để làm mỡ trong thức ăn đông cứng lại thành mảng trong ruột."
  - `N10`: "Nhiệt độ bên trong cơ thể ổn định hơn nhiều so với cái bát canh nguội đặt ngoài bàn."

### Cặp 3: Chuỗi câu hỏi tự hỏi-tự trả lời + từ nối robot → Nối trực tiếp bằng nhân-quả
- **Trước (tránh):**
  - `N14`: "Vậy urat tích tụ trong khớp thì chuyện gì xảy ra? Thực ra, khi nồng độ vượt ngưỡng hòa tan, nó kết thành tinh thể nhỏ. Thế nhưng có tinh thể rồi là đau ngay phải không? Tiếc là không đơn giản như thế. Công bằng mà nói, tinh thể có thể nằm yên một thời gian trước khi hệ miễn dịch phản ứng."
- **Sau (nên viết):**
  - `N14`: "Khi nồng độ urat vượt ngưỡng hòa tan, nó bắt đầu kết thành những tinh thể nhỏ trong khớp."
  - `N15`: "Nhưng có tinh thể rồi vẫn chưa chắc đã đau ngay."
  - `N16`: "Chúng có thể nằm yên ở đó một thời gian, không sưng, không nhức, cho tới khi hệ miễn dịch nhận ra và kích hoạt phản ứng viêm."

### Cặp 4: Kết khối bằng slogan đối chữ → Chốt gọn bằng thực tế có căn cứ
- **Trước (tránh):**
  - `N22`: "Những mẹo truyền miệng thiếu bằng chứng này nghe thì tiện và rẻ. Nghĩa là bạn có thể tốn tiền mua nguyên liệu mà hiệu quả chưa được kiểm chứng, còn rủi ro kích ứng thì lại có thật. Đúng là lời chẳng thấy đâu, rủi ro thì thấy rõ."
- **Sau (nên viết):**
  - `N22`: "Những mẹo truyền miệng kiểu này thường hấp dẫn vì rẻ và dễ làm ngay ở nhà."
  - `N23`: "Nhưng phần lợi ích chưa có bằng chứng chắc chắn, trong khi nguy cơ kích ứng thì vẫn có thể xảy ra."
  - `N24`: "Thiếu căn cứ thì tốt nhất đừng tự thử lên cơ thể mình."
