import json
import os
import re
import subprocess
from contextlib import nullcontext
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from subprocess import CompletedProcess

import pytest

from healthvideo.agents import AllAgentsExhausted
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.process import process_token
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.workflows import factory, playbook
from healthvideo.workflows import repair_service as repair
from tests.helpers import (
    clear_block_fixture,
    clear_hold_fixture,
    create_v2_project_fixture,
    hold_fixture_bytes,
    hold_fixture_exists,
    read_hold_yaml,
    write_block_fixture,
    write_hold_yaml,
)


@pytest.fixture
def job(tmp_path, monkeypatch):
    project = create_v2_project_fixture(tmp_path / 'projects')
    logs = tmp_path / 'topics/logs' / project.name
    logs.mkdir(parents=True)
    write_block_fixture(logs / 'blocked.txt', 'RuntimeError: fixture fault', encoding='utf-8')
    source = tmp_path / 'src/fault.py'
    source.parent.mkdir()
    source.write_text('broken = True\n', encoding='utf-8')
    test = tmp_path / 'tests/test_fault.py'
    test.parent.mkdir()
    test.write_text('def test_fault(): pass\n', encoding='utf-8')
    monkeypatch.setattr(repair, '_active', lambda *args: False)
    monkeypatch.setattr(repair, '_maintenance', lambda *args, **kwargs: nullcontext((
        {'src/fault.py': source.read_bytes()},
        repair._workspace_paths(tmp_path),
    )))
    released = []
    monkeypatch.setattr(repair, '_release', lambda *args: released.append(args))
    stages = []

    def ask(root, slug, role, step, *args):
        stages.append((role, step))
        if step == 'repair_diagnose':
            return repair.Diagnosis(action='repair', cause='Fixture bug', evidence=['fixture log'],
                                    files=['src/fault.py'], tests=['tests/test_fault.py'],
                                    brief='Fix the technical failure.')
        if step == 'repair':
            source.write_text('broken = False\n', encoding='utf-8')
            return repair.RepairResult(status='ready', summary='Fixture fixed')
        return repair.Acceptance(passed=True, reason='Verified test output and fix')

    monkeypatch.setattr(repair, '_ask', ask)
    return tmp_path, project, logs, source, released, stages


def test_code_defect_opens_ticket_not_question(job):
    root, project, logs, source, released, stages = job
    commands = []

    def run(argv, **kwargs):
        commands.append(argv)
        return CompletedProcess(argv, 0, 'passed', '')

    assert repair.repair_once(root, project.name, run=run) == 'awaiting_dev'
    assert stages == [('coordinator_senior', 'repair_diagnose')]
    assert commands == []
    assert released == []
    assert 'True' in source.read_text()
    report = read_hold_yaml(logs / repair.REPORT)
    assert report['phase'] == 'awaiting_dev'
    assert report['attempts'] == 0
    tickets = list((root / 'topics/dev-tickets').glob(f'{project.name}-*.yaml'))
    assert len(tickets) == 1
    assert not (logs / 'doctor-question.yaml').exists()
    assert 'Chờ dev lead sửa code:' in (logs / 'blocked.txt').read_text(encoding='utf-8')


def test_repeat_delegation_without_live_handoff_goes_to_dev(job, monkeypatch):
    from healthvideo.workflows import change_request, decision, incidents

    root, project, logs, _, _, _ = job
    manifest = read_yaml(project / 'project.yaml')
    write_yaml_atomic(project / 'project.yaml', {**manifest, 'state': 'draft_ready'})
    slug = project.name
    failure = incidents.Incident('001', 'draft', 'fixture.no_progress', incidents.Target(),
                                 'same-input', 'content_quality', 'Fixture không tiến triển')
    incidents.write_blocked(logs / 'blocked.txt', failure.message, failure)
    incidents.record_attempt(root, slug, failure, 'dispatched')
    monkeypatch.setattr(repair, '_ask', lambda *args: repair.Diagnosis(
        action='delegate', delegate_role='writer', cause=failure.message,
        brief='Sửa câu N01.', evidence=['fixture'],
    ))

    assert repair.repair_once(root, slug) == 'awaiting_dev'
    assert repair.repair_once(root, slug) == 'awaiting_dev'
    ticket, = incidents.open_tickets(root)
    action = decision.next_action(root, slug)
    assert (action.owner, action.ticket_id) == ('dev', ticket['id'])
    assert not change_request.pending(project)


@pytest.mark.parametrize('role', ['writer', 'medical_expert'])
def test_repair_diagnosis_cannot_invent_work_from_bare_dispatch(tmp_path, role):
    from healthvideo.workflows import change_request, incidents

    project = create_v2_project_fixture(tmp_path / 'projects', state=WorkflowState.DRAFT_READY)
    layout = repair.resolve_project_layout(project)
    failure = incidents.Incident('001', 'draft', 'dispatch', incidents.Target(), 'same-input', 'deterministic_data')
    plan = repair.Diagnosis(action='delegate', delegate_role=role, cause='Chạy lại đầu việc.',
                            brief='Làm lại yêu cầu của bước trước.', evidence=['fixture'])

    phase, delegation = repair._delegate_content_fix(
        tmp_path, project.name, layout, plan, 1, failure=failure, release_hold=False,
    )
    assert (phase, delegation['status']) == ('waiting_input', 'dispatch_without_issue')
    assert not change_request.pending(project)
    assert not (layout.artifact_root / 'script/questions.yaml').exists()


def test_missing_dependency_persists_owner_and_notifies_once(job):
    from healthvideo.workflows import chat, incidents

    root, project, logs, _, released, _ = job
    dependency = 'storyboard/not-yet-provided.yaml'
    failure = incidents.Incident('001', 'shorts_plan', 'missing_inputs', incidents.Target(),
                                 'same-input', 'deterministic_data', 'Thiếu đầu vào',
                                 details={'missing': [dependency]})
    incidents.write_blocked(logs / 'blocked.txt', failure.message, failure)

    assert repair.repair_once(root, project.name) == 'waiting_dependency'
    assert repair.repair_once(root, project.name) == 'waiting_dependency'
    record = repair.holds.read_repair(logs / repair.REPORT)
    assert record['dependency_wait'] == {
        'incident_key': failure.key(), 'owner': 'repair_engineer', 'missing': [dependency],
    }
    notices = [row for row in chat.load(root, project.name) if dependency in row['text']]
    assert len(notices) == 1
    write_yaml_atomic(project / 'revisions/001' / dependency, {'ready': True})
    assert repair.repair_once(root, project.name) == 'retry_requested'
    assert released == [(root, project.name)]
    assert 'dependency_wait' not in repair.holds.read_repair(logs / repair.REPORT)


def test_failed_tests_restore_original_code_and_never_release_retry(job, monkeypatch):
    root, project, logs, source, released, stages = job
    before = source.read_bytes()

    def ask_retry_declined(root, slug, role, step, *args):
        stages.append((role, step))
        if step == 'repair_diagnose':
            return repair.Diagnosis(action='retry', cause='Fixture fault', evidence=['fixture log'],
                                    brief='Verify transient recovery.')
        return repair.Acceptance(passed=False, reason='Cause still unresolved')

    monkeypatch.setattr(repair, '_ask', ask_retry_declined)
    assert repair.repair_once(root, project.name) == 'repair_failed'
    assert source.read_bytes() == before
    assert released == []
    assert repair.repair_once(root, project.name) == 'awaiting_dev'
    assert repair.repair_once(root, project.name) == 'awaiting_dev'
    assert read_hold_yaml(logs / repair.REPORT)['attempts'] == repair.MAX_REPAIRS
    assert read_hold_yaml(logs / repair.REPORT)['phase'] == 'awaiting_dev'


def test_new_block_reason_gets_repair_after_previous_budget_is_exhausted(job, monkeypatch):
    root, project, logs, _, _, stages = job
    blocked = logs / 'blocked.txt'

    def ask_retry_declined(root, slug, role, step, *args):
        stages.append((role, step))
        if step == 'repair_diagnose':
            return repair.Diagnosis(action='retry', cause='Fixture fault', evidence=['fixture log'],
                                    brief='Verify transient recovery.')
        return repair.Acceptance(passed=False, reason='Still failing')

    monkeypatch.setattr(repair, '_ask', ask_retry_declined)
    write_block_fixture(blocked, 'First fault\nlog_path: attempt-1.log\n', encoding='utf-8')
    assert repair.repair_once(root, project.name) == 'repair_failed'
    write_block_fixture(blocked, 'First fault\nlog_path: latest.log\n', encoding='utf-8')
    assert repair.repair_once(root, project.name) == 'awaiting_dev'

    write_block_fixture(blocked, 'Different fault\nlog_path: current.log\n', encoding='utf-8')
    assert repair.repair_once(root, project.name) == 'repair_failed'
    assert stages.count(('coordinator_senior', 'repair_diagnose')) == 2


def test_declined_acceptance_restores_code_and_keeps_hold(job, monkeypatch):
    root, project, _, source, released, _ = job

    def decline(root, slug, role, step, *args):
        if step == 'repair_diagnose':
            return repair.Diagnosis(action='retry', cause='Fixture fault', evidence=['fixture log'],
                                    brief='Verify transient recovery.')
        return repair.Acceptance(passed=False, reason='Cause still unresolved')

    monkeypatch.setattr(repair, '_ask', decline)
    before = source.read_bytes()
    assert repair.repair_once(root, project.name) == 'repair_failed'
    assert source.read_bytes() == before
    assert released == []


def test_busy_project_gets_no_repair_job(job, monkeypatch):
    root, project, logs, _, released, stages = job
    monkeypatch.setattr(repair, '_active', lambda *args: True)
    assert repair.repair_once(root, project.name) == 'busy'
    assert not hold_fixture_exists(logs / repair.REPORT)
    assert not stages and not released


def test_script_cycle_limit_is_left_for_doctor_without_spending_repairs(job):
    from healthvideo.workflows.script_review import CYCLE_LIMIT_REASON

    root, project, logs, _, released, _stages = job
    path = logs / repair.REPORT
    original = {'revision': '001', 'attempts': 1, 'phase': 'repair_failed'}
    write_hold_yaml(path, original)
    detail = f'chấm kịch bản lỗi: {CYCLE_LIMIT_REASON} (6 vòng); Bác sĩ gửi hướng dẫn qua chat.'
    write_block_fixture(logs / 'blocked.txt', detail, encoding='utf-8')
    for _ in range(2):
        assert repair.repair_once(root, project.name) == 'needs_attention'
    assert read_hold_yaml(path)['attempts'] == original['attempts']
    assert (logs / 'blocked.txt').read_text(encoding='utf-8') == detail
    assert not released


@pytest.mark.parametrize('path', ['../outside.py', 'projects/topic/script.yaml', 'profiles/company.yaml'])
def test_repair_scope_rejects_escape_and_project_or_account_configuration(tmp_path, path):
    with pytest.raises(ValueError):
        repair._paths(tmp_path, [path])


def test_active_verifies_live_process_token_and_ignores_orphaned_markers(tmp_path):
    logs = tmp_path / 'topics/logs/topic-a'
    logs.mkdir(parents=True)
    # Orphaned .agent-running (wrong token) and orphaned .production-running (dead PID/token)
    (logs / '.agent-running').write_text(
        f"writer\n2026-11-15T10:00:00Z\n{json.dumps({'pid': os.getpid(), 'process_token': 'stale-token'})}\n",
        encoding='utf-8',
    )
    (logs / '.production-running').write_text(
        json.dumps({'pid': 999999, 'process_token': 'dead-token'}),
        encoding='utf-8',
    )
    # Orphaned .chat-step-running when factory is not running
    (logs / '.chat-step-running').touch()
    assert repair._active(tmp_path, 'topic-a') is False
    assert repair._active(tmp_path) is False

    # Live .production-running with current PID and OS process_token
    live_token = process_token(os.getpid())
    assert live_token
    (logs / '.production-running').write_text(
        json.dumps({'pid': os.getpid(), 'process_token': live_token}),
        encoding='utf-8',
    )
    assert repair._active(tmp_path, 'topic-a') is True
    assert repair._active(tmp_path) is True

    # Repair directory markers do not count as active production/topic work
    (logs / '.production-running').unlink()
    repair_logs = tmp_path / 'topics/logs/repair/topic-a/1'
    repair_logs.mkdir(parents=True)
    (repair_logs / '.agent-running').write_text(
        f"repair_engineer\n2026-11-15T10:00:00Z\n{json.dumps({'pid': os.getpid(), 'process_token': live_token})}\n",
        encoding='utf-8',
    )
    assert repair._active(tmp_path) is False


def test_agent_marker_uses_child_identity_when_factory_pid_is_still_alive(tmp_path):
    logs = tmp_path / 'topics/logs/topic-a'
    logs.mkdir(parents=True)
    token = process_token(os.getpid())
    assert token
    identity = {'job_id': 'a' * 32, 'pid': os.getpid(), 'process_token': token, 'started_at': 'now'}
    marker = logs / '.agent-running'
    marker.write_text(f"writer\nnow\n{json.dumps(identity)}\n", encoding='utf-8')
    job = logs / f".job-{identity['job_id']}.json"
    assert repair._active(tmp_path, 'topic-a')

    job.write_text(json.dumps({**identity, 'child_pid': os.getpid(),
                               'child_process_token': 'expired-token'}), encoding='utf-8')
    assert not repair._active(tmp_path, 'topic-a')

    job.write_text(json.dumps({**identity, 'child_pid': os.getpid(),
                               'child_process_token': token}), encoding='utf-8')
    assert repair._active(tmp_path, 'topic-a')


def test_maintenance_blocks_factory_start_and_crash_recovery_restores_disk_state(tmp_path, monkeypatch):
    project = create_v2_project_fixture(tmp_path / 'projects')
    src = tmp_path / 'src/mod.py'
    src.parent.mkdir(parents=True)
    src.write_text('original = 1\n', encoding='utf-8')
    logs = tmp_path / 'topics/logs' / project.name
    logs.mkdir(parents=True)
    record_path = logs / repair.REPORT
    write_hold_yaml(record_path, {'revision': '001', 'attempts': 1, 'phase': 'repairing'})

    # Simulate factory was running, then stopped for maintenance
    monkeypatch.setattr(factory, 'stop_background', lambda root: 4321)
    monkeypatch.setattr(factory, 'running_pid', lambda root: None)
    started = []
    monkeypatch.setattr(factory, 'start_background', lambda root: started.append(root) or 5678)

    with repair._maintenance(tmp_path, slug=project.name, attempt=1, assigned_files=[src]):
        # Another process trying to take FactoryLock must be rejected while maintenance holds it
        with pytest.raises(factory.FactoryAlreadyRunning), factory.FactoryLock(tmp_path):
            pass
        assert (tmp_path / repair.MAINTENANCE_STATE).is_file()

    assert started == [tmp_path]
    assert not (tmp_path / repair.MAINTENANCE_STATE).exists()

    # Now simulate a crashed repair worker that left maintenance.json + modified/new files on disk
    started.clear()
    backup_dir = tmp_path / 'cache/repair-worker/backups/crash'
    backup_dir.mkdir(parents=True)
    bak_file = backup_dir / '0000.bak'
    bak_file.write_bytes(b'original = 1\n')
    src.write_text('corrupted_by_crash = True\n', encoding='utf-8')
    rogue = tmp_path / 'src/rogue_new.py'
    rogue.write_text('rogue = True\n', encoding='utf-8')
    (tmp_path / repair.MAINTENANCE_STATE).write_text(json.dumps({
        'slug': project.name,
        'attempt': 1,
        'was_running': True,
        'pid': 999999,
        'process_token': 'dead-worker-token',
        'backup_dir': str(backup_dir),
        'backups': [{'rel': 'src/mod.py', 'backup': str(bak_file)}],
        'before_paths': ['src/mod.py'],
    }), encoding='utf-8')

    assert repair.recover_interrupted_repairs(tmp_path) is True
    assert src.read_text(encoding='utf-8') == 'original = 1\n'
    assert not rogue.exists()
    assert not (tmp_path / repair.MAINTENANCE_STATE).exists()
    assert read_hold_yaml(record_path)['phase'] == 'repair_failed'
    assert started == [tmp_path]


def test_scope_violation_detects_new_and_out_of_scope_files_and_rolls_back(tmp_path, monkeypatch):
    project = create_v2_project_fixture(tmp_path / 'projects')
    logs = tmp_path / 'topics/logs' / project.name
    logs.mkdir(parents=True)
    write_block_fixture(logs / 'blocked.txt', 'RuntimeError: fault', encoding='utf-8')
    assigned = tmp_path / 'src/assigned.py'
    other = tmp_path / 'src/other.py'
    assigned.parent.mkdir(parents=True)
    assigned.write_text('v = 1\n', encoding='utf-8')
    other.write_text('uncommitted_by_other = True\n', encoding='utf-8')
    test_file = tmp_path / 'tests/test_assigned.py'
    test_file.parent.mkdir(parents=True)
    test_file.write_text('def test_ok(): pass\n', encoding='utf-8')

    before_bytes = {'src/assigned.py': assigned.read_bytes(), 'src/other.py': other.read_bytes()}
    before_paths = repair._workspace_paths(tmp_path)
    assigned.write_text('v = 2\n', encoding='utf-8')
    other.write_text('hijacked = True\n', encoding='utf-8')
    (tmp_path / 'src/rogue.py').write_text('rogue = True\n', encoding='utf-8')
    with pytest.raises(ValueError, match='ngoài phạm vi'):
        repair._check_scope(tmp_path, [assigned], before_bytes, before_paths)
    repair._restore_workspace(tmp_path, before_bytes, before_paths)
    assert assigned.read_text(encoding='utf-8') == 'v = 1\n'
    assert other.read_text(encoding='utf-8') == 'uncommitted_by_other = True\n'
    assert not (tmp_path / 'src/rogue.py').exists()

    monkeypatch.setattr(repair, '_active', lambda *args: False)

    def ask_repair(root, slug, role, step, *args):
        if step == 'repair_diagnose':
            return repair.Diagnosis(action='repair', cause='Bug', evidence=['log'],
                                    files=['src/assigned.py'], tests=['tests/test_assigned.py'],
                                    brief='Fix assigned.py only')
        pytest.fail('repair_engineer must not be invoked')

    monkeypatch.setattr(repair, '_ask', ask_repair)
    assert repair.repair_once(tmp_path, project.name) == 'awaiting_dev'
    assert assigned.read_text(encoding='utf-8') == 'v = 1\n'
    assert other.read_text(encoding='utf-8') == 'uncommitted_by_other = True\n'


