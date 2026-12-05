from datetime import UTC, datetime
from pathlib import Path

import pytest

from healthvideo.domain.gate_review import GateKind
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.storage.project_layout import resolve_project_layout
from healthvideo.storage.queue import queue_path
from healthvideo.workflows import case_conference as cc
from healthvideo.workflows import (
    conference_run,
    decision,
    doctor_questions,
    gate_review,
    holds,
    incidents,
    product_review,
    review_budget,
    visual_review,
)
from tests.helpers import create_v2_project_fixture

BOARD = 'storyboard/storyboard.yaml'


@pytest.fixture
def product_case(tmp_path, monkeypatch):
    project = create_v2_project_fixture(tmp_path / 'projects')
    manifest = project / 'project.yaml'
    write_yaml_atomic(manifest, {**read_yaml(manifest), 'state': WorkflowState.PRODUCTION_IN_PROGRESS.value})
    revision = project / 'revisions/001'
    board = {'scenes': [
        {'id': f'S{index:02}', 'visual': 'whiteboard', 'shots': [{'component': 'ScaleChain'}]}
        for index in range(12, 29)
    ]}
    write_yaml_atomic(revision / BOARD, board)
    for scene in board['scenes']:
        write_yaml_atomic(revision / f"storyboard/parts/{scene['id']}.yaml", {**scene, 'status': 'ok'})
    approval = revision / gate_review.MEDICAL_APPROVAL_ARTIFACT
    write_yaml_atomic(approval, {
        'kind': 'medical', 'reviewer': 'Fixture', 'reviewed_at': '2026-12-05T01:00:00Z',
        'artifact_hashes': gate_review.hash_reviewed_artifacts(gate_review.medical_reviewed_paths(revision)),
    })
    monkeypatch.setattr(product_review, 'render_hash', lambda _: 'current')
    monkeypatch.setattr(product_review, 'render_is_stale', lambda _: False)
    write_yaml_atomic(revision / product_review.PENDING, {'input_hash': 'test'})
    log = revision / product_review.LOG
    write_yaml_atomic(log, {'rounds': [{'round': 5, 'passed': False, 'render_sha256': 'current', 'issues': [
        {'issue_id': f'PR1-0{index}', 'at': location, 'criterion': 'hinh_khop_loi',
         'problem': problem, 'fix': 'Đổi shot trong storyboard', 'fixable': False, 'blocking_safety': False}
        for index, (location, problem) in enumerate([
            ('S12–S13', 'Hai cảnh trống trắng, chỉ còn nhãn physiology.'),
            ('S16–S22', 'Đoạn giữa trống trắng và mất sơ đồ.'),
            ('S24–S28', 'Trống trắng trên bản dài và clip ngắn.'),
            ('S12', 'Nhãn chú giải tràn khỏi khung.'),
        ], start=2)
    ]}]})
    return tmp_path, project, log, approval


def _run_next(root: Path, project: Path, invoke=None, **kwargs):
    company = decision._company()
    work = conference_run.pending(root, resolve_project_layout(project), company, **kwargs)
    assert work is not None
    conference_run.run(root, project, work, company, invoke or (lambda *a, **kw: pytest.fail('Gọi agent')))
    return work


