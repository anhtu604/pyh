"""Resolve R5 anchors and measure half-open frame intervals without touching sources.

Phrase anchors denote the onset of the COMPLETE phrase for both boundaries, so
adjacent shots can share an anchor. Runtime estimation is explicit and never
serialized back into the approved storyboard. Semantic/pixel review stays pending.
"""
from __future__ import annotations

import itertools
import re
from collections.abc import Callable
from dataclasses import dataclass
from math import ceil
from typing import Any

from pydantic import Field

from healthvideo.audio.align import normalize_word
from healthvideo.domain.format_profile import is_vertical_format
from healthvideo.domain.long_form import long_form_storyboard
from healthvideo.domain.quality_standards import (
    D1_MAX_TEXT_PERCENT,
    D1_MAX_TEXT_SECONDS,
    D2_ACTION_STEP_SECONDS,
    D2_LONG_SHOT_MIN_STEPS,
    D2_LONG_SHOT_SECONDS,
    D2_MECHANISM_MEDIAN_SECONDS,
    D2_STORY_MEDIAN_SECONDS,
    D2_STORY_P90_MAX_SECONDS,
    FrameInterval,
    QualityReport,
    QualityShotInterval,
    QualitySourceInterval,
    R5Anchor,
    R5Contract,
    ResolvedR5Action,
    ResolvedR5Shot,
    ResolvedR5TextWindow,
    ShotStatistics,
    board_topic_domains,
    scene_anatomy_topic_findings,
    select_reference_distribution_mode,
)
from healthvideo.domain.storyboard import CaptionWord, Scene, Storyboard
from healthvideo.workflows import incidents


class R5RuntimeStoryboard(Storyboard):
    """Transient timing provenance, local to R5; never write this to a revision.

    Pass estimated=True explicitly before resolving estimated timing. A plain
    Storyboard requires scene-local word alignment, even when anchors use only
    scene boundaries. This prevents missing alignment from becoming an estimate.
    """

    estimated: bool = Field(default=False, strict=True)


@dataclass(frozen=True)
class _Issue:
    text: str
    scenes: tuple[str, ...]
    message: str
    shot: str | None = None
    global_scope: bool = False
    rule: str = "r5.shot_resolution"

    def data(self) -> dict:
        return {'scenes': list(self.scenes), 'shot': self.shot,
                'message': self.message, 'global': self.global_scope, 'rule': self.rule}


def _issue(scene: Scene, shot: str, start: int, end: int, message: str, *,
           rule: str = "r5.shot_resolution") -> _Issue:
    text = f"Scene {scene.id} shot {shot} frame [{start},{end}): {message}; owner=storyboard_director"
    return _Issue(text, (scene.id,), message, shot if shot != '*' else None, rule=rule)


def _estimated_words(board: Storyboard) -> dict[str, tuple[CaptionWord, ...]]:
    """Estimate each shared line once, then slice by the retimed scene boundaries."""
    result = {}
    groups: list[list[Scene]] = []
    for scene in board.scenes:
        if groups and scene.script_line_id is not None and groups[-1][0].script_line_id == scene.script_line_id:
            groups[-1].append(scene)
        else:
            groups.append([scene])
    for group in groups:
        narrations = [s.narration for s in group]
        text = narrations[0] if len(set(narrations)) == 1 else " ".join(narrations)
        tokens = text.split()
        total = sum(s.duration_frames for s in group)
        words = [CaptionWord(text=t, start_frame=round(i*total/len(tokens)),
                             end_frame=round((i+1)*total/len(tokens)))
                 for i, t in enumerate(tokens)]
        offset = 0
        for scene in group:
            result[scene.id] = tuple(CaptionWord(text=w.text,
                start_frame=max(0, w.start_frame-offset),
                end_frame=min(scene.duration_frames, w.end_frame-offset))
                for w in words if w.end_frame > offset and w.start_frame < offset+scene.duration_frames)
            offset += scene.duration_frames
    return result


def _anchor(anchor: R5Anchor, scene: Scene, words: tuple[CaptionWord, ...]) -> int:
    if anchor.kind == "scene_start":
        return 0
    if anchor.kind == "scene_end":
        return scene.duration_frames
    if anchor.line_id != scene.script_line_id:
        raise ValueError(f"anchor line {anchor.line_id} outside scene line {scene.script_line_id}")
    tokens = [normalize_word(t) for t in anchor.phrase.split()]
    normalized = [normalize_word(w.text) for w in words]
    matches = [i for i in range(len(words)-len(tokens)+1)
               if normalized[i:i+len(tokens)] == tokens]
    if len(matches) != 1:
        raise ValueError(f"anchor {anchor.phrase!r} requires exactly one complete match, found {len(matches)}")
    selected = words[matches[0]:matches[0]+len(tokens)]
    # Forced alignment rounds very short words to 0 frames; only scene containment matters here.
    if any(not 0 <= w.start_frame <= w.end_frame <= scene.duration_frames for w in selected):
        raise ValueError(f"anchor {anchor.phrase!r} outside scene")
    return selected[0].start_frame


def _resolve(board: Storyboard) -> tuple[Storyboard, list[_Issue]]:
    estimated = getattr(board, "estimated", False)
    estimates = _estimated_words(board) if estimated else {}
    scenes, issues, ids = [], [], set()
    cursor = 0
    for scene in board.scenes:
        clip_only = board.format_profile == "youtube_long" and scene.clip_only is not None
        expected_start = 0 if clip_only else cursor
        if scene.start_frame != expected_start or scene.duration_frames <= 0:
            issues.append(_issue(scene, "*", scene.start_frame, cursor, "scene gap/overlap or invalid duration"))
        if not clip_only:
            cursor = scene.start_frame+scene.duration_frames
        if scene.visual == "anatomy_3d":
            scenes.append(scene.model_copy(update={"resolved_shots": ()}))
            continue
        words = estimates.get(scene.id, scene.words)
        if not estimated and scene.script_line_id is not None and not words:
            issues.append(_issue(scene, "*", 0, scene.duration_frames, "missing word alignment; estimate must be explicit"))
        if any(a.start_frame > b.start_frame for a, b in itertools.pairwise(words)):
            issues.append(_issue(scene, "*", 0, scene.duration_frames, "word alignment must be ordered"))
        resolved = []
        end = 0
        if not scene.shots:
            issues.append(_issue(scene, "*", 0, scene.duration_frames, "missing R5 shots"))
        for shot in scene.shots:
            if shot.id in ids:
                issues.append(_issue(scene, shot.id, 0, scene.duration_frames, "duplicate shot ID"))
            ids.add(shot.id)
            try:
                start, stop = _anchor(shot.start, scene, words), _anchor(shot.end, scene, words)
                if start != end:
                    issues.append(_issue(scene, shot.id, end, start, "shot gap/overlap"))
                actions, windows = [], []
                for items, target, cls in ((shot.actions, actions, ResolvedR5Action),
                                           (shot.text_windows, windows, ResolvedR5TextWindow)):
                    for item in items:
                        try:
                            first, last = _anchor(item.start, scene, words), _anchor(item.end, scene, words)
                            target.append(cls(**item.model_dump(exclude={"start", "end"}),
                                              start_frame=first, end_frame=last))
                        except ValueError as error:
                            issues.append(_issue(scene, shot.id, start, stop, str(error)))
                resolved.append(ResolvedR5Shot(**shot.model_dump(exclude={"start", "end", "actions", "text_windows"}),
                    start_frame=start, end_frame=stop, actions=tuple(actions), text_windows=tuple(windows)))
                end = stop
            except ValueError as error:
                issues.append(_issue(scene, shot.id, end, scene.duration_frames, str(error)))
        if end != scene.duration_frames:
            issues.append(_issue(scene, scene.shots[-1].id if scene.shots else "*", end,
                                 scene.duration_frames, "shots must cover scene end"))
            resolved_tuple = tuple(resolved)
        else:
            resolved_tuple = _rebalance_credit_card_shots(scene, tuple(resolved))
        scenes.append(scene.model_copy(update={"resolved_shots": resolved_tuple}))
    return board.model_copy(update={"scenes": tuple(scenes)}), issues


