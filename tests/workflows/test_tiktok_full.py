"""Tests for FX.21 `tiktok_full` distribution mode, `vertical_full` rendering, gates, packaging, and CLI."""

from __future__ import annotations

import json
import os
import shutil
import wave
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from healthvideo.cli import app
from healthvideo.domain.gate_review import GateApprovalRecord, GateKind
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.domain.queue import (
    DEFAULT_DISTRIBUTION,
    SERIES_DISTRIBUTION,
    TIKTOK_FULL_DISTRIBUTION,
    QueueEntry,
)
from healthvideo.process import process_token
from healthvideo.storage.files import read_yaml, write_text_atomic, write_yaml_atomic
from healthvideo.storage.queue import add_to_queue, load_queue
from healthvideo.tts.base import TTSResult, word_timestamps
from healthvideo.tts.silent import SilentTTS
from healthvideo.workflows import (
    channel_publishing,
    decision,
    product_review,
    runner,
    shorts_plan,
)
from healthvideo.workflows.create_project_v2 import (
    DISTRIBUTION_ARTIFACT,
    DISTRIBUTION_HISTORY_ARTIFACT,
    create_project_v2,
    project_distribution,
    set_project_distribution,
)
from healthvideo.workflows.draft import submit_medical_review, validate_estimated_layout
from healthvideo.workflows.gate_review import (
    approve_gate,
    hash_reviewed_artifacts,
    medical_reviewed_paths,
    verify_approval_hashes,
    video_reviewed_paths,
)
from healthvideo.workflows.package import package_project
from healthvideo.workflows.produce import produce_project
from healthvideo.workflows.product_review import (
    render_is_stale,
    require_passed_review,
    verify_series_render,
)
from healthvideo.workflows.review_html import render_medical_packet
from tests.helpers import (
    _advance_v2_state,
    create_long_form_project_fixture,
    reviewed_r5_lexicon_fixture,
    submit_video_fixture,
    write_critic_review_fixture,
)
from tests.test_cli import authenticated_pin  # noqa: F401

NOW = datetime(2026, 9, 29, 9, 0, tzinfo=UTC)
LONG_FORM_MEASURED_MS = (35_200, 33_000, 33_000, 33_000, 30_800, 13_200, 11_000)


class _CountingTTS(SilentTTS):
    """Deterministic WAV TTS that counts synthesize() calls to verify per-line cache reuse."""

    def __init__(
        self,
        durations_ms: tuple[int, ...] | int | None = None,
        *,
        provider_name: str = "silent",
    ) -> None:
        self.provider_name = provider_name
        self.durations_ms = durations_ms
        self._index = 0
        self.calls: list[str] = []

    def synthesize(self, request, output):
        self.calls.append(request.text)
        if self.durations_ms is None:
            return super().synthesize(request, output)
        if isinstance(self.durations_ms, int):
            duration_ms = self.durations_ms
        else:
            duration_ms = self.durations_ms[self._index % len(self.durations_ms)]
            self._index += 1
        with wave.open(str(output), "wb") as wav:
            wav.setparams((1, 2, 24_000, 0, "NONE", "not compressed"))
            wav.writeframes(b"\x01\x00" * (duration_ms * 24))
        return TTSResult(
            provider=self.provider_name,
            audio_file=output,
            duration_ms=duration_ms,
            word_timestamps=word_timestamps(request.text.split(), duration_ms),
        )


def _set_project_state(
    project: Path, state: WorkflowState, *, resume_state: WorkflowState | None = None,
) -> None:
    manifest_path = project / "project.yaml"
    manifest = read_yaml(manifest_path)
    manifest["state"] = state.value
    if resume_state is not None:
        manifest["side_state"] = {
            "type": state.value,
            "reason_code": "test_side_state",
            "resume_state": resume_state.value,
            "entered_at": NOW.isoformat(),
        }
    else:
        manifest.pop("side_state", None)
    write_yaml_atomic(manifest_path, manifest)


def _fake_render(argv: list[str]) -> int:
    out = Path(argv[argv.index("--output") + 1] if "--output" in argv else argv[-1])
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(f"mp4:{out.name}".encode())
    return 0


