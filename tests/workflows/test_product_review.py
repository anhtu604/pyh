"""Product critic scores the final cut; fixable faults are fixed and re-rendered before the doctor."""

import json
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from healthvideo.agents import AgentResult
from healthvideo.company import ModelSlot, load_company
from healthvideo.domain.gate_review import GateKind
from healthvideo.domain.project_v2 import ProjectManifestV2, WorkflowState
from healthvideo.domain.queue import QueueEntry
from healthvideo.domain.state_graph import TransitionContext, transition_v2
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.storage.queue import add_to_queue
from healthvideo.workflows import product_review as pr
from healthvideo.workflows.factory_standards import (
    STYLE_SPEC_FILE,
    pin_standards,
    style_a_active,
)
from healthvideo.workflows.gate_review import approve_gate
from healthvideo.workflows.produce import submit_video
from healthvideo.workflows.runner import RunDeps, run_queue
from tests.helpers import (
    create_v2_project_fixture,
    legacy_doctor_question,
    read_hold_yaml,
    write_hold_yaml,
)

SLUG = 'muoi-va-huyet-ap-v2'
REV = Path('revisions/001')


def _render(project: Path, version: int) -> None:
    path = project / REV / pr.RENDER_MANIFEST
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({'version': version}), encoding='utf-8')
    pr.hold(project / REV, f'{version:064}')


def _project(root: Path) -> Path:
    project = create_v2_project_fixture(root / 'projects')
    _render(project, 1)
    return project


def _repair_board(project: Path, version: int) -> None:
    """Stand in for a real repair: FX.19 never grades an unchanged storyboard twice."""
    path = project / REV / 'storyboard/storyboard.yaml'
    board = read_yaml(path)
    board['scenes'][0]['on_screen_text'] = f'Sửa lần {version}'
    write_yaml_atomic(path, board)


def _report(project: Path, score: int = 8, *, fixable: bool = True, **changes) -> None:
    issues = [] if score >= pr.PASS_SCORE else [{
        'at': 'S02', 'criterion': key, 'problem': 'Nhãn bị cắt.', 'fix': 'Thu nhỏ nhãn.',
        'fixable': fixable,
    } for key in pr.CRITERIA]
    write_yaml_atomic(project / REV / pr.REPORT, {
        'scores': dict.fromkeys(pr.CRITERIA, score), 'summary': 'Nhận xét.', 'issues': issues,
        **changes,
    })


def _review(project: Path, score: int, **kwargs) -> dict:
    _report(project, score, **kwargs)
    from healthvideo.workflows import review_budget

    revision = project / 'revisions/001'
    if review_budget.enabled(revision):
        event = str(review_budget.review_budget_status(revision, 'product')['used'])
        review_budget.consume_review_budget(revision, 'product', event)
        review_budget.finish_attempt(revision, 'product', event, outcome='reported', detail='Fixture',
                                     report=revision / pr.REPORT)
    return pr.record_review(project, pr.render_hash(project))


@pytest.mark.parametrize('field', ['summary', 'overall', 'checked', 'problem', 'fix'])
def test_corrupt_product_review_is_not_logged(tmp_path, field):
    project = _project(tmp_path)
    log = project / REV / pr.LOG
    before = log.read_bytes() if log.exists() else None
    bad = 'Kh?ng c? issue m? c?n x? l? trong v?ng n?y.'
    changes = {field: [bad] if field == 'checked' else bad}
    if field in {'problem', 'fix'}:
        changes = {'issues': [{'at': 'S02', 'criterion': 'hinh_ro', 'fixable': True,
                               'problem': 'Nhận xét.', 'fix': 'Sửa nhãn.', field: bad}]}
    _report(project, **changes)
    with pytest.raises(ValueError, match=r'văn bản bị mất dấu \(mã hóa\)'):
        pr.record_review(project, pr.render_hash(project))
    assert (log.read_bytes() if log.exists() else None) == before
    assert (project / REV / pr.REPORT).is_file()


def test_product_utf8_review_and_question_are_preserved(tmp_path):
    project = _project(tmp_path)
    text = 'Vì sao? Không có vấn đề cần xử lý. https://example.org/a?b=c'
    _report(project, summary=text, overall=text, checked=[text])
    pr.record_review(project, pr.render_hash(project))
    saved = read_yaml(project / REV / pr.LOG)['rounds'][-1]
    assert saved['summary'] == saved['overall'] == text
    assert saved['checked'] == [text]


@pytest.mark.parametrize('audio_score', [6, 8])
def test_unverified_checks_go_to_doctor_without_blocking(tmp_path, audio_score):
    from healthvideo.workflows import dashboard, review_budget

    project = create_v2_project_fixture(tmp_path / 'projects', state=WorkflowState.AWAITING_MEDICAL_REVIEW)
    rev = project / REV
    write_yaml_atomic(rev / 'workflow/standards.yaml',
                      {'quality_standard': {'profile': 'r5_v1'}})
    approve_gate(project, GateKind.MEDICAL, reviewer='Fixture', now=datetime.now(UTC))
    manifest = ProjectManifestV2.model_validate(read_yaml(project / 'project.yaml'))
    manifest = transition_v2(manifest, WorkflowState.PRODUCTION_IN_PROGRESS, TransitionContext(
        active_revision='001', current_input_hash='2' * 64,
        validated_artifacts=frozenset({'reviews/medical-approval.yaml'})))
    manifest = manifest.model_copy(update={'artifact_hashes': {
        **manifest.artifact_hashes, 'production': '2' * 64}})
    write_yaml_atomic(project / 'project.yaml', manifest.model_dump(mode='json'))
    issue = {'at': '00:42', 'criterion': 'am_thanh_phu_de', 'kind': 'unverified',
             'issue_id': 'PR1-01', 'problem': 'Chưa nghe đoạn ASR lệch.',
             'fix': 'Mở MP4 và nghe từ giây 42.', 'fixable': False}
    scores = {**dict.fromkeys(pr.CRITERIA, 8), 'am_thanh_phu_de': audio_score}
    for version in (1, 2):
        _render(project, version)
        saved = _review(project, 8, issues=[issue], scores=scores)
        assert saved['passed'] is True
        assert saved['scores']['am_thanh_phu_de'] == audio_score
        assert saved['issues'] == []
        assert saved['issue_statuses'] == {}
        assert saved['unverified_checks'] == [issue]
    assert review_budget.review_budget_status(rev, 'product')['repeated_issues'] == []
    assert 'ASR' not in pr.revision_notes(project)
    assert pr.next_product_action(project) == 'submit_video'
    submit_video(project)
    assert dashboard._gate_card_with_style(project)['unverified_checks'] == [issue]


def test_unverified_check_rejects_edits(tmp_path):
    project = _project(tmp_path)
    issue = {'at': '00:42', 'criterion': 'am_thanh_phu_de', 'kind': 'unverified',
             'problem': 'Chưa nghe đoạn ASR lệch.', 'fix': 'Nghe lại.', 'fixable': False,
             'edits': [{'path': 'posts/posts.yaml', 'start_line': 1, 'end_line': 1}]}
    with pytest.raises(ValueError, match='unverified.*edits'):
        _review(project, 8, issues=[issue])


def test_unverified_check_does_not_excuse_confirmed_defect_on_same_criterion(tmp_path):
    project = _project(tmp_path)
    unchecked = {'at': 'S02', 'criterion': 'hinh_ro', 'kind': 'unverified',
                 'problem': 'Chưa xem được ở 720p.', 'fix': 'Mở bản 720p.', 'fixable': False}
    defect = {'at': 'S03', 'criterion': 'hinh_ro', 'problem': 'Nhãn bị cắt.',
              'fix': 'Thu nhỏ nhãn.', 'fixable': True}
    scores = {**dict.fromkeys(pr.CRITERIA, 8), 'hinh_ro': 6}
    assert not _review(project, 8, scores=scores, issues=[unchecked, defect])['passed']
    assert pr.next_product_action(project) == 'revise_product'
    assert 'Thu nhỏ nhãn' in pr.revision_notes(project)
    assert '720p' not in pr.incremental_context(project, writer=True)


def test_new_round_can_classify_legacy_open_issue_as_unverified(tmp_path):
    project = _project(tmp_path)
    issue = {'at': '00:42', 'criterion': 'am_thanh_phu_de', 'issue_id': 'PR1-06',
             'problem': 'Chưa nghe được đoạn ASR lệch.', 'fix': 'Nghe lại đoạn này.',
             'fixable': True}
    scores = {**dict.fromkeys(pr.CRITERIA, 8), 'am_thanh_phu_de': 6}
    _review(project, 8, scores=scores, issues=[issue])
    log_path = project / REV / pr.LOG
    log = read_yaml(log_path)
    log['rounds'][0]['issues'][0].pop('kind')
    write_yaml_atomic(log_path, log)
    _render(project, 2)
    new = _review(project, 8, scores=scores, issues=[{**issue, 'kind': 'unverified', 'fixable': False}])
    old = read_yaml(log_path)['rounds'][0]
    assert 'kind' not in old['issues'][0]
    assert old['issue_statuses'][issue['issue_id']] == 'still_open'
    assert new['passed'] and new['issue_statuses'][issue['issue_id']] == 'resolved'
    assert pr._stuck_context_and_options(new)[0] == []


def test_legacy_product_issue_defaults_to_defect():
    issue = pr.ProductIssue(at='S02', criterion='hinh_ro', problem='Nhãn bị cắt.',
                            fix='Thu nhỏ nhãn.', fixable=True)
    assert issue.kind == 'defect'


def test_new_visual_without_an_approved_flux_recipe_stops_before_editor(tmp_path):
    project = _approved_r5_project(tmp_path)
    _render(project, 1)
    issue = {'at': 'S02', 'criterion': 'nhip_dung', 'kind': 'needs_new_visual',
             'problem': 'Giữ nguyên hình quá lâu.', 'fix': 'Tạo hình mới cho S02.',
             'fixable': False}
    assert _review(project, 8, issues=[issue])['passed'] is False
    with pytest.raises(ValueError, match='needs_new_visual.*S02'):
        pr.next_product_action(project)
    assert not pr.storyboard_repair_issues(project / REV)


