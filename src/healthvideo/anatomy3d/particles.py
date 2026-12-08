"""Vessel centerline extraction (Dijkstra + slice centroids), particle flow, and BVHTree lumen validation."""
from __future__ import annotations

import heapq
from collections import deque
from collections.abc import Sequence
from typing import Any

from . import set_linear_keyframes


def extract_segment_centerline(
    mesh_obj: Any,
    start_hint: tuple[float, float, float] | Any,
    end_hint: tuple[float, float, float] | Any,
    n_samples: int = 16,
    ring_radius: float = 0.011,
    slice_half_thickness: float = 0.0045,
    smooth_iters: int = 2,
) -> list[Any]:
    """Extract an internal vessel centerline via Dijkstra shortest mesh-edge path + lumen ring centroids."""
    from mathutils import Vector

    sh = start_hint if isinstance(start_hint, Vector) else Vector(start_hint)
    eh = end_hint if isinstance(end_hint, Vector) else Vector(end_hint)

    mw = mesh_obj.matrix_world
    verts = [(mw @ v.co) for v in mesh_obj.data.vertices]
    return centerline_from_vertices(
        verts, [tuple(edge.vertices) for edge in mesh_obj.data.edges], sh, eh, Vector(),
        n_samples=n_samples, ring_radius=ring_radius,
        slice_half_thickness=slice_half_thickness, smooth_iters=smooth_iters,
    )


def centerline_from_vertices(
    verts: list[Any],
    edges: list[tuple[int, int]],
    sh: Any,
    eh: Any,
    zero: Any,
    *,
    n_samples: int = 16,
    ring_radius: float = 0.011,
    slice_half_thickness: float = 0.0045,
    smooth_iters: int = 2,
) -> list[Any]:
    """Sample and smooth ring centroids from world-space vectors and undirected mesh edges."""
    if n_samples < 2:
        raise ValueError("A centerline needs at least two samples")
    n_v = len(verts)
    if n_v < 2:
        return [sh.copy(), eh.copy()]

    adj: list[list[tuple[int, float]]] = [[] for _ in range(n_v)]
    for a, b in edges:
        d = (verts[a] - verts[b]).length
        adj[a].append((b, d))
        adj[b].append((a, d))

    start_idx = min(range(n_v), key=lambda i: (verts[i] - sh).length)
    end_idx = min(range(n_v), key=lambda i: (verts[i] - eh).length)

    dist = [1e9] * n_v
    prev = [-1] * n_v
    dist[start_idx] = 0.0
    pq = [(0.0, start_idx)]
    while pq:
        cd, u = heapq.heappop(pq)
        if u == end_idx:
            break
        if cd > dist[u]:
            continue
        for v, w in adj[u]:
            nd = cd + w
            if nd < dist[v]:
                dist[v] = nd
                prev[v] = u
                heapq.heappush(pq, (nd, v))

    path_idx: list[int] = []
    cur = end_idx
    while cur != -1:
        path_idx.append(cur)
        cur = prev[cur]
    path_idx.reverse()
    if len(path_idx) < 2:
        return [sh.copy(), eh.copy()]

    surf_pts = [verts[i] for i in path_idx]
    cum = [0.0]
    for i in range(1, len(surf_pts)):
        cum.append(cum[-1] + (surf_pts[i] - surf_pts[i - 1]).length)
    total_len = max(cum[-1], 1e-6)

    resampled: list[Any] = []
    for k in range(n_samples):
        target_s = (k / max(1, n_samples - 1)) * total_len
        idx = 0
        while idx < len(cum) - 2 and cum[idx + 1] < target_s:
            idx += 1
        seg_len = max(cum[idx + 1] - cum[idx], 1e-6)
        t = (target_s - cum[idx]) / seg_len
        resampled.append(surf_pts[idx].lerp(surf_pts[idx + 1], t))

    centers: list[Any] = []
    for i, sp in enumerate(resampled):
        p_prev = resampled[max(0, i - 1)]
        p_next = resampled[min(len(resampled) - 1, i + 1)]
        tangent = p_next - p_prev
        if tangent.length < 1e-6:
            centers.append(sp.copy())
            continue
        tangent.normalize()
        slice_pts = [
            v
            for v in verts
            if (v - sp).length <= ring_radius and abs((v - sp).dot(tangent)) <= slice_half_thickness
        ]
        if len(slice_pts) >= 4:
            centers.append(sum(slice_pts, zero) / len(slice_pts))
        else:
            centers.append(sp.copy())

    for _ in range(smooth_iters):
        smoothed = [centers[0]]
        for i in range(1, len(centers) - 1):
            smoothed.append(centers[i] * 0.5 + (centers[i - 1] + centers[i + 1]) * 0.25)
        smoothed.append(centers[-1])
        centers = smoothed

    return centers


