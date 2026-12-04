"""Anatomical rendering helpers for Blender 5.3, with pure Python color conversion."""
from __future__ import annotations

from typing import Any


# ---------------------------------------------------------------------------
# Color utilities (pure Python, no bpy required)
# ---------------------------------------------------------------------------
def srgb_to_linear(c: float) -> float:
    """Convert a single sRGB channel [0..1] to linear RGB."""
    if c <= 0.04045:
        return c / 12.92
    return ((c + 0.055) / 1.055) ** 2.4


def hex_to_linear_rgb(hex_code: str) -> tuple[float, float, float]:
    """Convert '#RRGGBB' sRGB hex string to Blender linear RGB tuple."""
    h = hex_code.lstrip("#")
    if len(h) != 6:
        raise ValueError(f"Expected 6-char hex color, got {hex_code!r}")
    r = srgb_to_linear(int(h[0:2], 16) / 255.0)
    g = srgb_to_linear(int(h[2:4], 16) / 255.0)
    b = srgb_to_linear(int(h[4:6], 16) / 255.0)
    return (r, g, b)


def hex_to_srgb_255(hex_code: str) -> tuple[int, int, int]:
    """Convert '#RRGGBB' hex string to an 8-bit sRGB tuple."""
    h = hex_code.lstrip("#")
    if len(h) != 6:
        raise ValueError(f"Expected 6-char hex color, got {hex_code!r}")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


# ---------------------------------------------------------------------------
# Blender 5.3 compatibility helpers (gracefully available when bpy is present)
# ---------------------------------------------------------------------------

def set_input(node: Any, name: str, value: Any) -> bool:
    """Blender 5.x Principled BSDF v2 safe socket setter (never indexes inputs by string directly)."""
    for inp in node.inputs:
        if inp.name == name:
            inp.default_value = value
            return True
    return False


def get_fcurves_compat(action: Any) -> list[Any]:
    """Blender 5.3 Layered Actions compatible F-Curve accessor with legacy fallback."""
    if action is None:
        return []
    if hasattr(action, "fcurves") and not hasattr(action, "layers"):
        return list(action.fcurves)
    fcurves: list[Any] = []
    if hasattr(action, "layers"):
        for layer in action.layers:
            for strip in layer.strips:
                if hasattr(strip, "channelbags"):
                    for cb in strip.channelbags:
                        fcurves.extend(cb.fcurves)
    if not fcurves and hasattr(action, "fcurves"):
        fcurves = list(action.fcurves)
    return fcurves


def set_action_interpolation(
    obj_or_data: Any,
    interp: str = "BEZIER",
    handle_type: str | None = None,
) -> None:
    """Set keyframe interpolation on all F-Curves of an object/data-block action."""
    ad = getattr(obj_or_data, "animation_data", None)
    if not ad or not ad.action:
        return
    for fc in get_fcurves_compat(ad.action):
        for kp in fc.keyframe_points:
            kp.interpolation = interp
            if handle_type:
                kp.handle_left_type = handle_type
                kp.handle_right_type = handle_type


def set_linear_keyframes(obj_or_data: Any) -> None:
    """Set LINEAR interpolation on all F-Curves of an object/data-block."""
    set_action_interpolation(obj_or_data, interp="LINEAR")


def keyframe_socket(sock: Any, val: Any, frame: int) -> None:
    """Assign and keyframe a shader node socket value at the given frame."""
    sock.default_value = val
    sock.keyframe_insert("default_value", frame=frame)


def keyframe_hide_window(
    objs: list[Any],
    visible_ranges: list[tuple[int, int]],
    total_frames: int,
) -> None:
    """Keyframe hide_render so objects are rendered only inside visible_ranges (inclusive)."""
    frames = {1, total_frames}
    for s, e in visible_ranges:
        if s > 1:
            frames.add(s - 1)
        frames.add(s)
        frames.add(e)
        if e < total_frames:
            frames.add(e + 1)
    for obj in objs:
        for fr in sorted(frames):
            vis = any(s <= fr <= e for s, e in visible_ranges)
            obj.hide_render = not vis
            obj.keyframe_insert("hide_render", frame=fr)


def enforce_fps(scene: Any | None = None, fps: int = 30) -> None:
    """Enforce exact integer fps after every FBX/OBJ/GLB import (importers often reset to 24)."""
    import bpy

    sc = scene if scene is not None else bpy.context.scene
    sc.render.fps = int(fps)
    sc.render.fps_base = 1.0


