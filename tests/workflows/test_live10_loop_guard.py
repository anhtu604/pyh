"""Tests for FIX.LIVE10: no_change fix-ledger recording and loop / scope-expansion guards."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from healthvideo.agents import AgentResult
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.domain.queue import QueueEntry
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.storage.queue import add_to_queue
from healthvideo.workflows import decision, doctor_questions, incidents, runner
from tests.helpers import create_v2_project_fixture, legacy_doctor_question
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
    # FX.19: a turn that changed nothing must not re-render the cut Station 12 already failed.
    assert report.blocked == [slug]
    assert produce_calls == 0
    blocked = incidents.read_blocked_incident(tmp_path / "topics/logs" / slug / "blocked.txt", "001")
    assert blocked is not None and blocked.code == "product_review.unchanged_product"
    assert blocked.station == "revise_product"
    assert blocked.details["owner_role"]

    ledger = runner.read_fix_ledger(tmp_path, slug)
    assert len(ledger) == 1
    assert ledger[0]["outcome"] == "no_change"
    assert ledger[0]["step"] == "revise_product"
    assert "Thiếu thông số" in ledger[0]["rejection"]
    assert not incidents.open_tickets(tmp_path)

    prompt_block = runner._fix_ledger_prompt_block(tmp_path, slug, revision="001", step="revise_product")
    assert "không đổi tệp vì:" in prompt_block


def test_three_consecutive_no_change_turns_open_dev_ticket_across_dispatch_hashes(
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
    stale = legacy_doctor_question(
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
    assert stop.kind == 'await_dev'
    assert stop.ticket_id
    ticket = incidents.read_ticket(tmp_path, stop.ticket_id)
    assert ticket['station'] == 'revise_product'
    assert doctor_questions.open_question(tmp_path, slug)['id'] == stale['id']
    decision.prepare_action(tmp_path, slug)
    assert doctor_questions.open_question(tmp_path, slug) is None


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


def test_scope_expansion_no_change_opens_dev_ticket_immediately(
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
    assert not report.waiting_doctor
    assert doctor_questions.open_question(tmp_path, slug) is None
    ticket, = incidents.open_tickets(tmp_path)
    assert ticket['klass'] == 'code_defect'
    assert runner.read_fix_ledger(tmp_path, slug)[-1]['outcome'] == 'no_change'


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
    assert not report.waiting_doctor
    assert doctor_questions.open_question(tmp_path, slug) is None
    ticket, = incidents.open_tickets(tmp_path)
    assert ticket['klass'] == 'code_defect'
    assert runner.read_fix_ledger(tmp_path, slug)[-1]['outcome'] == 'no_change'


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
    assert not report.waiting_doctor
    assert doctor_questions.open_question(tmp_path, slug) is None
    ticket, = incidents.open_tickets(tmp_path)
    assert ticket['klass'] == 'code_defect'
    assert runner.read_fix_ledger(tmp_path, slug)[-1]['outcome'] == 'no_change'


def test_revise_product_remaining_assets_open_dev_ticket(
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
    assert not report.waiting_doctor
    assert doctor_questions.open_question(tmp_path, slug) is None
    ticket, = incidents.open_tickets(tmp_path)
    assert ticket['klass'] == 'code_defect'
    assert runner.read_fix_ledger(tmp_path, slug)[-1]['outcome'] == 'no_change'


@pytest.mark.parametrize(
    ("repair_timing", "render_has_s18", "expected_outcome"),
    [
        pytest.param("during_run", True, "accepted", id="partial-repair"),
        pytest.param("before_run", True, "accepted", id="prior-repair"),
        pytest.param("unchanged", True, "no_change", id="no-repair"),
        pytest.param("during_run", False, "accepted", id="scene-missing-from-render"),
    ],
)
def test_revise_product_compares_assigned_assets_to_reviewed_render(
    tmp_path: Path, monkeypatch, repair_timing: str, render_has_s18: bool, expected_outcome: str,
) -> None:
    from healthvideo.workflows import product_review, repair_service

    project, rev, _ = _setup_station12_revise_project(tmp_path)
    slug = project.name
    board_path = rev / "storyboard/storyboard.yaml"
    board = read_yaml(board_path)
    skin = "skin_barrier_cross_section"
    esophagus = "esophagus_wall_penetration"
    for scene, scene_id, subject in zip(board["scenes"][2:4], ("S17", "S18"), (skin, esophagus), strict=True):
        scene["id"] = scene_id
        scene["anatomy"]["subject"] = subject
        scene.pop("beats", None)
    rendered_scenes = [scene for scene in board["scenes"] if render_has_s18 or scene["id"] != "S18"]
    (rev / "renders/render-input.json").write_text(json.dumps({"scenes": rendered_scenes}), encoding="utf-8")
    if repair_timing == "before_run":
        board["scenes"][3]["anatomy"]["subject"] = skin
    # Preserve the reviewed-render setup so the runner reaches revise_product.
    before_times = board_path.stat()
    write_yaml_atomic(board_path, board)
    os.utime(board_path, ns=(before_times.st_atime_ns, before_times.st_mtime_ns))
    before_bytes = board_path.read_bytes()

    guide_path = tmp_path / "topics/logs" / slug / "leader-guidance.yaml"
    write_yaml_atomic(guide_path, {
        "revision": "001",
        "step": "revise_product",
        "role": "storyboard_director",
        "source": "repair-needs-asset",
        "scenes": ["S17", "S18"],
        "brief": "Rà lại hình ở S17 và S18.",
    })
    handoffs = []

    def ask_after_repair(*_, scenes=None):
        handoffs.append(scenes)
        return False

    monkeypatch.setattr(repair_service, "ask_after_existing_asset_repair", ask_after_repair)

    def invoke(slots, prompt, *, step, log_dir, **_):
        assert step == "revise_product"
        if repair_timing == "during_run":
            board = read_yaml(board_path)
            board["scenes"][3]["anatomy"]["subject"] = skin
            write_yaml_atomic(board_path, board)
        return AgentResult(slots[0].cli, True, False, log_dir / "revise.log")

    produce_calls = []
    deps = runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda _: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda _: None,
        python_steps={"produce": produce_calls.append},
        changed_code_paths=lambda _: [],
        invoke=invoke,
        visual_review_pending=lambda _: False,
    )
    report = runner.run_queue(tmp_path, deps, once=True)

    attempts = runner.read_fix_ledger(tmp_path, slug)
    assert [attempt["outcome"] for attempt in attempts] == [expected_outcome], [
        attempt["rejection"] for attempt in attempts
    ]
    if expected_outcome == "accepted":
        assert not handoffs
        assert not report.blocked and not report.waiting_doctor
        assert not incidents.open_tickets(tmp_path)
        assert produce_calls == [project]
        assert not guide_path.exists()
        assert (rev / product_review.REBUILD_MARKER).is_file()
        scenes = read_yaml(board_path)["scenes"]
        assert [scene["anatomy"]["subject"] for scene in scenes if scene["id"] in {"S17", "S18"}] == [skin, skin]
    else:
        assert handoffs == [["S17", "S18"]]
        assert not produce_calls
        assert board_path.read_bytes() == before_bytes
        ticket, = incidents.open_tickets(tmp_path)
        assert ticket["klass"] == "code_defect"
