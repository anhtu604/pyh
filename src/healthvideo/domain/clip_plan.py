"""Kế hoạch clip dọc và bộ phần từ các cảnh đã duyệt.

A clip only points at approved storyboard scenes, so it cannot carry new wording;
``extra="forbid"`` keeps free text, and therefore new claims, out of the plan.
"""

from collections.abc import Mapping, Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from healthvideo.domain.evidence import EvidenceClaim
from healthvideo.domain.long_form import CLIP_PURPOSES, long_form_scenes
from healthvideo.domain.queue import (
    DEFAULT_DISTRIBUTION,
    SERIES_DISTRIBUTION,
    Distribution,
)
from healthvideo.domain.script import Script
from healthvideo.domain.storyboard import Scene, Storyboard
from healthvideo.workflows.incidents import Incident, IncidentError, Target

FPS = 30
MAX_CLIP_FRAMES = 180 * FPS
CTA_FRAMES = 3 * FPS
CLIP_MIN_FRAMES = 60 * FPS
SERIES_MIN_FRAMES = 20 * FPS
SERIES_MAX_PARTS = 12
CLIP_MAX_FRAMES = MAX_CLIP_FRAMES
CLIP_CTA_FRAMES = CTA_FRAMES
STYLE_A_MASCOT_MAX_WIDTH_PERCENT = 28.0
STYLE_A_SUBTITLE_POSITION = "bottom_center"
STYLE_A_HOOK_MAX_SECONDS = 2.0
# render.timing.PAD_FRAMES; render imports domain, so it cannot be imported here.
SCENE_PAD_FRAMES = 9


class ClipSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=r"^CL\d{2}$")
    title: str = Field(min_length=1, max_length=100)  # internal label, never rendered
    first_scene_id: str
    last_scene_id: str
    hook_scene_id: str | None = None
    outro_scene_id: str | None = None
    mascot_max_width_percent: float | None = Field(
        default=None,
        gt=0,
        le=STYLE_A_MASCOT_MAX_WIDTH_PERCENT,
        allow_inf_nan=False,
        exclude_if=lambda v: v is None,
    )
    subtitle_position: Literal["bottom_center"] | None = Field(
        default=None,
        exclude_if=lambda v: v is None,
    )
    hook_window_seconds: float | None = Field(
        default=None,
        gt=0,
        le=STYLE_A_HOOK_MAX_SECONDS,
        allow_inf_nan=False,
        exclude_if=lambda v: v is None,
    )
    series_index: int | None = Field(default=None, ge=1, le=SERIES_MAX_PARTS, exclude_if=lambda v: v is None)
    series_total: int | None = Field(default=None, ge=1, le=SERIES_MAX_PARTS, exclude_if=lambda v: v is None)


class ClipPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["1.0"] = "1.0"
    clips: tuple[ClipSpec, ...] = Field(min_length=1, max_length=SERIES_MAX_PARTS)
    distribution: Distribution = Field(
        default=DEFAULT_DISTRIBUTION, exclude_if=lambda value: value == DEFAULT_DISTRIBUTION,
    )

    @model_validator(mode="after")
    def _validate_parts(self) -> "ClipPlan":
        ids = [clip.id for clip in self.clips]
        if len(ids) != len(set(ids)):
            raise ValueError("clip IDs must be unique")
        if self.distribution == SERIES_DISTRIBUTION:
            for index, clip in enumerate(self.clips, 1):
                if (clip.series_index, clip.series_total) != (index, len(self.clips)):
                    raise ValueError(f"{clip.id}: sai thứ tự hoặc tổng số phần")
                if clip.hook_scene_id is not None or clip.outro_scene_id is not None:
                    raise ValueError(f"{clip.id}: bộ phần chỉ dùng cảnh của bản dài")
        elif len(self.clips) > 6 or any(
            clip.series_index is not None or clip.series_total is not None for clip in self.clips
        ):
            raise ValueError("clip trích đoạn có tối đa 6 clip và không có số phần")
        return self


