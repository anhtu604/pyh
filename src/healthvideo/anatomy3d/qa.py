"""Automated quality-assurance checks and off-white compositing for anatomy3d renders."""
from __future__ import annotations

import math
import struct
import zlib
from collections.abc import Sequence
from pathlib import Path
from typing import Any

OFF_WHITE_RGB: tuple[int, int, int] = (247, 244, 236)

_THUMB_W = 160
_THUMB_H = 90


class AnatomyQAError(RuntimeError):
    """Raised when an anatomy3d scene fails automated QA gates."""

    def __init__(self, qa: dict[str, Any], message: str) -> None:
        super().__init__(message)
        self.qa = qa


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    return (
        struct.pack(">I", len(data))
        + tag
        + data
        + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    )


def write_rgb_png(path: Path, width: int, height: int, rgb_bytes: bytes) -> None:
    """Write an 8-bit RGB PNG (filter=0) atomically via a temporary file."""
    if width <= 0 or height <= 0:
        raise ValueError(f"Invalid PNG dimensions: {width}x{height}")
    expected_len = width * height * 3
    if len(rgb_bytes) != expected_len:
        raise ValueError(f"Expected {expected_len} RGB bytes, got {len(rgb_bytes)}")

    row_stride = width * 3
    raw = bytearray((row_stride + 1) * height)
    dst_stride = row_stride + 1
    for y in range(height):
        src_start = y * row_stride
        dst_start = y * dst_stride
        raw[dst_start] = 0
        raw[dst_start + 1 : dst_start + dst_stride] = rgb_bytes[src_start : src_start + row_stride]

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress(bytes(raw), level=6)
    png_bytes = (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f"{path.name}.tmp")
    tmp_path.write_bytes(png_bytes)
    tmp_path.replace(path)


def _has_blender_images() -> bool:
    try:
        import bpy
        import numpy  # noqa: F401
    except ImportError:
        return False
    return hasattr(getattr(bpy, "data", None), "images")


def _composite_one_blender(
    frame_path: Path,
    frame_num: int,
    bg_rgb: tuple[int, int, int],
) -> dict[str, Any]:
    import bpy
    import numpy as np

    img = bpy.data.images.load(str(frame_path), check_existing=False)
    try:
        w, h = int(img.size[0]), int(img.size[1])
        if w <= 0 or h <= 0:
            raise ValueError(f"Invalid image size for {frame_path}: {w}x{h}")
        buf = np.empty(w * h * 4, dtype=np.float32)
        img.pixels.foreach_get(buf)
        arr = buf.reshape((h, w, 4))[::-1]
    finally:
        bpy.data.images.remove(img, do_unlink=True)

    rgb_255 = arr[:, :, :3] * 255.0
    alpha = arr[:, :, 3]
    bg_mask = alpha < 0.02
    bg_pixel_ratio = float(bg_mask.mean())

    bg_arr = np.array(bg_rgb, dtype=np.float32)
    comp = np.clip(
        np.rint(rgb_255 * alpha[:, :, None] + bg_arr[None, None, :] * (1.0 - alpha[:, :, None])),
        0,
        255,
    ).astype(np.uint8)

    if np.any(bg_mask):
        bg_mean = [float(x) for x in comp[bg_mask].mean(axis=0)]
        bg_err = float(np.max(np.abs(np.array(bg_mean, dtype=np.float32) - bg_arr)))
    else:
        bg_mean = [float(bg_rgb[0]), float(bg_rgb[1]), float(bg_rgb[2])]
        bg_err = 0.0

    luma_2d = 0.299 * comp[:, :, 0] + 0.587 * comp[:, :, 1] + 0.114 * comp[:, :, 2]
    luma_mean = float(luma_2d.mean())

    ys = np.linspace(0, h - 1, _THUMB_H).astype(int)
    xs = np.linspace(0, w - 1, _THUMB_W).astype(int)
    thumb_gray = [float(x) for x in luma_2d[np.ix_(ys, xs)].ravel()]

    write_rgb_png(frame_path, w, h, comp.tobytes())
    return {
        "frame": int(frame_num),
        "bg_pixel_ratio": bg_pixel_ratio,
        "bg_mean_rgb": bg_mean,
        "bg_max_channel_err": bg_err,
        "luma_mean": luma_mean,
        "thumb_gray": thumb_gray,
    }


