import ast
import json
from pathlib import Path

import pytest

from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.workflows import (
    auto_resolution,
    conference_run,
    decision,
    doctor_questions,
    incidents,
    product_review,
    review_budget,
    rework,
)
from tests.helpers import create_v2_project_fixture

ALLOWED = {'pronunciation', 'tts_qa', 'medical_content', 'feedback_clarification'}


def _project(root, state):
    project = create_v2_project_fixture(root / 'projects', state=WorkflowState.DRAFT_READY)
    manifest = project / 'project.yaml'
    write_yaml_atomic(manifest, {**read_yaml(manifest), 'state': state.value})
    return project


def test_doctor_question_call_sites_use_the_whitelist(tmp_path):
    assert doctor_questions.ALLOWED_KINDS == ALLOWED
    source = Path(__file__).resolve().parents[2] / 'src'
    calls = []
    for path in source.rglob('*.py'):
        tree = ast.parse(path.read_text(encoding='utf-8-sig'))
        aliases = {'doctor_questions'}
        direct = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                aliases.update(item.asname or item.name for item in node.names
                               if item.name.endswith('.doctor_questions'))
            elif isinstance(node, ast.ImportFrom):
                aliases.update(item.asname or item.name for item in node.names if item.name == 'doctor_questions')
                if (node.module or '').endswith('doctor_questions'):
                    direct.update(item.asname or item.name for item in node.names if item.name == 'ask')
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if (isinstance(func, ast.Name) and func.id in direct
                    or isinstance(func, ast.Attribute) and func.attr == 'ask'
                    and ast.unparse(func.value) in aliases):
                calls.append((path, node.lineno))
                kind = next((kw.value for kw in node.keywords if kw.arg == 'kind'), None)
                assert isinstance(kind, ast.Constant) and kind.value in ALLOWED, calls[-1]
    assert calls
    with pytest.raises(ValueError, match='escalation'):
        doctor_questions.ask(tmp_path, 'pyh-004', station='12', kind='escalation', question='Process', options=[])


def test_pyh004_product_budget_grants_two_rounds_then_opens_dev_ticket(tmp_path):
    project = _project(tmp_path, WorkflowState.PRODUCTION_IN_PROGRESS)
    revision = project / 'revisions/001'
    issue = {'issue_id': 'PR1-06', 'at': 'S01', 'criterion': 'hinh_khop_loi',
             'problem': 'Cần xác nhận cảnh và đích sửa', 'fix': 'Chỉnh bố cục.',
             'fixable': True, 'blocking_safety': True}
    rounds = [{'round': i, 'passed': False, 'issues': [issue]} for i in range(1, 7)]
    path = revision / product_review.LOG
    write_yaml_atomic(path, {'rounds': rounds})
    for index in range(3):
        review_budget.grant_extra_round(revision, 'product', source='fixture',
                                        issue_key='old', grant_id=f'previous-{index}')
    assert review_budget.review_budget_status(revision, 'product')['used'] == 6
    assert review_budget.review_budget_status(revision, 'product')['limit'] == 6
    for used in (6, 7, 8):
        failure = auto_resolution.review_failure(project, 'product', [issue])
        first = auto_resolution.auto_resolve(tmp_path, project.name, failure, stage='product', issues=[issue])
        assert auto_resolution.auto_resolve(tmp_path, project.name, failure,
                                            stage='product', issues=[issue]) == first
        assert doctor_questions.open_question(tmp_path, project.name) is None
        assert read_yaml(path)['rounds'][-1]['issues'] == [issue]
        if used == 8:
            assert first.ticket_id
            ticket = incidents.read_ticket(tmp_path, first.ticket_id)
            assert 'PR1-06' in ticket['cause'] and product_review.LOG in ticket['evidence']
            break
        assert first.role == 'storyboard_director'
        status = review_budget.review_budget_status(revision, 'product')
        assert status['limit'] == used + 1
        assert status['grants'][-1]['source'] == 'auto'
        row = {'round': used + 1, 'passed': False, 'issues': [issue]}
        rounds.append(row)
        ledger = read_yaml(revision / review_budget.LEDGER)
        ledger['stages']['product'].append({'event_id': f'fixture-{used + 1}', 'recorded_result': row})
        write_yaml_atomic(revision / review_budget.LEDGER, ledger)
        write_yaml_atomic(path, {'rounds': rounds})
    assert len(incidents.open_tickets(tmp_path)) == 1
    messages = [json.loads(line)['text'] for line in (project / 'chat.jsonl').read_text(encoding='utf-8').splitlines()]
    assert sum('Đã giao storyboard_director' in message for message in messages) == 2
    assert sum('Đã cấp thêm' in message for message in messages) == 2
    assert sum('Đã mở phiếu dev' in message for message in messages) == 1