def resolve_r5_shots(board: Storyboard) -> Storyboard:
    """Return a runtime copy; collect every resolvable scene/shot error before raising."""
    if board.quality_profile is None:
        return board
    result, issues = _resolve(board)
    if issues:
        first = issues[0]
        raise incidents.validation_error(
            'produce', 'r5.shot_resolution',
            incidents.Target(file='storyboard/storyboard.yaml', scene=first.scenes[0], shot=first.shot),
            "R5 shot resolution failed:\n" + "\n".join(issue.text for issue in issues),
            details={'findings': [issue.data() for issue in issues]},
        )
    return result


def _statistics(durations: list[int]) -> ShotStatistics:
    values = sorted(durations)
    def rank(fraction: float) -> float | None:
        return values[ceil(len(values)*fraction)-1]/30 if values else None
    return ShotStatistics(count=len(values), median_seconds=rank(.5), p90_seconds=rank(.9))


def causal_actions(shot: ResolvedR5Shot) -> tuple[ResolvedR5Action, ...]:
    """Count authored state transitions once, excluding declared background motion.

    This structural filter is not a medical/visual judgment. A critic still has
    to verify that these distinct transitions are actually visible and causal.
    """
    seen, result = set(), []
    for action in sorted(shot.actions, key=lambda a: a.start_frame):
        identity = tuple(" ".join(v.lower().split()) for v in
                         (action.actor, action.compartment, action.change, action.outcome))
        background = {"background", "background motion", "nền", "chuyển động nền"}
        if identity[0] in background or identity[1] in background or identity[2] == identity[3]:
            continue
        if identity not in seen:
            result.append(action)
            seen.add(identity)
    return tuple(result)


_NON_ANATOMY_ILLUSTRATION_PREFIX = "assets/illustrations/"
_BRAND_ASSET_PREFIX = "assets/brand/"
_FALLBACK_KEYPOINT_ILLUSTRATION_PATHS = frozenset({
    "assets/illustrations/medical-literature-stack.png",
})
_SAFE_RELATIVE_ASSET_PATH_RE = re.compile(
    r"^(?!\.?/?$)(?![A-Za-z]:)(?!/)(?!.*\\)(?!.*(?:^|/)\.\.(?:/|$))[^\s:]+$"
)
_SCALE_CHAIN_KEYPOINT_RE = re.compile(
    r"(chưa chặn được mất cân|đánh giá thêm|chăm sóc suy mòn.*chuyển hóa.*triệu chứng|triệu chứng cản ăn)",
    re.IGNORECASE,
)
_MIN_PRESENTATION_PAGE_FRAMES = 240
_MAX_PRESENTATION_PAGE_FRAMES = 780
_MAX_SPLIT_PAGE_FRAMES = 740
_MAX_LINES_LIST_16X9 = 5
_MAX_LINES_SPLIT_16X9 = 4
_MAX_LINES_LIST_9X16 = 4
_MAX_LINES_SPLIT_9X16 = 3

# Mirror of video/src/components/r5/CreditCard.tsx + video/src/scenes/R5ShotScene.tsx (FX.20).
CREDIT_MIN_READ_SECONDS = 3.5
CREDIT_MAX_READ_SECONDS = float(D1_MAX_TEXT_SECONDS)
CREDIT_BASE_SETTLE_SECONDS = 1.0
CREDIT_WORDS_PER_SECOND = 5.0
CREDIT_FALLBACK_WORDS_PER_ASSET = 6
CREDIT_MIN_ADJACENT_SHOT_FRAMES = 30
R5_BRAND_OUTRO_MIN_HOLD_FRAMES = 60
R5_BRAND_OUTRO_PREFERRED_HOLD_FRAMES = 90
R5_BRAND_OUTRO_FADE_FRAMES = 10


def count_credit_card_words(shot: ResolvedR5Shot) -> int:
    """Count readable words on a CreditCard shot (mirrors CreditCard.tsx:countCreditCardWords)."""
    credit_text = " ".join(
        w.text.strip() for w in shot.text_windows if w.kind == "credit" and w.text.strip()
    )
    if credit_text:
        return len(credit_text.split())
    return min(len(set(shot.asset_paths)), 3) * CREDIT_FALLBACK_WORDS_PER_ASSET


def compute_credit_min_duration_frames(shot: ResolvedR5Shot, fps: int = 30) -> int:
    """Minimum reading duration in frames for a CreditCard shot (mirrors CreditCard.tsx)."""
    words = count_credit_card_words(shot)
    seconds = max(
        CREDIT_MIN_READ_SECONDS,
        min(CREDIT_MAX_READ_SECONDS, CREDIT_BASE_SETTLE_SECONDS + words / CREDIT_WORDS_PER_SECOND),
    )
    return ceil(seconds * fps)


