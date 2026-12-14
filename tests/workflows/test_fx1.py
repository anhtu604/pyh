"""Regressions reduced from the factory records of 2026-12-13 PYH-006."""

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from healthvideo.agents import AgentResult
from healthvideo.domain.gate_review import GateKind
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.domain.queue import QueueEntry
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.workflows import (
    change_request,
    chat,
    decision,
    incidents,
    rework,
    runner,
    script_review,
)
from healthvideo.workflows.factory_deps import default_run_deps
from healthvideo.workflows.gate_review import reopen_gate, resume_gate
from tests.helpers import advance_v2_project_to_video_review, create_v2_project_fixture

CASE = read_yaml(Path(__file__).parents[1] / 'fixtures/pyh-006-fx1.yaml')


def _at_video_gate(root):
    project = create_v2_project_fixture(root / 'projects')
    manifest = project / 'project.yaml'
    write_yaml_atomic(manifest, {**read_yaml(manifest), 'state': 'awaiting_video_review'})
    return project


def _request(project, *, brief=None):
    record = CASE['request']
    return change_request.request_change(
        project, 'edit_script', brief or record['brief'], record['context'],
        now=datetime.fromisoformat(record['at']),
    )


def _entry(project):
    return QueueEntry(slug=project.name, title='FX1', question='Lời đọc?', added='2026-12-13')


def test_edit_script_retires_old_gate_ticket_and_keeps_writer_ticket(tmp_path):
    project = _at_video_gate(tmp_path)
    ticket = CASE['ticket']
    old = incidents.open_ticket(tmp_path, project.name, incidents.Incident(
        '001', ticket['station'], ticket['code'], incidents.Target(), 'old', 'code_defect',
    ), cause=ticket['cause'])
    data = read_yaml(old)
    write_yaml_atomic(old, {**data, 'opened_at': ticket['opened_at']})
    _request(project)
    assert decision.next_action(tmp_path, project.name).step == 'revise_medical'
    assert read_yaml(old)['status'] == 'obsolete'
    assert 'needs_medical_revision' in read_yaml(old)['obsolete_reason']

    writer = incidents.open_ticket(tmp_path, project.name, incidents.Incident(
        '001', 'revise_medical', 'test.writer', incidents.Target(), 'writer', 'code_defect',
    ), cause='Writer still needs a fix.')
    write_yaml_atomic(writer, {**read_yaml(writer), 'opened_at': ticket['opened_at']})
    decision.prepare_action(tmp_path, project.name)
    assert read_yaml(writer)['status'] == 'open'


def test_resume_filters_old_station_before_persisting_obsolescence(tmp_path):
    project = _at_video_gate(tmp_path)
    _request(project)
    old = incidents.open_ticket(tmp_path, project.name, incidents.Incident(
        '001', 'revise_medical', 'test.writer', incidents.Target(), 'old', 'code_defect',
    ), cause='The previous revise_medical step failed.')
    write_yaml_atomic(old, {**read_yaml(old), 'opened_at': CASE['ticket']['opened_at']})
    resume_gate(project, GateKind.MEDICAL, target=WorkflowState.DRAFT_READY, now=datetime.now(UTC))
    assert decision.next_action(tmp_path, project.name).step == 'script_review'
    assert read_yaml(old)['status'] == 'open'
    decision.prepare_action(tmp_path, project.name)
    assert read_yaml(old)['status'] == 'obsolete'


def test_reopen_retires_video_ticket_before_dispatching_writer(tmp_path):
    project = create_v2_project_fixture(tmp_path / 'projects')
    opened_at = CASE['ticket']['opened_at']
    advance_v2_project_to_video_review(project, now=datetime.fromisoformat(opened_at))
    ticket = incidents.open_ticket(tmp_path, project.name, incidents.Incident(
        '001', 'submit_video', 'decision.no_exit', incidents.Target(), 'old', 'code_defect',
    ), cause=CASE['ticket']['cause'])
    write_yaml_atomic(ticket, {**read_yaml(ticket), 'opened_at': opened_at})
    reopen_gate(
        project, GateKind.MEDICAL, reviewer='Bác sĩ kiểm thử', reason='Sửa lời N01',
        changed=['script/script.yaml'], resume_state=WorkflowState.DRAFT_READY,
        now=datetime.fromisoformat(CASE['request']['at']),
    )
    assert decision.prepare_action(tmp_path, project.name).step == 'revise_medical'
    assert read_yaml(ticket)['status'] == 'obsolete'


def test_restructure_scopes_all_script_lines_and_keeps_board_locked(tmp_path):
    project = _at_video_gate(tmp_path)
    revision = project / 'revisions/001'
    script = revision / 'script/script.yaml'
    write_yaml_atomic(script, {'lines': [
        {'id': line, 'text': 'Lời đọc mẫu.'} for line in CASE['script_ids']
    ]})
    _request(project)
    note = change_request.pending_note(project)
    context = rework.context(project, note)
    plan = read_yaml(revision / rework.PLAN)
    assert plan['scope']['script/script.yaml'] == CASE['script_ids']
    assert plan['scope']['storyboard/storyboard.yaml'] == []
    assert 'CL01-H' in context
    assert 'Lời đọc mẫu.' not in context
    prompt = runner._build_step_prompt(
        tmp_path, default_run_deps(tmp_path), _entry(project), project, 'revise_medical',
    )
    assert prompt.count('Sắp xếp lại mạch nội dung và trình tự giải thích') == 1
    assert 'Lời đọc mẫu.' not in prompt
    assert 'evidence/expert-brief.md' in prompt and 'evidence/ledger.yaml' in prompt
    edited = read_yaml(script)
    edited['lines'][2]['text'] = 'Móc clip đã sửa.'
    write_yaml_atomic(script, edited)
    rework.check(project)
    plan_file = revision / rework.PLAN
    before = plan_file.read_bytes()
    runner._change_touches_script(project, 'Chỉ chỉnh S01.')
    assert plan_file.read_bytes() == before

    review_hash = script_review.script_hash(project)
    write_yaml_atomic(revision / script_review.REPORT, {
        'scores': dict.fromkeys(script_review.CRITERIA, 8), 'summary': 'Đã chấm toàn bài.',
    })
    assert script_review.record_review(project, review_hash)['passed']