def test_retry_requested_requires_actual_retry_and_passing_validator_before_validated(tmp_path, monkeypatch):
    project = create_v2_project_fixture(tmp_path / 'projects', state=WorkflowState.DRAFT_READY)
    logs = tmp_path / 'topics/logs' / project.name
    logs.mkdir(parents=True)
    # retry_requested_at is strictly after fixture creation
    future_req = (datetime.now(UTC) + timedelta(seconds=5)).isoformat()
    write_hold_yaml(logs / repair.REPORT, {
        'revision': '001',
        'attempts': 1,
        'phase': 'retry_requested',
        'state_before': WorkflowState.DRAFT_READY.value,
        'retry_requested_at': future_req,
    })
    monkeypatch.setattr(repair, '_active', lambda *args: False)

    # 1. blocked.txt is gone, but no retry has run yet -> must NOT mark validated
    assert repair.repair_once(tmp_path, project.name) == 'waiting_retry'
    assert read_hold_yaml(logs / repair.REPORT)['phase'] == 'retry_requested'

    # 2. Retry advances state to AWAITING_MEDICAL_REVIEW, but script_review has NOT passed -> still not validated
    def fail_review(proj):
        raise ValueError('Chưa qua script_review')

    monkeypatch.setattr(repair.script_review, 'require_passed_review', fail_review)
    manifest = read_yaml(project / 'project.yaml')
    manifest['state'] = WorkflowState.AWAITING_MEDICAL_REVIEW.value
    write_yaml_atomic(project / 'project.yaml', manifest)
    assert repair.repair_once(tmp_path, project.name) == 'waiting_retry'
    assert 'script_review' in read_hold_yaml(logs / repair.REPORT)['validation_error']

    # 3. Now script_review passes -> transitions to validated with evidence
    monkeypatch.setattr(repair.script_review, 'require_passed_review', lambda proj: None)
    assert repair.repair_once(tmp_path, project.name) == 'validated'
    report = read_hold_yaml(logs / repair.REPORT)
    assert report['phase'] == 'validated'
    assert report['validated_evidence']['state_after'] == WorkflowState.AWAITING_MEDICAL_REVIEW.value


def test_writer_handoff_cannot_validate_before_script_critic_passes(tmp_path, monkeypatch):
    project = create_v2_project_fixture(tmp_path / 'projects', state=WorkflowState.DRAFT_READY)
    layout = repair.resolve_project_layout(project)
    monkeypatch.setattr(repair, '_has_post_retry_activity', lambda *args: True)
    record = {'state_before': 'draft_ready', 'delegation': {'role': 'writer'}}

    def fail_review(_):
        raise ValueError('Trạm 07 chưa đạt')

    monkeypatch.setattr(repair.script_review, 'require_passed_review', fail_review)
    ok, error, _ = repair._verify_retry_validated(tmp_path, project.name, layout, tmp_path, record)
    assert not ok
    assert 'Trạm 07 chưa đạt' in error


@pytest.mark.parametrize('blocked', [False, True])
def test_passed_station07_retires_dispatch_requests_and_ticket(tmp_path, blocked):
    from healthvideo.workflows import (
        change_request,
        decision,
        holds,
        incidents,
        operator,
        runner,
    )
    from tests.workflows.test_script_review import _deps, _queue, _report

    project = _queue(tmp_path)
    revision = repair.resolve_project_layout(project).artifact_root
    for cause in ('dispatch', 'Sửa đích script/script.yaml. dispatch'):
        change_request.request_change(
            project, 'edit_script', f'Sửa đích script/script.yaml. {cause}',
            {'source': 'leader-repair', 'cause': cause}, now=datetime.now(UTC),
        )
    requests = change_request.pending(project)
    _report(project, issue_statuses={'PR1-07': 'resolved'})
    repair.script_review.record_review(project, repair.script_review.script_hash(project))
    hold = holds.path_for(tmp_path, project.name)
    failure = incidents.Incident('001', 'draft', 'dispatch', incidents.Target(file='script/script.yaml'),
                                 'old', 'deterministic_data', requests[-1][1]['context']['cause'])
    ticket = incidents.open_ticket(tmp_path, project.name, failure, cause=failure.message)
    write_yaml_atomic(hold.with_name('leader-guidance.yaml'), {
        'guidance_version': 1, 'revision': '001', 'step': 'draft', 'role': 'writer',
        'brief': requests[-1][1]['brief'],
    })
    if blocked:
        incidents.write_blocked(hold, failure.message, failure)
        repair.repair_once(tmp_path, project.name, invoke=lambda *a, **kw: pytest.fail('Unexpected agent call'))
    assert operator.get_next_action(project).kind == 'prepare_medical_review'
    state = {'value': WorkflowState.DRAFT_READY}
    report = runner.run_queue(tmp_path, _deps(state, lambda *a, **kw: pytest.fail('Unexpected agent call')), once=True)
    assert state['submitted'] and not report.blocked
    assert not change_request.pending(project)
    assert all(read_yaml(path)['outcome'] == 'no_open_issue' for path, _ in requests)
    assert decision.next_action(tmp_path, project.name).step == 'script_review'
    assert repair.script_review.next_script_action(project) == 'submit_medical'
    assert not (revision / 'reviews/medical-approval.yaml').exists()
    assert not incidents.open_tickets(tmp_path)
    assert read_yaml(ticket)['status'] == 'obsolete'
    assert len(list(ticket.parent.glob('*.yaml'))) == 1
    assert holds.block(tmp_path, project.name) is None


@pytest.mark.parametrize('role,file,has_issue', [
    ('editor', 'posts/shorts-plan.yaml', False),
    ('storyboard_director', 'storyboard/storyboard.yaml', False),
    ('editor', 'posts/shorts-plan.yaml', True),
])
def test_retires_empty_production_dispatch_at_worker_boundary(tmp_path, role, file, has_issue):
    from healthvideo.workflows import change_request, decision, holds, incidents

    project = _make_v2_project_in_state(tmp_path / 'projects', WorkflowState.PRODUCTION_IN_PROGRESS)
    approval = project / 'revisions/001/reviews/medical-approval.yaml'
    approved = approval.read_bytes()
    brief = f'Sửa đích {file}. dispatch'
    change_request.request_change(
        project, 'edit_production', brief, {'source': 'leader-repair', 'cause': brief}, now=datetime.now(UTC),
    )
    [(request, _)] = change_request.pending(project)
    if has_issue:
        substantive = f'Sửa đích {file}. Nhãn clip không khớp lời đọc.'
        change_request.request_change(
            project, 'edit_production', substantive,
            {'source': 'leader-repair', 'cause': substantive}, now=datetime.now(UTC),
        )
    hold = holds.path_for(tmp_path, project.name)
    guide = hold.with_name('leader-guidance.yaml')
    write_yaml_atomic(guide, {'guidance_version': 1, 'revision': '001', 'step': 'revise_product',
                             'role': role, 'brief': brief})
    failure = incidents.Incident('001', 'revise_product', 'dispatch', incidents.Target(file=file),
                                 'old', 'deterministic_data', brief)
    incidents.write_blocked(hold, brief, failure)
    ticket = incidents.open_ticket(tmp_path, project.name, failure, cause=brief)

    action = decision.prepare_action(tmp_path, project.name)
    if has_issue:
        assert [row['brief'] for _, row in change_request.pending(project)] == [substantive]
    else:
        assert action.step not in {'revise_product', 'revise_production', 'repair'}
    assert read_yaml(request)['applied'] is True
    assert read_yaml(request)['outcome'] == ('superseded_dispatch' if has_issue else 'no_open_issue')
    assert read_yaml(ticket)['status'] == 'obsolete'
    assert not guide.exists()
    assert holds.block(tmp_path, project.name) is None
    assert approval.read_bytes() == approved


@pytest.mark.parametrize(('criterion', 'owner', 'step'), [
    ('ca_tinh', 'writer', 'draft'), ('hinh_anh', 'storyboard_director', 'storyboard_design'),
])
def test_dispatch_repair_uses_the_current_station07_issue(tmp_path, criterion, owner, step):
    from healthvideo.agents import AgentResult
    from healthvideo.workflows import change_request, decision, holds, incidents, runner
    from tests.workflows.test_script_review import _deps, _queue, _report, _script

    project = _queue(tmp_path)
    issue = {'issue_id': 'PR1-07', 'line': 'N01', 'criterion': criterion,
             'problem': 'Ví dụ khó hiểu.', 'fix': 'Dùng ví dụ gần gũi.'}
    _report(project, scores=dict.fromkeys(repair.script_review.CRITERIA, 8) | {criterion: 6}, issues=[issue])
    repair.script_review.record_review(project, repair.script_review.script_hash(project))
    hold = holds.path_for(tmp_path, project.name)
    old_brief = 'Sửa đích script/script.yaml. dispatch'
    failure = incidents.Incident('001', 'draft', 'dispatch', incidents.Target(file='script/script.yaml'),
                                 'old', 'deterministic_data', old_brief)
    incidents.write_blocked(hold, old_brief, failure)

    assert repair.repair_once(tmp_path, project.name, invoke=lambda *a, **kw: pytest.fail('Unexpected agent call')) == 'retry_requested'
    brief = read_yaml(hold.with_name('leader-guidance.yaml'))['brief']
    assert 'PR1-07' in brief and issue['fix'] in brief and 'Sửa đích' not in brief
    action = decision.next_action(tmp_path, project.name)
    assert (action.role, action.step) == (owner, step)
    assert all('Sửa đích' not in record['brief'] for _, record in change_request.pending(project))
    assert not incidents.open_tickets(tmp_path)
    if step == 'storyboard_design':
        assert repair.script_review.next_script_action(project) == 'script_review'
        return

    calls = []

    def invoke(slots, prompt, *, role, step, log_dir, **kwargs):
        calls.append((step, role))
        assert issue['fix'] in prompt
        _script(project, 'Ví dụ gần gũi hơn.')
        return AgentResult(slots[0].cli, True, False, log_dir / 'writer.log')

    runner.run_queue(tmp_path, _deps({'value': WorkflowState.DRAFT_READY}, invoke), once=True)
    assert calls == [('draft', 'writer')]


def test_leader_delegates_content_issues_to_writer_expert_editor_respecting_gates(tmp_path, monkeypatch):
    monkeypatch.setattr(repair, '_active', lambda *args: False)
    released = []
    monkeypatch.setattr(repair, '_release', lambda root, slug: released.append((root, slug)))

    # Case A: writer in DRAFT_READY -> creates edit_script change request & releases hold
    root_a = tmp_path / 'case_a'
    proj_a = create_v2_project_fixture(root_a / 'projects', state=WorkflowState.DRAFT_READY)
    logs_a = root_a / 'topics/logs' / proj_a.name
    logs_a.mkdir(parents=True)
    write_block_fixture(logs_a / 'blocked.txt', 'Script rejected by critic', encoding='utf-8')
    monkeypatch.setattr(
        repair, '_ask',
        lambda *args: repair.Diagnosis(
            action='delegate', delegate_role='writer', cause='Missing hook',
            evidence=['critic log'], brief='Rewrite hook for clarity',
        ),
    )
    assert repair.repair_once(root_a, proj_a.name) == 'retry_requested'
    assert released == [(root_a, proj_a.name)]
    assert list((proj_a / 'revisions/001/reviews/changes').glob('*-requested.yaml'))

    # Case B: medical_expert in DRAFT_READY -> appends open WriterQuestion & releases hold
    root_b = tmp_path / 'case_b'
    proj_b = create_v2_project_fixture(root_b / 'projects', state=WorkflowState.DRAFT_READY)
    logs_b = root_b / 'topics/logs' / proj_b.name
    logs_b.mkdir(parents=True)
    write_block_fixture(logs_b / 'blocked.txt', 'Missing PMID', encoding='utf-8')
    monkeypatch.setattr(
        repair, '_ask',
        lambda *args: repair.Diagnosis(
            action='delegate', delegate_role='medical_expert', cause='Unverified claim',
            evidence=['evidence log'], brief='Verify PMID for claim C01',
        ),
    )
    assert repair.repair_once(root_b, proj_b.name) == 'retry_requested'
    q_data = read_yaml(proj_b / 'revisions/001/script/questions.yaml')
    assert len(q_data['questions']) == 1 and q_data['questions'][0]['ask'] == 'Verify PMID for claim C01'

    # Case C: medical_expert AFTER medical gate -> must NOT revoke approval, holds as needs_attention
    root_c = tmp_path / 'case_c'
    proj_c = create_v2_project_fixture(root_c / 'projects', state=WorkflowState.AWAITING_MEDICAL_REVIEW)
    logs_c = root_c / 'topics/logs' / proj_c.name
    logs_c.mkdir(parents=True)
    write_block_fixture(logs_c / 'blocked.txt', 'Medical claim question', encoding='utf-8')
    assert repair.repair_once(root_c, proj_c.name) == 'needs_attention'
    rep_c = read_hold_yaml(logs_c / repair.REPORT)
    assert rep_c['delegation']['requires_doctor_reopen'] is True

    # Case D: editor in PRODUCTION_IN_PROGRESS receives a scoped presentation repair before review.
    root_d = tmp_path / 'case_d'
    proj_d = create_v2_project_fixture(root_d / 'projects', state=WorkflowState.DRAFT_READY)
    manifest_d = read_yaml(proj_d / 'project.yaml')
    manifest_d['state'] = WorkflowState.PRODUCTION_IN_PROGRESS.value
    write_yaml_atomic(proj_d / 'project.yaml', manifest_d)
    logs_d = root_d / 'topics/logs' / proj_d.name
    logs_d.mkdir(parents=True)
    write_block_fixture(logs_d / 'blocked.txt', 'Storyboard timing mismatch', encoding='utf-8')
    monkeypatch.setattr(
        repair, '_ask',
        lambda *args: repair.Diagnosis(
            action='delegate', delegate_role='editor', cause='Scene pacing issue',
            evidence=['render log'], brief='Adjust S02 timing',
        ),
    )
    assert repair.repair_once(root_d, proj_d.name) == 'retry_requested'
    assert read_yaml(proj_d / 'project.yaml')['state'] == WorkflowState.PRODUCTION_IN_PROGRESS.value
    assert read_yaml(logs_d / 'leader-guidance.yaml')['step'] == 'revise_product'


def test_quota_and_timeout_enter_cooldown_without_burning_attempts(job, monkeypatch):
    root, project, logs, source, released, _ = job
    before = source.read_bytes()

    def ask_quota(root, slug, role, step, *args):
        raise AllAgentsExhausted(datetime.now(UTC) + timedelta(minutes=5))

    monkeypatch.setattr(repair, '_ask', ask_quota)
    assert repair.repair_once(root, project.name) == 'cooldown'
    report = read_hold_yaml(logs / repair.REPORT)
    assert report['attempts'] == 0
    assert report['transient_failures'] == 1
    assert source.read_bytes() == before
    assert released == []
    # Immediate retry respects cooldown
    assert repair.repair_once(root, project.name) == 'cooldown'

    # Timeout during acceptance also enters cooldown without burning attempts
    monkeypatch.setattr(repair.incidents, '_now', lambda: datetime.now(UTC) + timedelta(minutes=6))
    write_hold_yaml(logs / repair.REPORT, {'revision': '001', 'attempts': 0})

    def ask_timeout(root, slug, role, step, *args):
        if step == 'repair_diagnose':
            return repair.Diagnosis(action='retry', cause='Bug', evidence=['log'],
                                    brief='Verify transient fix')
        raise subprocess.TimeoutExpired(['codex'], 600)

    monkeypatch.setattr(repair, '_ask', ask_timeout)
    assert repair.repair_once(root, project.name) == 'cooldown'
    assert source.read_bytes() == before


def test_isolated_smoke_chain_leader_engineer_test_accept_retry_validated(tmp_path, monkeypatch):
    """End-to-end isolated smoke fixture: Leader retry -> accept -> retry -> validated."""
    project = create_v2_project_fixture(tmp_path / 'projects', state=WorkflowState.DRAFT_READY)
    logs = tmp_path / 'topics/logs' / project.name
    logs.mkdir(parents=True)
    write_block_fixture(logs / 'blocked.txt', 'ZeroDivisionError in helper', encoding='utf-8')

    monkeypatch.setattr(factory, 'stop_background', lambda root: None)
    monkeypatch.setattr(factory, 'running_pid', lambda root: None)
    monkeypatch.setattr(repair, '_release', lambda root, slug: clear_block_fixture(logs / 'blocked.txt', missing_ok=True))

    def ask_smoke(root, slug, role, step, *args):
        if step == 'repair_diagnose':
            return repair.Diagnosis(
                action='retry', cause='Transient glitch resolved', evidence=['blocked.txt'],
                brief='Retry step after transient fix',
            )
        return repair.Acceptance(passed=True, reason='Verified ready to retry')

    monkeypatch.setattr(repair, '_ask', ask_smoke)

    assert repair.repair_once(tmp_path, project.name) == 'retry_requested'
    assert not (logs / 'blocked.txt').exists()
    assert repair.repair_once(tmp_path, project.name) == 'waiting_retry'

    # Simulate factory executing retry and advancing state + passing script_review
    manifest = read_yaml(project / 'project.yaml')
    manifest['state'] = WorkflowState.AWAITING_MEDICAL_REVIEW.value
    write_yaml_atomic(project / 'project.yaml', manifest)
    monkeypatch.setattr(repair.script_review, 'require_passed_review', lambda proj: None)
    assert repair.repair_once(tmp_path, project.name) == 'validated'
    assert read_hold_yaml(logs / repair.REPORT)['validated_evidence']['state_after'] == WorkflowState.AWAITING_MEDICAL_REVIEW.value


def test_restore_and_crash_recovery_never_touch_projects_topics_docs_or_runtime_profiles(tmp_path):
    project = create_v2_project_fixture(tmp_path / 'projects')
    proj_yaml = project / 'project.yaml'
    proj_before = proj_yaml.read_bytes()
    queue_yaml = tmp_path / 'topics/queue.yaml'
    queue_yaml.parent.mkdir(parents=True)
    queue_yaml.write_text('version: 1\nentries: []\n', encoding='utf-8')
    docs_progress = tmp_path / 'docs/progress.yaml'
    docs_progress.parent.mkdir(parents=True)
    docs_progress.write_text('items: []\n', encoding='utf-8')
    feedback = tmp_path / 'profiles/doctor-feedback.yaml'
    pin_file = tmp_path / 'profiles/review-pin.yaml'
    secret_file = tmp_path / 'profiles/youtube-token.json'
    feedback.parent.mkdir(parents=True)
    feedback.write_text('notes: [keep]\n', encoding='utf-8')
    pin_file.write_text('hash: keep\n', encoding='utf-8')
    secret_file.write_text('{"token": "keep"}\n', encoding='utf-8')

    src = tmp_path / 'src/app.py'
    src.parent.mkdir(parents=True)
    src.write_text('x = 1\n', encoding='utf-8')
    rogue_code = tmp_path / 'src/rogue.py'
    rogue_code.write_text('rogue = True\n', encoding='utf-8')

    # 1. _restore_workspace must preserve projects, topics, docs, and runtime profile files
    repair._restore_workspace(tmp_path, {'src/app.py': b'x = 1\n'}, {'src/app.py'})
    assert not rogue_code.exists()
    assert proj_yaml.read_bytes() == proj_before
    assert queue_yaml.read_text(encoding='utf-8') == 'version: 1\nentries: []\n'
    assert docs_progress.read_text(encoding='utf-8') == 'items: []\n'
    assert feedback.read_text(encoding='utf-8') == 'notes: [keep]\n'
    assert pin_file.read_text(encoding='utf-8') == 'hash: keep\n'
    assert secret_file.read_text(encoding='utf-8') == '{"token": "keep"}\n'

    # 2. recover_interrupted_repairs with missing/empty before_paths must NOT unlink docs/README
    src.write_text('x = 999\n', encoding='utf-8')
    backup_dir = tmp_path / 'cache/repair-worker/backups/crash2'
    backup_dir.mkdir(parents=True)
    bak = backup_dir / '0000.bak'
    bak.write_bytes(b'x = 1\n')
    (tmp_path / repair.MAINTENANCE_STATE).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / repair.MAINTENANCE_STATE).write_text(json.dumps({
        'slug': project.name,
        'attempt': 1,
        'was_running': False,
        'pid': 999999,
        'process_token': 'dead-token',
        'backup_dir': str(backup_dir),
        'backups': [{'rel': 'src/app.py', 'backup': str(bak)}],
    }), encoding='utf-8')

    assert repair.recover_interrupted_repairs(tmp_path) is True
    assert src.read_text(encoding='utf-8') == 'x = 1\n'
    assert docs_progress.read_text(encoding='utf-8') == 'items: []\n'
    assert proj_yaml.read_bytes() == proj_before
    assert queue_yaml.exists() and feedback.exists() and pin_file.exists() and secret_file.exists()


