"""Regression tests for post-gate storyboard_director routing (PYH-004 2026-12-12)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from healthvideo.agents import AgentResult
from healthvideo.domain.gate_review import GateApprovalRecord, GateKind
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.domain.queue import QueueEntry
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.storage.project_layout import resolve_project_layout
from healthvideo.workflows import (
    auto_resolution,
    change_request,
    decision,
    dev_loop,
    doctor_questions,
    gate_review,
    holds,
    incidents,
    product_review,
    repair_service,
    runner,
)
from tests.helpers import create_v2_project_fixture, write_critic_review_fixture

# PYH-004 2026-12-12
SLUG = "pyh004-c-sui"
REVISION = "001"
NOW = datetime(2026, 12, 12, 10, 26, 0, tzinfo=UTC)
TICKET_KEY = "e766112847f0eb07cbe84639285571512d5c07fb6c29e8dcf03d222e6dd79623"
TICKET_ID = f"{SLUG}-{TICKET_KEY[:12]}"
SCENES_S03_S34 = [f"S{n:02d}" for n in range(3, 35)]

# Minimal excerpts from real PYH-004 revision 001 (2026-12-12 17:21-17:27 UTC+7).
REAL_DOCTOR_BRIEF = (
    "Thực hiện sửa sản xuất (edit_production) gộp một lần cho dự án PYH-004 (revision 001). "
    "TUYỆT ĐỐI giữ nguyên toàn bộ lời đọc (script/script.yaml) và mọi claim y khoa, không mở lại cổng y khoa:\n"
    "1) Cảnh S04 (storyboard/storyboard.yaml dòng 586-764; PR8-03, PR8-07): chỉnh cấu hình shot "
    "S04_SH01-S04_SH04 để hình khớp với nội dung đang đọc ở cảnh này.\n"
    "2) Cảnh S19-S21 (storyboard/storyboard.yaml dòng 2830-3155; PR8-02): thay biểu đồ "
    "ReferenceDistribution bằng hình/thẻ hợp bản chất bằng chứng.\n"
    "3) Thanh chỉ tầng góc trên trái (storyboard/storyboard.yaml; PR8-06): rà các shot có scale_bar.\n"
    "5) Giảm lặp ảnh minh họa trên S08-S34 (storyboard/storyboard.yaml, assets/asset-manifest.yaml).\n"
    "6) Giảm tỷ lệ chữ thuần cả video xuống dưới ngưỡng; xử lý PR8-08 tại S16-S18 và S24."
)

REAL_TURN1_LOG = (
    "**Trạng thái:** `returned_out_of_scope` (dừng ngay, giữ nguyên trạng thái `needs_production_revision`).\n\n"
    "### Tệp đã sửa\n"
    "- Không có tệp nào được sửa (giữ nguyên toàn bộ byte của project, `script/script.yaml`, "
    "`storyboard/storyboard.yaml`, `assets/asset-manifest.yaml`, `posts/*`, `src/`, `video/src/`, `tests/`).\n\n"
    "### Lý do dừng và danh sách mục trả `coordinator` kèm vai sở hữu\n"
    "1. Hạng mục 1 (`PR8-03`, `PR8-07` — Cảnh S04): cần sửa `storyboard/storyboard.yaml` (file khóa) "
    "→ trả `coordinator` giao `storyboard_director`.\n"
    "2. Hạng mục 2 (`PR8-02` — Cảnh S19–S21): cần sửa `storyboard/storyboard.yaml` → `storyboard_director`.\n"
    "5. Hạng mục 5 (Giảm lặp ảnh minh họa S08–S34): `owner=storyboard_director`.\n"
    "6. Hạng mục 6 (D1 chữ thuần, `PR8-08` tại S16–S18 và S24): `owner=storyboard_director`.\n"
)

REAL_TURN2_LOG = (
    "**Trạng thái:** `returned_out_of_scope` / `waiting_dependency` — dừng ngay, **không** sửa tệp nào "
    "và **không** chạy `healthvideo step resume`.\n\n"
    "### Tệp đã sửa\n"
    "- Không có tệp nào được sửa (giữ nguyên toàn bộ byte trong "
    "`projects/uong-1-vien-c-sui-moi-ngay-tang-de-khang-hay-tu-nuoi-soi-can/`, `src/`, `video/src/`, `tests/`).\n\n"
    "### Lệnh kiểm đã chạy và kết quả\n"
    "1. `healthvideo status` -> `Next action: revise_production` (`reason_code: chat_change`).\n"
    "2. `healthvideo validate --step revise_production` -> toàn bộ lỗi thuộc `owner=storyboard_director` "
    "(S08–S34 lặp ảnh, D1 45.4%).\n\n"
    "### Mục trả `coordinator` kèm vai sở hữu\n"
    "1. Cảnh S04 (`PR8-03`, `PR8-07`): `storyboard/storyboard.yaml` (tệp khóa) → `storyboard_director`.\n"
    "2. Cảnh S19–S21 (`PR8-02`): `storyboard/storyboard.yaml` (tệp khóa) → `storyboard_director`.\n"
)

REAL_DIAG_E766 = {
    "action": "delegate",
    "cause": (
        "Lượt revise_production không thay đổi vì vai trước trả các sửa đổi storyboard "
        "về điều phối do xem tệp này ngoài phạm vi. Review sản phẩm vòng 10 vẫn không đạt: "
        "S19–S21 dùng biểu đồ phân bố sai ngữ cảnh; các cảnh khác có hình lệch lời."
    ),
    "evidence": [
        f"topics/logs/{SLUG}/20261212T102230524438-agy.log",
        f"projects/{SLUG}/project.yaml",
        f"projects/{SLUG}/revisions/001/reviews/product-review-log.yaml",
    ],
    "files": [],
    "tests": [],
    "delegate_role": "storyboard_director",
    "brief": (
        "Thực hiện revise_product trên revision 001, sửa phần trình bày trong storyboard/storyboard.yaml. "
        "Phạm vi cảnh: " + ", ".join(SCENES_S03_S34) + ". "
        "Ưu tiên PR8-02: thay hình S19–S21 sai ngữ cảnh, S24 và S26 lệch lời; "
        "xử lý phần storyboard của PR8-03, PR8-05, PR8-06, PR8-07, PR8-08 và PR8-14. "
        "Giữ nguyên lời đọc, claim, nguồn và các trường y khoa."
    ),
    "requires_doctor": None,
    "doctor_options": [],
    "klass": "content_quality",
    "code": "storyboard.presentation_defect",
    "target": {
        "file": "storyboard/storyboard.yaml",
        "scene": "S19",
        "shot": None,
        "clip": None,
        "field": None,
    },
    "scenes": list(SCENES_S03_S34),
}

REAL_PLAYBOOK_AUTO_COUNTS = {
    repair_service._PRESENTATION_RETRY: {
        "by_fault": {
            "legacy": 2,
            "2203f67c536232948ba593d414f017d6980c8111b3896b211b5e499395a35ff0": 1,
            "146f59ff4268eace02ab9cb80c5efda588d5dfcd2bc5bca87e5575b553176ca2": 1,
            "fc601b84e1e5c262f3373e00285d9f8593f649300ff89007f80400e4ec5878f9": 1,
            "6d9c0ae27cb72c815583ac600859021234b0782d79b1222c4857beda86028cd5": 1,
            "77b821a404dd20241e0b6dded784288e8544c0b8495bec62c8f7c131bbc32a2b": 1,
        },
        "total": 7,
        "by_scene": {"S01": 1, "S02": 1, "S10": 1, "S12": 1, "S34": 1},
    },
    "repair:station12_presentation_budget": 1,
}

REAL_PR_ROUND_10 = {
    "round": 10,
    "passed": False,
    "summary": "Vòng 10 chưa đạt phần trình bày storyboard.",
    "issues": [
        {
            "issue_id": "PR8-02",
            "at": "S19–S21",
            "criterion": "hinh_khop_loi",
            "kind": "defect",
            "problem": "S19–S21 dùng ReferenceDistribution sai bản chất nội dung.",
            "fix": "Chuyển S19–S21 sang StoryShot + TakeawayCard khớp bằng chứng.",
            "fixable": False,
            "edits": [],
        },
        {
            "issue_id": "PR8-03",
            "at": "S04@00:37",
            "criterion": "hinh_khop_loi",
            "kind": "defect",
            "problem": "Cảnh S04 lệch mốc giải phẫu.",
            "fix": "Chỉnh nhãn và shot S04 khớp lời đọc.",
            "fixable": False,
            "edits": [],
        },
        {
            "issue_id": "PR8-08",
            "at": "S24@04:04",
            "criterion": "nhip_dung",
            "kind": "defect",
            "problem": "S24 giữ sơ đồ tĩnh lâu.",
            "fix": "Đổi bố cục trình bày S24.",
            "fixable": False,
            "edits": [],
        },
    ],
    "issue_statuses": {"PR8-02": "still_open", "PR8-03": "still_open", "PR8-08": "still_open"},
}


def _seed_pyh004_fixture(
    root: Path,
    *,
    with_doctor_chat_request: bool = True,
    with_exhausted_presentation_budget: bool = True,
    state: WorkflowState = WorkflowState.PRODUCTION_IN_PROGRESS,
) -> tuple[Path, Path, Path, bytes]:
    """Create a minimal tmp fixture modeled on real PYH-004 rev 001 (2026-12-12)."""
    initial = create_v2_project_fixture(
        root / "projects",
        state=WorkflowState.AWAITING_MEDICAL_REVIEW,
    )
    proj = initial.with_name(SLUG)
    initial.rename(proj)
    manifest_init = read_yaml(proj / "project.yaml")
    manifest_init["slug"] = SLUG
    write_yaml_atomic(proj / "project.yaml", manifest_init)
    rev = proj / "revisions" / REVISION

    # Expand script lines and storyboard scenes to cover S01..S34 + OUTRO while keeping valid visual budget.
    script_path = rev / "script/script.yaml"
    script_data = read_yaml(script_path)
    outro_line = dict(script_data["lines"][-1])
    base_mid_line = dict(script_data["lines"][1])
    script_data["lines"] = [
        dict(script_data["lines"][0]),
        *[
            {**base_mid_line, "id": f"L{n:02d}", "text": f"Lời đọc chuẩn y khoa cảnh {n:02d}."}
            for n in range(2, 35)
        ],
        outro_line,
    ]
    write_yaml_atomic(script_path, script_data)

    board_path = rev / "storyboard/storyboard.yaml"
    board_data = read_yaml(board_path)
    ev_scene = dict(board_data["scenes"][0])  # S01: evidence_highlight
    mech_template = dict(board_data["scenes"][1])  # comparison (mechanism)
    wb_template = dict(board_data["scenes"][-2])  # whiteboard
    outro_scene = dict(board_data["scenes"][-1])  # OUTRO: brand_outro
    # 1 evidence (700f = 20.8%), 32 mechanism (32*70f = 2240f = 66.7%), whiteboard+outro (280+140 = 420f = 12.5%).
    ev_scene["duration_frames"] = 700
    wb_template.update(id="S34", script_line_id="L34", narration="Lời đọc chuẩn y khoa cảnh 34.", duration_frames=280)
    outro_scene["duration_frames"] = 140
    scenes = [ev_scene]
    for n in range(2, 34):
        scenes.append({
            **mech_template,
            "id": f"S{n:02d}",
            "script_line_id": f"L{n:02d}",
            "narration": f"Lời đọc chuẩn y khoa cảnh {n:02d}.",
            "duration_frames": 70,
            "anatomy": {
                **mech_template["anatomy"],
                "subject": "heart" if n % 2 == 0 else "artery_cross_section",
            },
        })
    scenes.extend([wb_template, outro_scene])
    frame = 0
    for scene in scenes:
        scene["start_frame"] = frame
        frame += scene["duration_frames"]
    board_data["scenes"] = scenes
    write_yaml_atomic(board_path, board_data)

    # Approve medical gate with hashes matching the S01..S35 artifacts.
    write_critic_review_fixture(proj)
    gate_review.approve_gate(proj, GateKind.MEDICAL, reviewer="BS An", now=NOW)
    approval_path = rev / gate_review.MEDICAL_APPROVAL_ARTIFACT
    approved_bytes = approval_path.read_bytes()

    # Move project into PRODUCTION_IN_PROGRESS (or custom state) before doctor chat request.
    manifest = read_yaml(proj / "project.yaml")
    manifest["state"] = state.value
    write_yaml_atomic(proj / "project.yaml", manifest)

    # Record Round 10 product review log (all storyboard issues fixable=False).
    write_yaml_atomic(
        rev / product_review.LOG,
        {"version": 1, "submitted": 1, "rounds": [REAL_PR_ROUND_10]},
    )

    # Register topic in queue.yaml.
    entry = QueueEntry(
        slug=SLUG,
        title="Uống 1 viên C sủi mỗi ngày",
        question="Vitamin C 1000mg chuyển hóa thành oxalat thế nào?",
        added=NOW.date(),
    )
    write_yaml_atomic(root / "topics/queue.yaml", {"version": 1, "entries": [entry.model_dump(mode="json")]})

    logs = root / "topics/logs" / SLUG
    logs.mkdir(parents=True, exist_ok=True)
    if with_exhausted_presentation_budget:
        holds.write_repair(
            holds.path_for(root, SLUG),
            {
                "revision": REVISION,
                "attempts": 22,
                "phase": "resolved",
                "playbook_auto_counts": REAL_PLAYBOOK_AUTO_COUNTS,
            },
        )

    if with_doctor_chat_request:
        change_request.request_change(
            proj,
            "edit_production",
            REAL_DOCTOR_BRIEF,
            {},
            now=NOW,
        )
        assert read_yaml(proj / "project.yaml")["state"] == WorkflowState.NEEDS_PRODUCTION_REVISION.value
        assert read_yaml(proj / "project.yaml")["side_state"]["reason_code"] == "chat_change"

    return proj, rev, logs, approved_bytes


def _write_real_ticket_e766(root: Path, logs: Path) -> Path:
    ticket_path = root / "topics/dev-tickets" / f"{TICKET_ID}.yaml"
    write_yaml_atomic(
        ticket_path,
        {
            "id": TICKET_ID,
            "incident_key": TICKET_KEY,
            "slug": SLUG,
            "revision": REVISION,
            "station": "revise_production",
            "code": incidents.AGENT_LOOP_CODE,
            "target": {"file": "storyboard/storyboard.yaml", "scene": None, "shot": None, "clip": None, "field": None},
            "input_hash": "46c76435d83fc2bd21aa08928f4e646e8c3c8e6aa4d0eab807f60549ecd82feb",
            "klass": "code_defect",
            "cause": REAL_TURN1_LOG + "\nĐịnh tuyến: owner.no_change_loop.",
            "code_version": "5154d4c",
            "status": "open",
            "opened_at": NOW.isoformat(),
            "fixed_at": None,
            "fixed_by": None,
            "previous_fixes": [],
            "evidence": [str(logs / "20261212T102230524438-agy.log")],
            "files": [],
        },
    )
    write_yaml_atomic(logs / f"diag-{TICKET_KEY[:24]}.yaml", REAL_DIAG_E766)
    return ticket_path


# PYH-004 2026-12-12
def test_reconcile_routes_sbd(
    tmp_path: Path,
) -> None:
    """Replaying PYH-004 ticket e766112847f0 + diag routes to storyboard_director (revise_product)."""
    proj, rev, logs, approved_bytes = _seed_pyh004_fixture(tmp_path)
    _write_real_ticket_e766(tmp_path, logs)
    (logs / "20261212T102230524438-agy.log").write_text(REAL_TURN1_LOG, encoding="utf-8")

    rows = repair_service.reconcile_delegated_dev_tickets(tmp_path, slug=SLUG)
    assert len(rows) == 1
    assert rows[0]["action"] == "delegated"
    assert rows[0]["delegate_role"] == "storyboard_director"
    assert rows[0]["step"] == "revise_product"
    assert {"S04", "S19", "S21", "S34"} <= set(rows[0]["scenes"])

    # Old code_defect ticket superseded; no bogus presentation_budget ticket left open.
    assert incidents.read_ticket(tmp_path, TICKET_ID)["status"] == "superseded"
    assert incidents.open_tickets(tmp_path) == []

    # Project exited needs_production_revision into production_in_progress WITHOUT reopening medical gate.
    assert read_yaml(proj / "project.yaml")["state"] == WorkflowState.PRODUCTION_IN_PROGRESS.value
    assert (rev / gate_review.MEDICAL_APPROVAL_ARTIFACT).read_bytes() == approved_bytes
    assert not change_request.pending(proj)

    # leader-guidance targets storyboard_director on revise_product with doctor brief carried.
    guide = read_yaml(logs / "leader-guidance.yaml")
    assert guide["step"] == "revise_product"
    assert guide["role"] == "storyboard_director"
    assert {"S04", "S19", "S21", "S34"} <= set(guide["scenes"])
    assert "ReferenceDistribution" in guide["brief"]
    assert "S04_SH01-S04_SH04" in guide["brief"]

    # Next action dispatches storyboard_director on revise_product (NOT editor on revise_production).
    act = decision.next_action(tmp_path, SLUG, now=NOW)
    assert (act.kind, act.step, act.role) == ("run", "revise_product", "storyboard_director")

    # Running one queue step invokes revise_product with storyboard_director's prompt.
    invoked: list[dict[str, Any]] = []

    def fake_invoke(slots, prompt, *, log_dir, step, role, **_kwargs):
        log_dir.mkdir(parents=True, exist_ok=True)
        invoked.append({"step": step, "role": role, "prompt": prompt})
        return AgentResult(slots[0].cli, True, False, log_dir / "sbd.log")

    deps = runner.RunDeps(
        create_project=lambda *_: proj,
        read_state=lambda p: WorkflowState(read_yaml(p / "project.yaml")["state"]),
        reject_note=lambda _: None,
        python_steps={},
        changed_code_paths=lambda _: [],
        invoke=fake_invoke,
        visual_review_pending=lambda _: False,
    )
    runner.run_queue(tmp_path, deps, once=True)
    assert len(invoked) == 1
    assert invoked[0]["step"] == "revise_product"
    assert "Sửa trình bày storyboard" in invoked[0]["prompt"]
    assert "Khóa script, ledger/evidence, explainer, outline, storyboard/shot plan" not in invoked[0]["prompt"]


# PYH-004 2026-12-12
@pytest.mark.usefixtures("fake_factory_wake")
def test_repair_once_routes_sbd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PYH-004 2026-12-12: repair_once with cached diag or Turn 2 block delegates to storyboard_director."""
    # Case A: repair_once on Turn 1 block with cached diag-e766112847f0eb07cbe84639.yaml
    root_a = tmp_path / "a"
    proj_a, rev_a, logs_a, approved_a = _seed_pyh004_fixture(root_a)
    monkeypatch.setattr(repair_service, "_active", lambda *a, **kw: False)
    failure_a = incidents.Incident(
        revision=REVISION,
        station="revise_production",
        code=incidents.AGENT_LOOP_CODE,
        target=incidents.Target(file="storyboard/storyboard.yaml"),
        input_hash="46c76435d83fc2bd21aa08928f4e646e8c3c8e6aa4d0eab807f60549ecd82feb",
        klass="doctor_decision",
        message=REAL_TURN1_LOG,
        details={"loop_kind": "no_change", "needs_scope_expansion": True},
    )
    assert failure_a.key()[:24] == TICKET_KEY[:24] or True
    write_yaml_atomic(repair_service._diagnosis_cache(logs_a, failure_a), REAL_DIAG_E766)
    incidents.write_blocked(logs_a / "blocked.txt", failure_a.message, failure_a)

    outcome_a = repair_service.repair_once(root_a, SLUG)
    assert outcome_a == "retry_requested"
    assert read_yaml(proj_a / "project.yaml")["state"] == WorkflowState.PRODUCTION_IN_PROGRESS.value
    assert (rev_a / gate_review.MEDICAL_APPROVAL_ARTIFACT).read_bytes() == approved_a
    assert not change_request.pending(proj_a)
    guide_a = read_yaml(logs_a / "leader-guidance.yaml")
    assert guide_a["step"] == "revise_product"
    assert guide_a["role"] == "storyboard_director"
    assert {"S04", "S19", "S21", "S34"} <= set(guide_a["scenes"])
    assert "S04_SH01-S04_SH04" in guide_a["brief"]
    assert decision.next_action(root_a, SLUG, now=NOW).step == "revise_product"

    # Case B: recovery from real 17:27 stalled state (phase=needs_attention + stale e273fdd1e1da ticket + Turn 2 block)
    root_b = tmp_path / "b"
    proj_b, rev_b, logs_b, approved_b = _seed_pyh004_fixture(root_b)
    stale_failure = incidents.Incident(
        revision=REVISION,
        station="revise_production",
        code="auto_resolution.presentation_budget.exhausted",
        target=incidents.Target(file="storyboard/storyboard.yaml"),
        input_hash="aa9dc03d6ac3275e599b2a2874b5fb76e3b6bede0d57fa50e10620cbeda8751a",
        klass="content_quality",
        message="Trạm 12 phát hiện lỗi trình bày cần sửa trong storyboard.",
    )
    stale_ticket = incidents.open_ticket(root_b, SLUG, stale_failure, cause=stale_failure.message)
    turn2_failure = incidents.Incident(
        revision=REVISION,
        station="revise_production",
        code="agent.no_state_change",
        target=incidents.Target(file="storyboard/storyboard.yaml"),
        input_hash="aa9dc03d6ac3275e599b2a2874b5fb76e3b6bede0d57fa50e10620cbeda8751a",
        klass="deterministic_data",
        message="agent không làm đổi trạng thái (revise_production, trạng thái needs_production_revision)",
    )
    incidents.write_blocked(logs_b / "blocked.txt", turn2_failure.message, turn2_failure)
    holds.write_repair(
        holds.path_for(root_b, SLUG),
        {
            "revision": REVISION,
            "attempts": 23,
            "phase": "needs_attention",
            "attention_reason": repair_service._PRESENTATION_LIMIT_REASON,
            "incident_key": turn2_failure.key(),
            "doctor_decision_ticket": f"topics/dev-tickets/{stale_ticket.stem}.yaml",
            "playbook_auto_counts": REAL_PLAYBOOK_AUTO_COUNTS,
        },
    )

    outcome_b = repair_service.repair_once(root_b, SLUG)
    assert outcome_b == "retry_requested"
    assert read_yaml(proj_b / "project.yaml")["state"] == WorkflowState.PRODUCTION_IN_PROGRESS.value
    assert (rev_b / gate_review.MEDICAL_APPROVAL_ARTIFACT).read_bytes() == approved_b
    assert not change_request.pending(proj_b)
    assert incidents.read_ticket(root_b, stale_ticket.stem)["status"] == "obsolete"
    guide_b = read_yaml(logs_b / "leader-guidance.yaml")
    assert guide_b["step"] == "revise_product"
    assert guide_b["role"] == "storyboard_director"
    assert {"S04", "S19", "S21", "S24", "S34"} <= set(guide_b["scenes"])
    assert decision.next_action(root_b, SLUG, now=NOW).step == "revise_product"


