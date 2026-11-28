# FIX.ESCALATE-H — Vòng lặp tiêu tốn token

Từ 00:00 ngày 20/11 đến ảnh chụp log tối 28/11/2026 (UTC+7), có **519 lượt agent, 109,29 MB log và 33.978.663 token ghi nhận trên 252 lượt**. Có **118 lượt không tạo tiến triển hữu ích** theo tiêu chí bên dưới, trong đó **63 lượt** có bằng chứng thuộc sáu chuỗi lặp đã phân loại. Riêng chuỗi PYH-002 còn có **10 lượt dựng thất bại** qua 20 lần gọi backend render, ngoài 519 lượt agent.

## Số liệu theo dự án

| Dự án | Log bước + sửa lỗi | Codex / OmniRoute / Agy | MB log | Token ghi nhận (lượt có số) | CLI lỗi | Không đổi trạng thái | Bị chặn khác sau CLI | Tổng lượt không tiến triển | Token của nhóm này (lượt có số) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| PYH-001 · Ăn gạo lứt | 126 + 107 | 62 / 58 / 113 | 52,04 | 9.025.308 (92) | 31 | 32 | 10 | **79** | 3.222.938 (34) |
| PYH-002 · Hóc xương cá | 82 + 33 | 7 / 19 / 89 | 8,92 | 6.564.752 (26) | 2 | 1 | 1 | **13** | 2.930.505 (10) |
| PYH-003 · Men gan tăng | 77 + 46 | 6 / 117 / 0 | 41,49 | 15.200.373 (122) | 4 | 8 | 5 | **23** | 2.130.429 (22) |
| PYH-004 · C sủi | 32 + 16 | 6 / 6 / 36 | 6,83 | 3.188.230 (12) | 1 | 1 | 0 | **3** | Không có số token (0) |
| PYH-005 · Men gan và thuốc bổ gan | 0 + 0 | 0 / 0 / 0 | 0 | Không có số token (0) | 0 | 0 | 0 | **0** | Không có số token (0) |
| **Tổng** | **317 + 202** | **81 / 200 / 238** | **109,29** | **33.978.663 (252)** | **38** | **42** | **16** | **118** | **8.283.872 (66)** |

Một file `*-codex.log`, `*-omniroute.log` hoặc `*-agy.log` dưới cây của slug hoặc `topics/logs/repair/<slug>/` tính một lượt, kể cả các nhánh song song và lượt gọi lại. Mốc lấy từ tên file UTC, đổi sang UTC+7 theo cách ghi tại `src/healthvideo/agents.py:323–324`. Lượt cuối có log trong mẫu bắt đầu lúc 20:04:46 và kết thúc lúc 20:08:00 ngày 28/11. MB là 1.000.000 byte, tính trên file log đã đếm. Mã dự án lấy từ `topics/project-codes.yaml:2–7`. Log chat dùng chung, dòng quét lại hàng đợi, nhật ký dựng và các tên log khác không tính vào lượt agent.

Token lấy một lần mỗi lượt từ footer `tokens used` hoặc `activity.jsonl` trường `cli_total_tokens`. Ghép log với sự kiện bắt đầu theo slug, CLI và thời gian trong ±2 giây, ưu tiên cùng giây và dùng đường dẫn repair/step hoặc tổng token để gỡ nhập nhằng, rồi ghép kết thúc theo `job_id`. Có 491/519 log ghép được bản ghi kết thúc. **267 lượt không có số token**. Dung lượng là số đo thay thế cho các lượt đó. Tổng token có thể gồm token cache hoặc reasoning tùy CLI, nên chưa suy ra chi phí.

Ba cột sau MB và token đếm CLI lỗi, thông báo rõ “agent không làm đổi trạng thái”, và các lỗi chặn khác xác định được sau CLI. Ghép với `xuong.log` theo dự án/bước trong 12 giây sau sự kiện kết thúc, bỏ thông báo hold lặp ở lượt quét sau. Tổng 118 lấy hợp của ba cột và 22 lượt bổ sung có bằng chứng nội dung hoặc chẩn đoán trùng. Nhóm 118 có 34,20 MB log. Trong nhóm đã đối chiếu thủ công, **ít nhất sáu lượt PYH-002 tự báo không ghi tệp**: bốn lượt CH01 ngoài phạm vi, một lượt CH06 ngoài phạm vi và một lượt xác nhận cảnh giao đã đạt. PYH-001 có 24 lượt storyboard thiếu sản phẩm, với log mẫu xác nhận chưa ghi ba tệp đích. Không có lịch sử thay đổi tệp đầy đủ để đếm việc ghi tệp trên mọi lượt. Một chẩn đoán mới hợp lệ, critic chấm không đạt hoặc quá trình chạy dở có thể chưa đổi trạng thái dự án. Chỉ 63 lượt dưới đây có cơ chế lặp đã đối chiếu. 55 lượt còn lại gồm lỗi CLI hoặc đầu ra bị chặn, chưa đủ căn cứ tính là lượt có thể cắt.

