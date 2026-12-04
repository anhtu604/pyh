"""Reusable 3D histological tissue builders for Protect Your Health (Blender 5.3 EEVEE).

Currently provides:
- `clip_convex_polygon_halfplane`: 2D Sutherland-Hodgman polygon clipping for Voronoi cell packing
- `build_biconcave_rbc_mesh`: Evans-Fung parametric biconcave red blood cell disc mesh
- `build_hepatic_lobule_interior`: Full-bleed, frameless 3D hepatic lobule with Voronoi polygonal
  hepatocytes arranged in 1-2 cell radiating cords around a central vein, real sinusoid channels
  with flowing biconcave RBCs, glycogen depletion cues, and substrate uptake into hepatocytes.
"""
from __future__ import annotations

import math
import random
from typing import Any

from . import (
    apply_smooth_shading,
    set_action_interpolation,
    set_input,
    set_linear_keyframes,
)
from .materials import get_material, make_netter_organ_mat
from .particles import build_curve_from_points, make_bead_mesh


def _smoothstep(edge0: float, edge1: float, x: float) -> float:
    t = max(0.0, min(1.0, (x - edge0) / max(1e-6, edge1 - edge0)))
    return t * t * (3.0 - 2.0 * t)


def clip_convex_polygon_halfplane(
    poly: list[tuple[float, float]],
    nx: float,
    nz: float,
    d_max: float,
) -> list[tuple[float, float]]:
    """Clip a 2D convex polygon against half-plane `nx * x + nz * z <= d_max`."""
    if not poly:
        return []
    out: list[tuple[float, float]] = []
    n = len(poly)
    for i in range(n):
        ax, az = poly[i]
        bx, bz = poly[(i + 1) % n]
        da = nx * ax + nz * az - d_max
        db = nx * bx + nz * bz - d_max
        in_a = da <= 1e-8
        in_b = db <= 1e-8
        if in_a and in_b:
            out.append((bx, bz))
        elif in_a and not in_b:
            t = da / (da - db) if abs(da - db) > 1e-12 else 0.0
            out.append((ax + t * (bx - ax), az + t * (bz - az)))
        elif not in_a and in_b:
            t = da / (da - db) if abs(da - db) > 1e-12 else 0.0
            out.append((ax + t * (bx - ax), az + t * (bz - az)))
            out.append((bx, bz))
    return out


def _poly_area_centroid(poly: list[tuple[float, float]]) -> tuple[float, tuple[float, float]]:
    if len(poly) < 3:
        return 0.0, (0.0, 0.0)
    a2 = 0.0
    cx = 0.0
    cz = 0.0
    n = len(poly)
    for i in range(n):
        x0, z0 = poly[i]
        x1, z1 = poly[(i + 1) % n]
        cross = x0 * z1 - x1 * z0
        a2 += cross
        cx += (x0 + x1) * cross
        cz += (z0 + z1) * cross
    if abs(a2) < 1e-12:
        sx = sum(p[0] for p in poly) / n
        sz = sum(p[1] for p in poly) / n
        return 0.0, (sx, sz)
    area = 0.5 * abs(a2)
    return area, (cx / (3.0 * a2), cz / (3.0 * a2))


def _point_in_convex_poly(pt: tuple[float, float], poly: list[tuple[float, float]], margin: float = 0.0) -> bool:
    """Return True if `pt` lies inside CCW/CW convex polygon with inward `margin`."""
    n = len(poly)
    if n < 3:
        return False
    # Determine orientation sign from first triangle
    x0, z0 = poly[0]
    x1, z1 = poly[1]
    x2, z2 = poly[2]
    orient = (x1 - x0) * (z2 - z0) - (z1 - z0) * (x2 - x0)
    sign = 1.0 if orient >= 0.0 else -1.0
    px, pz = pt
    for i in range(n):
        ax, az = poly[i]
        bx, bz = poly[(i + 1) % n]
        ex, ez = bx - ax, bz - az
        elen = math.hypot(ex, ez)
        if elen < 1e-9:
            continue
        # Signed distance inward
        sd = sign * ((ex * (pz - az) - ez * (px - ax)) / elen)
        if sd < margin:
            return False
    return True


def build_biconcave_rbc_mesh(
    name: str,
    mat: Any,
    radius: float = 0.00145,
    n_radial: int = 8,
    n_ring: int = 18,
) -> Any:
    """Create a smooth Evans-Fung parametric biconcave red blood cell disc mesh.

    The disc lies in the XZ plane with its biconcave dimple facing +/-Y (toward camera).
    """
    import bmesh
    import bpy

    bm = bmesh.new()

    def _evans_y(u: float) -> float:
        u2 = min(1.0, u * u)
        sq = math.sqrt(max(0.0, 1.0 - u2))
        return radius * 0.52 * sq * (0.207 + 2.003 * u2 - 1.123 * u2 * u2)

    # Front pole (y < 0) and back pole (y > 0)
    v_front_pole = bm.verts.new((0.0, -_evans_y(0.0), 0.0))
    v_back_pole = bm.verts.new((0.0, _evans_y(0.0), 0.0))

    front_rings: list[list[Any]] = []
    back_rings: list[list[Any]] = []
    for ir in range(1, n_radial):
        # Concentrate rings near rim for crisp smooth torus silhouette
        u = math.sin((ir / n_radial) * (math.pi * 0.5))
        r_u = radius * u
        y_u = _evans_y(u)
        fr, bk = [], []
        for k in range(n_ring):
            ang = (k / n_ring) * 2.0 * math.pi
            vx = math.cos(ang) * r_u
            vz = math.sin(ang) * r_u
            fr.append(bm.verts.new((vx, -y_u, vz)))
            bk.append(bm.verts.new((vx, y_u, vz)))
        front_rings.append(fr)
        back_rings.append(bk)

    # Equator rim at u = 1.0 (y = 0)
    eq_ring = []
    for k in range(n_ring):
        ang = (k / n_ring) * 2.0 * math.pi
        eq_ring.append(bm.verts.new((math.cos(ang) * radius, 0.0, math.sin(ang) * radius)))

    # Pole caps
    for k in range(n_ring):
        kn = (k + 1) % n_ring
        bm.faces.new((v_front_pole, front_rings[0][kn], front_rings[0][k]))
        bm.faces.new((v_back_pole, back_rings[0][k], back_rings[0][kn]))

    # Intermediate rings
    for ir in range(len(front_rings) - 1):
        for k in range(n_ring):
            kn = (k + 1) % n_ring
            bm.faces.new((front_rings[ir][k], front_rings[ir][kn], front_rings[ir + 1][kn], front_rings[ir + 1][k]))
            bm.faces.new((back_rings[ir][kn], back_rings[ir][k], back_rings[ir + 1][k], back_rings[ir + 1][kn]))

    # Connect to equator
    last_f = front_rings[-1]
    last_b = back_rings[-1]
    for k in range(n_ring):
        kn = (k + 1) % n_ring
        bm.faces.new((last_f[k], last_f[kn], eq_ring[kn], eq_ring[k]))
        bm.faces.new((last_b[kn], last_b[k], eq_ring[k], eq_ring[kn]))

    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    for p in me.polygons:
        p.use_smooth = True
    me.materials.append(mat)
    return me


