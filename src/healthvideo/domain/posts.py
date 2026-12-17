"""Domain models and validators for multi-channel post drafts (spec §5.4).

# Ý tưởng kiểm tiêu đề/thumbnail và luật chương YouTube từ https://github.com/jakeschincariol/youtube-agent-skill (MIT), viết lại cho tiếng Việt Unicode.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator, Mapping, Sequence
from typing import Annotated, Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from healthvideo.domain.brand import MascotPose

CLAIM_REF = re.compile(r"\[claim:([A-Za-z0-9_.-]+)\]")
THUMBNAIL_MAX_WORDS = 4
THUMBNAIL_FONT_FAMILY = "Be Vietnam Pro"
THUMBNAIL_FONT_WEIGHT = 800
THUMBNAIL_BACKGROUND_THEMES = ("off_white", "night")
THUMBNAIL_BACKGROUND_PROMPT_MIN_CHARS = 24
THUMBNAIL_BACKGROUND_PROMPT_MIN_WORDS = 4
_YAML_INLINE_COMMENT_RE = re.compile(r"[ \t]#")
_YAML_WRAPPED_HEX_COMMENT_RE = re.compile(r"^[ \t]+#[^\s]")
_PROMPT_DANGLING_END_RE = re.compile(r"(?:\.{2,}|…|[,;:\-–—/\\&+=(\[{\"'`])$")
_PROMPT_DANGLING_WORDS: frozenset[str] = frozenset(
    unicodedata.normalize("NFC", word)
    for word in (
        # English articles / determiners
        "a",
        "an",
        "the",
        "this",
        "that",
        "these",
        "those",
        "some",
        "any",
        "each",
        "every",
        "both",
        "no",
        "its",
        "their",
        "our",
        "your",
        # English prepositions
        "on",
        "in",
        "at",
        "of",
        "to",
        "for",
        "with",
        "without",
        "by",
        "from",
        "into",
        "onto",
        "upon",
        "near",
        "beside",
        "behind",
        "under",
        "over",
        "above",
        "below",
        "between",
        "among",
        "through",
        "across",
        "around",
        "against",
        "toward",
        "towards",
        "within",
        "along",
        "amid",
        "via",
        # English conjunctions / connectors
        "and",
        "or",
        "but",
        "nor",
        "yet",
        "so",
        "as",
        "than",
        "plus",
        "versus",
        "vs",
        # English dangling participles / verbs expecting an object
        "showing",
        "depicting",
        "featuring",
        "including",
        "containing",
        "holding",
        "pointing",
        "leaving",
        "using",
        "keeping",
        "placing",
        "limiting",
        "limited",
        "colored",
        "tinted",
        "styled",
        "positioned",
        "placed",
        "centered",
        "aligned",
        # Color / surface / style pre-modifiers typically preceding #HEX background/canvas
        "off-white",
        "off_white",
        "warm",
        "cool",
        "pale",
        "soft",
        "muted",
        "clean",
        "solid",
        "plain",
        "matte",
        "flat",
        "minimalist",
        "minimal",
        "simple",
        "subtle",
        "uniform",
        "crisp",
        "bold",
        "bright",
        "light",
        "dark",
        "deep",
        "editorial",
        "medical",
        "anatomical",
        "schematic",
        "vector",
        "2d",
        "3d",
        # Vietnamese prepositions / conjunctions / unfinished head nouns
        "trên",
        "trong",
        "với",
        "của",
        "cho",
        "và",
        "hoặc",
        "bằng",
        "từ",
        "đến",
        "tới",
        "ở",
        "như",
        "gồm",
        "một",
        "các",
        "những",
        "theo",
        "tại",
        "về",
        "để",
        "màu",
        "nền",
    )
)
YOUTUBE_TITLE_DESKTOP_LIMIT = 60
YOUTUBE_TITLE_MOBILE_LIMIT = 40
YOUTUBE_MIN_CHAPTERS = 3
YOUTUBE_MIN_CHAPTER_SECONDS = 10
_UNICODE_WORD_RE = re.compile(r"\w+", re.UNICODE)
_VI_STOPWORDS: frozenset[str] = frozenset(
    unicodedata.normalize("NFC", word)
    for word in (
        "và",
        "của",
        "là",
        "có",
        "cho",
        "các",
        "những",
        "một",
        "khi",
        "với",
        "thì",
        "mà",
        "này",
        "đó",
        "bạn",
        "mình",
        "ở",
        "tại",
        "từ",
        "đến",
        "tới",
        "về",
        "trong",
        "trên",
        "dưới",
        "để",
        "hay",
        "hoặc",
        "nhưng",
        "nếu",
        "vì",
        "do",
        "bởi",
        "theo",
        "như",
        "bằng",
        "qua",
        "cùng",
        "cũng",
        "vẫn",
        "đều",
        "đã",
        "đang",
        "sẽ",
        "rồi",
        "lại",
        "nên",
        "còn",
        "chỉ",
        "rất",
        "quá",
        "hơn",
        "nhất",
        "bị",
        "được",
        "không",
        "sao",
        "gì",
        "nào",
        "đâu",
        "ai",
        "thế",
        "vậy",
        "ấy",
        "kia",
        "nọ",
        "ta",
        "tôi",
        "chúng",
        "họ",
        "nhé",
        "nha",
        "ạ",
        "ơi",
        "đi",
        "ra",
        "vào",
    )
)
_CHAPTER_TIMESTAMP_PREFIX = re.compile(
    r"^\s*\d{1,2}:\d{2}(?::\d{2})?(?=\s|$|[-–—:])\s*[-–—:]?\s*"
)
_CHAPTER_LINE_RE = re.compile(
    r"^(\s*(?:[-*•]\s*)?)(\d{1,2}:\d{2}(?::\d{2})?)(\s*(?:[-–—:]\s*)?)(.+?)\s*$"
)
_CHAPTER_LABEL_PREFIX_RE = re.compile(
    r"^(?:CH\d+|Chương\s*\d+)\s*[-–—:]\s*",
    re.IGNORECASE,
)
_CHAPTER_TIMESTAMP_ISSUE_RE = re.compile(
    r"mốc\s+thời\s+gian|mốc\s+chương|chapter\s+timestamp|video_start_ms"
    r"|storyboard_start_frame|scene-timing\.json",
    re.IGNORECASE,
)
_NON_TIMESTAMP_POST_ISSUE_RE = re.compile(
    r"\b(?:thumbnail|tiktok|shorts|reels|facebook|community|claim|youtube_titles"
    r"|youtube_tags|clip_captions)\b|hứa\s+hẹn|tiêu\s+đề|nguồn\s+tham\s+khảo",
    re.IGNORECASE,
)
_SENTENCE_SPLIT = re.compile(r"[!?]+|\.(?!(?<=\d\.)\d)")
_DIGIT_RE = re.compile(r"\d")

TitleStr = Annotated[str, Field(min_length=1, max_length=100)]
TagStr = Annotated[str, Field(min_length=1)]


class ClipCaptions(BaseModel):
    """Per-platform captions for one vertical clip."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    tiktok: str = Field(min_length=1, max_length=2200)
    shorts: str = Field(min_length=1, max_length=5000)
    reels: str = Field(min_length=1, max_length=2200)


class ThumbnailSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    headline: str = Field(min_length=1, max_length=60)
    background_prompt: str = Field(min_length=1, pattern=r"\S")
    seed: int = Field(strict=True, ge=0, lt=2**63)
    mascot_pose: MascotPose | None = Field(default=None, exclude_if=lambda v: v is None)
    mechanism_visual: str | None = Field(
        default=None, min_length=1, pattern=r"\S", exclude_if=lambda v: v is None
    )
    background_theme: Literal["off_white", "night"] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    font_family: Literal["Be Vietnam Pro"] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    font_weight: Literal[800] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )

    @field_validator("headline")
    @classmethod
    def _visible_headline(cls, value: str) -> str:
        if not CLAIM_REF.sub("", value).strip():
            raise ValueError("thumbnail headline must contain visible text")
        return value

    def has_style_a_fields(self) -> bool:
        return any(
            value is not None
            for value in (
                self.mascot_pose,
                self.mechanism_visual,
                self.background_theme,
                self.font_family,
                self.font_weight,
            )
        )


def validate_style_a_thumbnail(thumbnail: ThumbnailSpec) -> list[str]:
    """Validate Style A §6 (Trạm 14) thumbnail rules: mascot + <=4 words + mechanism + theme."""
    errors: list[str] = []
    visible = CLAIM_REF.sub("", thumbnail.headline).strip()
    words = [word for word in visible.split() if word]
    if len(words) > THUMBNAIL_MAX_WORDS:
        errors.append(
            f"thumbnail.headline: chuẩn phong cách A chỉ cho phép tối đa "
            f"{THUMBNAIL_MAX_WORDS} từ (hiện có {len(words)} từ): {visible}"
        )
    if thumbnail.mascot_pose is None:
        errors.append(
            "thumbnail.mascot_pose: chuẩn phong cách A bắt buộc có mascot_pose khớp tiêu đề"
        )
    if thumbnail.mechanism_visual is None or not thumbnail.mechanism_visual.strip():
        errors.append(
            "thumbnail.mechanism_visual: chuẩn phong cách A bắt buộc có một hình cơ chế"
        )
    if thumbnail.background_theme not in THUMBNAIL_BACKGROUND_THEMES:
        errors.append(
            "thumbnail.background_theme: chuẩn phong cách A bắt buộc nền off_white hoặc night"
        )
    if thumbnail.font_family is not None and thumbnail.font_family != THUMBNAIL_FONT_FAMILY:
        errors.append(
            f"thumbnail.font_family: chuẩn phong cách A yêu cầu font {THUMBNAIL_FONT_FAMILY}"
        )
    if thumbnail.font_weight is not None and thumbnail.font_weight != THUMBNAIL_FONT_WEIGHT:
        errors.append(
            f"thumbnail.font_weight: chuẩn phong cách A yêu cầu weight {THUMBNAIL_FONT_WEIGHT}"
        )
    return errors