@pytest.mark.parametrize('choice', ['drop_issue', 'request_scope'])
def test_locked_product_conference_groups_confirmed_root_cause(product_case, choice):
    root, project, log, approval = product_case
    protected = [approval, log.parents[1] / BOARD]
    before = [path.read_bytes() for path in protected]
    work = _run_next(root, project)
    record = cc.load_record(work.output_dir(project) / 'record.yaml', work.request)
    assert all(position.absent for position in record.positions)
    question = doctor_questions.open_question(root, project.name)
    assert question['allow_free_text']
    assert [option['action'] for option in question['options']] == ['request_scope', 'drop_issue', 'pause']
    assert [(item['code'], item['location']) for item in question['context']] == [
        ('PR1-02', 'S12–S13'), ('PR1-03', 'S16–S22'), ('PR1-04', 'S24–S28'),
    ]
    detail = question['options'][0]['detail']
    assert all(value in detail for value in (BOARD, 'storyboard_director', 'S16, S17, S18'))
    selected = next(option for option in question['options'] if option['action'] == choice)
    doctor_questions.answer(root, project.name, question['id'], option_id=selected['id'],
                            text='Giữ lời đọc và dùng hình phù hợp, không sinh hình mới.')
    _run_next(root, project)
    assert [path.read_bytes() for path in protected] == before
    assert not doctor_questions.open_question(root, project.name)

    latest = read_yaml(log)['rounds'][-1]
    if choice == 'drop_issue':
        assert latest['issue_statuses'] == dict.fromkeys(['PR1-02', 'PR1-03', 'PR1-04'], 'resolved')
        assert [item['issue']['issue_id'] for item in latest['conference_dropped']] == [
            'PR1-02', 'PR1-03', 'PR1-04',
        ]
        remaining = _run_next(root, project, has_hold=True)
        assert remaining.issue['issue_id'] == 'PR1-05'
        assert [item['code'] for item in doctor_questions.open_question(root, project.name)['context']] == ['PR1-05']
    else:
        assert not incidents.open_tickets(root)
        assert len(latest['issues']) == 4
        action = decision.next_action(root, project.name)
        assert (action.kind, action.step, action.role) == ('run', 'revise_product', 'storyboard_director')
        accepted = conference_run.pending(root, resolve_project_layout(project), decision._company())
        guide = conference_run.begin_assignment(root, project, accepted)
        expected = {**dict.fromkeys([12, 13], 'PR1-02'), **dict.fromkeys(range(16, 23), 'PR1-03'),
                    **dict.fromkeys(range(24, 29), 'PR1-04')}
        assert set(guide['scenes']) == {f'S{index:02}' for index in expected}
        assert guide['edits'] == {}
        for index in range(12, 29):
            part = read_yaml(log.parents[1] / f'storyboard/parts/S{index:02}.yaml')
            if index in expected:
                assert part['status'] == 'invalid'
                assert expected[index] in part['validation_error']
                assert 'Đổi shot trong storyboard' in part['validation_error']
                assert 'Giữ lời đọc và dùng hình phù hợp, không sinh hình mới.' in part['validation_error']
            else:
                assert part['status'] == 'ok'
        conference_run.finish_assignment(root, accepted)
        assert decision.next_action(root, project.name).step == 'product_review'

        # Only a related issue recurs in the new round.
        write_yaml_atomic(log, {'rounds': [latest, {**latest, 'round': 6, 'issues': [latest['issues'][1]]}]})
        assert decision.next_action(root, project.name).step == 'conference_followup'
        _run_next(root, project)
        followup = doctor_questions.open_question(root, project.name)
        assert followup['fingerprint'] == question['fingerprint']
        assert [item['code'] for item in followup['context']] == ['PR1-03']
        assert not incidents.open_tickets(root)
        doctor_questions.answer(root, project.name, followup['id'], option_id='drop')
        _run_next(root, project)
        reviewed = read_yaml(log)['rounds'][-1]
        assert reviewed['issue_statuses'] == {'PR1-03': 'resolved'}
        assert not reviewed['issues']
        assert decision.next_action(root, project.name).step == 'product_review'


def test_scope_without_scene_asks_for_clarification(product_case):
    root, project, log, _ = product_case
    data = read_yaml(log)
    data['rounds'][-1]['issues'] = [{**data['rounds'][-1]['issues'][0], 'at': '04:18'}]
    write_yaml_atomic(log, data)
    _run_next(root, project)
    question = doctor_questions.open_question(root, project.name)
    doctor_questions.answer(root, project.name, question['id'], option_id=question['options'][0]['id'])
    _run_next(root, project)
    clarification = doctor_questions.open_question(root, project.name)
    assert clarification['id'] != question['id']
    assert clarification['fingerprint'] == question['fingerprint']
    assert clarification['allow_free_text']
    assert not incidents.open_tickets(root)
    assert read_yaml(log.parents[1] / 'storyboard/parts/S12.yaml')['status'] == 'ok'
    doctor_questions.answer(root, project.name, clarification['id'], text='S12. Đổi bố cục shot.')
    _run_next(root, project)
    assert decision.next_action(root, project.name).role == 'storyboard_director'
    assert read_yaml(log.parents[1] / 'storyboard/parts/S12.yaml')['status'] == 'invalid'