def resolve_series_scenes(plan: ClipPlan, storyboard: Storyboard) -> dict[str, tuple[Scene, ...]]:
    """Kiểm tra các phần phủ đúng một lần từng cảnh của bản dài, theo thứ tự."""
    if plan.distribution != SERIES_DISTRIBUTION or storyboard.format_profile != "youtube_long":
        raise ValueError("bộ phần cần kế hoạch youtube_tiktok_series và storyboard youtube_long")
    resolved = {clip.id: resolve_clip_scenes(clip, storyboard) for clip in plan.clips}
    if tuple(scene.id for scenes in resolved.values() for scene in scenes) != tuple(
        scene.id for scene in long_form_scenes(storyboard)
    ):
        raise ValueError("bộ phần phải phủ toàn bộ cảnh bản dài, liền mạch và không chồng lặp")
    return resolved


def series_render_plan(manifest: Mapping) -> ClipPlan | None:
    """Đọc thứ tự phần từ manifest bản dựng và kiểm đủ tệp đích."""
    if "series_plan" not in manifest:
        return None
    plan = ClipPlan.model_validate(manifest["series_plan"])
    expected = {clip.id: f"clips/{clip.id}.mp4" for clip in plan.clips}
    if plan.distribution != SERIES_DISTRIBUTION or manifest.get("clips") != expected:
        raise ValueError("Manifest bản dựng thiếu phần hoặc sai danh sách tệp bộ phần")
    return plan


def resolve_clip_scenes(clip: ClipSpec, storyboard: Storyboard) -> tuple[Scene, ...]:
    """Return hook + contiguous range + outro scenes, in that order."""
    by_id = {scene.id: scene for scene in storyboard.scenes}
    if len(by_id) != len(storyboard.scenes):
        raise ValueError("clip plan requires unique scene IDs; duplicate scene ID")
    long_scenes = long_form_scenes(storyboard)
    index = {scene.id: position for position, scene in enumerate(long_scenes)}
    wanted = (clip.first_scene_id, clip.last_scene_id, clip.hook_scene_id, clip.outro_scene_id)
    for scene_id in wanted:
        if scene_id is not None and scene_id not in by_id:
            raise ValueError(f"{clip.id}: unknown scene {scene_id}")
    for scene_id in (clip.first_scene_id, clip.last_scene_id):
        if by_id[scene_id].clip_only is not None:
            raise ValueError(f"{clip.id}: clip-only scene {scene_id} cannot be a middle endpoint")
    first, last = index[clip.first_scene_id], index[clip.last_scene_id]
    if first > last:
        raise ValueError(f"{clip.id}: first scene must not come after last scene")
    for scene_id in (clip.hook_scene_id, clip.outro_scene_id):
        if scene_id is not None and by_id[scene_id].clip_only not in (None, clip.id):
            raise ValueError(f"{clip.id}: scene {scene_id} belongs to {by_id[scene_id].clip_only}")
        if scene_id is not None and scene_id in index and first <= index[scene_id] <= last:
            raise ValueError(f"{clip.id}: scene {scene_id} is already inside the clip range")
    hook = [by_id[clip.hook_scene_id]] if clip.hook_scene_id else []
    outro = [by_id[clip.outro_scene_id]] if clip.outro_scene_id else []
    return tuple(hook + list(long_scenes[first : last + 1]) + outro)


