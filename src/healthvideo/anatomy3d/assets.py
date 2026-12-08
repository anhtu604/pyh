"""Anatomical asset loader & coordinate registration for Z-Anatomy, BodyParts3D, and HuBMAP.

Supports:
- English name / FMA ID / FJ file ID lookup into BodyParts3D 4.0 (with transitive leaf resolution)
- Selective FBX import from Z-Anatomy
- Multi-part GLB import + crosswalk.csv classification from HuBMAP Human Reference Atlas
- Registration transform loading from `registration.json` (supports 4x4 matrix or scale/rot/trans)
- Automatic `scene.render.fps = 30` enforcement after every import
- `AssetRegistry` tracking used datasets to auto-generate the Vietnamese credit line
"""
from __future__ import annotations

import csv
import json
import math
import re
from bisect import bisect_left
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import apply_smooth_shading, enforce_fps, join_objects

if TYPE_CHECKING:
    from .catalog import AssetCatalog

ANATOMY_ROOT = Path(__file__).resolve().parents[3] / "cache" / "anatomy3d"
ZANAT_DIR = ANATOMY_ROOT / "z-anatomy"
BP3D_DIR = ANATOMY_ROOT / "bodyparts3d"
BP3D_OBJ_DIR = BP3D_DIR / "obj" / "isa_BP3D_4.0_obj_99"
HUBMAP_DIR = ANATOMY_ROOT / "hubmap"

ZANAT_VISCERAL_KEEP: set[str] = {
    "Renal pelvis.l",
    "Renal pelvis.r",
    "Ureter.l",
    "Ureter.r",
}