def test_stop_background_leaves_repair_to_finish_current_round(tmp_path, monkeypatch):
    monkeypatch.setattr(factory, 'running_pid', lambda root: 1234)
    def forbidden_stop(pid):
        pytest.fail('Repair or its agent was forcibly stopped')
    monkeypatch.setattr(factory, 'stop_background', forbidden_stop)
    monkeypatch.setattr(repair, 'terminate_process_tree', forbidden_stop, raising=False)
    assert repair.stop_background(tmp_path, wait_seconds=0.0) is None

    # Live maintenance in current process must block forced stop
    state_path = tmp_path / repair.MAINTENANCE_STATE
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps({
        'pid': os.getpid(),
        'process_token': process_token(os.getpid()),
    }), encoding='utf-8')
    with pytest.raises(RuntimeError, match='maintenance'):
        repair.stop_background(tmp_path, wait_seconds=0.0)


@pytest.mark.parametrize('token', ['parent-identity', None])
def test_ensure_background_prepends_source_root_to_pythonpath_and_returns_immediately(tmp_path, monkeypatch, token):
    monkeypatch.setattr(factory, 'running_pid', lambda root: None)
    monkeypatch.setattr(repair, 'process_token', lambda pid: token)
    captured = {}

    class DummyProc:
        pid = 9876

    def fake_popen(argv, **kwargs):
        captured['argv'] = argv
        captured['env'] = kwargs['env']
        return DummyProc()

    monkeypatch.setattr(subprocess, 'Popen', fake_popen)
    assert repair.ensure_background(tmp_path) == 9876
    expected_src = str(repair.Path(repair.__file__).resolve().parents[2])
    pythonpath_parts = captured['env']['PYTHONPATH'].split(os.pathsep)
    assert pythonpath_parts[0] == expected_src
    if token:
        assert captured['argv'][-4:] == ['--parent-pid', str(os.getpid()), '--parent-token', token]
    else:
        assert '--parent-pid' not in captured['argv']
        assert '--parent-token' not in captured['argv']


def test_main_exits_cleanly_when_factory_stops_after_being_seen(tmp_path, monkeypatch):
    import sys

    pids = iter([1111, 1111, None])
    monkeypatch.setattr(factory, 'running_pid', lambda root: next(pids, None))
    monkeypatch.setattr(factory, 'projects', lambda root: [])
    monkeypatch.setattr(repair.time, 'sleep', lambda s: None)
    monkeypatch.setattr(sys, 'argv', ['repair_service', '--root', str(tmp_path)])
    repair.main()
    assert not (tmp_path / 'cache/repair-worker/topics/.xuong.lock').read_text(encoding='utf-8')


def test_recover_interrupted_diagnoses_refunds_attempt_and_cleans_dead_markers(job):
    root, project, logs, _, _, _ = job
    attempt_dir = root / 'topics/logs/repair' / project.name / '1'
    attempt_dir.mkdir(parents=True)
    log_file = attempt_dir / '20261115T120000-codex.log'
    log_file.write_text('partial log\n', encoding='utf-8')
    dead_agent = attempt_dir / '.agent-running'
    dead_job = attempt_dir / '.job-deadbeef.json'
    dead_agent.write_text(
        f"coordinator_senior\n2026-11-15T12:00:00Z\n{json.dumps({'pid': 999999, 'process_token': 'dead'})}\n",
        encoding='utf-8',
    )
    dead_job.write_text(
        json.dumps({'child_pid': 999998, 'child_process_token': 'dead-child'}),
        encoding='utf-8',
    )
    record_path = logs / repair.REPORT
    write_hold_yaml(record_path, {'revision': '001', 'attempts': 1, 'phase': 'diagnosing'})

    assert repair.recover_interrupted_repairs(root) is True
    assert not dead_agent.exists()
    assert not dead_job.exists()
    assert log_file.exists()
    recovered = read_hold_yaml(record_path)
    assert recovered['attempts'] == 0
    assert recovered['phase'] == 'interrupted'

    # Subsequent repair_once can run normally (action=repair opens dev ticket)
    assert repair.repair_once(root, project.name) == 'awaiting_dev'


def test_repair_once_returns_busy_when_diagnosing_attempt_is_live(job):
    root, project, logs, _, _, _ = job
    attempt_dir = root / 'topics/logs/repair' / project.name / '1'
    attempt_dir.mkdir(parents=True)
    live_token = process_token(os.getpid())
    assert live_token
    (attempt_dir / '.agent-running').write_text(
        f"coordinator_senior\n2026-11-15T12:00:00Z\n{json.dumps({'pid': os.getpid(), 'process_token': live_token})}\n",
        encoding='utf-8',
    )
    write_hold_yaml(logs / repair.REPORT, {'revision': '001', 'attempts': 1, 'phase': 'diagnosing'})
    assert repair._repair_attempt_live(root, project.name, 1) is True
    assert repair.repair_once(root, project.name) == 'busy'


def test_repair_once_skips_paused_project(job):
    root, project, logs, _, _, stages = job
    write_yaml_atomic(logs / 'paused.yaml', {'paused_at': '2026-11-15T20:00:00Z'})
    assert repair.repair_once(root, project.name) == 'paused'
    assert stages == []

def test_main_exits_if_starting_worker_died_before_first_observation(tmp_path, monkeypatch):
    import sys

    monkeypatch.setattr(factory, 'running_pid', lambda root: None)
    def unexpected_sleep(seconds):
        pytest.fail('Repair waited forever for a worker that already died')
    monkeypatch.setattr(repair.time, 'sleep', unexpected_sleep)
    monkeypatch.setattr(sys, 'argv', ['repair_service', '--root', str(tmp_path),
                                    '--parent-pid', str(os.getpid()),
                                    '--parent-token', 'expired-identity'])
    repair.main()


@pytest.mark.parametrize('token', [None, 'parent-identity'])
def test_main_finishes_current_repair_then_exits_when_worker_stops(tmp_path, monkeypatch, token):
    import sys

    alive = True
    completed = []
    monkeypatch.setattr(factory, 'running_pid', lambda root: 1111 if alive else None)
    monkeypatch.setattr(repair, 'is_same_process', lambda pid, token: alive)
    monkeypatch.setattr(repair, 'recover_interrupted_repairs', lambda root: None)
    monkeypatch.setattr(factory, 'projects', lambda root: [(tmp_path / 'first', None), (tmp_path / 'second', None)])
    def repair_round(root, slug, **kwargs):
        nonlocal alive
        alive = False  # Worker stops while this repair's agent is running.
        assert repair.stop_background(root, wait_seconds=0) is None
        completed.append(slug)
    monkeypatch.setattr(repair, 'repair_once', repair_round)
    def unexpected_sleep(seconds):
        pytest.fail('Repair did not exit after finishing the current round')
    monkeypatch.setattr(repair.time, 'sleep', unexpected_sleep)
    argv = ['repair_service', '--root', str(tmp_path), '--parent-pid', '1111']
    if token:
        argv.extend(['--parent-token', token])
    monkeypatch.setattr(sys, 'argv', argv)
    repair.main()
    assert completed == ['first']


def test_maintenance_restarts_factory_when_setup_fails_after_stop(tmp_path, monkeypatch):
    project = create_v2_project_fixture(tmp_path / 'projects')
    src = tmp_path / 'src/mod.py'
    src.parent.mkdir(parents=True)
    src.write_text('x = 1\n', encoding='utf-8')
    monkeypatch.setattr(factory, 'stop_background', lambda root: 13064)
    monkeypatch.setattr(factory, 'running_pid', lambda root: None)
    started = []
    monkeypatch.setattr(factory, 'start_background', lambda root: started.append(root) or 23064)
    monkeypatch.setattr(
        repair,
        '_lock_factory_for_maintenance',
        lambda root: (_ for _ in ()).throw(factory.FactoryAlreadyRunning('Xưởng đang chạy (PID đang khởi động).')),
    )

    with (
        pytest.raises(factory.FactoryAlreadyRunning),
        repair._maintenance(tmp_path, slug=project.name, attempt=1, assigned_files=[src]),
    ):
        pytest.fail('Maintenance body must not run when locking fails')

    assert started == [tmp_path]
    assert not (tmp_path / repair.MAINTENANCE_STATE).exists()


def test_lock_factory_for_maintenance_retries_windows_kernel_teardown_then_succeeds(tmp_path, monkeypatch):
    if os.name != 'nt':
        pytest.skip('Windows msvcrt locking path')
    import msvcrt

    monkeypatch.setattr(factory, 'running_pid', lambda root: None)
    sleeps = []
    monkeypatch.setattr(repair.time, 'sleep', lambda s: sleeps.append(s))
    real_locking = msvcrt.locking
    calls = 0

    def flaky_locking(fd, mode, nbytes):
        nonlocal calls
        if mode == msvcrt.LK_NBLCK:
            calls += 1
            if calls <= 3:
                raise PermissionError(13, 'Permission denied')
        return real_locking(fd, mode, nbytes)

    monkeypatch.setattr(msvcrt, 'locking', flaky_locking)
    stream = repair._lock_factory_for_maintenance(tmp_path, timeout=5.0)
    try:
        assert calls == 4
        assert len(sleeps) == 3
        payload = json.loads(factory.lock_path(tmp_path).read_text(encoding='utf-8'))
        assert payload['maintenance'] is True
    finally:
        repair._unlock_factory_maintenance(stream)


def test_lock_factory_for_maintenance_fails_fast_if_live_pid_or_timeout_expired(tmp_path, monkeypatch):
    if os.name != 'nt':
        pytest.skip('Windows msvcrt locking path')
    import msvcrt

    def always_locked(*args):
        raise PermissionError(13, 'Permission denied')

    monkeypatch.setattr(msvcrt, 'locking', always_locked)

    # 1. Live PID present -> fail immediately with zero sleeps.
    sleeps = []
    monkeypatch.setattr(repair.time, 'sleep', lambda s: sleeps.append(s))
    monkeypatch.setattr(factory, 'running_pid', lambda root: 4242)
    with pytest.raises(factory.FactoryAlreadyRunning, match='4242'):
        repair._lock_factory_for_maintenance(tmp_path, timeout=5.0)
    assert sleeps == []

    # 2. No live PID -> retry up to timeout budget then raise.
    clock = {'now': 0.0}
    monkeypatch.setattr(factory, 'running_pid', lambda root: None)
    monkeypatch.setattr(repair.time, 'monotonic', lambda: clock['now'])
    monkeypatch.setattr(repair.time, 'sleep', lambda s: clock.__setitem__('now', clock['now'] + s))
    with pytest.raises(factory.FactoryAlreadyRunning, match='đang khởi động'):
        repair._lock_factory_for_maintenance(tmp_path, timeout=1.0)
    assert clock['now'] == pytest.approx(1.0)


def test_repair_once_does_not_burn_max_repairs_when_maintenance_infrastructure_fails(tmp_path, monkeypatch):
    project = create_v2_project_fixture(tmp_path / 'projects')
    logs = tmp_path / 'topics/logs' / project.name
    logs.mkdir(parents=True)
    write_block_fixture(logs / 'blocked.txt', 'ValueError: sha256 mismatch', encoding='utf-8')
    src = tmp_path / 'src/fix.py'
    src.parent.mkdir(parents=True)
    src.write_text('ok = False\n', encoding='utf-8')
    test_file = tmp_path / 'tests/test_fix.py'
    test_file.parent.mkdir(parents=True)
    test_file.write_text('def test_fix(): pass\n', encoding='utf-8')

    monkeypatch.setattr(repair, '_active', lambda *args: False)
    monkeypatch.setattr(factory, 'stop_background', lambda root: 13064)
    monkeypatch.setattr(factory, 'running_pid', lambda root: None)
    restarted = []
    monkeypatch.setattr(factory, 'start_background', lambda root: restarted.append(root) or 13065)
    monkeypatch.setattr(
        repair,
        '_lock_factory_for_maintenance',
        lambda root: (_ for _ in ()).throw(factory.FactoryAlreadyRunning('Xưởng đang chạy (PID đang khởi động).')),
    )

    def ask_repair(root, slug, role, step, *args):
        if step == 'repair_diagnose':
            return repair.Diagnosis(
                action='repair',
                cause='Fixture fault',
                evidence=['blocked.txt'],
                files=['src/fix.py'],
                tests=['tests/test_fix.py'],
                brief='Fix fault',
            )
        pytest.fail('repair_engineer must not run when _maintenance failed')

    monkeypatch.setattr(repair, '_ask', ask_repair)
    assert repair.repair_once(tmp_path, project.name) == 'awaiting_dev'
    report = read_hold_yaml(logs / repair.REPORT)
    assert report['attempts'] == 0
    assert report.get('transient_failures', 0) == 0
    assert restarted == []
    assert list((tmp_path / 'topics/dev-tickets').glob(f'{project.name}-*.yaml'))


def test_main_updates_parent_identity_and_survives_maintenance_restart(tmp_path, monkeypatch):
    import sys

    state = {'pid': 1111, 'calls': 0}
    tokens = {1111: 'tok-1111', 2222: 'tok-2222'}

    monkeypatch.setattr(factory, 'running_pid', lambda root: state['pid'])
    monkeypatch.setattr(repair, 'process_token', lambda pid: tokens.get(pid))
    monkeypatch.setattr(repair, 'is_same_process', lambda pid, token: state['pid'] == pid and tokens.get(pid) == token)
    monkeypatch.setattr(repair, 'recover_interrupted_repairs', lambda root: False)
    monkeypatch.setattr(factory, 'projects', lambda root: [(tmp_path / 'proj', None)])

    def fake_repair_once(root, slug, **kwargs):
        state['calls'] += 1
        if state['calls'] == 1:
            # Simulate _maintenance stopping 1111 and starting 2222 with a brief startup window.
            repair._mark_factory_restarting(root, grace_seconds=15.0)
            state['pid'] = None
            return 'repair_failed'
        state['pid'] = None  # Normal factory shutdown after observing 2222.
        return 'idle'

    sleeps = {'count': 0}

    def fake_sleep(_seconds):
        sleeps['count'] += 1
        if state['pid'] is None and sleeps['count'] == 1:
            state['pid'] = 2222

    monkeypatch.setattr(repair, 'repair_once', fake_repair_once)
    monkeypatch.setattr(repair.time, 'sleep', fake_sleep)
    monkeypatch.setattr(sys, 'argv', [
        'repair_service', '--root', str(tmp_path),
        '--parent-pid', '1111', '--parent-token', 'tok-1111',
    ])

    repair.main()
    assert state['calls'] == 2
    assert sleeps['count'] >= 1
    assert not (tmp_path / repair.RESTARTING_STATE).exists()


@pytest.mark.parametrize('error', [ConnectionError('offline'), TimeoutError('late'),
                                 PermissionError(13, 'sharing violation', 'diagnosis.yaml', 32)])
def test_temporary_infrastructure_failure_refunds_repair_with_total_cap(job, monkeypatch, error):
    root, project, logs, source, released, _ = job

    def fail(*args):
        raise error

    monkeypatch.setattr(repair, '_ask', fail)
    now = datetime.now(UTC)
    monkeypatch.setattr(repair.incidents, '_now', lambda: now)
    for index, delay in enumerate((120, 600, 1800)):
        assert repair.repair_once(root, project.name) == 'cooldown'
        record = read_hold_yaml(logs / repair.REPORT)
        assert record['attempts'] == 0
        assert record['transient_failures'] == index + 1
        now += timedelta(seconds=delay)
    assert repair.repair_once(root, project.name) == 'awaiting_dev'
    assert not released
    assert source.read_text(encoding='utf-8') == 'broken = True\n'


def _make_v2_project_in_state(projects_root, state: WorkflowState):
    from healthvideo.domain.gate_review import GateKind
    from healthvideo.workflows.gate_review import approve_gate, reject_gate
    from tests.helpers import advance_v2_project_to_video_review

    now = datetime.now(UTC)
    if state in {WorkflowState.DRAFT_READY, WorkflowState.AWAITING_MEDICAL_REVIEW}:
        return create_v2_project_fixture(projects_root, state=state)
    if state == WorkflowState.NEEDS_MEDICAL_REVISION:
        proj = create_v2_project_fixture(projects_root, state=WorkflowState.AWAITING_MEDICAL_REVIEW)
        reject_gate(
            proj, GateKind.MEDICAL, reviewer='Doc', reason='Fix storyboard',
            resume_state=WorkflowState.DRAFT_READY, now=now,
        )
        return proj
    if state in {WorkflowState.MEDICALLY_APPROVED, WorkflowState.PRODUCTION_IN_PROGRESS}:
        proj = create_v2_project_fixture(projects_root, state=WorkflowState.AWAITING_MEDICAL_REVIEW)
        approve_gate(proj, GateKind.MEDICAL, reviewer='Doc', now=now)
        if state == WorkflowState.PRODUCTION_IN_PROGRESS:
            manifest = read_yaml(proj / 'project.yaml')
            manifest['state'] = WorkflowState.PRODUCTION_IN_PROGRESS.value
            write_yaml_atomic(proj / 'project.yaml', manifest)
        return proj
    proj = create_v2_project_fixture(projects_root, state=WorkflowState.DRAFT_READY)
    advance_v2_project_to_video_review(proj, now=now)
    if state == WorkflowState.AWAITING_VIDEO_REVIEW:
        return proj
    if state == WorkflowState.NEEDS_PRODUCTION_REVISION:
        reject_gate(
            proj, GateKind.VIDEO, reviewer='Doc', reason='Fix clip',
            resume_state=WorkflowState.PRODUCTION_IN_PROGRESS, now=now,
        )
        return proj
    if state == WorkflowState.VIDEO_APPROVED:
        approve_gate(proj, GateKind.VIDEO, reviewer='Doc', now=now)
        return proj
    raise AssertionError(f'Unsupported helper state: {state}')


def test_normalize_incident_reason_preserves_cooldown_and_max_repairs(job, monkeypatch):
    root, project, logs, _source, released, stages = job
    blocked = logs / 'blocked.txt'
    base_reason = 'agent không làm đổi trạng thái (revise_medical, trạng thái needs_medical_revision): giữ nguyên'
    variants = [
        f'{base_reason}\nlog_path: attempt-1.log\n',
        f'bước revise_medical: cần sửa đầu vào hoặc cấu hình; ValueError: {base_reason}',
        f'Bước produce: đang chờ thử lại lúc 2026-11-20T08:00:00Z; RuntimeError: {base_reason}',
        f'visual_review lỗi: ValueError: {base_reason}',
    ]
    assert {repair._normalize_incident_reason(text) for text in variants} == {base_reason}

    def ask_retry_declined(root, slug, role, step, *args):
        stages.append((role, step))
        if step == 'repair_diagnose':
            return repair.Diagnosis(action='retry', cause='Fixture fault', evidence=['fixture log'],
                                    brief='Verify transient recovery.')
        return repair.Acceptance(passed=False, reason='Still failing')

    monkeypatch.setattr(repair, '_ask', ask_retry_declined)
    write_block_fixture(blocked, variants[0], encoding='utf-8')
    assert repair.repair_once(root, project.name, respect_cooldown=True) == 'repair_failed'

    # Runner ticks wrap the same reason with a hold prefix and drop log_path: cooldown & budget stay intact.
    write_block_fixture(blocked, variants[1], encoding='utf-8')
    assert repair.repair_once(root, project.name, respect_cooldown=True) == 'cooldown'
    assert repair.repair_once(root, project.name, respect_cooldown=False) == 'awaiting_dev'
    assert stages.count(('coordinator_senior', 'repair_diagnose')) == 1
    assert not released