def _install_project_under_root(root: Path, slug: str = "pb-n01-test") -> Path:
    """Create a long-form fixture directly at ``root / 'projects' / slug``."""
    fixture = create_long_form_project_fixture(root / "_src")
    projects_dir = root / "projects"
    projects_dir.mkdir(parents=True, exist_ok=True)
    project = projects_dir / slug
    shutil.move(str(fixture), str(project))
    manifest_path = project / "project.yaml"
    manifest = read_yaml(manifest_path)
    manifest["slug"] = slug
    write_yaml_atomic(manifest_path, manifest)
    board_path = project / "revisions/001/storyboard/storyboard.yaml"
    write_yaml_atomic(board_path, {**read_yaml(board_path), "sfx_defaults": False})
    return project


def test_create_project_v2_and_queue_support_tiktok_full(tmp_path: Path) -> None:
    entry = QueueEntry(
        slug="tiktok-full-proj",
        title="Than hoạt tính",
        question="Khi nào than hoạt tính mới có ích?",
        added=NOW.date(),
        distribution=TIKTOK_FULL_DISTRIBUTION,
    )
    add_to_queue(tmp_path, entry)
    assert load_queue(tmp_path)[0].distribution == TIKTOK_FULL_DISTRIBUTION

    project = create_project_v2(tmp_path / "projects", entry.slug, entry.title, now=NOW)
    assert project_distribution(project) == TIKTOK_FULL_DISTRIBUTION
    assert read_yaml(project / DISTRIBUTION_ARTIFACT) == {"distribution": TIKTOK_FULL_DISTRIBUTION}


def test_medical_gate_hash_unchanged_after_switching_youtube_clips_to_tiktok_full(tmp_path: Path) -> None:
    project = _install_project_under_root(tmp_path)
    revision = project / "revisions/001"
    assert (revision / "script/clip-plan.yaml").is_file()

    before_paths = medical_reviewed_paths(revision)
    before_hashes = hash_reviewed_artifacts(before_paths, revision_root=revision)
    approval = approve_gate(project, GateKind.MEDICAL, reviewer="BS duyệt", now=NOW)
    approval_bytes = (revision / "reviews/medical-approval.yaml").read_bytes()

    result = set_project_distribution(tmp_path, project.name, TIKTOK_FULL_DISTRIBUTION, now=NOW)
    assert result["distribution"] == TIKTOK_FULL_DISTRIBUTION
    assert result["state"] == WorkflowState.MEDICALLY_APPROVED.value

    after_paths = medical_reviewed_paths(revision)
    after_hashes = hash_reviewed_artifacts(after_paths, revision_root=revision)

    assert DISTRIBUTION_ARTIFACT not in after_paths
    assert "script/clip-plan.yaml" in after_paths
    assert after_paths == before_paths
    assert after_hashes == before_hashes
    assert (revision / "reviews/medical-approval.yaml").read_bytes() == approval_bytes
    assert verify_approval_hashes(revision, approval)["valid"] is True