def _brand_outro_start_frame(duration_frames: int, shots: tuple[ResolvedR5Shot, ...]) -> int:
    safe_duration = max(1, int(duration_frames))
    if safe_duration >= 150:
        hold = R5_BRAND_OUTRO_PREFERRED_HOLD_FRAMES
    elif safe_duration >= 100:
        hold = R5_BRAND_OUTRO_MIN_HOLD_FRAMES + R5_BRAND_OUTRO_FADE_FRAMES
    else:
        hold = min(safe_duration, R5_BRAND_OUTRO_MIN_HOLD_FRAMES)
    if shots and hold > R5_BRAND_OUTRO_MIN_HOLD_FRAMES:
        credit_index = next((i for i, s in enumerate(shots) if s.component == "CreditCard"), -1)
        if credit_index >= 0:
            min_pre = sum(
                min(max(1, s.end_frame - s.start_frame), CREDIT_MIN_ADJACENT_SHOT_FRAMES)
                for s in shots[:credit_index]
            )
            needed_before_brand = min_pre + compute_credit_min_duration_frames(shots[credit_index])
            if safe_duration - hold < needed_before_brand:
                hold = max(R5_BRAND_OUTRO_MIN_HOLD_FRAMES, safe_duration - needed_before_brand)
    return max(0, safe_duration - hold)


def _clamp_interval_to_shot(item: Any, shot_start: int, shot_end: int) -> Any:
    orig_dur = max(1, item.end_frame - item.start_frame)
    start = max(shot_start, min(shot_end - 1, item.start_frame))
    end = max(start + 1, min(shot_end, max(item.end_frame, start + min(orig_dur, shot_end - start))))
    return item.model_copy(update={"start_frame": start, "end_frame": end})


def _rebalance_credit_card_shots(
    scene: Scene,
    shots: tuple[ResolvedR5Shot, ...],
) -> tuple[ResolvedR5Shot, ...]:
    """Mirror R5ShotScene.tsx:rebalanceCreditCardShots without extending scene duration."""
    if len(shots) < 2:
        return shots
    credit_indices = [i for i, s in enumerate(shots) if s.component == "CreditCard"]
    if not credit_indices:
        return shots
    is_brand_outro = scene.visual == "brand_outro"
    duration_frames = scene.duration_frames
    brand_start = _brand_outro_start_frame(duration_frames, shots) if is_brand_outro else duration_frames
    durations = [max(1, s.end_frame - s.start_frame) for s in shots]
    min_preserved = [min(d, CREDIT_MIN_ADJACENT_SHOT_FRAMES) for d in durations]

    for ci in credit_indices:
        start_before = sum(durations[:ci])
        end_before = start_before + durations[ci]
        visible_end = min(end_before, brand_start) if is_brand_outro else end_before
        min_needed = compute_credit_min_duration_frames(shots[ci])
        current_visible = max(0, visible_end - start_before)
        deficit = max(0, min_needed - current_visible)
        if deficit == 0:
            continue
        for j in range(ci - 1, -1, -1):
            if deficit <= 0:
                break
            if shots[j].component == "CreditCard":
                continue
            spare = max(0, durations[j] - min_preserved[j])
            if spare == 0:
                continue
            take = min(spare, deficit)
            durations[j] -= take
            durations[ci] += take
            deficit -= take
        if deficit > 0 and (not is_brand_outro or end_before < brand_start):
            cap_after = max(0, brand_start - end_before) if is_brand_outro else deficit
            borrow_after = min(deficit, cap_after)
            for j in range(ci + 1, len(shots)):
                if borrow_after <= 0:
                    break
                if shots[j].component == "CreditCard":
                    continue
                spare = max(0, durations[j] - min_preserved[j])
                if spare == 0:
                    continue
                take = min(spare, borrow_after)
                durations[j] -= take
                durations[ci] += take
                borrow_after -= take

    cursor = 0
    rebuilt: list[ResolvedR5Shot] = []
    max_credit_frames = D1_MAX_TEXT_SECONDS * 30
    for idx, shot in enumerate(shots):
        new_start = cursor
        new_end = duration_frames if idx == len(shots) - 1 else cursor + durations[idx]
        cursor = new_end
        if new_start == shot.start_frame and new_end == shot.end_frame:
            rebuilt.append(shot)
            continue
        is_credit = shot.component == "CreditCard"
        credit_visible_end = (
            max(new_start + 1, min(new_end, brand_start)) if is_credit and is_brand_outro else new_end
        )
        new_actions = tuple(_clamp_interval_to_shot(a, new_start, new_end) for a in shot.actions)
        new_windows = tuple(
            w.model_copy(
                update={
                    "start_frame": new_start,
                    "end_frame": max(new_start + 1, min(credit_visible_end, new_start + max_credit_frames)),
                }
            )
            if is_credit and w.kind == "credit"
            else _clamp_interval_to_shot(w, new_start, new_end)
            for w in shot.text_windows
        )
        rebuilt.append(
            shot.model_copy(
                update={
                    "start_frame": new_start,
                    "end_frame": new_end,
                    "actions": new_actions,
                    "text_windows": new_windows,
                }
            )
        )
    return tuple(rebuilt)


@dataclass(frozen=True)
class ScreenTextSegment:
    """A text-only screen segment counted toward render-aware D1."""

    kind: str
    scenes: tuple[str, ...]
    start_frame: int
    end_frame: int

    @property
    def duration_frames(self) -> int:
        return self.end_frame - self.start_frame


@dataclass(frozen=True)
class _PageableChunk:
    scene: Scene
    shots: tuple[ResolvedR5Shot, ...]
    start_frame: int
    end_frame: int
    duration_frames: int
    block_id: str | None
    is_block_takeaway: bool
    fresh_illustration_path: str | None


def _compute_repeated_illustration_map(scenes: tuple[Scene, ...]) -> dict[str, set[str]]:
    """Mirror video/src/scenes/R5ShotScene.tsx:computeRepeatedIllustrationMap."""
    seen: set[str] = set()
    suppressed: dict[str, set[str]] = {}
    for scene in scenes:
        scene_illus: list[str] = []
        for shot in scene.resolved_shots:
            for path in shot.asset_paths:
                if path.startswith(_NON_ANATOMY_ILLUSTRATION_PREFIX) and path not in scene_illus:
                    scene_illus.append(path)
        for asset in scene.visual_assets:
            if asset.path.startswith(_NON_ANATOMY_ILLUSTRATION_PREFIX) and asset.path not in scene_illus:
                scene_illus.append(asset.path)
        repeats = {path for path in scene_illus if path in seen}
        if repeats:
            suppressed[scene.id] = repeats
        seen.update(scene_illus)
    return suppressed


def _is_scale_chain_keypoint(scene: Scene, shot: ResolvedR5Shot) -> bool:
    """Mirror video/src/scenes/R5ShotScene.tsx:selectScaleChainPresentation key_point_card branch."""
    subject = scene.anatomy.subject if scene.anatomy is not None else None
    has_scale_bar = any(w.kind == "scale_bar" for w in shot.text_windows)
    combined = " ".join(f"{scene.on_screen_text or ''} {scene.narration}".split())
    return (
        not has_scale_bar
        and subject in {"muscle_tumor_amino_acid_balance", "muscle_protein_turnover"}
        and bool(_SCALE_CHAIN_KEYPOINT_RE.search(combined))
    )


