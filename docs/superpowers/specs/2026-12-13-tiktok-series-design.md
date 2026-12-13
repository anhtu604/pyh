# UX2.4 · YouTube dài và bộ phần TikTok

Ngày 2026-12-13.

## Luồng dữ liệu

1. `QueueEntry.distribution` nhận `youtube_clips` hoặc `youtube_tiktok_series`.
   Xưởng đọc mục queue theo slug lúc tạo dự án và chốt lựa chọn trong
   `distribution.yaml` ở gốc dự án. Tệp này chỉ có ở chế độ bộ phần và dùng chung
   cho các revision. Thiếu tệp thì đọc theo chế độ trích đoạn.
2. Với chế độ bộ phần, xưởng chạy `shorts_plan` bằng Python trước khi nộp duyệt y khoa.
   Bộ ước lượng P1 cung cấp timing cho `posts/series-plan.yaml`. Tệp ghi hash
   script/storyboard, kế hoạch và số frame dự kiến từng phần. Trang duyệt y khoa
   ghi dạng dự án và số phần dự kiến. Storyboard bản dài đi qua tiền kiểm R5
   với outline, lời đọc và asset của bản dài. Xưởng tự chọn ranh giới phần.
3. Bộ chia chọn ít phần nhất trong tối đa 12 phần, mỗi phần 20–180 giây tính cả pad
   đã nằm trong timeline và CTA im lặng chuẩn của clip. Trong các cách chia có cùng
   số phần, điểm chi phí ưu tiên thời lượng đều và ranh giới chương. Các phần phủ
   đúng thứ tự mọi cảnh bản dài và giữ các lưu ý y khoa đi cùng claim.
4. Sau TTS, `produce` chia lại trên storyboard đã có timing thật. Mỗi phần dùng
   `vertical_clip_storyboard`, audio và phụ đề dọc của clip hiện hành. Số phần
   chỉ dùng trong dữ liệu và tiêu đề/chú thích. Agent không viết lời mở/kết cho bộ phần.
5. `renders/render-manifest.json` ghi `series_plan`, `clips` và hash MP4 từng phần.
   Trạm 12 kiểm đủ từng MP4, QA âm thanh và độ phủ timeline. Cổng video duyệt
   manifest và bytes của mọi phần theo cơ chế hiện hành.
6. `publish/series.yaml` liệt kê thứ tự, đường dẫn MP4, tiêu đề và chú thích từng phần.
   Gói lưu hash tệp này trong `publish/manifest.json`. Tiêu đề lấy từ tiêu đề YouTube
   đã duyệt, thêm `(Phần i/n)`, rút gọn phần gốc khi phải giữ giới hạn 100 ký tự.
   Chú thích lấy từ phần mở đầu mô tả đã duyệt. TikTok nhận tiêu đề và chú thích
   chung trong một trường.

## Bất biến duyệt và render

- Chế độ trích đoạn giữ đường ghi YAML và payload hash cũ. Các trường mới có
  mặc định được lược khi tuần tự hóa.
- Cổng y khoa của bộ phần ràng buộc `distribution.yaml`, kịch bản, storyboard,
  outline và các nguồn/asset cần duyệt. Tệp kế hoạch và điểm cắt phụ thuộc timing
  nằm ngoài hash y khoa. Cổng video ràng buộc bản chia đã dựng.
- Hash đầu vào render ở chế độ bộ phần dùng dạng phân phối và phiên bản bộ chia.
  Cache chỉ được dùng lại khi bản chia phù hợp với timing đã xác minh và các MP4
  còn đúng hash. Receipt giữ khóa theo tài khoản, nền tảng, revision và video đã duyệt.

## API để nối giao diện

- `POST /api/topics/add` và `POST /api/research/promote` nhận `distribution`
  tùy chọn, mặc định `youtube_clips`. CLI có `healthvideo topic add --distribution`.
  `GET /api/topics` và từng dự án trong `GET /api/overview` trả dạng hiệu lực.
- `GET /api/project/<slug>/series` trả `slug`, `revision`, `distribution`,
  `stage` và `parts`. `stage` là `estimated`, `rendered` hoặc `null` khi chưa có
  kế hoạch hay khi dự án dùng trích đoạn. Mỗi phần có `clip_id`, `series_index`,
  `series_total`, `title`, `duration_seconds` tính cả pad/CTA và `publication`.
- `publication.youtube` và `publication.tiktok` có `status` và `warnings`
  theo tài khoản đang kết nối. Trạng thái lấy từ receipt khớp hash bản dựng,
  mặc định `not_posted` khi chưa có receipt và `not_connected` khi chưa nối kênh.
  API chỉ đọc dữ liệu cục bộ. Dùng preview đăng để kiểm duyệt hiện hành,
  tài khoản và quyền hiển thị trước khi xác nhận đăng.
- Màn hình đăng dùng thứ tự trong `publish/series.yaml` và gọi
  `publication_preview(root, slug, platform, clip_id, title_index)` cho từng phần.
  Preview có `series_index`, `series_total`, `title`, `caption`, `warnings`,
  tài khoản, quyền hiển thị và receipt hiện có. Hiển thị cảnh báo nếu phần liền
  trước chưa xác nhận đăng trên cùng tài khoản/nền tảng.
- Xác nhận riêng từng phần qua `publish_approved`, gửi tài khoản, revision,
  hash MP4 và quyền hiển thị như luồng clip hiện tại. Cảnh báo thứ tự vẫn cho đăng.
