"""Reduced PYH-006 revision 001 reproduction from holds.yaml, 2026-12-16."""

from dataclasses import asdict
from datetime import date

import pytest

from healthvideo.agents import AgentResult
from healthvideo.domain.queue import QueueEntry
from healthvideo.storage.files import read_yaml
from healthvideo.storage.project_layout import resolve_project_layout
from healthvideo.workflows import (
    decision,
    holds,
    incidents,
    product_review,
    production_retry,
    runner,
)
from tests.workflows.test_product_review import _approved_production_project


@pytest.fixture
def stopped_production(tmp_path):
    project = _approved_production_project(tmp_path)
    return project, resolve_project_layout(project).manifest.state


@pytest.mark.parametrize('journal_only', [False, True])
def test_pyh006_legacy_produce_hold_dispatches_only_finding_shots(tmp_path, stopped_production, journal_only):
    project, state = stopped_production
    message = ('ScaleChain requires supported scene.anatomy. Dùng StoryShot để hiện ảnh '
               'trong visual_assets của cảnh hoặc để hiện mascot')
    rows = [
        {'scenes': [scene], 'shot': shot, 'rule': 'component.ScaleChain.visual_source', 'message': message}
        for scene, shot in [('S02', 'S02_SH01'), ('S03', 'S03_SH01'), ('S03', 'S03_SH02')]
    ]
    rows.append({'scenes': ['S13'], 'shot': None, 'rule': 'r5.motion.static_estimate', 'message': 'Motion'})
    target = incidents.Target(file='storyboard/storyboard.yaml', scene='S02', shot='S02_SH01')
    failure = incidents.Incident('001', 'storyboard_design', 'r5.presentation', target, '',
                                 'deterministic_data', 'R5 storyboard contract failed:\n'
                                 f'Scene S02 shot S02_SH01 frame [219,388): {message}; owner=storyboard_director',
                                 details={'findings': rows})
    for _ in range(2):
        production_retry.record_failure(tmp_path, project, state, incidents.ValidationIncidentError(failure))
    saved = production_retry.production_incident(tmp_path, project.name)
    assert saved is not None
    if journal_only:
        production_retry.clear_retry(tmp_path, project.name)
    hp = holds.path_for(tmp_path, project.name)
    original = hp.read_bytes()
    approval = project / 'revisions/001/reviews/medical-approval.yaml'
    approved = approval.read_bytes()

    action = decision.next_action(tmp_path, project.name)

    assert (action.kind, action.step, action.role) == ('run', 'revise_product', 'storyboard_director')
    assert action.incident == saved
    assert action.scenes == ('S02', 'S03')
    assert action.shots == ('S02_SH01', 'S03_SH01', 'S03_SH02')
    assert hp.read_bytes() == original

    prepared = decision.prepare_action(tmp_path, project.name, at_step_boundary=True)
    assert (prepared.step, prepared.role) == (action.step, action.role)
    guide = read_yaml(hp.with_name('leader-guidance.yaml'))
    assert guide['scenes'] == list(action.scenes)
    assert runner._is_fixer_turn(tmp_path, project, 'revise_product', guidance=guide) is False
    assert approval.read_bytes() == approved
    assert not production_retry.production_incident(tmp_path, project.name)
    assert decision.next_action(tmp_path, project.name).shots == action.shots
    decision.prepare_action(tmp_path, project.name, at_step_boundary=True)
    entry = next(row for row in holds.read(hp, 'journal')['incidents'] if row['key'] == saved.key())
    assert entry['decision']['owner_role'] == 'storyboard_director'
    assert [row['outcome'] for row in entry['attempts']] == ['failed', 'failed', 'dispatched']
    if not journal_only:
        calls = []

        def invoke(slots, prompt, *, log_dir, role, step, **kwargs):
            calls.append((step, role))
            assert 'S03_SH02' in prompt and 'r5.motion.static_estimate' not in guide['brief']
            log = log_dir / 'fake-agent.log'
            log.write_text('fixture stops after receiving the assignment', encoding='utf-8')
            return AgentResult('fixture', False, False, log, failure_kind='agent_error')

        topic = QueueEntry(slug=project.name, title='PYH-006', question='Fixture?', added=date(2026, 12, 16))
        deps = runner.RunDeps(create_project=lambda *_: project, read_state=lambda _: state,
                              reject_note=lambda _: None, python_steps={}, changed_code_paths=lambda _: [],
                              invoke=invoke)
        runner._run_topic(tmp_path, deps, topic, runner.RunReport(), once=True)
        assert calls == [('revise_product', 'storyboard_director')]
        assert approval.read_bytes() == approved


def test_shot_assignment_locks_other_shots_in_the_same_scene():
    before = {'scenes': [{'id': 'S03', 'shots': [
        {'id': 'S03_SH01', 'component': 'ScaleChain'},
        {'id': 'S03_SH02', 'component': 'TakeawayCard'},
    ]}]}
    after = {'scenes': [{'id': 'S03', 'shots': [
        {'id': 'S03_SH01', 'component': 'StoryShot'},
        {'id': 'S03_SH02', 'component': 'TakeawayCard'},
    ]}]}
    product_review._check_r5_shot_scope(before, after, {'S03': {'S03_SH01'}})
    after['scenes'][0]['shots'][1]['component'] = 'StoryShot'
    with pytest.raises(ValueError, match='unassigned shots in scene S03'):
        product_review._check_r5_shot_scope(before, after, {'S03': {'S03_SH01'}})


@pytest.mark.parametrize('station', ['produce', 'visual_review', 'revise_product', 'product_review', '12', 'submit_video'])
def test_owned_post_gate_data_hold_has_explicit_exit(tmp_path, stopped_production, station):
    project, _ = stopped_production
    hp = holds.path_for(tmp_path, project.name)
    failure = incidents.Incident('001', station, 'scope.locked', incidents.Target(file='script/script.yaml'),
                                 'fixture-input', 'deterministic_data', 'Lời đọc đã duyệt cần bác sĩ quyết định',
                                 details={'owner': 'writer'})
    incidents.record_attempt(tmp_path, project.name, failure, 'failed')
    holds.write_block(hp, {'state': 'production_in_progress', 'reason': failure.message,
                           'incident': asdict(failure)})

    first = decision.prepare_action(tmp_path, project.name, at_step_boundary=True)
    second = decision.prepare_action(tmp_path, project.name, at_step_boundary=True)

    assert first.kind == second.kind == 'ask_doctor'
    assert first.ticket_id == second.ticket_id
    assert first.ticket_id or first.question_id
    assert first.reason == second.reason and 'scope.locked' in first.reason
    entry = next(row for row in holds.read(hp, 'journal')['incidents'] if row['key'] == failure.key())
    assert entry['decision']['action'] == 'ask_doctor'