def _is_licensed_non_illustration_path(path: str) -> bool:
    return bool(
        path
        and path == path.strip()
        and _SAFE_RELATIVE_ASSET_PATH_RE.match(path)
        and not path.startswith(_NON_ANATOMY_ILLUSTRATION_PREFIX)
        and not path.startswith(_BRAND_ASSET_PREFIX)
    )


def _has_licensed_non_illustration_asset(scene: Scene, shot: ResolvedR5Shot) -> bool:
    if any(_is_licensed_non_illustration_path(path) for path in shot.asset_paths):
        return True
    has_shot_illus = any(path.startswith(_NON_ANATOMY_ILLUSTRATION_PREFIX) for path in shot.asset_paths)
    if not has_shot_illus:
        return any(
            asset.role in {"whiteboard", "illustration"} and _is_licensed_non_illustration_path(asset.path)
            for asset in scene.visual_assets
        )
    return False


def _is_pageable_r5_shot(scene: Scene, shot: ResolvedR5Shot) -> bool:
    """Mirror video/src/components/r5/presentationPages.ts:isPageableR5Shot."""
    if scene.visual in {"anatomy_3d", "brand_outro"}:
        return False
    if shot.component in {"ZoomChain", "VnLabSheet", "CreditCard", "R5LiverLeakSignature", "MythOpener"}:
        return False
    if shot.component == "ScaleChain":
        return _is_scale_chain_keypoint(scene, shot)
    if shot.component == "ReferenceDistribution":
        mode = select_reference_distribution_mode(
            scene.on_screen_text,
            (w.text for w in shot.text_windows),
            scene.narration,
        )
        return mode == "key_point_card"
    if shot.component in {"StoryShot", "TakeawayCard"}:
        return not _has_licensed_non_illustration_asset(scene, shot)
    return False


def _get_shot_illustration_path(
    scene: Scene,
    shot: ResolvedR5Shot,
    *,
    allow_illustration_role: bool = False,
) -> str | None:
    for path in shot.asset_paths:
        if path.startswith(_NON_ANATOMY_ILLUSTRATION_PREFIX):
            return path
    roles = {"whiteboard", "illustration"} if allow_illustration_role else {"whiteboard"}
    for asset in scene.visual_assets:
        if asset.role in roles and asset.path.startswith(_NON_ANATOMY_ILLUSTRATION_PREFIX):
            return asset.path
    return None


def _is_fresh_illustration(
    path: str | None,
    suppressed_for_scene: set[str],
) -> bool:
    return bool(
        path
        and path == path.strip()
        and _SAFE_RELATIVE_ASSET_PATH_RE.match(path)
        and path not in _FALLBACK_KEYPOINT_ILLUSTRATION_PATHS
        and path not in suppressed_for_scene
    )


def _pick_chunk_fresh_illustration(
    scene: Scene,
    shots: tuple[ResolvedR5Shot, ...],
    suppressed_by_scene: dict[str, set[str]],
) -> str | None:
    sup = suppressed_by_scene.get(scene.id, set())
    for shot in shots:
        path = _get_shot_illustration_path(scene, shot)
        if _is_fresh_illustration(path, sup):
            return path
    return None


def _resolve_scene_block(
    scene: Scene,
    shots: tuple[ResolvedR5Shot, ...],
    contract: R5Contract | None,
) -> tuple[str | None, bool]:
    if contract is None or not contract.blocks:
        return None, False
    block = (
        next((b for b in contract.blocks if scene.script_line_id and scene.script_line_id in b.line_ids), None)
        if scene.script_line_id
        else None
    )
    if block is None:
        qids = {qid for shot in shots for qid in shot.question_ids}
        block = next((b for b in contract.blocks if any(q in qids for q in b.question_ids)), None)
    if block is None:
        return None, False
    return block.id, bool(scene.script_line_id and block.takeaway_line_id == scene.script_line_id)


def _estimate_chunk_line_cost(chunk: _PageableChunk) -> int:
    has_on_screen = bool((chunk.scene.on_screen_text or "").strip())
    tw_count = sum(
        1
        for shot in chunk.shots
        for w in shot.text_windows
        if w.kind in {"question", "takeaway"}
    )
    return max(1, min(2, (1 if has_on_screen else 0) + (1 if tw_count > 0 else 0)))


def _choose_page_illustration(chunks: list[_PageableChunk]) -> str | None:
    best: _PageableChunk | None = None
    for chunk in chunks:
        if not chunk.fresh_illustration_path:
            continue
        if best is None or chunk.duration_frames > best.duration_frames:
            best = chunk
    return best.fresh_illustration_path if best is not None else None


