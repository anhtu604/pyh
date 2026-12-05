"""Comprehensive ticket-release tests across all runnable stations, PYH-001 reproduction, and AST guards."""

from __future__ import annotations

import ast
import json
import os
import time
import typing
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from healthvideo.agents import AgentResult
from healthvideo.domain.gate_review import GateKind
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.domain.queue import QueueEntry
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.storage.queue import add_to_queue
from healthvideo.workflows import (
    app_update,
    decision,
    gate_review,
    holds,
    incidents,
    production_retry,
    repair_service,
    runner,
    shorts_plan,
    storyboard_parts,
)
from healthvideo.workflows import product_review as pr
from tests.helpers import (
    create_long_form_project_fixture,
    create_v2_project_fixture,
    write_critic_review_fixture,
)

ALL_RUNNABLE_STATIONS: list[str] = sorted(
    runner.AGENT_STEPS | set(production_retry.STATION_MODULES) | {"submit_medical", "submit_video"}
)


def _assert_all_runnable_stations_complete() -> None:
    expected = set(typing.get_args(runner.StepKind)) - {"create"}
    assert set(ALL_RUNNABLE_STATIONS) == expected


def _journal_releases(root: Path, slug: str, *, why: str | None = None) -> list[dict[str, Any]]:
    journal = incidents._read_journal(holds.path_for(root, slug))
    releases: list[dict[str, Any]] = []
    for row in journal["incidents"]:
        for rel in row.get("releases", ()):
            if why is None or rel.get("why") == why:
                releases.append(rel)
    return releases


