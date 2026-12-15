# Nguồn ý tưởng: https://github.com/jakeschincariol/youtube-agent-skill (skills/yt-retention/retention.py, MIT)
"""Parse YouTube Studio audience retention CSVs and map leaks to built revision script lines."""

from __future__ import annotations

import csv
import io
import json
import math
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from itertools import groupby
from pathlib import Path
from typing import Any

import yaml

from healthvideo.domain.long_form import long_form_lines
from healthvideo.domain.posts import format_chapter_timestamp
from healthvideo.domain.script import Script
from healthvideo.domain.storyboard import Storyboard
from healthvideo.render.timing import restore_timed_storyboard
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.storage.project_layout import resolve_project_layout

HOOK_WINDOW_SECONDS = 30.0
HOOK_HEALTHY_MAX_LEAK_PCT = 25.0
HOOK_SEVERE_MIN_LEAK_PCT = 40.0
CLIFF_MIN_LOST_PCT = 0.8
CLIFF_MAX_COUNT = 5
NEARBY_LINE_WINDOW_SECONDS = 4.0

_TIMESTAMP_RE = re.compile(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$")
_DECIMAL_COMMA_RE = re.compile(r"^[+-]?\d+,\d+$")

_TIME_HEADER_HINTS = (
    "tỷ lệ thời gian",
    "ty le thoi gian",
    "thời gian",
    "thoi gian",
    "vị trí",
    "vi tri",
    "giây",
    "giay",
    "mốc",
    "moc",
    "tiến độ",
    "tien do",
    "elapsed",
    "position",
    "time",
    "ratio",
    "second",
    "sec",
    "timestamp",
    "duration",
)
_RETENTION_HEADER_HINTS = (
    "giữ chân",
    "giu chan",
    "người xem",
    "nguoi xem",
    "khán giả",
    "khan gia",
    "audience",
    "retention",
    "watching",
    "viewer",
)
_RELATIVE_HINTS = ("tương đối", "tuong doi", "relative")
_SECONDS_HINTS = ("giây", "giay", "second", "sec", "(s)")
_RATIO_HINTS = ("tỷ lệ", "ty le", "ratio")
_PERCENT_HINTS = ("%", "phần trăm", "phan tram", "percent", "vị trí", "vi tri", "position")


@dataclass(frozen=True)
class LineTiming:
    """Measured timeline span for one long-form script line."""

    line_id: str
    text: str
    start_s: float
    end_s: float
    scene_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class RetentionCsvData:
    """Parsed raw retention points before converting the time axis to seconds."""

    points: tuple[tuple[float, float], ...]
    x_header: str
    y_header: str
    any_x_timestamp: bool
    any_y_percent: bool
    delimiter: str


def _norm_header(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).lower().split())


def _parse_timestamp_seconds(raw: str) -> float | None:
    match = _TIMESTAMP_RE.match(raw)
    if match is None:
        return None
    first, second, third = match.groups()
    if third is not None:
        hours, minutes, seconds = int(first), int(second), int(third)
        if minutes >= 60 or seconds >= 60:
            return None
        return float(hours * 3600 + minutes * 60 + seconds)
    minutes, seconds = int(first), int(second)
    if seconds >= 60:
        return None
    return float(minutes * 60 + seconds)


def _parse_locale_value(
    raw: str,
    *,
    allow_timestamp: bool = False,
) -> tuple[float | None, bool, bool]:
    """Parse a numeric cell accepting ``.`` or ``,`` decimals, ``%``, and optional ``MM:SS``."""
    cleaned = raw.replace("\ufeff", "").replace("\xa0", " ").strip()
    if not cleaned:
        return None, False, False
    if allow_timestamp:
        ts = _parse_timestamp_seconds(cleaned)
        if ts is not None:
            return ts, False, True
    had_percent = "%" in cleaned
    cleaned = cleaned.replace("%", "").strip()
    if not cleaned:
        return None, had_percent, False
    if "." in cleaned and "," in cleaned:
        if cleaned.rfind(",") > cleaned.rfind("."):
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    elif "," in cleaned:
        if _DECIMAL_COMMA_RE.match(cleaned):
            cleaned = cleaned.replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    try:
        value = float(cleaned)
    except ValueError:
        return None, had_percent, False
    if not math.isfinite(value):
        return None, had_percent, False
    return value, had_percent, False


