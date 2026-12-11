# Bước: Sửa trình bày storyboard ở Trạm 12 (`revise_product`)

Project: `{project}` · Chủ đề: {title}

## Việc cần làm
- Đọc revision đang hoạt động, nhận xét Trạm 12, timing và hình tham chiếu của cảnh được giao.
- Chỉ chỉnh cách trình bày trong storyboard/storyboard.yaml tại các cảnh ghi trong hướng dẫn bên dưới.
- Giữ nguyên lời đọc, claim, nguồn, các trường y khoa đã duyệt và mọi cảnh ngoài phạm vi.
- Khi đổi, cập nhật hoặc sinh ảnh minh họa đời thường cho các cảnh được giao, được phép cập nhật đúng các mục `kind: illustration` của chính những cảnh đó trong `assets/asset-manifest.yaml` (thêm recipe FLUX mới cho bối cảnh đời thường, sửa hoặc gỡ mục ảnh không còn được tham chiếu). Không chạm mục của cảnh khác và giữ nguyên tuyệt đối mọi mục `semantic`/`brand`. Dùng `asset_paths` để chọn ảnh cho từng shot. FLUX chỉ dùng cho bối cảnh đời thường.
- `cutout: true` (tách nền) chỉ cho ảnh một người hoặc một vật đứng riêng, và prompt của ảnh đó phải yêu cầu nền trơn một màu; không đánh dấu cảnh đông người, cảnh bàn ghế.
- Báo các cảnh đã sửa và kết quả kiểm tra liên quan. Trả điều phối viên nếu cần sửa ngoài phạm vi. Python phụ trách dựng lại và chuyển bản dựng cho kiểm định sản phẩm độc lập.
