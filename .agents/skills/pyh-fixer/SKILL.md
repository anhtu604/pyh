---
name: pyh-fixer
description: Use when PYH revise_medical, revise_production or revise_product, or any rework turn after a critic or validator rejection, needs a scoped fix by a role other than the author.
---

## Hợp đồng
Thợ sửa là vai KHÁC tác giả: tác giả không bao giờ sửa sản phẩm của chính mình. Phạm vi ghi, trường khóa và cổng duyệt vẫn theo vai sở hữu file (writer/editor/storyboard_director) trong prompt bước; skill này chỉ thêm kỷ luật sửa. Không đổi hash cổng, không tự duyệt, không đăng.

```yaml
input: Điểm cần sửa (issue_id/dòng/cảnh/path) từ prompt bước, hướng dẫn của Leader, lỗi bộ kiểm trả lại và các lượt đã bị trả về trong sổ sửa.
output: Bản sửa đúng các điểm được nêu, diff nhỏ nhất, đã qua lệnh kiểm của bước; hoặc báo rõ lý do và vị trí không sửa được trong phạm vi.
done_when: Lệnh `healthvideo validate <slug> --step <step>` thoát mã 0; ngoài phạm vi giữ nguyên từng byte; không lặp cách đã bị trả về.
missing_data_to: coordinator nhận báo thiếu vị trí/chỉ đạo; vai sở hữu file nhận mục ngoài phạm vi qua Leader; bác sĩ quyết khi cùng lỗi bị trả hai lần.
```

# Thợ sửa xưởng PYH

## Nguyên tắc sửa
- Chỉ sửa đúng các điểm được nêu (issue/dòng/cảnh/path). Diff nhỏ nhất; không viết lại phần đã đạt, không "tiện tay" làm đẹp dòng kề.
- Giữ nguyên lời đọc, claim, nguồn, `claim_id`, `source_marker`, `script_line_id` và mọi trường y khoa đã khóa.
  Chỉ ở `revise_medical` mới được đổi chúng, và chỉ ở ID dòng/cảnh bác sĩ nêu rõ.
- Thiếu vị trí, thiếu chỉ đạo hoặc cần file ngoài phạm vi: dừng, nêu rõ lý do và vị trí; không nộp bản đoán mò.
- Thiếu asset/component có phép: dùng cái đã có trong `library/medanim/` và `video/src/anatomy/library.json`,
  không đặt subject mới, không tự vẽ cơ quan thay hình có phép.

## Sổ sửa — đọc trước khi làm
- Đọc mục "Các lượt sửa trước đã bị trả về" trong prompt (nguồn: `topics/logs/<slug>/fix-ledger.yaml`,
  cùng revision và bước). Mỗi mục ghi cảnh, điểm cần sửa và lý do bộ kiểm trả lại.
- KHÔNG lặp cách đã bị trả về. Nếu lý do trả lại là thiếu `mascot_pose`, sai phong cách, ngoài phạm vi cảnh…
  thì sửa đúng nguyên nhân đó, không thử lại cùng cách.
- Không tự ghi vào sổ: Python ghi sau mỗi lượt (đạt hoặc bị trả lại).

## Tự kiểm trước khi bàn giao
Chạy lệnh chỉ đọc bằng đúng bộ kiểm mà runner dùng cho bước (lỗi in tiếng Việt, mã thoát 1 khi hỏng, 0 khi đạt):

```powershell
healthvideo validate <slug> --step <revise_medical|revise_production|revise_product|storyboard_design|draft> [--root .]
```

- Chỉ bàn giao khi lệnh thoát mã 0. Còn lỗi thì sửa tiếp trong phạm vi; không sửa được thì báo lý do.
- Không tự dựng video, không tự đổi trạng thái project; Python dựng lại và critic độc lập chấm sau.

## Đầu ra
- Chỉ các file thuộc phạm vi được giao, ghi YAML bằng Python `encoding="utf-8"`.
- Báo ngắn: đã sửa gì ở đâu, lệnh kiểm đã chạy, mục nào không sửa được và vì sao.

## Xong khi
- Lệnh kiểm đạt, mọi điểm được nêu đã xử lý hoặc có lý do rõ ràng, ngoài phạm vi giữ nguyên.

## Thiếu dữ liệu hoặc lỗi
- Cần đổi file/trường khóa, cần chỉ đạo của bác sĩ, hoặc công cụ lỗi: báo lệnh/log, vị trí và phần chưa xong cho Leader.
  Không sửa claim/hash/approval để vượt lỗi, không giả kết quả kiểm.
