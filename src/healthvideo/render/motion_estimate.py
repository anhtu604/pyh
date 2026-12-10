"""Pre-render estimate of the measured motion QA (3D.52).

``render/motion_report.py`` measures whole-frame change after a ~13 minute render.
This module predicts the same report from a timed storyboard: it marks the 0.5 s
samples where the renderer is expected to change the frame (page line reveals,
page/shot transitions, animated components) and feeds that series into
``motion_report.build_motion_report`` so limits, thresholds and per-scene overlap
rules are exactly the measured ones. Calibration against real motion reports is in
``report-3d52.md``; the rules below are the calibrated ones, not guesses.
"""
from __future__ import annotations

import itertools
import math
import re
from collections.abc import Iterable, Sequence
from typing import Any

from healthvideo.domain.long_form import long_form_storyboard
from healthvideo.domain.storyboard import Scene, Storyboard
from healthvideo.render import motion_report
from healthvideo.render import quality as render_quality
from healthvideo.render.quality import (
    _MAX_LINES_LIST_9X16,
    _MAX_LINES_LIST_16X9,
    _MAX_LINES_SPLIT_9X16,
    _MAX_LINES_SPLIT_16X9,
    _MIN_PRESENTATION_PAGE_FRAMES,
    _choose_page_illustration,
    _PageableChunk,
)

FPS = 30
RULE = "r5.motion.static_estimate"
# Mirror of video/src/components/slowDrift.ts (a test keeps these equal to the TS file).
SLOW_DRIFT_MIN_SECONDS = 8
SLOW_DRIFT_SEGMENT_SECONDS = 8
SLOW_DRIFT_MAX_SCALE = 1.08
# 3D.54: Split PresentationPage illustration drift (continuous pan+zoom <= 10%, > 0.6 MAD).
PRESENTATION_DRIFT_MIN_SECONDS = 6
PRESENTATION_DRIFT_CYCLE_SECONDS = 10
PRESENTATION_DRIFT_MIN_SCALE = 1.05
PRESENTATION_DRIFT_MAX_SCALE = 1.10
PRESENTATION_DRIFT_PAN_X_PCT = 2.4
PRESENTATION_DRIFT_PAN_Y_PCT = 1.6
# Mirror of video/src/components/r5/presentationPageMetrics.ts (3D.54 build-up cadence).
PRESENTATION_MAX_STATIC_GAP_FRAMES = 135
PRESENTATION_BUILD_BEAT_RISE_FRAMES = 9
PRESENTATION_BUILD_BEAT_HOLD_FRAMES = 24
PRESENTATION_BUILD_BEAT_SETTLE_FRAMES = 15
PRESENTATION_BUILD_BEAT_TOTAL_FRAMES = 48
# Calibrated on real motion reports (report-3d52.md, sweep -0.4..+0.1 s): the
# measured change lands in the sample containing ``event - 0.2 s`` (ffmpeg fps=2
# sampling plus ease-out reveals); recall/false-alarm were best at -0.2/-0.3.
REVEAL_LEAD_S = -0.2
PAGE_LINE_SPACING_FRAMES = 24  # presentationPages.ts minimum spacing between reveals
LEGACY_ENTRANCE_MIN_CHARS = 12
# Seconds of visible entry animation after a shot cut, per R5ShotScene component.
# StoryShot slices and anatomy diagrams animate for the whole shot.
_ENTRY_S = {"ReferenceDistribution": 1.0, "VnLabSheet": 0.6, "ZoomChain": 1.0,
            "CreditCard": 1.1, "TakeawayCard": 2.4}
_ALWAYS_MOVING = frozenset({"StoryShot", "R5LiverLeakSignature"})
# Legacy (non-R5) scene visuals that animate for the whole scene.
_LEGACY_MOVING_VISUALS = frozenset({
    "anatomy_animation", "process_animation", "timelapse", "anatomy_3d", "brand_outro", "comparison",
})
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")


def _char_ratio(ch: str) -> float:
    """presentationPageMetrics.ts:charWidthRatio (Be Vietnam Pro ExtraBold)."""
    if ch == " ":
        return 0.28
    if ch in ".,:;!'|iIl\u00ed\u00ec\u1ec9\u0129\u1ecb\u00cd\u00cc\u1ec8\u0128\u1eca":
        return 0.34
    if ch in "jtfr1()[]/-\u2013":
        return 0.44
    if ch in "mwMW@%\u2014":
        return 0.88
    if ch.isupper():
        return 0.72
    return 0.62 if ch.isdigit() else 0.60


