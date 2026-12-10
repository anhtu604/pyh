"""Regression tests for 3D.48: R5 presentation scope union, budget counting, and dev-ticket reconciliation."""

from __future__ import annotations

import json
import shutil
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

from healthvideo import agents
from healthvideo.domain.gate_review import GateApprovalRecord, GateKind
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.domain.queue import QueueEntry
from healthvideo.storage.files import read_yaml, sha256_file, write_yaml_atomic
from healthvideo.storage.queue import add_to_queue
from healthvideo.workflows import (
    audit,
    auto_resolution,
    decision,
    dev_loop,
    gate_review,
    holds,
    incidents,
    product_review,
    repair_service,
    runner,
    storyboard_design,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures/3d48"
SLUG = "hoc-xuong-ca-nuot-ngay-nam-com-to-cach-chua-meo-hay-tu-day-x"
REVISION = "002"
TICKET_ID = f"{SLUG}-63bc60dff4e0"
NOW = datetime(2026, 12, 10, 1, 0, 0, tzinfo=UTC)


def _seed_002_project(
    root: Path,
    *,
    state: WorkflowState = WorkflowState.PRODUCTION_IN_PROGRESS,
    with_product_round_s08: bool = False,
    s08_fixable: bool = True,
) -> tuple[Path, Path]:
    add_to_queue(
        root,
        QueueEntry(
            slug=SLUG,
            title="Hóc xương cá: đẩy xuống có phải là lấy ra?",
            question="Nắm cơm ấy lấy xương ra hay làm xương cắm sâu hơn?",
            added=date(2026, 12, 5),
        ),
    )
    project = root / "projects" / SLUG
    rev = project / "revisions" / REVISION
    rev.mkdir(parents=True, exist_ok=True)
    manifest_payload: dict[str, Any] = {
        "schema_version": "2.0",
        "slug": SLUG,
        "language": "vi",
        "content_profile": "explain_first_v1",
        "active_revision": REVISION,
        "state": state.value,
    }
    if state is WorkflowState.NEEDS_PRODUCTION_REVISION:
        manifest_payload["side_state"] = {
            "type": WorkflowState.NEEDS_PRODUCTION_REVISION.value,
            "resume_state": WorkflowState.PRODUCTION_IN_PROGRESS.value,
            "reason_code": "product_review_failed",
            "entered_at": NOW.isoformat(),
        }
    write_yaml_atomic(project / "project.yaml", manifest_payload)
    (rev / "storyboard").mkdir(parents=True, exist_ok=True)
    (rev / "script").mkdir(parents=True, exist_ok=True)
    (rev / "assets").mkdir(parents=True, exist_ok=True)
    (rev / "evidence").mkdir(parents=True, exist_ok=True)
    shutil.copy2(FIXTURES / "storyboard.yaml", rev / "storyboard/storyboard.yaml")
    shutil.copy2(FIXTURES / "script.yaml", rev / "script/script.yaml")
    shutil.copy2(FIXTURES / "asset-manifest.yaml", rev / "assets/asset-manifest.yaml")
    write_yaml_atomic(
        rev / "evidence/ledger.yaml",
        {
            "schema_version": "1.0",
            "claims": [
                {"id": "P01", "text": "Dừng ăn, không móc họng, đi khám khi cần.", "sources": ["S01"]},
                {"id": "M04", "text": "Nuốt cơm có thể làm xương cắm sâu hơn.", "sources": ["S01"]},
                {"id": "C01", "text": "Mốc 2 giờ và tối đa 6 giờ để nội soi cấp cứu.", "sources": ["S01"]},
            ],
            "records": [{"id": "S01", "title": "ESGE Guideline", "url": "https://example.org/esge"}],
        },
    )
    write_yaml_atomic(rev / "workflow/standards.yaml", {"quality_standard": {"profile": "r5_v1"}})
    if state in {
        WorkflowState.MEDICALLY_APPROVED,
        WorkflowState.PRODUCTION_IN_PROGRESS,
        WorkflowState.NEEDS_PRODUCTION_REVISION,
    }:
        med_hashes = gate_review.hash_reviewed_artifacts(
            gate_review.medical_reviewed_paths(rev),
            hash_scheme="used_spoken_v2",
            revision_root=rev,
        )
        med_record = GateApprovalRecord(
            kind=GateKind.MEDICAL,
            reviewer="doctor",
            reviewed_at=datetime(2026, 12, 5, 10, 0, 0, tzinfo=UTC),
            artifact_hashes=med_hashes,
            hash_scheme="used_spoken_v2",
            note="Đã duyệt y khoa rev 002.",
        )
        write_yaml_atomic(
            rev / gate_review.MEDICAL_APPROVAL_ARTIFACT,
            med_record.model_dump(mode="json"),
        )

    if with_product_round_s08:
        (rev / "renders").mkdir(parents=True, exist_ok=True)
        (rev / product_review.RENDER_MANIFEST).write_text(
            json.dumps({"version": 1, "input_hash": "1" * 64}),
            encoding="utf-8",
        )
        (rev / "renders/video.mp4").write_bytes(b"mp4-placeholder")
        render_sha = product_review.render_hash(project)
        write_yaml_atomic(
            rev / product_review.LOG,
            {
                "version": 1,
                "submitted": 0,
                "rounds": [
                    {
                        "round": 1,
                        "render_sha256": render_sha,
                        "passed": False,
                        "scores": {**dict.fromkeys(product_review.CRITERIA, 8), "hinh_ro": 6},
                        "summary": "S08 cần điều chỉnh bố cục sơ đồ.",
                        "issues": [
                            {
                                "issue_id": "PR1-01",
                                "at": "S08",
                                "criterion": "hinh_ro",
                                "kind": "defect",
                                "problem": "Bố cục nhãn ở S08 cần rõ hơn.",
                                "fix": "Tách nhãn rõ hơn trong cảnh S08.",
                                "fixable": s08_fixable,
                                "edits": [],
                            }
                        ],
                        "snapshot": {
                            f"projects/{SLUG}/revisions/{REVISION}/storyboard/storyboard.yaml": (
                                (rev / "storyboard/storyboard.yaml").read_text(encoding="utf-8")
                            )
                        },
                    }
                ],
            },
        )
    return project, rev


def _seed_live_002_stuck_state(root: Path) -> tuple[Path, Path]:
    project, rev = _seed_002_project(root, state=WorkflowState.PRODUCTION_IN_PROGRESS)
    logs = root / "topics/logs" / SLUG
    logs.mkdir(parents=True, exist_ok=True)
    shutil.copy2(FIXTURES / "holds-repair-awaiting-dev.yaml", logs / holds.FILE)
    shutil.copy2(
        FIXTURES / "diag-eb985d986d190f7490e67f1e.yaml",
        logs / "diag-eb985d986d190f7490e67f1e.yaml",
    )
    tickets_dir = root / "topics/dev-tickets"
    tickets_dir.mkdir(parents=True, exist_ok=True)
    ticket_data = read_yaml(FIXTURES / "ticket-63bc60dff4e0.yaml")
    # Sync target_sha256 to our trimmed fixture storyboard so Gap-1 target_file_changed does not fire prematurely.
    ticket_data["target_sha256"] = sha256_file(rev / "storyboard/storyboard.yaml")
    write_yaml_atomic(tickets_dir / f"{TICKET_ID}.yaml", ticket_data)
    (logs / "blocked.txt").write_text(
        str(read_yaml(FIXTURES / "holds-repair-awaiting-dev.yaml")["block"]["reason"]),
        encoding="utf-8",
    )
    return project, rev


def _r5_contract_incident(
    revision: str,
    scene: str,
    *,
    shot: str | None = None,
    rule: str = "r5.placeholder_action",
    input_hash: str = "a" * 64,
) -> incidents.Incident:
    shot_id = shot or f"{scene}_SH01"
    msg_body = (
        f"action giữ chỗ máy sinh (actor='khung_hinh_dan_chuyen', compartment='canh_{scene}_1', "
        f"change='chuyen_nhip_y_1', outcome='lam_ro_y_chinh_1'); thay bằng chủ thể, vùng/bộ phận, "
        f"biến đổi và kết quả hình ảnh cụ thể bám sát lời đọc cảnh {scene}"
    )
    return incidents.Incident(
        revision=revision,
        station="storyboard_design",
        code="r5.presentation",
        target=incidents.Target(file="storyboard/storyboard.yaml", scene=scene, shot=shot_id),
        input_hash=input_hash,
        klass="deterministic_data",
        message=(
            "R5 storyboard contract failed:\n"
            f"Scene {scene} shot {shot_id} frame [0,199): {msg_body}; owner=storyboard_director"
        ),
        details={
            "findings": [
                {
                    "scenes": [scene],
                    "shot": shot_id,
                    "rule": rule,
                    "message": msg_body,
                }
            ]
        },
    )


# ===========================================================================
# Test 1 (Root cause A): Union critic scenes (S08) + R5 contract scenes (S01, S30)
# ===========================================================================


def test_1_presentation_scope_unions_r5_contract_s01_s30_with_critic_s08(tmp_path: Path) -> None:
    project, rev = _seed_002_project(
        tmp_path,
        state=WorkflowState.PRODUCTION_IN_PROGRESS,
        with_product_round_s08=True,
        s08_fixable=True,
    )

    # 1a. Shared R5 contract check reuses validate_r5_contract and finds S01 + S30 (S08 is clean)
    findings = storyboard_design.r5_contract_findings(rev)
    assert storyboard_design.r5_contract_scenes(findings) == ["S01", "S30"]

    # 1b. Normal revise_product brief, allowed scope, and incremental context all union S01, S08, S30
    notes = product_review.revision_notes(project)
    assert "S01, S08, S30" in notes
    assert "action giữ chỗ máy sinh" in notes
    assert "ReferenceDistribution" in notes

    allowed_scenes, allows_whole = runner._allowed_revise_product_scope(tmp_path, project)
    assert allowed_scenes == {"S01", "S08", "S30"}
    assert allows_whole is False

    inc_ctx = product_review.incremental_context(project, writer=True)
    assert "S01, S08, S30" in inc_ctx
    assert "action giữ chỗ máy sinh" in inc_ctx

    # Verify checkpoint preserves S01, S08, S30 in allowed scope even after R5 errors are fixed mid-turn!
    before_files = product_review.repair_files(project)
    product_review.save_repair_checkpoint(project, before_files)
    sb_path = rev / "storyboard/storyboard.yaml"
    sb_data = read_yaml(sb_path)
    for scene in sb_data["scenes"]:
        if scene["id"] in {"S01", "S30"}:
            for idx, shot in enumerate(scene["shots"], start=1):
                for act in shot["actions"]:
                    act["actor"] = "nguoi_benh"
                    act["compartment"] = "thuc_quan"
                    act["change"] = "quan_sat"
                    act["outcome"] = f"nhan_biet_xu_tri_{idx}"
                if shot["component"] == "ReferenceDistribution":
                    shot["component"] = "TakeawayCard"
                    shot["text_windows"] = [
                        {
                            "kind": "takeaway",
                            "text": "Nội soi kịp thời 2–6 giờ",
                            "start": shot["start"],
                            "end": shot["end"],
                            "claim_ids": ["C01"],
                            "exception_reason": None,
                        }
                    ]
        elif scene["id"] == "S08":
            scene["on_screen_text"] = "Đẩy cơm không lấy xương ra"
    write_yaml_atomic(sb_path, sb_data)
    assert storyboard_design.r5_contract_findings(rev) == []
    post_fix_allowed, _ = runner._allowed_revise_product_scope(tmp_path, project)
    assert post_fix_allowed == {"S01", "S08", "S30"}
    # Restore original storyboard and clear checkpoint for subsequent assertions in this test
    product_review.clear_repair_checkpoint(project)
    sb_path.write_bytes(
        before_files[f"projects/{SLUG}/revisions/{REVISION}/storyboard/storyboard.yaml"]
    )

    # 1c. repair_service._product_review_presentation_plan (non-fixable critic issue on S08)
    project_revise, _ = _seed_002_project(
        tmp_path / "delegated",
        state=WorkflowState.NEEDS_PRODUCTION_REVISION,
        with_product_round_s08=True,
        s08_fixable=False,
    )
    layout_revise = repair_service.resolve_project_layout(project_revise)
    stop_inc = incidents.Incident(
        revision=REVISION,
        station="product_review",
        code="product_review.outside_scope",
        target=incidents.Target(file=product_review.LOG),
        input_hash="1" * 64,
        klass="content_quality",
        message="Trạm 12 chưa đạt; lỗi vượt phạm vi thợ dựng.",
    )
    plan_res = repair_service._product_review_presentation_plan(layout_revise, stop_inc)
    assert plan_res is not None
    diag, _sig = plan_res
    assert diag.delegate_role == "storyboard_director"
    assert diag.scenes == ["S01", "S08", "S30"]
    assert "S01" in diag.brief and "S08" in diag.brief and "S30" in diag.brief
    assert "action giữ chỗ máy sinh" in diag.brief

    # 1d. auto_resolution._owner_plan for S08 also unions S01, S08, S30 with R5 contract errors
    layout_prod = repair_service.resolve_project_layout(project)
    owner_plan = auto_resolution._owner_plan(
        layout_prod,
        incidents.Incident(
            revision=REVISION,
            station="product_review",
            code="product_review.stuck_issue",
            target=incidents.Target(file=product_review.LOG),
            input_hash="2" * 64,
            klass="content_quality",
            message="Issue S08 vẫn mở.",
        ),
        "product",
        [{"issue_id": "PR1-01", "at": "S08", "problem": "Bố cục nhãn ở S08.", "fix": "Tách nhãn S08."}],
    )
    assert not isinstance(owner_plan, str)
    assert owner_plan.delegate_role == "storyboard_director"
    assert owner_plan.scenes == ["S01", "S08", "S30"]
    assert "action giữ chỗ máy sinh" in owner_plan.brief

    # 1e. Pre-gate storyboard_design prompt also lists grouped R5 contract findings
    entry = QueueEntry(slug=SLUG, title="PYH-002", question="Q?", added=date(2026, 12, 5))
    deps = runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda _: WorkflowState.DRAFT_READY,
        reject_note=lambda _: None,
        python_steps={},
        changed_code_paths=lambda _: [],
        invoke=lambda *a, **kw: pytest.fail("Should not invoke"),
    )
    sb_prompt = runner._build_step_prompt(tmp_path, deps, entry, project, "storyboard_design")
    assert "S01" in sb_prompt and "S30" in sb_prompt
    assert "action giữ chỗ máy sinh" in sb_prompt