def test_new_visual_regenerates_the_approved_decorative_recipe(tmp_path):
    from healthvideo.domain.asset_manifest import load_asset_manifest
    from healthvideo.domain.storyboard import Storyboard
    from healthvideo.workflows import visual_review
    from healthvideo.workflows.produce import _ensure_v2_medical_approval_current
    from tests.test_flux import illustration_record
    from tests.workflows.test_visual_review import _generate, submit

    project = create_v2_project_fixture(tmp_path / 'projects', state=WorkflowState.AWAITING_MEDICAL_REVIEW)
    rev = project / REV
    board_path = rev / 'storyboard/storyboard.yaml'
    manifest_path = rev / 'assets/asset-manifest.yaml'
    board_data = read_yaml(board_path)
    record = illustration_record()
    board_data['scenes'][0]['visual_assets'] = [{'path': record['path'], 'role': 'whiteboard'}]
    write_yaml_atomic(board_path, board_data)
    assets = read_yaml(manifest_path)
    assets['assets'].append(record)
    write_yaml_atomic(manifest_path, assets)
    approve_gate(project, GateKind.MEDICAL, reviewer='Fixture', now=datetime.now(UTC))
    approvals = _ensure_v2_medical_approval_current(rev)
    board = Storyboard.model_validate(board_data)
    asset_manifest = load_asset_manifest(manifest_path)
    visual_review.ensure_candidates(rev, board, asset_manifest, generate=_generate)
    submit(rev)
    first = visual_review.ensure_candidates(rev, board, asset_manifest, generate=_generate)['assets'][0]

    _render(project, 1)
    issue = {'at': 'S01@00:02', 'criterion': 'nhip_dung', 'kind': 'needs_new_visual',
             'problem': 'Hình trang trí lặp ở phần mở.', 'fix': 'Show the bench from a different angle.',
             'fixable': False}
    _review(project, 8, issues=[issue])
    assert pr.next_product_action(project) == 'produce'
    assert pr.next_product_action(project) == 'produce'
    reopened = read_yaml(rev / visual_review.CANDIDATES)['assets'][0]
    assert reopened['scenes'] == ['S01']
    assert reopened['round'] == first['round'] + 1
    assert not reopened['candidates']
    assert issue['fix'] in reopened['prompt']
    next_asset = visual_review.ensure_candidates(rev, board, asset_manifest, generate=_generate)['assets'][0]
    assert {c['path'] for c in first['candidates']}.isdisjoint(c['path'] for c in next_asset['candidates'])
    assert not visual_review.review_complete(rev)
    submit(rev)
    assert not visual_review.review_pending(project)
    visual_review.ensure_candidates(rev, board, asset_manifest, generate=_generate)
    assert visual_review.review_complete(rev)
    assert _ensure_v2_medical_approval_current(rev) == approvals


def test_failed_fixable_review_asks_for_fix_then_new_render_is_reviewed(tmp_path):
    project = _project(tmp_path)
    assert pr.pending(project)
    assert pr.next_product_action(project) == 'product_review'
    assert _review(project, 6)['passed'] is False
    assert not (project / REV / pr.REPORT).is_file()
    assert pr.next_product_action(project) == 'revise_product'
    assert 'S02' in pr.revision_notes(project) and 'Thu nhỏ nhãn.' in pr.revision_notes(project)
    pr.mark_fix_attempted(project)
    _repair_board(project, 2)
    _render(project, 2)
    assert pr.next_product_action(project) == 'product_review'
    assert _review(project, 8)['passed'] is True
    assert pr.next_product_action(project) == 'submit_video'


def test_unchanged_render_returns_to_editor_once_then_opens_technical_ticket(tmp_path, monkeypatch):
    from healthvideo.workflows import doctor_questions, incidents, review_budget

    project = _approved_r5_project(tmp_path)
    _render(project, 1)
    revision = project / REV
    write_yaml_atomic(revision / 'workflow/standards.yaml',
                      {'quality_standard': {'profile': 'r5_v1'}})
    _review(project, 5)
    before = review_budget.review_budget_status(revision, 'product')

    def unexpected_consume(*args, **kwargs):
        pytest.fail('An unchanged render must not consume a product review round')

    monkeypatch.setattr(review_budget, 'consume_review_budget', unexpected_consume)
    log_path = revision / pr.LOG
    log = read_yaml(log_path)
    log['rounds'][-1]['fix_attempted'] = True  # Pre-upgrade logs only persisted a boolean.
    write_yaml_atomic(log_path, log)
    assert pr.next_product_action(project) == 'revise_product'
    notes = pr.revision_notes(project)
    assert 'Lần sửa trước không làm đổi bản dựng' in notes
    assert 'Nhãn bị cắt.' in notes
    assert not incidents.open_tickets(tmp_path)

    pr.mark_fix_attempted(project)
    with pytest.raises(ValueError, match='Hai lần sửa.*không làm đổi bản dựng'):
        pr.next_product_action(project)
    tickets = incidents.open_tickets(tmp_path)
    assert len(tickets) == 1
    assert tickets[0]['station'] == 'revise_product'
    assert tickets[0]['code'] == 'product_repair_unchanged'
    assert doctor_questions.open_question(tmp_path, project.name) is None
    assert review_budget.review_budget_status(revision, 'product') == before


@pytest.mark.parametrize('relative', ['video/src/components/Label.tsx', 'assets/example.png'])
def test_changed_render_input_requires_produce_before_review(tmp_path, relative):
    project = _project(tmp_path)
    source = (tmp_path if relative.startswith('video/') else project / REV) / relative
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(b'before')
    manifest = project / REV / pr.RENDER_MANIFEST
    if relative.startswith('assets/'):
        from healthvideo.storage.files import sha256_file

        manifest.write_text(json.dumps({'asset_sha256': {relative: sha256_file(source)}}),
                            encoding='utf-8')
    kwargs = {}
    if relative.startswith('video/'):
        kwargs['scores'] = {**dict.fromkeys(pr.CRITERIA, 8), 'hinh_ro': 5}
        kwargs['issues'] = [{
            'at': 'S02', 'criterion': 'hinh_ro', 'problem': 'Nhãn bị cắt.',
            'fix': 'Thu nhỏ nhãn.', 'fixable': True,
            'edits': [{'path': relative, 'start_line': 1, 'end_line': 1}],
        }]
    reviewed = _review(project, 5, **kwargs)
    pr.mark_fix_attempted(project)
    source.write_bytes(b'after')
    assert pr.render_hash(project) == reviewed['render_sha256']
    assert pr.render_is_stale(project)
    assert pr.next_product_action(project, create_question=False) == 'produce'


def test_unfixable_faults_stay_held(tmp_path):
    project = _project(tmp_path)
    _review(project, 5, fixable=False)
    with pytest.raises(ValueError, match='Trạm 12 chưa đạt'):
        pr.next_product_action(project)
    assert 'cần bác sĩ mở cổng y khoa' in pr.review_view(project / REV)['issues'][0]['fix']


def test_rounds_are_bounded_and_reset_after_submission(tmp_path):
    from healthvideo.workflows import doctor_questions

    project = _project(tmp_path)
    for version in range(pr.MAX_REVIEWS):
        _render(project, version + 10)
        _review(project, 5)
    assert pr.next_product_action(project, root=tmp_path) == 'retry_auto'
    assert doctor_questions.open_question(tmp_path, project.name) is None
    pr.mark_submitted(project / REV)
    assert not pr.pending(project)
    _repair_board(project, 99)
    _render(project, 99)
    assert pr.next_product_action(project, root=tmp_path) == 'product_review'
    assert pr.review_view(project / REV)['round'] == pr.MAX_REVIEWS


def test_excess_decisions_recheck_after_new_render_and_stay_bounded(tmp_path):
    from tests.workflows.test_decision_card import decision

    project = _project(tmp_path)
    decisions = [decision(id=f'D{i}') for i in range(7)]
    for attempt in range(pr.MAX_REVIEWS):
        _review(project, 8, decisions=decisions)
        if attempt == pr.MAX_REVIEWS - 1:
            with pytest.raises(ValueError, match='Trạm 12 chưa đạt'):
                pr.next_product_action(project)
        else:
            assert pr.next_product_action(project) == 'revise_product'
            pr.mark_fix_attempted(project)
            _repair_board(project, attempt + 2)
            _render(project, attempt + 2)
            assert pr.next_product_action(project) == 'product_review'


@pytest.mark.parametrize(('change', 'message'), [
    ({'scores': {'hinh_ro': 8}}, 'đủ đúng'),
    ({'scores': dict.fromkeys(pr.CRITERIA, 11)}, '1 đến 10'),
    ({'scores': dict.fromkeys(pr.CRITERIA, 5), 'issues': []}, 'thiếu chỗ cần sửa'),
])
def test_invalid_report_is_refused(tmp_path, change, message):
    project = _project(tmp_path)
    _report(project, **change)
    with pytest.raises(ValueError, match=message):
        pr.record_review(project, pr.render_hash(project))
    assert not (project / REV / pr.LOG).exists()


def test_missing_report_and_critic_rerender_are_refused(tmp_path):
    project = _project(tmp_path)
    with pytest.raises(ValueError, match='chưa ghi báo cáo'):
        pr.record_review(project, pr.render_hash(project))
    before = pr.render_hash(project)
    _render(project, 7)
    _report(project)
    with pytest.raises(ValueError, match='không được dựng lại'):
        pr.record_review(project, before)


def _deps(project: Path, state: dict, invoke) -> RunDeps:
    def produce(_project):
        state['renders'] += 1
        _render(project, state['renders'])

    def submit(_project):
        pr.mark_submitted(project / REV)
        state['value'] = WorkflowState.AWAITING_VIDEO_REVIEW

    return RunDeps(
        create_project=lambda *_: None,
        read_state=lambda _project: state['value'],
        reject_note=lambda _project: None,
        python_steps={'produce': produce, 'submit_video': submit},
        changed_code_paths=lambda _root: [],
        invoke=invoke,
        visual_review_pending=lambda _project: False,
    )


def _queue(root: Path) -> Path:
    add_to_queue(root, QueueEntry(slug=SLUG, title='Muối', question='Vì sao?',
                                  added=date(2026, 11, 7)))
    project = create_v2_project_fixture(root / 'projects')
    _render(project, 1)
    return project