def build_curve_from_points(
    name: str,
    pts: list[Any],
    col: Any,
    resolution_u: int = 24,
) -> Any:
    """Create a 3D NURBS path curve from centerline points."""
    import bpy
    from mathutils import Vector

    cdata = bpy.data.curves.new(name, type="CURVE")
    cdata.dimensions = "3D"
    cdata.resolution_u = resolution_u
    cdata.use_path = True
    spline = cdata.splines.new("NURBS")
    spline.points.add(len(pts) - 1)
    for i, p in enumerate(pts):
        v = p if isinstance(p, Vector) else Vector(p)
        spline.points[i].co = (v.x, v.y, v.z, 1.0)
    spline.use_endpoint_u = True
    spline.order_u = min(4, len(pts))
    cobj = bpy.data.objects.new(name, cdata)
    col.objects.link(cobj)
    return cobj


def _point_inside_bvh(bvh: Any, pt: Any) -> bool:
    """Check whether `pt` is inside a closed or tubular mesh using nearest-surface normal test + ray parity."""
    from mathutils import Vector

    loc, normal, _idx, dist = bvh.find_nearest(pt)
    if loc is None or normal is None:
        return False
    if dist < 1e-5:
        return True
    # For outward-facing mesh normals, a point inside has (pt - loc) pointing opposite to normal
    to_pt = pt - loc
    if to_pt.dot(normal) <= 0.0:
        return True
    # Ray parity fallback along +X for thin/curved vessels
    hits = 0
    origin = pt + Vector((1e-5, 0.0, 0.0))
    direction = Vector((1.0, 0.0, 0.0))
    for _ in range(16):
        h_loc, _h_n, _h_idx, _h_d = bvh.ray_cast(origin, direction)
        if h_loc is None:
            break
        hits += 1
        origin = h_loc + direction * 1e-4
    return (hits % 2) == 1


