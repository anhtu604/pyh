"""Full-res frame evidence extraction and fail-closed verification for Station 12 visual defects.

Before any visual defect from ``product_critic`` (for example ``hinh_ro``, clipping,
or on-screen typo claims) is allowed to be demoted or kept blocking, this module:

1. Extracts unobstructed native-resolution frames from ``video.mp4`` (or the
   referenced vertical clip) at the issue's timestamp/scene.
2. Cross-checks on-screen typo claims against ``render-input.json`` and
   ``storyboard.yaml``.
3. Runs deterministic pixel inspection on recognized ``PresentationPage`` stacked-card
   layouts (returning ``inconclusive`` on any unrecognized layout so non-card layouts
   never fail-open).
4. Whenever deterministic checks cannot conclusively confirm or refute the defect,
   invokes a real lightweight ``tier: bulk`` model from ``profiles/company.yaml`` via
   ``agents.invoke`` with the extracted full-res frames (never consuming ``review_budget``).

Fail-closed rule: an issue is ONLY demoted to ``unverified`` on an explicit refutation
from (a) source text verification, (b) deterministic pixel verification on a recognized
``PresentationPage`` card layout for a pure clipping claim, or (c) a ``"refuted"`` JSON
verdict from the lightweight bulk model. Missing frames, unrecognized layouts without
model confirmation, missing slots, model errors, invalid JSON, or ``"unconfirmed"``
verdicts ALWAYS keep the issue as a blocking ``defect`` with a clear ``verification_note``
and a record in ``visual_evidence_checks``.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

import yaml
from PIL import Image

from healthvideo import agents
from healthvideo.company import Company, ModelSlot, load_company
from healthvideo.storage.files import read_yaml

EVIDENCE_DIR = "reviews/product/evidence"
MAX_FRAMES_PER_ISSUE = 4
MIN_VALID_FRAME_WIDTH = 320
MIN_VALID_FRAME_HEIGHT = 180
DEFAULT_MODEL_VERIFIER_TIMEOUT_S = 120.0

_VALID_VERDICTS = frozenset({"confirmed", "refuted", "unconfirmed"})

_VISUAL_CRITERIA = frozenset({
    "hinh_ro",
    "hinh_khop_loi",
    "nhip_dung",
    "mo_ket",
    "dung_phong_cach_pyh",
})
_NON_VISUAL_CRITERIA = frozenset({"bai_dang", "am_thanh_phu_de"})

_VISUAL_DEFECT_RE = re.compile(
    r"cắt|tràn|khuất|mất\s+chữ|chính\s+tả|sai\s+dấu|thiếu\s+dấu|nhầm\s+dấu|lệch\s+dấu|"
    r"dấu\s+ngã|dấu\s+hỏi|chồng\s+chữ|không\s+đọc\s+được|mép\s+dưới|mép\s+đáy|"
    r"cạnh\s+dưới|viền\s+dưới|cụt\s+đầu|cụt\s+chữ|bị\s+che|che\s+mất|"
    r"overflow|clip|cut\s*off|cropped|typo|misspell|illegible|truncated",
    re.IGNORECASE,
)
_TYPO_CLAIM_RE = re.compile(
    r"sai\s+chính\s+tả|chính\s+tả|sai\s+dấu|thiếu\s+dấu|nhầm\s+dấu|lệch\s+dấu|"
    r"dấu\s+ngã|dấu\s+hỏi|lỗi\s+chữ|typo|misspell",
    re.IGNORECASE,
)
_CLIPPING_CLAIM_RE = re.compile(
    r"cắt|tràn|khuất|cụt|mép\s+dưới|mép\s+đáy|cạnh\s+dưới|viền\s+dưới|bị\s+che|"
    r"overflow|clip|cut\s*off|cropped|truncated",
    re.IGNORECASE,
)
_NON_CLIPPING_VISUAL_RE = re.compile(
    r"bị\s+mờ|hình\s+mờ|mờ\s+nhạt|sai\s+nhãn|nhãn\s+giải\s+phẫu\s+sai|mascot\s+sai|"
    r"sai\s+chỗ|sai\s+vị\s+trí|chồng\s+lên|đè\s+lên\s+hình|chồng\s+chữ|"
    r"màu\s+sắc|tương\s+phản|blur|blurry|wrong\s+label|misplaced|overlap",
    re.IGNORECASE,
)

_SCENE_RANGE_RE = re.compile(r"\bS(\d{1,3})\s*[–—\-]\s*S?(\d{1,3})\b")
_SCENE_SINGLE_RE = re.compile(r"\b(S\d{1,3}|HOOK|OUTRO)\b")
_CLIP_ID_RE = re.compile(r"\b(CL\d{2})\b")
_TIMESTAMP_RE = re.compile(r"(?<!\d)(\d{1,2}):(\d{2})(?:[.,](\d{1,2}))?(?!\d)")
_QUOTED_RE = re.compile(r"['\"“]([^'\"”]{3,120})['\"”]")
_EXPECTED_QUOTE_RE = re.compile(
    r"(?:đúng(?:\s+theo[^'\"“]{0,30})?\s+là|phải\s+là|nên\s+là|thay\s+vì)\s*['\"“]([^'\"”]{2,120})['\"”]",
    re.IGNORECASE,
)
_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)


@dataclass(frozen=True)
class ClippingCheckResult:
    """Outcome of deterministic pixel inspection on one unobstructed full-res frame."""

    clipped: bool
    status: Literal["confirmed", "clean", "inconclusive"]
    reason: str
    recognized_layout: bool = False
    metrics: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class TextClaimResult:
    """Outcome of cross-checking a claimed on-screen typo against real scene text."""

    status: Literal["confirmed", "refuted", "inconclusive", "not_applicable"]
    reason: str
    claimed: str = ""
    matched_source: str = ""


@dataclass(frozen=True)
class IssueVerification:
    """Consolidated verification result for a single Station 12 visual issue."""

    status: Literal["confirmed", "refuted", "unconfirmed"]
    evidence_frames: tuple[str, ...] = ()
    note: str = ""
    used_model_verifier: bool = False
    method: str = ""


def is_visual_defect_issue(issue: Mapping[str, Any]) -> bool:
    """Return True when ``issue`` is a non-safety visual defect requiring full-res evidence."""
    if issue.get("kind", "defect") != "defect":
        return False
    if issue.get("blocking_safety"):
        return False
    criterion = str(issue.get("criterion") or "").strip()
    if criterion in _NON_VISUAL_CRITERIA or criterion not in _VISUAL_CRITERIA:
        return False
    at = str(issue.get("at") or "").strip().lower()
    if at == "posts" or at.startswith(("posts:", "posts/")):
        return False
    if criterion == "hinh_ro":
        return True
    problem = str(issue.get("problem") or "")
    return bool(_VISUAL_DEFECT_RE.search(problem))


def _normalize_scene_id(num: int) -> str:
    return f"S{num:02d}" if num < 100 else f"S{num}"


def parse_scene_ids(at: str) -> list[str]:
    """Expand scene references like ``S11–S14`` or ``S04@00:40`` into ordered scene IDs."""
    found: list[str] = []
    for match in _SCENE_RANGE_RE.finditer(at or ""):
        start, end = int(match.group(1)), int(match.group(2))
        if start <= end and end - start <= 12:
            for idx in range(start, end + 1):
                sid = _normalize_scene_id(idx)
                if sid not in found:
                    found.append(sid)
    for match in _SCENE_SINGLE_RE.finditer(at or ""):
        raw = match.group(1)
        sid = _normalize_scene_id(int(raw[1:])) if raw.startswith("S") and raw[1:].isdigit() else raw
        if sid not in found:
            found.append(sid)
    return found


def parse_timestamps_seconds(text: str) -> list[float]:
    """Parse ``mm:ss`` / ``mm:ss,d`` / ``mm:ss.d`` timestamps into seconds."""
    values: list[float] = []
    for match in _TIMESTAMP_RE.finditer(text or ""):
        mins = int(match.group(1))
        secs = int(match.group(2))
        if secs >= 60:
            continue
        frac_str = match.group(3)
        frac = int(frac_str) / (10 ** len(frac_str)) if frac_str else 0.0
        total = round(mins * 60 + secs + frac, 3)
        values.append(total)
    return values


def _load_render_input_data(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def resolve_issue_targets(
    rev_root: Path,
    issue: Mapping[str, Any],
) -> tuple[Path, list[tuple[str, float]]]:
    """Resolve ``(video_path, [(scene_id, seconds), ...])`` for a visual issue."""
    at = str(issue.get("at") or "").strip()
    problem = str(issue.get("problem") or "").strip()
    clip_match = _CLIP_ID_RE.search(at)
    if clip_match:
        clip_id = clip_match.group(1)
        video_path = rev_root / "renders" / "clips" / f"{clip_id}.mp4"
        render_input_path = rev_root / "renders" / "clips" / f"{clip_id}.render-input.json"
    else:
        video_path = rev_root / "renders" / "video.mp4"
        render_input_path = rev_root / "renders" / "render-input.json"

    render_data = _load_render_input_data(render_input_path)
    fps = float((render_data or {}).get("fps") or 30)
    scenes_by_id: dict[str, tuple[float, float]] = {}
    max_end = 0.0
    if render_data and isinstance(render_data.get("scenes"), list):
        for scene in render_data["scenes"]:
            if not isinstance(scene, Mapping) or not scene.get("id"):
                continue
            sid = str(scene["id"]).strip()
            start_f = float(scene.get("start_frame") or 0)
            dur_f = max(1.0, float(scene.get("duration_frames") or fps))
            start_s = start_f / fps
            end_s = (start_f + dur_f) / fps
            scenes_by_id[sid] = (start_s, end_s)
            max_end = max(max_end, end_s)

    def _clamp(sec: float) -> float:
        if max_end > 0.2:
            return round(max(0.0, min(sec, max_end - 0.1)), 3)
        return round(max(0.0, sec), 3)

    scene_ids = parse_scene_ids(at)
    explicit_at = parse_timestamps_seconds(at)
    targets: list[tuple[str, float]] = []

    if explicit_at:
        label = scene_ids[0] if scene_ids else (clip_match.group(1) if clip_match else "frame")
        for sec in explicit_at:
            targets.append((label, _clamp(sec)))

    if scene_ids and scenes_by_id:
        ordered = list(scene_ids)
        if len(ordered) > 1:
            ordered = [ordered[-1], *ordered[:-1]]
        for sid in ordered:
            window = scenes_by_id.get(sid)
            if window is None:
                continue
            start_s, end_s = window
            dur = max(0.1, end_s - start_s)
            sample_s = start_s + min(dur * 0.65, max(0.35, dur - 0.35))
            targets.append((sid, _clamp(sample_s)))

    if not targets:
        problem_ts = parse_timestamps_seconds(problem)
        label = scene_ids[-1] if scene_ids else (clip_match.group(1) if clip_match else "frame")
        for sec in problem_ts:
            targets.append((label, _clamp(sec)))

    deduped: list[tuple[str, float]] = []
    for label, sec in targets:
        if any(abs(sec - existing_sec) < 0.5 for _, existing_sec in deduped):
            continue
        deduped.append((label, sec))
        if len(deduped) >= MAX_FRAMES_PER_ISSUE:
            break
    return video_path, deduped


def _no_window_flags() -> int:
    return subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


def extract_fullres_frame(
    video_path: Path,
    seconds: float,
    dest_path: Path,
    *,
    runner: Callable[..., Any] = subprocess.run,
) -> Path | None:
    """Extract a single unobstructed full-resolution PNG frame at ``seconds`` via ffmpeg."""
    if not video_path.is_file() or video_path.stat().st_size < 1024:
        return None
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    argv = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        f"{max(0.0, float(seconds)):.3f}",
        "-i",
        str(video_path),
        "-frames:v",
        "1",
        "-q:v",
        "1",
        str(dest_path),
    ]
    try:
        res = runner(
            argv,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
            creationflags=_no_window_flags(),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if int(getattr(res, "returncode", 1)) != 0 or not dest_path.is_file():
        return None
    try:
        with Image.open(dest_path) as img:
            w, h = img.size
            if w < MIN_VALID_FRAME_WIDTH or h < MIN_VALID_FRAME_HEIGHT:
                return None
    except OSError:
        return None
    return dest_path


def _is_dark_ink(r: int, g: int, b: int) -> bool:
    return r < 95 and g < 95 and b < 115


def _is_white_card(r: int, g: int, b: int) -> bool:
    return r >= 246 and g >= 245 and b >= 242


def _is_cream_bg(r: int, g: int, b: int) -> bool:
    return r > 225 and g > 220 and b > 205 and not _is_white_card(r, g, b)


def _detect_presentation_card_layout(px: Any, w: int, h: int) -> tuple[bool, dict[str, Any]]:
    """Recognize Style-A ``PresentationPage`` stacked white-card layouts on cream canvas.

    Distinguishes real stacked ``PresentationPage`` cards (multiple horizontal white
    card bands separated by cream gaps inside cream outer margins) from single-canvas
    anatomy/mechanism diagrams (1 monolithic white region with 0 cream gaps) and other
    layouts. Returns ``(recognized, metrics)``.
    """
    probe_xs = range(round(w * 0.02), round(w * 0.98), max(1, w // 40))
    n_x = max(1, len(probe_xs))
    cream_bot = sum(1 for x in probe_xs if _is_cream_bg(*px[x, round(h * 0.97)])) / n_x
    cream_top = sum(1 for x in probe_xs if _is_cream_bg(*px[x, round(h * 0.03)])) / n_x

    probe_ys = range(round(h * 0.30), round(h * 0.90), max(1, h // 30))
    n_y = max(1, len(probe_ys))
    x_left, x_right = round(w * 0.02), round(w * 0.98)
    cream_sides = sum(
        1 for y in probe_ys if _is_cream_bg(*px[x_left, y]) and _is_cream_bg(*px[x_right, y])
    ) / n_y

    metrics: dict[str, Any] = {
        "cream_bot": round(cream_bot, 3),
        "cream_top": round(cream_top, 3),
        "cream_sides": round(cream_sides, 3),
    }
    if cream_bot < 0.75 or cream_top < 0.75 or cream_sides < 0.75:
        return False, metrics

    y0, y1 = round(h * 0.26), round(h * 0.94)
    body_h = max(1, y1 - y0)
    min_gap_rows = max(4, round(h * 0.015))
    min_white_rows = round(body_h * 0.20)
    recognized = False

    for col_name, x0f, x1f in (("right", 0.56, 0.94), ("full", 0.12, 0.88)):
        cx0, cx1 = round(w * x0f), round(w * x1f)
        step = max(1, (cx1 - cx0) // 40)
        xs = list(range(cx0, cx1, step))
        n_cols = max(1, len(xs))
        bands = 0
        in_white = False
        white_rows = 0
        cream_gap_rows = 0
        for y in range(y0, y1):
            w_frac = sum(1 for x in xs if _is_white_card(*px[x, y])) / n_cols
            c_frac = sum(1 for x in xs if _is_cream_bg(*px[x, y])) / n_cols
            if w_frac >= 0.45:
                white_rows += 1
                if not in_white:
                    bands += 1
                    in_white = True
            elif c_frac >= 0.70:
                if in_white:
                    in_white = False
                cream_gap_rows += 1
        metrics[f"col_{col_name}"] = {
            "bands": bands,
            "white_rows": white_rows,
            "cream_gap_rows": cream_gap_rows,
        }
        if bands >= 2 and cream_gap_rows >= min_gap_rows and white_rows >= min_white_rows:
            recognized = True

    return recognized, metrics


def detect_frame_clipping(frame_path: Path) -> ClippingCheckResult:
    """Inspect a full-res unobstructed frame for outer-edge or listBox overflow clipping.

    Fail-closed guarantee:
    - Returns ``confirmed`` when text glyph strokes are cut at outer frame edges (any
      layout) or at a recognized ``PresentationPage`` ``listBox`` ``overflow: hidden`` seam.
    - Returns ``clean`` ONLY when the frame is recognized as a ``PresentationPage``
      stacked-card layout AND neither outer edges nor ``listBox`` seams show clipping.
    - Returns ``inconclusive`` on any unrecognized layout (diagrams, anatomy scenes,
      overlays, photos, dark slides) so callers never fail-open.
    """
    try:
        with Image.open(frame_path) as image:
            rgb = image.convert("RGB")
            w, h = rgb.size
            if w < MIN_VALID_FRAME_WIDTH or h < MIN_VALID_FRAME_HEIGHT:
                return ClippingCheckResult(
                    clipped=False,
                    status="inconclusive",
                    recognized_layout=False,
                    reason=f"Frame quá nhỏ ({w}x{h}) để kiểm pixel cắt chữ.",
                )
            px = rgb.load()
    except OSError as exc:
        return ClippingCheckResult(
            clipped=False,
            status="inconclusive",
            recognized_layout=False,
            reason=f"Không mở được frame full-res: {exc}",
        )

    min_ink = max(10, round(w * 0.012))
    min_transitions = 6

    # 1. Outer frame edges (top / bottom) — applies across any layout
    bg_samples = [px[x, h - 1] for x in (round(w * 0.02), round(w * 0.98))]
    light_bg = all((r + g + b) / 3 > 170 for r, g, b in bg_samples)
    dark_bg = all((r + g + b) / 3 < 75 for r, g, b in bg_samples)
    edge_strip = max(2, round(h * 0.003))
    edge_metrics: dict[str, tuple[int, int]] = {}
    for edge_name, ys in (
        ("bottom_edge", range(h - edge_strip, h)),
        ("top_edge", range(edge_strip)),
    ):
        ink = 0
        transitions = 0
        for y in ys:
            prev = False
            for x in range(round(w * 0.04), round(w * 0.96)):
                r, g, b = px[x, y]
                if light_bg:
                    cur = _is_dark_ink(r, g, b)
                elif dark_bg:
                    cur = (r + g + b) / 3 > 200
                else:
                    cur = False
                if cur:
                    ink += 1
                if cur != prev:
                    transitions += 1
                    prev = cur
        edge_metrics[edge_name] = (ink, transitions)
        if ink >= min_ink and transitions >= min_transitions:
            return ClippingCheckResult(
                clipped=True,
                status="confirmed",
                recognized_layout=False,
                reason=(
                    f"Phát hiện chữ/nét bị cắt sát mép {edge_name} trên frame full-res "
                    f"(ink={ink}, transitions={transitions}, size={w}x{h})."
                ),
                metrics={"size": [w, h], "edge": edge_metrics},
            )

    # 2. Recognize PresentationPage stacked white-card layout before claiming clean
    is_pres_cards, layout_metrics = _detect_presentation_card_layout(px, w, h)
    if not is_pres_cards:
        return ClippingCheckResult(
            clipped=False,
            status="inconclusive",
            recognized_layout=False,
            reason=(
                f"Frame full-res ({w}x{h}) không thuộc bố cục thẻ PresentationPage "
                "nên máy dò pixel không đủ căn cứ bác bỏ."
            ),
            metrics={"size": [w, h], "edge": edge_metrics, "layout": layout_metrics},
        )

    # 3. PresentationPage listBox overflow:hidden seam clipping
    seam_metrics: dict[str, dict[str, int]] = {}
    regions = (
        (round(w * 0.52), round(w * 0.96)),
        (round(w * 0.06), round(w * 0.95)),
    )
    out_step = max(3, round(h * 0.004))
    max_out_ink = max(2, round(w * 0.002))
    for seam_name, frac, out_dir in (
        ("listbox_top", 283 / 1080, -1),
        ("listbox_bottom", 1010 / 1080, +1),
        ("listbox_bottom_footer", 898 / 1080, +1),
    ):
        yc = round(h * frac)
        best = (0, 0, 0, 0)
        for dy in range(-4, 5):
            y = yc + dy
            out_y = y + out_dir * out_step
            if not (4 <= y < h - 4 and 0 <= out_y < h):
                continue
            for rx0, rx1 in regions:
                ink = trans = white_cut = out_ink = 0
                prev = False
                for x in range(rx0, rx1):
                    r, g, b = px[x, y]
                    or_, og, ob = px[x, out_y]
                    if _is_dark_ink(or_, og, ob):
                        out_ink += 1
                    out_is_cream = _is_cream_bg(or_, og, ob)
                    if _is_white_card(r, g, b) and out_is_cream:
                        white_cut += 1
                    cur = _is_dark_ink(r, g, b) and out_is_cream
                    if cur:
                        ink += 1
                    if cur != prev:
                        trans += 1
                        prev = cur
                if (
                    out_ink <= max_out_ink
                    and white_cut >= round((rx1 - rx0) * 0.25)
                    and (ink, trans) > (best[0], best[1])
                ):
                    best = (ink, trans, white_cut, y)
        seam_metrics[seam_name] = {
            "ink": best[0],
            "transitions": best[1],
            "white_cut": best[2],
            "y": best[3],
        }

    triggered = [
        f"{name}@y={info['y']}(ink={info['ink']},trans={info['transitions']})"
        for name, info in seam_metrics.items()
        if info["ink"] >= min_ink and info["transitions"] >= min_transitions
    ]
    if triggered:
        return ClippingCheckResult(
            clipped=True,
            status="confirmed",
            recognized_layout=True,
            reason=(
                "Phát hiện thẻ chữ bị cắt tại mép khung listBox trên frame full-res: "
                + ", ".join(triggered)
                + "."
            ),
            metrics={
                "size": [w, h],
                "edge": edge_metrics,
                "layout": layout_metrics,
                "seam": seam_metrics,
            },
        )

    return ClippingCheckResult(
        clipped=False,
        status="clean",
        recognized_layout=True,
        reason=(
            f"Frame full-res ({w}x{h}) nhận diện đúng bố cục thẻ PresentationPage "
            "và không phát hiện cắt/tràn chữ ở mép khung hình hay mép khung listBox."
        ),
        metrics={
            "size": [w, h],
            "edge": edge_metrics,
            "layout": layout_metrics,
            "seam": seam_metrics,
        },
    )


def _strip_vietnamese_diacritics(text: str) -> str:
    folded = text.replace("đ", "d").replace("Đ", "D")
    nfd = unicodedata.normalize("NFD", folded)
    stripped = "".join(ch for ch in nfd if unicodedata.category(ch) != "Mn")
    return re.sub(r"\s+", " ", stripped).strip().casefold()


def _norm_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().casefold()


def _collect_strings(obj: Any, out: list[str]) -> None:
    if isinstance(obj, str):
        stripped = obj.strip()
        if stripped:
            out.append(stripped)
    elif isinstance(obj, Mapping):
        for key, value in obj.items():
            if key in {"id", "path", "audio_file", "sha256", "visual", "kind", "role"}:
                continue
            _collect_strings(value, out)
    elif isinstance(obj, Sequence) and not isinstance(obj, (bytes, bytearray)):
        for item in obj:
            _collect_strings(item, out)


def _collect_scene_source_texts(rev_root: Path, scene_ids: Sequence[str]) -> list[str]:
    texts: list[str] = []
    wanted = set(scene_ids)

    render_input = _load_render_input_data(rev_root / "renders/render-input.json")
    if render_input and isinstance(render_input.get("scenes"), list):
        for scene in render_input["scenes"]:
            if not isinstance(scene, Mapping):
                continue
            sid = str(scene.get("id") or "").strip()
            if wanted and sid not in wanted:
                continue
            _collect_strings(scene, texts)

    sb_path = rev_root / "storyboard/storyboard.yaml"
    if sb_path.is_file():
        try:
            sb = read_yaml(sb_path)
        except (OSError, TypeError, ValueError, yaml.YAMLError):
            sb = None
        if isinstance(sb, Mapping) and isinstance(sb.get("scenes"), list):
            for scene in sb["scenes"]:
                if not isinstance(scene, Mapping):
                    continue
                sid = str(scene.get("id") or "").strip()
                if wanted and sid not in wanted:
                    continue
                _collect_strings(scene, texts)

    return texts


def verify_onscreen_text_claim(
    rev_root: Path,
    issue: Mapping[str, Any],
) -> TextClaimResult:
    """Cross-check an on-screen typo/diacritic claim against ``render-input.json`` and ``storyboard.yaml``."""
    problem = str(issue.get("problem") or "")
    if not _TYPO_CLAIM_RE.search(problem):
        return TextClaimResult(status="not_applicable", reason="")

    expected_quotes = {_norm_ws(m.group(1)) for m in _EXPECTED_QUOTE_RE.finditer(problem)}
    all_quotes = [m.group(1).strip() for m in _QUOTED_RE.finditer(problem) if m.group(1).strip()]
    claimed_quotes = [q for q in all_quotes if _norm_ws(q) not in expected_quotes]
    if not claimed_quotes:
        return TextClaimResult(
            status="inconclusive",
            reason="Không trích được chuỗi bị nghi sai chính tả trong mô tả lỗi.",
        )

    scene_ids = parse_scene_ids(str(issue.get("at") or ""))
    source_texts = _collect_scene_source_texts(rev_root, scene_ids)
    if not source_texts and scene_ids:
        source_texts = _collect_scene_source_texts(rev_root, ())
    if not source_texts:
        return TextClaimResult(
            status="inconclusive",
            reason="Không có render-input.json hoặc storyboard.yaml để đối chiếu chữ trên hình.",
        )

    joined_exact = "\n".join(_norm_ws(t) for t in source_texts)
    joined_plain = "\n".join(_strip_vietnamese_diacritics(t) for t in source_texts)

    for claimed in claimed_quotes:
        norm_claimed = _norm_ws(claimed)
        if norm_claimed in joined_exact:
            return TextClaimResult(
                status="confirmed",
                reason=f"Chuỗi '{claimed}' thực sự xuất hiện trong render-input.json/storyboard.yaml.",
                claimed=claimed,
                matched_source=claimed,
            )

    for claimed in claimed_quotes:
        plain_claimed = _strip_vietnamese_diacritics(claimed)
        if len(plain_claimed) < 4:
            continue
        if plain_claimed in joined_plain:
            matched_line = next(
                (t for t in source_texts if plain_claimed in _strip_vietnamese_diacritics(t)),
                "",
            )
            return TextClaimResult(
                status="refuted",
                reason=(
                    f"Không có lỗi chính tả trong dữ liệu thật: render-input.json/storyboard.yaml "
                    f"chứa '{matched_line}' (không có '{claimed}')."
                ),
                claimed=claimed,
                matched_source=matched_line,
            )

    if expected_quotes and any(exp in joined_exact for exp in expected_quotes):
        matched_exp = next(exp for exp in expected_quotes if exp in joined_exact)
        return TextClaimResult(
            status="refuted",
            reason=(
                f"Dữ liệu thật (render-input.json/storyboard.yaml) chứa đúng '{matched_exp}' "
                f"và không chứa '{claimed_quotes[0]}'."
            ),
            claimed=claimed_quotes[0],
            matched_source=matched_exp,
        )

    return TextClaimResult(
        status="inconclusive",
        reason=(
            f"Chuỗi '{claimed_quotes[0]}' không có trong render-input.json/storyboard.yaml "
            "của cảnh được nêu."
        ),
        claimed=claimed_quotes[0],
    )


def lightweight_verifier_slots(
    company: Company | None = None,
    *,
    repo_root: Path | None = None,
) -> tuple[ModelSlot, ...]:
    """Return lightweight ``tier: bulk`` slots from ``profiles/company.yaml`` (never spends review_budget)."""
    if company is None:
        base = repo_root or Path(__file__).resolve().parents[3]
        company_path = base / "profiles/company.yaml"
        if not company_path.is_file():
            return ()
        try:
            company = load_company(company_path)
        except (OSError, ValueError, yaml.YAMLError):
            return ()
    bulk_tier = company.tiers.get("bulk")
    return tuple(bulk_tier) if bulk_tier else ()


def build_visual_verification_prompt(
    issue: Mapping[str, Any],
    frames: Sequence[Path],
) -> str:
    """Build a strict read-only prompt instructing a bulk-tier model to inspect full-res PNGs."""
    frame_lines = "\n".join(f"- {Path(path).resolve()}" for path in frames)
    return (
        "Bạn là bộ xác minh bằng chứng hình ảnh (CHỈ ĐỌC — không sửa bất kỳ tệp nào).\n"
        "Hãy mở và xem trực tiếp từng khung hình PNG nguyên bản (full-res, không nhãn contact sheet) dưới đây:\n"
        f"{frame_lines}\n\n"
        "Lời tố từ product_critic cần xác minh:\n"
        f"- Vị trí (at): {issue.get('at', '')}\n"
        f"- Tiêu chí (criterion): {issue.get('criterion', '')}\n"
        f"- Mô tả lỗi (problem): {issue.get('problem', '')}\n\n"
        "Quy tắc phán quyết:\n"
        "- Trả `\"refuted\"` CHỈ KHI đã xem rõ ảnh full-res và chắc chắn lỗi được nêu KHÔNG tồn tại.\n"
        "- Trả `\"confirmed\"` khi lỗi được nêu CÓ thật trên ảnh full-res.\n"
        "- Trả `\"unconfirmed\"` khi không chắc chắn hoặc không kiểm tra rõ được.\n\n"
        "Chỉ xuất duy nhất một khối JSON hợp lệ theo đúng mẫu:\n"
        '{"verdict": "confirmed|refuted|unconfirmed", "reason": "<lý do ngắn gọn bằng tiếng Việt>"}'
    )


def parse_verifier_json(
    text: str,
) -> tuple[Literal["confirmed", "refuted", "unconfirmed"], str] | None:
    """Parse strict ``{verdict, reason}`` JSON from a lightweight verifier response."""
    if not isinstance(text, str) or not text.strip():
        return None

    candidates: list[str] = [text.strip()]
    for match in _JSON_FENCE_RE.finditer(text):
        candidates.append(match.group(1).strip())

    # Scan balanced JSON objects from the end (models often print a brief preamble before final JSON)
    depth = 0
    start: int | None = None
    objects: list[str] = []
    for idx, ch in enumerate(text):
        if ch == "{":
            if depth == 0:
                start = idx
            depth += 1
        elif ch == "}" and depth > 0:
            depth -= 1
            if depth == 0 and start is not None:
                objects.append(text[start : idx + 1])
                start = None
    candidates.extend(reversed(objects))

    for blob in candidates:
        try:
            parsed = json.loads(blob)
        except ValueError:
            continue
        if not isinstance(parsed, Mapping):
            continue
        verdict = parsed.get("verdict")
        reason = parsed.get("reason")
        if (
            isinstance(verdict, str)
            and verdict in _VALID_VERDICTS
            and isinstance(reason, str)
            and reason.strip()
        ):
            return verdict, reason.strip()  # type: ignore[return-value]
    return None


def _resolve_factory_cwd(rev_root: Path) -> Path:
    resolved = rev_root.resolve()
    if (
        len(resolved.parents) >= 3
        and resolved.parent.name == "revisions"
        and resolved.parents[2].name == "projects"
    ):
        return resolved.parents[2].parent
    return resolved


def invoke_bulk_model_verifier(
    issue: Mapping[str, Any],
    frames: Sequence[Path],
    slots: Sequence[ModelSlot],
    *,
    cwd: Path,
    log_dir: Path,
    timeout: float = DEFAULT_MODEL_VERIFIER_TIMEOUT_S,
    quota: agents.QuotaBook | None = None,
) -> tuple[Literal["confirmed", "refuted", "unconfirmed"], str]:
    """Invoke a real lightweight ``tier: bulk`` model via ``agents.invoke`` (never spends review_budget)."""
    if not slots:
        return "unconfirmed", "Không có slot model nhẹ (tier bulk) để xác minh."
    if not frames:
        return "unconfirmed", "Không có frame full-res để gửi model nhẹ xác minh."

    prompt = build_visual_verification_prompt(issue, frames)
    quota_book = quota or agents.QuotaBook(cwd / agents.QUOTA_FILE)
    frame_strs = [str(Path(path).resolve()) for path in frames]
    last_error = ""

    for slot in slots:
        try:
            if quota_book.resting(slot, agents._when(agents.datetime.now(agents.UTC))):
                continue
        except (OSError, ValueError, TypeError):
            pass

        try:
            base_cli, argv = agents.argv_for(slot)
            slot_cli = replace(base_cli, argv=tuple(argv))
            res = agents.invoke(
                slot_cli,
                prompt,
                cwd=cwd,
                log_dir=log_dir,
                timeout=timeout,
                meta={
                    "step": "visual_evidence_verify",
                    "tier": "bulk",
                    "cli": slot.cli,
                    "model": slot.model,
                    "frames": frame_strs,
                },
            )
        except Exception as exc:  # noqa: BLE001 -- fail-closed on any invocation error
            last_error = f"Lỗi gọi model nhẹ ({slot.cli}/{slot.model}): {exc}"
            continue

        if res.quota_exhausted or res.failure_kind == "transient":
            last_error = f"Slot model nhẹ ({slot.cli}/{slot.model}) tạm bận/hết hạn mức."
            continue
        if not res.ok:
            last_error = (
                f"Model nhẹ ({slot.cli}/{slot.model}) thất bại "
                f"(failure_kind={res.failure_kind or 'unknown'})."
            )
            continue

        try:
            raw_output = res.log_path.read_text(encoding="utf-8", errors="replace") if res.log_path.is_file() else ""
        except OSError as exc:
            last_error = f"Không đọc được phản hồi model nhẹ ({slot.cli}/{slot.model}): {exc}"
            continue

        parsed = parse_verifier_json(raw_output)
        if parsed is None:
            return (
                "unconfirmed",
                f"Model nhẹ ({slot.cli}/{slot.model}) trả sai định dạng JSON; giữ nguyên lỗi chặn.",
            )
        return parsed

    return "unconfirmed", last_error or "Không có slot model nhẹ (tier bulk) khả dụng; giữ nguyên lỗi chặn."


def _safe_id_token(issue: Mapping[str, Any], index: int) -> str:
    raw = str(issue.get("issue_id") or issue.get("at") or f"issue-{index}")
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", raw).strip("_")
    return cleaned[:32] or f"issue_{index}"


def verify_product_review_issues(
    rev_root: Path,
    raw_report: Mapping[str, Any],
    *,
    round_number: int = 1,
    frame_extractor: Callable[..., Path | None] | None = None,
    model_verifier: Callable[
        [Mapping[str, Any], Sequence[Path], Sequence[ModelSlot]],
        tuple[Literal["confirmed", "refuted", "unconfirmed"], str],
    ] | None = None,
    company: Company | None = None,
    enable_model_verifier: bool = True,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Verify visual defect issues fail-closed against full-res frames, source text, and bulk model.

    Returns ``(updated_raw_report, verification_records)``.
    Issues are ONLY demoted to ``kind='unverified'`` when explicitly refuted by:
    - (a) ``verify_onscreen_text_claim`` (for pure typo claims),
    - (b) ``detect_frame_clipping`` returning ``clean`` on recognized ``PresentationPage``
      card layouts (for pure clipping claims), or
    - (c) the lightweight ``tier: bulk`` model returning ``"refuted"``.

    Any uncertain/error/missing-frame/missing-slot/unconfirmed case keeps ``kind='defect'``
    (fail-closed) with an explicit ``verification_note`` and a record in ``visual_evidence_checks``.
    """
    updated = dict(raw_report)
    original_issues = list(raw_report.get("issues") or [])
    new_issues: list[dict[str, Any]] = []
    records: list[dict[str, Any]] = []
    evidence_dir = rev_root / EVIDENCE_DIR
    factory_cwd = _resolve_factory_cwd(rev_root)
    verifier_log_dir = evidence_dir / "logs"

    def _keep_blocking(
        issue_dict: dict[str, Any],
        *,
        status: Literal["confirmed", "unconfirmed"],
        rel_frames: list[str],
        note: str,
        method: str,
        used_model: bool,
    ) -> None:
        kept = {**issue_dict}
        if rel_frames:
            kept["evidence_frames"] = rel_frames
        kept["verification_note"] = note
        new_issues.append(kept)
        records.append({
            "issue_id": issue_dict.get("issue_id") or "",
            "at": issue_dict.get("at") or "",
            "status": status,
            "method": method,
            "evidence_frames": rel_frames,
            "note": note,
            "used_model_verifier": used_model,
        })

    def _demote_unverified(
        issue_dict: dict[str, Any],
        *,
        rel_frames: list[str],
        note: str,
        method: str,
        used_model: bool,
    ) -> None:
        demoted = {
            **issue_dict,
            "kind": "unverified",
            "edits": [],
            "blocking_safety": False,
            "evidence_frames": rel_frames,
            "verification_note": note,
        }
        new_issues.append(demoted)
        records.append({
            "issue_id": issue_dict.get("issue_id") or "",
            "at": issue_dict.get("at") or "",
            "status": "refuted",
            "method": method,
            "evidence_frames": rel_frames,
            "note": note,
            "used_model_verifier": used_model,
        })

    for idx, raw_issue in enumerate(original_issues):
        issue = dict(raw_issue)
        if not is_visual_defect_issue(issue):
            new_issues.append(issue)
            continue

        problem = str(issue.get("problem") or "")
        claims_clipping = bool(_CLIPPING_CLAIM_RE.search(problem))
        claims_non_clipping = bool(_NON_CLIPPING_VISUAL_RE.search(problem))
        text_check = verify_onscreen_text_claim(rev_root, issue)
        video_path, targets = resolve_issue_targets(rev_root, issue)

        extracted_paths: list[Path] = []
        rel_frames: list[str] = []
        token = _safe_id_token(issue, idx + 1)

        if targets:
            for t_idx, (scene_label, seconds) in enumerate(targets, start=1):
                dest = evidence_dir / f"r{round_number:02d}-{token}-{t_idx:02d}-{scene_label}.png"
                if frame_extractor is not None:
                    saved = frame_extractor(video_path, seconds, dest, scene_id=scene_label)
                else:
                    saved = extract_fullres_frame(video_path, seconds, dest)
                if saved is not None and Path(saved).is_file():
                    saved_path = Path(saved)
                    extracted_paths.append(saved_path)
                    try:
                        rel_frames.append(saved_path.resolve().relative_to(rev_root.resolve()).as_posix())
                    except ValueError:
                        rel_frames.append(saved_path.as_posix())

        # (a) Pure on-screen typo claim refuted directly by render-input.json / storyboard.yaml
        if text_check.status == "refuted" and not claims_clipping and not claims_non_clipping:
            _demote_unverified(
                issue,
                rel_frames=rel_frames,
                note=f"Hạ xuống unverified (chữ thật không sai): {text_check.reason}",
                method="source_text",
                used_model=False,
            )
            continue

        # Confirmed typo in real source text -> keep blocking
        if text_check.status == "confirmed":
            _keep_blocking(
                issue,
                status="confirmed",
                rel_frames=rel_frames,
                note=f"Đã xác nhận lỗi chữ trên dữ liệu thật: {text_check.reason}",
                method="source_text",
                used_model=False,
            )
            continue

        # Fail-closed when no full-res frames could be extracted
        if not extracted_paths:
            _keep_blocking(
                issue,
                status="unconfirmed",
                rel_frames=[],
                note="Chưa xác minh được (không trích được khung hình full-res từ video); giữ nguyên lỗi chặn.",
                method="none",
                used_model=False,
            )
            continue

        # Deterministic pixel inspection on extracted full-res frames
        clip_results = [detect_frame_clipping(frame) for frame in extracted_paths]
        confirmed_clips = [res for res in clip_results if res.status == "confirmed"]
        recognized_clean = [
            res for res in clip_results if res.status == "clean" and res.recognized_layout
        ]

        if confirmed_clips:
            note_parts = [confirmed_clips[0].reason]
            if text_check.status == "refuted":
                note_parts.append(f"Riêng phần sai chính tả đã bác bỏ: {text_check.reason}")
            _keep_blocking(
                issue,
                status="confirmed",
                rel_frames=rel_frames,
                note=" ".join(note_parts),
                method="pixel",
                used_model=False,
            )
            continue

        # (b) Pure clipping claim on recognized PresentationPage card layout with ALL frames clean
        if (
            claims_clipping
            and not claims_non_clipping
            and text_check.status in {"not_applicable", "refuted"}
            and len(recognized_clean) == len(extracted_paths)
        ):
            reason_parts = [
                (
                    f"Đã kiểm {len(extracted_paths)} frame full-res bố cục thẻ PresentationPage "
                    "không nhãn: không phát hiện cắt/tràn chữ."
                ),
            ]
            if text_check.status == "refuted":
                reason_parts.append(text_check.reason)
            _demote_unverified(
                issue,
                rel_frames=rel_frames,
                note=" ".join(reason_parts),
                method="pixel",
                used_model=False,
            )
            continue

        # Deterministic check inconclusive -> invoke lightweight bulk-tier model verifier (fail-closed)
        if not enable_model_verifier and model_verifier is None:
            _keep_blocking(
                issue,
                status="unconfirmed",
                rel_frames=rel_frames,
                note=(
                    "Chưa xác minh được bằng máy dò pixel (bố cục không phải thẻ PresentationPage "
                    "hoặc lỗi không thuộc dạng cắt mép) và không có model xác minh; giữ nguyên lỗi chặn."
                ),
                method="pixel_inconclusive_no_model",
                used_model=False,
            )
            continue

        slots = lightweight_verifier_slots(company)
        if model_verifier is None and not slots:
            _keep_blocking(
                issue,
                status="unconfirmed",
                rel_frames=rel_frames,
                note="Chưa xác minh được: không có slot model nhẹ (tier bulk) trong profiles/company.yaml; giữ nguyên lỗi chặn.",
                method="no_bulk_slots",
                used_model=False,
            )
            continue

        try:
            if model_verifier is not None:
                raw_verdict = model_verifier(issue, extracted_paths, slots)
            else:
                raw_verdict = invoke_bulk_model_verifier(
                    issue,
                    extracted_paths,
                    slots,
                    cwd=factory_cwd,
                    log_dir=verifier_log_dir,
                )
        except Exception as exc:  # noqa: BLE001 -- fail-closed on verifier error
            _keep_blocking(
                issue,
                status="unconfirmed",
                rel_frames=rel_frames,
                note=f"Chưa xác minh được do lỗi bộ kiểm model nhẹ ({exc}); giữ nguyên lỗi chặn.",
                method="bulk_model_error",
                used_model=True,
            )
            continue

        if (
            not isinstance(raw_verdict, tuple)
            or len(raw_verdict) != 2
            or raw_verdict[0] not in _VALID_VERDICTS
            or not isinstance(raw_verdict[1], str)
            or not raw_verdict[1].strip()
        ):
            _keep_blocking(
                issue,
                status="unconfirmed",
                rel_frames=rel_frames,
                note="Chưa xác minh được: bộ kiểm model nhẹ trả kết quả sai định dạng; giữ nguyên lỗi chặn.",
                method="bulk_model_invalid",
                used_model=True,
            )
            continue

        verdict, model_reason = raw_verdict[0], raw_verdict[1].strip()
        if verdict == "refuted":
            _demote_unverified(
                issue,
                rel_frames=rel_frames,
                note=f"Hạ xuống unverified (bác bỏ qua model nhẹ tier bulk): {model_reason}",
                method="bulk_model",
                used_model=True,
            )
        elif verdict == "confirmed":
            _keep_blocking(
                issue,
                status="confirmed",
                rel_frames=rel_frames,
                note=f"Đã xác nhận lỗi qua model nhẹ (tier bulk): {model_reason}",
                method="bulk_model",
                used_model=True,
            )
        else:
            _keep_blocking(
                issue,
                status="unconfirmed",
                rel_frames=rel_frames,
                note=f"Chưa xác minh chắc chắn qua model nhẹ (tier bulk — unconfirmed): {model_reason}; giữ nguyên lỗi chặn.",
                method="bulk_model",
                used_model=True,
            )

    updated["issues"] = new_issues
    return updated, records
