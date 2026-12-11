from datetime import UTC, datetime, timedelta

import pytest

from healthvideo.workflows import holds, incidents
from healthvideo.workflows.decision import next_action, prepare_action
from tests.helpers import legacy_doctor_question


def test_create_and_pause(tmp_path):
    assert next_action(tmp_path, "example").kind == "run"
    logs = holds.path_for(tmp_path, "example").parent
    logs.mkdir(parents=True)
    (logs / "paused.yaml").touch()
    assert next_action(tmp_path, "example").kind == "paused"


def test_wait_model_is_read_only(tmp_path):
    logs = holds.path_for(tmp_path, "example").parent
    logs.mkdir(parents=True)
    legacy = logs / "waiting-model.txt"
    legacy.write_text((datetime.now(UTC) + timedelta(hours=1)).isoformat())
    before = legacy.read_bytes()
    first = next_action(tmp_path, "example")
    assert first.kind == "wait_model"
    assert first.owner == "factory"
    assert first.until is not None
    assert next_action(tmp_path, "example") == first
    assert list(logs.iterdir()) == [legacy]
    assert legacy.read_bytes() == before


def test_missing_exit_opens_one_ticket(tmp_path):
    logs = holds.path_for(tmp_path, "example").parent
    logs.mkdir(parents=True)
    (logs / "waiting-model.txt").write_text("")
    assert next_action(tmp_path, "example").kind == "run"
    assert not incidents.open_tickets(tmp_path)
    first = prepare_action(tmp_path, "example")
    assert first.kind == "await_dev"
    assert first.owner == "dev"
    assert prepare_action(tmp_path, "example").ticket_id == first.ticket_id
    ticket, = incidents.open_tickets(tmp_path)
    assert ticket["id"] == first.ticket_id
    assert ticket["code"] == "decision.no_exit"


@pytest.mark.parametrize("kind", ["await_dev", "ask_doctor", "await_gate", "wait_model"])
def test_wait_requires_exit(kind):
    from healthvideo.workflows.decision import Action

    with pytest.raises(ValueError):
        Action(kind, "factory", "missing exit")


def test_open_question_and_gate(tmp_path):
    from tests.helpers import create_v2_project_fixture, submit_medical_review_fixture

    project = create_v2_project_fixture(tmp_path / "projects")
    submit_medical_review_fixture(project)
    gate = next_action(tmp_path, project.name)
    assert (gate.kind, gate.owner, gate.gate) == ("await_gate", "doctor", "medical")
    question = legacy_doctor_question(
        tmp_path, project.name, station="07", kind="escalation", question="Choose wording",
        options=[{"id": "keep", "label": "Keep"}, {"id": "revise", "label": "Revise"}],
    )
    action = next_action(tmp_path, project.name)
    assert (action.kind, action.owner, action.question_id) == ("ask_doctor", "doctor", question["id"])


def test_legacy_one_option_without_live_conference_has_one_dev_owner(tmp_path):
    from healthvideo.storage.files import write_yaml_atomic
    from healthvideo.workflows import doctor_questions

    slug = 'example'
    write_yaml_atomic(doctor_questions.question_path(tmp_path, slug), {
        'id': 'dq-legacy', 'kind': 'case_conference', 'status': 'open',
        'options': [{'id': 'pause', 'label': 'Tạm dừng'}],
    })
    action = prepare_action(tmp_path, slug)
    assert (action.kind, action.owner) == ('await_dev', 'dev')
    assert doctor_questions.open_question(tmp_path, slug) is None
    assert next_action(tmp_path, slug).ticket_id == action.ticket_id


def test_done(tmp_path):
    from healthvideo.domain.project_v2 import WorkflowState
    from healthvideo.storage.files import read_yaml, write_yaml_atomic
    from tests.helpers import create_v2_project_fixture

    project = create_v2_project_fixture(tmp_path / "projects")
    manifest = project / "project.yaml"
    write_yaml_atomic(manifest, {**read_yaml(manifest), "state": WorkflowState.PACKAGED.value})
    assert next_action(tmp_path, project.name).kind == "done"


def _project_in_state(tmp_path, state):
    from healthvideo.storage.files import read_yaml, write_yaml_atomic
    from tests.helpers import create_v2_project_fixture

    project = create_v2_project_fixture(tmp_path / "projects")
    manifest_path = project / "project.yaml"
    manifest = {**read_yaml(manifest_path), "state": str(state)}
    if state == "topic_rejected":
        manifest["side_state"] = {
            "type": state, "reason_code": "fixture", "entered_at": datetime.now(UTC).isoformat(),
        }
    write_yaml_atomic(manifest_path, manifest)
    return project