def _wrapped_lines(text: str, width: float, font: int) -> int:
    """presentationPageMetrics.ts:estimateWrappedLineCount (safety factor 1.07)."""
    max_w, space, lines, current = max(font * 2, width), 0.28 * font * 1.07, 1, 0.0
    for word in _norm(text).split(" ") if _norm(text) else ():
        w = sum(_char_ratio(c) for c in word) * font * 1.07
        if current and current + space + w <= max_w:
            current += space + w
            continue
        lines += 1 if current else 0
        extra = math.ceil(w / max_w) if w > max_w else 1
        lines += extra - 1
        current = w - (extra - 1) * max_w
    return max(1, lines)


def _page_fits(texts: Sequence[str], split: bool, footer: bool, portrait: bool) -> bool:
    """presentationPageMetrics.ts:doesPresentationPageFit for the 16:9 long video."""
    if portrait or not texts:
        return True
    n = len(texts)
    pick = (lambda a, b, c, d=None, e=None: a if n <= 2 else b if n == 3 else (c if split or d is None
            else d if n == 4 else e))
    font = pick(54, 50, 48) if split else pick(60, 54, 48, 50, 48)
    gap = pick(28, 20, 14) if split else pick(32, 24, 14, 16, 14)
    pad_y = pick(26, 18, 11) if split else pick(34, 24, 11, 15, 11)
    min_card = (148 if n <= 2 else 0) if split else pick(164, 124, 0)
    list_w = 892 if split else 1792
    text_w = max(120, list_w - 130)
    total = sum(max(min_card, max(44, math.ceil(_wrapped_lines(t, text_w, font) * font * 1.18)) + pad_y * 2 + 4)
                for t in texts) + gap * (n - 1)
    return total <= (618 if footer else 730)


def _norm(text: str | None) -> str:
    return " ".join((text or "").split())


def _dedup_key(text: str) -> str:
    import unicodedata

    raw = unicodedata.normalize("NFD", text)
    raw = "".join(ch for ch in raw if unicodedata.category(ch) != "Mn").replace("đ", "d").replace("Đ", "d")
    return " ".join(re.sub(r"[^\w]+", " ", raw.lower()).replace("_", " ").split())


def _is_duplicate(candidate: str, existing: Iterable[str]) -> bool:
    """Port of displayText.ts:isDuplicateOrNearDuplicateLine."""
    cand = _dedup_key(candidate)
    if not cand:
        return True
    cand_tokens = {t for t in cand.split() if len(t) >= 2}
    for prev in existing:
        prev_key = _dedup_key(prev)
        if not prev_key:
            continue
        if cand == prev_key:
            return True
        if min(len(cand), len(prev_key)) >= 16 and (cand in prev_key or prev_key in cand):
            return True
        prev_tokens = {t for t in prev_key.split() if len(t) >= 2}
        if len(cand_tokens) >= 3 and len(prev_tokens) >= 3:
            inter = len(cand_tokens & prev_tokens)
            union = len(cand_tokens | prev_tokens)
            overlap = inter / min(len(cand_tokens), len(prev_tokens))
            if (union and inter / union >= 0.72) or overlap >= 0.85 or (overlap >= 0.68 and inter >= 4):
                return True
    return False


def _complete(text: str) -> bool:
    """KeyPointCard.isCompleteKeyPoint: at least four word tokens."""
    return sum(1 for token in text.split() if re.search(r"\w", token)) >= 4


