"""Zero-rotation continuous log-zoom camera, Netter studio lighting, and 2D anchor projection."""
from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import get_fcurves_compat, set_action_interpolation, set_linear_keyframes


@dataclass(frozen=True)
class CameraSegment:
    """One camera motion segment between frame f0 and f1 (inclusive).

    When `use_log_depth=True`, depth `d = y_pivot - y` is interpolated logarithmically
    so zooming across orders of magnitude (whole body -> organ -> cellular) feels
    constant-speed and smooth. Camera rotation stays strictly frontal (no orbit/roll).
    """

    f0: int
    f1: int
    pos0: tuple[float, float, float]
    pos1: tuple[float, float, float]
    y_pivot: float = 0.0
    use_log_depth: bool = False
    y_pivot0: float | None = None


def _view_basis(
    azimuth_deg: float, elevation_deg: float
) -> tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]:
    """Return camera (right, up, back_offset) unit vectors for LAO azimuth & elevation."""
    az = math.radians(azimuth_deg)
    el = math.radians(elevation_deg)
    sin_az, cos_az = math.sin(az), math.cos(az)
    sin_el, cos_el = math.sin(el), math.cos(el)
    right = (cos_az, sin_az, 0.0)
    up = (-sin_az * sin_el, cos_az * sin_el, cos_el)
    back = (sin_az * cos_el, -cos_az * cos_el, sin_el)
    return right, up, back


