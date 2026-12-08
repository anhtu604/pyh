"""Parameterized muscle-zoom 3D template driven by `SceneParams`."""
from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .. import (
    configure_eevee_scene,
    enforce_fps,
    ensure_collection,
    join_objects,
    keyframe_hide_window,
    keyframe_socket,
)
from ..assets import (
    AssetRegistry,
    assign_material,
    load_catalog_asset,
    mesh_centroid,
    recenter_object_origin,
    world_bbox,
)
from ..camera import (
    CameraSegment,
    build_beat_camera_segments,
    export_projected_anchors,
    frame_bbox_camera_pos,
    resolve_scene_anchors,
    setup_log_zoom_camera,
    setup_netter_lighting,
    setup_netter_world,
    smoothstep01,
)
from ..catalog import AssetCatalog, load_catalog
from ..cutaway import build_solid_organ_cutaway
from ..histology import build_muscle_fascicle_interior
from ..materials import build_floor_shadow, get_material
from ..particles import (
    build_bvh_summary,
    build_curve_from_points,
    create_particle_stream,
    extract_vessel_centerline_auto,
    make_bead_mesh,
    validate_and_clamp_lumen,
)
from ..qa import (
    assert_scene_qa_passed,
    composite_frames_off_white,
    evaluate_scene_qa,
)
from . import SceneResult

if TYPE_CHECKING:
    from ..catalog import AnatomyAsset
    from ..run import RenderInput

RES_X = 1920
RES_Y = 1080
TAA_SAMPLES = 32


def _resolve_catalog(repo_root: Path) -> AssetCatalog:
    candidate = repo_root / "profiles" / "anatomy3d.yaml"
    if not candidate.is_file():
        candidate = Path(__file__).resolve().parents[4] / "profiles" / "anatomy3d.yaml"
    return load_catalog(candidate)


def _as_object_list(loaded: Any) -> list[Any]:
    if loaded is None:
        return []
    if isinstance(loaded, dict):
        if "all" in loaded and isinstance(loaded["all"], list):
            return list(loaded["all"])
        out: list[Any] = []
        for val in loaded.values():
            if isinstance(val, (list, tuple)):
                out.extend(val)
            elif val is not None:
                out.append(val)
        return out
    if isinstance(loaded, (list, tuple)):
        return list(loaded)
    return [loaded]


def _is_bilateral(asset: AnatomyAsset) -> bool:
    if not asset.elements:
        return False
    names = [e.name.lower() for e in asset.elements]
    has_r = any("right" in n and "left" not in n for n in names)
    has_l = any("left" in n and "right" not in n for n in names)
    return has_r and has_l


_DISTANT_LOWER_LIMB_MUSCLES: frozenset[str] = frozenset(
    {
        "gastrocnemius",
        "soleus",
        "rectus_femoris",
        "vastus_lateralis",
        "vastus_medialis",
        "tibialis_anterior",
    }
)


def _is_body_tier(tier: str) -> bool:
    t = tier.strip().lower()
    return any(tok in t for tok in ("cơ thể", "toàn thân", "body", "whole"))


def _is_opening_body_tier(beats: Sequence[Any], organs: Sequence[str]) -> bool:
    """Return True when the opening beat frames the full body (including 'Khối cơ' with lower-limb muscles)."""
    if len(beats) < 2:
        return False
    first_tier = beats[0].tier.strip().lower()
    if _is_body_tier(first_tier):
        return True
    return "khối cơ" in first_tier and any(k in _DISTANT_LOWER_LIMB_MUSCLES for k in organs[1:])


def _is_histology_tier(tier: str) -> bool:
    t = tier.strip().lower()
    return any(tok in t for tok in ("bên trong", "fascicle", "bó sợi cơ", "bó cơ", "tế bào", "mô"))