def _detect_delimiter(non_empty_lines: Sequence[str]) -> str:
    sample = list(non_empty_lines[:12])
    for candidate in (";", "\t"):
        parsed = list(csv.reader(sample, delimiter=candidate))
        if len(parsed) >= 2 and all(len(row) >= 2 for row in parsed):
            return candidate
    return ","


def _select_columns(header_row: Sequence[str]) -> tuple[int, int] | None:
    normalized = [_norm_header(cell) for cell in header_row]
    x_candidates: list[int] = []
    y_candidates: list[tuple[int, int]] = []
    for index, label in enumerate(normalized):
        if any(hint in label for hint in _TIME_HEADER_HINTS) and not any(
            hint in label for hint in ("giữ chân", "giu chan", "retention", "người xem", "nguoi xem")
        ):
            x_candidates.append(index)
        if any(hint in label for hint in _RETENTION_HEADER_HINTS):
            priority = 1 if any(rel in label for rel in _RELATIVE_HINTS) else 0
            y_candidates.append((priority, index))
    if not x_candidates or not y_candidates:
        return None
    y_candidates.sort(key=lambda pair: (pair[0], pair[1]))
    x_idx = x_candidates[0]
    for _priority, y_idx in y_candidates:
        if y_idx != x_idx:
            return x_idx, y_idx
    return None


def parse_retention_csv(text: str) -> RetentionCsvData:
    """Parse YouTube Studio audience-retention CSV (English or Vietnamese, ``,`` or ``.``)."""
    stripped = text.lstrip("\ufeff")
    non_empty_lines = [line for line in stripped.splitlines() if line.strip()]
    if not non_empty_lines:
        raise ValueError("File CSV đường giữ chân rỗng.")
    delimiter = _detect_delimiter(non_empty_lines)
    rows = [row for row in csv.reader(io.StringIO(stripped), delimiter=delimiter) if any(c.strip() for c in row)]
    if len(rows) < 2:
        raise ValueError("File CSV cần ít nhất 2 mốc dữ liệu đường giữ chân hợp lệ.")

    first_row = rows[0]
    first_numeric = [
        _parse_locale_value(cell, allow_timestamp=True)[0]
        for cell in first_row
    ]
    has_header = sum(v is not None for v in first_numeric) < 2
    header_row = first_row if has_header else []
    data_rows = rows[1:] if has_header else rows
    selected = _select_columns(header_row) if has_header else None

    points: list[tuple[float, float]] = []
    any_x_ts = False
    any_y_pct = False
    x_header = header_row[selected[0]].strip() if selected is not None else (
        header_row[0].strip() if len(header_row) >= 1 else ""
    )
    y_header = header_row[selected[1]].strip() if selected is not None else (
        header_row[1].strip() if len(header_row) >= 2 else ""
    )

    for row in data_rows:
        if selected is not None:
            x_idx, y_idx = selected
            if max(x_idx, y_idx) >= len(row):
                continue
            x_val, _x_pct, x_ts = _parse_locale_value(row[x_idx], allow_timestamp=True)
            y_val, y_pct, _y_ts = _parse_locale_value(row[y_idx], allow_timestamp=False)
            if x_val is None or y_val is None:
                continue
            any_x_ts = any_x_ts or x_ts
            any_y_pct = any_y_pct or y_pct
            points.append((x_val, y_val))
        else:
            parsed_cells: list[tuple[float, bool, bool]] = []
            for idx, cell in enumerate(row):
                val, pct, ts = _parse_locale_value(cell, allow_timestamp=(idx == 0))
                if val is not None:
                    parsed_cells.append((val, pct, ts))
            if len(parsed_cells) >= 2:
                any_x_ts = any_x_ts or parsed_cells[0][2]
                any_y_pct = any_y_pct or parsed_cells[1][1]
                points.append((parsed_cells[0][0], parsed_cells[1][0]))

    if len(points) < 2:
        raise ValueError("Không đọc được ít nhất 2 mốc giữ chân hợp lệ từ file CSV.")

    points.sort(key=lambda pair: pair[0])
    ys = [y for _x, y in points]
    if not any_y_pct and max(ys) <= 1.05:
        points = [(x, y * 100.0) for x, y in points]

    return RetentionCsvData(
        points=tuple(points),
        x_header=x_header,
        y_header=y_header,
        any_x_timestamp=any_x_ts,
        any_y_percent=any_y_pct,
        delimiter=delimiter,
    )


