from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from healthvideo.workflows import decision, doctor_questions, incidents


@pytest.mark.parametrize("changed", [False, True])
@pytest.mark.parametrize("technical", [False, True])
def test_agent_loop_uses_consecutive_errors_across_input_hashes(tmp_path, changed, technical):
    failure = incidents.Incident(
        "001", "storyboard_design", "agent.validation.storyboard", incidents.Target(scene="S49"),
        "", "deterministic_data", "Number needs a citation",
    )
    now = datetime.now(UTC) - timedelta(minutes=10)
    for turn in range(3):
        message = f"Number {turn} needs a citation" if changed else " Number  needs a CITATION "
        observed = replace(failure, input_hash=f"input-{turn}", message=message,
                           evidence=(f"agent-{turn}.log",))
        outcome = "locked_output_discarded" if technical else "validation_rejected"
        incidents._record_attempt_at(tmp_path, "demo", observed, outcome, now + timedelta(seconds=turn))
        action = decision.agent_loop_action(tmp_path, "demo", failure.revision, failure.station)
        if turn < 2 or changed:
            assert action is None

    if changed:
        return
    assert action is not None
    stop = decision.prepare_exit(tmp_path, "demo", action)
    assert {f"agent-{turn}.log" for turn in range(3)}.issubset(stop.incident.evidence)
    if technical:
        ticket = incidents.read_ticket(tmp_path, stop.ticket_id)
        assert ticket["status"] == "open"
        assert set(stop.incident.evidence) == set(ticket["evidence"])
        incidents.close_ticket(tmp_path, stop.ticket_id, commit="fff0000")
    else:
        question = doctor_questions.open_question(tmp_path, "demo")
        assert question["id"] == stop.question_id
        assert question["options"][0]["id"] == "retry_repair_cycle"
        incidents.record_release(tmp_path, "demo", action.incident.key(), "doctor_decision")
    assert decision.agent_loop_action(tmp_path, "demo", failure.revision, failure.station) is None


@pytest.mark.parametrize("outcomes", [
    ["validation_rejected"] * 2 + ["agent_progress"] + ["validation_rejected"] * 2,
    ["validation_rejected"] * 5,
])
def test_agent_progress_or_changed_message_ends_the_streak(tmp_path, outcomes):
    failure = incidents.Incident(
        "001", "storyboard_design", "agent.validation.storyboard", incidents.Target(scene="S49"),
        "input", "deterministic_data", "Number needs a citation",
    )
    start = datetime.now(UTC)
    for i, outcome in enumerate(outcomes):
        observed = replace(failure, message="Other number needs a citation") if i == 2 else failure
        incidents._record_attempt_at(tmp_path, "demo", observed, outcome,
                                     start + timedelta(seconds=i))
    assert decision.agent_loop_action(tmp_path, "demo", failure.revision, failure.station) is None


@pytest.mark.parametrize("legacy_no_exit", [False, True])
def test_closed_loop_ticket_restarts_storyboard_and_requires_three_new_faults(tmp_path, monkeypatch, legacy_no_exit):
    from healthvideo.agents import AgentResult
    from healthvideo.workflows import factory_deps, runner
    from tests.helpers import create_v2_project_fixture

    project = create_v2_project_fixture(tmp_path / "projects")
    slug = project.name
    station = "storyboard_design"
    failure = incidents.Incident(
        "001", station, "agent.validation.storyboard", incidents.Target(file="storyboard/storyboard.yaml"),
        "", "deterministic_data" if legacy_no_exit else "code_defect",
        "Scene S03: visual must match explainer layer L1: anatomy_animation",
    )
    now = datetime.now(UTC) - timedelta(minutes=5)
    monkeypatch.setattr(incidents, "_now", lambda: now)

    def fail(turn):
        incidents._record_attempt_at(tmp_path, slug, replace(failure, input_hash=f"input-{turn}"),
                                     "validation_rejected", now)

    for turn in range(3):
        fail(turn)
        now += timedelta(seconds=1)
    action = decision.agent_loop_action(tmp_path, slug, "001", station)
    stop = decision.prepare_exit(tmp_path, slug, action)
    if legacy_no_exit:
        doctor_questions.answer(tmp_path, slug, stop.question_id, "retry_repair_cycle")
        stop = decision.prepare_exit(tmp_path, slug, action)
        assert incidents.read_ticket(tmp_path, stop.ticket_id)["code"] == "decision.no_exit"
    assert stop.kind == "await_dev"
    incidents.close_ticket(tmp_path, stop.ticket_id, commit="da5b9bf")
    assert decision.agent_loop_action(tmp_path, slug, "001", station) is None
    assert not incidents.open_tickets(tmp_path)

    calls = []

    def invoke(slots, prompt, *, log_dir, **kwargs):
        calls.append(kwargs["step"])
        log = log_dir / "storyboard.log"
        log.write_text("fixture storyboard attempt", encoding="utf-8")
        return AgentResult(agent=slots[0].cli, ok=True, quota_exhausted=False, log_path=log)

    deps = runner.RunDeps(
        create_project=lambda *_: project, read_state=factory_deps.read_state, reject_note=lambda _: None,
        python_steps={}, changed_code_paths=lambda _: [], invoke=invoke,
        storyboard_ready=lambda _: False,
    )
    entry = runner.QueueEntry(slug=slug, title="Fixture", question="Fixture?", added="2026-12-05")
    now += timedelta(seconds=1)
    runner._run_topic(tmp_path, deps, entry, runner.RunReport(), once=True)
    assert calls == [station]
    assert not incidents.open_tickets(tmp_path)
    assert decision.agent_loop_action(tmp_path, slug, "001", station) is None

    now = datetime.now(UTC)
    for turn in range(3, 5):
        now += timedelta(seconds=1)
        fail(turn)
        assert decision.agent_loop_action(tmp_path, slug, "001", station) is None
    now += timedelta(seconds=1)
    fail(5)
    next_loop = decision.agent_loop_action(tmp_path, slug, "001", station)
    next_stop = decision.prepare_exit(tmp_path, slug, next_loop)
    assert next_stop.kind == "await_dev"
    assert next_stop.ticket_id != stop.ticket_id
    assert incidents.read_ticket(tmp_path, stop.ticket_id)["status"] == "fixed"
    assert [ticket["id"] for ticket in incidents.open_tickets(tmp_path)] == [next_stop.ticket_id]
