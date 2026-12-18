"""Non-blocking storyboard direction linter (FX.39, explainer-video MIT rules).

All findings are advisory warnings (``severity="warn"``) and never block
storyboard submission or medical/video approval gates.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from healthvideo.domain.long_form import long_form_scenes
from healthvideo.domain.quality_standards import ResolvedR5Shot
from healthvideo.domain.storyboard import MECHANISM_VISUALS, Scene, Storyboard

DirectorSeverity = Literal["warn"]

FPS = 30
LONG_STATIC_MAX_SECONDS = 5.0
LONG_STATIC_MAX_FRAMES = int(LONG_STATIC_MAX_SECONDS * FPS)
TYPE_BUDGET_MAX_PARTS = 2

_OPENING_GREETING_RE = re.compile(
    r"^(?:xin chào|chào các bạn|chào mừng|hôm nay chúng ta)(?!\w)",
    re.IGNORECASE,
)
_TYPE_BUDGET_SPLIT_RE = re.compile(r"\r?\n|•|;| \| ")


@dataclass(frozen=True)
class DirectorIssue:
    """Single advisory direction warning detected on a storyboard scene."""

    scene_id: str
    rule: str
    message: str
    severity: DirectorSeverity = "warn"

    def to_dict(self) -> dict[str, str]:
        """Serialize issue to a plain JSON-compatible dictionary."""
        return {
            "scene_id": self.scene_id,
            "rule": self.rule,
            "message": self.message,
            "severity": self.severity,
        }


def _normalize_text(text: str | None) -> str:
    return " ".join((text or "").casefold().split())


def _split_on_screen_parts(text: str) -> list[str]:
    return [part.strip() for part in _TYPE_BUDGET_SPLIT_RE.split(text) if part.strip()]


def _has_takeaway_window(scene: Scene) -> bool:
    shots = scene.resolved_shots or scene.shots
    return any(
        window.kind == "takeaway"
        for shot in shots
        for window in shot.text_windows
    )


def _is_story_scene(scene: Scene) -> bool:
    if scene.visual == "brand_outro" or scene.visual in MECHANISM_VISUALS:
        return False
    shots = scene.resolved_shots or scene.shots
    if shots:
        if any(shot.component == "MythOpener" for shot in shots):
            return False
        return all(shot.kind == "story" for shot in shots)
    return scene.visual == "whiteboard"


def _has_visual_change_after_zero(scene: Scene) -> bool:
    for beat in scene.beats:
        if beat.start_frame is not None:
            if beat.start_frame > 0:
                return True
        elif isinstance(beat.at, str) or float(beat.at) > 0.0:
            return True
    if any(entrance.start_frame > 0 for entrance in scene.entrances):
        return True
    shots = scene.resolved_shots or scene.shots
    if len(shots) > 1:
        return True
    for shot in shots:
        if isinstance(shot, ResolvedR5Shot):
            if any(
                item.start_frame > shot.start_frame
                for item in (*shot.actions, *shot.text_windows)
            ):
                return True
        else:
            if any(
                item.start.kind == "phrase"
                for item in (*shot.actions, *shot.text_windows)
            ):
                return True
    return False


def lint_storyboard_direction(storyboard: Storyboard) -> list[DirectorIssue]:
    """Check advisory direction rules on ``storyboard`` and return warn-only issues."""
    issues: list[DirectorIssue] = []

    main_scenes = long_form_scenes(storyboard)
    if main_scenes:
        first = main_scenes[0]
        norm_title = _normalize_text(storyboard.title)
        norm_ost = _normalize_text(first.on_screen_text)
        norm_narration = _normalize_text(first.narration)
        same_as_title = bool(norm_title and norm_ost and norm_ost == norm_title)
        greeting_match = _OPENING_GREETING_RE.match(norm_narration)
        if same_as_title and greeting_match is not None:
            issues.append(
                DirectorIssue(
                    scene_id=first.id,
                    rule="title_card_opening",
                    message=(
                        "Cảnh mở đầu lặp nguyên tiêu đề video trong on_screen_text "
                        f"và bắt đầu lời đọc bằng lời chào ('{greeting_match.group(0)}'); "
                        "nên mở thẳng bằng hình hành động trong 0–3,5 giây đầu."
                    ),
                )
            )
        elif same_as_title:
            issues.append(
                DirectorIssue(
                    scene_id=first.id,
                    rule="title_card_opening",
                    message=(
                        "Cảnh mở đầu lặp nguyên tiêu đề video trong on_screen_text kiểu thẻ tiêu đề; "
                        "nên mở bằng hình có điểm căng thẳng trong 0–3,5 giây đầu."
                    ),
                )
            )
        elif greeting_match is not None:
            issues.append(
                DirectorIssue(
                    scene_id=first.id,
                    rule="title_card_opening",
                    message=(
                        f"Cảnh mở đầu bắt đầu bằng lời chào ('{greeting_match.group(0)}'); "
                        "nên vào thẳng hình mở đầu trong 0–3,5 giây đầu."
                    ),
                )
            )

    for scene in storyboard.scenes:
        if scene.on_screen_text:
            parts = _split_on_screen_parts(scene.on_screen_text)
            if len(parts) > TYPE_BUDGET_MAX_PARTS:
                issues.append(
                    DirectorIssue(
                        scene_id=scene.id,
                        rule="type_budget",
                        message=(
                            f"on_screen_text có {len(parts)} cụm/dòng (> {TYPE_BUDGET_MAX_PARTS}); "
                            "giữ tối đa 1 cụm hoặc con số chính kèm 1 dòng phụ ngắn."
                        ),
                    )
                )

        if (
            scene.visual != "brand_outro"
            and _has_takeaway_window(scene)
            and not scene.sfx
        ):
            issues.append(
                DirectorIssue(
                    scene_id=scene.id,
                    rule="punch_without_sfx",
                    message=(
                        "Cảnh có cửa sổ kết luận (takeaway) nhưng chưa gắn sfx; "
                        "cân nhắc thêm 1 âm gọn từ catalog (chime-warm hoặc tap-soft)."
                    ),
                )
            )

        if (
            _is_story_scene(scene)
            and scene.duration_frames > LONG_STATIC_MAX_FRAMES
            and not _has_visual_change_after_zero(scene)
        ):
            seconds = scene.duration_frames / FPS
            issues.append(
                DirectorIssue(
                    scene_id=scene.id,
                    rule="long_static",
                    message=(
                        f"Cảnh story dài {seconds:.1f}s (> {LONG_STATIC_MAX_SECONDS:.0f}s) "
                        "chưa có beat, entrance hay nhịp đổi hình sau 0s; cân nhắc tách nhịp "
                        "nếu lời đọc có ý mới (bỏ qua nếu giữ yên có chủ đích)."
                    ),
                )
            )

    return issues