def _detect_time_unit(csv_data: RetentionCsvData, total_duration_s: float) -> str:
    if csv_data.any_x_timestamp:
        return "seconds"
    xs = [x for x, _y in csv_data.points]
    max_x = max(xs)
    header = _norm_header(csv_data.x_header)
    if any(hint in header for hint in _SECONDS_HINTS):
        return "seconds"
    if any(hint in header for hint in _RATIO_HINTS) and max_x <= 1.05:
        return "ratio"
    if any(hint in header for hint in _PERCENT_HINTS):
        if max_x <= 1.05 and any(0.0 < x < 1.0 for x in xs):
            return "ratio"
        if max_x <= 100.5:
            return "percent"
    if max_x <= 1.05 and total_duration_s > 2.0:
        return "ratio"
    if max_x > 100.5:
        return "seconds"
    if (
        total_duration_s > 0.0
        and abs(max_x - total_duration_s) / total_duration_s <= 0.15
        and abs(max_x - 100.0) > 5.0
    ):
        return "seconds"
    return "percent"


def _to_seconds(x: float, time_unit: str, total_duration_s: float) -> float:
    if time_unit == "ratio":
        return x * total_duration_s
    if time_unit == "percent":
        return (x / 100.0) * total_duration_s
    return x


def _load_script_texts(revision_root: Path) -> tuple[dict[str, str], set[str]]:
    script_path = revision_root / "script" / "script.yaml"
    if not script_path.is_file():
        return {}, set()
    script = Script.model_validate(read_yaml(script_path))
    long_lines = long_form_lines(script)
    text_by_id = {line.id: line.text for line in long_lines}
    clip_ids = {
        line.id
        for line in script.lines
        if line.id not in text_by_id or line.clip_id is not None
    }
    return text_by_id, clip_ids


