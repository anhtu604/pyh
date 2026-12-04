"""PYH-001 S03?S04 clean-plate scene from prototype v4."""
from __future__ import annotations

import json
import math
import re
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

import bmesh
import bpy
import numpy as np
from mathutils import Vector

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
    RegistrationTransform,
    fuse_segmented_organ_shell,
    recenter_object_origin,
)
from ..camera import (
    CameraSegment,
    configure_camera_dof,
    evaluate_camera_position,
    export_projected_anchors,
    setup_log_zoom_camera,
    setup_netter_lighting,
    setup_netter_world,
)
from ..catalog import AssetCatalog, load_catalog
from ..cutaway import planar_cutaway_multipart
from ..histology import build_hepatic_lobule_interior
from ..materials import (
    ORGAN_COLOR_SPECS,
    build_floor_shadow,
    get_material,
    make_netter_organ_mat,
)
from ..particles import (
    build_curve_from_points,
    create_particle_stream,
    extract_segment_centerline,
    make_bead_mesh,
    validate_and_clamp_lumen,
)
from . import SceneResult

if TYPE_CHECKING:
    from ..run import RenderInput

TOTAL_FRAMES = 780  # 26.000 s
V4_TRANSITION_FRAMES = frozenset((*range(99, 128), *range(233, 262)))
RES_X = 1920
RES_Y = 1080
TAA_SAMPLES = 32


# ---------------------------------------------------------------------------
# Z-Anatomy selective filter rules (only non-BP3D/non-HuBMAP structures)
# ---------------------------------------------------------------------------
ZANAT_VISCERAL_KEEP = {
    "Renal pelvis.l",
    "Renal pelvis.r",
    "Ureter.l",
    "Ureter.r",
}

ZANAT_CARDIO_KEEP = {
    # Pre-portal visceral tributaries feeding BP3D portal vein trunk
    "Superior mesenteric vein",
    "Inferior mesenteric vein",
    "Splenic vein",
    # Heart + thoracic/systemic distribution vessels
    "Superior vena cava",
    "Right atrium",
    "Right ventricle",
    "Left atrium",
    "Left ventricle",
    "Thoracic aorta",
    "Aortic arch",
    "Ascending aorta",
    "Common iliac artery.l",
    "Common iliac artery.r",
    "Common iliac vein.l",
    "Common iliac vein.r",
    "External iliac artery.l",
    "External iliac artery.r",
    "External iliac vein.l",
    "External iliac vein.r",
    "Femoral artery.l",
    "Femoral artery.r",
    "Femoral vein.l",
    "Femoral vein.r",
    "Left common carotid artery",
    "Right common carotid artery",
    "Left subclavian artery",
    "Right subclavian artery",
    "Brachiocephalic trunk",
    "Internal jugular vein.l",
    "Internal jugular vein.r",
    "Left subclavian vein",
    "Right subclavian vein",
}

RIBS_PAT = re.compile(
    r"^((Fifth|Sixth|Seventh|Eighth|Ninth|Tenth|Eleventh|Twelfth) rib\.[lr]|"
    r"Costal cartilage of (fifth|sixth|seventh|eighth|ninth|tenth) rib\.[lr])$"
)
SPINE_PAT = re.compile(
    r"^(Vertebra (T([89]|1[0-2])|L[1-5])|Body of sternum|Manubrium of sternum|Sacrum)$"
)
REGIONS_EXCLUDE_PAT = re.compile(r"(\.(j|i)$|^Cross Section|^Hairs|^Eyebrow|^Eyelash)", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Helper: Load registered BodyParts3D group from registration.json via AssetRegistry
# ---------------------------------------------------------------------------
def load_bp3d_group_elements(
    registry: AssetRegistry,
    catalog: AssetCatalog,
    group_name: str,
    target_col: bpy.types.Collection,
) -> dict[str, bpy.types.Object]:
    """Import every verified OBJ element of a BodyParts3D group, returning {element_id: obj}."""
    asset = catalog.require(group_name)
    transform = RegistrationTransform(matrix_4x4=asset.registration)
    entries = asset.elements
    objs_by_eid: dict[str, bpy.types.Object] = {}
    for entry in entries:
        eid = Path(entry.file).stem
        loaded = registry.load_bodyparts3d(
            eid,
            target_col=target_col,
            name=f"BP3D_{group_name}_{eid}",
            include_descendants=False,
            join=False,
            transform=transform,
        )
        if not loaded:
            raise RuntimeError(f"Failed to load BP3D element {eid} for group {group_name}")
        obj = loaded[0] if len(loaded) == 1 else join_objects(loaded, f"BP3D_{group_name}_{eid}", target_col)
        obj.name = f"BP3D_{group_name}_{eid}"
        obj["bp3d_group"] = group_name
        obj["element_id"] = eid
        obj["fma_id"] = entry.id
        objs_by_eid[eid] = obj
    enforce_fps(fps=registry.fps)
    return objs_by_eid


def mesh_centroid(obj: bpy.types.Object) -> Vector:
    verts = obj.data.vertices
    if not verts:
        return Vector((0.0, 0.0, 0.0))
    acc = Vector((0.0, 0.0, 0.0))
    for v in verts:
        acc += obj.matrix_world @ v.co
    return acc / len(verts)


# ---------------------------------------------------------------------------
# HuBMAP Kidney anatomical coronal cutaway (PCA-fitted plane through pyramids)
# ---------------------------------------------------------------------------
def fit_coronal_plane_to_pyramids(
    pyramids: list[bpy.types.Object],
    fallback_center: Vector,
) -> tuple[Vector, Vector]:
    """Fit a coronal plane passing through all renal pyramid centers (normal facing anterior -Y)."""
    if len(pyramids) < 3:
        return fallback_center, Vector((0.0, -1.0, 0.0))
    pts = np.array([[c.x, c.y, c.z] for c in (mesh_centroid(p) for p in pyramids)], dtype=np.float64)
    mean_pt = pts.mean(axis=0)
    centered = pts - mean_pt
    _, _, vh = np.linalg.svd(centered, full_matrices=False)
    normal = vh[-1]  # smallest variance axis = plane normal
    # Ensure normal faces anterior (-Y)
    if normal[1] > 0.0:
        normal = -normal
    # Keep cutaway predominantly frontal so camera at -Y looks directly into the cut face
    # Blend slightly with pure anterior (0, -1, 0) if PCA tilts too steeply
    blended = 0.72 * normal + 0.28 * np.array([0.0, -1.0, 0.0])
    blended /= np.linalg.norm(blended)
    # Place plane right through the anatomical mid-plane of the pyramids so all 9 L / 10 R pyramids are exposed
    plane_co = Vector(mean_pt.tolist()) - Vector(blended.tolist()) * 0.0010
    return plane_co, Vector(blended.tolist())


def build_hubmap_kidney_cutaway(
    buckets: dict[str, list[bpy.types.Object]],
    pelvis_obj: bpy.types.Object,
    side: str,
    col_cut: bpy.types.Collection,
    mat_outer: bpy.types.Material,
    mat_cap: bpy.types.Material,
    mat_cortex: bpy.types.Material,
    mat_column: bpy.types.Material,
    mat_pyramid: bpy.types.Material,
    mat_papilla: bpy.types.Material,
    mat_hilum: bpy.types.Material,
) -> tuple[list[bpy.types.Object], list[bpy.types.Object], Vector]:
    """Apply clean anatomical coronal cutaway to a multi-part HuBMAP HRA v1.3 kidney.

    - Enclosing shells (`capsule`, `outer_cortex`, `renal_column`) + `hilum` + `renal_pyramid`
      are bisected along the kidney's true anatomical mid-coronal plane via `cutaway.py`
      with deterministic layer depth bias (zero z-fighting, zero stair-step artifacts).
    - `renal_papilla` meshes are kept intact at pyramid apices pointing into the renal pelvis.
    - Removable anterior caps fade away on cue F280..F300 to reveal the internal anatomy.
    """
    pyramids = buckets.get("renal_pyramid", [])
    papillae = buckets.get("renal_papilla", [])
    capsules = buckets.get("capsule", [])
    cap_center = mesh_centroid(capsules[0]) if capsules else Vector((0.06 if side == "L" else -0.06, 0.015, 1.10))

    plane_co, plane_no = fit_coronal_plane_to_pyramids(pyramids, cap_center)

    # Clone an intact outer capsule shell BEFORE bisecting so F001..F299 shows a 100% sealed intact kidney
    # that smoothly fades out F280..F300 to reveal the coronal cutaway!
    keep_caps: list[bpy.types.Object] = []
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

    # Ensure every HuBMAP renal pyramid intersects the coronal cut plane cleanly so solid cortex never hides it
    for pyr in pyramids:
        ds = [((pyr.matrix_world @ v.co) - plane_co).dot(plane_no) for v in pyr.data.vertices]
        if ds and max(ds) < 0.0032:
            cd = (mesh_centroid(pyr) - plane_co).dot(plane_no)
            delta = min(0.0032 - max(ds), -cd) if cd < 0.0 else (0.0032 - max(ds))
            shift = plane_no * delta
            for v in pyr.data.vertices:
                v.co += shift
            pyr.data.update()

    # Cut capsule, outer_cortex, renal_column, hilum, and pyramids with layer priority bias
    parts_to_cut: list[bpy.types.Object] = []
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
        z_bias_step=0.00038,
        remove_sources=True,
    )

    # Keep renal papillae intact (nudge slightly forward along plane_no so they sit cleanly at pyramid apices)
    body_objs = list(res.body_objs)
    for pap in papillae:
        pap.data.materials.clear()
        pap.data.materials.append(mat_papilla)
        for v in pap.data.vertices:
            v.co += plane_no * 0.0018
        pap.data.update()
        body_objs.append(pap)

    # Nudge Z-Anatomy renal pelvis slightly anterior so ivory calyces frame the papillae cleanly
    pelvis_obj.location.y -= 0.0018

    # Compute a clean outer-cortex anchor point on the lateral convex border at the coronal plane
    sx = 1.0 if side == "L" else -1.0
    ctx_pt = Vector((cap_center.x + sx * 0.025, plane_co.y - 0.002, cap_center.z + 0.015))
    return body_objs, keep_caps, ctx_pt


