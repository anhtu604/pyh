import re
from collections.abc import Mapping
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from healthvideo.domain.evidence import EvidenceClaim
from healthvideo.domain.explainer import Explainer
from healthvideo.domain.outline import Outline
from healthvideo.domain.project_v2 import ProjectManifestV2
from healthvideo.domain.quality_standards import R5Contract
from healthvideo.domain.script import (
    MYTH_LABEL_PREFIX,
    Script,
    extract_myth_quote,
    has_myth_label,
)
from healthvideo.project_codes import is_myth_rebuttal_project
from healthvideo.storage.explainer import read_explainer
from healthvideo.storage.files import read_yaml

MAX_EVIDENCE_UPDATE_SHARE = 0.15
PB_MYTH_MAX_ESTIMATED_MS = 4000

_PB_HANDLE_RE = re.compile(r"@[A-Za-z0-9_.-]{2,}")
_PB_TITLE_PROPER_RE = re.compile(
    r"(?<!\w)(?i:kênh|trang|tài\s+khoản|nick|tiktoker|youtuber|bác\s+sĩ|lương\s+y|thầy|cô|chú|ông|bà)"
    r"\s+([A-ZÀ-Ỹ][^\W\d_]+(?:\s+[A-ZÀ-Ỹ][^\W\d_]+)*)",
    re.UNICODE,
)
_PB_TITLE_WORD_RE = re.compile(r"^[A-ZÀ-Ỹ][a-zà-ỹ]+$")
_PB_ALLOWED_PROPER_PHRASES = frozenset({
    "việt nam", "nhật bản", "hàn quốc", "trung quốc", "đông y", "tây y",
    "đông nam á", "châu âu", "châu á", "hoa kỳ", "thái lan", "đài loan",
    "hồng kông", "hà nội", "sài gòn", "nam bộ", "bắc bộ", "trung bộ",
    "tây nguyên", "tây bắc", "đông bắc",
})


class QAIssue(BaseModel):
    code: str
    line_id: str
    message: str
    severity: Literal["error", "warning"] = "error"
    r5_block: str | None = Field(default=None, exclude=True)


_NUM = r"\d+(?:[.,]\d+)*"
_NUM_EXPR = rf"{_NUM}(?:\s*(?:[-–—/]|đến|tới)\s*{_NUM})?"

# Medical dose, lab concentration, blood-pressure, and pill-count units (BLOCK when unlinked).
# Longest / compound units come first so `mg/dL`, `mmol/L`, or `U/L` match as one span.
# Bare `g` is intentionally omitted to avoid false-blocking Vietnamese clock shorthand (`8g sáng`);
# Vietnamese TTS scripts spell out `gam`, `miligam`, `microgam`, `mililit`.
_DOSE_UNITS = (
    r"mg/dL|mg/L|mg/kg|mg/ngày|mcg/kg|mcg/ngày|"
    r"[µμ]g/dL|[µμ]g/L|[µμ]g/kg|"
    r"g/dL|g/L|mmol/L|[µμ]mol/L|mEq/L|"
    r"mIU/L|mIU/mL|IU/L|IU/mL|IU/ngày|U/L|"
    r"mL/kg|ml/kg|mmHg|"
    r"miligam|microgam|mililit|gam|"
    r"mg|mcg|[µμ]g|mL|ml|IU|UI|"
    r"đơn\s+vị|"
    r"viên(?!\s+(?:sỏi|đá|gạch|kẹo))"
)

_DOSE_RE = re.compile(
    rf"(?<!\w){_NUM_EXPR}\s*(?:{_DOSE_UNITS})(?![^\W\d_])",
    re.IGNORECASE,
)

