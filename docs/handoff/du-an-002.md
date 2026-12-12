# PYH-002: Hóc xương cá, nuốt ngay nắm cơm to

Bàn giao ngày 2026-12-12. Cửa sổ dự án làm theo `docs/handoff/dieu-phoi-du-an.md`.
Tên phiên: **`PYH-002 · Hóc xương cá`**.

## Dự án

- Slug: `hoc-xuong-ca-nuot-ngay-nam-com-to-cach-chua-meo-hay-tu-day-x`
- Revision: `002`
- Trạng thái: `packaged`. Video 16:9 đã đăng YouTube.

## Việc còn lại

- **TikTok clip CL01.** Lần đăng trước lỗi. Bản ghi đăng đang ở `needs_reconciliation`, nằm trong
  `topics/channel-publications/`. Cửa sổ dự án không đọc cookie hay token.
  - Bác sĩ kiểm trên TikTok xem clip đã lên chưa, rồi xác nhận trong app.
  - Nếu clip chưa lên: bác sĩ xác nhận "chưa có trên TikTok" trong app (d58e45a). Nút này mở lại
    một lần đăng qua trình duyệt.
  - Không tự đăng lại khi bác sĩ chưa xác nhận.
- Lỗi đăng thì app ghi log (secret đã che, 864beeb). Lỗi do code thì gửi cửa sổ sửa xưởng.
- Còn các clip 9:16 khác trong gói `revisions/002/publish/`: chỉ đăng khi bác sĩ yêu cầu.