def test_tiktok_full_pre_gate_vertical_qa_without_clip_plan_or_shorts_plan(
    tmp_path: Path, monkeypatch,
) -> None:
    from healthvideo.domain.asset_manifest import AssetManifest
    from healthvideo.domain.script import Script
    from healthvideo.domain.storyboard import Storyboard
    from healthvideo.render import timing

    project = _install_project_under_root(tmp_path, slug="tiktok-precheck")
    write_yaml_atomic(project / DISTRIBUTION_ARTIFACT, {"distribution": TIKTOK_FULL_DISTRIBUTION})
    revision = project / "revisions/001"

    # Remove clip-plan.yaml, shorts-plan.yaml, and clip-only lines/scenes.
    (revision / "script/clip-plan.yaml").unlink()
    script_path = revision / "script/script.yaml"
    script_data = read_yaml(script_path)
    script_data["lines"] = [line for line in script_data["lines"] if not line.get("clip_id")]
    write_yaml_atomic(script_path, script_data)
    board_path = revision / "storyboard/storyboard.yaml"
    board_data = read_yaml(board_path)
    board_data["scenes"] = [scene for scene in board_data["scenes"] if not scene.get("clip_only")]
    write_yaml_atomic(board_path, board_data)
    _set_project_state(project, WorkflowState.DRAFT_READY)

    # No clip-plan.yaml or shorts-plan.yaml needed anywhere.
    assert shorts_plan.shorts_plan_ready(project) is True
    assert decision._shorts_plan_artifact(revision) is None
    assert decision._invalid_shorts(project, revision) is False
    assert runner._shorts_plan_validation_problem(project) is None
    with pytest.raises(ValueError, match="tiktok_full"):
        shorts_plan.save_shorts_plan(project, revision / "posts/shorts-plan.yaml")

    # Exceeding 600s (10 min TikTok cap) fails pre-gate vertical_full QA.
    monkeypatch.setattr(
        timing, "estimate_line_ms",
        lambda script, _: {line.id: 120_000 for line in script.lines},
    )
    script_obj = Script.model_validate(read_yaml(script_path))
    board_obj = Storyboard.model_validate(read_yaml(board_path))
    assets_obj = AssetManifest.model_validate(read_yaml(revision / "assets/asset-manifest.yaml"))
    with pytest.raises(ValueError, match="vertical_full total duration"):
        validate_estimated_layout(project, script_obj, board_obj, assets_obj)

    # Valid duration (~189s, within 60-600s and visual budget) passes submit_medical + approve_gate!
    monkeypatch.setattr(
        timing, "estimate_line_ms",
        lambda script, _: {
            line.id: duration
            for line, duration in zip(script.lines, LONG_FORM_MEASURED_MS, strict=True)
        },
    )
    write_critic_review_fixture(project, product=False)
    submitted = submit_medical_review(project)
    assert submitted.state is WorkflowState.AWAITING_MEDICAL_REVIEW
    assert "TikTok dọc trọn bộ" in render_medical_packet(revision)
    assert not (revision / "script/clip-plan.yaml").exists()
    assert not (revision / "posts/shorts-plan.yaml").exists()

    approval = approve_gate(project, GateKind.MEDICAL, reviewer="BS duyệt", now=NOW)
    assert "script/clip-plan.yaml" not in approval.artifact_hashes
    assert DISTRIBUTION_ARTIFACT not in approval.artifact_hashes
    assert verify_approval_hashes(revision, approval)["valid"] is True