def _partition_presentation_layout(
    resolved: Storyboard,
    denominator: int,
    *,
    merge_fits: Callable[[list[_PageableChunk]], bool] | None = None,
) -> tuple[list[tuple], list[ScreenTextSegment]]:
    """Mirror presentationPages.ts + R5ShotScene.tsx to partition layout and collect text-only screen segments.

    Screen-based D1 definition:
    - Counted as text-only: full-frame list PresentationPages (no illustration),
      standalone/suppressed TakeawayCard and StoryShot KeyPointCard fallbacks,
      ReferenceDistribution shots rendered as key_point_card, ScaleChain shots
      falling back to key_point_card, VnLabSheet large-text windows, and
      large-text windows on ScaleChain shots without an anatomy diagram.
    - Not counted as text-only: split PresentationPages with a fresh illustration
      (~45% width), ReferenceDistribution forest_plot / venn_overlap / distribution
      charts, ScaleChain with an anatomy diagram, ZoomChain, R5LiverLeakSignature,
      CreditCard (mandatory copyright/license attribution, not text substituting
      for a visual; credit text windows remain capped at D1_MAX_TEXT_SECONDS),
      StoryShot/TakeawayCard displaying a fresh stage illustration, and anatomy_3d.
    """
    suppressed_by_scene = _compute_repeated_illustration_map(resolved.scenes)
    portrait = is_vertical_format(resolved.format_profile)
    max_lines_split = _MAX_LINES_SPLIT_9X16 if portrait else _MAX_LINES_SPLIT_16X9
    max_lines_list = _MAX_LINES_LIST_9X16 if portrait else _MAX_LINES_LIST_16X9

    # Step 1: Decompose scenes into anatomy3d, scene_slice, and pageable_chunk segments.
    raw_segments: list[tuple[str, object]] = []
    for scene in resolved.scenes:
        if scene.visual == "anatomy_3d" and scene.anatomy3d is not None:
            raw_segments.append(("anatomy3d", scene))
            continue
        shots = scene.resolved_shots
        if not shots:
            continue
        has_dedicated = scene.visual == "brand_outro" or any(
            sh.component == "ReferenceDistribution"
            and select_reference_distribution_mode(
                scene.on_screen_text,
                (w.text for w in sh.text_windows),
                scene.narration,
            )
            != "key_point_card"
            for sh in shots
        )
        if has_dedicated:
            raw_segments.append(("scene_slice", (scene, shots)))
            continue

        cursor = 0
        while cursor < len(shots):
            pageable = _is_pageable_r5_shot(scene, shots[cursor])
            end = cursor + 1
            while end < len(shots) and _is_pageable_r5_shot(scene, shots[end]) == pageable:
                end += 1
            run_shots = shots[cursor:end]
            whole = cursor == 0 and end == len(shots)
            sf = scene.start_frame if whole else scene.start_frame + run_shots[0].start_frame
            ef = (
                scene.start_frame + scene.duration_frames
                if whole
                else scene.start_frame + run_shots[-1].end_frame
            )
            if not pageable:
                raw_segments.append(("scene_slice", (scene, run_shots)))
            else:
                block_id, is_takeaway = _resolve_scene_block(scene, run_shots, resolved.r5_contract)
                raw_segments.append((
                    "pageable_chunk",
                    _PageableChunk(
                        scene=scene,
                        shots=run_shots,
                        start_frame=sf,
                        end_frame=ef,
                        duration_frames=ef - sf,
                        block_id=block_id,
                        is_block_takeaway=is_takeaway,
                        fresh_illustration_path=_pick_chunk_fresh_illustration(
                            scene, run_shots, suppressed_by_scene,
                        ),
                    ),
                ))
            cursor = end

    # Step 2: Partition contiguous pageable chunks into PresentationPages (split vs list)
    # and collect text-only screen segments.
    text_segments: list[ScreenTextSegment] = []

    def _emit_slice_shots(scene: Scene, slice_shots: tuple[ResolvedR5Shot, ...]) -> None:
        sup = suppressed_by_scene.get(scene.id, set())
        for sh in slice_shots:
            sf = scene.start_frame + sh.start_frame
            ef = scene.start_frame + sh.end_frame
            if not 0 <= sf < ef <= denominator:
                continue
            comp = sh.component
            if comp in {"ZoomChain", "R5LiverLeakSignature", "CreditCard", "MythOpener"}:
                # CreditCard displays mandatory license/source attribution rather than
                # text substituting for an illustration, so guaranteeing readable credit
                # duration (FX.20) must not inflate the D1 text-only screen fraction.
                # Per-window credit caps (<= D1_MAX_TEXT_SECONDS) and r5.in_scene_credit
                # still apply in measure_r5_quality / quality_standards.
                continue
            if comp == "ReferenceDistribution":
                mode = select_reference_distribution_mode(
                    scene.on_screen_text,
                    (w.text for w in sh.text_windows),
                    scene.narration,
                )
                if mode == "key_point_card":
                    text_segments.append(
                        ScreenTextSegment("slice:ReferenceDistribution(key_point_card)", (scene.id,), sf, ef)
                    )
                continue
            if comp == "ScaleChain":
                if _is_scale_chain_keypoint(scene, sh):
                    text_segments.append(
                        ScreenTextSegment("slice:ScaleChain(key_point_card)", (scene.id,), sf, ef)
                    )
                elif scene.anatomy is None:
                    # Tier-bar-only ScaleChain without an anatomy diagram still counts large-text windows.
                    for w in sh.text_windows:
                        if w.kind not in {"label", "scale_bar"}:
                            ws = scene.start_frame + w.start_frame
                            we = scene.start_frame + w.end_frame
                            if 0 <= ws < we <= denominator:
                                text_segments.append(ScreenTextSegment(f"window:{w.kind}", (scene.id,), ws, we))
                continue
            if comp == "VnLabSheet":
                for w in sh.text_windows:
                    if w.kind not in {"label", "scale_bar"}:
                        ws = scene.start_frame + w.start_frame
                        we = scene.start_frame + w.end_frame
                        if 0 <= ws < we <= denominator:
                            text_segments.append(ScreenTextSegment(f"window:{w.kind}", (scene.id,), ws, we))
                continue
            if comp in {"TakeawayCard", "StoryShot"}:
                illus_path = _get_shot_illustration_path(scene, sh, allow_illustration_role=True)
                has_fresh_illus = _is_fresh_illustration(illus_path, sup)
                has_non_illus_asset = any(
                    not ap.startswith(_NON_ANATOMY_ILLUSTRATION_PREFIX) for ap in sh.asset_paths
                ) or any(
                    a.role in {"whiteboard", "illustration"}
                    and not a.path.startswith(_NON_ANATOMY_ILLUSTRATION_PREFIX)
                    and _SAFE_RELATIVE_ASSET_PATH_RE.match(a.path)
                    for a in scene.visual_assets
                )
                if comp == "TakeawayCard":
                    if not (has_fresh_illus or has_non_illus_asset):
                        text_segments.append(ScreenTextSegment("slice:TakeawayCard", (scene.id,), sf, ef))
                elif not (has_fresh_illus or has_non_illus_asset):
                    text_segments.append(ScreenTextSegment("slice:StoryShot(suppressed)", (scene.id,), sf, ef))

    # 3D.52: ``out`` collects the timeline in render order so motion_estimate reuses
    # this exact partition without keeping a second copy of it.
    out: list[tuple] = []
    idx = 0
    while idx < len(raw_segments):
        kind, payload = raw_segments[idx]
        if kind == "anatomy3d":
            out.append(("anatomy3d", payload))
            idx += 1
            continue
        if kind == "scene_slice":
            scene, slice_shots = payload  # type: ignore[misc]
            out.append(("slice", scene, slice_shots))
            _emit_slice_shots(scene, slice_shots)
            idx += 1
            continue

        run: list[_PageableChunk] = [payload]  # type: ignore[list-item]
        nxt_idx = idx + 1
        while nxt_idx < len(raw_segments):
            nxt_kind, nxt_payload = raw_segments[nxt_idx]
            if nxt_kind != "pageable_chunk":
                break
            nxt_chunk: _PageableChunk = nxt_payload  # type: ignore[assignment]
            if nxt_chunk.block_id != run[0].block_id:
                break
            run.append(nxt_chunk)
            nxt_idx += 1

        if len(run) == 1 and len(run[0].shots) == 1:
            out.append(("slice", run[0].scene, run[0].shots))
            _emit_slice_shots(run[0].scene, run[0].shots)
            idx = nxt_idx
            continue

        group_start = 0
        while group_start < len(run):
            group = [run[group_start]]
            group_frames = run[group_start].duration_frames
            group_line_est = _estimate_chunk_line_cost(run[group_start])
            active_fresh = run[group_start].fresh_illustration_path
            group_end = group_start + 1

            while group_end < len(run):
                next_chunk = run[group_end]
                next_cost = _estimate_chunk_line_cost(next_chunk)
                current_split = bool(active_fresh or next_chunk.fresh_illustration_path)
                cap_lines = max_lines_split if current_split else max_lines_list
                cap_frames = _MAX_SPLIT_PAGE_FRAMES if current_split else _MAX_PRESENTATION_PAGE_FRAMES

                if group[-1].is_block_takeaway:
                    break

                # FX.20: Never merge across a scene boundary when both sides carry distinct fresh illustrations.
                if (
                    active_fresh
                    and next_chunk.fresh_illustration_path
                    and next_chunk.fresh_illustration_path != active_fresh
                ):
                    break

                is_next_trailing_short = (
                    next_chunk.duration_frames < _MIN_PRESENTATION_PAGE_FRAMES
                    and (next_chunk.is_block_takeaway or group_end == len(run) - 1)
                )

                if group_frames < _MIN_PRESENTATION_PAGE_FRAMES:
                    merged_fits = merge_fits is None or merge_fits([*group, next_chunk])
                    if (not merged_fits and len(group) >= 2 and not is_next_trailing_short) or (
                            group_line_est + next_cost > max(cap_lines, 4) and group_line_est >= 2):
                        break
                    group.append(next_chunk)
                    group_frames += next_chunk.duration_frames
                    group_line_est += next_cost
                    active_fresh = _choose_page_illustration(group)
                    group_end += 1
                    continue

                if (
                    is_next_trailing_short
                    and not next_chunk.fresh_illustration_path
                    and group_line_est <= cap_lines
                ):
                    group.append(next_chunk)
                    group_frames += next_chunk.duration_frames
                    if not next_chunk.is_block_takeaway:
                        group_line_est += next_cost
                    active_fresh = _choose_page_illustration(group)
                    group_end += 1
                    continue

                if merge_fits is not None and not merge_fits([*group, next_chunk]):
                    if sum(c.duration_frames for c in run[group_end:]) >= _MIN_PRESENTATION_PAGE_FRAMES:
                        break
                    group.append(next_chunk)
                    group_frames += next_chunk.duration_frames
                    group_line_est += next_cost
                    active_fresh = _choose_page_illustration(group)
                    group_end += 1
                    continue

                if next_chunk.fresh_illustration_path and next_chunk.fresh_illustration_path != active_fresh:
                    break

                chunk_after_next = run[group_end + 1] if group_end + 1 < len(run) else None
                if (
                    not active_fresh
                    and chunk_after_next is not None
                    and chunk_after_next.duration_frames < _MIN_PRESENTATION_PAGE_FRAMES
                    and not chunk_after_next.fresh_illustration_path
                    and not chunk_after_next.is_block_takeaway
                    and (group_end + 2 >= len(run) or bool(run[group_end + 2].fresh_illustration_path))
                    and next_chunk.duration_frames + chunk_after_next.duration_frames <= _MAX_PRESENTATION_PAGE_FRAMES
                ):
                    break

                if group_frames + next_chunk.duration_frames <= cap_frames and group_line_est + next_cost <= cap_lines:
                    group.append(next_chunk)
                    group_frames += next_chunk.duration_frames
                    group_line_est += next_cost
                    active_fresh = _choose_page_illustration(group)
                    group_end += 1
                    continue

                break

            is_unmerged_short_partial_scene = (
                len(group) == 1
                and group[0].duration_frames < _MIN_PRESENTATION_PAGE_FRAMES
                and (
                    group[0].start_frame != group[0].scene.start_frame
                    or group[0].end_frame != group[0].scene.start_frame + group[0].scene.duration_frames
                )
            )
            if is_unmerged_short_partial_scene:
                only = group[0]
                out.append(("slice", only.scene, only.shots))
                _emit_slice_shots(only.scene, only.shots)
                group_start = group_end
                continue

            page_illus = _choose_page_illustration(group)
            out.append(("page", tuple(group), max_lines_split if page_illus else max_lines_list))
            if page_illus is None:
                p_start = max(0, group[0].start_frame)
                p_end = min(denominator, group[-1].end_frame)
                if p_start < p_end:
                    text_segments.append(
                        ScreenTextSegment(
                            "page:list",
                            tuple(dict.fromkeys(c.scene.id for c in group)),
                            p_start,
                            p_end,
                        )
                    )
            group_start = group_end

        idx = nxt_idx

    return out, text_segments


