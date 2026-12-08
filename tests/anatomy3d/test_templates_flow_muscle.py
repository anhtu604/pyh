"""Unit and slow Blender integration tests for `vessel_flow` and `muscle_zoom` templates."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from healthvideo.anatomy3d.catalog import load_catalog, missing_asset_files
from healthvideo.anatomy3d.particles import offset_centerline_points
from healthvideo.anatomy3d.qa import check_anchors_safe_margin
from healthvideo.anatomy3d.run import (
    BeatSpec,
    SceneParams,
    blender_version,
    find_blender,
    validate_input,
)
from healthvideo.anatomy3d.scenes import muscle_zoom, vessel_flow

ROOT = Path(__file__).resolve().parents[2]
PROFILE = ROOT / "profiles" / "anatomy3d.yaml"


def _require_blender_and_assets() -> tuple[Path, Path]:
    blender = find_blender()
    if blender is None:
        pytest.skip("Blender is not installed")
    if not blender_version(blender).startswith(("Blender 5.3.", "Blender 5.3 ")):
        pytest.skip("Blender 5.3 is required for this scene")
    asset_root = Path(os.environ.get("PYH_ANATOMY3D_ASSET_ROOT", str(ROOT / "cache" / "anatomy3d")))
    if missing := missing_asset_files(asset_root, load_catalog(PROFILE)):
        pytest.skip(f"Anatomy cache is missing {missing[0]}")
    return blender, asset_root


def _run_blender_scene(blender: Path, payload: dict, tmp_path: Path) -> Path:
    input_path = tmp_path / "input.json"
    input_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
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
            str(input_path),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=300,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return tmp_path / "frames"


# ---------------------------------------------------------------------------
# Fast unit tests (no Blender required)
# ---------------------------------------------------------------------------
def test_template_modules_import_cleanly_without_bpy() -> None:
    assert callable(vessel_flow.build)
    assert callable(muscle_zoom.build)


def test_validate_input_accepts_vessel_flow_and_muscle_zoom(tmp_path: Path) -> None:
    vf_req = validate_input(
        {
            "scene": "vessel_flow",
            "out_dir": "frames_vf",
            "frames": 30,
            "fps": 30,
            "repo_root": str(ROOT),
            "resolution_percentage": 10,
            "params": {
                "organs": ["liver"],
                "zoom_chain": ["Cơ thể", "Tĩnh mạch cửa"],
                "beats": [
                    {"frame": 1, "tier": "Cơ thể"},
                    {"frame": 12, "tier": "Tĩnh mạch cửa"},
                ],
                "flows": [
                    {
                        "vessel": "portal_vein",
                        "particles": ["glycerol", "lactate", "amino_acid"],
                        "frame": 14,
                    }
                ],
                "anchors": ["liver", "portal_vein"],
            },
        },
        tmp_path,
    )
    assert vf_req.scene == "vessel_flow"
    assert isinstance(vf_req.params, SceneParams)
    assert len(vf_req.params.flows) == 1
    assert vf_req.params.flows[0].particles == ("glycerol", "lactate", "amino_acid")

    mz_req = validate_input(
        {
            "scene": "muscle_zoom",
            "out_dir": "frames_mz",
            "frames": 30,
            "fps": 30,
            "repo_root": str(ROOT),
            "resolution_percentage": 10,
            "params": {
                "organs": ["biceps_brachii", "gastrocnemius"],
                "zoom_chain": ["Cơ thể", "Khối cơ", "Bên trong cơ"],
                "beats": [
                    {"frame": 1, "tier": "Cơ thể"},
                    {"frame": 10, "tier": "Khối cơ"},
                    {"frame": 18, "tier": "Bên trong cơ", "histology": "muscle_fascicle"},
                ],
                "flows": [
                    {"vessel": "brachial_artery", "particles": ["amino_acid"], "frame": 18}
                ],
                "anchors": ["biceps_r", "muscle_cut", "protein_zone", "amino_stream"],
            },
        },
        tmp_path,
    )
    assert mz_req.scene == "muscle_zoom"
    assert isinstance(mz_req.params, SceneParams)
    assert mz_req.params.organs == ("biceps_brachii", "gastrocnemius")
    assert mz_req.params.beats[2].histology == "muscle_fascicle"


def test_template_build_rejects_missing_required_params(tmp_path: Path) -> None:
    vf_no_flows = validate_input(
        {
            "scene": "vessel_flow",
            "out_dir": "frames",
            "frames": 30,
            "fps": 30,
            "repo_root": str(ROOT),
            "params": {
                "organs": ["liver"],
                "zoom_chain": ["Cơ thể"],
                "beats": [{"frame": 1, "tier": "Cơ thể"}],
            },
        },
        tmp_path,
    )
    with pytest.raises(ValueError, match="flows"):
        vessel_flow.build(vf_no_flows, tmp_path, lambda _frames: None)

    mz_no_organs = validate_input(
        {
            "scene": "muscle_zoom",
            "out_dir": "frames",
            "frames": 30,
            "fps": 30,
            "repo_root": str(ROOT),
            "params": {
                "organs": [],
                "zoom_chain": ["Cơ thể"],
                "beats": [{"frame": 1, "tier": "Cơ thể"}],
                "flows": [{"vessel": "brachial_artery", "particles": ["amino_acid"], "frame": 10}],
            },
        },
        tmp_path,
    )
    with pytest.raises(ValueError, match="organs"):
        muscle_zoom.build(mz_no_organs, tmp_path, lambda _frames: None)


def test_muscle_zoom_opening_body_tier_and_lane_offsets() -> None:
    # S09-style 2-beat muscle_zoom with gastrocnemius treats 'Khối cơ' as full-body tier
    s09_beats = (BeatSpec(1, "Khối cơ"), BeatSpec(69, "Bó sợi cơ", histology="muscle_fascicle"))
    assert muscle_zoom._is_opening_body_tier(s09_beats, ("biceps_brachii", "gastrocnemius")) is True
    assert muscle_zoom._is_opening_body_tier(s09_beats, ("biceps_brachii",)) is False
    assert muscle_zoom._is_histology_tier("Bó sợi cơ") is True

    # Multi-species centerline radial separation stays distinct across 3 lanes
    pts = [(0.01 * i, 0.0, 1.1) for i in range(5)]
    lane0 = offset_centerline_points(pts, 0.0008, angle_rad=0.0)
    lane1 = offset_centerline_points(pts, 0.0008, angle_rad=2.0944)
    lane2 = offset_centerline_points(pts, 0.0008, angle_rad=4.1888)
    assert len(lane0) == len(lane1) == len(lane2) == 5
    d01 = ((lane0[2][0] - lane1[2][0]) ** 2 + (lane0[2][1] - lane1[2][1]) ** 2 + (lane0[2][2] - lane1[2][2]) ** 2) ** 0.5
    d12 = ((lane1[2][0] - lane2[2][0]) ** 2 + (lane1[2][1] - lane2[2][1]) ** 2 + (lane1[2][2] - lane2[2][2]) ** 2) ** 0.5
    assert d01 == pytest.approx(0.0008 * (3.0 ** 0.5), abs=1e-4)
    assert d12 == pytest.approx(0.0008 * (3.0 ** 0.5), abs=1e-4)


# ---------------------------------------------------------------------------
# Slow Blender 5.3 integration tests
# ---------------------------------------------------------------------------
@pytest.mark.slow
def test_vessel_flow_renders_30_frames(tmp_path: Path) -> None:
    blender, asset_root = _require_blender_and_assets()
    payload = {
        "scene": "vessel_flow",
        "out_dir": "frames",
        "frames": 30,
        "fps": 30,
        "repo_root": str(ROOT),
        "asset_root": str(asset_root),
        "resolution_percentage": 10,
        "params": {
            "organs": ["liver"],
            "zoom_chain": ["Cơ thể", "Tĩnh mạch cửa"],
            "beats": [
                {"frame": 1, "tier": "Cơ thể"},
                {"frame": 12, "tier": "Tĩnh mạch cửa"},
            ],
            "flows": [
                {
                    "vessel": "portal_vein",
                    "particles": ["glycerol", "lactate", "amino_acid"],
                    "frame": 14,
                }
            ],
            "anchors": ["liver", "portal_vein"],
        },
    }
    out_dir = _run_blender_scene(blender, payload, tmp_path)

    frames = sorted(out_dir.glob("frame_*.png"))
    assert [f.stem for f in frames] == [f"frame_{n:04d}" for n in range(1, 31)]
    for frame in frames:
        with Image.open(frame) as img:
            assert img.size == (192, 108)
            assert img.mode == "RGB"

    qa = json.loads((out_dir / "qa.json").read_text(encoding="utf-8"))
    assert qa["passed"] is True
    assert qa["rendered_frames"] == list(range(1, 31))
    assert qa["bvh_lumen"]["total_outside"] == 0
    assert qa["bvh_lumen"]["total_points"] > 0

    anchors = json.loads((out_dir / "projected_anchors.json").read_text(encoding="utf-8"))
    assert anchors["width"] == 1920
    assert anchors["height"] == 1080
    assert anchors["fps"] == 30
    margin_res = check_anchors_safe_margin(
        anchors, ["liver", "portal_vein"], list(range(1, 31))
    )
    assert margin_res["passed"] is True, margin_res["violations"]


@pytest.mark.slow
def test_muscle_zoom_renders_30_frames(tmp_path: Path) -> None:
    blender, asset_root = _require_blender_and_assets()
    payload = {
        "scene": "muscle_zoom",
        "out_dir": "frames",
        "frames": 30,
        "fps": 30,
        "repo_root": str(ROOT),
        "asset_root": str(asset_root),
        "resolution_percentage": 10,
        "params": {
            "organs": ["biceps_brachii", "gastrocnemius"],
            "zoom_chain": ["Cơ thể", "Khối cơ", "Bên trong cơ"],
            "beats": [
                {"frame": 1, "tier": "Cơ thể"},
                {"frame": 10, "tier": "Khối cơ"},
                {"frame": 18, "tier": "Bên trong cơ", "histology": "muscle_fascicle"},
            ],
            "flows": [
                {"vessel": "brachial_artery", "particles": ["amino_acid"], "frame": 18}
            ],
            "anchors": ["biceps_r", "muscle_cut", "protein_zone", "amino_stream"],
        },
    }
    out_dir = _run_blender_scene(blender, payload, tmp_path)

    frames = sorted(out_dir.glob("frame_*.png"))
    assert [f.stem for f in frames] == [f"frame_{n:04d}" for n in range(1, 31)]
    for frame in frames:
        with Image.open(frame) as img:
            assert img.size == (192, 108)
            assert img.mode == "RGB"

    qa = json.loads((out_dir / "qa.json").read_text(encoding="utf-8"))
    assert qa["passed"] is True
    assert qa["rendered_frames"] == list(range(1, 31))
    assert qa["bvh_lumen"]["total_outside"] == 0
    assert qa["bvh_lumen"]["total_points"] > 0

    anchors = json.loads((out_dir / "projected_anchors.json").read_text(encoding="utf-8"))
    assert anchors["width"] == 1920
    assert anchors["height"] == 1080
    assert anchors["fps"] == 30
    margin_res = check_anchors_safe_margin(
        anchors,
        ["biceps_r", "muscle_cut", "protein_zone", "amino_stream"],
        list(range(1, 31)),
    )
    assert margin_res["passed"] is True, margin_res["violations"]
