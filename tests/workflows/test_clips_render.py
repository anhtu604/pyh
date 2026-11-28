import json
import wave
from datetime import UTC, datetime
from pathlib import Path

import pytest

from healthvideo.domain.clip_plan import CTA_FRAMES, MAX_CLIP_FRAMES
from healthvideo.domain.gate_review import GateKind
from healthvideo.domain.storyboard import Storyboard
from healthvideo.storage.files import read_yaml
from healthvideo.tts.silent import SilentTTS
from healthvideo.workflows.gate_review import approve_gate
from healthvideo.workflows.incidents import IncidentError
from healthvideo.workflows.long_form import clip_render_input
from healthvideo.workflows.produce import produce_project
from healthvideo.workflows.review_html import render_video_packet
from tests.helpers import create_long_form_project_fixture, write_posts_fixture

REVIEWED_AT = datetime(2026, 9, 30, 9, 0, tzinfo=UTC)
REVIEWER = "BS Nguyễn Văn An"


def test_measured_clip_bounds_name_the_clip(tmp_path: Path) -> None:
    from healthvideo.workflows.long_form import render_clips

    frames = MAX_CLIP_FRAMES + 1
    project = create_long_form_project_fixture(tmp_path)
    board = Storyboard.model_validate(read_yaml(project / "revisions/001/storyboard/storyboard.yaml"))
    scene = board.scenes[0].model_copy(update={"duration_frames": frames - CTA_FRAMES})
    with pytest.raises(IncidentError, match=f"CL01.*{frames} frames") as exc_info:
        render_clips({"CL01": [scene]}, board, tmp_path / "stage", line_wavs={},
                     runner=lambda _: pytest.fail("Invalid clip rendered"))
    assert exc_info.value.incident.klass == "deterministic_data"
    assert exc_info.value.incident.target.clip == "CL01"


def test_clip_render_input_allows_under_legacy_floor(tmp_path: Path) -> None:
    project = create_long_form_project_fixture(tmp_path)
    board = Storyboard.model_validate(read_yaml(project / "revisions/001/storyboard/storyboard.yaml"))
    scene = board.scenes[0]
    assert scene.duration_frames + CTA_FRAMES < 1800
    render_input = clip_render_input(board, [scene], "audio/clips/CL01.wav")
    assert render_input.youtube_cta is not None
    assert render_input.youtube_cta.duration_frames == CTA_FRAMES
    assert sum(s.duration_frames for s in render_input.scenes) == scene.duration_frames


