"""Regression tests for 3D.50: video QA blockers must stop before the doctor video gate."""

from __future__ import annotations

import json
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from healthvideo.approver_pin import set_pin
from healthvideo.domain.gate_review import GateKind
from healthvideo.domain.project_v2 import ProjectManifestV2, WorkflowState
from healthvideo.domain.state_graph import TransitionContext, transition_v2
from healthvideo.storage.files import read_yaml, sha256_file, write_yaml_atomic
from healthvideo.storage.project_layout import resolve_project_layout
from healthvideo.workflows import (
    auto_resolution,
    chat,
    dashboard,
    incidents,
    product_review,
    rework,
)
from healthvideo.workflows.gate_review import (
    PRESENTATION_WARNING_RULES,
    PRESENTATION_WARNINGS,
    VIDEO_QA_BLOCKER_RULES,
    approve_gate,
    is_presentation_warning,
    motion_qa_violations,
    refresh_presentation_warnings,
    video_qa_blockers,
    video_qa_warnings,
)
from healthvideo.workflows.produce import (
    PRODUCTION_ARTIFACT,
    _production_project,
    submit_video,
)
from tests.helpers import (
    advance_v2_project_to_video_review,
    create_long_form_project_fixture,
    create_v2_project_fixture,
    write_critic_review_fixture,
    write_posts_fixture,
)

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
REVIEWER = "BS Nguyễn Văn An"


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _write_motion_failure_qa(
    revision_root: Path,
    *,
    scenes: list[str] | None = None,
) -> None:
    """Write a PYH-001-like video-qa.json + motion-report.json with motion.passed=false."""
    failing_scenes = scenes or ["S01", "S02"]
    _write_json(
        revision_root / "reviews" / "video-qa.json",
        {
            "schema_version": "2.0",
            "status": "render_complete",
            "checks": {"output_exists": True},
            "media_probe": {"passed": True},
            "motion": {
                "passed": False,
                "max_static_s": 15.0,
                "violation_count": len(failing_scenes),
            },
            "pronunciation": {"passed": True, "blocking_count": 0},
        },
    )
    runs = []
    for idx, sid in enumerate(failing_scenes):
        start_s = float(idx * 20)
        duration_s = 15.0 if idx == 0 else 8.5
        runs.append(
            {
                "start_s": start_s,
                "end_s": start_s + duration_s,
                "duration_s": duration_s,
                "scene_ids": [sid],
                "visual": {sid: "whiteboard"},
                "scene_overlaps": [
                    {
                        "scene_id": sid,
                        "start_s": start_s,
                        "end_s": start_s + duration_s,
                        "duration_s": duration_s,
                        "limit_s": 6.0,
                        "exceeded": True,
                        "visual": "whiteboard",
                    }
                ],
            }
        )
    _write_json(
        revision_root / "reviews" / "motion-report.json",
        {
            "schema_version": "1.0",
            "passed": False,
            "max_static_s": 15.0,
            "limits": {"default_s": 6.0, "data_s": 10.0, "outro_s": 15.0},
            "scenes_with_violation": failing_scenes,
            "static_runs": runs,
        },
    )


def _setup_production_in_progress(root: Path, *, long_form: bool = False) -> Path:
    """Create a v2 project at ``production_in_progress`` with passing script + product reviews."""
    projects_dir = root / "projects"
    projects_dir.mkdir(parents=True, exist_ok=True)
    create = create_long_form_project_fixture if long_form else create_v2_project_fixture
    project_dir = create(projects_dir)
    revision_root = project_dir / "revisions" / "001"
    write_posts_fixture(revision_root)

    manifest = ProjectManifestV2.model_validate(read_yaml(project_dir / "project.yaml"))
    ctx = TransitionContext(
        active_revision="001",
        current_input_hash="0" * 64,
        validated_artifacts=frozenset(
            {
                "script/script.yaml",
                "storyboard/storyboard.yaml",
                "assets/asset-manifest.yaml",
            }
        ),
    )
    if manifest.state is not WorkflowState.AWAITING_MEDICAL_REVIEW:
        manifest = transition_v2(manifest, WorkflowState.AWAITING_MEDICAL_REVIEW, ctx)
    write_yaml_atomic(project_dir / "project.yaml", manifest.model_dump(mode="json"))
    write_critic_review_fixture(project_dir)
    approve_gate(project_dir, GateKind.MEDICAL, reviewer=REVIEWER, now=NOW)

    manifest = ProjectManifestV2.model_validate(read_yaml(project_dir / "project.yaml"))
    (revision_root / "renders").mkdir(parents=True, exist_ok=True)
    _write_json(
        revision_root / "renders" / "render-manifest.json",
        {"provider": "silent", "frames": 225},
    )
    (revision_root / "renders" / "video.mp4").write_bytes(b"synthetic-mp4")
    input_hash = "a" * 64
    prod_ctx = TransitionContext(
        active_revision="001",
        current_input_hash=input_hash,
        validated_artifacts=frozenset({"reviews/medical-approval.yaml"}),
    )
    manifest = transition_v2(manifest, WorkflowState.PRODUCTION_IN_PROGRESS, prod_ctx)
    manifest = manifest.model_copy(
        update={"artifact_hashes": {**manifest.artifact_hashes, PRODUCTION_ARTIFACT: input_hash}}
    )
    write_yaml_atomic(project_dir / "project.yaml", manifest.model_dump(mode="json"))
    product_review.hold(revision_root, input_hash)
    write_critic_review_fixture(project_dir, product=True)
    return project_dir