def test_run_reviews_fixes_rerenders_then_submits_without_approving(tmp_path):
    project = _queue(tmp_path)
    state = {'value': WorkflowState.PRODUCTION_IN_PROGRESS, 'renders': 1}
    calls: list[tuple[str, str]] = []

    def invoke(agents, prompt, *, cwd, log_dir, **_):
        del cwd
        log_dir.mkdir(parents=True, exist_ok=True)
        reviewing = '(`product_review`)' in prompt
        calls.append((agents[0].model, 'review' if reviewing else 'fix'))
        if reviewing:
            _report(project, 6 if len(calls) == 1 else 8)
        else:
            assert '(`revise_product`)' in prompt
            assert 'Thu nhỏ nhãn.' in prompt
            # FX.19: the fixer must change the product before Station 12 grades it again.
            board_path = project / REV / 'storyboard/storyboard.yaml'
            board = read_yaml(board_path)
            board['scenes'][1]['anatomy']['motion'] = 'Updated S02 motion'
            write_yaml_atomic(board_path, board)
        return AgentResult(agents[0].cli, True, False, log_dir / 'fake.log')

    report = run_queue(tmp_path, _deps(project, state, invoke))

    # Critic (Carbon) remains independent of the fixer (Neon) across both reviews.
    assert calls == [('gemini-4-carbon-medium', 'review'), ('gemini-4-neon-medium', 'fix'), ('gemini-4-carbon-medium', 'review')]
    assert state['renders'] == 2
    assert state['value'] == WorkflowState.AWAITING_VIDEO_REVIEW
    assert report.at_gate == [SLUG]
    assert report.blocked == []
    assert not pr.pending(project)
    rounds = read_yaml(project / REV / pr.LOG)['rounds']
    assert [row['passed'] for row in rounds] == [False, True]


def test_run_queue_does_not_consume_product_budget_after_unchanged_fixes(tmp_path, monkeypatch):
    from healthvideo.workflows import (
        doctor_questions,
        incidents,
        review_budget,
    )

    project = _queue(tmp_path)
    revision = project / REV
    write_yaml_atomic(revision / 'workflow/standards.yaml',
                      {'quality_standard': {'profile': 'r5_v1'}})
    _review(project, 5)
    state = {'value': WorkflowState.PRODUCTION_IN_PROGRESS}
    calls = []

    def invoke(agents, prompt, *, log_dir, step, **_):
        assert step == 'revise_product'
        assert 'Thu nhỏ nhãn.' in prompt
        if calls:
            assert 'Lần sửa trước không làm đổi bản dựng' in prompt
        calls.append(step)
        return AgentResult(agents[0].cli, True, False, log_dir / 'fake.log')

    def unexpected_consume(*args, **kwargs):
        pytest.fail('An unchanged render must not consume a product review round')

    monkeypatch.setattr(review_budget, 'consume_review_budget', unexpected_consume)
    produced = []
    deps = replace(_deps(project, state, invoke), python_steps={'produce': produced.append})
    report = run_queue(tmp_path, deps)
    # FX.19: the first turn that changed nothing returns to its owner before any re-render.
    assert calls == ['revise_product']
    assert produced == []
    assert report.blocked == [project.name]
    blocked = incidents.read_blocked_incident(tmp_path / 'topics/logs' / project.name / 'blocked.txt', '001')
    assert blocked is not None and blocked.code == pr.UNCHANGED_PRODUCT_CODE
    assert incidents.deterministic_owner(blocked)
    assert review_budget.review_budget_status(revision, 'product')['used'] == 1
    rounds = read_yaml(project / REV / pr.LOG)['rounds']
    assert [row['passed'] for row in rounds] == [False]
    assert doctor_questions.open_question(tmp_path, project.name) is None


def test_archived_unchanged_render_is_blocked_before_scoring(tmp_path, monkeypatch):
    from healthvideo.workflows import review_budget

    project = _queue(tmp_path)
    revision = project / REV
    write_yaml_atomic(revision / 'workflow/standards.yaml',
                      {'quality_standard': {'profile': 'r5_v1'}})
    _review(project, 5)
    ledger_before = review_budget.review_budget_status(revision, 'product')['used']
    log_path = revision / pr.LOG
    log = read_yaml(log_path)
    log['submitted'] = len(log['rounds'])
    write_yaml_atomic(log_path, log)

    def unexpected(*args, **kwargs):
        pytest.fail('An archived unchanged render must not reach a critic or reserve a round')

    monkeypatch.setattr(review_budget, 'consume_review_budget', unexpected)
    state = {'value': WorkflowState.PRODUCTION_IN_PROGRESS}
    report = run_queue(tmp_path, _deps(project, state, unexpected), once=True)

    assert report.blocked == [project.name]
    assert review_budget.review_budget_status(revision, 'product')['used'] == ledger_before
    assert len(read_yaml(log_path)['rounds']) == 1


def test_run_blocks_when_critic_writes_no_report(tmp_path):
    project = _queue(tmp_path)
    state = {'value': WorkflowState.PRODUCTION_IN_PROGRESS, 'renders': 1}

    def invoke(agents, prompt, *, cwd, log_dir, **_):
        del prompt, cwd
        log_dir.mkdir(parents=True, exist_ok=True)
        return AgentResult(agents[0].cli, True, False, log_dir / 'fake.log')

    report = run_queue(tmp_path, _deps(project, state, invoke))

    assert report.blocked == [SLUG]
    assert state['value'] == WorkflowState.PRODUCTION_IN_PROGRESS
    blocked = tmp_path / 'topics/logs' / SLUG / 'blocked.txt'
    assert 'duyệt sản phẩm lỗi' in blocked.read_text(encoding='utf-8')


def test_submit_video_moves_held_render_to_the_doctor_gate(tmp_path):
    project = create_v2_project_fixture(tmp_path / 'projects')
    manifest = ProjectManifestV2.model_validate(read_yaml(project / 'project.yaml'))
    context = TransitionContext(active_revision='001', current_input_hash='0' * 64,
                                validated_artifacts=frozenset({
                                    'script/script.yaml', 'storyboard/storyboard.yaml',
                                    'assets/asset-manifest.yaml'}))
    manifest = transition_v2(manifest, WorkflowState.AWAITING_MEDICAL_REVIEW, context)
    write_yaml_atomic(project / 'project.yaml', manifest.model_dump(mode='json'))
    approve_gate(project, GateKind.MEDICAL, reviewer='BS An', now=datetime(2026, 11, 7, tzinfo=UTC))
    manifest = ProjectManifestV2.model_validate(read_yaml(project / 'project.yaml'))
    manifest = transition_v2(manifest, WorkflowState.PRODUCTION_IN_PROGRESS, TransitionContext(
        active_revision='001', current_input_hash='1' * 64,
        validated_artifacts=frozenset({'reviews/medical-approval.yaml'})))
    manifest = manifest.model_copy(update={'artifact_hashes': {
        **manifest.artifact_hashes, 'production': '1' * 64}})
    write_yaml_atomic(project / 'project.yaml', manifest.model_dump(mode='json'))
    _render(project, 1)

    with pytest.raises(ValueError, match='Trạm 12 chưa có'):
        submit_video(project)
    _review(project, 8)
    submit_video(project)

    assert read_yaml(project / 'project.yaml')['state'] == 'awaiting_video_review'
    assert not pr.pending(project)
    with pytest.raises(ValueError, match='production_in_progress'):
        submit_video(project)


def test_role_model_override_picks_the_chain(tmp_path):
    project = _queue(tmp_path)
    state = {'value': WorkflowState.PRODUCTION_IN_PROGRESS, 'renders': 1}
    seen = []
    special = ModelSlot(cli='codex', model='special')

    def invoke(agents, prompt, *, cwd, log_dir, **_):
        del prompt, cwd
        log_dir.mkdir(parents=True, exist_ok=True)
        seen.append(agents[0])
        _report(project, 8)
        return AgentResult(agents[0].cli, True, False, log_dir / 'fake.log')

    company = load_company()
    critic = company.roles['product_critic'].model_copy(update={'models': [special]})
    company = company.model_copy(update={'roles': {**company.roles, 'product_critic': critic}})
    run_queue(tmp_path, replace(_deps(project, state, invoke), company=company))
    assert seen == [special]


def test_pyh_style_criterion_required_for_new_reviews_and_exposed_in_view(tmp_path):
    project = _project(tmp_path)
    spec_path = tmp_path / STYLE_SPEC_FILE
    spec_path.parent.mkdir(parents=True, exist_ok=True)
    spec_path.write_text('# Style A spec\n', encoding='utf-8')
    pin_standards(tmp_path, project)
    assert style_a_active(project / REV) is True
    assert pr.STYLE_CRITERION in pr.CRITERIA
    assert pr.criteria_for_revision(project / REV) == pr.CRITERIA

    _report(project, scores=dict.fromkeys(pr.LEGACY_CRITERIA, 8))
    with pytest.raises(ValueError, match='đủ đúng'):
        pr.record_review(project, pr.render_hash(project))

    _report(
        project,
        scores={**dict.fromkeys(pr.LEGACY_CRITERIA, 8), pr.STYLE_CRITERION: 5},
        issues=[{
            'at': 'S02',
            'criterion': pr.STYLE_CRITERION,
            'problem': 'Chưa dùng mascot Style A.',
            'fix': 'Thêm pose mascot.',
            'fixable': True,
        }],
    )
    failed_entry = pr.record_review(project, pr.render_hash(project))
    assert failed_entry['passed'] is False
    with pytest.raises(ValueError, match='Trạm 12 chưa đạt'):
        pr.require_passed_review(project)

    _render(project, 2)
    _report(project, scores={**dict.fromkeys(pr.LEGACY_CRITERIA, 8), pr.STYLE_CRITERION: 9})
    entry = pr.record_review(project, pr.render_hash(project))
    assert entry['passed'] is True
    style = pr.style_score(project / REV)
    assert style is not None
    assert style['key'] == pr.STYLE_CRITERION
    assert style['score'] == 9
    assert style['passed'] is True
    view = pr.review_view(project / REV)
    assert view['style_score'] == style
    assert any(row['key'] == pr.STYLE_CRITERION and row['score'] == 9 for row in view['scores'])