def _strip_claim_refs(text: str) -> str:
    return re.sub(r"[ \t]*" + CLAIM_REF.pattern, "", text).strip()


def _truncate_word_boundary(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    head = text[: limit + 1]
    boundary = head.rfind(" ")
    if boundary > 0:
        return head[:boundary].rstrip()
    return text[:limit].rstrip()


def _meaningful_vi_words(text: str) -> set[str]:
    normalized = unicodedata.normalize("NFC", _strip_claim_refs(text)).lower()
    return {
        token
        for token in _UNICODE_WORD_RE.findall(normalized)
        if token.strip("_") and token not in _VI_STOPWORDS
    }


def packaging_warnings(posts: PostSet) -> list[str]:
    """Return non-blocking Vietnamese warnings for YouTube title length and thumbnail overlap."""
    warnings: list[str] = []
    thumb_words = (
        _meaningful_vi_words(posts.thumbnail.headline)
        if posts.thumbnail is not None
        else set()
    )
    for index, raw_title in enumerate(posts.youtube_titles):
        visible_title = unicodedata.normalize("NFC", _strip_claim_refs(raw_title))
        length = len(visible_title)
        if length > YOUTUBE_TITLE_DESKTOP_LIMIT:
            desktop_head = _truncate_word_boundary(
                visible_title, YOUTUBE_TITLE_DESKTOP_LIMIT
            )
            warnings.append(
                f'youtube_titles[{index}]: dài {length} ký tự (> {YOUTUBE_TITLE_DESKTOP_LIMIT}), '
                f'desktop có thể cắt còn "{desktop_head}…"'
            )
        if length > YOUTUBE_TITLE_MOBILE_LIMIT:
            mobile_head = _truncate_word_boundary(
                visible_title, YOUTUBE_TITLE_MOBILE_LIMIT
            )
            warnings.append(
                f'youtube_titles[{index}]: dài {length} ký tự (> {YOUTUBE_TITLE_MOBILE_LIMIT}), '
                f'mobile chỉ hiện khoảng "{mobile_head}…" — kiểm tra xem chủ đề chính còn không'
            )
        if thumb_words:
            shared = sorted(_meaningful_vi_words(visible_title) & thumb_words)
            if shared:
                warnings.append(
                    f"youtube_titles[{index}] / thumbnail.headline: trùng từ có nghĩa với tiêu đề "
                    f"({', '.join(shared)}) — thumbnail nên bổ sung góc nhìn khác thay vì lặp tiêu đề"
                )
    return warnings


class PostSet(BaseModel):
    """Multi-channel post drafts prepared before the video review gate."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["1.0"] = "1.0"
    youtube_titles: list[TitleStr] = Field(min_length=2, max_length=3)
    youtube_description: str = Field(min_length=1, max_length=5000)
    youtube_tags: list[TagStr] = Field(default_factory=list)
    clip_captions: dict[str, ClipCaptions] = Field(default_factory=dict)
    facebook_post: str = Field(min_length=1)
    youtube_community: str = Field(min_length=1)
    thumbnail: ThumbnailSpec | None = None

    @field_validator("youtube_tags", mode="after")
    @classmethod
    def _check_tags_total_length(cls, value: list[str]) -> list[str]:
        total = sum(len(tag) for tag in value)
        if total > 500:
            raise ValueError(f"youtube_tags total length {total} exceeds 500 characters")
        return value


def iter_texts(posts: PostSet) -> Iterator[tuple[str, str]]:
    """Yield ``(field_path, text)`` for every text entry in ``posts``."""
    for index, title in enumerate(posts.youtube_titles):
        yield (f"youtube_titles[{index}]", title)
    yield ("youtube_description", posts.youtube_description)
    for index, tag in enumerate(posts.youtube_tags):
        yield (f"youtube_tags[{index}]", tag)
    for clip_id, captions in posts.clip_captions.items():
        yield (f"clip_captions[{clip_id}].tiktok", captions.tiktok)
        yield (f"clip_captions[{clip_id}].shorts", captions.shorts)
        yield (f"clip_captions[{clip_id}].reels", captions.reels)
    yield ("facebook_post", posts.facebook_post)
    yield ("youtube_community", posts.youtube_community)
    if posts.thumbnail is not None:
        yield ("thumbnail.headline", posts.thumbnail.headline)


def _split_sentences(text: str, *, strip_chapter_timestamps: bool) -> list[str]:
    sentences: list[str] = []
    for raw_line in text.splitlines():
        line = (
            _CHAPTER_TIMESTAMP_PREFIX.sub("", raw_line)
            if strip_chapter_timestamps
            else raw_line
        )
        protected = CLAIM_REF.sub(lambda m: m.group(0).replace(".", "\x00"), line)
        for piece in _SENTENCE_SPLIT.split(protected):
            restored = piece.replace("\x00", ".").strip()
            if restored:
                sentences.append(restored)
    return sentences


def _shorten(sentence: str, limit: int = 80) -> str:
    compact = " ".join(sentence.split())
    return compact if len(compact) <= limit else compact[: limit - 1] + "…"


def validate_posts_yaml_source(raw_yaml: str) -> list[str]:
    """Catch unquoted YAML plain scalars for ``thumbnail.background_prompt`` truncated by `` #``."""
    try:
        doc = yaml.compose(raw_yaml, Loader=yaml.SafeLoader)
    except yaml.YAMLError:
        return []
    if not isinstance(doc, yaml.MappingNode):
        return []

    thumbnail_node: yaml.Node | None = None
    for key_node, val_node in doc.value:
        if isinstance(key_node, yaml.ScalarNode) and key_node.value == "thumbnail":
            thumbnail_node = val_node
            break
    if not isinstance(thumbnail_node, yaml.MappingNode):
        return []

    prompt_pair: tuple[yaml.ScalarNode, yaml.Node] | None = None
    for key_node, val_node in thumbnail_node.value:
        if isinstance(key_node, yaml.ScalarNode) and key_node.value == "background_prompt":
            prompt_pair = (key_node, val_node)
            break
    if prompt_pair is None:
        return []

    key_node, val_node = prompt_pair
    if not isinstance(val_node, yaml.ScalarNode) or val_node.style in ('"', "'", "|", ">"):
        return []

    lines = raw_yaml.splitlines()
    key_line = key_node.start_mark.line
    if not (0 <= key_line < len(lines)):
        return []

    error_msg = (
        'thumbnail.background_prompt: chuỗi YAML trần chứa " #" nên phần sau bị đọc thành chú thích '
        'và làm cụt prompt — hãy bọc chuỗi trong nháy ("..." hoặc \'...\') hoặc dùng khối >-'
    )

    after_key = lines[key_line][key_node.end_mark.column :]
    colon_idx = after_key.find(":")
    after_colon = after_key[colon_idx + 1 :] if colon_idx >= 0 else after_key
    if _YAML_INLINE_COMMENT_RE.search(after_colon):
        return [error_msg]

    val_end_line = (
        val_node.end_mark.line - 1
        if val_node.end_mark.column == 0
        else val_node.end_mark.line
    )
    val_end_line = max(key_line, min(val_end_line, len(lines) - 1))
    for idx in range(key_line + 1, val_end_line + 1):
        if _YAML_INLINE_COMMENT_RE.search(lines[idx]):
            return [error_msg]

    key_col = key_node.start_mark.column
    for idx in range(val_end_line + 1, len(lines)):
        line = lines[idx]
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip(" \t"))
        if indent <= key_col:
            break
        if _YAML_WRAPPED_HEX_COMMENT_RE.match(line):
            return [error_msg]

    return []


