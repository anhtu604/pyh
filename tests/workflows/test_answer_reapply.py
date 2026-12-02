from dataclasses import replace

import pytest

from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.workflows import (
    dashboard,
    doctor_questions,
    incidents,
    repair_service,
    review_budget,
)
from tests.workflows.test_runner import _setup_station12_revise_project

DETAIL = 'Review budget exhausted: visual; 4/4; stop_and_present_to_doctor.'
DIRECTION = 'Chỉnh bố cục cảnh S02 theo chỉ đạo của bác sĩ.'


def _visual_budget(layout, used=4, issue='VIS-OLD'):
    grants = [{'grant_id': 'doctor:previous', 'extra_rounds': 1, 'source': 'doctor', 'at_used': 3}]
    if used == 5:
        grants.append({'grant_id': 'doctor:later', 'extra_rounds': 1, 'source': 'doctor', 'at_used': 4})
    write_yaml_atomic(layout.artifact_root / review_budget.LEDGER, {
        'version': 1,
        'stages': {'visual': [
            {'event_id': f'visual-{i}', 'recorded_result': {'passed': False},
             'evidence': {'issues': [{'issue_id': issue, 'scene': 'S02'}]}}
            for i in range(used)
        ]},
        'grants': {'visual': grants},
    })


@pytest.fixture
def visual_stop(tmp_path, monkeypatch):
    project, _, _ = _setup_station12_revise_project(tmp_path)
    manifest = read_yaml(project / 'project.yaml')
    write_yaml_atomic(project / 'project.yaml', {**manifest, 'state': WorkflowState.PRODUCTION_IN_PROGRESS.value})
    layout = repair_service.resolve_project_layout(project)
    assert layout.manifest.state == WorkflowState.PRODUCTION_IN_PROGRESS
    logs = tmp_path / 'topics/logs' / project.name
    logs.mkdir(parents=True)
    _visual_budget(layout)
    (logs / 'blocked.txt').write_text(DETAIL, encoding='utf-8')
    monkeypatch.setattr(repair_service.factory, 'wake_background', lambda *_: None)
    return project.name, layout, logs


def _ask(root, visual_stop, *, action='delegate', legacy=False):
    slug, layout, _ = visual_stop
    failure = repair_service._blocked_incident(root, slug, layout, DETAIL)
    evidence = repair_service._editorial_evidence(layout, failure, DETAIL)
    if not legacy:
        failure = replace(failure, input_hash=repair_service.canonical_json_hash(evidence))
    option = {'id': 'opt-1', 'label': 'Thực hiện chỉ đạo', 'action': action, 'direction': DIRECTION}
    if action == 'delegate':
        option['delegate_role'] = 'storyboard_director'
    row = doctor_questions.ask(
        root, slug, station='repair', kind='escalation', question='Hết lượt chấm hình',
        context=repair_service._editorial_context(evidence, DETAIL),
        options=[option, {'id': 'pause_project', 'label': 'Tạm dừng dự án'}],
        signature=repair_service.playbook.incident_signature('repair', DETAIL),
        incident=replace(failure, klass='doctor_decision'),
    )
    return row['id'], failure


def _answer(root, visual_stop, *, action='delegate', legacy=False):
    question_id, failure = _ask(root, visual_stop, action=action, legacy=legacy)
    doctor_questions.answer(root, visual_stop[0], question_id, 'opt-1')
    return question_id, failure


def _defer(root, visual_stop, *, action='delegate', legacy=False, ticket_status='obsolete'):
    slug, layout, logs = visual_stop
    question_id, failure = _ask(root, visual_stop, action=action, legacy=legacy)
    technical_failure = replace(failure, code='fixture-code-defect', klass='code_defect')
    ticket = incidents.open_ticket(root, slug, technical_failure, cause='Lỗi kỹ thuật cũ')
    dashboard.answer_doctor_question(root, slug, {
        'question_id': question_id, 'option_id': 'opt-1', 'expected_revision': layout.manifest.active_revision,
    })
    assert f'deferred:{question_id}' in _outcomes(root, slug, failure)
    if ticket_status == 'fixed':
        write_yaml_atomic(logs / repair_service.REPORT, {
            'revision': layout.manifest.active_revision, 'phase': 'awaiting_dev', 'dev_ticket': ticket.name,
            'incident_key': repair_service._blocked_incident(root, slug, layout, DETAIL).key(),
        })
        incidents.close_ticket(root, ticket.stem, commit='abc1234')
    else:
        incidents.mark_ticket_obsolete(root, ticket.stem)
    return question_id, failure


def _outcomes(root, slug, failure):
    return [row['outcome'] for row in incidents.attempts_for(root, slug, failure.key())]


def _unexpected_agent(*args, **kwargs):
    pytest.fail('Repair called an agent while an applicable answer was already available')


