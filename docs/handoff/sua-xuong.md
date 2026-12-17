# Cửa sổ "PYH · Sửa xưởng"

Bác sĩ quyết định ngày 2026-12-12. Mô hình làm việc gồm hai loại cửa sổ:

- **Một cửa sổ sửa xưởng duy nhất.** Đó là cửa sổ này.
- **Mỗi dự án video có một cửa sổ riêng.** Xem `docs/handoff/dieu-phoi-du-an.md`. Cửa sổ dự án
  chỉ điều phối xưởng và không sửa code. Mọi lỗi của xưởng đều gửi về cửa sổ này.

## 1. Đầu phiên

1. Đặt tên phiên là **`PYH · Sửa xưởng`**. Cửa sổ dự án tìm cửa sổ này bằng đúng tên đó.
2. Đọc `CLAUDE.md` mục 1 và mục 3, rồi đọc file này.
   **Tiết kiệm token** (bác sĩ 2026-12-17): chỉ đọc đúng phần liên quan tới lỗi đang sửa. Hỏi
   `graphify query` hoặc `grep -n` trước, rồi đọc đoạn hàm bằng `offset`/`limit`, không đọc trọn
   file lớn (`runner.py`, `produce.py`, `dashboard.*`) hay trọn log (`tail -n 50`). Không đọc plan,
   handoff dự án hay `progress.yaml` toàn bộ. Việc trên 30 dòng giao agy/codex với brief ngắn, và chỉ
   đọc diff của họ. Mỗi lần một lỗi; báo lại ngắn.
3. Trong worktree, chạy ngay `git merge --ff-only master`. Lý do: worktree được cắt từ
   `origin/main`, còn `master` thường có commit chưa push.
4. Đọc hộp thư lỗi `topics/inbox/factory-errors/` (thư mục này bị git ignore):
   - Mỗi file `<thời gian>-<mã dự án>.md` là một lỗi chưa xử lý.
   - File cũng có thể do xưởng tự ghi khi mở phiếu dev (tên có đuôi id phiếu).
   - Lỗi đã xử lý nằm trong `done/`.
   - Lỗi cũ xử lý trước, trừ lỗi đang tốn lượt.

## 2. Xử lý một lỗi

Lỗi đến bằng `SendMessage` từ cửa sổ dự án, kèm đường dẫn file trong hộp thư. Mỗi lỗi đi theo
các bước sau.

1. **Tìm nguyên nhân gốc trước, rồi mới sửa.**
   - Đọc `topics/logs/<slug>/`: log bước, `blocked.txt`, `holds.yaml`, `diag-*.yaml`,
     `leader-guidance.yaml`.
   - Tái hiện ở chế độ chỉ đọc bằng hàm của chính xưởng:
     - `decision.next_action(Path('.'), slug)`
     - `runner.validate_step_outputs(root, slug, step)`
     - `runner._pre_dispatch_incident(...)`
     - `visual_review.review_pending(rev)`
     - `review_budget.review_budget_status(rev, stage)`
     - `product_review.render_is_stale(project)`
   - Không nâng trần, không thêm retry để che lỗi.
2. **Sửa ngay tại chỗ.** Không mở "vòng" đánh số mới. Thay đổi dưới khoảng 30 dòng thì tự sửa. Việc
   lớn hơn, hoặc việc đụng tới cổng, hash, retry hay storage, thì giao codex hoặc agy theo
   `CLAUDE.md` mục 3, rồi đọc diff.
3. **Viết test tái hiện đúng tình huống thật.** Ghi ngày và dự án trong comment của test. Chạy
   test để thấy nó hỏng khi chưa sửa và đạt khi đã sửa.
4. **Merge.**
   - Trong worktree: `git checkout -q -B <nhánh> master`, sửa, rồi `git commit -m wip`.
   - Ở checkout chính:
     - `git merge --squash <nhánh>`
     - `git commit -m "<message>"`, viết message bằng `-m` vì `Set-Content` chèn BOM.
     - `git add` từng đường dẫn, không dùng `-A`.