def _composite_one_pil(
    frame_path: Path,
    frame_num: int,
    bg_rgb: tuple[int, int, int],
) -> dict[str, Any]:
    from PIL import Image, ImageStat

    with Image.open(frame_path) as raw_img:
        rgba = raw_img.convert("RGBA")
        w, h = rgba.size
        _, _, _, a_band = rgba.split()
        # alpha < 0.02 corresponds to byte alpha <= 5 (5/255 = 0.0196 < 0.02 <= 6/255)
        hist = a_band.histogram()
        bg_count = sum(hist[:6])
        total_pixels = max(1, w * h)
        bg_pixel_ratio = bg_count / total_pixels

        bg_img = Image.new("RGBA", (w, h), (*bg_rgb, 255))
        comp_rgb = Image.alpha_composite(bg_img, rgba).convert("RGB")

    if bg_count > 0:
        bg_mask = a_band.point(lambda p: 255 if p <= 5 else 0)
        bg_mean = [float(v) for v in ImageStat.Stat(comp_rgb, mask=bg_mask).mean]
        bg_err = max(abs(bg_mean[c] - float(bg_rgb[c])) for c in range(3))
    else:
        bg_mean = [float(bg_rgb[0]), float(bg_rgb[1]), float(bg_rgb[2])]
        bg_err = 0.0

    mr, mg, mb = ImageStat.Stat(comp_rgb).mean
    luma_mean = 0.299 * mr + 0.587 * mg + 0.114 * mb

    thumb_img = comp_rgb.convert("L").resize((_THUMB_W, _THUMB_H), Image.Resampling.BILINEAR)
    thumb_gray = [float(v) for v in thumb_img.tobytes()]

    write_rgb_png(frame_path, w, h, comp_rgb.tobytes())
    return {
        "frame": int(frame_num),
        "bg_pixel_ratio": bg_pixel_ratio,
        "bg_mean_rgb": bg_mean,
        "bg_max_channel_err": bg_err,
        "luma_mean": luma_mean,
        "thumb_gray": thumb_gray,
    }


def composite_frames_off_white(
    out_dir: Path,
    frames: Sequence[int],
    bg_rgb: tuple[int, int, int] = OFF_WHITE_RGB,
) -> list[dict[str, Any]]:
    """Composite rendered RGBA PNG frames over `bg_rgb`, rewrite RGB PNGs, and return stats."""
    use_blender = _has_blender_images()
    stats: list[dict[str, Any]] = []
    for fr in frames:
        frame_path = out_dir / f"frame_{int(fr):04d}.png"
        if not frame_path.is_file():
            raise FileNotFoundError(f"Missing rendered frame for compositing: {frame_path}")
        if use_blender:
            stats.append(_composite_one_blender(frame_path, int(fr), bg_rgb))
        else:
            stats.append(_composite_one_pil(frame_path, int(fr), bg_rgb))
    return stats


def _thumb_mean_abs_diff(a: Sequence[float], b: Sequence[float]) -> float:
    if not a or len(a) != len(b):
        return 0.0
    try:
        import numpy as np

        return float(np.abs(np.asarray(a, dtype=np.float32) - np.asarray(b, dtype=np.float32)).mean())
    except ImportError:
        return sum(abs(x - y) for x, y in zip(a, b, strict=True)) / len(a)