ZANAT_CARDIO_KEEP: set[str] = {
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
REGIONS_EXCLUDE_PAT = re.compile(
    r"(\.(j|i)$|^Cross Section|^Hairs|^Eyebrow|^Eyelash)", re.IGNORECASE
)
LIMB_SKEL_KEEP_PAT = re.compile(
    r"^(Humerus|Radius|Ulna|Femur|Tibia|Fibula|Clavicle|Scapula)\.[lr]$|"
    r"^(Vertebra (C[5-7]|T\d+|L[1-5])|Body of sternum|Manubrium of sternum|Sacrum|Hip bone\.[lr])$"
)

# ---------------------------------------------------------------------------
# Registration transform helper
# ---------------------------------------------------------------------------
@dataclass
class RegistrationTransform:
    """Rigid/similarity transform mapping a source dataset into Z-Anatomy world meters."""

    scale: tuple[float, float, float] = (1.0, 1.0, 1.0)
    rotation_rad: tuple[float, float, float] = (0.0, 0.0, 0.0)
    translation: tuple[float, float, float] = (0.0, 0.0, 0.0)
    matrix_4x4: Sequence[Sequence[float]] | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RegistrationTransform:
        if "matrix_4x4" in data and data["matrix_4x4"] is not None:
            return cls(matrix_4x4=data["matrix_4x4"])
        if "matrix" in data and isinstance(data["matrix"], list) and len(data["matrix"]) == 4:
            return cls(matrix_4x4=data["matrix"])

        raw_scale = data.get("scale", data.get("uniform_scale", 1.0))
        if isinstance(raw_scale, (int, float)):
            scale = (float(raw_scale), float(raw_scale), float(raw_scale))
        else:
            scale = (float(raw_scale[0]), float(raw_scale[1]), float(raw_scale[2]))

        if "rotation_rad" in data:
            rot = tuple(float(v) for v in data["rotation_rad"])
        elif "rotation_euler_rad" in data:
            rot = tuple(float(v) for v in data["rotation_euler_rad"])
        elif "rotation_euler" in data:
            rot = tuple(float(v) for v in data["rotation_euler"])
        elif "rotation_deg" in data:
            rot = tuple(math.radians(float(v)) for v in data["rotation_deg"])
        else:
            rot = (0.0, 0.0, 0.0)

        raw_t = data.get("translation", data.get("translation_m", data.get("offset", (0.0, 0.0, 0.0))))
        trans = (float(raw_t[0]), float(raw_t[1]), float(raw_t[2]))
        return cls(scale=scale, rotation_rad=rot, translation=trans)

    def to_matrix(self) -> Any:
        """Return a Blender `mathutils.Matrix` (4x4)."""
        from mathutils import Euler, Matrix, Vector

        if self.matrix_4x4 is not None:
            return Matrix(self.matrix_4x4)
        mat_s = Matrix.Diagonal((self.scale[0], self.scale[1], self.scale[2], 1.0))
        mat_r = Euler(self.rotation_rad, "XYZ").to_matrix().to_4x4()
        mat_t = Matrix.Translation(Vector(self.translation))
        return mat_t @ mat_r @ mat_s


def load_registration_config(path: Path | str | None = None) -> dict[str, RegistrationTransform]:
    """Load named transforms from a `registration.json` file.

    Uses the built-in transforms if no file is supplied.
    Supports both canonical keys (`bodyparts3d_to_zanatomy`, `hubmap_kidney_left_to_zanatomy`,
    `hubmap_kidney_right_to_zanatomy`) and short aliases (`bodyparts3d`, `hubmap_kidney_l`,
    `hubmap_kidney_r`).
    """
    defaults: dict[str, RegistrationTransform] = {
        "bodyparts3d": RegistrationTransform(scale=(0.001, 0.001, 0.001), translation=(0.0, 0.0982, 0.07475)),
        "hubmap_kidney_l": RegistrationTransform(scale=(1.0, 1.0, 1.0), translation=(-0.00998, -0.00914, 0.80910)),
        "hubmap_kidney_r": RegistrationTransform(scale=(1.0, 1.0, 1.0), translation=(0.00518, -0.00330, 0.80852)),
    }
    if path is None:
        return defaults
    p = Path(path)

    raw = json.loads(p.read_text(encoding="utf-8"))
    transforms_dict = raw.get("transforms", raw)
    alias_map = {
        "bodyparts3d_to_zanatomy": "bodyparts3d",
        "hubmap_kidney_left_to_zanatomy": "hubmap_kidney_l",
        "hubmap_kidney_right_to_zanatomy": "hubmap_kidney_r",
    }
    if isinstance(transforms_dict, dict):
        for k, v in transforms_dict.items():
            if isinstance(v, dict) and any(
                key in v
                for key in (
                    "matrix",
                    "matrix_4x4",
                    "scale",
                    "uniform_scale",
                    "translation",
                    "translation_m",
                    "offset",
                    "rotation_rad",
                    "rotation_euler_rad",
                    "rotation_deg",
                    "rotation_euler",
                )
            ):
                xform = RegistrationTransform.from_dict(v)
                defaults[k] = xform
                if k in alias_map:
                    defaults[alias_map[k]] = xform
    return defaults


# ---------------------------------------------------------------------------
# BodyParts3D 4.0 index (FMA -> English -> transitive leaf FJ*.obj files)
# ---------------------------------------------------------------------------
class BodyParts3DIndex:
    """In-memory index of BodyParts3D 4.0 FMA concepts, inclusion hierarchy, and OBJ element files."""

    def __init__(self, bp3d_dir: Path = BP3D_DIR, obj_dir: Path = BP3D_OBJ_DIR) -> None:
        self.bp3d_dir = Path(bp3d_dir)
        self.obj_dir = Path(obj_dir)
        self.fma_to_name: dict[str, str] = {}
        self.fma_to_bp: dict[str, str] = {}
        self.name_to_fmas: dict[str, list[str]] = {}
        self.children_by_parent: dict[str, list[str]] = {}
        self.elements_by_fma: dict[str, list[str]] = {}
        self._loaded = False

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        parts_file = self.bp3d_dir / "isa_parts_list_e.txt"
        if parts_file.exists():
            with parts_file.open("r", encoding="utf-8", errors="replace") as f:
                header = f.readline()
                _ = header
                for line in f:
                    parts = line.rstrip("\r\n").split("\t")
                    if len(parts) < 3:
                        continue
                    fma, bp_id, en = parts[0].strip(), parts[1].strip(), parts[2].strip()
                    self.fma_to_name[fma] = en
                    self.fma_to_bp[fma] = bp_id
                    self.name_to_fmas.setdefault(en.lower(), []).append(fma)

        inc_file = self.bp3d_dir / "isa_inclusion_relation_list.txt"
        if inc_file.exists():
            with inc_file.open("r", encoding="utf-8", errors="replace") as f:
                f.readline()
                for line in f:
                    parts = line.rstrip("\r\n").split("\t")
                    if len(parts) < 4:
                        continue
                    parent_id, child_id = parts[0].strip(), parts[2].strip()
                    self.children_by_parent.setdefault(parent_id, []).append(child_id)

        elem_file = self.bp3d_dir / "isa_element_parts.txt"
        if elem_file.exists():
            with elem_file.open("r", encoding="utf-8", errors="replace") as f:
                f.readline()
                for line in f:
                    parts = line.rstrip("\r\n").split("\t")
                    if len(parts) < 3:
                        continue
                    fma, fj_id = parts[0].strip(), parts[2].strip()
                    self.elements_by_fma.setdefault(fma, []).append(fj_id)

        self._loaded = True

    def search(self, query: str, limit: int = 20) -> list[tuple[str, str, int]]:
        """Search BodyParts3D by FMA ID or English substring. Returns [(fma, name, n_elements)]."""
        self._ensure_loaded()
        q = query.strip().lower()
        results: list[tuple[str, str, int]] = []
        if q.upper().startswith("FMA") and q.upper() in self.fma_to_name:
            fma = q.upper()
            results.append((fma, self.fma_to_name[fma], len(self.resolve_element_ids(fma))))
            return results
        # Exact matches first, then substring matches
        exact = self.name_to_fmas.get(q, [])
        for fma in exact:
            results.append((fma, self.fma_to_name[fma], len(self.resolve_element_ids(fma))))
        for fma, name in self.fma_to_name.items():
            if fma in exact:
                continue
            if q in name.lower():
                results.append((fma, name, len(self.resolve_element_ids(fma))))
                if len(results) >= limit:
                    break
        return results

    def resolve_element_ids(self, fma_id: str, include_descendants: bool = True) -> list[str]:
        """Return unique sorted FJ element file IDs for an FMA concept (optionally including descendants)."""
        self._ensure_loaded()
        visited: set[str] = set()
        queue: deque[str] = deque([fma_id.upper()])
        elem_ids: set[str] = set()

        while queue:
            cur = queue.popleft()
            if cur in visited:
                continue
            visited.add(cur)
            for fj in self.elements_by_fma.get(cur, ()):
                elem_ids.add(fj)
            if include_descendants:
                for ch in self.children_by_parent.get(cur, ()):
                    if ch not in visited:
                        queue.append(ch)
        return sorted(elem_ids)

    def resolve_obj_paths(self, query: str, include_descendants: bool = True) -> list[Path]:
        """Resolve an FMA ID, FJ/BP file ID, or English name to existing `.obj` file paths."""
        self._ensure_loaded()
        q_clean = query.strip()
        q_up = q_clean.upper()

        # Direct FJ/BP filename (including mirrored 'M' suffix e.g. FJ1512M)
        if re.match(r"^(FJ|BP)\d+M?(\.obj)?$", q_up, re.IGNORECASE):
            stem = q_up.removesuffix(".OBJ")
            direct = self.obj_dir / f"{stem}.obj"
            if direct.exists():
                return [direct]

        # Direct FMA ID
        fma_ids: list[str] = []
        if q_up.startswith("FMA"):
            fma_ids = [q_up]
        else:
            q_low = q_clean.lower()
            if q_low in self.name_to_fmas:
                fma_ids = list(self.name_to_fmas[q_low])
            else:
                # Substring fallback (prefer shortest matching concept name)
                matches = [
                    (len(name), fma)
                    for fma, name in self.fma_to_name.items()
                    if q_low in name.lower()
                ]
                matches.sort()
                if matches:
                    fma_ids = [matches[0][1]]

        paths: list[Path] = []
        seen: set[str] = set()
        for fma in fma_ids:
            for fj in self.resolve_element_ids(fma, include_descendants=include_descendants):
                if fj in seen:
                    continue
                p = self.obj_dir / f"{fj}.obj"
                if p.exists():
                    seen.add(fj)
                    paths.append(p)
        return paths


# ---------------------------------------------------------------------------
# HuBMAP HRA index (GLB + crosswalk.csv)
# ---------------------------------------------------------------------------
class HuBMAPIndex:
    """Discovers HuBMAP reference organ GLBs and parses their `crosswalk.csv`."""

    def __init__(self, hubmap_dir: Path = HUBMAP_DIR) -> None:
        self.hubmap_dir = Path(hubmap_dir)

    def find_organ_dir(self, organ_key: str) -> Path:
        """Locate the latest version directory matching `organ_key` (e.g. 'kidney-male-left')."""
        if not self.hubmap_dir.exists():
            raise FileNotFoundError(f"HuBMAP directory not found: {self.hubmap_dir}")
        direct = self.hubmap_dir / organ_key
        if direct.is_dir():
            return direct
        key_low = organ_key.lower().replace("_", "-")
        candidates = sorted(
            [d for d in self.hubmap_dir.iterdir() if d.is_dir() and key_low in d.name.lower()],
            key=lambda p: p.name,
        )
        if not candidates:
            raise FileNotFoundError(f"No HuBMAP organ directory matching {organ_key!r} in {self.hubmap_dir}")
        return candidates[-1]

    def get_glb_and_crosswalk(self, organ_key: str) -> tuple[Path, dict[str, dict[str, str]]]:
        """Return (glb_path, crosswalk_by_node_name)."""
        organ_dir = self.find_organ_dir(organ_key)
        glbs = sorted(organ_dir.glob("*.glb"))
        if not glbs:
            raise FileNotFoundError(f"No .glb file found in {organ_dir}")
        crosswalk: dict[str, dict[str, str]] = {}
        cw_path = organ_dir / "crosswalk.csv"
        if cw_path.exists():
            with cw_path.open("r", encoding="utf-8", newline="") as f:
                reader = csv.DictReader(f)
                for row in reader:
                    node_name = (row.get("node_name") or "").strip()
                    if node_name:
                        crosswalk[node_name] = {
                            "ontology_id": (row.get("OntologyID") or "").strip(),
                            "label": (row.get("label") or "").strip(),
                        }
        return glbs[0], crosswalk

    @staticmethod
    def classify_kidney_part(node_name: str, label: str = "") -> str:
        """Classify a HuBMAP kidney mesh node into canonical semantic buckets."""
        text = f"{node_name} {label}".lower()
        if "capsule" in text:
            return "capsule"
        if "pyramid" in text:
            return "renal_pyramid"
        if "papilla" in text:
            return "renal_papilla"
        if "column" in text:
            return "renal_column"
        if "pelvis" in text or "calyx" in text or "calyces" in text or "ureter" in text:
            return "renal_pelvis"
        if "outer_cortex" in text or "outer cortex" in text:
            return "outer_cortex"
        if "cortex" in text:
            return "cortex"
        if "medulla" in text:
            return "medulla"
        if "hilum" in text:
            return "hilum"
        return "other"


# ---------------------------------------------------------------------------
# Blender AssetRegistry
# ---------------------------------------------------------------------------
@dataclass
class LoadedAssetRecord:
    name: str
    source: str
    query: str
    vertex_count: int
    face_count: int
    bbox_min: tuple[float, float, float]
    bbox_max: tuple[float, float, float]


def _bake_object_mesh(obj: Any, extra_matrix: Any | None = None) -> tuple[Any, tuple[float, float, float], tuple[float, float, float]]:
    """Bake object's matrix_world (and optional extra_matrix) into mesh vertices and reset transform."""
    import bmesh
    from mathutils import Matrix

    bm = bmesh.new()
    bm.from_mesh(obj.data)
    xform = extra_matrix @ obj.matrix_world if extra_matrix is not None else obj.matrix_world
    bm.transform(xform)
    bm.normal_update()
    bm.to_mesh(obj.data)
    bm.free()
    obj.matrix_world = Matrix.Identity(4)

    if len(obj.data.vertices) > 0:
        xs = [v.co.x for v in obj.data.vertices]
        ys = [v.co.y for v in obj.data.vertices]
        zs = [v.co.z for v in obj.data.vertices]
        bmin = (round(min(xs), 4), round(min(ys), 4), round(min(zs), 4))
        bmax = (round(max(xs), 4), round(max(ys), 4), round(max(zs), 4))
    else:
        bmin = (0.0, 0.0, 0.0)
        bmax = (0.0, 0.0, 0.0)
    return obj, bmin, bmax


def recenter_object_origin(obj: Any) -> Any:
    """Shift object origin to its mesh centroid without moving vertices in world space.

    Useful in EEVEE for `BLENDED` transparent objects whose depth sort uses object origin.
    """
    import bmesh
    from mathutils import Matrix, Vector

    if obj.type != "MESH" or obj.data is None or len(obj.data.vertices) == 0:
        return obj
    verts = obj.data.vertices
    acc = Vector((0.0, 0.0, 0.0))
    for v in verts:
        acc += obj.matrix_world @ v.co
    centroid = acc / len(verts)

    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bm.transform(obj.matrix_world)
    for v in bm.verts:
        v.co -= centroid
    bm.normal_update()
    bm.to_mesh(obj.data)
    bm.free()

    obj.matrix_world = Matrix.Translation(centroid)
    return obj


def fuse_segmented_organ_shell(
    objs: list[Any],
    name: str,
    col: Any,
    voxel_size: float = 0.0022,
    pre_inflate: float = 0.0012,
    post_deflate: float = 0.0008,
    smooth_iterations: int = 10,
    smooth_factor: float = 0.5,
    decimate_target_faces: int = 24000,
    merge_dist: float = 0.0008,
    remove_sources: bool = True,
) -> Any:
    """Fuse multi-segment anatomical organ meshes (e.g. Couinaud liver lobes) into one seamless shell.

    Workflow:
    1. Combine world-space meshes and slightly pre-inflate along normals to bridge inter-lobar gaps.
    2. Merge doubles and apply Voxel Remesh + Smooth modifiers to erase segment seams & internal septa.
    3. Bake evaluated mesh, optionally deflate slightly back toward original silhouette, and decimate cleanly.
    """
    import bmesh
    import bpy

    bm = bmesh.new()
    for o in objs:
        if o.type != "MESH" or o.data is None or len(o.data.vertices) == 0:
            continue
        bm_tmp = bmesh.new()
        bm_tmp.from_mesh(o.data)
        bm_tmp.transform(o.matrix_world)
        me_tmp = bpy.data.meshes.new("_tmp_fuse_part")
        bm_tmp.to_mesh(me_tmp)
        bm_tmp.free()
        bm.from_mesh(me_tmp)
        bpy.data.meshes.remove(me_tmp)

    if len(bm.verts) == 0:
        bm.free()
        raise ValueError(f"fuse_segmented_organ_shell({name!r}) received no valid mesh geometry")

    bm.normal_update()
    if pre_inflate != 0.0:
        for v in bm.verts:
            v.co += v.normal * pre_inflate
    if merge_dist > 0.0:
        bmesh.ops.remove_doubles(bm, verts=bm.verts[:], dist=merge_dist)
    bm.normal_update()

    me_raw = bpy.data.meshes.new(f"_tmp_{name}_raw")
    bm.to_mesh(me_raw)
    bm.free()

    tmp_obj = bpy.data.objects.new(f"_tmp_{name}_remesh", me_raw)
    col.objects.link(tmp_obj)

    mod_remesh = tmp_obj.modifiers.new("Remesh", "REMESH")
    mod_remesh.mode = "VOXEL"
    mod_remesh.voxel_size = voxel_size
    mod_remesh.use_smooth_shade = True

    if smooth_iterations > 0:
        mod_smooth = tmp_obj.modifiers.new("Smooth", "SMOOTH")
        mod_smooth.factor = smooth_factor
        mod_smooth.iterations = smooth_iterations

    deps = bpy.context.evaluated_depsgraph_get()
    eval_obj = tmp_obj.evaluated_get(deps)
    me_eval = bpy.data.meshes.new_from_object(eval_obj)
    me_eval.name = name

    bpy.data.objects.remove(tmp_obj, do_unlink=True)
    bpy.data.meshes.remove(me_raw)

    if post_deflate != 0.0 and len(me_eval.vertices) > 0:
        bm_post = bmesh.new()
        bm_post.from_mesh(me_eval)
        bm_post.normal_update()
        for v in bm_post.verts:
            v.co -= v.normal * post_deflate
        bm_post.normal_update()
        bm_post.to_mesh(me_eval)
        bm_post.free()

    out = bpy.data.objects.new(name, me_eval)
    col.objects.link(out)

    if decimate_target_faces > 0 and len(me_eval.polygons) > decimate_target_faces:
        mod_dec = out.modifiers.new("Decimate", "DECIMATE")
        mod_dec.ratio = max(0.05, min(1.0, decimate_target_faces / float(len(me_eval.polygons))))
        deps2 = bpy.context.evaluated_depsgraph_get()
        eval_dec = out.evaluated_get(deps2)
        me_dec = bpy.data.meshes.new_from_object(eval_dec)
        me_dec.name = f"{name}_mesh"
        out.modifiers.remove(mod_dec)
        old_me = out.data
        out.data = me_dec
        bpy.data.meshes.remove(old_me)

    apply_smooth_shading(out)

    if remove_sources:
        for o in objs:
            if o.name in bpy.data.objects:
                bpy.data.objects.remove(o, do_unlink=True)

    return out


@dataclass
class AssetRegistry:
    """Unified Blender loader that tracks used datasets and generates the Vietnamese credit line."""

    zanat_dir: Path = ZANAT_DIR
    bp3d_dir: Path = BP3D_DIR
    bp3d_obj_dir: Path = BP3D_OBJ_DIR
    hubmap_dir: Path = HUBMAP_DIR
    registration_path: Path | None = None
    fps: int = 30
    catalog: AssetCatalog | None = None

    used_sources: set[str] = field(default_factory=set)
    records: list[LoadedAssetRecord] = field(default_factory=list)
    transforms: dict[str, RegistrationTransform] = field(default_factory=dict)
    registration_data: dict[str, Any] = field(default_factory=dict)
    bp3d_index: BodyParts3DIndex = field(init=False)
    hubmap_index: HuBMAPIndex = field(init=False)

    def __post_init__(self) -> None:
        self.bp3d_index = BodyParts3DIndex(self.bp3d_dir, self.bp3d_obj_dir)
        self.hubmap_index = HuBMAPIndex(self.hubmap_dir)
        reg_p = self.registration_path
        if reg_p is not None:
            self.registration_data = json.loads(reg_p.read_text(encoding="utf-8"))
        loaded = load_registration_config(reg_p)
        for k, v in loaded.items():
            self.transforms.setdefault(k, v)

    def load_registered_bp3d_group(
        self,
        group_name: str,
        target_col: Any,
        domain: str = "auto",
        name: str | None = None,
        join: bool = True,
        side_filter: str | None = None,
        transform: RegistrationTransform | None = None,
    ) -> Any:
        """Load a pre-verified BodyParts3D group from the catalog or an explicit legacy registration.

        `side_filter` may be `'left'`, `'right'`, or `None` (loads both sides).
        """
        import bpy

        if self.catalog is not None:
            asset = self.catalog.require(group_name)
            if asset.source != "bodyparts3d" or not asset.elements:
                raise ValueError(f"{group_name!r} is not a BodyParts3D mesh group")
            raw_items = [{"obj_file": part.file, "en_name": part.name} for part in asset.elements]
            transform = transform or RegistrationTransform(matrix_4x4=asset.registration)
        else:
            lookup = self.registration_data.get("bodyparts3d_lookup", {})
            domains = ("s03s04", "s09_muscles") if domain == "auto" else (domain,)
            entry = next((lookup[d][group_name] for d in domains if group_name in lookup.get(d, {})), None)
            if entry is None:
                raise KeyError(f"Group {group_name!r} not found in registration.json bodyparts3d_lookup")
            raw_items = (
                entry.get("elements") or entry.get("obj_files") or entry.get("files")
                or entry.get("element_files") or []
            )
        obj_paths: list[Path] = []
        sf = side_filter.lower() if side_filter else None
        for item in raw_items:
            if isinstance(item, dict):
                en_name = str(item.get("en_name", "")).lower()
                if sf == "left" and "right" in en_name and "left" not in en_name:
                    continue
                if sf == "right" and "left" in en_name and "right" not in en_name:
                    continue
                fname = item.get("obj_file") or f"{item.get('element_id', '')}.obj"
            else:
                fname = str(item) if str(item).endswith(".obj") else f"{item}.obj"
            p = Path(fname) if Path(fname).is_absolute() else self.bp3d_obj_dir / fname
            if p.exists():
                obj_paths.append(p)
        if not obj_paths:
            raise FileNotFoundError(f"Registered group {group_name!r} (side={side_filter}) has 0 existing OBJ files")

        xform = transform or self.transforms.get("bodyparts3d") or RegistrationTransform(scale=(0.001, 0.001, 0.001))
        reg_mat = xform.to_matrix()
        loaded_objs: list[Any] = []
        for p in obj_paths:
            before = set(bpy.data.objects)
            if hasattr(bpy.ops.wm, "obj_import"):
                bpy.ops.wm.obj_import(filepath=str(p), forward_axis="Y", up_axis="Z")
            else:
                bpy.ops.import_scene.obj(filepath=str(p), axis_forward="Y", axis_up="Z")
            bpy.context.view_layer.update()
            enforce_fps(fps=self.fps)
            for o in bpy.data.objects:
                if o in before:
                    continue
                if o.type != "MESH" or o.data is None or len(o.data.vertices) == 0:
                    bpy.data.objects.remove(o, do_unlink=True)
                    continue
                _bake_object_mesh(o, extra_matrix=reg_mat)
                for c in list(o.users_collection):
                    c.objects.unlink(o)
                target_col.objects.link(o)
                apply_smooth_shading(o)
                loaded_objs.append(o)

        bpy.ops.outliner.orphans_purge(do_local_ids=True, do_linked_ids=True, do_recursive=True)
        enforce_fps(fps=self.fps)

        if join and loaded_objs:
            out_name = name or f"GEO-bp3d_{group_name}"
            joined = join_objects(loaded_objs, out_name, target_col, merge_dist=0.0)
            self._record_obj(joined, "bodyparts3d", f"group:{group_name}")
            return joined
        for o in loaded_objs:
            self._record_obj(o, "bodyparts3d", f"group:{group_name}")
        return loaded_objs

    def _record_obj(self, obj: Any, source: str, query: str) -> None:
        self.used_sources.add(source)
        verts = obj.data.vertices if obj.type == "MESH" and obj.data else []
        polys = obj.data.polygons if obj.type == "MESH" and obj.data else []
        if len(verts) > 0:
            xs = [v.co.x for v in verts]
            ys = [v.co.y for v in verts]
            zs = [v.co.z for v in verts]
            bmin = (round(min(xs), 4), round(min(ys), 4), round(min(zs), 4))
            bmax = (round(max(xs), 4), round(max(ys), 4), round(max(zs), 4))
        else:
            bmin = (0.0, 0.0, 0.0)
            bmax = (0.0, 0.0, 0.0)
        self.records.append(
            LoadedAssetRecord(
                name=obj.name,
                source=source,
                query=query,
                vertex_count=len(verts),
                face_count=len(polys),
                bbox_min=bmin,
                bbox_max=bmax,
            )
        )

    def load_zanatomy(
        self,
        fbx_name: str,
        keep_fn_or_names: Callable[[Any], bool] | set[str] | list[str],
        target_col: Any,
        join_name: str | None = None,
        merge_dist: float = 0.0,
    ) -> dict[str, Any] | Any:
        """Selectively import objects from a Z-Anatomy FBX, bake world transforms, and enforce fps=30."""
        import bmesh
        import bpy

        fbx_path = Path(fbx_name) if Path(fbx_name).is_absolute() else self.zanat_dir / fbx_name
        if not fbx_path.exists():
            raise FileNotFoundError(f"Z-Anatomy FBX not found: {fbx_path}")

        if callable(keep_fn_or_names):
            keep_fn = keep_fn_or_names
        else:
            allowed = set(keep_fn_or_names)
            keep_fn = lambda o: o.type == "MESH" and o.name in allowed

        before = set(bpy.data.objects)
        bpy.ops.import_scene.fbx(filepath=str(fbx_path))
        bpy.context.view_layer.update()
        enforce_fps(fps=self.fps)

        imported = [o for o in bpy.data.objects if o not in before]
        kept: dict[str, Any] = {}
        to_delete = []

        for o in imported:
            if keep_fn(o):
                bm = bmesh.new()
                bm.from_mesh(o.data)
                bm.transform(o.matrix_world)
                bm.normal_update()
                new_mesh = bpy.data.meshes.new(o.name)
                bm.to_mesh(new_mesh)
                bm.free()

                new_obj = bpy.data.objects.new(o.name, new_mesh)
                target_col.objects.link(new_obj)
                apply_smooth_shading(new_obj)
                kept[o.name] = new_obj
            to_delete.append(o)

        for o in to_delete:
            bpy.data.objects.remove(o, do_unlink=True)
        bpy.ops.outliner.orphans_purge(do_local_ids=True, do_linked_ids=True, do_recursive=True)
        enforce_fps(fps=self.fps)

        if join_name is not None and kept:
            joined = join_objects(list(kept.values()), join_name, target_col, merge_dist=merge_dist)
            self._record_obj(joined, "z-anatomy", f"{fbx_path.name} -> {join_name}")
            return joined

        for obj in kept.values():
            self._record_obj(obj, "z-anatomy", fbx_path.name)
        return kept

    def load_bodyparts3d(
        self,
        query: str,
        target_col: Any,
        name: str | None = None,
        include_descendants: bool = True,
        join: bool = True,
        transform: RegistrationTransform | None = None,
        transform_key: str = "bodyparts3d",
    ) -> Any:
        """Load BodyParts3D OBJ leaf meshes for an FMA ID, FJ ID, or English name."""
        import bpy

        obj_paths = self.bp3d_index.resolve_obj_paths(query, include_descendants=include_descendants)
        if not obj_paths:
            raise FileNotFoundError(f"BodyParts3D query {query!r} resolved to 0 OBJ files in {self.bp3d_obj_dir}")

        xform = transform or self.transforms.get(transform_key) or RegistrationTransform(scale=(0.001, 0.001, 0.001))
        reg_mat = xform.to_matrix()

        loaded_objs: list[Any] = []
        for p in obj_paths:
            before = set(bpy.data.objects)
            if hasattr(bpy.ops.wm, "obj_import"):
                bpy.ops.wm.obj_import(filepath=str(p), forward_axis="Y", up_axis="Z")
            else:
                bpy.ops.import_scene.obj(filepath=str(p), axis_forward="Y", axis_up="Z")
            bpy.context.view_layer.update()
            enforce_fps(fps=self.fps)

            for o in bpy.data.objects:
                if o in before:
                    continue
                if o.type != "MESH" or o.data is None or len(o.data.vertices) == 0:
                    bpy.data.objects.remove(o, do_unlink=True)
                    continue
                _bake_object_mesh(o, extra_matrix=reg_mat)
                for c in list(o.users_collection):
                    c.objects.unlink(o)
                target_col.objects.link(o)
                apply_smooth_shading(o)
                loaded_objs.append(o)

        bpy.ops.outliner.orphans_purge(do_local_ids=True, do_linked_ids=True, do_recursive=True)
        enforce_fps(fps=self.fps)

        if join and loaded_objs:
            out_name = name or f"GEO-bp3d_{re.sub(r'[^a-zA-Z0-9_]+', '_', query).strip('_')}"
            joined = join_objects(loaded_objs, out_name, target_col, merge_dist=0.0)
            self._record_obj(joined, "bodyparts3d", query)
            return joined

        for o in loaded_objs:
            self._record_obj(o, "bodyparts3d", query)
        return loaded_objs

    def load_hubmap(
        self,
        organ_key: str,
        target_col: Any,
        transform: RegistrationTransform | None = None,
        transform_key: str | None = None,
        prefix: str | None = None,
    ) -> dict[str, list[Any]]:
        """Import a HuBMAP GLB organ, classify meshes via crosswalk.csv, apply registration, and enforce fps=30.

        Returns a dict mapping semantic bucket name -> list of Blender mesh objects,
        plus `'all'` containing all imported mesh objects.
        """
        import bpy

        glb_path, crosswalk = self.hubmap_index.get_glb_and_crosswalk(organ_key)
        tkey = transform_key
        if tkey is None:
            if "left" in organ_key.lower():
                tkey = "hubmap_kidney_l"
            elif "right" in organ_key.lower():
                tkey = "hubmap_kidney_r"
            else:
                tkey = organ_key
        xform = transform or self.transforms.get(tkey) or RegistrationTransform()
        reg_mat = xform.to_matrix()

        before = set(bpy.data.objects)
        bpy.ops.import_scene.gltf(filepath=str(glb_path))
        bpy.context.view_layer.update()
        enforce_fps(fps=self.fps)

        imported = [o for o in bpy.data.objects if o not in before]
        buckets: dict[str, list[Any]] = {"all": []}
        to_remove: list[Any] = []

        for o in imported:
            if o.type != "MESH" or o.data is None or len(o.data.vertices) == 0:
                to_remove.append(o)
                continue
            orig_name = o.name
            base_node = re.sub(r"\.\d+$", "", orig_name)
            cw = crosswalk.get(base_node) or crosswalk.get(orig_name) or {}
            label = cw.get("label", "")
            bucket = self.hubmap_index.classify_kidney_part(base_node, label)

            _bake_object_mesh(o, extra_matrix=reg_mat)
            o.parent = None
            for c in list(o.users_collection):
                c.objects.unlink(o)
            target_col.objects.link(o)
            apply_smooth_shading(o)
            if prefix:
                o.name = f"{prefix}_{base_node}"
            o["hubmap_node"] = base_node
            o["hubmap_label"] = label
            o["hubmap_bucket"] = bucket

            buckets.setdefault(bucket, []).append(o)
            buckets["all"].append(o)
            self._record_obj(o, "hubmap", f"{organ_key}:{base_node}")

        for o in to_remove:
            if o.name in bpy.data.objects:
                bpy.data.objects.remove(o, do_unlink=True)
        bpy.ops.outliner.orphans_purge(do_local_ids=True, do_linked_ids=True, do_recursive=True)
        enforce_fps(fps=self.fps)
        return buckets

    def credit_line(self) -> str:
        """Auto-generate the Vietnamese attribution line for only the datasets actually used."""
        from .catalog import source_credit_line

        return source_credit_line(self.used_sources)

    def write_inventory(self, out_path: Path | str) -> None:
        """Write a readable inventory.txt documenting every loaded mesh and its source dataset."""
        p = Path(out_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        lines = [
            "# 3D Anatomical Asset Inventory",
            f"# Credit line: {self.credit_line()}",
            f"# Sources used: {', '.join(sorted(self.used_sources))}",
            f"# Total meshes: {len(self.records)}",
            "",
        ]
        for rec in self.records:
            lines.append(
                f"- {rec.name} | source={rec.source} | query={rec.query} "
                f"| verts={rec.vertex_count} faces={rec.face_count} "
                f"| bbox={rec.bbox_min}..{rec.bbox_max}"
            )
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")


def mesh_centroid(obj: Any) -> Any:
    """Return the world-space vertex centroid of a Blender mesh object."""
    from mathutils import Vector

    verts = obj.data.vertices
    if not verts:
        return Vector((0.0, 0.0, 0.0))
    acc = Vector((0.0, 0.0, 0.0))
    mw = obj.matrix_world
    for v in verts:
        acc += mw @ v.co
    return acc / len(verts)


def world_bbox(objs: Sequence[Any]) -> tuple[Any, Any]:
    """Compute world-space axis-aligned bounding box `(bmin, bmax)` across mesh objects."""
    from mathutils import Vector

    xs: list[float] = []
    ys: list[float] = []
    zs: list[float] = []
    for o in objs:
        if o.type != "MESH" or o.data is None:
            continue
        mw = o.matrix_world
        for v in o.data.vertices:
            w = mw @ v.co
            xs.append(w.x)
            ys.append(w.y)
            zs.append(w.z)
    if not xs:
        return Vector((0.0, 0.0, 0.0)), Vector((0.0, 0.0, 0.0))
    return Vector((min(xs), min(ys), min(zs))), Vector((max(xs), max(ys), max(zs)))


def assign_material(obj: Any, mat: Any) -> None:
    """Replace all material slots on `obj` with a single `mat`."""
    obj.data.materials.clear()
    obj.data.materials.append(mat)


def read_bp3d_obj_world_vertices(
    obj_path: Path,
    registration: Sequence[Sequence[float]],
) -> list[tuple[float, float, float]]:
    """Parse `v x y z` lines from a BodyParts3D OBJ and apply a 4x4 affine registration matrix."""
    if len(registration) != 4 or any(len(row) != 4 for row in registration):
        raise ValueError("registration must be a 4x4 matrix")
    r0, r1, r2, _ = registration
    vertices: list[tuple[float, float, float]] = []
    with Path(obj_path).open("r", encoding="utf-8", errors="replace") as f:
        for raw_line in f:
            line = raw_line.strip()
            if not line.startswith(("v ", "v\t")):
                continue
            parts = line.split()
            if len(parts) < 4 or parts[0] != "v":
                continue
            x, y, z = float(parts[1]), float(parts[2]), float(parts[3])
            vertices.append(
                (
                    r0[0] * x + r0[1] * y + r0[2] * z + r0[3],
                    r1[0] * x + r1[1] * y + r1[2] * z + r1[3],
                    r2[0] * x + r2[1] * y + r2[2] * z + r2[3],
                )
            )
    return vertices


def _prepare_z_index(
    pts: Sequence[tuple[float, float, float]],
) -> tuple[list[tuple[float, float, float]], list[float]]:
    ordered = sorted(pts, key=lambda p: p[2])
    return ordered, [p[2] for p in ordered]


def _min_dist_indexed(
    point: tuple[float, float, float],
    ordered: Sequence[tuple[float, float, float]],
    zs: Sequence[float],
) -> float:
    vx, vy, vz = point
    n = len(ordered)
    idx = bisect_left(zs, vz)
    lo = idx - 1
    hi = idx
    best_sq = math.inf
    while lo >= 0 or hi < n:
        if hi < n and (lo < 0 or (zs[hi] - vz) <= (vz - zs[lo])):
            dz = zs[hi] - vz
            if dz * dz >= best_sq:
                hi = n
            else:
                px, py, _ = ordered[hi]
                d2 = (vx - px) ** 2 + (vy - py) ** 2 + dz * dz
                best_sq = min(best_sq, d2)
                hi += 1
        elif lo >= 0:
            dz = vz - zs[lo]
            if dz * dz >= best_sq:
                lo = -1
            else:
                px, py, _ = ordered[lo]
                d2 = (vx - px) ** 2 + (vy - py) ** 2 + dz * dz
                best_sq = min(best_sq, d2)
                lo -= 1
    return math.sqrt(best_sq)


def _esophagus_cross_section_center(
    verts: Sequence[tuple[float, float, float]],
    z_target: float,
    half_band: float = 0.008,
) -> tuple[float, float, float]:
    """Compute `(mean_x, mean_y, mean_z)` of vertices in `[z_target - band, z_target + band]`."""
    if not verts:
        raise ValueError("esophagus_verts must not be empty")
    band = half_band if half_band > 0.0 else 0.008
    min_needed = min(3, len(verts))
    z_span = max(v[2] for v in verts) - min(v[2] for v in verts)
    max_band = max(band, z_span + 1.0)
    selected = [v for v in verts if z_target - band <= v[2] <= z_target + band]
    while len(selected) < min_needed and band < max_band:
        band *= 2.0
        selected = [v for v in verts if z_target - band <= v[2] <= z_target + band]
    if len(selected) < min_needed:
        selected = sorted(verts, key=lambda v: abs(v[2] - z_target))[:min_needed]
    n = float(len(selected))
    return (
        sum(v[0] for v in selected) / n,
        sum(v[1] for v in selected) / n,
        sum(v[2] for v in selected) / n,
    )


def compute_esophagus_narrowing_anchors(
    esophagus_verts: Sequence[tuple[float, float, float]],
    *,
    aortic_arch_verts: Sequence[tuple[float, float, float]] | None = None,
    left_main_bronchus_verts: Sequence[tuple[float, float, float]] | None = None,
    diaphragm_verts: Sequence[tuple[float, float, float]] | None = None,
    trachea_verts: Sequence[tuple[float, float, float]] | None = None,
) -> dict[str, tuple[float, float, float]]:
    """Compute upper, aortic/bronchial, and lower esophageal narrowing centerline anchors."""
    if not esophagus_verts:
        raise ValueError("esophagus_verts must not be empty")

    min_z = min(v[2] for v in esophagus_verts)
    max_z = max(v[2] for v in esophagus_verts)

    if trachea_verts:
        max_z_trachea = max(p[2] for p in trachea_verts)
        trachea_top = [p for p in trachea_verts if p[2] >= max_z_trachea - 0.015]
        trach_ord, trach_zs = _prepare_z_index(trachea_top)
        v_upper = min(esophagus_verts, key=lambda v: _min_dist_indexed(v, trach_ord, trach_zs))
        z_upper = v_upper[2]
    else:
        z_upper = max_z

    if aortic_arch_verts or left_main_bronchus_verts:
        arch_idx = _prepare_z_index(aortic_arch_verts) if aortic_arch_verts else None
        lmb_idx = _prepare_z_index(left_main_bronchus_verts) if left_main_bronchus_verts else None

        def _aortic_score(v: tuple[float, float, float]) -> float:
            total = 0.0
            if arch_idx is not None:
                total += _min_dist_indexed(v, *arch_idx)
            if lmb_idx is not None:
                total += _min_dist_indexed(v, *lmb_idx)
            return total

        v_aortic = min(esophagus_verts, key=_aortic_score)
        z_aortic = v_aortic[2]
    else:
        z_aortic = min_z + 0.65 * (max_z - min_z)

    if diaphragm_verts:
        pad = 0.05
        ex0 = min(v[0] for v in esophagus_verts) - pad
        ex1 = max(v[0] for v in esophagus_verts) + pad
        ey0 = min(v[1] for v in esophagus_verts) - pad
        ey1 = max(v[1] for v in esophagus_verts) + pad
        diaph_near = [
            p for p in diaphragm_verts if ex0 <= p[0] <= ex1 and ey0 <= p[1] <= ey1
        ]
        if diaph_near:
            diaph_ord, diaph_zs = _prepare_z_index(diaph_near)
            dists = [_min_dist_indexed(v, diaph_ord, diaph_zs) for v in esophagus_verts]
            min_overall = min(dists)
            band_verts = [
                v for v, dist in zip(esophagus_verts, dists) if dist <= min_overall + 0.003
            ]
            z_hiatus = sum(v[2] for v in band_verts) / float(len(band_verts))
        else:
            z_hiatus = min_z
    else:
        z_hiatus = min_z

    return {
        "esophagus_narrow_upper": _esophagus_cross_section_center(esophagus_verts, z_upper),
        "esophagus_narrow_aortic": _esophagus_cross_section_center(esophagus_verts, z_aortic),
        "esophagus_narrow_lower": _esophagus_cross_section_center(esophagus_verts, z_hiatus),
    }


def _load_catalog_asset_world_vertices(
    obj_dir: Path,
    asset: Any,
    *,
    fma_id_filter: str | None = None,
) -> list[tuple[float, float, float]]:
    if asset.source != "bodyparts3d":
        raise ValueError(f"Expected bodyparts3d asset, got {asset.source!r}")
    if asset.elements:
        elements = [
            e for e in asset.elements if fma_id_filter is None or e.id == fma_id_filter
        ]
    elif asset.file and (fma_id_filter is None or asset.id == fma_id_filter):
        elements = [asset]
    else:
        elements = []
    if not elements:
        raise ValueError(
            f"No matching BodyParts3D elements found (fma_id_filter={fma_id_filter!r})"
        )
    verts: list[tuple[float, float, float]] = []
    for elem in elements:
        obj_path = obj_dir / elem.file
        if not obj_path.is_file():
            raise FileNotFoundError(f"BodyParts3D OBJ not found: {obj_path}")
        verts.extend(read_bp3d_obj_world_vertices(obj_path, asset.registration))
    return verts


def esophagus_narrowing_anchors_from_catalog(
    asset_root: Path,
    catalog: AssetCatalog,
    *,
    esophagus_verts: Sequence[tuple[float, float, float]] | None = None,
    aortic_arch_verts: Sequence[tuple[float, float, float]] | None = None,
    left_main_bronchus_verts: Sequence[tuple[float, float, float]] | None = None,
    diaphragm_verts: Sequence[tuple[float, float, float]] | None = None,
    trachea_verts: Sequence[tuple[float, float, float]] | None = None,
) -> dict[str, tuple[float, float, float]]:
    """Resolve BP3D reference meshes from `catalog` and compute the 3 esophageal narrowing anchors."""
    obj_dir = Path(asset_root) / "bodyparts3d" / "obj" / "isa_BP3D_4.0_obj_99"
    esoph = (
        esophagus_verts
        if esophagus_verts is not None
        else _load_catalog_asset_world_vertices(obj_dir, catalog.require("esophagus"))
    )
    arch = (
        aortic_arch_verts
        if aortic_arch_verts is not None
        else _load_catalog_asset_world_vertices(
            obj_dir, catalog.require("thoracic_aorta"), fma_id_filter="FMA3768"
        )
    )
    lmb = (
        left_main_bronchus_verts
        if left_main_bronchus_verts is not None
        else _load_catalog_asset_world_vertices(obj_dir, catalog.require("left_main_bronchus"))
    )
    diaph = (
        diaphragm_verts
        if diaphragm_verts is not None
        else _load_catalog_asset_world_vertices(obj_dir, catalog.require("diaphragm"))
    )
    trach = (
        trachea_verts
        if trachea_verts is not None
        else _load_catalog_asset_world_vertices(obj_dir, catalog.require("trachea"))
    )
    return compute_esophagus_narrowing_anchors(
        esoph,
        aortic_arch_verts=arch,
        left_main_bronchus_verts=lmb,
        diaphragm_verts=diaph,
        trachea_verts=trach,
    )


def trim_mesh_below_z(obj: Any, z_min: float) -> Any:
    """Slice away geometry below `z_min` and cap the cut ring (e.g. proximal ureter)."""
    import bmesh
    from mathutils import Vector

    if obj.type != "MESH" or obj.data is None or len(obj.data.vertices) == 0:
        return obj
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bm.transform(obj.matrix_world)
    res = bmesh.ops.bisect_plane(
        bm,
        geom=bm.verts[:] + bm.edges[:] + bm.faces[:],
        plane_co=Vector((0.0, 0.0, float(z_min))),
        plane_no=Vector((0.0, 0.0, -1.0)),
        clear_outer=True,
        clear_inner=False,
    )
    cut_edges = [g for g in res["geom_cut"] if isinstance(g, bmesh.types.BMEdge)]
    if cut_edges:
        bmesh.ops.triangle_fill(bm, edges=cut_edges, use_beauty=True)
    bm.normal_update()
    bm.to_mesh(obj.data)
    bm.free()
    from mathutils import Matrix

    obj.matrix_world = Matrix.Identity(4)
    apply_smooth_shading(obj)
    return obj


def load_bp3d_group_elements(
    registry: AssetRegistry,
    catalog: AssetCatalog,
    group_name: str,
    target_col: Any,
    *,
    side_filter: str | None = None,
    exclude_files: set[str] | frozenset[str] | None = None,
) -> dict[str, Any]:
    """Import every verified OBJ element of a BodyParts3D catalog asset, returning `{element_id: obj}`."""
    asset = catalog.require(group_name)
    if asset.source != "bodyparts3d":
        raise ValueError(f"{group_name!r} is not a BodyParts3D asset (source={asset.source!r})")
    transform = RegistrationTransform(matrix_4x4=asset.registration)

    if asset.elements:
        entries = [(e.file, e.id, e.name) for e in asset.elements]
    elif asset.file:
        entries = [(asset.file, asset.id or "", group_name)]
    else:
        raise ValueError(f"BodyParts3D catalog asset {group_name!r} has neither elements nor file")

    sf = side_filter.lower() if side_filter else None
    excluded = {Path(f).name for f in exclude_files} if exclude_files else set()
    objs_by_eid: dict[str, Any] = {}
    for file_rel, fma_id, en_name in entries:
        if Path(file_rel).name in excluded:
            continue
        en_low = en_name.lower()
        if sf == "left" and "right" in en_low and "left" not in en_low:
            continue
        if sf == "right" and "left" in en_low and "right" not in en_low:
            continue
        eid = Path(file_rel).stem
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
        obj = (
            loaded[0]
            if len(loaded) == 1
            else join_objects(loaded, f"BP3D_{group_name}_{eid}", target_col)
        )
        obj.name = f"BP3D_{group_name}_{eid}"
        obj["bp3d_group"] = group_name
        obj["element_id"] = eid
        obj["fma_id"] = fma_id
        objs_by_eid[eid] = obj
    enforce_fps(fps=registry.fps)
    return objs_by_eid


def load_catalog_asset(
    registry: AssetRegistry,
    catalog: AssetCatalog,
    key: str,
    target_col: Any,
    *,
    fuse_liver: bool = False,
    side_filter: str | None = None,
    prefix: str | None = None,
    exclude_files: set[str] | frozenset[str] | None = None,
) -> Any:
    """Load any catalog asset (`bodyparts3d`, `hubmap`, or `z-anatomy`) into `target_col`."""
    asset = catalog.require(key)
    if asset.source == "bodyparts3d":
        elems = load_bp3d_group_elements(
            registry, catalog, key, target_col, side_filter=side_filter, exclude_files=exclude_files
        )
        if fuse_liver and key == "liver":
            return fuse_segmented_organ_shell(
                list(elems.values()),
                prefix or "GEO-bp3d_liver",
                target_col,
                voxel_size=0.0022,
                pre_inflate=0.0012,
                post_deflate=0.0008,
                smooth_iterations=10,
                smooth_factor=0.5,
                decimate_target_faces=24000,
                merge_dist=0.0008,
                remove_sources=True,
            )
        if prefix:
            for eid, obj in elems.items():
                obj.name = f"{prefix}_{eid}"
        return elems

    if asset.source == "hubmap":
        if not asset.file:
            raise ValueError(f"HuBMAP catalog asset {key!r} is missing 'file'")
        return registry.load_hubmap(
            Path(asset.file).parent.name,
            target_col,
            transform=RegistrationTransform(matrix_4x4=asset.registration),
            prefix=prefix or f"HuBMAP_{key}",
        )

    if asset.source == "z-anatomy":
        if not asset.file:
            raise ValueError(f"Z-Anatomy catalog asset {key!r} is missing 'file'")
        if key == "skin":
            return registry.load_zanatomy(
                asset.file,
                lambda o: (
                    o.type == "MESH"
                    and len(o.data.vertices) > 10
                    and not REGIONS_EXCLUDE_PAT.search(o.name)
                ),
                target_col,
                join_name=prefix or "GEO-body_glass",
                merge_dist=0.0025,
            )
        if key == "skeleton":
            return registry.load_zanatomy(
                asset.file,
                lambda o: (
                    o.type == "MESH"
                    and len(o.data.vertices) > 50
                    and bool(
                        RIBS_PAT.match(o.name)
                        or SPINE_PAT.match(o.name)
                        or LIMB_SKEL_KEEP_PAT.match(o.name)
                    )
                ),
                target_col,
            )
        if key == "renal_pelvis":
            keep = {"Renal pelvis.l", "Renal pelvis.r"}
            if side_filter == "left":
                keep = {"Renal pelvis.l"}
            elif side_filter == "right":
                keep = {"Renal pelvis.r"}
            return registry.load_zanatomy(asset.file, keep, target_col)
        if key == "ureter":
            keep = {"Ureter.l", "Ureter.r"}
            if side_filter == "left":
                keep = {"Ureter.l"}
            elif side_filter == "right":
                keep = {"Ureter.r"}
            return registry.load_zanatomy(asset.file, keep, target_col)
        if key == "systemic_vessels":
            return registry.load_zanatomy(asset.file, ZANAT_CARDIO_KEEP, target_col)
        if key == "heart":
            return registry.load_zanatomy(
                asset.file,
                {"Right atrium", "Right ventricle", "Left atrium", "Left ventricle"},
                target_col,
            )
        raise ValueError(f"Unsupported z-anatomy catalog key: {key!r}")

    raise ValueError(f"Unsupported asset source {asset.source!r} for {key!r}")


__all__ = [
    "ANATOMY_ROOT",
    "BP3D_DIR",
    "BP3D_OBJ_DIR",
    "HUBMAP_DIR",
    "LIMB_SKEL_KEEP_PAT",
    "REGIONS_EXCLUDE_PAT",
    "RIBS_PAT",
    "SPINE_PAT",
    "ZANAT_CARDIO_KEEP",
    "ZANAT_DIR",
    "ZANAT_VISCERAL_KEEP",
    "AssetRegistry",
    "BodyParts3DIndex",
    "HuBMAPIndex",
    "LoadedAssetRecord",
    "RegistrationTransform",
    "assign_material",
    "compute_esophagus_narrowing_anchors",
    "esophagus_narrowing_anchors_from_catalog",
    "fuse_segmented_organ_shell",
    "load_bp3d_group_elements",
    "load_catalog_asset",
    "load_registration_config",
    "mesh_centroid",
    "read_bp3d_obj_world_vertices",
    "recenter_object_origin",
    "trim_mesh_below_z",
    "world_bbox",
]