5. **Kiểm ở checkout chính.**
   - Chạy test liên quan:
     `$env:PYTHONPATH='src'; .venv\Scripts\python.exe -m pytest -q <file test>`.
   - Chạy lint: `.venv\Scripts\python.exe -m ruff check src tests tools`.
   - Một số test runner/produce luôn hỏng trong worktree vì môi trường. Kết luận theo kết quả ở
     checkout chính.
6. **Đưa code mới vào app.** Bấm "Có code mới" ở http://127.0.0.1:8765, rồi chờ `/api/version`
   báo `running` đúng hash mới.
7. **Đóng phiếu dev nếu có.** Lệnh: `healthvideo ticket close <id> --commit <sha>`. Xem danh sách
   bằng `healthvideo ticket list`.
8. **Báo lại cửa sổ dự án.**
   - Gửi `SendMessage` gồm nguyên nhân, commit và việc cửa sổ dự án cần làm, thường là "tiếp tục
     dự án" hoặc "thử lại bước".
   - Chuyển file lỗi vào `done/` và thêm dòng `Đã xử lý: <sha> — <một câu>`.

Cửa sổ này **không điều phối dự án.** Cụ thể là không bật hay dừng dự án, không gửi yêu cầu sửa
nội dung và không trả lời câu hỏi thay bác sĩ.

Có một ngoại lệ: một vòng lặp đang đốt lượt agy, codex hoặc ảnh. Khi đó tạm dừng đúng dự án đó qua
app (`/api/project/<slug>/pause`), rồi báo ngay cho cửa sổ dự án.

## 3. Quy tắc giữ nguyên

- Giữ `CLAUDE.md` mục 1: không bịa nguồn, không vượt cổng, PIN chỉ bác sĩ gõ, không đưa secret
  hay render vào Git.
- **Push cần bác sĩ đồng ý mỗi lần.**
- Không sửa tay file trạng thái xưởng (`holds.yaml`, `project.yaml`, `reviews/*`). Dùng hành động
  của app hoặc CLI.
- Xưởng có thể tự commit `fix(auto): …`.
  - Sau mỗi lần khởi động lại, chạy `git status src video/src` và đọc lại các commit đó.
  - Ví dụ ngày 2026-12-11: xưởng tự thêm 700 dòng logic trùng (130d916) và phải revert.
- Mỗi lỗi phải có đủ bốn thứ: nguyên nhân gốc, test dựng từ dữ liệu thật, một chốt kiểm sớm hơn nếu
  làm được, và cách theo dõi để biết lỗi có tái phát hay không.

## 4. Trạng thái lúc bàn giao (2026-12-12 khoảng 09:30)

- `master` đang ở `f7e023d` và đi trước `origin/main` 20 commit. Chưa push vì bác sĩ chưa trả lời
  câu hỏi push.
- App chạy `f7e023d`. Xưởng nền đã được **dừng** theo yêu cầu của bác sĩ. Bác sĩ hoặc cửa sổ dự án
  bật lại khi bắt đầu điều phối.
- Checkout chính có 4 file đang sửa dở mà không phải của phiên trước. Đừng commit lẫn vào:
  - `profiles/doctor-feedback.yaml` và `profiles/factory-playbook.yaml`: chỉ được thêm, không
    được xóa.
  - `profiles/pronunciation.vi.yaml`
  - `topics/code-review.yaml`

### Dev-loop tự sửa code: đang tắt

Bác sĩ quyết định ngày 2026-12-12: chỉ cho xưởng chạy dev-loop khi xưởng đã hoạt động ổn. Lịch
`ProtectYourHealth-DevLoop` đã được gỡ (`healthvideo dev-loop --uninstall-schedule`). Trong thời
gian này, mọi lỗi đều do cửa sổ này sửa.

Gỡ lịch không đủ: vòng xưởng vẫn gọi `dev_loop.maybe_start_scheduled` mỗi lượt (2026-12-12 dev-loop
vẫn tự chạy 4 lần, kể cả trên phiếu đã đóng). Công tắc thật là `topics/logs/dev-loop/paused.yaml`,
đặt bằng `python -m healthvideo.workflows.dev_loop --root . --pause` (đã đặt 2026-12-12 17:17).
Bật lại: `--resume` rồi `--install-schedule`, sau khi bác sĩ đồng ý.