def test_clips_reuse_line_wavs_and_match_measured_scene_boundaries(tmp_path: Path) -> None:
    from tests.workflows.test_produce import CountingSilent

    project = create_long_form_project_fixture(tmp_path)
    approve_gate(project, GateKind.MEDICAL, reviewer=REVIEWER, now=REVIEWED_AT)
    tts = CountingSilent()
    produce_project(project, tts, _runner([]))
    assert tts.calls == 7  # one per script line, no extra clip TTS
    run = project / "revisions/001/renders"
    clip = json.loads((run / "clips/CL01.render-input.json").read_text(encoding="utf-8"))
    content_frames = sum(scene["duration_frames"] for scene in clip["scenes"])
    with wave.open(str(run / "audio/clips/CL01.wav"), "rb") as audio:
        assert audio.getnframes() == (content_frames + 90) * audio.getframerate() // 30
    # Compare the original spoken bytes; final tracks also contain separately ducked SFX.
    with wave.open(str(run / "audio/clips/CL01-voice.wav"), "rb") as audio:
        clip_content = audio.readframes(content_frames * audio.getframerate() // 30)
    with wave.open(str(run / "audio/narration-voice.wav"), "rb") as audio:
        assert clip_content == audio.readframes(content_frames * audio.getframerate() // 30)
    qa_path = run / "clips/CL01.video-qa.json"
    qa = json.loads(qa_path.read_text(encoding="utf-8"))
    assert qa["trailing_visual_ms"] <= 334
    assert qa["max_scene_drift_ms"] == 0
    qa["max_scene_drift_ms"] = 121
    qa_path.write_text(json.dumps(qa), encoding="utf-8")
    from tests.helpers import submit_video_fixture

    submit_video_fixture(project)
    with pytest.raises(ValueError, match="medically_approved"):
        produce_project(project, tts, lambda _: pytest.fail("Bad cached clip reused"))


def _runner(calls: list[list[str]]):
    def run(argv: list[str]) -> int:
        calls.append(argv)
        if "--public-dir" in argv:
            public_dir = Path(argv[argv.index("--public-dir") + 1])
            fonts = Path(__file__).resolve().parents[2] / "video/public/fonts"
            for name in ("BeVietnamPro-SemiBold.woff2", "BeVietnamPro-ExtraBold.woff2", "OFL.txt"):
                assert (public_dir / "fonts" / name).read_bytes() == (fonts / name).read_bytes()
        out = Path(argv[argv.index("--output") + 1]) if "--output" in argv else Path(argv[-1])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"mp4")
        return 0
    return run


def _produced(tmp_path: Path) -> tuple[Path, list[list[str]]]:
    project_dir = create_long_form_project_fixture(tmp_path)
    approve_gate(project_dir, GateKind.MEDICAL, reviewer=REVIEWER, now=REVIEWED_AT)
    write_posts_fixture(project_dir / "revisions" / "001")
    calls: list[list[str]] = []
    produce_project(project_dir, SilentTTS(), _runner(calls))
    from tests.helpers import submit_video_fixture

    submit_video_fixture(project_dir)
    return project_dir, calls


def test_clip_render_input_is_vertical_and_retimed(tmp_path: Path) -> None:
    project_dir = create_long_form_project_fixture(tmp_path)
    board = Storyboard.model_validate(
        read_yaml(project_dir / "revisions/001/storyboard/storyboard.yaml")
    )
    result = clip_render_input(board, board.scenes[2:4], "audio/clips/CL02.wav")
    assert (result.format_profile, result.width, result.height) == ("vertical_clip", 1080, 1920)
    assert [(s.id, s.start_frame, s.chapter_id) for s in result.scenes] == [
        ("S03", 0, None), ("S04", 900, None)
    ]
    assert [s.narration for s in result.scenes] == [s.narration for s in board.scenes[2:4]]


@pytest.mark.parametrize("artwork", [False, True])
def test_produce_renders_each_clip_vertical(tmp_path: Path, artwork_brand, monkeypatch, artwork) -> None:
    if artwork:
        from healthvideo.storage.files import write_yaml_atomic
        from healthvideo.workflows import produce

        data, _root = artwork_brand
        profile = tmp_path / 'artwork-brand.yaml'
        write_yaml_atomic(profile, data)
        monkeypatch.setattr(produce, 'BRAND_PROFILE_PATH', profile)
    project_dir, calls = _produced(tmp_path)
    renders = project_dir / "revisions" / "001" / "renders"
    manifest = json.loads((renders / "render-manifest.json").read_text(encoding="utf-8"))
    assert manifest["clips"] == {
        "CL01": "clips/CL01.mp4", "CL02": "clips/CL02.mp4", "CL03": "clips/CL03.mp4"
    }
    clip_input = json.loads(
        (renders / "clips" / "CL01.render-input.json").read_text(encoding="utf-8")
    )
    assert (clip_input["width"], clip_input["height"]) == (1080, 1920)
    assert [scene["id"] for scene in clip_input["scenes"]] == ["S01", "S02"]
    assert clip_input["youtube_cta"]["duration_frames"] == 90
    mascot = renders / clip_input["youtube_cta"]["mascot_path"]
    if artwork:
        assert mascot.suffix == '.png'
        assert mascot.read_bytes().startswith(b'\x89PNG\r\n\x1a\n')
    else:
        assert b"mascot-pose-welcome" in mascot.read_bytes()
        assert b"<text" not in mascot.read_bytes()
    assets = read_yaml(renders / "clips/cta/asset-manifest.yaml")
    assert assets["assets"][0]["kind"] == "mascot_reaction"
    assert assets["assets"][0]["semantic"] is False
    from healthvideo.storage.files import sha256_file
    assert assets["assets"][0]["sha256"] == sha256_file(mascot)
    rights = read_yaml(renders / "clips/cta/license-ledger.yaml")
    assert rights["entries"][0]["sha256"] == sha256_file(mascot)
    assert (renders / "audio" / "clips" / "CL01.wav").is_file()
    assert all((renders / relative).is_file() for relative in manifest["clips"].values())
    assert calls[-1][0] == "ffmpeg"
    clip_calls = [c for c in calls if c[0] != "ffmpeg" and not any(a.startswith("--frames") for a in c)]
    assert len(clip_calls) == 3
    html = render_video_packet(renders.parent)
    assert html.count("mascot đang dùng hình tạm") == (0 if artwork else 1)
    # The informational warning must allow Gate 2 approval in both cases.
    approve_gate(project_dir, GateKind.VIDEO, reviewer=REVIEWER, now=REVIEWED_AT)


def test_video_gate_binds_clips(tmp_path: Path) -> None:
    project_dir, _ = _produced(tmp_path)
    record = approve_gate(project_dir, GateKind.VIDEO, reviewer=REVIEWER, now=REVIEWED_AT)
    assert {f"renders/clips/CL0{n}.mp4" for n in (1, 2, 3)} <= record.artifact_hashes.keys()


def test_video_gate_refuses_missing_clip(tmp_path: Path) -> None:
    project_dir, _ = _produced(tmp_path)
    (project_dir / "revisions/001/renders/clips/CL02.mp4").unlink()
    with pytest.raises(FileNotFoundError, match="renders/clips/CL02.mp4"):
        approve_gate(project_dir, GateKind.VIDEO, reviewer=REVIEWER, now=REVIEWED_AT)


def test_video_packet_lists_clips(tmp_path: Path) -> None:
    project_dir, _ = _produced(tmp_path)
    html = render_video_packet(project_dir / "revisions" / "001")
    assert "../renders/clips/CL01.mp4" in html


def test_mascot_warning_in_both_review_packets_and_produce_qa(tmp_path: Path) -> None:
    from healthvideo.domain.brand import MascotPose
    from healthvideo.workflows.review_html import render_medical_packet
    from healthvideo.workflows.visual_assets import create_mascot_reaction_asset

    project = create_long_form_project_fixture(tmp_path)
    revision = project / "revisions/001"
    for number in (1, 2, 3):
        create_mascot_reaction_asset(
            project, scene_id=f"S{number:02d}", asset_name=f"test-guide-{number}",
            pose=MascotPose.WELCOME,
        )
    assert "Mascot share exceeds 35%" in render_medical_packet(revision)
    before = (revision / "storyboard/storyboard.yaml").read_bytes()
    approve_gate(project, GateKind.MEDICAL, reviewer=REVIEWER, now=REVIEWED_AT)
    write_posts_fixture(revision)
    produce_project(project, SilentTTS(), _runner([]))
    assert (revision / "storyboard/storyboard.yaml").read_bytes() == before
    assert "Mascot share exceeds 35%" in render_video_packet(revision)
    qa = json.loads((revision / "reviews/video-qa.json").read_text(encoding="utf-8"))
    rendered = json.loads((revision / "renders/render-input.json").read_text(encoding="utf-8"))
    assert qa["visual_budget"]["mascot_frames"] == sum(
        scene["duration_frames"] for scene in rendered["scenes"][:3]
    )
    assert qa["visual_budget"]["warnings"]
    from tests.helpers import submit_video_fixture

    submit_video_fixture(project)
    approve_gate(project, GateKind.VIDEO, reviewer=REVIEWER, now=REVIEWED_AT)


@pytest.mark.parametrize("artwork", [False, True])
def test_clip_cta_registers_reverse_logo_and_selected_mascot(tmp_path, artwork_brand, artwork) -> None:
    from healthvideo.domain.brand import BrandProfile
    from healthvideo.domain.storyboard import Storyboard
    from healthvideo.workflows.long_form import render_clips

    data, _root = artwork_brand
    if not artwork:
        data["mascot"]["artwork"] = None
    brand = BrandProfile.model_validate(data)
    project = create_long_form_project_fixture(tmp_path / "fixture")
    board = Storyboard.model_validate(read_yaml(project / "revisions/001/storyboard/storyboard.yaml"))
    stage = tmp_path / "stage"
    from healthvideo.render.timing import retime_storyboard
    from healthvideo.tts.base import TTSRequest

    line_wavs, line_ms = {}, {}
    for scene in board.scenes[:2]:
        path = tmp_path / f"{scene.script_line_id}.wav"
        audio = SilentTTS().synthesize(TTSRequest(text=scene.narration, language="vi"), path)
        line_wavs[scene.script_line_id] = path
        line_ms[scene.script_line_id] = audio.duration_ms
    board, _ = retime_storyboard(
        board.model_copy(update={"scenes": board.scenes[:2]}), line_ms
    )
    def run(argv):
        output = Path(argv[argv.index("--output") + 1])
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b"synthetic")
        return 0
    # Use measured timing so the declared source frames fit the synthetic speech.
    render_clips({"CL01": board.scenes[:2]}, board, stage, line_wavs=line_wavs,
                 runner=run, brand=brand)
    result = json.loads((stage / "clips/CL01.render-input.json").read_text(encoding="utf-8"))
    suffix = ".png" if artwork else ".svg"
    assert result["youtube_cta"]["mascot_path"] == f"clips/cta/welcome{suffix}"
    assert result["youtube_cta"]["logo_path"] == "clips/cta/logo.svg"
    logo = stage / result["youtube_cta"]["logo_path"]
    assert b"#F7F4EC" in logo.read_bytes()
    assets = read_yaml(stage / "clips/cta/asset-manifest.yaml")["assets"]
    rights = read_yaml(stage / "clips/cta/license-ledger.yaml")["entries"]
    from healthvideo.storage.files import sha256_file
    assert len(assets) == len(rights) == 2
    for asset, entry in zip(assets, rights, strict=True):
        assert asset["sha256"] == entry["sha256"] == sha256_file(stage / asset["path"])
        assert asset["semantic"] is False
    assert assets[1]["kind"] == "flourish"
    assert assets[1]["storyboard_role"] == "brand"


