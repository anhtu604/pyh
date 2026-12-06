from dataclasses import replace

import pytest
from pydantic import ValidationError

from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.render import remotion
from healthvideo.workflows import incidents, production_retry, repair_service
from tests.helpers import clear_block_fixture, create_v2_project_fixture


def test_unclassified_exception_uses_origin_and_opens_dev_ticket(tmp_path):
    def explode():
        raise ValueError("needs_asset; validation; FFmpeg timed out")

    with pytest.raises(ValueError) as error:
        explode()
    failure = incidents.classify_exception(error.value, revision="001", station="storyboard_design")
    assert failure.code == "unclassified.ValueError"
    assert failure.klass == "code_defect"
    assert failure.target.field == f"{__name__}:explode"
    assert incidents.decide(tmp_path, "topic", failure).action == "ticket"


def test_block_record_preserves_structured_incident(tmp_path):
    note = tmp_path / "blocked.txt"
    failure = incidents.Incident("001", "produce", "needs_asset.credit_card",
                                 incidents.Target(scene="S01"), "hash", "deterministic_data")
    incidents.write_blocked(note, "wording can change\r\n", failure)
    assert incidents.read_blocked_incident(note, "001") == failure
    assert incidents.read_blocked_incident(note, "002") is None
    incidents.write_blocked(note, "wording can change\n", replace(failure, code="clip.duration_exceeded"))
    assert incidents.read_blocked_incident(note, "001").code == "clip.duration_exceeded"


def test_block_metadata_is_not_evidence_of_a_completed_retry(tmp_path):
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace

    logs = tmp_path / "logs"
    note = logs / "blocked.txt"
    failure = incidents.Incident("001", "produce", "needs_asset.credit_card",
                                 incidents.Target(scene="S01"), "", "content_quality")
    incidents.write_blocked(note, "still blocked\n", failure)
    clear_block_fixture(note)
    layout = SimpleNamespace(project_dir=tmp_path / "project", artifact_root=tmp_path / "revision")
    before = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
    assert not repair_service._has_post_retry_activity(layout, logs, before)


def test_legacy_incident_parses_persisted_known_markers():
    legacy = incidents.legacy_incident("bước visual_review lỗi: ValueError: needs_asset.visual_exhausted: S01, S02")
    assert legacy.code == "needs_asset.visual_exhausted"
    assert legacy.scenes == ("S01", "S02")


def test_unexpected_production_exception_reaches_dev_ticket(tmp_path, monkeypatch):
    project = create_v2_project_fixture(tmp_path / "projects")
    monkeypatch.setattr(repair_service, "_active", lambda *_: False)

    def fail():
        raise ValueError("needs_asset; validation; FFmpeg timed out")

    with pytest.raises(ValueError) as error:
        fail()
    production_retry.record_failure(tmp_path, project, WorkflowState.MEDICALLY_APPROVED, error.value)
    failure = production_retry.production_incident(tmp_path, project.name)
    blocked = tmp_path / "topics/logs" / project.name / "blocked.txt"
    incidents.write_blocked(blocked, str(error.value) + "\n", failure)
    assert repair_service.repair_once(tmp_path, project.name) == "awaiting_dev"
    ticket, = incidents.open_tickets(tmp_path)
    assert ticket["code"] == "unclassified.ValueError"
    assert ticket["klass"] == "code_defect"
    assert ticket["target"]["field"] == f"{__name__}:fail"


def test_diagnosis_rejects_incomplete_machine_fields():
    with pytest.raises(ValidationError, match="klass và target"):
        repair_service.Diagnosis(action="hold", cause="thiếu hình", evidence=["report.yaml"],
                                 brief="Kiểm hình", code="needs_asset.missing")


def test_agent_output_without_required_routing_fields_is_a_failed_report(tmp_path):
    from healthvideo.agents import AgentResult
    from healthvideo.storage.files import write_yaml_atomic

    report_path = tmp_path / "diagnosis.yaml"

    def invoke(*args, **kwargs):
        write_yaml_atomic(report_path, {
            "action": "hold", "cause": "needs_asset", "brief": "Review",
            "evidence": ["report.yaml"], "code": "needs_asset.missing",
        })
        return AgentResult("fixture", True, False, tmp_path / "agent.log")

    with pytest.raises(incidents.IncidentError) as raised:
        repair_service._ask(tmp_path, "topic", "coordinator_senior", "repair_diagnose", "fixture",
                            report_path, repair_service.Diagnosis, invoke)
    failure = raised.value.incident
    assert (failure.code, failure.klass, failure.target.file) == (
        "agent.validation.report", "deterministic_data", "diagnosis.yaml",
    )


@pytest.mark.parametrize(("engine", "returncode", "klass", "code"), [
    ("flux", 3221226505, "transient", "flux.resource_unavailable"),
    ("music", 1, "code_defect", "music.failed"),
])
def test_generator_exit_status_is_encoded_at_source(monkeypatch, engine, returncode, klass, code):
    import subprocess

    from healthvideo.workflows import produce

    monkeypatch.setattr(produce.subprocess, "run", lambda *args, **kwargs:
                        subprocess.CompletedProcess(args[0], returncode, stderr="needs_asset"))
    target = incidents.Target(file="assets/asset-manifest.yaml")
    with pytest.raises(incidents.IncidentError) as raised:
        produce._run_generator(engine, target, ["fixture"])
    failure = incidents.classify_exception(raised.value, revision="001", station="produce")
    assert (failure.code, failure.klass, failure.target) == (code, klass, target)


