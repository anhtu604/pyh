import json
import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from healthvideo.domain.asset_manifest import load_asset_manifest
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.domain.storyboard import Storyboard
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.storage.project_layout import resolve_project_layout
from healthvideo.visuals import illustration
from healthvideo.workflows import (
    auto_resolution,
    dashboard_operations,
    decision,
    doctor_questions,
    factory,
    gate_review,
    holds,
    incidents,
    produce,
    production_retry,
    review_budget,
    visual_review,
)
from tests.helpers import create_v2_project_fixture
from tests.workflows.test_3d50_video_qa_before_gate import _setup_production_in_progress

FIXTURES = Path(__file__).parents[1] / 'fixtures/3d58'


def _restore(root, case):
    fixture = FIXTURES / case
    manifest = read_yaml(fixture / 'project.yaml')
    slug = manifest['slug']
    project = root / 'projects' / slug
    revision = project / 'revisions' / manifest['active_revision']
    revision.mkdir(parents=True)
    shutil.copyfile(fixture / 'project.yaml', project / 'project.yaml')
    logs = holds.path_for(root, slug).parent
    logs.mkdir(parents=True)
    for name in ('holds.yaml', 'blocked.txt', 'leader-guidance.yaml'):
        shutil.copyfile(fixture / name, logs / name)
    shutil.copytree(fixture / 'tickets', root / 'topics/dev-tickets')
    return project, revision


def test_resume_retires_reuse_assignment_and_its_agent_loop(tmp_path, monkeypatch):
    project, revision = _restore(tmp_path, '001')
    slug = project.name
    guide = read_yaml(holds.path_for(tmp_path, slug).with_name('leader-guidance.yaml'))
    assert {t['code'] for t in incidents.open_tickets(tmp_path)} == {'decision.agent_loop'}
    pause = holds.path_for(tmp_path, slug).with_name('paused.yaml')
    write_yaml_atomic(pause, {'reason': 'fixture pause'})
    assert decision.prepare_action(tmp_path, slug).kind == 'paused'
    assert len(incidents.open_tickets(tmp_path)) == 1
    monkeypatch.setattr(factory, 'wake_background', lambda _: None)
    assert dashboard_operations.resume_project(tmp_path, slug)['resumed']
    for _ in range(2):
        action = decision.prepare_action(tmp_path, slug)
        assert (action.kind, action.step) == ('run', 'produce'), action
    assert not holds.path_for(tmp_path, slug).with_name('leader-guidance.yaml').exists()
    assert holds.block(tmp_path, slug) is None
    assert incidents.open_tickets(tmp_path) == []
    audit = holds.read(holds.path_for(tmp_path, slug), 'rule_reconciliation')
    assert audit['004/leader-guidance.yaml']['action'] == 'released'
    assert audit['004/holds.yaml/block']['action'] == 'released'

    # Reuse the passing synthetic render and approvals after the real-state dispatch.
    assert read_yaml(FIXTURES / '001/product-review-round-7.yaml')['passed']
    synthetic = _setup_production_in_progress(tmp_path / 'synthetic')
    shutil.copytree(synthetic / 'revisions/001', revision, dirs_exist_ok=True)
    manifest = read_yaml(project / 'project.yaml')
    manifest['artifact_hashes'] = read_yaml(synthetic / 'project.yaml')['artifact_hashes']
    write_yaml_atomic(project / 'project.yaml', manifest)
    qa = revision / 'reviews/video-qa.json'
    rule = 'visual.illustration_reuse'
    report = {
        'status': 'render_complete', 'checks': {'output_exists': True},
        rule: {'passed': False, 'scenes': guide['scenes']},
    }
    qa.write_text(json.dumps({**report, 'media_probe': {'passed': False}}), encoding='utf-8')
    with pytest.raises(ValueError, match='media_probe'):
        produce.submit_video(project)
    qa.write_text(json.dumps(report), encoding='utf-8')
    timing = [{'id': scene, 'start_frame': i * 300, 'duration_frames': 300}
              for i, scene in enumerate(guide['scenes'])]
    (revision / 'renders/scene-timing.json').write_text(json.dumps({'scenes': timing}), encoding='utf-8')
    produce.submit_video(project)
    assert decision.next_action(tmp_path, slug).gate == 'video'
    assert {(row['scene_id'], row['rule']) for row in gate_review.video_qa_warnings(revision)} == {
        (scene, rule) for scene in guide['scenes']
    }
    assert not (revision / 'reviews/video-approval.yaml').exists()


