from datetime import date
from pathlib import Path

import pytest

from healthvideo.agents import AgentResult
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.domain.queue import QueueEntry
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.workflows import (
    decision,
    doctor_questions,
    gate_review,
    incidents,
    product_review,
    runner,
    script_review,
    visual_review,
)
from tests.helpers import create_v2_project_fixture, legacy_doctor_question


@pytest.fixture
def script_case(tmp_path):
    project = create_v2_project_fixture(tmp_path / 'projects')
    revision = project / 'revisions/001'
    line = read_yaml(revision / 'script/script.yaml')['lines'][0]['id']
    issue = {'issue_id': 'I1', 'line': line, 'criterion': 'nhip_cau',
             'problem': 'Mở bài khó hiểu', 'fix': 'Viết rõ hơn'}
    report = {'script_sha256': script_review.script_hash(project), 'passed': False,
              'issues': [issue], 'issue_statuses': {'I1': 'still_open'}, 'summary': 'Cần sửa câu đầu',
              'scores': {key: 6 if key == 'nhip_cau' else 8 for key in script_review.CRITERIA}}
    write_yaml_atomic(revision / script_review.LOG, {'rounds': [
        {**report, 'round': 1}, {**report, 'round': 2},
    ]})
    return tmp_path, project, line


def test_repeat_routes_to_conference(script_case):
    root, project, _ = script_case
    assert decision.next_action(root, project.name).step == 'case_conference'


def run_conference(root, project, verdict, *, owner_timeouts=0):
    from healthvideo.workflows import conference_run

    work = conference_run.pending(root, runner.resolve_project_layout(project), decision._company())
    calls = []

    def invoke(slots, prompt, **kwargs):
        role = kwargs['role']
        calls.append(role)
        folder = work.output_dir(project)
        if role == 'coordinator_senior':
            positions = [read_yaml(folder / f'position-{owner}.yaml')
                         for owner in work.request.roles]
            write_yaml_atomic(folder / 'record.yaml', {
                'conference_id': work.request.conference_id,
                'positions': positions, 'decision': verdict,
            })
            if calls.count(role) == 2:
                assert 'Lỗi kiểm tra' in prompt
        else:
            if role == 'writer' and calls.count(role) <= owner_timeouts:
                return AgentResult(slots[0].cli, False, False, kwargs['log_dir'] / 'agent.log', timed_out=True)
            write_yaml_atomic(folder / f'position-{role}.yaml', {'role': role, 'proposal': 'drop_issue'})
        assert slots == decision._company().chain(role)
        return AgentResult(slots[0].cli, True, False, kwargs['log_dir'] / 'agent.log')

    deps = runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda path: runner.resolve_project_layout(path).manifest.state,
        reject_note=lambda _: '',
        python_steps={},
        changed_code_paths=lambda _: [],
        invoke=invoke,
    )
    topic = QueueEntry(slug=project.name, title='Hội chẩn', question='Cần sửa thế nào?', added=date(2026, 12, 3))
    assert runner._run_topic(root, deps, topic, runner.RunReport(), once=True)
    return calls


@pytest.mark.parametrize('timeouts, assign', [(2, False), (2, True), (1, True)])
def test_conference_retries_missing_owner(script_case, timeouts, assign):
    from healthvideo.workflows import case_conference, conference_run

    root, project, line = script_case
    work = conference_run.pending(root, runner.resolve_project_layout(project), decision._company())
    verdict = ({'kind': 'assign', 'owner_role': 'writer', 'action': 'Sửa mở bài',
                'targets': [f'script/script.yaml:lines.{line}'], 'close_criteria': ['Câu đầu dễ hiểu']}
               if assign else {'kind': 'ask_doctor', 'question': 'Bác sĩ muốn sửa câu đầu thế nào?',
                               'options': [{'label': 'Sửa', 'effect': 'Bổ sung chỉ đạo'},
                                           {'label': 'Tạm dừng', 'effect': 'Chờ xem lại'}]})
    calls = run_conference(root, project, verdict, owner_timeouts=timeouts)
    assert calls.count('writer') == 2
    folder = work.output_dir(project)
    writer = read_yaml(folder / 'position-writer.yaml')
    assert writer.get('absent', False) == (timeouts == 2)
    if timeouts == 2:
        assert writer['absence_reason'] == 'Agent hết giờ.'
    else:
        assert writer['proposal'] == 'drop_issue'
    action = decision.next_action(root, project.name)
    if assign and timeouts == 2:
        assert calls.count('coordinator_senior') == 2
        with pytest.raises(incidents.IncidentError, match='vai vắng mặt'):
            case_conference.load_record(folder / 'record.yaml', work.request)
        assert (action.step, action.role) == ('draft', 'writer')
    else:
        assert calls.count('coordinator_senior') == 1
        record = case_conference.load_record(folder / 'record.yaml', work.request)
        assert next(pos for pos in record.positions if pos.role == 'writer').absent == (timeouts == 2)
        if assign:
            assert (action.step, action.role) == ('draft', 'writer')
        else:
            assert (action.step, action.role) == ('draft', 'writer')