def _sentence_reveals(scene: Scene, start: int, end: int, sentences: Sequence[str]) -> list[int]:
    """Port of presentationPages.ts:alignSentenceRevealFrames (global frames)."""
    words = list(scene.words or ())
    local_start = max(0, start - scene.start_frame)
    local_end = max(local_start + 1, end - scene.start_frame)
    cursor = next((i for i, w in enumerate(words) if w.end_frame > local_start), 0)
    out: list[int] = []
    for i, sentence in enumerate(sentences):
        tokens = [t for t in (_dedup_key(x) for x in sentence.split()) if len(t) >= 2][:4]
        local = local_start + round((local_end - local_start) * i / max(1, len(sentences)))
        for wi in range(cursor, len(words)):
            if words[wi].start_frame >= local_end:
                break
            if tokens and _dedup_key(words[wi].text) == tokens[0]:
                window = {_dedup_key(w.text) for w in words[wi:wi + 6]}
                if sum(t in window for t in tokens) >= min(2, len(tokens)):
                    local = max(local_start, words[wi].start_frame)
                    cursor = wi + 1
                    break
        reveal = min(end - 20, max(start, scene.start_frame + local))
        reveal = max(out[-1] + 24, reveal) if out else reveal
        out.append(min(end - 12, reveal))
    return out


def _page_lines(group: Sequence[_PageableChunk], previous: Sequence[str], portrait: bool) -> dict[str, Any]:
    """Approximate presentationPages.ts:buildPageFromChunks (title, lines, footer)."""
    first, last = group[0], group[-1]
    start, end = first.start_frame, last.end_frame
    split = _choose_page_illustration(list(group)) is not None
    max_lines = (_MAX_LINES_SPLIT_9X16 if split else _MAX_LINES_LIST_9X16) if portrait else (
        _MAX_LINES_SPLIT_16X9 if split else _MAX_LINES_LIST_16X9)
    non_footer = list(group[:-1]) if len(group) > 1 and last.is_block_takeaway else list(group)
    title = _norm(non_footer[0].scene.on_screen_text)
    if len(non_footer) > 1:
        dominant = _norm(max(non_footer, key=lambda c: c.duration_frames).scene.on_screen_text)
        if not (title and len(title) <= 74 and not _is_duplicate(title, previous)):
            title = dominant if dominant and not _is_duplicate(dominant, previous) else (title or dominant)
    footer_text, footer_frame = None, None
    takeaway_shot = next((s for s in reversed(last.shots)
                          if any(w.kind == "takeaway" for w in s.text_windows)), None)
    if takeaway_shot is not None and last.shots[-1].id == takeaway_shot.id and (len(group) > 1 or len(last.shots) > 1):
        window = next(w for w in reversed(takeaway_shot.text_windows) if w.kind == "takeaway")
        footer_text, footer_frame = _norm(window.text), last.scene.start_frame + window.start_frame
    seen = [t for t in (title, footer_text) if t] + list(previous)
    lines: list[tuple[int, str]] = []
    can_split = end - start >= 2 * _MIN_PRESENTATION_PAGE_FRAMES

    def push(text: str, frame: int, require_fit: bool = False) -> bool:
        text = _norm(text)
        if not text or not _complete(text) or _is_duplicate(text, seen):
            return False
        if require_fit and lines and not _page_fits([*(t for _f, t in lines), text], split,
                                                     footer_text is not None, portrait):
            return False
        seen.append(text)
        lines.append((frame, text))
        return True

    contributed: dict[int, int] = {}
    for idx, chunk in enumerate(group):
        count = 0
        if chunk.scene.on_screen_text and not chunk.is_block_takeaway:
            count += push(chunk.scene.on_screen_text, chunk.start_frame)
        for shot in chunk.shots:
            for w in shot.text_windows:
                if w.kind not in {"question", "takeaway"}:
                    continue
                if footer_text and chunk.scene.id == last.scene.id and _is_duplicate(_norm(w.text), [footer_text]):
                    continue
                count += push(w.text, chunk.scene.start_frame + w.start_frame)
        contributed[idx] = count

    def sentences_of(chunk: _PageableChunk) -> tuple[list[str], list[int], bool]:
        items = [s for s in (_norm(x) for x in _SENTENCE_SPLIT.split(_norm(chunk.scene.narration))) if _complete(s)]
        substantive = any(len(s.split()) >= 6 for s in items)
        return items, _sentence_reveals(chunk.scene, chunk.start_frame, chunk.end_frame, items), substantive

    for idx, chunk in enumerate(group):
        if contributed[idx] or chunk.is_block_takeaway:
            continue
        items, reveals, substantive = sentences_of(chunk)
        added = 0
        for i, sentence in enumerate(items):
            if len(lines) >= max_lines:
                break
            if substantive and i == 0 and len(sentence.split()) <= 5:
                continue
            if push(sentence, reveals[i], require_fit=not can_split):
                added += 1
                if len(group) > 1 and (not can_split or added >= 2):
                    break
    if len(lines) < 2:
        for chunk in non_footer:
            items, reveals, substantive = sentences_of(chunk)
            for i, sentence in enumerate(items):
                if len(lines) >= min(max_lines, 3):
                    break
                if not (substantive and i == 0 and len(sentence.split()) <= 5):
                    push(sentence, reveals[i], require_fit=not can_split)
    if not lines and title:
        lines.append((start, title))
    return {"start": start, "end": end, "split": split, "title": title, "lines": sorted(lines)[:max_lines],
            "footer_text": footer_text, "footer_frame": footer_frame, "portrait": portrait}


