"""Unit and Blender integration tests for `organ_zoom` and `organ_cutaway` templates."""
from __future__ import annotations

import importlib
import json
import os
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from healthvideo.anatomy3d.catalog import load_catalog, missing_asset_files
from healthvideo.anatomy3d.run import blender_version, find_blender, validate_input

ROOT = Path(__file__).resolve().parents[2]
PROFILE = ROOT / "profiles" / "anatomy3d.yaml"


# ---------------------------------------------------------------------------
# Fast pure-Python unit tests (no Blender required)
# ---------------------------------------------------------------------------
def test_scene_modules_import_without_bpy_or_numpy() -> None:
    import inspect

    organ_zoom = importlib.import_module("healthvideo.anatomy3d.scenes.organ_zoom")
    organ_cutaway = importlib.import_module("healthvideo.anatomy3d.scenes.organ_cutaway")
    cutaway = importlib.import_module("healthvideo.anatomy3d.cutaway")
    histology = importlib.import_module("healthvideo.anatomy3d.histology")
    assets = importlib.import_module("healthvideo.anatomy3d.assets")
    assert callable(organ_zoom.build)
    assert callable(organ_cutaway.build)
    assert cutaway.DEFAULT_LAYER_PRIORITY["hilum"] < cutaway.DEFAULT_LAYER_PRIORITY["renal_pyramid"]
    assert "z_range" in inspect.signature(cutaway.planar_cutaway_object).parameters
    assert "fill_source_holes" in inspect.signature(cutaway.planar_cutaway_object).parameters
    assert "glycogen_window" in inspect.signature(histology.build_hepatic_lobule_interior).parameters
    assert "exclude_files" in inspect.signature(assets.load_catalog_asset).parameters
    assert callable(assets.trim_mesh_below_z)


def test_validate_input_accepts_organ_zoom_and_organ_cutaway(tmp_path: Path) -> None:
    zoom_req = validate_input(
        {
            "scene": "organ_zoom",
            "out_dir": "frames_zoom",
            "frames": 30,
            "fps": 30,
            "repo_root": str(ROOT),
            "params": {
                "organs": ["liver"],
                "zoom_chain": ["Cơ thể", "Gan", "Tế bào gan"],
                "beats": [
                    {"frame": 1, "tier": "Cơ thể"},
                    {"frame": 10, "tier": "Gan"},
                    {
                        "frame": 18,
                        "tier": "Tế bào gan",
                        "histology": "hepatic_lobule",
                        "glycogen": "deplete",
                    },
                ],
                "anchors": ["liver", "micro_hepatocyte", "micro_central_vein"],
            },
        },
        tmp_path,
    )
    assert zoom_req.scene == "organ_zoom"
    assert zoom_req.params is not None
    assert zoom_req.params.organs == ("liver",)

    cut_req = validate_input(
        {
            "scene": "organ_cutaway",
            "out_dir": "frames_cut",
            "frames": 30,
            "fps": 30,
            "repo_root": str(ROOT),
            "params": {
                "organs": ["kidney_right", "liver"],
                "zoom_chain": ["Cơ thể", "Thận"],
                "beats": [
                    {"frame": 1, "tier": "Cơ thể"},
                    {"frame": 12, "tier": "Thận"},
                ],
                "anchors": ["kidney_right", "kidney_cortex_r"],
            },
        },
        tmp_path,
    )
    assert cut_req.scene == "organ_cutaway"
    assert cut_req.params is not None
    assert cut_req.params.organs == ("kidney_right", "liver")


@pytest.mark.parametrize("scene", ["organ_zoom", "organ_cutaway"])
def test_validate_input_rejects_missing_or_invalid_params(tmp_path: Path, scene: str) -> None:
    base = {
        "scene": scene,
        "out_dir": "frames",
        "frames": 30,
        "fps": 30,
        "repo_root": str(ROOT),
    }
    with pytest.raises(ValueError, match="requires 'params'"):
        validate_input(base, tmp_path)

    with pytest.raises(ValueError, match="Unknown anatomy3d asset key"):
        validate_input(
            base
            | {
                "params": {
                    "organs": ["invalid_organ_key"],
                    "zoom_chain": ["Cơ thể"],
                    "beats": [{"frame": 1, "tier": "Cơ thể"}],
                }
            },
            tmp_path,
        )

    with pytest.raises(ValueError, match="Unknown anatomy3d anchor key"):
        validate_input(
            base
            | {
                "params": {
                    "organs": ["liver"],
                    "zoom_chain": ["Gan"],
                    "beats": [{"frame": 1, "tier": "Gan"}],
                    "anchors": ["invalid_anchor_key"],
                }
            },
            tmp_path,
        )