# Non-statistical natural expressions masked before checking `number_without_claim`:
# - Spelled-out words (`một`, `hai bước`, `mỗi ngày`) contain no Arabic digits and are never matched.
# - Citation brackets (`[1]`, `[1, 2]`), clock times (`22:00`, `7h30`, `8 giờ sáng`),
#   hyphenated medical names (`omega-3`, `COVID-19`), ordinals/classifications (`thứ 2`, `týp 2`, `bước 1`),
#   and natural structural counts (`3 bước`, `2 cách`, `1 lượt like`) are masked to prevent false positives.
_IGNORED_NUMBER_RE = re.compile(
    r"\[\d+(?:\s*,\s*\d+)*\]"
    r"|(?<!\w)\d{1,2}:\d{2}(?!\w)"
    r"|(?<!\w)\d{1,2}\s*(?:h\d{0,2}|giờ(?:\s+(?:sáng|trưa|chiều|tối|đêm))?)(?![^\W\d_])"
    r"|\b(?:omega|covid|type|týp|tuýp)\s*[-–]?\s*\d+(?![^\W\d_])"
    r"|\b(?:thứ|số|bước|phần|mục|chương|độ|giai\s+đoạn|loại)\s+\d+(?![^\W\d_])"
    r"|(?<!\w)\d+(?:\s*(?:[-–—]|đến|tới)\s*\d+)?\s+"
    r"(?:bước|điều|điểm|cách|ý|phần(?!\s+trăm)|mục|loại|lý\s+do|dấu\s+hiệu|sai\s+lầm|câu\s+hỏi|ví\s+dụ|lượt|video|tập|chương)(?![^\W\d_])",
    re.IGNORECASE,
)

# Meaningful statistical / numeric expressions (WARN when unlinked):
# - Percentages: `20%`, `40–60%`, `20 phần trăm`, `40 đến 60 phần trăm`
# - Years: `19xx` / `20xx`
# - Multipliers: `2 lần`, `6 lần`, `3,5 lần`
# - Ratios: `1/3`, `1:10`, `3 trong 10`, `1 trên 5`
# - Quantified study/clinical/duration counts: `6 ngày`, `2 tuần`, `3 tháng`, `100 người`, `2 lít`, `38 độ`, ...
# - Decimal numerals (`1,5`, `2.5`) or multi-digit numerals (`>= 10`) not already masked
# Bare single-digit indices (`1`..`9` without unit/ratio/decimal, e.g. `TERM 1`, `nhóm 2`) are ignored.
_STAT_UNITS = (
    r"người|bệnh\s+nhân|ca|trường\s+hợp|"
    r"ngày|tuần|tháng|năm|phút|tiếng|"
    r"lít|kg|cm|mm|độ|°C|kcal|calo"
)
_MEANINGFUL_NUMBER_RE = re.compile(
    rf"(?<!\w){_NUM_EXPR}\s*(?:%|phần\s+trăm)(?![^\W\d_])"
    rf"|(?<!\w)(?:19|20)\d{{2}}(?!\d)"
    rf"|(?<!\w){_NUM_EXPR}\s+lần(?![^\W\d_])"
    rf"|(?<!\w){_NUM}\s*(?:/|:|trong|trên)\s*{_NUM}(?!\w)"
    rf"|(?<!\w){_NUM_EXPR}\s+(?:{_STAT_UNITS})(?![^\W\d_])"
    rf"|(?<!\w)\d+[.,]\d+(?!\w)"
    rf"|(?<!\w)\d{{2,}}(?!\w)",
    re.IGNORECASE,
)


def _check_unclaimed_numbers(line_id: str, text: str) -> list[QAIssue]:
    """Flag unlinked spoken lines that state medical doses (error/BLOCK) or meaningful numbers (warning/WARN).

    Rules:
    - `dose_without_claim` (severity="error"): Arabic number/range paired with a dose, lab,
      blood-pressure, or pill unit (`mg`, `mcg`, `µg`, `ml`, `IU`, `đơn vị`, `viên`, `g/dL`,
      `mmol/L`, `mmHg`, `U/L`, `miligam`, `gam`, etc.).
    - `number_without_claim` (severity="warning"): percentages (`%`, `phần trăm`), years
      (`19xx`/`20xx`), multipliers (`x lần`), ratios (`1/3`, `3 trong 10`), quantified
      clinical/duration/population counts (`6 ngày`, `2 lít`, `100 người`), or unmasked
      decimal/multi-digit numerals after removing matched dose spans.

    False-positive avoidance:
    - Natural Vietnamese prose without digits (`một`, `hai bước`, `mỗi ngày`) is never matched.
    - Bare single-digit labels/indices (`TERM 1`, `nhóm 2`) without units/ratios are ignored.
    - Alphanumeric compound names (`B12`, `D3`, `omega-3`, `COVID-19`), clock times
      (`7 giờ sáng`, `8h30`, `22:00`), ordinals/types (`thứ 2`, `týp 2`, `bước 1`),
      citation brackets (`[1]`), and structural counts (`3 bước`, `1 lượt like`) are ignored.
    """
    issues: list[QAIssue] = []
    dose_matches = list(_DOSE_RE.finditer(text))
    if dose_matches:
        unique_doses = list(dict.fromkeys(m.group(0).strip() for m in dose_matches))
        issues.append(
            QAIssue(
                code="dose_without_claim",
                line_id=line_id,
                message=f"liều/chỉ số không có claim_id: {', '.join(unique_doses)}",
                severity="error",
            )
        )
    # Mask matched dose spans and natural non-statistical expressions before scanning for numbers.
    masked = _DOSE_RE.sub(lambda m: " " * len(m.group(0)), text)
    masked = _IGNORED_NUMBER_RE.sub(lambda m: " " * len(m.group(0)), masked)
    number_matches = list(_MEANINGFUL_NUMBER_RE.finditer(masked))
    if number_matches:
        unique_numbers = list(dict.fromkeys(m.group(0).strip() for m in number_matches))
        issues.append(
            QAIssue(
                code="number_without_claim",
                line_id=line_id,
                message=f"số liệu không có claim_id: {', '.join(unique_numbers)}",
                severity="warning",
            )
        )
    return issues