def validate_clip_script(
    script: Script, storyboard: Storyboard, *, distribution: Distribution = DEFAULT_DISTRIBUTION,
) -> None:
    """Require each clip-only scene to preserve its approved script line exactly."""
    lines = {line.id: line for line in script.lines}
    if len(lines) != len(script.lines):
        raise ValueError("clip validation: duplicate script line ID")
    if len({scene.id for scene in storyboard.scenes}) != len(storyboard.scenes):
        raise ValueError("clip validation: duplicate scene ID")
    if distribution == SERIES_DISTRIBUTION:
        if storyboard.format_profile != "youtube_long":
            raise ValueError("Dự án bộ phần cần storyboard youtube_long")
        if any(line.purpose in CLIP_PURPOSES for line in script.lines) or any(
            scene.clip_only is not None for scene in storyboard.scenes
        ):
            raise ValueError("Dự án bộ phần chỉ dùng lời và cảnh bản dài, không dùng clip_hook, clip_outro hoặc clip_only")
        return
    referenced: set[str] = set()
    for scene in storyboard.scenes:
        line = lines.get(scene.script_line_id)
        if scene.clip_only is None:
            if line is not None and line.purpose in CLIP_PURPOSES:
                raise ValueError(f"Scene {scene.id}: clip script line requires clip_only")
            continue
        if line is None or line.purpose not in CLIP_PURPOSES:
            raise ValueError(f"Scene {scene.id}: clip_only requires an approved clip script line")
        if (line.clip_id, line.text, line.claim_id) != (scene.clip_only, scene.narration, scene.claim_id):
            raise ValueError(f"Scene {scene.id}: clip_id, narration and claim must match approved script")
        if line.source_marker is not None and line.source_marker != scene.source_marker:
            raise ValueError(f"Scene {scene.id}: source_marker must match approved script")
        if line.id in referenced:
            raise ValueError(f"Clip script line {line.id} must be referenced exactly once")
        referenced.add(line.id)
    missing = [line.id for line in script.lines if line.purpose in CLIP_PURPOSES and line.id not in referenced]
    if missing:
        raise ValueError(f"Clip script lines must be referenced: {', '.join(missing)}")


def validate_style_a_vertical_clip(clip: ClipSpec) -> None:
    """Require Style A §6 (Trạm 15) 9:16 layout metadata on a vertical clip."""
    if clip.mascot_max_width_percent is None or clip.mascot_max_width_percent > STYLE_A_MASCOT_MAX_WIDTH_PERCENT:
        raise ValueError(
            f"{clip.id}: chuẩn A 9:16 yêu cầu mascot_max_width_percent <= {STYLE_A_MASCOT_MAX_WIDTH_PERCENT:g}%"
        )
    if clip.subtitle_position != STYLE_A_SUBTITLE_POSITION:
        raise ValueError(
            f"{clip.id}: chuẩn A 9:16 yêu cầu subtitle_position={STYLE_A_SUBTITLE_POSITION!r}"
        )
    if clip.hook_window_seconds is None or clip.hook_window_seconds > STYLE_A_HOOK_MAX_SECONDS:
        raise ValueError(
            f"{clip.id}: chuẩn A 9:16 yêu cầu hook_window_seconds <= {STYLE_A_HOOK_MAX_SECONDS:g}s"
        )


def vertical_clip_storyboard(storyboard: Storyboard, scenes: Sequence[Scene]) -> Storyboard:
    """Build and validate the same retimed vertical storyboard used for rendering."""
    retimed: list[Scene] = []
    start = 0
    for scene in scenes:
        retimed.append(scene.model_copy(update={"start_frame": start, "chapter_id": None, "clip_only": None}))
        start += scene.duration_frames
    return Storyboard(
        title=storyboard.title,
        quality_profile=storyboard.quality_profile,
        r5_contract=storyboard.r5_contract,
        scenes=tuple(retimed),
        visual_budget_profile=storyboard.visual_budget_profile,
        format_profile="vertical_clip",
    )


def vertical_full_storyboard(storyboard: Storyboard) -> Storyboard:
    """Build a retimed 9:16 vertical_full storyboard from approved long-form scenes without modifying disk."""
    scenes = long_form_scenes(storyboard)
    retimed: list[Scene] = []
    start = 0
    for scene in scenes:
        retimed.append(scene.model_copy(update={"start_frame": start, "clip_only": None}))
        start += scene.duration_frames
    return Storyboard(
        title=storyboard.title,
        quality_profile=storyboard.quality_profile,
        r5_contract=storyboard.r5_contract,
        visual_style=storyboard.visual_style,
        sfx_defaults=storyboard.sfx_defaults,
        scenes=tuple(retimed),
        visual_budget_profile=storyboard.visual_budget_profile,
        visual_budget_override=storyboard.visual_budget_override,
        format_profile="vertical_full",
    )