@pytest.mark.parametrize("r5", [False, True], ids=["non-r5", "r5"])
def test_tiktok_full_produce_video_gate_package_and_channel_publish(
    tmp_path: Path, monkeypatch, r5: bool,
) -> None:
    from healthvideo.domain import posts as posts_domain
    from healthvideo.render import timing
    from tests.e2e.test_r5_quality_offline import _synthetic_r5_project
    from tests.workflows.test_produce import _r5_alignment

    monkeypatch.setattr(posts_domain, "YOUTUBE_MIN_CHAPTER_SECONDS", 0)
    if r5:
        project = _synthetic_r5_project(tmp_path, slug="tiktok-r5-proj")
        revision = project / "revisions/001"
        reviewed_r5_lexicon_fixture(project, monkeypatch)
        _r5_alignment(monkeypatch)
        catalog = revision / "assets/r5/catalog.yaml"
        catalog_data = read_yaml(catalog)
        for record in catalog_data["assets"]:
            record["retrieved_at"] = NOW.date().isoformat()
        write_yaml_atomic(catalog, catalog_data)
    else:
        project = _install_project_under_root(tmp_path, slug="tiktok-std-proj")
        revision = project / "revisions/001"
        monkeypatch.setattr(
            timing, "estimate_line_ms",
            lambda script, _: {
                line.id: duration
                for line, duration in zip(script.lines, LONG_FORM_MEASURED_MS, strict=True)
            },
        )

    write_yaml_atomic(project / DISTRIBUTION_ARTIFACT, {"distribution": TIKTOK_FULL_DISTRIBUTION})
    (revision / "script/clip-plan.yaml").unlink(missing_ok=True)
    posts_path = revision / "posts/posts.yaml"
    write_yaml_atomic(posts_path, {**read_yaml(posts_path), "clip_captions": {}})
    board_path = revision / "storyboard/storyboard.yaml"
    board_data = read_yaml(board_path)
    board_data["sfx_defaults"] = False
    board_data["scenes"] = [s for s in board_data["scenes"] if not s.get("clip_only")]
    write_yaml_atomic(board_path, board_data)
    script_path = revision / "script/script.yaml"
    script_data = read_yaml(script_path)
    script_data["lines"] = [line for line in script_data["lines"] if not line.get("clip_id")]
    write_yaml_atomic(script_path, script_data)

    if r5:
        _advance_v2_state(project, WorkflowState.DRAFT_READY)
        write_critic_review_fixture(project, product=False)
        submit_medical_review(project)
    approve_gate(project, GateKind.MEDICAL, reviewer="BS duyệt", now=NOW)

    calls: list[list[str]] = []

    def tracking_render(argv: list[str]) -> int:
        calls.append(argv)
        return _fake_render(argv)

    tts = _CountingTTS(durations_ms=14_000 if r5 else LONG_FORM_MEASURED_MS)
    output = produce_project(project, tts, tracking_render, music=False)
    renders = revision / "renders"
    assert output == renders / "video.mp4" and output.is_file()

    manifest = json.loads((renders / "render-manifest.json").read_text(encoding="utf-8"))
    render_input = json.loads((renders / "render-input.json").read_text(encoding="utf-8"))
    assert manifest["format_profile"] == "vertical_full"
    assert "clips" not in manifest
    assert not (renders / "clips").exists()
    assert render_input["format_profile"] == "vertical_full"
    assert (render_input["width"], render_input["height"]) == (1080, 1920)
    assert render_input["youtube_cta"] is None
    assert read_yaml(board_path)["format_profile"] == "youtube_long"

    # video_reviewed_paths and product_review check the vertical_full file with no clips.
    v_paths = video_reviewed_paths(revision)
    assert "renders/video.mp4" in v_paths
    assert "renders/render-manifest.json" in v_paths
    assert "renders/render-input.json" in v_paths
    assert not any(k.startswith("renders/clips/") for k in v_paths)
    verify_series_render(revision)
    assert render_is_stale(project) is False

    # Re-running produce is a clean cache hit (zero new TTS or render calls).
    prev_tts = len(tts.calls)
    prev_renders = len(calls)
    produce_project(project, tts, tracking_render, music=False)
    assert len(tts.calls) == prev_tts
    assert len(calls) == prev_renders

    # Video gate + packaging produce TikTok vertical video with no clips or SRT.
    submit_video_fixture(project)
    approve_gate(project, GateKind.VIDEO, reviewer="BS duyệt", now=NOW)
    publish_dir = package_project(project)
    assert (publish_dir / "video.mp4").is_file()
    assert not (publish_dir / "clips").exists()
    assert not (publish_dir / "subtitles.vi.srt").exists()
    pkg_manifest = json.loads((publish_dir / "manifest.json").read_text(encoding="utf-8"))
    assert pkg_manifest["distribution"] == TIKTOK_FULL_DISTRIBUTION
    assert pkg_manifest["format_profile"] == "vertical_full"
    assert pkg_manifest["target_platform"] == "tiktok"

    # channel_publishing accepts TikTok full video without clip_id and rejects youtube/clip_id.
    fake_connections = SimpleNamespace(connection_status=lambda _: {
        "youtube": {"account_id": "yt", "connected": True},
        "tiktok": {"account_id": "tt", "connected": True},
    })
    monkeypatch.setattr(channel_publishing, "_connections", lambda: fake_connections)
    payload, asset = channel_publishing._validated(tmp_path, project.name, "tiktok", None, 0)
    assert asset == (publish_dir / "video.mp4").resolve()
    assert payload["clip_id"] is None and payload["platform"] == "tiktok"
    with pytest.raises(ValueError, match="chỉ đăng lên TikTok"):
        channel_publishing._validated(tmp_path, project.name, "youtube", None, 0)
    with pytest.raises(ValueError, match="không có clip cắt"):
        channel_publishing._validated(tmp_path, project.name, "tiktok", "CL01", 0)


