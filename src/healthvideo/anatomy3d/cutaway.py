"""Planar longitudinal / coronal cutaway utilities for single-mesh and multi-part organs.

Designed to cleanly slice:
- Multi-part HuBMAP kidneys (capsule, outer cortex, cortex, renal columns, pyramids, papillae)
  without coplanar z-fighting in EEVEE (via deterministic layer depth bias along the cut normal)
- Skeletal muscle bellies (exposing internal fascicle cross-sections / longitudinal cutaways)
- Optional removable anterior cap objects for animated cutaway reveals
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from . import apply_smooth_shading
from .assets import mesh_centroid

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
    "hilum": 4,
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


def _close_small_boundary_holes(bm: Any, max_loop_edges: int = 64) -> None:
    """Seal small open boundary loops (e.g. HuBMAP papilla openings) before bisecting."""
    import bmesh

    boundary = [e for e in bm.edges if e.is_boundary]
    if not boundary:
        return
    vert_to_edges: dict[int, list[Any]] = {}
    for e in boundary:
        vert_to_edges.setdefault(e.verts[0].index, []).append(e)
        vert_to_edges.setdefault(e.verts[1].index, []).append(e)
    seen_edges: set[int] = set()
    fill_edges: list[Any] = []
    for e in boundary:
        if e.index in seen_edges:
            continue
        comp: list[Any] = []
        stack = [e]
        seen_edges.add(e.index)
        while stack:
            cur = stack.pop()
            comp.append(cur)
            for v in cur.verts:
                for ne in vert_to_edges.get(v.index, ()):
                    if ne.index not in seen_edges:
                        seen_edges.add(ne.index)
                        stack.append(ne)
        if 3 <= len(comp) <= max_loop_edges:
            fill_edges.extend(comp)
    if fill_edges:
        bmesh.ops.holes_fill(bm, edges=fill_edges, sides=0)
        bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])


def _prune_tiny_face_islands(
    bm: Any,
    min_island_faces: int = 12,
    min_main_faces: int = 24,
) -> None:
    """Remove tiny disconnected debris face islands produced by grazing plane cuts."""
    import bmesh

    faces = list(bm.faces)
    if len(faces) < min_main_faces:
        return
    seen: set[int] = set()
    islands: list[list[Any]] = []
    for f in faces:
        if f.index in seen:
            continue
        comp: list[Any] = []
        stack = [f]
        seen.add(f.index)
        while stack:
            cur = stack.pop()
            comp.append(cur)
            for edge in cur.edges:
                for nf in edge.link_faces:
                    if nf.index not in seen:
                        seen.add(nf.index)
                        stack.append(nf)
        islands.append(comp)
    if len(islands) <= 1 or max(len(c) for c in islands) < min_main_faces:
        return
    to_del = [f for comp in islands if len(comp) < min_island_faces for f in comp]
    if to_del:
        bmesh.ops.delete(bm, geom=to_del, context="FACES")
        loose_verts = [v for v in bm.verts if not v.link_faces]
        if loose_verts:
            bmesh.ops.delete(bm, geom=loose_verts, context="VERTS")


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
    z_range: tuple[float, float] | None = None,
    fill_source_holes: bool = False,
) -> CutawayResult:
    """Slice a single mesh with a plane (`plane_co`, `plane_no`).

    The side in the direction of `plane_no` (e.g. anterior `-Y`) is removed from `body_obj`
    and optionally preserved in `cap_obj` so it can fade away during animation.
    When `z_range=(z_lo, z_hi)` is provided, only the mid-belly band `[z_lo, z_hi]` is sliced
    while the distal (`z <= z_lo`) and proximal (`z >= z_hi`) tendon ends stay completely intact.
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
    if fill_source_holes:
        _close_small_boundary_holes(bm, max_loop_edges=64)

    cap_faces: set[Any] = set()
    cut_verts: list[Any] = []
    if z_range is not None:
        z_lo, z_hi = float(z_range[0]), float(z_range[1])
        if z_hi <= z_lo:
            raise ValueError(f"z_range must satisfy z_hi > z_lo, got {z_range!r}")

        bm_distal = bm.copy()
        bmesh.ops.bisect_plane(
            bm_distal,
            geom=bm_distal.verts[:] + bm_distal.edges[:] + bm_distal.faces[:],
            plane_co=Vector((0.0, 0.0, z_lo)),
            plane_no=Vector((0.0, 0.0, 1.0)),
            clear_outer=True,
            clear_inner=False,
        )
        for f in bm_distal.faces:
            f.material_index = 0
            f.smooth = True

        bm_proximal = bm.copy()
        bmesh.ops.bisect_plane(
            bm_proximal,
            geom=bm_proximal.verts[:] + bm_proximal.edges[:] + bm_proximal.faces[:],
            plane_co=Vector((0.0, 0.0, z_hi)),
            plane_no=Vector((0.0, 0.0, -1.0)),
            clear_outer=True,
            clear_inner=False,
        )
        for f in bm_proximal.faces:
            f.material_index = 0
            f.smooth = True

        bmesh.ops.bisect_plane(
            bm,
            geom=bm.verts[:] + bm.edges[:] + bm.faces[:],
            plane_co=Vector((0.0, 0.0, z_lo)),
            plane_no=Vector((0.0, 0.0, -1.0)),
            clear_outer=True,
            clear_inner=False,
        )
        bmesh.ops.bisect_plane(
            bm,
            geom=bm.verts[:] + bm.edges[:] + bm.faces[:],
            plane_co=Vector((0.0, 0.0, z_hi)),
            plane_no=Vector((0.0, 0.0, 1.0)),
            clear_outer=True,
            clear_inner=False,
        )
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

        for end_bm in (bm_distal, bm_proximal):
            if len(end_bm.faces) > 0:
                me_end = bpy.data.meshes.new("_tmp_cut_end")
                end_bm.to_mesh(me_end)
                bm.from_mesh(me_end)
                bpy.data.meshes.remove(me_end)
            end_bm.free()
        if len(bm.verts) > 0:
            bmesh.ops.remove_doubles(bm, verts=bm.verts[:], dist=1e-5)
        bm.normal_update()
    else:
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

        if cut_edges:
            cap = bmesh.ops.triangle_fill(bm, edges=cut_edges, use_beauty=True)
            cap_faces = {g for g in cap["geom"] if isinstance(g, bmesh.types.BMFace)}

        _prune_tiny_face_islands(bm)
        cap_faces = {f for f in cap_faces if f.is_valid}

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
        if z_range is not None:
            z_lo, z_hi = float(z_range[0]), float(z_range[1])
            bmesh.ops.bisect_plane(
                bm_c,
                geom=bm_c.verts[:] + bm_c.edges[:] + bm_c.faces[:],
                plane_co=Vector((0.0, 0.0, z_lo)),
                plane_no=Vector((0.0, 0.0, -1.0)),
                clear_outer=True,
                clear_inner=False,
            )
            bmesh.ops.bisect_plane(
                bm_c,
                geom=bm_c.verts[:] + bm_c.edges[:] + bm_c.faces[:],
                plane_co=Vector((0.0, 0.0, z_hi)),
                plane_no=Vector((0.0, 0.0, 1.0)),
                clear_outer=True,
                clear_inner=False,
            )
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
    fill_buckets: set[str] | None = None,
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
            fill_source_holes=bool(fill_buckets and bucket in fill_buckets),
        )
        out.body_objs.append(res.body_obj)
        out.by_bucket.setdefault(bucket, []).append(res.body_obj)
        if res.cap_obj is not None:
            out.cap_objs.append(res.cap_obj)

        if remove_sources and obj.name in bpy.data.objects:
            bpy.data.objects.remove(obj, do_unlink=True)

    return out