def _screen_text_only_segments_from_resolved(
    resolved: Storyboard,
    denominator: int,
) -> list[ScreenTextSegment]:
    """Mirror presentationPages.ts + R5ShotScene.tsx to collect text-only screen segments."""
    return _partition_presentation_layout(resolved, denominator)[1]


def screen_text_only_segments(board: Storyboard) -> tuple[ScreenTextSegment, ...]:
    """Return text-only screen segments counted by render-aware D1 for ``board``."""
    long_board = long_form_storyboard(board)
    resolved, _issues = _resolve(long_board)
    denominator = sum(s.duration_frames for s in long_board.scenes)
    if denominator <= 0:
        return ()
    return tuple(_screen_text_only_segments_from_resolved(resolved, denominator))


def measure_r5_quality(board: Storyboard) -> QualityReport:
    """Measure the same frame contract before the gate and after measured speech.

    Screen-based D1 definition (15% cap unchanged):
    - Text-only frames counted in ``numerator_frames`` / ``text_union_intervals``:
      full-frame text-only PresentationPages (``list`` layout with no illustration),
      standalone/suppressed ``TakeawayCard`` and ``StoryShot`` (``KeyPointCard``
      fallback), ``ReferenceDistribution`` in ``key_point_card`` mode when not
      absorbed into a split page, ``ScaleChain`` falling back to ``key_point_card``,
      ``VnLabSheet`` large-text windows, and large-text windows on ``ScaleChain``
      shots lacking an anatomy diagram.
    - Visual-dominant or mandatory-attribution frames NOT counted as text-only:
      ``PresentationPage`` in ``split`` layout (~45% width fresh illustration),
      ``ReferenceDistribution`` in ``forest_plot`` / ``venn_overlap`` /
      ``distribution`` mode, ``ScaleChain`` with an anatomy diagram, ``ZoomChain``,
      ``R5LiverLeakSignature``, ``CreditCard`` (mandatory license attribution;
      credit text windows remain capped at ``D1_MAX_TEXT_SECONDS``),
      ``StoryShot`` / ``TakeawayCard`` with a fresh stage illustration, and
      ``anatomy_3d`` scenes.
    """
    board = long_form_storyboard(board)
    if board.quality_profile != "r5_v1":
        raise ValueError("R5 measurement requires quality_profile=r5_v1")
    resolved, issues = _resolve(board)
    denominator = sum(s.duration_frames for s in board.scenes)
    if denominator <= 0:
        raise ValueError("Scene * shot * frame [0,0): empty composition; owner=storyboard_director")
    from healthvideo.render.beats import visual_rhythm_qa

    sources, shots, groups = [], [], {"story": [], "mechanism": []}
    appearances: dict[tuple[str, str], list[tuple[int, int, Scene, str]]] = {}
    for scene in resolved.scenes:
        for finding in scene_anatomy_topic_findings(
                scene, topic_domains=board_topic_domains(resolved.scenes)):
            issues.append(
                _Issue(
                    f"Scene {scene.id} shot * frame [0,{scene.duration_frames}): "
                    f"{finding['message']}; owner=storyboard_director",
                    (scene.id,),
                    finding["message"],
                    None,
                    rule=finding["rule"],
                )
            )
        if scene.shots and scene.resolved_shots:
            try:
                visual_rhythm_qa(scene)
            except incidents.ValidationIncidentError as error:
                target = error.incident.target
                issues.append(_Issue(str(error), (scene.id,), str(error), target.shot, rule=error.incident.code))
        for shot in scene.resolved_shots:
            start, end = scene.start_frame+shot.start_frame, scene.start_frame+shot.end_frame
            if not 0 <= start < end <= denominator:
                issues.append(_issue(scene, shot.id, start, end, "shot outside composition",
                                     rule="r5.shot_outside_composition"))
                continue
            shots.append(QualityShotInterval(scene_id=scene.id, shot_id=shot.id, kind=shot.kind,
                                             start_frame=start, end_frame=end))
            if shot.kind in groups and shot.component != "MythOpener":
                groups[shot.kind].append(end-start)
            for window in shot.text_windows:
                if shot.component == "MythOpener":
                    continue
                sources.append(QualitySourceInterval(scene_id=scene.id, shot_id=shot.id, kind=window.kind,
                    start_frame=scene.start_frame+window.start_frame, end_frame=scene.start_frame+window.end_frame))
                if window.kind not in {"label", "scale_bar"}:
                    appearances.setdefault((window.kind, window.text), []).append((
                        scene.start_frame+window.start_frame, scene.start_frame+window.end_frame,
                        scene, shot.id))
                if window.kind not in {"label", "scale_bar"} and window.end_frame-window.start_frame > D1_MAX_TEXT_SECONDS*30:
                    issues.append(_issue(scene, shot.id, window.start_frame, window.end_frame,
                                         f"D1 {window.kind} exceeds {D1_MAX_TEXT_SECONDS}s",
                                         rule=f"r5.d1.window_duration.{window.kind}"))
            if shot.kind == "mechanism":
                actions = causal_actions(shot)
                if end-start > D2_LONG_SHOT_SECONDS*30 and (
                        not shot.long_shot_reason or len(actions) < D2_LONG_SHOT_MIN_STEPS):
                    issues.append(_issue(scene, shot.id, shot.start_frame, shot.end_frame,
                        f"D2 long shot needs reason and >= {D2_LONG_SHOT_MIN_STEPS} causal steps",
                        rule="r5.d2.long_shot"))
                for action in actions:
                    if not D2_ACTION_STEP_SECONDS[0]*30 <= action.end_frame-action.start_frame <= D2_ACTION_STEP_SECONDS[1]*30:
                        issues.append(_issue(scene, shot.id, action.start_frame, action.end_frame,
                                             f"D2 action step must last {D2_ACTION_STEP_SECONDS} seconds",
                                             rule="r5.d2.step_duration"))
                for first, last in itertools.pairwise(actions):
                    if not D2_ACTION_STEP_SECONDS[0]*30 <= last.start_frame-first.start_frame <= D2_ACTION_STEP_SECONDS[1]*30:
                        issues.append(_issue(scene, shot.id, first.start_frame, last.start_frame,
                                             f"D2 step onsets must be {D2_ACTION_STEP_SECONDS} seconds apart",
                                             rule="r5.d2.step_onsets"))
                changes = sorted({shot.start_frame, shot.end_frame, *(a.start_frame for a in actions)})
                for first, last in itertools.pairwise(changes):
                    if last-first > D2_ACTION_STEP_SECONDS[1]*30:
                        issues.append(_issue(scene, shot.id, first, last, "D2 causal action gap exceeds 6s",
                                             rule="r5.d2.causal_gap"))
    # A continuously visible card cannot reset its clock by splitting its data
    # into several overlapping/touching windows or adjacent shots/scenes.
    for intervals in appearances.values():
        first, last, owner, shot_id = -1, -1, None, ""
        for start, end, scene, current_id in sorted(intervals, key=lambda i: (i[0], i[1])):
            if start > last:
                first, last, owner, shot_id = start, end, scene, current_id
            else:
                last = max(last, end)
            if last-first > D1_MAX_TEXT_SECONDS*30:
                issues.append(_issue(owner, shot_id, first-owner.start_frame, last-owner.start_frame,
                                     f"D1 continuous text exceeds {D1_MAX_TEXT_SECONDS}s",
                                     rule="r5.d1.continuous_text"))
    union: list[FrameInterval] = []
    text_intervals = [
        FrameInterval(start_frame=seg.start_frame, end_frame=seg.end_frame)
        for seg in _screen_text_only_segments_from_resolved(resolved, denominator)
    ]
    for interval in sorted(text_intervals, key=lambda s: (s.start_frame, s.end_frame)):
        if union and interval.start_frame <= union[-1].end_frame:
            union[-1] = FrameInterval(start_frame=union[-1].start_frame,
                                     end_frame=max(union[-1].end_frame, interval.end_frame))
        else:
            union.append(FrameInterval(start_frame=interval.start_frame, end_frame=interval.end_frame))
    return QualityReport(estimated=getattr(board, "estimated", False), denominator_frames=denominator,
        numerator_frames=sum(i.end_frame-i.start_frame for i in union),
        shot_intervals=tuple(shots), source_intervals=tuple(sources), text_union_intervals=tuple(union),
        story=_statistics(groups["story"]), mechanism=_statistics(groups["mechanism"]), issues=tuple(issue.text for issue in issues),
        runtime_findings=tuple(issue.data() for issue in issues))