def _find_pb_named_entity(text: str) -> str | None:
    """Detect obvious real-person or channel names in a PB myth_quote line."""
    handle = _PB_HANDLE_RE.search(text)
    if handle is not None:
        return handle.group(0)
    titled = _PB_TITLE_PROPER_RE.search(text)
    if titled is not None:
        candidate = titled.group(1).strip()
        if candidate.casefold() not in _PB_ALLOWED_PROPER_PHRASES:
            return titled.group(0).strip()
    quote = extract_myth_quote(text) or text
    for raw_sentence in re.split(r"[.?!…]+", quote):
        tokens = [
            tok.strip("“”\"'(),;:!?…")
            for tok in raw_sentence.split()
            if tok.strip("“”\"'(),;:!?…")
        ]
        run: list[str] = []
        for token in tokens[1:]:
            if _PB_TITLE_WORD_RE.fullmatch(token):
                run.append(token)
            else:
                if len(run) >= 2:
                    phrase = " ".join(run)
                    if phrase.casefold() not in _PB_ALLOWED_PROPER_PHRASES:
                        return phrase
                run = []
        if len(run) >= 2:
            phrase = " ".join(run)
            if phrase.casefold() not in _PB_ALLOWED_PROPER_PHRASES:
                return phrase
    return None


def review_pb_script(
    script: Script,
    *,
    project_dir: Path | None = None,
    estimated_ms: Mapping[str, int] | None = None,
) -> list[QAIssue]:
    """Validate PB myth-rebuttal opening line rules before the medical gate."""
    from healthvideo.domain.long_form import long_form_lines
    from healthvideo.render.timing import estimate_line_ms

    issues: list[QAIssue] = []
    long_lines = long_form_lines(script)
    myth_lines = [line for line in script.lines if line.purpose == "myth_quote"]
    if not myth_lines:
        issues.append(
            QAIssue(
                code="pb_missing_myth_quote",
                line_id=long_lines[0].id if long_lines else "",
                message=(
                    "Dự án series PB bắt buộc có đúng 1 dòng mở đầu dùng purpose: myth_quote "
                    f"(dạng '{MYTH_LABEL_PREFIX} “...”') ở vị trí đầu tiên của bản dài."
                ),
            )
        )
        return issues
    if len(myth_lines) > 1:
        issues.append(
            QAIssue(
                code="pb_multiple_myth_quotes",
                line_id=myth_lines[1].id,
                message=(
                    f"Dự án series PB chỉ được có đúng 1 dòng purpose: myth_quote "
                    f"(đang có {len(myth_lines)} dòng: {', '.join(line.id for line in myth_lines)})."
                ),
            )
        )
    myth_line = myth_lines[0]
    if not long_lines or long_lines[0].id != myth_line.id:
        first_id = long_lines[0].id if long_lines else "(trống)"
        issues.append(
            QAIssue(
                code="pb_myth_quote_not_first",
                line_id=myth_line.id,
                message=(
                    f"Dòng myth_quote ({myth_line.id}) phải là dòng đầu tiên của bản dài "
                    f"(hiện dòng đầu là {first_id})."
                ),
            )
        )
    if not has_myth_label(myth_line.text):
        issues.append(
            QAIssue(
                code="pb_myth_quote_missing_label",
                line_id=myth_line.id,
                message=(
                    f"Dòng myth_quote ({myth_line.id}) phải mở bằng nhãn mẹo sai "
                    f"'{MYTH_LABEL_PREFIX}' trước câu trích trong ngoặc kép (ví dụ: {MYTH_LABEL_PREFIX} “...”)."
                ),
            )
        )
    quote = extract_myth_quote(myth_line.text)
    if quote is None:
        issues.append(
            QAIssue(
                code="pb_myth_quote_missing_quotes",
                line_id=myth_line.id,
                message=(
                    f"Dòng myth_quote ({myth_line.id}) phải đặt nguyên câu mẹo sai trong ngoặc kép “…” "
                    f"sau nhãn '{MYTH_LABEL_PREFIX}'."
                ),
            )
        )
    if estimated_ms is not None and myth_line.id in estimated_ms:
        est_ms = int(estimated_ms[myth_line.id])
    else:
        single = Script(
            title=script.title,
            format_profile=script.format_profile,
            language=script.language,
            lines=[myth_line],
        )
        est_ms = estimate_line_ms(single, project_dir)[myth_line.id]
    if est_ms > PB_MYTH_MAX_ESTIMATED_MS:
        issues.append(
            QAIssue(
                code="pb_myth_quote_too_long",
                line_id=myth_line.id,
                message=(
                    f"Dòng myth_quote ({myth_line.id}) ước lượng dài {est_ms / 1000:.2f} giây "
                    f"(> {PB_MYTH_MAX_ESTIMATED_MS / 1000:.1f} giây); rút ngắn câu mẹo sai để cả cảnh "
                    "mở đầu kể cả dấu SAI nằm gọn trong 3–5 giây."
                ),
            )
        )
    if len(long_lines) < 2 or long_lines[1].purpose != "content":
        next_desc = (
            f"{long_lines[1].id} (purpose={long_lines[1].purpose})"
            if len(long_lines) >= 2
            else "không có dòng kế tiếp"
        )
        issues.append(
            QAIssue(
                code="pb_myth_quote_next_not_content",
                line_id=long_lines[1].id if len(long_lines) >= 2 else myth_line.id,
                message=(
                    f"Ngay sau dòng myth_quote ({myth_line.id}) phải là dòng phản biện có purpose: content "
                    f"(hiện là {next_desc})."
                ),
            )
        )
    named = _find_pb_named_entity(myth_line.text)
    if named is not None:
        issues.append(
            QAIssue(
                code="pb_myth_quote_named_entity",
                line_id=myth_line.id,
                message=(
                    f"Dòng myth_quote ({myth_line.id}) có dấu hiệu nêu tên người thật hoặc tên kênh khác "
                    f"('{named}'); bỏ tên riêng/tài khoản, chỉ trích câu mẹo dân gian chung."
                ),
            )
        )
    return issues


