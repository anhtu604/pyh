from dataclasses import replace

import pytest

from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.storage.project_layout import resolve_project_layout
from healthvideo.workflows import (
    dashboard,
    dashboard_operations,
    decision,
    holds,
    incidents,
    repair_service,
    review_budget,
)
from tests.helpers import create_v2_project_fixture


@pytest.fixture
def pb_n01(tmp_path):
    # PB-N01 2026-12-14
    project = create_v2_project_fixture(tmp_path / 'projects')
    slug = project.name
    layout = resolve_project_layout(project)
    original = incidents.Incident(
        '001', 'research', 'agent.blocked_with_reason', incidents.Target(file='evidence/ledger.yaml'),
        'old-research', 'content_quality', 'Chưa tạo được sổ cái bằng chứng',
    )
    failure = incidents.Incident(
        '001', 'script_review', 'review_budget.exhausted.script',
        incidents.Target(file=review_budget.LEDGER, field='script'), '', 'content_quality',
        'Review budget exhausted: script; 6/6; stop_and_present_to_doctor; issues=[SR1-12].',
        (review_budget.LEDGER,), {'usage': [6, 6], 'issues': ['SR1-12']},
    )
    for number in range(3):
        review_budget.grant_extra_round(
            layout.artifact_root, 'script', source='doctor', issue_key='SR1-12', grant_id=f'prior:{number}',
        )
    budget = layout.artifact_root / review_budget.LEDGER
    ledger = read_yaml(budget)
    ledger['stages']['script'] = [
        {'event_id': f'legacy:{number}', 'evidence': {'passed': False}}
        for number in range(6)
    ]
    write_yaml_atomic(budget, ledger)
    assert review_budget.review_budget_status(layout.artifact_root, 'script')['exhausted']
    record = {
        'revision': '001', 'phase': 'diagnosing', 'attempts': 0, 'incident_key': original.key(),
        'incident': {'state': 'research_in_progress', 'reason': original.message},
        'diagnosis': {'action': 'hold', 'cause': 'SR1-12 còn mở tại N21 sau 6/6 lượt.', 'doctor_options': [
            {'label': label, 'action': 'delegate', 'direction': label, 'delegate_role': 'storyboard_director'}
            for label in ('Dùng hình được hỗ trợ', 'Thiết kế phương án hình khác')
        ]},
    }
    path = holds.path_for(tmp_path, slug)
    incidents.record_evidence(tmp_path, slug, original)
    incidents.write_blocked(path.with_name('blocked.txt'), failure.message, failure)
    holds.write_repair(path, record)
    holds.set_section(path, 'dispatch', {
        'incident_key': 'old-dispatch', 'station': 'script_review', 'owner': 'fixer', 'kind': 'run', 'exit': {},
    })
    (project / 'blocked-reason.md').write_text(f'# {original.message}\n', encoding='utf-8')
    return layout, failure, record


def _legacy_ticket(root, layout, failure, record):
    slug = layout.project_dir.name
    ticket_fault = replace(failure, code=f'auto_resolution.{failure.code}', input_hash='diagnosed-input')
    incidents.record_evidence(root, slug, ticket_fault)
    ticket = incidents.open_ticket(root, slug, ticket_fault, cause=failure.message)
    holds.write_repair(holds.path_for(root, slug), {
        **record, 'phase': 'awaiting_dev', 'dev_ticket': ticket.relative_to(root).as_posix(),
    })
    return ticket.stem


def test_supervisor_routes_exhausted_budget_to_doctor(tmp_path, pb_n01):
    layout, failure, record = pb_n01
    slug = layout.project_dir.name
    result = repair_service._escalate_to_supervisor(
        tmp_path, slug, layout, reason=failure.message, detail=failure.message, record=record,
    )
    saved = holds.read_repair(holds.path_for(tmp_path, slug))
    assert result['doctor_decision'] is True
    assert saved['phase'] == 'needs_attention'
    assert saved['doctor_decision_ticket'].endswith(f"/{result['ticket_id']}.yaml")
    assert 'dev_ticket' not in saved
    assert saved['incident_key'] == failure.key()
    assert saved['incident']['state'] == 'draft_ready'
    assert all(term in saved['attention_reason'] for term in ('script', '6/6', 'SR1-12'))


