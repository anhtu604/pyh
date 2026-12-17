import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image
from typer.testing import CliRunner

from healthvideo.cli import app
from healthvideo.domain.storyboard import Scene
from healthvideo.render.input import RenderInput
from healthvideo.storage.files import write_yaml_atomic
from healthvideo.visuals.anatomy_library import (
    LIBRARY_PATH,
    record_approval,
)
from healthvideo.workflows import review_frames as frames


def test_imported_contact_sheet_covers_bytes_and_detects_tampering(tmp_path):
    from datetime import UTC, datetime

    from healthvideo.storage.files import read_yaml, sha256_file
    from healthvideo.workflows.asset_library import bind_image, import_image
    from tests.helpers import create_v2_project_fixture

    project = create_v2_project_fixture(tmp_path / 'projects')
    rev = project / 'revisions/001'
    image = tmp_path / 'fixture.png'
    Image.new('RGB', (30, 20), 'red').save(image)
    item = import_image(project, image, origin='Fixture', prompt='Red square fixture',
                        license='Fixture permission', source_url='https://example.test', now=datetime.now(UTC))
    board = read_yaml(rev / 'storyboard/storyboard.yaml')
    scene = next(s for s in board['scenes'] if s['visual'] == 'whiteboard')
    bind_image(project, item['id'], scene['id'], expected_revision='001')
    sheet = rev / 'reviews/imported-contact-sheet.png'
    assert sheet.is_file()
    metadata = read_yaml(sheet.with_suffix('.yaml'))
    assert metadata['assets'] == {item['path']: item['sha256']}
    assert metadata['sheet_sha256'] == sha256_file(sheet)
    assert frames.imported_reviewed_paths(rev)[item['path']] == rev / item['path']
    sheet.write_bytes(b'tampered')
    with pytest.raises(ValueError, match='stale'):
        frames.imported_reviewed_paths(rev)


def scene(
    number,
    start,
    duration=90,
    visual="anatomy_animation",
    subject="artery_cross_section",
):
    return Scene(
        id=f"S-TEST-{number:02}",
        start_frame=start,
        duration_frames=duration,
        narration="Synthetic illustration only.",
        visual=visual, on_screen_text="Synthetic illustration.",
        anatomy=(
            {
                "subject": subject,
                "state": "normal",
                "severity": 0,
                "motion": "Synthetic motion",
            }
            if visual != "whiteboard"
            else None
        ),
    )


def setup_project(tmp_path, *, clip=False, video=False):
    project = tmp_path / "synthetic"
    write_yaml_atomic(
        project / "project.yaml",
        {
            "schema_version": "2.0",
            "slug": "synthetic",
            "active_revision": "001",
        },
    )
    renders = project / "revisions/001/renders"
    input_path = renders / (
        "clips/CL01.render-input.json" if clip else "render-input.json"
    )
    input_path.parent.mkdir(parents=True, exist_ok=True)
    data = RenderInput(
        title="Synthetic QA",
        audio_file="audio/narration.wav",
        scenes=(scene(1, 0), scene(2, 90, visual="whiteboard")),
    )
    input_path.write_text(data.model_dump_json(), encoding="utf-8")
    if video:
        (input_path.parent / ("CL01.mp4" if clip else "video.mp4")).write_bytes(b"fake")
    return project, renders, data


def fake_runner(calls):
    def run(argv):
        calls.append(argv)
        if argv[0] == "pnpm":
            Path(argv[argv.index("--output") + 1]).write_bytes(b"draft")
        else:
            selection = Path(argv[argv.index('-filter_script:v') + 1]).read_text()
            for index, _ in enumerate(re.findall(r'eq\(n\\,\d+\)', selection)):
                Image.new("RGB", (54, 96), "red").save(argv[-1] % index)
        return 0

    return run


@pytest.mark.skipif(shutil.which('ffmpeg') is None, reason='FFmpeg unavailable')
@pytest.mark.parametrize('dense', [False, True])
@pytest.mark.real_process
def test_batch_extraction_matches_individual_video_frames(tmp_path, monkeypatch, dense):
    project, renders, _ = setup_project(tmp_path, video=True)
    video = renders / 'video.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i',
                    'testsrc2=size=64x64:rate=30:duration=6', '-c:v', 'libx264', str(video)],
                   check=True, capture_output=True)
    expected = []
    for frame in (9, 99):
        image = tmp_path / f'expected-{frame}.png'
        subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', str(video),
                        '-vf', f'select=eq(n\\,{frame})', '-frames:v', '1', str(image)],
                       check=True, capture_output=True)
        with Image.open(image) as decoded:
            expected.append(decoded.tobytes())
    observed = []
    tile = frames.tile_frames

    def capture(samples, images, *args):
        if not observed:
            for image in images:
                with Image.open(image) as decoded:
                    observed.append(decoded.tobytes())
        return tile(samples, images, *args)

    monkeypatch.setattr(frames, 'tile_frames', capture)
    calls = []

    def run(argv):
        calls.append(argv)
        return subprocess.run(argv, capture_output=True, check=False).returncode

    frames.review_frames(project, runner=run, every=1 / 30 if dense else None)
    assert ([observed[9], observed[99]] if dense else observed) == expected
    assert len(observed) == (180 if dense else 2)
    assert len(calls) == (4 if dense else 1)
    assert all("-filter_script:v" in argv for argv in calls)


def test_scene_samples_clamp_offset_and_dense_range():
    data = RenderInput(
        title="Synthetic",
        audio_file="audio/test.wav",
        scenes=(scene(1, 0, 3), scene(2, 3, 90)),
    )
    assert [(s.scene_id, s.frame) for s in frames.sample_frames(data)] == [
        ("S-TEST-01", 2),
        ("S-TEST-02", 12),
    ]
    assert [
        s.frame for s in frames.sample_frames(data, start=0, end=0.2, every=0.1)
    ] == [0, 3, 6]
    with pytest.raises(ValueError):
        frames.sample_frames(data, every=0)
    with pytest.raises(ValueError):
        frames.sample_frames(data, start=float("nan"))


def test_tiles_paginate_keep_portrait_aspect_and_record_cells(tmp_path):
    data = RenderInput(
        title="Synthetic",
        audio_file="audio/test.wav",
        scenes=tuple(scene(i, i * 90) for i in range(9)),
    )
    samples = frames.sample_frames(data)
    images = []
    for i in range(9):
        path = tmp_path / f"frame-{i}.png"
        Image.new("RGB", (54, 96), "red").save(path)
        images.append(path)
    entries = frames.tile_frames(samples, images, tmp_path / "sheets", data)
    assert len(entries) == 9
    assert entries[8]["sheet"] == "sheet-02.png"
    assert entries[8]["cell"] == 0
    assert entries[0]["time"] == 0.3
    with Image.open(tmp_path / "sheets/sheet-01.png") as sheet:
        cell_h = 640 + frames.LABEL_STRIP_HEIGHT
        assert sheet.size == (360 * 4, cell_h * 2)
        assert sheet.getpixel((180, 100)) == (255, 0, 0)
        assert sheet.getpixel((180, 639)) == (255, 0, 0)  # bottom of frame stays unobstructed
        assert sheet.getpixel((180, 640 + frames.LABEL_STRIP_HEIGHT - 10)) == (0, 0, 0)  # label strip below frame
    frames.tile_frames(samples[:1], images[:1], tmp_path / "sheets", data)
    assert not (tmp_path / "sheets/sheet-02.png").exists()