def fit_coronal_plane_to_pyramids(
    pyramids: Sequence[Any],
    fallback_center: Any,
) -> tuple[Any, Any]:
    """Fit a coronal plane passing through all renal pyramid centers (normal facing anterior -Y)."""
    import numpy as np
    from mathutils import Vector

    if len(pyramids) < 3:
        fb = fallback_center if isinstance(fallback_center, Vector) else Vector(fallback_center)
        return fb, Vector((0.0, -1.0, 0.0))
    pts = np.array([[c.x, c.y, c.z] for c in (mesh_centroid(p) for p in pyramids)], dtype=np.float64)
    mean_pt = pts.mean(axis=0)
    centered = pts - mean_pt
    _, _, vh = np.linalg.svd(centered, full_matrices=False)
    normal = vh[-1]
    if normal[1] > 0.0:
        normal = -normal
    blended = 0.72 * normal + 0.28 * np.array([0.0, -1.0, 0.0])
    blended /= np.linalg.norm(blended)
    plane_co = Vector(mean_pt.tolist()) - Vector(blended.tolist()) * 0.0010
    return plane_co, Vector(blended.tolist())


def build_hubmap_kidney_cutaway(
    buckets: dict[str, list[Any]],
    pelvis_obj: Any | None,
    side: str,
    col_cut: Any,
    mat_outer: Any,
    mat_cap: Any,
    mat_cortex: Any,
    mat_column: Any,
    mat_pyramid: Any,
    mat_papilla: Any,
    mat_hilum: Any,
) -> tuple[list[Any], list[Any], Any]:
    """Apply clean anatomical coronal cutaway to a multi-part HuBMAP HRA v1.3 kidney."""
    import bmesh
    import bpy
    from mathutils import Vector

    pyramids = buckets.get("renal_pyramid", [])
    papillae = buckets.get("renal_papilla", [])
    capsules = buckets.get("capsule", [])
    cap_center = (
        mesh_centroid(capsules[0])
        if capsules
        else Vector((0.06 if side == "L" else -0.06, 0.015, 1.10))
    )

    plane_co, plane_no = fit_coronal_plane_to_pyramids(pyramids, cap_center)

    keep_caps: list[Any] = []
    if capsules:
        src_cap = capsules[0]
        bm_ic = bmesh.new()
        bm_ic.from_mesh(src_cap.data)
        bm_ic.transform(src_cap.matrix_world)
        for v in bm_ic.verts:
            v.co = cap_center + (v.co - cap_center) * 1.012
        bm_ic.normal_update()
        me_ic = bpy.data.meshes.new(f"GEO-hubmap_intact_cap_{side}")
        bm_ic.to_mesh(me_ic)
        bm_ic.free()
        obj_ic = bpy.data.objects.new(f"GEO-hubmap_intact_cap_{side}", me_ic)
        col_cut.objects.link(obj_ic)
        apply_smooth_shading(obj_ic)
        obj_ic.data.materials.append(mat_cap)
        keep_caps.append(obj_ic)

    z_bias_step = 0.00038
    pyr_offset = DEFAULT_LAYER_PRIORITY.get("renal_pyramid", 5) * z_bias_step
    for pyr in pyramids:
        ds = [((pyr.matrix_world @ v.co) - plane_co).dot(plane_no) for v in pyr.data.vertices]
        if not ds:
            continue
        delta = 0.0
        if max(ds) < pyr_offset + 0.0022:
            cd = (mesh_centroid(pyr) - plane_co).dot(plane_no)
            req = (pyr_offset + 0.0022) - max(ds)
            delta = min(req, -cd) if cd < 0.0 else req
        elif min(ds) > pyr_offset - 0.0028:
            # Pyramid lies too far anterior; nudge posteriorly so bisect leaves a clean cross-section.
            req_back = (pyr_offset - 0.0032) - min(ds)
            max_back = (pyr_offset + 0.0020) - max(ds)
            delta = max(req_back, min(0.0, max_back))
        if abs(delta) > 1e-6:
            shift = plane_no * delta
            for v in pyr.data.vertices:
                v.co += shift
            pyr.data.update()

    parts_to_cut: list[Any] = []
    for bname in ("capsule", "outer_cortex", "cortex", "renal_column", "hilum", "renal_pyramid"):
        parts_to_cut.extend(buckets.get(bname, []))

    material_map = {
        "capsule": (mat_outer, mat_outer),
        "outer_cortex": (mat_outer, mat_cortex),
        "cortex": (mat_cortex, mat_cortex),
        "renal_column": (mat_column, mat_column),
        "hilum": (mat_hilum, mat_hilum),
        "renal_pyramid": (mat_pyramid, mat_pyramid),
    }

    res = planar_cutaway_multipart(
        parts=parts_to_cut,
        plane_co=plane_co,
        plane_no=plane_no,
        col=col_cut,
        material_map=material_map,
        cap_mat=mat_cap,
        keep_caps=False,
        z_bias_step=z_bias_step,
        remove_sources=True,
        fill_buckets={"renal_pyramid"},
    )

    body_objs = list(res.body_objs)
    for pap in papillae:
        pap.data.materials.clear()
        pap.data.materials.append(mat_papilla)
        for v in pap.data.vertices:
            v.co += plane_no * 0.0018
        pap.data.update()
        body_objs.append(pap)

    if pelvis_obj is not None:
        pelvis_obj.location.y -= 0.0018

    sx = 1.0 if side == "L" else -1.0
    ctx_pt = Vector((cap_center.x + sx * 0.025, plane_co.y - 0.002, cap_center.z + 0.015))
    return body_objs, keep_caps, ctx_pt