@pytest.mark.parametrize('paused', [False, True])
def test_reconcile_pb_n01_and_dashboard(tmp_path, pb_n01, paused):
    layout, failure, record = pb_n01
    slug = layout.project_dir.name
    ticket_id = _legacy_ticket(tmp_path, layout, failure, record)
    path = holds.path_for(tmp_path, slug)
    item, = dashboard.snapshot(tmp_path, agents=list)['projects']
    assert item['awaiting_dev'] is None
    assert '6/6' in item['blocked'] and 'Chưa tạo' not in item['blocked']
    if paused:
        write_yaml_atomic(path.with_name('paused.yaml'), {'reason': 'Fixture pause'})
    action = decision.prepare_action(tmp_path, slug)
    assert action.kind == ('paused' if paused else 'ask_doctor')
    saved = holds.read_repair(path)
    assert saved['phase'] == 'needs_attention'
    assert saved['doctor_decision_ticket'].endswith(f'/{ticket_id}.yaml')
    assert saved['incident_key'] == failure.key()
    before = path.read_bytes(), path.stat().st_mtime_ns
    decision.prepare_action(tmp_path, slug)
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before
    if not paused:
        item, = dashboard.snapshot(tmp_path, agents=list)['projects']
        assert item['handler']['kind'] == 'doctor'
        assert '6/6' in item['handler']['reason'] and 'Chưa tạo' not in item['handler']['reason']
        assert sum(option.get('delegate_role') == 'storyboard_director'
                   for option in item['handler']['doctor_options']) == 2


def test_doctor_retry_grants_once_and_closes_ticket(tmp_path, pb_n01, monkeypatch):
    layout, failure, record = pb_n01
    slug = layout.project_dir.name
    ticket_id = _legacy_ticket(tmp_path, layout, failure, record)
    monkeypatch.setattr(dashboard_operations.factory, 'wake_background', lambda *_: None)
    with pytest.raises(ValueError, match='chờ bác sĩ'):
        dashboard_operations.retry_project(tmp_path, slug, expected_revision='001')
    assert incidents.read_ticket(tmp_path, ticket_id)['status'] == 'open'
    for _ in range(2):
        dashboard_operations.retry_project(tmp_path, slug, expected_revision='001', allow_repair_release=True)
    grants = read_yaml(layout.artifact_root / review_budget.LEDGER)['grants']['script']
    assert len(grants) == 4
    ticket = incidents.read_ticket(tmp_path, ticket_id)
    assert ticket['status'] != 'open' and 'cấp thêm lượt' in ticket['obsolete_reason']
    saved = holds.read_repair(holds.path_for(tmp_path, slug))
    assert saved.get('phase') not in {'needs_attention', 'awaiting_dev'} and 'dev_ticket' not in saved


@pytest.mark.parametrize('force', [False, True])
def test_technical_ticket_still_blocks_retry(tmp_path, pb_n01, force):
    layout, _, _ = pb_n01
    slug = layout.project_dir.name
    failure = incidents.Incident('001', 'script_review', 'fixture.defect', incidents.Target(), '', 'code_defect')
    incidents.open_ticket(tmp_path, slug, failure, cause='Fixture code defect')
    with pytest.raises(ValueError, match='chờ dev lead'):
        dashboard_operations.retry_project(tmp_path, slug, expected_revision='001', allow_repair_release=force)


@pytest.mark.parametrize('code', ['needs_new_visual.low_quality', 'presentation_budget.exhausted'])
def test_visual_and_presentation_stops_wait_for_doctor(tmp_path, pb_n01, code):
    layout, _, record = pb_n01
    slug = layout.project_dir.name
    failure = incidents.Incident('001', 'storyboard_design', code,
                                 incidents.Target(file='storyboard/storyboard.yaml'),
                                 'fixture-visual', 'content_quality', 'Cảnh N21 cần hình khác.')
    path = holds.path_for(tmp_path, slug)
    incidents.write_blocked(path.with_name('blocked.txt'), failure.message, failure)
    outcome = repair_service._hold_for_dev(tmp_path, slug, failure, record, cause=failure.message)
    assert outcome['doctor_decision'] and outcome['phase'] == 'needs_attention'
    saved = holds.read_repair(path)
    assert saved['incident_key'] == failure.key() and failure.message in saved['attention_reason']
    assert dashboard._awaiting_dev(tmp_path, slug, '001') is None
    assert decision.next_action(tmp_path, slug).ticket_id == outcome['ticket_id']


@pytest.mark.parametrize('change', ['revision', 'incident', 'input'])
def test_reconcile_ignores_other_stops(tmp_path, pb_n01, change):
    layout, failure, record = pb_n01
    slug = layout.project_dir.name
    if change == 'revision':
        failure = replace(failure, revision='002')
    elif change == 'incident':
        failure = replace(failure, target=incidents.Target(file=review_budget.LEDGER, field='product'))
    else:
        block = replace(failure, input_hash='newer-input')
        incidents.write_blocked(holds.path_for(tmp_path, slug).with_name('blocked.txt'), block.message, block)
    _legacy_ticket(tmp_path, layout, failure, record)
    path = holds.path_for(tmp_path, slug)
    before = path.read_bytes()
    repair_service.reconcile_doctor_decision_ticket(tmp_path, slug, layout)
    assert path.read_bytes() == before