def review_script(
    script: Script,
    claims: list[EvidenceClaim],
    forbidden_phrases: list[str],
    *,
    explainer: Explainer | None = None,
    is_pb: bool = False,
    project_dir: Path | None = None,
    estimated_ms: Mapping[str, int] | None = None,
) -> list[QAIssue]:
    known = {claim.id for claim in claims}
    issues: list[QAIssue] = []
    for line in script.lines:
        lowered = line.text.casefold()
        for phrase in forbidden_phrases:
            if phrase.casefold() in lowered:
                issues.append(
                    QAIssue(
                        code="forbidden_phrase", line_id=line.id, message=phrase
                    )
                )
        if line.claim_id and line.claim_id not in known:
            issues.append(
                QAIssue(code="unknown_claim", line_id=line.id, message=line.claim_id)
            )
        if line.claim_id is None and line.purpose != "myth_quote":
            issues.extend(_check_unclaimed_numbers(line.id, line.text))
        spoken_sentences = re.split(r"[.?!…]+", line.text)
        if any(
            len(sentence.split()) > 32
            for sentence in spoken_sentences
            if sentence.split()
        ):
            issues.append(
                QAIssue(
                    code="long_spoken_sentence",
                    line_id=line.id,
                    message="over 32 words",
                )
            )
    if script.format_profile == "explain_first_v1":
        issues.extend(_review_explain_first(script, explainer))
    if is_pb:
        issues.extend(
            review_pb_script(script, project_dir=project_dir, estimated_ms=estimated_ms)
        )
    return issues


