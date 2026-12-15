import json
import shutil
import wave
from datetime import UTC, datetime
from pathlib import Path

import pytest

from healthvideo.agents import AgentResult
from healthvideo.domain.gate_review import GateKind
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.domain.queue import SERIES_DISTRIBUTION, QueueEntry
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.storage.queue import add_to_queue, load_queue
from healthvideo.tts.base import TTSResult, word_timestamps
from healthvideo.tts.silent import SilentTTS
from healthvideo.workflows.create_project_v2 import DISTRIBUTION_ARTIFACT
from healthvideo.workflows.gate_review import approve_gate, verify_approval_hashes
from healthvideo.workflows.produce import produce_project
from healthvideo.workflows.product_review import verify_series_render
from tests.helpers import create_long_form_project_fixture
from tests.test_cli import authenticated_pin  # noqa: F401

REVIEWED_AT = datetime(2026, 9, 29, 9, 0, tzinfo=UTC)
SERIES_MEASURED_MS = (35_200, 33_000, 33_000, 33_000, 33_000, 11_000, 11_000)


class _SeriesTTS(SilentTTS):
    def __init__(self, durations=SERIES_MEASURED_MS):
        self.durations = iter(durations)

    def synthesize(self, request, output):
        duration_ms = next(self.durations)
        with wave.open(str(output), "wb") as wav:
            wav.setparams((1, 2, 24_000, 0, "NONE", "not compressed"))
            wav.writeframes(b"\0" * (duration_ms * 24 * 2))
        return TTSResult(
            provider=self.provider_name,
            audio_file=output,
            duration_ms=duration_ms,
            word_timestamps=word_timestamps(request.text.split(), duration_ms),
        )


def _series_render(argv):
    out = Path(argv[argv.index("--output") + 1] if "--output" in argv else argv[-1])
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(f"Video thử {out.name}".encode())
    return 0


def produce_series_fixture(tmp_path, monkeypatch):
    from healthvideo.render import timing

    project = create_long_form_project_fixture(tmp_path)
    write_yaml_atomic(project / DISTRIBUTION_ARTIFACT, {"distribution": SERIES_DISTRIBUTION})
    board_path = project / "revisions/001/storyboard/storyboard.yaml"
    write_yaml_atomic(board_path, {**read_yaml(board_path), "sfx_defaults": False})
    monkeypatch.setattr(timing, "estimate_line_ms", lambda script, _: {
        line.id: duration * 10 // 11
        for line, duration in zip(script.lines, SERIES_MEASURED_MS, strict=True)
    })
    approval = approve_gate(project, GateKind.MEDICAL, reviewer="BS thử", now=REVIEWED_AT)

    produce_project(project, _SeriesTTS(), _series_render, music=False)
    return project, approval