def validate_and_clamp_lumen(
    curve_name: str,
    pts: list[Any],
    vessel_objs: list[Any],
    organ_objs: list[Any] | None = None,
    max_dist_m: float = 0.020,
    clamp_outside: bool = True,
    inward_margin_m: float = 0.0012,
    raise_on_exceed: bool = True,
) -> dict[str, Any]:
    """Mandatory BVHTree lumen containment validator and optional clamper.

    Checks every point against vessel & organ BVHTrees, optionally nudges outside
    points inward along the nearest vessel normal, and returns exact inside/outside counts.
    """
    import bmesh
    import bpy
    from mathutils import Vector
    from mathutils.bvhtree import BVHTree

    deps = bpy.context.evaluated_depsgraph_get()
    all_objs = list(vessel_objs) + list(organ_objs or [])
    bvhs = []
    for o in all_objs:
        if getattr(o, "type", None) != "MESH" or o.data is None or not o.data.polygons:
            continue
        bm = bmesh.new()
        bm.from_object(o, deps)
        bm.transform(o.matrix_world)
        bm.normal_update()
        bvhs.append(BVHTree.FromBMesh(bm))
        bm.free()
    if not bvhs:
        raise ValueError(f"No vessel or organ meshes provided for lumen validation of {curve_name!r}")

    out_pts: list[Any] = []
    inside_count = 0
    outside_count = 0
    clamped_count = 0
    max_d = 0.0

    for raw_p in pts:
        p = raw_p.copy() if isinstance(raw_p, Vector) else Vector(raw_p)
        is_in = any(_point_inside_bvh(b, p) for b in bvhs)

        best_loc = None
        best_norm = None
        best_dist = 999.0
        for b in bvhs:
            loc, norm, _idx, d = b.find_nearest(p)
            if d is not None and d < best_dist:
                best_dist = d
                best_loc = loc
                best_norm = norm

        if not is_in and clamp_outside and best_loc is not None and best_norm is not None:
            # Clamp inward along the opposite of the outward surface normal (with thin-vessel fallbacks)
            unit_norm = best_norm.normalized()
            candidates = [
                best_loc - unit_norm * inward_margin_m,
                *(best_loc - unit_norm * m for m in (inward_margin_m * 0.5, 0.0003, 0.0001)),
                best_loc.copy(),
            ]
            for clamped in candidates:
                if any(_point_inside_bvh(b, clamped) for b in bvhs):
                    p = clamped
                    is_in = True
                    clamped_count += 1
                    best_dist = min(
                        (b.find_nearest(p)[3] for b in bvhs if b.find_nearest(p)[3] is not None),
                        default=best_dist,
                    )
                    break

        if is_in:
            inside_count += 1
        else:
            outside_count += 1
        max_d = max(max_d, best_dist)
        out_pts.append(p)

    report = {
        "curve_name": curve_name,
        "total_points": len(out_pts),
        "inside_count": inside_count,
        "outside_count": outside_count,
        "clamped_count": clamped_count,
        "max_dist_mm": round(max_d * 1000.0, 2),
        "points": out_pts,
    }
    print(
        f"BVHTree lumen check '{curve_name}': inside={inside_count}/{len(out_pts)}, "
        f"outside={outside_count}, clamped={clamped_count}, max_dist={report['max_dist_mm']:.2f} mm"
    )
    if raise_on_exceed and max_d > max_dist_m:
        raise RuntimeError(
            f"Curve '{curve_name}' wandered {max_d * 1000.0:.1f} mm away from vessels/organs "
            f"(limit {max_dist_m * 1000.0:.1f} mm)!"
        )
    return report


def make_bead_mesh(name: str, mat: Any, subdivisions: int = 2) -> Any:
    """Create a smooth shared icosphere mesh data-block for metabolic particles."""
    import bmesh
    import bpy

    bm = bmesh.new()
    bmesh.ops.create_icosphere(bm, subdivisions=subdivisions, radius=1.0)
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    for p in me.polygons:
        p.use_smooth = True
    me.materials.append(mat)
    return me


def offset_centerline_points(
    pts: Sequence[Any],
    offset_radius_m: float,
    angle_rad: float = 0.0,
) -> list[Any]:
    """Offset 3D centerline points laterally perpendicular to local curve tangent.

    Works on Blender `Vector` objects as well as plain 3-tuples/lists.
    """
    import math

    if not pts or abs(offset_radius_m) < 1e-9:
        return [p.copy() if hasattr(p, "copy") else tuple(p) for p in pts]

    is_vec = hasattr(pts[0], "x")
    raw = [(float(p.x), float(p.y), float(p.z)) if is_vec else (float(p[0]), float(p[1]), float(p[2])) for p in pts]
    n = len(raw)
    ca, sa = math.cos(angle_rad), math.sin(angle_rad)
    shifted: list[tuple[float, float, float]] = []

    for i in range(n):
        p_prev = raw[max(0, i - 1)]
        p_next = raw[min(n - 1, i + 1)]
        tx, ty, tz = p_next[0] - p_prev[0], p_next[1] - p_prev[1], p_next[2] - p_prev[2]
        tlen = math.sqrt(tx * tx + ty * ty + tz * tz)
        if tlen < 1e-8:
            shifted.append(raw[i])
            continue
        tx, ty, tz = tx / tlen, ty / tlen, tz / tlen
        rx, ry, rz = (1.0, 0.0, 0.0) if abs(tz) > 0.9 else (0.0, 0.0, 1.0)
        ux = ry * tz - rz * ty
        uy = rz * tx - rx * tz
        uz = rx * ty - ry * tx
        ulen = math.sqrt(ux * ux + uy * uy + uz * uz)
        if ulen < 1e-8:
            shifted.append(raw[i])
            continue
        ux, uy, uz = ux / ulen, uy / ulen, uz / ulen
        vx = ty * uz - tz * uy
        vy = tz * ux - tx * uz
        vz = tx * uy - ty * ux
        ox = offset_radius_m * (ca * ux + sa * vx)
        oy = offset_radius_m * (ca * uy + sa * vy)
        oz = offset_radius_m * (ca * uz + sa * vz)
        shifted.append((raw[i][0] + ox, raw[i][1] + oy, raw[i][2] + oz))

    if is_vec:
        vec_cls = type(pts[0])
        return [vec_cls(p) for p in shifted]
    return shifted