def _setup_station_fixture(
    root: Path,
    station: str,
) -> tuple[Path, QueueEntry, runner.RunDeps, callable]:
    """Create a clean project fixture and RunDeps that dispatch `station` directly.

    Returns (project_dir, queue_entry, failing_deps, mutate_inputs_fn).
    """
    slug = "muoi-va-huyet-ap-v2"
    entry = QueueEntry(slug=slug, title="Ăn mặn và tăng huyết áp", question="Q?", added="2026-12-01")
    add_to_queue(root, entry)

    state: WorkflowState
    reject_note_val: str | None = None
    posts_ready = lambda _: True
    shorts_ready = lambda _: True
    visual_pending = lambda _: False
    product_pending = lambda _: False
    storyboard_ready = lambda _: True
    voice_prep_ready = lambda _: True
    expert_brief_ready = lambda _: True

    if station == "research":
        project = create_v2_project_fixture(root / "projects", state=WorkflowState.TOPIC_SELECTED)
        state = WorkflowState.TOPIC_SELECTED
    elif station == "draft":
        project = create_v2_project_fixture(root / "projects", state=WorkflowState.EVIDENCE_READY)
        brief_path = project / "revisions/001/evidence/expert-brief.md"
        brief_path.parent.mkdir(parents=True, exist_ok=True)
        brief_path.write_text("# Expert brief\n", encoding="utf-8")
        state = WorkflowState.EVIDENCE_READY
    elif station == "storyboard_design":
        project = create_v2_project_fixture(root / "projects", state=WorkflowState.DRAFT_READY)
        state = WorkflowState.DRAFT_READY
        storyboard_ready = lambda _: False
    elif station == "voice_prep":
        project = create_v2_project_fixture(root / "projects", state=WorkflowState.DRAFT_READY)
        state = WorkflowState.DRAFT_READY
        voice_prep_ready = lambda _: False
    elif station == "script_review":
        project = create_v2_project_fixture(root / "projects", state=WorkflowState.DRAFT_READY)
        rev = project / "revisions/001"
        (rev / "reviews/script-review-log.yaml").unlink(missing_ok=True)
        (rev / "reviews/script-review.yaml").unlink(missing_ok=True)
        storyboard_parts.enabled(rev)
        state = WorkflowState.DRAFT_READY
    elif station == "submit_medical":
        project = create_v2_project_fixture(root / "projects", state=WorkflowState.DRAFT_READY)
        state = WorkflowState.DRAFT_READY
    elif station == "posts":
        project = create_v2_project_fixture(root / "projects", state=WorkflowState.AWAITING_MEDICAL_REVIEW)
        gate_review.approve_gate(project, GateKind.MEDICAL, reviewer="Fixture", now=datetime(2026, 12, 1, tzinfo=UTC))
        state = WorkflowState.MEDICALLY_APPROVED
        posts_ready = lambda _: False
    elif station == "shorts_plan":
        project = create_v2_project_fixture(root / "projects", state=WorkflowState.AWAITING_MEDICAL_REVIEW)
        gate_review.approve_gate(project, GateKind.MEDICAL, reviewer="Fixture", now=datetime(2026, 12, 1, tzinfo=UTC))
        state = WorkflowState.MEDICALLY_APPROVED
        shorts_ready = lambda _: False
    elif station == "visual_review":
        project = create_v2_project_fixture(root / "projects", state=WorkflowState.AWAITING_MEDICAL_REVIEW)
        gate_review.approve_gate(project, GateKind.MEDICAL, reviewer="Fixture", now=datetime(2026, 12, 1, tzinfo=UTC))
        state = WorkflowState.MEDICALLY_APPROVED
        visual_pending = lambda _: True
    elif station == "produce":
        project = create_v2_project_fixture(root / "projects", state=WorkflowState.AWAITING_MEDICAL_REVIEW)
        gate_review.approve_gate(project, GateKind.MEDICAL, reviewer="Fixture", now=datetime(2026, 12, 1, tzinfo=UTC))
        state = WorkflowState.MEDICALLY_APPROVED
    elif station == "product_review":
        project = create_v2_project_fixture(root / "projects", state=WorkflowState.AWAITING_MEDICAL_REVIEW)
        gate_review.approve_gate(project, GateKind.MEDICAL, reviewer="Fixture", now=datetime(2026, 12, 1, tzinfo=UTC))
        rev = project / "revisions/001"
        (rev / "renders").mkdir(parents=True, exist_ok=True)
        (rev / pr.RENDER_MANIFEST).write_text(json.dumps({"version": 1, "input_hash": "1" * 64}), encoding="utf-8")
        (rev / "renders/video.mp4").write_bytes(b"synthetic-mp4")
        pr.hold(rev, "1" * 64)
        t_src = time.time_ns() - 600_000_000_000
        t_rnd = time.time_ns() - 60_000_000_000
        for p in [*rev.rglob("*.yaml"), project / "project.yaml"]:
            if p.is_file():
                os.utime(p, ns=(t_src, t_src))
        for p in (rev / "renders/video.mp4", rev / pr.RENDER_MANIFEST):
            os.utime(p, ns=(t_rnd, t_rnd))
        manifest = read_yaml(project / "project.yaml")
        write_yaml_atomic(project / "project.yaml", {**manifest, "state": WorkflowState.PRODUCTION_IN_PROGRESS.value})
        state = WorkflowState.PRODUCTION_IN_PROGRESS
        product_pending = lambda _: True
    elif station == "revise_product":
        project = create_v2_project_fixture(root / "projects", state=WorkflowState.AWAITING_MEDICAL_REVIEW)
        gate_review.approve_gate(project, GateKind.MEDICAL, reviewer="Fixture", now=datetime(2026, 12, 1, tzinfo=UTC))
        rev = project / "revisions/001"
        (rev / "renders").mkdir(parents=True, exist_ok=True)
        (rev / pr.RENDER_MANIFEST).write_text(json.dumps({"version": 1, "input_hash": "1" * 64}), encoding="utf-8")
        (rev / "renders/video.mp4").write_bytes(b"synthetic-mp4")
        pr.hold(rev, "1" * 64)
        write_yaml_atomic(
            rev / pr.REPORT,
            {
                "scores": {**dict.fromkeys(pr.CRITERIA, 8), "nhip_dung": 5},
                "summary": "S01 cần chỉnh nhịp.",
                "issues": [{
                    "at": "S01",
                    "criterion": "nhip_dung",
                    "problem": "Nhịp chậm.",
                    "fix": "Chỉnh motion S01.",
                    "fixable": True,
                }],
            },
        )
        pr.record_review(project, pr.render_hash(project))
        t_src = time.time_ns() - 600_000_000_000
        t_rnd = time.time_ns() - 60_000_000_000
        for p in [*rev.rglob("*.yaml"), project / "project.yaml"]:
            if p.is_file():
                os.utime(p, ns=(t_src, t_src))
        for p in (rev / "renders/video.mp4", rev / pr.RENDER_MANIFEST):
            os.utime(p, ns=(t_rnd, t_rnd))
        manifest = read_yaml(project / "project.yaml")
        write_yaml_atomic(project / "project.yaml", {**manifest, "state": WorkflowState.PRODUCTION_IN_PROGRESS.value})
        state = WorkflowState.PRODUCTION_IN_PROGRESS
        product_pending = lambda _: True
    elif station == "submit_video":
        project = create_v2_project_fixture(root / "projects", state=WorkflowState.AWAITING_MEDICAL_REVIEW)
        gate_review.approve_gate(project, GateKind.MEDICAL, reviewer="Fixture", now=datetime(2026, 12, 1, tzinfo=UTC))
        rev = project / "revisions/001"
        (rev / "renders").mkdir(parents=True, exist_ok=True)
        (rev / pr.RENDER_MANIFEST).write_text(json.dumps({"version": 1, "input_hash": "1" * 64}), encoding="utf-8")
        (rev / "renders/video.mp4").write_bytes(b"synthetic-mp4")
        pr.hold(rev, "1" * 64)
        write_critic_review_fixture(project, product=True)
        t_src = time.time_ns() - 600_000_000_000
        t_rnd = time.time_ns() - 60_000_000_000
        for p in [*rev.rglob("*.yaml"), project / "project.yaml"]:
            if p.is_file():
                os.utime(p, ns=(t_src, t_src))
        for p in (rev / "renders/video.mp4", rev / pr.RENDER_MANIFEST):
            os.utime(p, ns=(t_rnd, t_rnd))
        manifest = read_yaml(project / "project.yaml")
        write_yaml_atomic(project / "project.yaml", {**manifest, "state": WorkflowState.PRODUCTION_IN_PROGRESS.value})
        state = WorkflowState.PRODUCTION_IN_PROGRESS
        product_pending = lambda _: True
    elif station == "revise_medical":
        project = create_v2_project_fixture(root / "projects", state=WorkflowState.AWAITING_MEDICAL_REVIEW)
        gate_review.reject_gate(
            project, GateKind.MEDICAL, reviewer="Doc", reason="L01: làm rõ liều dùng.",
            resume_state=WorkflowState.DRAFT_READY, now=datetime(2026, 12, 1, tzinfo=UTC),
        )
        state = WorkflowState.NEEDS_MEDICAL_REVISION
        reject_note_val = "L01: làm rõ liều dùng."
    elif station == "revise_production":
        project = create_v2_project_fixture(root / "projects", state=WorkflowState.AWAITING_MEDICAL_REVIEW)
        gate_review.approve_gate(project, GateKind.MEDICAL, reviewer="Fixture", now=datetime(2026, 12, 1, tzinfo=UTC))
        rev = project / "revisions/001"
        (rev / "renders").mkdir(parents=True, exist_ok=True)
        (rev / pr.RENDER_MANIFEST).write_text(json.dumps({"version": 1, "input_hash": "1" * 64}), encoding="utf-8")
        (rev / "renders/video.mp4").write_bytes(b"synthetic-mp4")
        (rev / "reviews").mkdir(parents=True, exist_ok=True)
        (rev / "reviews/video-qa.json").write_text(
            json.dumps({"status": "render_complete", "codec": "h264", "issues": []}), encoding="utf-8"
        )
        write_critic_review_fixture(project, product=True)
        manifest = read_yaml(project / "project.yaml")
        write_yaml_atomic(project / "project.yaml", {**manifest, "state": WorkflowState.AWAITING_VIDEO_REVIEW.value})
        gate_review.reject_gate(
            project, GateKind.VIDEO, reviewer="Doc", reason="S01: chỉnh nhịp cảnh.",
            resume_state=WorkflowState.PRODUCTION_IN_PROGRESS, now=datetime(2026, 12, 1, tzinfo=UTC),
        )
        state = WorkflowState.NEEDS_PRODUCTION_REVISION
        reject_note_val = "S01: chỉnh nhịp cảnh."
    else:
        raise AssertionError(f"Unhandled station: {station}")

    invoked: list[str] = []

    def fail_incident() -> incidents.Incident:
        return incidents.Incident(
            revision="001",
            station=station,
            code=f"fixture.{station}_failed",
            target=incidents.Target(field=f"fixture.{station}"),
            input_hash="",
            klass="deterministic_data",
            message=f"{station} deterministic failure",
        )

    def fake_invoke(slots, prompt, *, step, log_dir, **_):
        invoked.append(step)
        raise incidents.ValidationIncidentError(fail_incident())

    def fake_python_step(proj: Path) -> None:
        invoked.append(station)
        raise incidents.ValidationIncidentError(fail_incident())

    python_steps: dict[str, Any] = {}
    if station in {"produce", "submit_medical", "submit_video"}:
        python_steps[station] = fake_python_step

    deps = runner.RunDeps(
        create_project=lambda *_: pytest.fail("project already exists"),
        read_state=lambda _: state,
        reject_note=lambda _: reject_note_val,
        python_steps=python_steps,
        changed_code_paths=lambda _: [],
        invoke=fake_invoke,
        posts_ready=posts_ready,
        shorts_plan_ready=shorts_ready,
        visual_review_pending=visual_pending,
        product_review_pending=product_pending,
        storyboard_ready=storyboard_ready,
        voice_prep_ready=voice_prep_ready,
        expert_brief_ready=expert_brief_ready,
        parallel_branches=False,
    )

    def mutate_inputs(tag: str) -> None:
        if station == "produce":
            note_file = project / "revisions/001/posts/retry-note.txt"
            note_file.parent.mkdir(parents=True, exist_ok=True)
            note_file.write_text(f"retry-{tag}\n", encoding="utf-8")
        elif station in {"submit_medical", "submit_video"}:
            write_yaml_atomic(project / "revisions/001/workflow.yaml", {"reason": f"retry-{tag}"})
        else:
            q_path = root / "topics/queue.yaml"
            q_data = read_yaml(q_path)
            q_data["entries"][0]["doctor_note"] = f"retry-{tag}"
            write_yaml_atomic(q_path, q_data)

    return project, entry, deps, invoked, fail_incident, mutate_inputs