def _make_histology_mat(
    name: str,
    base_rgb: tuple[float, float, float],
    wash_rgb: tuple[float, float, float],
    roughness: float = 0.56,
    noise_macro: float = 200.0,
    noise_micro: float = 700.0,
    bump_strength: float = 0.09,
    ao_dist: float = 0.004,
    ao_fac: float = 0.45,
    edge_darken: float = 0.72,
    sss: float = 0.03,
    coat: float = 0.06,
    vignette_outer: float = 0.42,
) -> Any:
    """Create opaque solid Netter H&E histology material with radial tissue vignette falloff."""
    mat, _ = make_netter_organ_mat(
        name,
        base_rgb=base_rgb,
        wash_rgb=wash_rgb,
        roughness=roughness,
        noise_macro=noise_macro,
        noise_micro=noise_micro,
        bump_strength=bump_strength,
        ao_dist=ao_dist,
        ao_fac=ao_fac,
        edge_darken=edge_darken,
        sss=sss,
        coat=coat,
        alpha=1.0,
        render_method="DITHERED",
        backface_culling=False,
        transparency_overlap=True,
    )
    if vignette_outer < 0.99:
        nt = mat.node_tree
        ns, ls = nt.nodes, nt.links
        bsdf = ns["Principled BSDF"]
        # Find incoming link to Base Color and insert radial vignette multiply
        bc_sock = bsdf.inputs["Base Color"]
        if bc_sock.links:
            src_sock = bc_sock.links[0].from_socket
            tex = ns.new("ShaderNodeTexCoord")
            sep = ns.new("ShaderNodeSeparateXYZ")
            ls.new(tex.outputs["Object"], sep.inputs["Vector"])

            comb = ns.new("ShaderNodeCombineXYZ")
            ls.new(sep.outputs["X"], comb.inputs["X"])
            ls.new(sep.outputs["Z"], comb.inputs["Z"])

            vlen = ns.new("ShaderNodeVectorMath")
            vlen.operation = "LENGTH"
            ls.new(comb.outputs["Vector"], vlen.inputs[0])

            mrange = ns.new("ShaderNodeMapRange")
            mrange.interpolation_type = "SMOOTHSTEP"
            set_input(mrange, "From Min", 0.020)
            set_input(mrange, "From Max", 0.062)
            set_input(mrange, "To Min", 1.0)
            set_input(mrange, "To Max", vignette_outer)
            ls.new(vlen.outputs["Value"], mrange.inputs["Value"])

            vig_col = ns.new("ShaderNodeMix")
            vig_col.data_type = "RGBA"
            vig_col.blend_type = "MULTIPLY"
            vig_col.inputs["Factor"].default_value = 1.0
            ls.new(src_sock, vig_col.inputs["A"])
            # Grayscale vignette factor into B
            comb_rgb = ns.new("ShaderNodeCombineColor")
            ls.new(mrange.outputs["Result"], comb_rgb.inputs["Red"])
            ls.new(mrange.outputs["Result"], comb_rgb.inputs["Green"])
            ls.new(mrange.outputs["Result"], comb_rgb.inputs["Blue"])
            ls.new(comb_rgb.outputs["Color"], vig_col.inputs["B"])
            ls.new(vig_col.outputs["Result"], bc_sock)
    return mat