def test_second_runner_cannot_take_live_project_boundary(tmp_path, monkeypatch):
    slug = 'pyh-006'
    marker = tmp_path / 'topics/logs' / slug / chat.STEP_MARKER
    first, second = (row['pid'] for row in CASE['overlap'])
    monkeypatch.setattr(chat, 'process_token', lambda pid: f'token-{pid}')
    monkeypatch.setattr(chat, 'is_same_process', lambda pid, token: token == f'token-{pid}')
    monkeypatch.setattr(chat.os, 'getpid', lambda: first)
    with chat.step_boundary(tmp_path, slug) as acquired:
        assert acquired is True
        before = marker.read_bytes()
        monkeypatch.setattr(chat.os, 'getpid', lambda: second)
        with chat.step_boundary(tmp_path, slug) as acquired:
            assert acquired is False
        assert marker.read_bytes() == before
        entry = QueueEntry(slug=slug, title='FX1', question='Lời đọc?', added='2026-12-13')
        report = runner.RunReport()
        runner._run_topic(tmp_path, default_run_deps(tmp_path), entry, report, once=True)
        assert not (tmp_path / 'projects' / slug).exists()
        assert marker.read_bytes() == before
    assert not marker.exists()


def test_factory_invocation_failure_does_not_spend_doctor_request_attempt(tmp_path):
    project = _at_video_gate(tmp_path)
    line = read_yaml(project / 'revisions/001/script/script.yaml')['lines'][0]['id']
    _request(project, brief=f'Sửa câu nối {line}.')
    seen = []

    def broken_invoke(_agents, _prompt, *, step, **_):
        seen.append(step)
        raise OSError('Factory failed to start the agent process.')

    deps = replace(default_run_deps(tmp_path), invoke=broken_invoke, code_snapshot=None,
                   changed_code_paths=lambda _: [])
    report = runner.RunReport()
    runner._run_topic(tmp_path, deps, _entry(project), report, once=True)
    assert seen == ['revise_medical']
    assert report.blocked == [project.name]
    [(_, request)] = change_request.pending(project)
    assert request.get('attempts', 0) == 0


def test_completion_does_not_apply_a_newer_edit_request(tmp_path):
    project = _at_video_gate(tmp_path)
    _request(project)
    [(path, record)] = change_request.pending(project)
    newer = path.with_name('20261213T190400-requested.yaml')
    write_yaml_atomic(newer, {**record, 'brief': 'Yêu cầu mới.'})
    chat.completed(tmp_path, project.name, project, request_path=path)
    assert read_yaml(path)['outcome'] == 'submitted'
    assert change_request.pending(project) == [(newer, read_yaml(newer))]


def test_old_parallel_dependency_does_not_gate_script_review(tmp_path):
    project = create_v2_project_fixture(tmp_path / 'projects')
    revision = project / 'revisions/001'
    script = revision / 'script/script.yaml'
    submitted = read_yaml(script)
    submitted['lines'][0]['text'] += ' Đã sắp lại lời.'
    write_yaml_atomic(script, submitted)
    write_yaml_atomic(revision / 'workflow/standards.yaml', {'quality_standard': {'profile': 'r5_v1'}})
    write_yaml_atomic(revision / 'storyboard/storyboard.yaml', {'scenes': [CASE['stale_scene']]})
    failure = incidents.Incident('001', 'voice_prep', 'missing_inputs',
                                 incidents.Target(file='assets/r5/catalog.yaml'), 'old', 'deterministic_data')
    incidents.write_blocked(tmp_path / 'topics/logs' / project.name / 'blocked.txt',
                            'waiting_dependency: assets/r5/catalog.yaml', failure)
    seen = []

    def invoke(_agents, _prompt, *, step, log_dir, **_):
        seen.append(step)
        if step == 'script_review':
            write_yaml_atomic(revision / 'reviews/script-review.yaml', {
                'scores': dict.fromkeys(script_review.CRITERIA, 8), 'summary': 'Đạt.',
                'issues': [], 'checked': [], 'decisions': [],
            })
        return AgentResult('fake', True, False, log_dir / 'agent.log')

    deps = replace(default_run_deps(tmp_path), invoke=invoke, code_snapshot=None,
                   changed_code_paths=lambda _: [],
                   storyboard_ready=lambda _: False, voice_prep_ready=lambda _: False)
    report = runner.RunReport()
    runner._run_topic(tmp_path, deps, _entry(project), report, once=True)
    assert seen == ['script_review']
    assert not report.blocked
    script_review.require_passed_review(project, recover=False)