# Spec §3; percentages of words on marked lines estimate duration, not actual timing.
_BEAT_RANGES = {1: (5, 10), 2: (10, 15), 3: (15, 20), 4: (20, 25),
                5: (10, 15), 6: (15, 20), 7: (5, 10)}


def _review_explain_first(script: Script, explainer: Explainer | None) -> list[QAIssue]:
    from healthvideo.domain.long_form import long_form_script

    script = long_form_script(script)
    issues: list[QAIssue] = []
    if explainer is None:
        issues.append(QAIssue(
            code="missing_explainer", line_id="", message="explain_first_v1 requires explainer.yaml",
        ))
    layers = {layer.id: layer for layer in explainer.layers} if explainer else {}
    introduced: set[str] = set()
    previous: int | None = None
    words = dict.fromkeys(_BEAT_RANGES, 0)
    first_line: dict[int, str] = {}
    for line in script.lines:
        beat = line.arc_beat
        if beat is not None:
            if previous is not None and beat < previous and (previous, beat) != (6, 2):
                issues.append(QAIssue(
                    code="arc_beat_order", line_id=line.id,
                    message=f"beat {previous} -> {beat}: only 6 -> 2 may restart a chapter",
                ))
            previous = beat
            words[beat] += len(line.text.split())
            first_line.setdefault(beat, line.id)
        if line.explainer_layer_id is not None and line.explainer_layer_id not in layers:
            issues.append(QAIssue(
                code="unknown_explainer_layer", line_id=line.id,
                message=line.explainer_layer_id,
            ))
        lowered = line.text.casefold()
        for layer in layers.values():
            if layer.id not in introduced:
                for term in layer.terms_introduced:
                    if term.casefold() in lowered:
                        issues.append(QAIssue(
                            code="term_before_introduction", line_id=line.id,
                            message=f"{term}: layer {layer.id} must appear on an earlier line",
                        ))
        # The introducing line must precede dialogue that uses its terms.
        if line.explainer_layer_id in layers:
            introduced.add(line.explainer_layer_id)
    total = sum(words.values())
    for beat, count in words.items():
        low, high = _BEAT_RANGES[beat]
        if count and not low * total <= 100 * count <= high * total:
            issues.append(QAIssue(
                code="arc_beat_ratio", line_id=first_line[beat], severity="warning",
                message=f"beat {beat}: {100 * count / total:.1f}% of marked words; expected {low}–{high}%",
            ))
    return issues