def check_frame_luma_sequence(
    frame_stats: list[dict[str, Any]],
    *,
    bg_rgb: tuple[int, int, int] = OFF_WHITE_RGB,
    black_luma_min: float = 25.0,
    white_luma_max: float = 252.0,
    bg_tol: float = 3.0,
) -> dict[str, Any]:
    """Check rendered frame sequence for black frames, white flashes, flicker, and bg accuracy."""
    black_frames: list[int] = []
    white_flash_frames: list[int] = []
    flicker_frames: list[int] = []
    off_white_failed_frames: list[int] = []

    for s in frame_stats:
        fr = int(s["frame"])
        luma = float(s["luma_mean"])
        if luma < black_luma_min:
            black_frames.append(fr)
        if luma > white_luma_max:
            white_flash_frames.append(fr)

        bg_ratio = float(s.get("bg_pixel_ratio", 0.0))
        if bg_ratio >= 0.01:
            bg_mean = s.get("bg_mean_rgb")
            mean_err = (
                max(abs(float(bg_mean[c]) - float(bg_rgb[c])) for c in range(3))
                if isinstance(bg_mean, (list, tuple)) and len(bg_mean) == 3
                else 0.0
            )
            bg_err = max(float(s.get("bg_max_channel_err", 0.0)), mean_err)
            if bg_err > bg_tol or bg_ratio >= 0.999:
                off_white_failed_frames.append(fr)

    n = len(frame_stats)
    for i in range(1, n):
        t_cur = frame_stats[i].get("thumb_gray")
        t_prev = frame_stats[i - 1].get("thumb_gray")
        if not t_cur or not t_prev:
            continue
        d_prev = _thumb_mean_abs_diff(t_cur, t_prev)
        flagged = d_prev > 85.0
        if not flagged and i + 1 < n:
            t_next = frame_stats[i + 1].get("thumb_gray")
            if t_next:
                d_next = _thumb_mean_abs_diff(t_next, t_cur)
                d_skip = _thumb_mean_abs_diff(t_next, t_prev)
                if d_prev > 18.0 and d_next > 18.0 and d_skip < 0.45 * min(d_prev, d_next):
                    flagged = True
        if flagged:
            flicker_frames.append(int(frame_stats[i]["frame"]))

    luma_vals = [float(s["luma_mean"]) for s in frame_stats]
    passed = not (black_frames or white_flash_frames or flicker_frames or off_white_failed_frames)
    return {
        "passed": passed,
        "frame_count": n,
        "luma_min": round(min(luma_vals), 3) if luma_vals else 0.0,
        "luma_max": round(max(luma_vals), 3) if luma_vals else 0.0,
        "black_frames": black_frames,
        "white_flash_frames": white_flash_frames,
        "flicker_frames": flicker_frames,
        "off_white_failed_frames": off_white_failed_frames,
    }


def check_anchors_safe_margin(
    anchors_payload: dict[str, Any] | None,
    required_anchors: Sequence[str],
    rendered_frames: Sequence[int],
    *,
    margin_ratio: float = 0.05,
    visible_frames_by_anchor: dict[str, set[int]] | None = None,
) -> dict[str, Any]:
    """Verify every required anchor appears inside the safe viewport margin on visible frames."""
    req = list(required_anchors)
    if not req:
        return {"passed": True, "checked_anchors": [], "violations": []}

    if not isinstance(anchors_payload, dict):
        return {
            "passed": False,
            "checked_anchors": req,
            "violations": [{"anchor": "*", "reason": "missing_anchors_payload"}],
        }

    width = anchors_payload.get("width", 0)
    height = anchors_payload.get("height", 0)
    frames_map = anchors_payload.get("frames")
    if (
        not isinstance(width, (int, float))
        or not isinstance(height, (int, float))
        or width <= 0
        or height <= 0
        or not isinstance(frames_map, dict)
    ):
        return {
            "passed": False,
            "checked_anchors": req,
            "violations": [{"anchor": "*", "reason": "invalid_anchors_payload_dimensions"}],
        }

    x_min = margin_ratio * float(width)
    x_max = (1.0 - margin_ratio) * float(width)
    y_min = margin_ratio * float(height)
    y_max = (1.0 - margin_ratio) * float(height)

    violations: list[dict[str, Any]] = []
    for anchor in req:
        vis_set = (
            visible_frames_by_anchor.get(anchor)
            if visible_frames_by_anchor is not None and anchor in visible_frames_by_anchor
            else None
        )
        target_frames = (
            [int(fr) for fr in rendered_frames if int(fr) in vis_set]
            if vis_set is not None
            else [int(fr) for fr in rendered_frames]
        )
        seen_count = 0
        for fr in target_frames:
            frame_entry = frames_map.get(str(fr))
            if frame_entry is None:
                frame_entry = frames_map.get(fr)
            if not isinstance(frame_entry, dict) or anchor not in frame_entry:
                if vis_set is not None:
                    violations.append(
                        {"anchor": anchor, "frame": fr, "reason": "missing_on_visible_frame"}
                    )
                continue
            coords = frame_entry[anchor]
            if (
                not isinstance(coords, (list, tuple))
                or len(coords) != 2
                or not all(isinstance(c, (int, float)) and math.isfinite(float(c)) for c in coords)
            ):
                violations.append(
                    {"anchor": anchor, "frame": fr, "xy": coords, "reason": "invalid_coordinates"}
                )
                continue
            seen_count += 1
            x, y = float(coords[0]), float(coords[1])
            if not (x_min <= x <= x_max and y_min <= y <= y_max):
                violations.append(
                    {
                        "anchor": anchor,
                        "frame": fr,
                        "xy": [x, y],
                        "reason": "out_of_safe_margin",
                    }
                )
        if seen_count == 0:
            violations.append(
                {"anchor": anchor, "frame": None, "reason": "anchor_not_visible_in_rendered_frames"}
            )

    return {
        "passed": len(violations) == 0,
        "checked_anchors": req,
        "margin_ratio": margin_ratio,
        "violations": violations,
    }