# ---------------------------------------------------------------------------
# Main Stage P4 (v4) scene build
# ---------------------------------------------------------------------------
def _world_bbox(objs: list[bpy.types.Object]) -> tuple[Vector, Vector]:
    xs, ys, zs = [], [], []
    for o in objs:
        mw = o.matrix_world
        for v in o.data.vertices:
            w = mw @ v.co
            xs.append(w.x)
            ys.append(w.y)
            zs.append(w.z)
    return Vector((min(xs), min(ys), min(zs))), Vector((max(xs), max(ys), max(zs)))


def build(
    request: RenderInput,
    work_dir: Path,
    render_frames: Callable[[tuple[int, ...]], None],
) -> SceneResult:
    if request.frames[-1] > TOTAL_FRAMES:
        raise ValueError(f"PYH-001 S03–S04 supports frames 1..{TOTAL_FRAMES}")
    if request.fps != 30:
        raise ValueError("PYH-001 S03–S04 requires 30 fps")

    catalog = load_catalog(request.repo_root / "profiles" / "anatomy3d.yaml")
    # The clean plates splice revised transition curves into the original render.
    transition_frames = tuple(frame for frame in request.frames if frame in V4_TRANSITION_FRAMES)
    original_frames = tuple(frame for frame in request.frames if frame not in V4_TRANSITION_FRAMES)
    anchors = None
    for revised, frames in ((True, transition_frames), (False, original_frames)):
        if not revised and not frames:
            continue
        qa, batch_anchors = _build_scene(
            catalog, request.asset_root, request.out_dir, request.fps, request.resolution_percentage,
            revised_transitions=revised,
        )
        if revised:
            anchors = batch_anchors
        if frames:
            # Reopen as in the prototype to clear transient dependency graph state.
            blend = work_dir / ("transitions.blend" if revised else "original.blend")
            bpy.ops.wm.save_as_mainfile(filepath=str(blend))
            bpy.ops.wm.open_mainfile(filepath=str(blend))
            render_frames(frames)
    return SceneResult(anchors=anchors, qa=qa)