def test_manual_direction_and_linked_hold_stay_in_force(tmp_path):
    project, _ = _restore(tmp_path, '001')
    ledger = holds.path_for(tmp_path, project.name)
    direction = ledger.with_name('leader-guidance.yaml')
    write_yaml_atomic(direction, {**read_yaml(direction), 'source': 'dev-lead'})
    original = direction.read_bytes()
    assert decision.prepare_action(tmp_path, project.name).kind == 'await_dev'
    assert direction.read_bytes() == original
    assert holds.block(tmp_path, project.name)
    assert holds.read(ledger, 'rule_reconciliation')['004/leader-guidance.yaml']['action'] == 'kept'


@pytest.fixture
def exhausted_project(tmp_path):
    project, revision = _restore(tmp_path, '002')
    case = FIXTURES / '002'
    index = revision / visual_review.CANDIDATES
    index.parent.mkdir(parents=True)
    shutil.copyfile(case / 'candidates.yaml', index)
    shutil.copyfile(case / 'review-11.yaml', index.with_name('review-11.yaml'))
    shutil.copyfile(case / 'review-budget.yaml', revision / review_budget.LEDGER)
    return project, revision


def _visual_inputs(tmp_path, revision):
    manifest = load_asset_manifest(FIXTURES / '002/asset-manifest.yaml')
    sample = create_v2_project_fixture(tmp_path / 'sample')
    board = read_yaml(sample / 'revisions/001/storyboard/storyboard.yaml')
    prior = read_yaml(revision / visual_review.CANDIDATES)
    board['scenes'] = [
        {**board['scenes'][0], 'id': scene, 'visual_assets': [{'path': row['path'], 'role': 'whiteboard'}]}
        for row in prior['assets'] for scene in row['scenes']
    ]
    return Storyboard.model_validate(board), manifest, prior


def _configure_sources(tmp_path, config):
    (tmp_path / 'profiles').mkdir(exist_ok=True)
    shutil.copyfile(illustration.REPO_ROOT / 'profiles/brand.vi.yaml', tmp_path / 'profiles/brand.vi.yaml')
    write_yaml_atomic(tmp_path / 'profiles/illustration.yaml', config)
    return illustration.select_provider(tmp_path)


@pytest.mark.parametrize('requested', [False, True], ids=['visual', 'product-visual'])
def test_resume_grants_current_cli_only_the_exhausted_illustrations(
    tmp_path, monkeypatch, exhausted_project, requested,
):
    project, revision = exhausted_project
    slug = project.name
    if requested:
        ledger = holds.path_for(tmp_path, slug)
        with holds.edit(ledger) as data:
            for section in ('block', 'production'):
                data[section]['incident']['code'] = 'needs_new_visual.exhausted'
            data['production']['fingerprint'] = incidents.incident_from_data(data['production']['incident']).key()
        index = revision / visual_review.CANDIDATES
        data = read_yaml(index)
        for row in data['assets']:
            row['product_visual_request'] = True
        write_yaml_atomic(index, data)
    assert {t['code'] for t in incidents.open_tickets(tmp_path)} == {'auto_resolution.presentation_budget.exhausted'}
    action = decision.prepare_action(tmp_path, slug)
    assert (action.kind, action.step, action.forced) == ('run', 'produce', True), action
    assert incidents.open_tickets(tmp_path) == []
    audit = holds.read(holds.path_for(tmp_path, slug), 'rule_reconciliation')
    assert audit['002/holds.yaml/production']['action'] == 'released'
    assert audit['002/illustration_source']['scenes'] == ['S30', 'S35', 'S44', 'S45']
    assert review_budget.review_budget_status(revision, 'visual')['exhausted']
    storyboard, manifest, prior = _visual_inputs(tmp_path, revision)
    calls = []

    def fake_cli(argv, *, cwd, **kwargs):
        calls.append(argv)
        Image.new('RGB', (32, 32), (40 * len(calls), 90, 130)).save(cwd / illustration.IMAGE_FILENAME)
        return subprocess.CompletedProcess(argv, 0, stdout='', stderr='')

    monkeypatch.setattr(illustration.shutil, 'which', lambda name: name)
    monkeypatch.setattr(illustration, 'run_bounded', fake_cli)
    provider = _configure_sources(tmp_path, {'daily_limit': 2})
    result = visual_review.ensure_candidates(revision, storyboard, manifest, provider=provider)
    assert len(calls) == 2
    assert all('agy' in argv[0] for argv in calls)
    assert {scene for row in result['assets'] for scene in row['scenes']} == {'S30', 'S35', 'S44', 'S45'}
    assert {row['path'] for row in result['assets']} == {row['path'] for row in prior['assets']}
    assert all(row['candidates'] and not row.get('selected') and not row.get('needs_asset') for row in result['assets'])
    assert all('exhausted_review_count' not in row for row in result['assets'])
    status = review_budget.review_budget_status(revision, 'visual')
    assert (status['used'], status['limit'], status['exhausted']) == (8, 9, False)
    assert not visual_review.review_complete(revision)

    # If the new source also exhausts its round, a second source switch cannot reset it again.
    for row in result['assets']:
        row.update(needs_asset=True, exhausted_review_count=result['review_count'])
    write_yaml_atomic(revision / visual_review.CANDIDATES, result)
    new_source = _configure_sources(tmp_path, {'illustration_provider': 'codex_cli'})
    assert not visual_review.exhausted_source_retries(revision, result, new_source)
    exhausted_code = 'needs_new_visual.exhausted' if requested else 'needs_asset.visual_exhausted'
    with pytest.raises(incidents.IncidentError, match=exhausted_code):
        visual_review.ensure_candidates(revision, storyboard, manifest, provider=new_source)
    assert len(calls) == 2