_D1_BREAKDOWN_MAX_SCENES = 12
_D1_BREAKDOWN_MAX_CHARS = 240


@dataclass(frozen=True)
class D1SceneContribution:
    """Text-only frame contribution for one scene overlapping ``text_union_intervals``."""

    scene_id: str
    text_frames: int
    scene_frames: int
    shot_ids: tuple[str, ...]


def d1_scene_contributions(report: QualityReport) -> tuple[D1SceneContribution, ...]:
    """Return scenes overlapping ``text_union_intervals`` sorted by text frames descending."""
    if not report.text_union_intervals or not report.shot_intervals:
        return ()
    scene_order: dict[str, int] = {}
    text_frames: dict[str, int] = {}
    scene_frames: dict[str, int] = {}
    contributing_shots: dict[str, list[str]] = {}
    for shot in report.shot_intervals:
        sid = shot.scene_id
        if sid not in scene_order:
            scene_order[sid] = len(scene_order)
        scene_frames[sid] = scene_frames.get(sid, 0) + (shot.end_frame - shot.start_frame)
        overlap = 0
        for interval in report.text_union_intervals:
            lo = max(shot.start_frame, interval.start_frame)
            hi = min(shot.end_frame, interval.end_frame)
            if hi > lo:
                overlap += hi - lo
        if overlap > 0:
            text_frames[sid] = text_frames.get(sid, 0) + overlap
            shots_for_scene = contributing_shots.setdefault(sid, [])
            if shot.shot_id not in shots_for_scene:
                shots_for_scene.append(shot.shot_id)
    rows = [
        D1SceneContribution(
            scene_id=sid,
            text_frames=frames,
            scene_frames=scene_frames[sid],
            shot_ids=tuple(contributing_shots[sid]),
        )
        for sid, frames in text_frames.items()
        if frames > 0
    ]
    rows.sort(key=lambda item: (-item.text_frames, scene_order[item.scene_id]))
    return tuple(rows)