@pytest.mark.parametrize("clip", [False, True])
@pytest.mark.parametrize("existing", [False, True])
def test_workflow_uses_active_input_fake_runner_and_preserves_state(
    tmp_path, clip, existing
):
    project, renders, _ = setup_project(tmp_path, clip=clip, video=existing)
    before = (project / "project.yaml").read_bytes()
    calls = []
    output = frames.review_frames(
        project, clip="CL01" if clip else None, runner=fake_runner(calls)
    )
    assert (project / "project.yaml").read_bytes() == before
    assert output.is_relative_to(renders / "review-frames")
    index = json.loads((output / "index.json").read_text())
    assert [e["frame"] for e in index["frames"]] == [9, 99]
    mechanism = json.loads((output / "mechanism/index.json").read_text())
    assert [e["scene_id"] for e in mechanism["frames"]] == ["S-TEST-01"]
    render_calls = [c for c in calls if c[0] == "pnpm"]
    assert len(render_calls) == (0 if existing else 1)
    if render_calls:
        assert "--scale=0.5" in render_calls[0]
        assert render_calls[0][render_calls[0].index("--public-dir") + 1] == str(
            renders.resolve()
        )
    assert len([call for call in calls if call[0] == 'ffmpeg']) == 1
    assert '-filter_script:v' in calls[-1]


def test_cli_dense_sampling_and_invalid_clip(tmp_path, monkeypatch):
    project, _, _ = setup_project(tmp_path)
    calls = []
    monkeypatch.setattr("healthvideo.cli.run_render_argv", fake_runner(calls))
    result = CliRunner().invoke(
        app,
        [
            "step", "review-frames",
            str(project),
            "--from",
            "1",
            "--to",
            "2",
            "--every",
            "0.5",
        ],
    )
    assert result.exit_code == 0, result.output
    output = Path(result.output.strip())
    assert [
        e["frame"] for e in json.loads((output / "index.json").read_text())["frames"]
    ] == [30, 45, 60]
    bad = CliRunner().invoke(
        app, ["step", "review-frames", str(project), "--clip", "../bad"]
    )
    assert bad.exit_code == 1


def test_failed_extraction_does_not_publish_index(tmp_path):
    project, renders, _ = setup_project(tmp_path, video=True)
    with pytest.raises(RuntimeError, match="FFmpeg"):
        frames.review_frames(project, runner=lambda argv: 1)
    assert not list((renders / "review-frames").rglob("index.json"))


def test_reuses_current_draft_but_rerenders_when_public_media_changes(tmp_path):
    project, renders, _ = setup_project(tmp_path)
    calls = []
    frames.review_frames(project, runner=fake_runner(calls))
    calls.clear()
    frames.review_frames(project, runner=fake_runner(calls))
    assert not any(c[0] == "pnpm" for c in calls)
    media = renders / "audio/narration.wav"
    media.parent.mkdir(parents=True)
    media.write_bytes(b"new synthetic audio")
    calls.clear()
    frames.review_frames(project, runner=fake_runner(calls))
    assert sum(c[0] == "pnpm" for c in calls) == 1


@pytest.mark.parametrize(
    "kind", ["anatomy_animation", "process_animation", "comparison", "timelapse"]
)
def test_all_four_mechanism_kinds_are_included(tmp_path, kind):
    project, renders, data = setup_project(tmp_path, clip=True, video=True)
    data = data.model_copy(update={"scenes": (scene(1, 0, visual=kind),)})
    (renders / "clips/CL01.render-input.json").write_text(data.model_dump_json())
    frames.review_frames(project, clip="CL01", runner=fake_runner([]))
    assert [p.name for p in frames.mechanism_sheets(renders.parent)] == ["sheet-01.png"]


def test_packet_attaches_only_mechanism_sheets_without_changing_gate_hashes(tmp_path):
    from healthvideo.workflows.gate_review import (
        hash_reviewed_artifacts,
        video_reviewed_paths,
    )
    from healthvideo.workflows.review_html import render_video_packet

    project, renders, data = setup_project(tmp_path, video=True)
    revision = renders.parent
    write_yaml_atomic(revision / "assets/asset-manifest.yaml", {"assets": []})
    write_yaml_atomic(
        revision / "storyboard/storyboard.yaml",
        {
            "title": data.title,
            "scenes": [s.model_dump(mode="json") for s in data.scenes],
        },
    )
    (renders / "render-manifest.json").write_text("{}")
    before = hash_reviewed_artifacts(video_reviewed_paths(revision))
    assert "sheet-01.png" not in render_video_packet(revision)
    frames.review_frames(project, runner=fake_runner([]))
    html = render_video_packet(revision)
    assert "review-frames/long/mechanism/sheet-01.png" in html
    assert "review-frames/long/sheet-01.png" not in html
    assert hash_reviewed_artifacts(video_reviewed_paths(revision)) == before
    (renders / "video.mp4").write_bytes(b"new video")
    assert "sheet-01.png" not in render_video_packet(revision)


