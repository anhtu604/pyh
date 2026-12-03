# Nhật ký phương pháp và hạn chế công cụ

Ngày 25-11-2026, revision `001`; tìm có trọng tâm để trả lời brief, không tuyên bố tổng quan hệ thống hay sàng lọc độc lập hai người.

## Dữ liệu thực tế

- Ứng viên: `revisions/001/evidence/candidates.jsonl`, **61 định danh duy nhất** sau hợp nhất metadata Europe PMC; lưu metadata, abstract chỉ giữ trong `cache/fulltext/abstracts/` và cache API, không chép dài vào revision.
- Tiêu chí: `evidence/criteria.yaml`; câu hỏi PICO: `evidence/question.yaml`.
- Log truy vấn CLI thực tế: `evidence/search-log.yaml`.
- Đánh giá tư vấn CLI: `research/screening.csv`, sao chép sang `evidence/screening-advisory.csv` sau lượt cuối.
- Lựa chọn chuyên gia: `evidence/selections.yaml`, `screening-expert.csv`; nạp bằng `step evidence-ingest`; 6 nguồn gồm 5 nguồn phục vụ claim và 1 corrigendum chỉ metadata.
- Toàn văn: `research/fulltext-index.yaml` và bản sao trong evidence; ba toàn văn đọc phần liên quan, hai nguồn chỉ Abstract, một corrigendum chưa đọc nội dung.
- Sổ dữ liệu: records/claims/ledger; brief giải thích giới hạn từng nguồn và chỉ rõ phần đã đọc.

## Tìm kiếm và điều chỉnh

Lệnh đầu dùng đúng `step evidence-search` với sáu truy vấn tiếng Anh:

1. `cancer nutrition ESPEN practical guideline clinical nutrition 2021`
2. `cancer cachexia ESMO clinical practice guideline 2021`
3. `fasting diet cancer systematic review meta analysis randomized 2024 2025`
4. `macrobiotic diet brown rice cancer malnutrition`
5. `Physiology Fasting StatPearls`
6. `27664109`

CLI mặc định đã tự gọi cả PubMedClient và EuropePMCClient. PubMed bị chặn, không cung cấp nguồn được chọn. Đây là lỗi đường mặc định so với brief yêu cầu không gọi NCBI; đã giữ log, **không lặp đường đó và không sửa mã dùng chung**. Không dùng NCBI để lấy nội dung. Lượt tinh chỉnh chạy cùng CLI qua Python entrypoint, thay danh sách client trong bộ nhớ bằng duy nhất EuropePMCClient cho tiến trình đó, không đổi cấu hình hoặc source code xưởng. Sáu truy vấn tinh chỉnh:

1. `TITLE:(ESPEN practical guideline) OR EXT_ID:27664109`
2. `TITLE:(Cancer cachexia in adult patients) AND ESMO`
3. `TITLE:fasting AND TITLE:cancer AND (TITLE:systematic OR TITLE:meta-analysis) AND FIRST_PDATE:[2023-01-01 TO 2026-11-25]`
4. `TITLE:(The Macrobiotic Diet as Treatment for Cancer)`
5. `EXT_ID:30521298 OR EXT_ID:31082163`
6. `TITLE:(Management of Cancer Cachexia) AND ASCO`

Một số lượt timeout. Bổ sung metadata/abstract qua Europe PMC `resultType=core` bằng `retrieve-core.py`; giữ phản hồi đầy đủ trong `cache/fulltext/rice-research-metadata/`, không trong revision. Tra thêm định danh `36567081` vì có liên kết đính chính từ ESMO. Mọi nguồn đưa vào records được đối chiếu tiêu đề, DOI/PMID/PMCID nếu có, loại bài, ngày xuất bản và linked corrections; không dùng hàm client mặc định luôn trả clean làm bằng chứng kiểm rút bài. Không tìm thấy cờ retraction/expression of concern trong metadata đã đọc; vẫn báo corrigendum chưa có nội dung.

Web hỗ trợ tìm PDF ESPEN trên trang hội chuyên ngành. Kết quả tìm web có hiển thị metadata NCBI tự động; không mở hay dùng NCBI làm nguồn xác minh. Tải PDF trực tiếp từ URL chính thức đã quan sát:

`https://www.espen.org/files/ESPEN-Guidelines/ESPEN-practical-guideline-clinical-nutrition-in-cancer.pdf`

PDF giữ ở `cache/fulltext/RICE_ESPEN21.society.pdf`; provenance/SHA trong cache. `read-espen.py` trích từng trang để đối chiếu nội dung; không kiểm hình/layout hoặc coi đây là giấy phép dùng lại hình. Kiểu `origin: open_access` trong cache chỉ mô tả truy xuất công khai; trường license ghi rõ bản quyền ESPEN và không có giấy phép crop/tái sử dụng.

## Sàng lọc

Đã chạy lệnh `step evidence-screen --criteria .../criteria.yaml --input .../candidates.jsonl`. `HEALTHVIDEO_SCREEN_CMD` chưa cấu hình: các kết quả tư vấn đều `unsure` với lý do thực, không giả đã có hai reviewer. Không tạo model giả để làm xanh bảng. Chuyên gia tự chọn có lý do trong selections và screening-expert, nhãn rõ **single review**. Nguồn không chọn có thể ít trực tiếp hơn, trùng phạm vi hoặc chưa đọc được; không đồng nghĩa chất lượng thấp.

Đối chiếu đặc biệt: PMID `27664109` thực tế là **A Review of Daclatasvir Drug-Drug Interactions**, DOI `10.1007/s12325-016-0407-5`; không phù hợp chủ đề, loại. Tổng quan thực dưỡng 2002 (PMC6220645) chưa đọc được abstract/toàn văn nên không làm nguồn đỡ claim. Tổng quan cơ chế in vitro năm 2026 không dùng làm kết luận hiệu quả ở người.

## Đọc nguồn và dựng ledger

Đã chạy `step fulltext` sau records và trước ledger; lấy được ESMO OA. Sau một lượt thử lại có giới hạn, lấy được XML OA SR25A; ESPEN từ PDF công khai của hội. Không đăng nhập thư viện/ScienceDirect, không dùng khóa hoặc ghi nội dung .env.

Đã chạy `step fulltext-search` cho các từ/cụm `protein`, `inflammation`, `counselling`, `restrict`, `fasting`, `protein intake`, `dietary supply of amino acids`, `before the occurrence`, `attenuate weight loss`, `toxicity`, `1.038`, `625 participants`. Đã chạy cả cho GNG/SR25B, công cụ báo missing vì chỉ có abstract. Abstract được đọc trực tiếp từ cache cùng định danh; locator ghi **Abstract**, không giả toàn văn.

Mỗi claim có support ngắn và locator đã đọc. Tổng trích mỗi nguồn trong claims ≤25 từ, không lặp trích ở brief. `validate-research.py` kiểm model, quote khớp cache, tổng từ trích, claim cơ chế của từng lớp, UTF-8/YAML và sự tồn tại brief. `build-ledger` xác nhận trạng thái; không sửa state thủ công, không duyệt hai cổng, không viết kịch bản hoặc thay quality_profile.

Nguồn thiếu toàn văn, DOI và tên PDF inbox nằm cuối `expert-brief.md`; đủ chứng cứ để trả lời câu hỏi ở giới hạn hiện có, không dùng nguồn thiếu để bù chi tiết sâu chưa đọc.
