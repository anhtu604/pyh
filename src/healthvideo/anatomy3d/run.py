"""Run an anatomy scene in Blender from a JSON render request."""
from __future__ import annotations

import json
import math
import os
import shutil
import site
import subprocess
import sys
import traceback
from collections.abc import Iterable
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from healthvideo.anatomy3d.catalog import AssetCatalog

PACKAGE_DIR = Path(__file__).resolve().parent
SOURCE_DIR = PACKAGE_DIR.parents[1]
TEMPLATE_SCENES: frozenset[str] = frozenset(
    {"organ_zoom", "organ_cutaway", "vessel_flow", "muscle_zoom"}
)
_VALID_GLYCOGEN_MODES: frozenset[str] = frozenset({"deplete", "steady", "replete"})


def _ensure_source_path() -> None:
    src = str(SOURCE_DIR)
    if src not in sys.path:
        sys.path.insert(0, src)


def find_blender() -> Path | None:
    program_files = os.environ.get("ProgramFiles") if os.name == "nt" else None
    if program_files:
        candidate = Path(program_files) / "Blender Foundation" / "Blender 5.3" / "blender.exe"
        if candidate.is_file():
            return candidate
    executable = shutil.which("blender")
    return Path(executable) if executable else None


def blender_version(executable: Path) -> str:
    version = subprocess.run(
        [str(executable), "--version"], check=True, capture_output=True, text=True, timeout=15,
    ).stdout.splitlines()
    return version[0] if version else ""


@dataclass(frozen=True)
class BeatSpec:
    frame: int
    tier: str
    histology: str | None = None
    glycogen: str | None = None


@dataclass(frozen=True)
class FlowSpec:
    vessel: str
    particles: tuple[str, ...]
    frame: int


@dataclass(frozen=True)
class ViewSpec:
    azimuth_deg: float = 0.0
    elevation_deg: float = 0.0


@dataclass(frozen=True)
class SceneParams:
    organs: tuple[str, ...]
    zoom_chain: tuple[str, ...]
    beats: tuple[BeatSpec, ...]
    flows: tuple[FlowSpec, ...] = ()
    anchors: tuple[str, ...] = ()
    view: ViewSpec | None = None


@dataclass(frozen=True)
class RenderInput:
    scene: str
    out_dir: Path
    frames: tuple[int, ...] | range
    fps: int
    repo_root: Path
    asset_root: Path
    resolution_percentage: int
    params: SceneParams | None = None


def _resolve_catalog(
    repo_root: Path,
    catalog: AssetCatalog | None,
    asset_root: Path | None = None,
) -> AssetCatalog:
    if catalog is not None:
        return catalog
    _ensure_source_path()
    if asset_root is not None:
        py_dir = asset_root / "python"
        if py_dir.is_dir():
            site.addsitedir(str(py_dir))
    from healthvideo.anatomy3d.catalog import load_catalog

    candidate = repo_root / "profiles" / "anatomy3d.yaml"
    if not candidate.is_file():
        candidate = PACKAGE_DIR.parents[2] / "profiles" / "anatomy3d.yaml"
    return load_catalog(candidate)


