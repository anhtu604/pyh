import json
import shutil
import threading
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest

from healthvideo.domain.asset_manifest import AssetManifest
from healthvideo.domain.quality_standards import illustration_integrity_findings
from healthvideo.domain.storyboard import Storyboard
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.storage.project_layout import resolve_project_layout
from healthvideo.workflows import (
    auto_resolution,
    dashboard,
    decision,
    factory,
    gate_review,
    holds,
    incidents,
    produce,
    product_review,
    repair_service,
    review_budget,
)
from tests.helpers import write_critic_review_fixture
from tests.workflows.test_3d50_video_qa_before_gate import _setup_production_in_progress
from tests.workflows.test_3d58_stale_state import _restore
from tests.workflows.test_dashboard import post_json, request


@pytest.fixture
def render_now_project(tmp_path, monkeypatch):
    project, revision = _restore(tmp_path, '001')
    synthetic = _setup_production_in_progress(tmp_path / 'synthetic')
    shutil.copytree(synthetic / 'revisions/001', revision, dirs_exist_ok=True)
    manifest = read_yaml(project / 'project.yaml')
    manifest['artifact_hashes'] = read_yaml(synthetic / 'project.yaml')['artifact_hashes']
    write_yaml_atomic(project / 'project.yaml', manifest)
    wakes = []
    monkeypatch.setattr(factory, 'wake_background', wakes.append)
    server = dashboard.DashboardServer(tmp_path, 0, token='tok', agents=list)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server, project, revision, wakes
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize(('paused', 'source'), [
    (False, 'auto-resolution'), (True, 'auto-resolution'), (True, 'leader-repair'),
])
def test_render_now_retires_presentation_work_and_queues_produce(render_now_project, paused, source):
    server, project, revision, wakes = render_now_project
    root, slug = server.root, project.name
    ledger = holds.path_for(root, slug)
    guide = read_yaml(ledger.with_name('leader-guidance.yaml'))
    if source != guide['source']:
        write_yaml_atomic(ledger.with_name('leader-guidance.yaml'), {**guide, 'source': source})
    pause = ledger.with_name('paused.yaml')
    if paused:
        write_yaml_atomic(pause, {'reason': 'fixture pause'})
    log = ledger.parent.parent / 'presentation-warning-decisions.jsonl'
    previous = b'{"project":"previous","rule":"motion"}\n'
    log.write_bytes(previous)
    route = f'/api/project/{slug}/render-now'
    status, raw = request(server, 'GET', '/api/poll')
    assert status == 200
    poll = json.loads(raw)
    assert poll['status']['projects'][0]['render_now_available']
    assert poll['overview']['projects'][0]['render_now_available']
    assert request(server, 'POST', route)[0] == 403
    assert post_json(server, route, {'expected_revision': '003'})[0] == 400
    approval = revision / 'reviews/medical-approval.yaml'
    original_approval = approval.read_bytes()

    status, body = post_json(server, route, {'expected_revision': '004'})
    assert status == 200, body
    assert body['resumed'] is paused
    assert wakes == [root]
    assert not pause.exists()
    assert not ledger.with_name('leader-guidance.yaml').exists()
    assert not ledger.with_name('blocked.txt').exists()
    assert holds.block(root, slug) is None
    assert incidents.open_tickets(root) == []
    assert product_review.rebuild_requested(revision)
    action = decision.prepare_action(root, slug)
    assert (action.kind, action.step) == ('run', 'produce'), action
    data = log.read_bytes()
    assert data.startswith(previous)
    decision_row, = map(json.loads, data[len(previous):].splitlines())
    assert (decision_row['action'], decision_row['slug'], decision_row['revision']) == ('render_now', slug, '004')
    assert datetime.fromisoformat(decision_row['date']).tzinfo is not None
    assert post_json(server, route, {'expected_revision': '004'})[0] == 200
    assert log.read_bytes() == data
    assert approval.read_bytes() == original_approval

    # A real render normally clears the rebuild request and station 12 reviews the new output.
    (revision / product_review.REBUILD_MARKER).unlink()
    (revision / 'renders/render-manifest.json').write_text('{"frames":226}', encoding='utf-8')
    assert product_review.next_product_action(project, create_question=False) == 'product_review'
    write_critic_review_fixture(project, product=True)
    rule = 'visual.illustration_reuse'
    timing = [{'id': scene, 'start_frame': i * 300, 'duration_frames': 300}
              for i, scene in enumerate(guide['scenes'])]
    (revision / 'renders/scene-timing.json').write_text(json.dumps({'scenes': timing}), encoding='utf-8')
    (revision / 'reviews/video-qa.json').write_text(json.dumps({
        'status': 'render_complete', rule: {'passed': False, 'scenes': guide['scenes']},
    }), encoding='utf-8')
    produce.submit_video(project)
    assert decision.next_action(root, slug).gate == 'video'
    assert {row['rule'] for row in gate_review.video_qa_warnings(revision)} == {rule}
    assert not (revision / 'reviews/video-approval.yaml').exists()