def validate_thumbnail_background_prompt(prompt: str) -> list[str]:
    """Validate parsed ``thumbnail.background_prompt`` length and completeness for fresh posts."""
    errors: list[str] = []
    cleaned = " ".join(prompt.split()).strip()
    words = [word for word in cleaned.split() if word]
    if (
        len(cleaned) < THUMBNAIL_BACKGROUND_PROMPT_MIN_CHARS
        or len(words) < THUMBNAIL_BACKGROUND_PROMPT_MIN_WORDS
    ):
        errors.append(
            f"thumbnail.background_prompt: quá ngắn ({len(cleaned)} ký tự, {len(words)} từ; "
            f"cần tối thiểu {THUMBNAIL_BACKGROUND_PROMPT_MIN_CHARS} ký tự và "
            f"{THUMBNAIL_BACKGROUND_PROMPT_MIN_WORDS} từ mô tả đầy đủ nền và chủ thể)"
        )
    if (
        cleaned.count("(") != cleaned.count(")")
        or cleaned.count("[") != cleaned.count("]")
        or cleaned.count("{") != cleaned.count("}")
        or cleaned.count('"') % 2 != 0
    ):
        errors.append(
            "thumbnail.background_prompt: bị cụt giữa cụm (dấu ngoặc hoặc nháy kép chưa đóng)"
        )
    if _PROMPT_DANGLING_END_RE.search(cleaned):
        errors.append(
            "thumbnail.background_prompt: bị cụt giữa cụm "
            f'(kết thúc dở dang: "{_shorten(cleaned, 40)}")'
        )
    elif cleaned and not cleaned.endswith((".", "!", "?")):
        last_token = unicodedata.normalize(
            "NFC",
            re.split(r"[\s/]+", cleaned)[-1].strip(".,!?;:\"'`()[]{}").lower(),
        )
        if last_token in _PROMPT_DANGLING_WORDS:
            errors.append(
                "thumbnail.background_prompt: bị cụt giữa cụm "
                f'(kết thúc bằng từ phụ/bổ ngữ "{last_token}")'
            )
    return errors