@pytest.mark.parametrize('legacy', [False, True])
def test_pyh_002_shared_caption_code_goes_to_dev_and_rebuilds(product_case, legacy, monkeypatch):
    from contextlib import nullcontext

    from healthvideo.workflows import runner

    root, project, log, approval = product_case
    write_yaml_atomic(queue_path(root), {'version': 1, 'entries': [
        {'slug': project.name, 'title': 'Fixture', 'question': 'Q?', 'added': '2026-12-05'},
    ]})
    revision = log.parents[1]
    data = read_yaml(log)
    data['rounds'][-1]['issues'] = [{
        'issue_id': 'PR1-04', 'at': 'S13@01:04', 'criterion': 'am_thanh_phu_de',
        'problem': 'CL01 hiện riêng vế bị phủ định.', 'fix': 'Sửa bộ chia trang phụ đề 9:16.',
        'fixable': False, 'blocking_safety': True,
    }]
    write_yaml_atomic(log, data)
    product_rounds = [{'event_id': f'legacy:{index}', 'evidence': {'passed': False, 'issues': data['rounds'][-1]['issues']}}
                      for index in range(2)]
    write_yaml_atomic(revision / review_budget.LEDGER, {'version': 1, 'stages': {'product': product_rounds}})
    assert review_budget.review_budget_status(revision, 'product')['exhausted']
    work = _run_next(root, project)
    question = doctor_questions.open_question(root, project.name)
    files = ['video/src/components/captionPaging.ts', 'video/src/components/StyleCaptions.tsx']
    label = 'Lập brief kỹ thuật sửa tầng chia trang phụ đề 9:16 ngoài vùng locked'
    detail = f'Giữ nguyên lời N13. Sửa {files[0]} và {files[1]}, rồi dựng lại CL01 và chấm PR1-04.'
    question['options'][0] = {'id': 'opt_1', 'label': label, 'detail': detail}
    if legacy:
        question['id'] = 'dq-e0a7a9d3c013'
    write_yaml_atomic(doctor_questions.question_path(root, project.name), question)
    doctor_questions.answer(root, project.name, question['id'], option_id='opt_1')
    if legacy:
        fingerprint = work.request.conference_id
        dead_end = {
            **question, 'id': 'dq-17a2d4d2eb09', 'status': 'open', 'answer': None,
            'signature': f'case_conference:{fingerprint}:followup:{question["id"]}',
            'options': [{'id': 'opt_1', 'label': 'Tạm dừng dự án', 'detail': ''}],
        }
        write_yaml_atomic(doctor_questions.question_path(root, project.name), dead_end)
        conference_run._save(root, work, status='question', question={'signature': dead_end['signature']})
        decision.prepare_action(root, project.name)
    else:
        _run_next(root, project)

    ticket, = incidents.open_tickets(root)
    assert ticket['klass'] == 'code_defect' and ticket['slug'] == project.name
    assert all(value in ticket['cause'] for value in ('PR1-04', label, detail))
    assert ticket['files'] == sorted(files)
    assert not doctor_questions.open_question(root, project.name)
    assert decision.next_action(root, project.name).ticket_id == ticket['id']
    approval_before = approval.read_bytes()
    incidents.close_ticket(root, ticket['id'], commit='a145dad')
    if legacy:
        # Reproduce a stop between persisting the ticket and superseding the question.
        write_yaml_atomic(doctor_questions.question_path(root, project.name), dead_end)
    assert decision.prepare_action(root, project.name).step == 'produce'
    assert incidents.production_ticket_retry_pending(root, project.name, ticket['incident_key'])

    calls = []

    def produce(path):
        assert path == project
        assert product_review.rebuild_requested(revision)
        assert not (revision / product_review.PENDING).exists()
        calls.append('CL01')
        rebuilt = revision / 'renders/clips/CL01.mp4'
        rebuilt.parent.mkdir(parents=True, exist_ok=True)
        rebuilt.write_bytes(b'caption pages rebuilt')
        product_review.hold(revision, 'new-frames')

    deps = runner.RunDeps(
        create_project=lambda *_: project, read_state=lambda path: resolve_project_layout(path).manifest.state,
        reject_note=lambda _: None, python_steps={'produce': produce}, changed_code_paths=lambda _: [],
        visual_review_pending=lambda _: False,
    )
    with monkeypatch.context() as locked:
        locked.setattr(product_review, '_try_product_state_writer', lambda _: nullcontext(False))
        assert not runner.run_queue(root, deps, once=True).blocked
        assert not calls
        assert incidents.production_ticket_retry_pending(root, project.name, ticket['incident_key'])
    runner.run_queue(root, deps, once=True)
    assert calls == ['CL01']
    action = decision.next_action(root, project.name)
    assert (action.step, action.role) == ('product_review', 'product_critic')
    assert 'PR1-04' in conference_run.review_note(
        conference_run.pending(root, resolve_project_layout(project), decision._company()),
    )

    def review(*_, step, review_correction, **kwargs):
        assert step == 'product_review'
        assert 'PR1-04' in review_correction
        assert not review_budget.review_budget_status(revision, 'product')['exhausted']
        calls.append('product_review')
        return 'blocked', None, None, {}

    monkeypatch.setattr(runner, '_run_agent_invocation', review)
    runner.run_queue(root, deps, once=True)
    assert calls == ['CL01', 'product_review']
    grant, = review_budget.review_budget_status(revision, 'product')['grants']
    assert grant['grant_id'] == f"doctor:{question['id']}"
    assert incidents.read_ticket(root, ticket['id'])['status'] == 'fixed'
    assert not incidents.production_ticket_retry_pending(root, project.name, ticket['incident_key'])
    assert approval.read_bytes() == approval_before
    assert not doctor_questions.open_question(root, project.name)