def _finding(revision, *rules):
    return incidents.Incident(
        revision, 'produce', 'r5.presentation', incidents.Target(), 'fixture', 'deterministic_data',
        'Fixture R5 findings',
        details={'findings': [{'rule': rule, 'scenes': ['S01']} for rule in rules]},
    )


@pytest.fixture
def orphaned_presentation_guidance(render_now_project):
    server, project, _, _ = render_now_project
    root, slug = server.root, project.name
    ledger = holds.path_for(root, slug)
    for ticket in incidents.open_tickets(root):
        incidents.mark_ticket_obsolete(root, ticket['id'])
    holds.clear_block(root, slug)
    with holds.edit(ledger) as data:
        data.pop('repair', None)

    guide_path = ledger.with_name('leader-guidance.yaml')
    fixture = Path(__file__).parents[1] / 'fixtures/3d59b/leader-guidance-001-0917.yaml'
    shutil.copyfile(fixture, guide_path)
    guide = read_yaml(guide_path)
    origin = guide['origin']
    # Reconstruct the incident identity from the captured board hash and target.
    failure = replace(
        _finding('004', 'visual.illustration_reuse', 'visual.duplicate_bytes', 'visual.illustration_prompt_mismatch'),
        target=incidents.Target(**origin['target']), input_hash=origin['observed_hash'],
    )
    assert failure.key() == origin['incident_key']
    assert 'source' not in guide and not holds.read_repair(ledger)
    return guide_path, failure


@pytest.mark.parametrize('source', [None, 'factory-repair'], ids=['09h17-legacy', 'factory-source'])
def test_render_now_retires_unlinked_factory_guidance(render_now_project, orphaned_presentation_guidance, source):
    server, project, revision, wakes = render_now_project
    root, slug = server.root, project.name
    guide_path, failure = orphaned_presentation_guidance
    if source:
        write_yaml_atomic(guide_path, {**read_yaml(guide_path), 'source': source})
    incidents.record_evidence(root, slug, failure)
    approval = revision / 'reviews/medical-approval.yaml'
    original_approval = approval.read_bytes()

    status, body = post_json(server, f'/api/project/{slug}/render-now', {'expected_revision': '004'})

    assert status == 200, body
    assert not guide_path.exists()
    assert product_review.rebuild_requested(revision)
    assert decision.prepare_action(root, slug).step == 'produce'
    assert approval.read_bytes() == original_approval
    assert wakes == [root]


@pytest.mark.parametrize(('extra', 'klass'), [
    ({}, None),
    ({}, 'doctor_decision'),
    ({'question_id': 'doctor-question'}, 'deterministic_data'),
    ({'source': 'auto-resolution', 'question_id': 'doctor-question'}, 'deterministic_data'),
    ({'source': 'doctor-escalation', 'auto_resolution': True}, 'deterministic_data'),
    ({'source': 'doctor-review-retry'}, 'deterministic_data'),
], ids=['unrecorded-origin', 'doctor-incident', 'question', 'auto-with-question', 'doctor-source', 'doctor-retry'])
def test_render_now_keeps_protected_guidance(render_now_project, orphaned_presentation_guidance, extra, klass):
    server, project, revision, wakes = render_now_project
    guide_path, failure = orphaned_presentation_guidance
    if extra:
        write_yaml_atomic(guide_path, {**read_yaml(guide_path), **extra})
    if klass:
        incidents.record_evidence(server.root, project.name, replace(failure, klass=klass))
    before = guide_path.read_bytes()

    status, body = post_json(server, f'/api/project/{project.name}/render-now', {'expected_revision': '004'})

    assert status == 400, body
    assert 'chỉ đạo' in body['error']
    assert guide_path.read_bytes() == before
    assert not product_review.rebuild_requested(revision)
    assert not wakes