def validate_posts(
    posts: PostSet,
    *,
    approved_claim_ids: set[str],
    chapter_titles: Sequence[str],
    source_labels: Sequence[str],
    require_style_a_thumbnail: bool = False,
    video_duration_seconds: float | None = None,
    raw_yaml: str | None = None,
    check_thumbnail_prompt: bool = False,
) -> list[str]:
    """Return validation errors for ``posts`` (empty list when valid)."""
    errors: list[str] = []

    if raw_yaml is not None:
        errors.extend(validate_posts_yaml_source(raw_yaml))

    if not 2 <= len(posts.youtube_titles) <= 3:
        errors.append(
            f"youtube_titles: cần 2–3 tiêu đề, hiện có {len(posts.youtube_titles)}"
        )

    if posts.thumbnail is not None and check_thumbnail_prompt:
        errors.extend(validate_thumbnail_background_prompt(posts.thumbnail.background_prompt))

    if posts.thumbnail is not None and (
        require_style_a_thumbnail or posts.thumbnail.has_style_a_fields()
    ):
        errors.extend(validate_style_a_thumbnail(posts.thumbnail))

    ordered_chapters = sorted(
        (title for title in chapter_titles if title),
        key=len,
        reverse=True,
    )

    for field_path, text in iter_texts(posts):
        is_description = field_path == "youtube_description"
        for sentence in _split_sentences(
            text, strip_chapter_timestamps=is_description
        ):
            without_claims = CLAIM_REF.sub("", sentence)
            for chapter_title in (
                ordered_chapters if field_path != "thumbnail.headline" else ()
            ):
                without_claims = without_claims.replace(chapter_title, "")
            if _DIGIT_RE.search(without_claims) and not CLAIM_REF.search(sentence):
                errors.append(
                    f"{field_path}: câu có số liệu thiếu [claim:…]: {_shorten(sentence)}"
                )

        for match in CLAIM_REF.finditer(text):
            claim_id = match.group(1)
            if claim_id not in approved_claim_ids:
                errors.append(f"{field_path}: claim chưa duyệt y khoa: {claim_id}")

    for chapter_title in chapter_titles:
        if chapter_title not in posts.youtube_description:
            errors.append(f"youtube_description: thiếu chương: {chapter_title}")

    errors.extend(
        validate_youtube_chapters(
            posts.youtube_description,
            chapter_titles=chapter_titles,
            video_duration_seconds=video_duration_seconds,
        )
    )

    for source_label in source_labels:
        if source_label not in posts.youtube_description:
            errors.append(f"youtube_description: thiếu nguồn: {source_label}")

    return errors


