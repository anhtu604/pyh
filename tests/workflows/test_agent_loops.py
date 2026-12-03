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