def test_same_source_keeps_exhaustion(tmp_path, exhausted_project):
    project, _ = exhausted_project
    _configure_sources(tmp_path, {'illustration_provider': 'flux'})
    assert decision.prepare_action(tmp_path, project.name).step == 'repair'
    assert holds.block(tmp_path, project.name)
    assert {t['code'] for t in incidents.open_tickets(tmp_path)} == {'auto_resolution.presentation_budget.exhausted'}


def test_repair_brief_uses_configured_image_source(tmp_path):
    _configure_sources(tmp_path, {'illustration_provider': 'codex_cli'})
    brief = auto_resolution.visual_asset_repair_brief(tmp_path)
    assert 'codex_cli' in brief and 'profiles/illustration.yaml' in brief
    assert 'agy_cli' not in brief and 'FLUX' not in brief


@pytest.mark.parametrize('stop', ['daily', 'account'])
def test_migrated_generation_respects_provider_stop(tmp_path, monkeypatch, exhausted_project, stop):
    project, revision = exhausted_project
    storyboard, manifest, _ = _visual_inputs(tmp_path, revision)
    provider = _configure_sources(tmp_path, {'daily_limit': 1})
    assert decision.prepare_action(tmp_path, project.name).step == 'produce'
    if stop == 'daily':
        provider._reserve('agy_cli')

    def fake_cli(argv, **_):
        assert stop == 'account'
        return subprocess.CompletedProcess(argv, 1, stdout='', stderr='Account locked')

    monkeypatch.setattr(illustration.shutil, 'which', lambda name: name)
    monkeypatch.setattr(illustration, 'run_bounded', fake_cli)
    monkeypatch.setattr(produce, '_produce_v2_inner', lambda *_a, **_kw: visual_review.ensure_candidates(
        revision, storyboard, manifest, provider=provider,
    ))
    monkeypatch.setattr(produce, 'selected_renderer', lambda: object())
    layout = resolve_project_layout(project)
    with pytest.raises(incidents.RuntimeIncidentError) as caught:
        produce._produce_v2(layout, None, None, dry_run=False, music=False)
    production_retry.record_failure(tmp_path, project, WorkflowState.PRODUCTION_IN_PROGRESS, caught.value)
    action = decision.prepare_action(tmp_path, project.name)
    if stop == 'daily':
        assert action.kind == 'wait_model'
        assert caught.value.incident.code == incidents.ILLUSTRATION_DAILY_LIMIT_CODE
    else:
        assert action.kind == 'ask_doctor'
        assert doctor_questions.open_question(tmp_path, project.name)['station'] == 'produce'
    assert incidents.open_tickets(tmp_path) == []
    assert visual_review.has_exhausted_assets(revision)