@pytest.mark.parametrize(('ticket_status', 'second_repair'), [('obsolete', 'idle'), ('fixed', 'waiting_retry')])
def test_visual_delegate_reapplies_after_ticket_stops_blocking(tmp_path, visual_stop, ticket_status, second_repair):
    slug, layout, logs = visual_stop
    question_id, failure = _defer(tmp_path, visual_stop, ticket_status=ticket_status)
    medical_approval = layout.artifact_root / 'reviews/medical-approval.yaml'
    original_approval = medical_approval.read_bytes()
    assert not (logs / 'leader-guidance.yaml').exists()
    assert repair_service.repair_once(tmp_path, slug, invoke=_unexpected_agent) == 'retry_requested'
    guidance = read_yaml(logs / 'leader-guidance.yaml')
    assert guidance['question_id'] == question_id
    assert guidance['role'] == 'storyboard_director'
    assert guidance['step'] == 'revise_product'
    assert DIRECTION in guidance['brief']
    assert not (logs / 'blocked.txt').exists()
    assert review_budget.review_budget_status(layout.artifact_root, 'visual')['limit'] == 4
    assert medical_approval.read_bytes() == original_approval
    assert not (layout.artifact_root / 'reviews/video-approval.yaml').exists()
    assert repair_service.repair_once(tmp_path, slug, invoke=_unexpected_agent) == second_repair
    assert _outcomes(tmp_path, slug, failure).count(f'guidance:{question_id}') == 1


def test_visual_retry_grants_one_round_after_ticket_becomes_obsolete(tmp_path, visual_stop):
    slug, layout, logs = visual_stop
    question_id, failure = _defer(tmp_path, visual_stop, action='retry_cycle')
    assert review_budget.review_budget_status(layout.artifact_root, 'visual')['limit'] == 4
    assert repair_service.repair_once(tmp_path, slug, invoke=_unexpected_agent) == 'retry_requested'
    guidance = read_yaml(logs / 'leader-guidance.yaml')
    assert (guidance['question_id'], guidance['step'], guidance['brief']) == (question_id, 'visual_review', DIRECTION)
    assert repair_service.repair_once(tmp_path, slug, invoke=_unexpected_agent) == 'idle'
    status = review_budget.review_budget_status(layout.artifact_root, 'visual')
    assert (status['used'], status['limit']) == (4, 5)
    assert [g['grant_id'] for g in status['grants']].count(f'doctor:{question_id}') == 1
    assert f'doctor:{question_id}' not in _outcomes(tmp_path, slug, failure)


def test_applied_guidance_is_not_recreated_even_after_file_is_removed(tmp_path, visual_stop, monkeypatch):
    slug, _, logs = visual_stop
    question_id, failure = _answer(tmp_path, visual_stop)
    incidents.record_attempt(tmp_path, slug, failure, f'guidance:{question_id}')
    monkeypatch.setattr(repair_service, '_diagnose_editorial_stop', lambda *args, **kwargs: None)
    assert repair_service.repair_once(tmp_path, slug) == 'needs_attention'
    assert not (logs / 'leader-guidance.yaml').exists()
    assert doctor_questions.open_question(tmp_path, slug) is None
    assert _outcomes(tmp_path, slug, failure).count(f'guidance:{question_id}') == 1


def test_visual_answer_is_stale_when_budget_and_open_issue_change(tmp_path, visual_stop, monkeypatch):
    slug, layout, logs = visual_stop
    question_id, _ = _defer(tmp_path, visual_stop, legacy=True)
    _visual_budget(layout, used=5, issue='VIS-NEW')
    (logs / 'blocked.txt').write_text(DETAIL.replace('4/4', '5/5'), encoding='utf-8')
    monkeypatch.setattr(repair_service, '_diagnose_editorial_stop', lambda *args, **kwargs: None)
    assert repair_service.repair_once(tmp_path, slug) == 'needs_attention'
    fresh = doctor_questions.open_question(tmp_path, slug)
    assert fresh is not None and fresh['id'] != question_id
    assert '5/5' in fresh['context'][0]['summary']
    assert any(row['code'] == 'VIS-NEW' for row in fresh['context'])
    assert not (logs / 'leader-guidance.yaml').exists()
    assert review_budget.review_budget_status(layout.artifact_root, 'visual')['limit'] == 5


@pytest.mark.parametrize('consumed', [False, True])
def test_legacy_visual_answer_recovers_without_deferred_marker(tmp_path, visual_stop, consumed):
    slug, layout, logs = visual_stop
    question_id, failure = _answer(tmp_path, visual_stop, legacy=True)
    ticket = incidents.open_ticket(tmp_path, slug, replace(failure, klass='code_defect'), cause='Lỗi kỹ thuật cũ')
    incidents.mark_ticket_obsolete(tmp_path, ticket.stem)
    if consumed:
        assert repair_service._doctor_release(tmp_path, slug, layout, question_id, DETAIL)
    assert f'deferred:{question_id}' not in _outcomes(tmp_path, slug, failure)
    assert repair_service.repair_once(tmp_path, slug, invoke=_unexpected_agent) == 'retry_requested'
    assert read_yaml(logs / 'leader-guidance.yaml')['question_id'] == question_id
    assert repair_service.repair_once(tmp_path, slug, invoke=_unexpected_agent) == 'idle'
    assert _outcomes(tmp_path, slug, failure).count(f'guidance:{question_id}') == 1