def load_revision_line_timings(revision_root: Path) -> tuple[list[LineTiming], float]:
    """Load real post-TTS per-line timings from a built revision's timing or render input."""
    text_by_id, clip_line_ids = _load_script_texts(revision_root)
    renders_dir = revision_root / "renders"
    timing_path = renders_dir / "scene-timing.json"
    render_input_path = renders_dir / "render-input.json"

    narration_by_scene: dict[str, str] = {}
    narration_by_line: dict[str, str] = {}
    render_input_data: Mapping[str, Any] | None = None
    if render_input_path.is_file():
        loaded_ri = json.loads(render_input_path.read_text(encoding="utf-8"))
        if isinstance(loaded_ri, Mapping):
            render_input_data = loaded_ri
            for row in loaded_ri.get("scenes") or ():
                if not isinstance(row, Mapping):
                    continue
                sid = str(row.get("id") or row.get("scene_id") or "").strip()
                lid = str(row.get("script_line_id") or "").strip()
                narr = str(row.get("narration") or "").strip()
                if sid and narr:
                    narration_by_scene[sid] = narr
                if lid and narr and lid not in narration_by_line:
                    narration_by_line[lid] = narr

    scene_rows: list[tuple[str, str | None, float, float]] = []
    if timing_path.is_file():
        timing = json.loads(timing_path.read_text(encoding="utf-8"))
        if not isinstance(timing, Mapping):
            raise ValueError(f"Timing không hợp lệ: {timing_path}")
        raw_fps = timing.get("fps")
        fps = (
            float(raw_fps)
            if isinstance(raw_fps, (int, float)) and not isinstance(raw_fps, bool) and raw_fps > 0
            else 30.0
        )
        alignment_start_ms: dict[str, int] = {}
        for row in timing.get("audio_alignment") or ():
            if not isinstance(row, Mapping):
                continue
            sid = str(row.get("scene_id") or "").strip()
            raw_ms = row.get("video_start_ms")
            if sid and isinstance(raw_ms, (int, float)) and not isinstance(raw_ms, bool):
                alignment_start_ms[sid] = int(raw_ms)

        # Reuse restore_timed_storyboard when a matching storyboard is present.
        board_path = revision_root / "storyboard" / "storyboard.yaml"
        restored_scenes = None
        if board_path.is_file():
            try:
                approved_board = Storyboard.model_validate(
                    read_yaml(board_path),
                    context={"allow_legacy_render_parity": True},
                )
                restored_board = restore_timed_storyboard(approved_board, dict(timing))
                restored_scenes = restored_board.scenes
            except (OSError, ValueError, TypeError, yaml.YAMLError):
                restored_scenes = None

        if restored_scenes is not None:
            for scene in restored_scenes:
                if alignment_start_ms and scene.id not in alignment_start_ms:
                    continue
                if scene.clip_only is not None:
                    continue
                if scene.script_line_id in clip_line_ids:
                    continue
                start_s = (
                    alignment_start_ms[scene.id] / 1000.0
                    if scene.id in alignment_start_ms
                    else scene.start_frame / fps
                )
                end_s = (scene.start_frame + scene.duration_frames) / fps
                if scene.script_line_id and scene.narration and scene.script_line_id not in narration_by_line:
                    narration_by_line[scene.script_line_id] = scene.narration
                scene_rows.append((scene.id, scene.script_line_id, start_s, end_s))
        else:
            for row in timing.get("scenes") or ():
                if not isinstance(row, Mapping):
                    continue
                sid = str(row.get("scene_id") or row.get("id") or "").strip()
                if alignment_start_ms and sid not in alignment_start_ms:
                    continue
                raw_lid = row.get("script_line_id")
                lid = str(raw_lid).strip() if isinstance(raw_lid, str) and raw_lid.strip() else None
                if lid in clip_line_ids:
                    continue
                start_frame = row.get("start_frame")
                duration_frames = row.get("duration_frames")
                if not isinstance(start_frame, (int, float)) or isinstance(start_frame, bool):
                    continue
                if not isinstance(duration_frames, (int, float)) or isinstance(duration_frames, bool):
                    continue
                start_s = (
                    alignment_start_ms[sid] / 1000.0
                    if sid in alignment_start_ms
                    else float(start_frame) / fps
                )
                end_s = (float(start_frame) + float(duration_frames)) / fps
                scene_rows.append((sid, lid, start_s, end_s))
    elif render_input_data is not None:
        raw_fps = render_input_data.get("fps")
        fps = (
            float(raw_fps)
            if isinstance(raw_fps, (int, float)) and not isinstance(raw_fps, bool) and raw_fps > 0
            else 30.0
        )
        for row in render_input_data.get("scenes") or ():
            if not isinstance(row, Mapping):
                continue
            sid = str(row.get("id") or row.get("scene_id") or "").strip()
            raw_lid = row.get("script_line_id")
            lid = str(raw_lid).strip() if isinstance(raw_lid, str) and raw_lid.strip() else None
            if lid in clip_line_ids:
                continue
            start_frame = row.get("start_frame")
            duration_frames = row.get("duration_frames")
            if not isinstance(start_frame, (int, float)) or isinstance(start_frame, bool):
                continue
            if not isinstance(duration_frames, (int, float)) or isinstance(duration_frames, bool):
                continue
            start_s = float(start_frame) / fps
            end_s = (float(start_frame) + float(duration_frames)) / fps
            scene_rows.append((sid, lid, start_s, end_s))
    else:
        raise FileNotFoundError(
            f"Revision {revision_root.name} chưa có timing dựng thật "
            "(thiếu renders/scene-timing.json và renders/render-input.json)."
        )

    if not scene_rows:
        raise ValueError(f"Không có dòng/cảnh có timing hợp lệ trong {revision_root}.")

    total_duration_s = max(end_s for _sid, _lid, _start_s, end_s in scene_rows)
    line_timings: list[LineTiming] = []
    for line_id, group_iter in groupby(scene_rows, key=lambda item: item[1]):
        if line_id is None:
            continue
        group = list(group_iter)
        start_s = min(item[2] for item in group)
        end_s = max(item[3] for item in group)
        scene_ids = tuple(item[0] for item in group if item[0])
        text = (
            text_by_id.get(line_id)
            or narration_by_line.get(line_id)
            or (narration_by_scene.get(scene_ids[0], "") if scene_ids else "")
        )
        line_timings.append(
            LineTiming(
                line_id=line_id,
                text=text,
                start_s=start_s,
                end_s=end_s,
                scene_ids=scene_ids,
            )
        )
    if not line_timings:
        raise ValueError(f"Không ánh xạ được dòng kịch bản nào từ timing trong {revision_root}.")
    return line_timings, total_duration_s