def test_render_output_requires_a_structured_packet_for_component_routing():
    failure = remotion.parse_render_log_incident(
        "Error: R5ShotScene (S43/SH08): CreditCard requires used asset metadata; timed out",
        clip_id="CL02", returncode=1,
    )
    assert failure.code == "remotion.render_failed"
    assert failure.klass == "code_defect"
    assert failure.target.clip == "CL02"
    assert failure.target.scene is None


@pytest.mark.parametrize("stage", ["script", "visual", "product"])
def test_review_budget_raises_doctor_decision_by_stage(tmp_path, stage):
    from healthvideo.workflows.review_budget import ReviewBudgetExhausted

    with pytest.raises(incidents.IncidentError) as raised:
        raise ReviewBudgetExhausted(tmp_path, {
            "stage": stage, "used": 4, "limit": 4, "repeated_issues": ["ISSUE-01"], "events": [],
        })
    failure = incidents.classify_exception(raised.value, revision="001", station="runner")
    assert incidents.review_stage(failure, exhausted=True) == stage
    assert failure.target.field == stage
    assert failure.klass == "content_quality"
    assert incidents.decide(tmp_path, "topic", failure).action == "run"


@pytest.mark.parametrize(("code", "klass", "action"), [
    ("agent.encoding", "transient", "retry_after"),
    ("agent.no_state_change", "deterministic_data", "skip_no_change"),
    ("agent.submission_failed", "deterministic_data", "skip_no_change"),
    ("agent.validation.output", "deterministic_data", "skip_no_change"),
    ("agent.validation.preflight", "deterministic_data", "skip_no_change"),
    ("agent.validation.report", "deterministic_data", "skip_no_change"),
    ("agent.validation.storyboard", "deterministic_data", "skip_no_change"),
    ("agent.validation.storyboard_parts", "deterministic_data", "skip_no_change"),
    ("beat.outside_scene", "deterministic_data", "skip_no_change"),
    ("clip.duration_exceeded", "deterministic_data", "skip_no_change"),
    ("flux.failed", "code_defect", "ticket"),
    ("flux.launch_failed", "code_defect", "ticket"),
    ("flux.resource_unavailable", "transient", "retry_after"),
    ("flux.timeout", "transient", "retry_after"),
    ("medical_revision.missing_location", "doctor_decision", "ask_doctor"),
    ("music.failed", "code_defect", "ticket"),
    ("music.launch_failed", "code_defect", "ticket"),
    ("music.resource_unavailable", "transient", "retry_after"),
    ("music.timeout", "transient", "retry_after"),
    ("needs_new_visual.unavailable", "doctor_decision", "ask_doctor"),
    ("product_review.editorial_stop", "doctor_decision", "ask_doctor"),
    ("product_review.outside_scope", "doctor_decision", "ask_doctor"),
    ("r5.presentation", "deterministic_data", "skip_no_change"),
    ("r5.quality", "deterministic_data", "skip_no_change"),
    ("r5.shot_resolution", "deterministic_data", "skip_no_change"),
    ("r5.visual_gap", "deterministic_data", "skip_no_change"),
    ("remotion.resource_unavailable", "transient", "retry_after"),
    ("remotion.timeout", "transient", "retry_after"),
    ("scope.locked", "deterministic_data", "skip_no_change"),
    ("scope.storyboard_owner", "deterministic_data", "skip_no_change"),
    ("script_review.editorial_stop", "doctor_decision", "ask_doctor"),
    ("shorts_plan.invalid", "deterministic_data", "skip_no_change"),
    ("tts.command.timeout", "transient", "retry_after"),
    ("tts.vibi.connection", "transient", "retry_after"),
    ("tts.vibi.decode_timeout", "transient", "retry_after"),
    ("tts.vibi.http_transient", "transient", "retry_after"),
    ("tts.vibi.timeout", "transient", "retry_after"),
    ("tts_qa", "doctor_decision", "ask_doctor"),
    ("visual_budget.out_of_range", "deterministic_data", "skip_no_change"),
    ("visual_review.contact_sheet_failed", "code_defect", "ticket"),
    ("visual_review.contact_sheet_timeout", "transient", "retry_after"),
    ("visual_review.editorial_stop", "doctor_decision", "ask_doctor"),
])
def test_incident_codes_reach_retry_policy_without_interpreting_messages(tmp_path, code, klass, action):
    target = incidents.Target(file="storyboard/storyboard.yaml", scene="S01")
    with pytest.raises(incidents.IncidentError) as raised:
        raise incidents.validation_error("produce", code, target, "needs_asset; timed out", klass=klass)
    failure = incidents.exception_incident(raised.value, revision="001", station="produce")
    assert failure.code == code and failure.target == target
    if klass in {"transient", "deterministic_data"}:
        incidents.record_attempt(tmp_path, "topic", failure, "failed")
    assert incidents.decide(tmp_path, "topic", failure).action == action


@pytest.mark.parametrize("code", ["needs_asset.credit_card", "needs_asset.missing", "needs_asset.visual_exhausted"])
def test_asset_route_uses_the_code_and_scene(tmp_path, code):
    from types import SimpleNamespace

    layout = SimpleNamespace(artifact_root=tmp_path, manifest=SimpleNamespace(active_revision="001"))
    target = incidents.Target(file="storyboard/storyboard.yaml", scene="S01")
    with pytest.raises(incidents.IncidentError) as raised:
        raise incidents.validation_error("storyboard_design", code, target, "render check failed")
    failure = incidents.exception_incident(raised.value, revision="001", station="storyboard_design")
    result = repair_service._detect_needs_asset(layout, failure)
    assert result["scenes"] == ["S01"]
    assert result["credit_card"] is (code == "needs_asset.credit_card")
