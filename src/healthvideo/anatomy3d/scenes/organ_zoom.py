"""Parametric organ zoom scene template (body -> organ -> optional histology & flows)."""
from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .. import (
    apply_smooth_shading,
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
    esophagus_narrowing_anchors_from_catalog,
    load_catalog_asset,
    mesh_centroid,
    recenter_object_origin,
    world_bbox,
)
from ..camera import (
    CameraSegment,
    build_beat_camera_segments,
    configure_camera_dof,
    evaluate_camera_position,
    export_projected_anchors,
    frame_bbox_camera_pos,
    resolve_scene_anchors,
    setup_log_zoom_camera,
    setup_netter_lighting,
    setup_netter_world,
)
from ..catalog import AssetCatalog, load_catalog
from ..histology import HISTOLOGY_BUILDERS, build_hepatic_lobule_interior
from ..materials import ORGAN_COLOR_SPECS, build_floor_shadow, get_material
from ..particles import (
    build_bvh_summary,
    build_curve_from_points,
    create_particle_stream,
    extract_vessel_centerline_auto,
    make_bead_mesh,
    validate_and_clamp_lumen,
)
from ..qa import assert_scene_qa_passed, composite_frames_off_white, evaluate_scene_qa
from . import SceneResult

if TYPE_CHECKING:
    from ..run import RenderInput, SceneParams

RES_X = 1920
RES_Y = 1080
TAA_SAMPLES = 32
_BODY_TIER_TOKENS: tuple[str, ...] = ("cơ thể", "toàn thân", "body", "whole body")


def _resolve_catalog_path(repo_root: Path) -> Path:
    candidate = repo_root / "profiles" / "anatomy3d.yaml"
    if candidate.is_file():
        return candidate
    return Path(__file__).resolve().parents[4] / "profiles" / "anatomy3d.yaml"


def _has_body_tier(params: SceneParams) -> bool:
    """Return True when the scene begins at full-body scale before zooming to organ(s)."""
    if len(params.beats) < 2 or params.beats[0].histology is not None:
        return False
    first_tier = params.beats[0].tier.lower()
    if any(tok in first_tier for tok in _BODY_TIER_TOKENS):
        return True
    macro_beats = [b for b in params.beats if b.histology is None]
    return len(macro_beats) >= 2


def _as_mesh_list(loaded: Any) -> list[Any]:
    if isinstance(loaded, dict):
        if "all" in loaded and isinstance(loaded["all"], list):
            return list(loaded["all"])
        out: list[Any] = []
        for val in loaded.values():
            if isinstance(val, list):
                out.extend(val)
            else:
                out.append(val)
        return out
    if isinstance(loaded, list):
        return list(loaded)
    return [loaded]


def _combined_centroid(objs: Sequence[Any]) -> Any:
    from mathutils import Vector

    total_pos = Vector((0.0, 0.0, 0.0))
    total_verts = 0
    for obj in objs:
        if obj.type != "MESH" or obj.data is None or not obj.data.vertices:
            continue
        n = len(obj.data.vertices)
        total_pos += mesh_centroid(obj) * n
        total_verts += n
    if total_verts > 0:
        return total_pos / total_verts
    bmin, bmax = world_bbox(objs)
    return (bmin + bmax) * 0.5


def _extract_world_verts(objs: Sequence[Any]) -> list[tuple[float, float, float]]:
    verts: list[tuple[float, float, float]] = []
    for obj in objs:
        if obj.type != "MESH" or obj.data is None:
            continue
        mw = obj.matrix_world
        for v in obj.data.vertices:
            vw = mw @ v.co
            verts.append((vw.x, vw.y, vw.z))
    return verts


def _register_kidney_sub_anchors(
    world_anchors: dict[str, Any],
    buckets: dict[str, list[Any]],
    organ_key: str,
) -> None:
    suffix = "l" if organ_key == "kidney_left" else "r"
    cortex_objs = buckets.get("cortex") or buckets.get("outer_cortex") or buckets.get("all", [])
    pyramid_objs = buckets.get("renal_pyramid") or buckets.get("medulla") or buckets.get("all", [])
    pelvis_objs = buckets.get("renal_pelvis") or buckets.get("hilum") or buckets.get("all", [])
    if cortex_objs:
        world_anchors[f"kidney_cortex_{suffix}"] = _combined_centroid(cortex_objs)
    if pyramid_objs:
        world_anchors[f"kidney_pyramid_{suffix}"] = _combined_centroid(pyramid_objs)
    if pelvis_objs:
        world_anchors[f"kidney_pelvis_{suffix}"] = _combined_centroid(pelvis_objs)


def _animate_dissolve_alpha(
    sock: Any,
    dissolve_start: int,
    dissolve_end: int,
    hist_end: int,
    total_frames: int,
    *,
    has_post_macro: bool,
) -> None:
    """Animate translucent hero dissolve shell from alpha=1.0 to 0.0 across histology entry."""
    span = max(1, dissolve_end - dissolve_start)
    keyframe_socket(sock, 1.0, 1)
    keyframe_socket(sock, 1.0, dissolve_start)
    for step in range(1, span):
        fr = dissolve_start + step
        val = max(0.0, 1.0 - step / span)
        keyframe_socket(sock, val, fr)
    keyframe_socket(sock, 0.0, dissolve_end)
    if has_post_macro and hist_end < total_frames:
        re_start = max(dissolve_end, hist_end - 2)
        re_end = min(total_frames, hist_end + 2)
        keyframe_socket(sock, 0.0, re_start)
        keyframe_socket(sock, 1.0, re_end)
        keyframe_socket(sock, 1.0, total_frames)
    else:
        keyframe_socket(sock, 0.0, total_frames)


