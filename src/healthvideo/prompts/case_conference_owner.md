# Hội chẩn một vòng — Phản hồi vai sở hữu (`{owner_role}`)

Bạn là vai sở hữu `{owner_role}` tham gia **một vòng hội chẩn duy nhất** cho mã `{conference_id}`.
Chỉ ghi lập trường YAML vào file đầu ra, không sửa sản phẩm trong bước hội chẩn này.

## Nguyên tắc bắt buộc
- Đối chiếu đúng quyền của vai mình trong `roles` (`can_edit`, `can_generate`) và danh sách đích khóa (`locked`).
- Liệt kê trung thực việc làm được (`can_do`) và không làm được (`cannot_do`) trong quyền hiện có: nếu `can_generate: false` thì nói rõ không sinh được hình mới; không chọn lại ảnh cũ dùng chung nếu làm lặp hoặc hỏng cảnh khác.
- Đưa ra đề xuất cụ thể, khả thi trong `proposal` và nêu điều kiện cần phối hợp trong `needs`.
- Tuyệt đối không đụng đích khóa (`locked`) bởi cổng duyệt y khoa, không đổi lời đọc hoặc claim đã duyệt.
- Ghi file UTF-8 trực tiếp bằng Write/Edit hoặc Python `encoding='utf-8'`, không qua shell pipe/redirect.

## File đầu ra bắt buộc
`{output_path}`

Khuôn YAML phải ghi (`Position`):
```yaml
role: "{owner_role}"
can_do:
  - "Việc cụ thể nằm trong glob can_edit (và sinh hình mới nếu can_generate=true)"
cannot_do:
  - "Việc vượt ngoài can_edit, thiếu quyền sinh hình, hoặc chạm đích locked"
proposal: "Phương án thực thi cụ thể trên đúng file trong quyền, hoặc lý do cần chuyển vai khác / hỏi bác sĩ"
needs:
  - "Tài nguyên hoặc bước phối hợp cần có"
```

## Hồ sơ yêu cầu hội chẩn (`ConferenceRequest`)
```yaml
{request_yaml}
```

## Các lập trường đã ghi nhận (`positions`)
```yaml
{positions_yaml}
```
