"""Planar longitudinal / coronal cutaway utilities for single-mesh and multi-part organs.

Designed to cleanly slice:
- Multi-part HuBMAP kidneys (capsule, outer cortex, cortex, renal columns, pyramids, papillae)
  without coplanar z-fighting in EEVEE (via deterministic layer depth bias along the cut normal)
- Skeletal muscle bellies (exposing internal fascicle cross-sections / longitudinal cutaways)
- Optional removable anterior cap objects for animated cutaway reveals
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from . import apply_smooth_shading

# Layer bias order (higher = nudged slightly more forward toward the camera along plane_no
# so nested HuBMAP kidney structures never z-fight on the coronal cut plane).
DEFAULT_LAYER_PRIORITY: dict[str, int] = {
    "capsule": 0,
    "outer_cortex": 1,
    "cortex": 2,
    "renal_column": 3,
    "medulla": 4,
    "renal_pyramid": 5,
    "renal_papilla": 6,
    "renal_pelvis": 7,
    "hilum": 7,
    "muscle_fascicle": 3,
    "muscle_belly": 1,
    "other": 2,
}


@dataclass
class CutawayResult:
    body_obj: Any
    cap_obj: Any | None
    cut_verts_world: list[Any] = field(default_factory=list)
    plane_co: tuple[float, float, float] = (0.0, 0.0, 0.0)
    plane_no: tuple[float, float, float] = (0.0, -1.0, 0.0)


@dataclass
class MultiPartCutawayResult:
    body_objs: list[Any] = field(default_factory=list)
    cap_objs: list[Any] = field(default_factory=list)
    by_bucket: dict[str, list[Any]] = field(default_factory=dict)


def _compute_plane_basis(plane_no: Any) -> tuple[Any, Any]:
    """Return two orthonormal tangent vectors (u_axis, v_axis) spanning the cut plane."""
    from mathutils import Vector

    n = plane_no.normalized()
    up = Vector((0.0, 0.0, 1.0)) if abs(n.z) < 0.9 else Vector((1.0, 0.0, 0.0))
    u = up.cross(n).normalized()
    v = n.cross(u).normalized()
    return u, v


def planar_cutaway_object(
    src_obj: Any,
    plane_co: tuple[float, float, float] | Any,
    plane_no: tuple[float, float, float] | Any,
    col: Any,
    outer_mat: Any | None = None,
    cut_face_mat: Any | None = None,
    cap_mat: Any | None = None,
    keep_cap: bool = True,
    name_prefix: str | None = None,
    uv_project: bool = True,
    normal_offset: float = 0.0,
) -> CutawayResult:
    """Slice a single mesh with a plane (`plane_co`, `plane_no`).

    The side in the direction of `plane_no` (e.g. anterior `-Y`) is removed from `body_obj`
    and optionally preserved in `cap_obj` so it can fade away during animation.
    """
    import bmesh
    import bpy
    from mathutils import Vector

    p_co = plane_co.copy() if isinstance(plane_co, Vector) else Vector(plane_co)
    p_no = (plane_no.copy() if isinstance(plane_no, Vector) else Vector(plane_no)).normalized()
    shifted_co = p_co + p_no * normal_offset
    prefix = name_prefix or src_obj.name

    # 1. Retained half (clear_outer=True removes geometry on +plane_no side)
    bm = bmesh.new()
    bm.from_mesh(src_obj.data)
    bm.transform(src_obj.matrix_world)
    res = bmesh.ops.bisect_plane(
        bm,
        geom=bm.verts[:] + bm.edges[:] + bm.faces[:],
        plane_co=shifted_co,
        plane_no=p_no,
        clear_outer=True,
        clear_inner=False,
    )
    cut_edges = [g for g in res["geom_cut"] if isinstance(g, bmesh.types.BMEdge)]
    cut_verts = [g.co.copy() for g in res["geom_cut"] if isinstance(g, bmesh.types.BMVert)]

    cap_faces: set[Any] = set()
    if cut_edges:
        cap = bmesh.ops.triangle_fill(bm, edges=cut_edges, use_beauty=True)
        cap_faces = {g for g in cap["geom"] if isinstance(g, bmesh.types.BMFace)}

    bm.normal_update()
    for f in cap_faces:
        if f.normal.dot(p_no) < 0.0:
            f.normal_flip()

    if uv_project and cap_faces:
        u_axis, v_axis = _compute_plane_basis(p_no)
        us = [(v - shifted_co).dot(u_axis) for v in cut_verts] if cut_verts else [0.0, 1.0]
        vs = [(v - shifted_co).dot(v_axis) for v in cut_verts] if cut_verts else [0.0, 1.0]
        u_min, u_max = min(us), max(us)
        v_min, v_max = min(vs), max(vs)
        u_span = max(u_max - u_min, 1e-5)
        v_span = max(v_max - v_min, 1e-5)
        uv_layer = bm.loops.layers.uv.verify()
        for f in bm.faces:
            if f in cap_faces:
                f.material_index = 1 if cut_face_mat is not None else 0
                f.smooth = False
                for lp in f.loops:
                    rel = lp.vert.co - shifted_co
                    lp[uv_layer].uv = ((rel.dot(u_axis) - u_min) / u_span, (rel.dot(v_axis) - v_min) / v_span)
            else:
                f.material_index = 0
                f.smooth = True
    else:
        for f in bm.faces:
            if f in cap_faces:
                f.material_index = 1 if cut_face_mat is not None else 0
                f.smooth = False
            else:
                f.material_index = 0
                f.smooth = True

    bm.normal_update()
    me_body = bpy.data.meshes.new(f"{prefix}_cut")
    bm.to_mesh(me_body)
    bm.free()

    body_obj = bpy.data.objects.new(f"{prefix}_cut", me_body)
    col.objects.link(body_obj)
    if outer_mat is not None:
        body_obj.data.materials.append(outer_mat)
    elif len(src_obj.data.materials) > 0:
        body_obj.data.materials.append(src_obj.data.materials[0])
    if cut_face_mat is not None:
        body_obj.data.materials.append(cut_face_mat)

    # 2. Optional removable cap (+plane_no side)
    cap_obj = None
    if keep_cap:
        bm_c = bmesh.new()
        bm_c.from_mesh(src_obj.data)
        bm_c.transform(src_obj.matrix_world)
        res_c = bmesh.ops.bisect_plane(
            bm_c,
            geom=bm_c.verts[:] + bm_c.edges[:] + bm_c.faces[:],
            plane_co=shifted_co,
            plane_no=p_no,
            clear_outer=False,
            clear_inner=True,
        )
        if len(bm_c.faces) > 0:
            cut_edges_c = [g for g in res_c["geom_cut"] if isinstance(g, bmesh.types.BMEdge)]
            if cut_edges_c:
                bmesh.ops.triangle_fill(bm_c, edges=cut_edges_c, use_beauty=True)
            bm_c.normal_update()
            me_cap = bpy.data.meshes.new(f"{prefix}_cap")
            bm_c.to_mesh(me_cap)
            cap_obj = bpy.data.objects.new(f"{prefix}_cap", me_cap)
            col.objects.link(cap_obj)
            apply_smooth_shading(cap_obj)
            chosen_cap_mat = cap_mat or outer_mat or (src_obj.data.materials[0] if len(src_obj.data.materials) > 0 else None)
            if chosen_cap_mat is not None:
                cap_obj.data.materials.append(chosen_cap_mat)
        bm_c.free()

    return CutawayResult(
        body_obj=body_obj,
        cap_obj=cap_obj,
        cut_verts_world=cut_verts,
        plane_co=(p_co.x, p_co.y, p_co.z),
        plane_no=(p_no.x, p_no.y, p_no.z),
    )


def planar_cutaway_multipart(
    parts: list[Any],
    plane_co: tuple[float, float, float] | Any,
    plane_no: tuple[float, float, float] | Any,
    col: Any,
    material_map: dict[str, tuple[Any | None, Any | None]] | None = None,
    cap_mat: Any | None = None,
    keep_caps: bool = True,
    layer_priority: dict[str, int] | None = None,
    z_bias_step: float = 0.00018,
    remove_sources: bool = True,
) -> MultiPartCutawayResult:
    """Slice a multi-part anatomical assembly (e.g. HuBMAP kidney or muscle group) without z-fighting.

    Each part's cut plane is offset by `priority * z_bias_step` along `plane_no` so nested
    internal structures (papillae, pyramids, columns, cortex, capsule) render cleanly in EEVEE.
    """
    import bpy

    prio_map = layer_priority or DEFAULT_LAYER_PRIORITY
    mat_map = material_map or {}
    out = MultiPartCutawayResult()

    for obj in parts:
        if obj.type != "MESH" or obj.data is None or len(obj.data.vertices) == 0:
            continue
        bucket = str(obj.get("hubmap_bucket", obj.get("cutaway_bucket", "other")))
        prio = prio_map.get(bucket, prio_map.get("other", 2))
        offset = prio * z_bias_step

        outer_m, cut_m = mat_map.get(bucket, (None, None))
        if outer_m is None and len(obj.data.materials) > 0:
            outer_m = obj.data.materials[0]
        if cut_m is None:
            cut_m = outer_m

        res = planar_cutaway_object(
            src_obj=obj,
            plane_co=plane_co,
            plane_no=plane_no,
            col=col,
            outer_mat=outer_m,
            cut_face_mat=cut_m,
            cap_mat=cap_mat or outer_m,
            keep_cap=keep_caps,
            name_prefix=obj.name,
            uv_project=True,
            normal_offset=offset,
        )
        out.body_objs.append(res.body_obj)
        out.by_bucket.setdefault(bucket, []).append(res.body_obj)
        if res.cap_obj is not None:
            out.cap_objs.append(res.cap_obj)

        if remove_sources and obj.name in bpy.data.objects:
            bpy.data.objects.remove(obj, do_unlink=True)

    return out


__all__ = [
    "DEFAULT_LAYER_PRIORITY",
    "CutawayResult",
    "MultiPartCutawayResult",
    "planar_cutaway_multipart",
    "planar_cutaway_object",
]