def set_eevee_engine(scene: Any | None = None) -> str:
    """Select EEVEE engine safely across Blender 4.x / 5.3 naming."""
    import bpy

    sc = scene if scene is not None else bpy.context.scene
    try:
        sc.render.engine = "BLENDER_EEVEE_NEXT"
        return "BLENDER_EEVEE_NEXT"
    except (TypeError, ValueError):
        sc.render.engine = "BLENDER_EEVEE"
        return "BLENDER_EEVEE"


def configure_eevee_scene(
    total_frames: int,
    fps: int = 30,
    res_x: int = 1920,
    res_y: int = 1080,
    taa_samples: int = 32,
    film_transparent: bool = True,
    scene: Any | None = None,
) -> Any:
    """Configure standard PYH Netter-style Blender 5.3 EEVEE render settings."""
    import bpy

    sc = scene if scene is not None else bpy.context.scene
    set_eevee_engine(sc)
    enforce_fps(sc, fps=fps)
    sc.frame_start = 1
    sc.frame_end = int(total_frames)
    sc.render.resolution_x = int(res_x)
    sc.render.resolution_y = int(res_y)
    sc.render.resolution_percentage = 100
    sc.render.film_transparent = film_transparent
    sc.render.image_settings.file_format = "PNG"
    sc.render.image_settings.color_mode = "RGBA" if film_transparent else "RGB"
    sc.view_settings.view_transform = "AgX"
    try:
        sc.view_settings.look = "AgX - Base Contrast"
    except (TypeError, ValueError):
        sc.view_settings.look = "None"
    sc.view_settings.exposure = 0.0
    sc.view_settings.gamma = 1.0
    if hasattr(sc.eevee, "taa_render_samples"):
        sc.eevee.taa_render_samples = int(taa_samples)
    if hasattr(sc.eevee, "use_fast_gi"):
        sc.eevee.use_fast_gi = True
        if hasattr(sc.eevee, "fast_gi_method"):
            sc.eevee.fast_gi_method = "AMBIENT_OCCLUSION_ONLY"
        if hasattr(sc.eevee, "fast_gi_distance"):
            sc.eevee.fast_gi_distance = 0.08
    return sc


def ensure_collection(name: str, parent: Any | None = None) -> Any:
    """Get or create a Blender collection linked to scene root or parent."""
    import bpy

    col = bpy.data.collections.get(name)
    if col is None:
        col = bpy.data.collections.new(name)
        if parent is None:
            bpy.context.scene.collection.children.link(col)
        else:
            parent.children.link(col)
    return col


def apply_smooth_shading(obj: Any) -> None:
    """Enable smooth shading on all polygons of a mesh object."""
    if obj.type != "MESH" or obj.data is None:
        return
    for p in obj.data.polygons:
        p.use_smooth = True


def join_objects(
    objs: list[Any],
    name: str,
    col: Any,
    merge_dist: float = 0.0,
    remove_sources: bool = True,
) -> Any:
    """Bake world transforms and merge multiple mesh objects into one clean mesh."""
    import bmesh
    import bpy

    bm = bmesh.new()
    for o in objs:
        if o.type != "MESH" or o.data is None:
            continue
        bm_tmp = bmesh.new()
        bm_tmp.from_mesh(o.data)
        bm_tmp.transform(o.matrix_world)
        me_tmp = bpy.data.meshes.new("_tmp_join")
        bm_tmp.to_mesh(me_tmp)
        bm_tmp.free()
        bm.from_mesh(me_tmp)
        bpy.data.meshes.remove(me_tmp)
    if merge_dist > 0.0 and len(bm.verts) > 0:
        bmesh.ops.remove_doubles(bm, verts=bm.verts[:], dist=merge_dist)
    bm.normal_update()
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    out = bpy.data.objects.new(name, me)
    col.objects.link(out)
    apply_smooth_shading(out)
    if remove_sources:
        for o in objs:
            if o.name in bpy.data.objects:
                bpy.data.objects.remove(o, do_unlink=True)
    return out


__all__ = [
    "apply_smooth_shading",
    "configure_eevee_scene",
    "enforce_fps",
    "ensure_collection",
    "get_fcurves_compat",
    "hex_to_linear_rgb",
    "hex_to_srgb_255",
    "join_objects",
    "keyframe_hide_window",
    "keyframe_socket",
    "set_action_interpolation",
    "set_eevee_engine",
    "set_input",
    "set_linear_keyframes",
    "srgb_to_linear",
]