_UPDATE_OUTLINE_RE = re.compile(
    r"(?:cập\s+nhật|tổng\s+quan|y\s+văn|nghiên\s+cứu\s+đến\s+đâu|dành\s+cho\s+các\s+bạn\s+trong\s+ngành)",
    re.IGNORECASE,
)
_UPDATE_LINE_RE = re.compile(
    r"(?:ngày\s+tìm|phần\s+cập\s+nhật|dành\s+cho\s+các\s+bạn\s+trong\s+ngành|"
    r"tổng\s+quan|phân\s+tích\s+gộp|nghiên\s+cứu\s+ngẫu\s+nhiên|cỡ\s+mẫu|"
    r"dải\s+sai\s+số|làm\s+mù|trùng\s+nghiên\s+cứu|nghiên\s+cứu\s+gốc|độc\s+tính\s+hóa\s+trị)",
    re.IGNORECASE,
)
_PREMATURE_NEGATION_RE = re.compile(
    r"\b(?:chưa\s+có\s+cơ\s+sở|không\s+có\s+cơ\s+sở|chưa\s+có\s+bằng\s+chứng|"
    r"không\s+có\s+bằng\s+chứng|chưa\s+chứng\s+minh|không\s+chứng\s+minh|"
    r"không\s+chữa\s+được|không\s+thể\s+chữa|không\s+thay\s+điều\s+trị|"
    r"(?:chưa|không)[^.?!]{0,40}\bthay\s+điều\s+trị)\b",
    re.IGNORECASE,
)
_HOOK_TRANSITION_RE = re.compile(
    r"(?:dựa\s+vào\s+đâu|gỡ\s+ba\s+chuyện|ba\s+câu|trả\s+lời\s+được|muốn\s+vậy|bắt\s+đầu\s+từ)",
    re.IGNORECASE,
)
_BOFU_CHAPTER_RE = re.compile(
    r"(?:hỏi\s+gì|đi\s+khám|chuẩn\s+bị|hành\s+động|bofu|bữa\s+tới|hồ\s+sơ)",
    re.IGNORECASE,
)
_BOFU_ACTION_RE = re.compile(
    r"(?:hỏi\s+bác\s+sĩ|hỏi\s+thẳng|chuẩn\s+bị|mang\s+theo|ghi\s+lại|trao\s+đổi|"
    r"báo\s+đội\s+chăm\s+sóc|không\s+tự\s+bỏ|không\s+tự\s+ý|túi\s+hồ\s+sơ|kiểm\s+tra|"
    r"hỏi\s+nhu\s+cầu|kể\s+bữa)",
    re.IGNORECASE,
)
_BOFU_RED_FLAG_RE = re.compile(
    r"(?:báo\s+động|cấp\s+cứu|đi\s+khám\s+ngay|khám\s+ngay|vào\s+viện|nhập\s+viện|"
    r"dấu\s+hiệu\s+nguy\s+hiểm|dấu\s+hiệu\s+cảnh\s+báo|vàng\s+da|vàng\s+mắt|lơ\s+mơ|"
    r"chảy\s+máu|khó\s+thở|đau\s+ngực|nôn\s+nhiều|nôn\s+ói|sốt\s+cao|mất\s+nước|"
    r"ngất|kiệt\s+sức|sụt\s+cân\s+nhanh)",
    re.IGNORECASE,
)
_RECAP_CHAPTER_RE = re.compile(r"(?:tổng\s+kết|recap|ba\s+câu\s+trả\s+lời)", re.IGNORECASE)
_CHAPTER_LINE_RANGE_RE = re.compile(r"\bN(\d{2})\s*[-–—]\s*N(\d{2})\b")
_CHAPTER_Q_SERVED_RE = re.compile(
    r"(?:phục\s+vụ|trả|quay\s+lại|nối|trả\s+lời)\s+(Q\d+)",
    re.IGNORECASE,
)


