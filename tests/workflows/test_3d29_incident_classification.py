from dataclasses import replace
from pathlib import Path

import pytest
from typer.testing import CliRunner

from healthvideo.cli import app
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.workflows import audit, doctor_questions, holds, incidents
from healthvideo.workflows import repair_service as repair
from tests.helpers import create_v2_project_fixture


@pytest.fixture
def captured():
    return read_yaml(Path(__file__).parents[1] / "fixtures/3d29/repair-incidents.yaml")


@pytest.fixture
def project(tmp_path):
    path = create_v2_project_fixture(tmp_path / "projects")
    return path.name, repair.resolve_project_layout(path)


def test_editorial_incident_uses_content_ladder(tmp_path, project, captured, monkeypatch):
    slug, layout = project
    failure = incidents.incident_from_data(captured["editorial"])
    incidents.write_blocked(tmp_path / "topics/logs" / slug / "blocked.txt", failure.message, failure)
    routed = []

    def recover(*args, failure, **kwargs):
        routed.append(failure)
        return "retry_requested"

    monkeypatch.setattr(repair, "_recover_doctor_answer", recover)
    result = repair.escalate_review_budget_exhausted(tmp_path, slug, layout.project_dir,
                                                    detail=failure.message)
    assert result == {"recovered": True}
    assert [item.klass for item in routed] == ["content_quality"]


@pytest.mark.parametrize(("case", "expected"), [
    ("budget", "content_quality"), ("hold", "content_quality"),
    ("presentation_limit", "content_quality"), ("editorial_stop", "content_quality"),
    ("requires_doctor_reopen", "content_quality"), ("missing_location", "doctor_decision"),
    ("pin", "doctor_decision"), ("gate", "doctor_decision"),
    ("account", "doctor_decision"), ("safety", "doctor_decision"),
    ("technical", "code_defect"),
])
def test_supervisor_routes_procedure_and_medical_differently(
    tmp_path, project, captured, monkeypatch, case, expected,
):
    slug, layout = project
    failure = incidents.incident_from_data(captured["editorial"])
    record = {}
    if case != "budget":
        failure = replace(failure, code={
            "editorial_stop": "script_review.editorial_stop",
            "missing_location": "medical_revision.missing_location",
        }.get(case, "workflow.unhandled"))
    if case == "hold":
        record["diagnosis"] = {"action": "hold"}
    elif case == "presentation_limit":
        record["attention_reason"] = repair._PRESENTATION_LIMIT_REASON
    elif case == "requires_doctor_reopen":
        record["delegation"] = {"requires_doctor_reopen": True}
    elif case in {"pin", "gate", "account", "safety"}:
        record["diagnosis"] = {"requires_doctor": case}
    routed = []
    monkeypatch.setattr(repair, "_blocked_incident", lambda *args: failure)
    monkeypatch.setattr(repair, "_detect_needs_asset", lambda *args: None)
    monkeypatch.setattr(repair.auto_resolution, "auto_resolve",
                        lambda root, slug, incident, **_: routed.append(incident)
                        or repair.auto_resolution.Resolution())
    repair._escalate_to_supervisor(tmp_path, slug, layout, reason=failure.message,
                                  detail=failure.message, record=record, skip_playbook=True)
    assert [item.klass for item in routed] == [expected]


@pytest.mark.parametrize(("source", "expected"), [
    ("validation", "code_defect"), ("asset", "content_quality"),
])
def test_escalations_for_exhausted_repair(source, expected, captured):
    failure = incidents.incident_from_data(captured[source])
    if source == "validation":
        result = repair._validation_escalation(failure, failure.station, failure.message, "val", 1)
    else:
        result = repair._needs_asset_escalation(failure, "asset", 1)
    assert result.input_hash != failure.input_hash
    assert result.klass == expected