def test_pre_style_a_revision_does_not_block_gate_on_pyh_style_criterion(tmp_path):
    project = _project(tmp_path)
    assert style_a_active(project / REV) is False
    assert pr.criteria_for_revision(project / REV) == pr.LEGACY_CRITERIA

    # 6 legacy criteria >= 7 pass directly without requiring dung_phong_cach_pyh.
    _report(project, scores=dict.fromkeys(pr.LEGACY_CRITERIA, 8))
    entry_six = pr.record_review(project, pr.render_hash(project))
    assert entry_six['passed'] is True
    pr.require_passed_review(project)
    assert pr.next_product_action(project) == 'submit_video'

    # 7 criteria with low dung_phong_cach_pyh (< 7) stays non-blocking when all 6 legacy >= 7.
    _render(project, 2)
    _report(
        project,
        scores={**dict.fromkeys(pr.LEGACY_CRITERIA, 8), pr.STYLE_CRITERION: 4},
        issues=[{
            'at': 'S01',
            'criterion': pr.STYLE_CRITERION,
            'problem': 'Video cũ không theo mascot Style A.',
            'fix': 'Gợi ý tham khảo cho video mới.',
            'fixable': True,
        }],
    )
    entry_advisory = pr.record_review(project, pr.render_hash(project))
    assert entry_advisory['passed'] is True
    pr.require_passed_review(project)
    assert pr.next_product_action(project) == 'submit_video'
    advisory_style = pr.style_score(project / REV)
    assert advisory_style is not None and advisory_style['score'] == 4 and advisory_style['passed'] is False

    # If a legacy criterion also fails, revision_notes keeps legacy fix notes and hides Style A churn.
    _render(project, 3)
    _report(
        project,
        scores={**dict.fromkeys(pr.LEGACY_CRITERIA, 8), 'hinh_ro': 5, pr.STYLE_CRITERION: 4},
        issues=[
            {
                'at': 'S02',
                'criterion': 'hinh_ro',
                'problem': 'Nhãn bị cắt.',
                'fix': 'Thu nhỏ nhãn.',
                'fixable': True,
            },
            {
                'at': 'S01',
                'criterion': pr.STYLE_CRITERION,
                'problem': 'Thiếu mascot Style A.',
                'fix': 'Dựng lại mascot.',
                'fixable': True,
            },
        ],
    )
    failed_legacy = pr.record_review(project, pr.render_hash(project))
    assert failed_legacy['passed'] is False
    notes = pr.revision_notes(project)
    assert 'Thu nhỏ nhãn.' in notes
    assert 'Dựng lại mascot.' not in notes


def test_run_queue_pre_style_a_passes_gate_and_missing_report_records_retry_reason(tmp_path):
    project = _queue(tmp_path)
    state = {'value': WorkflowState.PRODUCTION_IN_PROGRESS, 'renders': 1}
    prompts: list[str] = []

    def invoke(agents, prompt, *, cwd, log_dir, **_):
        del cwd
        log_dir.mkdir(parents=True, exist_ok=True)
        prompts.append(prompt)
        _report(
            project,
            scores={**dict.fromkeys(pr.LEGACY_CRITERIA, 8), pr.STYLE_CRITERION: 3},
            issues=[{
                'at': 'S01',
                'criterion': pr.STYLE_CRITERION,
                'problem': 'Chưa theo mascot A.',
                'fix': 'Bỏ qua trên video cũ.',
                'fixable': True,
            }],
        )
        return AgentResult(agents[0].cli, True, False, log_dir / 'fake.log')

    report = run_queue(tmp_path, _deps(project, state, invoke))
    assert report.blocked == []
    assert report.at_gate == [SLUG]
    assert state['value'] == WorkflowState.AWAITING_VIDEO_REVIEW
    assert 'TRƯỚC Chuẩn phong cách A' in prompts[0]

    # When Style A is active and critic omits report, concrete missing-file cause lands in both blocked & agent-retry.
    other_root = tmp_path / 'missing-report'
    other_project = _queue(other_root)
    (other_root / STYLE_SPEC_FILE).parent.mkdir(parents=True, exist_ok=True)
    (other_root / STYLE_SPEC_FILE).write_text('# Style A spec\n', encoding='utf-8')
    pin_standards(other_root, other_project)
    other_state = {'value': WorkflowState.PRODUCTION_IN_PROGRESS, 'renders': 1}

    def silent_invoke(agents, prompt, *, cwd, log_dir, **_):
        del cwd
        log_dir.mkdir(parents=True, exist_ok=True)
        assert 'đã ghim Chuẩn phong cách PYH' in prompt
        return AgentResult(agents[0].cli, True, False, log_dir / 'fake.log')

    blocked_report = run_queue(other_root, _deps(other_project, other_state, silent_invoke))
    assert blocked_report.blocked == [SLUG]
    blocked_text = (other_root / 'topics/logs' / SLUG / 'blocked.txt').read_text(encoding='utf-8')
    assert 'reviews/product-review.yaml' in blocked_text
    retry_data = read_hold_yaml(other_root / 'topics/logs' / SLUG / 'agent-retry.yaml')
    assert 'reviews/product-review.yaml' in retry_data['steps']['product_review']['reason']


def test_legacy_pre_r33b_product_review_log_remains_valid_and_viewable(tmp_path):
    project = _project(tmp_path)
    write_yaml_atomic(project / REV / pr.LOG, {
        'version': 1,
        'submitted': 0,
        'rounds': [{
            'round': 1,
            'render_sha256': pr.render_hash(project),
            'passed': True,
            'scores': dict.fromkeys(pr.LEGACY_CRITERIA, 8),
            'summary': 'Bản duyệt cũ trước R3.3b.',
            'issues': [],
            'checked': ['Đã kiểm contact sheet'],
            'decisions': [],
        }],
    })
    pr.require_passed_review(project)
    assert pr.next_product_action(project) == 'submit_video'
    assert pr.style_score(project / REV) is None
    view = pr.review_view(project / REV)
    assert view is not None
    assert view['style_score'] is None
    assert len(view['scores']) == len(pr.LEGACY_CRITERIA)


def _approved_production_project(tmp_path: Path) -> Path:
    from healthvideo.storage.files import canonical_json_hash
    from tests.helpers import write_critic_review_fixture

    project = create_v2_project_fixture(tmp_path / 'projects', state=WorkflowState.AWAITING_MEDICAL_REVIEW)
    rev = project / REV
    write_critic_review_fixture(project)
    approve_gate(project, GateKind.MEDICAL, reviewer='BS An', now=datetime(2026, 11, 7, tzinfo=UTC))
    manifest = ProjectManifestV2.model_validate(read_yaml(project / 'project.yaml'))
    manifest = transition_v2(manifest, WorkflowState.PRODUCTION_IN_PROGRESS, TransitionContext(
        active_revision='001', current_input_hash='1' * 64,
        validated_artifacts=frozenset({'reviews/medical-approval.yaml'})))
    write_yaml_atomic(project / 'project.yaml', manifest.model_dump(mode='json'))
    rev_hash = canonical_json_hash({
        'script': read_yaml(rev / 'script/script.yaml'),
        'storyboard': read_yaml(rev / 'storyboard/storyboard.yaml'),
    })
    write_yaml_atomic(rev / 'posts/shorts-plan.yaml', {
        'schema_version': '1.0',
        'revision_hash': rev_hash,
        'clips': [{
            'id': 'CL01',
            'title': 'Clip test',
            'hook_text': 'Huyết áp và muối',
            'start_scene_id': 'S01',
            'end_scene_id': 'S02',
            'target_seconds': 65,
            'caption': 'Cơ chế ăn mặn [claim:C01]',
            'safety_caveat': 'Theo dõi bác sĩ [claim:C01]',
            'safe_zone_checked': True,
        }],
    })
    _render(project, 1)
    return project


@pytest.mark.parametrize('station', ['product', 'script'])
def test_cp1252_question_mark_rejected_while_urls_allowed(tmp_path, station):
    from healthvideo.workflows import script_review as sr

    project = _project(tmp_path / station)
    rev = project / REV
    if station == 'product':
        module, digest_fn, target_at = pr, pr.render_hash, 'S02'
        fail_criterion = 'hinh_ro'
        extra_issue = {'at': target_at, 'criterion': fail_criterion, 'fixable': True}
    else:
        module, digest_fn, target_at = sr, sr.script_hash, 'L01'
        fail_criterion = 'ca_tinh'
        extra_issue = {'line': target_at, 'criterion': fail_criterion}
    base_scores = dict.fromkeys(module.CRITERIA, 8) | {fail_criterion: 6}
    log_path = rev / module.LOG
    log_path.unlink(missing_ok=True)

    # URL with '?' and normal question mark must pass cleanly.
    write_yaml_atomic(rev / module.REPORT, {
        'scores': base_scores,
        'summary': 'Vì sao cần sửa? Xem https://example.com/watch?v=1 để đối chiếu.',
        'overall': 'Cần sửa theo https://example.org/search?q=men&t=2',
        'checked': ['Đã kiểm https://pubmed.example/123?id=4'],
        'issues': [{
            **extra_issue,
            'problem': 'Chưa rõ ở https://example.com/?tab=a',
            'fix': 'Chỉnh lại? Tham khảo https://example.com/?p=9',
        }],
        'decisions': [{
            'id': 'D1',
            'where': target_at,
            'question': 'Chọn cách viết theo https://example.com/?doc=1?',
            'why_hard': 'Hai nguồn khác nhau ở https://example.com/?ref=2',
            'options': [
                {'id': 'a', 'label': 'Giữ nguyên', 'effect': 'Không đổi', 'keep': True},
                {'id': 'b', 'label': 'Đổi câu', 'effect': 'Rõ hơn', 'recommended': True},
            ],
        }],
    })
    module.record_review(project, digest_fn(project))
    assert log_path.is_file()

    # CP1252 '?' inside Vietnamese words must be rejected in every checked field.
    if station == 'product':
        _render(project, 2)
    else:
        script_path = rev / 'script/script.yaml'
        script = read_yaml(script_path)
        script['lines'][0]['text'] += ' thêm ý.'
        write_yaml_atomic(script_path, script)
    before_bytes = log_path.read_bytes()
    for field, value in [
        ('summary', 'B?n d?ng chưa đạt'),
        ('overall', 'C?n sửa lại'),
        ('checked', ['Ki?m tra chưa đủ']),
        ('problem', 'Nhãn bị c?t mép'),
        ('fix', 'D?i nhãn lên trên'),
        ('decisions', [{
            'id': 'D1',
            'where': target_at,
            'question': 'Ch?n cách viết?',
            'why_hard': 'Lý do rõ.',
            'options': [
                {'id': 'a', 'label': 'Giữ nguyên', 'effect': 'Không đổi', 'keep': True},
                {'id': 'b', 'label': 'Đổi câu', 'effect': 'Rõ hơn', 'recommended': True},
            ],
        }]),
    ]:
        payload = {
            'scores': base_scores,
            'summary': 'Tóm tắt chuẩn UTF-8.',
            'overall': 'Ổn.',
            'checked': ['Đã kiểm'],
            'issues': [{**extra_issue, 'problem': 'Lỗi nhỏ.', 'fix': 'Sửa gọn.'}],
            'decisions': [],
        }
        if field in {'problem', 'fix'}:
            payload['issues'][0][field] = value
        else:
            payload[field] = value
        write_yaml_atomic(rev / module.REPORT, payload)
        with pytest.raises(ValueError, match='utf-8'):
            module.record_review(project, digest_fn(project))
        assert log_path.read_bytes() == before_bytes


