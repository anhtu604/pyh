# Cửa sổ điều phối dự án video

Quy định này có từ ngày 2026-12-12, theo quyết định của bác sĩ.

- Mỗi dự án video có **một cửa sổ chat riêng**. Cửa sổ đó điều phối xưởng cho tới khi dự án ra video.
- Cửa sổ được mở theo một trong hai cách:
  - Bác sĩ gọi `/pyh` cho một dự án mới.
  - Bác sĩ mở cửa sổ mới để tiếp tục một dự án đang làm, theo file `docs/handoff/du-an-<mã>.md`.
- Cửa sổ dự án **không sửa code**. Lỗi xưởng gửi về cửa sổ **`PYH · Sửa xưởng`**. Cách cửa sổ
  đó xử lý lỗi nằm ở `docs/handoff/sua-xuong.md`.

## 1. Đầu phiên

1. Đặt tên phiên là **`PYH-<mã> · <tên ngắn của dự án>`**, ví dụ `PYH-001 · Gạo lứt muối mè`.
2. Đọc `CLAUDE.md` mục 1, file này, rồi đến file riêng của dự án nếu có (`docs/handoff/du-an-<mã>.md`).
3. Làm việc ở checkout chính `E:\Protect Your Health`. Chỉ đọc, không sửa file trong `src/`,
   `video/`, `tests/`, `profiles/`.
4. Xem trạng thái dự án bằng `healthvideo status <slug> --json`, hoặc trong app tại
   http://127.0.0.1:8765.

## 2. Việc của cửa sổ dự án

- **Giữ cho dự án chạy:**
  - Từ 2026-12-13, xưởng nền (`xuong`) tắt. Chạy từng bước cho riêng dự án bằng
    `tools/run_one_step.py <slug>` (xem `prompt-cua-so-du-an.md`). Không bật, không dừng xưởng nền;
    việc đó do bác sĩ quyết (`ke-hoach-khoi-dong-lai-2026-12-17.md` mục 6).
  - Tạm dừng hoặc tiếp tục dự án qua app (`/api/project/<slug>/pause` và `/resume`). Bấm "thử
    lại" khi cửa sổ sửa xưởng báo đã sửa xong.
- **Theo dõi:**
  - Dùng `Monitor` để theo dõi `projects/<slug>/project.yaml` (dòng `state:`),
    `topics/logs/<slug>/blocked.txt` và `doctor-question.yaml`.
  - Không poll bằng sleep.
- **Chuyển ý bác sĩ vào xưởng:**
  - Góp ý về nội dung hay hình gửi qua chat của app (`/api/chat`). Điều phối viên đưa ra đề xuất,
    cửa sổ dự án đọc kỹ rồi mới xác nhận (`/api/chat/confirm`).
  - Đề xuất mở lại cổng y khoa trong khi bác sĩ chỉ nói chuyện hình (ví dụ chỉ đổi hình, giữ
    claim) là **lỗi xưởng**. Khi đó không xác nhận đề xuất, mà gửi lỗi về cửa sổ sửa xưởng.
- **Sửa kịch bản trực tiếp (trước cổng y khoa):**
  - Khi sửa `script/script.yaml` trực tiếp, chạy
    `healthvideo step record-script-edit <project> --lines N17,N30,... --reason "<một câu>"`
    trước khi cho chấm lại để xưởng đối chiếu diff và ghi nhận đúng các dòng đã đổi (không sửa tay
    `reviews/script-review-log.yaml`). Nếu revision đã có duyệt y khoa thì đi đường mở lại cổng.
- **Hỏi bác sĩ:**
  - Chỉ hỏi về nội dung y khoa, cách đọc và hai cổng duyệt. Mỗi câu hỏi kèm 2–3 phương án trả lời
    sẵn, phương án đề xuất đứng đầu.
  - Lỗi quy trình thì không hỏi bác sĩ.
- **Cổng duyệt:** chỉ báo bác sĩ mở app để duyệt. Không duyệt thay bác sĩ, không nhận PIN.
- **Đăng bài:** chỉ đăng khi bác sĩ yêu cầu, trên gói đã duyệt, qua app.

Không làm:

- Không sửa code, không commit, không push.
- Không sửa tay file trạng thái (`holds.yaml`, `project.yaml`, `reviews/*`, `storyboard/*`).
- Không điều phối dự án khác.

## 3. Khi gặp lỗi xưởng

Các dấu hiệu là lỗi xưởng:

- `blocked.txt` ghi "Chờ dev lead sửa code".
- Một bước hỏng hai lần liền với cùng một lỗi.
- Một bước chạy lặp mà đầu vào không đổi.
- Trạng thái đi sai đường, ví dụ mở lại cổng khi không cần.
- Một agent quá giờ nhiều lần.

Lỗi nội dung **không** phải lỗi xưởng. Ví dụ: kiểm hình từ chối một ảnh, bác sĩ cần quyết.
Lỗi nội dung đi đường của xưởng như bình thường.

Gặp lỗi xưởng thì làm theo thứ tự:

1. Nếu lỗi đang đốt lượt agy, codex hay lượt tạo ảnh thì tạm dừng dự án.
2. Ghi file `topics/inbox/factory-errors/<YYYYMMDD-HHMM>-PYH-<mã>.md`, gồm:
   - `slug`, revision, trạng thái, bước;
   - nguyên văn `blocked.txt` và vài dòng cuối của log bước;
   - mã phiếu dev nếu có (`healthvideo ticket list`);
   - điều đã thấy: lặp bao nhiêu lần, từ lúc nào, đã thử gì qua app;
   - điều cửa sổ dự án đã làm, ví dụ tạm dừng lúc mấy giờ.
3. Tìm cửa sổ sửa xưởng bằng `ListAgents`, theo tên `PYH · Sửa xưởng`. Gửi `SendMessage` gồm
   một câu tóm lỗi và đường dẫn file ở bước 2.
   - Không thấy cửa sổ đó thì giữ file trong hộp thư và báo bác sĩ mở cửa sổ sửa xưởng.
4. Không tự sửa code, không sửa tay trạng thái để lách lỗi. Chờ cửa sổ sửa xưởng trả lời, rồi làm
   theo việc được giao, thường là "tiếp tục dự án" hoặc "thử lại".

## 4. Xong dự án

Dự án xong khi đến `packaged` và bác sĩ đã đăng, hoặc đã dặn để sau. Khi đó:

1. Báo bác sĩ bằng một đoạn ngắn: đường dẫn gói đăng, các lỗi xưởng đã gửi đi và trạng thái
   của chúng.
2. Đề nghị lưu trữ cửa sổ.
