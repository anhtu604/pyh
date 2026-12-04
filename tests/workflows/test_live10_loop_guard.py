"""Tests for FIX.LIVE10: no_change fix-ledger recording and loop / scope-expansion guards."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from healthvideo.agents import AgentResult
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.domain.queue import QueueEntry
from healthvideo.storage.files import write_yaml_atomic
from healthvideo.storage.queue import add_to_queue
from healthvideo.workflows import decision, doctor_questions, incidents, runner
from tests.helpers import create_v2_project_fixture
from tests.workflows.test_runner import _setup_station12_revise_project


def test_revise_product_no_target_change_records_no_change_with_agent_reason(tmp_path: Path) -> None:
    project, _, _ = _setup_station12_revise_project(tmp_path)
    slug = project.name
    produce_calls = 0

    def invoke(slots, prompt, *, step, log_dir, **_):
        assert step == "revise_product"
        log_path = log_dir / "revise-no-change.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(
            "thinking...\n"
            "tokens used\n"
            "1,420\n"
            "Tệp đã sửa: Không có. Thiếu thông số để chỉnh cảnh S02.\n",
            encoding="utf-8",
        )
        return AgentResult(slots[0].cli, True, False, log_path)

    def produce(_):
        nonlocal produce_calls
        produce_calls += 1

    deps = runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda _: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda _: None,
        python_steps={"produce": produce},
        changed_code_paths=lambda _: [],
        invoke=invoke,
        visual_review_pending=lambda _: False,
    )
    report = runner.run_queue(tmp_path, deps, once=True)
    assert not report.blocked
    assert produce_calls == 1

    ledger = runner.read_fix_ledger(tmp_path, slug)
    assert len(ledger) == 1
    assert ledger[0]["outcome"] == "no_change"
    assert ledger[0]["step"] == "revise_product"
    assert "Thiếu thông số" in ledger[0]["rejection"]
    assert not incidents.open_tickets(tmp_path)

    prompt_block = runner._fix_ledger_prompt_block(tmp_path, slug, revision="001", step="revise_product")
    assert "không đổi tệp vì:" in prompt_block


def test_three_consecutive_no_change_turns_trigger_doctor_loop_across_dispatch_hashes(
    tmp_path: Path,
) -> None:
    project, _, _ = _setup_station12_revise_project(tmp_path)
    slug = project.name
    now = datetime.now(UTC) - timedelta(minutes=5)

    for turn in range(3):
        dispatch_inc = incidents.Incident(
            "001",
            "revise_product",
            "dispatch",
            incidents.Target(file="storyboard/storyboard.yaml"),
            f"dispatch-hash-{turn}",
            "content_quality",
            f"turn {turn}",
        )
        incidents._record_attempt_at(tmp_path, slug, dispatch_inc, "submitted", now + timedelta(seconds=turn))
        runner.record_fix_attempt(
            tmp_path,
            slug,
            revision="001",
            step="revise_product",
            owner_role="editor",
            scenes=["S02"],
            issues=["PR1-01"],
            outcome="no_change",
            rejection=f"Lượt {turn}: chưa đổi được tệp đích.",
        )

    loop_inc = incidents.repeated_agent_fault(tmp_path, slug, "001", "revise_product")
    assert loop_inc is not None
    assert loop_inc.code == incidents.AGENT_LOOP_CODE
    assert loop_inc.klass == "doctor_decision"
    assert loop_inc.details is not None
    assert loop_inc.details["loop_kind"] == "no_change"
    assert loop_inc.details["streak"] == 3

    action = decision.agent_loop_action(tmp_path, slug, "001", "revise_product")
    assert action is not None
    assert action.step == "ask_about_agent_loop"

    # Seed a stale open escalation question with a different fingerprint to verify supersession.
    stale = doctor_questions.ask(
        tmp_path,
        slug,
        station="revise_product",
        kind="escalation",
        question="Câu hỏi cũ trước đó.",
        fingerprint="stale:fp",
        options=[
            {"id": "retry_repair_cycle", "label": "Thử lại", "detail": "Thử lại."},
            {"id": "pause_project", "label": "Tạm dừng", "detail": "Tạm dừng."},
        ],
    )
    assert stale["status"] == "open"

    stop = decision.prepare_exit(tmp_path, slug, action)
    assert stop.kind == "ask_doctor"
    assert stop.question_id
    assert not incidents.open_tickets(tmp_path)

    open_q = doctor_questions.open_question(tmp_path, slug)
    assert open_q is not None
    assert open_q["id"] == stop.question_id
    assert open_q["id"] != stale["id"]
    assert "(đề xuất)" in open_q["options"][0]["label"]

    incidents.record_release(tmp_path, slug, stop.incident.key(), "doctor_decision")
    assert decision.agent_loop_action(tmp_path, slug, "001", "revise_product") is None


def test_accepted_or_changed_scene_resets_no_change_streak(tmp_path: Path) -> None:
    slug = "streak-reset"
    base_ts = datetime.now(UTC) - timedelta(minutes=10)
    entries = []
    outcomes = ["no_change", "no_change", "accepted", "no_change", "no_change"]
    for idx, outcome in enumerate(outcomes):
        entries.append({
            "at": (base_ts + timedelta(seconds=idx)).isoformat(),
            "revision": "001",
            "step": "revise_product",
            "owner_role": "editor",
            "scenes": ["S02"],
            "issues": ["PR1-01"],
            "outcome": outcome,
            "rejection": "" if outcome == "accepted" else "Chưa sửa được.",
        })
    write_yaml_atomic(runner.fix_ledger_path(tmp_path, slug), {"version": 1, "entries": entries})
    assert incidents.repeated_no_change_fix(tmp_path, slug, "001", "revise_product") is None
    assert decision.agent_loop_action(tmp_path, slug, "001", "revise_product") is None

    # Different scenes also break the consecutive identical streak.
    scene_entries = [
        {
            "at": (base_ts + timedelta(seconds=idx)).isoformat(),
            "revision": "001",
            "step": "revise_product",
            "owner_role": "editor",
            "scenes": ["S02"] if idx < 2 else ["S03"],
            "issues": ["PR1-01"],
            "outcome": "no_change",
            "rejection": "Chưa sửa được.",
        }
        for idx in range(4)
    ]
    write_yaml_atomic(runner.fix_ledger_path(tmp_path, slug), {"version": 1, "entries": scene_entries})
    assert incidents.repeated_no_change_fix(tmp_path, slug, "001", "revise_product") is None


def test_scope_expansion_no_change_stops_immediately_and_asks_doctor_with_asset_ticket_first(
    tmp_path: Path,
) -> None:
    project, rev, _ = _setup_station12_revise_project(tmp_path)
    slug = project.name
    write_yaml_atomic(
        rev / "reviews/visual/candidates.yaml",
        {
            "version": 1,
            "review_count": 3,
            "assets": [
                {"path": "assets/illustrations/s03-diagram.png", "needs_asset": True},
            ],
        },
    )
    invoke_calls = 0

    def invoke(slots, prompt, *, step, log_dir, **_):
        nonlocal invoke_calls
        invoke_calls += 1
        log_path = log_dir / "scope-expansion.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(
            "tokens used\n"
            "2,048\n"
            "Tệp đã sửa: Không có. Trả điều phối viên: Cảnh S03 mất tham chiếu asset-manifest.yaml. "
            "Cần mở phạm vi sửa đồng thời storyboard và manifest.\n",
            encoding="utf-8",
        )
        return AgentResult(slots[0].cli, True, False, log_path)

    deps = runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda _: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda _: None,
        python_steps={"produce": lambda _: (_ for _ in ()).throw(AssertionError("produce must not run"))},
        changed_code_paths=lambda _: [],
        invoke=invoke,
        visual_review_pending=lambda _: False,
    )
    report = runner.run_queue(tmp_path, deps, once=True)
    assert invoke_calls == 1
    assert slug in report.waiting_doctor
    assert not report.blocked
    assert not incidents.open_tickets(tmp_path)

    ledger = runner.read_fix_ledger(tmp_path, slug)
    assert len(ledger) == 1
    assert ledger[0]["outcome"] == "no_change"
    assert "Cần mở phạm vi" in ledger[0]["rejection"]

    question = doctor_questions.open_question(tmp_path, slug)
    assert question is not None
    assert question["options"][0]["id"] == "open_asset_ticket"
    assert "(đề xuất)" in question["options"][0]["label"]
    assert "assets/illustrations/s03-diagram.png" in question["options"][0].get("direction", "")

    # Subsequent queue scan remains waiting on the doctor question and does not loop.
    second = runner.run_queue(tmp_path, deps, once=True)
    assert invoke_calls == 1
    assert slug in second.waiting_doctor


def test_non_revise_product_fixer_scope_expansion_stops_cleanly(tmp_path: Path) -> None:
    slug = "muoi-va-huyet-ap"
    add_to_queue(tmp_path, QueueEntry(slug=slug, title="Production revise", question="Q?", added="2026-12-01"))
    project = create_v2_project_fixture(tmp_path / "projects", state=WorkflowState.DRAFT_READY)
    invoke_calls = 0

    def invoke(slots, prompt, *, step, log_dir, **_):
        nonlocal invoke_calls
        invoke_calls += 1
        assert step == "revise_production"
        log_path = log_dir / "revise-production.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(
            "tokens used\n"
            "980\n"
            "Tệp đã sửa: Không có. Trả điều phối viên: Cần mở phạm vi sửa đồng thời storyboard và manifest.\n",
            encoding="utf-8",
        )
        return AgentResult(slots[0].cli, True, False, log_path)

    deps = runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda _: WorkflowState.NEEDS_PRODUCTION_REVISION,
        reject_note=lambda _: None,
        python_steps={},
        changed_code_paths=lambda _: [],
        invoke=invoke,
    )
    report = runner.run_queue(tmp_path, deps, once=True)
    assert invoke_calls == 1
    assert slug in report.waiting_doctor
    assert not incidents.open_tickets(tmp_path)
    ledger = runner.read_fix_ledger(tmp_path, slug)
    assert [row["outcome"] for row in ledger] == ["no_change"]
    question = doctor_questions.open_question(tmp_path, slug)
    assert question is not None
    assert question["options"][0]["id"] == "retry_repair_cycle"
    assert "(đề xuất)" in question["options"][0]["label"]


def test_revise_product_third_silent_no_change_stops_before_produce(tmp_path: Path) -> None:
    project, _, _ = _setup_station12_revise_project(tmp_path)
    slug = project.name
    scenes, issues = runner._extract_fix_context(tmp_path, project, "revise_product")
    for idx in range(2):
        runner.record_fix_attempt(
            tmp_path,
            slug,
            revision="001",
            step="revise_product",
            owner_role="editor",
            scenes=scenes,
            issues=issues,
            outcome="no_change",
            rejection=f"Lượt {idx}: chưa đổi được tệp đích.",
        )
    assert incidents.repeated_no_change_fix(tmp_path, slug, "001", "revise_product") is None

    produce_calls = 0

    def invoke(slots, prompt, *, step, log_dir, **_):
        log_path = log_dir / "silent-no-change.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(
            "tokens used\n512\nTệp đã sửa: Không có. Vẫn chưa đổi được nhịp cảnh S02.\n",
            encoding="utf-8",
        )
        return AgentResult(slots[0].cli, True, False, log_path)

    def produce(_):
        nonlocal produce_calls
        produce_calls += 1

    deps = runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda _: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda _: None,
        python_steps={"produce": produce},
        changed_code_paths=lambda _: [],
        invoke=invoke,
        visual_review_pending=lambda _: False,
    )
    report = runner.run_queue(tmp_path, deps, once=True)
    assert produce_calls == 0
    assert slug in report.waiting_doctor
    assert not incidents.open_tickets(tmp_path)
    question = doctor_questions.open_question(tmp_path, slug)
    assert question is not None
    assert question["options"][0]["id"] == "retry_repair_cycle"
    assert "(đề xuất)" in question["options"][0]["label"]


def test_revise_product_remaining_assets_escalates_to_doctor_without_dev_ticket(
    tmp_path: Path, monkeypatch,
) -> None:
    from healthvideo.workflows import repair_service

    project, _, _ = _setup_station12_revise_project(tmp_path)
    slug = project.name
    logs = tmp_path / "topics/logs" / slug
    write_yaml_atomic(
        logs / "leader-guidance.yaml",
        {
            "revision": "001",
            "step": "revise_product",
            "role": "storyboard_director",
            "source": "doctor-escalation",
            "question_id": "dq-missing-hist",
            "scenes": ["S02"],
            "missing_assets": ["assets/illustrations/s02-missing.png"],
            "brief": "Thay hình cảnh S02.",
        },
    )
    monkeypatch.setattr(repair_service, "existing_asset_assignment", lambda *_: (None, ["S02"]))
    monkeypatch.setattr(repair_service, "ask_after_existing_asset_repair", lambda *_, **__: False)

    def invoke(slots, prompt, *, step, log_dir, **_):
        log_path = log_dir / "no-visual-change.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(
            "tokens used\n640\nTệp đã sửa: Không có. Không tìm thấy asset phù hợp cho S02.\n",
            encoding="utf-8",
        )
        return AgentResult(slots[0].cli, True, False, log_path)

    deps = runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda _: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda _: None,
        python_steps={"produce": lambda _: (_ for _ in ()).throw(AssertionError("produce must not run"))},
        changed_code_paths=lambda _: [],
        invoke=invoke,
        visual_review_pending=lambda _: False,
    )
    report = runner.run_queue(tmp_path, deps, once=True)
    assert slug in report.waiting_doctor
    assert not incidents.open_tickets(tmp_path)
    ledger = runner.read_fix_ledger(tmp_path, slug)
    assert ledger[-1]["outcome"] == "no_change"
    question = doctor_questions.open_question(tmp_path, slug)
    assert question is not None
    assert question["options"][0]["id"] == "open_asset_ticket"
    assert "assets/illustrations/s02-missing.png" in question["options"][0].get("direction", "")