def _validate_scene_params(
    raw_params: object,
    max_frame: int,
    catalog: AssetCatalog,
) -> SceneParams:
    if not isinstance(raw_params, dict):
        raise TypeError("params must be a JSON object")
    req = {"organs", "zoom_chain", "beats"}
    opt = {"flows", "anchors", "view"}
    if missing := req - raw_params.keys():
        raise ValueError(f"Missing params fields: {sorted(missing)}")
    if unknown := raw_params.keys() - req - opt:
        raise ValueError(f"Unknown params fields: {sorted(unknown)}")

    raw_organs = raw_params["organs"]
    if not isinstance(raw_organs, list) or any(not isinstance(o, str) for o in raw_organs):
        raise ValueError("params.organs must be a list of asset keys")
    for organ in raw_organs:
        catalog.require(organ)
    organs = tuple(raw_organs)

    raw_zoom = raw_params["zoom_chain"]
    if not isinstance(raw_zoom, list) or not raw_zoom:
        raise ValueError("params.zoom_chain must be a non-empty list of strings")
    zoom_cleaned: list[str] = []
    seen_zoom: set[str] = set()
    for item in raw_zoom:
        if not isinstance(item, str) or not item.strip():
            raise ValueError("params.zoom_chain entries must be non-empty strings")
        stripped = item.strip()
        if stripped in seen_zoom:
            raise ValueError(f"Duplicate tier in params.zoom_chain: {stripped!r}")
        seen_zoom.add(stripped)
        zoom_cleaned.append(stripped)
    zoom_chain = tuple(zoom_cleaned)

    raw_beats = raw_params["beats"]
    if not isinstance(raw_beats, list) or not raw_beats:
        raise ValueError("params.beats must be a non-empty list of beat objects")
    b_req = {"frame", "tier"}
    b_opt = {"histology", "glycogen"}
    beats: list[BeatSpec] = []
    prev_frame = 0
    for idx, raw_beat in enumerate(raw_beats):
        if not isinstance(raw_beat, dict):
            raise TypeError("Each params.beats item must be a JSON object")
        if b_missing := b_req - raw_beat.keys():
            raise ValueError(f"Missing params.beats[{idx}] fields: {sorted(b_missing)}")
        if b_unknown := raw_beat.keys() - b_req - b_opt:
            raise ValueError(f"Unknown params.beats[{idx}] fields: {sorted(b_unknown)}")
        fr = raw_beat["frame"]
        if type(fr) is not int or fr < 1 or fr > max_frame:
            raise ValueError(f"params.beats[{idx}].frame must be an integer in 1..{max_frame}")
        if idx == 0 and fr != 1:
            raise ValueError("params.beats[0].frame must be 1")
        if idx > 0 and fr <= prev_frame:
            raise ValueError("params.beats frames must be strictly increasing")
        prev_frame = fr

        tier = raw_beat["tier"]
        if not isinstance(tier, str) or tier not in seen_zoom:
            raise ValueError(f"params.beats[{idx}].tier {tier!r} is not in zoom_chain")

        histology = raw_beat.get("histology")
        if histology is not None:
            if not isinstance(histology, str):
                raise ValueError(f"params.beats[{idx}].histology must be a string")
            catalog.require_histology(histology)

        glycogen = raw_beat.get("glycogen")
        if glycogen is not None and (
            not isinstance(glycogen, str) or glycogen not in _VALID_GLYCOGEN_MODES
        ):
            raise ValueError(
                f"params.beats[{idx}].glycogen must be one of {sorted(_VALID_GLYCOGEN_MODES)}"
            )
        beats.append(BeatSpec(frame=fr, tier=tier, histology=histology, glycogen=glycogen))

    raw_flows = raw_params.get("flows", [])
    if not isinstance(raw_flows, list):
        raise TypeError("params.flows must be a list")
    flow_keys = {"vessel", "particles", "frame"}
    flows: list[FlowSpec] = []
    for idx, raw_flow in enumerate(raw_flows):
        if not isinstance(raw_flow, dict):
            raise TypeError("Each params.flows item must be a JSON object")
        if raw_flow.keys() != flow_keys:
            raise ValueError(f"params.flows[{idx}] must have exact keys {sorted(flow_keys)}")
        vessel = raw_flow["vessel"]
        if not isinstance(vessel, str):
            raise TypeError(f"params.flows[{idx}].vessel must be a string")
        catalog.require(vessel)

        raw_particles = raw_flow["particles"]
        if (
            not isinstance(raw_particles, list)
            or not raw_particles
            or any(not isinstance(p, str) for p in raw_particles)
        ):
            raise ValueError(f"params.flows[{idx}].particles must be a non-empty list of strings")
        for p in raw_particles:
            catalog.require_particle(p)

        f_fr = raw_flow["frame"]
        if type(f_fr) is not int or not (1 <= f_fr <= max_frame):
            raise ValueError(f"params.flows[{idx}].frame must be an integer in 1..{max_frame}")
        flows.append(FlowSpec(vessel=vessel, particles=tuple(raw_particles), frame=f_fr))

    if not organs and not flows:
        raise ValueError("params must specify at least one organ or flow")

    raw_anchors = raw_params.get("anchors", [])
    if not isinstance(raw_anchors, list) or any(not isinstance(a, str) for a in raw_anchors):
        raise ValueError("params.anchors must be a list of anchor keys")
    for anchor in raw_anchors:
        catalog.require_anchor(anchor)

    view: ViewSpec | None = None
    raw_view = raw_params.get("view")
    if raw_view is not None:
        if not isinstance(raw_view, dict):
            raise TypeError("params.view must be a JSON object")
        if unknown_view := raw_view.keys() - {"azimuth_deg", "elevation_deg"}:
            raise ValueError(f"Unknown params.view fields: {sorted(unknown_view)}")

        def _read_angle(name: str, low: float, high: float) -> float:
            val = raw_view.get(name, 0.0)
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                raise TypeError(f"params.view.{name} must be a number in {low}..{high}")
            fval = float(val)
            if not math.isfinite(fval) or not (low <= fval <= high):
                raise ValueError(f"params.view.{name} must be in {low}..{high}")
            return fval

        view = ViewSpec(
            azimuth_deg=_read_angle("azimuth_deg", -90.0, 90.0),
            elevation_deg=_read_angle("elevation_deg", -30.0, 30.0),
        )

    return SceneParams(
        organs=organs,
        zoom_chain=zoom_chain,
        beats=tuple(beats),
        flows=tuple(flows),
        anchors=tuple(raw_anchors),
        view=view,
    )