@pytest.mark.parametrize('verdict, chair_calls', [
    ({'kind': 'ask_doctor', 'question': 'Bác sĩ chọn hướng nào?',
      'options': [{'label': 'Sửa mở bài', 'effect': 'Góp ý cho biên kịch'},
                  {'label': 'Tạm dừng', 'effect': 'Chờ xem lại'}]}, 1),
    ({'kind': 'invalid'}, 2),
    ({'kind': 'assign', 'owner_role': 'writer', 'action': 'Sửa nguồn',
      'targets': ['evidence/ledger.yaml'], 'close_criteria': ['Nguồn đúng']}, 2),
])
def test_conference_fallback_routes_writer(script_case, verdict, chair_calls):
    root, project, _ = script_case
    assert run_conference(root, project, verdict).count('coordinator_senior') == chair_calls
    action = decision.next_action(root, project.name)
    assert (action.step, action.role) == ('draft', 'writer')
    assert doctor_questions.open_question(root, project.name) is None


def test_assign_then_escalate_if_issue_persists(script_case):
    from healthvideo.workflows import conference_run

    root, project, line = script_case
    target = f'script/script.yaml:lines.{line}'
    run_conference(root, project, {'kind': 'assign', 'owner_role': 'writer',
                                  'action': 'Viết rõ hơn', 'targets': [target],
                                  'close_criteria': ['Câu đầu dễ hiểu']})
    action = decision.next_action(root, project.name)
    assert (action.step, action.role) == ('draft', 'writer')
    layout = runner.resolve_project_layout(project)
    work = conference_run.pending(root, layout, decision._company())
    guide = conference_run.begin_assignment(root, project, work)
    assert guide['targets'] == [target]
    assert guide['close_criteria'] == ['Câu đầu dễ hiểu']
    conference_run.finish_assignment(root, work)
    assert decision.next_action(root, project.name).step == 'script_review'
    path = layout.artifact_root / script_review.LOG
    log = read_yaml(path)
    log['rounds'].append({**log['rounds'][-1], 'round': 3})
    write_yaml_atomic(path, log)
    budget = layout.artifact_root / 'reviews/review-budget.yaml'
    ledger = read_yaml(budget)
    ledger['stages']['script'].append({'event_id': 'review-after-fix', 'recorded_result': log['rounds'][-1]})
    write_yaml_atomic(budget, ledger)
    assert decision.next_action(root, project.name).step == 'conference_followup'
    conference_run.run(root, project, conference_run.pending(root, layout, decision._company()),
                       decision._company(), lambda *args, **kwargs: pytest.fail('second meeting'))
    assert doctor_questions.open_question(root, project.name) is None
    assert decision.next_action(root, project.name).role == 'writer'
    grants = read_yaml(layout.artifact_root / 'reviews/review-budget.yaml')['grants']['script']
    assert grants[-1]['source'] == 'auto'


def test_drop_recommendation_keeps_issue_open_for_critic(script_case):
    root, project, _ = script_case
    path = project / 'revisions/001' / script_review.LOG
    before = path.read_bytes()
    run_conference(root, project, {'kind': 'drop_issue', 'reason': 'Thiếu bằng chứng'})
    assert path.read_bytes() == before
    assert decision.next_action(root, project.name).role == 'writer'
    assert doctor_questions.open_question(root, project.name) is None