def test_r5_clip_render_input_preserves_profile_and_filters_used_assets(tmp_path: Path) -> None:
    from healthvideo.render.quality import R5RuntimeStoryboard, resolve_r5_shots
    from healthvideo.workflows.gate_review import (
        load_r5_revision_assets,
        snapshot_r5_assets,
    )
    from tests.e2e.test_r5_quality_offline import _synthetic_r5_project

    project = _synthetic_r5_project(tmp_path)
    revision = project / "revisions/001"
    board = Storyboard.model_validate(read_yaml(revision / "storyboard/storyboard.yaml"))
    snapshot_r5_assets(revision, board)
    r5_assets = load_r5_revision_assets(revision, board)
    resolved = resolve_r5_shots(
        R5RuntimeStoryboard.model_validate({**board.model_dump(), "estimated": True})
    )

    # CL01 (S02..S06, 2340 frames) stays 9:16, preserves r5_v1, and binds only used R5 assets.
    clip_scenes = resolved.scenes[1:6]
    used_paths = {p for scene in clip_scenes for shot in scene.shots for p in shot.asset_paths}
    filtered_assets = tuple(a for a in r5_assets if a.path in used_paths)
    clip = clip_render_input(
        resolved, clip_scenes, "audio/clips/CL01.wav", r5_assets=filtered_assets
    )
    assert (clip.format_profile, clip.width, clip.height) == ("vertical_clip", 1080, 1920)
    assert clip.quality_profile == "r5_v1"
    assert {a.path for a in clip.r5_assets} == used_paths
    assert clip.scenes[0].id == "S02"
    assert clip.scenes[0].start_frame == 0
    assert clip.scenes[0].resolved_shots[0].component == "ZoomChain"