def review_script_structure(
    script: Script,
    *,
    outline: Outline | None = None,
    r5_contract: R5Contract | None = None,
    estimated_ms: Mapping[str, int] | None = None,
) -> list[QAIssue]:
    """Deterministically audit TOFU/MOFU/BOFU narrative structure before the medical gate."""
    from healthvideo.domain.long_form import long_form_lines

    long_lines = long_form_lines(script)
    content_lines = [line for line in long_lines if line.purpose != "outro"]
    if not content_lines:
        return []

    issues: list[QAIssue] = []
    weights = {
        line.id: (
            int(estimated_ms[line.id])
            if estimated_ms and line.id in estimated_ms and estimated_ms[line.id] > 0
            else max(1, len(line.text.split()))
        )
        for line in content_lines
    }
    total_weight = sum(weights.values())
    total_words = sum(len(line.text.split()) for line in content_lines)

    # 1. Negating conclusion before the curiosity/roadmap hook completes.
    # PB series intentionally opens with a myth_quote followed immediately by rebuttal.
    first_line = content_lines[0]
    second_line = content_lines[1] if len(content_lines) > 1 else None
    has_hook_after = first_line.purpose != "myth_quote" and (
        bool(_HOOK_TRANSITION_RE.search(first_line.text))
        or (second_line is not None and "?" in second_line.text)
    )
    if has_hook_after:
        neg_match = _PREMATURE_NEGATION_RE.search(first_line.text)
        hook_match = _HOOK_TRANSITION_RE.search(first_line.text)
        if neg_match and (hook_match is None or neg_match.start() < hook_match.start()):
            issues.append(
                QAIssue(
                    code="premature_negation_before_hook",
                    line_id=first_line.id,
                    severity="error",
                    message=(
                        f"Dòng mở đầu {first_line.id} kết luận phủ định sớm ('{neg_match.group(0)}') "
                        "trước khi hoàn tất câu móc/câu hỏi dẫn chuyện; giữ cảnh báo ngắn nếu cần nhưng đẩy "
                        "kết luận bác bỏ xuống sau khi gợi mở câu hỏi như PYH-003 C1-L01"
                    ),
                )
            )

    # 2. Opening question (Q1) must be answered in one contiguous stretch before moving on.
    if r5_contract is not None and r5_contract.questions:
        q1_id = r5_contract.questions[0].id
        single_q_blocks = [b for b in r5_contract.blocks if len(b.question_ids) == 1]
        saw_q1 = False
        left_q1 = False
        first_block_id = ""
        for block in single_q_blocks:
            serves_q1 = block.question_ids[0] == q1_id
            if serves_q1 and not saw_q1:
                saw_q1 = True
                first_block_id = block.id
            elif not serves_q1 and saw_q1:
                left_q1 = True
            elif serves_q1 and left_q1:
                issues.append(
                    QAIssue(
                        code="split_opening_question",
                        line_id=block.line_ids[0],
                        severity="error",
                        message=(
                            f"Câu hỏi mở đầu {q1_id} bị xé đôi giữa khối {first_block_id} và khối {block.id}; "
                            f"trả lời liền một mạch {q1_id} trước khi sang câu hỏi tiếp theo"
                        ),
                    )
                )
                break
    elif outline is not None and outline.chapters:
        chapters = list(outline.chapters)
        if chapters and _RECAP_CHAPTER_RE.search(f"{chapters[-1].title} {chapters[-1].goal}"):
            chapters = chapters[:-1]
        saw_q1_ch = False
        left_q1_ch = False
        first_ch_id = ""
        for ch in chapters:
            served = [m.upper() for m in _CHAPTER_Q_SERVED_RE.findall(ch.goal)]
            if not served or len(set(served)) >= 2:
                continue
            serves_q1 = served[0] == "Q1"
            if serves_q1 and not saw_q1_ch:
                saw_q1_ch = True
                first_ch_id = ch.id
            elif not serves_q1 and saw_q1_ch:
                left_q1_ch = True
            elif serves_q1 and left_q1_ch:
                issues.append(
                    QAIssue(
                        code="split_opening_question",
                        line_id="",
                        severity="error",
                        message=(
                            f"Mạch câu hỏi mở đầu Q1 bị xé đôi giữa {first_ch_id} và {ch.id} trong outline; "
                            "gộp phần giải đáp Q1 liền một mạch như PYH-003"
                        ),
                    )
                )
                break

    # 3 & 4 apply to full-length scripts (avoid false positives on short <10-line synthetic test fixtures).
    if len(content_lines) >= 10 and total_words >= 400 and total_weight > 0:
        reported_update = False
        if r5_contract is not None:
            for block in r5_contract.blocks:
                if not block.professional_update:
                    continue
                share = sum(weights.get(lid, 0) for lid in block.line_ids) / total_weight
                if share > MAX_EVIDENCE_UPDATE_SHARE:
                    reported_update = True
                    issues.append(
                        QAIssue(
                            code="evidence_update_share_exceeded",
                            line_id=block.line_ids[0],
                            severity="error",
                            r5_block=block.id,
                            message=(
                                f"Khối cập nhật bằng chứng {block.id} chiếm {share:.1%} thời lượng "
                                f"(vượt ngưỡng {MAX_EVIDENCE_UPDATE_SHARE:.0%}, chuẩn PYH-003 khoảng 5–8%); "
                                "thu gọn thành đoạn rào rõ 'dành cho các bạn trong ngành'"
                            ),
                        )
                    )
        if not reported_update and outline is not None and outline.chapters:
            total_target = sum(ch.target_seconds for ch in outline.chapters)
            for ch in outline.chapters:
                if not _UPDATE_OUTLINE_RE.search(f"{ch.title} {ch.goal}"):
                    continue
                share = ch.target_seconds / total_target if total_target > 0 else 0.0
                rng = _CHAPTER_LINE_RANGE_RE.search(ch.goal)
                if rng:
                    lo, hi = int(rng.group(1)), int(rng.group(2))
                    span_ids = {f"N{idx:02d}" for idx in range(lo, hi + 1)}
                    word_share = sum(weights.get(lid, 0) for lid in span_ids if lid in weights) / total_weight
                    share = max(share, word_share)
                if share > MAX_EVIDENCE_UPDATE_SHARE:
                    reported_update = True
                    issues.append(
                        QAIssue(
                            code="evidence_update_share_exceeded",
                            line_id="",
                            severity="error",
                            message=(
                                f"Chương tổng quan/cập nhật {ch.id} chiếm {share:.1%} "
                                f"(vượt ngưỡng {MAX_EVIDENCE_UPDATE_SHARE:.0%}, chuẩn PYH-003 khoảng 5–8%); "
                                "rút gọn và tách rõ câu rào cho người trong ngành"
                            ),
                        )
                    )
        if not reported_update:
            best_run: list[str] = []
            current_run: list[str] = []
            for line in content_lines:
                if _UPDATE_LINE_RE.search(line.text):
                    current_run.append(line.id)
                    if sum(weights[i] for i in current_run) > sum(weights[i] for i in best_run):
                        best_run = list(current_run)
                else:
                    current_run = []
            run_share = sum(weights[i] for i in best_run) / total_weight if best_run else 0.0
            if len(best_run) >= 3 and run_share > MAX_EVIDENCE_UPDATE_SHARE:
                issues.append(
                    QAIssue(
                        code="evidence_update_share_exceeded",
                        line_id=best_run[0],
                        severity="error",
                        message=(
                            f"Đoạn tổng quan bằng chứng {best_run[0]}–{best_run[-1]} chiếm {run_share:.1%} "
                            f"(vượt ngưỡng {MAX_EVIDENCE_UPDATE_SHARE:.0%}, chuẩn PYH-003 khoảng 5–8%); "
                            "nén phần mô tả tổng quan và rào rõ cho người trong ngành"
                        ),
                    )
                )

        # 4. BOFU must include concrete patient actions AND red-flag signs for prompt/urgent care.
        has_bofu = (
            outline is not None
            and any(_BOFU_CHAPTER_RE.search(f"{ch.title} {ch.goal}") for ch in outline.chapters)
        ) or len(content_lines) >= 15
        if has_bofu:
            tail_start = max(0, int(len(content_lines) * 0.6))
            bofu_lines = content_lines[tail_start:]
            bofu_text = " ".join(line.text for line in bofu_lines)
            bofu_anchor_id = bofu_lines[0].id
            if not _BOFU_ACTION_RE.search(bofu_text):
                issues.append(
                    QAIssue(
                        code="bofu_missing_action",
                        line_id=bofu_anchor_id,
                        severity="error",
                        message=(
                            "Phần BOFU cuối bài thiếu hành động cụ thể cho người bệnh "
                            "(chuẩn bị ghi chép/hồ sơ, câu hỏi cụ thể mang đi khám bác sĩ)"
                        ),
                    )
                )
            if not _BOFU_RED_FLAG_RE.search(bofu_text):
                issues.append(
                    QAIssue(
                        code="bofu_missing_red_flags",
                        line_id=bofu_anchor_id,
                        severity="warning",
                        message=(
                            "Phần BOFU chưa nêu dấu hiệu báo động đỏ cần đi khám sớm/cấp cứu "
                            "(cảnh báo — chờ bác sĩ quyết có bắt buộc không; "
                            "tham chiếu PYH-003 C4-L07: vàng mắt/vàng da, lơ mơ, nôn nhiều, sụt cân nhanh, kiệt sức)"
                        ),
                    )
                )

    return issues


