"""Regression cases reduced from PYH-006 revision 001, 2026-12-14."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from healthvideo.agents import AgentResult
from healthvideo.domain.asset_manifest import AssetManifest
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.domain.quality_standards import R5Contract
from healthvideo.domain.queue import QueueEntry
from healthvideo.domain.script import Script
from healthvideo.domain.storyboard import Storyboard
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.storage.project_layout import resolve_project_layout
from healthvideo.workflows import (
    decision,
    draft,
    gate_review,
    incidents,
    production_retry,
    rework,
    runner,
    script_review,
)
from tests.workflows.test_script_review import _project, _report, _review

CASE = read_yaml(Path(__file__).resolve().parents[1] / 'fixtures/fx3/pyh006.yaml')


@pytest.mark.parametrize('step, path, before, after', [
    ('revise_medical', rework.PLAN, CASE['script_scope_before'], CASE['script_scope_after']),
    ('storyboard_design', 'storyboard/parts-metadata.yaml', ['B5'], ['B5', 'B5U']),
    ('submit_medical', 'storyboard/parts-metadata.yaml', ['B5'], ['B5', 'B5U']),
])
def test_changed_station_input_unlocks_incident(tmp_path, step, path, before, after):
    project = _project(tmp_path)
    artifact = project / 'revisions/001' / path
    write_yaml_atomic(artifact, {'inputs': before})
    failure = incidents.Incident(
        '001', step, 'dispatch', incidents.Target(file=path),
        runner.agent_fingerprint(tmp_path, project, step, ''), 'deterministic_data',
    )
    incidents.record_attempt(tmp_path, project.name, failure, 'failed')
    assert incidents.preview_decision(tmp_path, project.name, failure).action == 'skip_no_change'
    write_yaml_atomic(project / 'revisions/001/reviews/unrelated.yaml', {'unrelated': True})
    assert runner.agent_fingerprint(tmp_path, project, step, '') == failure.input_hash
    write_yaml_atomic(artifact, {'inputs': after})
    current = replace(failure, input_hash=runner.agent_fingerprint(tmp_path, project, step, ''))
    assert incidents.preview_decision(tmp_path, project.name, current).action == 'run'


def test_submit_medical_ticket_is_superseded_at_step_boundary(tmp_path):
    project = _project(tmp_path)
    revision = project / 'revisions/001'
    metadata = revision / 'storyboard/parts-metadata.yaml'
    reviewed_paths = gate_review.medical_reviewed_paths(revision)
    gate_hashes = gate_review.hash_reviewed_artifacts(reviewed_paths)
    write_yaml_atomic(metadata, {'blocks': ['B5']})
    failure = incidents.Incident(
        '001', 'submit_medical', 'unclassified.ValueError',
        incidents.Target(field='healthvideo.workflows.draft:_validate'),
        runner.agent_fingerprint(tmp_path, project, 'submit_medical', ''), 'code_defect',
        'script review error (evidence_update_share_exceeded): B5 (17.0%)',
    )
    incidents.record_attempt(tmp_path, project.name, failure, 'failed')
    ticket = incidents.open_ticket(tmp_path, project.name, failure, cause=failure.message)
    assert decision.next_action(tmp_path, project.name).ticket_id == ticket.stem
    write_yaml_atomic(metadata, {'blocks': ['B5', 'B5U']})
    assert decision.next_action(tmp_path, project.name).ticket_id != ticket.stem
    assert incidents.read_ticket(tmp_path, ticket.stem)['status'] == 'open'
    decision.prepare_action(tmp_path, project.name, at_step_boundary=True)
    assert incidents.read_ticket(tmp_path, ticket.stem)['status'] == 'superseded'
    assert gate_review.hash_reviewed_artifacts(gate_review.medical_reviewed_paths(revision)) == gate_hashes
    assert not (revision / 'reviews/medical-approval.yaml').exists()


def test_parallel_writer_temporary_file_is_not_production_input(tmp_path):
    project = _project(tmp_path)
    before = runner.agent_fingerprint(tmp_path, project, 'produce', '')
    temp = project / 'revisions/001/posts/.posts.yaml.fx3.tmp'
    temp.write_bytes(b'pending atomic replacement')
    assert runner.agent_fingerprint(tmp_path, project, 'produce', '') == before


@pytest.mark.parametrize('why', ['ticket_fixed', 'input_changed'])
def test_interrupted_agent_keeps_release(tmp_path, monkeypatch, why):
    project = _project(tmp_path)
    entry = QueueEntry(slug=project.name, title='Fixture', question='Test?', added=date(2026, 12, 14))
    log_dir = tmp_path / 'topics/logs' / project.name
    now = datetime(2026, 12, 14, 4, 50, tzinfo=UTC)
    monkeypatch.setattr(incidents, '_now', lambda: now)
    monkeypatch.setattr(production_retry, '_now', lambda: now)
    failure = incidents.Incident(
        '001', 'posts', 'agent.transient', incidents.Target(file='posts/posts.yaml'),
        runner.agent_fingerprint(tmp_path, project, 'posts', ''), 'transient',
    )
    incidents.record_attempt(tmp_path, project.name, failure, 'failed')
    incidents.record_release(tmp_path, project.name, failure.key(), why)
    logs = iter([b'', b'Agent returned a validation result'])

    def invoke(*args, **kwargs):
        path = log_dir / CASE['interrupted_log']
        output = next(logs)
        path.write_bytes(output)
        return AgentResult('agy', False, False, path, failure_kind='agent_error' if output else 'transient')

    deps = runner.RunDeps(create_project=lambda *_: project, read_state=lambda _: WorkflowState.DRAFT_READY,
                          reject_note=lambda _: None, python_steps={}, invoke=invoke,
                          changed_code_paths=lambda _: [])

    def run():
        return runner._run_agent_invocation(tmp_path, deps, entry, project, runner.RunReport(), step='posts',
                                            brief_context='', log_dir=log_dir)[0]

    run()
    assert incidents.attempt_release_pending(tmp_path, project.name, failure)
    assert 'agent_result' not in {row['outcome'] for row in incidents.attempts_for(
        tmp_path, project.name, failure.key(),
    )}
    assert run() == 'waiting'
    now += timedelta(seconds=production_retry.TRANSIENT_BACKOFF_SECONDS[1] + 1)
    run()
    assert not incidents.attempt_release_pending(tmp_path, project.name, failure)
    assert sum(row['outcome'] == 'agent_result' for row in incidents.attempts_for(
        tmp_path, project.name, failure.key(),
    )) == 1


@pytest.mark.parametrize('mode', ['scoped', 'locked', 'whole_script'])
def test_station07_checks_medical_plan_scope(tmp_path, mode):
    project = _project(tmp_path)
    revision = project / 'revisions/001'
    script = script_review.script_path(project)
    initial = {'lines': [{'id': key, 'text': 'Trước sửa'} for key in ('N52', 'CL01-H', 'N53')]}
    write_yaml_atomic(script, initial)
    _review(project, 8)
    issue = {'line': 'N52', 'criterion': 'dung_yeu_cau', 'problem': 'Góp ý', 'fix': 'Sửa dòng'}
    write_yaml_atomic(revision / rework.PLAN, {
        'snapshot': {'script/script.yaml': script.read_text(encoding='utf-8')},
        'scope': {'script/script.yaml': CASE['script_scope_after']},
        'issues': [issue],
        'whole_script': mode == 'whole_script',
    })
    edited_id = 'CL01-H' if mode == 'scoped' else 'N53'
    for line in initial['lines']:
        if line['id'] == edited_id:
            line['text'] = 'Sau sửa'
    write_yaml_atomic(script, initial)
    _report(project)
    if mode == 'locked':
        with pytest.raises(ValueError, match='Repair scope violation'):
            script_review.record_review(project, script_review.script_hash(project))
    else:
        assert script_review.record_review(project, script_review.script_hash(project))['passed']


def test_submit_medical_routes_b5_qa_to_storyboard_director(tmp_path, monkeypatch):
    project = _project(tmp_path)
    layout = resolve_project_layout(project)
    revision = layout.artifact_root
    raw_script = read_yaml(revision / 'script/script.yaml')
    words_per_line, extra = divmod(CASE['other_content_words'], 8)
    other = [{'id': f'N{i + 1:02d}', 'text': ' lời' * (words_per_line + (i < extra))}
             for i in range(8)]
    blocks = CASE['blocks']
    changed_lines = [
        {'id': line_id, 'text': ' lời' * count} for block in blocks.values()
        for line_id, count in zip(block['line_ids'], block['words'], strict=True)
    ]
    script = Script.model_validate({**raw_script, 'format_profile': 'explain_first_v1',
                                    'lines': other + changed_lines})
    board = Storyboard.model_validate(read_yaml(revision / 'storyboard/storyboard.yaml'))
    assets = AssetManifest.model_validate(read_yaml(revision / 'assets/asset-manifest.yaml'))
    contract = R5Contract.model_validate({
        'questions': [{'id': f'Q{i}', 'text': 'Câu hỏi', 'hook_line_id': 'N01',
                       'answer_line_ids': ['N02']} for i in (2, 3)],
        'blocks': [{'id': 'B5', 'line_ids': [line['id'] for line in changed_lines],
                    'question_ids': ['Q2', 'Q3'], 'takeaway_line_id': 'N60', 'professional_update': True}],
    })
    board = board.model_copy(update={'r5_contract': contract})
    write_yaml_atomic(revision / 'storyboard/parts-metadata.yaml', {'r5_contract': contract.model_dump()})
    monkeypatch.setattr(draft, 'validate_clip_script', lambda *a, **kw: None)
    monkeypatch.setattr(draft, 'read_explainer', lambda _: SimpleNamespace(layers=[]))
    monkeypatch.setattr(draft, 'review_script', lambda *a, **kw: [])
    board = board.model_copy(update={'scenes': tuple(
        scene.model_copy(update={'explainer_layer_id': None}) for scene in board.scenes
    )})
    with pytest.raises(ValueError, match=r'evidence_update_share_exceeded.*B5.*17\.0%') as caught:
        draft._validate(revision, script, board, assets, project=layout.manifest, submitting_medical=True)
    def submit(_):
        raise caught.value

    entry = QueueEntry(slug=project.name, title='Fixture', question='Test?', added=date(2026, 12, 14))
    deps = runner.RunDeps(create_project=lambda *_: project, read_state=lambda _: WorkflowState.DRAFT_READY,
                          reject_note=lambda _: None, python_steps={'submit_medical': submit},
                          changed_code_paths=lambda _: [])
    runner._execute_python_step(tmp_path, deps, entry, project, runner.RunReport(), 'submit_medical')
    assert not incidents.open_tickets(tmp_path)
    guidance = read_yaml(tmp_path / 'topics/logs' / project.name / 'leader-guidance.yaml')
    assert guidance['role'] == 'storyboard_director'
    assert guidance['step'] == 'storyboard_design'
    assert guidance['target']['file'] == 'storyboard/parts-metadata.yaml'
    assert not (revision / 'reviews/medical-approval.yaml').exists()