@pytest.mark.usefixtures("fake_factory_wake")
@pytest.mark.parametrize("factory_running", [False, True])
@pytest.mark.parametrize("station", ALL_RUNNABLE_STATIONS)
def test_ticket_release_grants_exactly_one_run_across_all_stations(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    station: str,
    factory_running: bool,
) -> None:
    _assert_all_runnable_stations_complete()

    clock = [datetime(2026, 12, 5, 10, 0, 0, tzinfo=UTC)]

    def tick() -> datetime:
        clock[0] += timedelta(seconds=1)
        return clock[0]

    monkeypatch.setattr(incidents, "_now", tick)
    monkeypatch.setattr(production_retry, "_now", tick)
    monkeypatch.setattr(app_update, "startup_version", lambda: {"hash": "abc1234", "date": "2026-12-01T10:00:00+00:00"})
    monkeypatch.setattr(repair_service, "_active", lambda *_: False)
    monkeypatch.setattr(
        repair_service,
        "_ask",
        lambda *a, **kw: (_ for _ in ()).throw(ValueError("fixture diagnosis deferred")),
    )

    project, _, failing_deps, invoked, make_inc, mutate_inputs = _setup_station_fixture(tmp_path, station)
    slug = project.name

    # 1. Exhaust technical budget (_MAX_TECHNICAL_ATTEMPTS failures) and open dev ticket.
    for idx in range(incidents._MAX_TECHNICAL_ATTEMPTS):
        incidents.record_attempt(
            tmp_path, slug, replace(make_inc(), input_hash=f"pre-{idx}", message=f"pre failure {idx}"), "failed",
        )
    ticket_inc = replace(make_inc(), input_hash="pre-ticket", klass="code_defect")
    assert incidents.preview_decision(tmp_path, slug, ticket_inc).action == "ticket"
    ticket_path = incidents.open_ticket(tmp_path, slug, ticket_inc, cause=f"Exhausted {station}")
    ticket_id = ticket_path.stem
    if factory_running:
        incidents.write_blocked(holds.path_for(tmp_path, slug), f"Chờ dev lead sửa code: {station}", ticket_inc)

    awaiting = decision.next_action(tmp_path, slug)
    assert awaiting.kind == "await_dev"
    assert awaiting.ticket_id == ticket_id

    # 2. Close ticket with a distinct commit.
    incidents.close_ticket(tmp_path, ticket_id, commit="def5678")

    # 3. Poll decision/repair multiple times BEFORE runner executes.
    if factory_running:
        for _ in range(3):
            repair_service.repair_once(tmp_path, slug)

    for _ in range(3):
        act = decision.next_action(tmp_path, slug)
        assert act.kind == "run"
        prep = decision.prepare_action(tmp_path, slug)
        assert prep.kind == "run"

    releases_before = _journal_releases(tmp_path, slug, why="ticket_fixed")
    assert len(releases_before) == 1
    assert "used_at" not in releases_before[0]
    assert "dispatched_at" not in releases_before[0]

    # 4. Run runner.run_queue once -> target station invoked EXACTLY ONCE and release fully consumed.
    runner.run_queue(tmp_path, failing_deps, once=True)
    assert invoked == [station]

    releases_after = _journal_releases(tmp_path, slug, why="ticket_fixed")
    assert len(releases_after) == 1
    assert releases_after[0].get("used_at")
    assert releases_after[0].get("dispatched_at")

    # 5. Subsequent run_queue / repair_once without another ticket close MUST NOT invoke station again.
    runner.run_queue(tmp_path, failing_deps, once=True)
    assert invoked == [station]
    if factory_running:
        repair_service.repair_once(tmp_path, slug)
        runner.run_queue(tmp_path, failing_deps, once=True)
        assert invoked == [station]

    # 6. Fail up to _MAX_TECHNICAL_ATTEMPTS after the release -> dev ticket opens again.
    mutate_inputs("second-attempt-after-release")
    runner.run_queue(tmp_path, failing_deps, once=True)
    assert invoked == [station, station]

    open_tickets = incidents.open_tickets(tmp_path)
    assert len(open_tickets) == 1
    assert open_tickets[0]["status"] == "open"
    assert open_tickets[0]["station"] == station
    assert decision.next_action(tmp_path, slug).kind == "await_dev"
    assert decision.next_action(tmp_path, slug).ticket_id == open_tickets[0]["id"]


