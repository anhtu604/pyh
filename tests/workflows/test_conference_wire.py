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
    holds,
    incidents,
    product_review,
    runner,
    script_review,
    visual_review,
)
from tests.helpers import create_v2_project_fixture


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
        assert action.kind == 'ask_doctor'
    else:
        assert calls.count('coordinator_senior') == 1
        record = case_conference.load_record(folder / 'record.yaml', work.request)
        assert next(pos for pos in record.positions if pos.role == 'writer').absent == (timeouts == 2)
        if assign:
            assert (action.step, action.role) == ('draft', 'writer')
        else:
            assert action.kind == 'ask_doctor'


@pytest.mark.parametrize('verdict, chair_calls', [
    ({'kind': 'ask_doctor', 'question': 'Bác sĩ chọn hướng nào?',
      'options': [{'label': 'Sửa mở bài', 'effect': 'Góp ý cho biên kịch'},
                  {'label': 'Tạm dừng', 'effect': 'Chờ xem lại'}]}, 1),
    ({'kind': 'invalid'}, 2),
    ({'kind': 'assign', 'owner_role': 'writer', 'action': 'Sửa nguồn',
      'targets': ['evidence/ledger.yaml'], 'close_criteria': ['Nguồn đúng']}, 2),
])
def test_asks_doctor_with_concrete_exit(script_case, verdict, chair_calls):
    root, project, _ = script_case
    assert run_conference(root, project, verdict).count('coordinator_senior') == chair_calls
    action = decision.next_action(root, project.name)
    question = doctor_questions.open_question(root, project.name)
    assert action.kind == 'ask_doctor' and action.question_id == question['id']
    assert len(question['options']) >= 2 and question['options'][0]['id'] == 'opt_1'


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
    assert decision.next_action(root, project.name).step == 'conference_followup'
    conference_run.run(root, project, conference_run.pending(root, layout, decision._company()),
                       decision._company(), lambda *args, **kwargs: pytest.fail('second meeting'))
    assert decision.next_action(root, project.name).kind == 'ask_doctor'


def test_drop_closes_issue_and_requests_review(script_case):
    root, project, _ = script_case
    run_conference(root, project, {'kind': 'drop_issue', 'reason': 'Thiếu bằng chứng'})
    latest = read_yaml(project / 'revisions/001' / script_review.LOG)['rounds'][-1]
    assert latest['issue_statuses']['I1'] == 'resolved'
    assert latest['issues'] == []
    assert latest['conference_dropped'][0]['reason'] == 'Thiếu bằng chứng'
    assert decision.next_action(root, project.name).step == 'script_review'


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
    assert decision.next_action(root, project.name).kind == 'ask_doctor'
    assert ((revision / 'script/script.yaml').read_bytes(), approval.read_bytes()) == before


def test_doctor_direction_assigns_then_opens_ticket_if_issue_persists(script_case):
    from healthvideo.workflows import conference_run

    root, project, _ = script_case
    run_conference(root, project, {
        'kind': 'ask_doctor', 'question': 'Bác sĩ chọn hướng nào?',
        'options': [{'label': 'Kiểm tra mở bài', 'effect': 'Chấm lại câu đầu'},
                    {'label': 'Tạm dừng dự án', 'effect': 'Chờ bác sĩ xem lại'}],
    })
    question = doctor_questions.open_question(root, project.name)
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


@pytest.mark.parametrize('choice, outcome', [('drop', 'script_review'), ('opt_1', 'paused')])
def test_blank_direction_asks_once_then_applies_choice(script_case, choice, outcome):
    root, project, _ = script_case
    run_conference(root, project, {'kind': 'invalid'})
    first = doctor_questions.open_question(root, project.name)
    doctor_questions.answer(root, project.name, first['id'], option_id='opt_1', text='   ')
    apply_conference_answer(root, project)
    question = doctor_questions.open_question(root, project.name)
    assert question['id'] != first['id'] and question['fingerprint'] == first['fingerprint']
    assert question['question'] == 'Bác sĩ muốn xử lý điểm này cụ thể thế nào?'
    assert [row['label'] for row in question['options']] == ['Bỏ issue này', 'Tạm dừng dự án']
    assert decision.next_action(root, project.name).question_id == question['id']
    assert not incidents.open_tickets(root)
    doctor_questions.answer(root, project.name, question['id'], option_id=choice)
    apply_conference_answer(root, project)
    action = decision.next_action(root, project.name)
    assert outcome in {action.kind, action.step}
    assert not doctor_questions.open_question(root, project.name)
    if choice == 'drop':
        latest = read_yaml(project / 'revisions/001' / script_review.LOG)['rounds'][-1]
        assert latest['issue_statuses']['I1'] == 'resolved'
    else:
        assert runner.is_project_paused(root, project.name)
        pause_path = holds.path_for(root, project.name).with_name(runner.PAUSED_FILE)
        assert 'Tiếp tục' in read_yaml(pause_path)['resume']
        pause_path.unlink()
        apply_conference_answer(root, project)
        reopened = doctor_questions.open_question(root, project.name)
        assert reopened['id'] != question['id'] and len(reopened['options']) == 2