def test_paths_and_repair_once_support_video_tests_vitest_and_typecheck(tmp_path, monkeypatch):
    project = create_v2_project_fixture(tmp_path / 'projects')
    logs = tmp_path / 'topics/logs' / project.name
    logs.mkdir(parents=True)
    write_block_fixture(logs / 'blocked.txt', 'SourceCardScene semicolon split bug', encoding='utf-8')

    tsx = tmp_path / 'video/src/scenes/SourceCardScene.tsx'
    tsx.parent.mkdir(parents=True)
    tsx.write_text('export const ok = false;\n', encoding='utf-8')
    tsx_test = tmp_path / 'video/src/scenes/SourceCardScene.test.tsx'
    tsx_test.write_text('test("ok", () => {});\n', encoding='utf-8')
    non_test = tmp_path / 'video/src/scenes/Helper.ts'
    non_test.write_text('export const x = 1;\n', encoding='utf-8')
    bad_test = tmp_path / 'tests/notes.txt'
    bad_test.parent.mkdir(parents=True)
    bad_test.write_text('not python\n', encoding='utf-8')
    (tmp_path / 'profiles').mkdir()
    (tmp_path / 'profiles/company.yaml').write_text('tiers: {}\n', encoding='utf-8')

    assert repair._paths(tmp_path, ['video/src/scenes/SourceCardScene.test.tsx'], tests=True) == [tsx_test.resolve()]
    for invalid in (
        'video/src/scenes/Helper.ts',
        'tests/notes.txt',
        'pnpm --dir video test',
        'profiles/company.yaml',
        f'projects/{project.name}/project.yaml',
    ):
        with pytest.raises(ValueError):
            repair._paths(tmp_path, [invalid], tests=True)

    monkeypatch.setattr(repair, '_active', lambda *args: False)
    released = []
    monkeypatch.setattr(repair, '_release', lambda *args: released.append(args))

    def ask(root, slug, role, step, *args):
        if step == 'repair_diagnose':
            return repair.Diagnosis(
                action='repair',
                cause='Semicolon boundary',
                evidence=['blocked.txt'],
                files=['video/src/scenes/SourceCardScene.tsx'],
                tests=['video/src/scenes/SourceCardScene.test.tsx'],
                brief='Split on semicolon.',
            )
        pytest.fail('repair_engineer must not be invoked')

    monkeypatch.setattr(repair, '_ask', ask)
    commands = []

    def run_ok(argv, **kwargs):
        commands.append(argv)
        return CompletedProcess(argv, 0, f'ok {argv[-1]}\n', '')

    assert repair.repair_once(tmp_path, project.name, run=run_ok) == 'awaiting_dev'
    assert commands == []
    assert released == []
    assert tsx.read_text(encoding='utf-8') == 'export const ok = false;\n'
    tickets = list((tmp_path / 'topics/dev-tickets').glob(f'{project.name}-*.yaml'))
    assert len(tickets) == 1
    ticket = read_yaml(tickets[0])
    assert ticket['files'] == ['video/src/scenes/SourceCardScene.tsx']
    diagnosis = next(path for path in ticket['evidence'] if path.endswith('.yaml'))
    assert read_yaml(tmp_path / diagnosis)['tests'] == ['video/src/scenes/SourceCardScene.test.tsx']


def test_delegate_content_fix_routes_new_roles_writes_leader_guidance_and_respects_gates(tmp_path, monkeypatch):
    monkeypatch.setattr(repair, '_active', lambda *args: False)
    released = []
    monkeypatch.setattr(repair, '_release', lambda root, slug: released.append((root, slug)))

    # 1. editor and storyboard_director at NEEDS_MEDICAL_REVISION -> leader-guidance.yaml (revise_medical), keep state
    for role in ('editor', 'storyboard_director'):
        root = tmp_path / f'med_rev_{role}'
        proj = _make_v2_project_in_state(root / 'projects', WorkflowState.NEEDS_MEDICAL_REVISION)
        logs = root / 'topics/logs' / proj.name
        logs.mkdir(parents=True)
        write_block_fixture(logs / 'blocked.txt', 'agent không làm đổi trạng thái', encoding='utf-8')
        monkeypatch.setattr(
            repair, '_ask',
            lambda *args, _role=role: repair.Diagnosis(
                action='delegate', delegate_role=_role, cause='Need storyboard fix',
                evidence=['log'], brief=f'Fix storyboard as {_role}',
            ),
        )
        assert repair.repair_once(root, proj.name) == 'retry_requested'
        assert read_yaml(proj / 'project.yaml')['state'] == WorkflowState.NEEDS_MEDICAL_REVISION.value
        guidance = read_yaml(logs / 'leader-guidance.yaml')
        assert guidance['revision'] == '001'
        assert guidance['role'] == role
        assert guidance['step'] == 'revise_medical'
        assert guidance['brief'] == f'Fix storyboard as {role}'
        assert guidance['at']
        assert (root, proj.name) in released

    # 2. DRAFT_READY routes storyboard_director -> storyboard_design and voice_director -> voice_prep
    for role, expected_step in (('storyboard_director', 'storyboard_design'), ('voice_director', 'voice_prep')):
        root = tmp_path / f'draft_{role}'
        proj = _make_v2_project_in_state(root / 'projects', WorkflowState.DRAFT_READY)
        logs = root / 'topics/logs' / proj.name
        logs.mkdir(parents=True)
        write_block_fixture(logs / 'blocked.txt', 'Draft artifact invalid', encoding='utf-8')
        monkeypatch.setattr(
            repair, '_ask',
            lambda *args, _role=role, _step=expected_step: repair.Diagnosis(
                action='delegate', delegate_role=_role, cause='Artifact issue',
                evidence=['log'], brief=f'Fix {_step}',
            ),
        )
        assert repair.repair_once(root, proj.name) == 'retry_requested'
        assert read_yaml(logs / 'leader-guidance.yaml')['step'] == expected_step

    # 3. PRODUCTION_IN_PROGRESS with shorts_producer -> leader-guidance.yaml (shorts_plan)
    root_s = tmp_path / 'prod_shorts'
    proj_s = _make_v2_project_in_state(root_s / 'projects', WorkflowState.PRODUCTION_IN_PROGRESS)
    logs_s = root_s / 'topics/logs' / proj_s.name
    logs_s.mkdir(parents=True)
    write_block_fixture(logs_s / 'blocked.txt', 'Invalid shorts-plan.yaml', encoding='utf-8')
    monkeypatch.setattr(
        repair, '_ask',
        lambda *args: repair.Diagnosis(
            action='delegate', delegate_role='shorts_producer', cause='Clip bounds mismatch',
            evidence=['log'], brief='Rebuild shorts-plan within bounds',
        ),
    )
    assert repair.repair_once(root_s, proj_s.name) == 'retry_requested'
    assert read_yaml(logs_s / 'leader-guidance.yaml')['step'] == 'shorts_plan'
    assert read_yaml(proj_s / 'project.yaml')['state'] == WorkflowState.PRODUCTION_IN_PROGRESS.value

    # 4. Protected work still requires the doctor after approval or at the video gate.
    for role, state in (
        ('writer', WorkflowState.MEDICALLY_APPROVED),
        ('medical_expert', WorkflowState.MEDICALLY_APPROVED),
        ('storyboard_director', WorkflowState.PRODUCTION_IN_PROGRESS),
        ('voice_director', WorkflowState.NEEDS_PRODUCTION_REVISION),
        ('shorts_producer', WorkflowState.AWAITING_VIDEO_REVIEW),
    ):
        root_g = tmp_path / f'gate_{role}_{state.value}'
        proj_g = _make_v2_project_in_state(root_g / 'projects', state)
        logs_g = root_g / 'topics/logs' / proj_g.name
        logs_g.mkdir(parents=True)
        write_block_fixture(logs_g / 'blocked.txt', 'Post-gate issue', encoding='utf-8')
        monkeypatch.setattr(
            repair, '_ask',
            lambda *args, _role=role: repair.Diagnosis(
                action='delegate', delegate_role=_role, cause='Requires doctor',
                evidence=['log'], brief='Needs reopen',
                requires_doctor='gate' if _role == 'storyboard_director' else None,
            ),
        )
        assert repair.repair_once(root_g, proj_g.name) == 'needs_attention'
        delegation = read_hold_yaml(logs_g / repair.REPORT)['delegation']
        assert delegation['requires_doctor_reopen'] is True
        assert delegation['status'] == 'awaiting_doctor_reopen'
        assert not (logs_g / 'leader-guidance.yaml').exists()

    # 5. If _release raises, newly created leader-guidance.yaml is cleaned up
    root_r = tmp_path / 'release_fail'
    proj_r = _make_v2_project_in_state(root_r / 'projects', WorkflowState.NEEDS_MEDICAL_REVISION)
    logs_r = root_r / 'topics/logs' / proj_r.name
    logs_r.mkdir(parents=True)
    write_block_fixture(logs_r / 'blocked.txt', 'Release check error', encoding='utf-8')
    monkeypatch.setattr(repair, '_release', lambda *args: (_ for _ in ()).throw(ValueError('release blocked')))
    monkeypatch.setattr(
        repair, '_ask',
        lambda *args: repair.Diagnosis(
            action='delegate', delegate_role='editor', cause='Storyboard issue',
            evidence=['log'], brief='Fix storyboard',
        ),
    )
    assert repair.repair_once(root_r, proj_r.name) == 'repair_failed'
    assert not (logs_r / 'leader-guidance.yaml').exists()


@pytest.mark.usefixtures("fake_factory_wake")
def test_retry_project_allow_repair_release_and_orphaned_chat_step_marker(tmp_path, monkeypatch):
    from healthvideo.workflows import chat, dashboard_operations, production_retry

    project = _make_v2_project_in_state(tmp_path / 'projects', WorkflowState.MEDICALLY_APPROVED)
    logs = tmp_path / 'topics/logs' / project.name
    logs.mkdir(parents=True)
    monkeypatch.setattr(dashboard_operations.factory, 'running_pid', lambda _: None)
    monkeypatch.setattr(dashboard_operations, '_retry_api', lambda: production_retry)
    production_retry.record_failure(
        tmp_path, project, WorkflowState.MEDICALLY_APPROVED,
        repair.incidents.validation_error('produce', 'visual_budget.out_of_range',
                                          repair.incidents.Target(file='storyboard/storyboard.yaml'),
                                          'visual budget failed'),
    )
    write_block_fixture(logs / 'blocked.txt', 'visual budget failed', encoding='utf-8')

    # Without allow_repair_release, unchanged validation failure stays held.
    with pytest.raises(ValueError, match='visual budget failed'):
        dashboard_operations.retry_project(tmp_path, project.name, expected_revision='001')

    # Empty .chat-step-running marker still blocks retry.
    step_marker = logs / chat.STEP_MARKER
    step_marker.touch()
    with pytest.raises(ValueError, match='Bước đang chạy'):
        dashboard_operations.retry_project(
            tmp_path, project.name, expected_revision='001', allow_repair_release=True,
        )

    # Live .chat-step-running marker still blocks retry.
    live_token = process_token(os.getpid())
    assert live_token
    step_marker.write_text(
        json.dumps({'pid': os.getpid(), 'process_token': live_token}), encoding='utf-8',
    )
    with pytest.raises(ValueError, match='Bước đang chạy'):
        dashboard_operations.retry_project(
            tmp_path, project.name, expected_revision='001', allow_repair_release=True,
        )

    # Orphaned .chat-step-running with dead PID is cleaned up and allow_repair_release releases the hold.
    step_marker.write_text(
        json.dumps({'pid': 999999, 'process_token': 'dead-token'}), encoding='utf-8',
    )
    result = dashboard_operations.retry_project(
        tmp_path, project.name, expected_revision='001', allow_repair_release=True,
    )
    assert not step_marker.exists()
    assert not (logs / 'blocked.txt').exists()
    assert not hold_fixture_exists(logs / 'production-retry.yaml')
    assert result['retry_status']['allowed'] is True


def test_station12_stop_video_qa_error_yaml_resilience_and_fingerprints(tmp_path, monkeypatch):
    from healthvideo.workflows import dashboard, production_retry, telegram_bot

    project = _make_v2_project_in_state(tmp_path / 'projects', WorkflowState.PRODUCTION_IN_PROGRESS)
    logs = tmp_path / 'topics/logs' / project.name
    logs.mkdir(parents=True)

    # 1. 'Trạm 12 chưa đạt' stops at needs_attention after default auto-retries are exhausted
    called = []
    monkeypatch.setattr(repair, '_ask', lambda *args: called.append(args))
    write_block_fixture(logs / 'blocked.txt', 'Trạm 12 chưa đạt sau các vòng sửa; cần xử lý nhận xét.', encoding='utf-8')
    assert repair.repair_once(tmp_path, project.name) == 'needs_attention'
    assert len(called) <= 1

    # 2. _verify_retry_validated rejects video-qa.json with status == 'error'
    clear_block_fixture(logs / 'blocked.txt')
    qa_path = project / 'revisions/001/renders/video-qa.json'
    qa_path.parent.mkdir(parents=True, exist_ok=True)
    qa_path.write_text(json.dumps({'status': 'error'}), encoding='utf-8')
    layout = repair.resolve_project_layout(project)
    monkeypatch.setattr(repair, '_has_post_retry_activity', lambda *args: True)
    monkeypatch.setattr(repair.script_review, 'require_passed_review', lambda *args: None)
    monkeypatch.setattr(repair.product_review, 'require_passed_review', lambda *args: None)
    ok, err, _ = repair._verify_retry_validated(tmp_path, project.name, layout, logs, {'state_before': 'draft_ready'})
    assert not ok
    assert 'video-qa.json báo lỗi' in err

    # 3. A corrupt imported repair section does not crash repair_once.
    from healthvideo.workflows import holds

    with holds.edit(holds.path_for(tmp_path, project.name)) as ledger:
        ledger.setdefault("migration_errors", {})["repair"] = "Invalid leader-repair.yaml"
    assert repair.repair_once(tmp_path, project.name) == 'repair_failed'

    # 4. production_fingerprint & agent_fingerprint track tools/*.py and leader-guidance.yaml
    tool_file = tmp_path / 'src/healthvideo/workflows/produce.py'
    tool_file.parent.mkdir(parents=True, exist_ok=True)
    tool_file.write_text('x = 1\n', encoding='utf-8')
    prod_fp0 = production_retry.production_fingerprint(tmp_path, project, WorkflowState.PRODUCTION_IN_PROGRESS)
    agent_fp0 = production_retry.agent_fingerprint(tmp_path, project, 'revise_production', 'brief')
    tool_file.write_text('x = 2\n', encoding='utf-8')
    assert production_retry.production_fingerprint(tmp_path, project, WorkflowState.PRODUCTION_IN_PROGRESS) != prod_fp0
    assert production_retry.agent_fingerprint(tmp_path, project, 'revise_production', 'brief') != agent_fp0
    prod_fp1 = production_retry.production_fingerprint(tmp_path, project, WorkflowState.PRODUCTION_IN_PROGRESS)
    agent_fp1 = production_retry.agent_fingerprint(tmp_path, project, 'revise_production', 'brief')
    (logs / 'leader-guidance.yaml').write_text("revision: '001'\nstep: revise_production\n", encoding='utf-8')
    assert production_retry.production_fingerprint(tmp_path, project, WorkflowState.PRODUCTION_IN_PROGRESS) != prod_fp1
    assert production_retry.agent_fingerprint(tmp_path, project, 'revise_production', 'brief') != agent_fp1

    # 5. dashboard default_actions.start and telegram /xuong_start ensure repair_service
    ensured = []
    monkeypatch.setattr(factory, 'start_background', lambda root: 4242)
    monkeypatch.setattr(repair, 'ensure_background', lambda root: ensured.append(root) or 5252)
    srv = dashboard.DashboardServer(tmp_path, 0, token='tok', agents=list)
    try:
        actions = dashboard.default_actions(srv)
        assert '4242' in actions['factory/start']()
        assert ensured == [tmp_path]
    finally:
        srv.server_close()

    sent = []
    monkeypatch.setenv('TELEGRAM_BOT_TOKEN', 'tok')
    monkeypatch.setenv('TELEGRAM_CHAT_ID', '555001')
    state = telegram_bot.load_state(tmp_path)
    telegram_bot.handle_update(
        tmp_path,
        state,
        {'update_id': 1, 'message': {'message_id': 1, 'chat': {'id': 555001}, 'text': '/xuong_start'}},
        send_fn=lambda text, **kw: sent.append(text),
        typing=False,
    )
    assert ensured == [tmp_path, tmp_path]
    assert '4242' in sent[-1]