def test_review_frames_includes_new_and_modified_components(tmp_path):
    from healthvideo.workflows.gate_review import (
        hash_reviewed_artifacts,
        video_reviewed_paths,
    )

    anatomy_dir = tmp_path / LIBRARY_PATH.parent
    anatomy_dir.mkdir(parents=True, exist_ok=True)
    (anatomy_dir / "ArterySection.tsx").write_text(
        "export const ArterySection = () => <svg data-layer='lumen' />;\n",
        encoding="utf-8",
    )
    (anatomy_dir / "Heart.tsx").write_text(
        "export const Heart = () => <svg data-chamber='ventricles' />;\n",
        encoding="utf-8",
    )
    (anatomy_dir / "Nephron.tsx").write_text(
        "export const Nephron = () => <svg data-layer='glomerulus' />;\n",
        encoding="utf-8",
    )
    (anatomy_dir / "Lung.tsx").write_text(
        "export const Lung = () => <svg data-layer='alveoli' />;\n",
        encoding="utf-8",
    )
    (tmp_path / LIBRARY_PATH).write_text(
        json.dumps(
            {
                "version": 1,
                "components": {
                    "artery_cross_section": {
                        "file": "ArterySection.tsx",
                        "layers": ["lumen"],
                    },
                    "heart": {
                        "file": "Heart.tsx",
                        "layers": ["ventricles"],
                    },
                    "nephron": {
                        "file": "Nephron.tsx",
                        "layers": ["glomerulus"],
                    },
                    "lung": {
                        "file": "Lung.tsx",
                        "layers": ["alveoli"],
                    },
                },
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    record_approval(
        tmp_path,
        ["heart", "nephron"],
        project="previous-project",
        revision="001",
    )
    (anatomy_dir / "Heart.tsx").write_text(
        "export const Heart = () => <svg data-chamber='ventricles-updated' />;\n",
        encoding="utf-8",
    )

    project, renders, data = setup_project(tmp_path, video=True)
    data = data.model_copy(
        update={
            "scenes": (
                scene(1, 0, subject="artery_cross_section"),
                scene(2, 90, subject="heart"),
                scene(3, 180, subject="nephron"),
                scene(4, 270, visual="whiteboard"),
            )
        }
    )
    (renders / "render-input.json").write_text(
        data.model_dump_json(),
        encoding="utf-8",
    )
    revision = renders.parent
    (renders / "render-manifest.json").write_text("{}", encoding="utf-8")
    before_project = (project / "project.yaml").read_bytes()
    before_hashes = hash_reviewed_artifacts(video_reviewed_paths(revision))

    output = frames.review_frames(project, runner=fake_runner([]))

    assert (project / "project.yaml").read_bytes() == before_project
    assert hash_reviewed_artifacts(video_reviewed_paths(revision)) == before_hashes
    assert not (revision / "reviews").exists()

    for index_path in (output / "index.json", output / "mechanism/index.json"):
        meta = json.loads(index_path.read_text(encoding="utf-8"))
        assert meta["unapproved_components"] == {
            "artery_cross_section": "new",
            "heart": "modified",
        }
        assert meta["unapproved_components_heading"] == (
            frames.UNAPPROVED_COMPONENTS_HEADING
        )
        section = meta["unapproved_components_section"]
        assert frames.UNAPPROVED_COMPONENTS_HEADING in section
        assert "- artery_cross_section: new" in section
        assert "- heart: modified" in section
        assert "nephron" not in section
        assert "lung" not in section

    md_text = (output / "mechanism/unapproved-components.md").read_text(
        encoding="utf-8"
    )
    assert frames.UNAPPROVED_COMPONENTS_HEADING in md_text
    assert "- artery_cross_section: new" in md_text
    assert "- heart: modified" in md_text


def test_sample_hook_and_transition_frames_covers_0_to_3s_and_scene_boundaries():
    data = RenderInput(
        title="Synthetic",
        audio_file="audio/test.wav",
        scenes=(
            scene(1, 0, 120),
            scene(2, 120, 120, visual="whiteboard"),
            scene(3, 240, 120),
        ),
    )
    focus = frames.sample_hook_and_transition_frames(data)
    by_frame = {s.frame: s for s in focus}
    # Hook 0-3s at 30fps every 0.5s: 0, 15, 30, 45, 60, 75, 90
    for f in (0, 15, 30, 45, 60, 75, 90):
        assert f in by_frame
        assert "hook" in by_frame[f].tag
    # Transitions around boundaries 120 and 240 (before -6, at 0, after +12)
    for f in (114, 120, 132, 234, 240, 252):
        assert f in by_frame
        assert "transition" in by_frame[f].tag
    assert [s.frame for s in focus] == sorted(by_frame)


def test_review_frames_writes_hook_and_transition_sheets_alongside_periodic(tmp_path):
    project, _, _ = setup_project(tmp_path, video=True)
    calls = []
    output = frames.review_frames(project, runner=fake_runner(calls))
    assert len([c for c in calls if c[0] == "ffmpeg"]) == 1
    main_index = json.loads((output / "index.json").read_text(encoding="utf-8"))
    assert [e["frame"] for e in main_index["frames"]] == [9, 99]
    assert main_index["hook_transitions_index"] == "hook-transitions/index.json"
    assert main_index["hook_transition_sheets"]
    focus_index = json.loads((output / "hook-transitions/index.json").read_text(encoding="utf-8"))
    focus_frames = {e["frame"]: e["tag"] for e in focus_index["frames"]}
    assert 0 in focus_frames and "hook" in focus_frames[0]
    assert 90 in focus_frames and "transition" in focus_frames[90]
    assert (output / "hook-transitions/sheet-01.png").is_file()


def test_review_frames_batches_select_filters_to_at_most_50_frames(tmp_path):
    """Ensure >100 sampled frames (including hook+transitions) split into <=50-frame FFmpeg batches."""
    import re

    project, renders, data = setup_project(tmp_path, video=True)
    many_scenes = tuple(scene(i + 1, i * 30, 30) for i in range(60))
    long_data = RenderInput(
        title=data.title,
        audio_file=data.audio_file,
        scenes=many_scenes,
    )
    (renders / "render-input.json").write_text(
        long_data.model_dump_json(),
        encoding="utf-8",
    )
    captured_terms: list[int] = []

    def inspecting_runner(argv):
        if argv[0] == "ffmpeg":
            filter_path = Path(argv[argv.index("-filter_script:v") + 1])
            script_text = filter_path.read_text(encoding="utf-8")
            term_count = len(re.findall(r"eq\(n\\,\d+\)", script_text))
            captured_terms.append(term_count)
            for idx in range(term_count):
                Image.new("RGB", (54, 96), "blue").save(argv[-1] % idx)
            return 0
        return 0

    frames.review_frames(project, runner=inspecting_runner, every=0.5)
    assert captured_terms, "expected FFmpeg batch calls"
    assert all(1 <= count <= frames.FFMPEG_SELECT_BATCH_SIZE <= 50 for count in captured_terms)
    assert max(len(captured_terms), 1) >= 2


def test_sample_keyframes_covers_hook_body_and_outro():
    data = RenderInput(
        title="Synthetic 120s",
        audio_file="audio/test.wav",
        scenes=tuple(
            scene(i + 1, i * 150, 150, visual="whiteboard" if i % 2 else "anatomy_animation")
            for i in range(24)
        ),
    )
    samples = frames.sample_keyframes(data)
    assert len(samples) == 6
    assert samples[0].frame == 15  # hook ~0.5s at 30fps
    assert samples[0].tag == "hook"
    assert [s.tag for s in samples[1:5]] == ["body", "body", "body", "body"]
    assert samples[-1].frame == 3569  # 1s before end (frame 3599 - 30)
    assert samples[-1].tag == "outro"
    assert [s.frame for s in samples] == sorted(s.frame for s in samples)
    assert len({s.frame for s in samples}) == 6

    short_data = RenderInput(
        title="Short 1s",
        audio_file="audio/test.wav",
        scenes=(scene(1, 0, 30),),
    )
    short_samples = frames.sample_keyframes(short_data)
    assert len(short_samples) == 6
    assert 0 <= short_samples[0].frame <= short_samples[-1].frame <= 29


def test_review_frames_extracts_6_keyframes_720p_and_records_index_schema(tmp_path):
    project, _, _ = setup_project(tmp_path, video=True)
    calls = []

    def hd_runner(argv):
        calls.append(argv)
        if argv[0] == "ffmpeg":
            selection = Path(argv[argv.index("-filter_script:v") + 1]).read_text(
                encoding="ascii"
            )
            for idx, _ in enumerate(re.findall(r"eq\(n\\,\d+\)", selection)):
                Image.new("RGB", (1920, 1080), "navy").save(argv[-1] % idx)
        return 0

    output = frames.review_frames(project, runner=hd_runner)
    index = json.loads((output / "index.json").read_text(encoding="utf-8"))

    # Backward-compatible fields remain intact.
    assert [e["frame"] for e in index["frames"]] == [9, 99]
    assert index["hook_transitions_index"] == "hook-transitions/index.json"
    assert index["hook_transition_sheets"]
    assert index["clip_sheets"] == []

    # 6 full-resolution 720p keyframes recorded in index.json and written to disk.
    keyframes = index["keyframes_720p"]
    assert len(keyframes) == 6
    assert [k["path"] for k in keyframes] == [
        f"keyframes-720p/keyframe-{i:02d}.png" for i in range(1, 7)
    ]
    assert keyframes[0]["time_s"] == 0.5
    assert keyframes[-1]["time_s"] > keyframes[0]["time_s"]
    assert [k["time_s"] for k in keyframes] == sorted(k["time_s"] for k in keyframes)
    for entry in keyframes:
        kf_path = output / entry["path"]
        assert kf_path.is_file()
        with Image.open(kf_path) as image:
            assert image.size == (1280, 720)


def test_review_frames_generates_9_16_clip_sheets_when_clips_exist(tmp_path):
    project, renders, _ = setup_project(tmp_path, video=True)
    clips_dir = renders / "clips"
    clips_dir.mkdir(parents=True, exist_ok=True)

    clip1_data = RenderInput(
        title="Clip 01",
        width=1080,
        height=1920,
        audio_file="audio/clips/CL01.wav",
        scenes=tuple(
            scene(i + 1, i * 150, 150, visual="whiteboard" if i % 2 else "anatomy_animation")
            for i in range(12)
        ),
    )
    (clips_dir / "CL01.render-input.json").write_text(
        clip1_data.model_dump_json(), encoding="utf-8"
    )
    (clips_dir / "CL01.mp4").write_bytes(b"fake-clip-1")
    # CL02 without render-input.json verifies fallback vertical sheet extraction.
    (clips_dir / "CL02.mp4").write_bytes(b"fake-clip-2")

    calls = []
    output = frames.review_frames(project, runner=fake_runner(calls))
    index = json.loads((output / "index.json").read_text(encoding="utf-8"))

    assert index["clip_sheets"] == [
        {"clip_id": "CL01", "path": "clips/CL01.png"},
        {"clip_id": "CL02", "path": "clips/CL02.png"},
    ]
    for entry in index["clip_sheets"]:
        sheet_path = output / entry["path"]
        assert sheet_path.is_file()
        with Image.open(sheet_path) as sheet:
            assert sheet.size == (360 * 3, (640 + frames.LABEL_STRIP_HEIGHT) * 2)

    # Removing CL02.mp4 and re-running removes stale clip sheet.
    (clips_dir / "CL02.mp4").unlink()
    output = frames.review_frames(project, runner=fake_runner([]))
    refreshed = json.loads((output / "index.json").read_text(encoding="utf-8"))
    assert refreshed["clip_sheets"] == [{"clip_id": "CL01", "path": "clips/CL01.png"}]
    assert not (output / "clips/CL02.png").exists()


def test_contact_sheet_label_strip_sits_outside_frame_and_preserves_bottom_bar(tmp_path):
    """3D.45 Bug 1: label bar must sit in a separate strip below each frame, never covering the bottom pixels."""
    # 1) 16:9 long-form tile_frames with a bright magenta bar in the bottom 10%
    frame_16x9 = Image.new("RGB", (640, 360), (20, 40, 80))
    for y in range(324, 360):
        for x in range(640):
            frame_16x9.putpixel((x, y), (255, 0, 200))
    frame_16x9_path = tmp_path / "frame-16x9.png"
    frame_16x9.save(frame_16x9_path)

    data_16x9 = RenderInput(
        title="Synthetic 16:9",
        format_profile="youtube_long",
        width=1920,
        height=1080,
        audio_file="audio/test.wav",
        scenes=(scene(1, 0, 90),),
    )
    samples = frames.sample_frames(data_16x9)
    frames.tile_frames(samples, [frame_16x9_path], tmp_path / "sheets-16x9", data_16x9)
    frame_h_16x9 = round(360 * 1080 / 1920)  # 202
    cell_h_16x9 = frame_h_16x9 + frames.LABEL_STRIP_HEIGHT
    with Image.open(tmp_path / "sheets-16x9/sheet-01.png") as sheet:
        assert sheet.size == (360 * 4, cell_h_16x9 * 2)
        # Bottom row of the actual frame must still be magenta (unobstructed)
        for x in (10, 180, 350):
            r, g, b = sheet.getpixel((x, frame_h_16x9 - 1))
            assert r > 220 and g < 30 and b > 170, f"bottom frame pixel at x={x} was covered: {(r, g, b)}"
        # Separate label strip below frame has black background and white label text
        strip_pixels = [
            sheet.getpixel((x, y))
            for y in range(frame_h_16x9, cell_h_16x9)
            for x in range(360)
        ]
        assert (0, 0, 0) in strip_pixels
        assert any(r > 200 and g > 200 and b > 200 for (r, g, b) in strip_pixels)

    # 2) 9:16 clip sheet _tile_clip_sheet with a bright cyan bar in the bottom 10%
    frame_9x16 = Image.new("RGB", (360, 640), (30, 30, 30))
    for y in range(576, 640):
        for x in range(360):
            frame_9x16.putpixel((x, y), (0, 240, 240))
    frame_9x16_path = tmp_path / "frame-9x16.png"
    frame_9x16.save(frame_9x16_path)

    clip_dest = tmp_path / "clips/CL01.png"
    frames._tile_clip_sheet(
        "CL01",
        [frames.FrameSample("S01", 30)],
        [frame_9x16_path],
        clip_dest,
        width=1080,
        height=1920,
        fps=30,
    )
    frame_h_9x16 = round(frames.CLIP_SHEET_CELL_WIDTH * 1920 / 1080)  # 640
    cell_h_9x16 = frame_h_9x16 + frames.LABEL_STRIP_HEIGHT
    with Image.open(clip_dest) as clip_sheet:
        assert clip_sheet.size == (frames.CLIP_SHEET_CELL_WIDTH * 3, cell_h_9x16 * 2)
        for x in (10, 180, 350):
            r, g, b = clip_sheet.getpixel((x, frame_h_9x16 - 1))
            assert r < 30 and g > 210 and b > 210, f"bottom clip pixel at x={x} was covered: {(r, g, b)}"
        strip_pixels = [
            clip_sheet.getpixel((x, y))
            for y in range(frame_h_9x16, cell_h_9x16)
            for x in range(frames.CLIP_SHEET_CELL_WIDTH)
        ]
        assert (0, 0, 0) in strip_pixels
        assert any(r > 200 and g > 200 and b > 200 for (r, g, b) in strip_pixels)


def test_contact_sheet_no_overlap_invariant_enforced_across_all_builders(tmp_path):
    """3D.46 invariant: assert_label_outside_frame rejects any label overlapping frame pixels."""
    from healthvideo.storage.files import sha256_file, write_yaml_atomic

    with pytest.raises(ValueError, match="đè lên khung hình"):
        frames.assert_label_outside_frame(202, 172, 202, context="tile_frames")
    with pytest.raises(ValueError, match="cell_height"):
        frames.assert_label_outside_frame(202, 202, 202, context="tile_frames")
    frames.assert_label_outside_frame(202, 202, 232, context="tile_frames")

    # Also verify imported_contact_sheet preserves the bottom pixels of the imported asset
    rev = tmp_path / "rev"
    imp_path = rev / "assets/imported/hero.png"
    imp_path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (360, 220), (30, 50, 90))
    for y in range(200, 220):
        for x in range(360):
            img.putpixel((x, y), (40, 250, 60))
    img.save(imp_path)
    digest = sha256_file(imp_path)
    write_yaml_atomic(
        rev / "assets/asset-manifest.yaml",
        {
            "assets": [
                {
                    "path": "assets/imported/hero.png",
                    "storyboard_role": "S01",
                    "sha256": digest,
                }
            ]
        },
    )
    write_yaml_atomic(
        rev / "assets/library.yaml",
        {
            "items": [
                {
                    "path": "assets/imported/hero.png",
                    "origin": "doctor_photo",
                    "used_in": ["S01"],
                }
            ]
        },
    )
    sheet_path = frames.imported_contact_sheet(rev)
    assert sheet_path is not None and sheet_path.is_file()
    with Image.open(sheet_path) as sheet:
        assert sheet.size == (720, 260)
        for x in (10, 180, 350):
            r, g, b = sheet.getpixel((x, 219))
            assert r < 80 and g > 210 and b < 90, f"imported bottom pixel covered at x={x}: {(r, g, b)}"


def _r5_contract_fixture() -> dict:
    return {
        "questions": [
            {
                "id": "Q1",
                "text": "Than hoạt tính bám chất thế nào?",
                "hook_line_id": "L01",
                "answer_line_ids": ["L01"],
            },
            {
                "id": "Q2",
                "text": "Chất không bám đi đâu?",
                "hook_line_id": "L02",
                "answer_line_ids": ["L02"],
            },
        ],
        "blocks": [
            {
                "id": "B1",
                "line_ids": ["L01", "L02"],
                "question_ids": ["Q1", "Q2"],
                "takeaway_line_id": "L02",
                "professional_update": True,
            }
        ],
    }


def _charcoal_scene(
    scene_id: str,
    start_frame: int,
    duration_frames: int,
    narration: str,
    *,
    cues: list[dict],
    beats: list[dict],
    resolved_shots: list[dict],
) -> Scene:
    return Scene(
        id=scene_id,
        start_frame=start_frame,
        duration_frames=duration_frames,
        narration=narration,
        visual="anatomy_animation",
        anatomy={
            "subject": "activated_charcoal_adsorption",
            "state": "normal",
            "severity": 0,
            "motion": "Static cue progression",
            "cues": cues,
        },
        beats=beats,
        resolved_shots=resolved_shots,
    )


def _fx18b_charcoal_render_input() -> RenderInput:
    """Synthetic ActivatedCharcoalAdsorption S21-S24 mirroring PB-N01 FX.18b cues."""
    s21 = _charcoal_scene(
        "S21",
        0,
        180,
        "Hạt than có lỗ xốp nhỏ để phân tử chất có thể bám vào bề mặt.",
        cues=[
            {"word": "lỗ xốp", "action": "pores", "start_frame": 25},
            {"word": "có thể bám", "action": "bind", "start_frame": 80},
        ],
        beats=[
            {
                "at": "lỗ xốp",
                "focus": "pores",
                "labels": ["charcoal", "pores"],
                "action": "pores",
            },
            {
                "at": "có thể bám",
                "focus": "pores",
                "labels": ["pores", "adsorption"],
                "action": "bind",
            },
        ],
        resolved_shots=[
            {
                "id": "SH_S21_01",
                "kind": "story",
                "tier": "Lòng ruột",
                "component": "ScaleChain",
                "asset_paths": [],
                "question_ids": ["Q1"],
                "start_frame": 0,
                "end_frame": 80,
                "actions": [
                    {
                        "actor": "Hạt than",
                        "compartment": "Lòng ruột",
                        "change": "pores",
                        "outcome": "Hiện mạng lỗ xốp",
                        "start_frame": 0,
                        "end_frame": 80,
                    }
                ],
                "text_windows": [
                    {"kind": "label", "text": "Lỗ xốp", "start_frame": 0, "end_frame": 80}
                ],
            },
            {
                "id": "SH_S21_02",
                "kind": "story",
                "tier": "Lòng ruột",
                "component": "ScaleChain",
                "asset_paths": [],
                "question_ids": ["Q1"],
                "start_frame": 80,
                "end_frame": 180,
                "actions": [
                    {
                        "actor": "Phân tử chất",
                        "compartment": "Lòng ruột",
                        "change": "bind",
                        "outcome": "Chất bám trên mặt than",
                        "start_frame": 80,
                        "end_frame": 180,
                    }
                ],
                "text_windows": [
                    {"kind": "label", "text": "Chất bám", "start_frame": 80, "end_frame": 180}
                ],
            },
        ],
    )
    s22 = _charcoal_scene(
        "S22",
        180,
        160,
        "Thuốc đi qua niêm mạc là hấp thu còn chất bám vào than là hấp phụ.",
        cues=[
            {"word": "hấp thu", "action": "absorb", "start_frame": 73},
            {"word": "chất bám", "action": "bind", "start_frame": 87},
        ],
        beats=[
            {
                "at": "hấp thu",
                "focus": "compare",
                "labels": ["absorption", "capillary"],
                "action": "absorb",
            },
            {
                "at": "chất bám",
                "focus": "compare",
                "labels": ["absorption", "adsorption"],
                "action": "bind",
            },
        ],
        resolved_shots=[
            {
                "id": "SH_S22_01",
                "kind": "story",
                "tier": "Niêm mạc",
                "component": "ScaleChain",
                "asset_paths": [],
                "question_ids": ["Q1"],
                "start_frame": 0,
                "end_frame": 87,
                "actions": [
                    {
                        "actor": "Thuốc",
                        "compartment": "Niêm mạc",
                        "change": "absorb",
                        "outcome": "Hấp thu qua niêm mạc",
                        "start_frame": 0,
                        "end_frame": 87,
                    }
                ],
                "text_windows": [
                    {"kind": "label", "text": "Hấp thu", "start_frame": 0, "end_frame": 87}
                ],
            },
            {
                "id": "SH_S22_02",
                "kind": "story",
                "tier": "Lòng ruột",
                "component": "ScaleChain",
                "asset_paths": [],
                "question_ids": ["Q1"],
                "start_frame": 87,
                "end_frame": 160,
                "actions": [
                    {
                        "actor": "Chất bám",
                        "compartment": "Lòng ruột",
                        "change": "bind",
                        "outcome": "Hấp phụ trên than",
                        "start_frame": 87,
                        "end_frame": 160,
                    }
                ],
                "text_windows": [
                    {"kind": "label", "text": "Hấp phụ", "start_frame": 87, "end_frame": 160}
                ],
            },
        ],
    )
    s23 = _charcoal_scene(
        "S23",
        340,
        160,
        "Lượng còn tự do trong lòng ruột giảm tùy theo ái lực từng chất.",
        cues=[{"word": "lượng còn tự do", "action": "affinity", "start_frame": 41}],
        beats=[
            {
                "at": "lượng còn tự do",
                "focus": "free_pool",
                "labels": ["charcoal", "adsorption"],
                "action": "affinity",
            }
        ],
        resolved_shots=[
            {
                "id": "SH_S23_01",
                "kind": "story",
                "tier": "Lòng ruột",
                "component": "ScaleChain",
                "asset_paths": [],
                "question_ids": ["Q1"],
                "start_frame": 0,
                "end_frame": 67,
                "actions": [
                    {
                        "actor": "Chất bám",
                        "compartment": "Lòng ruột",
                        "change": "bind",
                        "outcome": "Giảm lượng tự do",
                        "start_frame": 0,
                        "end_frame": 67,
                    }
                ],
                "text_windows": [
                    {"kind": "label", "text": "Chất bám", "start_frame": 0, "end_frame": 67}
                ],
            },
            {
                "id": "SH_S23_02",
                "kind": "story",
                "tier": "Lòng ruột",
                "component": "ScaleChain",
                "asset_paths": [],
                "question_ids": ["Q1"],
                "start_frame": 67,
                "end_frame": 160,
                "actions": [
                    {
                        "actor": "Ái lực",
                        "compartment": "Lòng ruột",
                        "change": "affinity",
                        "outcome": "Mức bám tùy từng chất",
                        "start_frame": 67,
                        "end_frame": 160,
                    }
                ],
                "text_windows": [
                    {"kind": "label", "text": "Tùy từng chất", "start_frame": 67, "end_frame": 160}
                ],
            },
        ],
    )
    s24 = _charcoal_scene(
        "S24",
        500,
        220,
        "Nhóm chất không có ái lực sẽ đi ngang qua hạt than.",
        cues=[{"word": "không có ái lực", "action": "pass", "start_frame": 84}],
        beats=[
            {
                "at": "không có ái lực",
                "focus": "free_pool",
                "labels": ["non_binding", "charcoal"],
                "action": "pass",
            }
        ],
        resolved_shots=[
            {
                "id": "SH_S24_01",
                "kind": "story",
                "tier": "Lòng ruột",
                "component": "ScaleChain",
                "asset_paths": [],
                "question_ids": ["Q2"],
                "start_frame": 0,
                "end_frame": 106,
                "actions": [
                    {
                        "actor": "Phân tử",
                        "compartment": "Lòng ruột",
                        "change": "affinity",
                        "outcome": "Không gắn kết với than",
                        "start_frame": 0,
                        "end_frame": 106,
                    }
                ],
                "text_windows": [
                    {"kind": "label", "text": "Than hoạt tính", "start_frame": 0, "end_frame": 106}
                ],
            },
            {
                "id": "SH_S24_02",
                "kind": "story",
                "tier": "Lòng ruột",
                "component": "ScaleChain",
                "asset_paths": [],
                "question_ids": ["Q2"],
                "start_frame": 106,
                "end_frame": 220,
                "actions": [
                    {
                        "actor": "Chất không bám",
                        "compartment": "Lòng ruột",
                        "change": "pass",
                        "outcome": "Trôi ngang qua hạt than",
                        "start_frame": 106,
                        "end_frame": 220,
                    }
                ],
                "text_windows": [
                    {"kind": "label", "text": "Chất không bám", "start_frame": 106, "end_frame": 220}
                ],
            },
        ],
    )
    return RenderInput(
        title="Synthetic FX.18b Charcoal",
        quality_profile="r5_v1",
        r5_contract=_r5_contract_fixture(),
        format_profile="youtube_long",
        width=1920,
        height=1080,
        audio_file="audio/narration.wav",
        scenes=(s21, s22, s23, s24),
    )


def test_sample_action_cue_rows_offsets_clamping_dedup_and_caps():
    # 1. Exact -3 / 0 / +0.3s (+9 frames at 30fps), scene clamping, and deduplication.
    s1 = Scene(
        id="S01",
        start_frame=0,
        duration_frames=90,
        narration="Lỗ xốp và chất bám xuất hiện rồi hấp thu cuối cảnh.",
        visual="anatomy_animation",
        anatomy={
            "subject": "activated_charcoal_adsorption",
            "state": "normal",
            "severity": 0,
            "motion": "Synthetic cues",
            "cues": [
                {"word": "Lỗ xốp", "action": "pores", "start_frame": 1},
                {"word": "chất bám", "action": "bind", "start_frame": 30},
                {"word": "hấp thu", "action": "absorb", "start_frame": 87},
            ],
        },
        beats=[
            # Same local frame 30 as cue 'bind' -> must deduplicate to 1 row with label priority.
            {
                "at": 1.0,
                "focus": "pores",
                "labels": ["pores", "adsorption"],
                "action": "bind",
                "start_frame": 30,
            },
        ],
    )
    s2 = Scene(
        id="S02",
        start_frame=90,
        duration_frames=90,
        narration="Chất không bám đi ngang qua than ở đầu cảnh hai.",
        visual="anatomy_animation",
        anatomy={
            "subject": "activated_charcoal_adsorption",
            "state": "normal",
            "severity": 0,
            "motion": "Synthetic cues",
            "cues": [{"word": "không bám", "action": "pass", "start_frame": 0}],
        },
    )
    data = RenderInput(
        title="Offsets & Clamping",
        audio_file="audio/test.wav",
        scenes=(s1, s2),
    )
    rows = frames.sample_action_cue_rows(data)
    assert [(r.scene_id, r.cue, r.frames) for r in rows] == [
        ("S01", "pores", (0, 1, 10)),       # before clamped to S01 start (0)
        ("S01", "bind", (27, 30, 39)),      # deduped cue+beat, exact -3 / 0 / +9
        ("S01", "absorb", (84, 87, 89)),    # after clamped to S01 end (89)
        ("S02", "pass", (90, 90, 99)),      # before clamped to S02 start (90), never bleeds into S01
    ]
    assert rows[1].priority == 0

    # 2. Per-scene cap (max 8) prioritizes labeled milestones over unlabeled cues.
    ten_cues = [
        {"word": "Lỗ xốp", "action": "pores", "start_frame": 5 + i * 10}
        for i in range(6)
    ] + [
        {"word": "chất bám", "action": "bind", "start_frame": 65 + i * 10}
        for i in range(4)
    ]
    labeled_beats = [
        {
            "at": (65 + i * 10) / 30,
            "focus": "pores",
            "labels": ["adsorption"],
            "action": "bind",
            "start_frame": 65 + i * 10,
        }
        for i in range(4)
    ]
    dense_scene = Scene(
        id="S10",
        start_frame=0,
        duration_frames=120,
        narration="Lỗ xốp và chất bám trên hạt than hoạt tính.",
        visual="anatomy_animation",
        anatomy={
            "subject": "activated_charcoal_adsorption",
            "state": "normal",
            "severity": 0,
            "motion": "Dense cues",
            "cues": ten_cues,
        },
        beats=labeled_beats,
    )
    dense_data = RenderInput(
        title="Per-scene cap",
        audio_file="audio/test.wav",
        scenes=(dense_scene,),
    )
    capped_scene_rows = frames.sample_action_cue_rows(dense_data)
    assert len(capped_scene_rows) == frames.ACTION_CUE_MAX_PER_SCENE == 8
    kept_frames = {r.at_frame for r in capped_scene_rows}
    # All 4 labeled milestones (65, 75, 85, 95) survive the 8-per-scene cap.
    assert {65, 75, 85, 95}.issubset(kept_frames)
    assert [r.at_frame for r in capped_scene_rows] == sorted(kept_frames)

    # 3. Global cap (max 240 frames = 80 rows) prioritizes labeled milestones across scenes.
    many_scenes = []
    for idx in range(20):
        start = idx * 90
        has_labels = idx >= 12  # 8 later scenes * 5 cues = 40 priority-0 milestones
        cues = [
            {"word": "Lỗ xốp", "action": "pores", "start_frame": 10 + j * 15}
            for j in range(5)
        ]
        beats = (
            [
                {
                    "at": (10 + j * 15) / 30,
                    "focus": "pores",
                    "labels": ["pores"],
                    "action": "pores",
                    "start_frame": 10 + j * 15,
                }
                for j in range(5)
            ]
            if has_labels
            else []
        )
        many_scenes.append(
            Scene(
                id=f"S{idx + 1:02d}",
                start_frame=start,
                duration_frames=90,
                narration="Lỗ xốp trên bề mặt hạt than.",
                visual="anatomy_animation",
                anatomy={
                    "subject": "activated_charcoal_adsorption",
                    "state": "normal",
                    "severity": 0,
                    "motion": "Many cues",
                    "cues": cues,
                },
                beats=beats,
            )
        )
    big_data = RenderInput(
        title="Global cap 240",
        audio_file="audio/test.wav",
        scenes=tuple(many_scenes),
    )
    capped_global = frames.sample_action_cue_rows(big_data)
    assert len(capped_global) * 3 <= frames.ACTION_CUE_MAX_TOTAL_FRAMES == 240
    assert len(capped_global) == 80
    # All 40 labeled milestones from S13..S20 must be retained despite occurring later.
    labeled_kept = [r for r in capped_global if r.priority == 0]
    assert len(labeled_kept) == 40
    assert [r.at_frame for r in capped_global] == sorted(r.at_frame for r in capped_global)


def test_action_cue_regression_fx18b_activated_charcoal_s21_to_s24(tmp_path):
    project, renders, _ = setup_project(tmp_path, video=True)
    data = _fx18b_charcoal_render_input()
    (renders / "render-input.json").write_text(data.model_dump_json(), encoding="utf-8")

    calls: list[list[str]] = []

    def colored_runner(argv):
        calls.append(argv)
        if argv[0] == "ffmpeg":
            selection = Path(argv[argv.index("-filter_script:v") + 1]).read_text(encoding="ascii")
            for index, _ in enumerate(re.findall(r"eq\(n\\,\d+\)", selection)):
                img = Image.new("RGB", (640, 360), (20, 50, 90))
                for y in range(340, 360):
                    for x in range(640):
                        img.putpixel((x, y), (240, 30, 180))
                img.save(argv[-1] % index)
        return 0

    output = frames.review_frames(project, runner=colored_runner)

    # No extra draft render when video.mp4 already exists.
    assert not any(c[0] == "pnpm" for c in calls)

    # action-cues/index.json has the same hash contract as mechanism/index.json.
    mech_index = json.loads((output / "mechanism/index.json").read_text(encoding="utf-8"))
    cue_index = json.loads((output / "action-cues/index.json").read_text(encoding="utf-8"))
    assert cue_index["render_input_sha256"] == mech_index["render_input_sha256"]
    assert cue_index["video_sha256"] == mech_index["video_sha256"]

    cue_entries = cue_index["frames"]
    assert cue_entries
    assert all({"scene", "scene_id", "cue", "phase", "frame", "sheet"} <= set(e) for e in cue_entries)

    # Every FX.18b cue (pores, bind, absorb, affinity, pass) across S21-S24 has a 3-cell row.
    by_row: dict[tuple[str, str, int], list[dict]] = {}
    for entry in cue_entries:
        by_row.setdefault((entry["scene"], entry["cue"], entry["cue_frame"]), []).append(entry)
    assert all(len(cells) == 3 for cells in by_row.values())
    assert all([c["phase"] for c in cells] == ["before", "at", "after"] for cells in by_row.values())

    cues_by_scene: dict[str, set[str]] = {}
    for scene_id, cue_name, _ in by_row:
        cues_by_scene.setdefault(scene_id, set()).add(cue_name)
    assert {"pores", "bind"} <= cues_by_scene["S21"]
    assert {"absorb", "bind"} <= cues_by_scene["S22"]
    assert {"bind", "affinity"} <= cues_by_scene["S23"]
    assert {"affinity", "pass"} <= cues_by_scene["S24"]
    # S21 local frame 80 (anatomy.cue bind + ScaleChain bind + label) deduplicates to 1 row.
    assert len([k for k in by_row if k[0] == "S21" and k[2] == 80]) == 1

    # Verify generated action-cue sheets keep 3 columns and unobstructed bottom frame strip.
    sheets = frames.action_cue_sheets(renders.parent)
    assert sheets
    frame_h = round(360 * 1080 / 1920)
    cell_h = frame_h + frames.LABEL_STRIP_HEIGHT
    with Image.open(sheets[0]) as sheet:
        assert sheet.width == 360 * frames.ACTION_CUE_COLS
        assert sheet.height % cell_h == 0
        # Bottom video row stays magenta; label strip sits strictly below frame_h.
        r, g, b = sheet.getpixel((180, frame_h - 1))
        assert r > 200 and g < 60 and b > 140
        strip_pixels = [
            sheet.getpixel((x, y))
            for y in range(frame_h, cell_h)
            for x in range(360)
        ]
        assert (0, 0, 0) in strip_pixels
        assert any(pr > 200 and pg > 200 and pb > 200 for (pr, pg, pb) in strip_pixels)

    # Existing root/mechanism/hook-transitions indexes keep their schema untouched.
    main_index = json.loads((output / "index.json").read_text(encoding="utf-8"))
    assert "action_cues_index" not in main_index
    assert main_index["hook_transitions_index"] == "hook-transitions/index.json"
    assert len(main_index["keyframes_720p"]) == 6


def test_action_cue_sheets_ignores_stale_hashes_missing_video_and_failed_runs(tmp_path):
    project, renders, _ = setup_project(tmp_path, video=True)
    revision = renders.parent
    data = _fx18b_charcoal_render_input()
    (renders / "render-input.json").write_text(data.model_dump_json(), encoding="utf-8")

    output = frames.review_frames(project, runner=fake_runner([]))
    initial = frames.action_cue_sheets(revision)
    assert initial and all(p.parent == output / "action-cues" for p in initial)

    # 1. Stale video hash -> ignored cleanly.
    video_path = renders / "video.mp4"
    original_video = video_path.read_bytes()
    video_path.write_bytes(b"different-video-bytes")
    assert frames.action_cue_sheets(revision) == []
    video_path.write_bytes(original_video)
    assert frames.action_cue_sheets(revision) == initial

    # 2. Stale render-input hash -> ignored cleanly.
    input_path = renders / "render-input.json"
    original_input = input_path.read_text(encoding="utf-8")
    input_path.write_text(original_input + " ", encoding="utf-8")
    assert frames.action_cue_sheets(revision) == []
    input_path.write_text(original_input, encoding="utf-8")
    assert frames.action_cue_sheets(revision) == initial

    # 3. Missing video (and no draft.mp4) -> ignored cleanly, never raises.
    video_path.unlink()
    assert frames.action_cue_sheets(revision) == []
    video_path.write_bytes(original_video)
    assert frames.action_cue_sheets(revision) == initial

    # 4. Path traversal or corrupt index.json -> ignored cleanly.
    cue_index_path = output / "action-cues/index.json"
    raw = json.loads(cue_index_path.read_text(encoding="utf-8"))
    raw["frames"] = [{**raw["frames"][0], "sheet": "../escape.png"}]
    cue_index_path.write_text(json.dumps(raw), encoding="utf-8")
    assert frames.action_cue_sheets(revision) == []
    cue_index_path.write_text("{broken json", encoding="utf-8")
    assert frames.action_cue_sheets(revision) == []

    # 5. Failed review_frames run invalidates old action-cues/index.json at the start.
    frames.review_frames(project, runner=fake_runner([]))
    assert cue_index_path.is_file()
    with pytest.raises(RuntimeError, match="FFmpeg"):
        frames.review_frames(project, runner=lambda argv: 1)
    assert not cue_index_path.exists()
    assert frames.action_cue_sheets(revision) == []


def test_product_review_prompt_includes_action_cues_guidance():
    repo_root = Path(__file__).resolve().parents[2]
    prompt = (repo_root / "src/healthvideo/prompts/product_review.md").read_text(encoding="utf-8")
    assert "action-cues/" in prompt
    assert "hình đích" in prompt
    assert "đường chỉ" in prompt
    assert "chớp tắt" in prompt
    assert "số khung" in prompt
    assert "không tự kết luận đúng giải phẫu" in prompt


def test_action_cue_font_uses_be_vietnam_pro_with_vietnamese_glyphs():
    from PIL import ImageFont

    assert frames.ACTION_CUE_FONT_PATH.is_file()
    font, supports_vi = frames._load_action_cue_font(13)
    assert supports_vi is True
    assert isinstance(font, ImageFont.FreeTypeFont)
    family, style = font.getname()
    assert family == "Be Vietnam Pro"
    assert style == "SemiBold"

    sample_label = frames._format_action_cue_label(
        "S17",
        "Tĩnh mạch cửa",
        "trước",
        2287,
        30,
        font,
        360 - 16,
        supports_vietnamese=supports_vi,
    )
    assert sample_label == "S17 · Tĩnh mạch cửa (trước) · khung 2287 · 01:16.2"

    # Also verify "đúng" and "Đ" alongside every non-space character in the sample label.
    missing_mask = font.getmask("\uffff")
    missing_sig = (missing_mask.size, bytes(missing_mask))
    for ch in set(sample_label + "đúngĐường…"):
        if ch.isspace():
            continue
        mask = font.getmask(ch)
        assert mask.getbbox() is not None, f"missing glyph bbox for {ch!r}"
        assert (mask.size, bytes(mask)) != missing_sig, f"tofu glyph for {ch!r}"


def test_action_cue_font_missing_or_corrupt_falls_back_to_ascii_labels(tmp_path, monkeypatch):
    missing_path = tmp_path / "missing.woff2"
    corrupt_path = tmp_path / "corrupt.woff2"
    corrupt_path.write_bytes(b"not-a-valid-woff2-font")

    for bad_path in (missing_path, corrupt_path):
        font, supports_vi = frames._load_action_cue_font(13, font_path=bad_path)
        assert supports_vi is False
        short_label = frames._format_action_cue_label(
            "S17",
            "Tĩnh mạch cửa / Đường thở",
            "trước",
            2287,
            30,
            font,
            360 - 16,
            supports_vietnamese=supports_vi,
        )
        assert "Tinh mach cua" in short_label
        assert "(truoc)" in short_label
        assert "khung 2287" in short_label
        assert all(ch.isascii() or ch == "·" for ch in short_label), short_label

        # Even a very long Vietnamese cue that triggers truncation stays ASCII + '·' only.
        long_label = frames._format_action_cue_label(
            "S17",
            "Tĩnh mạch cửa và động mạch gan chung đi vào tiểu thùy gan",
            "đúng",
            2287,
            30,
            font,
            360 - 16,
            supports_vietnamese=supports_vi,
        )
        assert "(dung)" in long_label
        assert "..." in long_label
        assert "khung 2287" in long_label
        assert all(ch.isascii() or ch == "·" for ch in long_label), long_label

    # End-to-end through tile_action_cue_sheets when ACTION_CUE_FONT_PATH is missing.
    monkeypatch.setattr(frames, "ACTION_CUE_FONT_PATH", missing_path)
    captured_labels: list[str] = []
    orig_tile = frames._tile_sheet_cells

    def spy_tile(cells, *args, **kwargs):
        captured_labels.extend(cell.label for cell in cells)
        return orig_tile(cells, *args, **kwargs)

    monkeypatch.setattr(frames, "_tile_sheet_cells", spy_tile)
    frame_img = tmp_path / "f.png"
    Image.new("RGB", (64, 36), "navy").save(frame_img)
    data = RenderInput(
        title="Fallback Sheet",
        format_profile="youtube_long",
        width=1920,
        height=1080,
        audio_file="audio/test.wav",
        scenes=(scene(1, 0, 90),),
    )
    rows = [frames.ActionCueRow("S17", "Tĩnh mạch cửa / Đường thở", 0, 0, 9)]
    frames.tile_action_cue_sheets(rows, {0: frame_img, 9: frame_img}, tmp_path / "out", data)
    assert len(captured_labels) == 3
    assert any("(truoc)" in lbl for lbl in captured_labels)
    assert any("(dung)" in lbl for lbl in captured_labels)
    assert any("(sau)" in lbl for lbl in captured_labels)
    for lbl in captured_labels:
        assert all(ch.isascii() or ch == "·" for ch in lbl), lbl