def test_scope_dispatches_storyboard_director_and_rebuilds_before_review(tmp_path):
    from healthvideo.agents import AgentResult
    from healthvideo.workflows import runner
    from healthvideo.workflows.produce import _ensure_v2_medical_approval_current
    from tests.workflows.test_product_review import _render
    from tests.workflows.test_runner import _setup_station12_revise_project

    project, revision, _ = _setup_station12_revise_project(tmp_path)
    log = revision / product_review.LOG
    data = read_yaml(log)
    issue = data['rounds'][-1]['issues'][0]
    issue.update(fixable=False, edits=[], fix='Sửa chuyển động trong storyboard của S02.')
    write_yaml_atomic(log, data)
    board_path = revision / BOARD
    board_before = read_yaml(board_path)
    approval = _ensure_v2_medical_approval_current(revision)
    _run_next(tmp_path, project)
    question = doctor_questions.open_question(tmp_path, project.name)
    option = next(opt for opt in question['options'] if opt['action'] == 'request_scope')
    doctor_questions.answer(tmp_path, project.name, question['id'], option_id=option['id'])
    _run_next(tmp_path, project)

    calls = []

    def invoke(slots, prompt, *, role, step, log_dir, **_):
        calls.append((step, role))
        assert (step, role) == ('revise_product', 'storyboard_director')
        assert issue['fix'] in prompt
        board = read_yaml(board_path)
        board['scenes'][1]['anatomy']['motion'] = 'Điều chỉnh nhịp chuyển động.'
        write_yaml_atomic(board_path, board)
        return AgentResult(slots[0].cli, True, False, log_dir / 'revise.log')

    def produce(_):
        calls.append(('produce', None))
        assert (revision / product_review.REBUILD_MARKER).is_file()
        assert not (revision / product_review.PENDING).exists()
        renewed = _ensure_v2_medical_approval_current(revision)
        assert renewed.reviewer == approval.reviewer and renewed.reviewed_at == approval.reviewed_at
        assert all(renewed.artifact_hashes[key] == digest for key, digest in approval.artifact_hashes.items()
                   if key != BOARD)
        board = read_yaml(board_path)
        assert board['scenes'][0] == board_before['scenes'][0]
        assert board['scenes'][1]['narration'] == board_before['scenes'][1]['narration']
        assert board['scenes'][1].get('claim_id') == board_before['scenes'][1].get('claim_id')
        (revision / 'renders/video.mp4').write_bytes(b'rebuilt after storyboard repair')
        _render(project, 2)

    deps = runner.RunDeps(
        create_project=lambda *_: project, read_state=lambda path: resolve_project_layout(path).manifest.state,
        reject_note=lambda _: None, python_steps={'produce': produce}, changed_code_paths=lambda _: [],
        invoke=invoke, visual_review_pending=lambda _: False,
    )
    report = runner.run_queue(tmp_path, deps, once=True)
    assert not report.blocked
    assert calls == [('revise_product', 'storyboard_director'), ('produce', None)]
    action = decision.next_action(tmp_path, project.name)
    assert (action.step, action.role) == ('product_review', 'product_critic')
    assert not incidents.open_tickets(tmp_path)
    assert not (revision / gate_review.VIDEO_APPROVAL_ARTIFACT).exists()