def test_release_rebuilds_missing_incident_only_for_recorded_answer(tmp_path, project, captured):
    slug, layout = project
    answer = captured["answer"]
    detail = "Kết quả nghe thử đã được bác sĩ xác nhận."
    question_id = answer["id"]
    rebuilt = repair._blocked_incident(tmp_path, slug, layout, detail)
    write_yaml_atomic(doctor_questions.history_path(tmp_path, slug), {"entries": [answer]})
    assert repair._doctor_release(tmp_path, slug, layout, question_id, detail)
    assert incidents.incident_by_key(tmp_path, slug, rebuilt.key()).klass == "doctor_decision"
    assert [row["outcome"] for row in incidents.attempts_for(tmp_path, slug, rebuilt.key())] == [
        f"doctor:{question_id}",
    ]
    assert not repair._doctor_release(tmp_path, slug, layout, question_id, detail)


def test_manual_release_keeps_procedure_class(tmp_path, project, captured):
    slug, layout = project
    failure = incidents.incident_from_data(captured["editorial"])
    incidents.write_blocked(tmp_path / "topics/logs" / slug / "blocked.txt", failure.message, failure)
    assert repair._doctor_release(tmp_path, slug, layout, "manual-retry", failure.message)
    assert incidents.incident_by_key(tmp_path, slug, failure.key()).klass == "content_quality"


def test_reclassify_cli_defaults_to_dry_run_preserves_journal_and_is_idempotent(tmp_path, captured):
    slug = "demo"
    budget = captured["budget_row"]
    source = budget["incident"]
    write_yaml_atomic(tmp_path / "projects" / slug / "project.yaml", {
        "active_revision": source["revision"], "state": "production_in_progress",
    })
    valid_source = {**source, "code": "tts_qa"}
    valid_key = incidents.incident_from_data(valid_source).key()
    valid = {**budget, "key": valid_key, "incident": valid_source, "attempts": []}
    path = holds.path_for(tmp_path, slug)
    # Legacy journal import must also retain the attempt history.
    legacy = path.with_name("incidents.yaml")
    write_yaml_atomic(legacy, {"version": 1, "incidents": [budget, valid]})
    original = legacy.read_bytes()
    cli = CliRunner()
    args = ["incidents", "reclassify", "--root", str(tmp_path)]
    preview = cli.invoke(app, args)
    assert preview.exit_code == 0, preview.output
    assert "review_budget.exhausted.product" in preview.output
    assert not path.exists()
    applied = cli.invoke(app, [*args, "--apply"])
    assert applied.exit_code == 0, applied.output
    row, remaining = holds.read(path, "journal")["incidents"]
    assert row["key"] == budget["key"]
    assert row["incident"]["klass"] == "content_quality"
    assert row["attempts"] == budget["attempts"]
    assert row["releases"] == budget["releases"]
    assert remaining == valid
    assert legacy.read_bytes() == original
    trace, = row["reclassifications"]
    assert trace["old_klass"] == "doctor_decision"
    assert trace["reason"] and trace["at"]
    assert trace["previous_decision"] == budget["decision"]
    assert audit.CODE_INVALID_DOCTOR_DECISION not in audit.audit_root(tmp_path).to_dict()["by_code"]
    before = path.read_bytes()
    assert cli.invoke(app, [*args, "--apply"]).exit_code == 0
    assert path.read_bytes() == before


def test_reclassification_trace_survives_clearing_hold(tmp_path, project, captured):
    slug, _ = project
    path = holds.path_for(tmp_path, slug)
    failure = incidents.incident_from_data(captured["editorial"])
    incidents.write_blocked(path.with_name("blocked.txt"), failure.message, failure)
    change, = incidents.reclassify_doctor_incidents(tmp_path, dry_run=False)
    assert change["source"] == "block"
    assert change["old_klass"] == "doctor_decision"
    assert holds.read(path, "block")["incident"]["klass"] == "content_quality"
    holds.clear_block(tmp_path, slug)
    assert holds.read(path, "incident_reclassifications") == [change]