def build_solid_organ_cutaway(
    src_obj: Any,
    col_cut: Any,
    outer_mat: Any,
    cut_face_mat: Any,
    cap_mat: Any,
    *,
    plane_co: tuple[float, float, float] | Any | None = None,
    plane_no: tuple[float, float, float] | Any = (0.0, -1.0, 0.0),
    keep_cap: bool = True,
    name_prefix: str | None = None,
    remove_source: bool = True,
    z_range: tuple[float, float] | None = None,
) -> CutawayResult:
    """Slice a single solid organ or muscle belly along a coronal plane, optionally removing source."""
    import bpy

    if plane_co is None:
        c = mesh_centroid(src_obj)
        p_co: Any = (c.x, c.y - 0.001, c.z)
    else:
        p_co = plane_co

    res = planar_cutaway_object(
        src_obj=src_obj,
        plane_co=p_co,
        plane_no=plane_no,
        col=col_cut,
        outer_mat=outer_mat,
        cut_face_mat=cut_face_mat,
        cap_mat=cap_mat,
        keep_cap=keep_cap,
        name_prefix=name_prefix,
        z_range=z_range,
    )
    if remove_source and src_obj.name in bpy.data.objects:
        bpy.data.objects.remove(src_obj, do_unlink=True)
    return res


__all__ = [
    "DEFAULT_LAYER_PRIORITY",
    "CutawayResult",
    "MultiPartCutawayResult",
    "build_hubmap_kidney_cutaway",
    "build_solid_organ_cutaway",
    "fit_coronal_plane_to_pyramids",
    "planar_cutaway_multipart",
    "planar_cutaway_object",
]