@pytest.mark.parametrize(('source_args', 'expected_source'), [
    ({}, 'factory-repair'),
    ({'source': '  '}, 'factory-repair'),
    ({'source': 'auto-resolution'}, 'auto-resolution'),
    ({'source': 'doctor-escalation', 'question_id': 'doctor-question'}, 'doctor-escalation'),
])
def test_factory_delegation_persists_source(render_now_project, orphaned_presentation_guidance,
                                              source_args, expected_source):
    server, project, _, _ = render_now_project
    guide_path, _ = orphaned_presentation_guidance
    failure = replace(_finding('004', 'r5.placeholder_action'),
                      target=incidents.Target(file='storyboard/storyboard.yaml'))
    plan = repair_service.Diagnosis(
        action='delegate', cause=failure.message, evidence=[failure.target.file],
        delegate_role='editor', brief='Sửa action giữ chỗ ở cảnh S05.', target=failure.target,
    )

    phase, _ = repair_service._delegate_content_fix(
        server.root, project.name, resolve_project_layout(project), plan, 0, failure=failure, **source_args,
    )

    assert phase == 'retry_requested'
    written = read_yaml(guide_path)
    assert written['source'] == expected_source
    assert written.get('question_id') == source_args.get('question_id')
    assert written['origin']['incident_key'] == failure.key()


@pytest.mark.parametrize('blocker', ['medical', 'missing_image', 'video_qa', 'mixed', 'ticket', 'mixed_ticket', 'manual'])
def test_render_now_refuses_blockers_before_releasing_anything(render_now_project, blocker):
    server, project, revision, wakes = render_now_project
    root, slug = server.root, project.name
    ledger = holds.path_for(root, slug)
    guide = ledger.with_name('leader-guidance.yaml')
    pause = ledger.with_name('paused.yaml')
    write_yaml_atomic(pause, {'reason': 'fixture pause'})
    if blocker == 'medical':
        (revision / 'reviews/medical-approval.yaml').unlink()
    elif blocker == 'missing_image':
        board_path = revision / 'storyboard/storyboard.yaml'
        board = read_yaml(board_path)
        asset = next(asset['path'] for scene in board['scenes'] for asset in scene.get('visual_assets', []))
        (revision / asset).unlink()
    elif blocker == 'video_qa':
        write_yaml_atomic(revision / 'reviews/video-qa.json', {
            'status': 'render_complete', 'media_probe': {'passed': False},
        })
    elif blocker == 'mixed':
        failure = _finding('004', 'r5.motion.low', 'r5.layout.required')
        with holds.edit(ledger) as data:
            data['block']['incident'] = incidents.asdict(failure)
    elif blocker == 'ticket':
        failure = incidents.Incident('004', 'produce', 'needs_asset.missing', incidents.Target(),
                                     'fixture', 'deterministic_data', 'Thiếu file ảnh')
        incidents.open_ticket(root, slug, failure, cause=failure.message)
    elif blocker == 'mixed_ticket':
        failure = _finding('004', 'r5.motion.low', 'r5.layout.required')
        incidents.open_ticket(root, slug, failure, cause=failure.message)
    else:
        write_yaml_atomic(guide, {**read_yaml(guide), 'source': 'dev-lead'})
    before = (ledger.read_bytes(), guide.read_bytes(), incidents.open_tickets(root))
    status, body = post_json(server, f'/api/project/{slug}/render-now', {'expected_revision': '004'})
    assert status == 400, body
    expected = {
        'medical': 'y khoa', 'missing_image': 'ảnh', 'video_qa': 'media_probe',
        'mixed': 'r5.layout.required', 'ticket': 'Thiếu file ảnh', 'mixed_ticket': 'r5.layout.required',
        'manual': 'chỉ đạo',
    }
    assert expected[blocker] in body['error']
    assert before == (ledger.read_bytes(), guide.read_bytes(), incidents.open_tickets(root))
    assert pause.exists()
    assert not (ledger.parent.parent / 'presentation-warning-decisions.jsonl').exists()
    assert not product_review.rebuild_requested(revision)
    assert not wakes


