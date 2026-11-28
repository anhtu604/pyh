"""Decision cards preserve doctor control at both gates."""

from copy import deepcopy
from datetime import UTC, datetime

import pytest

from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.workflows import product_review as pr
from healthvideo.workflows import script_review as sr
from tests.helpers import advance_v2_project_to_video_review, create_v2_project_fixture


def at_gate(tmp_path, gate):
    project = create_v2_project_fixture(tmp_path / 'projects')
    if gate == 'video':
        advance_v2_project_to_video_review(project, now=datetime(2026, 11, 8, tzinfo=UTC))
    else:
        data = read_yaml(project / 'project.yaml')
        write_yaml_atomic(project / 'project.yaml', data | {'state': 'awaiting_medical_review'})
    return project


def decision(where='N14', id='D1'):
    return {'id': id, 'where': where, 'question': 'Chọn cách nói?',
            'why_hard': 'Bác sĩ đã dặn phải hỏi.', 'options': [
                {'id': 'a', 'label': 'Giữ nguyên', 'effect': 'Không đổi', 'keep': True},
                {'id': 'b', 'label': 'Nói rõ hơn', 'effect': 'Thêm câu', 'recommended': True},
            ]}


@pytest.mark.parametrize('gate', ['medical', 'video'])
def test_card_key_points_use_current_revision_text(tmp_path, gate):
    from healthvideo.workflows.decision_card import card

    project = at_gate(tmp_path, gate)
    rev = project / 'revisions/001'
    module = sr if gate == 'medical' else pr
    points = [{'where': where, 'claim_id': None, 'point': 'Điểm cần xem.',
               'risk': 'Dễ hiểu nhầm.'} for where in ['N01', 'N99']]
    write_yaml_atomic(rev / module.LOG, {'rounds': [
        {'key_points': [{**points[0], 'point': 'Điểm cũ.'}]},
        {'key_points': points}, {'key_points': []}, {},
    ]})
    write_yaml_atomic(rev / 'script/script.yaml', {
        'lines': [{'id': 'N01', 'text': 'Nội dung hiện tại.'}],
    })
    result = card(project)
    expected = [{**points[0], 'line_text': 'Nội dung hiện tại.'},
                {**points[1], 'line_text': None}]
    assert result['key_points'] == (expected if gate == 'medical' else [])


def report(project, *, gate='medical', decisions=None, preserve_script=False):
    module = sr if gate == 'medical' else pr
    rev = project / 'revisions/001'
    write_yaml_atomic(rev / module.REPORT, {
        'scores': dict.fromkeys(module.CRITERIA, 8), 'summary': 'Đã kiểm',
        'checked': ['Đối chiếu ledger'], 'decisions': decisions or [],
    })
    if gate == 'medical':
        if not preserve_script:
            write_yaml_atomic(rev / 'script/script.yaml', {'lines': [{'id': 'N14'}]})
        return sr.record_review(project, sr.script_hash(project))
    path = rev / pr.RENDER_MANIFEST
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"render": 1}', encoding='utf-8')
    return pr.record_review(project, pr.render_hash(project))


@pytest.mark.parametrize('gate', ['medical', 'video'])
def test_old_logs_without_new_fields_still_load(tmp_path, gate):
    from healthvideo.workflows.decision_card import card
    module = sr if gate == 'medical' else pr
    project = at_gate(tmp_path, gate)
    rev = project / 'revisions/001'
    write_yaml_atomic(rev / module.LOG, {'rounds': [{
        'round': 1, 'passed': True, 'summary': 'Cũ', 'issues': [],
        'scores': dict.fromkeys(module.CRITERIA, 8),
    }]})
    assert module.review_view(rev)['summary'] == 'Cũ'
    result = card(project)
    assert result['checked'] == []
    assert result['decisions'] == []
    assert result['key_points'] == []
    assert result['more'] == 0


@pytest.mark.parametrize('gate', ['medical', 'video'])
@pytest.mark.parametrize('keeps', [0, 2])
def test_decision_needs_exactly_one_keep(tmp_path, gate, keeps):
    project = create_v2_project_fixture(tmp_path / 'projects')
    module = sr if gate == 'medical' else pr
    (project / 'revisions/001' / module.LOG).unlink(missing_ok=True)
    item = decision()
    for option in item['options']:
        option['keep'] = keeps == 2
    with pytest.raises(ValueError, match='keep'):
        report(project, gate=gate, decisions=[item])
    assert not (project / 'revisions/001' / module.LOG).exists()


def test_script_where_must_be_real_line(tmp_path):
    project = create_v2_project_fixture(tmp_path / 'projects')
    with pytest.raises(ValueError, match='N99'):
        report(project, decisions=[decision('N99')])


def test_resubmission_starts_new_review_cycle(tmp_path):
    project = create_v2_project_fixture(tmp_path / 'projects')
    (project / 'revisions/001' / sr.LOG).unlink(missing_ok=True)
    for _ in range(sr.MAX_REVIEWS):
        report(project)
    assert sr.next_script_action(project) == 'submit_medical'
    sr.mark_submitted(project / 'revisions/001')
    # An unchanged resubmission keeps its pass (edits are covered in test_script_review).
    assert sr.next_script_action(project) == 'submit_medical'
    assert sr.review_view(project / 'revisions/001')['round'] == sr.MAX_REVIEWS


