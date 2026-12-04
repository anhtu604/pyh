"""Zero-rotation continuous log-zoom camera, Netter studio lighting, and 2D anchor projection."""
from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import set_action_interpolation, set_linear_keyframes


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


def smoothstep01(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return t * t * (3.0 - 2.0 * t)


def evaluate_camera_position(frame: int, segments: list[CameraSegment]) -> tuple[float, float, float]:
    """Evaluate camera XYZ at a given 1-based frame across a list of `CameraSegment`s."""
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
) -> Any:
    """Create a strictly frontal (zero-rotation) camera animated with continuous log-zoom segments."""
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

    # Zero camera rotation: strictly frontal looking along +Y
    cam.rotation_euler = (math.pi / 2.0, 0.0, 0.0)

    for fr in range(1, total_frames + 1):
        cam.location = Vector(evaluate_camera_position(fr, segments))
        cam.keyframe_insert("location", frame=fr)

    set_linear_keyframes(cam)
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


__all__ = [
    "CameraSegment",
    "aim_at",
    "configure_camera_dof",
    "evaluate_camera_position",
    "export_projected_anchors",
    "setup_log_zoom_camera",
    "setup_netter_lighting",
    "setup_netter_world",
    "smoothstep01",
]