Chỉ đề xuất bật lại khi đủ hai điều kiện:
- Ít nhất một dự án đi từ hàng đợi tới `packaged` mà không phát sinh lỗi xưởng mới.
- Hộp thư lỗi đang trống.

Phải hỏi bác sĩ trước khi bật lại. Lệnh bật: `healthvideo dev-loop --install-schedule`.

### Việc còn treo

1. **agy treo khi kiểm hình.**
   - Đã gặp 3 lần trên PYH-001: 22:42 và 00:01 ngày 11/12, 08:57 ngày 12/12.
   - Mỗi lần đều hết 900 giây; log agy chỉ có 40 byte (`TimeoutExpired`), sau đó codex làm thay.
   - Mẫu để điều tra: `topics/logs/an-gao-…/20261212T014221757764-agy*`.
2. **Kiểm hình chạy lại sau khi hết ngân sách.**
   - Lúc 09:03 xưởng báo hết lượt kiểm hình 6/6 và giao storyboard_director sửa S25, S31, S35 và
     S41.
   - Đến 09:23 lại có một lượt kiểm hình mới (`20261212T022333590007-agy-prompt.md`).
   - Cần làm rõ lượt này lấy credit từ đâu và có hợp lệ hay không.
3. **Part S13–S15 còn subject cũ.**
   - `projects/an-gao-…/revisions/004/storyboard/parts/S13.yaml` (S14, S15 cũng vậy) vẫn ghi
     `muscle_tumor_amino_acid_balance`.
   - `storyboard.yaml` thì đã dùng `muscle_protein_turnover`.
   - Nếu xưởng ghép lại từ parts, hình cũ sẽ quay lại.
4. **Dọn worktree cũ** `E:\pyh-3d49` … `E:\pyh-3d66`. Trước `git worktree remove`, phải `rmdir`
   junction `node_modules`.

Kết quả xử lý ngày 2026-12-17:
1. Không phải treo: 14/229 lượt agy hết 900 s từ 10/12, dồn vào kiểm hình và Trạm 12. Prompt bắt mở mọi
   ứng viên (146 ảnh PYH-006) trong khi Python chỉ cần asset còn chờ cùng contact sheet. Sửa ở FX.28
   (6fbc7cf), không nâng trần. Theo dõi tái phát: dòng `Ảnh cần mở: N` ở đầu `*-agy-prompt.md`.
2. Hợp lệ: lúc 09:03:48 xưởng cấp grant `auto:visual:6566…:6` cho bộ 4 lỗi mới (S25/S31/S35/S41).
   Đây là grant tự động thứ 6, cũng là cuối cùng, của revision (`MAX_AUTO_ROUNDS_PER_REVISION`). Lượt
   09:23 dùng grant này. Chỉ có câu báo "hết lượt 6/6" là ghi ra trước khi cấp grant.
3. Đã chặn từ FX.19 (c98c8cd): sửa sau cổng thì chép ngược vào part; `assemble` từ chối ghép lại khi đã
   duyệt y khoa. Part S13–S15 của PYH-001 (packaged) chỉ còn là dữ liệu cũ, chỉ có tác dụng nếu mở lại
   cổng y khoa.
4. Danh sách dọn worktree chờ bác sĩ duyệt (2026-12-17).

### Bài học từ các lỗi ngày 2026-12-11/12

| Commit | Bài học |
| --- | --- |
| dad31c6, b873192 | Dừng an toàn khi kiểm hình đi đường nội dung và tiêu thụ báo cáo. |
| 9d14820, 388890f | Không kiểm hình khi còn dấu cần dựng lại, hoặc khi video cũ hơn storyboard. |
| 6b7ac36 | "không đổi claim" vẫn là yêu cầu sửa hình. |
| 0ec9dda | Bác sĩ xác nhận yêu cầu sửa trong chat thì gỡ chặn nội dung cũ. |
| efeef37 | `revise_production` chỉ đổi hình thì đồng bộ hash duyệt và hash shorts khi tiếp tục. |
| b205d99, 35189a4 | Kế hoạch shorts đã sửa là đầu vào mới, nên không lặp `shorts_plan`. |
| f7e023d | Báo cáo kiểm hình không có lượt giữ ngân sách thì cất vào lưu trữ, không làm hỏng `produce`. |