def test_surgical_repair_allows_flagged_scene_and_syncs_medical_and_shorts_hashes(tmp_path):
    from healthvideo.workflows.gate_review import MEDICAL_APPROVAL_ARTIFACT
    from healthvideo.workflows.produce import _ensure_v2_medical_approval_current

    project = _approved_production_project(tmp_path)
    rev = project / REV
    (tmp_path / 'video/src/anatomy').mkdir(parents=True)
    (tmp_path / 'video/src/scenes').mkdir(parents=True)
    (tmp_path / 'video/src/anatomy/ArterySection.tsx').write_text('export const Artery = 1;\n', encoding='utf-8')
    (tmp_path / 'video/src/anatomy/Heart.tsx').write_text('export const Heart = 1;\n', encoding='utf-8')
    (tmp_path / 'video/src/anatomy/UnrelatedOrgan.tsx').write_text('export const Other = 1;\n', encoding='utf-8')
    (tmp_path / 'video/src/scenes/OutroScene.tsx').write_text('export const Outro = 1;\n', encoding='utf-8')
    (tmp_path / 'video/src/scenes/SourceCardScene.tsx').write_text('export const Source = 1;\n', encoding='utf-8')

    _report(
        project,
        scores={**dict.fromkeys(pr.CRITERIA, 8), 'nhip_dung': 5},
        issues=[{
            'at': 'S02@00:10-00:20',
            'criterion': 'nhip_dung',
            'problem': 'Nhịp cảnh S02 chậm.',
            'fix': 'Thêm nhịp focus vào S02.',
            'fixable': True,
            'edits': [],
        }],
    )
    entry = pr.record_review(project, pr.render_hash(project))
    assert 'video/src/anatomy/UnrelatedOrgan.tsx' not in entry['snapshot']
    assert 'video/src/anatomy/ArterySection.tsx' in entry['snapshot']
    assert 'S02' in pr.revision_notes(project)
    assert 'narration, claim_id' in pr.revision_notes(project)

    before = pr.repair_files(project)
    approval_before = read_yaml(rev / MEDICAL_APPROVAL_ARTIFACT)

    # Modify S02 non-medical field (beats/motion) + S02 anatomy component + OutroScene.
    sb_path = rev / 'storyboard/storyboard.yaml'
    sb = read_yaml(sb_path)
    sb['scenes'][1]['anatomy']['motion'] = 'Adjusted surgical pacing'
    write_yaml_atomic(sb_path, sb)
    (tmp_path / 'video/src/anatomy/ArterySection.tsx').write_text('export const Artery = 2;\n', encoding='utf-8')
    (tmp_path / 'video/src/scenes/OutroScene.tsx').write_text('export const Outro = 2;\n', encoding='utf-8')

    pr.check_repair(project, before)
    pr.finalize_product_repair(project, before)

    approval_after = read_yaml(rev / MEDICAL_APPROVAL_ARTIFACT)
    assert approval_after['artifact_hashes']['storyboard/storyboard.yaml'] != (
        approval_before['artifact_hashes']['storyboard/storyboard.yaml']
    )
    for core_key in ('evidence/ledger.yaml', 'script/script.yaml', 'assets/license-ledger.yaml',
                     'profiles/pronunciation.vi.yaml', 'asset:assets/evidence-r01.svg'):
        assert approval_after['artifact_hashes'][core_key] == approval_before['artifact_hashes'][core_key]

    shorts = read_yaml(rev / 'posts/shorts-plan.yaml')
    assert shorts['revision_hash'] != ''
    sync_log = read_yaml(rev / pr.MEDICAL_HASH_SYNC_LOG)
    assert sync_log['entries'][-1]['changed_artifacts'] == ['storyboard/storyboard.yaml']
    assert 'S02' in sync_log['entries'][-1]['allowed_scenes']
    _ensure_v2_medical_approval_current(rev)


def test_surgical_repair_blocks_medical_fields_unflagged_scenes_and_locked_files(tmp_path):
    project = _approved_production_project(tmp_path)
    rev = project / REV
    (tmp_path / 'video/src/anatomy').mkdir(parents=True)
    (tmp_path / 'video/src/scenes').mkdir(parents=True)
    (tmp_path / 'video/src/anatomy/ArterySection.tsx').write_text('export const Artery = 1;\n', encoding='utf-8')
    (tmp_path / 'video/src/anatomy/Heart.tsx').write_text('export const Heart = 1;\n', encoding='utf-8')
    (tmp_path / 'video/src/scenes/SourceCardScene.tsx').write_text('export const Source = 1;\n', encoding='utf-8')

    _report(
        project,
        scores={**dict.fromkeys(pr.CRITERIA, 8), 'nhip_dung': 5},
        issues=[{
            'at': 'S02',
            'criterion': 'nhip_dung',
            'problem': 'Nhịp chậm.',
            'fix': 'Chỉnh beats ở S02.',
            'fixable': True,
        }],
    )
    pr.record_review(project, pr.render_hash(project))
    before = pr.repair_files(project)

    # 1. Touching locked medical script -> blocked.
    script_path = rev / 'script/script.yaml'
    orig_script = script_path.read_bytes()
    script_path.write_bytes(orig_script + b'\n# tamper\n')
    with pytest.raises(ValueError, match='medical artifact is locked'):
        pr.check_repair(project, before)
    script_path.write_bytes(orig_script)

    # 2. Touching unflagged scene S01 -> blocked.
    sb_path = rev / 'storyboard/storyboard.yaml'
    orig_sb = sb_path.read_bytes()
    sb = read_yaml(sb_path)
    sb['scenes'][0]['evidence_highlight']['quote'] = 'tampered'
    write_yaml_atomic(sb_path, sb)
    with pytest.raises(ValueError, match='Repair scope violation'):
        pr.check_repair(project, before)
    sb_path.write_bytes(orig_sb)

    # 3. Touching medical fields (narration / claim_id) inside allowed scene S02 -> blocked.
    for field, val in [('narration', 'Đổi lời đọc trái phép.'), ('claim_id', 'C99')]:
        sb = read_yaml(sb_path)
        sb['scenes'][1][field] = val
        write_yaml_atomic(sb_path, sb)
        with pytest.raises(ValueError, match='Repair scope violation'):
            pr.check_repair(project, before)
        sb_path.write_bytes(orig_sb)

    # 4. Shared code under video/src/ is excluded from revision checkpoint capture/check_repair
    # (content-agent writes to shared code are policed by agents.enforce_shared_code_guard).
    assert not any(key.startswith('video/src/') for key in before)
    for shared_ts in ('video/src/scenes/SourceCardScene.tsx', 'video/src/anatomy/Heart.tsx'):
        target = tmp_path / shared_ts
        orig_ts = target.read_bytes()
        target.write_text('export const ConcurrentCommit = 1;\n', encoding='utf-8')
        pr.check_repair(project, before)
        target.write_bytes(orig_ts)

    new_file = tmp_path / 'video/src/scenes/ExtraScene.tsx'
    new_file.write_text('export const Extra = 1;\n', encoding='utf-8')
    pr.check_repair(project, before)
    new_file.unlink()


def test_runner_revise_product_syncs_medical_approval_before_produce(tmp_path):
    from healthvideo.workflows.produce import _ensure_v2_medical_approval_current

    add_to_queue(tmp_path, QueueEntry(slug=SLUG, title='Muối', question='Vì sao?',
                                      added=date(2026, 11, 7)))
    project = _approved_production_project(tmp_path)
    rev = project / REV
    state = {'value': WorkflowState.PRODUCTION_IN_PROGRESS, 'renders': 1}
    checked_approval: list[bool] = []

    def produce(proj):
        _ensure_v2_medical_approval_current(proj / REV)
        checked_approval.append(True)
        state['renders'] += 1
        _render(proj, state['renders'])

    def submit(_proj):
        pr.mark_submitted(rev)
        state['value'] = WorkflowState.AWAITING_VIDEO_REVIEW

    def invoke(agents, prompt, *, cwd, log_dir, step, **_):
        del cwd
        log_dir.mkdir(parents=True, exist_ok=True)
        if step == 'product_review':
            _report(
                project,
                scores=dict.fromkeys(pr.CRITERIA, 8) if state['renders'] > 1
                else {**dict.fromkeys(pr.CRITERIA, 8), 'nhip_dung': 5},
                issues=[] if state['renders'] > 1 else [{
                    'at': 'S02',
                    'criterion': 'nhip_dung',
                    'problem': 'Nhịp chậm.',
                    'fix': 'Đổi motion S02.',
                    'fixable': True,
                }],
            )
        elif step == 'revise_product':
            assert 'S02' in prompt
            sb_path = rev / 'storyboard/storyboard.yaml'
            sb = read_yaml(sb_path)
            sb['scenes'][1]['anatomy']['motion'] = 'Updated by revise_product'
            write_yaml_atomic(sb_path, sb)
        return AgentResult(agents[0].cli, True, False, log_dir / 'fake.log')

    deps = RunDeps(
        create_project=lambda *_: None,
        read_state=lambda _p: state['value'],
        reject_note=lambda _p: None,
        python_steps={'produce': produce, 'submit_video': submit},
        changed_code_paths=lambda _r: [],
        invoke=invoke,
        visual_review_pending=lambda _p: False,
    )
    report = run_queue(tmp_path, deps)
    assert report.blocked == []
    assert report.at_gate == [SLUG]
    assert checked_approval == [True]
    assert (rev / pr.MEDICAL_HASH_SYNC_LOG).is_file()


def test_record_review_and_mark_submitted_keep_snapshot_only_on_latest_round(tmp_path):
    project = _project(tmp_path)
    _review(project, 6)
    _render(project, 2)
    _review(project, 6)
    log_data = read_yaml(project / REV / pr.LOG)
    assert len(log_data['rounds']) == 2
    assert 'snapshot' not in log_data['rounds'][0]
    assert 'snapshot' in log_data['rounds'][-1]

    _render(project, 3)
    _review(project, 8)
    pr.mark_submitted(project / REV)
    submitted_log = read_yaml(project / REV / pr.LOG)
    assert len(submitted_log['rounds']) == 3
    assert all('snapshot' not in r for r in submitted_log['rounds'][:-1])
    assert 'snapshot' in submitted_log['rounds'][-1]


def test_stale_render_invalidates_pending_and_requests_produce(tmp_path):
    project = _project(tmp_path)
    manifest_path = project / REV / pr.RENDER_MANIFEST
    manifest_path.write_text(
        json.dumps({'input_hash': 'a' * 64, 'pronunciation_sha256': '0' * 64}),
        encoding='utf-8',
    )
    assert pr.render_is_stale(project) is True
    assert pr.pending(project) is False
    assert pr.next_product_action(project, root=tmp_path) == 'produce'
    assert not (project / REV / pr.PENDING).exists()


