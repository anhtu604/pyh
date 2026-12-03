from dataclasses import replace

import pytest

from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.workflows import (
    chat,
    dashboard,
    doctor_questions,
    incidents,
    repair_service,
    review_budget,
)
from tests.helpers import write_block_fixture, write_hold_yaml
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
    write_block_fixture(logs / 'blocked.txt', DETAIL, encoding='utf-8')
    monkeypatch.setattr(repair_service.factory, 'wake_background', lambda *_: None)
    monkeypatch.setattr(chat, 'start', lambda *_: None)
    return project.name, layout, logs


def _ask(root, visual_stop, *, action='delegate', legacy=False, detail=DETAIL):
    slug, layout, _ = visual_stop
    failure = repair_service._blocked_incident(root, slug, layout, detail)
    evidence = repair_service._editorial_evidence(layout, failure, detail)
    if not legacy:
        failure = replace(failure, input_hash=repair_service.canonical_json_hash(evidence))
    option_id = 'fixer_replace_existing_asset' if action == 'fixer_replace_existing_asset' else 'opt-1'
    option = {'id': option_id, 'label': 'Thực hiện chỉ đạo', 'action': action, 'direction': DIRECTION}
    if action == 'delegate':
        option['delegate_role'] = 'storyboard_director'
    row = doctor_questions.ask(
        root, slug, station='repair', kind='escalation', question='Hết lượt chấm hình',
        context=repair_service._editorial_context(evidence, detail),
        options=[option, {'id': 'pause_project', 'label': 'Tạm dừng dự án'}],
        allow_free_text=True,
        signature=repair_service.playbook.incident_signature('repair', detail),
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
        write_hold_yaml(logs / repair_service.REPORT, {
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
    assert review_budget.review_budget_status(layout.artifact_root, 'visual')['limit'] == 5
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


def test_applied_guidance_recovers_missing_grant_without_reapplying(tmp_path, visual_stop, monkeypatch):
    slug, layout, logs = visual_stop
    question_id, failure = _answer(tmp_path, visual_stop)
    incidents.record_attempt(tmp_path, slug, failure, f'guidance:{question_id}')
    # A completed repair can change the input hash while the budget evidence is unchanged.
    storyboard = layout.artifact_root / 'storyboard/storyboard.yaml'
    storyboard.write_bytes(storyboard.read_bytes() + b'\n# repaired\n')
    write_block_fixture(logs / 'blocked.txt', f'bước visual_review: Sự cố đã được xử lý ({DETAIL})', encoding='utf-8')
    monkeypatch.setattr(repair_service, 'apply_reopen_or_delegate', _unexpected_agent)
    assert repair_service.repair_once(tmp_path, slug, invoke=_unexpected_agent) == 'retry_requested'
    assert not (logs / 'blocked.txt').exists()
    assert repair_service.repair_once(tmp_path, slug, invoke=_unexpected_agent) == 'idle'
    assert not (logs / 'leader-guidance.yaml').exists()
    assert doctor_questions.open_question(tmp_path, slug) is None
    assert _outcomes(tmp_path, slug, failure).count(f'guidance:{question_id}') == 1
    status = review_budget.review_budget_status(layout.artifact_root, 'visual')
    assert [g['grant_id'] for g in status['grants']].count(f'doctor:{question_id}') == 1


@pytest.mark.parametrize('used', [4, 5])
def test_applied_guidance_with_changed_issues_checks_budget(tmp_path, visual_stop, monkeypatch, used):
    slug, layout, logs = visual_stop
    review_budget.record_evidence(layout.artifact_root, 'visual', 'visual-3', {
        'issues': [{'issue_id': 'A', 'scene': 'S01'}, {'issue_id': 'B', 'scene': 'S02'}],
    })
    question_id, failure = _answer(tmp_path, visual_stop)
    incidents.record_attempt(tmp_path, slug, failure, f'guidance:{question_id}')
    _visual_budget(layout, used=used, issue='C')
    write_block_fixture(logs / 'blocked.txt', DETAIL.replace('4/4', f'{used}/{used}'), encoding='utf-8')
    monkeypatch.setattr(repair_service, 'apply_reopen_or_delegate', _unexpected_agent)
    monkeypatch.setattr(repair_service, '_diagnose_editorial_stop', lambda *args, **kwargs: None)

    if used == 4:
        assert repair_service.repair_once(tmp_path, slug, invoke=_unexpected_agent) == 'retry_requested'
        assert not (logs / 'blocked.txt').exists()
        assert repair_service.repair_once(tmp_path, slug, invoke=_unexpected_agent) == 'idle'
        assert doctor_questions.open_question(tmp_path, slug) is None
    else:
        assert repair_service.repair_once(tmp_path, slug, invoke=_unexpected_agent) == 'needs_attention'
        fresh = doctor_questions.open_question(tmp_path, slug)
        assert fresh is not None and fresh['id'] != question_id
        assert (logs / 'blocked.txt').exists()

    assert not (logs / 'leader-guidance.yaml').exists()
    status = review_budget.review_budget_status(layout.artifact_root, 'visual')
    assert (status['used'], status['limit']) == (used, 5)
    assert [g['grant_id'] for g in status['grants']].count(f'doctor:{question_id}') == (1 if used == 4 else 0)


def test_visual_answer_is_stale_when_budget_and_open_issue_change(tmp_path, visual_stop, monkeypatch):
    slug, layout, logs = visual_stop
    question_id, _ = _defer(tmp_path, visual_stop, legacy=True)
    _visual_budget(layout, used=5, issue='VIS-NEW')
    write_block_fixture(logs / 'blocked.txt', DETAIL.replace('4/4', '5/5'), encoding='utf-8')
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


@pytest.mark.parametrize(('action', 'role'), [
    ('delegate', 'storyboard_director'), ('fixer_replace_existing_asset', 'storyboard_director'),
    ('free_text', 'editor'),
])
def test_visual_fix_grants_one_round(tmp_path, visual_stop, action, role):
    slug, layout, logs = visual_stop
    question_id, _ = _ask(tmp_path, visual_stop, action=action)
    option_id = 'opt-1' if action == 'delegate' else action
    answer = {'text': DIRECTION} if action == 'free_text' else {'option_id': option_id}
    dashboard.answer_doctor_question(tmp_path, slug, {
        'question_id': question_id, 'expected_revision': layout.manifest.active_revision, **answer,
    })
    guidance = read_yaml(logs / 'leader-guidance.yaml')
    assert (guidance['question_id'], guidance['role'], guidance['step']) == (
        question_id, role, 'revise_product',
    )
    repair_service.apply_reopen_or_delegate(
        tmp_path, slug, layout, question_id=question_id, delegate_role=role, direction=DIRECTION,
    )
    assert read_yaml(logs / 'leader-guidance.yaml') == guidance
    assert repair_service.repair_once(tmp_path, slug, invoke=_unexpected_agent) == 'idle'
    status = review_budget.review_budget_status(layout.artifact_root, 'visual')
    assert (status['used'], status['limit'], status['exhausted']) == (4, 5, False)
    assert [g['grant_id'] for g in status['grants']].count(f'doctor:{question_id}') == 1


def test_visual_failed_granted_round_asks_again(tmp_path, visual_stop, monkeypatch):
    slug, layout, logs = visual_stop
    question_id, _ = _answer(tmp_path, visual_stop)
    assert repair_service.repair_once(tmp_path, slug, invoke=_unexpected_agent) == 'retry_requested'
    (logs / 'leader-guidance.yaml').unlink()
    report = layout.artifact_root / 'reviews/visual-review.yaml'
    review_result = {'passed': False, 'issues': [{'issue_id': 'VIS-OLD', 'scene': 'S02'}]}
    write_yaml_atomic(report, review_result)
    write_yaml_atomic(layout.artifact_root / 'reviews/visual/candidates.yaml', {'assets': []})
    review_budget.consume_review_budget(layout.artifact_root, 'visual', 'visual-recheck')
    review_budget.finish_attempt(
        layout.artifact_root, 'visual', 'visual-recheck', outcome='reported', detail='fixture', report=report,
    )
    review_budget.record_evidence(
        layout.artifact_root, 'visual', 'visual-recheck', review_result, result=True,
    )
    detail = DETAIL.replace('4/4', '5/5')
    write_block_fixture(logs / 'blocked.txt', detail, encoding='utf-8')
    repair_service.playbook.append_rule(
        tmp_path, source='doctor', station='repair', signature=repair_service.playbook.incident_signature('repair', detail),
        action='delegate', direction=DIRECTION, delegate_role='storyboard_director', question_id=question_id, slug=slug,
    )
    monkeypatch.setattr(repair_service, '_diagnose_editorial_stop', lambda *args, **kwargs: None)
    assert repair_service.repair_once(tmp_path, slug, invoke=_unexpected_agent) == 'needs_attention'
    fresh = doctor_questions.open_question(tmp_path, slug)
    assert fresh is not None and fresh['id'] != question_id
    assert '5/5' in fresh['context'][0]['summary']
    status = review_budget.review_budget_status(layout.artifact_root, 'visual')
    assert (status['used'], status['limit'], status['exhausted']) == (5, 5, True)
    assert [g['grant_id'] for g in status['grants']].count(f'doctor:{question_id}') == 1


@pytest.mark.parametrize('selection', [None, 'pause_project', 'opt-1'])
def test_only_answered_budget_fix_gets_grant(tmp_path, visual_stop, monkeypatch, selection):
    slug, layout, logs = visual_stop
    detail = 'Storyboard cần hướng dẫn: chỉnh bố cục cảnh S02.' if selection == 'opt-1' else DETAIL
    write_block_fixture(logs / 'blocked.txt', detail, encoding='utf-8')
    question_id, _ = _ask(tmp_path, visual_stop, detail=detail)
    if selection is not None:
        dashboard.answer_doctor_question(tmp_path, slug, {
            'question_id': question_id, 'option_id': selection, 'expected_revision': layout.manifest.active_revision,
        })
    else:
        monkeypatch.setattr(repair_service, '_diagnose_editorial_stop', lambda *args, **kwargs: None)
        assert repair_service.repair_once(tmp_path, slug, invoke=_unexpected_agent) == 'needs_attention'
    assert review_budget.review_budget_status(layout.artifact_root, 'visual')['limit'] == 4
