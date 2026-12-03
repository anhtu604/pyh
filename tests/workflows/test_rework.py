"""Tests for rework location validation, structured target IDs, and legacy rejection clarification."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from healthvideo.domain.gate_review import GateKind
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.storage.files import write_yaml_atomic
from healthvideo.workflows import doctor_questions, rework
from healthvideo.workflows.gate_review import reject_gate
from tests.helpers import create_v2_project_fixture, read_hold_yaml


def test_rework_returns_structured_target_ids(tmp_path: Path) -> None:
    project = create_v2_project_fixture(tmp_path / "projects", state=WorkflowState.AWAITING_MEDICAL_REVIEW)
    rev = project / "revisions/001"
    write_yaml_atomic(
        rev / "script/script.yaml",
        {
            "schema_version": "1.0",
            "title": "Test",
            "lines": [
                {"id": "L01", "text": "Dòng một."},
                {"id": "L02", "text": "Dòng hai."},
            ],
        },
    )
    write_yaml_atomic(
        rev / "storyboard/storyboard.yaml",
        {
            "schema_version": "1.0",
            "title": "Test",
            "scenes": [
                {"id": "S01", "start_frame": 0, "duration_frames": 90, "script_line_id": "L01", "narration": "Dòng một."},
                {"id": "S02", "start_frame": 90, "duration_frames": 90, "script_line_id": "L02", "narration": "Dòng hai."},
            ],
        },
    )

    plan = rework.prepare(project, "L02, S01: sửa lại chi tiết.")
    assert plan["target_ids"] == {"line_ids": ["L02"], "scene_ids": ["S01"]}
    assert rework.target_ids(project, "L02, S01: sửa lại chi tiết.") == {
        "line_ids": ["L02"],
        "scene_ids": ["S01"],
    }
    ctx = rework.context(project, "L02, S01: sửa lại chi tiết.")
    assert "target_ids" in ctx
    assert "L02" in ctx


def test_legacy_rejection_asks_once(tmp_path: Path) -> None:
    root = tmp_path
    project = create_v2_project_fixture(root / "projects", state=WorkflowState.AWAITING_MEDICAL_REVIEW)
    rev = project / "revisions/001"
    legacy_note = "Thiếu nguồn và diễn đạt chưa rõ."
    reject_gate(
        project,
        GateKind.MEDICAL,
        reviewer="BS An",
        reason=legacy_note,
        resume_state=WorkflowState.DRAFT_READY,
        now=datetime(2026, 11, 20, 9, 0, tzinfo=UTC),
    )
    rejection_files = list((rev / "reviews/medical").glob("*-rejected*.yaml"))
    assert len(rejection_files) == 1
    before_rejection_bytes = rejection_files[0].read_bytes()

    # First encounter with legacy rejection missing location asks once via incidents/Q6.
    with pytest.raises(ValueError, match="chưa có vị trí"):
        rework.context(project, legacy_note)
    q1 = doctor_questions.open_question(root, project.name)
    assert q1 is not None
    assert q1["kind"] == "medical_feedback_location"
    assert q1["station"] == "revise_medical"

    # Repeated calls while open must NOT open a second question.
    with pytest.raises(ValueError, match="chưa có vị trí"):
        rework.context(project, legacy_note)
    q2 = doctor_questions.open_question(root, project.name)
    assert q2 is not None and q2["id"] == q1["id"]
    assert not doctor_questions.history(root, project.name)

    # Audit trail (original rejection file) is preserved intact.
    assert rejection_files[0].read_bytes() == before_rejection_bytes
    incidents_log = read_hold_yaml(root / "topics/logs" / project.name / "incidents.yaml")
    assert len(incidents_log["incidents"]) == 1

    # Doctor answers with a valid line ID -> rework routes cleanly on next run without re-asking.
    doctor_questions.answer(root, project.name, q1["id"], option_id="specify_lines", text="L01")
    assert doctor_questions.open_question(root, project.name) is None
    assert len(doctor_questions.history(root, project.name)) == 1

    ctx = rework.context(project, legacy_note)
    assert "L01" in ctx
    assert rework.target_ids(project, legacy_note) == {"line_ids": ["L01"], "scene_ids": []}
    assert doctor_questions.open_question(root, project.name) is None
    assert len(doctor_questions.history(root, project.name)) == 1
    assert rejection_files[0].read_bytes() == before_rejection_bytes