@pytest.mark.parametrize('kind', ['needs_new_visual', 'defect'])
def test_scope_reopens_only_the_assigned_visual(tmp_path, monkeypatch, kind):
    from healthvideo.domain.asset_manifest import load_asset_manifest
    from healthvideo.domain.storyboard import Storyboard
    from tests.test_flux import illustration_record
    from tests.workflows.test_visual_review import _generate, submit

    project = create_v2_project_fixture(tmp_path / 'projects', state=WorkflowState.AWAITING_MEDICAL_REVIEW)
    revision = project / 'revisions/001'
    board = read_yaml(revision / BOARD)
    manifest = revision / 'assets/asset-manifest.yaml'
    assets = read_yaml(manifest)
    records = [illustration_record(), {**illustration_record(), 'path': 'assets/illustrations/other.png'}]
    for scene, record in zip(board['scenes'][:2], records, strict=True):
        scene['visual_assets'] = [{'path': record['path'], 'role': 'whiteboard'}]
    assets['assets'].extend(records)
    write_yaml_atomic(revision / BOARD, board)
    write_yaml_atomic(manifest, assets)
    gate_review.approve_gate(project, GateKind.MEDICAL, reviewer='Fixture', now=datetime.now(UTC))
    args = revision, Storyboard.model_validate(board), load_asset_manifest(manifest)
    index = visual_review.ensure_candidates(*args, generate=_generate)
    submit(revision)
    report_path = revision / visual_review.REPORT
    report = read_yaml(report_path)
    candidates = next(item['candidates'] for item in index['assets'] if item['scenes'] == ['S02'])
    report['inspected_images'].extend(item['path'] for item in candidates)
    report['scenes'].append({
        'scene': 'S02', 'decision': 'select', 'selected': candidates[0]['path'],
        'reason': 'Hình trang trí phù hợp với cảnh.', 'layout_issues': [],
    })
    write_yaml_atomic(report_path, report)
    before = visual_review.ensure_candidates(*args, generate=_generate)
    write_yaml_atomic(revision / product_review.PENDING, {'input_hash': 'test'})
    monkeypatch.setattr(product_review, 'render_hash', lambda _: 'current')
    monkeypatch.setattr(product_review, 'render_is_stale', lambda _: False)
    fix = 'Sinh minh họa từ một góc khác.' if kind == 'defect' else 'Đổi góc nhìn.'
    issue = {'issue_id': 'PR1-01', 'at': 'S01@00:02', 'criterion': 'hinh_khop_loi', 'kind': kind,
             'problem': 'Hình trang trí lặp ở phần mở.', 'fix': fix, 'fixable': False}
    write_yaml_atomic(revision / product_review.LOG, {'rounds': [
        {'round': 1, 'render_sha256': 'current', 'passed': False, 'issues': [issue]},
    ]})

    if kind == 'needs_new_visual':
        def collect(_root, _project, work, _company, _invoke):
            return cc.ConferenceRecord(
                conference_id=work.request.conference_id,
                positions=[cc.Position(role=role, proposal='Kiểm tra S01.') for role in work.request.roles],
                decision=cc.Decision(
                    kind='ask_doctor', question='Bác sĩ có muốn mở phạm vi sửa S01?',
                    options=[
                        cc.DecisionOption(label='Mở phạm vi có kiểm soát', effect='Mở lại cảnh S01.'),
                        cc.DecisionOption(label='Tạm dừng dự án', effect='Chờ xem lại bản dựng.'),
                    ],
                ),
            )

        monkeypatch.setattr(conference_run, '_collect', collect)
    work = _run_next(tmp_path, project)
    question = doctor_questions.open_question(tmp_path, project.name)
    opt = next(opt for opt in question['options'] if opt['action'] == 'request_scope')
    doctor_questions.answer(tmp_path, project.name, question['id'], option_id=opt['id'], text='Giữ chủ đề hình cũ.')
    _run_next(tmp_path, project)
    assert not incidents.open_tickets(tmp_path)
    assert not doctor_questions.open_question(tmp_path, project.name)
    after = read_yaml(revision / visual_review.CANDIDATES)
    old, new = ({item['scenes'][0]: item for item in index['assets']} for index in (before, after))
    assert new['S02'] == old['S02']
    assert new['S01']['round'] == old['S01']['round'] + 1
    assert not new['S01']['candidates']
    assert fix in new['S01']['prompt']
    assert 'Giữ chủ đề hình cũ.' in new['S01']['prompt']
    assert (revision / product_review.REBUILD_MARKER).is_file()
    saved = holds.read(holds.path_for(tmp_path, project.name), 'conferences')
    assert saved[work.request.conference_id]['status'] == 'review'