def test_switch_youtube_clips_to_tiktok_full_reuses_tts_cache(tmp_path: Path, monkeypatch) -> None:
    from healthvideo.workflows import produce as produce_mod

    monkeypatch.setattr(produce_mod, "normalize_master_wav", lambda *a, **kw: None)
    project = _install_project_under_root(tmp_path, slug="pb-cache-reuse")
    revision = project / "revisions/001"
    approve_gate(project, GateKind.MEDICAL, reviewer="BS duyệt", now=NOW)

    tts = _CountingTTS(durations_ms=LONG_FORM_MEASURED_MS, provider_name="vibi_minimax")
    produce_project(project, tts, _fake_render, music=False)
    first_tts_calls = len(tts.calls)
    assert first_tts_calls > 0
    assert json.loads((revision / "renders/render-input.json").read_text(encoding="utf-8"))["format_profile"] == "youtube_long"

    # Switch to tiktok_full without reopening medical gate; re-produce reuses TTS cache per line!
    set_project_distribution(tmp_path, project.name, TIKTOK_FULL_DISTRIBUTION, now=NOW)
    assert render_is_stale(project) is True

    produce_project(project, tts, _fake_render, music=False)
    assert len(tts.calls) == first_tts_calls  # 100% cache hit on per-line TTS!
    ri = json.loads((revision / "renders/render-input.json").read_text(encoding="utf-8"))
    manifest = json.loads((revision / "renders/render-manifest.json").read_text(encoding="utf-8"))
    assert ri["format_profile"] == "vertical_full"
    assert (ri["width"], ri["height"]) == (1080, 1920)
    assert manifest["format_profile"] == "vertical_full"
    assert "clips" not in manifest


