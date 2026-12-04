# Đưa hoạt hình giải phẫu 3D vào xưởng (thiết kế)

Ngày 2026-12-04. Bác sĩ chê PYH-001 rev 003 (lặp hình, sai giải phẫu) và muốn hình giải phẫu, sinh
lý như thật trong cơ thể. Bốn vòng thử (PROTO3D1 → PROTO3D4, ở `cache/proto-3d/`) đã ra hình đạt:
nền sáng của kênh, zoom log kiểu PYH-003, màu kiểu atlas vẽ tay, mô hình thật (Z-Anatomy,
BodyParts3D, HuBMAP), tầng mô học tự dựng, hạt đi đúng lòng mạch. Bác sĩ duyệt hướng này ngày
2026-12-04 ("Đủ, viết spec"). Bản này nói cách đưa bộ công cụ `cache/proto-3d/lib/` vào xưởng.
Bổ sung cho `2026-11-21-visual-style-set-design.md`; không đổi bảng màu, cổng duyệt hay mascot.

## 1. Mục tiêu và không làm

Mục tiêu: agent storyboard khai báo được một cảnh 3D bằng dữ liệu; xưởng tự dựng cảnh đó bằng
Blender sau TTS, ghép vào video như mọi cảnh khác, không ai sửa tay.

Không làm:
- Agent **không viết Python Blender**. Agent chỉ chọn mẫu cảnh và điền tham số; mã dựng do dev
  viết và test.
- Không thay Remotion. 3D chỉ ra **tấm hình sạch** (clean plate); nhãn, thanh zoom, chú thích,
  dòng ghi nguồn do Remotion vẽ như các cảnh khác.
- Không tải hay dùng hình Netter/Elsevier. Chỉ học theo phong cách bằng lời mô tả.
- Không đổi style video thành "toàn 3D". 3D là một loại cảnh trong `scale_zoom` và
  `iso_infographic`.

## 2. Storyboard: loại cảnh `anatomy_3d`

Thêm `anatomy_3d` vào `MECHANISM_VISUALS` (`domain/storyboard.py`). Cảnh loại này có thêm khối
`anatomy3d`, kiểm bằng Pydantic như phần còn lại:

```yaml
visual: anatomy_3d
anatomy3d:
  template: organ_zoom          # một trong các mẫu ở mục 3
  organs: [liver, kidney_left, kidney_right]   # khóa trong danh mục tài sản (mục 4)
  zoom_chain: [Cơ thể, Gan, Tế bào gan]        # bậc thanh zoom, theo thứ tự
  beats:                         # mốc theo dòng lời đọc, không theo giây
    - {line: 2, tier: Gan}
    - {line: 3, tier: Tế bào gan, histology: hepatic_lobule, glycogen: deplete}
  flows:                         # tùy chọn, hạt trong lòng mạch
    - {vessel: portal_vein, particles: [glycerol, lactate, amino_acid], line: 4}
  labels:                        # tối đa 2 cùng lúc, chữ tiếng Việt
    - {anchor: liver, text: Gan, line: 3}
```

Quy tắc kiểm:
- `organs`, `vessel`, `histology`, `anchor` phải có trong danh mục tài sản; sai thì storyboard
  không qua.
- `beats.line` và `labels.line` chỉ tới dòng lời đọc của chính cảnh. Thời điểm thật lấy từ timing
  TTS, giống cách các cảnh khác căn chữ.
- Mọi nhãn trong một video dùng cùng một thuật ngữ cho cùng một vật (lỗi "protein/đạm" của S09):
  kiểm bằng bảng thuật ngữ của video.
- Khối `anatomy3d` nằm trong `storyboard.yaml` nên tự vào hash cổng y khoa. Bác sĩ duyệt nội
  dung cảnh (cơ quan nào, tầng nào, nhãn gì) ở cổng y khoa, duyệt hình ở cổng video.

## 3. Mẫu cảnh (template)

Mỗi mẫu là một hàm Python chạy trong Blender, nhận khối `anatomy3d` đã kiểm và timing, trả về
khung hình. Bắt đầu với các mẫu đã chứng minh trong bản thử:

| Mẫu | Từ bản thử | Nội dung |
| --- | --- | --- |
| `organ_zoom` | S03–S04 | Toàn thân → cơ quan → mô học, zoom log, không xoay |
| `organ_cutaway` | thận S03–S04 | Mặt cắt cơ quan đặc, tạng xung quanh mờ |
| `vessel_flow` | S03–S04 câu 4 | Hạt theo đường tâm mạch, kiểm lòng mạch BVHTree |
| `muscle_zoom` | S09 | Cơ chi → khối cơ → trong cơ, hạt axit amin |