@pytest.mark.usefixtures("fake_factory_wake")
def test_shorts_plan_input_hash_change_after_commit_runs_once_and_succeeds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reproduce PYH-001 shorts_plan: H1, H2 failed -> ticket on H3 -> close -> H4 runs once & succeeds."""
    clock = [datetime(2026, 12, 5, 11, 0, 0, tzinfo=UTC)]

    def tick() -> datetime:
        clock[0] += timedelta(seconds=1)
        return clock[0]

    monkeypatch.setattr(incidents, "_now", tick)
    monkeypatch.setattr(production_retry, "_now", tick)
    monkeypatch.setattr(app_update, "startup_version", lambda: {"hash": "abc1234", "date": "2026-12-01T10:00:00+00:00"})
    monkeypatch.setattr(repair_service, "_active", lambda *_: False)

    entry = QueueEntry(slug="muoi-va-huyet-ap-v2", title="Fixture", question="Test?", added="2026-12-05")
    add_to_queue(tmp_path, entry)
    project = create_long_form_project_fixture(tmp_path / "projects")
    slug = project.name
    gate_review.approve_gate(project, GateKind.MEDICAL, reviewer="Fixture", now=datetime(2026, 12, 5, tzinfo=UTC))
    manifest_path = project / "project.yaml"
    write_yaml_atomic(manifest_path, {**read_yaml(manifest_path), "state": WorkflowState.PRODUCTION_IN_PROGRESS.value})

    target = incidents.Target(file=shorts_plan.SHORTS_PLAN_ARTIFACT)
    h1_inc = incidents.Incident("001", "shorts_plan", "dispatch", target, "H1", "deterministic_data")
    h2_inc = incidents.Incident("001", "shorts_plan", "dispatch", target, "H2", "deterministic_data")
    h3_inc = incidents.Incident("001", "shorts_plan", "dispatch", target, "H3", "code_defect")
    incidents.record_attempt(tmp_path, slug, h1_inc, "failed")
    incidents.record_attempt(tmp_path, slug, h2_inc, "failed")
    ticket_path = incidents.open_ticket(tmp_path, slug, h3_inc, cause="Exhausted shorts_plan")
    incidents.write_blocked(holds.path_for(tmp_path, slug), "Chờ dev lead sửa code: shorts_plan", h3_inc)

    incidents.close_ticket(tmp_path, ticket_path.stem, commit="def5678")

    # Simulate commit changing prompt/skill/code hash -> input_hash becomes H4.
    q_path = tmp_path / "topics/queue.yaml"
    q_data = read_yaml(q_path)
    q_data["entries"][0]["doctor_note"] = "commit-def5678-H4"
    write_yaml_atomic(q_path, q_data)

    for _ in range(3):
        repair_service.repair_once(tmp_path, slug)
        assert decision.next_action(tmp_path, slug).kind == "run"
        assert decision.prepare_action(tmp_path, slug).kind == "run"

    calls: list[str] = []

    def invoke_success(slots, prompt, *, log_dir, role, step, **_):
        calls.append(role)
        proposal = tmp_path / "shorts-input.yaml"
        write_yaml_atomic(proposal, {"clips": [{
            "id": "CL01", "title": "Fixture", "hook_text": "Hook",
            "start_scene_id": "S01", "end_scene_id": "S02", "target_seconds": 66,
            "caption": "Caption", "safety_caveat": "Giữ cảnh báo", "safe_zone_checked": True,
        }]})
        shorts_plan.save_shorts_plan(project, proposal)
        return AgentResult(slots[0].cli, True, False, log_dir / f"{step}.log")

    deps = runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda _: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda _: None,
        python_steps={"produce": lambda _: None},
        changed_code_paths=lambda _: [],
        invoke=invoke_success,
        posts_ready=lambda _: True,
        shorts_plan_ready=shorts_plan.shorts_plan_ready,
        visual_review_pending=lambda _: False,
        product_review_pending=lambda _: False,
        parallel_branches=False,
    )
    report = runner.run_queue(tmp_path, deps, once=True)
    assert not report.blocked
    assert calls == ["shorts_producer"]
    assert not incidents.open_tickets(tmp_path)
    assert shorts_plan.shorts_plan_ready(project)


@pytest.mark.usefixtures("fake_factory_wake")
def test_shorts_plan_input_hash_change_fails_twice_reopens_ticket(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """After ticket_fixed + input_hash change, failing twice on H4 and H5 opens a dev ticket."""
    clock = [datetime(2026, 12, 5, 12, 0, 0, tzinfo=UTC)]

    def tick() -> datetime:
        clock[0] += timedelta(seconds=1)
        return clock[0]

    monkeypatch.setattr(incidents, "_now", tick)
    monkeypatch.setattr(production_retry, "_now", tick)
    monkeypatch.setattr(app_update, "startup_version", lambda: {"hash": "abc1234", "date": "2026-12-01T10:00:00+00:00"})
    monkeypatch.setattr(repair_service, "_active", lambda *_: False)

    entry = QueueEntry(slug="muoi-va-huyet-ap-v2", title="Fixture", question="Test?", added="2026-12-05")
    add_to_queue(tmp_path, entry)
    project = create_long_form_project_fixture(tmp_path / "projects")
    slug = project.name
    gate_review.approve_gate(project, GateKind.MEDICAL, reviewer="Fixture", now=datetime(2026, 12, 5, tzinfo=UTC))
    manifest_path = project / "project.yaml"
    write_yaml_atomic(manifest_path, {**read_yaml(manifest_path), "state": WorkflowState.PRODUCTION_IN_PROGRESS.value})

    target = incidents.Target(file=shorts_plan.SHORTS_PLAN_ARTIFACT)
    for h in ("H1", "H2"):
        incidents.record_attempt(
            tmp_path, slug, incidents.Incident("001", "shorts_plan", "dispatch", target, h, "deterministic_data"), "failed",
        )
    h3_inc = incidents.Incident("001", "shorts_plan", "dispatch", target, "H3", "code_defect")
    ticket_path = incidents.open_ticket(tmp_path, slug, h3_inc, cause="Exhausted shorts_plan")
    incidents.close_ticket(tmp_path, ticket_path.stem, commit="def5678")

    # Change input_hash to H4.
    q_path = tmp_path / "topics/queue.yaml"
    q_data = read_yaml(q_path)
    q_data["entries"][0]["doctor_note"] = "hash-H4"
    write_yaml_atomic(q_path, q_data)

    calls: list[str] = []

    def invoke_fail(slots, prompt, *, role, **_):
        calls.append(role)
        raise incidents.ValidationIncidentError(
            incidents.Incident("001", "shorts_plan", "dispatch", target, "", "deterministic_data", "shorts fail"),
        )

    deps = runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda _: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda _: None,
        python_steps={"produce": lambda _: None},
        changed_code_paths=lambda _: [],
        invoke=invoke_fail,
        posts_ready=lambda _: True,
        shorts_plan_ready=shorts_plan.shorts_plan_ready,
        visual_review_pending=lambda _: False,
        product_review_pending=lambda _: False,
        parallel_branches=False,
    )

    # First post-release failure on H4.
    runner.run_queue(tmp_path, deps, once=True)
    assert calls == ["shorts_producer"]
    assert not incidents.open_tickets(tmp_path)

    # Without input change, does not re-run.
    runner.run_queue(tmp_path, deps, once=True)
    assert calls == ["shorts_producer"]

    # Change input_hash to H5 -> 2nd failure after release re-opens a dev ticket.
    q_data = read_yaml(q_path)
    q_data["entries"][0]["doctor_note"] = "hash-H5"
    write_yaml_atomic(q_path, q_data)
    runner.run_queue(tmp_path, deps, once=True)
    assert calls == ["shorts_producer", "shorts_producer"]

    open_tickets = incidents.open_tickets(tmp_path)
    assert len(open_tickets) == 1
    assert open_tickets[0]["status"] == "open"
    assert decision.next_action(tmp_path, slug).kind == "await_dev"


@pytest.mark.usefixtures("fake_factory_wake")
def test_shorts_plan_legacy_used_at_without_dispatched_at_still_grants_one_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Backward compatibility: legacy ticket_fixed with used_at set (no dispatched_at) grants 1 run."""
    t_base = datetime(2026, 12, 5, 13, 0, 0, tzinfo=UTC)
    monkeypatch.setattr(repair_service, "_active", lambda *_: False)

    entry = QueueEntry(slug="muoi-va-huyet-ap-v2", title="Fixture", question="Test?", added="2026-12-05", doctor_note="legacy-H4")
    add_to_queue(tmp_path, entry)
    project = create_long_form_project_fixture(tmp_path / "projects")
    slug = project.name
    gate_review.approve_gate(project, GateKind.MEDICAL, reviewer="Fixture", now=t_base)
    manifest_path = project / "project.yaml"
    write_yaml_atomic(manifest_path, {**read_yaml(manifest_path), "state": WorkflowState.PRODUCTION_IN_PROGRESS.value})

    target = incidents.Target(file=shorts_plan.SHORTS_PLAN_ARTIFACT)
    h1_inc = incidents.Incident("001", "shorts_plan", "dispatch", target, "H1", "deterministic_data")
    h2_inc = incidents.Incident("001", "shorts_plan", "dispatch", target, "H2", "deterministic_data")
    h3_inc = incidents.Incident("001", "shorts_plan", "dispatch", target, "H3", "code_defect")
    incidents._record_attempt_at(tmp_path, slug, h1_inc, "failed", t_base + timedelta(seconds=1))
    incidents._record_attempt_at(tmp_path, slug, h2_inc, "failed", t_base + timedelta(seconds=2))

    # Seed legacy release where older repair_service set used_at without dispatched_at,
    # and no attempts exist at or after used_at.
    with incidents._journal(tmp_path, slug) as entries:
        ent = incidents._entry(entries, h3_inc)
        ent["releases"].append({
            "at": (t_base + timedelta(seconds=10)).isoformat(),
            "why": "ticket_fixed",
            "source": "legacy-ticket:fixed",
            "commit": "def5678",
            "used_at": (t_base + timedelta(seconds=11)).isoformat(),
        })

    for _ in range(3):
        assert decision.next_action(tmp_path, slug).kind == "run"
        assert decision.prepare_action(tmp_path, slug).kind == "run"

    calls: list[str] = []

    def invoke_success(slots, prompt, *, log_dir, role, step, **_):
        calls.append(role)
        proposal = tmp_path / "shorts-input.yaml"
        write_yaml_atomic(proposal, {"clips": [{
            "id": "CL01", "title": "Fixture", "hook_text": "Hook",
            "start_scene_id": "S01", "end_scene_id": "S02", "target_seconds": 66,
            "caption": "Caption", "safety_caveat": "Giữ cảnh báo", "safe_zone_checked": True,
        }]})
        shorts_plan.save_shorts_plan(project, proposal)
        return AgentResult(slots[0].cli, True, False, log_dir / f"{step}.log")

    deps = runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda _: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda _: None,
        python_steps={"produce": lambda _: None},
        changed_code_paths=lambda _: [],
        invoke=invoke_success,
        posts_ready=lambda _: True,
        shorts_plan_ready=shorts_plan.shorts_plan_ready,
        visual_review_pending=lambda _: False,
        product_review_pending=lambda _: False,
        parallel_branches=False,
    )
    report = runner.run_queue(tmp_path, deps, once=True)
    assert not report.blocked
    assert calls == ["shorts_producer"]
    releases = _journal_releases(tmp_path, slug, why="ticket_fixed")
    assert len(releases) == 1
    assert releases[0].get("used_at")
    assert releases[0].get("dispatched_at")