def smoothstep01(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return t * t * (3.0 - 2.0 * t)


def evaluate_camera_position(
    frame: int,
    segments: list[CameraSegment],
    *,
    azimuth_deg: float = 0.0,
    elevation_deg: float = 0.0,
) -> tuple[float, float, float]:
    """Evaluate camera XYZ at a given 1-based frame across a list of `CameraSegment`s."""
    if azimuth_deg == 0.0 and elevation_deg == 0.0:
        if not segments:
            return (0.0, -4.5, 0.9)
        for seg in segments:
            if seg.f0 <= frame <= seg.f1:
                u = (frame - seg.f0) / max(1, seg.f1 - seg.f0)
                s = smoothstep01(u)
                x = seg.pos0[0] + (seg.pos1[0] - seg.pos0[0]) * s
                z = seg.pos0[2] + (seg.pos1[2] - seg.pos0[2]) * s
                if seg.use_log_depth:
                    d0 = max(0.02, seg.y_pivot - seg.pos0[1])
                    d1 = max(0.02, seg.y_pivot - seg.pos1[1])
                    d = math.exp(math.log(d0) + (math.log(d1) - math.log(d0)) * s)
                    y = seg.y_pivot - d
                else:
                    y = seg.pos0[1] + (seg.pos1[1] - seg.pos0[1]) * s
                return (x, y, z)
        return segments[-1].pos1 if frame > segments[-1].f1 else segments[0].pos0

    _, _, (vx, vy, vz) = _view_basis(azimuth_deg, elevation_deg)
    if not segments:
        target = (0.0, 0.0, 0.9)
        dist = 4.5
        return (target[0] + dist * vx, target[1] + dist * vy, target[2] + dist * vz)

    if frame < segments[0].f0:
        seg, s = segments[0], 0.0
    elif frame > segments[-1].f1:
        seg, s = segments[-1], 1.0
    else:
        seg = segments[-1]
        s = 1.0
        for cand in segments:
            if cand.f0 <= frame <= cand.f1:
                seg = cand
                u = (frame - cand.f0) / max(1, cand.f1 - cand.f0)
                s = smoothstep01(u)
                break

    x = seg.pos0[0] + (seg.pos1[0] - seg.pos0[0]) * s
    z = seg.pos0[2] + (seg.pos1[2] - seg.pos0[2]) * s
    p0 = seg.y_pivot if seg.y_pivot0 is None else seg.y_pivot0
    p1 = seg.y_pivot
    py = p0 + (p1 - p0) * s
    d0 = max(0.02, p0 - seg.pos0[1])
    d1 = max(0.02, p1 - seg.pos1[1])
    if seg.use_log_depth:
        d = math.exp(math.log(d0) + (math.log(d1) - math.log(d0)) * s)
    else:
        d = d0 + (d1 - d0) * s
    return (x + d * vx, py + d * vy, z + d * vz)


def setup_netter_world(
    color: tuple[float, float, float] = (0.82, 0.80, 0.76),
    strength: float = 0.72,
) -> Any:
    """Configure soft warm-neutral world environment for Netter-style shading."""
    import bpy

    scene = bpy.context.scene
    world = scene.world or bpy.data.worlds.new("World")
    scene.world = world
    world.use_nodes = True
    nodes = world.node_tree.nodes
    links = world.node_tree.links
    for n in list(nodes):
        nodes.remove(n)
    out = nodes.new("ShaderNodeOutputWorld")
    bg = nodes.new("ShaderNodeBackground")
    bg.inputs["Color"].default_value = (*color, 1.0)
    bg.inputs["Strength"].default_value = strength
    links.new(bg.outputs["Background"], out.inputs["Surface"])
    return world


def aim_at(obj: Any, target: tuple[float, float, float] | Any) -> None:
    """Point a light or helper object toward `target` (-Z forward, Y up)."""
    from mathutils import Vector

    tgt = target if isinstance(target, Vector) else Vector(target)
    direction = (tgt - obj.location).normalized()
    obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()


def setup_netter_lighting(
    col: Any,
    target: tuple[float, float, float] = (0.0, -0.02, 1.15),
    micro_target: tuple[float, float, float] | None = None,
    micro_window: tuple[int, int] | None = None,
    total_frames: int = 780,
) -> dict[str, Any]:
    """Build standard Netter 3-point soft area lighting (top-left key, cool right fill, gentle rim)."""
    import bpy
    from mathutils import Vector

    lights: dict[str, Any] = {}

    # Top-left warm key
    key_d = bpy.data.lights.new("LGT-key", type="AREA")
    key_d.energy = 115.0
    key_d.size = 1.8
    key_d.color = (1.0, 0.97, 0.92)
    key = bpy.data.objects.new("LGT-key", key_d)
    col.objects.link(key)
    key.location = (-1.45, -1.95, 2.15)
    aim_at(key, target)
    lights["key"] = key

    # Soft cool right fill
    fill_d = bpy.data.lights.new("LGT-fill", type="AREA")
    fill_d.energy = 42.0
    fill_d.size = 2.6
    fill_d.color = (0.92, 0.96, 1.0)
    fill = bpy.data.objects.new("LGT-fill", fill_d)
    col.objects.link(fill)
    fill.location = (1.75, -1.55, 1.35)
    aim_at(fill, target)
    lights["fill"] = fill

    # Gentle back rim
    rim_d = bpy.data.lights.new("LGT-rim", type="AREA")
    rim_d.energy = 38.0
    rim_d.size = 2.0
    rim_d.color = (0.98, 0.96, 0.92)
    rim = bpy.data.objects.new("LGT-rim", rim_d)
    col.objects.link(rim)
    rim.location = (0.25, 1.65, 1.80)
    aim_at(rim, target)
    lights["rim"] = rim

    if micro_target is not None and micro_window is not None:
        ms, me = micro_window
        micro_d = bpy.data.lights.new("LGT-micro_key", type="AREA")
        micro_d.energy = 0.0
        micro_d.size = 0.35
        micro_d.color = (1.0, 0.97, 0.92)
        micro_l = bpy.data.objects.new("LGT-micro_key", micro_d)
        col.objects.link(micro_l)
        mt = Vector(micro_target)
        micro_l.location = (mt.x - 0.23, mt.y - 0.335, mt.z + 0.195)
        aim_at(micro_l, mt)
        for fr, en in (
            (1, 0.0),
            (max(1, ms - 2), 0.0),
            (min(total_frames, ms + 8), 1.8),
            (max(1, me - 10), 1.8),
            (min(total_frames, me + 2), 0.0),
            (total_frames, 0.0),
        ):
            micro_d.energy = en
            micro_d.keyframe_insert("energy", frame=fr)
        lights["micro_key"] = micro_l

    return lights


def setup_log_zoom_camera(
    col: Any,
    segments: list[CameraSegment],
    total_frames: int,
    lens: float = 45.0,
    sensor_width: float = 36.0,
    clip_start: float = 0.005,
    clip_end: float = 50.0,
    name: str = "CAM-main",
    pitch_keyframes: Sequence[tuple[int, float]] | None = None,
    azimuth_deg: float = 0.0,
    elevation_deg: float = 0.0,
) -> Any:
    """Create a camera animated with continuous log-zoom segments and optional oblique view."""
    import bpy
    from mathutils import Vector

    cam_d = bpy.data.cameras.new(name)
    cam_d.lens = lens
    cam_d.sensor_width = sensor_width
    cam_d.clip_start = clip_start
    cam_d.clip_end = clip_end
    cam_d.dof.use_dof = False

    cam = bpy.data.objects.new(name, cam_d)
    col.objects.link(cam)
    bpy.context.scene.camera = cam

    az_rad = math.radians(azimuth_deg)
    el_rad = math.radians(elevation_deg)
    base_rx = math.pi / 2.0 - el_rad
    cam.rotation_euler = (base_rx, 0.0, az_rad)

    for fr in range(1, total_frames + 1):
        cam.location = Vector(
            evaluate_camera_position(
                fr,
                segments,
                azimuth_deg=azimuth_deg,
                elevation_deg=elevation_deg,
            )
        )
        cam.keyframe_insert("location", frame=fr)

    set_linear_keyframes(cam)

    if pitch_keyframes is not None:
        for frame, pitch_rad in pitch_keyframes:
            cam.rotation_euler = (base_rx + float(pitch_rad), 0.0, az_rad)
            cam.keyframe_insert("rotation_euler", frame=int(frame))
        ad = getattr(cam, "animation_data", None)
        if ad and ad.action:
            for fc in get_fcurves_compat(ad.action):
                if fc.data_path == "rotation_euler":
                    for kp in fc.keyframe_points:
                        kp.interpolation = "BEZIER"
                        kp.handle_left_type = "AUTO_CLAMPED"
                        kp.handle_right_type = "AUTO_CLAMPED"

    return cam


def configure_camera_dof(
    cam: Any,
    focus_keyframes: list[tuple[int, float]],
    fstop_keyframes: list[tuple[int, float]],
    active_windows: list[tuple[int, int]] | None = None,
    total_frames: int = 780,
) -> None:
    """Enable and animate camera Depth of Field (`focus_distance`, `aperture_fstop`, and optional `use_dof` windows)."""
    cam_d = cam.data
    cam_d.dof.use_dof = True
    for fr, dist in focus_keyframes:
        cam_d.dof.focus_distance = float(dist)
        cam_d.dof.keyframe_insert("focus_distance", frame=int(fr))
    for fr, fstop in fstop_keyframes:
        cam_d.dof.aperture_fstop = float(fstop)
        cam_d.dof.keyframe_insert("aperture_fstop", frame=int(fr))
    if active_windows is not None:
        frames = {1, total_frames}
        for s, e in active_windows:
            if s > 1:
                frames.add(s - 1)
            frames.add(s)
            frames.add(e)
            if e < total_frames:
                frames.add(e + 1)
        for fr in sorted(frames):
            cam_d.dof.use_dof = any(s <= fr <= e for s, e in active_windows)
            cam_d.dof.keyframe_insert("use_dof", frame=fr)
    set_action_interpolation(cam_d, interp="BEZIER", handle_type="AUTO_CLAMPED")


def export_projected_anchors(
    scene: Any,
    cam: Any,
    total_frames: int,
    out_path: Path | str | None,
    world_anchors: dict[str, Any] | None = None,
    local_anchor_groups: list[tuple[Any, dict[str, Any]]] | None = None,
    fps: int = 30,
    res_x: int = 1920,
    res_y: int = 1080,
) -> dict[str, Any]:
    """Project anchors to 2D pixels per frame and write JSON when given an output path."""
    import bpy
    from bpy_extras.object_utils import world_to_camera_view
    from mathutils import Vector

    world_map = {
        k: (v if isinstance(v, Vector) else Vector(v))
        for k, v in (world_anchors or {}).items()
    }
    local_groups = [
        (parent_obj, {k: (v if isinstance(v, Vector) else Vector(v)) for k, v in lmap.items()})
        for parent_obj, lmap in (local_anchor_groups or [])
    ]

    anchors_per_frame: dict[str, dict[str, list[float]]] = {}
    for fr in range(1, total_frames + 1):
        scene.frame_set(fr)
        bpy.context.view_layer.update()
        frame_map: dict[str, list[float]] = {}
        for k, wpos in world_map.items():
            co_ndc = world_to_camera_view(scene, cam, wpos)
            frame_map[k] = [round(co_ndc.x * res_x, 1), round((1.0 - co_ndc.y) * res_y, 1)]
        for parent_obj, lmap in local_groups:
            mat = parent_obj.matrix_world
            for k, lpos in lmap.items():
                wpos = mat @ lpos
                co_ndc = world_to_camera_view(scene, cam, wpos)
                frame_map[k] = [round(co_ndc.x * res_x, 1), round((1.0 - co_ndc.y) * res_y, 1)]
        anchors_per_frame[str(fr)] = frame_map

    payload = {"fps": fps, "width": res_x, "height": res_y, "frames": anchors_per_frame}
    if out_path is not None:
        p = Path(out_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(payload, indent=1), encoding="utf-8")
    return payload


def frame_bbox_camera_pos(
    bmin: Sequence[float] | Any,
    bmax: Sequence[float] | Any,
    *,
    lens: float = 45.0,
    sensor_width: float = 36.0,
    aspect: float = 16.0 / 9.0,
    fill: float = 0.62,
    min_dist: float = 0.14,
    azimuth_deg: float = 0.0,
    elevation_deg: float = 0.0,
) -> tuple[float, float, float]:
    """Compute canonical `(cx, cy - dist, cz)` framing a world bbox from the given view."""
    cx = 0.5 * (float(bmin[0]) + float(bmax[0]))
    cz = 0.5 * (float(bmin[2]) + float(bmax[2]))
    span_x = max(1e-4, float(bmax[0]) - float(bmin[0]))
    span_z = max(1e-4, float(bmax[2]) - float(bmin[2]))

    tan_hx = (sensor_width * 0.5) / max(1e-3, lens)
    tan_hz = ((sensor_width / max(1e-3, aspect)) * 0.5) / max(1e-3, lens)
    safe_fill = max(0.05, min(0.98, fill))

    if azimuth_deg == 0.0 and elevation_deg == 0.0:
        dist_x = (span_x * 0.5) / (safe_fill * tan_hx)
        dist_z = (span_z * 0.5) / (safe_fill * tan_hz)
        dist = max(min_dist, dist_x, dist_z)
        return (cx, float(bmin[1]) - dist, cz)

    cy = 0.5 * (float(bmin[1]) + float(bmax[1]))
    span_y = max(1e-4, float(bmax[1]) - float(bmin[1]))
    hx, hy, hz = span_x * 0.5, span_y * 0.5, span_z * 0.5
    right, up, back = _view_basis(azimuth_deg, elevation_deg)
    half_r = abs(right[0]) * hx + abs(right[1]) * hy + abs(right[2]) * hz
    half_u = abs(up[0]) * hx + abs(up[1]) * hy + abs(up[2]) * hz
    half_v = abs(back[0]) * hx + abs(back[1]) * hy + abs(back[2]) * hz
    dist_r = half_r / (safe_fill * tan_hx)
    dist_u = half_u / (safe_fill * tan_hz)
    dist = half_v + max(min_dist, dist_r, dist_u)
    return (cx, cy - dist, cz)


def _unpack_tier_target(
    entry: Any,
    default_y_pivot: float,
) -> tuple[tuple[float, float, float], float, bool]:
    if (
        isinstance(entry, (tuple, list))
        and entry
        and (isinstance(entry[0], (tuple, list)) or hasattr(entry[0], "x"))
    ):
        raw_pos = entry[0]
        pos = (float(raw_pos[0]), float(raw_pos[1]), float(raw_pos[2]))
        y_piv = float(entry[1]) if len(entry) >= 2 else default_y_pivot
        use_log = bool(entry[2]) if len(entry) >= 3 else True
        return pos, y_piv, use_log
    pos = (float(entry[0]), float(entry[1]), float(entry[2]))
    return pos, default_y_pivot, True


def build_beat_camera_segments(
    beats: Sequence[Any],
    tier_positions: Mapping[str, Any],
    total_frames: int,
    *,
    default_y_pivot: float = 0.0,
) -> list[CameraSegment]:
    """Convert beat specs and per-tier camera targets into continuous zero-rotation CameraSegments."""
    if not beats:
        raise ValueError("beats must be non-empty")

    segments: list[CameraSegment] = []
    for i in range(len(beats) - 1):
        b0, b1 = beats[i], beats[i + 1]
        pos0, piv0, log0 = _unpack_tier_target(tier_positions[b0.tier], default_y_pivot)
        pos1, piv1, log1 = _unpack_tier_target(tier_positions[b1.tier], default_y_pivot)
        f0, f1 = int(b0.frame), int(b1.frame)
        span = f1 - f0
        if pos0 == pos1 or span <= 1:
            segments.append(CameraSegment(f0, f1, pos0, pos1, piv1, False, piv0))
        elif span >= 12:
            hold_end = f0 + int(span * 0.35)
            segments.append(CameraSegment(f0, hold_end, pos0, pos0, piv0, False, piv0))
            segments.append(CameraSegment(hold_end, f1, pos0, pos1, piv1, log0 or log1, piv0))
        else:
            segments.append(CameraSegment(f0, f1, pos0, pos1, piv1, log0 or log1, piv0))

    b_last = beats[-1]
    pos_last, piv_last, _ = _unpack_tier_target(tier_positions[b_last.tier], default_y_pivot)
    f_last = int(b_last.frame)
    end_frame = max(f_last, int(total_frames))
    segments.append(CameraSegment(f_last, end_frame, pos_last, pos_last, piv_last, False, piv_last))
    return segments


def resolve_scene_anchors(
    anchor_keys: Sequence[str],
    *,
    world_map: Mapping[str, Any],
    local_anchor_groups: Sequence[tuple[Any, Mapping[str, Any]]] | None = None,
) -> tuple[dict[str, Any], list[tuple[Any, dict[str, Any]]]]:
    """Filter world and local anchor maps to only the requested `anchor_keys`."""
    wanted = set(anchor_keys)
    filtered_world = {k: v for k, v in world_map.items() if k in wanted}
    filtered_local: list[tuple[Any, dict[str, Any]]] = []
    for parent_obj, lmap in local_anchor_groups or ():
        sub = {k: v for k, v in lmap.items() if k in wanted}
        if sub:
            filtered_local.append((parent_obj, sub))
    return filtered_world, filtered_local


__all__ = [
    "CameraSegment",
    "aim_at",
    "build_beat_camera_segments",
    "configure_camera_dof",
    "evaluate_camera_position",
    "export_projected_anchors",
    "frame_bbox_camera_pos",
    "resolve_scene_anchors",
    "setup_log_zoom_camera",
    "setup_netter_lighting",
    "setup_netter_world",
    "smoothstep01",
]