def lint_project_script(project_dir: Path) -> list[QAIssue]:
    """Read the active script and its references without mutating project artifacts."""
    data = read_yaml(project_dir / "project.yaml")
    project = ProjectManifestV2.model_validate(data)
    revision = project_dir / "revisions" / project.active_revision
    script = Script.model_validate(read_yaml(revision / "script" / "script.yaml"))
    ledger = read_yaml(revision / "evidence" / "ledger.yaml")
    claims = [EvidenceClaim.model_validate(item) for item in ledger.get("claims", [])]
    explainer = None
    if script.format_profile == "explain_first_v1":
        path = revision / "explainer" / "explainer.yaml"
        if path.is_file():
            explainer = read_explainer(revision)
    issues = review_script(
        script,
        claims,
        [],
        explainer=explainer,
        is_pb=is_myth_rebuttal_project(project_dir),
        project_dir=project_dir,
    )
    outline_path = revision / "script" / "outline.yaml"
    outline = Outline.model_validate(read_yaml(outline_path)) if outline_path.is_file() else None
    r5_contract = None
    sb_path = revision / "storyboard" / "storyboard.yaml"
    if sb_path.is_file():
        raw_sb = read_yaml(sb_path)
        if isinstance(raw_sb, dict) and raw_sb.get("r5_contract"):
            r5_contract = R5Contract.model_validate(raw_sb["r5_contract"])
    issues.extend(review_script_structure(script, outline=outline, r5_contract=r5_contract))
    return issues