def _parse_chapter_timestamp_seconds(timestamp: str) -> int | None:
    parts = timestamp.strip().split(":")
    if len(parts) == 2:
        minutes, seconds = int(parts[0]), int(parts[1])
        if seconds >= 60:
            return None
        return minutes * 60 + seconds
    if len(parts) == 3:
        hours, minutes, seconds = int(parts[0]), int(parts[1]), int(parts[2])
        if minutes >= 60 or seconds >= 60:
            return None
        return hours * 3600 + minutes * 60 + seconds
    return None


def extract_youtube_chapters(description: str) -> list[tuple[str, int, str]]:
    """Return ``(raw_timestamp, start_seconds, title)`` for valid chapter rows in ``description``."""
    chapters: list[tuple[str, int, str]] = []
    for raw_line in description.splitlines():
        match = _CHAPTER_LINE_RE.match(raw_line)
        if match is None:
            continue
        _prefix, raw_ts, _sep, title_part = match.groups()
        seconds = _parse_chapter_timestamp_seconds(raw_ts)
        if seconds is None:
            continue
        chapters.append((raw_ts, seconds, title_part.strip()))
    return chapters


def validate_youtube_chapters(
    description: str,
    *,
    chapter_titles: Sequence[str] = (),
    video_duration_seconds: float | None = None,
) -> list[str]:
    """Enforce YouTube chapter rules: starts at 00:00, >= 3 chapters, ascending, each >= 10 s."""
    errors: list[str] = []
    chapters: list[tuple[str, int, str]] = []
    for raw_line in description.splitlines():
        match = _CHAPTER_LINE_RE.match(raw_line)
        if match is None:
            continue
        _prefix, raw_ts, _sep, title_part = match.groups()
        title = title_part.strip()
        seconds = _parse_chapter_timestamp_seconds(raw_ts)
        if seconds is None:
            errors.append(
                f'youtube_description: mốc thời gian chương không hợp lệ "{raw_ts}" ở chương "{title}"'
            )
            continue
        chapters.append((raw_ts, seconds, title))

    if not chapters and not chapter_titles:
        return errors

    if len(chapters) < YOUTUBE_MIN_CHAPTERS:
        errors.append(
            f"youtube_description: cần ít nhất {YOUTUBE_MIN_CHAPTERS} chương để YouTube hiển thị "
            f"(hiện chỉ có {len(chapters)} chương; YouTube sẽ không hiện chương)"
        )

    if not chapters:
        return errors

    first_ts, first_sec, first_title = chapters[0]
    if first_sec != 0:
        errors.append(
            f'youtube_description: chương đầu "{first_title}" phải bắt đầu từ 00:00 (hiện là {first_ts})'
        )

    for index in range(1, len(chapters)):
        prev_ts, prev_sec, prev_title = chapters[index - 1]
        cur_ts, cur_sec, cur_title = chapters[index]
        if cur_sec <= prev_sec:
            errors.append(
                f'youtube_description: thứ tự chương không tăng dần tại chương {index + 1} '
                f'"{cur_title}" ({cur_ts} <= {prev_ts} của chương {index} "{prev_title}")'
            )
            continue
        duration = cur_sec - prev_sec
        if duration < YOUTUBE_MIN_CHAPTER_SECONDS:
            errors.append(
                f'youtube_description: chương {index} "{prev_title}" ({prev_ts}–{cur_ts}) '
                f"chỉ dài {duration} s (< {YOUTUBE_MIN_CHAPTER_SECONDS} s tối thiểu của YouTube)"
            )

    if video_duration_seconds is not None:
        last_ts, last_sec, last_title = chapters[-1]
        remaining = video_duration_seconds - last_sec
        if remaining < YOUTUBE_MIN_CHAPTER_SECONDS:
            remaining_text = f"{round(remaining, 1):g}"
            errors.append(
                f'youtube_description: chương cuối {len(chapters)} "{last_title}" ({last_ts}) '
                f"chỉ dài {remaining_text} s (< {YOUTUBE_MIN_CHAPTER_SECONDS} s tối thiểu của YouTube)"
            )

    return errors