def test_factory_package_writes_and_clears_blocked_and_resists_yaml_errors(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace

    project = _make_v2_project_in_state(tmp_path / 'projects', WorkflowState.VIDEO_APPROVED)
    bad_proj = tmp_path / 'projects/corrupt-topic'
    bad_proj.mkdir(parents=True)
    (bad_proj / 'project.yaml').write_text('bad: [yaml', encoding='utf-8')
    assert [p.name for p, _ in factory.projects(tmp_path)] == [project.name]

    logs = tmp_path / 'topics/logs' / project.name
    logs.mkdir(parents=True)
    monkeypatch.setattr(factory, 'run_queue', lambda *a, **kw: SimpleNamespace(waiting_model=[], blocked=[]))
    monkeypatch.setattr(factory, 'notify', lambda *a, **kw: True)
    monkeypatch.setattr(factory, 'package_project', lambda p: (_ for _ in ()).throw(ValueError('missing mp4')))
    factory.run_factory(tmp_path, SimpleNamespace(), once=True, echo=lambda *_: None)
    assert 'bị chặn đóng gói: missing mp4' in (logs / 'blocked.txt').read_text(encoding='utf-8')

    monkeypatch.setattr(factory, 'package_project', lambda p: p)
    factory.run_factory(tmp_path, SimpleNamespace(), once=True, echo=lambda *_: None)
    assert not (logs / 'blocked.txt').exists()

    # repair_service.main() catches yaml.YAMLError from factory.projects(root) without crashing.
    pids = iter([1111, 1111, None])
    monkeypatch.setattr(factory, 'running_pid', lambda root: next(pids, None))
    monkeypatch.setattr(repair.time, 'sleep', lambda s: None)
    (tmp_path / 'topics/queue.yaml').write_text('bad: [yaml', encoding='utf-8')
    monkeypatch.setattr(sys, 'argv', ['repair_service', '--root', str(tmp_path)])
    repair.main()


def test_repair_reuses_diagnosis_until_dev_closes_ticket(tmp_path, monkeypatch):
    from healthvideo.workflows import doctor_questions

    project = _make_v2_project_in_state(tmp_path / 'projects', WorkflowState.MEDICALLY_APPROVED)
    logs = tmp_path / 'topics/logs' / project.name
    logs.mkdir(parents=True)
    blocked = logs / 'blocked.txt'
    write_block_fixture(blocked, 'bước produce lỗi: exported component missing', encoding='utf-8')
    target_src = tmp_path / 'src/healthvideo/workflows/sample.py'
    target_test = tmp_path / 'tests/workflows/test_sample.py'
    target_src.parent.mkdir(parents=True, exist_ok=True)
    target_test.parent.mkdir(parents=True, exist_ok=True)
    target_src.write_text('x = 1\n', encoding='utf-8')
    target_test.write_text('def test_ok(): assert True\n', encoding='utf-8')
    (tmp_path / 'tests/workflows/test_script_review.py').write_text('def test_sr(): assert True\n', encoding='utf-8')
    (tmp_path / 'tests/workflows/test_product_review.py').write_text('def test_pr(): assert True\n', encoding='utf-8')

    active = {'value': True}
    monkeypatch.setattr(repair, '_active', lambda root, slug=None: active['value'] and slug is None)

    steps_called: list[str] = []

    def fake_ask(root, slug, role, step, ctx, out_path, model_cls, invoke):
        steps_called.append(step)
        if step == 'repair_diagnose':
            return repair.Diagnosis(
                action='repair',
                cause='Lỗi timeout nhỏ',
                evidence=['blocked.txt: timeout'],
                files=['src/healthvideo/workflows/sample.py'],
                tests=['tests/workflows/test_sample.py'],
                brief='Sửa timeout',
            )
        if step == 'repair':
            return repair.RepairResult(status='ready', summary='Đã sửa')
        return repair.Acceptance(passed=True, reason='Đạt')

    monkeypatch.setattr(repair, '_ask', fake_ask)
    monkeypatch.setattr(repair, '_check_scope', lambda *a, **k: [])

    # action=repair opens a dev ticket immediately without waiting for idle or running repair_engineer
    assert repair.repair_once(tmp_path, project.name) == 'awaiting_dev'
    assert doctor_questions.open_question(tmp_path, project.name) is None
    assert steps_called == ['repair_diagnose']
    tickets = list((tmp_path / 'topics/dev-tickets').glob(f'{project.name}-*.yaml'))
    assert len(tickets) == 1

    # Second call stays awaiting_dev without re-diagnosing
    active['value'] = False
    assert repair.repair_once(tmp_path, project.name) == 'awaiting_dev'
    assert steps_called == ['repair_diagnose']

    monkeypatch.setattr(repair, '_release', lambda *_: clear_block_fixture(blocked))
    repair.incidents.close_ticket(tmp_path, tickets[0].stem, commit='abc1234')
    assert repair.repair_once(tmp_path, project.name) == 'retry_requested'
    assert repair.repair_once(tmp_path, project.name) == 'waiting_retry'
    assert steps_called == ['repair_diagnose']
    assert doctor_questions.open_question(tmp_path, project.name) is None



@pytest.mark.usefixtures("fake_factory_wake")
def test_fixed_shorts_plan_ticket_resumes_producer(tmp_path):
    from healthvideo.agents import AgentResult
    from healthvideo.workflows import decision, gate_review, runner, shorts_plan
    from tests.helpers import create_long_form_project_fixture

    project = create_long_form_project_fixture(tmp_path / 'projects')
    slug = project.name
    revision = project / 'revisions/001'
    gate_review.approve_gate(project, gate_review.GateKind.MEDICAL, reviewer='Fixture',
                             now=datetime(2026, 12, 5, tzinfo=UTC))
    manifest_path = project / 'project.yaml'
    manifest = read_yaml(manifest_path)
    write_yaml_atomic(manifest_path, {**manifest, 'state': WorkflowState.PRODUCTION_IN_PROGRESS.value})
    approval_path = revision / 'reviews/medical-approval.yaml'
    approval = approval_path.read_bytes()
    write_yaml_atomic(tmp_path / 'topics/queue.yaml', {'version': 1, 'entries': [
        {'slug': slug, 'title': 'Fixture', 'question': 'Test?', 'added': '2026-12-05'},
    ]})
    incident = repair.incidents.Incident(
        '001', 'shorts_plan', 'dispatch', repair.incidents.Target(file=shorts_plan.SHORTS_PLAN_ARTIFACT),
        'shorts-fixture', 'deterministic_data',
    )
    handoff = repair._hold_for_dev(tmp_path, slug, incident, {'revision': '001'},
                                   cause='Fixture: đã hết ngân sách kỹ thuật.')
    action = decision.next_action(tmp_path, slug)
    assert (action.kind, action.step) == ('await_dev', 'shorts_plan')

    repair.incidents.close_ticket(tmp_path, handoff['ticket_id'], commit='abc1234')
    assert repair.repair_once(tmp_path, slug) == 'retry_requested'
    assert not repair.holds.block(tmp_path, slug)

    calls = []

    def invoke(agents, prompt, *, log_dir, role, **_):
        calls.append(role)
        proposal = tmp_path / 'shorts-input.yaml'
        write_yaml_atomic(proposal, {'clips': [{
            'id': 'CL01', 'title': 'Fixture', 'hook_text': 'Hook',
            'start_scene_id': 'S01', 'end_scene_id': 'S02', 'target_seconds': 66,
            'caption': 'Caption', 'safety_caveat': 'Giữ cảnh báo', 'safe_zone_checked': True,
        }]})
        shorts_plan.save_shorts_plan(project, proposal)
        return AgentResult(agents[0].cli, True, False, log_dir / 'shorts.log')

    deps = runner.RunDeps(
        create_project=lambda *_: project, read_state=lambda _: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda _: None, python_steps={}, invoke=invoke,
        changed_code_paths=lambda _: [], posts_ready=lambda _: True,
        shorts_plan_ready=shorts_plan.shorts_plan_ready, visual_review_pending=lambda _: False,
    )
    assert not runner.run_queue(tmp_path, deps, once=True).blocked
    assert calls == ['shorts_producer']
    assert shorts_plan.shorts_plan_ready(project)
    assert approval_path.read_bytes() == approval


def test_production_ticket_can_be_closed_before_repair_worker_sees_it(tmp_path, monkeypatch):
    from healthvideo.workflows import production_retry

    state = WorkflowState.MEDICALLY_APPROVED
    project = _make_v2_project_in_state(tmp_path / 'projects', state)
    production_retry.record_failure(tmp_path, project, state, repair.incidents.RuntimeIncidentError(
        repair.incidents.Incident('001', 'produce', 'remotion.render_failed',
                                  repair.incidents.Target(file='renders'), '', 'code_defect', 'fixture'),
    ))
    logs = tmp_path / 'topics/logs' / project.name
    blocked = logs / 'blocked.txt'
    write_block_fixture(blocked, 'bước produce lỗi: KeyError', encoding='utf-8')
    ticket = repair.incidents.open_tickets(tmp_path)[0]
    repair.incidents.close_ticket(tmp_path, ticket['id'], commit='abc1234')
    monkeypatch.setattr(repair, '_active', lambda *_: False)
    released = []

    def release(root, slug):
        released.append(slug)
        production_retry.clear_retry(root, slug)
        clear_block_fixture(blocked, )

    monkeypatch.setattr(repair, '_release', release)
    assert repair.repair_once(tmp_path, project.name) == 'retry_requested'
    assert repair.repair_once(tmp_path, project.name) == 'waiting_retry'
    assert released == []
    assert production_retry.production_incident(tmp_path, project.name) is not None
    assert production_retry.retry_status(tmp_path, project, state)['allowed']


def test_over_step_diagnosis_only_mentions_exhausted_assets(tmp_path):
    from healthvideo.storage.project_layout import resolve_project_layout

    project = _make_v2_project_in_state(tmp_path / 'projects', WorkflowState.PRODUCTION_IN_PROGRESS)
    cause = (
        'Phiếu repair-4dc93c627a23cb06, revision 001: lỗi kỹ thuật là vòng lặp produce '
        'không tiến triển. Ba asset đã hết lượt duyệt hình và còn needs_asset; vì vậy review_pending '
        'trả false. Đồng thời _produce_v2_inner thấy contact sheet, MP4 cũ và báo cáo hình '
        'đã tiêu thụ nên trả đường dẫn MP4 như một lượt thành công trước khi đối soát storyboard/recipe '
        'và xử lý needs_asset. Runner ghi submitted, giữ production_in_progress rồi lại '
        'chọn produce cho cùng đầu vào.'
    )
    failure = repair.incidents.Incident('001', 'runner', 'runner.blocked', repair.incidents.Target(),
                                      '', 'content_quality', 'vượt số bước')
    diagnosis = repair.Diagnosis(action='hold', cause=cause, evidence=['fixture'], brief='fixture')
    assert repair._detect_needs_asset(resolve_project_layout(project), failure, diagnosis=diagnosis) is None


@pytest.mark.parametrize('role', [None, 'storyboard_director', 'editor'])
@pytest.mark.usefixtures("fake_factory_wake")
def test_recovers_consumed_doctor_direction_once(tmp_path, monkeypatch, role):
    from dataclasses import replace

    from healthvideo.storage.files import sha256_file
    from healthvideo.workflows import runner

    project = _make_v2_project_in_state(tmp_path / 'projects', WorkflowState.PRODUCTION_IN_PROGRESS)
    layout = repair.resolve_project_layout(project)
    rev, slug = layout.artifact_root, project.name
    logs = tmp_path / 'topics/logs' / slug
    render = rev / 'renders/render-manifest.json'
    write_yaml_atomic(render, {'render_input_sha256': 'current-render'})
    approval = rev / 'reviews/medical-approval.yaml'
    approved = approval.read_bytes()
    budget = rev / repair.review_budget.LEDGER
    write_yaml_atomic(budget, {'version': 1, 'stages': {'product': []}})
    write_yaml_atomic(rev / repair.product_review.LOG, {'rounds': [{
        'round': 1, 'passed': False, 'issues': [
            {'issue_id': 'PR1-01', 'at': 'S05@00:48', 'criterion': 'hinh_ro',
             'problem': 'S05 cần chỉnh bố cục; S44 cần phiếu kỹ thuật riêng.',
             'fix': 'Chỉnh bố cục S05.', 'fixable': False, 'edits': []},
        ],
    }]})
    direction = 'Chỉnh bố cục S05 trong storyboard/storyboard.yaml.'
    prior = repair.incidents.Incident(
        '001', 'product_review', 'legacy:review stopped', repair.incidents.Target(),
        sha256_file(render), 'doctor_decision',
    )
    option = {'id': 'retry_repair_cycle', 'label': 'Sửa hình', 'direction': direction}
    detail = 'duyệt sản phẩm lỗi: Trạm 12 chưa đạt; lỗi vượt phạm vi thợ dựng.'
    if role:
        logs.mkdir(parents=True)
        write_block_fixture(logs / 'blocked.txt', detail, encoding='utf-8')
        raw = repair._blocked_incident(tmp_path, slug, layout, detail)
        evidence = repair._editorial_evidence(layout, raw, detail)
        prior = replace(raw, input_hash=repair.canonical_json_hash(evidence), klass='doctor_decision')
        option.update(id='opt-1', action='delegate', delegate_role=role)
    repair.incidents.record_evidence(tmp_path, slug, prior)
    question = repair.doctor_questions.ask(
        tmp_path, slug, station='repair', kind='escalation', question='Chọn cách sửa trình bày',
        options=[option, {'id': 'pause_project', 'label': 'Tạm dừng'}],
        incident=prior,
    )
    repair.doctor_questions.answer(tmp_path, slug, question['id'], option['id'])
    assert repair._doctor_release(tmp_path, slug, layout, question['id'], detail)
    if role is None:
        route_error = repair.incidents.Incident(
            '001', 'revise_product', 'legacy:bước revise_product ngoài quyền sửa (editor); -> storyboard_director',
            repair.incidents.Target(), '', 'code_defect',
        )
        ticket = repair._hold_for_dev(tmp_path, slug, route_error, {'revision': '001'}, cause='Sai vai')
        repair.incidents.close_ticket(tmp_path, ticket['ticket_id'], commit='abc1234')
    else:
        repair.doctor_questions.ask(
            tmp_path, slug, station='repair', kind='escalation', question='Hỏi lại cùng bước.',
            options=[option, {'id': 'pause_project', 'label': 'Tạm dừng'}],
            fingerprint='duplicate-escalation',
        )
    guidance = logs / 'leader-guidance.yaml'
    before = budget.read_bytes()
    monkeypatch.setattr(repair, '_active', lambda *_: False)

    assert repair.repair_once(tmp_path, slug) == 'retry_requested'
    assert read_yaml(guidance)['role'] == (role or 'storyboard_director')
    assert read_yaml(guidance)['step'] == 'revise_product'
    assert direction in read_yaml(guidance)['brief']
    assert runner._allowed_revise_product_scope(tmp_path, project) == ({'S05'}, False)
    stamp = guidance.stat().st_mtime_ns
    if role is None:
        assert repair.repair_once(tmp_path, slug) == 'waiting_retry'
    else:
        assert repair.repair_once(tmp_path, slug) == 'idle'
    assert guidance.stat().st_mtime_ns == stamp
    assert budget.read_bytes() == before
    assert approval.read_bytes() == approved
    assert repair.doctor_questions.open_question(tmp_path, slug) is None
    history = repair.doctor_questions.history(tmp_path, slug)
    assert [row['status'] for row in history] == (['answered'] if role is None else ['answered', 'superseded'])
    if role is not None:
        guidance.unlink()
        write_block_fixture(logs / 'blocked.txt', detail, encoding='utf-8')
        assert repair.repair_once(tmp_path, slug) == 'needs_attention'
        assert not guidance.exists()


@pytest.mark.parametrize('used', [1, 3])
@pytest.mark.usefixtures("fake_factory_wake")
def test_visual_budget_stop_rechecks_current_usage(tmp_path, monkeypatch, used):
    from healthvideo.domain.queue import QueueEntry
    from healthvideo.workflows import runner

    state = WorkflowState.PRODUCTION_IN_PROGRESS
    project = _make_v2_project_in_state(tmp_path / 'projects', state)
    slug = project.name
    logs = tmp_path / 'topics/logs' / slug
    blocked = logs / 'blocked.txt'
    logs.mkdir(parents=True)
    write_block_fixture(blocked,
        'bước visual_review lỗi: ReviewBudgetExhausted: Review budget exhausted: visual; 3/3',
        encoding='utf-8',
    )
    budget = project / 'revisions/001' / repair.review_budget.LEDGER
    write_yaml_atomic(budget, {'version': 1, 'stages': {'visual': [
        {'event_id': f'visual-{i}', 'recorded_result': {'passed': i >= used}} for i in range(3)
    ]}})
    failure = repair.incidents.Incident(
        '001', 'visual_review', 'legacy:reviewbudgetexhausted: review budget exhausted: visual; <n>/<n>',
        repair.incidents.Target(file='reviews/visual-review.yaml'), 'old-fingerprint', 'deterministic_data',
    )
    repair.incidents.open_ticket(tmp_path, slug, failure, cause='Review budget exhausted: visual; 3/3')
    before = budget.read_bytes()
    monkeypatch.setattr(repair, '_active', lambda *_: False)
    monkeypatch.setattr(repair, '_diagnose_editorial_stop', lambda *a, **kw: None)
    outcome = repair.repair_once(tmp_path, slug)
    assert budget.read_bytes() == before
    if used == 3:
        assert outcome == 'needs_attention'
        assert blocked.is_file()
        return
    assert outcome == 'retry_requested'
    assert not blocked.exists()
    assert repair.doctor_questions.history(tmp_path, slug) == []
    steps = []

    def invoke(slots, prompt, *, step, **kwargs):
        steps.append(step)
        raise AllAgentsExhausted(datetime.now(UTC) + timedelta(hours=1))

    deps = runner.RunDeps(
        create_project=lambda *a: project, read_state=lambda _: state, reject_note=lambda _: None,
        python_steps={}, invoke=invoke, changed_code_paths=lambda _: [], visual_review_pending=lambda _: False,
    )
    entry = QueueEntry(slug=slug, title='Visual review', question='Fixture?', added='2026-12-01')
    runner._run_topic(tmp_path, deps, entry, runner.RunReport())
    assert steps == ['visual_review']


def test_delegate_post_product_review_routes_to_revise_product_and_escapes_needs_production_revision(
    tmp_path, monkeypatch
):
    from healthvideo.workflows import change_request, product_review

    monkeypatch.setattr(repair, '_active', lambda *args: False)
    released = []
    monkeypatch.setattr(repair, '_release', lambda root, slug: released.append((root, slug)))

    for idx, (start_state, role) in enumerate([
        (WorkflowState.PRODUCTION_IN_PROGRESS, 'storyboard_director'),
        (WorkflowState.PRODUCTION_IN_PROGRESS, 'editor'),
        (WorkflowState.NEEDS_PRODUCTION_REVISION, 'editor'),
        (WorkflowState.MEDICALLY_APPROVED, 'storyboard_director'),
        (WorkflowState.MEDICALLY_APPROVED, 'editor'),
    ]):
        root = tmp_path / f'post_pr_{idx}'
        entry_state = (WorkflowState.PRODUCTION_IN_PROGRESS
                       if start_state == WorkflowState.NEEDS_PRODUCTION_REVISION else start_state)
        proj = _make_v2_project_in_state(root / 'projects', entry_state)
        write_yaml_atomic(proj / 'revisions/001' / product_review.LOG, {'version': 1, 'submitted': 0, 'rounds': []})
        if start_state == WorkflowState.NEEDS_PRODUCTION_REVISION:
            change_request.request_change(
                proj,
                'edit_production',
                'Restore outro',
                {'source': 'leader-repair', 'revision': '001'},
                now=datetime.now(UTC),
            )
            assert read_yaml(proj / 'project.yaml')['state'] == WorkflowState.NEEDS_PRODUCTION_REVISION.value

        logs = root / 'topics/logs' / proj.name
        logs.mkdir(parents=True, exist_ok=True)
        write_block_fixture(logs / 'blocked.txt', 'ValueError: M6.4 final scene must be nonmedical brand_outro', encoding='utf-8')
        monkeypatch.setattr(
            repair, '_ask',
            lambda *args, _role=role: repair.Diagnosis(
                action='delegate',
                delegate_role=_role,
                cause='S36 changed from brand_outro to whiteboard',
                evidence=['blocked.txt'],
                brief='Khoi phuc S36 ve brand_outro theo M6.4.',
            ),
        )
        assert repair.repair_once(root, proj.name) == 'retry_requested'
        assert read_yaml(proj / 'project.yaml')['state'] == entry_state.value
        guidance = read_yaml(logs / 'leader-guidance.yaml')
        assert guidance['step'] == 'revise_product'
        assert guidance['role'] == 'editor'
        assert 'S36' in guidance['brief']
        assert not change_request.pending(proj)
        assert (root, proj.name) in released


@pytest.mark.parametrize('block', [
    'Trạm 12 chưa đạt; lỗi vượt phạm vi thợ dựng.',
    'agent không làm đổi trạng thái (revise_production, trạng thái needs_production_revision)',
])
@pytest.mark.usefixtures("fake_factory_wake")
def test_chat_change_presentation_repair_carries_requests_and_limits_same_fault(tmp_path, monkeypatch, block):
    project = _make_v2_project_in_state(tmp_path / 'projects', WorkflowState.PRODUCTION_IN_PROGRESS)
    rev = project / 'revisions/001'
    logs = tmp_path / 'topics/logs' / project.name
    logs.mkdir(parents=True)
    blocked = logs / 'blocked.txt'
    approval = rev / 'reviews/medical-approval.yaml'
    approved = approval.read_bytes()
    change_request = repair.change_request
    monkeypatch.setattr(repair, '_active', lambda *args: False)

    def unexpected_diagnosis(*args, **kwargs):
        pytest.fail('Station 12 presentation evidence is already available')

    monkeypatch.setattr(repair, '_ask', unexpected_diagnosis)
    mark_applied = change_request.mark_applied

    def mark_after_writing_guidance(project_dir):
        guidance = read_yaml(logs / 'leader-guidance.yaml')
        pending = change_request.pending(project_dir)
        assert pending
        assert all(request['brief'] in guidance['brief'] for _, request in pending)
        mark_applied(project_dir)

    monkeypatch.setattr(change_request, 'mark_applied', mark_after_writing_guidance)
    for i in range(2):
        request = f'Adjust card spacing requested by the doctor (request {i}).'
        context = {'scene': 'S03', 'time_s': 5}
        change_request.request_change(
            project, 'edit_production', request, context, now=datetime.now(UTC),
        )
        assert read_yaml(project / 'project.yaml')['side_state']['reason_code'] == 'chat_change'
        write_yaml_atomic(rev / repair.product_review.LOG, {
            'submitted': 1,
            'rounds': [{'passed': False, 'issues': [{
                'at': 'S01–S50 (mascot)',
                'criterion': 'nhip_dung',
                'problem': 'Static mascot holds too long.',
                'fix': 'Use storyboard visuals at each beat.',
                'fixable': False,
                'edits': [],
            }]}],
        })
        write_block_fixture(blocked, block, encoding='utf-8')
        assert repair.repair_once(tmp_path, project.name) == 'retry_requested'
        assert repair.doctor_questions.open_question(tmp_path, project.name) is None
        assert read_yaml(project / 'project.yaml')['state'] == 'production_in_progress'
        guidance = read_yaml(logs / 'leader-guidance.yaml')
        assert guidance['step'] == 'revise_product'
        assert guidance['role'] == 'editor'
        assert request in guidance['brief']
        assert 'S03 @ 00:05' in guidance['brief']
        assert set(re.findall(r'\bS\d+\b', guidance['brief'])) == {f'S{n:02d}' for n in range(1, 51)}
        assert not change_request.pending(project)
        assert approval.read_bytes() == approved

    write_block_fixture(blocked,
        'dựng lại sau sửa lỗi: R5 storyboard contract failed:\n'
        'Scene S03 shot SH1 frame [0,120): ReferenceDistribution requires a text_window; owner=storyboard_director',
        encoding='utf-8',
    )
    assert repair.repair_once(tmp_path, project.name) == 'retry_requested'
    counts = read_hold_yaml(logs / repair.REPORT)['playbook_auto_counts'][repair._PRESENTATION_RETRY]
    assert counts['total'] == 3
    assert sorted(counts['by_fault'].values()) == [1, 2]


@pytest.mark.parametrize('source', ['doctor-escalation', 'playbook:PB-003'])
def test_directed_presentation_repair_resumes_video_and_carries_scope(tmp_path, monkeypatch, source):
    project = _make_v2_project_in_state(tmp_path / 'projects', WorkflowState.PRODUCTION_IN_PROGRESS)
    rev = project / 'revisions/001'
    from_doctor = source == 'doctor-escalation'
    direction = ('  Đổi nhịp ở S08_SH01.\nGiữ nguyên lời đọc.  ' if from_doctor
                 else 'Sửa phần trình bày theo issue, không đổi lời đọc/claim.')
    approval = rev / 'reviews/medical-approval.yaml'
    approved = approval.read_bytes()
    repair.change_request.request_change(
        project, 'edit_production', 'S02: sửa màu nền.', {'scene': 'S02'}, now=datetime.now(UTC),
    )
    write_yaml_atomic(rev / repair.product_review.LOG, {
        'submitted': 0,
        'rounds': [{'passed': False, 'issues': [{
            'at': 'S03–S05', 'criterion': 'nhip_dung', 'problem': 'Giữ hình quá lâu.',
            'fix': 'Đổi hình theo nhịp ở S03–S05.', 'fixable': False, 'edits': [],
        }]}],
    })
    monkeypatch.setattr(factory, 'wake_background', lambda *args: None)
    report_path = tmp_path / 'topics/logs' / project.name / repair.REPORT
    used = 6 if from_doctor else 5
    usage = {'by_fault': {'legacy': used}, 'total': used}
    write_hold_yaml(report_path, {
        'revision': '001', 'attempts': 6, 'phase': 'needs_attention',
        'playbook_auto_counts': {repair._PRESENTATION_RETRY: usage},
    })
    if from_doctor:
        repair.apply_reopen_or_delegate(
            tmp_path, project.name, repair.resolve_project_layout(project),
            direction=direction, source=source, delegate_role='editor', wake=False,
        )
    else:
        rule = playbook.PlaybookRule(
            id='PB-003', created='2026-11-25', source='seed', action='delegate', delegate_role='editor',
            direction=direction, match={'station': 'repair', 'signature': 'repair:station12_presentation_budget'},
        )
        write_yaml_atomic(tmp_path / playbook.PLAYBOOK_REL, {'rules': [rule.model_dump(exclude_none=True)]})
        monkeypatch.setattr(repair, '_active', lambda *args: False)
        write_block_fixture(report_path.parent / 'blocked.txt', 'Review budget exhausted: product', encoding='utf-8')
        assert repair.repair_once(tmp_path, project.name) == 'retry_requested'
    guidance = read_yaml(tmp_path / 'topics/logs' / project.name / 'leader-guidance.yaml')
    assert guidance['step'] == 'revise_product'
    assert guidance['role'] == 'editor'
    assert guidance['source'] == source
    assert direction in guidance['brief']
    if from_doctor:
        assert 'Cảnh trong chỉ đạo: S08' in guidance['brief']
    assert 'S03, S04, S05: Giữ hình quá lâu. Hướng sửa: Đổi hình theo nhịp ở S03–S05.' in guidance['brief']
    assert 'S02: sửa màu nền.' in guidance['brief']
    assert repair.resolve_project_layout(project).manifest.state == WorkflowState.PRODUCTION_IN_PROGRESS
    assert not repair.change_request.pending(project)
    assert approval.read_bytes() == approved
    counts = read_hold_yaml(report_path)['playbook_auto_counts'][repair._PRESENTATION_RETRY]
    assert counts['total'] == 6
    assert counts['by_fault']['legacy'] == used
    assert sum(counts['by_fault'].values()) == 6


@pytest.mark.usefixtures('fake_factory_wake')
@pytest.mark.parametrize('mode', ['findings', 'target', 'multi', 'legacy_board', 'global', 'loop', 'post_gate'])
def test_r5_storyboard_repair_routing(tmp_path, monkeypatch, mode):
    from healthvideo.workflows import (
        decision,
        holds,
        incidents,
        production_retry,
        storyboard_parts,
    )

    state = WorkflowState.PRODUCTION_IN_PROGRESS if mode == 'post_gate' else WorkflowState.DRAFT_READY
    project = _make_v2_project_in_state(tmp_path / 'projects', state)
    rev = project / 'revisions/001'
    script_path = rev / 'script/script.yaml'
    script = read_yaml(script_path)
    script['lines'].extend(
        script['lines'][0] | {'id': f'LX{i}'} for i in range(len(script['lines']), 19)
    )
    if mode != 'post_gate':
        write_yaml_atomic(script_path, script)
    board_path = rev / 'storyboard/storyboard.yaml'
    original_board = board_path.read_bytes()
    part = rev / 'storyboard/parts/S19.yaml'
    other = part.with_name('S01.yaml')
    neighbor = part.with_name('S18.yaml')
    scene = {'id': 'S19', 'status': 'ok'}
    if mode != 'legacy_board':
        if mode != 'post_gate':
            scene['script_sha256'] = storyboard_parts.script_hashes(rev)['S19']
        write_yaml_atomic(part, scene)
        write_yaml_atomic(other, {'id': 'S01', 'status': 'ok'})
        write_yaml_atomic(neighbor, {'id': 'S18', 'status': 'invalid', 'validation_error': 'Previous error'})
        other_bytes = other.read_bytes()

    message = 'Scene S19 shot S19_SH01: visual gap exceeds 6s'
    findings = [{'scenes': ['S19'], 'rule': 'r5.visual_gap', 'message': message}]
    neighbor_message = 'Scene S18: text exceeds the limit'
    if mode == 'multi':
        findings.append({'scenes': ['S18'], 'rule': 'r5.text_density', 'message': neighbor_message})
    if mode == 'global':
        findings[0].update({'global': True, 'scenes': []})
    failure = incidents.Incident(
        '001', 'produce', 'r5.presentation',
        incidents.Target(file='storyboard/storyboard.yaml',
                         scene='S19' if mode == 'target' else None),
        'input', 'deterministic_data', message,
        details=None if mode == 'target' else {'findings': findings},
    )
    logs = tmp_path / 'topics/logs' / project.name
    monkeypatch.setattr(repair, '_active', lambda *args: False)
    if mode in {'findings', 'global'}:
        production_retry.record_failure(tmp_path, project, state, incidents.IncidentError(failure))
        incidents.record_attempt(tmp_path, project.name, replace(failure, input_hash='previous'), 'failed')
    if mode == 'loop':
        for i in range(incidents.AGENT_LOOP_LIMIT - 1):
            incidents.write_blocked(logs / 'blocked.txt', message, replace(failure, input_hash=str(i)))
            assert repair.repair_once(tmp_path, project.name) == 'retry_requested'
    incidents.write_blocked(logs / 'blocked.txt', message, failure)
    outcome = repair.repair_once(tmp_path, project.name)

    if mode == 'global':
        assert outcome == 'awaiting_dev'
        assert read_yaml(part)['status'] == 'ok'
        assert incidents.open_tickets(tmp_path)
        return
    if mode == 'loop':
        assert outcome == 'waiting_doctor'
        assert repair.doctor_questions.open_question(tmp_path, project.name)
        return
    assert outcome == 'retry_requested'
    assert not incidents.open_tickets(tmp_path)
    assert (holds.read(holds.path_for(tmp_path, project.name), 'dispatch') or {}).get('kind') != 'await_dev'
    assert not holds.block(tmp_path, project.name)
    guide = read_yaml(logs / 'leader-guidance.yaml')
    assert guide['scenes'] == (['S18', 'S19'] if mode == 'multi' else ['S19'])
    assert guide['step'] == ('revise_product' if mode == 'post_gate' else 'storyboard_design')
    assert board_path.read_bytes() == original_board
    if mode != 'post_gate':
        assert guide['role'] == 'storyboard_director'
        assert decision.next_action(tmp_path, project.name).step == 'storyboard_design'
    if mode in {'findings', 'target', 'multi'}:
        assert read_yaml(part) == scene | {'status': 'invalid', 'validation_error': message}
        assert storyboard_parts.part_details(rev)['S19'] == ('invalid', message)
        assert other.read_bytes() == other_bytes
    if mode == 'multi':
        assert read_yaml(neighbor)['validation_error'] == neighbor_message


@pytest.mark.usefixtures('fake_factory_wake')
@pytest.mark.parametrize('state', [WorkflowState.MEDICALLY_APPROVED, WorkflowState.PRODUCTION_IN_PROGRESS])
@pytest.mark.parametrize('global_fault', [False, True])
def test_runtime_r5_uses_storyboard_budget_for_local_faults(tmp_path, monkeypatch, state, global_fault):
    from healthvideo.workflows import (
        decision,
        holds,
        incidents,
        production_retry,
        runner,
    )

    project = _make_v2_project_in_state(tmp_path / 'projects', state)
    slug = project.name
    log = holds.path_for(tmp_path, slug)
    rev = project / 'revisions/001'
    approval = rev / 'reviews/medical-approval.yaml'
    approved = approval.read_bytes()
    guide = log.with_name('leader-guidance.yaml')
    monkeypatch.setattr(repair, '_active', lambda *args: False)
    holds.write_repair(log, {
        'revision': '001', 'attempts': 15, 'incident_key': 'old-asset-incident',
        'phase': 'awaiting_dev',
        'playbook_auto_counts': {repair._PRESENTATION_RETRY: {
            'total': 6, 'by_fault': {'legacy': 2, 'other-fault': 4},
        }},
    })
    faults = [
        ('211,399', 'visual gap exceeds 6s', 'r5.visual_gap'),
        ('0,85', 'D2 action step must last (3, 6) seconds', 'r5.d2.step_duration'),
        ('211,399', 'D2 action step must last (3, 6) seconds', 'r5.d2.step_duration'),
        ('0,85', 'D2 step onsets must be (3, 6) seconds apart', 'r5.d2.step_onsets'),
        ('211,399', 'D2 causal action gap exceeds 6s', 'r5.d2.causal_gap'),
    ]
    target = incidents.Target(file='storyboard/storyboard.yaml', scene='S19', shot='S19_SH01')
    findings = [
        {'scenes': ['S19'], 'shot': 'S19_SH01', 'global': False, 'rule': rule,
         'message': f'Scene S19 shot S19_SH01 frame [{frames}): {message}; owner=storyboard_director'}
        for frames, message, rule in faults
    ]
    if global_fault:
        target = incidents.Target(file=target.file)
        findings = [{
            'scenes': [], 'shot': None, 'global': True, 'rule': 'r5.d2.story.median',
            'message': 'Scene/shot S19/S19_SH01 frame [0,399): '
                       'D2 story median 7s outside (3, 6); owner=storyboard_director',
        }]
    message = 'R5 quality failed (estimated=False):\n' + '\n'.join(row['message'] for row in findings)
    failure = incidents.Incident('001', 'produce', 'r5.presentation', target, 'old-input',
                                 'deterministic_data', message, details={'findings': findings})
    incidents.record_attempt(tmp_path, slug, replace(failure, revision='002'), 'dispatched')
    if not global_fault:
        other_target = replace(target, shot='S19_SH02')
        other_findings = [dict(row, shot='S19_SH02') for row in findings]
        incidents.record_attempt(tmp_path, slug, replace(
            failure, target=other_target, details={'findings': other_findings},
        ), 'dispatched')
    incidents.record_attempt(tmp_path, slug, failure, 'failed')

    for index in range(repair.MAX_REPAIRS + 1):
        current = replace(failure, input_hash=f'input-{index}')
        production_retry.record_failure(tmp_path, project, state, incidents.IncidentError(current))
        incidents.write_blocked(log.with_name('blocked.txt'), message, current)
        if global_fault or index == repair.MAX_REPAIRS:
            assert repair.repair_once(tmp_path, slug) == 'awaiting_dev'
            assert {ticket['incident_key'] for ticket in incidents.open_tickets(tmp_path)} == {current.key()}
            if global_fault:
                assert not guide.exists()
            break

        assert not incidents.open_tickets(tmp_path)
        assert repair.repair_once(tmp_path, slug) == 'retry_requested'
        assert not incidents.open_tickets(tmp_path)
        assert (holds.read(log, 'dispatch') or {}).get('kind') != 'await_dev'
        assert not holds.block(tmp_path, slug)
        handoff = read_yaml(guide)
        assert (handoff['step'], handoff['role'], handoff['scenes']) == (
            'revise_product', 'storyboard_director', ['S19'],
        )
        assert decision.next_action(tmp_path, slug).step == 'revise_product'
        assert runner._allowed_revise_product_scope(tmp_path, project) == ({'S19'}, False)
        assert approval.read_bytes() == approved


@pytest.mark.parametrize('legacy_count', [0, 2])
def test_r5_retry_counts_same_fault_across_frame_changes_and_caps_revision(tmp_path, monkeypatch, legacy_count):
    project = _make_v2_project_in_state(tmp_path / 'projects', WorkflowState.PRODUCTION_IN_PROGRESS)
    logs = tmp_path / 'topics/logs' / project.name
    record = logs / repair.REPORT
    logs.mkdir(parents=True)
    write_hold_yaml(record, {
        'revision': '001', 'attempts': 0, 'playbook_auto_counts': {repair._PRESENTATION_RETRY: legacy_count},
    })
    monkeypatch.setattr(repair, '_active', lambda *args: False)
    monkeypatch.setattr(repair, '_release', lambda *args: None)

    def repair_fault(scene, start, measurement, expected):
        write_block_fixture(logs / 'blocked.txt',
            'R5 quality failed (estimated=False):\n'
            f'Scene/shot {scene}/SH1 frame [{start},{start + 100}): '
            f'D1 text {measurement}/200 exceeds 25%; owner=storyboard_director',
            encoding='utf-8',
        )
        assert repair.repair_once(tmp_path, project.name) == expected

    repair_fault('S01', 0, 75, 'retry_requested')
    repair_fault('S01', 10, 65, 'waiting_input')
    board = project / 'revisions/001/storyboard/storyboard.yaml'
    data = read_yaml(board)
    data['scenes'][0]['evidence_highlight']['x'] = 0.2
    write_yaml_atomic(board, data)
    repair_fault('S01', 20, 55, 'retry_requested')
    for i in range(2, 6 - legacy_count):
        repair_fault(f'S{i:02d}', 0, 75, 'retry_requested')
    repair_fault('S09', 0, 75, 'awaiting_dev')
    assert repair.doctor_questions.open_question(tmp_path, project.name) is None
    counts = read_hold_yaml(record)['playbook_auto_counts'][repair._PRESENTATION_RETRY]
    assert counts['total'] == sum(counts['by_fault'].values()) == 6
    assert counts['by_fault'].get('legacy', 0) == legacy_count
    assert sorted(count for fault, count in counts['by_fault'].items() if fault != 'legacy') == (
        [1] * (4 - legacy_count) + [2]
    )


@pytest.mark.usefixtures("fake_factory_wake")
def test_delegate_answer_reapplies_without_creating_new_question(tmp_path, monkeypatch):
    from healthvideo.workflows import doctor_questions

    project = _make_v2_project_in_state(tmp_path / 'projects', WorkflowState.PRODUCTION_IN_PROGRESS)
    logs = tmp_path / 'topics/logs' / project.name
    logs.mkdir(parents=True)
    write_block_fixture(logs / 'blocked.txt', 'bước produce lỗi: M6.4 final scene must be nonmedical brand_outro', encoding='utf-8')
    monkeypatch.setattr(repair, '_active', lambda *args: False)
    monkeypatch.setattr(
        repair, '_ask',
        lambda *args: repair.Diagnosis(
            action='hold',
            cause='Cần quyết định.',
            evidence=['blocked.txt'],
            brief='Can chi dao.',
            requires_doctor='gate',
            doctor_options=[
                repair.DoctorOption(
                    label='Sửa lại brand_outro',
                    detail='Giao thợ dựng khôi phục cảnh kết.',
                    action='delegate',
                    delegate_role='editor',
                    direction='Khôi phục S36 về brand_outro.',
                ),
                repair.DoctorOption(
                    label='Giữ nguyên và chạy lại',
                    detail='Chạy lại kiểm tra một vòng nữa.',
                    action='retry_cycle',
                    direction='Kiểm tra lại cảnh kết S36.',
                ),
            ],
        ),
    )

    assert repair.repair_once(tmp_path, project.name) == 'needs_attention'
    q1 = doctor_questions.open_question(tmp_path, project.name)
    assert q1 is not None

    doctor_questions.answer(tmp_path, project.name, q1['id'], option_id='opt-1')
    clear_hold_fixture(logs / repair.REPORT, missing_ok=True)

    assert repair.repair_once(tmp_path, project.name) == 'retry_requested'
    guidance = read_yaml(logs / 'leader-guidance.yaml')
    assert guidance['question_id'] == q1['id']
    assert guidance['step'] == 'revise_product'
    assert doctor_questions.open_question(tmp_path, project.name) is None


def test_diagnosis_reused_same_key(job, monkeypatch):
    root, project, logs, _source, released, stages = job
    revision = project / 'revisions/001'
    write_yaml_atomic(revision / 'workflow/standards.yaml',
                      {'quality_standard': {'profile': 'r5_v1'}})

    def ask_retry_declined(root, slug, role, step, *args):
        stages.append((role, step))
        if step == 'repair_diagnose':
            return repair.Diagnosis(action='retry', cause='Fixture fault', evidence=['fixture log'],
                                    brief='Verify transient recovery.')
        return repair.Acceptance(passed=False, reason='Still failing')

    monkeypatch.setattr(repair, '_ask', ask_retry_declined)
    for _ in range(60):
        # Simulate recovery/reset of the old ephemeral incident counter.
        clear_hold_fixture(logs / repair.REPORT, missing_ok=True)
        repair.repair_once(root, project.name)
    assert sum(step == 'repair_diagnose' for _, step in stages) == 1
    assert released == []


def test_product_review_plan_unlocks_scene_ranges_from_location(monkeypatch):
    from types import SimpleNamespace

    layout = SimpleNamespace(manifest=SimpleNamespace(state=WorkflowState.NEEDS_PRODUCTION_REVISION), artifact_root=None)
    monkeypatch.setattr(repair.product_review, 'storyboard_repair_issues', lambda _root: [{
        'at': 'S23–S50', 'problem': 'Dùng lặp hình cơ.', 'fix': 'Thay hình.', 'criterion': 'hinh_khop_loi',
    }])
    failure = repair.incidents.Incident('001', 'product_review', 'product_review.editorial_stop',
                                      repair.incidents.Target(), '', 'doctor_decision')
    plan = repair._product_review_presentation_plan(layout, failure)
    assert set(re.findall(r'\bS\d+\b', plan[0].brief.split(':')[0])) == {f'S{n}' for n in range(23, 51)}


def test_doctor_retry_button_records_release(tmp_path, monkeypatch):
    # PYH-001: the button released the hold but the next product review re-blocked at 4/4 at once.
    from types import SimpleNamespace

    logs = tmp_path / 'topics/logs/p'
    logs.mkdir(parents=True)
    write_block_fixture(logs / 'blocked.txt',
        'duyệt sản phẩm lỗi: Review budget exhausted: product; 4/4; stop_and_present_to_doctor', encoding='utf-8')
    grants = []
    releases = []
    monkeypatch.setattr(repair.review_budget, 'grant_extra_round', lambda *a, **k: grants.append((a, k)))
    record_release = repair.incidents.record_release

    def track_release(*args):
        releases.append(args)
        return record_release(*args)

    monkeypatch.setattr(repair.incidents, 'record_release', track_release)
    monkeypatch.setattr(repair, '_is_repair_production_side_state', lambda _layout: False)
    monkeypatch.setattr(repair, '_release', lambda *_a: None)
    layout = SimpleNamespace(artifact_root=tmp_path / 'rev', manifest=SimpleNamespace(
        active_revision='001', state=WorkflowState.PRODUCTION_IN_PROGRESS))
    repair.apply_retry_repair_cycle(tmp_path, 'p', layout, wake=False)
    assert grants == []
    repair.apply_retry_repair_cycle(tmp_path, 'p', layout, wake=False, grant_id='doctor:dq-1')
    assert [args[-1] for args in releases] == ['doctor_decision']
    assert grants == [((layout.artifact_root, 'product'),
                       {'source': 'doctor', 'issue_key': 'doctor:product', 'grant_id': 'doctor:dq-1'})]


def test_repair_poll_with_open_question_does_not_spam_activity_log(tmp_path, monkeypatch):
    from healthvideo.telemetry import ACTIVITY_FILE
    from healthvideo.workflows import doctor_questions

    project = create_v2_project_fixture(tmp_path / 'projects', state=WorkflowState.DRAFT_READY)
    logs = tmp_path / 'topics/logs' / project.name
    logs.mkdir(parents=True)
    write_block_fixture(logs / 'blocked.txt',
        'Review budget exhausted: script; 2/2; issues=[style-09].',
        encoding='utf-8',
    )
    monkeypatch.setattr(repair, '_active', lambda *args: False)
    monkeypatch.setattr(
        repair, '_ask',
        lambda *args: repair.Diagnosis(
            action='hold',
            cause='Kịch bản kẹt sau 2 vòng.',
            evidence=['script-review-log.yaml'],
            brief='Cần bác sĩ chọn phương án.',
            doctor_options=[
                repair.DoctorOption(
                    label='Cắt gọn phần cơ chế',
                    detail='Giao biên kịch rút gọn.',
                    action='delegate',
                    delegate_role='writer',
                    direction='Rút gọn phần cơ chế.',
                ),
                repair.DoctorOption(
                    label='Tách thành 2 tập',
                    detail='Giao biên kịch tách bố cục.',
                    action='delegate',
                    delegate_role='writer',
                    direction='Tách thành 2 tập ngắn hơn.',
                ),
            ],
        ),
    )

    decide_calls = []
    real_decide = repair.incidents.decide

    def spy_decide(*args, **kwargs):
        decision = real_decide(*args, **kwargs)
        decide_calls.append(decision.action)
        return decision

    monkeypatch.setattr(repair.incidents, 'decide', spy_decide)

    assert repair.repair_once(tmp_path, project.name) == 'needs_attention'
    open_q = doctor_questions.open_question(tmp_path, project.name)
    assert open_q is not None and open_q['kind'] == 'escalation'
    calls_after_first_tick = len(decide_calls)

    for _ in range(5):
        assert repair.repair_once(tmp_path, project.name) == 'needs_attention'

    assert len(decide_calls) == calls_after_first_tick
    activity_path = tmp_path / ACTIVITY_FILE
    events = [
        json.loads(line)
        for line in activity_path.read_text(encoding='utf-8').splitlines()
        if line.strip()
    ]
    ask_doctor_events = [
        e for e in events
        if e.get('event') == 'incident_decision' and e.get('action') == 'ask_doctor'
    ]
    assert len(ask_doctor_events) == 1


def test_legacy_answered_escalation_reopens_when_newer_review_evidence_exists(tmp_path, monkeypatch):
    import os
    from datetime import UTC, datetime

    from healthvideo.storage.files import write_yaml_atomic
    from healthvideo.workflows import doctor_questions, playbook

    project = create_v2_project_fixture(tmp_path / 'projects', state=WorkflowState.DRAFT_READY)
    logs = tmp_path / 'topics/logs' / project.name
    logs.mkdir(parents=True)
    detail = 'duyệt sản phẩm lỗi: Review budget exhausted: product; 3/5; issues=[PR1-01].'
    write_block_fixture(logs / 'blocked.txt', detail, encoding='utf-8')
    rev_dir = project / 'revisions/001'
    budget_path = rev_dir / 'reviews/review-budget.yaml'
    budget_path.parent.mkdir(parents=True, exist_ok=True)
    budget_path.write_text('version: 1\nstages: {}\n', encoding='utf-8')

    answered_at = datetime(2026, 11, 29, 13, 0, 0, tzinfo=UTC)
    newer_ts = datetime(2026, 11, 30, 0, 21, 0, tzinfo=UTC).timestamp()
    os.utime(budget_path, (newer_ts, newer_ts))

    sig = playbook.incident_signature('repair', detail)
    write_yaml_atomic(
        doctor_questions.history_path(tmp_path, project.name),
        {
            'version': 1,
            'entries': [
                {
                    'id': 'dq-legacy-old',
                    'status': 'answered',
                    'kind': 'escalation',
                    'station': 'repair',
                    'revision': '001',
                    'signature': sig,
                    'answer': {'option_id': 'opt-1', 'at': answered_at.isoformat()},
                }
            ],
        },
    )

    monkeypatch.setattr(repair, '_active', lambda *args: False)
    monkeypatch.setattr(
        repair,
        '_ask',
        lambda *args: repair.Diagnosis(
            action='hold',
            cause='Trạm 12 dừng sau vòng review mới.',
            evidence=['product-review-log.yaml'],
            brief='Cần bác sĩ chỉ đạo hướng sửa mới.',
            doctor_options=[
                repair.DoctorOption(
                    label='Sửa storyboard theo cảnh',
                    detail='Giao storyboard_director sửa.',
                    action='delegate',
                    delegate_role='storyboard_director',
                    direction='Sửa cảnh lỗi.',
                ),
                repair.DoctorOption(
                    label='Dựng lại và chấm lại',
                    detail='Thử chu kỳ sửa mới.',
                    action='retry_repair_cycle',
                ),
            ],
        ),
    )

    assert repair.repair_once(tmp_path, project.name) == 'needs_attention'
    open_q = doctor_questions.open_question(tmp_path, project.name)
    assert open_q is not None
    assert open_q['kind'] == 'escalation'
    assert open_q['id'] != 'dq-legacy-old'


def test_legacy_answered_escalation_still_suppressed_without_newer_evidence(tmp_path, monkeypatch):
    import os
    from datetime import UTC, datetime

    from healthvideo.storage.files import write_yaml_atomic
    from healthvideo.workflows import doctor_questions, playbook

    project = create_v2_project_fixture(tmp_path / 'projects', state=WorkflowState.DRAFT_READY)
    logs = tmp_path / 'topics/logs' / project.name
    logs.mkdir(parents=True)
    detail = 'duyệt sản phẩm lỗi: Review budget exhausted: product; 3/5; issues=[PR1-01].'
    write_block_fixture(logs / 'blocked.txt', detail, encoding='utf-8')
    rev_dir = project / 'revisions/001'
    budget_path = rev_dir / 'reviews/review-budget.yaml'
    budget_path.parent.mkdir(parents=True, exist_ok=True)
    budget_path.write_text('version: 1\nstages: {}\n', encoding='utf-8')

    older_ts = datetime(2026, 11, 29, 12, 0, 0, tzinfo=UTC).timestamp()
    os.utime(budget_path, (older_ts, older_ts))
    answered_at = datetime(2026, 11, 29, 13, 0, 0, tzinfo=UTC)

    sig = playbook.incident_signature('repair', detail)
    write_yaml_atomic(
        doctor_questions.history_path(tmp_path, project.name),
        {
            'version': 1,
            'entries': [
                {
                    'id': 'dq-legacy-fresh',
                    'status': 'answered',
                    'kind': 'escalation',
                    'station': 'repair',
                    'revision': '001',
                    'signature': sig,
                    'answer': {'option_id': 'opt-1', 'at': answered_at.isoformat()},
                }
            ],
        },
    )

    monkeypatch.setattr(repair, '_active', lambda *args: False)
    monkeypatch.setattr(
        repair,
        '_ask',
        lambda *args: repair.Diagnosis(
            action='hold',
            cause='Trạm 12 dừng.',
            evidence=['product-review-log.yaml'],
            brief='Chờ bác sĩ.',
        ),
    )

    assert repair.repair_once(tmp_path, project.name) == 'needs_attention'
    assert doctor_questions.open_question(tmp_path, project.name) is None


@pytest.mark.parametrize('changed_render', [False, True])
@pytest.mark.parametrize('answered', [False, True])
def test_budget_escalation_deduplicates_old_path_keys(tmp_path, monkeypatch, changed_render, answered):
    project = create_v2_project_fixture(tmp_path / 'projects', state=WorkflowState.DRAFT_READY)
    slug = project.name
    layout = repair.resolve_project_layout(project)
    log = tmp_path / 'topics/logs' / slug
    render = layout.artifact_root / 'renders/render-manifest.json'
    write_yaml_atomic(render, {'render': 'first'})
    relative = rf'projects\{slug}\revisions\001\reviews\review-budget.yaml'
    absolute = 'E:\\Protect Your Health\\' + relative
    detail = f'Review budget exhausted: product; 3/5; evidence={absolute}; issues=[PR1-01].'
    current = repair._blocked_incident(tmp_path, slug, layout, detail)
    assert current.key() == repair._blocked_incident(
        tmp_path, slug, layout, detail.replace(absolute, relative),
    ).key()
    old_answered = replace(current, code=current.code.replace('<review-budget>',
                           repair.incidents.normalize_legacy_reason(relative)))
    old_open = replace(current, code=current.code.replace('<review-budget>',
                       repair.incidents.normalize_legacy_reason(absolute)))
    for incident in (old_answered, old_open):
        repair.incidents.record_evidence(tmp_path, slug, incident)

    questions = repair.doctor_questions
    if answered:
        write_yaml_atomic(questions.history_path(tmp_path, slug), {'entries': [{
            'id': 'dq-prior', 'kind': 'escalation', 'status': 'answered', 'incident_key': old_answered.key(),
        }]})
    write_yaml_atomic(questions.question_path(tmp_path, slug), {
        'id': 'dq-open', 'kind': 'escalation', 'status': 'open', 'incident_key': old_open.key(),
    })
    write_block_fixture(log / 'blocked.txt', detail, encoding='utf8')
    monkeypatch.setattr(repair, '_active', lambda *args: False)
    monkeypatch.setattr(repair, '_try_apply_playbook', lambda *args, **kwargs: None)
    monkeypatch.setattr(repair, '_diagnose_editorial_stop', lambda *args, **kwargs: None)
    if changed_render:
        write_yaml_atomic(render, {'render': 'second'})

    assert repair.repair_once(tmp_path, slug) == 'needs_attention'
    history = questions.history(tmp_path, slug)
    if answered:
        assert history[0]['status'] == 'answered'
    assert history[-1]['id'] == 'dq-open' and history[-1]['status'] == 'superseded'
    opened = questions.open_question(tmp_path, slug)
    if changed_render or not answered:
        assert opened is not None and opened['incident_key'] != current.key()
    else:
        assert 'dq-prior' in history[-1]['superseded_reason']
        assert opened is None


def _editorial_stop_fixture(root, monkeypatch):
    project = create_v2_project_fixture(root / 'projects', state=WorkflowState.DRAFT_READY)
    layout = repair.resolve_project_layout(project)
    logs = root / 'topics/logs' / project.name
    logs.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(repair, '_active', lambda *args: False)
    monkeypatch.setattr(repair, '_release', lambda *args: None)
    return project.name, layout, logs / 'blocked.txt'


@pytest.mark.parametrize('option_count', [0, 2])
@pytest.mark.usefixtures("fake_factory_wake")
def test_hold_diagnosis_routes_to_doctor_or_dev(tmp_path, monkeypatch, option_count):
    slug, layout, blocked = _editorial_stop_fixture(tmp_path, monkeypatch)
    write_block_fixture(blocked, 'RuntimeError: presentation needs a decision', encoding='utf-8')
    failure = repair._blocked_incident(tmp_path, slug, layout, blocked.read_text(encoding='utf-8'))
    options = [
        {'label': f'Phương án {i}', 'detail': 'Chỉnh hình.', 'action': 'delegate',
         'delegate_role': 'storyboard_director', 'direction': f'Chỉnh S0{i}.'}
        for i in range(1, option_count + 1)
    ]
    write_yaml_atomic(repair._diagnosis_cache(blocked.parent, failure), {
        'action': 'hold', 'cause': 'Cần chọn cách trình bày.', 'evidence': ['fixture'],
        'brief': 'Chỉnh hình.', 'requires_doctor': None, 'doctor_options': options,
    })
    questions = repair.doctor_questions
    if not options:
        assert repair.repair_once(tmp_path, slug) == 'awaiting_dev'
        assert questions.open_question(tmp_path, slug) is None
        ticket, = repair.incidents.open_tickets(tmp_path)
        assert 'Cần chọn cách trình bày.' in ticket['cause']
        return
    assert repair.repair_once(tmp_path, slug) == 'needs_attention'
    q = questions.open_question(tmp_path, slug)
    assert q and [item['direction'] for item in q['options'][:-1]] == ['Chỉnh S01.', 'Chỉnh S02.']
    assert not repair.incidents.open_tickets(tmp_path)
    assert not (blocked.parent / 'leader-guidance.yaml').exists()
    questions.answer(tmp_path, slug, q['id'], 'opt-1')
    assert repair.repair_once(tmp_path, slug) == 'retry_requested'
    assert read_yaml(blocked.parent / 'leader-guidance.yaml')['question_id'] == q['id']
    assert questions.open_question(tmp_path, slug) is None
    assert not repair.incidents.open_tickets(tmp_path)


@pytest.mark.usefixtures("fake_factory_wake")
def test_product_hold_reopens_after_legacy_budget_evidence_changes(tmp_path, monkeypatch):
    slug, layout, blocked = _editorial_stop_fixture(tmp_path, monkeypatch)
    rev = layout.artifact_root
    write_yaml_atomic(rev / 'renders/render-manifest.json', {'render_input_sha256': 'same-render'})
    first_detail = 'duyệt sản phẩm lỗi: Review budget exhausted: product; 5/5'
    old = replace(repair._blocked_incident(tmp_path, slug, layout, first_detail), klass='doctor_decision')
    questions = repair.doctor_questions
    first = questions.ask(
        tmp_path, slug, station='repair', kind='escalation', question='Hết lượt duyệt sản phẩm',
        options=repair._build_doctor_options({}), incident=old,
        context=[{'code': 'escalation', 'summary': first_detail}],
    )
    questions.answer(tmp_path, slug, first['id'], 'retry_repair_cycle')
    assert repair._doctor_release(tmp_path, slug, layout, first['id'], first_detail)
    monkeypatch.setattr(repair.review_budget, 'review_budget_status',
                        lambda *args: {'used': 5, 'limit': 6, 'exhausted': False, 'events': []})
    write_block_fixture(blocked, 'duyệt sản phẩm lỗi: Trạm 12 chưa đạt; lỗi vượt phạm vi thợ dựng', encoding='utf-8')
    monkeypatch.setattr(repair, '_ask', lambda *args: repair.Diagnosis(
        action='hold', cause='Cần chọn cách sửa sau khi ngân sách đổi.', evidence=['fixture'], brief='Chỉnh hình.',
        doctor_options=[repair.DoctorOption(
            label=f'Sửa S0{i}', detail='Chỉnh hình.', action='delegate',
            delegate_role='storyboard_director', direction=f'Chỉnh S0{i}.',
        ) for i in (1, 2)],
    ))
    assert repair.repair_once(tmp_path, slug) == 'needs_attention'
    new = questions.open_question(tmp_path, slug)
    assert new and new['id'] != first['id']
    assert [item['direction'] for item in new['options'][:-1]] == ['Chỉnh S01.', 'Chỉnh S02.']
    questions.answer(tmp_path, slug, new['id'], 'opt-1')
    assert repair.repair_once(tmp_path, slug) == 'retry_requested'
    assert read_yaml(blocked.parent / 'leader-guidance.yaml')['question_id'] == new['id']
    assert questions.open_question(tmp_path, slug) is None


@pytest.mark.parametrize('change', ['both', 'render', 'budget', 'issues', 'none'])
@pytest.mark.usefixtures("fake_factory_wake")
def test_editorial_diagnosis_tracks_current_visual_evidence(tmp_path, monkeypatch, change):
    slug, layout, blocked = _editorial_stop_fixture(tmp_path, monkeypatch)
    rev = layout.artifact_root
    render = rev / 'renders/render-manifest.json'
    write_yaml_atomic(render, {'render_input_sha256': 'old-render'})
    old_detail = 'Review budget exhausted: visual; 2/4; issues=[VIS-OLD]'
    write_block_fixture(blocked, old_detail, encoding='utf-8')

    def write_budget(used, issue_id, extra):
        result = {
            'passed': False,
            'issues': [{'issue_id': issue_id, 'scene': 'S07', 'criterion': 'layout'}],
        }
        events = [{'event_id': f'visual:{i}', 'recorded_result': result, 'evidence': result}
                  for i in range(used)]
        write_yaml_atomic(rev / repair.review_budget.LEDGER, {
            'version': 1, 'stages': {'visual': events},
            'grants': {'visual': [{'grant_id': 'visual-old', 'source': 'doctor',
                                   'extra_rounds': 1, 'at_used': 1}]} if extra else {},
        })

    write_budget(2, 'VIS-OLD', True)
    prompts = []

    def diagnose(root, slug, role, step, prompt, *args):
        assert step == 'repair_diagnose'
        prompts.append(prompt)
        label = 'Hướng xử lý cũ' if len(prompts) == 1 else 'Hướng xử lý hiện hành'
        return repair.Diagnosis(
            action='hold', cause=label, evidence=['visual-review.yaml'], brief=label,
            doctor_options=[
                repair.DoctorOption(label=f'{label} {i}', action='retry_cycle',
                                    detail=label, direction=label) for i in range(3)
            ],
        )

    monkeypatch.setattr(repair, '_ask', diagnose)
    questions = repair.doctor_questions
    assert repair.repair_once(tmp_path, slug) == 'needs_attention'
    first = questions.open_question(tmp_path, slug)
    assert first is not None
    questions.answer(tmp_path, slug, first['id'], 'opt-1')
    assert len(read_hold_yaml(blocked.parent / repair.REPORT)['diagnosis']['doctor_options']) == 3

    if change in {'both', 'render'}:
        write_yaml_atomic(render, {'render_input_sha256': 'new-render'})
    if change == 'both':
        # Simulate the legacy leader record carried forward from an older decision.
        report_path = blocked.parent / repair.REPORT
        report = read_hold_yaml(report_path)
        report['editorial_diagnosed_incident'] = {
            'state': layout.manifest.state.value, 'reason': old_detail,
        }
        write_hold_yaml(report_path, report)
        write_budget(3, 'VIS-NEW', False)
    elif change == 'budget':
        write_budget(3, 'VIS-OLD', False)
    elif change == 'issues':
        write_budget(2, 'VIS-NEW', True)

    # Keep the old blocked.txt to verify that context comes from current artifacts.
    assert repair.repair_once(tmp_path, slug) == ('retry_requested' if change == 'none' else 'needs_attention')
    current = questions.open_question(tmp_path, slug)
    if change == 'none':
        assert len(prompts) == 1
        assert current is None
        guidance = read_yaml(blocked.parent / 'leader-guidance.yaml')
        assert (guidance['question_id'], guidance['step']) == (first['id'], 'visual_review')
    else:
        assert len(prompts) == 2
        assert current is not None and current['id'] != first['id']
        assert current['question'] != first['question']
        assert current['options'] != first['options']
        if change == 'both':
            assert '3/3' in prompts[-1]
            assert '3/3' in str(current['context'])
            assert 'VIS-NEW' in str(current['context']) and 'S07' in str(current['context'])
            assert '2/4' not in str(current['context'])


@pytest.mark.parametrize(('first_stage', 'second_stage'), [('visual', 'product'), ('product', 'visual')])
@pytest.mark.parametrize('legacy', [False, True])
def test_doctor_retry_grant_cannot_cross_review_stages(tmp_path, monkeypatch, first_stage, second_stage, legacy):
    slug, layout, blocked = _editorial_stop_fixture(tmp_path, monkeypatch)
    first_detail = f'Review budget exhausted: {first_stage}; 3/3'
    write_block_fixture(blocked, first_detail, encoding='utf-8')
    monkeypatch.setattr(repair, '_diagnose_editorial_stop', lambda *args, **kwargs: None)
    monkeypatch.setattr(repair, '_is_repair_production_side_state', lambda layout: False)
    assert repair.repair_once(tmp_path, slug) == 'needs_attention'
    questions = repair.doctor_questions
    first = questions.open_question(tmp_path, slug)
    questions.answer(tmp_path, slug, first['id'], first['options'][0]['id'])
    if legacy:
        write_yaml_atomic(questions.history_path(tmp_path, slug), {'entries': [{
            'id': first['id'], 'status': 'answered', 'kind': 'escalation', 'revision': '001',
            'signature': first['signature'], 'context': [{'summary': first_detail}],
        }]})
    repair.playbook.append_rule(
        tmp_path, source='doctor', station='repair', signature=first['signature'],
        action='retry_cycle', direction='Thử thêm một lượt tại trạm đang dừng.',
        question_id=first['id'], slug=slug,
    )

    write_block_fixture(blocked, f'Review budget exhausted: {second_stage}; 3/3', encoding='utf-8')
    repair.apply_retry_repair_cycle(tmp_path, slug, layout, wake=False, grant_id=f'doctor:{first["id"]}')
    assert repair.review_budget.review_budget_status(layout.artifact_root, second_stage)['grants'] == []
    assert repair.repair_once(tmp_path, slug) == 'needs_attention'
    assert repair.review_budget.review_budget_status(layout.artifact_root, second_stage)['grants'] == []
    second = questions.open_question(tmp_path, slug)
    assert second is not None and second['id'] != first['id']

    write_block_fixture(blocked, first_detail, encoding='utf-8')
    repair.apply_retry_repair_cycle(tmp_path, slug, layout, wake=False, grant_id=f'doctor:{first["id"]}')
    assert len(repair.review_budget.review_budget_status(layout.artifact_root, first_stage)['grants']) == 1


@pytest.mark.parametrize('change', ['none', 'render', 'target', 'decision'])
@pytest.mark.parametrize('legacy', [True, False])
def test_product_stop_reuses_answer_after_consumed_release(tmp_path, monkeypatch, change, legacy):
    slug, layout, blocked = _editorial_stop_fixture(tmp_path, monkeypatch)
    render = layout.artifact_root / 'renders/render-manifest.json'
    write_yaml_atomic(render, {'render_input_sha256': 'same-render'})
    first_detail = 'duyệt sản phẩm lỗi: Review budget exhausted: product; 3/5'
    questions = repair.doctor_questions
    monkeypatch.setattr(repair, '_diagnose_editorial_stop', lambda *args, **kwargs: None)
    if legacy:
        first_failure = repair._blocked_incident(tmp_path, slug, layout, first_detail)
        old_failure = replace(
            first_failure, klass='doctor_decision', code=(
                'legacy:duyệt sản phẩm lỗi: review budget exhausted: product; <n>/<n>'
            ),
        )
        first = questions.ask(
            tmp_path, slug, station='repair', kind='escalation', question='Hết lượt duyệt sản phẩm',
            options=repair._build_doctor_options({}), incident=old_failure,
            signature='repair:station12_presentation_budget',
        )
    else:
        write_block_fixture(blocked, first_detail, encoding='utf-8')
        assert repair.repair_once(tmp_path, slug) == 'needs_attention'
        first = questions.open_question(tmp_path, slug)
    questions.answer(tmp_path, slug, first['id'], first['options'][0]['id'])
    assert repair._doctor_release(tmp_path, slug, layout, first['id'], first_detail)
    attempts = repair.incidents.attempts_for(tmp_path, slug, first['incident_key'])
    assert attempts[-1]['outcome'] == f'doctor:{first["id"]}'

    detail = 'duyệt sản phẩm lỗi: Trạm 12 chưa đạt; lỗi vượt phạm vi thợ dựng, cần xử lý trước khi nộp bác sĩ.'
    if change == 'render':
        write_yaml_atomic(render, {'render_input_sha256': 'new-render'})
    elif change == 'target':
        original = repair._blocked_incident

        def scoped_failure(*args):
            return replace(original(*args), target=repair.incidents.Target(scene='S07'))

        monkeypatch.setattr(repair, '_blocked_incident', scoped_failure)
    elif change == 'decision':
        detail = 'Trạm 12 chưa đạt sau các vòng sửa; cần xử lý nhận xét trước khi nộp bác sĩ.'
    write_block_fixture(blocked, detail, encoding='utf-8')
    assert repair.repair_once(tmp_path, slug) == 'needs_attention'
    current = questions.open_question(tmp_path, slug)
    if change == 'none':
        assert current is None
    else:
        assert current is not None and current['id'] != first['id']

@pytest.mark.parametrize('answered', [True, False])
def test_completed_product_direction_releases_only_stale_duplicate(tmp_path, monkeypatch, answered):
    import json
    from datetime import UTC, datetime, timedelta

    from healthvideo.storage.files import sha256_file
    from tests.workflows.test_runner import _setup_station12_revise_project

    project, _, _ = _setup_station12_revise_project(tmp_path)
    layout = repair.resolve_project_layout(project)
    rev = layout.artifact_root
    slug = project.name
    board = rev / 'storyboard/storyboard.yaml'
    render = rev / repair.product_review.RENDER_MANIFEST
    original_board = board.read_text(encoding='utf-8')
    events = []
    started = datetime.now(UTC) - timedelta(hours=1)
    previous_render = 'a' * 64
    issue = {'issue_id': 'PR1-01', 'at': 'S01'}
    for n in (1, 2):
        result = {'round': n, 'render_sha256': previous_render, 'passed': False, 'issues': [issue],
                  'snapshot': {board.relative_to(tmp_path).as_posix(): original_board}}
        events.append({'event_id': str(n), 'input_sha256': previous_render,
                       'consumed_at': started.isoformat(), 'evidence': result, 'recorded_result': result})
    write_yaml_atomic(rev / repair.product_review.LOG, {
        'version': 1, 'submitted': 2, 'rounds': [event['recorded_result'] for event in events],
    })
    write_yaml_atomic(rev / repair.review_budget.LEDGER, {'version': 1, 'stages': {'product': events}})
    board.write_text(original_board + '\n# repaired\n', encoding='utf-8')
    render.parent.mkdir(parents=True, exist_ok=True)
    (rev / 'renders/video.mp4').write_bytes(b'new cut')
    render.write_text(json.dumps({'input_hash': 'b' * 64}), encoding='utf-8')
    repair.product_review.hold(rev, 'b' * 64)
    logs = tmp_path / 'topics/logs' / slug
    detail = 'duyệt sản phẩm lỗi: Review budget exhausted: product; 2/3; stop_and_present_to_doctor.'
    failure = repair._blocked_incident(tmp_path, slug, layout, detail)
    prior = replace(failure, input_hash=previous_render)
    repair.incidents.record_evidence(tmp_path, slug, failure)
    context = [{'code': 'product', 'location': 'rev 001 · product_review',
                'summary': 'Ngân sách product đã dùng 2/3 lượt.'},
               {'code': 'PR1-01', 'location': 'S01', 'summary': 'Vấn đề còn mở'}]
    questions = repair.doctor_questions
    if answered:
        write_yaml_atomic(questions.history_path(tmp_path, slug), {'entries': [{
            'id': 'dq-prior', 'kind': 'escalation', 'status': 'answered', 'incident_key': prior.key(),
            'context': context, 'created_at': (started + timedelta(minutes=1)).isoformat(),
        }]})
        repair.incidents.record_attempt(tmp_path, slug, prior, 'doctor:dq-prior')
        repair.incidents.record_attempt(tmp_path, slug, prior, 'guidance:dq-prior')
        repair.incidents.record_attempt(tmp_path, slug, replace(prior, station='revise_product'), 'submitted')
    write_yaml_atomic(questions.question_path(tmp_path, slug), {
        'id': 'dq-duplicate', 'kind': 'escalation', 'status': 'open',
        'incident_key': failure.key(), 'context': context,
    })
    write_block_fixture(logs / 'blocked.txt', detail, encoding='utf-8')
    monkeypatch.setattr(repair, '_release', lambda *_: clear_block_fixture(logs / 'blocked.txt'))
    monkeypatch.setattr(repair, '_active', lambda *_: False)
    monkeypatch.setattr(repair, '_try_apply_playbook', lambda *_, **__: None)
    monkeypatch.setattr(repair, '_diagnose_editorial_stop', lambda *_, **__: pytest.fail('old evidence'))
    before = hold_fixture_bytes(logs / 'incidents.yaml')
    if answered:
        assert repair.repair_once(tmp_path, slug) == 'retry_requested'
        assert questions.open_question(tmp_path, slug) is None
        assert questions.history(tmp_path, slug)[-1]['status'] == 'superseded'
        assert not (logs / 'blocked.txt').exists()
        assert hold_fixture_bytes(logs / 'incidents.yaml') == before
        assert repair.product_review.next_product_action(project) == 'product_review'
        status = repair.review_budget.review_budget_status(rev, 'product')
        assert (status['used'], status['limit'], status['grants']) == (2, 3, [])
        assert repair.product_review.render_hash(project) == sha256_file(render)
    else:
        assert repair.review_budget.review_budget_status(rev, 'product')['exhausted']
        assert questions.open_question(tmp_path, slug)['id'] == 'dq-duplicate'


@pytest.mark.usefixtures("fake_factory_wake")
def test_fixed_rejected_storyboard_ticket_retries_with_validator_feedback(tmp_path):
    from healthvideo.agents import AgentResult
    from healthvideo.workflows import runner
    from tests.workflows.test_runner import _setup_station12_revise_project

    project, rev, _ = _setup_station12_revise_project(tmp_path)
    slug = project.name
    logs = tmp_path / 'topics/logs' / slug
    guidance = logs / 'leader-guidance.yaml'
    brief = 'Chỉnh phần trình bày S02 trong storyboard/storyboard.yaml.'
    write_yaml_atomic(guidance, {'revision': '001', 'role': 'storyboard_director',
                                 'step': 'revise_product', 'brief': brief})
    error = 'Storyboard không đạt chuẩn phong cách A — thiếu mascot_pose tại: Scene S02 (đầu chương CH02)'
    (logs / 'repair-scope-rejection.txt').write_text(error, encoding='utf-8')
    incident = repair.incidents.Incident(
        revision='001', station='revise_product', klass='code_defect', input_hash='',
        code=f'legacy:{repair.incidents.normalize_legacy_reason(error)}', target=repair.incidents.Target(),
    )
    ticket = repair.incidents.open_ticket(tmp_path, slug, incident, cause=error)
    write_block_fixture(logs / 'blocked.txt', 'Chờ dev lead sửa code: ' + error, encoding='utf-8')
    write_hold_yaml(logs / repair.REPORT, {
        'revision': '001', 'phase': 'awaiting_dev', 'dev_ticket': ticket.name,
    })
    repair.incidents.close_ticket(tmp_path, ticket.stem, commit='123abcd')
    assert repair.repair_once(tmp_path, slug) == 'retry_requested'
    assert read_yaml(guidance)['validation_feedback'] == error
    assert read_yaml(guidance)['brief'] == brief

    calls = []

    def invoke(agents, prompt, *, log_dir, role, **_):
        assert error in prompt
        calls.append(role)
        board = rev / 'storyboard/storyboard.yaml'
        data = read_yaml(board)
        data['scenes'][0]['narration'] = 'Out of scope'
        write_yaml_atomic(board, data)
        return AgentResult(agents[0].cli, True, False, log_dir / 'rework.log')

    deps = runner.RunDeps(
        create_project=lambda *_: project, read_state=lambda _: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda _: None, python_steps={'produce': lambda _: pytest.fail('invalid output')},
        changed_code_paths=lambda _: [], invoke=invoke, visual_review_pending=lambda _: False,
    )
    assert runner.run_queue(tmp_path, deps, once=True).blocked == [slug]
    assert calls == ['fixer']
    assert not repair.incidents.open_tickets(tmp_path)
def _answered_existing_asset_repair(root, project):
    from healthvideo.workflows import doctor_questions, incidents

    failure = incidents.Incident(
        '001', 'produce', 'needs_asset.visual_exhausted',
        incidents.Target(file='storyboard/storyboard.yaml'), 'test-input', 'doctor_decision',
        message='needs_asset.visual_exhausted: S02, S03',
    )
    question = doctor_questions.ask(
        root, project.name, station='produce', kind='escalation', question='Thay hình?',
        options=[
            {'id': 'fixer_replace_existing_asset', 'label': 'Thay hình', 'detail': 'Dùng hình có sẵn.'},
            {'id': 'pause_project', 'label': 'Tạm dừng', 'detail': 'Dừng dự án.'},
        ],
        fingerprint='escalation:needs_asset:fixture', incident=failure,
    )
    doctor_questions.answer(root, project.name, question['id'], 'fixer_replace_existing_asset')
    return {
        'source': 'doctor-escalation', 'question_id': question['id'], 'revision': '001',
        'step': 'revise_product', 'role': 'storyboard_director', 'brief': 'Thay hình S02 và S03.',
    }


def test_existing_asset_followup_recovers_scenes_from_incident(tmp_path):
    from healthvideo.workflows import doctor_questions, repair_service
    from tests.helpers import create_v2_project_fixture

    project = create_v2_project_fixture(tmp_path / 'projects')
    guide = _answered_existing_asset_repair(tmp_path, project)
    assert repair_service.ask_after_existing_asset_repair(tmp_path, project.name, guide, 'Không có hình.')
    followup = doctor_questions.open_question(tmp_path, project.name)
    assert 'S02, S03' in followup['question']


def test_repair_once_syncs_open_ticket_opened_by_runner_without_calling_diagnose(tmp_path, monkeypatch):
    from healthvideo.workflows import app_update, holds, incidents

    project = _make_v2_project_in_state(tmp_path / 'projects', WorkflowState.PRODUCTION_IN_PROGRESS)
    slug = project.name
    logs = tmp_path / 'topics/logs' / slug
    logs.mkdir(parents=True)
    monkeypatch.setattr(app_update, 'startup_version', lambda: {'hash': 'abc1234', 'date': '2026-12-01T10:00:00+00:00'})
    monkeypatch.setattr(repair, '_active', lambda *_: False)

    failure = incidents.Incident(
        '001',
        'shorts_plan',
        'shorts_plan.invalid',
        incidents.Target(file='posts/shorts-plan.yaml'),
        'fixture-fp',
        'deterministic_data',
        'Đã hết ngân sách xử lý kỹ thuật cho đích này.',
    )
    ticket_path = incidents.open_ticket(tmp_path, slug, failure, cause=failure.message)
    incidents.write_blocked(holds.path_for(tmp_path, slug), failure.message, failure)

    # Ensure leader-repair.yaml has neither phase='awaiting_dev' nor dev_ticket set.
    assert holds.read_repair(logs / repair.REPORT) == {}

    diagnose_calls = []
    monkeypatch.setattr(repair, '_ask', lambda *a, **kw: diagnose_calls.append((a, kw)))

    assert repair.repair_once(tmp_path, slug) == 'awaiting_dev'
    assert diagnose_calls == []

    updated = holds.read_repair(logs / repair.REPORT)
    assert updated['phase'] == 'awaiting_dev'
    assert updated['dev_ticket'] == f'topics/dev-tickets/{ticket_path.stem}.yaml'
    assert updated['incident_key'] == failure.key()

