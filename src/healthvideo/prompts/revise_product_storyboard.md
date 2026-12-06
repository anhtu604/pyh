# Bước: Sửa trình bày storyboard ở Trạm 12 (`revise_product`)

Project: `{project}` · Chủ đề: {title}

## Việc cần làm
- Đọc revision đang hoạt động, nhận xét Trạm 12, timing và hình tham chiếu của cảnh được giao.
- Chỉ chỉnh cách trình bày trong storyboard/storyboard.yaml tại các cảnh ghi trong hướng dẫn bên dưới.
- Giữ nguyên lời đọc, claim, nguồn, các trường y khoa đã duyệt và mọi cảnh ngoài phạm vi.
- Khi hướng dẫn của lượt này cấp quyền sinh minh họa đời thường, thêm recipe FLUX mới vào `assets/asset-manifest.yaml` cho đúng các cảnh được chỉ định. Python sinh ảnh và chuyển qua duyệt hình. Dùng `asset_paths` để chọn ảnh cho từng shot. Các lượt khác chỉ sửa storyboard. FLUX chỉ dùng cho bối cảnh đời thường.
- Báo các cảnh đã sửa và kết quả kiểm tra liên quan. Trả điều phối viên nếu cần sửa ngoài phạm vi. Python phụ trách dựng lại và chuyển bản dựng cho kiểm định sản phẩm độc lập.