def _format_d1_message(
    report: QualityReport,
    contributions: tuple[D1SceneContribution, ...],
) -> str:
    fps = report.fps
    pct = report.numerator_frames * 100 / report.denominator_frames
    total_s = report.numerator_frames / fps
    den_s = report.denominator_frames / fps
    cap_frames = (report.denominator_frames * D1_MAX_TEXT_PERCENT) // 100
    cap_s = cap_frames / fps
    trim_frames = max(1, report.numerator_frames - cap_frames)
    trim_s = ceil(trim_frames * 10 / fps) / 10

    parts: list[str] = []
    used = 0
    for idx, item in enumerate(contributions):
        token = f"{item.scene_id} {item.text_frames / fps:.1f}/{item.scene_frames / fps:.1f}s"
        projected = used + len(token) + (2 if parts else 0)
        if parts and (idx >= _D1_BREAKDOWN_MAX_SCENES or projected > _D1_BREAKDOWN_MAX_CHARS):
            parts.append(f"+{len(contributions) - idx} cảnh khác")
            break
        parts.append(token)
        used = projected
    breakdown = ", ".join(parts) if parts else "không xác định"
    return (
        f"D1 text {report.numerator_frames}/{report.denominator_frames} ({pct:.1f}%) exceeds "
        f"{D1_MAX_TEXT_PERCENT}% ({total_s:.1f}s/{den_s:.1f}s, trần {cap_s:.1f}s, "
        f"cần bớt >= {trim_s:.1f}s). "
        f"Cảnh góp chữ: {breakdown}. "
        "Cách sửa hợp lệ (không cắt lời đọc): thêm hình minh họa CHƯA dùng ở cảnh khác "
        "(hình lặp bị bỏ khi đếm D1), hoặc dùng sơ đồ giải phẫu có sẵn, ZoomChain, hay anatomy_3d"
    )


def validate_r5_quality(report: QualityReport, *, estimated: bool) -> None:
    """Raise one actionable packet; manual review remains a separate pending check."""
    issues = list(report.issues)
    findings = list(report.runtime_findings) if issues else []
    if report.estimated != estimated:
        issues.append("Scene * shot * frame [0,0): estimated provenance mismatch; owner=repair_engineer")
    location = ", ".join(f"{s.scene_id}/{s.shot_id}" for s in report.shot_intervals)
    prefix = f"Scene/shot {location} frame [0,{report.denominator_frames}): "
    if report.numerator_frames*100 > report.denominator_frames*D1_MAX_TEXT_PERCENT:
        contributions = d1_scene_contributions(report)
        if contributions:
            d1_scenes = tuple(item.scene_id for item in contributions)
            d1_location = ", ".join(
                f"{item.scene_id}/{shot_id}"
                for item in contributions
                for shot_id in item.shot_ids
            )
            d1_prefix = f"Scene/shot {d1_location} frame [0,{report.denominator_frames}): "
        else:
            d1_scenes = tuple(dict.fromkeys(s.scene_id for s in report.shot_intervals))
            d1_prefix = prefix
        message = _format_d1_message(report, contributions)
        issues.append(d1_prefix + message + "; owner=storyboard_director")
        findings.append(_Issue(issues[-1], d1_scenes, message, rule="r5.d1.text_fraction").data())
    for kind, bounds in (("story", D2_STORY_MEDIAN_SECONDS), ("mechanism", D2_MECHANISM_MEDIAN_SECONDS)):
        stats = getattr(report, kind)
        if stats.count and not bounds[0] <= stats.median_seconds <= bounds[1]:
            message = f"D2 {kind} median {stats.median_seconds}s outside {bounds}"
            issues.append(prefix + message + "; owner=storyboard_director")
            findings.append(_Issue(issues[-1], (), message, global_scope=True, rule=f"r5.d2.{kind}.median").data())
        if kind == "story" and stats.count and stats.p90_seconds > D2_STORY_P90_MAX_SECONDS:
            message = f"D2 story P90 exceeds {D2_STORY_P90_MAX_SECONDS}s"
            issues.append(prefix + message + "; owner=storyboard_director")
            findings.append(_Issue(issues[-1], (), message, global_scope=True, rule="r5.d2.story.p90").data())
    if issues:
        scenes = {scene for finding in findings for scene in finding['scenes']}
        shots = {finding['shot'] for finding in findings if finding['shot']}
        scene = next(iter(scenes)) if len(scenes) == 1 else None
        shot = next(iter(shots)) if scene and len(shots) == 1 else None
        actionable = report.estimated == estimated and len(findings) == len(issues)
        raise incidents.validation_error(
            'storyboard_design' if estimated else 'produce',
            'r5.presentation' if actionable else 'r5.quality',
            incidents.Target(file='storyboard/storyboard.yaml', scene=scene, shot=shot),
            "R5 quality failed (estimated=" + str(estimated) + "):\n" + "\n".join(issues),
            details={'findings': findings} if actionable else None,
        )