def build(
    request: RenderInput,
    work_dir: Path,
    render_frames: Callable[[Iterable[int]], None],
) -> SceneResult:
    """Build and render the parametric `organ_zoom` template scene."""
    import bpy
    from mathutils import Vector

    _ = work_dir
    if request.params is None:
        raise ValueError("organ_zoom requires request.params")
    if request.fps != 30:
        raise ValueError(f"organ_zoom requires fps=30, got {request.fps}")
    params = request.params
    if len(params.organs) < 1:
        raise ValueError("organ_zoom requires at least one organ in params.organs")

    total_frames = max(request.frames)
    catalog: AssetCatalog = load_catalog(_resolve_catalog_path(request.repo_root))

    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = configure_eevee_scene(
        total_frames=total_frames,
        fps=request.fps,
        res_x=RES_X,
        res_y=RES_Y,
        taa_samples=TAA_SAMPLES,
        film_transparent=True,
    )

    col_body = ensure_collection("01_BodyShell")
    col_skel = ensure_collection("02_Skeleton")
    col_organs = ensure_collection("03_Organs")
    col_vessels = ensure_collection("04_Vessels")
    col_particles = ensure_collection("05_Particles")
    col_studio = ensure_collection("06_Studio")
    col_micro = ensure_collection("07_MicroHistology")

    registry = AssetRegistry(
        zanat_dir=request.asset_root / "z-anatomy",
        bp3d_dir=request.asset_root / "bodyparts3d",
        bp3d_obj_dir=request.asset_root / "bodyparts3d" / "obj" / "isa_BP3D_4.0_obj_99",
        hubmap_dir=request.asset_root / "hubmap",
        fps=request.fps,
        catalog=catalog,
    )

    # 1. Contextual body shell (Z-Anatomy skin + skeleton) when full-body tier is present
    has_body_tier = _has_body_tier(params)
    body_objs: list[Any] = []
    body_fade_socks: list[tuple[Any, float]] = []
    body_bmin = Vector((-0.34, -0.15, 0.0))
    body_bmax = Vector((0.34, 0.15, 1.71))

    if has_body_tier:
        body_shell = load_catalog_asset(registry, catalog, "skin", col_body, prefix="GEO-body_glass")
        mat_skin, s_skin = get_material("skin_glass", "MAT-body_glass")
        assign_material(body_shell, mat_skin)
        recenter_object_origin(body_shell)
        floor_shadow, sock_floor_alpha = build_floor_shadow(col_body, z_floor=-0.002)

        skel_dict = load_catalog_asset(registry, catalog, "skeleton", col_skel)
        skel_list = _as_mesh_list(skel_dict)
        skel_obj = join_objects(skel_list, "GEO-skeleton", col_skel, merge_dist=0.0)
        mat_skel, s_skel = get_material(
            "bone",
            "MAT-skeleton",
            alpha=0.24,
            render_method="BLENDED",
            backface_culling=False,
            transparency_overlap=True,
        )
        assign_material(skel_obj, mat_skel)
        recenter_object_origin(skel_obj)

        body_bmin, body_bmax = world_bbox([body_shell])
        body_objs.extend([body_shell, floor_shadow, skel_obj])
        body_fade_socks.append((s_skin["alpha"], 1.0))
        body_fade_socks.append((sock_floor_alpha, 1.0))
        body_fade_socks.append((s_skel["alpha"], 0.24))

    # 2. Load organs (organs[0] is hero)
    hist_hits = [(idx, b) for idx, b in enumerate(params.beats) if b.histology is not None]
    has_histology = bool(hist_hits)

    hero_objs: list[Any] = []
    hero_translucent_objs: list[Any] = []
    hero_trans_socks: list[Any] = []
    hero_rim_socks: list[Any] = []
    kidney_rim_socks: list[Any] = []
    non_hero_organ_objs: list[Any] = []
    focus_vessel_objs: list[Any] = []
    all_organ_objs: list[Any] = []
    world_anchors: dict[str, Any] = {}

    for idx, organ_key in enumerate(params.organs):
        asset = catalog.require(organ_key)
        is_hero = idx == 0

        if organ_key == "liver":
            obj = load_catalog_asset(
                registry, catalog, "liver", col_organs, fuse_liver=True, prefix="GEO-bp3d_liver"
            )
            mat_liv, s_liv = get_material(
                "liver",
                "MAT-bp3d_liver",
                alpha=1.0,
                render_method="DITHERED",
                backface_culling=False,
                transparency_overlap=True,
            )
            assign_material(obj, mat_liv)
            objs_this = [obj]
            if is_hero and "rim_mul" in s_liv:
                hero_rim_socks.append(s_liv["rim_mul"])

            if is_hero and has_histology:
                trans_obj = bpy.data.objects.new("GEO-bp3d_liver_translucent", obj.data.copy())
                col_organs.objects.link(trans_obj)
                apply_smooth_shading(trans_obj)
                mat_trans, s_trans = get_material(
                    "liver",
                    "MAT-bp3d_liver_trans",
                    alpha=1.0,
                    render_method="BLENDED",
                    backface_culling=False,
                    transparency_overlap=True,
                )
                assign_material(trans_obj, mat_trans)
                recenter_object_origin(trans_obj)
                hero_translucent_objs.append(trans_obj)
                hero_trans_socks.append(s_trans["alpha"])
                if "rim_mul" in s_trans:
                    hero_rim_socks.append(s_trans["rim_mul"])

            if "gallbladder" not in params.organs and "gallbladder" in catalog.assets:
                gb_loaded = load_catalog_asset(registry, catalog, "gallbladder", col_organs)
                gb_raw = _as_mesh_list(gb_loaded)
                if gb_raw:
                    gb_obj = (
                        gb_raw[0]
                        if len(gb_raw) == 1
                        else join_objects(gb_raw, "GEO-gallbladder", col_organs, merge_dist=0.0)
                    )
                    mat_gb, _ = get_material(
                        "gallbladder",
                        "MAT-bp3d_gallbladder",
                        alpha=0.96,
                        render_method="BLENDED",
                        backface_culling=False,
                        transparency_overlap=True,
                    )
                    assign_material(gb_obj, mat_gb)
                    recenter_object_origin(gb_obj)
                    non_hero_organ_objs.append(gb_obj)
                    all_organ_objs.append(gb_obj)

            if has_body_tier and "diaphragm" not in params.organs and "diaphragm" in catalog.assets:
                di_loaded = load_catalog_asset(registry, catalog, "diaphragm", col_organs)
                di_raw = _as_mesh_list(di_loaded)
                if di_raw:
                    di_obj = (
                        di_raw[0]
                        if len(di_raw) == 1
                        else join_objects(di_raw, "GEO-diaphragm", col_organs, merge_dist=0.0)
                    )
                    mat_di, s_di = get_material(
                        "diaphragm",
                        "MAT-bp3d_diaphragm",
                        alpha=0.12,
                        render_method="BLENDED",
                        backface_culling=False,
                        transparency_overlap=True,
                    )
                    assign_material(di_obj, mat_di)
                    recenter_object_origin(di_obj)
                    body_objs.append(di_obj)
                    body_fade_socks.append((s_di["alpha"], 0.12))

        elif organ_key in ("kidney_left", "kidney_right") or asset.source == "hubmap":
            buckets = load_catalog_asset(
                registry, catalog, organ_key, col_organs, prefix=f"HuBMAP_{organ_key}"
            )
            objs_this = list(buckets["all"])
            mat_k, s_k = get_material(
                asset.material,
                f"MAT-{organ_key}_outer",
                alpha=1.0,
                render_method="DITHERED",
                backface_culling=False,
                transparency_overlap=True,
                rim_rgb=ORGAN_COLOR_SPECS["kidney_cortex"]["rim_rgb"],
            )
            mat_hilum, _ = get_material(
                "fat",
                f"MAT-{organ_key}_hilum",
                alpha=1.0,
                render_method="DITHERED",
                backface_culling=False,
                transparency_overlap=True,
            )
            hilum_set = set(buckets.get("hilum", []))
            for ko in objs_this:
                assign_material(ko, mat_hilum if ko in hilum_set else mat_k)
            if "rim_mul" in s_k:
                kidney_rim_socks.append(s_k["rim_mul"])
            if organ_key in ("kidney_left", "kidney_right"):
                _register_kidney_sub_anchors(world_anchors, buckets, organ_key)
                if "renal_pelvis" in catalog.assets:
                    side_filter = "left" if organ_key == "kidney_left" else "right"
                    rp_loaded = load_catalog_asset(
                        registry, catalog, "renal_pelvis", col_organs, side_filter=side_filter
                    )
                    rp_list = _as_mesh_list(rp_loaded)
                    if rp_list:
                        mat_rp, _ = get_material(
                            "renal_pelvis",
                            f"MAT-{organ_key}_pelvis",
                            alpha=1.0,
                            render_method="DITHERED",
                            backface_culling=False,
                            transparency_overlap=True,
                        )
                        for rpo in rp_list:
                            assign_material(rpo, mat_rp)
                        objs_this.extend(rp_list)
            if is_hero and has_histology:
                mat_kt, s_kt = get_material(
                    asset.material,
                    f"MAT-{organ_key}_trans",
                    alpha=1.0,
                    render_method="BLENDED",
                    backface_culling=False,
                    transparency_overlap=True,
                )
                for ko in objs_this:
                    t_ko = bpy.data.objects.new(f"{ko.name}_translucent", ko.data.copy())
                    col_organs.objects.link(t_ko)
                    apply_smooth_shading(t_ko)
                    assign_material(t_ko, mat_kt)
                    recenter_object_origin(t_ko)
                    hero_translucent_objs.append(t_ko)
                hero_trans_socks.append(s_kt["alpha"])

        else:
            loaded = load_catalog_asset(registry, catalog, organ_key, col_organs)
            raw_list = _as_mesh_list(loaded)
            obj = (
                raw_list[0]
                if len(raw_list) == 1
                else join_objects(raw_list, f"GEO-{organ_key}", col_organs, merge_dist=0.0)
            )
            spec = ORGAN_COLOR_SPECS.get(asset.material, {})
            spec_alpha = float(spec.get("alpha", 1.0))
            if asset.material in ("artery", "vein", "portal_vein", "heart"):
                mat_o, _ = get_material(
                    asset.material,
                    f"MAT-{organ_key}",
                    render_method="BLENDED",
                    backface_culling=False,
                    transparency_overlap=True,
                )
                assign_material(obj, mat_o)
                recenter_object_origin(obj)
            elif not is_hero and spec_alpha < 0.999:
                mat_o, _ = get_material(
                    asset.material,
                    f"MAT-{organ_key}",
                    alpha=spec_alpha,
                    render_method="BLENDED",
                    backface_culling=False,
                    transparency_overlap=True,
                )
                assign_material(obj, mat_o)
                recenter_object_origin(obj)
            else:
                mat_o, _ = get_material(
                    asset.material,
                    f"MAT-{organ_key}",
                    alpha=1.0,
                    render_method="DITHERED",
                    backface_culling=False,
                    transparency_overlap=True,
                )
                assign_material(obj, mat_o)
            objs_this = [obj]

            if organ_key == "esophagus":
                esoph_verts = _extract_world_verts(objs_this)
                narrow_map = esophagus_narrowing_anchors_from_catalog(
                    request.asset_root,
                    catalog,
                    esophagus_verts=esoph_verts,
                )
                for n_key, pt in narrow_map.items():
                    world_anchors[n_key] = Vector(pt)

            if is_hero and has_histology:
                trans_obj = bpy.data.objects.new(f"GEO-{organ_key}_translucent", obj.data.copy())
                col_organs.objects.link(trans_obj)
                apply_smooth_shading(trans_obj)
                mat_trans, s_trans = get_material(
                    asset.material,
                    f"MAT-{organ_key}_trans",
                    alpha=1.0,
                    render_method="BLENDED",
                    backface_culling=False,
                    transparency_overlap=True,
                )
                assign_material(trans_obj, mat_trans)
                recenter_object_origin(trans_obj)
                hero_translucent_objs.append(trans_obj)
                hero_trans_socks.append(s_trans["alpha"])

        world_anchors[organ_key] = _combined_centroid(objs_this)
        all_organ_objs.extend(objs_this)
        if is_hero:
            hero_objs.extend(objs_this)
        else:
            non_hero_organ_objs.extend(objs_this)
            if asset.material in ("artery", "vein", "portal_vein"):
                focus_vessel_objs.extend(objs_this)

    hero_bmin, hero_bmax = world_bbox(hero_objs)
    hero_center = _combined_centroid(hero_objs)
    organ_bmin, organ_bmax = world_bbox(all_organ_objs)

    # 3. Optional histology beat (e.g. hepatic_lobule)
    hist_window: tuple[int, int] | None = None
    micro_vis_window: tuple[int, int] | None = None
    p_micro: Any | None = None
    micro_stage: Any | None = None
    micro_local_anchors: dict[str, Any] = {}
    has_post_macro = False
    has_closing_macro = False
    early_micro_entry = False
    dissolve_end = 1
    micro_arrive = 1
    ret_start = total_frames
    ret_re_end = total_frames

    if hist_hits:
        hist_idx, hist_beat = hist_hits[0]
        hs = int(hist_beat.frame)
        he = int(params.beats[hist_idx + 1].frame) - 1 if hist_idx + 1 < len(params.beats) else total_frames
        has_post_macro = hist_idx + 1 < len(params.beats)
        prev_frame = int(params.beats[hist_idx - 1].frame) if hist_idx > 0 else 1
        span_prev = hs - prev_frame
        early_micro_entry = (hist_idx > 0) and (total_frames >= 120) and (span_prev >= 60)
        has_closing_macro = (
            (not has_post_macro)
            and len(params.organs) >= 2
            and (total_frames - hs) >= 75
            and len(params.beats) >= 2
        )

        glycogen_win: tuple[int, int] | None = None
        entry_scale_win: tuple[int, int] | None = None

        if early_micro_entry:
            dissolve_start = max(prev_frame + 4, prev_frame + round(span_prev * 0.10))
            dissolve_end = max(dissolve_start + 8, prev_frame + round(span_prev * 0.28))
            micro_arrive = max(dissolve_end + 1, prev_frame + round(span_prev * 0.30))
            g_s = max(dissolve_start + 6, prev_frame + round(span_prev * 0.24))
            g_e = max(g_s + 12, prev_frame + round(span_prev * 0.52))
            glycogen_win = (g_s, g_e)
            entry_scale_win = (dissolve_start, micro_arrive)
        else:
            fade_lead = min(2, max(1, span_prev // 3)) if hs > 1 else 0
            dissolve_start = max(1, hs - fade_lead)
            dissolve_end = min(he, hs + 1) if (he - hs) >= 2 else hs
            micro_arrive = dissolve_end

        if has_closing_macro:
            ret_start = max(hs + 36, total_frames - 76)
            ret_re_end = min(total_frames, ret_start + 16)
            hist_window = (dissolve_start, ret_start)
            micro_vis_end = max(dissolve_end, ret_re_end - 1)
        else:
            hist_window = (hs, he)
            micro_vis_end = min(total_frames, he + 2) if has_post_macro else he
        micro_vis_window = (dissolve_start, micro_vis_end)

        p_micro = Vector(
            (
                hero_center.x,
                hero_bmin.y + 0.35 * (hero_bmax.y - hero_bmin.y),
                hero_center.z,
            )
        )

        hist_key = hist_beat.histology or "hepatic_lobule"
        if hist_key == "hepatic_lobule":
            micro_stage, _micro_objs, micro_local_anchors = build_hepatic_lobule_interior(
                col_micro,
                p_micro=p_micro,
                total_frames=total_frames,
                visible_window=micro_vis_window,
                glycogen_mode=hist_beat.glycogen or "deplete",
                scale_to_window=True,
                glycogen_window=glycogen_win,
                entry_scale_window=entry_scale_win,
            )
        elif hist_key in HISTOLOGY_BUILDERS:
            mat_fas, _ = get_material("skeletal_muscle", "MAT-micro_fascicle", alpha=1.0, render_method="DITHERED")
            mat_peri, _ = get_material("tendon", "MAT-micro_perimysium", alpha=1.0, render_method="DITHERED")
            mat_prot, _ = get_material("protein_chain", "MAT-micro_protein", alpha=1.0, render_method="DITHERED")
            mat_ami, _ = get_material("amino_acid", "MAT-micro_amino", alpha=1.0, render_method="DITHERED")
            _m_objs, m_anchors = HISTOLOGY_BUILDERS[hist_key](
                col_micro,
                hero_center,
                p_micro.y,
                mat_fas,
                mat_peri,
                mat_prot,
                mat_ami,
                total_frames=total_frames,
                visible_window=micro_vis_window,
            )
            world_anchors.update(m_anchors)
        else:
            raise ValueError(f"Unsupported histology type in organ_zoom: {hist_key!r}")

    # 4. Optional particle flows along vessels (100% BVHTree lumen validated)
    vessel_objs: list[Any] = []
    vessel_fade_socks: list[Any] = []
    flow_beads: list[Any] = []
    bvh_reports: list[dict[str, Any]] = []
    hide_wins = [micro_vis_window] if micro_vis_window is not None else None

    for f_idx, flow in enumerate(params.flows):
        v_asset = catalog.require(flow.vessel)
        loaded_v = load_catalog_asset(registry, catalog, flow.vessel, col_vessels)
        v_list = _as_mesh_list(loaded_v)
        mat_v, s_v = get_material(
            v_asset.material,
            f"MAT-flow_vessel_{f_idx}_{flow.vessel}",
            render_method="BLENDED",
            backface_culling=False,
            transparency_overlap=True,
        )
        for vo in v_list:
            assign_material(vo, mat_v)
            recenter_object_origin(vo)
        vessel_objs.extend(v_list)
        vessel_fade_socks.append(s_v["alpha"])

        raw_pts = extract_vessel_centerline_auto(v_list)
        rep = validate_and_clamp_lumen(
            curve_name=f"CRV-{flow.vessel}_{f_idx}",
            pts=raw_pts,
            vessel_objs=v_list,
            organ_objs=all_organ_objs,
            max_dist_m=0.020,
            clamp_outside=True,
            inward_margin_m=0.0012,
            raise_on_exceed=True,
        )
        clamped_pts = rep["points"]
        bvh_reports.append(rep)
        crv_obj = build_curve_from_points(f"CRV-{flow.vessel}_{f_idx}", clamped_pts, col_particles)

        mid_pt = clamped_pts[len(clamped_pts) // 2]
        world_anchors.setdefault(flow.vessel, mid_pt)
        if "amino_acid" in flow.particles:
            world_anchors.setdefault("amino_stream", mid_pt)

        for p_key in flow.particles:
            mat_p, _ = get_material(p_key, f"MAT-ptl_{f_idx}_{p_key}")
            me_p = make_bead_mesh(f"MESH-ptl_{f_idx}_{p_key}", mat_p, subdivisions=2)
            flow_beads.extend(
                create_particle_stream(
                    f"{flow.vessel}_{f_idx}_{p_key}",
                    crv_obj,
                    me_p,
                    col_particles,
                    total_frames,
                    n_beads=10,
                    bead_radius=0.0028,
                    active_windows=[(int(flow.frame), total_frames, 1.0)],
                    travel_frames=max(24, min(84, total_frames)),
                    hide_windows=hide_wins,
                )
            )

    bvh_summary = build_bvh_summary(bvh_reports) if bvh_reports else None

    # 5. Visibility & shader animations across macro <-> histology
    macro_indices = [i for i, b in enumerate(params.beats) if b.histology is None]
    return_macro = has_post_macro or has_closing_macro
    if hist_window is not None and micro_vis_window is not None:
        hs, he = hist_window
        d_start, m_end = micro_vis_window
        d_end = dissolve_end if early_micro_entry else (min(he, hs + 1) if (he - hs) >= 2 else hs)
        macro_ctx_windows: list[tuple[int, int]] = []
        if d_start > 1:
            macro_ctx_windows.append((1, d_start - 1))
        if return_macro and m_end < total_frames:
            macro_ctx_windows.append((m_end + 1, total_frames))

        if macro_ctx_windows:
            keyframe_hide_window(hero_objs, macro_ctx_windows, total_frames)
            keyframe_hide_window(non_hero_organ_objs + vessel_objs, macro_ctx_windows, total_frames)
        else:
            keyframe_hide_window(hero_objs + non_hero_organ_objs + vessel_objs, [], total_frames)

        # Dissolve shell visible during entry (and exit if post-macro / closing macro beat exists)
        re_exit_end = m_end if has_closing_macro else min(total_frames, he + 2)
        re_exit_start = ret_start if has_closing_macro else max(d_end + 1, he - 2)
        trans_windows: list[tuple[int, int]] = [(d_start, d_end)]
        if return_macro and re_exit_start <= total_frames:
            trans_windows.append((max(d_end + 1, re_exit_start), min(total_frames, re_exit_end)))
        keyframe_hide_window(hero_translucent_objs, trans_windows, total_frames)

        for sock in hero_trans_socks:
            if has_closing_macro:
                span = max(1, d_end - d_start)
                keyframe_socket(sock, 1.0, 1)
                keyframe_socket(sock, 1.0, d_start)
                for step in range(1, span):
                    keyframe_socket(sock, max(0.0, 1.0 - step / span), d_start + step)
                keyframe_socket(sock, 0.0, d_end)
                keyframe_socket(sock, 0.0, re_exit_start)
                keyframe_socket(sock, 1.0, re_exit_end)
                keyframe_socket(sock, 1.0, total_frames)
            else:
                _animate_dissolve_alpha(
                    sock,
                    d_start,
                    d_end,
                    he,
                    total_frames,
                    has_post_macro=has_post_macro,
                )

        if has_closing_macro:
            for rs in hero_rim_socks:
                keyframe_socket(rs, 0.0, 1)
                keyframe_socket(rs, 0.0, max(1, re_exit_start - 4))
                keyframe_socket(rs, 0.42, min(total_frames, re_exit_end))
                keyframe_socket(rs, 0.42, total_frames)
            for ks in kidney_rim_socks:
                keyframe_socket(ks, 0.0, 1)
                keyframe_socket(ks, 0.0, re_exit_start)
                keyframe_socket(ks, 0.28, min(total_frames, re_exit_end + 4))
                keyframe_socket(ks, 0.28, total_frames)

        # Fade body shell + skeleton before close-up organ / histology
        if body_objs:
            organ_beat_fr = int(params.beats[1].frame) if len(params.beats) >= 2 else d_start
            body_hide_fr = min(d_start, organ_beat_fr)
            body_fade_start = max(1, body_hide_fr - 3)
            body_wins: list[tuple[int, int]] = [(1, max(1, body_hide_fr - 1))]
            if has_post_macro and m_end < total_frames:
                body_wins.append((m_end + 1, total_frames))
            keyframe_hide_window(body_objs, body_wins, total_frames)
            for sock, base_a in body_fade_socks:
                keyframe_socket(sock, base_a, 1)
                keyframe_socket(sock, base_a, body_fade_start)
                keyframe_socket(sock, 0.0, body_hide_fr)
                keyframe_socket(sock, 0.0, total_frames)

        for sock in vessel_fade_socks:
            keyframe_socket(sock, 1.0, 1)
            keyframe_socket(sock, 1.0, max(1, d_start - 2))
            keyframe_socket(sock, 0.0, d_start)
            keyframe_socket(sock, 0.0, total_frames)

        if flow_beads:
            flow_wins: list[tuple[int, int]] = []
            if d_start > 1:
                flow_wins.append((1, d_start - 1))
            if return_macro and m_end < total_frames:
                flow_wins.append((m_end + 1, total_frames))
            keyframe_hide_window(flow_beads, flow_wins, total_frames)

    elif has_body_tier and body_objs:
        if len(macro_indices) >= 3:
            organ_beat_fr = int(params.beats[macro_indices[1]].frame)
            focus_beat_fr = int(params.beats[macro_indices[-1]].frame)
            fade_s = max(1, organ_beat_fr - 4)
            for sock, base_a in body_fade_socks[:2]:
                keyframe_socket(sock, base_a, 1)
                keyframe_socket(sock, base_a, fade_s)
                keyframe_socket(sock, 0.0, organ_beat_fr)
                keyframe_socket(sock, 0.0, total_frames)
            keyframe_hide_window(body_objs[:2], [(1, max(1, organ_beat_fr - 1))], total_frames)

            skel_sock, skel_base = body_fade_socks[2]
            focus_fade_s = max(organ_beat_fr, focus_beat_fr - 4)
            keyframe_socket(skel_sock, skel_base, 1)
            keyframe_socket(skel_sock, skel_base, fade_s)
            keyframe_socket(skel_sock, 0.08, organ_beat_fr)
            if focus_fade_s > organ_beat_fr:
                keyframe_socket(skel_sock, 0.08, focus_fade_s)
            keyframe_socket(skel_sock, 0.0, focus_beat_fr)
            keyframe_socket(skel_sock, 0.0, total_frames)
            keyframe_hide_window([body_objs[2]], [(1, max(1, focus_beat_fr - 1))], total_frames)
        else:
            # Fade body glass cleanly when zooming into close-up organ
            organ_beat_fr = int(params.beats[1].frame)
            fade_s = max(1, organ_beat_fr - 4)
            for sock, base_a in body_fade_socks:
                target_a = 0.0 if sock is body_fade_socks[0][0] else base_a * 0.45
                keyframe_socket(sock, base_a, 1)
                keyframe_socket(sock, base_a, fade_s)
                keyframe_socket(sock, target_a, organ_beat_fr)
                keyframe_socket(sock, target_a, total_frames)
            # Hide skin glass & floor shadow completely during close-up organ beat
            keyframe_hide_window(body_objs[:2], [(1, max(1, organ_beat_fr))], total_frames)

    # 6. Camera (continuous log-zoom driven by params.beats, optional LAO/elevation view)
    view_az = params.view.azimuth_deg if params.view is not None else 0.0
    view_el = params.view.elevation_deg if params.view is not None else 0.0
    is_oblique = view_az != 0.0 or view_el != 0.0

    organ_y_pivot = 0.5 * (organ_bmin.y + organ_bmax.y)
    if has_body_tier and len(macro_indices) >= 3:
        focus_objs = hero_objs + focus_vessel_objs if focus_vessel_objs else hero_objs
        focus_bmin, focus_bmax = world_bbox(focus_objs)
        focus_cam_pos = frame_bbox_camera_pos(
            focus_bmin,
            focus_bmax,
            fill=0.68,
            min_dist=0.22,
            azimuth_deg=view_az,
            elevation_deg=view_el,
        )
        focus_y_pivot = 0.5 * (focus_bmin.y + focus_bmax.y)
        thorax_cam_pos = frame_bbox_camera_pos(
            organ_bmin,
            organ_bmax,
            fill=0.56,
            min_dist=0.26,
            azimuth_deg=view_az,
            elevation_deg=view_el,
        )
        organ_cam_pos = thorax_cam_pos
    else:
        organ_cam_pos = frame_bbox_camera_pos(
            organ_bmin,
            organ_bmax,
            fill=0.60,
            min_dist=0.22,
            azimuth_deg=view_az,
            elevation_deg=view_el,
        )
        focus_cam_pos = organ_cam_pos
        focus_y_pivot = organ_y_pivot
        thorax_cam_pos = organ_cam_pos

    tier_positions: dict[str, Any] = {}

    for idx, beat in enumerate(params.beats):
        if beat.histology is not None and p_micro is not None:
            tier_positions[beat.tier] = ((p_micro.x, p_micro.y - 0.103, p_micro.z), p_micro.y, True)
        elif idx == 0 and has_body_tier:
            body_cam_pos = frame_bbox_camera_pos(
                body_bmin,
                body_bmax,
                fill=0.72,
                min_dist=0.50,
                azimuth_deg=view_az,
                elevation_deg=view_el,
            )
            body_y_pivot = 0.5 * (body_bmin.y + body_bmax.y) if is_oblique else 0.0
            tier_positions[beat.tier] = (body_cam_pos, body_y_pivot, False)
        elif has_body_tier and len(macro_indices) >= 3:
            if idx == macro_indices[-1]:
                tier_positions[beat.tier] = (focus_cam_pos, focus_y_pivot, True)
            else:
                tier_positions[beat.tier] = (thorax_cam_pos, organ_y_pivot, True)
        else:
            tier_positions[beat.tier] = (organ_cam_pos, organ_y_pivot, True)

    if early_micro_entry and p_micro is not None:
        b0_fr = int(params.beats[0].frame)
        b1_fr = int(params.beats[1].frame)
        hold0 = b0_fr + int((b1_fr - b0_fr) * 0.35)
        body_pos, body_piv, _ = tier_positions[params.beats[0].tier]
        hero_only_pos = frame_bbox_camera_pos(
            hero_bmin,
            hero_bmax,
            fill=0.62,
            min_dist=0.22,
            azimuth_deg=view_az,
            elevation_deg=view_el,
        )
        hero_y_piv = 0.5 * (hero_bmin.y + hero_bmax.y)
        micro_pos = (p_micro.x, p_micro.y - 0.103, p_micro.z)
        micro_drift_pos = (p_micro.x, p_micro.y - 0.095, p_micro.z)
        cam_segments = [
            CameraSegment(b0_fr, hold0, body_pos, body_pos, body_piv, False, body_piv),
            CameraSegment(hold0, b1_fr, body_pos, hero_only_pos, hero_y_piv, True, body_piv),
            CameraSegment(b1_fr, dissolve_start, hero_only_pos, hero_only_pos, hero_y_piv, False, hero_y_piv),
            CameraSegment(dissolve_start, micro_arrive, hero_only_pos, micro_pos, p_micro.y, True, hero_y_piv),
        ]
        if has_closing_macro:
            pull_out_end = min(total_frames, ret_start + 36)
            organ_pull_pos = (
                organ_cam_pos[0],
                organ_cam_pos[1] - 0.06,
                organ_cam_pos[2],
            )
            cam_segments.extend([
                CameraSegment(micro_arrive, ret_start, micro_pos, micro_drift_pos, p_micro.y, False, p_micro.y),
                CameraSegment(ret_start, pull_out_end, micro_drift_pos, organ_cam_pos, organ_y_pivot, True, p_micro.y),
                CameraSegment(pull_out_end, total_frames, organ_cam_pos, organ_pull_pos, organ_y_pivot, False, organ_y_pivot),
            ])
        else:
            cam_segments.append(
                CameraSegment(micro_arrive, total_frames, micro_pos, micro_drift_pos, p_micro.y, False, p_micro.y)
            )
    else:
        cam_segments = build_beat_camera_segments(params.beats, tier_positions, total_frames)
    cam = setup_log_zoom_camera(
        col_studio,
        cam_segments,
        total_frames,
        lens=45.0,
        azimuth_deg=view_az,
        elevation_deg=view_el,
    )

    # 7. World, Netter lighting, and histology-window DOF
    setup_netter_world()
    lights = setup_netter_lighting(
        col_studio,
        target=tuple(hero_center),
        micro_target=tuple(p_micro) if p_micro is not None else None,
        micro_window=micro_vis_window,
        total_frames=total_frames,
    )

    if "micro_key" in lights:
        mk = lights["micro_key"].data
        if hasattr(mk, "spread"):
            mk.spread = math.radians(62.0)
        if not return_macro:
            mk.energy = 1.8
            mk.keyframe_insert("energy", frame=total_frames)

    if hist_window is not None and p_micro is not None:
        hs, he = hist_window
        d_start = micro_vis_window[0] if micro_vis_window is not None else hs
        dim_peak = dissolve_end if early_micro_entry else min(total_frames, hs + 1)
        restore_end = ret_re_end if has_closing_macro else total_frames
        for lkey, base_en in (("key", 115.0), ("fill", 42.0), ("rim", 38.0)):
            ld = lights[lkey].data
            for fr, mult in (
                (1, 1.0),
                (max(1, d_start - 1), 1.0),
                (min(total_frames, dim_peak), 0.35),
                (he, 0.35),
                (restore_end, 1.0 if return_macro else 0.35),
                (total_frames, 1.0 if return_macro else 0.35),
            ):
                ld.energy = base_en * mult
                ld.keyframe_insert("energy", frame=fr)

        focus_y = p_micro.y - 0.002
        dof_start = micro_arrive if early_micro_entry else d_start
        dof_end = ret_start if has_closing_macro else he
        focus_frames = sorted({1, d_start, dof_start, min(total_frames, (dof_start + dof_end) // 2), dof_end, total_frames})
        if is_oblique:
            focus_kf = [
                (
                    fr,
                    max(
                        0.02,
                        (
                            Vector(
                                evaluate_camera_position(
                                    fr,
                                    cam_segments,
                                    azimuth_deg=view_az,
                                    elevation_deg=view_el,
                                )
                            )
                            - p_micro
                        ).length,
                    ),
                )
                for fr in focus_frames
            ]
        else:
            focus_kf = [
                (fr, max(0.02, abs(evaluate_camera_position(fr, cam_segments)[1] - focus_y)))
                for fr in focus_frames
            ]
        fstop_kf = [
            (1, 16.0),
            (max(1, d_start), 16.0),
            (min(dof_end, dof_start + 1), 2.0),
            (max(dof_start, dof_end - 1), 2.0),
            (min(total_frames, restore_end), 16.0 if return_macro else 2.0),
            (total_frames, 16.0 if return_macro else 2.0),
        ]
        configure_camera_dof(
            cam,
            focus_kf,
            fstop_kf,
            active_windows=[(dof_start, dof_end)],
            total_frames=total_frames,
        )

    scene.render.resolution_percentage = request.resolution_percentage

    # 8. Export projected anchors at canonical 1920x1080 coordinates
    local_groups = [(micro_stage, micro_local_anchors)] if micro_stage is not None else None
    filtered_world, filtered_local = resolve_scene_anchors(
        params.anchors,
        world_map=world_anchors,
        local_anchor_groups=local_groups,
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

    visible_frames_by_anchor: dict[str, set[int]] | None = None
    if hist_window is not None:
        all_frames_set = set(range(1, total_frames + 1))
        micro_frames = set(range(hist_window[0], hist_window[1] + 1))
        macro_frames = all_frames_set - micro_frames
        visible_frames_by_anchor = {}
        for anchor in params.anchors:
            if anchor.startswith("micro_"):
                visible_frames_by_anchor[anchor] = micro_frames
            elif macro_frames:
                visible_frames_by_anchor[anchor] = macro_frames

    # 9. Render, composite onto #F7F4EC, and run mandatory QA gates
    scene.frame_set(1)
    enforce_fps(scene, request.fps)
    render_frames(request.frames)

    frame_stats = composite_frames_off_white(request.out_dir, request.frames)
    qa = evaluate_scene_qa(
        expected_frames=request.frames,
        out_dir=request.out_dir,
        fps=request.fps,
        frame_stats=frame_stats,
        anchors_payload=anchors_payload,
        required_anchors=params.anchors,
        bvh_summary=bvh_summary,
        require_lumen=bool(params.flows),
        visible_frames_by_anchor=visible_frames_by_anchor,
        extra={
            "credit_line": registry.credit_line(),
            "sources_used": sorted(registry.used_sources),
        },
    )
    assert_scene_qa_passed(qa)
    return SceneResult(anchors=anchors_payload, qa=qa)