def build_hepatic_lobule_interior(
    col_micro: Any,
    p_micro: tuple[float, float, float] | Any = (-0.050, -0.115, 1.185),
    total_frames: int = 780,
    visible_window: tuple[int, int] = (111, 246),
) -> tuple[Any, list[Any], dict[str, Any]]:
    """Build a frameless, full-bleed 3D hepatic lobule interior for camera-inside-tissue zoom.

    Features:
    - No rectangular card, frame, or visible backdrop (#F7F4EC never peeks through).
    - Central vein (`TM trung tâm`) at right-of-center (`x=+0.024, z=0.001`) with recessed lumen.
    - 10 primary radial hepatocyte cords branching to 20 outer cords (1-2 cells thick) packed via
      2D Voronoi half-plane clipping with hairline intercellular clefts, round hematoxylin nuclei,
      and H&E pale pinkish-violet cytoplasm + radial tissue vignette.
    - Real recessed sinusoid channels (~0.6-0.8 cell width) with flowing Evans-Fung biconcave RBCs
      drifting inward toward the central vein.
    - Cytoplasmic glycogen depletion (F145..F174) and substrate uptake (F192..F238) into hepatocytes.
    """
    import bmesh
    import bpy
    from mathutils import Euler, Vector

    center_w = p_micro if isinstance(p_micro, Vector) else Vector(p_micro)
    stage = bpy.data.objects.new("EMP-micro_stage", None)
    col_micro.objects.link(stage)
    stage.location = center_w
    stage.scale = (1.0, 1.0, 1.0)

    micro_objs: list[Any] = []

    def reg(obj: Any, mat: Any | None = None) -> Any:
        col_micro.objects.link(obj)
        obj.parent = stage
        if mat is not None:
            obj.data.materials.append(mat)
        micro_objs.append(obj)
        return obj

    # Solid opaque materials (alpha=1.0, DITHERED=exact Z write, zero stochastic grain)
    # Revealed smoothly as translucent BLENDED liver in front fades out F111..F124.
    mat_floor = _make_histology_mat(
        "MAT-micro_sinusoid_floor",
        base_rgb=(0.24, 0.036, 0.044),
        wash_rgb=(0.14, 0.020, 0.025),
        roughness=0.46,
        noise_macro=140.0,
        noise_micro=420.0,
        bump_strength=0.05,
        ao_dist=0.005,
        ao_fac=0.45,
        edge_darken=0.78,
        sss=0.02,
        coat=0.10,
        vignette_outer=0.35,
    )
    mat_hep = _make_histology_mat(
        "MAT-micro_hepatocyte",
        base_rgb=(0.64, 0.30, 0.36),
        wash_rgb=(0.45, 0.17, 0.23),
        roughness=0.58,
        noise_macro=260.0,
        noise_micro=850.0,
        bump_strength=0.11,
        ao_dist=0.0038,
        ao_fac=0.58,
        edge_darken=0.68,
        sss=0.04,
        coat=0.06,
        vignette_outer=0.40,
    )
    mat_nuc = _make_histology_mat(
        "MAT-micro_nucleus",
        base_rgb=(0.14, 0.042, 0.19),
        wash_rgb=(0.078, 0.020, 0.115),
        roughness=0.46,
        noise_macro=420.0,
        noise_micro=950.0,
        bump_strength=0.07,
        ao_dist=0.002,
        ao_fac=0.35,
        edge_darken=0.66,
        sss=0.02,
        coat=0.12,
        vignette_outer=0.42,
    )
    mat_cv_lumen = _make_histology_mat(
        "MAT-micro_central_vein",
        base_rgb=(0.065, 0.145, 0.34),
        wash_rgb=(0.025, 0.065, 0.17),
        roughness=0.42,
        noise_macro=160.0,
        noise_micro=480.0,
        bump_strength=0.06,
        ao_dist=0.006,
        ao_fac=0.55,
        edge_darken=0.72,
        sss=0.02,
        coat=0.14,
        vignette_outer=0.75,
    )
    mat_cv_rim = _make_histology_mat(
        "MAT-micro_cv_rim",
        base_rgb=(0.33, 0.36, 0.50),
        wash_rgb=(0.22, 0.25, 0.38),
        roughness=0.54,
        noise_macro=240.0,
        noise_micro=640.0,
        bump_strength=0.08,
        ao_dist=0.004,
        ao_fac=0.45,
        edge_darken=0.72,
        sss=0.03,
        coat=0.06,
        vignette_outer=0.60,
    )
    mat_rbc = _make_histology_mat(
        "MAT-micro_rbc",
        base_rgb=(0.50, 0.032, 0.038),
        wash_rgb=(0.28, 0.014, 0.018),
        roughness=0.36,
        noise_macro=320.0,
        noise_micro=700.0,
        bump_strength=0.03,
        ao_dist=0.0015,
        ao_fac=0.40,
        edge_darken=0.64,
        sss=0.02,
        coat=0.14,
        vignette_outer=0.55,
    )

    mat_glycogen, _ = get_material(
        "glucose_new",
        name="MAT-micro_glycogen",
        core_rgb=(0.86, 0.46, 0.045),
        rim_rgb=(0.38, 0.15, 0.008),
        emission=0.12,
        alpha=1.0,
    )
    mat_m_gly, _ = get_material("glycerol", name="MAT-micro_sub_glycerol", emission=0.10, alpha=1.0)
    mat_m_lac, _ = get_material("lactate", name="MAT-micro_sub_lactate", emission=0.10, alpha=1.0)
    mat_m_ami, _ = get_material("amino_acid", name="MAT-micro_sub_amino", emission=0.10, alpha=1.0)
    mat_m_glu, _ = get_material("glucose_new", name="MAT-micro_glucose_new", emission=0.15, alpha=1.0)

    def _dome_y(x: float, z: float) -> float:
        r_scr = math.hypot(x, z)
        return 0.0045 * _smoothstep(0.024, 0.064, r_scr)

    # -----------------------------------------------------------------------
    # 1. Vast deep vascular sinusoid floor (0.24 m x 0.16 m) -> zero backdrop leak
    # -----------------------------------------------------------------------
    bm_floor = bmesh.new()
    nx_f, nz_f = 24, 16
    w_f, h_f = 0.24, 0.16
    grid = []
    for iz in range(nz_f + 1):
        row = []
        zf = (iz / nz_f - 0.5) * h_f
        for ix in range(nx_f + 1):
            xf = (ix / nx_f - 0.5) * w_f
            row.append(bm_floor.verts.new((xf, 0.0046 + _dome_y(xf, zf), zf)))
        grid.append(row)
    for iz in range(nz_f):
        for ix in range(nx_f):
            bm_floor.faces.new((grid[iz][ix], grid[iz][ix + 1], grid[iz + 1][ix + 1], grid[iz + 1][ix]))
    bmesh.ops.recalc_face_normals(bm_floor, faces=bm_floor.faces[:])
    me_floor = bpy.data.meshes.new("GEO-micro_sinusoid_floor")
    bm_floor.to_mesh(me_floor)
    bm_floor.free()
    apply_smooth_shading(reg(bpy.data.objects.new("GEO-micro_sinusoid_floor", me_floor), mat_floor))

    # -----------------------------------------------------------------------
    # 2. Recessed Central Vein (`TM trung tâm`) at right-of-center (0.026, 0.001)
    # -----------------------------------------------------------------------
    cv_x, cv_z = 0.026, 0.001
    cv_rx, cv_rz = 0.0086, 0.0102

    def _cv_radius_at_angle(ang: float) -> tuple[float, float]:
        wobble = 1.0 + 0.045 * math.sin(ang * 3.0 + 0.5) + 0.025 * math.cos(ang * 5.0)
        return cv_rx * wobble, cv_rz * wobble

    # Thin endothelial collar rim around CV opening
    bm_rim = bmesh.new()
    n_cv = 40
    rim_in_f, rim_out_f, rim_in_b, rim_out_b = [], [], [], []
    for i in range(n_cv):
        a = (i / n_cv) * 2.0 * math.pi
        rx_a, rz_a = _cv_radius_at_angle(a)
        ca, sa = math.cos(a), math.sin(a)
        x_in, z_in = cv_x + ca * rx_a, cv_z + sa * rz_a
        x_out, z_out = cv_x + ca * (rx_a + 0.00085), cv_z + sa * (rz_a + 0.00085)
        dy_in = _dome_y(x_in, z_in)
        dy_out = _dome_y(x_out, z_out)
        rim_in_f.append(bm_rim.verts.new((x_in, -0.0002 + dy_in, z_in)))
        rim_out_f.append(bm_rim.verts.new((x_out, 0.0002 + dy_out, z_out)))
        rim_in_b.append(bm_rim.verts.new((x_in, 0.0044 + dy_in, z_in)))
        rim_out_b.append(bm_rim.verts.new((x_out, 0.0044 + dy_out, z_out)))
    for i in range(n_cv):
        j = (i + 1) % n_cv
        bm_rim.faces.new((rim_in_f[i], rim_out_f[i], rim_out_f[j], rim_in_f[j]))
        bm_rim.faces.new((rim_in_b[i], rim_in_f[i], rim_in_f[j], rim_in_b[j]))
        bm_rim.faces.new((rim_out_f[i], rim_out_b[i], rim_out_b[j], rim_out_f[j]))
    bmesh.ops.recalc_face_normals(bm_rim, faces=bm_rim.faces[:])
    me_rim = bpy.data.meshes.new("GEO-micro_cv_rim")
    bm_rim.to_mesh(me_rim)
    bm_rim.free()
    apply_smooth_shading(reg(bpy.data.objects.new("GEO-micro_cv_rim", me_rim), mat_cv_rim))

    # Deep blue venous lumen inside CV (sits in front of sinusoid floor so venous pool reads clearly!)
    bm_cv = bmesh.new()
    v_cv_ctr = bm_cv.verts.new((cv_x, 0.0040 + _dome_y(cv_x, cv_z), cv_z))
    cv_ring = []
    for i in range(n_cv):
        a = (i / n_cv) * 2.0 * math.pi
        rx_a, rz_a = _cv_radius_at_angle(a)
        xi, zi = cv_x + math.cos(a) * (rx_a + 0.0004), cv_z + math.sin(a) * (rz_a + 0.0004)
        cv_ring.append(bm_cv.verts.new((xi, 0.0030 + _dome_y(xi, zi), zi)))
    for i in range(n_cv):
        j = (i + 1) % n_cv
        bm_cv.faces.new((v_cv_ctr, cv_ring[i], cv_ring[j]))
    bmesh.ops.recalc_face_normals(bm_cv, faces=bm_cv.faces[:])
    me_cv = bpy.data.meshes.new("GEO-micro_cv_lumen")
    bm_cv.to_mesh(me_cv)
    bm_cv.free()
    apply_smooth_shading(reg(bpy.data.objects.new("GEO-micro_cv_lumen", me_cv), mat_cv_lumen))

    # -----------------------------------------------------------------------
    # 3. Radiating 1-2 cell thick hepatocyte cords (Voronoi half-plane clipping)
    # -----------------------------------------------------------------------
    rng = random.Random(404)

    # Build radial cord strips in 2 tiers around CV so sinusoids stay consistent ~3.5-4.5 mm wide:
    # Inner tier (r = 0.0128..0.032): 10 cords, bifurcating into 20 cords in outer tier (r = 0.032..0.095).
    cord_strips: list[dict[str, Any]] = []
    n_primary = 10
    base_phase = 0.22  # offset so clean cords sweep horizontally toward CV on left half of screen
    for i in range(n_primary):
        th0 = base_phase + (i / n_primary) * 2.0 * math.pi
        meander_p = rng.uniform(0.0, 2.0 * math.pi)
        cord_strips.append(
            {
                "id": f"P{i}",
                "r0": 0.0126,
                "r1": 0.0315,
                "th0": th0,
                "th1": th0 + 0.03 * math.sin(meander_p),
                "w0": 0.0052,  # 1 cell thick near CV
                "w1": 0.0108,  # widens to 2 cells thick before branching
                "phase": meander_p,
                "amp": 0.038,
            }
        )
        # Branch into two 1-to-2-cell daughter cords outside r=0.032
        d_ang = 0.5 * (2.0 * math.pi / n_primary) * 0.50
        for sub in (-1.0, 1.0):
            th_d0 = th0 + sub * d_ang * 0.85
            th_d1 = th0 + sub * d_ang * 1.02
            cord_strips.append(
                {
                    "id": f"D{i}_{int(sub > 0)}",
                    "r0": 0.0332,
                    "r1": 0.094,
                    "th0": th_d0,
                    "th1": th_d1,
                    "w0": 0.0056,
                    "w1": 0.0114,
                    "phase": rng.uniform(0.0, 2.0 * math.pi),
                    "amp": 0.028,
                }
            )

    def _strip_center_dir(strip: dict[str, Any], r: float) -> tuple[float, float, float, float, float]:
        u = (r - strip["r0"]) / max(1e-6, strip["r1"] - strip["r0"])
        th = strip["th0"] + (strip["th1"] - strip["th0"]) * u + strip["amp"] * math.sin(u * math.pi * 1.6 + strip["phase"])
        ca, sa = math.cos(th), math.sin(th)
        cx_p = cv_x + r * ca
        cz_p = cv_z + r * sa
        w = strip["w0"] + (strip["w1"] - strip["w0"]) * u
        return cx_p, cz_p, ca, sa, w

    bm_cells = bmesh.new()
    bm_nuclei = bmesh.new()

    # Reusable unit icosphere template for nuclei
    bm_unit_nuc = bmesh.new()
    bmesh.ops.create_icosphere(bm_unit_nuc, subdivisions=2, radius=1.0)
    unit_nuc_verts = [v.co.copy() for v in bm_unit_nuc.verts]
    unit_nuc_faces = [[v.index for v in f.verts] for f in bm_unit_nuc.faces]
    bm_unit_nuc.free()

    cell_records: list[dict[str, Any]] = []
    half_cleft = 0.00016  # 0.32 mm hairline gap between tightly packed hepatocytes

    for strip in cord_strips:
        r0, r1 = strip["r0"], strip["r1"]
        step_r = 0.0054
        n_steps = max(2, int((r1 - r0) / step_r))
        strip_seed_info: list[dict[str, Any]] = []

        for ir in range(n_steps):
            r_mid = r0 + (ir + 0.5) * ((r1 - r0) / n_steps)
            cx_p, cz_p, tx, tz, w = _strip_center_dir(strip, r_mid)
            nx_p, nz_p = -tz, tx  # unit normal perpendicular to cord axis

            if w < 0.0076:
                # 1-cell thick row with slight lateral alternation for hexagonal packing
                off_n = ((-1.0 if ir % 2 == 0 else 1.0) * 0.00055) + rng.uniform(-0.0003, 0.0003)
                off_r = rng.uniform(-0.00035, 0.00035)
                sx = cx_p + tx * off_r + nx_p * off_n
                sz = cz_p + tz * off_r + nz_p * off_n
                cand = {"x": sx, "z": sz, "r": r_mid, "cx": cx_p, "cz": cz_p, "tx": tx, "tz": tz, "nx": nx_p, "nz": nz_p, "wh": w * 0.5, "single": True}
                if all(math.hypot(cand["x"] - s["x"], cand["z"] - s["z"]) >= 0.0042 for s in strip_seed_info):
                    strip_seed_info.append(cand)
            else:
                # 2-cell thick staggered brickwork rows
                for row_s in (-1.0, 1.0):
                    off_n = row_s * (w * 0.25) + rng.uniform(-0.0003, 0.0003)
                    off_r = row_s * 0.00125 + rng.uniform(-0.00035, 0.00035)
                    sx = cx_p + tx * off_r + nx_p * off_n
                    sz = cz_p + tz * off_r + nz_p * off_n
                    cand = {"x": sx, "z": sz, "r": r_mid + off_r, "cx": cx_p + tx * off_r, "cz": cz_p + tz * off_r, "tx": tx, "tz": tz, "nx": nx_p, "nz": nz_p, "wh": w * 0.5, "single": False}
                    if all(math.hypot(cand["x"] - s["x"], cand["z"] - s["z"]) >= 0.0042 for s in strip_seed_info):
                        strip_seed_info.append(cand)

        # Clip each seed into a tight convex polygon against neighbor seeds + cord strip edges
        for idx_s, s in enumerate(strip_seed_info):
            sx, sz = s["x"], s["z"]
            box_r = 0.0068
            poly = [
                (sx - box_r, sz - box_r),
                (sx + box_r, sz - box_r),
                (sx + box_r, sz + box_r),
                (sx - box_r, sz + box_r),
            ]

            # Clip against all neighbor seeds in same cord (hairline cleft!)
            for idx_o, o in enumerate(strip_seed_info):
                if idx_o == idx_s:
                    continue
                dx = o["x"] - sx
                dz = o["z"] - sz
                dist = math.hypot(dx, dz)
                if dist < 1e-6 or dist > 0.015:
                    continue
                unx, unz = dx / dist, dz / dist
                mx, mz = 0.5 * (sx + o["x"]), 0.5 * (sz + o["z"])
                d_max = unx * mx + unz * mz - half_cleft
                poly = clip_convex_polygon_halfplane(poly, unx, unz, d_max)
                if len(poly) < 3:
                    break
            if len(poly) < 3:
                continue

            # Clip against radial bounds [r0, r1]
            tx, tz = s["tx"], s["tz"]
            c_r_inner = cv_x + r0 * tx, cv_z + r0 * tz
            c_r_outer = cv_x + r1 * tx, cv_z + r1 * tz
            # Keep r >= r0: (-tx)*x + (-tz)*z <= -(tx*x_in + tz*z_in)
            poly = clip_convex_polygon_halfplane(poly, -tx, -tz, -(tx * c_r_inner[0] + tz * c_r_inner[1]))
            poly = clip_convex_polygon_halfplane(poly, tx, tz, tx * c_r_outer[0] + tz * c_r_outer[1])

            # Clip against faceted left & right cord boundaries (sinusoid walls with organic hexagonal bevels)
            nx_p, nz_p = s["nx"], s["nz"]
            cx_p, cz_p = s["cx"], s["cz"]
            wh = s["wh"]
            for side_sign in (-1.0, 1.0):
                tilt = rng.uniform(-0.18, 0.18)
                wnx = side_sign * nx_p + tilt * tx
                wnz = side_sign * nz_p + tilt * tz
                wlen = math.hypot(wnx, wnz)
                wnx /= wlen
                wnz /= wlen
                bx = cx_p + side_sign * nx_p * (wh + rng.uniform(-0.0002, 0.00025))
                bz = cz_p + side_sign * nz_p * (wh + rng.uniform(-0.0002, 0.00025))
                poly = clip_convex_polygon_halfplane(poly, wnx, wnz, wnx * bx + wnz * bz)
                # For 1-cell rows, add two angled corner clips on sinusoid side -> 6-7 sided hexagonal cells!
                if s.get("single"):
                    for dir_r in (-1.0, 1.0):
                        cnx = side_sign * nx_p * 0.78 + dir_r * tx * 0.62
                        cnz = side_sign * nz_p * 0.78 + dir_r * tz * 0.62
                        clen = math.hypot(cnx, cnz)
                        cnx /= clen
                        cnz /= clen
                        c_dist = rng.uniform(0.0029, 0.0034)
                        poly = clip_convex_polygon_halfplane(poly, cnx, cnz, cnx * sx + cnz * sz + c_dist)

            if len(poly) < 4:
                continue
            area, (cent_x, cent_z) = _poly_area_centroid(poly)
            if area < 1.1e-5:
                continue

            # Skip cells completely outside generous screen-coverage margin to keep mesh fast
            if abs(cent_x) > 0.088 or abs(cent_z) > 0.056:
                continue

            # Extrude polygon into 3D hepatocyte with slightly pillowed anterior surface & canyon walls
            dy_c = _dome_y(cent_x, cent_z)
            y_front = -0.0024 + dy_c
            y_pillow = y_front - 0.00065

            v_center = bm_cells.verts.new((cent_x, y_pillow, cent_z))
            v_top_ring = []
            v_mid_ring = []
            v_bot_ring = []
            for px, pz in poly:
                # Pull outer bevel ring slightly inward (91%) for soft rounded cellular borders
                bx = cent_x + (px - cent_x) * 0.88
                bz = cent_z + (pz - cent_z) * 0.88
                dy_v = _dome_y(px, pz)
                v_top_ring.append(bm_cells.verts.new((bx, -0.0023 + dy_v, bz)))
                v_mid_ring.append(bm_cells.verts.new((px, -0.00175 + dy_v, pz)))
                v_bot_ring.append(bm_cells.verts.new((px * 0.996 + cent_x * 0.004, 0.0044 + dy_v, pz * 0.996 + cent_z * 0.004)))

            np_v = len(poly)
            for k in range(np_v):
                kn = (k + 1) % np_v
                bm_cells.faces.new((v_center, v_top_ring[kn], v_top_ring[k]))
                bm_cells.faces.new((v_top_ring[k], v_top_ring[kn], v_mid_ring[kn], v_mid_ring[k]))
                bm_cells.faces.new((v_mid_ring[k], v_mid_ring[kn], v_bot_ring[kn], v_bot_ring[k]))
            bm_cells.faces.new(v_bot_ring)

            # Add 1 (or occasionally 2) round hematoxylin nuclei at polygon centroid
            is_binuc = (abs(cent_x) < 0.042 and abs(cent_z) < 0.024 and rng.random() < 0.12)
            n_nuc = 2 if is_binuc else 1
            for ni in range(n_nuc):
                off_nx = ((-0.0011 if ni == 0 else 0.0011) if is_binuc else rng.uniform(-0.00025, 0.00025))
                off_nz = rng.uniform(-0.0002, 0.0002)
                nr = 0.00118 if is_binuc else 0.00138
                nx_c = cent_x + off_nx
                nz_c = cent_z + off_nz
                ny_c = -0.00275 + _dome_y(nx_c, nz_c)
                v_map = [
                    bm_nuclei.verts.new((nx_c + uv.x * nr * 1.08, ny_c + uv.y * nr * 0.62, nz_c + uv.z * nr * 1.05))
                    for uv in unit_nuc_verts
                ]
                for f_idx in unit_nuc_faces:
                    bm_nuclei.faces.new([v_map[vi] for vi in f_idx])

            cell_records.append(
                {
                    "cx": cent_x,
                    "cz": cent_z,
                    "y_front": y_pillow,
                    "poly": poly,
                    "strip_id": strip["id"],
                    "r": s["r"],
                }
            )

    bmesh.ops.recalc_face_normals(bm_cells, faces=bm_cells.faces[:])
    me_cells = bpy.data.meshes.new("GEO-micro_hepatocytes")
    bm_cells.to_mesh(me_cells)
    bm_cells.free()
    apply_smooth_shading(reg(bpy.data.objects.new("GEO-micro_hepatocytes", me_cells), mat_hep))

    bmesh.ops.recalc_face_normals(bm_nuclei, faces=bm_nuclei.faces[:])
    me_nuclei = bpy.data.meshes.new("GEO-micro_nuclei")
    bm_nuclei.to_mesh(me_nuclei)
    bm_nuclei.free()
    apply_smooth_shading(reg(bpy.data.objects.new("GEO-micro_nuclei", me_nuclei), mat_nuc))

    # -----------------------------------------------------------------------
    # 4. Glycogen granules inside foreground hepatocytes (F145..F174 depletion)
    # -----------------------------------------------------------------------
    me_gly = make_bead_mesh("MESH-micro_glycogen", mat_glycogen, subdivisions=2)
    glycogen_objs: list[tuple[Any, float]] = []
    fg_cells = [c for c in cell_records if -0.052 < c["cx"] < 0.050 and -0.030 < c["cz"] < 0.030]
    for c in fg_cells:
        cx_c, cz_c, poly = c["cx"], c["cz"], c["poly"]
        placed = 0
        for attempt in range(22):
            if placed >= 5:
                break
            ga = (attempt / 6.0) * 2.0 * math.pi + rng.uniform(-0.35, 0.35)
            gr = rng.uniform(0.00175, 0.0029)
            gx = cx_c + math.cos(ga) * gr
            gz = cz_c + math.sin(ga) * gr
            if _point_in_convex_poly((gx, gz), poly, margin=0.00055):
                g_obj = reg(bpy.data.objects.new(f"GEO-micro_gly_{len(glycogen_objs):03d}", me_gly))
                g_obj.location = (gx, -0.0031 + _dome_y(gx, gz), gz)
                glycogen_objs.append((g_obj, rng.uniform(0.00046, 0.00066)))
                placed += 1

    # Deplete glycogen F144..F176 ("kho đường dự trữ đã cạn") -> full at F150, nearly empty at F172
    n_tot_g = len(glycogen_objs)
    order = list(range(n_tot_g))
    rng.shuffle(order)
    for rank, idx in enumerate(order):
        g_obj, base_r = glycogen_objs[idx]
        frac = rank / max(1, n_tot_g - 1)
        is_residual = rank >= int(n_tot_g * 0.93)
        dep_start = int(144 + frac * 20)
        dep_end = min(174, dep_start + 10)
        g_obj.scale = (base_r, base_r, base_r)
        g_obj.keyframe_insert("scale", frame=111)
        g_obj.keyframe_insert("scale", frame=dep_start)
        end_r = base_r * (0.30 if is_residual else 0.0)
        g_obj.scale = (end_r, end_r, end_r)
        g_obj.keyframe_insert("scale", frame=dep_end)
        set_action_interpolation(g_obj, "BEZIER", "AUTO_CLAMPED")

    # -----------------------------------------------------------------------
    # 5. Sinusoid centerlines + Evans-Fung Biconcave RBCs flowing into CV
    # -----------------------------------------------------------------------
    me_rbc = build_biconcave_rbc_mesh("MESH-micro_rbc", mat_rbc, radius=0.00148)
    sinusoid_curves: list[tuple[Any, list[Vector]]] = []

    # Sinusoids sit cleanly halfway between adjacent primary cords (and continue outward between daughter cords)
    for si in range(n_primary):
        s_ang0 = base_phase + ((si + 0.5) / n_primary) * 2.0 * math.pi
        pts: list[Vector] = []
        for k, r_val in enumerate((0.056, 0.044, 0.032, 0.022, 0.0135, 0.0065)):
            ang = s_ang0 + 0.035 * math.sin(k * 0.9 + si * 1.1)
            px = cv_x + r_val * math.cos(ang)
            pz = cv_z + r_val * math.sin(ang)
            py = 0.0002 + _dome_y(px, pz)
            pts.append(Vector((px, py, pz)))
        crv = build_curve_from_points(f"CRV-micro_rbc_{si}", pts, col_micro, resolution_u=24)
        crv.parent = stage
        sinusoid_curves.append((crv, pts))

        n_rbc = 5
        for bi in range(n_rbc):
            # Do NOT parent FOLLOW_PATH child to stage (crv is already parented to stage; parenting child would double-apply offset!)
            r_obj = bpy.data.objects.new(f"GEO-micro_rbc_{si}_{bi}", me_rbc)
            col_micro.objects.link(r_obj)
            r_obj.rotation_euler = Euler((rng.uniform(-0.34, 0.34), rng.uniform(-0.28, 0.28), rng.uniform(-0.50, 0.50)), "XYZ")
            micro_objs.append(r_obj)
            con = r_obj.constraints.new("FOLLOW_PATH")
            con.target = crv
            con.use_fixed_location = True
            phase = (bi + 0.37 * si) / n_rbc
            for fr in range(111, 248, 2):
                t_c = ((fr - 111) / 82.0 + phase) % 1.0
                con.offset_factor = t_c
                con.keyframe_insert("offset_factor", frame=fr)
                edge_s = 1.0 * min(1.0, t_c / 0.08) * min(1.0, (1.0 - t_c) / 0.18)
                r_obj.scale = (edge_s, edge_s, edge_s)
                r_obj.keyframe_insert("scale", frame=fr)
            set_linear_keyframes(r_obj)

    # -----------------------------------------------------------------------
    # 6. Substrate entry via sinusoids -> hepatocytes (F192..F238) + nascent glucose
    # -----------------------------------------------------------------------
    me_m_gly = make_bead_mesh("MESH-micro_sub_gly", mat_m_gly, subdivisions=2)
    me_m_lac = make_bead_mesh("MESH-micro_sub_lac", mat_m_lac, subdivisions=2)
    me_m_ami = make_bead_mesh("MESH-micro_sub_ami", mat_m_ami, subdivisions=2)
    me_m_glu = make_bead_mesh("MESH-micro_glu_new", mat_m_glu, subdivisions=2)

    # Pick prominent left-side sinusoids well inside central 16:9 viewport
    left_sinusoids = [
        (idx, pts)
        for idx, (_crv, pts) in enumerate(sinusoid_curves)
        if pts[2].x < 0.006 and abs(pts[2].z) < 0.022
    ]
    left_sinusoids.sort(key=lambda item: math.hypot(item[1][2].x - (-0.008), item[1][2].z))
    if len(left_sinusoids) < 3:
        left_sinusoids = sorted(
            enumerate([pts for _c, pts in sinusoid_curves]),
            key=lambda item: item[1][2].x,
        )[:4]

    sub_mats = [me_m_gly, me_m_lac, me_m_ami]
    anchor_sub_pt = Vector((-0.014, -0.0012, 0.000))

    for idx_l, (si, pts) in enumerate(left_sinusoids[:4]):
        mid_s = pts[2]
        target_cell = min(
            fg_cells,
            key=lambda c: math.hypot(c["cx"] - (mid_s.x + 0.004), c["cz"] - mid_s.z) + (0.0 if c["cx"] < 0.010 else 0.05),
        )
        me_s = sub_mats[idx_l % len(sub_mats)]
        p0 = Vector((pts[0].x, -0.0006 + _dome_y(pts[0].x, pts[0].z), pts[0].z))
        p1 = Vector((pts[1].x, -0.0010 + _dome_y(pts[1].x, pts[1].z), pts[1].z))
        p2 = Vector((pts[2].x, -0.0014 + _dome_y(pts[2].x, pts[2].z), pts[2].z))
        p3 = Vector((target_cell["cx"], -0.0028 + _dome_y(target_cell["cx"], target_cell["cz"]), target_cell["cz"]))
        if idx_l == 0:
            anchor_sub_pt = p1.lerp(p2, 0.65)

        crv_sub = build_curve_from_points(f"CRV-micro_sub_{idx_l}", [p0, p1, p2, p3], col_micro, resolution_u=20)
        crv_sub.parent = stage
        for k in range(5):
            # Do NOT parent FOLLOW_PATH child to stage (crv_sub is already parented to stage)
            s_obj = bpy.data.objects.new(f"GEO-micro_sub_{idx_l}_{k}", me_s)
            col_micro.objects.link(s_obj)
            micro_objs.append(s_obj)
            con = s_obj.constraints.new("FOLLOW_PATH")
            con.target = crv_sub
            con.use_fixed_location = True
            t_start = 190 + k * 6 + (idx_l % 3) * 2
            t_dur = 28
            for fr in range(188, 246, 2):
                if fr < t_start:
                    off, sc = 0.0, 0.0
                else:
                    prog = min(1.0, (fr - t_start) / t_dur)
                    off = prog
                    sc = 0.00105 * min(1.0, prog / 0.14) * (1.0 - max(0.0, (prog - 0.86) / 0.14))
                con.offset_factor = off
                con.keyframe_insert("offset_factor", frame=fr)
                s_obj.scale = (sc, sc, sc)
                s_obj.keyframe_insert("scale", frame=fr)
            set_linear_keyframes(s_obj)

    # Nascent new glucose beads budding inside central hepatocytes F210..F236
    central_cells = [c for c in fg_cells if -0.032 < c["cx"] < 0.012 and -0.020 < c["cz"] < 0.020]
    for gi in range(min(14, max(1, len(central_cells)))):
        c = central_cells[(gi * 3) % len(central_cells)]
        g_new = reg(bpy.data.objects.new(f"GEO-micro_glucose_new_{gi:02d}", me_m_glu))
        t_birth = 208 + (gi % 6) * 3
        p_s = Vector((c["cx"] + 0.0008, -0.0031 + _dome_y(c["cx"], c["cz"]), c["cz"] + 0.0006))
        # Drift slightly toward central vein
        to_cv = Vector((cv_x - c["cx"], 0.0, cv_z - c["cz"])).normalized()
        p_e = p_s + to_cv * 0.0042 + Vector((0.0, 0.0003, 0.0))
        g_new.location = p_s
        g_new.keyframe_insert("location", frame=206)
        g_new.location = p_e
        g_new.keyframe_insert("location", frame=238)
        g_new.scale = (0.0, 0.0, 0.0)
        g_new.keyframe_insert("scale", frame=t_birth)
        g_new.scale = (0.00095, 0.00095, 0.00095)
        g_new.keyframe_insert("scale", frame=t_birth + 9)
        g_new.keyframe_insert("scale", frame=236)
        set_action_interpolation(g_new, "BEZIER", "AUTO_CLAMPED")

    # Show micro tissue only within visible_window (inclusive)
    # Wait: keyframe_hide_window helper expects a list of (start, end) ranges
    from . import keyframe_hide_window
    keyframe_hide_window(micro_objs, [visible_window], total_frames)

    # Compute crisp 3D label anchor points in stage-local space (central viewport)
    hep_anchor_cell = min(
        fg_cells,
        key=lambda c: math.hypot(c["cx"] - (-0.014), c["cz"] - 0.008),
    )
    sin_anchor_pts = left_sinusoids[min(1, len(left_sinusoids) - 1)][1]
    sin_anchor_pt = sin_anchor_pts[min(3, len(sin_anchor_pts) - 1)]

    local_anchors = {
        "micro_hepatocyte": Vector((hep_anchor_cell["cx"], -0.0030, hep_anchor_cell["cz"])),
        "micro_sinusoid": Vector((sin_anchor_pt.x, 0.0002, sin_anchor_pt.z)),
        "micro_central_vein": Vector((cv_x, 0.0015, cv_z)),
        "micro_substrate": anchor_sub_pt,
    }
    return stage, micro_objs, local_anchors


__all__ = [
    "build_biconcave_rbc_mesh",
    "build_hepatic_lobule_interior",
    "clip_convex_polygon_halfplane",
]