def format_chapter_timestamp(start_ms: float) -> str:
    """Format a chapter start in milliseconds as YouTube ``MM:SS`` (or ``H:MM:SS``)."""
    total_seconds = max(0, int(start_ms)) // 1000
    hours, rem = divmod(total_seconds, 3600)
    minutes, seconds = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes:02d}:{seconds:02d}"


def _chapter_attr(item: Any, key: str) -> Any:
    if isinstance(item, Mapping):
        return item.get(key)
    return getattr(item, key, None)


def chapter_timestamps_from_timing(
    outline_chapters: Sequence[Any],
    scenes: Sequence[Any],
    scene_timing: Mapping[str, Any],
) -> list[tuple[str, str]]:
    """Resolve ``(chapter_title, timestamp)`` from actual post-TTS ``renders/scene-timing.json``.

    Uses ``audio_alignment[].video_start_ms`` as the authoritative timestamp and falls back to
    ``scenes[].start_frame`` only when a scene is absent from ``audio_alignment``.
    """
    first_scene_by_chapter: dict[str, str] = {}
    for scene in scenes:
        if _chapter_attr(scene, "clip_only"):
            continue
        scene_id = str(_chapter_attr(scene, "id") or _chapter_attr(scene, "scene_id") or "").strip()
        chapter_id = str(_chapter_attr(scene, "chapter_id") or "").strip()
        if scene_id and chapter_id and chapter_id not in first_scene_by_chapter:
            first_scene_by_chapter[chapter_id] = scene_id

    video_start_ms_by_scene: dict[str, int] = {}
    for row in scene_timing.get("audio_alignment") or ():
        if not isinstance(row, Mapping):
            continue
        scene_id = str(row.get("scene_id") or "").strip()
        raw_ms = row.get("video_start_ms")
        if scene_id and isinstance(raw_ms, (int, float)) and not isinstance(raw_ms, bool):
            video_start_ms_by_scene[scene_id] = int(raw_ms)

    raw_fps = scene_timing.get("fps")
    fps = int(raw_fps) if isinstance(raw_fps, (int, float)) and not isinstance(raw_fps, bool) and raw_fps > 0 else 30
    frame_ms_by_scene: dict[str, int] = {}
    for row in scene_timing.get("scenes") or ():
        if not isinstance(row, Mapping):
            continue
        scene_id = str(row.get("scene_id") or row.get("id") or "").strip()
        start_frame = row.get("start_frame")
        if scene_id and isinstance(start_frame, (int, float)) and not isinstance(start_frame, bool):
            frame_ms_by_scene[scene_id] = int(start_frame * 1000 // fps)

    resolved: list[tuple[str, str]] = []
    for chapter in outline_chapters:
        chapter_id = str(_chapter_attr(chapter, "id") or "").strip()
        title = str(_chapter_attr(chapter, "title") or "").strip()
        if not chapter_id or not title:
            continue
        scene_id = first_scene_by_chapter.get(chapter_id)
        if not scene_id:
            continue
        start_ms = video_start_ms_by_scene.get(scene_id)
        if start_ms is None:
            start_ms = frame_ms_by_scene.get(scene_id)
        if start_ms is None:
            continue
        resolved.append((title, format_chapter_timestamp(start_ms)))
    return resolved


def _norm_chapter_title(text: str) -> str:
    return " ".join(text.strip().split()).casefold()


def _match_chapter_line(
    line: str,
    chapters_by_norm: Mapping[str, str],
) -> tuple[str, str, str, str, str, str] | None:
    """Return ``(prefix, old_ts, sep, title_part, norm_title, new_ts)`` when ``line`` is a chapter row."""
    match = _CHAPTER_LINE_RE.match(line)
    if not match:
        return None
    prefix, old_ts, sep, title_part = match.groups()
    cleaned = _norm_chapter_title(title_part)
    if cleaned in chapters_by_norm:
        return prefix, old_ts, sep, title_part, cleaned, chapters_by_norm[cleaned]
    stripped = _norm_chapter_title(_CHAPTER_LABEL_PREFIX_RE.sub("", title_part))
    if stripped in chapters_by_norm:
        return prefix, old_ts, sep, title_part, stripped, chapters_by_norm[stripped]
    return None


def sync_youtube_description_chapters(
    description: str,
    chapters: Sequence[tuple[str, str]],
) -> str:
    """Rewrite timestamped chapter rows in ``description`` to match authoritative ``chapters``."""
    chapters_by_norm = {
        _norm_chapter_title(title): ts
        for title, ts in chapters
        if title.strip() and ts.strip()
    }
    if not chapters_by_norm or not description:
        return description
    updated_lines: list[str] = []
    for raw_line in description.splitlines():
        matched = _match_chapter_line(raw_line, chapters_by_norm)
        if matched is not None:
            prefix, _old_ts, sep, title_part, _norm_title, new_ts = matched
            updated_lines.append(f"{prefix}{new_ts}{sep}{title_part}")
        else:
            updated_lines.append(raw_line)
    suffix = "\n" if description.endswith("\n") else ""
    return "\n".join(updated_lines) + suffix


def has_synced_chapter_timestamps(
    description: str,
    chapters: Sequence[tuple[str, str]],
) -> bool:
    """Return True when every chapter in ``chapters`` appears with its exact timestamp."""
    chapters_by_norm = {
        _norm_chapter_title(title): ts
        for title, ts in chapters
        if title.strip() and ts.strip()
    }
    if not chapters_by_norm or not description:
        return False
    matched_titles: set[str] = set()
    for raw_line in description.splitlines():
        matched = _match_chapter_line(raw_line, chapters_by_norm)
        if matched is None:
            continue
        _prefix, old_ts, _sep, _title_part, norm_title, new_ts = matched
        if old_ts != new_ts:
            return False
        matched_titles.add(norm_title)
    return matched_titles == set(chapters_by_norm)


def is_chapter_timestamp_issue(issue: Mapping[str, Any]) -> bool:
    """Return True when a Trạm 12 issue is solely a YouTube chapter-timestamp drift defect."""
    if not isinstance(issue, Mapping):
        return False
    if issue.get("blocking_safety") or issue.get("requires_medical_change"):
        return False
    if issue.get("kind", "defect") == "needs_new_visual":
        return False
    at = str(issue.get("at") or "").strip().casefold().replace("\\", "/")
    criterion = str(issue.get("criterion") or "").strip()
    edits = issue.get("edits") or ()
    edit_paths = [
        str(scope.get("path") or "").strip().replace("\\", "/")
        for scope in edits
        if isinstance(scope, Mapping) and scope.get("path")
    ]
    targets_posts = (
        at in {"posts", "posts/posts.yaml", "description", "youtube_description", "mô tả"}
        or criterion == "bai_dang"
        or (bool(edit_paths) and all(path.endswith("posts/posts.yaml") for path in edit_paths))
    )
    if not targets_posts:
        return False
    problem = str(issue.get("problem") or "")
    fix = str(issue.get("fix") or "")
    combined = f"{problem}\n{fix}"
    if not _CHAPTER_TIMESTAMP_ISSUE_RE.search(combined):
        return False
    return not _NON_TIMESTAMP_POST_ISSUE_RE.search(problem)