def _interpolate_retention(points_s: Sequence[tuple[float, float]], target_s: float) -> float:
    if target_s <= points_s[0][0]:
        return points_s[0][1]
    if target_s >= points_s[-1][0]:
        return points_s[-1][1]
    for index in range(1, len(points_s)):
        t0, y0 = points_s[index - 1]
        t1, y1 = points_s[index]
        if target_s <= t1:
            if t1 <= t0:
                return y1
            ratio = (target_s - t0) / (t1 - t0)
            return y0 + ratio * (y1 - y0)
    return points_s[-1][1]


def _map_interval_to_line(
    t_from: float,
    t_to: float,
    line_timings: Sequence[LineTiming],
) -> LineTiming | None:
    if not line_timings:
        return None
    if t_to > t_from:
        best_overlap = 0.0
        best_line: LineTiming | None = None
        for line in line_timings:
            overlap = max(0.0, min(t_to, line.end_s) - max(t_from, line.start_s))
            if overlap > best_overlap:
                best_overlap = overlap
                best_line = line
            elif overlap > 0.0 and overlap == best_overlap and best_line is not None:
                if line.start_s <= t_from < line.end_s:
                    best_line = line
        if best_line is not None:
            return best_line
    for line in line_timings:
        if line.start_s <= t_from < line.end_s:
            return line
    nearest = min(
        line_timings,
        key=lambda line: (
            0.0
            if line.start_s <= t_from <= line.end_s
            else min(abs(t_from - line.start_s), abs(t_from - line.end_s))
        ),
    )
    distance = (
        0.0
        if nearest.start_s <= t_from <= nearest.end_s
        else min(abs(t_from - nearest.start_s), abs(t_from - nearest.end_s))
    )
    return nearest if distance <= NEARBY_LINE_WINDOW_SECONDS else None


def _short_quote(text: str, limit: int = 120) -> str:
    compact = " ".join(text.split())
    return compact if len(compact) <= limit else compact[: limit - 1] + "…"