def _build_scene(
    catalog: AssetCatalog, asset_root: Path, out_dir: Path, fps: int, resolution_percentage: int,
    *, revised_transitions: bool,
) -> tuple[dict[str, Any], dict[str, Any] | None]:

    # The v4 clean plates splice a transition rerender into the original render.
    # Preserve both sets of curves, including their interpolation outside the splice.
    tissue_start, tissue_end = (115, 245) if revised_transitions else (111, 246)
    context_end, context_start = (114, 246) if revised_transitions else (125, 235)
    fade_in, hidden_start, hidden_end, fade_out = (
        (108, 114, 246, 252) if revised_transitions else (112, 125, 235, 247)
    )
    liver_fade_in, liver_clear_start, liver_clear_end, liver_fade_out = (
        (115, 126, 234, 245) if revised_transitions else (111, 125, 235, 246)
    )
    liver_transition_alpha = 1.0 if revised_transitions else 0.98

    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = configure_eevee_scene(
        total_frames=TOTAL_FRAMES,
        fps=fps,
        res_x=RES_X,
        res_y=RES_Y,
        taa_samples=TAA_SAMPLES,
        film_transparent=True,
    )

    col_body = ensure_collection("01_BodyShell")
    col_skel = ensure_collection("02_Skeleton")
    col_organs = ensure_collection("03_Organs")
    col_kidneys = ensure_collection("03b_HuBMAP_Kidneys")
    col_vessels = ensure_collection("04_Vessels")
    col_particles = ensure_collection("05_Particles")
    col_studio = ensure_collection("06_Studio")
    col_micro = ensure_collection("07_MicroLobule")

    registry = AssetRegistry(
        zanat_dir=asset_root / "z-anatomy",
        bp3d_dir=asset_root / "bodyparts3d",
        bp3d_obj_dir=asset_root / "bodyparts3d" / "obj" / "isa_BP3D_4.0_obj_99",
        hubmap_dir=asset_root / "hubmap",
        fps=fps,
    )

    # 1. Z-Anatomy body shell, skeleton, renal pelvis/ureters, systemic vessels
    body_shell = registry.load_zanatomy(
        catalog.require("skin").file,
        lambda o: o.type == "MESH" and len(o.data.vertices) > 10 and not REGIONS_EXCLUDE_PAT.search(o.name),
        col_body,
        join_name="GEO-body_glass",
        merge_dist=0.0025,
    )

    skel_objs = registry.load_zanatomy(
        catalog.require("skeleton").file,
        lambda o: o.type == "MESH" and len(o.data.vertices) > 50 and bool(RIBS_PAT.match(o.name) or SPINE_PAT.match(o.name)),
        col_skel,
    )
    rib_objs = [o for n, o in skel_objs.items() if RIBS_PAT.match(n)]
    spine_objs = [o for n, o in skel_objs.items() if SPINE_PAT.match(n)]
    skel_ribs = join_objects(rib_objs, "GEO-skeleton_ribs", col_skel, merge_dist=0.0)
    skel_spine = join_objects(spine_objs, "GEO-skeleton_spine", col_skel, merge_dist=0.0)

    visc_za = registry.load_zanatomy(catalog.require("renal_pelvis").file, ZANAT_VISCERAL_KEEP, col_organs)
    cardio_za = registry.load_zanatomy(catalog.require("systemic_vessels").file, ZANAT_CARDIO_KEEP, col_vessels)

    # 2. BodyParts3D 4.0 real visceral & vascular meshes (exact registration.json transform)
    bp_liver_parts = load_bp3d_group_elements(registry, catalog, "liver", col_organs)
    liver_bmin_raw, liver_bmax_raw = _world_bbox(list(bp_liver_parts.values()))
    bp_liver = fuse_segmented_organ_shell(
        list(bp_liver_parts.values()),
        "GEO-bp3d_liver",
        col_organs,
        voxel_size=0.0022,
        pre_inflate=0.0012,
        post_deflate=0.0008,
        smooth_iterations=10,
        smooth_factor=0.5,
        decimate_target_faces=24000,
        merge_dist=0.0008,
        remove_sources=True,
    )
    liver_bmin_fused, liver_bmax_fused = _world_bbox([bp_liver])
    bbox_delta_mm = max(
        abs(liver_bmin_fused[i] - liver_bmin_raw[i]) * 1000.0 for i in range(3)
    )
    bbox_delta_mm = max(
        bbox_delta_mm,
        *(abs(liver_bmax_fused[i] - liver_bmax_raw[i]) * 1000.0 for i in range(3)),
    )
    print(f"[v4] Liver fused shell: {len(bp_liver.data.polygons)} faces | max bbox delta = {bbox_delta_mm:.2f} mm")

    bp_liver_translucent = bpy.data.objects.new("GEO-bp3d_liver_translucent", bp_liver.data.copy())
    col_organs.objects.link(bp_liver_translucent)
    apply_smooth_shading(bp_liver_translucent)

    bp_gb_parts = load_bp3d_group_elements(registry, catalog, "gallbladder", col_organs)
    bp_gb = join_objects(list(bp_gb_parts.values()), "GEO-bp3d_gallbladder", col_organs, merge_dist=0.0)

    bp_diaph_parts = load_bp3d_group_elements(registry, catalog, "diaphragm", col_organs)
    bp_diaphragm = join_objects(list(bp_diaph_parts.values()), "GEO-bp3d_diaphragm", col_organs, merge_dist=0.0)

    bp_portal = load_bp3d_group_elements(registry, catalog, "portal_vein_tree", col_vessels)
    bp_hep_veins = load_bp3d_group_elements(registry, catalog, "hepatic_veins", col_vessels)
    bp_hep_art = load_bp3d_group_elements(registry, catalog, "hepatic_artery", col_vessels)
    bp_aorta_parts = load_bp3d_group_elements(registry, catalog, "abdominal_aorta", col_vessels)
    bp_aorta = next(iter(bp_aorta_parts.values()))
    bp_ivc = load_bp3d_group_elements(registry, catalog, "inferior_vena_cava", col_vessels)
    bp_ra_r = load_bp3d_group_elements(registry, catalog, "renal_artery_right", col_vessels)
    bp_ra_l = load_bp3d_group_elements(registry, catalog, "renal_artery_left", col_vessels)
    bp_rv_r = load_bp3d_group_elements(registry, catalog, "renal_vein_right", col_vessels)
    bp_rv_l = load_bp3d_group_elements(registry, catalog, "renal_vein_left", col_vessels)

    # 3. HuBMAP HRA v1.3 Left & Right Kidneys (exact registration.json transforms)
    hm_left = registry.load_hubmap(
        Path(catalog.require("kidney_left").file).parent.name, col_kidneys,
        transform=RegistrationTransform(matrix_4x4=catalog.require("kidney_left").registration),
        prefix="HuBMAP_L",
    )
    hm_right = registry.load_hubmap(
        Path(catalog.require("kidney_right").file).parent.name, col_kidneys,
        transform=RegistrationTransform(matrix_4x4=catalog.require("kidney_right").registration),
        prefix="HuBMAP_R",
    )

    # Enforce 30 fps after all imports
    enforce_fps(scene, fps)

    # 4. Build Netter materials from `materials.py` (Fix 3 & Fix 4)
    mat_body, s_body = get_material("skin_glass", "MAT-body_glass")
    mat_spine, s_spine = get_material(
        "bone", "MAT-skeleton_spine", alpha=0.28, render_method="BLENDED", backface_culling=False, transparency_overlap=True
    )
    mat_ribs, s_ribs = get_material(
        "bone", "MAT-skeleton_ribs", alpha=0.24, render_method="BLENDED", backface_culling=False, transparency_overlap=True
    )
    mat_diaph, s_diaph = get_material(
        "diaphragm", "MAT-diaphragm", alpha=0.12, render_method="BLENDED", backface_culling=False, transparency_overlap=True
    )

    # Solid liver (exact opaque Z-depth) + smooth BLENDED translucent liver (zero stochastic grain)
    mat_liver, s_liver = get_material(
        "liver", "MAT-bp3d_liver", alpha=1.0, render_method="DITHERED", backface_culling=False, transparency_overlap=True
    )
    mat_liver_trans, s_liver_trans = get_material(
        "liver", "MAT-bp3d_liver_trans", alpha=0.42, render_method="BLENDED", backface_culling=False, transparency_overlap=True
    )
    mat_gb, s_gb = get_material(
        "gallbladder", "MAT-bp3d_gallbladder", alpha=0.96, render_method="BLENDED", backface_culling=False, transparency_overlap=True
    )

    # Solid opaque kidney cutaway (Fix 4: alpha=1.0, DITHERED=opaque, columns match cortex color!)
    cortex_spec = ORGAN_COLOR_SPECS["kidney_cortex"]
    mat_k_outer, s_k_outer = get_material(
        "kidney_outer", "MAT-kidney_outer", alpha=1.0, render_method="DITHERED", backface_culling=False, transparency_overlap=True
    )
    mat_k_cap, s_k_cap = get_material(
        "kidney_outer", "MAT-kidney_cap", alpha=0.98, render_method="BLENDED", backface_culling=False, transparency_overlap=True
    )
    mat_k_cortex, s_k_cortex = get_material(
        "kidney_cortex", "MAT-kidney_cortex", alpha=1.0, render_method="DITHERED", backface_culling=False, transparency_overlap=True
    )
    mat_k_col, s_k_col = get_material(
        "kidney_cortex",
        "MAT-kidney_column",
        base_rgb=cortex_spec["base_linear"],
        wash_rgb=cortex_spec["wash_linear"],
        alpha=1.0,
        render_method="DITHERED",
        backface_culling=False,
        transparency_overlap=True,
    )
    mat_k_papilla, s_k_papilla = make_netter_organ_mat(
        "MAT-kidney_papilla",
        base_rgb=(0.66, 0.36, 0.28),
        wash_rgb=(0.50, 0.24, 0.19),
        roughness=0.50,
        noise_macro=40.0,
        noise_micro=110.0,
        bump_strength=0.05,
        ao_dist=0.012,
        ao_fac=0.28,
        edge_darken=0.80,
        sss=0.03,
        coat=0.08,
        alpha=1.0,
        render_method="DITHERED",
        backface_culling=False,
        transparency_overlap=True,
    )
    mat_k_hilum, s_k_hilum = get_material(
        "fat", "MAT-kidney_hilum_fat", alpha=1.0, render_method="DITHERED", backface_culling=False, transparency_overlap=True
    )
    mat_rp, s_rp = get_material(
        "renal_pelvis", "MAT-renal_pelvis", alpha=1.0, render_method="DITHERED", backface_culling=False, transparency_overlap=True
    )

    # Separate radial-striated pyramid materials centered on each kidney's hilum (solid opaque!)
    hilum_l_ct = tuple(mesh_centroid(hm_left["hilum"][0])) if hm_left.get("hilum") else (0.057, 0.007, 1.113)
    hilum_r_ct = tuple(mesh_centroid(hm_right["hilum"][0])) if hm_right.get("hilum") else (-0.050, -0.007, 1.097)
    mat_pyr_l, s_pyr_l = get_material(
        "kidney_medulla_pyramid",
        "MAT-kidney_pyramid_L",
        hilum_center=hilum_l_ct,
        striation_freq=48.0,
        alpha=1.0,
        render_method="DITHERED",
    )
    mat_pyr_r, s_pyr_r = get_material(
        "kidney_medulla_pyramid",
        "MAT-kidney_pyramid_R",
        hilum_center=hilum_r_ct,
        striation_freq=48.0,
        alpha=1.0,
        render_method="DITHERED",
    )

    mat_art, s_art = get_material("artery", "MAT-vessel_artery")
    mat_vein, s_vein = get_material("vein", "MAT-vessel_vein")
    mat_portal, s_portal = get_material("portal_vein", "MAT-vessel_portal")
    mat_heart, s_heart = get_material("heart", "MAT-heart")

    mat_ptl_glu, _ = get_material("glucose_new", "MAT-particle_glucose")
    mat_ptl_gly, _ = get_material("glycerol", "MAT-particle_glycerol")
    mat_ptl_lac, _ = get_material("lactate", "MAT-particle_lactate")
    mat_ptl_ami, _ = get_material("amino_acid", "MAT-particle_amino")

    def set_mat(obj: bpy.types.Object, mat: bpy.types.Material) -> None:
        obj.data.materials.clear()
        obj.data.materials.append(mat)

    set_mat(body_shell, mat_body)
    set_mat(skel_ribs, mat_ribs)
    set_mat(skel_spine, mat_spine)
    set_mat(bp_diaphragm, mat_diaph)
    set_mat(bp_liver, mat_liver)
    set_mat(bp_liver_translucent, mat_liver_trans)
    set_mat(bp_gb, mat_gb)
    floor_shadow, sock_floor_alpha = build_floor_shadow(col_body, z_floor=-0.002)

    for rp_name in ("Renal pelvis.l", "Renal pelvis.r", "Ureter.l", "Ureter.r"):
        set_mat(visc_za[rp_name], mat_rp)

    for name, obj in cardio_za.items():
        lname = name.lower()
        if any(k in lname for k in ("atrium", "ventricle")):
            set_mat(obj, mat_heart)
        elif any(k in lname for k in ("portal", "mesenteric vein", "splenic vein")):
            set_mat(obj, mat_portal)
        elif any(k in lname for k in ("vein", "vena cava")):
            set_mat(obj, mat_vein)
        else:
            set_mat(obj, mat_art)

    for o in bp_portal.values():
        set_mat(o, mat_portal)
    for o in list(bp_hep_veins.values()) + list(bp_ivc.values()) + list(bp_rv_l.values()) + list(bp_rv_r.values()):
        set_mat(o, mat_vein)
    for o in [bp_aorta] + list(bp_hep_art.values()) + list(bp_ra_l.values()) + list(bp_ra_r.values()):
        set_mat(o, mat_art)

    # 5. HuBMAP Left & Right Kidney Coronal Cutaways (solid opaque, crisp 9 L + 10 R pyramids!)
    k_body_l, k_caps_l, k_ctx_pt_l = build_hubmap_kidney_cutaway(
        hm_left, visc_za["Renal pelvis.l"], "L", col_kidneys,
        mat_k_outer, mat_k_cap, mat_k_cortex, mat_k_col, mat_pyr_l, mat_k_papilla, mat_k_hilum,
    )
    k_body_r, k_caps_r, k_ctx_pt_r = build_hubmap_kidney_cutaway(
        hm_right, visc_za["Renal pelvis.r"], "R", col_kidneys,
        mat_k_outer, mat_k_cap, mat_k_cortex, mat_k_col, mat_pyr_r, mat_k_papilla, mat_k_hilum,
    )

    # 6. Microscopic Full-Bleed 3D Voronoi Hepatic Lobule (F115..F245)
    # Placed inside the liver parenchyma (y=-0.065) behind the anterior liver capsule (y~-0.125)
    # so the camera zooms smoothly through the translucent liver surface into cellular tissue.
    micro_stage, _micro_objs, micro_local_anchors = build_hepatic_lobule_interior(
        col_micro,
        p_micro=(-0.050, -0.065, 1.185),
        total_frames=TOTAL_FRAMES,
        visible_window=(tissue_start, tissue_end),
    )

    # 7. Real Vessel Centerlines & BVHTree Lumen Verification (unchanged real lumens!)
    def seg(obj: bpy.types.Object, p0: tuple[float, float, float], p1: tuple[float, float, float], n: int = 10, rr: float = 0.010) -> list[Vector]:
        return extract_segment_centerline(obj, Vector(p0), Vector(p1), n_samples=n, ring_radius=rr)

    pts_gly_liver = (
        seg(cardio_za["Superior mesenteric vein"], (-0.047, -0.017, 0.990), (-0.014, -0.036, 1.142), 14, 0.010)
        + seg(bp_portal["FJ3082"], (-0.014, -0.036, 1.142), (-0.014, -0.038, 1.184), 7, 0.010)[1:]
        + seg(bp_portal["FJ3122"], (-0.016, -0.040, 1.184), (-0.028, -0.043, 1.186), 4, 0.008)[1:]
        + seg(bp_portal["FJ1913"], (-0.030, -0.042, 1.186), (-0.068, -0.025, 1.192), 8, 0.009)[1:]
        + seg(bp_portal["FJ3074"], (-0.064, -0.028, 1.192), (-0.072, -0.045, 1.185), 6, 0.007)[1:]
    )

    pts_ami_liver = (
        seg(cardio_za["Splenic vein"], (0.084, 0.009, 1.164), (-0.010, -0.034, 1.150), 14, 0.009)
        + seg(bp_portal["FJ3082"], (-0.012, -0.035, 1.150), (-0.014, -0.038, 1.184), 6, 0.010)[1:]
        + seg(bp_portal["FJ3102"], (-0.014, -0.042, 1.185), (-0.002, -0.052, 1.202), 6, 0.009)[1:]
        + seg(bp_portal["FJ1893"], (0.000, -0.055, 1.202), (0.028, -0.068, 1.212), 7, 0.008)[1:]
        + seg(bp_portal["FJ3126"], (0.026, -0.062, 1.214), (0.040, -0.052, 1.224), 5, 0.007)[1:]
    )

    pts_lac_liver = (
        seg(bp_aorta, (0.009, -0.018, 1.045), (0.009, -0.014, 1.156), 12, 0.012)
        + seg(bp_hep_art["FJ3421"], (0.008, -0.015, 1.156), (0.004, -0.030, 1.158), 5, 0.007)[1:]
        + seg(bp_hep_art["FJ3078"], (0.004, -0.031, 1.156), (-0.014, -0.042, 1.155), 6, 0.007)[1:]
        + seg(bp_hep_art["FJ3081"], (-0.014, -0.043, 1.158), (-0.019, -0.048, 1.185), 6, 0.007)[1:]
        + seg(bp_hep_art["FJ3076"], (-0.022, -0.046, 1.188), (-0.058, -0.042, 1.210), 8, 0.007)[1:]
    )

    pts_sub_kid_l = (
        seg(bp_aorta, (0.009, -0.018, 1.045), (0.010, -0.012, 1.118), 10, 0.012)
        + seg(bp_ra_l["FJ2046"], (0.010, -0.012, 1.118), (0.036, -0.005, 1.118), 7, 0.007)[1:]
        + seg(bp_ra_l["FJ3461"], (0.042, 0.006, 1.115), (0.068, 0.018, 1.122), 6, 0.007)[1:]
    )
    pts_sub_kid_r = (
        seg(bp_aorta, (0.009, -0.018, 1.045), (0.007, -0.012, 1.113), 10, 0.012)
        + seg(bp_ra_r["FJ2038"], (0.007, -0.012, 1.113), (-0.038, -0.006, 1.106), 7, 0.007)[1:]
        + seg(bp_ra_r["FJ3563"], (-0.042, 0.004, 1.104), (-0.064, 0.010, 1.106), 6, 0.007)[1:]
    )

    pts_glu_liver_r = (
        seg(bp_hep_veins["FJ2416"], (-0.078, -0.025, 1.192), (-0.020, -0.018, 1.244), 10, 0.009)
        + seg(bp_ivc["FJ3441"], (-0.017, -0.017, 1.244), (-0.014, -0.017, 1.264), 5, 0.013)[1:]
        + [Vector((-0.012, -0.022, 1.292)), Vector((0.024, -0.026, 1.288))]
        + seg(cardio_za["Ascending aorta"], (0.012, -0.024, 1.312), (0.008, -0.032, 1.360), 8, 0.014)
        + seg(cardio_za["Aortic arch"], (0.008, -0.028, 1.364), (0.018, 0.024, 1.362), 10, 0.014)[1:]
    )
    pts_glu_liver_m = (
        seg(bp_hep_veins["FJ2414"], (-0.048, -0.068, 1.192), (-0.018, -0.022, 1.242), 9, 0.008)
        + seg(bp_ivc["FJ3441"], (-0.017, -0.017, 1.244), (-0.014, -0.017, 1.264), 5, 0.013)[1:]
        + [Vector((-0.012, -0.022, 1.292)), Vector((0.024, -0.026, 1.288))]
        + seg(cardio_za["Ascending aorta"], (0.012, -0.024, 1.312), (0.008, -0.032, 1.360), 8, 0.014)
    )

    pts_glu_kid_l = (
        seg(bp_rv_l["FJ3478"], (0.066, 0.018, 1.116), (0.030, 0.000, 1.108), 6, 0.008)
        + seg(bp_rv_l["FJ3477"], (0.028, -0.002, 1.108), (-0.012, -0.018, 1.106), 7, 0.009)[1:]
        + seg(bp_ivc["FJ3659"], (-0.013, -0.019, 1.106), (-0.014, -0.018, 1.168), 7, 0.013)[1:]
        + seg(bp_ivc["FJ3441"], (-0.015, -0.017, 1.172), (-0.014, -0.017, 1.264), 9, 0.013)[1:]
    )
    pts_glu_kid_r = (
        seg(bp_rv_r["FJ3578"], (-0.062, 0.010, 1.102), (-0.030, -0.002, 1.102), 6, 0.008)
        + seg(bp_rv_r["FJ3577"], (-0.028, -0.004, 1.102), (-0.013, -0.018, 1.102), 6, 0.009)[1:]
        + seg(bp_ivc["FJ3659"], (-0.013, -0.019, 1.102), (-0.014, -0.018, 1.168), 7, 0.013)[1:]
        + seg(bp_ivc["FJ3441"], (-0.015, -0.017, 1.172), (-0.014, -0.017, 1.264), 9, 0.013)[1:]
    )

    pts_sys_down_l = (
        seg(cardio_za["Aortic arch"], (0.008, -0.028, 1.364), (0.018, 0.024, 1.362), 8, 0.014)
        + seg(cardio_za["Thoracic aorta"], (0.018, 0.030, 1.358), (0.010, 0.018, 1.208), 14, 0.013)[1:]
        + seg(bp_aorta, (0.010, 0.008, 1.205), (0.003, -0.024, 1.030), 14, 0.012)[1:]
        + seg(cardio_za["Common iliac artery.l"], (0.006, -0.026, 1.028), (0.028, -0.012, 0.982), 6, 0.009)[1:]
        + seg(cardio_za["External iliac artery.l"], (0.030, -0.010, 0.982), (0.054, -0.026, 0.894), 8, 0.009)[1:]
        + seg(cardio_za["Femoral artery.l"], (0.054, -0.030, 0.894), (0.063, 0.010, 0.565), 16, 0.009)[1:]
    )
    pts_sys_down_r = (
        seg(cardio_za["Aortic arch"], (0.008, -0.028, 1.364), (0.018, 0.024, 1.362), 8, 0.014)
        + seg(cardio_za["Thoracic aorta"], (0.018, 0.030, 1.358), (0.010, 0.018, 1.208), 14, 0.013)[1:]
        + seg(bp_aorta, (0.010, 0.008, 1.205), (0.003, -0.024, 1.030), 14, 0.012)[1:]
        + seg(cardio_za["Common iliac artery.r"], (-0.004, -0.026, 1.028), (-0.028, -0.012, 0.982), 6, 0.009)[1:]
        + seg(cardio_za["External iliac artery.r"], (-0.030, -0.010, 0.982), (-0.054, -0.026, 0.894), 8, 0.009)[1:]
        + seg(cardio_za["Femoral artery.r"], (-0.054, -0.030, 0.894), (-0.063, 0.010, 0.565), 16, 0.009)[1:]
    )
    pts_sys_up_l = (
        seg(cardio_za["Aortic arch"], (0.004, -0.030, 1.362), (0.016, -0.006, 1.394), 6, 0.014)
        + seg(cardio_za["Left common carotid artery"], (0.016, -0.006, 1.396), (0.027, 0.001, 1.485), 8, 0.007)[1:]
    )
    pts_sys_up_r = (
        seg(cardio_za["Aortic arch"], (0.004, -0.030, 1.362), (0.002, -0.018, 1.384), 5, 0.014)
        + seg(cardio_za["Brachiocephalic trunk"], (0.002, -0.018, 1.384), (-0.014, -0.015, 1.412), 5, 0.009)[1:]
        + seg(cardio_za["Right common carotid artery"], (-0.014, -0.015, 1.412), (-0.028, 0.001, 1.485), 8, 0.007)[1:]
    )

    all_vessels = (
        list(cardio_za.values())
        + list(bp_portal.values())
        + list(bp_hep_veins.values())
        + list(bp_hep_art.values())
        + [bp_aorta]
        + list(bp_ivc.values())
        + list(bp_ra_l.values())
        + list(bp_ra_r.values())
        + list(bp_rv_l.values())
        + list(bp_rv_r.values())
    )
    all_organs = [bp_liver] + k_body_l + k_body_r

    curve_specs = [
        ("CRV-glycerol_liver", pts_gly_liver),
        ("CRV-lactate_liver", pts_lac_liver),
        ("CRV-amino_liver", pts_ami_liver),
        ("CRV-sub_kidney_l", pts_sub_kid_l),
        ("CRV-sub_kidney_r", pts_sub_kid_r),
        ("CRV-glucose_liver_r", pts_glu_liver_r),
        ("CRV-glucose_liver_m", pts_glu_liver_m),
        ("CRV-glucose_kidney_l", pts_glu_kid_l),
        ("CRV-glucose_kidney_r", pts_glu_kid_r),
        ("CRV-sys_down_l", pts_sys_down_l),
        ("CRV-sys_down_r", pts_sys_down_r),
        ("CRV-sys_up_l", pts_sys_up_l),
        ("CRV-sys_up_r", pts_sys_up_r),
    ]

    curves: dict[str, bpy.types.Object] = {}
    bvh_reports: list[dict[str, Any]] = []
    total_pts = 0
    total_outside = 0
    total_clamped = 0

    for cname, cpts in curve_specs:
        rep = validate_and_clamp_lumen(
            curve_name=cname,
            pts=cpts,
            vessel_objs=all_vessels,
            organ_objs=all_organs,
            max_dist_m=0.020,
            clamp_outside=True,
            inward_margin_m=0.0012,
            raise_on_exceed=True,
        )
        clamped_pts = rep["points"]
        curves[cname] = build_curve_from_points(cname, clamped_pts, col_particles)
        bvh_reports.append({k: v for k, v in rep.items() if k != "points"})
        total_pts += rep["total_points"]
        total_outside += rep["outside_count"]
        total_clamped += rep["clamped_count"]

    bvh_summary = {
        "total_curves": len(bvh_reports),
        "total_points": total_pts,
        "total_inside": total_pts - total_outside,
        "total_outside": total_outside,
        "total_clamped": total_clamped,
        "all_zero_outside": total_outside == 0,
        "curves": bvh_reports,
    }
    bvh_report = out_dir / "bvh_lumen_report.json"
    bvh_report.write_text(json.dumps(bvh_summary, indent=2), encoding="utf-8")
    if total_outside > 0:
        raise RuntimeError(f"BVHTree lumen check failed: {total_outside} out-of-lumen points! See {bvh_report}")

    # Recenter object origins of BLENDED translucent objects for cleaner EEVEE depth sorting
    for o in [bp_liver_translucent, bp_gb, bp_diaphragm] + k_caps_l + k_caps_r + all_vessels:
        recenter_object_origin(o)

    # 8. Spawn metabolic particle streams
    me_gly = make_bead_mesh("MESH-ptl_glycerol", mat_ptl_gly, subdivisions=2)
    me_lac = make_bead_mesh("MESH-ptl_lactate", mat_ptl_lac, subdivisions=2)
    me_ami = make_bead_mesh("MESH-ptl_amino", mat_ptl_ami, subdivisions=2)
    me_glu = make_bead_mesh("MESH-ptl_glucose", mat_ptl_glu, subdivisions=2)

    micro_hide = [(115, 245)]
    all_macro_beads: list[bpy.types.Object] = []
    all_macro_beads += create_particle_stream("gly_liver", curves["CRV-glycerol_liver"], me_gly, col_particles, TOTAL_FRAMES, 14, 0.0031, [(360, 565, 1.0)], 90, micro_hide)
    all_macro_beads += create_particle_stream("lac_liver", curves["CRV-lactate_liver"], me_lac, col_particles, TOTAL_FRAMES, 14, 0.0031, [(360, 565, 1.0)], 90, micro_hide)
    all_macro_beads += create_particle_stream("ami_liver", curves["CRV-amino_liver"], me_ami, col_particles, TOTAL_FRAMES, 14, 0.0031, [(360, 565, 1.0)], 90, micro_hide)

    all_macro_beads += create_particle_stream("gly_kid_l", curves["CRV-sub_kidney_l"], me_gly, col_particles, TOTAL_FRAMES, 3, 0.0022, [(300, 545, 0.85)], 78, micro_hide)
    all_macro_beads += create_particle_stream("lac_kid_r", curves["CRV-sub_kidney_r"], me_lac, col_particles, TOTAL_FRAMES, 3, 0.0022, [(300, 545, 0.85)], 78, micro_hide)
    all_macro_beads += create_particle_stream("ami_kid_l", curves["CRV-sub_kidney_l"], me_ami, col_particles, TOTAL_FRAMES, 2, 0.0021, [(340, 545, 0.80)], 84, micro_hide)

    all_macro_beads += create_particle_stream("glu_liver_r", curves["CRV-glucose_liver_r"], me_glu, col_particles, TOTAL_FRAMES, 16, 0.0035, [(250, 775, 1.0)], 78, micro_hide)
    all_macro_beads += create_particle_stream("glu_liver_m", curves["CRV-glucose_liver_m"], me_glu, col_particles, TOTAL_FRAMES, 10, 0.0033, [(260, 775, 1.0)], 74, micro_hide)
    all_macro_beads += create_particle_stream("glu_kid_l", curves["CRV-glucose_kidney_l"], me_glu, col_particles, TOTAL_FRAMES, 3, 0.0021, [(305, 760, 0.72)], 96, micro_hide)
    all_macro_beads += create_particle_stream("glu_kid_r", curves["CRV-glucose_kidney_r"], me_glu, col_particles, TOTAL_FRAMES, 3, 0.0021, [(305, 760, 0.72)], 96, micro_hide)

    all_macro_beads += create_particle_stream("sys_down_l", curves["CRV-sys_down_l"], me_glu, col_particles, TOTAL_FRAMES, 16, 0.0036, [(500, 780, 1.0)], 96, micro_hide)
    all_macro_beads += create_particle_stream("sys_down_r", curves["CRV-sys_down_r"], me_glu, col_particles, TOTAL_FRAMES, 16, 0.0036, [(500, 780, 1.0)], 96, micro_hide)
    all_macro_beads += create_particle_stream("sys_up_l", curves["CRV-sys_up_l"], me_glu, col_particles, TOTAL_FRAMES, 6, 0.0030, [(515, 780, 1.0)], 54, micro_hide)
    all_macro_beads += create_particle_stream("sys_up_r", curves["CRV-sys_up_r"], me_glu, col_particles, TOTAL_FRAMES, 6, 0.0030, [(515, 780, 1.0)], 54, micro_hide)

    keyframe_hide_window(all_macro_beads, [(247, 780)], TOTAL_FRAMES)

    # 9. Macro <-> Micro visibility & shader animations
    # Macro context visible outside micro full-bleed window F115..F245
    macro_ctx_windows = [(1, context_end), (context_start, 780)]
    macro_all = (
        [body_shell, floor_shadow, skel_spine]
        + k_body_l
        + k_body_r
        + list(visc_za.values())
        + all_vessels
    )
    keyframe_hide_window(macro_all, macro_ctx_windows, TOTAL_FRAMES)

    # Solid liver (exact opaque Z-depth) vs translucent BLENDED liver (zero grain, completely hidden at kidney F305..F353!)
    keyframe_hide_window([bp_liver], [(1, tissue_start - 1), (tissue_end + 1, 288), (565, 780)], TOTAL_FRAMES)
    keyframe_hide_window([bp_liver_translucent], [(tissue_start, liver_clear_start), (liver_clear_end, tissue_end), (289, 304), (354, 564)], TOTAL_FRAMES)
    keyframe_hide_window([bp_gb], [(1, context_end), (context_start, 304), (354, 780)], TOTAL_FRAMES)

    # Ribs & real BodyParts3D Diaphragm only in full-body / wide torso
    keyframe_hide_window([skel_ribs], [(1, 95), (580, 780)], TOTAL_FRAMES)
    keyframe_hide_window([bp_diaphragm], [(1, 95), (585, 780)], TOTAL_FRAMES)

    # Kidney anterior caps visible until F300, then permanently hidden so coronal cutaway stays exposed
    keyframe_hide_window(k_caps_l + k_caps_r, [(1, context_end), (context_start, 300)], TOTAL_FRAMES)

    # Body glass & floor shadow
    for fr, val in ((1, 1.0), (95, 1.0), (fade_in, 0.55), (hidden_start, 0.0), (hidden_end, 0.0), (fade_out, 0.60), (580, 0.60), (665, 1.0), (TOTAL_FRAMES, 1.0)):
        keyframe_socket(s_body["alpha"], val, fr)
    for fr, val in ((1, 1.0), (fade_in, 1.0), (hidden_start, 0.0), (hidden_end, 0.0), (fade_out, 1.0), (TOTAL_FRAMES, 1.0)):
        keyframe_socket(sock_floor_alpha, val, fr)

    # Ribs, spine, diaphragm alpha (BLENDED)
    for fr, val in ((1, 0.24), (50, 0.24), (94, 0.0), (582, 0.0), (665, 0.24), (TOTAL_FRAMES, 0.24)):
        keyframe_socket(s_ribs["alpha"], val, fr)
    for fr, val in ((1, 0.28), (60, 0.28), (95, 0.14), (fade_in, 0.14), (hidden_start, 0.0), (hidden_end, 0.0), (fade_out, 0.14), (650, 0.28), (TOTAL_FRAMES, 0.28)):
        keyframe_socket(s_spine["alpha"], val, fr)
    for fr, val in ((1, 0.12), (45, 0.12), (94, 0.0), (590, 0.0), (675, 0.10), (TOTAL_FRAMES, 0.10)):
        keyframe_socket(s_diaph["alpha"], val, fr)

    # Kidney cap fade F280..F300 (BLENDED)
    for fr, val in ((1, 0.98), (fade_in, 0.98), (hidden_start, 0.0), (hidden_end, 0.0), (fade_out, 0.98), (280, 0.98), (300, 0.0), (TOTAL_FRAMES, 0.0)):
        keyframe_socket(s_k_cap["alpha"], val, fr)

    # Translucent liver dissolve F115..F126 (into micro), F234..F245 (out of micro),
    # hidden F305..F353 (kidney cutaway), and 0.42 during F372..F534 (portal vein tree!)
    for fr, val in (
        (1, 1.0), (liver_fade_in, liver_transition_alpha), (liver_clear_start, 0.0),
        (liver_clear_end, 0.0), (liver_fade_out, liver_transition_alpha),
        (289, 0.98), (304, 0.0), (354, 0.0), (372, 0.42), (534, 0.42),
        (564, 0.96), (TOTAL_FRAMES, 0.96),
    ):
        keyframe_socket(s_liver_trans["alpha"], val, fr)

    for fr, val in (
        (1, 0.96), (fade_in, 0.96), (hidden_start, 0.0), (hidden_end, 0.0), (fade_out, 0.96),
        (289, 0.96), (304, 0.0), (354, 0.0), (372, 0.72), (534, 0.72),
        (565, 0.92), (645, 0.92), (735, 0.85), (TOTAL_FRAMES, 0.85),
    ):
        keyframe_socket(s_gb["alpha"], val, fr)

    # Liver warm amber rim highlight (Sentence 3a + S4)
    for sock_rim in (s_liver["rim_mul"], s_liver_trans["rim_mul"]):
        for fr, val in ((1, 0.0), (242, 0.0), (258, 0.45), (288, 0.45), (304, 0.0), (354, 0.0), (374, 0.30), (530, 0.30), (565, 0.0), (TOTAL_FRAMES, 0.0)):
            keyframe_socket(sock_rim, val, fr)

    # Kidney structures stay strictly 1.0 solid opaque whenever visible (Fix 4: no dither!)
    for sock in (
        s_k_outer["alpha"], s_k_cortex["alpha"], s_k_col["alpha"],
        s_pyr_l["alpha"], s_pyr_r["alpha"], s_k_papilla["alpha"],
        s_k_hilum["alpha"], s_rp["alpha"],
    ):
        keyframe_socket(sock, 1.0, 1)
        keyframe_socket(sock, 1.0, TOTAL_FRAMES)

    # Kidney cortex warm highlight on cue F299..F363 ('Vỏ thận') + S4
    for sock in (s_k_cortex["rim_mul"], s_k_col["rim_mul"]):
        for fr, val in ((1, 0.0), (294, 0.0), (310, 0.32), (358, 0.32), (378, 0.18), (530, 0.18), (565, 0.0), (TOTAL_FRAMES, 0.0)):
            keyframe_socket(sock, val, fr)

    # Vessels alpha (BLENDED) — fade smoothly before camera enters liver F115..F245
    for sock in (s_art["alpha"], s_vein["alpha"], s_portal["alpha"], s_heart["alpha"]):
        for fr, val in ((1, 1.0), (fade_in, 1.0), (hidden_start, 0.0), (hidden_end, 0.0), (fade_out, 1.0), (645, 1.0), (735, 0.80), (TOTAL_FRAMES, 0.80)):
            keyframe_socket(sock, val, fr)

    # 10. World, Lighting, Zero-Rotation Log-Zoom Camera + DOF
    setup_netter_world()
    lights = setup_netter_lighting(
        col_studio,
        target=(0.0, -0.02, 1.15),
        micro_target=(-0.050, -0.065, 1.185),
        micro_window=(tissue_start, tissue_end),
        total_frames=TOTAL_FRAMES,
    )
    # Soften macro lights inside micro tissue so focused micro_key sculpts hepatocytes & RBC dimples cleanly
    macro_dim_start, macro_dim_end, macro_restore = (
        (114, 234, 246) if revised_transitions else (110, 233, 247)
    )
    for lkey, base_en in (("key", 115.0), ("fill", 42.0), ("rim", 38.0)):
        ld = lights[lkey].data
        for fr, mult in ((1, 1.0), (macro_dim_start, 1.0), (124, 0.35), (macro_dim_end, 0.35), (macro_restore, 1.0), (TOTAL_FRAMES, 1.0)):
            ld.energy = base_en * mult
            ld.keyframe_insert("energy", frame=fr)
    if "micro_key" in lights:
        mk = lights["micro_key"].data
        if hasattr(mk, "spread"):
            mk.spread = math.radians(62.0)

    cam_segments = [
        CameraSegment(1, 98, (0.000, -4.620, 0.860), (-0.035, -0.780, 1.180), -0.02, True),
        CameraSegment(98, 115, (-0.035, -0.780, 1.180), (-0.042, -0.185, 1.202), -0.065, True),
        CameraSegment(115, 128, (-0.042, -0.185, 1.202), (-0.050, -0.168, 1.185), -0.065, False),
        CameraSegment(128, 232, (-0.050, -0.168, 1.185), (-0.050, -0.150, 1.185), -0.065, False),
        CameraSegment(232, 245, (-0.050, -0.150, 1.185), (-0.042, -0.185, 1.202), -0.065, False),
        CameraSegment(245, 262, (-0.042, -0.185, 1.202), (-0.032, -0.580, 1.175), -0.065, True),
        CameraSegment(262, 290, (-0.032, -0.580, 1.175), (-0.025, -0.560, 1.170), -0.03, False),
        CameraSegment(290, 312, (-0.025, -0.560, 1.170), (0.002, -0.455, 1.098), 0.01, False),
        CameraSegment(312, 360, (0.002, -0.455, 1.098), (0.002, -0.445, 1.098), 0.01, False),
        CameraSegment(360, 382, (0.002, -0.445, 1.098), (-0.008, -0.720, 1.145), -0.02, True),
        CameraSegment(382, 532, (-0.008, -0.720, 1.145), (-0.008, -0.750, 1.145), -0.02, False),
        CameraSegment(532, 618, (-0.008, -0.750, 1.145), (0.000, -1.480, 1.180), -0.01, True),
        CameraSegment(618, 745, (0.000, -1.480, 1.180), (0.000, -4.620, 0.860), 0.00, True),
        CameraSegment(745, 780, (0.000, -4.620, 0.860), (0.000, -4.620, 0.860), 0.00, False),
    ]
    if not revised_transitions:
        cam_segments[1:3] = [
            CameraSegment(98, 112, (-0.035, -0.780, 1.180), (-0.050, -0.225, 1.185), -0.065, True),
            CameraSegment(112, 128, (-0.050, -0.225, 1.185), (-0.050, -0.168, 1.185)),
        ]
        cam_segments[4:6] = [
            CameraSegment(232, 246, (-0.050, -0.150, 1.185), (-0.050, -0.225, 1.185)),
            CameraSegment(246, 262, (-0.050, -0.225, 1.185), (-0.032, -0.580, 1.175), -0.065, True),
        ]
    cam = setup_log_zoom_camera(col_studio, cam_segments, TOTAL_FRAMES, lens=45.0)

    # Optical Depth of Field for microscopic cellular immersion (F115..F245)
    dof_start, full_blur_end, dof_end = (115, 236, 245) if revised_transitions else (112, 234, 246)
    dof_ramp_start = 115 if revised_transitions else 111
    dof_ramp_end = 245 if revised_transitions else 247
    focus_kf = [
        (1, 4.60),
        (dof_ramp_start, abs(evaluate_camera_position(dof_ramp_start, cam_segments)[1] - (-0.067))),
        (124, abs(evaluate_camera_position(124, cam_segments)[1] - (-0.067))),
        (150, abs(evaluate_camera_position(150, cam_segments)[1] - (-0.067))),
        (190, abs(evaluate_camera_position(190, cam_segments)[1] - (-0.067))),
        (full_blur_end, abs(evaluate_camera_position(full_blur_end, cam_segments)[1] - (-0.067))),
        (dof_ramp_end, abs(evaluate_camera_position(dof_ramp_end, cam_segments)[1] - (-0.067))),
        (270, 0.54),
        (TOTAL_FRAMES, 4.60),
    ]
    fstop_kf = [
        (1, 16.0),
        (dof_ramp_start, 16.0),
        (124, 1.8),
        (full_blur_end, 1.8),
        (dof_ramp_end, 16.0),
        (TOTAL_FRAMES, 16.0),
    ]
    configure_camera_dof(
        cam,
        focus_kf,
        fstop_kf,
        active_windows=[(dof_start, dof_end)],
        total_frames=TOTAL_FRAMES,
    )

    scene.render.resolution_percentage = resolution_percentage
    anchors = None
    if revised_transitions:
        # 11. Export 2D projected anchors
        world_anchors = {
            "liver": Vector((-0.055, -0.075, 1.185)),
            "kidney_cortex_r": k_ctx_pt_r,
            "kidney_cortex_l": k_ctx_pt_l,
            "glycerol_stream": pts_gly_liver[min(4, len(pts_gly_liver) - 1)],
            "lactate_stream": pts_lac_liver[min(9, len(pts_lac_liver) - 1)],
            "amino_stream": pts_ami_liver[min(2, len(pts_ami_liver) - 1)],
            "glucose_out": pts_glu_liver_r[min(6, len(pts_glu_liver_r) - 1)],
        }
        anchors = export_projected_anchors(
            scene=scene,
            cam=cam,
            total_frames=TOTAL_FRAMES,
            out_path=None,
            world_anchors=world_anchors,
            local_anchor_groups=[(micro_stage, micro_local_anchors)],
            fps=fps,
            res_x=RES_X * resolution_percentage // 100,
            res_y=RES_Y * resolution_percentage // 100,
        )

    # 12. Return render QA metadata
    credit = registry.credit_line()
    meta = {
        "fps": fps,
        "total_frames": TOTAL_FRAMES,
        "taa_samples": TAA_SAMPLES,
        "credit_line": credit,
        "sources_used": sorted(registry.used_sources),
        "total_loaded_records": len(registry.records),
        "liver_fused_faces": len(bp_liver.data.polygons),
        "liver_bbox_delta_mm": round(bbox_delta_mm, 2),
        "bvh_lumen_summary": {k: v for k, v in bvh_summary.items() if k != "curves"},
    }
    scene.frame_set(1)
    enforce_fps(scene, fps)
    return meta, anchors