# ---------------------------------------------------------------------------
# Slow real-Blender 5.3 integration tests
# ---------------------------------------------------------------------------
def _require_blender_and_assets() -> tuple[Path, Path]:
    blender = find_blender()
    if blender is None:
        pytest.skip("Blender is not installed")
    if not blender_version(blender).startswith(("Blender 5.3.", "Blender 5.3 ")):
        pytest.skip("Blender 5.3 is required for anatomy3d templates")
    asset_root = Path(os.environ.get("PYH_ANATOMY3D_ASSET_ROOT", str(ROOT / "cache" / "anatomy3d")))
    if missing := missing_asset_files(asset_root, load_catalog(PROFILE)):
        pytest.skip(f"Anatomy cache is missing {missing[0]}")
    return blender, asset_root


def _run_blender_scene(blender: Path, input_json: Path) -> None:
    launch_script = ROOT / "src" / "healthvideo" / "anatomy3d" / "run.py"
    result = subprocess.run(
        [
            str(blender),
            "-b",
            "--factory-startup",
            "--python-exit-code",
            "1",
            "-P",
            str(launch_script),
            "--",
            str(input_json),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=300,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.slow
def test_organ_zoom_renders_30_frames(tmp_path: Path) -> None:
    blender, asset_root = _require_blender_and_assets()
    out_dir = tmp_path / "frames"
    input_path = tmp_path / "input.json"
    input_path.write_text(
        json.dumps(
            {
                "scene": "organ_zoom",
                "out_dir": str(out_dir),
                "frames": 30,
                "fps": 30,
                "repo_root": str(ROOT),
                "asset_root": str(asset_root),
                "resolution_percentage": 10,
                "params": {
                    "organs": ["liver"],
                    "zoom_chain": ["Cơ thể", "Gan", "Tế bào gan"],
                    "beats": [
                        {"frame": 1, "tier": "Cơ thể"},
                        {"frame": 10, "tier": "Gan"},
                        {
                            "frame": 18,
                            "tier": "Tế bào gan",
                            "histology": "hepatic_lobule",
                            "glycogen": "deplete",
                        },
                    ],
                    "anchors": ["liver", "micro_hepatocyte", "micro_central_vein"],
                },
            }
        ),
        encoding="utf-8",
    )

    _run_blender_scene(blender, input_path)

    frames = sorted(out_dir.glob("frame_*.png"))
    assert [f.stem for f in frames] == [f"frame_{n:04d}" for n in range(1, 31)]
    for frame in frames:
        with Image.open(frame) as img:
            assert img.size == (192, 108)
            assert img.mode == "RGB"

    qa = json.loads((out_dir / "qa.json").read_text(encoding="utf-8"))
    assert qa["passed"] is True
    assert qa["luma"]["off_white_failed_frames"] == []
    assert qa["luma"]["black_frames"] == []
    assert qa["luma"]["white_flash_frames"] == []
    assert qa["luma"]["flicker_frames"] == []

    anchors = json.loads((out_dir / "projected_anchors.json").read_text(encoding="utf-8"))
    assert anchors["width"] == 1920
    assert anchors["height"] == 1080
    for fr_str in [str(n) for n in range(1, 31)]:
        fr_map = anchors["frames"][fr_str]
        for key in ("liver", "micro_hepatocyte", "micro_central_vein"):
            x, y = fr_map[key]
            assert 96.0 <= x <= 1824.0, f"anchor {key} frame {fr_str} x={x} out of margin"
            assert 54.0 <= y <= 1026.0, f"anchor {key} frame {fr_str} y={y} out of margin"


@pytest.mark.slow
def test_organ_cutaway_renders_30_frames(tmp_path: Path) -> None:
    blender, asset_root = _require_blender_and_assets()
    out_dir = tmp_path / "frames"
    input_path = tmp_path / "input.json"
    input_path.write_text(
        json.dumps(
            {
                "scene": "organ_cutaway",
                "out_dir": str(out_dir),
                "frames": 30,
                "fps": 30,
                "repo_root": str(ROOT),
                "asset_root": str(asset_root),
                "resolution_percentage": 10,
                "params": {
                    "organs": ["kidney_right", "liver"],
                    "zoom_chain": ["Cơ thể", "Thận"],
                    "beats": [
                        {"frame": 1, "tier": "Cơ thể"},
                        {"frame": 12, "tier": "Thận"},
                    ],
                    "anchors": ["kidney_right", "kidney_cortex_r"],
                },
            }
        ),
        encoding="utf-8",
    )

    _run_blender_scene(blender, input_path)

    frames = sorted(out_dir.glob("frame_*.png"))
    assert [f.stem for f in frames] == [f"frame_{n:04d}" for n in range(1, 31)]
    for frame in frames:
        with Image.open(frame) as img:
            assert img.size == (192, 108)
            assert img.mode == "RGB"

    qa = json.loads((out_dir / "qa.json").read_text(encoding="utf-8"))
    assert qa["passed"] is True
    assert qa["luma"]["off_white_failed_frames"] == []
    assert qa["luma"]["black_frames"] == []
    assert qa["luma"]["white_flash_frames"] == []
    assert qa["luma"]["flicker_frames"] == []

    anchors = json.loads((out_dir / "projected_anchors.json").read_text(encoding="utf-8"))
    assert anchors["width"] == 1920
    assert anchors["height"] == 1080
    for fr_str in [str(n) for n in range(1, 31)]:
        fr_map = anchors["frames"][fr_str]
        for key in ("kidney_right", "kidney_cortex_r"):
            x, y = fr_map[key]
            assert 96.0 <= x <= 1824.0, f"anchor {key} frame {fr_str} x={x} out of margin"
            assert 54.0 <= y <= 1026.0, f"anchor {key} frame {fr_str} y={y} out of margin"


@pytest.mark.slow
def test_organ_zoom_esophagus_thoracic_aorta_30_frames(tmp_path: Path) -> None:
    blender, asset_root = _require_blender_and_assets()
    out_dir = tmp_path / "frames"
    input_path = tmp_path / "input.json"
    required_anchors = (
        "esophagus",
        "thoracic_aorta",
        "esophagus_narrow_upper",
        "esophagus_narrow_aortic",
        "esophagus_narrow_lower",
    )
    input_path.write_text(
        json.dumps(
            {
                "scene": "organ_zoom",
                "out_dir": str(out_dir),
                "frames": 30,
                "fps": 30,
                "repo_root": str(ROOT),
                "asset_root": str(asset_root),
                "resolution_percentage": 10,
                "params": {
                    "organs": [
                        "esophagus",
                        "thoracic_aorta",
                        "trachea",
                        "left_main_bronchus",
                        "diaphragm",
                    ],
                    "zoom_chain": ["Cơ thể", "Lồng ngực", "Thực quản"],
                    "beats": [
                        {"frame": 1, "tier": "Cơ thể"},
                        {"frame": 10, "tier": "Lồng ngực"},
                        {"frame": 20, "tier": "Thực quản"},
                    ],
                    "anchors": list(required_anchors),
                },
            }
        ),
        encoding="utf-8",
    )

    _run_blender_scene(blender, input_path)

    frames = sorted(out_dir.glob("frame_*.png"))
    assert [f.stem for f in frames] == [f"frame_{n:04d}" for n in range(1, 31)]
    for frame in frames:
        with Image.open(frame) as img:
            assert img.size == (192, 108)
            assert img.mode == "RGB"

    qa = json.loads((out_dir / "qa.json").read_text(encoding="utf-8"))
    assert qa["passed"] is True
    assert qa["luma"]["off_white_failed_frames"] == []
    assert qa["luma"]["black_frames"] == []
    assert qa["luma"]["white_flash_frames"] == []
    assert qa["luma"]["flicker_frames"] == []

    anchors = json.loads((out_dir / "projected_anchors.json").read_text(encoding="utf-8"))
    assert anchors["width"] == 1920
    assert anchors["height"] == 1080
    for fr_str in [str(n) for n in range(1, 31)]:
        fr_map = anchors["frames"][fr_str]
        for key in required_anchors:
            x, y = fr_map[key]
            assert 96.0 <= x <= 1824.0, f"anchor {key} frame {fr_str} x={x} out of margin"
            assert 54.0 <= y <= 1026.0, f"anchor {key} frame {fr_str} y={y} out of margin"
        y_upper = fr_map["esophagus_narrow_upper"][1]
        y_aortic = fr_map["esophagus_narrow_aortic"][1]
        y_lower = fr_map["esophagus_narrow_lower"][1]
        assert y_upper < y_aortic < y_lower, (
            f"frame {fr_str}: expected y_upper < y_aortic < y_lower, "
            f"got {y_upper}, {y_aortic}, {y_lower}"
        )


@pytest.mark.slow
def test_organ_zoom_esophagus_thoracic_aorta_lao30_30_frames(tmp_path: Path) -> None:
    blender, asset_root = _require_blender_and_assets()
    out_dir = tmp_path / "frames"
    input_path = tmp_path / "input.json"
    required_anchors = (
        "esophagus",
        "thoracic_aorta",
        "esophagus_narrow_upper",
        "esophagus_narrow_aortic",
        "esophagus_narrow_lower",
    )
    input_path.write_text(
        json.dumps(
            {
                "scene": "organ_zoom",
                "out_dir": str(out_dir),
                "frames": 30,
                "fps": 30,
                "repo_root": str(ROOT),
                "asset_root": str(asset_root),
                "resolution_percentage": 10,
                "params": {
                    "organs": [
                        "esophagus",
                        "thoracic_aorta",
                        "trachea",
                        "left_main_bronchus",
                        "diaphragm",
                    ],
                    "zoom_chain": ["Cơ thể", "Lồng ngực", "Thực quản"],
                    "beats": [
                        {"frame": 1, "tier": "Cơ thể"},
                        {"frame": 10, "tier": "Lồng ngực"},
                        {"frame": 20, "tier": "Thực quản"},
                    ],
                    "anchors": list(required_anchors),
                    "view": {"azimuth_deg": 30, "elevation_deg": 0},
                },
            }
        ),
        encoding="utf-8",
    )

    _run_blender_scene(blender, input_path)

    frames = sorted(out_dir.glob("frame_*.png"))
    assert [f.stem for f in frames] == [f"frame_{n:04d}" for n in range(1, 31)]
    for frame in frames:
        with Image.open(frame) as img:
            assert img.size == (192, 108)
            assert img.mode == "RGB"

    qa = json.loads((out_dir / "qa.json").read_text(encoding="utf-8"))
    assert qa["passed"] is True
    assert qa["luma"]["off_white_failed_frames"] == []
    assert qa["luma"]["black_frames"] == []
    assert qa["luma"]["white_flash_frames"] == []
    assert qa["luma"]["flicker_frames"] == []

    anchors = json.loads((out_dir / "projected_anchors.json").read_text(encoding="utf-8"))
    for fr_str in [str(n) for n in range(1, 31)]:
        fr_map = anchors["frames"][fr_str]
        for key in required_anchors:
            x, y = fr_map[key]
            assert 96.0 <= x <= 1824.0, f"anchor {key} frame {fr_str} x={x} out of margin"
            assert 54.0 <= y <= 1026.0, f"anchor {key} frame {fr_str} y={y} out of margin"
        y_upper = fr_map["esophagus_narrow_upper"][1]
        y_aortic = fr_map["esophagus_narrow_aortic"][1]
        y_lower = fr_map["esophagus_narrow_lower"][1]
        assert y_upper < y_aortic < y_lower
        if int(fr_str) >= 20:
            assert fr_map["thoracic_aorta"][0] > fr_map["esophagus"][0]
