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


@pytest.mark.parametrize('safety', [False, True])
def test_locked_product_conference_routes_related_scenes_without_closing_issues(product_case, safety):
    root, project, log, approval = product_case
    latest = read_yaml(log)['rounds'][-1]
    latest['issues'][0]['blocking_safety'] = safety
    write_yaml_atomic(log, {'rounds': [latest]})
    protected = [approval, log, log.parents[1] / BOARD]
    before = [path.read_bytes() for path in protected]
    work = _run_next(root, project)
    assert [row['issue_id'] for row in work.issues] == ['PR1-02', 'PR1-03', 'PR1-04']
    assert [path.read_bytes() for path in protected] == before
    assert not doctor_questions.open_question(root, project.name)
    assert not incidents.open_tickets(root)

    action = decision.next_action(root, project.name)
    assert (action.kind, action.step, action.role) == ('run', 'revise_product', 'storyboard_director')
    assignment = conference_run.pending(root, resolve_project_layout(project), decision._company())
    guide = conference_run.begin_assignment(root, project, assignment)
    expected = {12, 13, *range(16, 23), *range(24, 29)}
    assert set(guide['scenes']) == {f'S{index:02}' for index in expected}
    for index in range(12, 29):
        part = read_yaml(log.parents[1] / f'storyboard/parts/S{index:02}.yaml')
        assert part['status'] == ('invalid' if index in expected else 'ok')
    conference_run.finish_assignment(root, assignment)
    assert decision.next_action(root, project.name).step == 'product_review'


def test_conference_without_scene_evidence_opens_dev_ticket(product_case):
    root, project, log, _ = product_case
    data = read_yaml(log)
    data['rounds'][-1]['issues'] = [{**data['rounds'][-1]['issues'][0], 'at': '04:18'}]
    write_yaml_atomic(log, data)
    _run_next(root, project)
    assert doctor_questions.open_question(root, project.name) is None
    ticket, = incidents.open_tickets(root)
    assert '04:18' in ticket['cause']
    assert read_yaml(log) == data


@pytest.mark.parametrize('violation', [None, 'old recipe', 'other scene', 'mechanism', 'missing recipe', 'medical file'])
def test_conference_validates_new_flux_recipes_by_scene(violation):
    import yaml

    from tests.test_flux import illustration_record

    manifest = 'assets/asset-manifest.yaml'
    old = {**illustration_record(), 'path': 'assets/illustrations/old.png'}
    new = {**illustration_record(), 'path': 'assets/illustrations/new.png'}
    protected = {'id': 'S03', 'narration': 'Locked narration'}
    scene = {'id': 'S01', 'narration': 'Locked narration', 'visual_assets': [],
             'shots': [{'id': 'S01_SH01', 'kind': 'story', 'component': 'StoryShot', 'asset_paths': []}]}
    updated = {**scene, 'visual_assets': [{'path': new['path'], 'role': 'whiteboard'}],
               'shots': [{**scene['shots'][0], 'asset_paths': [new['path']]}]}
    guide = {'edits': {}, 'scenes': ['S01'], 'illustration_scenes': ['S01'], 'revision': '001'}

    def yaml_bytes(data):
        return yaml.safe_dump(data).encode('utf-8')

    before = {BOARD: yaml_bytes({'scenes': [scene, protected]}),
              manifest: yaml_bytes({'assets': [old]})}
    if violation == 'mechanism':
        updated['shots'][0]['kind'] = 'mechanism'
    after = {
        BOARD: yaml_bytes({'scenes': [updated, {**updated, 'id': 'S03'}
                                     if violation == 'other scene' else protected]}),
        manifest: yaml_bytes({'assets': (
            [{**old, 'seed': old['seed'] + 1}, new] if violation == 'old recipe' else
            [old] if violation == 'missing recipe' else [old, new]
        )}),
    }
    if violation == 'medical file':
        after['script/script.yaml'] = b'changed'
    if violation is None:
        conference_run.check_product_assignment(guide, BOARD, before, after)
    else:
        with pytest.raises(incidents.IncidentError) as exc:
            conference_run.check_product_assignment(guide, BOARD, before, after)
        assert exc.value.incident.code == 'scope.locked'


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
    files = ['video/src/components/captionPaging.ts', 'video/src/components/StyleCaptions.tsx']
    detail = f'Giữ nguyên lời N13. Sửa {files[0]} và {files[1]}, rồi dựng lại CL01 và chấm PR1-04.'
    data['rounds'][-1]['issues'][0]['fix'] = detail
    write_yaml_atomic(log, data)
    if legacy:
        work = conference_run.pending(root, resolve_project_layout(project), decision._company())
        write_yaml_atomic(doctor_questions.question_path(root, project.name), {
            'id': 'dq-caption', 'revision': '001', 'status': 'open', 'station': '12',
            'kind': 'case_conference', 'fingerprint': work.request.conference_id,
            'question': 'Cần sửa phụ đề.', 'options': [{'id': 'pause', 'label': 'Tạm dừng'}],
        })
        decision.prepare_action(root, project.name)
    else:
        _run_next(root, project)

    ticket, = incidents.open_tickets(root)
    assert ticket['klass'] == 'code_defect' and ticket['slug'] == project.name
    assert all(value in ticket['cause'] for value in ('PR1-04', detail))
    assert ticket['files'] == sorted(files)
    assert not doctor_questions.open_question(root, project.name)
    assert decision.next_action(root, project.name).ticket_id == ticket['id']
    approval_before = approval.read_bytes()
    incidents.close_ticket(root, ticket['id'], commit='a145dad')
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
    assert grant['grant_id'] == f"dev:{ticket['id']}"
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
    assert not incidents.open_tickets(tmp_path)
    assert not doctor_questions.open_question(tmp_path, project.name)
    after = read_yaml(revision / visual_review.CANDIDATES)
    old, new = ({item['scenes'][0]: item for item in index['assets']} for index in (before, after))
    assert new['S02'] == old['S02']
    assert new['S01']['round'] == old['S01']['round'] + 1
    assert not new['S01']['candidates']
    assert fix in new['S01']['prompt']
    assert (revision / product_review.REBUILD_MARKER).is_file()
    saved = holds.read(holds.path_for(tmp_path, project.name), 'conferences')
    assert saved[work.request.conference_id]['status'] == 'review'


def test_group_with_safety_issue_does_not_offer_drop(product_case):
    root, project, log, _ = product_case
    data = read_yaml(log)
    data['rounds'][-1]['issues'][1]['blocking_safety'] = True
    write_yaml_atomic(log, data)
    _run_next(root, project)
    assert doctor_questions.open_question(root, project.name) is None
    assert read_yaml(log) == data
    assert decision.next_action(root, project.name).role == 'storyboard_director'



def test_capable_product_roles_convene_and_resume_automatic_routing(product_case, monkeypatch):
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
        patch.setattr(conference_run, '_resolve_work', interrupted)
        with pytest.raises(OSError, match='Dừng trước'):
            _run_next(root, project, invoke)
    assert roles_called == [*work.request.roles, 'coordinator_senior']
    saved = holds.read(holds.path_for(root, project.name), 'conferences')
    assert saved[work.request.conference_id]['status'] == 'interrupted'
    _run_next(root, project)
    assert doctor_questions.open_question(root, project.name) is None
    assert decision.next_action(root, project.name).role == 'storyboard_director'