def test_set_distribution_cli_and_all_state_rules(tmp_path: Path) -> None:
    cli = CliRunner()

    # 1. Pre-medical-gate states (idea, draft_ready, needs_medical_revision/blocked resuming to draft_ready):
    #    can switch freely among all 3 modes via CLI and Python API.
    p_pre = _install_project_under_root(tmp_path, slug="pre-gate-proj")
    _set_project_state(p_pre, WorkflowState.DRAFT_READY)
    for target in (SERIES_DISTRIBUTION, TIKTOK_FULL_DISTRIBUTION, DEFAULT_DISTRIBUTION):
        res = cli.invoke(app, ["project", "set-distribution", p_pre.name, target, "--root", str(tmp_path)])
        assert res.exit_code == 0, res.output
        assert project_distribution(p_pre) == target
    history = read_yaml(p_pre / DISTRIBUTION_HISTORY_ARTIFACT)["entries"]
    assert len(history) == 3
    assert [row["to_distribution"] for row in history] == [
        SERIES_DISTRIBUTION, TIKTOK_FULL_DISTRIBUTION, DEFAULT_DISTRIBUTION,
    ]

    # Side state resuming to draft_ready (blocked -> draft_ready): free switching.
    _set_project_state(p_pre, WorkflowState.BLOCKED, resume_state=WorkflowState.DRAFT_READY)
    set_project_distribution(tmp_path, p_pre.name, TIKTOK_FULL_DISTRIBUTION, now=NOW)
    assert project_distribution(p_pre) == TIKTOK_FULL_DISTRIBUTION

    # awaiting_medical_review is refused (must reopen/return before medical gate).
    _set_project_state(p_pre, WorkflowState.AWAITING_MEDICAL_REVIEW)
    with pytest.raises(ValueError, match="awaiting_medical_review"):
        set_project_distribution(tmp_path, p_pre.name, DEFAULT_DISTRIBUTION, now=NOW)

    # 2. production_in_progress with active .production-running marker is rejected.
    p_run = _install_project_under_root(tmp_path, slug="prod-running-proj")
    approve_gate(p_run, GateKind.MEDICAL, reviewer="BS duyệt", now=NOW)
    _set_project_state(p_run, WorkflowState.PRODUCTION_IN_PROGRESS)
    marker = tmp_path / "topics/logs" / p_run.name / ".production-running"
    marker.parent.mkdir(parents=True, exist_ok=True)
    pid = os.getpid()
    write_text_atomic(marker, json.dumps({"pid": pid, "process_token": process_token(pid)}))
    with pytest.raises(ValueError, match="tiến trình dựng"):
        set_project_distribution(tmp_path, p_run.name, TIKTOK_FULL_DISTRIBUTION, now=NOW)
    marker.unlink()
    set_project_distribution(tmp_path, p_run.name, TIKTOK_FULL_DISTRIBUTION, now=NOW)
    assert project_distribution(p_run) == TIKTOK_FULL_DISTRIBUTION

    # 3. awaiting_video_review: youtube_clips -> tiktok_full moves to needs_production_revision
    #    via reject_gate with reason_code=distribution_changed; old render no longer passes review;
    #    medical approval untouched; no extra review rounds granted.
    p_vid = _install_project_under_root(tmp_path, slug="awaiting-vid-proj")
    rev_vid = p_vid / "revisions/001"
    approval = approve_gate(p_vid, GateKind.MEDICAL, reviewer="BS duyệt", now=NOW)
    approval_bytes = (rev_vid / "reviews/medical-approval.yaml").read_bytes()
    produce_project(p_vid, _CountingTTS(durations_ms=LONG_FORM_MEASURED_MS), _fake_render, music=False)
    submit_video_fixture(p_vid)
    assert read_yaml(p_vid / "project.yaml")["state"] == WorkflowState.AWAITING_VIDEO_REVIEW.value

    res = cli.invoke(app, ["project", "set-distribution", p_vid.name, TIKTOK_FULL_DISTRIBUTION, "--root", str(tmp_path)])
    assert res.exit_code == 0, res.output
    manifest_after = read_yaml(p_vid / "project.yaml")
    assert manifest_after["state"] == WorkflowState.NEEDS_PRODUCTION_REVISION.value
    assert manifest_after["side_state"]["reason_code"] == "distribution_changed"
    assert manifest_after["side_state"]["resume_state"] == WorkflowState.PRODUCTION_IN_PROGRESS.value
    assert list((rev_vid / "reviews/video").glob("*-rejected.yaml"))
    assert (rev_vid / "reviews/medical-approval.yaml").read_bytes() == approval_bytes
    assert verify_approval_hashes(rev_vid, GateApprovalRecord.model_validate(approval.model_dump()))["valid"] is True
    assert not (rev_vid / "reviews/review-budget-grants.yaml").exists()
    with pytest.raises(ValueError, match="vertical_full"):
        require_passed_review(p_vid)
    log_after = read_yaml(rev_vid / product_review.LOG)
    assert log_after["submitted"] == len(log_after["rounds"])

    # Cannot switch back from tiktok_full -> youtube_clips after medical gate.
    with pytest.raises(ValueError, match="mở lại cổng y khoa"):
        set_project_distribution(tmp_path, p_vid.name, DEFAULT_DISTRIBUTION, now=NOW)

    # 4. Cannot switch away from youtube_tiktok_series after medical gate.
    p_ser = _install_project_under_root(tmp_path, slug="series-post-med")
    write_yaml_atomic(p_ser / DISTRIBUTION_ARTIFACT, {"distribution": SERIES_DISTRIBUTION})
    rev_ser = p_ser / "revisions/001"
    (rev_ser / "script/clip-plan.yaml").unlink()
    sdata = read_yaml(rev_ser / "script/script.yaml")
    sdata["lines"] = [line for line in sdata["lines"] if not line.get("clip_id")]
    write_yaml_atomic(rev_ser / "script/script.yaml", sdata)
    bdata = read_yaml(rev_ser / "storyboard/storyboard.yaml")
    bdata["scenes"] = [s for s in bdata["scenes"] if not s.get("clip_only")]
    write_yaml_atomic(rev_ser / "storyboard/storyboard.yaml", bdata)
    approve_gate(p_ser, GateKind.MEDICAL, reviewer="BS duyệt", now=NOW)
    with pytest.raises(ValueError, match="mở lại cổng y khoa"):
        set_project_distribution(tmp_path, p_ser.name, TIKTOK_FULL_DISTRIBUTION, now=NOW)

    # 5. From video_approved onward: refused with Vietnamese message requiring reopening medical gate.
    p_done = _install_project_under_root(tmp_path, slug="video-approved-proj")
    approve_gate(p_done, GateKind.MEDICAL, reviewer="BS duyệt", now=NOW)
    for locked_state in (WorkflowState.VIDEO_APPROVED, WorkflowState.PACKAGED, WorkflowState.PUBLISHED_MANUAL):
        _set_project_state(p_done, locked_state)
        res = cli.invoke(app, ["project", "set-distribution", p_done.name, TIKTOK_FULL_DISTRIBUTION, "--root", str(tmp_path)])
        assert res.exit_code == 1
        assert "mở lại cổng y khoa" in res.output