def test_surgical_repair_blocks_m64_outro_regression_and_supports_leader_guidance_restore(tmp_path):
    project = _approved_production_project(tmp_path)
    rev = project / REV
    sb_path = rev / 'storyboard/storyboard.yaml'
    sb_orig = read_yaml(sb_path)
    outro_idx = len(sb_orig['scenes']) - 1
    outro_sid = sb_orig['scenes'][outro_idx]['id']

    _report(
        project,
        scores={**dict.fromkeys(pr.CRITERIA, 8), 'nhip_dung': 5},
        issues=[{
            'at': outro_sid,
            'criterion': 'nhip_dung',
            'problem': 'Outro tinh.',
            'fix': 'Chinh outro.',
            'fixable': True,
        }],
    )
    pr.record_review(project, pr.render_hash(project))
    before = pr.repair_files(project)

    # 1. Converting final scene from brand_outro to whiteboard is rejected right away by check_repair.
    bad_sb = read_yaml(sb_path)
    bad_sb['scenes'][outro_idx]['visual'] = 'whiteboard'
    bad_sb['scenes'][outro_idx]['on_screen_text'] = 'Thong tin tong hop'
    bad_sb['scenes'][outro_idx]['visual_assets'] = []
    write_yaml_atomic(sb_path, bad_sb)
    with pytest.raises(ValueError, match='M6.4 final scene must be nonmedical brand_outro'):
        pr.check_repair(project, before)

    # 2. Simulate post-mark_submitted state with leader-guidance.yaml targeting revise_product:
    # restoring outro back to brand_outro succeeds, while tampering narration/script remains blocked.
    pr.mark_submitted(rev)
    logs = tmp_path / 'topics/logs' / project.name
    logs.mkdir(parents=True, exist_ok=True)
    write_yaml_atomic(logs / 'leader-guidance.yaml', {
        'revision': '001',
        'role': 'editor',
        'step': 'revise_product',
        'brief': f'Khoi phuc {outro_sid} thanh brand_outro theo M6.4.',
    })
    assert outro_sid in pr.revision_notes(project)

    before_restore = pr.repair_files(project)
    restored_sb = read_yaml(sb_path)
    restored_sb['scenes'][outro_idx]['visual'] = 'brand_outro'
    restored_sb['scenes'][outro_idx]['visual_assets'] = sb_orig['scenes'][outro_idx]['visual_assets']
    write_yaml_atomic(sb_path, restored_sb)
    pr.check_repair(project, before_restore)
    pr.finalize_product_repair(project, before_restore)

    tamper_sb = read_yaml(sb_path)
    tamper_sb['scenes'][outro_idx]['narration'] = 'Doi loi ket trai phep'
    write_yaml_atomic(sb_path, tamper_sb)
    with pytest.raises(ValueError, match='Repair scope violation'):
        pr.check_repair(project, before_restore)
    write_yaml_atomic(sb_path, restored_sb)

    script_path = rev / 'script/script.yaml'
    orig_script = script_path.read_bytes()
    script_path.write_bytes(orig_script + b'\n# tamper\n')
    with pytest.raises(ValueError, match='medical artifact is locked'):
        pr.check_repair(project, before_restore)
    script_path.write_bytes(orig_script)


def _approved_r5_project(root):
    from tests.helpers import write_critic_review_fixture

    project = create_v2_project_fixture(root / 'projects', state=WorkflowState.AWAITING_MEDICAL_REVIEW)
    storyboard_path = project / REV / 'storyboard/storyboard.yaml'
    storyboard = read_yaml(storyboard_path)
    storyboard['scenes'][1]['id'] = 'S19'
    write_yaml_atomic(storyboard_path, storyboard)
    write_critic_review_fixture(project)
    approve_gate(project, GateKind.MEDICAL, reviewer='BS An', now=datetime(2026, 11, 28, tzinfo=UTC))
    return project


@pytest.mark.parametrize(('exhausted', 'legacy_hold'), [(False, False), (True, False), (False, True)])
@pytest.mark.usefixtures("fake_factory_wake")
def test_measured_r5_failure_routes_to_scoped_repair_before_first_product_review(tmp_path, exhausted, legacy_hold):
    from healthvideo.workflows import doctor_questions, incidents, repair_service
    from healthvideo.workflows.produce import _ensure_v2_medical_approval_current

    add_to_queue(tmp_path, QueueEntry(slug=SLUG, title='Synthetic fixture',
                                      question='Fixture question?', added=date(2026, 11, 28)))
    project = _approved_r5_project(tmp_path)
    rev = project / REV
    log_dir = tmp_path / 'topics/logs' / project.name
    renders = []
    edits = []

    def read_state(proj):
        return WorkflowState(read_yaml(proj / 'project.yaml')['state'])

    def produce(proj):
        _ensure_v2_medical_approval_current(rev)
        renders.append(read_state(proj))
        if exhausted or len(renders) == 1:
            if len(renders) >= 3:
                message = f'D2 story median {3.5 + len(renders) / 10}s outside (2.5, 3.5)'
                raise incidents.validation_error(
                    'produce', 'r5.presentation', incidents.Target(file='storyboard/storyboard.yaml'),
                    'R5 quality failed (estimated=False):\n'
                    'Scene/shot S19/S19_SH01 frame [0,10601): '
                    f'{message}; owner=storyboard_director',
                    details={'findings': [{'scenes': [], 'global': True, 'rule': 'r5.d2.story.median',
                                           'message': message}]},
                )
            if len(renders) == 2:
                raise incidents.validation_error(
                    'produce', 'r5.presentation',
                    incidents.Target(file='storyboard/storyboard.yaml'),
                    'R5 storyboard contract failed:\n'
                    'Scene S19 shot S19_SH01 frame [211,399): action giữ chỗ máy sinh; owner=storyboard_director\n'
                    'Scene S03 shot S03_SH01 frame [400,599): action giữ chỗ máy sinh; owner=storyboard_director',
                    details={'findings': [
                        {'scenes': ['S19'], 'shot': 'S19_SH01',
                         'rule': 'r5.placeholder_action', 'message': 'action giữ chỗ máy sinh'},
                        {'scenes': ['S03'], 'shot': 'S03_SH01',
                         'rule': 'r5.placeholder_action', 'message': 'action giữ chỗ máy sinh'},
                    ]},
                )
            raise incidents.validation_error(
                'produce', 'r5.presentation',
                incidents.Target(file='storyboard/storyboard.yaml', scene='S19', shot='S19_SH01'),
                'R5 storyboard contract failed:\n'
                'Scene S19 shot S19_SH01 frame [211,399): action giữ chỗ máy sinh; owner=storyboard_director',
                details={'findings': [{'scenes': ['S19'], 'shot': 'S19_SH01',
                                       'rule': 'r5.placeholder_action', 'message': 'action giữ chỗ máy sinh'}]},
            )
        manifest = ProjectManifestV2.model_validate(read_yaml(proj / 'project.yaml'))
        producing = transition_v2(manifest, WorkflowState.PRODUCTION_IN_PROGRESS, TransitionContext(
            active_revision='001', current_input_hash='1' * 64,
            validated_artifacts=frozenset({'reviews/medical-approval.yaml'})))
        write_yaml_atomic(proj / 'project.yaml', producing.model_dump(mode='json'))
        _render(proj, len(renders))

    def invoke(agents, prompt, *, log_dir, step, **_):
        assert step == 'revise_product'
        assert 'S19' in prompt
        path = rev / 'storyboard/storyboard.yaml'
        board = read_yaml(path)
        idx = 2 if edits else 1
        board['scenes'][idx]['anatomy']['motion'] = f'Adjusted pacing pass {len(edits) + 1}'
        write_yaml_atomic(path, board)
        edits.append(board['scenes'][idx]['id'])
        return AgentResult(agents[0].cli, True, False, log_dir / 'fake.log')

    def unexpected_diagnosis(*args, **kwargs):
        pytest.fail('Measured R5 presentation fault should route without a diagnosis agent')

    deps = RunDeps(
        create_project=lambda *_: None, read_state=read_state, reject_note=lambda _: None,
        python_steps={'produce': produce}, changed_code_paths=lambda _: [], invoke=invoke,
        visual_review_pending=lambda _: False,
    )
    assert run_queue(tmp_path, deps, once=True).blocked == [project.name]
    assert not (rev / pr.LOG).exists()
    if legacy_hold:
        detail = (log_dir / 'blocked.txt').read_text(encoding='utf-8')
        reason = repair_service.playbook.normalize_incident_reason(detail)
        write_hold_yaml(log_dir / repair_service.REPORT, {
            'revision': '001', 'attempts': 1, 'phase': 'needs_attention',
            'incident': {'state': WorkflowState.MEDICALLY_APPROVED.value, 'reason': reason},
            'delegation': {'role': 'storyboard_director', 'status': 'awaiting_doctor_reopen'},
        })
        legacy_doctor_question(
            tmp_path, project.name, station='repair', kind='escalation',
            question='Fixture escalation about a previously blocked R5 repair.',
            options=[{'id': 'retry_repair_cycle', 'label': 'Retry'},
                     {'id': 'pause_project', 'label': 'Pause'}],
        )
    for _ in range(2 if exhausted else 1):
        assert repair_service.repair_once(tmp_path, project.name, invoke=unexpected_diagnosis) == 'retry_requested'
        assert doctor_questions.open_question(tmp_path, project.name) is None
        assert read_hold_yaml(log_dir / repair_service.REPORT)['phase'] == 'retry_requested'
        guidance = read_yaml(log_dir / 'leader-guidance.yaml')
        assert guidance['step'] == 'revise_product'
        assert 'S19' in guidance['brief']
        assert run_queue(tmp_path, deps, once=True).blocked == ([project.name] if exhausted else [])

    assert (rev / pr.MEDICAL_HASH_SYNC_LOG).is_file()
    assert read_yaml(rev / pr.MEDICAL_HASH_SYNC_LOG)['entries'][0]['allowed_scenes'] == ['S19']
    assert not (rev / pr.LOG).exists()
    assert not (rev / 'reviews/video-approval.yaml').exists()
    if exhausted:
        # Local visual gap uses 1 attempt; 2nd D2 story median warning releases to produce without opening a dev ticket.
        assert edits == ['S19', 'S03']
        assert renders == [WorkflowState.MEDICALLY_APPROVED] * 3
        assert repair_service.repair_once(tmp_path, project.name, invoke=unexpected_diagnosis) == 'presentation_warning'
        repair_rec = read_hold_yaml(log_dir / repair_service.REPORT)
        assert repair_rec['phase'] == 'retry_requested'
        assert repair_rec.get('presentation_warning_key')
        tickets = list((tmp_path / 'topics/dev-tickets').glob(f'{project.name}-*.yaml'))
        assert tickets == []
        assert repair_service.repair_once(tmp_path, project.name, invoke=unexpected_diagnosis) == 'waiting_retry'
    else:
        assert edits == ['S19']
        assert renders == [WorkflowState.MEDICALLY_APPROVED] * 2
        assert read_state(project) == WorkflowState.PRODUCTION_IN_PROGRESS


