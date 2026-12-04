import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
import yaml
from PIL import Image
from pydantic import ValidationError

from healthvideo.anatomy3d import hex_to_linear_rgb
from healthvideo.anatomy3d.catalog import load_catalog, missing_asset_files
from healthvideo.anatomy3d.particles import centerline_from_vertices
from healthvideo.anatomy3d.run import (
    blender_version,
    find_blender,
    main,
    validate_input,
)
from healthvideo.anatomy3d.scenes import SceneResult

ROOT = Path(__file__).resolve().parents[2]
PROFILE = ROOT / "profiles" / "anatomy3d.yaml"


def test_catalog_loads_both_scenes() -> None:
    catalog = load_catalog(PROFILE)
    assert catalog.require("liver").source == "bodyparts3d"
    assert catalog.require("portal_vein").file == "FJ3082.obj"
    assert catalog.require("kidney_left").preferred
    assert catalog.require("kidney_right").registration[2][3] == pytest.approx(0.80852)
    assert catalog.require("biceps_brachii").material == "skeletal_muscle"
    assert not catalog.require("skin").preferred


@pytest.mark.parametrize("problem", ["missing license", "invalid source", "unknown field", "invalid key"])
def test_invalid_catalog_is_rejected(tmp_path: Path, problem: str) -> None:
    entry = load_catalog(PROFILE).require("liver").model_dump(mode="json")
    key = "liver"
    if problem == "missing license":
        del entry["license"]
    elif problem == "invalid source":
        entry["source"] = "another_dataset"
    elif problem == "unknown field":
        entry["licence"] = entry["license"]
    else:
        key = "Liver?"
    profile = tmp_path / "anatomy3d.yaml"
    profile.write_text(yaml.safe_dump({"assets": {key: entry}}), encoding="utf-8")
    with pytest.raises(ValidationError):
        load_catalog(profile)


def test_catalog_credit_includes_only_used_sources() -> None:
    catalog = load_catalog(PROFILE)
    assert catalog.credit_line(["liver", "portal_vein", "kidney_left", "liver"]) == (
        "Mô hình 3D: BodyParts3D © DBCLS (CC BY 4.0) · HuBMAP HRA (CC BY 4.0)"
    )
    assert catalog.credit_line([]) == ""
    with pytest.raises(ValueError, match="Unknown anatomy3d asset key"):
        catalog.credit_line(["kidney_frontal_misspelled"])


@dataclass
class _Vector:
    x: float
    y: float = 0.0

    def __add__(self, other):
        return _Vector(self.x + other.x, self.y + other.y)

    def __sub__(self, other):
        return _Vector(self.x - other.x, self.y - other.y)

    def __mul__(self, factor):
        return _Vector(self.x * factor, self.y * factor)

    def __truediv__(self, divisor):
        return self * (1 / divisor)

    @property
    def length(self):
        return (self.x**2 + self.y**2)**0.5

    def copy(self):
        return _Vector(self.x, self.y)

    def normalize(self):
        self.x, self.y = self.x / self.length, self.y / self.length

    def dot(self, other):
        return self.x * other.x + self.y * other.y

    def lerp(self, other, fraction):
        return self + (other - self) * fraction


def test_centerline_follows_shortest_path_and_centers_slices() -> None:
    verts = [_Vector(0, 0.2), _Vector(1, 0.2), _Vector(2, 0.2), _Vector(1, 3)]
    verts += [_Vector(x, y) for x in range(3) for y in (-0.2, -0.1, 0.1)]
    path = centerline_from_vertices(
        verts, [(0, 3), (3, 2), (0, 1), (1, 2)], verts[0], verts[2], _Vector(0),
        n_samples=3, ring_radius=0.5, slice_half_thickness=0.001,
    )
    assert [(v.x, v.y) for v in path] == pytest.approx([(0, 0), (1, 0), (2, 0)])
    assert hex_to_linear_rgb("#FFFFFF") == (1.0, 1.0, 1.0)


@pytest.fixture
def render_input() -> dict:
    return {"scene": "pyh001_s03s04", "out_dir": "frames", "frames": 30, "fps": 30, "repo_root": "."}