def create_particle_stream(
    stream_name: str,
    curve_obj: Any,
    mesh_data: Any,
    col: Any,
    total_frames: int,
    n_beads: int,
    bead_radius: float,
    active_windows: list[tuple[int, int, float]],
    travel_frames: int = 84,
    hide_windows: list[tuple[int, int]] | None = None,
    fade_frames: float = 14.0,
    fade_out_at_end: bool = True,
    phase_offset: float = 0.0,
) -> list[Any]:
    """Spawn `n_beads` particles flowing along `curve_obj` with smooth fade-in/out and cycling."""
    import bpy

    beads: list[Any] = []
    h_wins = hide_windows or []
    for i in range(n_beads):
        b = bpy.data.objects.new(f"PTL-{stream_name}_{i:02d}", mesh_data)
        col.objects.link(b)
        con = b.constraints.new("FOLLOW_PATH")
        con.target = curve_obj
        con.use_fixed_location = True

        phase = (i / max(1, n_beads) + phase_offset) % 1.0
        start_cycle = -int(phase * travel_frames)
        f = start_cycle
        while f <= total_frames + travel_frames:
            f0 = f
            f1 = f + travel_frames - 1
            if f1 >= 1 and f0 <= total_frames:
                con.offset_factor = 0.0
                con.keyframe_insert("offset_factor", frame=max(1, f0))
                if f0 < 1:
                    con.offset_factor = (1 - f0) / travel_frames
                    con.keyframe_insert("offset_factor", frame=1)
                con.offset_factor = 1.0 if f1 <= total_frames else (total_frames - f0) / travel_frames
                con.keyframe_insert("offset_factor", frame=min(total_frames, f1))
            f += travel_frames

        set_linear_keyframes(b)

        step = 1 if (total_frames <= 90 and not fade_out_at_end) else 2
        fade_denom = max(1.0, fade_frames)
        for fr in range(1, total_frames + 1, step):
            if any(hs <= fr <= he for hs, he in h_wins):
                r = 0.0
            else:
                win_fac = 0.0
                for ws, we, mult in active_windows:
                    if ws <= fr <= we:
                        fade_in = min(1.0, (fr - ws) / fade_denom)
                        fade_out = 1.0 if not fade_out_at_end else min(1.0, (we - fr) / fade_denom)
                        win_fac = max(win_fac, mult * min(fade_in, fade_out))
                t_cyc = ((fr - start_cycle) % travel_frames) / travel_frames
                edge_fac = min(1.0, t_cyc / 0.12) * min(1.0, (1.0 - t_cyc) / 0.12)
                r = bead_radius * win_fac * edge_fac
            b.scale = (r, r, r)
            b.keyframe_insert("scale", frame=fr)

        beads.append(b)
    return beads