def _page_merge_fits(portrait: bool):
    def fits(chunks: list[_PageableChunk]) -> bool:
        page = _page_lines(chunks, (), portrait)
        return _page_fits([t for _f, t in page["lines"]], page["split"], page["footer_text"] is not None, portrait)
    return fits


def _page_build_beats(sub_start: int, sub_end: int, change_frames: Sequence[int]) -> list[int]:
    """Port of presentationPages.ts:computePresentationPageBuildBeats (beat start frames)."""
    if sub_end - sub_start <= PRESENTATION_MAX_STATIC_GAP_FRAMES:
        return []
    anchors = sorted({sub_start, sub_end, *(f for f in change_frames if sub_start < f < sub_end)})
    beats: list[int] = []
    for seg_start, seg_end in itertools.pairwise(anchors):
        gap = seg_end - seg_start
        if gap <= PRESENTATION_MAX_STATIC_GAP_FRAMES:
            continue
        intervals = math.ceil(gap / PRESENTATION_MAX_STATIC_GAP_FRAMES)
        for k in range(1, intervals):
            beats.append(seg_start + math.floor((gap * k) / intervals + 0.5))
    return beats


def _page_events(
    page: dict[str, Any], *, include_buildup: bool = True,
) -> tuple[list[int], list[int], list[tuple[int, int]]]:
    """Return (change frames, sub-page transition frames, split-drift spans) like PresentationPage."""
    start, end, lines = page["start"], page["end"], page["lines"]
    texts = [t for _f, t in lines]
    has_footer = page["footer_text"] is not None
    groups: list[list[tuple[int, str]]] = []
    if _page_fits(texts, page["split"], has_footer, page["portrait"]) or len(lines) <= 1:
        groups = [list(lines)]
    else:
        for line in lines:
            if groups and _page_fits([t for _f, t in groups[-1]] + [line[1]], page["split"], False, page["portrait"]):
                groups[-1].append(line)
            else:
                groups.append([line])
        while has_footer and len(groups[-1]) > 1 and not _page_fits(
                [t for _f, t in groups[-1]], page["split"], True, page["portrait"]):
            groups.append([groups[-1].pop()])
    bounds = [start]
    if len(groups) > 1:
        total = max(len(groups) * 15, end - start)
        min_sub = _MIN_PRESENTATION_PAGE_FRAMES if total >= len(groups) * _MIN_PRESENTATION_PAGE_FRAMES else min(
            45, max(15, total // (len(groups) + 1)))
        for g in range(1, len(groups)):
            lo, hi = bounds[-1] + min_sub, end - (len(groups) - g) * min_sub
            bounds.append(max(lo, min(hi, groups[g][0][0])) if lo <= hi else round(start + total * g / len(groups)))
    bounds.append(end)
    changes: list[int] = []
    drift_spans: list[tuple[int, int]] = []
    settle_offset = (
        PRESENTATION_BUILD_BEAT_RISE_FRAMES
        + PRESENTATION_BUILD_BEAT_HOLD_FRAMES
        + PRESENTATION_BUILD_BEAT_SETTLE_FRAMES // 2
    )
    for g, members in enumerate(groups):
        sub_start, sub_end = bounds[g], bounds[g + 1]
        sub_changes: list[int] = []
        reveal = sub_start
        for i, (frame, _text) in enumerate(members[1:], start=1):
            spacing = 10 if len(groups) > 1 else 12
            reveal = min(sub_end - max(12 if len(groups) > 1 else 15, (len(members) - i) * spacing),
                         max(sub_start, frame, reveal + PAGE_LINE_SPACING_FRAMES))
            sub_changes.append(reveal)
        if g == len(groups) - 1 and page["footer_frame"] is not None:
            footer_f = max(bounds[-2], min(end - 12, page["footer_frame"])) if len(groups) > 1 else page["footer_frame"]
            sub_changes.append(footer_f)
        changes.extend(sub_changes)
        if include_buildup:
            for beat_start in _page_build_beats(sub_start, sub_end, sub_changes):
                changes.append(beat_start)
                if beat_start + settle_offset < sub_end - 4:
                    changes.append(beat_start + settle_offset)
            if page["split"] and (sub_end - sub_start) >= PRESENTATION_DRIFT_MIN_SECONDS * FPS:
                drift_spans.append((sub_start, sub_end))
    return changes, bounds[1:-1], drift_spans


class _Timeline:
    """Boolean ``moving`` flag per motion_report sample delta."""

    def __init__(self, total_frames: int) -> None:
        self.count = max(1, int(total_frames / FPS / motion_report.SAMPLE_INTERVAL_S))
        self.moving = [False] * self.count
        self.reasons: list[tuple[int, int, str]] = []

    def _index(self, seconds: float) -> int:
        return min(self.count - 1, max(0, math.floor(seconds / motion_report.SAMPLE_INTERVAL_S)))

    def change(self, frame: int) -> None:
        self.moving[self._index(frame / FPS + REVEAL_LEAD_S)] = True

    def transition(self, frame: int) -> None:
        # Exit fade before the boundary and entry fade after it.
        self.moving[self._index(frame / FPS - 0.2 + REVEAL_LEAD_S)] = True
        self.moving[self._index(frame / FPS + 0.2 + REVEAL_LEAD_S)] = True

    def animate(self, start: int, end: int) -> None:
        first = self._index(start / FPS)
        last = self._index(max(start, end - 1) / FPS)
        for i in range(first, last + 1):
            self.moving[i] = True


def _slice_motion(line: _Timeline, scene: Scene, shots: Sequence[Any], previous: str | None) -> str | None:
    for shot in shots:
        start, end = scene.start_frame + shot.start_frame, scene.start_frame + shot.end_frame
        comp = shot.component
        if comp == "VnLabSheet" and previous == f"{scene.id}:VnLabSheet":
            # Same lab-table layout, only cell text changes: measured as static (006 S40/S64).
            continue
        line.transition(start)
        if scene.visual == "brand_outro" and comp == "StoryShot" or comp in _ALWAYS_MOVING or comp == "ScaleChain" and scene.anatomy is not None:
            line.animate(start, end)
        else:
            line.animate(start, min(end, start + round(_ENTRY_S.get(comp, 1.0) * FPS)))
        previous = f"{scene.id}:{comp}"
    return previous


def _legacy_scene_motion(line: _Timeline, scene: Scene) -> None:
    start, end = scene.start_frame, scene.start_frame + scene.duration_frames
    line.transition(start)
    if scene.visual in _LEGACY_MOVING_VISUALS:
        line.animate(start, end)
        return
    # slowDrift (whiteboard >= 8 s) peaks at 8%/8 s zoom: below the 0.6 threshold per
    # 0.5 s sample on a 160x90 frame, so it is not counted as motion.
    line.animate(start, min(end, start + FPS))
    if any(asset.role == "mascot" for asset in scene.visual_assets):
        line.animate(start, end)  # legacy mascot guide idles/gestures continuously
    for entrance in scene.entrances or ():
        # Short fragments ("đơn · ") stay under the threshold (003 S37); full rows do not.
        if 0 < entrance.start_frame < scene.duration_frames and len(_norm(entrance.text)) >= LEGACY_ENTRANCE_MIN_CHARS:
            line.change(start + entrance.start_frame)


def estimate_motion_report(board: Storyboard, *, renderer: str = "pages") -> dict[str, Any]:
    """Predict ``motion_report`` output for a timed board, before rendering.

    ``renderer="pages"`` models the current 3D.54 Remotion renderer (held presentation
    pages with <=4.5 s structural idea build-up beats and split-illustration slow drift);
    ``"pages_static"`` models the pre-3D.54 static presentation page renderer (3D.52
    calibration baseline); ``"shots"`` models the pre-2026-12-08 one-shot-per-cut
    renderer and is only used to calibrate against older measured renders.
    """
    long_board = long_form_storyboard(board)
    scenes = list(long_board.scenes)
    total = sum(s.duration_frames for s in scenes)
    line = _Timeline(total)
    portrait = long_board.format_profile == "vertical_clip"
    sources: dict[str, list[str]] = {}
    if long_board.quality_profile == "r5_v1":
        resolved, _issues = render_quality._resolve(long_board)
        if renderer in {"pages", "pages_static"}:
            layout, _ = render_quality._partition_presentation_layout(
                resolved, total, merge_fits=_page_merge_fits(portrait),
            )
        else:
            layout = [("anatomy3d", s) if s.visual == "anatomy_3d" else ("slice", s, s.resolved_shots)
                      for s in resolved.scenes]
        include_buildup = renderer == "pages"
        previous_texts: list[str] = []
        previous_slice: str | None = None
        for item in layout:
            if item[0] == "anatomy3d":
                scene = item[1]
                line.animate(scene.start_frame, scene.start_frame + scene.duration_frames)
                sources.setdefault(scene.id, []).append("anatomy_3d")
                previous_slice = None
            elif item[0] == "slice":
                scene, shots = item[1], item[2]
                previous_slice = _slice_motion(line, scene, shots, previous_slice)
                sources.setdefault(scene.id, []).extend(shot.component for shot in shots)
            else:
                group = item[1]
                line.transition(group[0].start_frame)
                page = _page_lines(group, previous_texts, portrait)
                changes, transitions, drift_spans = _page_events(page, include_buildup=include_buildup)
                for frame in changes:
                    line.change(frame)
                for frame in transitions:
                    line.transition(frame)
                for drift_start, drift_end in drift_spans:
                    line.animate(drift_start, drift_end)
                previous_texts = [t for t in (page["title"], *(t for _f, t in page["lines"]),
                                              page["footer_text"]) if t]
                page_id = "page " + "+".join(dict.fromkeys(c.scene.id for c in group))
                for chunk in group:
                    sources.setdefault(chunk.scene.id, []).append(page_id)
                previous_slice = None
        if layout and line.count:
            line.transition(total)
    else:
        for scene in scenes:
            _legacy_scene_motion(line, scene)
            sources.setdefault(scene.id, []).append(f"legacy:{scene.visual}")
    timing = {"fps": FPS, "scenes": [{"scene_id": s.id, "start_frame": s.start_frame,
                                       "duration_frames": s.duration_frames} for s in scenes]}
    report = motion_report.build_motion_report(
        [255.0 if moving else 0.0 for moving in line.moving], timing, {s.id: s.visual for s in scenes},
        video_sha256="estimate",
    )
    report.update(estimated=True, renderer=renderer, sources=sources)
    return report


def motion_findings(report: dict[str, Any]) -> list[dict[str, Any]]:
    """One finding per scene whose predicted static overlap exceeds the measured limit."""
    worst: dict[str, dict[str, Any]] = {}
    for run in report.get("static_runs") or ():
        for overlap in run.get("scene_overlaps") or ():
            sid = overlap["scene_id"]
            if overlap["exceeded"] and overlap["duration_s"] > worst.get(sid, {}).get("duration_s", -1):
                worst[sid] = overlap
    findings = []
    for sid in sorted(worst, key=lambda s: worst[s]["start_s"]):
        row = worst[sid]
        where = ", ".join(dict.fromkeys((report.get("sources") or {}).get(sid, ())))
        findings.append({
            "scenes": [sid], "shot": None, "rule": RULE, "estimated_static_s": round(row["duration_s"], 1),
            "limit_s": row["limit_s"],
            "message": (f"Đứng hình ~{row['duration_s']:.1f}s (giây {row['start_s']:.1f}–{row['end_s']:.1f}) "
                        f"> {row['limit_s']:g}s QA chuyển động, đo trước khi dựng; nguồn: "
                        f"{where or row['visual']}. Cần thay đổi hình mỗi <{row['limit_s']:g}s, "
                        "không thêm thẻ chữ đứng yên."),
        })
    return findings
