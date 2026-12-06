import ast
import json
from pathlib import Path

import pytest
import yaml

from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.storage.project_layout import resolve_project_layout
from healthvideo.workflows import (
    auto_resolution,
    conference_run,
    decision,
    doctor_questions,
    holds,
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


@pytest.fixture
def live_cases():
    return read_yaml(Path(__file__).parents[1] / 'fixtures/auto-resolution-3d25.yaml')


@pytest.fixture
def visual_stops():
    return read_yaml(Path(__file__).parents[1] / 'fixtures/auto-resolution-3d26.yaml')


def _visual_stop_project(root, case):
    ticket = case['ticket']
    project = _project(root, WorkflowState.PRODUCTION_IN_PROGRESS)
    renamed = project.with_name(ticket['slug'])
    project.rename(renamed)
    project = renamed
    active = ticket['revision']
    rev = project / 'revisions' / active
    if active != '001':
        (project / 'revisions/001').rename(rev)
    manifest = project / 'project.yaml'
    write_yaml_atomic(manifest, {**read_yaml(manifest), 'slug': project.name, 'active_revision': active})
    write_yaml_atomic(rev / auto_resolution.BOARD, {'scenes': case['scenes']})
    write_yaml_atomic(rev / 'posts/posts.yaml', {})
    write_yaml_atomic(rev / product_review.LOG, {'rounds': [case['product_round']]})
    logs = root / 'topics/logs' / project.name
    write_yaml_atomic(logs / 'leader-guidance.yaml', case['guide'])
    (logs / case['log_file']).write_text(case['log_excerpt'], encoding='utf-8')
    return resolve_project_layout(project)


def test_visual_stop_uses_missing_component_ticket_until_skin_view_exists(tmp_path, visual_stops, monkeypatch):
    from healthvideo.visuals import anatomy_library

    case = visual_stops['PYH-006']
    _visual_stop_project(tmp_path, case)
    ticket = case['ticket']
    slug = ticket['slug']
    fault = incidents.Incident('001', 'revise_product', incidents.AGENT_LOOP_CODE,
                               incidents.Target(**ticket['target']), ticket['input_hash'],
                               'code_defect', ticket['cause'].split('\nĐịnh tuyến:')[0], tuple(ticket['evidence']))
    load_library = anatomy_library.load_library
    with monkeypatch.context() as patch:
        patch.setattr(anatomy_library, 'load_library', lambda repo: {
            key: value for key, value in load_library(repo).items() if key != 'skin_barrier_cross_section'
        })
        result = auto_resolution.auto_resolve(tmp_path, slug, fault)
        opened = incidents.read_ticket(tmp_path, result.ticket_id)
        assert opened['code'] == auto_resolution.MISSING_COMPONENT
        assert 'skin_barrier_cross_section' in opened['cause']
        assert 'owner.unlocated_target' not in opened['cause']
        assert decision.prepare_action(tmp_path, slug).kind == 'await_dev'

    action = decision.prepare_action(tmp_path, slug)
    assert (action.kind, action.step, action.role) == ('run', 'revise_product', 'storyboard_director')
    assert incidents.read_ticket(tmp_path, opened['id'])['status'] == 'obsolete'
    guide = read_yaml(holds.path_for(tmp_path, slug).with_name('leader-guidance.yaml'))
    assert guide['scenes'] == ['S09', 'S10', 'S11', 'S12']


def test_worker_reassigns_real_skin_ticket_without_log_access(tmp_path, visual_stops):
    case = visual_stops['PYH-006']
    _visual_stop_project(tmp_path, case)
    ticket = case['ticket']
    slug = ticket['slug']
    (tmp_path / 'topics/logs' / slug / case['log_file']).unlink()
    ticket_id = f"{slug}-{ticket['incident_key'][:12]}"
    write_yaml_atomic(tmp_path / 'topics/dev-tickets' / f'{ticket_id}.yaml', ticket)
    action = decision.prepare_action(tmp_path, slug)
    assert (action.kind, action.step, action.role) == ('run', 'revise_product', 'storyboard_director')
    assert incidents.read_ticket(tmp_path, ticket_id)['status'] == 'obsolete'
    assert decision.prepare_action(tmp_path, slug) == action


def test_skin_subject_can_be_read_from_the_original_repair_log(tmp_path, visual_stops):
    case = visual_stops['PYH-006']
    layout = _visual_stop_project(tmp_path, case)
    ticket = case['ticket']
    slug = ticket['slug']
    holds.path_for(tmp_path, slug).with_name('leader-guidance.yaml').unlink()
    fault = incidents.Incident('001', 'revise_product', incidents.AGENT_LOOP_CODE,
                               incidents.Target(**ticket['target']), ticket['input_hash'],
                               'code_defect', ticket['cause'], tuple(ticket['evidence']))
    need = auto_resolution.component_need(layout, fault)
    assert need == auto_resolution.ComponentNeed(('S09', 'S10', 'S11', 'S12'), 'skin_barrier_cross_section', True)


def test_dining_and_clinic_illustrations_are_not_missing_anatomy_components(tmp_path, visual_stops):
    case = visual_stops['PYH-002']
    layout = _visual_stop_project(tmp_path, case)
    ticket = case['ticket']
    fault = incidents.Incident('002', 'revise_product', incidents.AGENT_LOOP_CODE,
                               incidents.Target(**ticket['target']), ticket['input_hash'],
                               'code_defect', ticket['cause'], tuple(ticket['evidence']))
    assert auto_resolution.component_need(layout, fault, case['product_round']['issues']) is None


def test_worker_reassigns_real_fishbone_ticket_with_flux_scope(tmp_path, visual_stops):
    case = visual_stops['PYH-002']
    layout = _visual_stop_project(tmp_path, case)
    ticket = case['ticket']
    slug = ticket['slug']
    ticket_id = f"{slug}-{ticket['incident_key'][:12]}"
    write_yaml_atomic(tmp_path / 'topics/dev-tickets' / f'{ticket_id}.yaml', ticket)
    board = layout.artifact_root / auto_resolution.BOARD
    unchanged = board.read_bytes()
    action = decision.prepare_action(tmp_path, slug)
    assert (action.kind, action.step, action.role) == ('run', 'revise_product', 'storyboard_director')
    assert incidents.read_ticket(tmp_path, ticket_id)['status'] == 'obsolete'
    guide = read_yaml(holds.path_for(tmp_path, slug).with_name('leader-guidance.yaml'))
    assert guide['illustration_scenes'] == guide['scenes'] == ['S01', 'S02', 'S04']
    assert guide['source'] == 'case_conference'
    assert 'giữ nguyên S03' in guide['brief']
    assert board.read_bytes() == unchanged
    assert decision.prepare_action(tmp_path, slug) == action


@pytest.mark.parametrize('error_type', [OSError, ValueError, TypeError, yaml.YAMLError])
def test_agent_loop_keeps_ticket_exit_if_layout_is_incomplete(tmp_path, monkeypatch, error_type):
    project = _project(tmp_path, WorkflowState.PRODUCTION_IN_PROGRESS)
    fault = incidents.Incident('001', 'revise_product', incidents.AGENT_LOOP_CODE,
                               incidents.Target(file=auto_resolution.BOARD), 'input', 'code_defect')
    monkeypatch.setattr(incidents, 'repeated_agent_fault', lambda *_: fault)

    def malformed(_):
        raise error_type('incomplete layout')

    monkeypatch.setattr(decision, 'resolve_project_layout', malformed)
    assert decision.agent_loop_action(tmp_path, project.name, '001', 'revise_product').step == 'open_ticket'


def _live_project(root, case, scenes, *, open_ticket=False):
    ticket = case['ticket']
    initial = _project(root, WorkflowState.PRODUCTION_IN_PROGRESS)
    project = initial.with_name(ticket['slug'])
    initial.rename(project)
    rev = ticket['revision']
    if rev != '001':
        (project / 'revisions/001').rename(project / 'revisions' / rev)
    manifest = project / 'project.yaml'
    write_yaml_atomic(manifest, {**read_yaml(manifest), 'slug': project.name, 'active_revision': rev})
    revision = project / 'revisions' / rev
    write_yaml_atomic(revision / auto_resolution.BOARD, {'scenes': [{'id': scene} for scene in scenes]})
    write_yaml_atomic(revision / 'posts/posts.yaml', {})
    source = case['issues_by_round']
    rounds = [{'round': n, 'passed': False, 'issues': [source[n]] if n in source else []}
              for n in range(1, max(source) + 1)]
    write_yaml_atomic(revision / product_review.LOG, {'rounds': rounds})
    for index in range(max(0, len(rounds) - 3)):
        review_budget.grant_extra_round(revision, 'product', source='fixture',
                                       issue_key='old', grant_id=f'legacy-{index}')
    with holds.edit(holds.path_for(root, project.name)) as ledger:
        ledger['conferences'] = {case['conference_id']: case['conference']}
    if open_ticket:
        write_yaml_atomic(root / 'topics/dev-tickets' / f"{case['ticket_id']}.yaml", ticket)
    return project, revision


@pytest.mark.parametrize('key,scenes,step,role', [
    ('PYH-001', [], 'posts', 'copywriter'),
    ('PYH-004', ['S04', 'S05'], 'revise_product', 'storyboard_director'),
    ('PYH-006', ['S40'], 'revise_product', 'storyboard_director'),
])
@pytest.mark.parametrize('legacy_ticket', [False, True])
def test_live_conference_handoff(tmp_path, live_cases, key, scenes, step, role, legacy_ticket):
    case = live_cases[key]
    project, revision = _live_project(tmp_path, case, scenes, open_ticket=legacy_ticket)
    for scene in scenes:
        write_yaml_atomic(revision / f'storyboard/parts/{scene}.yaml', {'id': scene, 'status': 'ok'})
    approval = revision / auto_resolution.MEDICAL_APPROVAL
    write_yaml_atomic(approval, {'fixture': True})
    approval_before = approval.read_bytes()
    if not legacy_ticket:
        record = {**case['conference'], 'status': 'question'}
        with holds.edit(holds.path_for(tmp_path, project.name)) as ledger:
            ledger['conferences'][case['conference_id']] = record
        question = {**case['legacy_question'], 'status': 'open'}
        write_yaml_atomic(doctor_questions.question_path(tmp_path, project.name), question)
    before = review_budget.review_budget_status(revision, 'product')
    action = decision.prepare_action(tmp_path, project.name)
    assert (action.kind, action.step, action.role) == ('run', step, role)
    assert not incidents.open_tickets(tmp_path)
    assert not doctor_questions.open_question(tmp_path, project.name)
    assert len(list((tmp_path / 'topics/dev-tickets').glob('*.yaml'))) == int(legacy_ticket)
    if legacy_ticket:
        assert incidents.read_ticket(tmp_path, case['ticket_id'])['status'] == 'obsolete'
    guide = read_yaml(holds.path_for(tmp_path, project.name).with_name('leader-guidance.yaml'))
    assert (guide.get('scenes') or []) == scenes
    assert all(read_yaml(revision / f'storyboard/parts/{scene}.yaml')['status'] == 'invalid' for scene in scenes)
    after = review_budget.review_budget_status(revision, 'product')
    assert after['used'] == before['used']
    assert after['limit'] == before['limit'] + (key == 'PYH-004')
    assert approval.read_bytes() == approval_before
    assert decision.prepare_action(tmp_path, project.name) == action


@pytest.mark.parametrize('legacy_ticket', [False, True])
def test_live_question_error_routes_to_owner(tmp_path, live_cases, legacy_ticket):
    case = live_cases['PYH-002']
    project, revision = _live_project(tmp_path, case, ['S01', 'S02', 'S03', 'S04'], open_ticket=legacy_ticket)
    action = decision.prepare_action(tmp_path, project.name)
    assert (action.kind, action.step, action.role) == ('run', 'revise_product', 'storyboard_director')
    assert not incidents.open_tickets(tmp_path)
    assert not doctor_questions.open_question(tmp_path, project.name)
    if legacy_ticket:
        assert incidents.read_ticket(tmp_path, case['ticket_id'])['status'] == 'obsolete'
    guide = read_yaml(holds.path_for(tmp_path, project.name).with_name('leader-guidance.yaml'))
    assert guide['scenes'] == ['S01', 'S02', 'S03', 'S04']
    assert case['issues_by_round'][7]['problem'] in guide['brief']
    assert review_budget.review_budget_status(revision, 'product')['limit'] == 8


def test_live_conference_scope_violation_is_a_scoped_incident(tmp_path, live_cases):
    case = live_cases['PYH-006-scope']
    guide = case['guidance']
    _, revision = _live_project(tmp_path, case, guide['scenes'])
    board = (revision / auto_resolution.BOARD).relative_to(tmp_path).as_posix()
    before = {board: (revision / auto_resolution.BOARD).read_bytes()}
    updated = before[board].replace(b'id: S09', b'id: S09\n  visual: anatomy_animation')
    conference_run.check_product_assignment(guide, board, before, {board: updated})
    source = 'video/src/anatomy/SkinBarrierCrossSection.tsx'
    with pytest.raises(incidents.ValidationIncidentError) as error:
        conference_run.check_product_assignment(guide, board, before, {board: updated, source: b'new component'})
    assert error.value.incident.code == 'scope.locked'
    assert source in str(error.value)


@pytest.mark.parametrize('interrupted', [False, True])
def test_live_conference_scope_ticket_does_not_mask_routable_issue(tmp_path, live_cases, monkeypatch, interrupted):
    primary, scope = live_cases['PYH-006'], live_cases['PYH-006-scope']
    guide = scope['guidance']
    project, revision = _live_project(tmp_path, primary, ['S40', *guide['scenes']], open_ticket=True)
    write_yaml_atomic(tmp_path / 'topics/dev-tickets' / f"{scope['ticket_id']}.yaml", scope['ticket'])
    path = holds.path_for(tmp_path, project.name)
    write_yaml_atomic(path.with_name('leader-guidance.yaml'), guide)
    with holds.edit(path) as ledger:
        ledger['conferences'][scope['conference_id']] = scope['conference']
    data = read_yaml(revision / product_review.LOG)
    data['rounds'][0]['issues'].insert(0, scope['issues_by_round'][1])
    write_yaml_atomic(revision / product_review.LOG, data)
    if interrupted:
        with monkeypatch.context() as patch:
            def interrupt_before_closing(*args, **kwargs):
                raise OSError('worker interrupted before obsolete status')

            patch.setattr(incidents, 'mark_ticket_obsolete', interrupt_before_closing)
            with pytest.raises(OSError, match='worker interrupted'):
                decision.prepare_action(tmp_path, project.name)
        assert read_yaml(path.with_name('leader-guidance.yaml'))['scenes'] == ['S40']
        assert len(incidents.open_tickets(tmp_path)) == 2
    action = decision.prepare_action(tmp_path, project.name)
    assert (action.kind, action.step, action.role) == ('run', 'revise_product', 'storyboard_director')
    assert not incidents.open_tickets(tmp_path)
    assert incidents.read_ticket(tmp_path, scope['ticket_id'])['status'] == 'obsolete'


def test_live_ticket_stays_open_when_auto_rounds_are_exhausted(tmp_path, live_cases):
    case = live_cases['PYH-004']
    project, revision = _live_project(tmp_path, case, ['S04', 'S05'], open_ticket=True)
    for index in range(review_budget.MAX_AUTO_ROUNDS_PER_ISSUE):
        review_budget.grant_extra_round(
            revision, 'product', source='auto', issue_key='product:PR1-06',
            grant_id=f'old-auto-{index}', expected_used=7 + index,
        )
        event = f'failed-retry-{index}'
        review_budget.consume_review_budget(revision, 'product', event)
        review_budget.finish_attempt(revision, 'product', event, outcome='reported',
                                     detail='fixture', report=revision / product_review.LOG)
        review_budget.record_evidence(revision, 'product', event, {
            'passed': False, 'render_sha256': 'a' * 64, 'issues': [case['issues_by_round'][7]],
        }, result=True)
    action = decision.prepare_action(tmp_path, project.name)
    assert (action.kind, action.ticket_id) == ('await_dev', case['ticket_id'])
    assert [ticket['id'] for ticket in incidents.open_tickets(tmp_path)] == [case['ticket_id']]
    assert not holds.path_for(tmp_path, project.name).with_name('leader-guidance.yaml').exists()


@pytest.mark.parametrize('at', ['posts', 'S04', 'S04–S05', 'S40@03:20', 'thumbnail', 'description', 'CL01'])
@pytest.mark.parametrize('stage', ['script', 'visual', 'product'])
def test_owner_plan_has_a_role_or_explicit_reason(tmp_path, stage, at):
    project = _project(tmp_path, WorkflowState.DRAFT_READY if stage == 'script'
                       else WorkflowState.PRODUCTION_IN_PROGRESS)
    layout = resolve_project_layout(project)
    write_yaml_atomic(layout.artifact_root / auto_resolution.BOARD,
                      {'scenes': [{'id': scene} for scene in ('S04', 'S05', 'S40')]})
    issue = {'at': at, 'criterion': 'hinh_ro', 'kind': 'defect', 'issue_id': 'PR1-01',
             'problem': 'Cần chỉnh trong phạm vi giao.', 'fix': 'Xem lại đích.', 'fixable': False,
             'blocking_safety': False, 'edits': []}
    failure = auto_resolution.review_failure(project, stage, [issue])
    plan = auto_resolution._owner_plan(layout, failure, stage, [issue])
    if at.startswith('S'):
        assert plan.delegate_role == 'storyboard_director'
        assert plan.scenes == {'S04': ['S04'], 'S04–S05': ['S04', 'S05'], 'S40@03:20': ['S40']}[at]
    elif stage == 'script':
        assert plan == 'owner.stage_not_writable'
    else:
        assert plan.delegate_role == ('shorts_producer' if at == 'CL01' else 'copywriter')