def test_assignment_cannot_edit_medically_locked_file(script_case):
    root, project, line = script_case
    revision = project / 'revisions/001'
    approval = revision / gate_review.MEDICAL_APPROVAL_ARTIFACT
    write_yaml_atomic(approval, {'artifact_hashes': {'script/script.yaml': 'locked'}})
    before = (revision / 'script/script.yaml').read_bytes(), approval.read_bytes()
    calls = run_conference(root, project, {
        'kind': 'assign', 'owner_role': 'writer', 'action': 'Sửa mở bài',
        'targets': [f'script/script.yaml:lines.{line}'], 'close_criteria': ['Câu đầu dễ hiểu'],
    })
    assert calls.count('coordinator_senior') == 2
    assert decision.next_action(root, project.name).kind == 'await_dev'
    assert doctor_questions.open_question(root, project.name) is None
    assert ((revision / 'script/script.yaml').read_bytes(), approval.read_bytes()) == before


def test_doctor_direction_assigns_then_opens_ticket_if_issue_persists(script_case):
    from healthvideo.workflows import conference_run

    root, project, _ = script_case
    company = decision._company()
    work = conference_run.pending(root, runner.resolve_project_layout(project), company)
    folder = work.output_dir(project)
    for role in work.request.roles:
        write_yaml_atomic(folder / f'position-{role}.yaml', {'role': role, 'proposal': 'Chỉnh câu đầu.'})
    question = legacy_doctor_question(
        root, project.name, station='07', kind='case_conference', question='Chỉ đạo cũ',
        options=[{'id': 'opt_1', 'label': 'Kiểm tra câu đầu'}, {'id': 'pause', 'label': 'Tạm dừng'}],
        fingerprint=work.request.conference_id,
    )
    conference_run._save(
        root, work, status='answered', round=work.latest['round'], trigger=work.request.trigger,
    )
    doctor_questions.answer(root, project.name, question['id'], option_id='opt_1',
                            text='Đối chiếu ý của câu đầu.')
    layout = runner.resolve_project_layout(project)
    apply_conference_answer(root, project)
    action = decision.next_action(root, project.name)
    assert (action.step, action.role) == ('draft', 'writer')
    work = conference_run.pending(root, layout, decision._company())
    guide = conference_run.begin_assignment(root, project, work)
    assert guide['close_criteria'] == ['Đối chiếu ý của câu đầu.']
    assert guide['role'] == 'writer'
    assert not incidents.open_tickets(root)
    conference_run.finish_assignment(root, work)
    assert decision.next_action(root, project.name).step == 'script_review'
    path = layout.artifact_root / script_review.LOG
    log = read_yaml(path)
    log['rounds'].append({**log['rounds'][-1], 'round': 3})
    write_yaml_atomic(path, log)
    action = decision.next_action(root, project.name)
    assert action.step == 'open_ticket' and action.incident.code == 'conference.unresolved'
    assert 'writer' in action.incident.message
    assert 'Đối chiếu ý của câu đầu.' in action.incident.message


def apply_conference_answer(root, project):
    from healthvideo.workflows import conference_run

    layout = runner.resolve_project_layout(project)
    company = decision._company()
    work = conference_run.pending(root, layout, company)
    assert work.step == 'conference_followup'
    conference_run.run(root, project, work, company, lambda *a, **kw: pytest.fail('second meeting'))


@pytest.mark.parametrize('choice', ['drop', 'pause'])
def test_legacy_conference_card_is_superseded_without_applying_its_options(script_case, choice):
    from healthvideo.workflows import conference_run

    root, project, _ = script_case
    layout = runner.resolve_project_layout(project)
    work = conference_run.pending(root, layout, decision._company())
    row = legacy_doctor_question(
        root, project.name, station='07', kind='case_conference', question='Câu hỏi cũ',
        options=[{'id': choice, 'label': 'Bỏ hoặc tạm dừng'}, {'id': 'opt_1', 'label': 'Xem lại'}],
        fingerprint=work.request.conference_id,
    )
    before = (layout.artifact_root / script_review.LOG).read_bytes()
    decision.prepare_action(root, project.name)
    assert doctor_questions.open_question(root, project.name) is None
    assert doctor_questions.history(root, project.name)[-1]['id'] == row['id']
    assert doctor_questions.history(root, project.name)[-1]['status'] == 'superseded'
    assert (layout.artifact_root / script_review.LOG).read_bytes() == before
    assert not runner.is_project_paused(root, project.name)


@pytest.mark.parametrize('locked', [False, True])
def test_safety_issue_stays_open_after_conference_fallback(script_case, locked):
    root, project, _ = script_case
    rev = project / 'revisions/001'
    path = rev / script_review.LOG
    log = read_yaml(path)
    log['rounds'][-1]['issues'][0]['blocking_safety'] = True
    write_yaml_atomic(path, log)
    if locked:
        write_yaml_atomic(rev / gate_review.MEDICAL_APPROVAL_ARTIFACT,
                          {'artifact_hashes': {'script/script.yaml': 'locked'}})
    run_conference(root, project, {'kind': 'invalid'})
    assert doctor_questions.open_question(root, project.name) is None
    assert read_yaml(path) == log
    action = decision.next_action(root, project.name)
    if locked:
        assert action.kind == 'await_dev'
    else:
        assert (action.step, action.role) == ('draft', 'writer')