def extract_vessel_centerline_auto(
    mesh_objs: Sequence[Any],
    *,
    n_samples: int = 18,
    ring_radius: float = 0.010,
    slice_half_thickness: float = 0.004,
    flow_direction: str = "auto",
) -> list[Any]:
    """Extract an internal centerline across one or more vessel meshes with automatic endpoints."""
    from mathutils import Vector, kdtree

    all_verts: list[Any] = []
    all_edges: list[tuple[int, int]] = []
    for obj in mesh_objs:
        if obj.type != "MESH" or obj.data is None or not obj.data.vertices:
            continue
        offset = len(all_verts)
        mw = obj.matrix_world
        all_verts.extend((mw @ v.co) for v in obj.data.vertices)
        all_edges.extend((offset + e.vertices[0], offset + e.vertices[1]) for e in obj.data.edges)

    n_v = len(all_verts)
    if n_v < 2:
        raise ValueError("extract_vessel_centerline_auto requires at least 2 mesh vertices")

    # Bridge disconnected mesh islands so Dijkstra traverses multi-segment vessel trees
    adj: list[list[int]] = [[] for _ in range(n_v)]
    for a, b in all_edges:
        adj[a].append(b)
        adj[b].append(a)
    comp_id = [-1] * n_v
    components: list[list[int]] = []
    for i in range(n_v):
        if comp_id[i] != -1:
            continue
        cid = len(components)
        comp: list[int] = []
        q: deque[int] = deque([i])
        comp_id[i] = cid
        while q:
            u = q.popleft()
            comp.append(u)
            for nxt in adj[u]:
                if comp_id[nxt] == -1:
                    comp_id[nxt] = cid
                    q.append(nxt)
        components.append(comp)

    if len(components) > 1:
        components.sort(key=len, reverse=True)
        main_indices = list(components[0])
        for comp in components[1:]:
            kd = kdtree.KDTree(len(main_indices))
            for k_idx, v_idx in enumerate(main_indices):
                kd.insert(all_verts[v_idx], v_idx)
            kd.balance()
            step = max(1, len(comp) // 200)
            best_pair: tuple[float, int, int] | None = None
            for u in comp[::step]:
                _co, v_idx, d = kd.find(all_verts[u])
                if best_pair is None or d < best_pair[0]:
                    best_pair = (d, u, v_idx)
            if best_pair is not None:
                all_edges.append((best_pair[1], best_pair[2]))
            main_indices.extend(comp)

    if flow_direction == "up":
        sh = min(all_verts, key=lambda v: v.z)
        eh = max(all_verts, key=lambda v: v.z)
    elif flow_direction == "down":
        sh = max(all_verts, key=lambda v: v.z)
        eh = min(all_verts, key=lambda v: v.z)
    elif flow_direction == "inward":
        sh = max(all_verts, key=lambda v: abs(v.x))
        eh = min(all_verts, key=lambda v: abs(v.x))
    elif flow_direction == "outward":
        sh = min(all_verts, key=lambda v: abs(v.x))
        eh = max(all_verts, key=lambda v: abs(v.x))
    elif flow_direction == "auto":
        xs = [v.x for v in all_verts]
        zs = [v.z for v in all_verts]
        if (max(zs) - min(zs)) >= (max(xs) - min(xs)):
            sh = min(all_verts, key=lambda v: v.z)
            eh = max(all_verts, key=lambda v: v.z)
        else:
            sh = max(all_verts, key=lambda v: abs(v.x))
            eh = min(all_verts, key=lambda v: abs(v.x))
    else:
        raise ValueError(f"Unknown flow_direction: {flow_direction!r}")

    return centerline_from_vertices(
        all_verts,
        all_edges,
        sh,
        eh,
        Vector(),
        n_samples=n_samples,
        ring_radius=ring_radius,
        slice_half_thickness=slice_half_thickness,
    )


def build_bvh_summary(bvh_reports: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate per-curve `validate_and_clamp_lumen` reports into a JSON-serializable summary."""
    cleaned = [{k: v for k, v in rep.items() if k != "points"} for rep in bvh_reports]
    total_pts = sum(int(r.get("total_points", 0)) for r in cleaned)
    total_outside = sum(int(r.get("outside_count", 0)) for r in cleaned)
    total_clamped = sum(int(r.get("clamped_count", 0)) for r in cleaned)
    return {
        "total_curves": len(cleaned),
        "total_points": total_pts,
        "total_inside": total_pts - total_outside,
        "total_outside": total_outside,
        "total_clamped": total_clamped,
        "all_zero_outside": total_outside == 0,
        "curves": cleaned,
    }


__all__ = [
    "build_bvh_summary",
    "build_curve_from_points",
    "centerline_from_vertices",
    "create_particle_stream",
    "extract_segment_centerline",
    "extract_vessel_centerline_auto",
    "make_bead_mesh",
    "offset_centerline_points",
    "validate_and_clamp_lumen",
]
