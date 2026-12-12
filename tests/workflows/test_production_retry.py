"""Unit tests for production retry classification, backoff, fingerprint and corrupt-record safety."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.storage.files import write_yaml_atomic
from healthvideo.workflows import incidents, production_retry
from healthvideo.workflows.production_retry import (
    clear_retry,
    production_fingerprint,
    record_failure,
    retry_status,
)
from tests.helpers import hold_fixture_exists, read_hold_yaml


def _setup_project(root: Path, slug: str = "gout-test") -> Path:
    project = root / "projects" / slug
    (project / "revisions/001/storyboard").mkdir(parents=True, exist_ok=True)
    (project / "revisions/001/assets").mkdir(parents=True, exist_ok=True)
    (project / "revisions/001/reviews/visual").mkdir(parents=True, exist_ok=True)
    (project / "project.yaml").write_text("active_revision: '001'\n", encoding="utf-8")
    (project / "revisions/001/storyboard/storyboard.yaml").write_text("scenes: []\n", encoding="utf-8")
    (project / "revisions/001/assets/illustration.png").write_bytes(b"png-1")
    (project / "revisions/001/reviews/visual-review.yaml").write_text("status: pending\n", encoding="utf-8")
    (project / "revisions/001/reviews/visual/candidates.yaml").write_text("items: []\n", encoding="utf-8")
    return project


def _transient(message: str, code: str = "tts.vibi.connection") -> incidents.IncidentError:
    return incidents.IncidentError(incidents.Incident(
        "", "produce", code, incidents.Target(), "", "transient", message,
    ))


def test_validation_failure_blocks_immediately_until_input_changes(tmp_path: Path) -> None:
    project = _setup_project(tmp_path)
    state = WorkflowState.MEDICALLY_APPROVED

    initial = retry_status(tmp_path, project, state)
    assert initial == {
        "allowed": True,
        "kind": None,
        "attempts": 0,
        "reason": None,
        "retry_after": None,
    }

    record_failure(tmp_path, project, state, incidents.validation_error(
        "produce", "visual_budget.out_of_range", incidents.Target(file="storyboard/storyboard.yaml"),
        "visual budget failed: chart_crop",
    ))
    retry_file = tmp_path / "topics/logs/gout-test/production-retry.yaml"
    assert hold_fixture_exists(retry_file)
    stored = read_hold_yaml(retry_file)
    assert stored["kind"] == "validation"
    assert stored["attempts"] == 1
    assert stored["retry_after"] is None
    assert "visual budget failed" in stored["reason"]

    blocked = retry_status(tmp_path, project, state)
    assert blocked["allowed"] is False
    assert blocked["kind"] == "validation"
    assert blocked["attempts"] == 1

    # Modifying any tracked input changes the fingerprint and re-allows production.
    (project / "revisions/001/storyboard/storyboard.yaml").write_text("scenes: [changed]\n", encoding="utf-8")
    after_fix = retry_status(tmp_path, project, state)
    assert after_fix["allowed"] is True
    assert after_fix["attempts"] == 0


def test_ch01_zod_not_rerendered(tmp_path):
    from healthvideo.workflows import incidents

    project = _setup_project(tmp_path)
    state = WorkflowState.MEDICALLY_APPROVED
    board = project / "revisions/001/storyboard/storyboard.yaml"
    data = {"scenes": [{"id": "S19", "source_card": {"journal": ""}}, {"id": "S20", "visual": "old"}]}
    write_yaml_atomic(board, data)
    incident = incidents.Incident("001", "produce", "zod.too_small",
                                  incidents.Target(file="storyboard/storyboard.yaml",
                                                   scene="S19", field="source_card.journal"),
                                  "", "deterministic_data")
    error = RuntimeError("Chunk CH01 render failed")
    error.__cause__ = incidents.IncidentError(incident)
    record_failure(tmp_path, project, state, error)
    assert not retry_status(tmp_path, project, state)["allowed"]
    guidance = tmp_path / "topics/logs/gout-test/leader-guidance.yaml"
    guidance.write_text("note: edit\n", encoding="utf-8")
    assert not retry_status(tmp_path, project, state)["allowed"]
    assert retry_status(tmp_path, project, state)["kind"] == "validation"
    data["scenes"][1]["visual"] = "updated"
    write_yaml_atomic(board, data)
    assert not retry_status(tmp_path, project, state)["allowed"]
    data["scenes"][0]["source_card"]["journal"] = "Corrected"
    write_yaml_atomic(board, data)
    assert retry_status(tmp_path, project, state)["allowed"]


def test_aggregate_r5_failure_tracks_the_full_storyboard(tmp_path):
    project = _setup_project(tmp_path)
    state = WorkflowState.MEDICALLY_APPROVED
    board = project / "revisions/001/storyboard/storyboard.yaml"
    data = {"scenes": [{"id": "S19", "duration_frames": 100}, {"id": "S03", "duration_frames": 99}]}
    write_yaml_atomic(board, data)
    record_failure(tmp_path, project, state, incidents.validation_error(
        "produce", "r5.presentation", incidents.Target(file="storyboard/storyboard.yaml"),
        "R5 quality failed (estimated=False):\n"
        "Scene/shot S19/S19_SH01 frame [0,199): D2 story median 4s outside (2.5, 3.5); owner=storyboard_director"
    ))
    assert not retry_status(tmp_path, project, state)["allowed"]
    data["scenes"][1]["duration_frames"] = 90
    write_yaml_atomic(board, data)
    assert retry_status(tmp_path, project, state)["allowed"]


def test_transient_failures_backoff_120s_600s_1800s_and_cap_at_three_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _setup_project(tmp_path)
    state = WorkflowState.MEDICALLY_APPROVED
    clock = {"now": datetime(2026, 10, 25, 12, 0, 0, tzinfo=UTC)}
    monkeypatch.setattr(production_retry, "_now", lambda: clock["now"])

    # Attempt 1 fails -> 120s backoff
    record_failure(tmp_path, project, state, _transient("network reset"))
    st1 = retry_status(tmp_path, project, state)
    assert st1["allowed"] is False
    assert st1["kind"] == "transient"
    assert st1["attempts"] == 1
    assert datetime.fromisoformat(st1["retry_after"]) == clock["now"] + timedelta(seconds=120)

    clock["now"] += timedelta(seconds=119)
    assert retry_status(tmp_path, project, state)["allowed"] is False

    clock["now"] += timedelta(seconds=1)
    assert retry_status(tmp_path, project, state)["allowed"] is True

    # Attempt 2 fails -> 600s backoff
    record_failure(tmp_path, project, state, _transient("network reset"))
    st2 = retry_status(tmp_path, project, state)
    assert st2["allowed"] is False
    assert st2["kind"] == "transient"
    assert st2["attempts"] == 2
    assert datetime.fromisoformat(st2["retry_after"]) == clock["now"] + timedelta(seconds=600)

    clock["now"] += timedelta(seconds=599)
    assert retry_status(tmp_path, project, state)["allowed"] is False

    clock["now"] += timedelta(seconds=1)
    assert retry_status(tmp_path, project, state)["allowed"] is True

    record_failure(tmp_path, project, state, _transient("network reset"))
    st3 = retry_status(tmp_path, project, state)
    assert st3["allowed"] is False
    assert st3["kind"] == "transient"
    assert st3["attempts"] == 3
    assert datetime.fromisoformat(st3["retry_after"]) == clock["now"] + timedelta(seconds=1800)
    clock["now"] += timedelta(seconds=1800)
    assert retry_status(tmp_path, project, state)["allowed"] is True
    record_failure(tmp_path, project, state, _transient("network reset"))
    assert retry_status(tmp_path, project, state)["retry_after"] is None

    clock["now"] += timedelta(days=7)
    assert retry_status(tmp_path, project, state)["allowed"] is False


def test_clear_retry_removes_only_retry_record_not_blocked_note(tmp_path: Path) -> None:
    project = _setup_project(tmp_path)
    state = WorkflowState.MEDICALLY_APPROVED
    blocked_note = tmp_path / "topics/logs/gout-test/blocked.txt"
    blocked_note.parent.mkdir(parents=True, exist_ok=True)
    blocked_note.write_text("other blocker\n", encoding="utf-8")

    record_failure(tmp_path, project, state, ValueError("bad input"))
    retry_file = tmp_path / "topics/logs/gout-test/production-retry.yaml"
    assert hold_fixture_exists(retry_file)

    clear_retry(tmp_path, "gout-test")
    assert not hold_fixture_exists(retry_file)
    assert blocked_note.read_text(encoding="utf-8") == "other blocker\n"


@pytest.mark.parametrize(
    "corrupt_content",
    [
        ":::not-valid-yaml:::\n[",
        "- just\n- a\n- list\n",
        "fingerprint: abc\nkind: unknown\nattempts: 1\nreason: err\n",
        "fingerprint: ''\nkind: validation\nattempts: 0\nreason: err\n",
        "fingerprint: abc\nkind: transient\nattempts: 1\nreason: err\nretry_after: null\n",
    ],
)
def test_corrupt_retry_yaml_raises_and_never_allows_paid_calls(
    tmp_path: Path, corrupt_content: str
) -> None:
    project = _setup_project(tmp_path)
    state = WorkflowState.MEDICALLY_APPROVED
    retry_file = tmp_path / "topics/logs/gout-test/production-retry.yaml"
    retry_file.parent.mkdir(parents=True, exist_ok=True)
    retry_file.write_text(corrupt_content, encoding="utf-8")

    with pytest.raises(ValueError, match="production-retry.yaml|holds.yaml"):
        retry_status(tmp_path, project, state)
    with pytest.raises(ValueError, match="production-retry.yaml|holds.yaml"):
        record_failure(tmp_path, project, state, RuntimeError("new failure"))


def test_reason_sanitizes_secrets_and_fingerprint_tracks_inputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _setup_project(tmp_path)
    state = WorkflowState.MEDICALLY_APPROVED
    monkeypatch.setenv("VIBI_API_KEY", "super-secret-vibi-key")

    record_failure(
        tmp_path,
        project,
        state,
        RuntimeError("failed with super-secret-vibi-key and xi-api-key=inline-secret"),
    )
    status = retry_status(tmp_path, project, state)
    assert "super-secret-vibi-key" not in status["reason"]
    assert "inline-secret" not in status["reason"]

    fp0 = production_fingerprint(tmp_path, project, state)
    # Generated audio/renders/logs do not change the production fingerprint.
    (project / "revisions/001/renders").mkdir(parents=True, exist_ok=True)
    (project / "revisions/001/renders/video.mp4").write_bytes(b"mp4")
    (project / "revisions/001/audio").mkdir(parents=True, exist_ok=True)
    (project / "revisions/001/audio/tts-usage.json").write_text("{}", encoding="utf-8")
    assert production_fingerprint(tmp_path, project, state) == fp0

    # Asset bytes, visual-review, voice profile, and code changes each change the fingerprint.
    (project / "revisions/001/assets/illustration.png").write_bytes(b"png-2")
    fp1 = production_fingerprint(tmp_path, project, state)
    assert fp1 != fp0

    (project / "revisions/001/reviews/visual-review.yaml").write_text("status: done\n", encoding="utf-8")
    fp2 = production_fingerprint(tmp_path, project, state)
    assert fp2 != fp1

    voice = tmp_path / "profiles/voice.yaml"
    voice.parent.mkdir(parents=True, exist_ok=True)
    voice.write_text("voice_id: v2\n", encoding="utf-8")
    fp3 = production_fingerprint(tmp_path, project, state)
    assert fp3 != fp2

    code = tmp_path / "src/healthvideo/workflows/produce.py"
    code.parent.mkdir(parents=True, exist_ok=True)
    code.write_text("# code update\n", encoding="utf-8")
    fp4 = production_fingerprint(tmp_path, project, state)
    assert fp4 != fp3


def test_agent_fingerprint_tracks_consumed_input_not_partial_outputs(tmp_path):
    project = _setup_project(tmp_path)
    revision = project / 'revisions/001'
    (revision / 'script').mkdir()
    questions = revision / 'script/questions.yaml'
    questions.write_text('questions: [{id: Q1, ask: Why}]\n', encoding='utf-8')
    fingerprint = production_retry.agent_fingerprint(tmp_path, project, 'research', 'brief')
    questions.write_text('questions: [{id: Q1, ask: Why, answer: Partial, claim_ids: [C1]}]\n', encoding='utf-8')
    assert production_retry.agent_fingerprint(tmp_path, project, 'research', 'brief') == fingerprint
    questions.write_text('questions: [{id: Q1, ask: Changed}]\n', encoding='utf-8')
    assert production_retry.agent_fingerprint(tmp_path, project, 'research', 'brief') != fingerprint
    (revision / 'evidence').mkdir()
    source = revision / 'evidence/expert-brief.md'
    source.write_text('verified input', encoding='utf-8')
    fingerprint = production_retry.agent_fingerprint(tmp_path, project, 'draft', 'brief')
    (revision / 'script/script.yaml').write_text('partial output', encoding='utf-8')
    assert production_retry.agent_fingerprint(tmp_path, project, 'draft', 'brief') == fingerprint
    source.write_text('corrected input', encoding='utf-8')
    assert production_retry.agent_fingerprint(tmp_path, project, 'draft', 'brief') != fingerprint


def test_revise_production_fingerprint_tracks_repaired_shorts_plan(tmp_path):
    project = _setup_project(tmp_path)
    plan = project / 'revisions/001/posts/shorts-plan.yaml'
    plan.parent.mkdir(parents=True)
    plan.write_text('revision_hash: old\n', encoding='utf-8')
    fingerprint = production_retry.agent_fingerprint(tmp_path, project, 'revise_production', 'brief')
    plan.write_text('revision_hash: new\n', encoding='utf-8')
    assert production_retry.agent_fingerprint(tmp_path, project, 'revise_production', 'brief') != fingerprint


@pytest.mark.parametrize('content', ['[bad', 'version: 1\nsteps: []',
    'version: 1\nsteps: {research: {fingerprint: abc, kind: transient, attempts: 1, reason: timeout}}'])
def test_corrupt_agent_retry_fails_closed_even_if_inputs_changed(tmp_path, content):
    project = _setup_project(tmp_path)
    sidecar = tmp_path / 'topics/logs/gout-test/agent-retry.yaml'
    sidecar.parent.mkdir(parents=True)
    sidecar.write_text(content, encoding='utf-8')
    with pytest.raises(ValueError, match='agent-retry.yaml|holds.yaml'):
        production_retry.agent_retry_status(tmp_path, project, 'research', 'new fingerprint')


def test_agent_retry_reset_clear_and_step_budgets_are_independent(tmp_path, monkeypatch):
    project = _setup_project(tmp_path)
    for step, kind in [('research', 'configuration'), ('draft', 'validation')]:
        production_retry.record_agent_failure(tmp_path, project, step, 'fp', kind, ValueError('bad'))
    assert not production_retry.agent_retry_status(tmp_path, project, 'research', 'fp')['allowed']
    assert production_retry.agent_retry_status(tmp_path, project, 'research', 'fixed')['allowed']
    assert not production_retry.agent_retry_status(tmp_path, project, 'draft', 'fp')['allowed']
    production_retry.clear_agent_retry(tmp_path, project.name, 'draft')
    # A read observes changed inputs without deleting the durable prior hold.
    assert {step: row['fingerprint'] for step, row in
            production_retry.agent_records(tmp_path, project.name).items()} == {'research': 'fp'}


def test_writer_questions_and_critic_diagnostics_cannot_reset_their_retry_budget(tmp_path):
    project = _setup_project(tmp_path)
    revision = project / 'revisions/001'
    (revision / 'script').mkdir()
    questions = revision / 'script/questions.yaml'
    questions.write_text('questions: []\n', encoding='utf-8')
    writer = production_retry.agent_fingerprint(tmp_path, project, 'draft', 'brief')
    questions.write_text('questions: [{id: Q1, ask: New question}]\n', encoding='utf-8')
    assert production_retry.agent_fingerprint(tmp_path, project, 'draft', 'brief') == writer
    questions.write_text('questions: [{id: Q1, ask: New question, answer: Verified answer}]\n', encoding='utf-8')
    assert production_retry.agent_fingerprint(tmp_path, project, 'draft', 'brief') != writer
    (revision / 'renders').mkdir()
    critic = production_retry.agent_fingerprint(tmp_path, project, 'product_review', 'brief')
    (revision / 'renders/review-frames').mkdir()
    (revision / 'renders/review-frames/index.json').write_text('{}', encoding='utf-8')
    assert production_retry.agent_fingerprint(tmp_path, project, 'product_review', 'brief') == critic
    (revision / 'renders/render-manifest.json').write_text('{"sha256": "new"}', encoding='utf-8')
    assert production_retry.agent_fingerprint(tmp_path, project, 'product_review', 'brief') != critic
    log = revision / 'reviews/product-review-log.yaml'
    log.write_text('rounds: [{summary: Original}]\n', encoding='utf-8')
    editor = production_retry.agent_fingerprint(tmp_path, project, 'revise_product', 'brief')
    log.write_text('rounds: [{summary: Original, fix_attempted: true}]\n', encoding='utf-8')
    assert production_retry.agent_fingerprint(tmp_path, project, 'revise_product', 'brief') == editor
    log.write_text('rounds: [{summary: Corrected}]\n', encoding='utf-8')
    assert production_retry.agent_fingerprint(tmp_path, project, 'revise_product', 'brief') != editor


def test_agent_recovery_tracks_reopened_rejection_and_semantic_workflow_reason(tmp_path):
    project = _setup_project(tmp_path)
    revision = project / 'revisions/001'
    fingerprint = production_retry.agent_fingerprint(tmp_path, project, 'draft', 'brief')
    workflow = revision / 'workflow.yaml'
    workflow.write_text('state: draft_ready\nentered_at: fake\n', encoding='utf-8')
    assert production_retry.agent_fingerprint(tmp_path, project, 'draft', 'brief') == fingerprint
    workflow.write_text('reason: "semantic_issue: corrected brief"\n', encoding='utf-8')
    semantic = production_retry.agent_fingerprint(tmp_path, project, 'draft', 'brief')
    assert semantic != fingerprint
    reopened = revision / 'reviews/medical/2026-reopened-note.yaml'
    reopened.parent.mkdir()
    reopened.write_text('reason: Updated doctor note\n', encoding='utf-8')
    assert production_retry.agent_fingerprint(tmp_path, project, 'draft', 'brief') != semantic


@pytest.mark.parametrize(
    "error_factory",
    [
        lambda: ValueError("FLUX failed: os error 1455 paging file is too small"),
        lambda: ValueError("FFmpeg contact sheet failed: Cannot allocate memory"),
        lambda: ValueError("vibi connection failed; check network"),
        lambda: ValueError("ACE-Step music generation failed (exit 3221225477)"),
        lambda: ValueError("FLUX subprocess crashed with exit 3221226505"),
    ],
)
def test_unstructured_environment_messages_route_to_dev(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error_factory
) -> None:
    project = _setup_project(tmp_path)
    state = WorkflowState.MEDICALLY_APPROVED
    clock = {"now": datetime(2026, 11, 19, 9, 0, 0, tzinfo=UTC)}
    monkeypatch.setattr(production_retry, "_now", lambda: clock["now"])

    record_failure(tmp_path, project, state, error_factory())
    status = retry_status(tmp_path, project, state)
    assert status["kind"] == "validation"
    assert status["attempts"] == 1
    assert status["allowed"] is False

    clock["now"] += timedelta(seconds=120)
    assert retry_status(tmp_path, project, state)["allowed"] is False
    assert production_retry.production_incident(tmp_path, project.name).code == "unclassified.ValueError"


def test_clear_retry_retries_windows_sharing_violation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from healthvideo.workflows import holds

    project = _setup_project(tmp_path)
    state = WorkflowState.MEDICALLY_APPROVED
    record_failure(tmp_path, project, state, ValueError("Generated illustration sha256 mismatch"))
    retry_file = holds.path_for(tmp_path, project.name)
    original = production_retry.read_yaml
    attempts = 0

    def flaky_read(path: Path):
        nonlocal attempts
        if path == retry_file:
            attempts += 1
            if attempts <= 2:
                err = PermissionError("sharing violation")
                err.winerror = 32
                raise err
        return original(path)

    monkeypatch.setattr(production_retry, "read_yaml", flaky_read)
    monkeypatch.setattr(production_retry.time, "sleep", lambda _: None)

    clear_retry(tmp_path, project.name)
    assert attempts == 3
    assert holds.read(retry_file, "production") is None


@pytest.mark.parametrize('reader', ['_read_retry_record', '_agent_records'])
def test_retry_metadata_file_lock_recovers_without_corruption_hold(tmp_path, monkeypatch, reader):
    project = _setup_project(tmp_path)
    if reader == '_read_retry_record':
        record_failure(tmp_path, project, WorkflowState.MEDICALLY_APPROVED, TimeoutError('late'))
        path = production_retry._retry_path(tmp_path, project.name)
    else:
        production_retry.record_agent_failure(tmp_path, project, 'draft', 'fp', 'transient', TimeoutError('late'))
        path = production_retry._agent_path(tmp_path, project.name)
    original = production_retry.read_yaml
    calls = 0

    def locked(path):
        nonlocal calls
        calls += 1
        if calls < 3:
            error = PermissionError('sharing violation')
            error.winerror = 33
            raise error
        return original(path)

    monkeypatch.setattr(production_retry, 'read_yaml', locked)
    monkeypatch.setattr(production_retry.time, 'sleep', lambda _: None)
    assert getattr(production_retry, reader)(path)
    assert calls == 3


@pytest.mark.parametrize('reader', ['_read_retry_record', '_agent_records'])
def test_persistent_retry_read_lock_preserves_oserror_and_record(tmp_path, monkeypatch, reader):
    path = tmp_path / 'holds.yaml'
    path.write_text('version: 1', encoding='utf-8')
    before = path.read_bytes()
    error = PermissionError('sharing violation')
    error.winerror = 32

    def locked(path):
        raise error

    monkeypatch.setattr(production_retry, 'read_yaml', locked)
    monkeypatch.setattr(production_retry.time, 'sleep', lambda _: None)
    with pytest.raises(PermissionError):
        getattr(production_retry, reader)(path)
    assert path.read_bytes() == before


@pytest.mark.parametrize('message', ['sharing violation', 'being used by another process', 'HTTP 429'])
def test_production_validation_wrapper_uses_incident_klass(message):
    assert not production_retry._is_transient_production_error(ValueError(message))
    assert production_retry._is_transient_production_error(_transient(message))


def test_identical_file_lock_escalates_per_agent_task_and_resets(tmp_path):
    project = _setup_project(tmp_path)
    def contention(field):
        return incidents.validation_error("draft", "agent.file_contention", incidents.Target(field=field),
                                          "file locked", klass="transient")

    for attempt in range(1, 6):
        production_retry.record_agent_failure(tmp_path, project, 'draft', 'fp', 'transient',
                                              contention("first"))
        record = production_retry.agent_records(tmp_path, project.name)['draft']
        assert record['kind'] == ('configuration' if attempt == 5 else 'transient')
    production_retry.record_agent_failure(tmp_path, project, 'draft', 'fp', 'transient',
                                          contention("second"))
    record = production_retry.agent_records(tmp_path, project.name)['draft']
    assert record['kind'] == 'transient'
    assert record['consecutive_failures'] == 1


def test_code_defect_keeps_ticket_key_across_target_edits(tmp_path: Path) -> None:
    from healthvideo.workflows import incidents

    project = _setup_project(tmp_path)
    state = WorkflowState.MEDICALLY_APPROVED
    board = project / "revisions/001/storyboard/storyboard.yaml"
    data = {"scenes": [{"id": "S43", "visual": "credit_card"}]}
    write_yaml_atomic(board, data)

    failure = incidents.Incident(
        "001",
        "produce",
        "io.validator_error",
        incidents.Target(file="storyboard/storyboard.yaml", scene="S43"),
        "whole-package-hash-001",
        "code_defect",
        "validator protocol error",
    )
    record_failure(tmp_path, project, state, incidents.IncidentError(failure))
    ticket = incidents.open_tickets(tmp_path)[0]
    assert ticket["incident_key"] == failure.key()
    assert retry_status(tmp_path, project, state)["allowed"] is False

    # Editing the target does not drift a code_defect incident key or lose its ticket release.
    data["scenes"][0]["visual"] = "updated_card"
    write_yaml_atomic(board, data)
    assert retry_status(tmp_path, project, state)["allowed"] is False
    resolved = production_retry.production_incident(tmp_path, project.name, project_dir=project)
    assert resolved is not None and resolved.key() == failure.key()

    incidents.close_ticket(tmp_path, ticket["id"], commit="abc1234")
    assert retry_status(tmp_path, project, state)["allowed"] is True
    resolved_after_close = production_retry.production_incident(tmp_path, project.name, project_dir=project)
    assert resolved_after_close is not None and resolved_after_close.key() == failure.key()