def _select_exposed_vessel_anchor(
    vessel_pts: Sequence[Any],
    muscle_obj: Any,
    fallback_z: float,
    z_bounds: tuple[float, float] | None = None,
) -> Any:
    """Pick a centerline point where the vessel runs clearly outside the muscle belly edge."""
    if not vessel_pts:
        return None
    verts = [muscle_obj.matrix_world @ v.co for v in muscle_obj.data.vertices]
    if not verts:
        return min(vessel_pts, key=lambda p: abs(p.z - fallback_z))

    candidates = list(vessel_pts)
    if z_bounds is not None:
        z_lo, z_hi = z_bounds
        in_band = [p for p in candidates if z_lo <= p.z <= z_hi]
        if in_band:
            candidates = in_band

    mean_x = sum(v.x for v in verts) / len(verts)
    best_pt = None
    best_score = -1e9
    for pt in candidates:
        slice_verts = [v for v in verts if abs(v.z - pt.z) <= 0.015]
        if not slice_verts:
            continue
        if mean_x < 0.0:
            medial_edge_x = max(v.x for v in slice_verts)
            clearance = pt.x - medial_edge_x
        else:
            medial_edge_x = min(v.x for v in slice_verts)
            clearance = medial_edge_x - pt.x
        if clearance > best_score:
            best_score = clearance
            best_pt = pt
    if best_pt is not None and best_score > 0.001:
        return best_pt
    return min(candidates, key=lambda p: abs(p.z - fallback_z))


def _mean_centroid(objs: Sequence[Any]) -> Any:
    from mathutils import Vector

    if not objs:
        return Vector((0.0, 0.0, 0.0))
    acc = Vector((0.0, 0.0, 0.0))
    for obj in objs:
        acc += mesh_centroid(obj)
    return acc / len(objs)


def _refine_log_zoom_segments(segments: list[CameraSegment]) -> list[CameraSegment]:
    """Subdivide large log-depth zooms so X/Z track 1/depth without mid-zoom drift."""
    refined: list[CameraSegment] = []
    for seg in segments:
        span = seg.f1 - seg.f0
        d0 = max(0.02, seg.y_pivot - seg.pos0[1])
        d1 = max(0.02, seg.y_pivot - seg.pos1[1])
        ratio = max(d0 / d1, d1 / d0)
        if not seg.use_log_depth or span < 4 or ratio <= 2.2 or abs(d0 - d1) < 1e-4:
            refined.append(seg)
            continue
        n_sub = min(span, 8)
        pts: list[tuple[int, tuple[float, float, float]]] = []
        for k in range(n_sub + 1):
            fr = seg.f0 + round(k * span / n_sub)
            s = smoothstep01((fr - seg.f0) / max(1, span))
            d_k = math.exp(math.log(d0) + (math.log(d1) - math.log(d0)) * s)
            frac = (d_k - d1) / (d0 - d1)
            xk = seg.pos1[0] + (seg.pos0[0] - seg.pos1[0]) * frac
            yk = seg.y_pivot - d_k
            zk = seg.pos1[2] + (seg.pos0[2] - seg.pos1[2]) * frac
            pts.append((fr, (xk, yk, zk)))
        for k in range(n_sub):
            fa, pos_a = pts[k]
            fb, pos_b = pts[k + 1]
            if fb > fa:
                refined.append(
                    CameraSegment(fa, fb, pos_a, pos_b, y_pivot=seg.y_pivot, use_log_depth=True)
                )
    return refined


def _load_side_or_all(
    registry: AssetRegistry,
    catalog: AssetCatalog,
    key: str,
    col: Any,
    *,
    side: str | None,
    join_name: str,
) -> Any | None:
    asset = catalog.require(key)
    if asset.source == "bodyparts3d" and asset.elements:
        try:
            return registry.load_registered_bp3d_group(
                key,
                col,
                name=join_name,
                join=True,
                side_filter=side,
            )
        except FileNotFoundError:
            if side is not None:
                return registry.load_registered_bp3d_group(
                    key,
                    col,
                    name=join_name,
                    join=True,
                    side_filter=None,
                )
            raise

    loaded = load_catalog_asset(
        registry,
        catalog,
        key,
        col,
        fuse_liver=True,
        side_filter=side,
    )
    objs = _as_object_list(loaded)
    if not objs and side is not None:
        loaded = load_catalog_asset(registry, catalog, key, col, fuse_liver=True)
        objs = _as_object_list(loaded)
    if not objs:
        return None
    if len(objs) == 1:
        objs[0].name = join_name
        return objs[0]
    return join_objects(objs, join_name, col, merge_dist=0.0)


