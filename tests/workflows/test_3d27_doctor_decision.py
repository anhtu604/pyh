"""Tests for 3D.27 Item 1: reclassify process stops out of doctor_decision + audit invariant."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.storage.files import canonical_json_hash, read_yaml, write_yaml_atomic
from healthvideo.workflows import (
    audit,
    doctor_questions,
    holds,
    incidents,
    product_review,
    review_budget,
    rework,
    runner,
    script_review,
    visual_review,
)
from tests.helpers import create_v2_project_fixture

FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "3d27_item1"
NOW = datetime(2026, 12, 6, 12, 0, 0, tzinfo=UTC)


def _load_fixture(name: str) -> dict[str, Any]:
    return read_yaml(FIXTURE_DIR / name)


def _seed_project(
    root: Path,
    slug: str,
    *,
    revision: str = "001",
    state: str = WorkflowState.PRODUCTION_IN_PROGRESS.value,
) -> Path:
    project_dir = root / "projects" / slug
    (project_dir / "revisions" / revision / "script").mkdir(parents=True, exist_ok=True)
    (project_dir / "revisions" / revision / "reviews").mkdir(parents=True, exist_ok=True)
    write_yaml_atomic(
        project_dir / "project.yaml",
        {
            "schema_version": "2.0",
            "slug": slug,
            "language": "vi",
            "content_profile": "explain_first_v1",
            "state": state,
            "active_revision": revision,
        },
    )
    (root / "topics" / "logs" / slug).mkdir(parents=True, exist_ok=True)
    return project_dir


# ---------------------------------------------------------------------------
# 1. doctor_questions mapping helpers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("code", "expected_kind"),
    [
        ("pronunciation", "pronunciation"),
        ("tts_qa", "tts_qa"),
        ("medical_content", "medical_content"),
        ("feedback_clarification", "feedback_clarification"),
        ("medical_revision.missing_location", "feedback_clarification"),
        ("medical_feedback.missing_location", "feedback_clarification"),
    ],
)
def test_doctor_question_kind_for_valid_codes(code: str, expected_kind: str) -> None:
    inc = incidents.Incident("001", "09", code, incidents.Target(), "h", "doctor_decision")
    assert doctor_questions.doctor_question_kind_for_incident(inc) == expected_kind
    assert doctor_questions.can_create_valid_question(inc) is True

    inc_dict = {"revision": "001", "station": "09", "code": code, "klass": "doctor_decision"}
    assert doctor_questions.doctor_question_kind_for_incident(inc_dict) == expected_kind
    assert doctor_questions.can_create_valid_question(inc_dict) is True


def test_doctor_question_kind_resolves_legacy_codes() -> None:
    valid_via_details = incidents.Incident(
        "001",
        "produce",
        "legacy:some custom text",
        incidents.Target(),
        "h",
        "doctor_decision",
        details={"legacy_code": "tts_qa"},
    )
    assert doctor_questions.doctor_question_kind_for_incident(valid_via_details) == "tts_qa"
    assert doctor_questions.can_create_valid_question(valid_via_details) is True

    valid_dict_via_text = {
        "code": "legacy:whisper tts qa blocked before render; chờ bác sĩ",
        "klass": "doctor_decision",
        "details": None,
    }
    assert doctor_questions.doctor_question_kind_for_incident(valid_dict_via_text) == "tts_qa"
    assert doctor_questions.can_create_valid_question(valid_dict_via_text) is True

    valid_missing_loc = {
        "code": "legacy:góp ý y khoa chưa có vị trí: cần sửa",
        "klass": "doctor_decision",
    }
    assert (
        doctor_questions.doctor_question_kind_for_incident(valid_missing_loc)
        == "feedback_clarification"
    )
    assert doctor_questions.can_create_valid_question(valid_missing_loc) is True

    invalid_legacy_budget = {
        "code": "legacy:duyệt sản phẩm lỗi: review budget exhausted: product; 3/3",
        "klass": "doctor_decision",
    }
    assert doctor_questions.doctor_question_kind_for_incident(invalid_legacy_budget) is None
    assert doctor_questions.can_create_valid_question(invalid_legacy_budget) is False


@pytest.mark.parametrize(
    "code",
    [
        "product_review.editorial_stop",
        "product_review.outside_scope",
        "script_review.editorial_stop",
        "visual_review.editorial_stop",
        "review_budget.exhausted.script",
        "review_budget.exhausted.visual",
        "review_budget.exhausted.product",
        "needs_new_visual.exhausted",
        "needs_new_visual.unavailable",
        "decision.agent_loop",
        "case_conference",
        "",
    ],
)
def test_process_stop_codes_cannot_create_valid_doctor_question(code: str) -> None:
    inc = incidents.Incident("001", "product_review", code, incidents.Target(), "h", "doctor_decision")
    assert doctor_questions.doctor_question_kind_for_incident(inc) is None
    assert doctor_questions.can_create_valid_question(inc) is False
    assert doctor_questions.can_create_valid_question({"code": code, "klass": "doctor_decision"}) is False


# ---------------------------------------------------------------------------
# 2. Live-fixture-backed process stop reclassifications -> content_quality
# ---------------------------------------------------------------------------


def test_product_review_outside_scope_and_editorial_stop_emit_content_quality(tmp_path: Path) -> None:
    fixture = _load_fixture("pyh001_outside_scope_stall.yaml")
    proj_meta = fixture["project"]
    project = _seed_project(
        tmp_path,
        proj_meta["slug"],
        revision=proj_meta["active_revision"],
        state=proj_meta["state"],
    )
    rev = project / "revisions" / proj_meta["active_revision"]
    render_manifest = rev / product_review.RENDER_MANIFEST
    render_manifest.parent.mkdir(parents=True, exist_ok=True)
    render_manifest.write_text(json.dumps({"version": 4}), encoding="utf-8")
    render_sha = product_review.render_hash(project)
    product_review.hold(rev, render_sha)

    round_one = {**fixture["product_review_round"], "render_sha256": render_sha}
    write_yaml_atomic(rev / product_review.LOG, {"version": 1, "rounds": [round_one]})

    with pytest.raises(incidents.ValidationIncidentError) as exc_outside:
        product_review.next_product_action(project, root=tmp_path)
    assert exc_outside.value.incident.code == "product_review.outside_scope"
    assert exc_outside.value.incident.klass == "content_quality"

    # Also check product_review.editorial_stop when >= MAX_REVIEWS rounds exist with fixable issues.
    fixable_round = {
        **round_one,
        "issues": [
            {
                "at": "S02",
                "criterion": "hinh_ro",
                "kind": "defect",
                "problem": "Nhãn nhỏ.",
                "fix": "Tăng cỡ chữ.",
                "fixable": True,
                "issue_id": "PR4-99",
            }
        ],
    }
    rounds = [{**fixable_round, "round": idx + 1} for idx in range(product_review.MAX_REVIEWS)]
    write_yaml_atomic(rev / product_review.LOG, {"version": 1, "rounds": rounds})

    with pytest.raises(incidents.ValidationIncidentError) as exc_stop:
        product_review.next_product_action(project, root=tmp_path)
    assert exc_stop.value.incident.code == "product_review.editorial_stop"
    assert exc_stop.value.incident.klass == "content_quality"


def test_review_budget_exhausted_from_pyh004_fixture_emits_content_quality(tmp_path: Path) -> None:
    fixture = _load_fixture("pyh004_review_budget_stall.yaml")
    proj_meta = fixture["project"]
    project = _seed_project(
        tmp_path,
        proj_meta["slug"],
        revision=proj_meta["active_revision"],
        state=proj_meta["state"],
    )
    rev = project / "revisions" / proj_meta["active_revision"]
    write_yaml_atomic(rev / review_budget.LEDGER, fixture["review_budget"])

    with pytest.raises(review_budget.ReviewBudgetExhausted) as exc_info:
        review_budget.require_available(rev, "product")
    inc = exc_info.value.incident
    assert inc.code == "review_budget.exhausted.product"
    assert inc.klass == "content_quality"


def test_script_review_editorial_stop_emits_content_quality(tmp_path: Path) -> None:
    project = create_v2_project_fixture(tmp_path / "projects", state=WorkflowState.DRAFT_READY)
    rev = project / "revisions/001"
    current_hash = script_review.script_hash(project)
    bad_round = {
        "round": 1,
        "script_sha256": current_hash,
        "passed": False,
        "scores": dict.fromkeys(script_review.CRITERIA, 6),
        "issues": [
            {
                "line": "L01",
                "criterion": "giong_nguoi_that",
                "problem": "Cứng.",
                "fix": "Viết tự nhiên.",
                "issue_id": "SR1-01",
            }
        ],
    }
    rounds = [{**bad_round, "round": i + 1} for i in range(script_review.MAX_REVIEWS)]
    write_yaml_atomic(
        rev / script_review.LOG,
        {"version": 1, "cycles": script_review.MAX_CYCLES, "cycle_start": 0, "rounds": rounds},
    )

    with pytest.raises(incidents.ValidationIncidentError) as exc_info:
        script_review.next_script_action(project, root=tmp_path)
    assert exc_info.value.incident.code == "script_review.editorial_stop"
    assert exc_info.value.incident.klass == "content_quality"


def test_rework_check_storyboard_editorial_stop_emits_content_quality(tmp_path: Path) -> None:
    project = create_v2_project_fixture(tmp_path / "projects", state=WorkflowState.DRAFT_READY)
    with pytest.raises(incidents.ValidationIncidentError) as exc_info:
        rework.check_storyboard(
            project,
            {},
            plan={"still_open_rounds": 2, "snapshot": {}, "scope": {}},
        )
    assert exc_info.value.incident.code == "visual_review.editorial_stop"
    assert exc_info.value.incident.klass == "content_quality"


def test_visual_review_needs_new_visual_unavailable_emits_content_quality(tmp_path: Path) -> None:
    project = create_v2_project_fixture(tmp_path / "projects", state=WorkflowState.DRAFT_READY)
    product_round = {"round": 1, "render_sha256": "a" * 64}
    issues = [{"at": "S01", "fix": "Tạo hình mới"}]
    with pytest.raises(incidents.ValidationIncidentError) as exc_info:
        visual_review.reopen_product_visuals(project, product_round, issues, write=False)
    assert exc_info.value.incident.code == "needs_new_visual.unavailable"
    assert exc_info.value.incident.klass == "content_quality"


def test_agent_loop_incidents_route_without_invalid_doctor_question(tmp_path: Path) -> None:
    slug = "loop-demo"
    base_ts = NOW - timedelta(minutes=10)
    entries = [
        {
            "at": (base_ts + timedelta(seconds=i)).isoformat(),
            "revision": "001",
            "step": "revise_product",
            "owner_role": "editor",
            "scenes": ["S02"],
            "issues": ["PR1-01"],
            "outcome": "no_change",
            "rejection": "Chưa sửa được tệp đích.",
        }
        for i in range(incidents.AGENT_LOOP_LIMIT)
    ]
    write_yaml_atomic(runner.fix_ledger_path(tmp_path, slug), {"version": 1, "entries": entries})
    no_change_inc = incidents.repeated_no_change_fix(tmp_path, slug, "001", "revise_product")
    assert no_change_inc is not None
    assert no_change_inc.code == incidents.AGENT_LOOP_CODE
    assert doctor_questions.can_create_valid_question(no_change_inc) is False

    slug2 = "fault-loop-demo"
    failure = incidents.Incident(
        "001",
        "storyboard_design",
        "agent.validation.storyboard",
        incidents.Target(scene="S01"),
        "",
        "deterministic_data",
        "Cảnh S01 thiếu nhãn.",
    )
    for turn in range(incidents.AGENT_LOOP_LIMIT):
        incidents._record_attempt_at(
            tmp_path,
            slug2,
            incidents.Incident(
                failure.revision,
                failure.station,
                failure.code,
                failure.target,
                f"ih-{turn}",
                failure.klass,
                failure.message,
            ),
            "validation_rejected",
            base_ts + timedelta(seconds=turn),
        )
    fault_inc = incidents.repeated_agent_fault(tmp_path, slug2, "001", "storyboard_design")
    assert fault_inc is not None
    assert fault_inc.code == incidents.AGENT_LOOP_CODE
    assert doctor_questions.can_create_valid_question(fault_inc) is False


# ---------------------------------------------------------------------------
# 3. Legacy incident reclassification & preserved real doctor decisions
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("legacy_text", "expected_code", "expected_klass"),
    [
        (
            "legacy:duyệt sản phẩm lỗi: review budget exhausted: product; 3/3; stop_and_present_to_doctor",
            "review_budget.exhausted.product",
            "content_quality",
        ),
        (
            "legacy:duyệt sản phẩm lỗi: trạm 12 chưa đạt sau các vòng sửa",
            "product_review.editorial_stop",
            "content_quality",
        ),
        (
            "legacy:duyệt sản phẩm lỗi: trạm 12 chưa đạt; lỗi vượt phạm vi thợ dựng",
            "product_review.outside_scope",
            "content_quality",
        ),
        (
            "legacy:needs_new_visual.exhausted: hết lượt tạo hình",
            "needs_new_visual.exhausted",
            "content_quality",
        ),
        (
            "legacy:góp ý y khoa chưa có vị trí: cần sửa đoạn muối",
            "medical_revision.missing_location",
            "doctor_decision",
        ),
        (
            "legacy:whisper tts qa blocked before render; chờ bác sĩ",
            "tts_qa",
            "doctor_decision",
        ),
    ],
)
def test_legacy_incident_classification(
    legacy_text: str, expected_code: str, expected_klass: str
) -> None:
    parsed = incidents.legacy_incident(legacy_text)
    assert parsed.code == expected_code
    assert parsed.klass == expected_klass


def test_real_doctor_decisions_preserve_doctor_decision_and_ask_doctor(tmp_path: Path) -> None:
    project = create_v2_project_fixture(tmp_path / "projects", state=WorkflowState.DRAFT_READY)
    missing_loc = rework._legacy_location_incident(
        project, "Sửa đoạn mở đầu nhưng không ghi ID", canonical_json_hash({"note": "x"})
    )
    assert missing_loc.code == "medical_feedback.missing_location"
    assert missing_loc.klass == "doctor_decision"
    assert doctor_questions.can_create_valid_question(missing_loc) is True
    assert incidents.decide(tmp_path, project.name, missing_loc).action == "ask_doctor"

    with pytest.raises(incidents.ValidationIncidentError) as exc_ctx:
        rework.context(project, "Góp ý chung chung không có ID dòng hay cảnh nào cả")
    assert exc_ctx.value.incident.code == "medical_revision.missing_location"
    assert exc_ctx.value.incident.klass == "doctor_decision"
    assert doctor_questions.can_create_valid_question(exc_ctx.value.incident) is True

    tts_inc = incidents.Incident(
        "001", "produce", "tts_qa", incidents.Target(file="audio/narration.wav"), "h-tts", "doctor_decision"
    )
    assert doctor_questions.can_create_valid_question(tts_inc) is True
    assert incidents.decide(tmp_path, project.name, tts_inc).action == "ask_doctor"


# ---------------------------------------------------------------------------
# 4. audit.py invariant check (_check_doctor_decision_incidents)
# ---------------------------------------------------------------------------


def test_audit_detects_pyh001_and_pyh004_invalid_doctor_decisions(tmp_path: Path) -> None:
    f1 = _load_fixture("pyh001_outside_scope_stall.yaml")
    p1 = f1["project"]
    _seed_project(tmp_path, p1["slug"], revision=p1["active_revision"], state=p1["state"])
    write_yaml_atomic(holds.path_for(tmp_path, p1["slug"]), f1["holds_legacy_stall"])

    f4 = _load_fixture("pyh004_review_budget_stall.yaml")
    p4 = f4["project"]
    _seed_project(tmp_path, p4["slug"], revision=p4["active_revision"], state=p4["state"])
    write_yaml_atomic(holds.path_for(tmp_path, p4["slug"]), f4["holds_legacy_stall"])

    report = audit.audit_root(tmp_path, now=NOW)
    inv = [v for v in report.violations if v.code == audit.CODE_INVALID_DOCTOR_DECISION]

    # PYH-001: block (product_review.outside_scope) + active 004 journal (decision.agent_loop); 003 ignored
    p1_inv = [v for v in inv if v.slug == p1["slug"]]
    assert {(v.details["source"], v.details["incident_code"]) for v in p1_inv} == {
        ("block", "product_review.outside_scope"),
        ("journal", "decision.agent_loop"),
    }

    # PYH-004: repair.diagnosis + unresolved journal (decision: null) + ask_doctor journal;
    # released (run) and skip_no_change rows must be ignored; repair.incident has no klass so ignored.
    p4_inv = [v for v in inv if v.slug == p4["slug"]]
    assert {(v.details["source"], v.details.get("incident_key") or v.details["incident_code"]) for v in p4_inv} == {
        ("repair.diagnosis", "review_budget.exhausted.product"),
        ("journal", "a0dbe1a0ac141fab78b749b2c9fefc548c253efd3b07d5b65036ac997acab722"),
        ("journal", "9602f05bed000000000000000000000000000000000000000000000000000000"),
    }

    # Deterministic keys across repeated runs
    report2 = audit.audit_root(tmp_path, now=NOW)
    assert [v.key() for v in report.violations] == [v.key() for v in report2.violations]


def test_audit_detects_production_and_repair_incident_and_accepts_valid_doctor_decisions(
    tmp_path: Path,
) -> None:
    # Bad project: production.incident + repair.incident with invalid doctor_decision
    _seed_project(tmp_path, "proj-bad-holds", revision="002", state="production_in_progress")
    write_yaml_atomic(
        holds.path_for(tmp_path, "proj-bad-holds"),
        {
            "version": 1,
            "production": {
                "reason": "needs_new_visual.unavailable",
                "incident": {
                    "revision": "002",
                    "station": "visual_review",
                    "code": "needs_new_visual.unavailable",
                    "klass": "doctor_decision",
                },
            },
            "repair": {
                "revision": "002",
                "phase": "needs_attention",
                "incident": {
                    "revision": "002",
                    "station": "script_review",
                    "code": "script_review.editorial_stop",
                    "klass": "doctor_decision",
                },
            },
        },
    )

    # Terminal project should be skipped
    _seed_project(tmp_path, "proj-terminal", revision="001", state=WorkflowState.PACKAGED.value)
    write_yaml_atomic(
        holds.path_for(tmp_path, "proj-terminal"),
        {
            "version": 1,
            "block": {
                "reason": "old",
                "incident": {
                    "revision": "001",
                    "station": "product_review",
                    "code": "product_review.outside_scope",
                    "klass": "doctor_decision",
                },
            },
        },
    )

    # Clean project: valid doctor_decision codes + content_quality process stop
    _seed_project(tmp_path, "proj-valid", revision="001", state="production_in_progress")
    write_yaml_atomic(
        holds.path_for(tmp_path, "proj-valid"),
        {
            "version": 1,
            "block": {
                "reason": "outside scope",
                "incident": {
                    "revision": "001",
                    "station": "product_review",
                    "code": "product_review.outside_scope",
                    "klass": "content_quality",
                },
            },
            "production": {
                "reason": "tts",
                "incident": {
                    "revision": "001",
                    "station": "produce",
                    "code": "tts_qa",
                    "klass": "doctor_decision",
                },
            },
            "journal": {
                "version": 1,
                "incidents": [
                    {
                        "key": "valid-missing-loc",
                        "attempts": [],
                        "releases": [],
                        "decision": {"action": "ask_doctor"},
                        "incident": {
                            "revision": "001",
                            "station": "revise_medical",
                            "code": "medical_revision.missing_location",
                            "klass": "doctor_decision",
                        },
                    },
                    {
                        "key": "valid-legacy-tts",
                        "attempts": [],
                        "releases": [],
                        "decision": None,
                        "incident": {
                            "revision": "001",
                            "station": "produce",
                            "code": "legacy:whisper tts qa blocked before render",
                            "klass": "doctor_decision",
                        },
                    },
                ],
            },
        },
    )

    report = audit.audit_root(tmp_path, now=NOW)
    inv = [v for v in report.violations if v.code == audit.CODE_INVALID_DOCTOR_DECISION]
    assert {(v.slug, v.details["source"], v.details["incident_code"]) for v in inv} == {
        ("proj-bad-holds", "production", "needs_new_visual.unavailable"),
        ("proj-bad-holds", "repair.incident", "script_review.editorial_stop"),
    }
