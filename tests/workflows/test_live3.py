from datetime import UTC, datetime

import pytest

from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.domain.queue import QueueEntry
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.storage.queue import add_to_queue
from healthvideo.workflows import (
    decision,
    doctor_questions,
    guidance,
    holds,
    incidents,
    runner,
    storyboard_parts,
)
from healthvideo.workflows.gate_review import GateKind, approve_gate
from tests.helpers import create_v2_project_fixture


def test_submitted_produce_without_progress_has_a_durable_exit(tmp_path):
    topic = QueueEntry(slug="muoi-va-huyet-ap-v2", title="Test selection", question="Test?", added="2026-12-03")
    add_to_queue(tmp_path, topic)
    project = create_v2_project_fixture(tmp_path / "projects", state=WorkflowState.AWAITING_MEDICAL_REVIEW)
    state = WorkflowState.MEDICALLY_APPROVED
    approve_gate(project, GateKind.MEDICAL, reviewer="Fixture", now=datetime.now(UTC))
    calls = []
    deps = runner.RunDeps(
        create_project=lambda *_: project, read_state=lambda _: state, reject_note=lambda _: None,
        python_steps={"produce": calls.append}, changed_code_paths=lambda _: [],
    )
    runner.run_queue(tmp_path, deps, once=True)
    action = decision.next_action(tmp_path, project.name)
    assert action.incident.code == "decision.no_exit"
    runner.run_queue(tmp_path, deps)
    action = decision.next_action(tmp_path, project.name)
    assert action.kind == "await_dev" and action.ticket_id
    assert calls == [project]


def test_automated_guidance_expires_when_its_target_changes(tmp_path):
    project = create_v2_project_fixture(tmp_path / "projects", state=WorkflowState.DRAFT_READY)
    target = incidents.Target(file="storyboard/storyboard.yaml")
    failure = incidents.Incident("001", "storyboard_design", "agent.validation.storyboard", target,
                                 "", "deterministic_data")
    path = runner._leader_guidance_path(tmp_path, project.name)
    data = {"revision": "001", "step": "storyboard_design", "guidance_version": guidance.VERSION,
            "origin": guidance.binding(project, failure), "brief": "Repair scoped storyboard"}
    write_yaml_atomic(path, data)
    assert runner._active_leader_guidance(tmp_path, project) == data
    board = project / "revisions/001" / target.file
    board.write_bytes(board.read_bytes() + b"\n")
    assert runner._active_leader_guidance(tmp_path, project) is None
    assert path.is_file()

    write_yaml_atomic(path, {**data, "origin": guidance.binding(project, failure)})
    assert runner._active_leader_guidance(tmp_path, project) is not None
    holds.write_repair(holds.path_for(tmp_path, project.name), {
        "revision": "001", "phase": "validated", "incident_key": failure.key(),
    })
    assert runner._active_leader_guidance(tmp_path, project) is None


@pytest.mark.parametrize('requires_change', [False, True])
def test_targeted_storyboard_failure_respects_medical_lock(tmp_path, monkeypatch, requires_change):
    project = create_v2_project_fixture(tmp_path / "projects", state=WorkflowState.AWAITING_MEDICAL_REVIEW)
    approve_gate(project, GateKind.MEDICAL, reviewer="Fixture", now=datetime.now(UTC))
    topic = QueueEntry(slug=project.name, title="Test locked storyboard", question="Test?", added="2026-12-03")
    revision = project / "revisions/001"
    board = revision / "storyboard/storyboard.yaml"
    before = board.read_bytes()
    failure = incidents.Incident("001", "storyboard_design", "needs_asset.credit_card",
                                 incidents.Target(file="storyboard/storyboard.yaml", scene="S01"),
                                 "", "content_quality", "CreditCard requires used asset metadata")
    if requires_change:
        failure = incidents.Incident(
            "001", "storyboard_design", "agent.validation.storyboard",
            incidents.Target(file="script/script.yaml", scene="S01"), "", "deterministic_data",
            "Cần sửa lời đọc đã duyệt.",
        )
    monkeypatch.setattr(runner, "storyboard_failure", lambda _: failure)
    monkeypatch.setattr(storyboard_parts, "enabled", lambda _: True)
    calls = []
    deps = runner.RunDeps(
        create_project=lambda *_: project, read_state=lambda _: WorkflowState.MEDICALLY_APPROVED,
        reject_note=lambda _: None, python_steps={}, changed_code_paths=lambda _: [],
        invoke=lambda *_, **kw: calls.append(kw),
    )
    outcome, *_ = runner._run_agent_invocation(
        tmp_path, deps, topic, project, runner.RunReport(),
        step="storyboard_design", brief_context="", log_dir=tmp_path / "topics/logs" / project.name,
    )
    question = doctor_questions.open_question(tmp_path, project.name)
    assert outcome == "blocked" and not calls
    assert board.read_bytes() == before
    action = decision.next_action(tmp_path, project.name)
    if requires_change:
        assert question['kind'] == 'medical_content'
        assert action.question_id == question['id']
        assert {option['action'] for option in question['options']} == {'revise_script', 'reassess_evidence'}
    else:
        assert question is None
        assert action.step == 'revise_product'
        guidance_row = read_yaml(runner._leader_guidance_path(tmp_path, project.name))
        assert guidance_row['role'] == 'storyboard_director'