@pytest.mark.parametrize('relative', [
    'storyboard/storyboard.yaml', 'script/script.yaml', 'evidence/ledger.yaml',
])
def test_repair_with_guidance_only_rejects_edits_outside_s19(tmp_path, relative):
    project = _approved_r5_project(tmp_path)
    rev = project / REV
    write_yaml_atomic(tmp_path / 'topics/logs' / project.name / 'leader-guidance.yaml', {
        'revision': '001',
        'step': 'revise_product',
        'brief': 'Chỉnh nhịp hình S19.',
    })
    assert not (rev / pr.LOG).exists()
    before = pr.repair_files(project)
    path = rev / relative
    data = read_yaml(path)
    if relative.startswith('storyboard/'):
        data['scenes'][2]['anatomy']['motion'] = 'Change outside S19'
    elif relative.startswith('script/'):
        data['lines'][0]['text'] = 'Changed narration'
    else:
        data['claims'][0]['text_public'] = 'Changed claim'
    write_yaml_atomic(path, data)
    with pytest.raises(ValueError, match='Repair scope violation'):
        pr.check_repair(project, before)


def test_repair_cannot_expand_its_own_leader_guidance(tmp_path):
    project = _approved_r5_project(tmp_path)
    path = tmp_path / 'topics/logs' / project.name / 'leader-guidance.yaml'
    guidance = {'revision': '001', 'step': 'revise_product', 'brief': 'Chỉnh nhịp hình S19.'}
    write_yaml_atomic(path, guidance)
    before = pr.repair_files(project)
    write_yaml_atomic(path, {**guidance, 'brief': 'Chỉnh nhịp hình S19 và S03.'})
    with pytest.raises(ValueError, match='Repair scope violation: leader guidance is read-only'):
        pr.check_repair(project, before)


def test_check_repair_rejects_orphaning_manifest_visual_asset(tmp_path):
    project = _approved_production_project(tmp_path)
    rev = project / REV
    sb_path = rev / 'storyboard/storyboard.yaml'
    sb = read_yaml(sb_path)
    manifest_assets = {a['path'] for a in read_yaml(rev / 'assets/asset-manifest.yaml')['assets']}
    ref_counts: dict[str, int] = {}
    for s in sb['scenes']:
        for ref in s.get('visual_assets') or ():
            ref_counts[ref['path']] = ref_counts.get(ref['path'], 0) + 1
    target_scene, removed_path = next(
        (s, ref['path'])
        for s in sb['scenes']
        for ref in (s.get('visual_assets') or ())
        if ref['path'] in manifest_assets and ref_counts[ref['path']] == 1
    )
    target_sid = target_scene['id']

    _report(
        project,
        scores={**dict.fromkeys(pr.CRITERIA, 8), 'nhip_dung': 5},
        issues=[{
            'at': target_sid,
            'criterion': 'nhip_dung',
            'problem': 'Anh de chu.',
            'fix': 'Chinh bo cuc.',
            'fixable': True,
        }],
    )
    pr.record_review(project, pr.render_hash(project))
    before = pr.repair_files(project)

    edited_sb = read_yaml(sb_path)
    for scene in edited_sb['scenes']:
        if scene['id'] == target_sid:
            scene['visual_assets'] = [
                ref for ref in scene['visual_assets'] if ref['path'] != removed_path
            ]
    write_yaml_atomic(sb_path, edited_sb)

    with pytest.raises(
        ValueError,
        match=f'visual asset is not referenced by storyboard: {removed_path}',
    ):
        pr.check_repair(project, before)


def test_r5_product_twenty_four_resets_keep_reviewed_hash_blocked(tmp_path):
    from healthvideo.workflows import product_review
    from healthvideo.workflows.review_budget import review_budget_status
    project = _project(tmp_path)
    revision = project / 'revisions/001'
    write_yaml_atomic(revision / 'workflow/standards.yaml',
                      {'quality_standard': {'profile': 'r5_v1'}})
    for index in range(3):
        _render(project, index)
        _review(project, 6, issues=[{'at': 'S02', 'criterion': key,
                                  'issue_id': f'{index}-{key}', 'problem': 'Fixture issue',
                                  'fix': 'Fixture repair', 'fixable': True}
                                 for key in pr.CRITERIA])
        product_review.mark_submitted(revision)
    for index in range(24):
        product_review.reset_cycle_for_rebuild(project, reason=f'reset-{index}')
        _render(project, 2)
        with pytest.raises(ValueError, match='Bản dựng chưa đổi'):
            product_review.next_product_action(project, create_question=False)
    assert review_budget_status(revision, 'product')['used'] == 3


@pytest.fixture
def unreviewed_cut_after_exhaustion(tmp_path):
    from healthvideo.workflows import review_budget
    from tests.workflows.test_3d50_video_qa_before_gate import (
        _setup_production_in_progress,
    )

    project = _setup_production_in_progress(tmp_path)
    rev = project / REV
    render_a = pr.render_hash(project)
    write_yaml_atomic(rev / pr.LOG, {'version': 1, 'submitted': 0, 'rounds': [
        {
            'round': number, 'render_sha256': render_a, 'passed': False,
            'summary': 'Chữ bị cắt.',
            'snapshot': {},
            'scores': {**dict.fromkeys(pr.CRITERIA, 8), 'hinh_ro': 6},
            'issues': [{
                'at': 'S01', 'criterion': 'hinh_ro', 'issue_id': f'PR{number}-01',
                'problem': 'Chữ cũ bị cắt.', 'fix': 'Chỉnh nhãn cũ.', 'fixable': True,
            }],
        } for number in range(1, 11)
    ]})
    write_yaml_atomic(rev / review_budget.LEDGER, {'version': 1, 'stages': {}})
    _render(project, 2)
    return project


@pytest.mark.parametrize('submit', [pr.require_passed_review, submit_video])
def test_exhausted_product_gate_rejects_unreviewed_cut(unreviewed_cut_after_exhaustion, submit):
    with pytest.raises(ValueError, match='kiểm định lại bản dựng hiện hành'):
        submit(unreviewed_cut_after_exhaustion)


def test_exhausted_production_does_not_auto_submit_unreviewed_cut(unreviewed_cut_after_exhaustion):
    from healthvideo.storage.project_layout import resolve_project_layout
    from healthvideo.workflows.produce import _production_project

    layout = resolve_project_layout(unreviewed_cut_after_exhaustion)
    project = layout.manifest
    result = _production_project(layout, project, project.artifact_hashes['production'])
    assert result.state is WorkflowState.PRODUCTION_IN_PROGRESS


def test_exhausted_product_routes_unreviewed_cut_to_critic(unreviewed_cut_after_exhaustion):
    project = unreviewed_cut_after_exhaustion
    assert pr.dispatch_review_block_reason(project) is None
    assert pr.next_product_action(project, create_question=False) == 'product_review'
    assert pr.incremental_context(project) == ''


def _record_product_recheck(project, event, **report):
    from healthvideo.workflows import review_budget

    rev = project / REV
    review_budget.consume_review_budget(rev, 'product', event)
    _report(project, **report)
    review_budget.finish_attempt(rev, 'product', event, outcome='reported', detail='Fixture',
                                 report=rev / pr.REPORT)
    return pr.record_review(project, pr.render_hash(project), event_id=event)


@pytest.mark.parametrize('verdict', ['presentation', 'pass', 'blocking', 'broken_render'])
def test_exhausted_product_uses_current_recheck_verdict(unreviewed_cut_after_exhaustion, verdict):
    from healthvideo.workflows import gate_review, review_budget

    project = unreviewed_cut_after_exhaustion
    rev = project / REV
    issue = {
        'at': 'S01', 'criterion': 'hinh_ro', 'issue_id': 'PR11-01',
        'problem': 'Video hỏng.' if verdict == 'broken_render' else 'Tiêu đề mới bị cắt.',
        'fix': 'Chỉnh tiêu đề mới.', 'fixable': True,
        'blocking_safety': verdict == 'blocking',
    }
    scores = {**dict.fromkeys(pr.CRITERIA, 8), 'hinh_ro': 6 if verdict == 'presentation' else 8}
    row = _record_product_recheck(project, 'recheck-b', scores=scores,
                                  issues=[] if verdict == 'pass' else [issue])
    assert row['render_sha256'] == pr.render_hash(project)
    status = review_budget.review_budget_status(rev, 'product')
    assert status['used'] == 10
    assert status['exhausted']
    if verdict in {'blocking', 'broken_render'}:
        with pytest.raises(review_budget.ReviewBudgetExhausted):
            pr.next_product_action(project, create_question=False)
        with pytest.raises(ValueError, match='Trạm 12 chưa đạt'):
            submit_video(project)
    else:
        assert pr.next_product_action(project, create_question=False) == 'submit_video'
        submit_video(project)
        warnings = gate_review.video_qa_warnings(rev)
        assert [w['issue_id'] for w in warnings] == (['PR11-01'] if verdict == 'presentation' else [])


def test_exhausted_product_rechecks_each_new_hash_once(unreviewed_cut_after_exhaustion):
    from healthvideo.workflows import review_budget

    project = unreviewed_cut_after_exhaustion
    rev = project / REV
    for version in (2, 3):
        _render(project, version)
        assert pr.next_product_action(project, create_question=False) == 'product_review'
        _record_product_recheck(project, f'recheck-{version}')
        with pytest.raises(review_budget.ReviewBudgetExhausted):
            review_budget.consume_review_budget(rev, 'product', f'duplicate-{version}')
    assert review_budget.review_budget_status(rev, 'product')['used'] == 10
    _render(project, 2)
    with pytest.raises(review_budget.ReviewBudgetExhausted):
        review_budget.consume_review_budget(rev, 'product', 'recheck-old-hash')


