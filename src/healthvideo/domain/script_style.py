"""Rule-based Vietnamese voice and style linter for explain-first scripts."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from healthvideo.domain.script import Script, ScriptLine

StyleSeverity = Literal["block", "warn"]

_META_VISUAL_PHRASES: tuple[str, ...] = (
    "trên màn hình",
    "màn hình không",
    "ô vuông",
    "ô dịch",
    "ô tế bào",
    "ô phóng đại",
    "ô yên lặng",
    "hai ô đối chiếu",
    "hình mô phỏng",
    "mô phỏng giúp",
    "các chấm",
    "chấm nhỏ",
    "chấm vàng",
    "đếm chấm",
    "ký hiệu cho",
    "chỉ là ký hiệu",
    "các ký hiệu",
    "tượng trưng cho",
    "màu xanh là",
    "hình đang cho thấy",
    "cảnh đang yên",
    "cảnh tiếp theo",
    "cảnh tua",
    "hình tua nhanh",
    "hình này không mô tả",
    "trên hình không",
)

_PRESENTER_CLICHE_PHRASES: tuple[str, ...] = (
    "video này bắt đầu",
    "ta sẽ xem",
    "chúng ta sẽ xem",
    "hãy cùng",
    "cùng khám phá",
    "hành trình",
    "điều cần giữ lại",
    "câu ngắn để nhớ",
)

_CAVEAT_LIMIT_PHRASES: tuple[str, ...] = (
    "thí nghiệm tế bào và động vật",
    "thí nghiệm ngoài cơ thể",
)

_CAVEAT_SENTENCE_MARKERS: tuple[str, ...] = (
    "giới hạn",
    "thí nghiệm",
    "ngoài cơ thể",
    "động vật",
    "không phải",
    "chưa phải",
    "không thay",
    "không dùng",
    "không suy",
    "không đo",
    "không cho biết",
    "không dự báo",
    "không khẳng định",
    "chỉ là",
    "chỉ giúp",
    "phạm vi",
    "cần phân biệt",
    "cần được phân biệt",
    "bằng chứng",
    "nghiên cứu",
    "trong ống nghiệm",
)

_MEDICAL_DISCLAIMER_MARKERS: tuple[str, ...] = (
    "không thay được buổi khám",
    "không thay thế buổi khám",
    "không dùng thay cho chẩn đoán",
    "không thay cho chẩn đoán",
    "tự chọn hay đổi thuốc",
    "tự chọn và đổi thuốc",
    "tự ý dùng hay đổi thuốc",
)

# Signs of AI writing (Wikipedia: Signs of AI writing), adapted to Vietnamese narration.
# See prompts/ai_writing_signs.vi.md; rule names start with ai_ so prompts can cite them.
_AI_CHATBOT_PHRASES: tuple[str, ...] = (
    "câu hỏi hay",
    "tất nhiên rồi",
    "chắc chắn rồi",
    "hy vọng giúp ích",
    "hy vọng thông tin",
    "tóm lại",
    "tổng kết lại",
    "kết luận lại",
    "tính đến thời điểm",
    "mô hình ngôn ngữ",
)

_AI_PUFFERY_PHRASES: tuple[str, ...] = (
    "vai trò then chốt",
    "vai trò quan trọng",
    "vai trò cốt lõi",
    "đóng vai trò là",
    "đóng vai trò như",
    "được xem là",
    "là minh chứng",
    "là lời nhắc",
    "tầm quan trọng",
    "đặt nền móng",
    "dấu ấn",
    "bước ngoặt",
    "điều này quan trọng vì",
    "qua đó cho thấy",
    "từ đó nhấn mạnh",
    "làm nổi bật",
    "góp phần",
    "chuyên gia cho rằng",
    "nhiều nghiên cứu cho thấy",
    "giới khoa học",
    "theo một số nguồn",
    "còn nhiều thách thức",
    "hứa hẹn",
    "cần lưu ý rằng",
    "điều quan trọng là",
    "thông tin còn hạn chế",
    "ghi nhận rộng rãi",
    "tài liệu cho thấy",
    "theo tài liệu",
    "bộ tài liệu",
    "không nên nhầm với",
    "không đồng nghĩa với",
)

_AI_VOCAB_WORDS: tuple[str, ...] = (
    "khám phá",
    "bức tranh toàn cảnh",
    "lăng kính",
    "chìa khóa",
    "bí mật",
    "đáng kinh ngạc",
    "vô cùng",
    "không thể phủ nhận",
    "thực sự",
    "quả thực",
    "sâu sắc",
    "toàn diện",
    "đa chiều",
)
_AI_VOCAB_ALLOWANCE = 3  # one stray word is fine; a cluster is the sign
_AI_MARKUP_RE = re.compile(r"[*#`\[\]]|[\U0001F300-\U0001FAFF☀-➿]")
_AI_OUTLINE_NUMBERING_RE = re.compile(
    r"(?<!\w)(?:câu hỏi|điều|phần|ý)\s+thứ\s+(?:nhất|hai|ba|tư|năm)(?!\w)",
    re.IGNORECASE,
)
_AI_FIRST_SENTENCE_RE = re.compile(r"^([^.?!…]+)([.?!…]+)\s*(.*)$", re.DOTALL)
_AI_SIMILE_CRUTCH_PHRASES: tuple[str, ...] = (
    "cứ như",
    "chẳng khác nào",
    "nghe hợp lý lắm",
    "nghe khôn đấy",
    "nghe bé xíu",
    "không phải phòng thử nghiệm",
    "như hai người bạn",
)
_AI_SIMILE_CRUTCH_ALLOWANCE = 2
_AI_CONTRAST_PIVOT_RE = re.compile(
    r"(?<!\w)(?:nhưng|tiếc là|thực ra|thực tế|có điều)(?!\w)",
    re.IGNORECASE,
)

_SENTENCE_SPLIT_RE = re.compile(r"[.?!…]+")
_NOT_X_BUT_Y_RE = re.compile(
    r"(?<!\w)không phải\b[^.?!;\n]{1,140}?\bmà(?:\s+là)?(?!\w)"
    r"|(?<!\w)không chỉ\b[^.?!;\n]{1,140}?\bmà còn(?!\w)"
    r"|(?<!\w)chứ không phải(?!\w)",
    re.IGNORECASE,
)
_TRIAD_RE = re.compile(
    r"\b[^\W\d_][\w\s]{1,40},\s*[^\W\d_][\w\s]{1,40}\s+và\s+[^\W\d_][\w\s]{1,40}",
    re.IGNORECASE,
)
_METAPHOR_DISCLAIMER_RE = re.compile(
    r"(?<!\w)ẩn dụ(?!\w)|(?<!\w)ví dụ\b[^.?!;\n]{0,80}?\bgiúp hình dung(?!\w)|(?<!\w)giúp hình dung(?!\w)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class StyleIssue:
    """Single style violation or warning detected on a script line."""

    line_id: str
    rule: str
    excerpt: str
    severity: StyleSeverity

    def to_dict(self) -> dict[str, str]:
        """Serialize issue to a plain JSON-compatible dictionary."""
        return {
            "line_id": self.line_id,
            "rule": self.rule,
            "excerpt": self.excerpt,
            "severity": self.severity,
        }

    def model_dump(self, mode: str = "json") -> dict[str, str]:
        """Compatibility helper matching Pydantic dump conventions."""
        _ = mode
        return self.to_dict()


def _phrase_pattern(phrase: str) -> re.Pattern[str]:
    return re.compile(rf"(?<!\w){re.escape(phrase)}(?!\w)", re.IGNORECASE)


_META_VISUAL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (phrase, _phrase_pattern(phrase)) for phrase in _META_VISUAL_PHRASES
)
_PRESENTER_CLICHE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (phrase, _phrase_pattern(phrase)) for phrase in _PRESENTER_CLICHE_PHRASES
)
_CAVEAT_LIMIT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (phrase, _phrase_pattern(phrase)) for phrase in _CAVEAT_LIMIT_PHRASES
)
# (rule, severity, patterns) checked on every non-exempt line.
_AI_PHRASE_RULES: tuple[tuple[str, StyleSeverity, tuple[re.Pattern[str], ...]], ...] = (
    ("ai_chatbot", "block", tuple(_phrase_pattern(p) for p in _AI_CHATBOT_PHRASES)),
    ("ai_puffery", "warn", tuple(_phrase_pattern(p) for p in _AI_PUFFERY_PHRASES)),
)
_AI_VOCAB_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    _phrase_pattern(word) for word in _AI_VOCAB_WORDS
)
_AI_SIMILE_CRUTCH_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    _phrase_pattern(phrase) for phrase in _AI_SIMILE_CRUTCH_PHRASES
)


@dataclass(frozen=True)
class _LineCadence:
    line_id: str
    sentence_word_counts: tuple[int, ...]
    has_contrast_pivot: bool

    @property
    def is_three_four(self) -> bool:
        return 3 <= len(self.sentence_word_counts) <= 4

    @property
    def is_medium_flat(self) -> bool:
        return bool(self.sentence_word_counts) and all(
            12 <= wc <= 26 for wc in self.sentence_word_counts
        )


def _longest_run_start(
    items: list[_LineCadence],
    predicate: Callable[[_LineCadence], bool],
    fallback_line_id: str,
) -> str:
    best_len = 0
    best_start = fallback_line_id
    cur_len = 0
    cur_start = fallback_line_id
    for item in items:
        if predicate(item):
            if cur_len == 0:
                cur_start = item.line_id
            cur_len += 1
            if cur_len > best_len:
                best_len = cur_len
                best_start = cur_start
        else:
            cur_len = 0
    return best_start if best_len >= 2 else fallback_line_id


def _is_exempt_line(line: ScriptLine) -> bool:
    if line.purpose in {"outro", "myth_quote"}:
        return True
    if line.claim_id is None:
        folded = line.text.casefold()
        if line.arc_beat == 7 or any(
            marker in folded for marker in _MEDICAL_DISCLAIMER_MARKERS
        ):
            return True
    return False


def _normalize_sentence(sentence: str) -> list[str]:
    cleaned = re.sub(r"[^\w\s]", " ", sentence.casefold())
    return [token for token in cleaned.split() if token]


def lint_script_style(script: Script) -> list[StyleIssue]:
    """Check Vietnamese narration style rules and return block/warn issues."""
    from healthvideo.domain.long_form import long_form_script

    clip_ids = {line.clip_id for line in script.lines if line.clip_id is not None}
    if clip_ids:
        # Repeated phrases across separate deliverables are not repetition within a video.
        groups = [long_form_script(script), *(script.model_copy(update={
            "lines": [line.model_copy(update={"purpose": "content", "clip_id": None})
                      for line in script.lines if line.clip_id == clip_id],
        }) for clip_id in sorted(clip_ids))]
        return [issue for group in groups for issue in lint_script_style(group)]
    issues: list[StyleIssue] = []

    sentence_occurrences: dict[str, list[tuple[str, str]]] = {}
    caveat_phrase_lines: list[tuple[str, str]] = []
    not_x_but_y_matches: list[tuple[str, str]] = []
    triad_matches: list[tuple[str, str]] = []
    metaphor_matches: list[tuple[str, str]] = []
    vocab_matches: list[tuple[str, str]] = []
    outline_numbering_lines: list[tuple[str, str]] = []
    rhetorical_question_lines: list[tuple[str, str]] = []
    simile_crutch_matches: list[tuple[str, str]] = []
    line_cadences: list[_LineCadence] = []

    for line in script.lines:
        if _is_exempt_line(line):
            continue
        text = line.text

        for _, pattern in _META_VISUAL_PATTERNS:
            match = pattern.search(text)
            if match is not None:
                issues.append(
                    StyleIssue(
                        line_id=line.id,
                        rule="meta_visual",
                        excerpt=match.group(0),
                        severity="block",
                    )
                )

        for _, pattern in _PRESENTER_CLICHE_PATTERNS:
            match = pattern.search(text)
            if match is not None:
                issues.append(
                    StyleIssue(
                        line_id=line.id,
                        rule="presenter_cliche",
                        excerpt=match.group(0),
                        severity="block",
                    )
                )

        for rule, severity, patterns in _AI_PHRASE_RULES:
            for pattern in patterns:
                match = pattern.search(text)
                if match is not None:
                    issues.append(StyleIssue(line.id, rule, match.group(0), severity))
        markup = _AI_MARKUP_RE.search(text)
        if markup is not None:
            issues.append(StyleIssue(line.id, "ai_markup", markup.group(0), "block"))
        if "—" in text:
            issues.append(StyleIssue(line.id, "ai_em_dash", "—", "warn"))
        for pattern in _AI_VOCAB_PATTERNS:
            vocab_matches.extend((line.id, m.group(0)) for m in pattern.finditer(text))
        outline_match = _AI_OUTLINE_NUMBERING_RE.search(text)
        if outline_match is not None:
            outline_numbering_lines.append((line.id, outline_match.group(0)))
        first_sent_match = _AI_FIRST_SENTENCE_RE.match(text.strip())
        if first_sent_match is not None:
            first_body = first_sent_match.group(1).strip()
            first_punct = first_sent_match.group(2)
            rest = first_sent_match.group(3).strip()
            if "?" in first_punct and first_body and _normalize_sentence(rest):
                rhetorical_question_lines.append((line.id, f"{first_body}?"))
        for pattern in _AI_SIMILE_CRUTCH_PATTERNS:
            simile_crutch_matches.extend(
                (line.id, m.group(0)) for m in pattern.finditer(text)
            )

        matched_caveat_phrase: str | None = None
        for _, pattern in _CAVEAT_LIMIT_PATTERNS:
            match = pattern.search(text)
            if match is not None:
                matched_caveat_phrase = match.group(0)
                break
        if matched_caveat_phrase is not None:
            caveat_phrase_lines.append((line.id, matched_caveat_phrase))

        line_word_counts: list[int] = []
        for raw_sentence in _SENTENCE_SPLIT_RE.split(text):
            sentence = raw_sentence.strip()
            if not sentence:
                continue
            words = sentence.split()
            line_word_counts.append(len(words))
            if len(words) > 40:
                issues.append(
                    StyleIssue(
                        line_id=line.id,
                        rule="long_sentence",
                        excerpt=sentence,
                        severity="warn",
                    )
                )
            norm_tokens = _normalize_sentence(sentence)
            if len(norm_tokens) >= 4:
                norm_key = " ".join(norm_tokens)
                sentence_occurrences.setdefault(norm_key, []).append(
                    (line.id, sentence)
                )

        line_cadences.append(
            _LineCadence(
                line_id=line.id,
                sentence_word_counts=tuple(line_word_counts),
                has_contrast_pivot=_AI_CONTRAST_PIVOT_RE.search(text) is not None,
            )
        )

        for match in _NOT_X_BUT_Y_RE.finditer(text):
            not_x_but_y_matches.append((line.id, match.group(0).strip()))

        for match in _TRIAD_RE.finditer(text):
            triad_matches.append((line.id, match.group(0).strip()))

        for match in _METAPHOR_DISCLAIMER_RE.finditer(text):
            metaphor_matches.append((line.id, match.group(0).strip()))

    flagged_caveat_lines: set[tuple[str, str]] = set()
    for norm_key, occurrences in sentence_occurrences.items():
        if len(occurrences) < 2:
            continue
        distinct_lines = {line_id for line_id, _ in occurrences}
        has_caveat_marker = any(
            marker in norm_key for marker in _CAVEAT_SENTENCE_MARKERS
        )
        if len(distinct_lines) >= 2 or has_caveat_marker:
            for line_id, excerpt in occurrences[1:]:
                key = (line_id, excerpt)
                if key not in flagged_caveat_lines:
                    flagged_caveat_lines.add(key)
                    issues.append(
                        StyleIssue(
                            line_id=line_id,
                            rule="repeated_caveat",
                            excerpt=excerpt,
                            severity="block",
                        )
                    )

    if len(caveat_phrase_lines) > 2:
        for line_id, phrase_excerpt in caveat_phrase_lines[2:]:
            issues.append(
                StyleIssue(
                    line_id=line_id,
                    rule="repeated_caveat",
                    excerpt=phrase_excerpt,
                    severity="block",
                )
            )

    if len(not_x_but_y_matches) > 2:
        for line_id, excerpt in not_x_but_y_matches[2:]:
            issues.append(
                StyleIssue(
                    line_id=line_id,
                    rule="not_x_but_y",
                    excerpt=excerpt,
                    severity="warn",
                )
            )

    if len(triad_matches) > 3:
        for line_id, excerpt in triad_matches[3:]:
            issues.append(
                StyleIssue(
                    line_id=line_id,
                    rule="triad",
                    excerpt=excerpt,
                    severity="warn",
                )
            )

    for line_id, excerpt in vocab_matches[_AI_VOCAB_ALLOWANCE:]:
        issues.append(StyleIssue(line_id, "ai_vocab", excerpt, "warn"))

    if len(outline_numbering_lines) >= 2:
        for line_id, excerpt in outline_numbering_lines[1:]:
            issues.append(StyleIssue(line_id, "ai_outline_numbering", excerpt, "warn"))

    rhetorical_allowance = max(2, int(len(line_cadences) * 0.10))
    for line_id, excerpt in rhetorical_question_lines[rhetorical_allowance:]:
        issues.append(
            StyleIssue(line_id, "ai_rhetorical_question_spam", excerpt, "warn")
        )

    for line_id, excerpt in simile_crutch_matches[_AI_SIMILE_CRUTCH_ALLOWANCE:]:
        issues.append(StyleIssue(line_id, "ai_simile_crutch", excerpt, "warn"))

    all_sentence_word_counts = [
        wc for item in line_cadences for wc in item.sentence_word_counts
    ]
    if len(line_cadences) >= 10 and len(all_sentence_word_counts) >= 25:
        total_sentences = len(all_sentence_word_counts)
        medium_count = sum(1 for wc in all_sentence_word_counts if 12 <= wc <= 26)
        short_count = sum(1 for wc in all_sentence_word_counts if wc <= 8)
        low_burstiness = (
            medium_count / total_sentences >= 0.70
            and short_count / total_sentences < 0.12
        )

        three_four_count = sum(1 for item in line_cadences if item.is_three_four)
        three_four_pivot_count = sum(
            1
            for item in line_cadences
            if item.is_three_four and item.has_contrast_pivot
        )
        uniform_blocks = (
            three_four_count / len(line_cadences) >= 0.65
            and three_four_pivot_count >= 3
        )

        if low_burstiness or uniform_blocks:
            fallback_id = line_cadences[0].line_id
            if uniform_blocks:
                target_line_id = _longest_run_start(
                    line_cadences, lambda item: item.is_three_four, fallback_id
                )
            else:
                target_line_id = _longest_run_start(
                    line_cadences, lambda item: item.is_medium_flat, fallback_id
                )
            reasons: list[str] = []
            if low_burstiness:
                reasons.append(
                    f"{medium_count}/{total_sentences} câu dài 12-26 từ, "
                    f"{short_count}/{total_sentences} câu ngắn <=8 từ"
                )
            if uniform_blocks:
                reasons.append(
                    f"{three_four_count}/{len(line_cadences)} lời thoại đều 3-4 câu "
                    f"({three_four_pivot_count} có chuyển ý)"
                )
            issues.append(
                StyleIssue(
                    line_id=target_line_id,
                    rule="ai_flat_cadence",
                    excerpt="; ".join(reasons),
                    severity="warn",
                )
            )

    if len(metaphor_matches) > 1:
        for line_id, excerpt in metaphor_matches[1:]:
            issues.append(
                StyleIssue(
                    line_id=line_id,
                    rule="metaphor_disclaimer",
                    excerpt=excerpt,
                    severity="warn",
                )
            )

    return issues