@pytest.mark.parametrize('gate', ['medical', 'video'])
def test_card_caps_five_and_counts_more(tmp_path, gate):
    from healthvideo.workflows.decision_card import card
    project = at_gate(tmp_path, gate)
    report(project, gate=gate, decisions=[decision(id=f'D{i}') for i in range(1, 8)])
    result = card(project)
    assert result['gate'] == gate and result['revision'] == '001'
    assert len(result['decisions']) == 5 and result['more'] == 2
    assert result['decisions'][0]['selected'] == 'b'
    assert result['checked'] == ['Đối chiếu ledger']


def test_compose_all_keep_approves():
    from healthvideo.workflows.decision_card import compose
    assert compose({'decisions': [decision()]}, {'D1': 'a'}, '') == (
        'approve', 'D1 (N14) → a: Giữ nguyên')
    assert compose({'decisions': []}, {}, '') == ('approve', '')


def test_compose_non_keep_sends_fix_with_choices():
    from healthvideo.workflows.decision_card import compose
    assert compose({'decisions': [decision()]}, {'D1': 'b'}, '') == (
        'send_fix', 'D1 (N14) → b: Nói rõ hơn')
    assert compose({'decisions': []}, {}, 'Ý khác')[0] == 'send_fix'


@pytest.mark.parametrize('choices', [{}, {'D1': 'bad'}, {'D1': 'a', 'D2': 'b'}])
def test_compose_refuses_invalid_or_missing_choices(choices):
    from healthvideo.workflows.decision_card import compose
    with pytest.raises(ValueError):
        compose({'decisions': [decision()]}, choices, '')


@pytest.mark.parametrize('change', ['duplicate_decision', 'duplicate_option', 'recommendations', 'one_option'])
def test_decision_ids_options_and_recommendation_are_validated(tmp_path, change):
    project = create_v2_project_fixture(tmp_path / 'projects')
    item = decision()
    items = [item]
    if change == 'duplicate_decision':
        items.append(deepcopy(item))
    elif change == 'duplicate_option':
        item['options'][1]['id'] = 'a'
    elif change == 'recommendations':
        item['options'][0]['recommended'] = True
    else:
        item['options'].pop()
    with pytest.raises(ValueError):
        report(project, decisions=items)


@pytest.mark.parametrize('gate', ['medical', 'video'])
def test_excess_decisions_require_bounded_rewrite(tmp_path, gate):
    project = create_v2_project_fixture(tmp_path / 'projects')
    (project / 'revisions/001' / (sr.LOG if gate == 'medical' else pr.LOG)).unlink(missing_ok=True)
    total = sr.MAX_REVIEWS * sr.MAX_CYCLES if gate == 'medical' else 3
    for attempt in range(total):
        if gate == 'medical':
            write_yaml_atomic(project / 'revisions/001/script/script.yaml', {
                'lines': [{'id': 'N14', 'text': f'Writer sửa lần {attempt}'}],
            })
            assert sr.next_script_action(project) == 'script_review'
            if attempt:
                # Difficult decisions alone never authorize rewriting accepted narration.
                with pytest.raises(ValueError, match='scope'):
                    report(project, decisions=[decision(id=f'D{i}') for i in range(7)],
                           preserve_script=True)
                return
            entry = report(project, decisions=[decision(id=f'D{i}') for i in range(7)],
                           preserve_script=True)
        else:
            entry = report(project, gate=gate, decisions=[decision(id=f'D{i}') for i in range(7)])
        assert not entry['passed']
        if gate == 'medical':
            if attempt == total - 1:
                with pytest.raises(ValueError, match='Trạm 07'):
                    sr.next_script_action(project)
            else:
                assert sr.next_script_action(project) == 'draft'
        else:
            if entry['round'] >= pr.MAX_REVIEWS:
                with pytest.raises(ValueError, match='Trạm 12'):
                    pr.next_product_action(project)
            else:
                assert pr.next_product_action(project) == 'revise_product'
    assert read_yaml(project / 'revisions/001' / (sr.LOG if gate == 'medical' else pr.LOG))


def test_medical_other_note_must_name_a_line_or_scene():
    from healthvideo.workflows.decision_card import compose

    # 2026-11-28: a note without IDs ("Anh Tu Vuong Dinh", autofilled) looped the factory 5 times.
    with pytest.raises(ValueError, match='ID dòng/cảnh'):
        compose({'gate': 'medical', 'decisions': []}, {}, 'Anh Tu Vuong Dinh')
    assert compose({'gate': 'medical', 'decisions': []}, {}, 'N12: bỏ câu này')[0] == 'send_fix'


def test_decision_card_validates_real_revision_ids(tmp_path):
    from healthvideo.workflows.decision_card import card, compose

    project = at_gate(tmp_path, 'medical')
    loaded_card = card(project)
    assert loaded_card is not None
    expected_lines = [line['id'] for line in read_yaml(project / 'revisions/001/script/script.yaml')['lines']]
    expected_scenes = [scene['id'] for scene in read_yaml(project / 'revisions/001/storyboard/storyboard.yaml')['scenes']]
    assert [item['id'] for item in loaded_card['line_ids']] == expected_lines
    assert [item['id'] for item in loaded_card['scene_ids']] == expected_scenes
    assert loaded_card['line_ids'][0]['excerpt']
    assert loaded_card['scene_ids'][0]['excerpt']

    with pytest.raises(ValueError, match='L99'):
        compose(loaded_card, {}, 'L99: không tồn tại')
    with pytest.raises(ValueError, match='S99'):
        compose(loaded_card, {}, 'Sửa', scene_ids=['S99'])
    with pytest.raises(ValueError, match='ID dòng/cảnh'):
        compose(loaded_card, {}, 'Ý chung không có vị trí')

    kind, note = compose(loaded_card, {}, 'Đổi câu này', line_ids=['L01'])
    assert kind == 'send_fix'
    assert 'L01' in note