@pytest.mark.usefixtures("authenticated_pin")
@pytest.mark.parametrize("r5", [False, True], ids=["two-parts-after-tts", "r5"])
def test_series_queue_through_both_gates_and_package(tmp_path, monkeypatch, r5):
    from typer.testing import CliRunner

    from healthvideo.cli import app
    from healthvideo.qa.pipeline import lint_project_qa
    from healthvideo.render import timing
    from healthvideo.workflows import runner, storyboard_parts
    from healthvideo.workflows.dashboard_operations import project_series
    from healthvideo.workflows.draft import submit_medical_review
    from healthvideo.workflows.factory_deps import create_project, read_state
    from healthvideo.workflows.package import package_project
    from healthvideo.workflows.review_html import (
        render_medical_packet,
        render_video_packet,
    )
    from healthvideo.workflows.shorts_plan import (
        SERIES_PLAN_ARTIFACT,
        load_estimated_series_plan,
    )
    from tests.e2e.test_r5_quality_offline import _synthetic_r5_project
    from tests.helpers import (
        _advance_v2_state,
        reviewed_r5_lexicon_fixture,
        submit_video_fixture,
        write_critic_review_fixture,
    )
    from tests.workflows.test_produce import _r5_alignment

    topic = QueueEntry(slug="series-offline", title="Fixture bộ phần", question="Câu hỏi thử?",
                       added=REVIEWED_AT.date(), distribution=SERIES_DISTRIBUTION,
                       doctor_note="Bàn giao shorts_producer là hướng dẫn cũ.")
    # 2026-12-15 FX.10: the synthetic video's first chapter is 9 s; this test is about the queue and both
    # gates, not YouTube's 10 s chapter minimum (covered in test_fx10_yt_checks.py).
    from healthvideo.domain import posts as posts_domain

    monkeypatch.setattr(posts_domain, "YOUTUBE_MIN_CHAPTER_SECONDS", 0)
    add_to_queue(tmp_path, topic)
    (entry,) = load_queue(tmp_path)
    if r5:
        project = _synthetic_r5_project(tmp_path, slug=entry.slug)
    else:
        project = create_project(tmp_path, entry)
        source = create_long_form_project_fixture(tmp_path / "fixture") / "revisions/001"
        for name in ("assets", "evidence", "explainer", "posts", "script", "storyboard"):
            shutil.copytree(source / name, project / "revisions/001" / name, dirs_exist_ok=True)
    revision = project / "revisions/001"
    (revision / "script/clip-plan.yaml").unlink()
    script_path = revision / "script/script.yaml"
    script_data = read_yaml(script_path)
    script_data["lines"] = [line for line in script_data["lines"] if not line.get("clip_id")]
    write_yaml_atomic(script_path, script_data)
    if r5:
        reviewed_r5_lexicon_fixture(project, monkeypatch)
        _r5_alignment(monkeypatch)
        catalog = revision / "assets/r5/catalog.yaml"
        catalog_data = read_yaml(catalog)
        for record in catalog_data["assets"]:
            record["retrieved_at"] = REVIEWED_AT.date().isoformat()
        write_yaml_atomic(catalog, catalog_data)
    _advance_v2_state(project, WorkflowState.DRAFT_READY)
    board_path = revision / "storyboard/storyboard.yaml"
    board = read_yaml(board_path)
    board_path.unlink()
    scenes = [scene for scene in board.pop("scenes") if not scene.get("clip_only")]
    board["sfx_defaults"] = False
    post_path = revision / "posts/posts.yaml"
    write_yaml_atomic(post_path, {**read_yaml(post_path), "clip_captions": {}})
    estimated_ms = ({
        line["id"]: round(len(line["text"]) / 16.39 * 1000)
        for line in script_data["lines"]
    } if r5 else {
        line["id"]: duration * 10 // 11
        for line, duration in zip(
            script_data["lines"], (35_200, 33_000, 33_000, 33_000, 30_800, 13_200, 11_000), strict=True,
        )
    })
    monkeypatch.setattr(timing, "estimate_line_ms", lambda *_: estimated_ms)
    monkeypatch.setattr("healthvideo.workflows.voice_preview.draft_line_ms", lambda *_: estimated_ms)

    calls = []

    def invoke(slots, prompt, *, log_dir, step, **kwargs):
        calls.append(step)
        assert step == "storyboard_design"
        assert "Dạng dự án do xưởng cấp là `youtube_tiktok_series`" in prompt
        write_yaml_atomic(revision / storyboard_parts.METADATA, board)
        hashes = storyboard_parts.script_hashes(revision)
        for scene_id, scene in zip(hashes, scenes, strict=True):
            write_yaml_atomic(revision / f"storyboard/parts/{scene_id}.yaml",
                              {**scene, "id": scene_id, "script_sha256": hashes[scene_id], "status": "ok"})
        return AgentResult(slots[0].cli, True, False, log_dir / "storyboard.log")

    deps = runner.RunDeps(
        create_project=create_project, read_state=read_state, reject_note=lambda _: None,
        python_steps={"submit_medical": submit_medical_review}, changed_code_paths=lambda _: [],
        invoke=invoke,
    )
    kwargs = {"brief_context": "", "log_dir": tmp_path / "topics/logs" / entry.slug}
    for step in ("storyboard_design", "shorts_plan"):
        result = runner._run_agent_invocation(tmp_path, deps, entry, project, runner.RunReport(), step=step, **kwargs)
        assert result[0] == "ok", result
    assert calls == ["storyboard_design"]
    assert not (revision / "script/clip-plan.yaml").exists()
    assert not (revision / "posts/shorts-plan.yaml").exists()
    assert len(load_estimated_series_plan(revision).clips) == 1
    estimated_view = project_series(tmp_path, entry.slug)
    assert estimated_view["stage"] == "estimated"
    estimated_part = estimated_view["parts"][0]
    assert 20 <= estimated_part["duration_seconds"] <= 180
    assert not any(issue.code == "safe_zone_unchecked" for issue in lint_project_qa(project))

    write_critic_review_fixture(project)
    assert deps.python_steps["submit_medical"](project).state == WorkflowState.AWAITING_MEDICAL_REVIEW
    assert "Dạng: YouTube + TikTok trọn bộ, dự kiến 1 phần" in render_medical_packet(revision)

    cli = CliRunner()

    def approve(gate):
        result = cli.invoke(app, ["review", "approve", str(project), "--gate", gate, "--reviewer", "BS fixture"])
        assert result.exit_code == 0, (result.output, result.exception)

    approve("medical")
    approval_bytes = (revision / "reviews/medical-approval.yaml").read_bytes()
    estimated_bytes = (revision / SERIES_PLAN_ARTIFACT).read_bytes()
    measured = tuple(round(estimated_ms[line["id"]] * 1.1) for line in script_data["lines"])
    produce_project(project, _SeriesTTS(measured), _series_render, music=False)
    scene_timing = read_yaml(revision / "renders/scene-timing.json")["scenes"]
    assert tuple(scene["audio_ms"] for scene in scene_timing) == measured
    assert (revision / "reviews/medical-approval.yaml").read_bytes() == approval_bytes
    assert (revision / SERIES_PLAN_ARTIFACT).read_bytes() == estimated_bytes
    rendered_view = project_series(tmp_path, entry.slug)
    assert rendered_view["stage"] == "rendered"
    if r5:
        assert rendered_view["parts"][0]["duration_seconds"] > estimated_part["duration_seconds"]

    submit_video_fixture(project)
    assert "CL01.mp4" in render_video_packet(revision)
    approve("video")
    parts = read_yaml(package_project(project) / "series.yaml")["parts"]
    expected_count = 1 if r5 else 2
    assert [(part["clip_id"], part["series_index"], part["series_total"]) for part in parts] == [
        (f"CL{index:02}", index, expected_count) for index in range(1, expected_count + 1)
    ]
    assert read_state(project) == WorkflowState.PACKAGED