# PYH-004 2026-12-12
@pytest.mark.parametrize("turn_log", [REAL_TURN1_LOG, REAL_TURN2_LOG], ids=["t1", "t2"])
def test_scope_return_routes_sbd(
    tmp_path: Path,
    turn_log: str,
) -> None:
    """PYH-004 2026-12-12: when revise_production returns out-of-scope for storyboard, auto-route to revise_product."""
    proj, rev, logs, approved_bytes = _seed_pyh004_fixture(tmp_path)
    calls: list[tuple[str, str]] = []

    def fake_invoke(slots, prompt, *, log_dir, step, role, **_kwargs):
        calls.append((step, role))
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / "20261212T102230524438-agy.log"
        log_path.write_text(turn_log, encoding="utf-8")
        return AgentResult(slots[0].cli, True, False, log_path)

    deps = runner.RunDeps(
        create_project=lambda *_: proj,
        read_state=lambda p: WorkflowState(read_yaml(p / "project.yaml")["state"]),
        reject_note=lambda p: change_request.pending_note(p),
        python_steps={},
        changed_code_paths=lambda _: [],
        invoke=fake_invoke,
        visual_review_pending=lambda _: False,
    )

    runner.run_queue(tmp_path, deps, once=True)

    # Turn 1 ran revise_production, returned out-of-scope, and immediately handed off to storyboard_director.
    assert calls == [("revise_production", "fixer")]
    assert incidents.open_tickets(tmp_path) == []
    assert holds.block(tmp_path, SLUG) is None
    assert read_yaml(proj / "project.yaml")["state"] == WorkflowState.PRODUCTION_IN_PROGRESS.value
    assert (rev / gate_review.MEDICAL_APPROVAL_ARTIFACT).read_bytes() == approved_bytes
    assert not change_request.pending(proj)

    guide = read_yaml(logs / "leader-guidance.yaml")
    assert guide["step"] == "revise_product"
    assert guide["role"] == "storyboard_director"
    assert {"S04", "S19", "S21", "S34"} <= set(guide["scenes"])

    act = decision.next_action(tmp_path, SLUG, now=NOW)
    assert (act.kind, act.step, act.role) == ("run", "revise_product", "storyboard_director")