def _scan_module_ast(
    py_path: Path,
    repo_root: Path,
    dispatch_decide_calls: set[tuple[str, str]],
    incidents_decide_calls: set[tuple[str, str]],
    used_at_writes: set[tuple[str, str]],
) -> None:
    rel = py_path.relative_to(repo_root).as_posix()
    tree = ast.parse(py_path.read_text(encoding="utf-8-sig"), filename=rel)

    incident_module_aliases: set[str] = set()
    direct_incidents_decide_names: set[str] = set()
    direct_incidents_dispatch_names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if mod == "healthvideo.workflows" or mod.endswith(".workflows"):
                for alias in node.names:
                    if alias.name == "incidents":
                        incident_module_aliases.add(alias.asname or alias.name)
            elif mod == "healthvideo.workflows.incidents" or mod.endswith(".incidents"):
                for alias in node.names:
                    local = alias.asname or alias.name
                    if alias.name in {"decide", "_decide"}:
                        direct_incidents_decide_names.add(local)
                    elif alias.name == "dispatch_decide":
                        direct_incidents_dispatch_names.add(local)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "healthvideo.workflows.incidents":
                    incident_module_aliases.add(alias.asname or alias.name)

    fn_stack: list[str] = []

    class Visitor(ast.NodeVisitor):
        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            fn_stack.append(node.name)
            self.generic_visit(node)
            fn_stack.pop()

        def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
            fn_stack.append(node.name)
            self.generic_visit(node)
            fn_stack.pop()

        def _enclosing(self) -> str:
            return fn_stack[-1] if fn_stack else "<module>"

        def visit_Call(self, node: ast.Call) -> None:
            fn = node.func
            if isinstance(fn, ast.Attribute):
                if fn.attr == "dispatch_decide":
                    dispatch_decide_calls.add((rel, self._enclosing()))
                elif fn.attr in {"decide", "_decide"}:
                    base = fn.value
                    if (
                        (isinstance(base, ast.Name) and base.id in incident_module_aliases)
                        or (isinstance(base, ast.Attribute) and base.attr == "incidents")
                    ):
                        incidents_decide_calls.add((rel, self._enclosing()))
                elif (
                    fn.attr == "setdefault"
                    and rel != "src/healthvideo/workflows/incidents.py"
                    and node.args
                    and isinstance(node.args[0], ast.Constant)
                    and node.args[0].value == "used_at"
                ):
                    used_at_writes.add((rel, self._enclosing()))
            elif isinstance(fn, ast.Name):
                if fn.id == "dispatch_decide" or fn.id in direct_incidents_dispatch_names:
                    dispatch_decide_calls.add((rel, self._enclosing()))
                elif fn.id in direct_incidents_decide_names:
                    incidents_decide_calls.add((rel, self._enclosing()))
            self.generic_visit(node)

        def visit_Assign(self, node: ast.Assign) -> None:
            if rel != "src/healthvideo/workflows/incidents.py":
                for target in node.targets:
                    if (
                        isinstance(target, ast.Subscript)
                        and isinstance(target.slice, ast.Constant)
                        and target.slice.value == "used_at"
                    ):
                        used_at_writes.add((rel, self._enclosing()))
            self.generic_visit(node)

        def visit_Dict(self, node: ast.Dict) -> None:
            if rel != "src/healthvideo/workflows/incidents.py":
                for key in node.keys:
                    if isinstance(key, ast.Constant) and key.value == "used_at":
                        used_at_writes.add((rel, self._enclosing()))
            self.generic_visit(node)

    Visitor().visit(tree)