def test_group_with_safety_issue_does_not_offer_drop(product_case):
    root, project, log, _ = product_case
    data = read_yaml(log)
    data['rounds'][-1]['issues'][1]['blocking_safety'] = True
    write_yaml_atomic(log, data)
    _run_next(root, project)
    question = doctor_questions.open_question(root, project.name)
    assert len(question['context']) == 3
    assert [option['action'] for option in question['options']] == ['request_scope', 'pause']


def test_capable_product_roles_convene_and_resume_concrete_question(product_case, monkeypatch):
    root, project, _, approval = product_case
    approval.unlink()
    company = decision._company()
    work = conference_run.pending(root, resolve_project_layout(project), company)
    roles_called = []
    opts = [
        {'label': 'Mở phạm vi có kiểm soát để tách shot hành động và bổ sung minh họa ở tất cả các cảnh',
         'effect': 'Mở lại storyboard qua điều phối viên.'},
        {'label': 'Bỏ issue này', 'effect': 'Chấp thuận giữ bản hiện tại.'},
        {'label': 'Tạm dừng dự án', 'effect': 'Xem lại bản dựng.'},
    ]

    def invoke(_, __, *, role, **_kwargs):
        from healthvideo.agents import AgentResult

        roles_called.append(role)
        folder = work.output_dir(project)
        if role == 'coordinator_senior':
            write_yaml_atomic(folder / 'record.yaml', {
                'conference_id': work.request.conference_id,
                'positions': [read_yaml(folder / f'position-{owner}.yaml') for owner in work.request.roles],
                'decision': {'kind': 'ask_doctor', 'question': 'Bác sĩ muốn xử lý thế nào?',
                             'options': opts, 'recommended': opts[0]},
            })
        else:
            write_yaml_atomic(folder / f'position-{role}.yaml', {'role': role, 'proposal': 'Sửa đúng cảnh.'})
        return AgentResult('agy', True, False, folder / 'invoke.log')

    def interrupted(*_args, **_kwargs):
        raise OSError('Dừng trước khi ghi câu hỏi.')

    with monkeypatch.context() as patch:
        patch.setattr(conference_run, '_open_question', interrupted)
        with pytest.raises(OSError, match='Dừng trước'):
            _run_next(root, project, invoke)
    assert roles_called == [*work.request.roles, 'coordinator_senior']
    saved = holds.read(holds.path_for(root, project.name), 'conferences')
    assert saved[work.request.conference_id]['status'] == 'interrupted'
    _run_next(root, project)
    question = doctor_questions.open_question(root, project.name)
    assert question['allow_free_text']
    assert [option['detail'] for option in question['options']] == [opt['effect'] for opt in opts]
    assert len(question['options'][0]['label']) <= 72
    assert question['options'][0]['action'] == 'request_scope'