def analyze_retention_curve(
    csv_text: str,
    line_timings: Sequence[LineTiming],
    *,
    total_duration_s: float | None = None,
    source_csv: str = "",
) -> dict[str, Any]:
    """Analyze a retention CSV against measured script-line timings and return structured findings."""
    csv_data = parse_retention_csv(csv_text)
    duration_s = (
        float(total_duration_s)
        if total_duration_s is not None and total_duration_s > 0.0
        else (max((line.end_s for line in line_timings), default=0.0))
    )
    time_unit = _detect_time_unit(csv_data, duration_s)
    if time_unit in {"ratio", "percent"} and duration_s <= 0.0:
        raise ValueError("Cần tổng thời lượng video từ timing thật để quy đổi trục phần trăm/tỷ lệ sang giây.")

    points_s: list[tuple[float, float]] = [
        (_to_seconds(x, time_unit, duration_s), y) for x, y in csv_data.points
    ]
    effective_duration_s = max(duration_s, points_s[-1][0])

    start_pct = points_s[0][1] if points_s[0][1] > 0.0 else 100.0
    end_pct = points_s[-1][1]
    cutoff_s = min(HOOK_WINDOW_SECONDS, effective_duration_s) if effective_duration_s > 0.0 else HOOK_WINDOW_SECONDS

    hook_points = [y for t, y in points_s if t <= cutoff_s + 1e-6]
    if len(hook_points) >= 2:
        hook_end_pct = min(hook_points)
    else:
        hook_end_pct = min(start_pct, _interpolate_retention(points_s, cutoff_s))
    hook_leak_pct = max(0.0, start_pct - hook_end_pct)
    if hook_leak_pct < HOOK_HEALTHY_MAX_LEAK_PCT:
        hook_verdict = "healthy"
        hook_verdict_vi = "khỏe (< 25%)"
    elif hook_leak_pct < HOOK_SEVERE_MIN_LEAK_PCT:
        hook_verdict = "leaking"
        hook_verdict_vi = "rò (25–40%)"
    else:
        hook_verdict = "severe"
        hook_verdict_vi = "rò nặng (>= 40%)"

    hook_lines = [line for line in line_timings if line.start_s < cutoff_s]

    raw_drops: list[tuple[float, float, float, float, float, float, float, float]] = []
    for index in range(1, len(points_s)):
        t0, y0 = points_s[index - 1]
        t1, y1 = points_s[index]
        x0, _ = csv_data.points[index - 1]
        x1, _ = csv_data.points[index]
        lost = y0 - y1
        span_s = (t1 - t0) if (t1 - t0) > 0.0 else 1.0
        rate = lost / span_s
        raw_drops.append((rate, t0, t1, lost, y0, y1, x0, x1))

    ranked_drops = sorted(raw_drops, key=lambda item: (item[0], item[3]), reverse=True)
    cliffs: list[dict[str, Any]] = []
    for rate, t0, t1, lost, y0, y1, x0, x1 in ranked_drops[:CLIFF_MAX_COUNT]:
        if lost <= CLIFF_MIN_LOST_PCT:
            continue
        matched = _map_interval_to_line(t0, t1, line_timings)
        cliffs.append(
            {
                "from_s": round(t0, 1),
                "to_s": round(t1, 1),
                "timestamp": format_chapter_timestamp(t0 * 1000.0),
                "from_raw": round(x0, 4),
                "to_raw": round(x1, 4),
                "retention_from_pct": round(y0, 2),
                "retention_to_pct": round(y1, 2),
                "lost_pct": round(lost, 2),
                "rate_pct_per_s": round(rate, 3),
                "line_id": matched.line_id if matched is not None else None,
                "line_text": matched.text if matched is not None else "",
                "scene_ids": list(matched.scene_ids) if matched is not None else [],
            }
        )

    mid_rates = [rate for rate, t0, _t1, _lost, *_rest in raw_drops if t0 >= cutoff_s - 1e-6]
    slide_pct_per_s = (sum(mid_rates) / len(mid_rates)) if mid_rates else 0.0
    slide_pct_per_minute = slide_pct_per_s * 60.0
    mid_start_pct = _interpolate_retention(points_s, cutoff_s)
    mid_total_lost_pct = max(0.0, mid_start_pct - end_pct)

    line_details: list[dict[str, Any]] = []
    for line in line_timings:
        r_start = _interpolate_retention(points_s, line.start_s)
        r_end = _interpolate_retention(points_s, line.end_s)
        line_details.append(
            {
                "line_id": line.line_id,
                "timestamp": format_chapter_timestamp(line.start_s * 1000.0),
                "start_s": round(line.start_s, 1),
                "end_s": round(line.end_s, 1),
                "scene_ids": list(line.scene_ids),
                "text": line.text,
                "retention_start_pct": round(r_start, 2),
                "retention_end_pct": round(r_end, 2),
                "lost_pct": round(r_start - r_end, 2),
            }
        )

    conclusion = _build_conclusion(
        hook_leak_pct=hook_leak_pct,
        hook_lines=hook_lines,
        cliffs=cliffs,
        cutoff_s=cutoff_s,
        slide_pct_per_s=slide_pct_per_s,
        slide_pct_per_minute=slide_pct_per_minute,
        mid_total_lost_pct=mid_total_lost_pct,
    )

    return {
        "schema_version": "1.0",
        "source_csv": source_csv,
        "time_unit": time_unit,
        "points": len(points_s),
        "duration_s": round(effective_duration_s, 1),
        "start_pct": round(start_pct, 2),
        "end_pct": round(end_pct, 2),
        "conclusion": conclusion,
        "hook": {
            "window_s": round(cutoff_s, 1),
            "start_pct": round(start_pct, 2),
            "end_pct": round(hook_end_pct, 2),
            "leak_pct": round(hook_leak_pct, 2),
            "verdict": hook_verdict,
            "verdict_vi": hook_verdict_vi,
            "line_ids": [line.line_id for line in hook_lines],
        },
        "cliffs": cliffs,
        "mid_slide": {
            "after_s": round(cutoff_s, 1),
            "pct_per_s": round(slide_pct_per_s, 4),
            "pct_per_minute": round(slide_pct_per_minute, 2),
            "total_lost_pct": round(mid_total_lost_pct, 2),
        },
        "lines": line_details,
    }