# ===========================================================================
# Test 2 (Root cause B1): 3 fault groups used 2x, new scene never assigned -> still delegates
# ===========================================================================


@pytest.mark.usefixtures("fake_factory_wake")
def test_2_three_exhausted_groups_still_delegate_unassigned_r5_contract_scene(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project, _rev = _seed_002_project(tmp_path, state=WorkflowState.PRODUCTION_IN_PROGRESS)
    logs = tmp_path / "topics/logs" / SLUG
    logs.mkdir(parents=True, exist_ok=True)
    hold_path = holds.path_for(tmp_path, SLUG)

    # 3 prior fault groups have each consumed 2 attempts (total = 6) on OTHER scenes (S08, S09, S10).
    holds.write_repair(
        hold_path,
        {
            "revision": REVISION,
            "attempts": 6,
            "phase": "resolved",
            "playbook_auto_counts": {
                repair_service._PRESENTATION_RETRY: {
                    "by_fault": {"group_s08": 2, "group_s09": 2, "group_s10": 2},
                    "by_scene": {"S08": 2, "S09": 2, "S10": 2},
                    "total": 6,
                }
            },
        },
    )

    # New R5 contract failure arrives on S30 (never assigned before).
    failure = _r5_contract_incident(REVISION, "S30", input_hash="b" * 64)
    incidents.write_blocked(logs / "blocked.txt", failure.message, failure)
    monkeypatch.setattr(repair_service, "_active", lambda *a, **kw: False)

    outcome = repair_service.repair_once(tmp_path, SLUG)

    assert outcome == "retry_requested"
    assert incidents.open_tickets(tmp_path) == []
    guide = read_yaml(logs / "leader-guidance.yaml")
    assert guide["role"] == "storyboard_director"
    assert guide["step"] == "revise_product"
    assert "S30" in guide["scenes"]
    assert "action giữ chỗ máy sinh" in guide["brief"]

    act = decision.next_action(tmp_path, SLUG, now=NOW)
    assert act.kind == "run"
    assert act.step == "revise_product"
    assert act.role in {"storyboard_director", "fixer"}


# ===========================================================================
# Test 3 (Root cause B2): 6 attempts per revision exhausted -> doctor_decision / content_quality
# ===========================================================================


def test_3_six_repairs_per_revision_exhausted_opens_content_quality_not_code_defect_or_await_dev(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Case 3a: 6 local R5 contract dispatches already consumed across the revision
    root_a = tmp_path / "case_r5_contract_6"
    _seed_002_project(root_a, state=WorkflowState.PRODUCTION_IN_PROGRESS)
    logs_a = root_a / "topics/logs" / SLUG
    logs_a.mkdir(parents=True, exist_ok=True)
    for idx in range(1, 7):
        prev = _r5_contract_incident(REVISION, f"S{idx:02d}", input_hash=f"{idx:064x}")
        incidents.record_attempt(root_a, SLUG, prev, "dispatched")

    seventh = _r5_contract_incident(REVISION, "S30", input_hash="7" * 64)
    incidents.write_blocked(logs_a / "blocked.txt", seventh.message, seventh)
    monkeypatch.setattr(repair_service, "_active", lambda *a, **kw: False)

    outcome_a = repair_service.repair_once(root_a, SLUG)
    assert outcome_a != "awaiting_dev"
    assert outcome_a == "exhausted"

    open_a = incidents.open_tickets(root_a)
    assert len(open_a) == 1
    ticket_a = open_a[0]
    assert ticket_a["klass"] in {"content_quality", "doctor_decision"}
    assert ticket_a["klass"] != "code_defect"
    assert ticket_a["code"] == "auto_resolution.presentation_budget.exhausted"
    assert ticket_a["files"] == []
    assert dev_loop.is_doctor_decision_ticket(ticket_a) is True
    assert dev_loop.select_next_ticket(root_a, {"tickets": {}}, now=NOW) is None

    act_a = decision.next_action(root_a, SLUG, now=NOW)
    assert act_a.kind != "await_dev"

    rep_a = audit.audit_root(root_a, now=NOW)
    assert not any(v.code == audit.CODE_HOLD_WITHOUT_EXIT for v in rep_a.violations)
    assert not any(v.code == audit.CODE_INVALID_DOCTOR_DECISION for v in rep_a.violations)

    # Case 3b: general presentation budget (playbook_auto_counts total == 6) on Station 12 outside_scope
    root_b = tmp_path / "case_general_budget_6"
    _seed_002_project(
        root_b,
        state=WorkflowState.NEEDS_PRODUCTION_REVISION,
        with_product_round_s08=True,
        s08_fixable=False,
    )
    logs_b = root_b / "topics/logs" / SLUG
    logs_b.mkdir(parents=True, exist_ok=True)
    holds.write_repair(
        holds.path_for(root_b, SLUG),
        {
            "revision": REVISION,
            "attempts": 6,
            "phase": "resolved",
            "playbook_auto_counts": {
                repair_service._PRESENTATION_RETRY: {
                    "by_fault": {"f1": 2, "f2": 2, "f3": 2},
                    "total": 6,
                }
            },
        },
    )
    stop_inc = incidents.Incident(
        revision=REVISION,
        station="product_review",
        code="product_review.outside_scope",
        target=incidents.Target(file=product_review.LOG),
        input_hash="9" * 64,
        klass="content_quality",
        message="Trạm 12 chưa đạt; lỗi vượt phạm vi thợ dựng, cần xử lý trước khi nộp bác sĩ.",
    )
    incidents.write_blocked(logs_b / "blocked.txt", stop_inc.message, stop_inc)

    outcome_b = repair_service.repair_once(root_b, SLUG)
    assert outcome_b == "exhausted"
    open_b = incidents.open_tickets(root_b)
    assert len(open_b) == 1
    assert open_b[0]["klass"] == "content_quality"
    assert dev_loop.is_doctor_decision_ticket(open_b[0]) is True
    assert decision.next_action(root_b, SLUG, now=NOW).kind != "await_dev"


# ===========================================================================
# Test 4 (Root cause C): Replay live 002 awaiting_dev + 63bc + diag -> reconciled
# ===========================================================================


def test_4_replay_002_reconcile_and_run_queue_clear_63bc_and_delegate_storyboard_director(
    tmp_path: Path,
) -> None:
    # 4a. Direct reconciliation on exact live-002 fixture (awaiting_dev + 63bc + diag-eb985d)
    root_rec = tmp_path / "reconcile"
    _seed_live_002_stuck_state(root_rec)

    # Even read-only before reconciliation, next_action must NOT stay stuck on await_dev for 63bc!
    assert dev_loop.diag_path_for_ticket(root_rec, incidents.read_ticket(root_rec, TICKET_ID)).name == (
        "diag-eb985d986d190f7490e67f1e.yaml"
    )
    assert dev_loop.select_next_ticket(root_rec, {"tickets": {}}, now=NOW) is None
    pre_action = decision.next_action(root_rec, SLUG, now=NOW)
    assert not (pre_action.kind == "await_dev" and pre_action.ticket_id == TICKET_ID)

    rows = repair_service.reconcile_delegated_dev_tickets(root_rec, slug=SLUG)
    assert len(rows) == 1
    assert rows[0]["ticket_id"] == TICKET_ID
    assert rows[0]["action"] == "delegated"
    assert rows[0]["delegate_role"] == "storyboard_director"

    ticket_after = incidents.read_ticket(root_rec, TICKET_ID)
    assert ticket_after["status"] == "superseded"
    assert ticket_after["status"] != "open"

    hp = holds.path_for(root_rec, SLUG)
    repair_after = holds.read_repair(hp)
    assert repair_after["phase"] == "retry_requested"
    assert "dev_ticket" not in repair_after
    assert holds.read(hp, "dispatch") is None
    assert holds.block(root_rec, SLUG) is None

    guide = read_yaml(root_rec / "topics/logs" / SLUG / "leader-guidance.yaml")
    assert guide["role"] == "storyboard_director"
    assert guide["step"] == "revise_product"
    assert {"S01", "S30"} <= set(guide["scenes"])
    assert "action giữ chỗ máy sinh" in guide["brief"]

    act_after = decision.next_action(root_rec, SLUG, now=NOW)
    assert act_after.kind == "run"
    assert act_after.step == "revise_product"
    assert act_after.role == "storyboard_director"

    rep = audit.audit_root(root_rec, now=NOW)
    assert not any(v.code == audit.CODE_HOLD_WITHOUT_EXIT for v in rep.violations)

    # 4b. One run_queue(once=True) pass on a fresh copy of live-002 clears 63bc and dispatches storyboard_director
    root_q = tmp_path / "run_queue"
    project_q, _rev_q = _seed_live_002_stuck_state(root_q)
    invoked: list[dict[str, Any]] = []

    def fake_invoke(slots, prompt, *, log_dir, step, **_kwargs):
        log_dir.mkdir(parents=True, exist_ok=True)
        invoked.append({"step": step, "prompt": prompt})
        return agents.AgentResult(slots[0].cli, True, False, log_dir / "reconciled.log")

    deps = runner.RunDeps(
        create_project=lambda *_: project_q,
        read_state=lambda _: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda _: None,
        python_steps={},
        changed_code_paths=lambda _: [],
        invoke=fake_invoke,
        visual_review_pending=lambda _: False,
    )
    runner.run_queue(root_q, deps, once=True)

    assert incidents.read_ticket(root_q, TICKET_ID)["status"] == "superseded"
    assert holds.read_repair(holds.path_for(root_q, SLUG)).get("phase") != "awaiting_dev"
    assert invoked and invoked[0]["step"] == "revise_product"
    assert "S01" in invoked[0]["prompt"] and "S30" in invoked[0]["prompt"]

    # 4c. Replay live-002 when R5 contract revision budget (6/6) IS exhausted -> converts to doctor_decision
    root_ex = tmp_path / "exhausted"
    _seed_live_002_stuck_state(root_ex)
    for idx in range(1, 7):
        prev = _r5_contract_incident(REVISION, f"S{idx:02d}", input_hash=f"{idx:064x}")
        incidents.record_attempt(root_ex, SLUG, prev, "dispatched")

    rows_ex = repair_service.reconcile_delegated_dev_tickets(root_ex, slug=SLUG)
    assert len(rows_ex) == 1
    assert rows_ex[0]["action"] == "doctor_decision"
    assert incidents.read_ticket(root_ex, TICKET_ID)["status"] == "obsolete"

    dd_tid = rows_ex[0]["doctor_decision_ticket"]
    assert dd_tid
    dd_ticket = incidents.read_ticket(root_ex, dd_tid)
    assert dd_ticket["klass"] == "content_quality"
    assert dev_loop.is_doctor_decision_ticket(dd_ticket) is True
    assert holds.read_repair(holds.path_for(root_ex, SLUG))["phase"] == "needs_attention"
    assert "dev_ticket" not in holds.read_repair(holds.path_for(root_ex, SLUG))
    assert decision.next_action(root_ex, SLUG, now=NOW).kind != "await_dev"