def build(
    request: RenderInput,
    work_dir: Path,
    render_frames: Callable[[Iterable[int]], None],
) -> SceneResult:
    """Build and render a parameterized skeletal muscle zoom & cutaway scene."""
    if request.params is None:
        raise ValueError("muscle_zoom requires params")
    if request.fps != 30:
        raise ValueError(f"muscle_zoom requires fps=30, got {request.fps}")
    if not request.params.organs:
        raise ValueError("muscle_zoom requires at least one entry in params.organs")

    import bpy
    from mathutils import Vector

    params = request.params
    total_frames = max(request.frames)
    catalog = _resolve_catalog(request.repo_root)

    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = configure_eevee_scene(
        total_frames=total_frames,
        fps=request.fps,
        res_x=RES_X,
        res_y=RES_Y,
        taa_samples=TAA_SAMPLES,
        film_transparent=True,
    )
    scene.render.resolution_percentage = request.resolution_percentage

    col_body = ensure_collection("01_BodyShell")
    col_skel = ensure_collection("02_Skeleton")
    col_muscles = ensure_collection("03_Muscles")
    col_vessels = ensure_collection("04_Vessels")
    col_particles = ensure_collection("05_Particles")
    col_studio = ensure_collection("06_Studio")

    registry = AssetRegistry(
        zanat_dir=request.asset_root / "z-anatomy",
        bp3d_dir=request.asset_root / "bodyparts3d",
        bp3d_obj_dir=request.asset_root / "bodyparts3d" / "obj" / "isa_BP3D_4.0_obj_99",
        hubmap_dir=request.asset_root / "hubmap",
        fps=request.fps,
        catalog=catalog,
    )

    # 1. Z-Anatomy skin glass + skeleton for body context
    body_shell = load_catalog_asset(registry, catalog, "skin", col_body)
    skel_loaded = load_catalog_asset(registry, catalog, "skeleton", col_skel)
    skel_list = _as_object_list(skel_loaded)
    skel_mesh: Any | None = None
    if len(skel_list) > 1:
        skel_mesh = join_objects(skel_list, "GEO-skeleton", col_skel, merge_dist=0.0)
    elif skel_list:
        skel_mesh = skel_list[0]

    # 2. Hero muscle (right side when bilateral) & context muscles
    hero_key = params.organs[0]
    hero_asset = catalog.require(hero_key)
    hero_bilateral = _is_bilateral(hero_asset)

    hero_r_src = _load_side_or_all(
        registry,
        catalog,
        hero_key,
        col_muscles,
        side="right" if hero_bilateral else None,
        join_name=f"GEO-{hero_key}_r_src",
    )
    if hero_r_src is None:
        raise RuntimeError(f"Failed to load hero muscle mesh for {hero_key!r}")

    ctx_entries: list[tuple[str, Any, list[Any]]] = []
    ctx_muscle_objs: list[Any] = []
    bed_muscle_objs: list[Any] = []
    world_anchors: dict[str, Any] = {}
    distant_anchor_keys: set[str] = set()

    if hero_bilateral:
        hero_l_obj = _load_side_or_all(
            registry,
            catalog,
            hero_key,
            col_muscles,
            side="left",
            join_name=f"GEO-{hero_key}_l",
        )
        if hero_l_obj is not None:
            ctx_entries.append((hero_key, hero_asset, [hero_l_obj]))
            ctx_muscle_objs.append(hero_l_obj)
            if hero_key == "biceps_brachii":
                world_anchors["biceps_l"] = mesh_centroid(hero_l_obj)
                distant_anchor_keys.add("biceps_l")

    if hero_key == "biceps_brachii" and "brachialis" not in params.organs and "brachialis" in catalog.assets:
        brach_asset = catalog.require("brachialis")
        brach_obj = _load_side_or_all(
            registry,
            catalog,
            "brachialis",
            col_muscles,
            side="right" if _is_bilateral(brach_asset) else None,
            join_name="GEO-brachialis_r",
        )
        if brach_obj is not None:
            bed_muscle_objs.append(brach_obj)

    extra_ctx_organs: list[str] = []
    if "gastrocnemius" in params.organs and "soleus" not in params.organs and "soleus" in catalog.assets:
        extra_ctx_organs.append("soleus")

    for ctx_key in (*params.organs[1:], *extra_ctx_organs):
        if ctx_key == hero_key:
            continue
        ctx_asset = catalog.require(ctx_key)
        ctx_objs_this: list[Any] = []
        if ctx_asset.source == "bodyparts3d" and _is_bilateral(ctx_asset):
            obj_r = _load_side_or_all(
                registry,
                catalog,
                ctx_key,
                col_muscles,
                side="right",
                join_name=f"GEO-{ctx_key}_r",
            )
            obj_l = _load_side_or_all(
                registry,
                catalog,
                ctx_key,
                col_muscles,
                side="left",
                join_name=f"GEO-{ctx_key}_l",
            )
            if obj_r is not None:
                ctx_objs_this.append(obj_r)
                if ctx_key == "gastrocnemius":
                    world_anchors["calf_r"] = mesh_centroid(obj_r)
                    distant_anchor_keys.add("calf_r")
            if obj_l is not None:
                ctx_objs_this.append(obj_l)
                if ctx_key == "gastrocnemius":
                    world_anchors["calf_l"] = mesh_centroid(obj_l)
                    distant_anchor_keys.add("calf_l")
        else:
            loaded_ctx = load_catalog_asset(registry, catalog, ctx_key, col_muscles, fuse_liver=True)
            ctx_objs_this = _as_object_list(loaded_ctx)

        if ctx_objs_this:
            ctx_entries.append((ctx_key, ctx_asset, ctx_objs_this))
            ctx_muscle_objs.extend(ctx_objs_this)
            world_anchors[ctx_key] = _mean_centroid(ctx_objs_this)
            distant_anchor_keys.add(ctx_key)

    # Load flow vessels before creating materials so orphans_purge never removes unassigned mats
    flow_entries: list[tuple[int, Any, Any, list[Any]]] = []
    for flow_idx, flow in enumerate(params.flows):
        v_asset = catalog.require(flow.vessel)
        v_bilateral = _is_bilateral(v_asset)
        loaded_v = load_catalog_asset(
            registry,
            catalog,
            flow.vessel,
            col_vessels,
            side_filter="right" if v_bilateral else None,
        )
        v_objs = _as_object_list(loaded_v)
        if not v_objs and v_bilateral:
            loaded_v = load_catalog_asset(registry, catalog, flow.vessel, col_vessels)
            v_objs = _as_object_list(loaded_v)
        if not v_objs:
            raise ValueError(f"No meshes loaded for vessel {flow.vessel!r}")
        flow_entries.append((flow_idx, flow, v_asset, v_objs))

    enforce_fps(scene, request.fps)

    # Create and assign materials now that all asset imports & orphan purges are complete
    mat_skin, s_skin = get_material("skin_glass", "MAT-body_glass")
    for o in _as_object_list(body_shell):
        assign_material(o, mat_skin)

    mat_bone, s_bone = get_material(
        "bone",
        alpha=0.18,
        render_method="BLENDED",
        backface_culling=False,
        transparency_overlap=True,
    )
    if skel_mesh is not None:
        assign_material(skel_mesh, mat_bone)

    _, s_floor = build_floor_shadow(col_body, z_floor=-0.002)

    mat_muscle_ctx, s_m_ctx = get_material(
        "skeletal_muscle",
        name="MAT-muscle_context",
        alpha=0.98,
        render_method="BLENDED",
        backface_culling=False,
        transparency_overlap=True,
    )
    for ctx_key, ctx_asset, ctx_objs_this in ctx_entries:
        if ctx_asset.material == "skeletal_muscle":
            mat_ctx = mat_muscle_ctx
        elif ctx_asset.material == "skin_glass":
            mat_ctx, _ = get_material("skin_glass", name=f"MAT-ctx_{ctx_key}")
        else:
            mat_ctx, _ = get_material(
                ctx_asset.material,
                name=f"MAT-ctx_{ctx_key}",
                alpha=0.90,
                render_method="BLENDED",
                backface_culling=False,
                transparency_overlap=True,
            )
        for o in ctx_objs_this:
            assign_material(o, mat_ctx)
            recenter_object_origin(o)

    if bed_muscle_objs:
        mat_bed, _ = get_material(
            "skeletal_muscle",
            name="MAT-muscle_bed",
            alpha=1.0,
            render_method="DITHERED",
            backface_culling=False,
            transparency_overlap=True,
        )
        for bo in bed_muscle_objs:
            assign_material(bo, mat_bed)
            recenter_object_origin(bo)

    # 3. Hero bbox, centroid, and anterior coronal cutaway (belly-only so shoulder/distal tendons stay intact)
    hero_bmin, hero_bmax = world_bbox([hero_r_src])
    hero_center = mesh_centroid(hero_r_src)
    cut_y = float(hero_bmin[1]) + 0.44 * (float(hero_bmax[1]) - float(hero_bmin[1]))
    span_z_raw = max(1e-4, float(hero_bmax[2]) - float(hero_bmin[2]))
    belly_z_range = (
        float(hero_bmin[2]) + 0.16 * span_z_raw,
        float(hero_bmax[2]) - 0.22 * span_z_raw,
    )

    outer_mat, s_m_hero = get_material(
        "skeletal_muscle",
        name="MAT-muscle_hero",
        alpha=1.0,
        render_method="DITHERED",
    )
    # Optically open the coronal cut window so the 9 interior fusiform fascicles remain visible
    # inside the posterior shell while keeping the cut faces in the mesh for closed-surface BVHTree.
    cut_face_mat, _ = get_material(
        "skeletal_muscle",
        name="MAT-muscle_cut_open",
        alpha=0.0,
        render_method="BLENDED",
        backface_culling=False,
        transparency_overlap=True,
    )
    cap_mat, s_m_cap = get_material(
        "skeletal_muscle",
        name="MAT-muscle_cap",
        alpha=0.98,
        render_method="BLENDED",
        backface_culling=False,
        transparency_overlap=True,
    )

    cut_res = build_solid_organ_cutaway(
        hero_r_src,
        col_muscles,
        outer_mat=outer_mat,
        cut_face_mat=cut_face_mat,
        cap_mat=cap_mat,
        plane_co=(float(hero_center.x), cut_y, float(hero_center.z)),
        plane_no=(0.0, -1.0, 0.0),
        keep_cap=True,
        name_prefix=f"GEO-{hero_key}_r",
        remove_source=True,
        z_range=belly_z_range,
    )
    if cut_res.cap_obj is not None:
        recenter_object_origin(cut_res.cap_obj)

    hero_anchor_pt = Vector((float(hero_center.x), float(hero_center.y) - 0.015, float(hero_center.z) + 0.02))
    world_anchors[hero_key] = hero_anchor_pt
    if hero_key == "biceps_brachii":
        world_anchors["biceps_r"] = hero_anchor_pt

    # 4. Determine cutaway / fascicle windows from beats & build conforming fascicle interior
    fascicle_beat = next((b for b in params.beats if b.histology == "muscle_fascicle"), None)
    vis_start = (
        int(fascicle_beat.frame)
        if fascicle_beat is not None
        else (
            int(params.beats[2].frame)
            if len(params.beats) >= 3
            else (int(params.beats[1].frame) if len(params.beats) >= 2 else 1)
        )
    )
    if vis_start <= 1:
        fade_s = 1
        fade_e = min(total_frames, 6)
        vis_win = (1, total_frames)
    elif len(params.beats) >= 3:
        b1_fr = int(params.beats[1].frame)
        span_b1_b2 = max(2, vis_start - b1_fr)
        fade_s = max(
            b1_fr + 1 if span_b1_b2 >= 4 else b1_fr,
            vis_start - max(3, min(14, span_b1_b2 // 2)),
        )
        fade_e = vis_start
        vis_win = (max(1, fade_s), total_frames)
    elif fascicle_beat is not None and vis_start == int(params.beats[1].frame):
        # 2-beat muscle zoom where Beat 1 IS the fascicle cutaway beat: finish opening right at vis_start.
        b0_fr = int(params.beats[0].frame)
        span_b0_b1 = max(2, vis_start - b0_fr)
        fade_s = max(b0_fr + 1, vis_start - max(3, min(14, span_b0_b1 // 3)))
        fade_e = vis_start
        vis_win = (max(1, fade_s), total_frames)
    else:
        b1_fr = int(params.beats[1].frame)
        rem = max(4, total_frames - b1_fr)
        fade_s = min(total_frames - 2, b1_fr + max(1, rem // 4))
        fade_e = min(total_frames, fade_s + max(3, min(12, rem // 3)))
        vis_win = (max(1, fade_s), total_frames)

    if cut_res.cap_obj is not None:
        keyframe_socket(s_m_cap["alpha"], 0.98, 1)
        if fade_s > 1:
            keyframe_socket(s_m_cap["alpha"], 0.98, fade_s)
        keyframe_socket(s_m_cap["alpha"], 0.0, fade_e)
        if fade_e < total_frames:
            keyframe_socket(s_m_cap["alpha"], 0.0, total_frames)
        keyframe_hide_window([cut_res.cap_obj], [(1, fade_e)], total_frames)

    prot_start = min(vis_start, max(1, total_frames - 6))
    prot_win = (prot_start, total_frames)
    amino_beat_start = min((int(f.frame) for f in params.flows), default=vis_start)
    amino_start = min(amino_beat_start, max(1, total_frames - 4))
    amino_win = (amino_start, total_frames)

    bundle_len = max(0.06, (float(hero_bmax[2]) - float(hero_bmin[2])) * 0.78)
    fascicle_scale = max(0.5, min(1.8, (float(hero_bmax[0]) - float(hero_bmin[0])) / 0.045))

    mat_fascicle, _ = get_material(
        "skeletal_muscle",
        name="MAT-fascicle",
        fiber_axis_scale=(24.0, 24.0, 2.5),
        alpha=1.0,
        render_method="DITHERED",
    )
    mat_perimysium, _ = get_material(
        "tendon",
        name="MAT-perimysium",
        alpha=0.85,
        render_method="BLENDED",
        backface_culling=False,
        transparency_overlap=True,
    )
    mat_protein, _ = get_material("protein_chain", name="MAT-protein_chain", alpha=1.0)
    mat_amino, _ = get_material("amino_acid", name="MAT-amino_acid", alpha=1.0)

    _interior_objs, interior_anchors = build_muscle_fascicle_interior(
        col_muscles,
        hero_center,
        cut_y,
        mat_fascicle,
        mat_perimysium,
        mat_protein,
        mat_amino,
        total_frames=total_frames,
        visible_window=vis_win,
        protein_window=prot_win,
        amino_window=amino_win,
        bundle_len=bundle_len,
        fascicle_scale=fascicle_scale,
        muscle_mesh_obj=cut_res.body_obj,
        keep_visible_at_end=True,
    )
    world_anchors["muscle_cut"] = interior_anchors["muscle_cut"]
    world_anchors["protein_zone"] = interior_anchors["protein_zone"]

    # 5. Optional flow vessels + BVHTree lumen validation + particle streams
    bvh_reports: list[dict[str, Any]] = []
    bead_meshes: dict[str, Any] = {}
    amino_anchor_pt: Any | None = None

    for flow_idx, flow, v_asset, v_objs in flow_entries:
        mat_v, _ = get_material(
            v_asset.material,
            name=f"MAT-vessel_{flow.vessel}_{flow_idx}",
            center_alpha=0.18,
            edge_alpha=0.82,
            render_method="BLENDED",
            backface_culling=False,
            transparency_overlap=True,
        )
        for vo in v_objs:
            assign_material(vo, mat_v)

        primary_v = max(v_objs, key=lambda o: len(o.data.vertices))
        raw_pts = extract_vessel_centerline_auto(
            [primary_v],
            n_samples=18,
            ring_radius=0.008,
            slice_half_thickness=0.0035,
            flow_direction="down",
        )
        curve_name = f"CRV-{flow.vessel}_{flow_idx}"
        bvh_report = validate_and_clamp_lumen(
            curve_name=curve_name,
            pts=raw_pts,
            vessel_objs=v_objs,
            organ_objs=[cut_res.body_obj],
            max_dist_m=0.020,
            clamp_outside=True,
            inward_margin_m=0.0008,
            raise_on_exceed=True,
        )
        for vo in v_objs:
            recenter_object_origin(vo)
        verified_pts = bvh_report["points"]
        bvh_reports.append({k: v for k, v in bvh_report.items() if k != "points"})

        mid_pt = verified_pts[len(verified_pts) // 2]
        exposed_pt = _select_exposed_vessel_anchor(
            verified_pts,
            cut_res.body_obj,
            float(hero_center.z),
            z_bounds=(float(hero_bmin[2]) + 0.14 * span_z_raw, float(hero_bmax[2]) - 0.14 * span_z_raw),
        )
        world_anchors.setdefault(flow.vessel, exposed_pt or mid_pt)
        if amino_anchor_pt is None or "amino_acid" in flow.particles:
            amino_anchor_pt = exposed_pt or mid_pt

        crv = build_curve_from_points(curve_name, verified_pts, col_particles)

        bead_radius = 0.0030
        base_travel = max(12, min(54, total_frames - flow.frame + 1))
        n_beads = 14 if len(flow.particles) == 1 else 10

        for p_idx, particle_key in enumerate(flow.particles):
            if particle_key not in bead_meshes:
                mat_p, _ = get_material(
                    particle_key,
                    name=f"MAT-ptl_{particle_key}",
                    emission=0.22,
                    alpha=1.0,
                )
                bead_meshes[particle_key] = make_bead_mesh(
                    f"MESH-ptl_{particle_key}", mat_p, subdivisions=2
                )
            stagger = min(p_idx * 2, max(0, (total_frames - flow.frame) // 3))
            p_start = flow.frame + stagger
            active_span = max(1, total_frames - p_start + 1)
            travel_frames = max(12, min(60, base_travel + p_idx * 4))
            fade_frames = min(8.0, max(2.0, active_span * 0.15))
            beads = create_particle_stream(
                stream_name=f"{flow.vessel}_{flow_idx}_{particle_key}",
                curve_obj=crv,
                mesh_data=bead_meshes[particle_key],
                col=col_particles,
                total_frames=total_frames,
                n_beads=n_beads,
                bead_radius=bead_radius,
                active_windows=[(p_start, total_frames, 1.0)],
                travel_frames=travel_frames,
                fade_frames=fade_frames,
                fade_out_at_end=False,
            )
            keyframe_hide_window(beads, [(p_start, total_frames)], total_frames)

    world_anchors["amino_stream"] = (
        amino_anchor_pt if amino_anchor_pt is not None else interior_anchors["protein_zone"]
    )
    bvh_summary = build_bvh_summary(bvh_reports) if params.flows else None

    # 6. Context fade animations & subtle rim highlight
    has_body_tier = _is_opening_body_tier(params.beats, params.organs)
    body_hold_end = 1
    if has_body_tier:
        b0_fr = int(params.beats[0].frame)
        b1_fr = int(params.beats[1].frame)
        body_hold_end = min(b1_fr - 1, b0_fr + max(1, int((b1_fr - b0_fr) * 0.35)))
        for fr, val in ((1, 1.0), (body_hold_end, 1.0), (b1_fr, 0.24), (total_frames, 0.24)):
            keyframe_socket(s_skin["alpha"], val, fr)
        for fr, val in ((1, 1.0), (body_hold_end, 1.0), (b1_fr, 0.0), (total_frames, 0.0)):
            keyframe_socket(s_floor, val, fr)
        for fr, val in ((1, 0.18), (body_hold_end, 0.18), (b1_fr, 0.05), (total_frames, 0.05)):
            keyframe_socket(s_bone["alpha"], val, fr)
        for fr, val in ((1, 0.98), (body_hold_end, 0.98), (b1_fr, 0.34), (total_frames, 0.34)):
            keyframe_socket(s_m_ctx["alpha"], val, fr)
        for fr, val in ((1, 0.0), (body_hold_end, 0.32), (b1_fr, 0.12), (total_frames, 0.12)):
            keyframe_socket(s_m_hero["rim_mul"], val, fr)
    else:
        keyframe_socket(s_skin["alpha"], 0.24, 1)
        keyframe_socket(s_floor, 0.0, 1)
        keyframe_socket(s_bone["alpha"], 0.05, 1)
        keyframe_socket(s_m_ctx["alpha"], 0.34, 1)

    # 7. Anterior zero-rotation log-zoom camera framing the fleshy belly
    body_bmin, body_bmax = world_bbox(_as_object_list(body_shell))
    body_cam_pos = frame_bbox_camera_pos(body_bmin, body_bmax, fill=0.72, min_dist=0.50)

    z_min_h = float(hero_bmin[2])
    z_max_h = float(hero_bmax[2])
    span_z_h = max(1e-4, z_max_h - z_min_h)
    belly_bmin = (
        float(hero_bmin[0]),
        float(hero_bmin[1]),
        z_min_h + 0.12 * span_z_h,
    )
    belly_bmax = (
        float(hero_bmax[0]),
        float(hero_bmax[1]),
        z_max_h - 0.12 * span_z_h,
    )
    muscle_cam_pos = frame_bbox_camera_pos(belly_bmin, belly_bmax, fill=0.60, min_dist=0.22)
    fascicle_cam_pos = frame_bbox_camera_pos(belly_bmin, belly_bmax, fill=0.68, min_dist=0.20)

    tier_positions: dict[str, Any] = {}
    all_tiers = list(dict.fromkeys([*params.zoom_chain, *(b.tier for b in params.beats)]))
    for tier in all_tiers:
        if _is_body_tier(tier) or (has_body_tier and tier == params.beats[0].tier):
            tier_positions[tier] = (body_cam_pos, 0.0, False)
        elif fascicle_beat is not None and (
            tier == fascicle_beat.tier or _is_histology_tier(tier)
        ):
            tier_positions[tier] = (fascicle_cam_pos, cut_y, True)
        else:
            tier_positions[tier] = (muscle_cam_pos, cut_y, True)

    raw_segments = build_beat_camera_segments(
        params.beats,
        tier_positions,
        total_frames=total_frames,
        default_y_pivot=cut_y,
    )
    cam_segments = _refine_log_zoom_segments(raw_segments)
    cam = setup_log_zoom_camera(col_studio, cam_segments, total_frames=total_frames)

    # 8. World & Netter 3-point lighting
    setup_netter_world()
    setup_netter_lighting(
        col_studio,
        target=(float(hero_center.x), float(hero_center.y), float(hero_center.z)),
        micro_target=(float(hero_center.x), cut_y, float(hero_center.z)),
        micro_window=vis_win,
        total_frames=total_frames,
    )

    # 9. Export 2D projected anchors at 1920x1080
    filtered_world, filtered_local = resolve_scene_anchors(
        params.anchors,
        world_map=world_anchors,
    )
    anchors_payload = export_projected_anchors(
        scene=scene,
        cam=cam,
        total_frames=total_frames,
        out_path=None,
        world_anchors=filtered_world,
        local_anchor_groups=filtered_local,
        fps=request.fps,
        res_x=RES_X,
        res_y=RES_Y,
    )

    visible_frames_by_anchor: dict[str, set[int]] = {}
    if has_body_tier and distant_anchor_keys:
        body_frames = {int(fr) for fr in request.frames if int(fr) <= body_hold_end}
        if body_frames:
            for k in distant_anchor_keys:
                if k in params.anchors:
                    visible_frames_by_anchor[k] = body_frames

    # 10. Save/reopen blend, render, composite onto #F7F4EC, and run QA
    blend_path = work_dir / "scene.blend"
    bpy.ops.wm.save_as_mainfile(filepath=str(blend_path))
    bpy.ops.wm.open_mainfile(filepath=str(blend_path))
    enforce_fps(bpy.context.scene, request.fps)

    render_frames(request.frames)
    frame_stats = composite_frames_off_white(request.out_dir, request.frames)
    qa = evaluate_scene_qa(
        expected_frames=list(request.frames),
        out_dir=request.out_dir,
        fps=request.fps,
        frame_stats=frame_stats,
        anchors_payload=anchors_payload,
        required_anchors=list(params.anchors),
        bvh_summary=bvh_summary,
        require_lumen=bool(params.flows),
        visible_frames_by_anchor=visible_frames_by_anchor or None,
        extra={
            "sources_used": sorted(registry.used_sources),
            "credit_line": registry.credit_line(),
            "total_loaded_records": len(registry.records),
        },
    )
    assert_scene_qa_passed(qa)
    return SceneResult(anchors=anchors_payload, qa=qa)