def _build_conclusion(
    *,
    hook_leak_pct: float,
    hook_lines: Sequence[LineTiming],
    cliffs: Sequence[dict[str, Any]],
    cutoff_s: float,
    slide_pct_per_s: float,
    slide_pct_per_minute: float,
    mid_total_lost_pct: float,
) -> dict[str, Any]:
    post_hook_cliffs = [c for c in cliffs if c["from_s"] >= cutoff_s - 1e-6]
    biggest_cliff = (
        max(cliffs, key=lambda c: (c["lost_pct"], c["rate_pct_per_s"]))
        if cliffs
        else None
    )
    biggest_post_hook = (
        max(post_hook_cliffs, key=lambda c: (c["lost_pct"], c["rate_pct_per_s"]))
        if post_hook_cliffs
        else None
    )

    if hook_leak_pct >= HOOK_HEALTHY_MAX_LEAK_PCT and (
        biggest_post_hook is None or biggest_post_hook["lost_pct"] < hook_leak_pct
    ):
        hook_cliffs = [c for c in cliffs if c["from_s"] < cutoff_s - 1e-6 and c.get("line_id")]
        if hook_cliffs:
            focus_cliff = max(hook_cliffs, key=lambda c: (c["lost_pct"], c["rate_pct_per_s"]))
            focus_id = focus_cliff["line_id"]
            focus_text = focus_cliff["line_text"]
            focus_ts = focus_cliff["timestamp"]
        elif hook_lines:
            focus_id = hook_lines[0].line_id
            focus_text = hook_lines[0].text
            focus_ts = format_chapter_timestamp(hook_lines[0].start_s * 1000.0)
        else:
            focus_id = None
            focus_text = ""
            focus_ts = "00:00"
        line_hint = (
            f'dòng {focus_id} ("{_short_quote(focus_text)}")'
            if focus_id and focus_text
            else (f"dòng {focus_id}" if focus_id else "câu mở đầu")
        )
        return {
            "leak_type": "hook",
            "biggest_leak": (
                f"Rò hook mạnh: mất {hook_leak_pct:.1f}% người xem trong {cutoff_s:g} s đầu "
                f"(ngưỡng khỏe < {HOOK_HEALTHY_MAX_LEAK_PCT:g}%)"
                + (f", rơi mạnh nhất ở {focus_id} ({focus_ts})" if focus_id else "")
                + "."
            ),
            "line_id": focus_id,
            "line_text": focus_text,
            "timestamp": focus_ts,
            "lost_pct": round(hook_leak_pct, 2),
            "recommended_change": (
                f"Sửa {line_hint} trước mọi thứ khác: bỏ phần rào đón, vào thẳng câu hỏi/hệ quả "
                f"ngay trong {cutoff_s:g} s đầu để đưa rò hook xuống dưới 25%."
            ),
        }

    if biggest_cliff is not None:
        line_id = biggest_cliff.get("line_id")
        line_text = biggest_cliff.get("line_text", "")
        ts = biggest_cliff["timestamp"]
        lost = biggest_cliff["lost_pct"]
        where = f"dòng {line_id} ({ts})" if line_id else f"mốc {ts}"
        snippet = f': "{_short_quote(line_text)}"' if line_text else ""
        return {
            "leak_type": "cliff",
            "biggest_leak": f"Vực rơi lớn nhất tại {where} (-{lost:.1f}%){snippet}.",
            "line_id": line_id,
            "line_text": line_text,
            "timestamp": ts,
            "lost_pct": round(lost, 2),
            "recommended_change": (
                f"Cắt gọn hoặc đổi cách dẫn ngay tại {where} — đây là khoảnh khắc người xem "
                "bỏ đi đột ngột nhất; rút ngắn lời giải thích hoặc chuyển thẳng sang ý cốt lõi."
            ),
        }

    if slide_pct_per_s > 0.0:
        return {
            "leak_type": "slide",
            "biggest_leak": (
                f"Dốc trượt giữa bài: mất đều {slide_pct_per_minute:.1f}%/phút "
                f"(tổng -{mid_total_lost_pct:.1f}% sau mốc {cutoff_s:g} s, không có vực đơn lẻ > 0,8%)."
            ),
            "line_id": None,
            "line_text": "",
            "timestamp": format_chapter_timestamp(cutoff_s * 1000.0),
            "lost_pct": round(mid_total_lost_pct, 2),
            "recommended_change": (
                "Trượt đều giữa bài là vấn đề nhịp độ chứ không phải một câu sai riêng lẻ: "
                "hãy cắt ngắn các đoạn lặp ở phần giữa để tăng nhịp, đừng viết lại từng câu."
            ),
        }

    return {
        "leak_type": "healthy",
        "biggest_leak": (
            f"Đường giữ chân ổn định (rò hook {hook_leak_pct:.1f}% < 25%, không có vực rơi > 0,8%)."
        ),
        "line_id": hook_lines[0].line_id if hook_lines else None,
        "line_text": hook_lines[0].text if hook_lines else "",
        "timestamp": "00:00",
        "lost_pct": round(hook_leak_pct, 2),
        "recommended_change": "Giữ nguyên cấu trúc mở đầu và nhịp dẫn hiện tại làm chuẩn cho các tập sau.",
    }