def build_series_plan(storyboard: Storyboard, claims: Mapping[str, EvidenceClaim]) -> ClipPlan:
    """Tìm phương án ít phần nhất, cân độ dài và ưu tiên ranh giới chương."""
    if storyboard.format_profile != "youtube_long":
        raise ValueError("bộ phần cần storyboard youtube_long")
    scenes = long_form_scenes(storyboard)
    # Mỗi phần chịu cùng chi phí CTA. Với cùng số phần, tổng bình phương số
    # frame nhỏ nhất tương ứng với phương án có độ dài đồng đều nhất.
    chapter_cut_penalty = (25 * FPS) ** 2
    best: dict[int, tuple[int, int, tuple[int, ...]]] = {len(scenes): (0, 0, ())}
    for first in reversed(range(len(scenes))):
        frames = CTA_FRAMES
        for last in range(first + 1, len(scenes) + 1):
            frames += scenes[last - 1].duration_frames
            if frames > CLIP_MAX_FRAMES:
                break
            if frames < SERIES_MIN_FRAMES or last not in best:
                continue
            count, cost, cuts = best[last]
            if count >= SERIES_MAX_PARTS:
                continue
            selection = scenes[first:last]
            try:
                _validate_claims(selection, claims, scenes[first].id)
                vertical_clip_storyboard(storyboard, selection)
            except ValueError:
                continue
            mid_chapter = last < len(scenes) and scenes[last - 1].chapter_id == scenes[last].chapter_id
            candidate = (count + 1, cost + frames**2 + chapter_cut_penalty * mid_chapter, (last, *cuts))
            if first not in best or candidate < best[first]:
                best[first] = candidate

    if not scenes or 0 not in best:
        raise ValueError(
            "Không thể chia bộ phần ở ranh giới cảnh thành tối đa 12 video 20–180 giây "
            "với bố cục dọc và các lưu ý y khoa đi cùng claim."
        )
    total, _, cuts = best[0]
    starts = (0, *cuts[:-1])
    return ClipPlan(distribution=SERIES_DISTRIBUTION, clips=tuple(
        ClipSpec(
            id=f"CL{index:02d}",
            title=f"Phần {index}/{total}",
            first_scene_id=scenes[first].id,
            last_scene_id=scenes[last - 1].id,
            mascot_max_width_percent=STYLE_A_MASCOT_MAX_WIDTH_PERCENT,
            subtitle_position=STYLE_A_SUBTITLE_POSITION,
            hook_window_seconds=STYLE_A_HOOK_MAX_SECONDS,
            series_index=index,
            series_total=total,
        )
        for index, (first, last) in enumerate(zip(starts, cuts, strict=True), 1)
    ))