def validate_input(
    data: object,
    base_dir: Path,
    *,
    catalog: AssetCatalog | None = None,
) -> RenderInput:
    required = {"scene", "out_dir", "frames", "fps", "repo_root"}
    optional = {"asset_root", "resolution_percentage", "params"}
    if not isinstance(data, dict):
        raise TypeError("Anatomy3D input must be a JSON object")
    if missing := required - data.keys():
        raise ValueError(f"Missing render input fields: {sorted(missing)}")
    if unknown := data.keys() - required - optional:
        raise ValueError(f"Unknown render input fields: {sorted(unknown)}")
    scene = data["scene"]
    if not isinstance(scene, str) or not scene.isidentifier() or scene.startswith("_"):
        raise ValueError(f"Invalid anatomy3d scene name: {scene!r}")

    def read_path(field: str) -> Path:
        value = data[field]
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{field} must be a non-empty path")
        return (base_dir / value).resolve()

    frames = data["frames"]
    if type(frames) is int and frames > 0:
        frame_numbers = range(1, frames + 1)
    elif (
        not isinstance(frames, list) or not frames
        or any(type(frame) is not int or frame < 1 for frame in frames)
        or frames != sorted(set(frames))
    ):
        raise ValueError("frames must be a positive count or increasing positive frame numbers")
    else:
        frame_numbers = tuple(frames)

    fps = data["fps"]
    if type(fps) is not int or fps < 1:
        raise ValueError("fps must be a positive integer")
    percentage = data.get("resolution_percentage", 100)
    if type(percentage) is not int or not 1 <= percentage <= 100:
        raise ValueError("resolution_percentage must be an integer in 1..100")

    repo_root = read_path("repo_root")
    asset_root = (
        read_path("asset_root") if "asset_root" in data else repo_root / "cache" / "anatomy3d"
    )
    raw_params = data.get("params")
    if raw_params is None:
        if scene in TEMPLATE_SCENES:
            raise ValueError(f"Scene {scene!r} requires 'params'")
        params = None
    else:
        py_dir = asset_root / "python"
        if py_dir.is_dir():
            site.addsitedir(str(py_dir))
        resolved_catalog = _resolve_catalog(repo_root, catalog, asset_root)
        params = _validate_scene_params(raw_params, max(frame_numbers), resolved_catalog)

    return RenderInput(
        scene, read_path("out_dir"), frame_numbers, fps, repo_root,
        asset_root,
        percentage,
        params=params,
    )


def render(request: RenderInput) -> None:
    import bpy

    _ensure_source_path()
    site.addsitedir(str(request.asset_root / "python"))
    from healthvideo.anatomy3d.qa import AnatomyQAError

    module_name = f"healthvideo.anatomy3d.scenes.{request.scene}"
    try:
        scene_module = import_module(module_name)
    except ModuleNotFoundError as error:
        if error.name == module_name:
            raise ValueError(f"Unknown anatomy3d scene: {request.scene!r}") from error
        raise
    if not callable(build := getattr(scene_module, "build", None)):
        raise TypeError(f"Anatomy3d scene {request.scene!r} must define build()")

    request.out_dir.mkdir(parents=True, exist_ok=True)
    qa_path = request.out_dir / "qa.json"
    anchors_path = request.out_dir / "projected_anchors.json"
    qa_path.unlink(missing_ok=True)
    anchors_path.unlink(missing_ok=True)
    with TemporaryDirectory(prefix="anatomy3d-", dir=request.out_dir) as work_dir:
        work = Path(work_dir)

        def render_frames(frames: Iterable[int]) -> None:
            active_scene = bpy.context.scene
            for frame in frames:
                active_scene.frame_set(frame)
                image = work / f"frame_{frame:04d}.png"
                active_scene.render.filepath = str(image)
                bpy.ops.render.render(write_still=True)
                image.replace(request.out_dir / image.name)

        try:
            result = build(request, work, render_frames)
        except AnatomyQAError as err:
            qa = dict(err.qa, scene=request.scene, rendered_frames=list(request.frames))
            qa_path.write_text(json.dumps(qa, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            raise
    if result.anchors is not None:
        anchors_path.write_text(json.dumps(result.anchors, indent=1), encoding="utf-8")
    qa = dict(result.qa, scene=request.scene, rendered_frames=list(request.frames))
    qa_path.write_text(json.dumps(qa, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def main() -> None:
    args = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    if len(args) != 1:
        raise SystemExit("Usage: blender -b --factory-startup -P run.py -- <input.json>")
    sys.path.insert(0, str(SOURCE_DIR))
    input_path = Path(args[0]).resolve()
    render(validate_input(json.loads(input_path.read_text(encoding="utf-8-sig")), input_path.parent))


if __name__ == "__main__":
    try:
        main()
    except (ImportError, KeyError, OSError, RuntimeError, TypeError, ValueError):
        traceback.print_exc()
        raise SystemExit(1) from None