## Lượt lặp theo loại

| Loại | PYH-001 | PYH-002 | PYH-003 | PYH-004 | Lượt agent | MB log | Token ghi nhận |
|---|---:|---:|---:|---:|---:|---:|---:|
| Bàn giao vòng giữa điều phối, sửa lỗi và chạy lại | 24 | 0 | 0 | 0 | **24** | 13,52 | 2.399.460 |
| Giao sai vai/phạm vi hoặc sửa vượt phạm vi | 0 | 7 | 7 | 0 | **14** | 4,19 | 3.365.504 |
| Chẩn đoán lại cùng lỗi đã biết | 5 | 1 | 6 | 1 | **13** | 4,41 | 660.600 (10/13) |
| Storyboard hết 900 giây | 8 | 0 | 0 | 0 | **8** | 1,25 | Không có số token |
| Chạy lại với điều kiện chặn vẫn còn | 2 | 1 | 0 | 0 | **3** | 0,12 | 340.710 (1/3) |
| Kiểm định lại sản phẩm cùng hash | 1 | 0 | 0 | 0 | **1** | 0,23 | 92.686 |
| **Tổng agent** | **40** | **9** | **13** | **1** | **63** | **23,72** | **6.858.960 (50/63)** |
| Phân loại sai lỗi dựng CH01/CH06 (lượt dựng) | 0 | **10** | 0 | 0 | — | — | — |

Đường dẫn bên dưới tính từ `E:/Protect Your Health`. Tên tệp log có timestamp đặt trong thư mục `topics/logs/<slug>/` của dự án được nêu, trừ khi ghi rõ thư mục khác. Tên slug tra tại `topics/project-codes.yaml:3–7`.

### 1. Điều phối mở lại khi điều kiện bàn giao vẫn thiếu

**24 lượt PYH-001.** `topics/logs/xuong.log:609–834` có 24 lần kết thúc `storyboard_design` ghép được với agent vừa xong và báo thiếu storyboard/manifest. Hai trở ngại thấy trong cùng chuỗi: giới hạn chỉ ghi báo cáo của chẩn đoán lọt vào brief thực thi, sau đó brief đòi bàn giao Shorts khi chưa có cut range. `topics/logs/repair/<slug PYH-001>/9/diagnosis.yaml:3–6` và `12/diagnosis.yaml:3–6` ghi hai cơ chế. `20261126T005836221651-codex.log:4220,4244–4246` xác nhận lượt thực thi dừng vì thiếu bàn giao. `topics/logs/repair/<slug PYH-001>/28/diagnosis.yaml:3–9` ghi guidance cũ vẫn được dùng sau khi đã có sửa tuyến.

`repair_service.py:1007–1034` ghi brief rồi nhả chặn. `runner.py:835,1803` đọc guidance cho lượt kế tiếp. Đường mặc định của playbook có thể cấp lượt, nhả chặn và thay thẻ hỏi hiện hành tại `repair_service.py:1332–1376`; `dashboard_operations.py:511–529` xóa sidecar khi được repair nhả. Đây là đường có thể tái cấp quyền chạy khi artifact bắt buộc vẫn thiếu. Không suy ra rằng cả 24 lượt đều do đúng một luật playbook.

**Chặn chung.** Dùng một hàm xét quyền chạy trước mọi bàn giao và nhả chặn. Kiểm điều kiện đầu vào theo bước, tách ràng buộc của lượt chẩn đoán khỏi lệnh thực thi, và chỉ đánh thức runner khi có hash artifact bắt buộc mới, bản sửa đã xác minh hoặc quyết định áp dụng được. Với cùng lỗi và cùng bằng chứng giữ một phiếu đang mở qua leader/playbook/repair/doctor-question. Cấp thêm ngân sách giữ nguyên phép kiểm điều kiện. **Codex** phụ trách `repair_service.py`, `runner.py`, `playbook.py`, `dashboard_operations.py` và `doctor_questions.py`.

### 2. Giao việc ngoài quyền sửa