def test_render_now_releases_warning_hold_and_ticket_without_guidance(render_now_project):
    server, project, _, _ = render_now_project
    root, slug = server.root, project.name
    ledger = holds.path_for(root, slug)
    ledger.with_name('leader-guidance.yaml').unlink()
    ledger.unlink()
    for ticket in incidents.open_tickets(root):
        incidents.mark_ticket_obsolete(root, ticket['id'])
    failure = _finding('004', 'r5.motion.low')
    incidents.write_blocked(ledger.with_name('blocked.txt'), failure.message, failure)
    ticket = incidents.open_ticket(root, slug, failure, cause=failure.message)

    status, body = post_json(server, f'/api/project/{slug}/render-now', {'expected_revision': '004'})
    assert status == 200, body
    assert holds.block(root, slug) is None
    assert incidents.read_ticket(root, ticket.stem)['status'] == 'obsolete'
    assert decision.prepare_action(root, slug).step == 'produce'


def test_render_now_keeps_a_station_12_review_available_when_the_budget_is_spent(render_now_project):
    server, project, revision, _ = render_now_project
    log = revision / product_review.LOG
    saved = read_yaml(log)
    passed = saved['rounds'][-1]
    saved['rounds'] = [{**passed, 'round': i + 1} for i in range(review_budget.LIMITS['product'])]
    write_yaml_atomic(log, saved)
    write_yaml_atomic(revision / review_budget.LEDGER, {'version': 1, 'stages': {}})
    before = review_budget.review_budget_status(revision, 'product')
    assert before['exhausted']

    route = f'/api/project/{project.name}/render-now'
    for _ in range(2):
        status, body = post_json(server, route, {'expected_revision': '004'})
        assert status == 200, body
    after = review_budget.review_budget_status(revision, 'product')
    assert not after['exhausted']
    assert after['used'] == before['used']
    assert after['limit'] == before['limit'] + 1
    grant, = after['grants']
    assert (grant['grant_id'], grant['source']) == ('render_now:004', 'doctor')


def test_doctor_decision_also_releases_new_warning_keys_for_this_revision(render_now_project, monkeypatch):
    server, project, _, _ = render_now_project
    root, slug = server.root, project.name
    status, body = post_json(server, f'/api/project/{slug}/render-now', {'expected_revision': '004'})
    assert status == 200, body

    def reject_assignment(*_args, **_kwargs):
        pytest.fail('Presentation-only findings must not create another repair assignment')

    monkeypatch.setattr(repair_service, '_r5_presentation_plan', reject_assignment)
    monkeypatch.setattr(auto_resolution, '_owner_plan', reject_assignment)
    failure = _finding('004', 'r5.d1.synthetic')
    assert repair_service.reroute_r5_presentation_after_revise_product(
        root, slug, project, failure,
    ) == 'presentation_warning'
    failure = _finding('004', 'r5.d2.synthetic')
    assert auto_resolution.auto_resolve(root, slug, failure) == auto_resolution.Resolution()
    assert not repair_service.presentation_repair_released(root, slug, _finding('005', 'r5.d1.synthetic'))
    assert not repair_service.presentation_repair_released(root, slug, _finding('004', 'r5.layout.required'))


def test_illustration_findings_recommend_new_images_with_distinct_prompts():
    fixture = Path(__file__).parents[1] / 'fixtures/3d42_pregate/pyh001_rev004_visuals_excerpt.yaml'
    sample = read_yaml(fixture)
    board = Storyboard.model_validate(sample['storyboard'])
    manifest = AssetManifest.model_validate(sample['asset_manifest'])
    findings = illustration_integrity_findings(board, manifest)
    rules = {'visual.illustration_reuse', 'visual.duplicate_bytes', 'visual.illustration_prompt_mismatch'}
    image_findings = [row for row in findings if row['rule'] in rules]
    assert {row['rule'] for row in image_findings} == rules
    assert all('TakeawayCard' not in row['message'] and 'profiles/illustration.yaml' in row['message']
               for row in image_findings)