@pytest.mark.parametrize("legacy_question", [False, True])
def test_video_approved_waits_for_factory_packaging(tmp_path, legacy_question):
    from healthvideo.domain.project_v2 import WorkflowState
    from healthvideo.workflows import repair_service, runner

    state = WorkflowState.VIDEO_APPROVED
    project = _project_in_state(tmp_path, state)
    if legacy_question:
        from healthvideo.storage.files import write_yaml_atomic
        from healthvideo.workflows import doctor_questions

        write_yaml_atomic(doctor_questions.question_path(tmp_path, project.name), {
            "id": "dq-legacy", "kind": "case_conference", "status": "open",
            "options": [{"id": "pause", "label": "Pause"}],
        })
    action = next_action(tmp_path, project.name)
    assert (action.kind, action.owner, action.step, action.incident) == ("wait", "factory", "package", None)

    deps = runner.RunDeps(
        create_project=lambda *_: project, read_state=lambda _: state, reject_note=lambda _: None,
        python_steps={}, changed_code_paths=lambda _: [],
    )
    entry = runner.QueueEntry(slug=project.name, title="Fixture", question="Fixture?", added="2026-12-11")
    report = runner.RunReport()
    runner._run_topic(tmp_path, deps, entry, report)
    assert not report.blocked
    assert repair_service.repair_once(tmp_path, project.name) == "idle"
    assert not incidents.open_tickets(tmp_path)


@pytest.mark.parametrize("state", ["packaged", "published_manual", "topic_rejected", "production_in_progress"])
def test_reconcile_dev_ticket_when_project_is_complete(tmp_path, state):
    from healthvideo.storage.project_layout import resolve_project_layout
    from healthvideo.workflows import dashboard, repair_service

    project = _project_in_state(tmp_path, state)
    slug = project.name
    layout = resolve_project_layout(project)
    revision = layout.manifest.active_revision
    fault = incidents.Incident(revision, "repair", "decision.no_exit", incidents.Target(), "", "code_defect")
    ticket = incidents.open_ticket(tmp_path, slug, fault, cause="Project state has no runnable step or exit.")

    reconciled = repair_service.reconcile_changed_production_rules(tmp_path, slug, layout)
    row = incidents.read_ticket(tmp_path, ticket.stem)
    if state == "production_in_progress":
        assert not reconciled
        assert row["status"] == "open"
        assert dashboard._awaiting_dev(tmp_path, slug, revision)["ticket_id"] == ticket.stem
    else:
        assert reconciled
        assert row["status"] == "obsolete"
        assert state in row["obsolete_reason"]
        assert not incidents.open_tickets(tmp_path)
        assert dashboard._awaiting_dev(tmp_path, slug, revision) is None
        assert not repair_service.reconcile_changed_production_rules(tmp_path, slug, layout)


def test_dashboard_hides_completed_project_ticket_before_reconcile(tmp_path):
    from healthvideo.workflows import dashboard, repair_service

    project = _project_in_state(tmp_path, "packaged")
    fault = incidents.Incident("001", "repair", "decision.no_exit", incidents.Target(), "", "code_defect")
    ticket = incidents.open_ticket(tmp_path, project.name, fault, cause="Old ticket")
    assert dashboard._awaiting_dev(tmp_path, project.name, "001") is None
    assert incidents.read_ticket(tmp_path, ticket.stem)["status"] == "open"
    assert repair_service.repair_once(tmp_path, project.name) == "idle"
    assert incidents.read_ticket(tmp_path, ticket.stem)["status"] == "obsolete"


def test_import_is_one_time_and_preserves_agent_hold(tmp_path):
    from healthvideo.storage.files import write_yaml_atomic
    from healthvideo.workflows import production_retry
    from tests.helpers import create_v2_project_fixture

    project = create_v2_project_fixture(tmp_path / "projects")
    path = holds.path_for(tmp_path, project.name)
    old = path.with_name(holds.LEGACY["agents"])
    record = {"fingerprint": "snapshot-fingerprint", "kind": "validation", "attempts": 2,
              "reason": "Draft validation stopped.", "retry_after": None}
    write_yaml_atomic(old, {"version": 1, "steps": {"draft": record}})
    path.with_name(holds.LEGACY["block"]).write_text("Draft validation stopped.", encoding="utf-8")
    first = prepare_action(tmp_path, project.name)
    assert (first.kind, first.owner, first.step) == ("run", "fixer", "repair")
    saved = production_retry.agent_records(tmp_path, project.name)["draft"]
    assert {key: saved[key] for key in record} == record
    assert path.is_file() and old.is_file()
    write_yaml_atomic(old, {"version": 1, "steps": {}})
    assert production_retry.agent_records(tmp_path, project.name)["draft"] == saved
    assert next_action(tmp_path, project.name) == first