def test_r5_product_result_recovers_after_history_write_failure(tmp_path, monkeypatch):
    from healthvideo.workflows.review_budget import review_budget_status

    project = _project(tmp_path)
    revision = project / REV
    write_yaml_atomic(revision / 'workflow/standards.yaml',
                      {'quality_standard': {'profile': 'r5_v1'}})
    original = pr.write_yaml_atomic

    def fail_history(path, value):
        if path == revision / pr.LOG:
            raise OSError('Fixture interrupted history write')
        return original(path, value)

    monkeypatch.setattr(pr, 'write_yaml_atomic', fail_history)
    with pytest.raises(OSError):
        _review(project, 8)
    monkeypatch.setattr(pr, 'write_yaml_atomic', original)
    assert pr.next_product_action(project, create_question=False) == 'submit_video'
    assert len(read_yaml(revision / pr.LOG)['rounds']) == 1
    assert review_budget_status(revision, 'product')['used'] == 1


def test_scoped_storyboard_repair_ignores_estimate_faults_it_did_not_add(monkeypatch, tmp_path):
    """PYH-002 2026-11-28: a locked scene's +-10% estimate fault must not roll back an S19 fix."""
    from types import SimpleNamespace

    from healthvideo.workflows import product_review as pr

    def fake_validate(project, script, storyboard, manifest):
        lines = [f'Scene {sid} shot X: fault' for sid in sorted(storyboard.bad)]
        if lines:
            raise ValueError('Estimated layout precheck failed:\n' + '\n'.join(lines))

    monkeypatch.setattr(pr, 'validate_estimated_layout', fake_validate)
    monkeypatch.setattr(pr.Storyboard, 'model_validate', staticmethod(lambda data: SimpleNamespace(bad=data['bad'])))
    before = {'bad': {'S10'}}
    pr._check_no_new_layout_errors(tmp_path, None, before, SimpleNamespace(bad={'S10'}), None)
    with pytest.raises(ValueError, match='Scene S19 shot X: fault'):
        pr._check_no_new_layout_errors(tmp_path, None, before, SimpleNamespace(bad={'S10', 'S19'}), None)


@pytest.mark.parametrize(('before_ratio', 'after_ratio', 'regression'), [
    ('2413/5479', '851/5479', False),
    ('851/5479', '820/5000', True),
    ('', '851/5479', True),
])
def test_scoped_storyboard_repair_compares_estimated_d1_ratios(
    monkeypatch, tmp_path, before_ratio, after_ratio, regression,
):
    def layout_errors(project, script, storyboard, manifest):
        return {f'D1 text {storyboard} exceeds 15%'} if storyboard else set()

    monkeypatch.setattr(pr, '_layout_errors', layout_errors)
    monkeypatch.setattr(pr.Storyboard, 'model_validate', staticmethod(lambda data: data['ratio']))
    before = {'ratio': before_ratio}
    if regression:
        with pytest.raises(ValueError, match=f'D1 text {after_ratio} exceeds 15%'):
            pr._check_no_new_layout_errors(tmp_path, None, before, after_ratio, None)
    else:
        pr._check_no_new_layout_errors(tmp_path, None, before, after_ratio, None)


def test_product_review_prompt_and_skill_cover_keyframes_clips_and_honest_audio_boundary():
    repo_root = Path(__file__).resolve().parents[2]
    prompt_text = (repo_root / 'src/healthvideo/prompts/product_review.md').read_text(encoding='utf-8')
    skill_text = (repo_root / '.agents/skills/pyh-product-critic/SKILL.md').read_text(encoding='utf-8')
    for text in (prompt_text, skill_text):
        assert 'keyframes_720p' in text
        assert 'clip_sheets' in text
        assert 'video-qa.json' in text
        assert 'subtitles.vi.srt' in text
        assert 'profiles/pronunciation.vi.yaml' in text
        assert 'am_thanh_phu_de' in text
        assert 'decisions' in text
        assert 'checked' in text


def test_product_state_checkpoint_defers_cooperating_writers_and_preserves_budget_gates(tmp_path):
    """Ticket 02d54af76dcb: product_state_checkpoint blocks busy writers with timeout=0 without deadlock."""
    import os
    import subprocess
    import sys
    import threading
    from datetime import UTC, datetime

    from healthvideo.workflows import doctor_questions, review_budget

    project = _project(tmp_path)
    rev = project / REV
    write_yaml_atomic(rev / 'workflow/standards.yaml', {'quality_standard': {'profile': 'r5_v1'}})
    (rev / 'renders/video.mp4').write_bytes(b'render-v1')
    t_render = int(datetime(2026, 11, 29, tzinfo=UTC).timestamp()) * 1_000_000_000
    t_old = t_render - 600_000_000_000
    for p in (rev / 'renders/video.mp4', rev / pr.RENDER_MANIFEST):
        os.utime(p, ns=(t_render, t_render))
    for rel in ('storyboard/storyboard.yaml', 'script/script.yaml', 'assets/asset-manifest.yaml'):
        p = rev / rel
        if p.is_file():
            os.utime(p, ns=(t_old, t_old))

    q = legacy_doctor_question(
        tmp_path,
        project.name,
        station='12',
        kind='stuck_issue',
        question='Chọn hướng xử lý?',
        context=[{'code': 'PR-01', 'location': 'S02', 'summary': 'Nhịp chậm.'}],
        options=[
            {'id': 'fix_visuals', 'label': 'Sửa hình', 'detail': 'Sửa hình S02.'},
            {'id': 'split_long_scenes', 'label': 'Tách cảnh', 'detail': 'Tách cảnh dài.'},
        ],
        now=datetime(2026, 11, 25, 10, 0, 0, tzinfo=UTC),
    )
    answered = doctor_questions.answer(
        tmp_path,
        project.name,
        q['id'],
        'fix_visuals',
        '',
        now=datetime(2026, 11, 30, 12, 0, 0, tzinfo=UTC),
    )

    pending_path = rev / pr.PENDING
    rebuild_path = rev / pr.REBUILD_MARKER
    applied_path = rev / pr.APPLIED_ANSWERS_FILE
    assert pending_path.is_file()
    assert not rebuild_path.exists()

    with pr.product_state_checkpoint(project):
        # Independent short-named lock file sits alongside review locks without touching them.
        assert (rev / 'reviews/.product-state.preproduction.lock').is_file()
        # Independent review budget lock must not deadlock with product_state_checkpoint.
        review_budget.require_available(rev, 'product')

        # Same-thread cooperating writers defer immediately (timeout=0).
        assert pr.apply_doctor_answer(project, answered) == 'rebuild'
        pr.reset_cycle_for_rebuild(project, question_id=q['id'], reason='busy')
        pr.reconcile_doctor_question(tmp_path, project)
        assert pending_path.is_file()
        assert not rebuild_path.exists()
        assert not applied_path.exists()

        # Cross-thread cooperating writer defers immediately without blocking.
        thread_done = threading.Event()

        def run_thread_writer() -> None:
            pr.reconcile_doctor_question(tmp_path, project)
            pr.apply_doctor_answer(project, answered)
            thread_done.set()

        t = threading.Thread(target=run_thread_writer)
        t.start()
        assert thread_done.wait(timeout=5), 'cooperating thread writer deadlocked'
        t.join(timeout=5)
        assert pending_path.is_file()
        assert not rebuild_path.exists()

        # Cross-process cooperating writer sees busy OS revision_lock (timeout=0) and defers.
        child_code = (
            'import pathlib; '
            'from healthvideo.workflows import product_review as pr; '
            f'pr.reconcile_doctor_question(pathlib.Path({str(tmp_path)!r}), pathlib.Path({str(project)!r}))'
        )
        child_env = {**os.environ, 'PYTHONPATH': str(Path(__file__).resolve().parents[2] / 'src')}
        subprocess.run(
            [sys.executable, '-c', child_code],
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
            env=child_env,
        )
        assert pending_path.is_file()
        assert not rebuild_path.exists()
        assert not applied_path.exists()

    # Once checkpoint exits, reconcile_doctor_question applies the stored answer cleanly
    # (nested reconcile -> apply_doctor_answer -> reset_cycle_for_rebuild does not self-deadlock).
    pr.reconcile_doctor_question(tmp_path, project)
    assert not pending_path.exists()
    assert rebuild_path.is_file()
    assert applied_path.is_file()
    assert q['id'] in read_yaml(applied_path)['question_ids']
    assert pr.rebuild_requested(rev) is True


@pytest.mark.parametrize("layer_id", ["L1", "L2"])
def test_product_review_explainer_binding_allows_anatomy_3d_on_mechanism_layers(
    tmp_path: Path, layer_id: str,
) -> None:
    from healthvideo.domain.storyboard import Storyboard
    from tests.helpers import write_explainer_fixture

    rev = tmp_path / "revisions/001"
    rev.mkdir(parents=True)
    write_explainer_fixture(rev, "C01")
    storyboard = Storyboard.model_validate({
        "title": "Test",
        "scenes": [
            {
                "id": "S03",
                "start_frame": 0,
                "duration_frames": 90,
                "narration": "Test narration",
                "script_line_id": "L03",
                "visual": "anatomy_3d",
                "explainer_layer_id": layer_id,
                "anatomy3d": {
                    "template": "organ_zoom",
                    "organs": ["liver"],
                    "zoom_chain": ["Gan"],
                },
            }
        ],
    })
    pr._validate_storyboard_explainer_bindings(rev, storyboard)


@pytest.mark.parametrize(
    ("visual", "layer_id", "expected_kind"),
    [
        ("anatomy_3d", "L3", "comparison"),
        ("anatomy_3d", "L4", "timelapse"),
        ("comparison", "L1", "anatomy_animation"),
    ],
)
def test_product_review_explainer_binding_rejects_mismatched_visual(
    tmp_path: Path, visual: str, layer_id: str, expected_kind: str,
) -> None:
    from healthvideo.domain.storyboard import Storyboard
    from tests.helpers import write_explainer_fixture

    rev = tmp_path / "revisions/001"
    rev.mkdir(parents=True)
    write_explainer_fixture(rev, "C01")
    scene: dict = {
        "id": "S03",
        "start_frame": 0,
        "duration_frames": 90,
        "narration": "Test narration",
        "script_line_id": "L03",
        "visual": visual,
        "explainer_layer_id": layer_id,
    }
    if visual == "anatomy_3d":
        scene["anatomy3d"] = {
            "template": "organ_zoom",
            "organs": ["liver"],
            "zoom_chain": ["Gan"],
        }
    elif visual == "comparison":
        scene["anatomy"] = {
            "subject": "heart",
            "state": "normal",
            "motion": "Illustrative test motion",
        }
    storyboard = Storyboard.model_validate({"title": "Test", "scenes": [scene]})
    with pytest.raises(
        ValueError,
        match=rf"Scene S03: visual must match explainer layer {layer_id}: {expected_kind}",
    ):
        pr._validate_storyboard_explainer_bindings(rev, storyboard)