def test_video_qa_blockers_single_source_of_truth(tmp_path: Path) -> None:
    rev = tmp_path / "rev"
    (rev / "reviews").mkdir(parents=True)
    assert video_qa_blockers(rev) == []

    # Pronunciation-only failure is NOT a hard blocker (doctor can accept with PIN).
    _write_json(
        rev / "reviews" / "video-qa.json",
        {"status": "failed", "checks": {"output_exists": True}, "pronunciation": {"passed": False}},
    )
    assert video_qa_blockers(rev) == []

    # PYH-001 style motion failure lists exact scenes and count.
    _write_motion_failure_qa(rev, scenes=["S01", "S15", "S16", "S20", "S21", "S22"])
    qa_path = rev / "reviews/video-qa.json"
    _write_json(qa_path, {**read_yaml(qa_path), "status": "failed"})
    assert video_qa_blockers(rev) == []
    violations = motion_qa_violations(rev)
    assert [row["scene_id"] for row in violations] == ["S01", "S15", "S16", "S20", "S21", "S22"]
    assert violations[0]["duration_s"] == 15.0
    assert violations[0]["limit_s"] == 6.0


def _stub_pin(root: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    pin_file = root / "doctor.pin"
    set_pin("123456", path=pin_file)
    monkeypatch.setattr(dashboard, "pin_path", lambda: pin_file)
    monkeypatch.setattr(dashboard.factory, "running_pid", lambda _: 123)
    return pin_file


def _state(project_dir: Path) -> WorkflowState:
    return ProjectManifestV2.model_validate(read_yaml(project_dir / "project.yaml")).state


def test_submit_video_with_warnings_opens_gate_and_accepts_pin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_dir = _setup_production_in_progress(tmp_path)
    revision_root = resolve_project_layout(project_dir).artifact_root
    target_scene = read_yaml(revision_root / "storyboard/storyboard.yaml")["scenes"][0]["id"]
    _write_motion_failure_qa(revision_root, scenes=[target_scene])
    _stub_pin(tmp_path, monkeypatch)

    submit_video(project_dir)
    assert _state(project_dir) is WorkflowState.AWAITING_VIDEO_REVIEW
    assert incidents.open_tickets(tmp_path) == []
    assert not (tmp_path / "topics/logs" / project_dir.name / "leader-guidance.yaml").exists()
    decisions = tmp_path / "topics/logs/presentation-warning-decisions.jsonl"
    body = {"action": "approve", "revision": "001", "reviewer": REVIEWER}
    limiter = dashboard.PinLimiter()
    with pytest.raises(PermissionError, match="PIN"):
        dashboard.decide(tmp_path, project_dir, {**body, "pin": "999999"}, limiter=limiter)
    assert not decisions.exists()
    dashboard.decide(tmp_path, project_dir, {**body, "pin": "123456"}, limiter=limiter, now=lambda: NOW)
    assert _state(project_dir) is WorkflowState.VIDEO_APPROVED
    assert [json.loads(line) for line in decisions.read_text(encoding="utf-8").splitlines()] == [{
        "project": project_dir.name, "date": NOW.isoformat(), "rule": "motion",
        "scene_id": target_scene, "measurement": {"duration_s": 15.0, "limit_s": 6.0},
    }]


def test_production_project_keeps_warning_only_render_eligible_for_gate(tmp_path: Path) -> None:
    project_dir = _setup_production_in_progress(tmp_path)
    layout = resolve_project_layout(project_dir)
    _write_motion_failure_qa(layout.artifact_root)
    updated = _production_project(
        layout, layout.manifest, layout.manifest.artifact_hashes[PRODUCTION_ARTIFACT], hold=False,
    )
    assert updated.state is WorkflowState.AWAITING_VIDEO_REVIEW


def _add_black_frames(revision_root: Path) -> None:
    qa_path = revision_root / "reviews/video-qa.json"
    _write_json(qa_path, {**read_yaml(qa_path), "frame_qa": {
        "long": {"issues": [{"severity": "block", "kind": "black", "at": [1.5, 2.5]}]}, "clips": {},
    }})


def test_black_frames_still_block_submit_approval_and_trigger_recovery(tmp_path: Path) -> None:
    project_dir = _setup_production_in_progress(tmp_path)
    rev = resolve_project_layout(project_dir).artifact_root
    _write_motion_failure_qa(rev)
    _add_black_frames(rev)
    with pytest.raises(ValueError, match="black"):
        submit_video(project_dir)
    assert _state(project_dir) is WorkflowState.PRODUCTION_IN_PROGRESS

    _write_motion_failure_qa(rev)
    submit_video(project_dir)
    _add_black_frames(rev)
    with pytest.raises(ValueError, match="black"):
        approve_gate(project_dir, GateKind.VIDEO, reviewer=REVIEWER, now=NOW)
    assert auto_resolution.recover_blocked_video_gates(tmp_path, now=NOW) == [project_dir.name]
    assert _state(project_dir) is WorkflowState.PRODUCTION_IN_PROGRESS
    assert any("QA" in m.get("text", "") and "black" in m["text"] for m in chat.load(tmp_path, project_dir.name))


def test_pronunciation_still_needs_listening_decision_and_pin(tmp_path: Path) -> None:
    project_dir = _setup_production_in_progress(tmp_path)
    revision_root = resolve_project_layout(project_dir).artifact_root
    _write_motion_failure_qa(revision_root)
    _write_json(revision_root / "reviews/pronunciation-qa.json",
                {"flags": [{"term": "uric", "severity": "block"}]})
    submit_video(project_dir)
    with pytest.raises(ValueError, match="blocking pronunciation"):
        approve_gate(project_dir, GateKind.VIDEO, reviewer=REVIEWER, now=NOW)
    pin_file = tmp_path / "doctor.pin"
    set_pin("123456", path=pin_file)
    record = approve_gate(
        project_dir, GateKind.VIDEO, reviewer=REVIEWER, now=NOW, accept_pronunciation=True,
        pronunciation_pin="123456", pin_file=pin_file,
    )
    assert record.pronunciation_acceptance is not None


def test_dashboard_exposes_blockers_and_warnings_separately(tmp_path: Path) -> None:
    project_dir = _setup_production_in_progress(tmp_path)
    rev = resolve_project_layout(project_dir).artifact_root
    _write_motion_failure_qa(rev)
    submit_video(project_dir)
    _add_black_frames(rev)

    st = dashboard.snapshot(tmp_path)
    proj_state = next(p for p in st["projects"] if p["slug"] == project_dir.name)
    assert proj_state["gate"] == "video"
    assert len(proj_state["video_qa_blockers"]) == 1
    assert "black" in proj_state["video_qa_blockers"][0]
    assert all(w["rule"] == "motion" for w in proj_state["video_qa_warnings"])
    assert len(proj_state["video_qa_warnings"]) == 2

    ov = dashboard.overview(tmp_path)
    proj_ov = next(p for p in ov["projects"] if p["slug"] == project_dir.name)
    detail = dashboard.review_bundle(tmp_path, project_dir, resolve_project_layout(project_dir).manifest)
    for view in (proj_ov, detail):
        assert view["video_qa_blockers"] == proj_state["video_qa_blockers"]
        assert view["video_qa_warnings"] == proj_state["video_qa_warnings"]

    html = Path(dashboard.__file__).with_name("dashboard.html").read_text(encoding="utf-8")
    assert 'id="dlg-qa-blockers"' in html
    assert 'id="dlg-qa-warnings"' in html
    assert "hasQaBlocker&&v!=='reject'" in html


@pytest.mark.real_process
def test_extract_warning_frame_and_moment_from_pyh001_excerpt(tmp_path: Path) -> None:
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg is required to extract frames")
    rev = tmp_path / "004"
    video = rev / "renders/video.mp4"
    video.parent.mkdir(parents=True)
    # Video frames are synthetic. Scene timing and measured overlap are from PYH-001 r004.
    overlap = {
        "scene_id": "S21", "start_s": 202.5, "end_s": 211.0, "duration_s": 8.5,
        "limit_s": 6.0, "exceeded": True, "visual": "whiteboard",
    }
    _write_json(rev / "reviews/motion-report.json", {
        "scenes_with_violation": [overlap["scene_id"]], "static_runs": [{"scene_overlaps": [overlap]}],
    })
    subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=320x180:r=1",
        "-t", str(int(overlap["end_s"]) + 2), "-c:v", "libx264", "-pix_fmt", "yuv420p", str(video),
    ], check=True, capture_output=True)
    [warning] = refresh_presentation_warnings(rev)
    assert warning["scene_id"] == overlap["scene_id"]
    assert warning["start_s"] == overlap["start_s"]
    assert warning["end_s"] == overlap["end_s"]
    assert len(warning["start"].split(":")) == len(warning["end"].split(":")) == 2
    assert warning["measurement"] == {"duration_s": overlap["duration_s"], "limit_s": overlap["limit_s"]}
    frame = rev / warning["image"]
    assert frame.name == f"{overlap['scene_id']}-{warning['start'].replace(':', '')}.jpg"
    assert frame.read_bytes().startswith(b"\xff\xd8")
    assert read_yaml(rev / PRESENTATION_WARNINGS)["video_sha256"] == sha256_file(video)
    video.write_bytes(b"changed render")
    assert video_qa_warnings(rev) == []