def evaluate_scene_qa(
    *,
    expected_frames: Sequence[int],
    out_dir: Path,
    fps: int,
    frame_stats: list[dict[str, Any]],
    anchors_payload: dict[str, Any] | None,
    required_anchors: Sequence[str],
    bvh_summary: dict[str, Any] | None,
    require_lumen: bool = False,
    visible_frames_by_anchor: dict[str, set[int]] | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run all automated anatomy3d QA gates and return a JSON-serializable summary."""
    failures: list[str] = []
    expected_list = [int(fr) for fr in expected_frames]

    if fps != 30:
        failures.append(f"Expected fps=30, got {fps}")

    existing = [fr for fr in expected_list if (out_dir / f"frame_{fr:04d}.png").is_file()]
    if len(existing) != len(expected_list):
        missing = sorted(set(expected_list) - set(existing))
        failures.append(f"Missing rendered PNG frames: {missing[:10]}")

    if require_lumen and (
        bvh_summary is None or int(bvh_summary.get("total_points", 0)) <= 0
    ):
        failures.append("BVHTree lumen check missing or has 0 points")
    if bvh_summary is not None and int(bvh_summary.get("total_outside", 0)) > 0:
        failures.append(
            f"BVHTree lumen check found {bvh_summary['total_outside']} points outside vessel lumen"
        )

    luma = check_frame_luma_sequence(frame_stats)
    if len(frame_stats) != len(expected_list):
        failures.append(
            f"Frame stats count ({len(frame_stats)}) != expected ({len(expected_list)})"
        )
    if luma["black_frames"]:
        failures.append(f"Black frames detected: {luma['black_frames'][:10]}")
    if luma["white_flash_frames"]:
        failures.append(f"White flash frames detected: {luma['white_flash_frames'][:10]}")
    if luma["flicker_frames"]:
        failures.append(f"Single-frame flicker detected: {luma['flicker_frames'][:10]}")
    if luma["off_white_failed_frames"]:
        failures.append(
            f"Off-white background check failed on frames: {luma['off_white_failed_frames'][:10]}"
        )

    anchors = check_anchors_safe_margin(
        anchors_payload,
        required_anchors,
        expected_list,
        visible_frames_by_anchor=visible_frames_by_anchor,
    )
    if not anchors["passed"]:
        failures.append(f"Anchor safe-margin check failed ({len(anchors['violations'])} violations)")

    qa: dict[str, Any] = {
        "passed": len(failures) == 0,
        "failures": failures,
        "fps": fps,
        "frame_count": len(existing),
        "expected_frame_count": len(expected_list),
        "luma": luma,
        "anchors": anchors,
        "bvh_lumen": bvh_summary,
    }
    if extra:
        for k, v in extra.items():
            if k not in qa:
                qa[k] = v
    return qa


def assert_scene_qa_passed(qa: dict[str, Any]) -> dict[str, Any]:
    """Raise `AnatomyQAError` if `qa['passed']` is False; otherwise return `qa`."""
    if not qa.get("passed"):
        failures = qa.get("failures") or ["Anatomy3D scene QA failed"]
        raise AnatomyQAError(qa, "; ".join(str(f) for f in failures))
    return qa


__all__ = [
    "OFF_WHITE_RGB",
    "AnatomyQAError",
    "assert_scene_qa_passed",
    "check_anchors_safe_margin",
    "check_frame_luma_sequence",
    "composite_frames_off_white",
    "evaluate_scene_qa",
    "write_rgb_png",
]