def test_repair_can_resume_a_failure_recorded_before_block_projection(tmp_path, monkeypatch):
    from healthvideo.workflows import production_retry, repair_service
    from tests.helpers import create_v2_project_fixture

    project = create_v2_project_fixture(tmp_path / "projects")
    step = "draft"
    fingerprint = production_retry.agent_fingerprint(tmp_path, project, step, "")
    failure = incidents.Incident(
        "001", step, "draft.invalid", incidents.Target(file="script/script.yaml"), fingerprint,
        "deterministic_data", "Invalid draft output.",
    )
    production_retry.record_agent_failure(
        tmp_path, project, step, fingerprint, "validation", incidents.IncidentError(failure), failure=failure,
    )
    assert holds.block(tmp_path, project.name) is None
    action = next_action(tmp_path, project.name)
    assert (action.kind, action.step, action.incident) == ("run", "repair", failure)

    def repair(root, slug, **kwargs):
        assert incidents.read_blocked_incident(holds.path_for(root, slug), "001") == failure
        return "repair_received"

    monkeypatch.setattr(repair_service, "_repair_once", repair)
    assert repair_service.repair_once(tmp_path, project.name) == "repair_received"


def test_unrelated_commit_preserves_hold_and_fixed_ticket_dispatches_once(tmp_path, monkeypatch):
    import subprocess

    from healthvideo.domain.project_v2 import WorkflowState
    from healthvideo.workflows import (
        app_update,
        production_retry,
        repair_service,
        runner,
    )
    from tests.helpers import create_v2_project_fixture

    def git(*args):
        return subprocess.run(
            ["git", "-C", str(tmp_path), *args], check=True, capture_output=True, text=True,
        ).stdout.strip()

    def commit(file, text):
        path = tmp_path / file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        git("add", "--", file)
        git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.test",
            "-c", "commit.gpgsign=false", "commit", "-m", "Fixture change")
        return git("rev-parse", "HEAD")

    git("init")
    code = "src/healthvideo/workflows/produce.py"
    opened = commit(code, "# Original renderer")
    monkeypatch.setattr(app_update, "startup_version", lambda: {"hash": opened})
    from healthvideo.storage.files import read_yaml, write_yaml_atomic

    project = create_v2_project_fixture(tmp_path / "projects")
    state = WorkflowState.PRODUCTION_IN_PROGRESS
    manifest = project / "project.yaml"
    write_yaml_atomic(manifest, {**read_yaml(manifest), "state": state.value})
    failure = incidents.Incident(
        "001", "produce", "produce.fixture", incidents.Target(file=code), "same-input",
        "code_defect", "Renderer stopped.",
    )
    error = incidents.IncidentError(failure)
    production_retry.record_failure(tmp_path, project, state, error)
    ticket, = incidents.open_tickets(tmp_path)
    assert next_action(tmp_path, project.name).ticket_id == ticket["id"]
    fingerprint = production_retry.production_fingerprint(tmp_path, project, state)
    unrelated = commit("src/healthvideo/workflows/citations.py", "# Unrelated station")
    assert production_retry.production_fingerprint(tmp_path, project, state) == fingerprint
    assert not repair_service._ticket_code_changed(tmp_path, ticket, unrelated)
    assert next_action(tmp_path, project.name).kind == "await_dev"

    fixed = commit(code, "# Fixed renderer")
    assert repair_service._ticket_code_changed(tmp_path, ticket, fixed)
    monkeypatch.setattr(app_update, "startup_version", lambda: {"hash": fixed})
    incidents.close_ticket(tmp_path, ticket["id"], commit=fixed)
    action = next_action(tmp_path, project.name)
    assert action.kind == "run" and action.step == "produce" and action.retry
    assert next_action(tmp_path, project.name) == action

    calls = []

    def produce(path):
        calls.append(path)
        raise error

    deps = runner.RunDeps(
        create_project=lambda *_: project, read_state=lambda _: state,
        reject_note=lambda _: None, python_steps={"produce": produce}, changed_code_paths=lambda _: [],
    )
    entry = runner.QueueEntry(slug=project.name, title="Fixture", question="Fixture?", added="2026-12-02")
    for _ in range(2):
        runner._run_topic(tmp_path, deps, entry, runner.RunReport())
    assert calls == [project]
    assert next_action(tmp_path, project.name).kind == "await_dev"
    journal = holds.read(holds.path_for(tmp_path, project.name), "journal")
    grants = [item for row in journal["incidents"] for item in row["releases"]]
    grant, = grants
    assert grant["why"] == "ticket_fixed" and grant["commit"] == fixed
    assert grant["dispatched_at"] == grant["used_at"]