def test_rice_bowl_editor_cannot_generate(tmp_path, monkeypatch):
    project = create_v2_project_fixture(tmp_path / 'projects')
    manifest = project / 'project.yaml'
    write_yaml_atomic(manifest, {**read_yaml(manifest), 'state': WorkflowState.PRODUCTION_IN_PROGRESS.value})
    revision = project / 'revisions/001'
    replay = Path(__file__).resolve().parents[1] / 'replay/cases/gao-lut-product-review-stall/long-paths'
    issue = read_yaml(next(replay.glob('030*.yaml')))['issues'][0]
    assert issue['at'].startswith('S01') and not issue['fixable']
    issue = {**issue, 'kind': 'needs_new_visual', 'edits': []}
    monkeypatch.setattr(product_review, 'render_hash', lambda _: 'current')
    monkeypatch.setattr(product_review, 'render_is_stale', lambda _: False)
    write_yaml_atomic(revision / product_review.PENDING, {'input_hash': 'test'})
    write_yaml_atomic(revision / product_review.LOG, {'rounds': [{
        'round': 1, 'passed': False, 'render_sha256': 'current',
        'issues': [issue], 'issue_statuses': {issue['issue_id']: 'still_open'},
    }]})
    assert decision.next_action(tmp_path, project.name).step == 'case_conference'
    calls = run_conference(tmp_path, project, {
        'kind': 'assign', 'owner_role': 'editor', 'action': 'Đổi hình',
        'targets': ['storyboard/storyboard.yaml:scenes.S01.visual_assets'],
        'close_criteria': ['Hình riêng cho S01'],
    })
    assert calls.count('coordinator_senior') == 2
    action = decision.next_action(tmp_path, project.name)
    assert action.role != 'editor'
    assert doctor_questions.open_question(tmp_path, project.name) is None


def test_art_director_rejects_same_visual_twice(tmp_path, monkeypatch):
    project = create_v2_project_fixture(tmp_path / 'projects')
    manifest = project / 'project.yaml'
    write_yaml_atomic(manifest, {**read_yaml(manifest), 'state': WorkflowState.PRODUCTION_IN_PROGRESS.value})
    revision = project / 'revisions/001'
    monkeypatch.setattr(visual_review, 'review_complete', lambda _: False)
    write_yaml_atomic(revision / visual_review.CANDIDATES, {'assets': [{'scenes': ['S01']}]})
    for round_no in range(2):
        write_yaml_atomic(revision / f'reviews/visual/review-{round_no:02d}.yaml', {'scenes': [{
            'scene': 'S01', 'decision': 'reject', 'layout_issues': ['Bố cục'],
            'reason': 'Che điểm cần nhìn', 'new_prompt': 'Đổi vị trí hình chính',
        }]})
        assert (decision.next_action(tmp_path, project.name).step == 'case_conference') == (round_no == 1)
    calls = run_conference(tmp_path, project, {'kind': 'drop_issue', 'reason': 'Nhận xét chưa kiểm chứng'})
    assert calls[0] == 'art_director'
    action = decision.next_action(tmp_path, project.name)
    assert action.kind == 'await_dev' or action.role == 'storyboard_director'
    assert doctor_questions.open_question(tmp_path, project.name) is None


def test_product_assignment_keeps_other_lines_and_files_locked():
    from healthvideo.workflows.conference_run import check_product_assignment

    path = 'video/src/scenes/HookScene.tsx'
    guide = {'scenes': [], 'edits': {path: [{'path': path, 'start_line': 2, 'end_line': 2}]}}
    before = {path: b'\nold\n'}
    check_product_assignment(guide, 'storyboard.yaml', before, {path: b'\nnew\n'})
    with pytest.raises(ValueError, match='scope violation'):
        check_product_assignment(guide, 'storyboard.yaml', before, {path: b'outside\nold\n'})
    with pytest.raises(ValueError, match='đúng đích'):
        check_product_assignment(guide, 'storyboard.yaml', before, {**before, 'other.tsx': b'new'})