def test_series_recuts_after_real_timing_without_reopening_medical_gate(tmp_path, monkeypatch):
    from healthvideo.workflows.shorts_plan import load_estimated_series_plan

    project, approval = produce_series_fixture(tmp_path, monkeypatch)
    revision = project / "revisions/001"
    estimated = load_estimated_series_plan(revision)
    manifest = json.loads((revision / "renders/render-manifest.json").read_text(encoding="utf-8"))
    assert len(estimated.clips) == 1
    assert len(manifest["series_plan"]["clips"]) == 2
    assert set(manifest["clips"]) == {"CL01", "CL02"}
    timings = json.loads((revision / "renders/scene-timing.json").read_text(encoding="utf-8"))
    assert tuple(item["audio_ms"] for item in timings["scenes"]) == SERIES_MEASURED_MS
    assert DISTRIBUTION_ARTIFACT in approval.artifact_hashes
    assert "script/clip-plan.yaml" not in approval.artifact_hashes
    assert verify_approval_hashes(revision, approval)["valid"]
    assert read_yaml(project / "project.yaml")["state"] == "production_in_progress"
    verify_series_render(revision)
    (revision / "renders/clips/CL02.mp4").write_bytes(b"tampered")
    with pytest.raises(ValueError, match="CL02"):
        verify_series_render(revision)