@pytest.mark.parametrize('state', [WorkflowState.PRODUCTION_IN_PROGRESS, WorkflowState.MEDICALLY_APPROVED])
def test_worker_migrates_open_legacy_question_in_both_states(tmp_path, state):
    project = _project(tmp_path, state)
    slug = project.name
    payload = {'id': 'dq-legacy', 'kind': 'case_conference', 'station': '12', 'status': 'open',
               'revision': '001', 'question': 'Cần xác nhận cảnh', 'fingerprint': 'unknown-conference',
               'options': [{'id': 'drop', 'label': 'Bỏ issue'}, {'id': 'pause', 'label': 'Tạm dừng'}]}
    write_yaml_atomic(doctor_questions.question_path(tmp_path, slug), payload)
    action = decision.prepare_action(tmp_path, slug)
    assert action.kind == 'await_dev'
    assert doctor_questions.open_question(tmp_path, slug) is None
    history = doctor_questions.history(tmp_path, slug)
    assert [(row['id'], row['status']) for row in history] == [('dq-legacy', 'superseded')]
    assert history[0]['superseded_reason']
    assert decision.prepare_action(tmp_path, slug).ticket_id == action.ticket_id


def test_locked_medical_change_offers_two_actions(tmp_path):
    project = _project(tmp_path, WorkflowState.MEDICALLY_APPROVED)
    approval = project / 'revisions/001/reviews/medical-approval.yaml'
    # The fixture's approval is evidence of the lock. This operation never rewrites it.
    if not approval.exists():
        write_yaml_atomic(approval, {'fixture': True})
    before = approval.read_bytes()
    failure = incidents.Incident('001', 'storyboard_design', 'agent.validation.storyboard',
                                 incidents.Target(file='script/script.yaml', scene='S01'), 'input',
                                 'deterministic_data', 'Nội dung bắt buộc sửa lời đã duyệt.')
    result = auto_resolution.auto_resolve(tmp_path, project.name, failure)
    open_question = doctor_questions.open_question(tmp_path, project.name)
    assert open_question['id'] == result.question_id and open_question['kind'] == 'medical_content'
    assert {option['action'] for option in open_question['options']} == {'revise_script', 'reassess_evidence'}
    assert approval.read_bytes() == before


def test_feedback_is_located_by_excerpt_or_claim(tmp_path):
    project = create_v2_project_fixture(tmp_path / 'projects', state=WorkflowState.DRAFT_READY)
    revision = project / 'revisions/001'
    write_yaml_atomic(revision / 'script/script.yaml', {'lines': [
        {'id': 'L01', 'text': 'Hình này minh họa nhịp thở bình thường.', 'claim_ids': ['C01']},
        {'id': 'L02', 'text': 'Hình bên kia mô tả vị trí của khí quản.', 'claim_ids': ['C02']},
    ]})
    for note, line in [('Sửa câu “minh họa nhịp thở bình thường”.', 'L01'), ('Viết rõ claim C02.', 'L02')]:
        assert rework.target_ids(project, note)['line_ids'] == [line]
    assert not doctor_questions.open_question(tmp_path, project.name)


def test_conference_without_a_permitted_owner_opens_dev_ticket(tmp_path):
    project = _project(tmp_path, WorkflowState.PRODUCTION_IN_PROGRESS)
    revision = project / 'revisions/001'
    issue = {'issue_id': 'PR1-06', 'at': '00:04', 'criterion': 'hinh_khop_loi',
             'problem': 'Lỗi chưa định vị được.', 'fix': 'Kiểm tra chứng cứ.', 'blocking_safety': True}
    file = revision / product_review.LOG
    write_yaml_atomic(file, {'rounds': [{'round': 1, 'passed': False, 'issues': [issue]}]})
    cc = conference_run.cc
    request = cc.ConferenceRequest(
        slug=project.name, revision='001', requester_role='product_critic', trigger='repeat_issue',
        issue=cc.ConferenceIssue(issue_id='PR1-06', at='00:04', criterion='hinh_khop_loi',
                                 problem=issue['problem'], requested_fix=issue['fix']),
        roles={'product_critic': cc.RoleCapability(), 'editor': cc.RoleCapability()},
    )
    work = conference_run.Work(request, issue, read_yaml(file)['rounds'][-1], file, {}, cc.STATION,
                               'coordinator_senior')
    conference_run._ask(tmp_path, work, conference_run._fallback(work, 'Không có vai có quyền sửa.'))
    assert len(incidents.open_tickets(tmp_path)) == 1
    assert doctor_questions.open_question(tmp_path, project.name) is None
    assert read_yaml(file)['rounds'][-1]['issues'] == [issue]