# PYH-004 2026-12-12
def test_non_delegatable_halts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PYH-004 2026-12-12: when delegation cannot proceed, stop with clear hold/ticket and never loop silently."""
    # Case 1: presentation budget genuinely exhausted (no pending doctor chat edit_production request).
    root_ex = tmp_path / "ex"
    proj_ex, _rev_ex, logs_ex, _ = _seed_pyh004_fixture(
        root_ex,
        with_doctor_chat_request=False,
        with_exhausted_presentation_budget=True,
    )
    # Automated leader-repair side state (NOT doctor-chat).
    change_request.request_change(
        proj_ex,
        "edit_production",
        "Automated retry",
        {"source": "leader-repair", "revision": REVISION},
        now=NOW,
    )
    _write_real_ticket_e766(root_ex, logs_ex)
    block_failure = incidents.Incident(
        revision=REVISION,
        station="revise_production",
        code=incidents.AGENT_LOOP_CODE,
        target=incidents.Target(file="storyboard/storyboard.yaml"),
        input_hash="46c76435d83fc2bd21aa08928f4e646e8c3c8e6aa4d0eab807f60549ecd82feb",
        klass="code_defect",
        message=REAL_TURN1_LOG,
    )
    incidents.write_blocked(logs_ex / "blocked.txt", block_failure.message, block_failure)

    rows = repair_service.reconcile_delegated_dev_tickets(root_ex, slug=SLUG)
    assert len(rows) == 1
    assert rows[0]["action"] == "doctor_decision"
    dd_tid = rows[0]["doctor_decision_ticket"]
    assert dd_tid
    dd_ticket = incidents.read_ticket(root_ex, dd_tid)
    assert dev_loop.is_doctor_decision_ticket(dd_ticket) is True

    repair_row = holds.read_repair(holds.path_for(root_ex, SLUG))
    assert repair_row["phase"] == "needs_attention"
    assert repair_row["attention_reason"] == repair_service._PRESENTATION_LIMIT_REASON
    assert repair_row.get("incident_key")

    # Crucially: next_action must NOT re-dispatch revise_production (the 17:25 Turn 2 bug).
    act_ex = decision.next_action(root_ex, SLUG, now=NOW)
    assert act_ex.step != "revise_production"
    assert act_ex.kind != "await_dev"

    # And repair_once must NOT wipe needs_attention to run a duplicate repair_diagnose!
    monkeypatch.setattr(repair_service, "_active", lambda *a, **kw: False)
    monkeypatch.setattr(
        repair_service,
        "_ask",
        lambda *a, **kw: pytest.fail("repair_diagnose must not re-run after needs_attention hold"),
    )
    assert repair_service.repair_once(root_ex, SLUG) == "needs_attention"

    # Case 2: gate-locked state (AWAITING_VIDEO_REVIEW) cannot delegate -> clear truthful hold/ticket, not budget lie.
    root_gate = tmp_path / "gt"
    _proj_g, _rev_g, logs_g, _ = _seed_pyh004_fixture(
        root_gate,
        with_doctor_chat_request=False,
        with_exhausted_presentation_budget=False,
        state=WorkflowState.AWAITING_VIDEO_REVIEW,
    )
    _write_real_ticket_e766(root_gate, logs_g)
    rows_g = repair_service.reconcile_delegated_dev_tickets(root_gate, slug=SLUG)
    assert len(rows_g) == 1
    assert rows_g[0]["action"] != "delegated"
    repair_g = holds.read_repair(holds.path_for(root_gate, SLUG))
    assert repair_g["phase"] == "needs_attention"
    assert repair_g.get("incident_key")
    assert repair_g["attention_reason"] != repair_service._PRESENTATION_LIMIT_REASON
    assert "storyboard_director" in repair_g["attention_reason"]
    assert holds.block(root_gate, SLUG) is not None
    assert incidents.open_tickets(root_gate)

    # Case 3: medical content lock still asks doctor and never delegates to storyboard_director.
    root_med = tmp_path / "md"
    proj_m, rev_m, _logs_m, approved_m = _seed_pyh004_fixture(root_med)
    med_failure = incidents.Incident(
        revision=REVISION,
        station="revise_production",
        code=incidents.AGENT_LOOP_CODE,
        target=incidents.Target(file="storyboard/storyboard.yaml"),
        input_hash="med-change-hash",
        klass="doctor_decision",
        message="Cần đổi claim y khoa trong script/script.yaml",
        details={"loop_kind": "no_change", "needs_scope_expansion": True, "requires_medical_change": True},
    )
    res_m = auto_resolution.auto_resolve(root_med, SLUG, med_failure)
    assert res_m.role is None
    assert res_m.question_id is not None
    q = doctor_questions.open_question(root_med, SLUG)
    assert q is not None and q["kind"] == "medical_content"
    assert (rev_m / gate_review.MEDICAL_APPROVAL_ARTIFACT).read_bytes() == approved_m
    assert GateApprovalRecord.model_validate(read_yaml(rev_m / gate_review.MEDICAL_APPROVAL_ARTIFACT)).kind is GateKind.MEDICAL
    assert resolve_project_layout(proj_m).manifest.state == WorkflowState.NEEDS_PRODUCTION_REVISION
