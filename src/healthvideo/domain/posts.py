"""Domain models and validators for multi-channel post drafts (spec §5.4)."""

import re
from collections.abc import Iterator, Mapping, Sequence
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from healthvideo.domain.brand import MascotPose

CLAIM_REF = re.compile(r"\[claim:([A-Za-z0-9_.-]+)\]")
THUMBNAIL_MAX_WORDS = 4
THUMBNAIL_FONT_FAMILY = "Be Vietnam Pro"
THUMBNAIL_FONT_WEIGHT = 800
THUMBNAIL_BACKGROUND_THEMES = ("off_white", "night")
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


def validate_posts(
    posts: PostSet,
    *,
    approved_claim_ids: set[str],
    chapter_titles: Sequence[str],
    source_labels: Sequence[str],
    require_style_a_thumbnail: bool = False,
) -> list[str]:
    """Return validation errors for ``posts`` (empty list when valid)."""
    errors: list[str] = []

    if not 2 <= len(posts.youtube_titles) <= 3:
        errors.append(
            f"youtube_titles: cần 2–3 tiêu đề, hiện có {len(posts.youtube_titles)}"
        )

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

    for source_label in source_labels:
        if source_label not in posts.youtube_description:
            errors.append(f"youtube_description: thiếu nguồn: {source_label}")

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
