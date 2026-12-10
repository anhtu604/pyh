"""Regression tests for 3D.50: video QA blockers must stop before the doctor video gate."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from healthvideo.approver_pin import set_pin
from healthvideo.domain.gate_review import GateKind
from healthvideo.domain.project_v2 import ProjectManifestV2, WorkflowState
from healthvideo.domain.state_graph import TransitionContext, transition_v2
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.storage.project_layout import resolve_project_layout
from healthvideo.workflows import (
    auto_resolution,
    chat,
    dashboard,
    decision,
    incidents,
    product_review,
)
from healthvideo.workflows.gate_review import (
    approve_gate,
    motion_qa_violations,
    video_qa_blockers,
)
from healthvideo.workflows.produce import (
    PRODUCTION_ARTIFACT,
    _production_project,
    submit_video,
)
from tests.helpers import (
    advance_v2_project_to_video_review,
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


def _setup_production_in_progress(root: Path) -> Path:
    """Create a v2 project at ``production_in_progress`` with passing script + product reviews."""
    projects_dir = root / "projects"
    projects_dir.mkdir(parents=True, exist_ok=True)
    project_dir = create_v2_project_fixture(projects_dir)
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
    blockers = video_qa_blockers(rev)
    assert len(blockers) == 1
    assert "motion: 6 cảnh đứng hình quá giới hạn" in blockers[0]
    assert "S01, S15, S16, S20, S21, …" in blockers[0]
    violations = motion_qa_violations(rev)
    assert [row["scene_id"] for row in violations] == ["S01", "S15", "S16", "S20", "S21", "S22"]
    assert violations[0]["duration_s"] == 15.0
    assert violations[0]["limit_s"] == 6.0


def test_submit_video_blocks_failed_motion_qa_and_delegates_only_violating_scenes(
    tmp_path: Path,
) -> None:
    project_dir = _setup_production_in_progress(tmp_path)
    revision_root = project_dir / "revisions" / "001"
    board = read_yaml(revision_root / "storyboard" / "storyboard.yaml")
    all_scenes = [row["id"] for row in board["scenes"]]
    assert len(all_scenes) >= 2
    target_scene = all_scenes[0]
    other_scene = all_scenes[1]

    _write_motion_failure_qa(revision_root, scenes=[target_scene])

    submit_video(project_dir)

    manifest = ProjectManifestV2.model_validate(read_yaml(project_dir / "project.yaml"))
    assert manifest.state is WorkflowState.PRODUCTION_IN_PROGRESS
    guidance_path = tmp_path / "topics" / "logs" / project_dir.name / "leader-guidance.yaml"
    assert guidance_path.is_file()
    guidance = read_yaml(guidance_path)
    assert guidance["step"] == "revise_product"
    assert guidance["role"] == "storyboard_director"
    assert guidance["scenes"] == [target_scene]
    assert other_scene not in guidance["scenes"]
    assert "15.0s" in guidance["brief"]
    assert "6.0s" in guidance["brief"]

    # Must never open a code_defect ticket for a presentation motion violation.
    assert incidents.open_tickets(tmp_path) == []

    # Next decision tick routes directly to revise_product for storyboard_director.
    act = decision.prepare_action(
        tmp_path,
        project_dir.name,
        state=manifest.state,
        brief="",
        now=NOW,
    )
    assert act.kind == "run"
    assert act.step == "revise_product"
    assert act.role == "storyboard_director"


def test_production_project_blocks_failed_motion_qa_before_gate(tmp_path: Path) -> None:
    project_dir = _setup_production_in_progress(tmp_path)
    layout = resolve_project_layout(project_dir)
    revision_root = layout.artifact_root
    board = read_yaml(revision_root / "storyboard" / "storyboard.yaml")
    target_scene = board["scenes"][0]["id"]
    _write_motion_failure_qa(revision_root, scenes=[target_scene])

    updated = _production_project(
        layout,
        layout.manifest,
        layout.manifest.artifact_hashes[PRODUCTION_ARTIFACT],
        hold=False,
    )
    assert updated.state is WorkflowState.PRODUCTION_IN_PROGRESS
    guidance_path = tmp_path / "topics" / "logs" / project_dir.name / "leader-guidance.yaml"
    assert guidance_path.is_file()
    guidance = read_yaml(guidance_path)
    assert guidance["step"] == "revise_product"
    assert guidance["role"] == "storyboard_director"
    assert guidance["scenes"] == [target_scene]
    assert incidents.open_tickets(tmp_path) == []


def test_recover_blocked_video_gates_unsticks_awaiting_video_review_without_pin(
    tmp_path: Path,
) -> None:
    projects_dir = tmp_path / "projects"
    projects_dir.mkdir(parents=True, exist_ok=True)
    project_dir = create_v2_project_fixture(projects_dir)
    advance_v2_project_to_video_review(project_dir, now=NOW)
    revision_root = project_dir / "revisions" / "001"
    board = read_yaml(revision_root / "storyboard" / "storyboard.yaml")
    target_scene = board["scenes"][0]["id"]
    _write_motion_failure_qa(revision_root, scenes=[target_scene])

    # Confirm initial stuck state mirrors PYH-001.
    before = ProjectManifestV2.model_validate(read_yaml(project_dir / "project.yaml"))
    assert before.state is WorkflowState.AWAITING_VIDEO_REVIEW

    recovered = auto_resolution.recover_blocked_video_gates(tmp_path, now=NOW)
    assert recovered == [project_dir.name]

    after = ProjectManifestV2.model_validate(read_yaml(project_dir / "project.yaml"))
    assert after.state is WorkflowState.PRODUCTION_IN_PROGRESS

    # Vietnamese notice written to project chat.
    messages = chat.load(tmp_path, project_dir.name)
    assert any("QA" in m.get("text", "") and "motion" in m.get("text", "") for m in messages)

    # Scoped presentation repair delegated to storyboard_director; no code_defect ticket.
    guidance_path = tmp_path / "topics" / "logs" / project_dir.name / "leader-guidance.yaml"
    guidance = read_yaml(guidance_path)
    assert guidance["step"] == "revise_product"
    assert guidance["role"] == "storyboard_director"
    assert guidance["scenes"] == [target_scene]
    assert incidents.open_tickets(tmp_path) == []


def test_approve_gate_refuses_motion_blocker_with_specific_reason_and_keeps_pronunciation_pin(
    tmp_path: Path,
) -> None:
    projects_dir = tmp_path / "projects"
    projects_dir.mkdir(parents=True, exist_ok=True)
    project_dir = create_v2_project_fixture(projects_dir)
    advance_v2_project_to_video_review(project_dir, now=NOW)
    revision_root = project_dir / "revisions" / "001"
    board = read_yaml(revision_root / "storyboard" / "storyboard.yaml")
    target_scene = board["scenes"][0]["id"]
    _write_motion_failure_qa(revision_root, scenes=[target_scene])

    # (d) approve_gate refuses failed motion QA with specific Vietnamese reason.
    with pytest.raises(ValueError, match=rf"motion: 1 cảnh đứng hình quá giới hạn \({target_scene}\)"):
        approve_gate(project_dir, GateKind.VIDEO, reviewer=REVIEWER, now=NOW)

    # (e) Pronunciation-only block is still accepted with doctor PIN.
    pin_file = tmp_path / "doctor.pin"
    set_pin("123456", path=pin_file)
    _write_json(
        revision_root / "reviews" / "pronunciation-qa.json",
        {"flags": [{"term": "uric", "severity": "block"}]},
    )
    _write_json(
        revision_root / "reviews" / "video-qa.json",
        {
            "status": "failed",
            "checks": {"output_exists": True},
            "motion": {"passed": True, "max_static_s": 2.0, "violation_count": 0},
            "pronunciation": {"passed": False, "blocking_count": 1},
        },
    )
    record = approve_gate(
        project_dir,
        GateKind.VIDEO,
        reviewer=REVIEWER,
        now=NOW,
        accept_pronunciation=True,
        pronunciation_pin="123456",
        pin_file=pin_file,
    )
    assert record.pronunciation_acceptance is not None


def test_dashboard_exposes_video_qa_blockers_and_disables_approve_in_html(
    tmp_path: Path,
) -> None:
    projects_dir = tmp_path / "projects"
    projects_dir.mkdir(parents=True, exist_ok=True)
    project_dir = create_v2_project_fixture(projects_dir)
    advance_v2_project_to_video_review(project_dir, now=NOW)
    revision_root = project_dir / "revisions" / "001"
    board = read_yaml(revision_root / "storyboard" / "storyboard.yaml")
    target_scene = board["scenes"][0]["id"]
    _write_motion_failure_qa(revision_root, scenes=[target_scene])

    st = dashboard.snapshot(tmp_path)
    proj_state = next(p for p in st["projects"] if p["slug"] == project_dir.name)
    assert proj_state["gate"] == "video"
    assert proj_state["video_qa_blockers"] == [
        f"motion: 1 cảnh đứng hình quá giới hạn ({target_scene})"
    ]

    ov = dashboard.overview(tmp_path)
    proj_ov = next(p for p in ov["projects"] if p["slug"] == project_dir.name)
    assert proj_ov["video_qa_blockers"] == proj_state["video_qa_blockers"]

    manifest = ProjectManifestV2.model_validate(read_yaml(project_dir / "project.yaml"))
    detail = dashboard.review_bundle(tmp_path, project_dir, manifest)
    assert detail["video_qa_blockers"] == proj_state["video_qa_blockers"]

    html = (Path(dashboard.__file__).with_name("dashboard.html")).read_text(encoding="utf-8")
    assert 'id="dlg-qa-blockers"' in html
    assert "QA video chưa đạt — không thể duyệt video này:" in html
    assert "hasQaBlocker&&v!=='reject'" in html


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