def analyze_project_retention(
    project_dir: Path,
    csv_path: Path,
    *,
    report_date: date | None = None,
) -> tuple[dict[str, Any], Path]:
    """Analyze ``csv_path`` for ``project_dir``'s active revision and write ``analytics/retention-<date>.yaml``."""
    layout = resolve_project_layout(project_dir)
    if not csv_path.is_file():
        raise FileNotFoundError(f"Không tìm thấy file CSV giữ chân: {csv_path}")
    csv_text = csv_path.read_text(encoding="utf-8-sig", errors="replace")
    line_timings, total_duration_s = load_revision_line_timings(layout.artifact_root)
    report = analyze_retention_curve(
        csv_text,
        line_timings,
        total_duration_s=total_duration_s,
        source_csv=csv_path.name,
    )
    stamped_date = report_date or datetime.now().astimezone().date()
    date_str = stamped_date.isoformat()
    payload = {
        "schema_version": report["schema_version"],
        "analyzed_date": date_str,
        "project_slug": layout.manifest.slug,
        "revision": layout.manifest.active_revision,
        **{k: v for k, v in report.items() if k != "schema_version"},
    }
    output_path = layout.artifact_root / "analytics" / f"retention-{date_str}.yaml"
    write_yaml_atomic(output_path, payload)
    return payload, output_path


def format_retention_report(
    report: Mapping[str, Any],
    *,
    output_path: Path | None = None,
) -> str:
    """Format a concise Vietnamese CLI summary: one conclusion first, then details."""
    conclusion = report["conclusion"]
    hook = report["hook"]
    cliffs = report["cliffs"]
    slide = report["mid_slide"]
    slug = report.get("project_slug", "")
    rev = report.get("revision", "")
    header_target = f"{slug} (rev {rev})" if slug else str(report.get("source_csv") or "retention")

    lines = [
        (
            f"Đường giữ chân: {header_target} | {report['points']} mốc | "
            f"{report['start_pct']:.1f}% -> {report['end_pct']:.1f}% | thời lượng {report['duration_s']:.1f} s"
        ),
        "",
        "KẾT LUẬN",
        f"  Rò lớn nhất: {conclusion['biggest_leak']}",
        f"  Một thay đổi đề xuất: {conclusion['recommended_change']}",
        "",
        "CHI TIẾT",
        (
            f"  Rò hook ({hook['window_s']:g} s đầu): -{hook['leak_pct']:.1f}% "
            f"({hook['start_pct']:.1f}% -> {hook['end_pct']:.1f}%) [{hook['verdict_vi']}]"
        ),
    ]
    if hook.get("line_ids"):
        lines.append(f"    Các dòng trong hook: {', '.join(hook['line_ids'])}")
    lines.append("  Các vực rơi dốc (> 0,8%):")
    if cliffs:
        for cliff in cliffs:
            line_id = cliff.get("line_id") or "?"
            quote = _short_quote(cliff.get("line_text", ""), 100)
            quote_part = f' — "{quote}"' if quote else ""
            lines.append(
                f"    -{cliff['lost_pct']:5.1f}% tại {cliff['timestamp']} "
                f"({cliff['from_s']:g}–{cliff['to_s']:g} s) · {line_id}{quote_part}"
            )
    else:
        lines.append("    Không có vực nào rơi quá 0,8% — hao hụt chủ yếu do trượt đều.")
    lines.append(
        f"  Dốc trượt giữa bài (sau {slide['after_s']:g} s): "
        f"{slide['pct_per_s']:.3f}%/s ({slide['pct_per_minute']:.2f}%/phút, tổng -{slide['total_lost_pct']:.1f}%)"
    )
    if report.get("lines"):
        lines.append("  Ánh xạ theo dòng lời:")
        for row in report["lines"]:
            quote = _short_quote(row.get("text", ""), 80)
            lines.append(
                f"    {row['timestamp']} {row['line_id']} "
                f"({row['retention_start_pct']:.1f}% -> {row['retention_end_pct']:.1f}%, "
                f"{-row['lost_pct']:+.1f}%): {quote}"
            )
    if output_path is not None:
        lines.append("")
        lines.append(f"Đã ghi: {output_path}")
    return "\n".join(lines)