def test_r5_chapter_cache_reuses_unchanged_chapter_and_checks_bytes(tmp_path):
    from healthvideo.render.input import build_render_input
    from healthvideo.render.quality import resolve_r5_shots
    from healthvideo.workflows.long_form import render_r5_long_form
    from tests.render.test_quality import board, shot

    original = board([shot(0, 9000)], frames=9000)
    first = original.scenes[0].model_copy(update={"chapter_id": "CH01"})
    second = first.model_copy(update={"id": "S2", "start_frame": 9000, "chapter_id": "CH02",
        "shots": (first.shots[0].model_copy(update={"id": "SH2"}),)})
    original = original.model_copy(update={"scenes": (first, second), "format_profile": "youtube_long"})
    resolved = resolve_r5_shots(original)
    calls = []

    def runner(argv):
        calls.append(argv)
        output = Path(argv[argv.index("--output") + 1] if "--output" in argv else argv[-1])
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b"fixture video")
        return 0

    def run(value, identity=None):
        return render_r5_long_form(render_input_path=tmp_path / "input.json", render_input=value,
            public_dir=tmp_path, audio=tmp_path / "audio.wav", output=tmp_path / "out.mp4",
            cache_dir=tmp_path / "cache", asset_hashes={}, renderer_identity={"source": "fixture"},
            audio_identity=identity or {"voice_id": "fixture", "speed": "1.18", "lexicon": "fixture"}, runner=runner)

    value = build_render_input(resolved, "audio/a.wav")
    initial = run(value)
    changed = value.model_copy(update={"scenes": (value.scenes[0].model_copy(update={"narration": "changed fixture"}), value.scenes[1])})
    subsequent = run(changed)
    assert initial[0] != subsequent[0]
    assert initial[1] == subsequent[1]
    assert sum(any(arg.startswith("--frames") for arg in call) for call in calls) == 3
    # A present but corrupted cached MP4 is never accepted as a cache hit.
    (tmp_path / "cache" / subsequent[1]).write_bytes(b"corrupted")
    run(changed)
    assert sum(any(arg.startswith("--frames") for arg in call) for call in calls) == 4
    sped = run(changed, {"voice_id": "fixture", "speed": "1.2", "lexicon": "fixture"})
    assert all(a != b for a, b in zip(sped, subsequent))


def _long_form_project(tmp_path: Path) -> Path:
    project_dir = create_long_form_project_fixture(tmp_path)
    approve_gate(project_dir, GateKind.MEDICAL, reviewer="BS Nguyễn Văn An", now=REVIEWED_AT)
    return project_dir


def test_youtube_long_renders_by_chapter(tmp_path: Path) -> None:
    project_dir = _long_form_project(tmp_path)
    calls: list[list[str]] = []

    def runner(argv: list[str]) -> int:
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

    output = produce_project(project_dir, SilentTTS(), runner)
    renders = project_dir / "revisions" / "001" / "renders"
    manifest = json.loads((renders / "render-manifest.json").read_text(encoding="utf-8"))
    render_input = json.loads((renders / "render-input.json").read_text(encoding="utf-8"))

    assert output == renders / "video.mp4" and output.is_file()
    assert (render_input["width"], render_input["height"]) == (1920, 1080)
    assert manifest["chapter_parts"][0].startswith("CH01-")
    end = render_input["scenes"][0]["duration_frames"] - 1
    assert any(f"--frames=0-{end}" in call and "--muted" in call for call in calls)
    assert calls[-1][0] == "ffmpeg"
    assert read_yaml(project_dir / "project.yaml")["state"] == "production_in_progress"
    from tests.helpers import submit_video_fixture

    submit_video_fixture(project_dir)
    assert read_yaml(project_dir / "project.yaml")["state"] == "awaiting_video_review"
    # project-level so a new revision reuses unchanged chapters (spec 4.1)
    assert list((project_dir / "renders-cache").glob("CH01-*.mp4"))
    assert not (project_dir / "revisions" / "001" / "renders-cache").exists()


def test_cli_runner_routes_ffmpeg_concat_past_pnpm(tmp_path: Path, monkeypatch) -> None:
    from typer.testing import CliRunner

    from healthvideo import cli

    project_dir = _long_form_project(tmp_path)
    executables: list[str] = []

    def fake_run(argv, **kwargs):
        executables.append(Path(argv[0]).stem.lower())
        out = Path(argv[argv.index("--output") + 1]) if "--output" in argv else Path(argv[-1])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"mp4")
        return type("Done", (), {"returncode": 0})()

    monkeypatch.setattr(cli, "resolve_pnpm_argv",
                        lambda args: ["pnpm", *args])
    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    result = CliRunner().invoke(cli.app, ["produce", str(project_dir), "--tts", "silent"])

    assert result.exit_code == 0, result.output
    assert executables[-1] == "ffmpeg"
    assert "ffmpeg" not in executables[:-1]