def validate_clip_plan(
    plan: ClipPlan, storyboard: Storyboard, claims: Mapping[str, EvidenceClaim],
    *, min_frames: int = 0, max_frames: int = MAX_CLIP_FRAMES,
    require_style_a: bool = False,
    script: Script | None = None,
) -> dict[str, tuple[Scene, ...]]:
    """Block clips with empty content, over-cap duration, unknown claims, or missing caveats."""
    if storyboard.format_profile != "youtube_long":
        raise ValueError("clip plan requires a youtube_long storyboard")
    if script is not None:
        validate_clip_script(script, storyboard)
    series = plan.distribution == SERIES_DISTRIBUTION
    series_scenes = resolve_series_scenes(plan, storyboard) if series else {}
    if series:
        min_frames = SERIES_MIN_FRAMES
    resolved: dict[str, tuple[Scene, ...]] = {}
    for clip in plan.clips:
        if require_style_a:
            validate_style_a_vertical_clip(clip)
        scenes = series_scenes[clip.id] if series else resolve_clip_scenes(clip, storyboard)
        if not series and storyboard.quality_profile == "r5_v1" and (not clip.hook_scene_id or not clip.outro_scene_id):
            raise ValueError(f"{clip.id}: R5 clip requires hook_scene_id and outro_scene_id")
        for role, scene_id, max_seconds in (("hook", clip.hook_scene_id, 5), ("outro", clip.outro_scene_id, 8)):
            if scene_id is None:
                continue
            scene = next(scene for scene in scenes if scene.id == scene_id)
            if storyboard.quality_profile == "r5_v1" and scene.clip_only != clip.id:
                raise ValueError(f"{clip.id}: R5 {role} requires clip_only={clip.id}")
            if scene.clip_only is not None:
                # The cap is on the spoken line; retiming adds the fixed scene pad after it.
                if scene.duration_frames > max_seconds * FPS + SCENE_PAD_FRAMES:
                    raise ValueError(f"{clip.id}: clip-only {role} exceeds {max_seconds}s")
                if script is not None:
                    line = next(line for line in script.lines if line.id == scene.script_line_id)
                    if line.purpose != f"clip_{role}":
                        raise ValueError(f"{clip.id}: {role} requires clip_{role} script purpose")
        try:
            vertical_clip_storyboard(storyboard, scenes)
        except ValueError as error:
            subjects = ", ".join(
                f"{scene.id}={scene.anatomy.subject if scene.anatomy else 'không có anatomy'}"
                for scene in scenes
            )
            reason = str(error)
            if "vertical_clip requires at least 2 anatomy.subject values" in reason:
                reason = (
                    "clip dọc cần chọn khoảng cảnh có ít nhất 2 anatomy.subject khác nhau "
                    "(hoặc có ít hơn 2 cảnh cơ chế)"
                )
            raise ValueError(f"{clip.id}: {reason}; chủ thể từng cảnh: {subjects}") from error
        content_scenes = [
            scene for scene in scenes
            if scene.id not in {clip.hook_scene_id, clip.outro_scene_id}
        ]
        if not content_scenes or sum(scene.duration_frames for scene in content_scenes) <= 0:
            raise IncidentError(
                Incident(
                    revision="",
                    station="storyboard_design",
                    code="clip.empty_content",
                    target=Target(file="storyboard/storyboard.yaml", clip=clip.id),
                    input_hash="",
                    klass="deterministic_data",
                    message=f"{clip.id}: clip requires non-empty content outside hook and outro",
                )
            )
        frames = sum(scene.duration_frames for scene in scenes) + CTA_FRAMES
        if frames > max_frames:
            if max_frames == MAX_CLIP_FRAMES:
                raise IncidentError(
                    Incident(
                        revision="",
                        station="storyboard_design",
                        code="clip.duration_exceeded",
                        target=Target(
                            file="storyboard/storyboard.yaml",
                            clip=clip.id,
                            field="duration_frames",
                        ),
                        input_hash="",
                        klass="deterministic_data",
                        message=(
                            f"{clip.id}: duration {frames} frames exceeds maximum "
                            f"{MAX_CLIP_FRAMES} frames (including {CTA_FRAMES} CTA frames)"
                        ),
                    )
                )
            raise ValueError(
                f"{clip.id}: duration {frames} frames must be between "
                f"{min_frames} and {max_frames}"
            )
        if min_frames > 0 and frames < min_frames:
            raise ValueError(
                f"{clip.id}: duration {frames} frames must be between "
                f"{min_frames} and {max_frames}"
            )
        _validate_claims(scenes, claims, clip.id)
        resolved[clip.id] = scenes
    return resolved


def _validate_claims(scenes: Sequence[Scene], claims: Mapping[str, EvidenceClaim], label: str) -> None:
    present = {scene.claim_id for scene in scenes if scene.claim_id}
    for claim_id in sorted(present):
        claim = claims.get(claim_id)
        if claim is None:
            raise ValueError(f"{label}: claim {claim_id} is not in the ledger")
        for caveat_id in claim.caveat_claim_ids:
            if caveat_id not in claims:
                raise ValueError(f"{label}: caveat {caveat_id} of claim {claim_id} is not in the ledger")
            if caveat_id not in present:
                raise ValueError(f"{label}: claim {claim_id} requires caveat {caveat_id} in the clip")