@pytest.mark.parametrize('unavailable', ['absent', 'locked'])
def test_doctor_direction_cannot_assign_to_an_absent_or_unauthorized_role(script_case, unavailable):
    from healthvideo.workflows import case_conference

    root, project, _ = script_case
    run_conference(root, project, {'kind': 'invalid'}, owner_timeouts=2)
    question = doctor_questions.open_question(root, project.name)
    folder = project / 'revisions/001/reviews/conferences' / question['fingerprint']
    if unavailable == 'absent':
        # All maker roles with the same editing capability are unavailable.
        for path in folder.glob('position-*.yaml'):
            write_yaml_atomic(path, case_conference.Position(
                role=path.stem.removeprefix('position-'), proposal='Vắng.',
                absent=True, absence_reason='Agent hết giờ.',
            ).model_dump(mode='json'))
    else:
        write_yaml_atomic(project / 'revisions/001' / gate_review.MEDICAL_APPROVAL_ARTIFACT,
                          {'artifact_hashes': {'script/script.yaml': 'locked'}})
    doctor_questions.answer(root, project.name, question['id'], option_id='opt_1', text='Viết rõ câu đầu.')
    apply_conference_answer(root, project)
    followup = doctor_questions.open_question(root, project.name)
    assert not followup['allow_free_text']
    assert decision.next_action(root, project.name).question_id == followup['id']
    assert not incidents.open_tickets(root)


@pytest.mark.parametrize('choice', ['direction', 'dev'])
def test_safety_issue_clarification_keeps_two_selectable_exits(script_case, choice):
    root, project, _ = script_case
    log_path = project / 'revisions/001' / script_review.LOG
    log = read_yaml(log_path)
    log['rounds'][-1]['issues'][0]['blocking_safety'] = True
    write_yaml_atomic(log_path, log)
    run_conference(root, project, {'kind': 'invalid'})
    first = doctor_questions.open_question(root, project.name)
    doctor_questions.answer(root, project.name, first['id'], option_id='opt_1')
    apply_conference_answer(root, project)
    followup = doctor_questions.open_question(root, project.name)
    assert [option['label'] for option in followup['options']] == ['Chuyển dev lead xử lý', 'Tạm dừng dự án']
    assert decision.next_action(root, project.name).question_id == followup['id']
    if choice == 'dev':
        doctor_questions.answer(root, project.name, followup['id'], option_id='dev')
    else:
        doctor_questions.answer(root, project.name, followup['id'], text='Đối chiếu đúng nội dung câu đầu.')
    apply_conference_answer(root, project)
    action = decision.next_action(root, project.name)
    if choice == 'dev':
        ticket, = incidents.open_tickets(root)
        assert (action.owner, action.ticket_id) == ('dev', ticket['id'])
        assert 'I1' in ticket['cause']
    else:
        assert action.role == 'writer'
        assert not incidents.open_tickets(root)


def test_interrupted_doctor_assignment_does_not_repeat_the_consumed_answer(script_case):
    from healthvideo.workflows import conference_run

    root, project, _ = script_case
    run_conference(root, project, {'kind': 'invalid'})
    first = doctor_questions.open_question(root, project.name)
    doctor_questions.answer(root, project.name, first['id'], option_id='opt_1', text='Viết rõ câu đầu.')
    apply_conference_answer(root, project)
    work = conference_run.pending(root, runner.resolve_project_layout(project), decision._company())
    conference_run.begin_assignment(root, project, work)
    apply_conference_answer(root, project)
    question = doctor_questions.open_question(root, project.name)
    assert question['id'] != first['id']
    assert decision.next_action(root, project.name).question_id == question['id']
    assert not incidents.open_tickets(root)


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
    assert decision.next_action(tmp_path, project.name).kind == 'ask_doctor'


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
    assert decision.next_action(tmp_path, project.name).step == 'produce'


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
