"""Parametric organ cutaway scene template (solid/HuBMAP organ coronal cutaway + translucent context)."""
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
    esophagus_narrowing_anchors_from_catalog,
    load_catalog_asset,
    mesh_centroid,
    recenter_object_origin,
    trim_mesh_below_z,
    world_bbox,
)
from ..camera import (
    aim_at,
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
from ..cutaway import build_hubmap_kidney_cutaway, build_solid_organ_cutaway
from ..materials import (
    ORGAN_COLOR_SPECS,
    build_floor_shadow,
    get_material,
    make_kidney_cutaway_materials,
    make_muscle_cut_face_mat,
    make_netter_organ_mat,
)
from ..particles import (
    build_bvh_summary,
    build_curve_from_points,
    create_particle_stream,
    extract_vessel_centerline_auto,
    make_bead_mesh,
    offset_centerline_points,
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
    """Return True when multi-beat zoom starts at full-body context before the cutaway organ."""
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


def _register_esophagus_narrowing_anchors(
    world_anchors: dict[str, Any],
    objs: Sequence[Any],
    asset_root: Path,
    catalog: AssetCatalog,
) -> None:
    from mathutils import Vector

    narrow_map = esophagus_narrowing_anchors_from_catalog(
        asset_root,
        catalog,
        esophagus_verts=_extract_world_verts(objs),
    )
    for n_key, pt in narrow_map.items():
        world_anchors[n_key] = Vector(pt)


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


def _occludes_hero(sur_bmin: Any, sur_bmax: Any, hero_bmin: Any, hero_bmax: Any) -> bool:
    """Return True if surrounding organ overlaps hero in frontal XZ and lies anterior to hero."""
    pad = 0.02
    xz_overlap = (
        sur_bmax.x >= hero_bmin.x - pad
        and sur_bmin.x <= hero_bmax.x + pad
        and sur_bmax.z >= hero_bmin.z - pad
        and sur_bmin.z <= hero_bmax.z + pad
    )
    hero_mid_y = 0.5 * (hero_bmin.y + hero_bmax.y)
    return xz_overlap and sur_bmin.y < hero_mid_y


def _make_solid_cut_face_mat(material_key: str, name: str) -> tuple[Any, dict[str, Any]]:
    if material_key == "skeletal_muscle":
        return make_muscle_cut_face_mat(name)
    spec = ORGAN_COLOR_SPECS.get(material_key, ORGAN_COLOR_SPECS["liver"])
    base_raw = spec.get("base_linear", (0.24, 0.06, 0.05))
    wash_raw = spec.get("wash_linear", (0.14, 0.03, 0.025))
    base_rgb = tuple(min(0.85, c * 1.38 + 0.04) for c in base_raw)
    wash_rgb = tuple(min(0.75, c * 1.32 + 0.02) for c in wash_raw)
    return make_netter_organ_mat(
        name,
        base_rgb=base_rgb,
        wash_rgb=wash_rgb,
        roughness=min(0.75, float(spec.get("roughness", 0.54)) + 0.06),
        noise_macro=float(spec.get("noise_macro", 24.0)) * 1.4,
        noise_micro=float(spec.get("noise_micro", 85.0)) * 1.3,
        bump_strength=0.09,
        ao_dist=0.02,
        ao_fac=0.35,
        edge_darken=0.78,
        sss=0.02,
        coat=0.05,
        alpha=1.0,
        render_method="DITHERED",
        backface_culling=False,
        transparency_overlap=True,
    )


def build(
    request: RenderInput,
    work_dir: Path,
    render_frames: Callable[[Iterable[int]], None],
) -> SceneResult:
    """Build and render the parametric `organ_cutaway` template scene."""
    import bpy
    from mathutils import Vector

    _ = work_dir
    if request.params is None:
        raise ValueError("organ_cutaway requires request.params")
    if request.fps != 30:
        raise ValueError(f"organ_cutaway requires fps=30, got {request.fps}")
    params = request.params
    if len(params.organs) < 1:
        raise ValueError("organ_cutaway requires at least one organ in params.organs")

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

    registry = AssetRegistry(
        zanat_dir=request.asset_root / "z-anatomy",
        bp3d_dir=request.asset_root / "bodyparts3d",
        bp3d_obj_dir=request.asset_root / "bodyparts3d" / "obj" / "isa_BP3D_4.0_obj_99",
        hubmap_dir=request.asset_root / "hubmap",
        fps=request.fps,
        catalog=catalog,
    )

    # 1. Contextual body shell & skeleton when zoom begins at body level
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
        skel_obj = join_objects(_as_mesh_list(skel_dict), "GEO-skeleton", col_skel, merge_dist=0.0)
        mat_skel, s_skel = get_material(
            "bone",
            "MAT-skeleton",
            alpha=0.22,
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
        body_fade_socks.append((s_skel["alpha"], 0.22))

    # 2. Hero cutaway target (organs[0])
    hero_key = params.organs[0]
    hero_asset = catalog.require(hero_key)
    cut_frame = int(params.beats[1].frame) if len(params.beats) >= 2 else 1

    hero_objs: list[Any] = []
    keep_caps: list[Any] = []
    cap_alpha_socks: list[Any] = []
    rim_socks: list[Any] = []
    world_anchors: dict[str, Any] = {}

    if hero_key in ("kidney_left", "kidney_right"):
        side = "L" if hero_key == "kidney_left" else "R"
        side_filter = "left" if side == "L" else "right"
        buckets = load_catalog_asset(
            registry, catalog, hero_key, col_organs, prefix=f"HuBMAP_{side}"
        )

        pelvis_obj = None
        if "renal_pelvis" in catalog.assets:
            rp_loaded = load_catalog_asset(
                registry, catalog, "renal_pelvis", col_organs, side_filter=side_filter
            )
            rp_list = _as_mesh_list(rp_loaded)
            pelvis_obj = rp_list[0] if rp_list else None

        hilum_objs = buckets.get("hilum", [])
        hilum_center = (
            tuple(mesh_centroid(hilum_objs[0]))
            if hilum_objs
            else tuple(_combined_centroid(buckets["all"]))
        )
        kmats = make_kidney_cutaway_materials(hilum_center, side)
        if pelvis_obj is not None:
            assign_material(pelvis_obj, kmats["renal_pelvis"])

        body_objs_k, keep_caps, ctx_pt = build_hubmap_kidney_cutaway(
            buckets,
            pelvis_obj,
            side,
            col_organs,
            kmats["outer"],
            kmats["cap"],
            kmats["cortex"],
            kmats["column"],
            kmats["pyramid"],
            kmats["papilla"],
            kmats["hilum"],
        )
        hero_objs.extend(body_objs_k)
        if pelvis_obj is not None:
            hero_objs.append(pelvis_obj)
        for cap_obj in keep_caps:
            recenter_object_origin(cap_obj)

        hero_bmin, hero_bmax = world_bbox(hero_objs)

        if "ureter" in catalog.assets:
            ur_loaded = load_catalog_asset(
                registry, catalog, "ureter", col_organs, side_filter=side_filter
            )
            for ur_obj in _as_mesh_list(ur_loaded):
                assign_material(ur_obj, kmats["renal_pelvis"])
                trim_mesh_below_z(ur_obj, float(hero_bmin.z) - 0.036)
                ur_obj.location.y -= 0.0018
                hero_objs.append(ur_obj)

        cap_alpha_socks.append(kmats["sockets"]["cap"]["alpha"])
        for part_sock_key in ("cortex", "column"):
            if "rim_mul" in kmats["sockets"][part_sock_key]:
                rim_socks.append(kmats["sockets"][part_sock_key]["rim_mul"])

        hero_center = _combined_centroid(hero_objs)
        suffix_l = side.lower()
        world_anchors[hero_key] = hero_center
        world_anchors[f"kidney_cortex_{suffix_l}"] = ctx_pt
        pyr_objs = [o for o in body_objs_k if "pyramid" in o.name.lower()]
        world_anchors[f"kidney_pyramid_{suffix_l}"] = (
            _combined_centroid(pyr_objs) if pyr_objs else hero_center
        )
        world_anchors[f"kidney_pelvis_{suffix_l}"] = (
            mesh_centroid(pelvis_obj) if pelvis_obj is not None else Vector(hilum_center)
        )
    else:
        if hero_key == "liver":
            src_obj = load_catalog_asset(
                registry, catalog, "liver", col_organs, fuse_liver=True, prefix="GEO-bp3d_liver"
            )
        else:
            loaded = load_catalog_asset(registry, catalog, hero_key, col_organs)
            raw_list = _as_mesh_list(loaded)
            src_obj = (
                raw_list[0]
                if len(raw_list) == 1
                else join_objects(raw_list, f"GEO-{hero_key}_src", col_organs, merge_dist=0.0)
            )

        if hero_key == "esophagus":
            _register_esophagus_narrowing_anchors(world_anchors, [src_obj], request.asset_root, catalog)

        outer_mat, s_outer = get_material(
            hero_asset.material,
            f"MAT-{hero_key}_outer",
            alpha=1.0,
            render_method="DITHERED",
            backface_culling=False,
            transparency_overlap=True,
        )
        cut_face_mat, _ = _make_solid_cut_face_mat(hero_asset.material, f"MAT-{hero_key}_cut_face")
        cap_mat, s_cap = get_material(
            hero_asset.material,
            f"MAT-{hero_key}_cap",
            alpha=0.98,
            render_method="BLENDED",
            backface_culling=False,
            transparency_overlap=True,
        )
        cut_res = build_solid_organ_cutaway(
            src_obj,
            col_organs,
            outer_mat,
            cut_face_mat,
            cap_mat,
            keep_cap=True,
            name_prefix=f"GEO-{hero_key}",
            remove_source=True,
        )
        hero_objs.append(cut_res.body_obj)
        if cut_res.cap_obj is not None:
            recenter_object_origin(cut_res.cap_obj)
            keep_caps.append(cut_res.cap_obj)
        cap_alpha_socks.append(s_cap["alpha"])
        if "rim_mul" in s_outer:
            rim_socks.append(s_outer["rim_mul"])

        hero_center = _combined_centroid(hero_objs)
        world_anchors[hero_key] = hero_center
        hero_bmin, hero_bmax = world_bbox(hero_objs)

    # Animate cutaway cap fade (0.98 -> 0.0) & cortical rim highlight
    if keep_caps:
        if cut_frame > 1:
            cap_fade_s = max(1, cut_frame - 4)
            for sock in cap_alpha_socks:
                keyframe_socket(sock, 0.98, 1)
                keyframe_socket(sock, 0.98, cap_fade_s)
                keyframe_socket(sock, 0.0, cut_frame)
                keyframe_socket(sock, 0.0, total_frames)
            keyframe_hide_window(keep_caps, [(1, cut_frame)], total_frames)
        else:
            for sock in cap_alpha_socks:
                keyframe_socket(sock, 0.0, 1)
                keyframe_socket(sock, 0.0, total_frames)
            keyframe_hide_window(keep_caps, [], total_frames)

    for rs in rim_socks:
        keyframe_socket(rs, 0.0, 1)
        if cut_frame > 1:
            keyframe_socket(rs, 0.0, max(1, cut_frame - 2))
            keyframe_socket(rs, 0.28, min(total_frames, cut_frame + 2))
        else:
            keyframe_socket(rs, 0.28, min(total_frames, 3))
        keyframe_socket(rs, 0.28, total_frames)

    # 3. Surrounding organs (translucent BLENDED; fade/hide occluders on cutaway beat)
    hidden_anchor_frames: dict[str, set[int]] = {}
    all_organ_objs = list(hero_objs)

    for sur_key in params.organs[1:]:
        sur_asset = catalog.require(sur_key)
        if sur_key == "liver":
            sur_obj = load_catalog_asset(
                registry, catalog, "liver", col_organs, fuse_liver=True, prefix="GEO-sur_liver"
            )
            sur_list = [sur_obj]
        elif sur_key in ("kidney_left", "kidney_right") or sur_asset.source == "hubmap":
            sur_buckets = load_catalog_asset(
                registry, catalog, sur_key, col_organs, prefix=f"HuBMAP_sur_{sur_key}"
            )
            if sur_key in ("kidney_left", "kidney_right"):
                _register_kidney_sub_anchors(world_anchors, sur_buckets, sur_key)
            sur_list = list(sur_buckets["all"])
        else:
            loaded_sur = load_catalog_asset(registry, catalog, sur_key, col_organs)
            raw_sur = _as_mesh_list(loaded_sur)
            sur_obj = (
                raw_sur[0]
                if len(raw_sur) == 1
                else join_objects(raw_sur, f"GEO-sur_{sur_key}", col_organs, merge_dist=0.0)
            )
            sur_list = [sur_obj]

        for so in sur_list:
            recenter_object_origin(so)

        if sur_key == "esophagus":
            _register_esophagus_narrowing_anchors(world_anchors, sur_list, request.asset_root, catalog)

        sur_centroid = _combined_centroid(sur_list)
        world_anchors.setdefault(sur_key, sur_centroid)
        sur_bmin, sur_bmax = world_bbox(sur_list)
        occludes = _occludes_hero(sur_bmin, sur_bmax, hero_bmin, hero_bmax)
        all_organ_objs.extend(sur_list)

        sur_alpha = 0.64 if occludes else 0.88
        mat_sur, s_sur = get_material(
            sur_asset.material,
            f"MAT-sur_{sur_key}",
            alpha=sur_alpha,
            render_method="BLENDED",
            backface_culling=False,
            transparency_overlap=True,
        )
        for so in sur_list:
            assign_material(so, mat_sur)

        if occludes:
            if cut_frame > 1:
                sur_fade_s = max(1, cut_frame - 4)
                keyframe_socket(s_sur["alpha"], sur_alpha, 1)
                keyframe_socket(s_sur["alpha"], sur_alpha, sur_fade_s)
                keyframe_socket(s_sur["alpha"], 0.0, max(1, cut_frame - 1))
                keyframe_socket(s_sur["alpha"], 0.0, total_frames)
                keyframe_hide_window(sur_list, [(1, max(1, cut_frame - 1))], total_frames)
                hidden_anchor_frames[sur_key] = set(range(1, cut_frame))
            else:
                keyframe_socket(s_sur["alpha"], 0.0, 1)
                keyframe_socket(s_sur["alpha"], 0.0, total_frames)
                keyframe_hide_window(sur_list, [], total_frames)
        else:
            if cut_frame > 1:
                sur_fade_s = max(1, cut_frame - 4)
                keyframe_socket(s_sur["alpha"], sur_alpha, 1)
                keyframe_socket(s_sur["alpha"], sur_alpha, sur_fade_s)
                keyframe_socket(s_sur["alpha"], 0.28, cut_frame)
                keyframe_socket(s_sur["alpha"], 0.28, total_frames)
            else:
                keyframe_socket(s_sur["alpha"], 0.28, 1)
                keyframe_socket(s_sur["alpha"], 0.28, total_frames)

    # Fade body shell + skeleton cleanly before close-up cutaway
    if body_objs:
        if cut_frame > 1:
            b_fade_s = max(1, cut_frame - 4)
            for sock, base_a in body_fade_socks:
                keyframe_socket(sock, base_a, 1)
                keyframe_socket(sock, base_a, b_fade_s)
                keyframe_socket(sock, 0.0, max(1, cut_frame - 1))
                keyframe_socket(sock, 0.0, total_frames)
            keyframe_hide_window(body_objs, [(1, max(1, cut_frame - 1))], total_frames)
        else:
            keyframe_hide_window(body_objs, [], total_frames)

    # 4. Optional particle flows along vessels (100% BVHTree lumen validated)
    bvh_reports: list[dict[str, Any]] = []
    for f_idx, flow in enumerate(params.flows):
        v_asset = catalog.require(flow.vessel)
        exclude_files = {"FJ3459.obj", "FJ3474.obj"} if flow.vessel == "renal_artery_left" else None
        loaded_v = load_catalog_asset(
            registry, catalog, flow.vessel, col_vessels, exclude_files=exclude_files
        )
        v_list = _as_mesh_list(loaded_v)
        mat_v, _ = get_material(
            v_asset.material,
            f"MAT-flow_vessel_{f_idx}_{flow.vessel}",
            render_method="BLENDED",
            backface_culling=False,
            transparency_overlap=True,
        )
        for vo in v_list:
            assign_material(vo, mat_v)
            recenter_object_origin(vo)

        is_renal_art = flow.vessel.startswith("renal_artery_")
        if is_renal_art:
            trunk_objs = [
                vo for vo in v_list if vo.get("element_id") in {"FJ2046", "FJ3458", "FJ3461", "FJ2038"}
            ] or v_list
            raw_pts = extract_vessel_centerline_auto(trunk_objs, flow_direction="outward")
        else:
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

        if is_renal_art and len(clamped_pts) >= 6:
            # Place anchor on the outer arterial trunk outside the renal hilum so the pill clears the vessel.
            anchor_pt = min(clamped_pts[: max(4, len(clamped_pts) // 2)], key=lambda p: abs(abs(p.x) - 0.018))
            world_anchors.setdefault(flow.vessel, Vector((anchor_pt.x, anchor_pt.y, anchor_pt.z + 0.003)))
        else:
            mid_pt = clamped_pts[len(clamped_pts) // 2]
            world_anchors.setdefault(flow.vessel, mid_pt)
        if "amino_acid" in flow.particles:
            world_anchors.setdefault("amino_stream", world_anchors[flow.vessel])

        n_species = len(flow.particles)
        n_beads = 8 if n_species > 1 else 10
        bead_radius = 0.0019 if n_species > 1 else 0.0024
        travel_frames = max(24, min(84, total_frames))

        for p_idx, p_key in enumerate(flow.particles):
            if n_species > 1:
                ang = (2.0 * math.pi * p_idx) / n_species
                lane_raw = offset_centerline_points(clamped_pts, 0.0008, angle_rad=ang)
                lane_rep = validate_and_clamp_lumen(
                    curve_name=f"CRV-{flow.vessel}_{f_idx}_{p_key}",
                    pts=lane_raw,
                    vessel_objs=v_list,
                    organ_objs=all_organ_objs,
                    max_dist_m=0.020,
                    clamp_outside=True,
                    inward_margin_m=0.0008,
                    raise_on_exceed=True,
                )
                bvh_reports.append(lane_rep)
                crv_obj = build_curve_from_points(
                    f"CRV-{flow.vessel}_{f_idx}_{p_key}", lane_rep["points"], col_particles
                )
            else:
                crv_obj = build_curve_from_points(f"CRV-{flow.vessel}_{f_idx}", clamped_pts, col_particles)

            mat_p, _ = get_material(p_key, f"MAT-ptl_{f_idx}_{p_key}")
            me_p = make_bead_mesh(f"MESH-ptl_{f_idx}_{p_key}", mat_p, subdivisions=2)
            create_particle_stream(
                f"{flow.vessel}_{f_idx}_{p_key}",
                crv_obj,
                me_p,
                col_particles,
                total_frames,
                n_beads=n_beads,
                bead_radius=bead_radius,
                active_windows=[(int(flow.frame), total_frames, 1.0)],
                travel_frames=travel_frames,
                phase_offset=(p_idx / (n_beads * n_species)) if n_species > 1 else 0.0,
            )

    # Companion renal vein outflow carrying newly synthesized glucose_new out of the kidney
    if hero_key in ("kidney_left", "kidney_right"):
        art_flow = next((f for f in params.flows if f.vessel.startswith("renal_artery_")), None)
        vein_key = "renal_vein_left" if hero_key == "kidney_left" else "renal_vein_right"
        if art_flow is not None and vein_key in catalog.assets and not any(f.vessel == vein_key for f in params.flows):
            v_out_asset = catalog.require(vein_key)
            loaded_vo = load_catalog_asset(registry, catalog, vein_key, col_vessels)
            vo_list = _as_mesh_list(loaded_vo)
            mat_vo, _ = get_material(
                v_out_asset.material,
                f"MAT-outflow_{vein_key}",
                center_alpha=0.16,
                edge_alpha=0.70,
                render_method="BLENDED",
                backface_culling=False,
                transparency_overlap=True,
            )
            for vo in vo_list:
                assign_material(vo, mat_vo)
                recenter_object_origin(vo)
            out_pts = extract_vessel_centerline_auto(vo_list, flow_direction="inward")
            out_rep = validate_and_clamp_lumen(
                curve_name=f"CRV-{vein_key}_outflow",
                pts=out_pts,
                vessel_objs=vo_list,
                organ_objs=all_organ_objs,
                max_dist_m=0.020,
                clamp_outside=True,
                inward_margin_m=0.0010,
                raise_on_exceed=True,
            )
            bvh_reports.append(out_rep)
            crv_out = build_curve_from_points(f"CRV-{vein_key}_outflow", out_rep["points"], col_particles)
            mat_glu, _ = get_material("glucose_new", "MAT-ptl_glucose_new_outflow")
            me_glu = make_bead_mesh("MESH-ptl_glucose_new_outflow", mat_glu, subdivisions=2)
            glu_start = min(total_frames - 24, max(int(art_flow.frame) + 45, cut_frame - 35))
            create_particle_stream(
                f"{vein_key}_outflow_glucose_new",
                crv_out,
                me_glu,
                col_particles,
                total_frames,
                n_beads=10,
                bead_radius=0.0022,
                active_windows=[(max(1, glu_start), total_frames, 1.0)],
                travel_frames=max(24, min(84, total_frames)),
            )

    bvh_summary = build_bvh_summary(bvh_reports) if bvh_reports else None

    # 5. Camera (continuous log-zoom framing cutaway hero, optional LAO/elevation view)
    view_az = params.view.azimuth_deg if params.view is not None else 0.0
    view_el = params.view.elevation_deg if params.view is not None else 0.0
    is_oblique = view_az != 0.0 or view_el != 0.0

    hero_cam_pos = frame_bbox_camera_pos(
        hero_bmin,
        hero_bmax,
        fill=0.62,
        min_dist=0.24,
        azimuth_deg=view_az,
        elevation_deg=view_el,
    )
    hero_y_pivot = 0.5 * (hero_bmin.y + hero_bmax.y)
    tier_positions: dict[str, Any] = {}

    for idx, beat in enumerate(params.beats):
        if idx == 0 and has_body_tier:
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
        else:
            tier_positions[beat.tier] = (hero_cam_pos, hero_y_pivot, True)

    cam_segments = build_beat_camera_segments(params.beats, tier_positions, total_frames)
    cam = setup_log_zoom_camera(
        col_studio,
        cam_segments,
        total_frames,
        lens=45.0,
        azimuth_deg=view_az,
        elevation_deg=view_el,
    )

    # Gentle purposeful pull-back + subtle orbit during long closing cutaway tail (e.g. S04 last ~5.5s)
    if len(params.beats) >= 2 and (total_frames - cut_frame) >= 60:
        settle_fr = min(total_frames - 24, cut_frame + 20)
        base_pos = Vector(hero_cam_pos)
        base_target = Vector((float(base_pos.x), float(hero_y_pivot), float(base_pos.z)))
        base_dist = (base_pos - base_target).length
        pull_dist = base_dist * 1.20
        az_start = math.radians(view_az)
        az_delta = math.radians(6.5 if hero_key == "kidney_left" else -6.5)
        el_rad = math.radians(view_el)
        base_rot = (math.pi / 2.0 - el_rad, 0.0, az_start)
        cam.rotation_euler = base_rot
        cam.keyframe_insert("rotation_euler", frame=1)
        for fr in range(settle_fr, total_frames + 1):
            u = smoothstep01((fr - settle_fr) / max(1, total_frames - settle_fr))
            cur_dist = base_dist + (pull_dist - base_dist) * u
            cur_az = az_start + az_delta * u
            cur_target = base_target + Vector((-0.010 * u, 0.0, 0.0))
            sin_az, cos_az = math.sin(cur_az), math.cos(cur_az)
            sin_el, cos_el = math.sin(el_rad), math.cos(el_rad)
            back = Vector((sin_az * cos_el, -cos_az * cos_el, sin_el))
            if u == 0.0:
                cam.location = base_pos
                cam.rotation_euler = base_rot
            else:
                cam.location = cur_target + back * cur_dist
                aim_at(cam, cur_target)
            cam.keyframe_insert("location", frame=fr)
            cam.keyframe_insert("rotation_euler", frame=fr)

    # 6. Lighting & scene config
    setup_netter_world()
    setup_netter_lighting(
        col_studio,
        target=tuple(hero_center),
        total_frames=total_frames,
    )
    scene.render.resolution_percentage = request.resolution_percentage

    # 7. Export projected anchors at canonical 1920x1080
    filtered_world, filtered_local = resolve_scene_anchors(
        params.anchors,
        world_map=world_anchors,
        local_anchor_groups=None,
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

    visible_frames_by_anchor = hidden_anchor_frames if hidden_anchor_frames else None

    # 8. Render, composite onto #F7F4EC, and run QA gates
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