def test_validate_input_resolves_paths_and_frame_range(tmp_path: Path, render_input: dict) -> None:
    request = validate_input(render_input, tmp_path)
    assert request.out_dir == tmp_path / "frames"
    assert request.asset_root == tmp_path / "cache" / "anatomy3d"
    assert tuple(request.frames) == tuple(range(1, 31))
    assert validate_input(render_input | {"frames": [150, 172, 780]}, tmp_path).frames == (150, 172, 780)


@pytest.mark.parametrize(
    "override",
    [{"frames": [1, 1]}, {"frames": [True]}, {"frames": 0}, {"frames": [8, 3]},
     {"fps": 0}, {"scene": "../arbitrary"}, {"resolution_percentage": 0}, {"typo": 30}],
)
def test_validate_input_rejects_bad_parameters(tmp_path: Path, render_input: dict, override: dict) -> None:
    with pytest.raises(ValueError):
        validate_input(render_input | override, tmp_path)


def test_runner_loads_an_independent_scene(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def build(request, work_dir, render_frames):
        render_frames(request.frames)
        return SceneResult(anchors={"fps": request.fps}, qa={"test_scene": True})

    def render_still(*, write_still):
        Path(blender_scene.render.filepath).write_text(str(blender_scene.frame), encoding="utf-8")

    blender_scene = SimpleNamespace(render=SimpleNamespace(filepath=""))
    blender_scene.frame_set = lambda frame: setattr(blender_scene, "frame", frame)
    monkeypatch.setitem(sys.modules, "bpy", SimpleNamespace(
        context=SimpleNamespace(scene=blender_scene),
        ops=SimpleNamespace(render=SimpleNamespace(render=render_still)),
    ))
    module = ModuleType("healthvideo.anatomy3d.scenes.independent")
    module.build = build
    monkeypatch.setitem(sys.modules, module.__name__, module)

    input_path = tmp_path / "input.json"
    input_path.write_text(json.dumps({
        "scene": "independent", "out_dir": "frames", "frames": [900], "fps": 24, "repo_root": ".",
    }), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["blender", "--", str(input_path)])
    monkeypatch.syspath_prepend(str(ROOT / "src"))

    main()

    out = tmp_path / "frames"
    assert (out / "frame_0900.png").read_text(encoding="utf-8") == "900"
    assert json.loads((out / "projected_anchors.json").read_text(encoding="utf-8")) == {"fps": 24}
    assert json.loads((out / "qa.json").read_text(encoding="utf-8")) == {
        "test_scene": True, "scene": "independent", "rendered_frames": [900],
    }


@pytest.mark.slow
def test_blender_renders_30_clean_frames(tmp_path: Path, render_input: dict) -> None:
    blender = find_blender()
    if blender is None:
        pytest.skip("Blender is not installed")
    if not blender_version(blender).startswith(("Blender 5.3.", "Blender 5.3 ")):
        pytest.skip("Blender 5.3 is required for this scene")
    asset_root = Path(os.environ.get("PYH_ANATOMY3D_ASSET_ROOT", str(ROOT / "cache" / "anatomy3d")))
    if missing := missing_asset_files(asset_root, load_catalog(PROFILE)):
        pytest.skip(f"Anatomy cache is missing {missing[0]}")
    path = tmp_path / "input.json"
    path.write_text(
        json.dumps(render_input | {
            "repo_root": str(ROOT), "asset_root": str(asset_root), "resolution_percentage": 10,
        }),
        encoding="utf-8",
    )
    launch_script = ROOT / "src" / "healthvideo" / "anatomy3d" / "run.py"
    result = subprocess.run(
        [str(blender), "-b", "--factory-startup", "--python-exit-code", "1", "-P",
         str(launch_script), "--", str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, timeout=240,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    out_dir = tmp_path / "frames"
    frames = sorted(out_dir.glob("*.png"))
    assert [frame.stem for frame in frames] == [f"frame_{n:04d}" for n in range(1, 31)]
    for frame in frames:
        with Image.open(frame) as image:
            assert image.size == (192, 108)
            assert image.mode == "RGBA"
            assert image.getextrema()[0][0] < image.getextrema()[0][1]
    qa = json.loads((out_dir / "qa.json").read_text(encoding="utf-8"))
    anchors = json.loads((out_dir / "projected_anchors.json").read_text(encoding="utf-8"))
    assert qa["fps"] == anchors["fps"] == 30
    assert qa["rendered_frames"] == list(range(1, 31))
    assert "liver" in anchors["frames"]["30"]