**14 lượt.** PYH-002 có bốn lượt editor báo lỗi CH01 thuộc schema dùng chung (`20261128T114516652104-omniroute.log:3224–3232`, `115038268879:5225–5233`, `121124148984:3873–3881`, `121748684034:3853–3861`; ba tên rút gọn cùng tiền tố ngày và hậu tố). Hai lượt ngày 28/11 lúc 19:26 và 19:31 thuộc chuỗi sửa ZoomChain bị trả scope, được đối chiếu tại `topics/logs/repair/<slug PYH-002>/7/diagnosis.yaml:7–15`, `xuong.log:1407,1412` và `activity.jsonl:1742–1747`. Lượt 19:57 báo không ghi tệp vì lỗi CH06 ở S43, ngoài danh sách cảnh được giao (`20261128T125739433354-omniroute.log:1656–1672`). Chặn scope ở 19:35 xác nhận cho chuỗi ZoomChain; sau lượt CH06 19:57 có một lượt dựng CH06 hỏng tiếp lúc 20:04 (`xuong.log:1420)). Đây là hai sự kiện khác nhau. PYH-003 có năm lượt sửa hình bị đưa vào `revise_medical` và hai lượt editor bị yêu cầu sửa outro đã khóa (`xuong.log:456,461,466,479,482,555,560`; `repair/<slug PYH-003>/25–30/diagnosis.yaml:2–6` và `2/diagnosis.yaml:2–6`, `3/diagnosis.yaml:2–6`).

`runner.py:1107–1112,1135–1151` kiểm scope sau khi đã gọi agent, hoàn nguyên rồi có thể gọi lại. Bộ so sánh quét cả YAML lồng và chặn mục khóa tại `product_review.py:909,1439–1481`. **Chặn chung.** Trước khi gọi agent, tính giao giữa đích lỗi có cấu trúc (file, cảnh, shot, trường) và quyền ghi thực tế của vai ở revision hiện hành. Giao thẳng đúng chủ sở hữu nếu giao rỗng. Dùng cùng phạm vi cho brief, checkpoint và kiểm tra sau sửa. **Codex** phụ trách `runner.py`, `repair_service.py`, `product_review.py` và `rework.py`. **Agy** cung cấp mã lỗi/vị trí từ TS cho bộ định tuyến qua `video/src/types.ts` và `video/src/scenes/R5ShotScene.tsx`.

### 3. Chẩn đoán lặp lại cùng chữ ký

**13 lượt chẩn đoán lại**, chỉ tính các cặp/chuỗi xác nhận được qua nội dung và giờ gọi. PYH-001 có 5 lượt (brief chỉ đọc, thiếu bàn giao, hoặc một hash khóa phát âm); xem `repair/<slug PYH-001>/{9,10,11,12,13}/diagnosis.yaml:3–6`, `{6,7,8}/diagnosis.yaml:2–13` và `activity.jsonl:864–883,1398–1429`. PYH-002 có 1 lượt CH06 lặp, cùng phiếu `repair-aff204a42e9187ed` tại `repair/<slug PYH-002>/{8,9}/diagnosis.yaml:1–8` và `activity.jsonl:1760–1766`. PYH-003 có 6 lượt thuộc các lỗi đã biết về kiểu `issue_statuses`, định tuyến sửa hình, scope outro và asset mồ côi; đối chiếu `repair/<slug PYH-003>/{22,23,24,26,28,30,2,3,6,7}/diagnosis.yaml:2–6` và `activity.jsonl:511–554,660–687,741–754`. PYH-004 có 1 lượt lặp cùng phiếu góp ý thiếu vị trí, `repair/<slug PYH-004>/{editorial-2,editorial-1}/diagnosis.yaml:1–10` và `activity.jsonl:1410–1427`. Các thư mục attempt từng được sử dụng lại, nên chỉ lấy timestamp agent khớp sự cố. Một số chẩn đoán sau bổ sung chi tiết; 13 là số lần chạy lại trên trở ngại đã biết, chưa phải số lượt chắc chắn cắt được.

`repair_service.py:1766–1778,1857–1878,1916–1927` dùng trạng thái và chuỗi lý do để lập incident, ngân sách chẩn đoán và ID. `1555–1575` có chốt cho nhánh editorial, còn nhánh thường vẫn có thể gọi lại trong ngân sách; thay lý do hoặc mở vòng mới có thể làm mất chốt cục bộ. **Chặn chung.** Lưu kết quả chẩn đoán đã kiểm theo revision, đích lỗi, mã lỗi chuẩn hóa và hash bằng chứng liên quan. Cùng khóa thì dùng lại kết luận hoặc tiếp tục từ trạng thái xử lý; đổi bằng chứng thì mở lượt mới. Ghi số lượt xuyên cả playbook và thao tác nhả chặn, với khóa theo dự án để hai worker không nhận cùng sự cố. **Codex** phụ trách `repair_service.py`, `production_retry.py`, `playbook.py` và `review_budget.py`.

### 4. Hết giờ rồi khởi động lại storyboard

**8 lượt hết 900 giây, khoảng 120 phút chạy agent**, không có số token, 1,25 MB log. Bảy lượt liên tiếp đêm 25–26/11, một lượt chiều 26/11 sau đổi model. `activity.jsonl:886–917,1031–1040`, `xuong.log:706,714,826`; log mẫu `20261125T172121585178-omniroute.log:1`, `20261125T173831803415-omniroute.log:1`, `20261126T111125506863-omniroute.log:1`. Chưa đo được bao nhiêu cảnh đã làm dở ở mỗi lượt.

`agents.py:50,373–388,468,554` đặt deadline và ghi lỗi tiến trình; `failures.py:52–55` coi timeout là tạm thời. `runner.py:1073–1075,1141–1147` đã có ghép phần và giữ phần đạt trên nhánh granular. `storyboard_design.py:204–222,270–277` kiểm và công bố theo gói. Vòng gọi lại chưa có điều kiện chung đòi phần hoàn thành mới sau timeout. **Chặn chung.** Lưu checkpoint đã kiểm ở biên từng phần, gắn hash đầu vào và phiên bản hợp đồng. Lượt mới chỉ nhận phần thiếu hoặc sai. Nếu checkpoint không tiến triển, dùng một lần phục hồi có giới hạn hoặc dừng ở lỗi đang mở. Giữ kiểm toàn gói trước khi công bố. **Codex** phụ trách `agents.py`, `runner.py`, `storyboard_parts.py` và `storyboard_design.py`.

### 5. Phân loại sai lỗi dựng và thử lại khi điều kiện chặn chưa đổi

**10 lượt dựng PYH-002.** Tám lượt CH01 có cùng ZodError ở `src/types.ts:508` và dải frame 0–1413. Sáu lượt đầu tại `xuong.log:1393,1396,1398,1400,1402,1404`, hai lượt 19:15 và 19:24 tại `station-telemetry.jsonl:1177,1191`. Ví dụ `topics/logs/render/20261128T182057735583.log:1,6–8`, `20261128T185446032741.log:1,7–9`, `20261128T191542747086.log:1,7–9` và `20261128T192450749724.log:1,6–8` trong cùng thư mục. Chi tiết journal rỗng ở S21/S28 được agent ghi tại `20261128T115038268879-omniroute.log:5225–5227`. Hai lượt CH06 ở `xuong.log:1417,1420` gặp cùng lỗi CreditCard thiếu metadata ở S43/shot S43_SH01. Cả ANGLE và SwiftShader báo lỗi, chẳng hạn `topics/logs/render/20261128T195227748438.log:4342`, `20261128T195338745181.log:4381`, `20261128T200159172918.log:4347`, `20261128T200314898507.log:4378` trong cùng thư mục. Sidecar lúc chụp còn ghi CH06 `kind: transient` tại `topics/logs/<slug PYH-002>/production-retry.yaml:2–5`; CH01 trước đó có bằng chứng backoff, chạm trần rồi chạy lại ở `xuong.log:1393–1406`. Các hậu tố MP4 tạm trong lệnh dựng là UUID theo `render/chunked.py:265`. Không có hash lịch sử đủ để khẳng định byte storyboard hoặc render-input giống nhau qua các lượt CH01/CH06. Điều lặp có bằng chứng là lỗi và vị trí.

**3 lượt agent riêng.** Hai lượt `revise_production` PYH-001 vẫn gặp cùng tệp phát âm lệch hash duyệt (`xuong.log:1232,1237`; `repair/<slug PYH-001>/8/diagnosis.yaml:3–13`). Một lượt PYH-002 xác nhận các cảnh được giao đã đạt và không ghi tệp (`20261128T124551109891-omniroute.log:2316–2323`). Runner vẫn có đường dựng ngay sau `revise_product` thành công ở `runner.py:2135–2148`. `production_retry.py:71–76` mặc định lỗi ngoài `ValueError` là transient; `render/chunked.py:267–271` mất kiểu gốc khi quy lỗi thành `RuntimeError`. `production_retry.py:210–234,336–345` băm cả trạng thái, nhiều revision và guidance, nên thay đổi ngoài đích lỗi có thể làm phép chặn bỏ qua bản ghi. `repair_service.py:1157–1199` và `dashboard_operations.py:511–516` có đường phát lại sau khi xóa hold.

**Chặn chung.** Giữ mã lỗi có cấu trúc từ renderer/validator tới bộ phân loại chung. Lỗi tất định chặn cả GPU fallback và retry bên ngoài. Chỉ retry tự động khi có tín hiệu tạm thời cụ thể và ngân sách theo lỗi. Kiểm trước lỗi schema, quyền và hash khóa. Tính hash trên đầu vào trực tiếp của đích lỗi; thay guidance, timestamp hoặc revision khác không tái cấp lượt. Nếu sửa trả về không đổi artifact liên quan, kết thúc theo điều kiện hiện tại và không dựng lại. **Codex** phụ trách `failures.py`, `production_retry.py`, `render/chunked.py`, `render/remotion.py`, `runner.py` và đường nhả hold. **Agy** phụ trách tín hiệu validation từ `video/src/types.ts` và `video/src/scenes/R5ShotScene.tsx`. Các lỗi cần mở cổng vẫn đi qua cổng hiện hành.

### 6. Kiểm định lại cùng sản phẩm

**1 lượt PYH-001 rev 003, 92.686 token.** `projects/<slug PYH-001>/revisions/003/reviews/product-review-log.yaml:6238–6248,12993–13003` ghi vòng 2 và 3 cùng hash `613f48d64f6d…`, cùng điểm. `review-budget.yaml:15330–15347` trong thư mục đó nối vòng 3 với `20261128T121119884321-omniroute.log`. `activity.jsonl:1719–1724` xác nhận lượt đã chạy, `xuong.log:1416` ghi chẩn đoán lúc 19:55. Log critic kết thúc ở dòng 3619–3631 với báo cáo đã ghi và sản phẩm giữ nguyên.

`product_review.py:212–222` đã có hash, nhưng `640–643` có nhánh gọi review khi `fix_attempted`, và `860–900` kiểm hash trước/sau cùng một lượt rồi nối vòng theo sự kiện. `runner.py:2085–2108` cũng có lượt sửa định dạng báo cáo. **Chặn chung.** Xét khóa gồm revision, hash gói critic thực sự đọc và phiên bản tiêu chí ngay trước khi cấp ngân sách. Trả kết quả hợp lệ đã có cho cùng khóa. Sửa định dạng báo cáo theo cùng sự kiện. Cho re-review cùng hash khi có chỉ định kiểm định mới có căn cứ, ghi lý do và phạm vi. **Codex** phụ trách `product_review.py`, `runner.py` và `review_budget.py`.

## Ưu tiên theo số lượt có thể giảm trên mẫu

Các số dưới đây là trần của nhóm đã quan sát và là phép phát lại giả định. Chưa chạy thử nên chưa có ước lượng tiết kiệm đã kiểm chứng. Các cơ chế có thể cùng ngăn một sự cố.

| Thứ tự | Chặn chung | Lượt có thể tránh trên mẫu | Người làm |
|---|---|---|---|
| 1 | Kiểm điều kiện đầu vào trước giao và nhả hold | Tối đa **24 agent** thiếu bàn giao | Codex |
| 2 | Kiểm vai, phạm vi, đích lỗi trước gọi model | Tối đa **14 agent**. Nhóm này có **3.365.504 token** đã ghi, cao nhất trong các loại | Codex; Agy cho mã lỗi TS |
| 3 | Dùng lại chẩn đoán theo bằng chứng | Tối đa **13 agent**. Bảo lưu lượt có bằng chứng mới | Codex |
| 4 | Giữ lỗi tất định tới scheduler, dừng fallback và thử lại | **8 lượt dựng sau lần lỗi đầu mỗi họ** trong 10 lượt thấy được. Preflight trước render có thể tránh cả hai lần đầu khi bắt được lỗi | Codex + Agy |
| 5 | Tiếp tục phần thiếu sau timeout | Mục tiêu cắt tối đa **6 lượt khởi động lại** trong chuỗi bảy timeout liên tiếp. Hai lượt đầu của hai đợt timeout vẫn cần được xử lý | Codex |
| 6 | So điều kiện chặn và hash đích trước chạy lại | Tối đa **3 agent**. Một lượt đã biết tốn 340.710 token | Codex |
| 7 | Tái dùng kết quả critic cùng hash | **1 agent**. Giữ một lượt ngân sách cho sản phẩm đã thay đổi | Codex |

Khi triển khai, các đường runner, callback playbook, repair worker và thao tác retry của UI cần dùng cùng quyết định Python theo từng việc. Ghi hash đích, chữ ký lỗi, lý do được chạy hoặc bị chặn, và kết quả đã kiểm sau lượt. Đo lại theo `job_id` và span render để kiểm mức giảm.