Mô học (`hepatic_lobule`…) là tham số của mẫu, mỗi loại mô một hàm dựng trong `histology.py`.
Muốn thêm mẫu hay loại mô thì giao dev, có bản thử bác sĩ xem trước, như bốn vòng PROTO3D.

## 4. Danh mục tài sản

- Mô hình nằm ở `cache/anatomy3d/` (không vào Git, cỡ trăm MB). `install/install.ps1` tải đúng
  bản từ nguồn chính thức, kiểm SHA-256 và ghi `SOURCE.txt`. `healthvideo doctor` báo thiếu.
- `profiles/anatomy3d.yaml` (vào Git) là danh mục: khóa tiếng Anh → nguồn, tệp, phép biến đổi
  tọa độ (`registration`), vật liệu, giấy phép. Khóa nào không có ở đây thì storyboard không
  dùng được.
- Dòng ghi nguồn sinh tự động từ các tài sản thực dùng trong video, đưa vào khung cuối và mô tả
  bài đăng: Z-Anatomy (CC BY-SA 4.0), BodyParts3D © DBCLS (CC BY 4.0), HuBMAP HRA (CC BY 4.0).
  Z-Anatomy là CC BY-SA. Nếu bác sĩ muốn tránh điều kiện "chia sẻ tương tự" thì ưu tiên
  BodyParts3D/HuBMAP và chỉ dùng Z-Anatomy cho phần chưa có thay thế (câu hỏi mục 9).

## 5. Đường dựng

1. **Trước cổng y khoa**: kiểm khối `anatomy3d` theo mục 2 và chạy thử bố cục bằng timing ước
   lượng (như P1): đủ thời lượng cho mỗi bậc zoom, nhãn không quá 2. Không render.
2. **Sau TTS** (trong `produce`): với mỗi cảnh 3D, sinh file đầu vào JSON từ storyboard + timing,
   gọi `blender -b --factory-startup -P src/healthvideo/anatomy3d/run.py -- <input.json>`.
   Blender ra khung PNG không chữ, `projected_anchors.json` (tọa độ 2D của neo nhãn theo khung)
   và `qa.json`.
3. **Mã hóa** khung thành `revisions/<rev>/render/anatomy3d/<scene>.mp4` (không vào Git).
4. **Remotion**: component `Anatomy3DScene` phát MP4 bằng `OffthreadVideo`, vẽ thanh zoom, nhãn
   viên thuốc + đường dẫn theo `projected_anchors.json`, chú thích màu hạt. Bỏ phần vẽ chữ bằng
   PIL của `lib/overlay.py` để chữ 3D và chữ 2D cùng một chỗ vẽ.

**Bộ nhớ đệm:** khóa = hash của (khối `anatomy3d`, timing của các dòng trong cảnh, phiên bản mã
`anatomy3d`, hash danh mục tài sản, phiên bản Blender). Trùng khóa thì dùng lại MP4. Sửa nhãn
không làm render lại vì nhãn do Remotion vẽ, nhưng nhãn đổi neo thì phải chiếu lại neo.

**Thời gian:** bản thử mất khoảng 1,7 s/khung. Một video 15 phút có 25% là 3D cần khoảng 6.750
khung, tức khoảng 3,2 giờ. Chấp nhận được vì xưởng chạy nền. Giảm bằng: hạ mẫu lưới
(decimate) tạng xa camera, render song song từng cảnh (mỗi cảnh một tiến trình Blender, tối đa
theo số nhân/GPU), chỉ dựng lại cảnh đổi khóa.

## 6. Kiểm chất lượng tự động

Bắt buộc trước khi cảnh 3D vào video, hỏng thì trả lỗi cho agent sửa, không tới cổng video:
- 100% hạt nằm trong lòng mạch (BVHTree, `particles.validate_and_clamp_lumen`).
- Không khung đen, chớp trắng, nháy một khung; độ sáng nền đúng `off_white`.
- Neo nhãn nằm trong khung hình và cách mép ít nhất 5% (lỗi nhãn "Nguyên liệu" sát mép ở PROTO3D4).
- Số khung bằng thời lượng cảnh theo timing; 30 fps.

Agent `visual_review` xem 6 khung mỗi cảnh 3D, có danh sách kiểm giải phẫu cho mẫu cảnh đó (ví dụ
tháp thận đáy quay ra vỏ, dải tế bào gan tỏa về tĩnh mạch trung tâm). Đây là kiểm thêm, không
thay mắt bác sĩ ở cổng video.

## 7. Bố trí mã

- `cache/proto-3d/lib/*` chuyển thành `src/healthvideo/anatomy3d/` (`assets`, `materials`,
  `camera`, `particles`, `cutaway`, `histology`, `templates/`, `run.py`). Mã chạy trong Blender
  không import `bpy` ở đầu module thuần (đọc danh mục, kiểm tham số, tính đường tâm) để pytest
  chạy được không cần Blender.
