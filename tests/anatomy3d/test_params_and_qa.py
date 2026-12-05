"""Unit tests for anatomy3d template params validation, pure helpers, and QA gates."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from PIL import Image

from healthvideo.anatomy3d.camera import (
    CameraSegment,
    build_beat_camera_segments,
    evaluate_camera_position,
    frame_bbox_camera_pos,
    resolve_scene_anchors,
)
from healthvideo.anatomy3d.catalog import (
    KNOWN_HISTOLOGY,
    KNOWN_PARTICLES,
    KNOWN_SUB_ANCHORS,
    load_catalog,
)
from healthvideo.anatomy3d.particles import build_bvh_summary
from healthvideo.anatomy3d.qa import (
    OFF_WHITE_RGB,
    AnatomyQAError,
    assert_scene_qa_passed,
    check_anchors_safe_margin,
    check_frame_luma_sequence,
    composite_frames_off_white,
    evaluate_scene_qa,
    write_rgb_png,
)
from healthvideo.anatomy3d.run import (
    BeatSpec,
    FlowSpec,
    SceneParams,
    ViewSpec,
    main,
    validate_input,
)

ROOT = Path(__file__).resolve().parents[2]
PROFILE = ROOT / "profiles" / "anatomy3d.yaml"


def _make_rgba_png(
    path: Path,
    size: tuple[int, int] = (32, 18),
    fg_rgba: tuple[int, int, int, int] = (140, 70, 60, 255),
    bg_rgba: tuple[int, int, int, int] = (0, 0, 0, 0),
    fg_box: tuple[int, int, int, int] | None = (8, 4, 24, 14),
) -> None:
    img = Image.new("RGBA", size, bg_rgba)
    if fg_box is not None:
        x0, y0, x1, y1 = fg_box
        patch = Image.new("RGBA", (x1 - x0, y1 - y0), fg_rgba)
        img.paste(patch, (x0, y0))
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, format="PNG")


def _base_request(scene: str = "organ_zoom", frames: int = 120) -> dict:
    return {
        "scene": scene,
        "out_dir": "frames",
        "frames": frames,
        "fps": 30,
        "repo_root": str(ROOT),
    }


# ---------------------------------------------------------------------------
# Catalog validation helpers
# ---------------------------------------------------------------------------
def test_catalog_anchor_histology_particle_helpers() -> None:
    catalog = load_catalog(PROFILE)
    assert catalog.is_valid_anchor("liver")
    assert catalog.is_valid_anchor("kidney_cortex_l")
    assert not catalog.is_valid_anchor("nonexistent_anchor")
    assert catalog.require_anchor("micro_hepatocyte") == "micro_hepatocyte"
    for key in (
        "esophagus",
        "thoracic_aorta",
        "trachea",
        "left_main_bronchus",
        "esophagus_narrow_upper",
        "esophagus_narrow_aortic",
        "esophagus_narrow_lower",
    ):
        assert catalog.require_anchor(key) == key
    for h in KNOWN_HISTOLOGY:
        assert catalog.require_histology(h) == h
    for p in KNOWN_PARTICLES:
        assert catalog.require_particle(p) == p
    assert "protein_zone" in KNOWN_SUB_ANCHORS

    with pytest.raises(ValueError, match="Unknown anatomy3d anchor key"):
        catalog.require_anchor("bad_anchor")
    with pytest.raises(ValueError, match="Unknown anatomy3d histology key"):
        catalog.require_histology("nephron_fake")
    with pytest.raises(ValueError, match="Unknown anatomy3d particle key"):
        catalog.require_particle("insulin_fake")


# ---------------------------------------------------------------------------
# Template scene params validation
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("scene", "params"),
    [
        (
            "organ_zoom",
            {
                "organs": ["liver", "kidney_left"],
                "zoom_chain": ["Cơ thể", "Gan", "Tế bào gan"],
                "beats": [
                    {"frame": 1, "tier": "Cơ thể"},
                    {"frame": 40, "tier": "Gan"},
                    {"frame": 80, "tier": "Tế bào gan", "histology": "hepatic_lobule", "glycogen": "deplete"},
                ],
                "flows": [{"vessel": "portal_vein", "particles": ["glycerol", "lactate"], "frame": 90}],
                "anchors": ["liver", "kidney_cortex_l", "micro_hepatocyte"],
            },
        ),
        (
            "organ_zoom",
            {
                "organs": ["esophagus", "thoracic_aorta", "trachea", "left_main_bronchus"],
                "zoom_chain": ["Cơ thể", "Thực quản", "Điểm hẹp"],
                "beats": [
                    {"frame": 1, "tier": "Cơ thể"},
                    {"frame": 40, "tier": "Thực quản"},
                    {"frame": 80, "tier": "Điểm hẹp"},
                ],
                "anchors": [
                    "esophagus",
                    "thoracic_aorta",
                    "trachea",
                    "left_main_bronchus",
                    "esophagus_narrow_upper",
                    "esophagus_narrow_aortic",
                    "esophagus_narrow_lower",
                ],
            },
        ),
        (
            "organ_cutaway",
            {
                "organs": ["kidney_left", "kidney_right"],
                "zoom_chain": ["Cơ thể", "Thận"],
                "beats": [
                    {"frame": 1, "tier": "Cơ thể"},
                    {"frame": 45, "tier": "Thận"},
                ],
                "anchors": ["kidney_cortex_l", "kidney_pyramid_r"],
            },
        ),
        (
            "vessel_flow",
            {
                "organs": [],
                "zoom_chain": ["Mạch máu"],
                "beats": [{"frame": 1, "tier": "Mạch máu"}],
                "flows": [{"vessel": "portal_vein_tree", "particles": ["amino_acid"], "frame": 15}],
                "anchors": ["portal_vein_tree"],
            },
        ),
        (
            "muscle_zoom",
            {
                "organs": ["biceps_brachii"],
                "zoom_chain": ["Cơ thể", "Khối cơ", "Bên trong cơ"],
                "beats": [
                    {"frame": 1, "tier": "Cơ thể"},
                    {"frame": 30, "tier": "Khối cơ"},
                    {"frame": 60, "tier": "Bên trong cơ", "histology": "muscle_fascicle"},
                ],
                "flows": [{"vessel": "brachial_artery", "particles": ["amino_acid"], "frame": 75}],
                "anchors": ["biceps_r", "muscle_cut", "protein_zone", "amino_stream"],
            },
        ),
    ],
)
def test_validate_input_accepts_valid_template_params(
    tmp_path: Path, scene: str, params: dict
) -> None:
    req = validate_input(_base_request(scene=scene, frames=120) | {"params": params}, tmp_path)
    assert req.scene == scene
    assert isinstance(req.params, SceneParams)
    assert req.params.beats[0].frame == 1
    if scene == "vessel_flow":
        assert req.params.flows == (FlowSpec("portal_vein_tree", ("amino_acid",), 15),)


def test_pyh001_s03s04_without_params_remains_valid(tmp_path: Path) -> None:
    req = validate_input(_base_request(scene="pyh001_s03s04", frames=30), tmp_path)
    assert req.params is None


def test_template_scene_requires_params(tmp_path: Path) -> None:
    for scene in ("organ_zoom", "organ_cutaway", "vessel_flow", "muscle_zoom"):
        with pytest.raises(ValueError, match="requires 'params'"):
            validate_input(_base_request(scene=scene, frames=30), tmp_path)


@pytest.mark.parametrize(
    "mutator",
    [
        lambda p: p.__setitem__("organs", ["not_an_organ"]),
        lambda p: p.__setitem__("flows", [{"vessel": "not_a_vessel", "particles": ["lactate"], "frame": 10}]),
        lambda p: p["beats"][1].__setitem__("histology", "unknown_histology"),
        lambda p: p.__setitem__("anchors", ["unknown_anchor"]),
        lambda p: p.__setitem__("flows", [{"vessel": "portal_vein", "particles": ["bad_particle"], "frame": 10}]),
        lambda p: p.pop("organs"),
        lambda p: p.pop("zoom_chain"),
        lambda p: p.pop("beats"),
        lambda p: p.__setitem__("extra_field", 123),
        lambda p: p["beats"][0].__setitem__("extra_beat_field", 1),
        lambda p: p["flows"][0].__setitem__("extra_flow_field", 1),
        lambda p: p["beats"][0].__setitem__("frame", 2),
        lambda p: p["beats"][1].__setitem__("frame", 1),
        lambda p: p["beats"][1].__setitem__("frame", 999),
        lambda p: p["beats"][1].__setitem__("tier", "UnknownTier"),
        lambda p: p["beats"][1].__setitem__("glycogen", "burn"),
        lambda p: (p.__setitem__("organs", []), p.__setitem__("flows", [])),
        lambda p: p.__setitem__("view", "lao30"),
        lambda p: p.__setitem__("view", {"azimuth_deg": 91}),
        lambda p: p.__setitem__("view", {"azimuth_deg": -91}),
        lambda p: p.__setitem__("view", {"elevation_deg": 31}),
        lambda p: p.__setitem__("view", {"elevation_deg": -31}),
        lambda p: p.__setitem__("view", {"azimuth_deg": True}),
        lambda p: p.__setitem__("view", {"azimuth_deg": float("nan")}),
        lambda p: p.__setitem__("view", {"azimuth_deg": 30, "roll_deg": 5}),
    ],
)
def test_validate_input_rejects_invalid_params(tmp_path: Path, mutator) -> None:
    params = {
        "organs": ["liver"],
        "zoom_chain": ["Cơ thể", "Gan"],
        "beats": [
            {"frame": 1, "tier": "Cơ thể"},
            {"frame": 40, "tier": "Gan", "histology": "hepatic_lobule", "glycogen": "steady"},
        ],
        "flows": [{"vessel": "portal_vein", "particles": ["glycerol"], "frame": 60}],
        "anchors": ["liver"],
    }
    mutator(params)
    with pytest.raises((ValueError, TypeError)):
        validate_input(_base_request(scene="organ_zoom", frames=120) | {"params": params}, tmp_path)


# ---------------------------------------------------------------------------
# Pure Python camera & particle helpers
# ---------------------------------------------------------------------------
def test_camera_framing_segments_and_anchor_filtering(tmp_path: Path) -> None:
    pos = frame_bbox_camera_pos((-0.1, -0.05, 1.0), (0.1, 0.05, 1.2))
    assert pos[0] == pytest.approx(0.0)
    assert pos[2] == pytest.approx(1.1)
    assert pos[1] < -0.05

    beats = (BeatSpec(1, "Cơ thể"), BeatSpec(50, "Gan"), BeatSpec(100, "Tế bào"))
    tier_pos = {
        "Cơ thể": ((0.0, -4.5, 0.9), 0.0, False),
        "Gan": ((-0.03, -0.6, 1.18), -0.03, True),
        "Tế bào": ((-0.05, -0.16, 1.185), -0.065, True),
    }
    segs = build_beat_camera_segments(beats, tier_pos, total_frames=120)
    assert segs[0].f0 == 1
    assert segs[-1].f1 == 120
    assert evaluate_camera_position(1, segs) == pytest.approx((0.0, -4.5, 0.9))
    assert evaluate_camera_position(50, segs) == pytest.approx((-0.03, -0.6, 1.18))
    assert evaluate_camera_position(120, segs) == pytest.approx((-0.05, -0.16, 1.185))

    w_map, l_groups = resolve_scene_anchors(
        ["liver", "micro_hepatocyte"],
        world_map={"liver": (0, 0, 1), "kidney_left": (0.1, 0, 1)},
        local_anchor_groups=[("stage", {"micro_hepatocyte": (0, 0, 0), "micro_sinusoid": (1, 0, 0)})],
    )
    assert list(w_map) == ["liver"]
    assert len(l_groups) == 1
    assert list(l_groups[0][1]) == ["micro_hepatocyte"]

    req_view = validate_input(
        _base_request(scene="organ_zoom", frames=120)
        | {
            "params": {
                "organs": ["esophagus", "thoracic_aorta"],
                "zoom_chain": ["Cơ thể", "Thực quản"],
                "beats": [{"frame": 1, "tier": "Cơ thể"}, {"frame": 45, "tier": "Thực quản"}],
                "view": {"azimuth_deg": 30},
            }
        },
        tmp_path,
    )
    assert req_view.params is not None
    assert req_view.params.view == ViewSpec(azimuth_deg=30.0, elevation_deg=0.0)

    # Frontal (0, 0) parity vs LAO 30 orbit around zoom-chain target and C0 continuity
    frontal_pos = frame_bbox_camera_pos((-0.1, -0.05, 1.0), (0.1, 0.05, 1.2))
    oblique_pos = frame_bbox_camera_pos(
        (-0.1, -0.05, 1.0), (0.1, 0.05, 1.2), azimuth_deg=30.0, elevation_deg=0.0
    )
    assert frontal_pos[0] == pytest.approx(0.0)
    assert oblique_pos[0] == pytest.approx(0.0)
    assert oblique_pos[2] == pytest.approx(1.1)

    piv_segs = build_beat_camera_segments(
        (BeatSpec(1, "Cơ thể"), BeatSpec(15, "Thực quản")),
        {"Cơ thể": ((0.0, -4.0, 0.85), 0.0, False), "Thực quản": ((0.01, -0.5, 1.35), 0.02, True)},
        total_frames=30,
    )
    assert evaluate_camera_position(1, piv_segs, azimuth_deg=0.0, elevation_deg=0.0) == pytest.approx((0.0, -4.0, 0.85))
    cam_1_lao = evaluate_camera_position(1, piv_segs, azimuth_deg=30.0, elevation_deg=0.0)
    assert cam_1_lao == pytest.approx((2.0, -4.0 * 0.8660254037844386, 0.85))
    # Continuity across hold_end -> transition boundary
    trans_seg = next(s for s in piv_segs if isinstance(s, CameraSegment) and s.f0 < s.f1 and s.pos0 != s.pos1)
    assert evaluate_camera_position(
        trans_seg.f0, piv_segs, azimuth_deg=30.0, elevation_deg=0.0
    ) == pytest.approx(evaluate_camera_position(1, piv_segs, azimuth_deg=30.0, elevation_deg=0.0))
    cam_end_lao = evaluate_camera_position(30, piv_segs, azimuth_deg=30.0, elevation_deg=0.0)
    assert cam_end_lao == pytest.approx((0.01 + 0.52 * 0.5, 0.02 - 0.52 * 0.8660254037844386, 1.35))

    summary = build_bvh_summary(
        [{"curve_name": "c1", "total_points": 5, "outside_count": 0, "clamped_count": 1, "points": ["x"]}]
    )
    assert summary["total_inside"] == 5
    assert summary["all_zero_outside"] is True
    assert "points" not in summary["curves"][0]


# ---------------------------------------------------------------------------
# QA module unit tests (no Blender required)
# ---------------------------------------------------------------------------
def _good_anchors(frames: list[int], xy: tuple[float, float] = (960.0, 540.0)) -> dict:
    return {
        "fps": 30,
        "width": 1920,
        "height": 1080,
        "frames": {str(fr): {"liver": [xy[0], xy[1]]} for fr in frames},
    }


def test_qa_valid_off_white_passes(tmp_path: Path) -> None:
    frames = [1, 2, 3]
    for fr in frames:
        _make_rgba_png(tmp_path / f"frame_{fr:04d}.png")
    stats = composite_frames_off_white(tmp_path, frames)
    qa = evaluate_scene_qa(
        expected_frames=frames,
        out_dir=tmp_path,
        fps=30,
        frame_stats=stats,
        anchors_payload=_good_anchors(frames),
        required_anchors=["liver"],
        bvh_summary={"total_points": 10, "total_outside": 0},
        require_lumen=True,
    )
    assert assert_scene_qa_passed(qa)["passed"] is True
    # Confirm thumb_gray is not serialized into QA summary and composited file is valid RGB PNG
    assert "thumb_gray" not in json.dumps(qa)
    with Image.open(tmp_path / "frame_0001.png") as im:
        assert im.mode == "RGB"
        assert im.getpixel((0, 0)) == OFF_WHITE_RGB


def test_qa_rejects_black_frame(tmp_path: Path) -> None:
    frames = [1, 2]
    _make_rgba_png(tmp_path / "frame_0001.png")
    _make_rgba_png(tmp_path / "frame_0002.png", fg_rgba=(2, 2, 2, 255), fg_box=(0, 0, 32, 18))
    stats = composite_frames_off_white(tmp_path, frames)
    qa = evaluate_scene_qa(
        expected_frames=frames,
        out_dir=tmp_path,
        fps=30,
        frame_stats=stats,
        anchors_payload=_good_anchors(frames),
        required_anchors=["liver"],
        bvh_summary=None,
    )
    assert qa["passed"] is False
    assert qa["luma"]["black_frames"] == [2]


def test_qa_rejects_white_flash_frame(tmp_path: Path) -> None:
    frames = [1, 2]
    _make_rgba_png(tmp_path / "frame_0001.png")
    _make_rgba_png(tmp_path / "frame_0002.png", fg_rgba=(255, 255, 255, 255), fg_box=(0, 0, 32, 18))
    stats = composite_frames_off_white(tmp_path, frames)
    qa = evaluate_scene_qa(
        expected_frames=frames,
        out_dir=tmp_path,
        fps=30,
        frame_stats=stats,
        anchors_payload=_good_anchors(frames),
        required_anchors=["liver"],
        bvh_summary=None,
    )
    assert qa["passed"] is False
    assert qa["luma"]["white_flash_frames"] == [2]


def test_qa_rejects_single_frame_flicker(tmp_path: Path) -> None:
    frames = [1, 2, 3]
    _make_rgba_png(tmp_path / "frame_0001.png", fg_rgba=(180, 120, 100, 255), fg_box=(4, 2, 28, 16))
    _make_rgba_png(tmp_path / "frame_0002.png", fg_rgba=(30, 30, 30, 255), fg_box=(4, 2, 28, 16))
    _make_rgba_png(tmp_path / "frame_0003.png", fg_rgba=(180, 120, 100, 255), fg_box=(4, 2, 28, 16))
    stats = composite_frames_off_white(tmp_path, frames)
    luma_qa = check_frame_luma_sequence(stats)
    assert luma_qa["passed"] is False
    assert luma_qa["flicker_frames"] == [2]


@pytest.mark.parametrize("bad_bg", [(255, 255, 255), (60, 60, 60)])
def test_qa_rejects_wrong_background_color(tmp_path: Path, bad_bg: tuple[int, int, int]) -> None:
    frames = [1]
    _make_rgba_png(tmp_path / "frame_0001.png")
    stats = composite_frames_off_white(tmp_path, frames, bg_rgb=bad_bg)
    luma_qa = check_frame_luma_sequence(stats, bg_rgb=OFF_WHITE_RGB)
    assert luma_qa["passed"] is False
    assert luma_qa["off_white_failed_frames"] == [1]


@pytest.mark.parametrize(
    "bad_xy",
    [
        (40.0, 540.0),      # < 5% left margin (96.0)
        (1900.0, 540.0),    # > 95% right margin
        (960.0, 20.0),      # < 5% top margin (54.0)
        (-10.0, 540.0),     # outside frame
    ],
)
def test_qa_rejects_anchor_out_of_safe_margin(bad_xy: tuple[float, float]) -> None:
    res = check_anchors_safe_margin(_good_anchors([1], xy=bad_xy), ["liver"], [1])
    assert res["passed"] is False
    assert res["violations"][0]["reason"] == "out_of_safe_margin"


def test_qa_rejects_wrong_fps_missing_frame_and_outside_lumen(tmp_path: Path) -> None:
    _make_rgba_png(tmp_path / "frame_0001.png")
    stats = composite_frames_off_white(tmp_path, [1])
    qa = evaluate_scene_qa(
        expected_frames=[1, 2],
        out_dir=tmp_path,
        fps=24,
        frame_stats=stats,
        anchors_payload=_good_anchors([1, 2]),
        required_anchors=["liver"],
        bvh_summary={"total_points": 12, "total_outside": 2},
        require_lumen=True,
    )
    assert qa["passed"] is False
    assert any("fps=30" in f for f in qa["failures"])
    assert any("Missing rendered PNG frames" in f for f in qa["failures"])
    assert any("outside vessel lumen" in f for f in qa["failures"])


def test_write_rgb_png_and_runner_writes_qa_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    png_path = tmp_path / "atomic.png"
    write_rgb_png(png_path, 2, 2, bytes([247, 244, 236] * 4))
    with Image.open(png_path) as im:
        assert im.size == (2, 2)
        assert im.mode == "RGB"
        assert im.getpixel((1, 1)) == OFF_WHITE_RGB

    def failing_build(request, work_dir, render_frames):
        raise AnatomyQAError({"passed": False, "failures": ["forced failure"]}, "forced failure")

    blender_scene = SimpleNamespace(render=SimpleNamespace(filepath=""))
    blender_scene.frame_set = lambda frame: None
    monkeypatch.setitem(
        sys.modules,
        "bpy",
        SimpleNamespace(
            context=SimpleNamespace(scene=blender_scene),
            ops=SimpleNamespace(render=SimpleNamespace(render=lambda **kw: None)),
        ),
    )
    mod = ModuleType("healthvideo.anatomy3d.scenes.failing_qa_scene")
    mod.build = failing_build
    monkeypatch.setitem(sys.modules, mod.__name__, mod)

    input_path = tmp_path / "input.json"
    input_path.write_text(
        json.dumps(
            {
                "scene": "failing_qa_scene",
                "out_dir": "out",
                "frames": [1, 2],
                "fps": 30,
                "repo_root": str(ROOT),
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(sys, "argv", ["blender", "--", str(input_path)])
    with pytest.raises(AnatomyQAError, match="forced failure"):
        main()

    qa_file = tmp_path / "out" / "qa.json"
    assert qa_file.is_file()
    written = json.loads(qa_file.read_text(encoding="utf-8"))
    assert written["passed"] is False
    assert written["scene"] == "failing_qa_scene"
    assert written["rendered_frames"] == [1, 2]
