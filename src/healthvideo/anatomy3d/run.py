"""Run an anatomy scene in Blender from a JSON render request."""
from __future__ import annotations

import json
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

PACKAGE_DIR = Path(__file__).resolve().parent
SOURCE_DIR = PACKAGE_DIR.parents[1]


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
class RenderInput:
    scene: str
    out_dir: Path
    frames: tuple[int, ...] | range
    fps: int
    repo_root: Path
    asset_root: Path
    resolution_percentage: int


def validate_input(data: object, base_dir: Path) -> RenderInput:
    required = {"scene", "out_dir", "frames", "fps", "repo_root"}
    optional = {"asset_root", "resolution_percentage"}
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
    return RenderInput(
        scene, read_path("out_dir"), frame_numbers, fps, repo_root,
        read_path("asset_root") if "asset_root" in data else repo_root / "cache" / "anatomy3d",
        percentage,
    )


def render(request: RenderInput) -> None:
    import bpy

    site.addsitedir(str(request.asset_root / "python"))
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

        result = build(request, work, render_frames)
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