- Đường dẫn dùng `pathlib.Path`; bỏ đường dẫn tuyệt đối `E:\...` đang nằm trong `lib/`.
- `domain/storyboard.py`: kiểu `Anatomy3DSpec`, loại cảnh `anatomy_3d`.
- `workflows/produce.py`: bước dựng 3D trước Remotion, có cache theo mục 5.
- `video/src/`: `Anatomy3DScene.tsx` + test Vitest.
- Test thật với Blender (một cảnh ngắn 30 khung) đánh dấu chậm, chạy riêng, không chạy cùng Vitest.

## 8. Thứ tự làm

| Việc | Ai | Xong khi |
| --- | --- | --- |
| 3D.1 Chuyển `lib/` vào `src/healthvideo/anatomy3d/`, danh mục `profiles/anatomy3d.yaml`, cài tài sản trong `install.ps1`, mục `doctor` | codex | Dựng lại PROTO3D4 S03–S04 từ `src` ra khung giống bản cache (sai khác ≤ 1 LSB); pytest, Ruff sạch |
| 3D.2 Schema `anatomy_3d` + kiểm trước cổng + cache trong `produce` | codex | Test: spec sai khóa bị chặn; đổi nhãn không render lại; đổi dòng lời đọc thì render lại |
| 3D.3 `Anatomy3DScene` trong Remotion, bỏ vẽ chữ PIL | agy | Vitest, `tsc` sạch; cảnh S03–S04 dựng qua Remotion giống bản thử về nhãn và thanh zoom |
| 3D.4 Mẫu `organ_zoom`, `organ_cutaway`, `vessel_flow`, `muscle_zoom` dưới dạng tham số | agy (Blender) | Bốn mẫu chạy từ YAML; QA mục 6 đạt |
| 3D.5 Skill/hợp đồng agent storyboard biết dùng `anatomy_3d` và danh mục | Claude + codex | Agent storyboard viết được khối `anatomy3d` hợp lệ cho PYH-001 S03–S04 và S09 |
| 3D.6 Mọi dự án đang dở (PYH-001, 002, 004, 006) làm bản mới theo chuẩn 3D; làm thử trên PYH-001 trước | xưởng | Mỗi dự án tới `awaiting_video_review` không sửa tay; bác sĩ duyệt ở cổng video |

3D.1 và 3D.3 chạy song song được (khác file). 3D.6 cần mở lại cổng y khoa của từng dự án vì
storyboard đổi, đúng quy tắc hash. Bác sĩ 2026-12-04: chuẩn 3D áp dụng cho **toàn bộ dự án**,
không riêng PYH-001; các dự án đang dở tạm dừng tới khi 3D.1–3D.5 xong. PYH-003 đã đóng gói,
giữ nguyên trừ khi bác sĩ yêu cầu làm lại.

## 9. Quyết định của bác sĩ (2026-12-04)

1. **Tỷ lệ 3D:** tối đa 25–35% thời lượng mỗi video, dành cho cảnh cơ chế; phần còn lại giữ các
   loại cảnh hiện có. Kiểm trước cổng y khoa: tổng thời lượng cảnh `anatomy_3d` vượt 35% thì
   storyboard không qua.
2. **Z-Anatomy (CC BY-SA):** ưu tiên BodyParts3D/HuBMAP; chỉ dùng Z-Anatomy cho phần chưa có thay
   thế (da, khung xương). Danh mục `profiles/anatomy3d.yaml` ghi nguồn ưu tiên cho từng khóa.
3. **Chỉ dựng đoạn cần thiết:** không phải video nào cũng cần 3D. Quy tắc:
   - Agent storyboard chỉ chọn `anatomy_3d` khi lời đọc nói tới vị trí, cấu trúc hay đường đi thật
     trong cơ thể (cơ quan, mô, mạch, tế bào). Lời khuyên, số liệu, so sánh, quy trình thì dùng
     cảnh 2D. Không có cảnh nào như vậy thì video không có 3D. Ghi quy tắc này vào skill agent
     storyboard (việc 3D.5); `visual_review` gắn cờ cảnh 3D chỉ để trang trí.
   - 25–35% là trần, không phải chỉ tiêu.
   - Chỉ render khung của cảnh 3D; cảnh không đổi khóa (mục 5) thì dùng lại, kể cả giữa các bản
     sửa và giữa các video có cùng khối `anatomy3d` và timing.
   - Mỗi cảnh 3D bám đúng các dòng lời đọc cần hình; đoạn mở hay kết dài không có ý giải phẫu
     thì cắt sang cảnh 2D.