def test_rejecting_two_of_five_warnings_scopes_rework(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project_dir = _setup_production_in_progress(tmp_path, long_form=True)
    rev = resolve_project_layout(project_dir).artifact_root
    _stub_pin(tmp_path, monkeypatch)
    scenes = [item["id"] for item in read_yaml(rev / "storyboard/storyboard.yaml")["scenes"]][:5]
    assert len(scenes) == 5
    _write_motion_failure_qa(rev, scenes=scenes)
    submit_video(project_dir)
    rows = video_qa_warnings(rev)
    assert len(rows) == 5
    selected = [rows[0], rows[2]]
    dashboard.decide(tmp_path, project_dir, {
        "action": "reject", "revision": "001", "reviewer": REVIEWER, "pin": "123456",
        "warning_ids": [row["id"] for row in selected], "reason": "Giảm thời gian giữ nguyên hình.",
    }, limiter=dashboard.PinLimiter(), now=lambda: NOW)
    assert _state(project_dir) is WorkflowState.NEEDS_PRODUCTION_REVISION
    [rejection_file] = list((rev / "reviews/video").glob("*rejected.yaml"))
    reason = read_yaml(rejection_file)["reason"]
    assert "Giảm thời gian giữ nguyên hình." in reason
    assert set(rework.target_ids(project_dir, reason)["scene_ids"]) == {row["scene_id"] for row in selected}


@pytest.mark.parametrize("rule", ["motion", "r5.motion.static_estimate", "r5.visual_gap",
                                 "r5.d1.text_fraction", "r5.d2.step_duration",
                                 "visual.illustration_reuse", "visual.duplicate_bytes",
                                 "visual.illustration_prompt_mismatch", "visual.shared_prompt",
                                 "visual.asset_reuse", "visual.storyshot_share"])
def test_presentation_warning_rules(rule: str) -> None:
    assert is_presentation_warning(rule)


@pytest.mark.parametrize("rule", ["motion.error", "black", "silence", "media_probe", "pronunciation",
                                 "r5.shot_resolution", "r5.d10.text_fraction", "visual.unknown"])
def test_warnings_fail_closed_for_other_rules(rule: str) -> None:
    assert not is_presentation_warning(rule)


def test_blocker_and_warning_rule_constants_are_disjoint_and_cover_clip_and_silence(tmp_path: Path) -> None:
    assert PRESENTATION_WARNING_RULES
    assert VIDEO_QA_BLOCKER_RULES
    assert all(not is_presentation_warning(rule) for rule in VIDEO_QA_BLOCKER_RULES)

    rev = tmp_path / "rev"
    _write_json(rev / "reviews/video-qa.json", {
        "status": "render_complete",
        "checks": {"output_exists": True},
        "media_probe": {"passed": True},
        "clip_media_probes": {"CL01": {"passed": False}},
        "frame_qa": {
            "long": {"issues": [{"severity": "block", "kind": "silence", "at": [12.0, 16.0]}]},
            "clips": {},
        },
        "motion": {"passed": False, "max_static_s": 12.5, "violation_count": 1},
    })
    blockers = video_qa_blockers(rev)
    assert any("clip_media_probes.CL01" in item for item in blockers)
    assert any("silence" in item for item in blockers)
    assert all("motion" not in item for item in blockers)


def test_pyh002_r002_excerpt_warnings_format_lite_bundle_http_media_and_append_decisions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading
    from http.client import HTTPConnection

    project_dir = _setup_production_in_progress(tmp_path, long_form=True)
    rev = resolve_project_layout(project_dir).artifact_root
    _stub_pin(tmp_path, monkeypatch)
    # Measured overlaps trimmed directly from real PYH-002 r002 reviews/motion-report.json.
    overlaps = [
        {"scene_id": "S37", "start_s": 427.0, "end_s": 439.5, "duration_s": 12.5,
         "limit_s": 6.0, "exceeded": True, "visual": "whiteboard"},
        {"scene_id": "S41", "start_s": 473.56666666666666, "end_s": 485.5,
         "duration_s": 11.933333333333337, "limit_s": 6.0, "exceeded": True, "visual": "whiteboard"},
    ]
    _write_json(rev / "reviews/video-qa.json", {
        "status": "render_complete",
        "checks": {"output_exists": True},
        "motion": {"passed": False, "max_static_s": 12.5, "violation_count": 2},
    })
    _write_json(rev / "reviews/motion-report.json", {
        "passed": False,
        "max_static_s": 12.5,
        "scenes_with_violation": ["S37", "S41"],
        "limits": {"default_s": 6.0},
        "static_runs": [{"scene_overlaps": [row]} for row in overlaps],
    })
    submit_video(project_dir)
    rows = video_qa_warnings(rev)
    assert [row["scene_id"] for row in rows] == ["S37", "S41"]
    assert rows[0]["reason"] == "Đứng yên 12,5 s, giới hạn 6 s."
    assert rows[0]["start"] == "07:07" and rows[0]["end"] == "07:19"
    assert rows[1]["reason"] == "Đứng yên 11,9 s, giới hạn 6 s."

    # Seed one extracted warning image to test HTTP serving and stale-file rejection.
    img_dir = rev / "reviews/warnings"
    img_dir.mkdir(parents=True, exist_ok=True)
    img_path = img_dir / "S37-0707.jpg"
    img_path.write_bytes(b"\xff\xd8\xff\xd9")
    report_path = rev / PRESENTATION_WARNINGS
    report_data = json.loads(report_path.read_text(encoding="utf-8"))
    report_data["warnings"][0]["image"] = "reviews/warnings/S37-0707.jpg"
    _write_json(report_path, report_data)

    lite = dashboard.review_bundle(
        tmp_path, project_dir, resolve_project_layout(project_dir).manifest, lite=True,
    )
    assert lite["video_qa_blockers"] == []
    assert len(lite["video_qa_warnings"]) == 2
    assert lite["video_qa_warnings"][0]["image_url"].startswith(
        f"/media/{project_dir.name}/warnings/S37-0707.jpg?v="
    )

    srv = dashboard.DashboardServer(tmp_path, 0, token="tok")
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        port = srv.server_address[1]
        conn = HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", lite["video_qa_warnings"][0]["image_url"], headers={"Host": f"127.0.0.1:{port}"})
        res = conn.getresponse()
        body = res.read()
        assert res.status == 200 and body.startswith(b"\xff\xd8")
        conn.request("GET", f"/media/{project_dir.name}/warnings/stale.jpg", headers={"Host": f"127.0.0.1:{port}"})
        res_missing = conn.getresponse()
        res_missing.read()
        assert res_missing.status == 404
        conn.close()
    finally:
        srv.shutdown()
        srv.server_close()

    # Approving appends to presentation-warning-decisions.jsonl without overwriting prior decisions.
    decisions = tmp_path / "topics/logs/presentation-warning-decisions.jsonl"
    decisions.parent.mkdir(parents=True, exist_ok=True)
    decisions.write_text(json.dumps({"project": "prior-project", "rule": "motion"}) + "\n", encoding="utf-8")
    dashboard.decide(tmp_path, project_dir, {
        "action": "approve", "revision": "001", "reviewer": REVIEWER, "pin": "123456",
    }, limiter=dashboard.PinLimiter(), now=lambda: NOW)
    logged = [json.loads(line) for line in decisions.read_text(encoding="utf-8").splitlines()]
    assert len(logged) == 3
    assert logged[0]["project"] == "prior-project"
    assert [row["scene_id"] for row in logged[1:]] == ["S37", "S41"]


def test_rejecting_warnings_never_leaks_other_scene_ids_from_reason_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_dir = _setup_production_in_progress(tmp_path, long_form=True)
    rev = resolve_project_layout(project_dir).artifact_root
    _stub_pin(tmp_path, monkeypatch)
    scenes = [item["id"] for item in read_yaml(rev / "storyboard/storyboard.yaml")["scenes"]][:5]
    _write_motion_failure_qa(rev, scenes=scenes)
    submit_video(project_dir)

    report_path = rev / PRESENTATION_WARNINGS
    report_data = json.loads(report_path.read_text(encoding="utf-8"))
    # Inject a reason referencing another scene ID (e.g. legacy visual reuse wording) on row 1.
    report_data["warnings"][1]["reason"] = f"Ảnh đã dùng ở {scenes[4]}."
    _write_json(report_path, report_data)

    selected = [report_data["warnings"][0], report_data["warnings"][1]]
    dashboard.decide(tmp_path, project_dir, {
        "action": "reject", "revision": "001", "reviewer": REVIEWER, "pin": "123456",
        "warning_ids": [row["id"] for row in selected], "reason": "Chỉ chỉnh hai cảnh này.",
    }, limiter=dashboard.PinLimiter(), now=lambda: NOW)
    [rejection_file] = list((rev / "reviews/video").glob("*rejected.yaml"))
    reason = read_yaml(rejection_file)["reason"]
    assert set(rework.target_ids(project_dir, reason)["scene_ids"]) == {scenes[0], scenes[1]}
    assert scenes[4] not in rework.target_ids(project_dir, reason)["scene_ids"]


def test_recover_blocked_video_gates_keeps_valid_and_pronunciation_only_gates(
    tmp_path: Path,
) -> None:
    projects_dir = tmp_path / "projects"
    projects_dir.mkdir(parents=True, exist_ok=True)
    project_dir = create_v2_project_fixture(projects_dir)
    advance_v2_project_to_video_review(project_dir, now=NOW)
    revision_root = project_dir / "revisions" / "001"
    _write_json(
        revision_root / "reviews" / "video-qa.json",
        {
            "status": "failed",
            "checks": {"output_exists": True},
            "motion": {"passed": True, "max_static_s": 2.0, "violation_count": 0},
            "pronunciation": {"passed": False, "blocking_count": 2},
        },
    )

    assert auto_resolution.recover_blocked_video_gates(tmp_path, now=NOW) == []
    after = ProjectManifestV2.model_validate(read_yaml(project_dir / "project.yaml"))
    assert after.state is WorkflowState.AWAITING_VIDEO_REVIEW


def test_submit_video_refuses_non_motion_video_qa_blocker_without_opening_gate(
    tmp_path: Path,
) -> None:
    project_dir = _setup_production_in_progress(tmp_path)
    revision_root = project_dir / "revisions" / "001"
    _write_json(
        revision_root / "reviews" / "video-qa.json",
        {
            "status": "render_complete",
            "checks": {"output_exists": False},
        },
    )

    with pytest.raises(ValueError, match=r"checks\.output_exists: không đạt"):
        submit_video(project_dir)

    after = ProjectManifestV2.model_validate(read_yaml(project_dir / "project.yaml"))
    assert after.state is WorkflowState.PRODUCTION_IN_PROGRESS



def test_d1_reason_is_video_wide_and_names_scene_share() -> None:
    # PYH-004 2026-12-12: 30 scenes showed the identical "Tỷ lệ chữ thuần 45,2%" line.
    from healthvideo.workflows.gate_review import d1_text_fraction_reason

    assert d1_text_fraction_reason(45.2, 15) == "Tỷ lệ chữ thuần cả video 45,2%, giới hạn 15%."
    assert d1_text_fraction_reason(45.2, 15, 7.25) == (
        "Tỷ lệ chữ thuần cả video 45,2%, giới hạn 15%. Cảnh này góp 7,2 s chữ.")
    assert d1_text_fraction_reason(45.2, 15, 0) == "Tỷ lệ chữ thuần cả video 45,2%, giới hạn 15%."