def test_no_unauthorized_release_consumption_call_sites() -> None:
    """AST guard locking all dispatch_decide, incidents.decide/_decide, and used_at write sites."""
    repo_root = Path(__file__).resolve().parents[2]
    src_root = repo_root / "src/healthvideo"

    dispatch_decide_calls: set[tuple[str, str]] = set()
    incidents_decide_calls: set[tuple[str, str]] = set()
    used_at_writes: set[tuple[str, str]] = set()

    for py_path in sorted(src_root.rglob("*.py")):
        _scan_module_ast(
            py_path,
            repo_root,
            dispatch_decide_calls,
            incidents_decide_calls,
            used_at_writes,
        )

    allowed_dispatch_decide = {
        ("src/healthvideo/workflows/runner.py", "_run_agent_invocation"),
        ("src/healthvideo/workflows/runner.py", "_execute_produce"),
        ("src/healthvideo/workflows/runner.py", "_execute_python_step"),
        ("src/healthvideo/workflows/runner.py", "_prepare_station07_visual"),
        ("src/healthvideo/workflows/repair_service.py", "_diagnose_once"),
        ("src/healthvideo/workflows/repair_service.py", "_repair_once"),
    }
    assert dispatch_decide_calls == allowed_dispatch_decide

    forbidden_modules = {
        "src/healthvideo/workflows/runner.py",
        "src/healthvideo/workflows/repair_service.py",
        "src/healthvideo/workflows/decision.py",
        "src/healthvideo/workflows/production_retry.py",
        "src/healthvideo/workflows/holds.py",
        "src/healthvideo/workflows/dashboard.py",
    }
    assert not {site for site in incidents_decide_calls if site[0] in forbidden_modules}

    allowed_legacy_decide = {
        ("src/healthvideo/workflows/dashboard_operations.py", "retry_project"),
        ("src/healthvideo/workflows/doctor_questions.py", "apply_script_answer"),
        ("src/healthvideo/workflows/doctor_questions.py", "ask"),
        ("src/healthvideo/workflows/doctor_questions.py", "answer"),
    }
    assert {site for site in incidents_decide_calls if site[0] != "src/healthvideo/workflows/incidents.py"} == (
        allowed_legacy_decide
    )

    assert used_at_writes == {("src/healthvideo/workflows/repair_service.py", "repair_asset_hold")}
