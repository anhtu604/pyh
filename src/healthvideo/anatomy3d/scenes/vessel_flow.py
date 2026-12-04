"""Parameterized vessel-flow 3D template driven by `SceneParams`."""
from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .. import (
    configure_eevee_scene,
    enforce_fps,
    ensure_collection,
    keyframe_hide_window,
    keyframe_socket,
)
from ..assets import (
    AssetRegistry,
    RegistrationTransform,
    assign_material,
    load_bp3d_group_elements,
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
from ..materials import build_floor_shadow, get_material
from ..particles import (
    build_bvh_summary,
    build_curve_from_points,
    create_particle_stream,
    extract_segment_centerline,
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


def _is_body_tier(tier: str) -> bool:
    t = tier.strip().lower()
    return any(tok in t for tok in ("cơ thể", "toàn thân", "body", "whole"))


def _mean_centroid(objs: Sequence[Any]) -> Any:
    from mathutils import Vector

    if not objs:
        return Vector((0.0, 0.0, 0.0))
    acc = Vector((0.0, 0.0, 0.0))
    for obj in objs:
        acc += mesh_centroid(obj)
    return acc / len(objs)


def _portal_chain_centerline(
    seg_objs: dict[str, Any],
    seg_specs: Sequence[tuple[str, str]],
    *,
    z_floor: float | None = None,
) -> list[Any]:
    """Chain anatomical portal venous segments dynamically along world-space mesh vertices."""
    chain_pts: list[Any] = []
    for seg_idx, (eid, mode) in enumerate(seg_specs):
        obj = seg_objs[eid]
        mw = obj.matrix_world
        verts = [mw @ v.co for v in obj.data.vertices]
        if not verts:
            continue

        if seg_idx == 0:
            if mode == "smv":
                cand = [v for v in verts if v.z >= z_floor] if z_floor is not None else verts
                if not cand:
                    cand = verts
                sh = min(cand, key=lambda v: v.z)
                eh = max(verts, key=lambda v: v.z)
            elif mode == "splenic":
                sh = max(verts, key=lambda v: v.x)
                eh = min(verts, key=lambda v: v.x)
            else:
                sh = min(verts, key=lambda v: v.z)
                eh = max(verts, key=lambda v: v.z)
        else:
            prev_end = chain_pts[-1]
            sh = min(verts, key=lambda v: (v - prev_end).length)
            if mode == "up":
                eh = max(verts, key=lambda v: v.z)
            elif mode == "down":
                eh = min(verts, key=lambda v: v.z)
            elif mode == "right":
                eh = min(verts, key=lambda v: v.x)
            elif mode == "left":
                eh = max(verts, key=lambda v: v.x)
            else:
                eh = max(verts, key=lambda v: (v - sh).length)
            if (eh - sh).length < 0.004:
                eh = max(verts, key=lambda v: (v - sh).length)

        seg_len = (eh - sh).length
        n_samples = max(6, min(16, round(seg_len / 0.008) + 2))
        pts = extract_segment_centerline(
            obj,
            sh,
            eh,
            n_samples=n_samples,
            ring_radius=0.010,
            slice_half_thickness=0.004,
            smooth_iters=2,
        )
        if not pts:
            continue
        if chain_pts and (pts[0] - chain_pts[-1]).length < 0.004:
            chain_pts.extend(pts[1:])
        else:
            chain_pts.extend(pts)
    return chain_pts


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


def build(
    request: RenderInput,
    work_dir: Path,
    render_frames: Callable[[Iterable[int]], None],
) -> SceneResult:
    """Build and render a parameterized vessel-flow scene."""
    if request.params is None:
        raise ValueError("vessel_flow requires params")
    if request.fps != 30:
        raise ValueError(f"vessel_flow requires fps=30, got {request.fps}")
    if not request.params.flows:
        raise ValueError("vessel_flow requires at least one entry in params.flows")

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
    col_organs = ensure_collection("02_Organs")
    col_vessels = ensure_collection("03_Vessels")
    col_particles = ensure_collection("04_Particles")
    col_studio = ensure_collection("05_Studio")

    registry = AssetRegistry(
        zanat_dir=request.asset_root / "z-anatomy",
        bp3d_dir=request.asset_root / "bodyparts3d",
        bp3d_obj_dir=request.asset_root / "bodyparts3d" / "obj" / "isa_BP3D_4.0_obj_99",
        hubmap_dir=request.asset_root / "hubmap",
        fps=request.fps,
        catalog=catalog,
    )

    # 1. Contextual organs (rendered translucent BLENDED so internal vessels/particles shine through)
    all_organ_objs: list[Any] = []
    organ_centroids: dict[str, Any] = {}
    skin_loaded = False
    s_skin: dict[str, Any] | None = None
    body_shell: Any | None = None

    for organ_key in params.organs:
        asset = catalog.require(organ_key)
        loaded = load_catalog_asset(
            registry,
            catalog,
            organ_key,
            col_body if organ_key == "skin" else col_organs,
            fuse_liver=True,
        )
        objs = _as_object_list(loaded)
        if not objs:
            continue

        if organ_key == "skin":
            skin_loaded = True
            body_shell = objs[0]
            mat_skin, s_skin = get_material("skin_glass", "MAT-body_glass")
            for o in objs:
                assign_material(o, mat_skin)
        else:
            if asset.material == "skin_glass":
                mat_org, _ = get_material(asset.material, name=f"MAT-ctx_{organ_key}")
            else:
                mat_org, _ = get_material(
                    asset.material,
                    name=f"MAT-ctx_{organ_key}",
                    alpha=0.34,
                    render_method="BLENDED",
                    backface_culling=False,
                    transparency_overlap=True,
                )
            for o in objs:
                assign_material(o, mat_org)
            all_organ_objs.extend(objs)

        organ_centroids[organ_key] = _mean_centroid(objs)

    # Load Z-Anatomy skin shell when a body-level tier is part of zoom_chain / beats
    has_body_tier = len(params.beats) > 1 and any(
        _is_body_tier(t) for t in (*params.zoom_chain, *(b.tier for b in params.beats))
    )
    s_floor: Any | None = None
    if has_body_tier and not skin_loaded:
        body_shell = load_catalog_asset(registry, catalog, "skin", col_body)
        mat_skin, s_skin = get_material("skin_glass", "MAT-body_glass")
        for o in _as_object_list(body_shell):
            assign_material(o, mat_skin)
        _, s_floor = build_floor_shadow(col_body, z_floor=-0.002)

    # 2. Load all flow vessels first so BVHTree validation sees the full vascular context
    flow_entries: list[tuple[int, Any, list[Any], dict[str, Any]]] = []
    all_vessel_objs: list[Any] = []
    has_portal_flow = False
    for flow_idx, flow in enumerate(params.flows):
        is_portal = flow.vessel in ("portal_vein", "portal_vein_tree")
        if is_portal:
            has_portal_flow = True
            v_asset = catalog.require("portal_vein_tree")
            seg_objs = load_bp3d_group_elements(
                registry, catalog, "portal_vein_tree", col_vessels
            )
            portal_reg = RegistrationTransform(
                matrix_4x4=catalog.require("portal_vein").registration
            )
            smv_obj = registry.load_bodyparts3d(
                "FJ3647",
                target_col=col_vessels,
                name="BP3D_smv_FJ3647",
                include_descendants=False,
                join=True,
                transform=portal_reg,
            )
            splenic_obj = registry.load_bodyparts3d(
                "FJ3641",
                target_col=col_vessels,
                name="BP3D_splenic_FJ3641",
                include_descendants=False,
                join=True,
                transform=portal_reg,
            )
            seg_objs["FJ3647"] = smv_obj
            seg_objs["FJ3641"] = splenic_obj
            v_objs = list(seg_objs.values())
            mat_v, _ = get_material(
                v_asset.material,
                name=f"MAT-vessel_{flow.vessel}_{flow_idx}",
                center_alpha=0.16,
                edge_alpha=0.78,
                render_method="BLENDED",
                backface_culling=False,
                transparency_overlap=True,
            )
        else:
            v_asset = catalog.require(flow.vessel)
            loaded_v = load_catalog_asset(registry, catalog, flow.vessel, col_vessels)
            v_objs = _as_object_list(loaded_v)
            seg_objs = {}
            if not v_objs:
                raise ValueError(f"No meshes loaded for vessel {flow.vessel!r}")
            mat_v, _ = get_material(
                v_asset.material,
                name=f"MAT-vessel_{flow.vessel}_{flow_idx}",
                render_method="BLENDED",
                backface_culling=False,
                transparency_overlap=True,
            )

        for vo in v_objs:
            assign_material(vo, mat_v)
        all_vessel_objs.extend(v_objs)
        flow_entries.append((flow_idx, flow, v_objs, seg_objs))

    enforce_fps(scene, request.fps)

    # 3. Extract centerlines, validate 100% lumen containment via BVHTree, and spawn particle streams
    bvh_reports: list[dict[str, Any]] = []
    vessel_midpoints: dict[str, Any] = {}
    bead_meshes: dict[str, Any] = {}
    organ_bmin_z = float(world_bbox(all_organ_objs)[0][2]) if all_organ_objs else None

    for flow_idx, flow, v_objs, seg_objs in flow_entries:
        is_portal = flow.vessel in ("portal_vein", "portal_vein_tree")
        if is_portal:
            z_floor = (organ_bmin_z - 0.11) if organ_bmin_z is not None else None
            chain_specs: list[tuple[str, list[tuple[str, str]]]] = [
                (
                    "smv_right_inf",
                    [("FJ3647", "smv"), ("FJ3082", "up"), ("FJ3122", "right"), ("FJ2405", "right")],
                ),
                (
                    "splenic_left",
                    [("FJ3641", "splenic"), ("FJ3082", "up"), ("FJ3102", "left"), ("FJ3126", "left")],
                ),
                (
                    "smv_right_sup",
                    [("FJ3647", "smv"), ("FJ3082", "up"), ("FJ3122", "right"), ("FJ3073", "right")],
                ),
            ]
            named_curves: list[tuple[str, Any]] = []
            for path_name, seg_specs in chain_specs:
                raw_pts = _portal_chain_centerline(seg_objs, seg_specs, z_floor=z_floor)
                curve_name = f"CRV-{flow.vessel}_{flow_idx}_{path_name}"
                bvh_report = validate_and_clamp_lumen(
                    curve_name=curve_name,
                    pts=raw_pts,
                    vessel_objs=all_vessel_objs,
                    organ_objs=all_organ_objs,
                    max_dist_m=0.025,
                    clamp_outside=True,
                    inward_margin_m=0.0010,
                    raise_on_exceed=True,
                )
                verified_pts = bvh_report["points"]
                bvh_reports.append({k: v for k, v in bvh_report.items() if k != "points"})
                named_curves.append(
                    (path_name, build_curve_from_points(curve_name, verified_pts, col_particles))
                )

            if "FJ3082" in seg_objs and "FJ3102" in seg_objs:
                hilum_pt = 0.5 * (
                    mesh_centroid(seg_objs["FJ3082"]) + mesh_centroid(seg_objs["FJ3102"])
                )
                vessel_midpoints.setdefault(flow.vessel, hilum_pt)
                vessel_midpoints.setdefault("portal_vein", hilum_pt)
        else:
            raw_pts = extract_vessel_centerline_auto(
                v_objs,
                n_samples=18,
                ring_radius=0.010,
                slice_half_thickness=0.004,
            )
            curve_name = f"CRV-{flow.vessel}_{flow_idx}"
            bvh_report = validate_and_clamp_lumen(
                curve_name=curve_name,
                pts=raw_pts,
                vessel_objs=all_vessel_objs,
                organ_objs=all_organ_objs,
                max_dist_m=0.020,
                clamp_outside=True,
                inward_margin_m=0.0012,
                raise_on_exceed=True,
            )
            verified_pts = bvh_report["points"]
            bvh_reports.append({k: v for k, v in bvh_report.items() if k != "points"})
            vessel_midpoints.setdefault(flow.vessel, verified_pts[len(verified_pts) // 2])
            named_curves = [
                ("main", build_curve_from_points(curve_name, verified_pts, col_particles))
            ]

        v_bmin, v_bmax = world_bbox(v_objs)
        v_span = max(0.02, max(v_bmax[i] - v_bmin[i] for i in range(3)))
        bead_radius = max(0.0034, min(0.0042, v_span * 0.018))
        n_beads = 12

        for path_name, crv in named_curves:
            for p_idx, particle_key in enumerate(flow.particles):
                if particle_key not in bead_meshes:
                    mat_p, _ = get_material(
                        particle_key,
                        name=f"MAT-ptl_{particle_key}",
                        emission=0.24,
                        alpha=1.0,
                    )
                    bead_meshes[particle_key] = make_bead_mesh(
                        f"MESH-ptl_{particle_key}", mat_p, subdivisions=2
                    )
                stagger = min(p_idx * 2, max(0, (total_frames - flow.frame) // 3))
                p_start = flow.frame + stagger
                active_span = max(1, total_frames - p_start + 1)
                travel_frames = max(20, min(72, active_span + 10 + p_idx * 3))
                fade_frames = min(8.0, max(2.0, active_span * 0.15))
                beads = create_particle_stream(
                    stream_name=f"{flow.vessel}_{flow_idx}_{path_name}_{particle_key}",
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

    bvh_summary = build_bvh_summary(bvh_reports)
    if bvh_summary["total_outside"] != 0 or bvh_summary["total_points"] <= 0:
        raise RuntimeError(f"BVHTree lumen check failed: {bvh_summary}")

    # Recenter BLENDED object origins for clean EEVEE depth sorting (after BVHTree validation)
    for o in all_organ_objs + all_vessel_objs:
        recenter_object_origin(o)

    # 4. Animate skin glass alpha down during close-up if body tier is present
    body_hold_end = 1
    b1_fr = int(params.beats[1].frame) if len(params.beats) > 1 else 1
    if has_body_tier:
        b0_fr = int(params.beats[0].frame)
        b1_fr = int(params.beats[1].frame)
        body_hold_end = min(b1_fr - 1, b0_fr + max(1, int((b1_fr - b0_fr) * 0.35)))
    if has_body_tier and s_skin is not None:
        for fr, val in (
            (1, 1.0),
            (body_hold_end, 1.0),
            (b1_fr, 0.18),
            (total_frames, 0.18),
        ):
            keyframe_socket(s_skin["alpha"], val, fr)
        if s_floor is not None:
            for fr, val in (
                (1, 1.0),
                (body_hold_end, 1.0),
                (b1_fr, 0.0),
                (total_frames, 0.0),
            ):
                keyframe_socket(s_floor, val, fr)

    # 5. Anterior slightly-inferior atlas log-zoom camera driven by beats
    focus_objs = all_organ_objs + all_vessel_objs
    union_bmin, union_bmax = world_bbox(focus_objs)
    if all_organ_objs:
        organ_bmin, _ = world_bbox(all_organ_objs)
        focus_bmin = Vector((
            float(union_bmin[0]),
            float(union_bmin[1]),
            max(float(union_bmin[2]), float(organ_bmin[2]) - 0.11),
        ))
    else:
        focus_bmin = union_bmin
    focus_bmax = union_bmax
    focus_center = Vector((
        0.5 * (float(focus_bmin[0]) + float(focus_bmax[0])),
        0.5 * (float(focus_bmin[1]) + float(focus_bmax[1])),
        0.5 * (float(focus_bmin[2]) + float(focus_bmax[2])),
    ))

    min_focus_dist = 0.55 if (has_portal_flow or all_organ_objs) else 0.25
    base_focus_pos = frame_bbox_camera_pos(
        focus_bmin, focus_bmax, fill=0.68, min_dist=min_focus_dist
    )
    pitch_rad = math.radians(5.0)
    dist_to_center = max(0.05, float(focus_center.y) - float(base_focus_pos[1]))
    focus_cam_pos = (
        base_focus_pos[0],
        base_focus_pos[1],
        base_focus_pos[2] - dist_to_center * math.tan(pitch_rad),
    )

    tier_positions: dict[str, Any] = {}
    if has_body_tier and body_shell is not None:
        body_bmin, body_bmax = world_bbox(_as_object_list(body_shell))
        body_cam_pos = frame_bbox_camera_pos(body_bmin, body_bmax, fill=0.72, min_dist=0.50)
    else:
        body_cam_pos = None

    all_tiers = list(dict.fromkeys([*params.zoom_chain, *(b.tier for b in params.beats)]))
    for tier in all_tiers:
        if _is_body_tier(tier) and body_cam_pos is not None:
            tier_positions[tier] = (body_cam_pos, 0.0, False)
        else:
            tier_positions[tier] = (focus_cam_pos, float(focus_center.y), len(params.beats) > 1)

    if has_body_tier:
        pitch_keyframes = [
            (1, 0.0),
            (body_hold_end, 0.0),
            (b1_fr, pitch_rad),
            (total_frames, pitch_rad),
        ]
    else:
        pitch_keyframes = [
            (1, pitch_rad),
            (total_frames, pitch_rad),
        ]

    raw_segments = build_beat_camera_segments(
        params.beats,
        tier_positions,
        total_frames=total_frames,
        default_y_pivot=float(focus_center.y),
    )
    cam_segments = _refine_log_zoom_segments(raw_segments)
    cam = setup_log_zoom_camera(
        col_studio,
        cam_segments,
        total_frames=total_frames,
        pitch_keyframes=pitch_keyframes,
    )

    # 6. Netter studio world & 3-point lighting
    setup_netter_world()
    setup_netter_lighting(
        col_studio,
        target=(float(focus_center.x), float(focus_center.y), float(focus_center.z)),
        total_frames=total_frames,
    )

    # 7. Export 2D projected anchors at 1920x1080
    world_anchors: dict[str, Any] = {}
    world_anchors.update(organ_centroids)
    world_anchors.update(vessel_midpoints)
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

    # 8. Save/reopen blend to reset depsgraph cleanly, render, composite onto #F7F4EC, and run QA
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
        require_lumen=True,
        extra={
            "sources_used": sorted(registry.used_sources),
            "credit_line": registry.credit_line(),
            "total_loaded_records": len(registry.records),
        },
    )
    assert_scene_qa_passed(qa)
    return SceneResult(anchors=anchors_payload, qa=qa)
