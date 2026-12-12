import json
import shutil
import subprocess
from pathlib import Path
from subprocess import CompletedProcess

import pytest
from PIL import Image

from healthvideo.domain.asset_manifest import AssetManifest
from healthvideo.domain.storyboard import Storyboard
from healthvideo.storage.files import (
    read_yaml,
    sha256_file,
    write_yaml_atomic,
)
from tests.test_flux import illustration_record


def test_contact_sheet_deadline_reports_partial_diagnostic(tmp_path):
    from healthvideo.workflows.visual_review import CANDIDATES, prepare_contact_sheet

    (tmp_path / 'renders').mkdir()
    (tmp_path / 'renders/render-input.json').write_text(json.dumps({'fps': 30, 'scenes': []}))
    (tmp_path / 'reviews/visual').mkdir(parents=True)
    write_yaml_atomic(tmp_path / CANDIDATES, {'assets': []})

    def hang(argv, **kwargs):
        assert kwargs['timeout'] > 0
        raise subprocess.TimeoutExpired(argv, kwargs['timeout'], stderr=b'partial FFmpeg')

    with pytest.raises(RuntimeError, match='contact sheet.*timed out.*partial FFmpeg'):
        prepare_contact_sheet(tmp_path, runner=hang)


def _board():
    return Storyboard.model_validate({'title': 'Gout', 'scenes': [{
        'id': 'S01', 'start_frame': 0, 'duration_frames': 90,
        'narration': 'Tinh thể urat trong khớp gây gout.', 'visual': 'whiteboard',
        'on_screen_text': 'Gout', 'visual_assets': [
            {'path': 'assets/illustrations/park.png', 'role': 'whiteboard'}],
    }]})


def _generate(prompt, *, out, width, height, seed):
    out.parent.mkdir(parents=True, exist_ok=True)
    Image.new('RGB', (width, height), (seed % 255, 1, 2)).save(out)
    return out


def submit(root, *, reject=False):
    from healthvideo.workflows.visual_review import CANDIDATES, REPORT

    index = read_yaml(root / CANDIDATES)
    contact = root / 'reviews/visual/contact-sheet.jpg'
    contact.parent.mkdir(parents=True, exist_ok=True)
    contact.write_bytes(b'synthetic contact sheet')
    index['contact_sheet'] = {
        'path': contact.relative_to(root).as_posix(), 'sha256': sha256_file(contact),
    }
    write_yaml_atomic(root / CANDIDATES, index)
    candidates = index['assets'][0]['candidates']
    write_yaml_atomic(root / REPORT, {
        'candidate_index_sha256': sha256_file(root / CANDIDATES),
        'inspected_images': [c['path'] for c in candidates] + [index['contact_sheet']['path']],
        'scenes': [{'scene': 'S01', 'decision': 'reject' if reject else 'select',
                    'selected': None if reject else candidates[1 if len(candidates) > 1 else 0]['path'],
                    'reason': 'wrong subject' if reject else 'big toe matches narration',
                    'layout_issues': [], 'new_prompt': 'red swollen big toe, no text' if reject else None}],
    })

    from healthvideo.workflows import review_budget

    if review_budget.enabled(root):
        event = str(len(review_budget.review_budget_status(root, 'visual')['events']))
        review_budget.consume_review_budget(root, 'visual', event)
        review_budget.finish_attempt(root, 'visual', event, outcome='reported', detail='Fixture',
                                     report=root / REPORT)


@pytest.mark.parametrize('wait', ['update', 'pause', 'incident', 'gpu'])
def test_visual_review_resumes_at_produce_after_wait(tmp_path, monkeypatch, wait):
    from contextlib import ExitStack
    from datetime import UTC, datetime

    from healthvideo.agents import AgentResult
    from healthvideo.domain.gate_review import GateKind
    from healthvideo.domain.project_v2 import WorkflowState
    from healthvideo.domain.queue import QueueEntry
    from healthvideo.workflows import (
        app_update,
        decision,
        holds,
        incidents,
        repair_service,
        runner,
        visual_review,
    )
    from healthvideo.workflows.gate_review import approve_gate
    from tests.helpers import create_v2_project_fixture

    project = create_v2_project_fixture(tmp_path / 'projects', state=WorkflowState.AWAITING_MEDICAL_REVIEW)
    approve_gate(project, GateKind.MEDICAL, reviewer='Fixture', now=datetime.now(UTC))
    revision = project / 'revisions/001'
    manifest = AssetManifest.model_validate({'assets': [illustration_record()]})
    visual_review.ensure_candidates(revision, _board(), manifest, generate=_generate)
    submit(revision)
    finished_report = (revision / visual_review.REPORT).read_bytes()
    (revision / visual_review.REPORT).unlink()
    entry = QueueEntry(slug=project.name, title='Fixture', question='Q?', added='2026-12-06')
    state = WorkflowState.MEDICALLY_APPROVED
    calls = []
    diagnoses = []
    monkeypatch.setattr(repair_service, 'repair_once', lambda *args, **kwargs: diagnoses.append(args))
    pause_file = holds.path_for(tmp_path, project.name).with_name(runner.PAUSED_FILE)

    def produce(_):
        nonlocal state
        calls.append('produce')
        state = WorkflowState.AWAITING_VIDEO_REVIEW

    def invoke(slots, prompt, *, log_dir, step, **_):
        calls.append(step)
        (revision / visual_review.REPORT).write_bytes(finished_report)
        if wait == 'update':
            app_update.write_pending_update(tmp_path, restart_factory=False)
        elif wait == 'pause':
            write_yaml_atomic(pause_file, {'reason': 'Fixture'})
        elif wait == 'incident':
            fingerprint = runner.agent_fingerprint(tmp_path, project, 'produce', '')
            incident = incidents.Incident('001', 'produce', 'dispatch',
                                          incidents.Target(file='storyboard/storyboard.yaml'),
                                          fingerprint, 'transient')
            assert waiting.enter_context(incidents.claim_incident(tmp_path, project.name, incident.key()))
        return AgentResult(slots[0].cli, True, False, log_dir / 'agent.log')

    deps = runner.RunDeps(create_project=lambda *_: project, read_state=lambda _: state,
                         reject_note=lambda _: None, invoke=invoke, python_steps={'produce': produce},
                         changed_code_paths=lambda _: [], shorts_plan_ready=lambda _: True,
                         posts_ready=lambda _: True)
    with ExitStack() as waiting:
        if wait == 'gpu':
            assert runner._GPU_THREAD_LOCK.acquire(blocking=False)
            waiting.callback(runner._GPU_THREAD_LOCK.release)
        if wait == 'update':
            from healthvideo.workflows.production_retry import record_agent_failure

            prior_fp = runner.agent_fingerprint(tmp_path, project, 'visual_review', '')
            record_agent_failure(
                tmp_path, project, 'visual_review', prior_fp, 'transient', RuntimeError('prior blip'),
            )
        first = runner.RunReport()
        runner._run_topic(tmp_path, deps, entry, first, once=True)

    assert calls == ['visual_review']
    assert first.blocked == []
    assert holds.block(tmp_path, project.name) is None
    assert not holds.read(holds.path_for(tmp_path, project.name), 'repair')
    assert 'visual_review' not in (holds.read(holds.path_for(tmp_path, project.name), 'steps') or {})
    assert diagnoses == []
    assert (revision / visual_review.REPORT).read_bytes() == finished_report
    app_update.clear_pending_update(tmp_path)
    pause_file.unlink(missing_ok=True)
    assert decision.next_action(tmp_path, project.name).step == 'produce'
    second = runner.RunReport()
    runner._run_topic(tmp_path, deps, entry, second, once=True)
    assert calls == ['visual_review', 'produce']
    assert second.blocked == []
    assert diagnoses == []


@pytest.mark.parametrize('failure_mode', ['invalid_report', 'paused'])
def test_matching_visual_report_skips_re_review_and_preserves_prior_on_failure(tmp_path, failure_mode):
    from datetime import UTC, datetime

    from healthvideo.agents import AgentResult
    from healthvideo.domain.gate_review import GateKind
    from healthvideo.domain.project_v2 import WorkflowState
    from healthvideo.domain.queue import QueueEntry
    from healthvideo.workflows import decision, holds, runner, visual_review
    from healthvideo.workflows.gate_review import approve_gate
    from tests.helpers import create_v2_project_fixture

    project = create_v2_project_fixture(tmp_path / 'projects', state=WorkflowState.AWAITING_MEDICAL_REVIEW)
    approve_gate(project, GateKind.MEDICAL, reviewer='Fixture', now=datetime.now(UTC))
    revision = project / 'revisions/001'
    manifest = AssetManifest.model_validate({'assets': [illustration_record()]})
    visual_review.ensure_candidates(revision, _board(), manifest, generate=_generate)
    submit(revision)
    prior_bytes = (revision / visual_review.REPORT).read_bytes()

    # An unprocessed report matching candidate_index_sha256 already routes to produce, not visual_review.
    assert visual_review.review_pending(project) is False
    assert decision.next_action(tmp_path, project.name).step == 'produce'

    # If a re-review still runs (e.g. forced) and fails validation or pauses, prior report stays intact.
    entry = QueueEntry(slug=project.name, title='Fixture', question='Q?', added='2026-12-06')
    pause_file = holds.path_for(tmp_path, project.name).with_name(runner.PAUSED_FILE)

    def invoke(slots, prompt, *, log_dir, step, **_):
        assert step == 'visual_review'
        if failure_mode == 'paused':
            write_yaml_atomic(revision / visual_review.REPORT, {'summary': 'Interrupted'})
            write_yaml_atomic(pause_file, {'reason': 'Doctor paused'})
        else:
            write_yaml_atomic(revision / visual_review.REPORT, {
                'candidate_index_sha256': '0' * 64,
                'inspected_images': [],
                'scenes': [],
            })
        return AgentResult(slots[0].cli, True, False, log_dir / 'agent.log')

    def fail_consume(_):
        visual_review.ensure_candidates(revision, _board(), manifest, generate=_generate)

    deps = runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda _: WorkflowState.MEDICALLY_APPROVED,
        reject_note=lambda _: None,
        invoke=invoke,
        python_steps={'produce': fail_consume},
        changed_code_paths=lambda _: [],
        shorts_plan_ready=lambda _: True,
        posts_ready=lambda _: True,
        visual_review_pending=lambda _: True,
    )
    report = runner.RunReport()
    runner._run_topic(tmp_path, deps, entry, report, once=True)
    assert (revision / visual_review.REPORT).read_bytes() == prior_bytes
    assert (report.blocked == []) if failure_mode == 'paused' else (report.blocked == [project.name])


def test_new_shot_illustration_is_generated_and_reviewed_without_replacing_old_png(tmp_path):
    from healthvideo.domain.asset_manifest import load_asset_manifest
    from healthvideo.workflows import visual_review
    from tests.render.test_input import _clinic_render_input

    payload = _clinic_render_input(tmp_path)
    manifest = load_asset_manifest(tmp_path / 'assets/asset-manifest.yaml')
    rice, clinic = manifest.assets
    scene, = payload.scenes
    before = _board().model_copy(update={'scenes': (scene.model_copy(update={
        'visual_assets': scene.visual_assets[:1], 'shots': (), 'resolved_shots': (),
    }),)})
    visual_review.ensure_candidates(tmp_path, before, manifest, generate=_generate)
    submit(tmp_path)
    original = visual_review.ensure_candidates(tmp_path, before, manifest, generate=_generate)
    assert visual_review.review_complete(tmp_path)
    old_sha = sha256_file(tmp_path / rice.path)
    render_board = Storyboard(title=payload.title, quality_profile=payload.quality_profile,
                              r5_contract=payload.r5_contract, scenes=payload.scenes)
    calls = []

    def generate(prompt, *, out, width, height, seed):
        calls.append(out)
        return _generate(prompt, out=out, width=width, height=height, seed=seed)

    # Both images appear in S01. The existing selection remains in place when
    # a fresh recipe is attached to S01_SH04 (default CLI provider draws 1 candidate).
    candidates = visual_review.ensure_candidates(tmp_path, render_board, manifest, generate=generate)
    assert len(calls) == 1
    existing, added = candidates['assets']
    assert existing['selected'] == original['assets'][0]['selected']
    assert existing['scenes'] == added['scenes'] == ['S01']
    assert sha256_file(tmp_path / rice.path) == old_sha
    assert 'asset_path' in visual_review.prepare_stale_review(tmp_path)
    contact = tmp_path / 'reviews/visual/contact-sheet.jpg'
    candidates['contact_sheet'] = {'path': contact.relative_to(tmp_path).as_posix(), 'sha256': sha256_file(contact)}
    write_yaml_atomic(tmp_path / visual_review.CANDIDATES, candidates)
    row = {'scene': 'S01', 'decision': 'select', 'selected': added['candidates'][0]['path'],
           'reason': 'Synthetic candidate for the clinic shot', 'layout_issues': []}
    report = {
        'candidate_index_sha256': sha256_file(tmp_path / visual_review.CANDIDATES),
        'inspected_images': [c['path'] for c in added['candidates']] + [candidates['contact_sheet']['path']],
        'scenes': [row],
    }
    write_yaml_atomic(tmp_path / visual_review.REPORT, report)
    with pytest.raises(ValueError, match='use asset_path'):
        visual_review.ensure_candidates(tmp_path, render_board, manifest, generate=generate)
    row['asset_path'] = clinic.path
    write_yaml_atomic(tmp_path / visual_review.REPORT, report)
    visual_review.ensure_candidates(tmp_path, render_board, manifest, generate=generate)
    assert visual_review.review_complete(tmp_path)
    assert len(calls) == 1
    assert sha256_file(tmp_path / rice.path) == old_sha
    assert sha256_file(tmp_path / clinic.path) == added['candidates'][0]['sha256']


@pytest.mark.parametrize('field', ['reason', 'layout_issues', 'style_issues', 'summary', 'overall', 'checked'])
def test_corrupt_visual_review_is_not_consumed(tmp_path, field):
    from healthvideo.workflows.visual_review import (
        CANDIDATES,
        REPORT,
        ensure_candidates,
    )

    manifest = AssetManifest.model_validate({'assets': [illustration_record()]})
    ensure_candidates(tmp_path, _board(), manifest, generate=_generate)
    submit(tmp_path)
    report = read_yaml(tmp_path / REPORT)
    bad = 'Kh?ng c? issue m? c?n x? l? trong v?ng n?y.'
    target = report['scenes'][0] if field in {'reason', 'layout_issues', 'style_issues'} else report
    target[field] = [bad] if field.endswith('issues') or field == 'checked' else bad
    write_yaml_atomic(tmp_path / REPORT, report)
    before = (tmp_path / CANDIDATES).read_bytes()
    with pytest.raises(ValueError, match=r'văn bản bị mất dấu \(mã hóa\)'):
        ensure_candidates(tmp_path, _board(), manifest, generate=_generate)
    assert (tmp_path / CANDIDATES).read_bytes() == before
    assert not (tmp_path / 'reviews/visual/review-00.yaml').exists()


def test_visual_review_preserves_utf8_and_real_question(tmp_path):
    from healthvideo.workflows.visual_review import REPORT, ensure_candidates

    manifest = AssetManifest.model_validate({'assets': [illustration_record()]})
    ensure_candidates(tmp_path, _board(), manifest, generate=_generate)
    submit(tmp_path)
    report = read_yaml(tmp_path / REPORT)
    report['scenes'][0]['reason'] = 'Vì sao? Hình khớp lời đọc. Xem https://example.org/a?b=c'
    write_yaml_atomic(tmp_path / REPORT, report)
    ensure_candidates(tmp_path, _board(), manifest, generate=_generate)
    assert read_yaml(tmp_path / 'reviews/visual/review-00.yaml') == report


def test_visual_review_reject_regenerates_then_falls_back(tmp_path):
    from healthvideo.workflows.visual_review import (
        apply_visual_fallbacks,
        ensure_candidates,
        review_complete,
    )

    manifest = AssetManifest.model_validate({'assets': [illustration_record()]})
    board = _board()
    for round_number in range(3):
        index = ensure_candidates(tmp_path, board, manifest, generate=_generate)
        assert index['assets'][0]['round'] == round_number
        assert not review_complete(tmp_path)
        submit(tmp_path, reject=True)
    index = ensure_candidates(tmp_path, board, manifest, generate=_generate)
    assert index['assets'][0]['round'] == 2
    assert index['assets'][0]['fallback'] == 'joint_fluid_urate_to_inflammation'
    assert review_complete(tmp_path)
    derived = apply_visual_fallbacks(tmp_path, board)
    assert derived.scenes[0].anatomy.subject == 'joint_fluid_urate_to_inflammation'
    assert not derived.scenes[0].visual_assets
    assert board.scenes[0].visual == 'whiteboard'


def test_non_gout_exhaustion_preserves_evidence_and_routes_to_fixer(tmp_path, monkeypatch):
    from healthvideo.domain.project_v2 import WorkflowState
    from healthvideo.workflows import (
        factory,
        incidents,
        production_retry,
        repair_service,
        visual_review,
    )
    from tests.helpers import write_block_fixture
    from tests.workflows.test_repair_service import _make_v2_project_in_state

    project = _make_v2_project_in_state(tmp_path / 'projects', WorkflowState.MEDICALLY_APPROVED)
    rev = project / 'revisions/001'
    board = _board()
    board = board.model_copy(update={'title': 'Fish bone', 'scenes': (
        board.scenes[0].model_copy(update={'narration': 'A fish bone.'}),
    )})
    manifest = AssetManifest.model_validate({'assets': [illustration_record()]})
    for round_number in range(3):
        visual_review.ensure_candidates(rev, board, manifest, generate=_generate)
        submit(rev, reject=True)
        report = read_yaml(rev / visual_review.REPORT)
        report['scenes'][0].update(
            reason=f'Rejection round {round_number}', new_prompt=f'Revised prompt {round_number}',
        )
        write_yaml_atomic(rev / visual_review.REPORT, report)
    for _ in range(3):
        with pytest.raises(incidents.IncidentError) as caught:
            visual_review.ensure_candidates(
                rev, board, manifest, generate=lambda *a, **kw: pytest.fail('must not regenerate'),
            )
        production_retry.record_failure(tmp_path, project, WorkflowState.MEDICALLY_APPROVED, caught.value)
    assert not visual_review.review_complete(rev)
    assert not visual_review.review_pending(project)
    assert not incidents.open_tickets(tmp_path)
    logs = tmp_path / 'topics/logs' / project.name
    monkeypatch.setattr(repair_service, '_active', lambda *_: False)
    monkeypatch.setattr(factory, 'wake_background', lambda *_: None)
    for expected in ('retry_requested', 'needs_attention'):
        write_block_fixture(logs / 'blocked.txt', str(caught.value))
        assert repair_service.repair_once(
            tmp_path, project.name, invoke=lambda *a, **kw: pytest.fail('must not call diagnose'),
        ) == expected
    ticket, = incidents.open_tickets(tmp_path)
    assert ticket['klass'] == 'content_quality'
    guidance = read_yaml(logs / 'leader-guidance.yaml')
    assert guidance['scenes'] == ['S01']
    assert guidance['step'] == 'revise_product'
    assert repair_service.doctor_questions.open_question(tmp_path, project.name) is None
    ticket, = incidents.open_tickets(tmp_path)
    for output in (guidance['brief'], ticket['cause']):
        assert 'Revised prompt 1' in output
        assert all(f'Rejection round {i}' in output for i in range(3))
    replacement = board.model_copy(update={'scenes': (
        board.scenes[0].model_copy(update={'visual_assets': ()}),
    )})
    visual_review.ensure_candidates(rev, replacement, manifest, generate=_generate)
    assert visual_review.review_complete(rev)
    assert (rev / 'reviews/visual/review-02.yaml').is_file()


def test_asset_ticket_png_with_unchanged_recipe_goes_to_visual_review(tmp_path):
    from healthvideo.workflows import incidents, visual_review
    from tests.helpers import create_v2_project_fixture

    project = create_v2_project_fixture(tmp_path / 'projects')
    rev = project / 'revisions/001'
    record = illustration_record()
    name = record['path']
    write_yaml_atomic(rev / 'assets/asset-manifest.yaml', {'assets': [record]})
    manifest = AssetManifest.model_validate({'assets': [record]})
    board = _board()
    index = visual_review.ensure_candidates(rev, board, manifest, generate=_generate)
    first_candidate = index['assets'][0]['candidates'][0]
    index['assets'][0].update(needs_asset=True, exhausted_review_count=3)
    write_yaml_atomic(rev / visual_review.CANDIDATES, index)
    held = incidents.Incident(
        '001', 'produce', visual_review.EXHAUSTED_CODE,
        incidents.Target(file='storyboard/storyboard.yaml'), 'fixture', 'code_defect',
    )
    ticket = incidents.open_ticket(tmp_path, project.name, held, cause=f'Thay {name}')
    png = rev / name
    with Image.open(png) as image:
        size = image.size
    Image.new('RGB', size, (30, 50, 70)).save(png)
    incidents.close_ticket(tmp_path, ticket.stem, assets=True)

    reviewed = visual_review.ensure_candidates(
        rev, board, manifest, generate=lambda *a, **kw: pytest.fail('Use the supplied PNG'),
    )
    replacement = reviewed['assets'][0]['candidates'][0]
    assert replacement['sha256'] == sha256_file(png)
    assert reviewed['assets'][0]['ticket_replacement_sha256'] == sha256_file(png)
    assert sha256_file(rev / first_candidate['path']) == first_candidate['sha256']
    assert not visual_review.review_complete(rev)


def test_ticket_replacement_survives_recipe_change_and_overwritten_official_png(tmp_path):
    from healthvideo.workflows import gate_review, incidents, visual_review
    from tests.helpers import create_v2_project_fixture

    project = create_v2_project_fixture(tmp_path / 'projects')
    rev = project / 'revisions/001'
    record = illustration_record()
    name = record['path']
    manifest_path = rev / 'assets/asset-manifest.yaml'
    write_yaml_atomic(manifest_path, {'assets': [record]})
    manifest = AssetManifest.model_validate({'assets': [record]})
    board = _board()
    index = visual_review.ensure_candidates(rev, board, manifest, generate=_generate)
    index['assets'][0].update(needs_asset=True, exhausted_review_count=3, round=2)
    write_yaml_atomic(rev / visual_review.CANDIDATES, index)

    manifest_bytes_before = manifest_path.read_bytes()
    gate_hashes_before = gate_review.hash_reviewed_artifacts(
        gate_review.medical_reviewed_paths(rev), revision_root=rev,
    )

    held = incidents.Incident(
        '001', 'produce', visual_review.EXHAUSTED_CODE,
        incidents.Target(file='storyboard/storyboard.yaml'), 'fixture', 'code_defect',
    )
    ticket = incidents.open_ticket(tmp_path, project.name, held, cause=f'Thay {name}')
    png = rev / name
    with Image.open(png) as image:
        size = image.size
    Image.new('RGB', size, (30, 50, 70)).save(png)
    expected_sha = sha256_file(png)
    incidents.close_ticket(tmp_path, ticket.stem, assets=True)

    # Backup by SHA is persisted at close time.
    backup = rev / visual_review.TICKET_REPLACEMENTS_DIR / f'{expected_sha}.png'
    assert backup.is_file() and sha256_file(backup) == expected_sha

    # Even if the official PNG is overwritten before ensure_candidates runs, SHA backup restores it.
    Image.new('RGB', size, (210, 20, 20)).save(png)
    assert sha256_file(png) != expected_sha
    forbid_flux = lambda *a, **kw: pytest.fail('FLUX must not run when ticket replacement is valid')

    first_pass = visual_review.ensure_candidates(rev, board, manifest, generate=forbid_flux)
    assert first_pass['assets'][0]['ticket_replacement_sha256'] == expected_sha
    assert [c['sha256'] for c in first_pass['assets'][0]['candidates']] == [expected_sha]
    assert sha256_file(png) == expected_sha

    # Recipe change + overwritten official PNG: ticket_replacement_sha256 and image survive candidates.yaml rewrite.
    Image.new('RGB', size, (90, 90, 10)).save(png)
    changed_manifest = AssetManifest.model_validate({
        'assets': [{**record, 'prompt': 'Changed recipe prompt', 'seed': 99999}],
    })
    second_pass = visual_review.ensure_candidates(rev, board, changed_manifest, generate=forbid_flux)
    assert second_pass['recipes_sha256'] != first_pass['recipes_sha256']
    assert second_pass['assets'][0]['ticket_replacement_sha256'] == expected_sha
    assert [c['sha256'] for c in second_pass['assets'][0]['candidates']] == [expected_sha]
    assert sha256_file(png) == expected_sha
    assert read_yaml(rev / visual_review.CANDIDATES)['assets'][0]['ticket_replacement_sha256'] == expected_sha

    # On-disk manifest and medical gate hashes never changed.
    assert manifest_path.read_bytes() == manifest_bytes_before
    assert gate_review.hash_reviewed_artifacts(
        gate_review.medical_reviewed_paths(rev), revision_root=rev,
    ) == gate_hashes_before

    # Once art_director selects the candidate, review completes and the pending mark is retired.
    submit(rev)
    accepted = visual_review.ensure_candidates(rev, board, changed_manifest, generate=forbid_flux)
    assert visual_review.review_complete(rev)
    assert 'ticket_replacement_sha256' not in accepted['assets'][0]
    assert sha256_file(png) == expected_sha


def test_ticket_replacement_explicit_rejection_retires_mark_without_flux_regeneration(tmp_path):
    from healthvideo.workflows import incidents, visual_review
    from tests.helpers import create_v2_project_fixture

    project = create_v2_project_fixture(tmp_path / 'projects')
    rev = project / 'revisions/001'
    record = illustration_record()
    name = record['path']
    write_yaml_atomic(rev / 'assets/asset-manifest.yaml', {'assets': [record]})
    manifest = AssetManifest.model_validate({'assets': [record]})
    board = _board()
    board = board.model_copy(update={'title': 'Vitamin C', 'scenes': (
        board.scenes[0].model_copy(update={'narration': 'Một viên C sủi.'}),
    )})
    index = visual_review.ensure_candidates(rev, board, manifest, generate=_generate)
    index['assets'][0].update(needs_asset=True, exhausted_review_count=3, round=2)
    write_yaml_atomic(rev / visual_review.CANDIDATES, index)
    held = incidents.Incident(
        '001', 'produce', visual_review.EXHAUSTED_CODE,
        incidents.Target(file='storyboard/storyboard.yaml'), 'fixture', 'code_defect',
    )
    ticket = incidents.open_ticket(tmp_path, project.name, held, cause=f'Thay {name}')
    png = rev / name
    with Image.open(png) as image:
        size = image.size
    Image.new('RGB', size, (40, 60, 80)).save(png)
    incidents.close_ticket(tmp_path, ticket.stem, assets=True)

    forbid_flux = lambda *a, **kw: pytest.fail('FLUX must not regenerate after ticket replacement rejection')
    visual_review.ensure_candidates(rev, board, manifest, generate=forbid_flux)
    submit(rev, reject=True)
    with pytest.raises(incidents.IncidentError) as caught:
        visual_review.ensure_candidates(rev, board, manifest, generate=forbid_flux)
    assert caught.value.incident.code == visual_review.EXHAUSTED_CODE
    after = read_yaml(rev / visual_review.CANDIDATES)['assets'][0]
    assert after.get('needs_asset') is True
    assert 'ticket_replacement_sha256' not in after


def test_requeue_assets_cli_recovers_lost_mark_from_flux_retry_cache(tmp_path):
    import shutil

    from typer.testing import CliRunner

    from healthvideo.cli import app
    from healthvideo.workflows import (
        gate_review,
        incidents,
        review_budget,
        visual_review,
    )
    from tests.helpers import create_v2_project_fixture

    project = create_v2_project_fixture(tmp_path / 'projects')
    rev = project / 'revisions/001'
    write_yaml_atomic(rev / 'workflow/standards.yaml', {'quality_standard': {'profile': 'r5_v1'}})
    record = illustration_record()
    name = record['path']
    manifest_path = rev / 'assets/asset-manifest.yaml'
    write_yaml_atomic(manifest_path, {'assets': [record]})
    manifest = AssetManifest.model_validate({'assets': [record]})
    board = _board()
    index = visual_review.ensure_candidates(rev, board, manifest, generate=_generate)
    index['assets'][0].update(needs_asset=True, exhausted_review_count=3, round=2)
    write_yaml_atomic(rev / visual_review.CANDIDATES, index)

    held = incidents.Incident(
        '001', 'produce', visual_review.EXHAUSTED_CODE,
        incidents.Target(file='storyboard/storyboard.yaml'), 'fixture', 'code_defect',
    )
    ticket = incidents.open_ticket(tmp_path, project.name, held, cause=f'Thay {name}')
    png = rev / name
    with Image.open(png) as image:
        size = image.size
    retry_cached = tmp_path / 'cache/flux-retry/park/candidate-3.png'
    retry_cached.parent.mkdir(parents=True, exist_ok=True)
    Image.new('RGB', size, (18, 48, 74)).save(retry_cached)
    shutil.copyfile(retry_cached, png)
    expected_sha = sha256_file(retry_cached)
    incidents.close_ticket(tmp_path, ticket.stem, assets=True)

    manifest_bytes_before = manifest_path.read_bytes()
    gate_hashes_before = gate_review.hash_reviewed_artifacts(
        gate_review.medical_reviewed_paths(rev), revision_root=rev,
    )

    # Simulate pre-fix corruption: backup missing, official PNG overwritten by FLUX, candidates.yaml lost mark,
    # unconsumed stale visual-review.yaml present, and visual review budget exhausted.
    shutil.rmtree(rev / visual_review.TICKET_REPLACEMENTS_DIR, ignore_errors=True)
    Image.new('RGB', size, (220, 100, 10)).save(png)
    corrupted = read_yaml(rev / visual_review.CANDIDATES)
    corrupted['assets'][0].pop('ticket_replacement_sha256', None)
    corrupted['assets'][0].pop('needs_asset', None)
    corrupted['assets'][0]['round'] = 1
    write_yaml_atomic(rev / visual_review.CANDIDATES, corrupted)
    write_yaml_atomic(rev / visual_review.REPORT, {'candidate_index_sha256': 'stale', 'scenes': []})
    for idx in range(5):
        eid = f'exhaust-{idx}'
        review_budget.consume_review_budget(rev, 'visual', eid)
        write_yaml_atomic(rev / 'reviews/review-budget.yaml', {
            'version': 1,
            'stages': {'visual': [
                {'event_id': f'e{i}', 'report_sha256': f'{i:064x}', 'input_sha256': f'{i:064x}',
                 'recorded_result': {'passed': False, 'issues': [{'issue_id': f'id-{i}'}]},
                 'evidence': {'passed': False, 'issues': [{'issue_id': f'id-{i}'}]}}
                for i in range(5)
            ]},
        })
        break
    assert review_budget.review_budget_status(rev, 'visual')['exhausted'] is True

    cli = CliRunner()
    res = cli.invoke(app, ['ticket', 'requeue-assets', ticket.stem, '--root', str(tmp_path)])
    assert res.exit_code == 0, res.output
    assert not (rev / visual_review.REPORT).exists()
    assert review_budget.review_budget_status(rev, 'visual')['exhausted'] is False

    recovered = visual_review.ensure_candidates(
        rev, board, manifest, generate=lambda *a, **kw: pytest.fail('Must use requeued PNG'),
    )
    assert recovered['assets'][0]['ticket_replacement_sha256'] == expected_sha
    assert [c['sha256'] for c in recovered['assets'][0]['candidates']] == [expected_sha]
    assert sha256_file(png) == expected_sha
    assert manifest_path.read_bytes() == manifest_bytes_before
    assert gate_review.hash_reviewed_artifacts(
        gate_review.medical_reviewed_paths(rev), revision_root=rev,
    ) == gate_hashes_before


def test_visual_review_binds_inspected_candidate_bytes_and_selection(tmp_path):
    from healthvideo.workflows.visual_review import ensure_candidates, review_complete

    manifest = AssetManifest.model_validate({'assets': [illustration_record()]})
    ensure_candidates(tmp_path, _board(), manifest, generate=_generate)
    submit(tmp_path)
    ensure_candidates(tmp_path, _board(), manifest, generate=_generate)
    assert review_complete(tmp_path)
    index = read_yaml(tmp_path / 'reviews/visual/candidates.yaml')
    candidate = tmp_path / index['assets'][0]['selected']
    candidate.write_bytes(b'tampered')
    with pytest.raises(ValueError, match='changed'):
        ensure_candidates(tmp_path, _board(), manifest, generate=_generate)


def test_visual_review_requires_all_images_and_contact_sheet(tmp_path):
    from healthvideo.workflows.visual_review import REPORT, ensure_candidates

    manifest = AssetManifest.model_validate({'assets': [illustration_record()]})
    ensure_candidates(tmp_path, _board(), manifest, generate=_generate)
    submit(tmp_path)
    report = read_yaml(tmp_path / REPORT)
    report['inspected_images'] = []
    write_yaml_atomic(tmp_path / REPORT, report)
    with pytest.raises(ValueError, match='inspect'):
        ensure_candidates(tmp_path, _board(), manifest, generate=_generate)


def test_visual_review_selection_cannot_change_after_consumption(tmp_path):
    from healthvideo.visuals import flux
    from healthvideo.workflows.visual_review import (
        CANDIDATES,
        ensure_candidates,
        review_complete,
    )

    manifest = AssetManifest.model_validate({'assets': [illustration_record()]})
    ensure_candidates(tmp_path, _board(), manifest, provider=flux, generate=_generate)
    submit(tmp_path)
    ensure_candidates(tmp_path, _board(), manifest, provider=flux, generate=_generate)
    index = read_yaml(tmp_path / CANDIDATES)
    index['assets'][0]['selected'] = index['assets'][0]['candidates'][0]['path']
    write_yaml_atomic(tmp_path / CANDIDATES, index)
    assert not review_complete(tmp_path)


@pytest.mark.parametrize('change', ['omit', 'reopen', 'safety'])
def test_followup_visual_review_preserves_accepted_scene(tmp_path, change):
    from healthvideo.workflows.visual_review import (
        CANDIDATES,
        REPORT,
        ensure_candidates,
    )

    manifest = AssetManifest.model_validate({'assets': [illustration_record()]})
    ensure_candidates(tmp_path, _board(), manifest, generate=_generate)
    submit(tmp_path)
    ensure_candidates(tmp_path, _board(), manifest, generate=_generate)
    selected = read_yaml(tmp_path / CANDIDATES)['assets'][0]['selected']
    submit(tmp_path)
    report = read_yaml(tmp_path / REPORT)
    if change == 'omit':
        report['scenes'] = []
    elif change == 'reopen':
        report['scenes'][0].update(decision='reject', selected=None, new_prompt='different')
    else:
        report['scenes'][0]['blocking_safety'] = True
    write_yaml_atomic(tmp_path / REPORT, report)
    if change == 'safety':
        with pytest.raises(ValueError, match='blocking_safety'):
            ensure_candidates(tmp_path, _board(), manifest, generate=_generate)
    else:
        ensure_candidates(tmp_path, _board(), manifest, generate=_generate)
        assert read_yaml(tmp_path / CANDIDATES)['assets'][0]['selected'] == selected
        if change == 'reopen':
            saved = read_yaml(tmp_path / REPORT)
            assert saved['scenes'][0]['selected'] == selected
            assert saved['dropped_issues'][0]['issue']['decision'] == 'reject'
            assert saved['dropped_issues'][0]['reason']


def test_early_safety_stop_routes_as_content_stop_not_code_defect(tmp_path):
    # PYH-001 rev 004 (2026-12-11 22:43): the reviewer stopped on a medical-safety doubt
    # with a report-level flag, no scenes and only part of the images inspected.
    from healthvideo.workflows import incidents
    from healthvideo.workflows.visual_review import (
        CANDIDATES,
        REPORT,
        ensure_candidates,
    )

    manifest = AssetManifest.model_validate({'assets': [illustration_record()]})
    ensure_candidates(tmp_path, _board(), manifest, generate=_generate)
    submit(tmp_path)
    report = read_yaml(tmp_path / REPORT)
    report.update(blocking_safety=True, blocking_reason='Mũi tên gợi khối u hút cơ, trái lời N14.',
                  scenes=[], inspected_images=[read_yaml(tmp_path / CANDIDATES)['contact_sheet']['path']])
    write_yaml_atomic(tmp_path / REPORT, report)
    with pytest.raises(incidents.ValidationIncidentError) as caught:
        ensure_candidates(tmp_path, _board(), manifest, generate=_generate)
    incident = caught.value.incident
    assert incident.code == 'visual_review.editorial_stop'
    assert incident.klass == 'content_quality'
    assert incidents.review_stage(incident) == 'visual'
    assert 'khối u hút cơ' in incident.message
    # The stop consumes the report, so the rebuild after the repair is not re-blocked by it.
    assert not (tmp_path / REPORT).exists()
    assert list((tmp_path / 'reviews/visual').glob('safety-stop-*.yaml'))
    ensure_candidates(tmp_path, _board(), manifest, generate=_generate)


def test_review_waits_for_requested_rebuild(tmp_path, monkeypatch):
    # PYH-001 2026-12-12: after the S13 board repair the factory reviewed the pre-repair
    # contact sheet instead of re-rendering, and the reviewer flagged the old S13 again.
    from types import SimpleNamespace

    from healthvideo.workflows import product_review, visual_review
    from healthvideo.workflows.visual_review import REPORT, ensure_candidates

    rev = tmp_path / 'rev'
    project = tmp_path / 'project'
    project.mkdir()
    (project / 'project.yaml').write_text('slug: p\n', encoding='utf-8')
    monkeypatch.setattr(visual_review, 'resolve_project_layout', lambda _: SimpleNamespace(artifact_root=rev))
    manifest = AssetManifest.model_validate({'assets': [illustration_record()]})
    ensure_candidates(rev, _board(), manifest, generate=_generate)
    submit(rev)
    (rev / REPORT).unlink()
    assert visual_review.review_pending(project)
    write_yaml_atomic(rev / product_review.REBUILD_MARKER, {'version': 1, 'reason': 'validated_product_repair'})
    assert not visual_review.review_pending(project)


def test_review_waits_for_stale_render(tmp_path, monkeypatch):
    # PYH-001 2026-12-12: revise_production changed S14/S15 and the reviewer was sent the 00:25 cut.
    from types import SimpleNamespace

    from healthvideo.workflows import product_review, visual_review
    from healthvideo.workflows.visual_review import REPORT, ensure_candidates

    rev = tmp_path / 'rev'
    project = tmp_path / 'project'
    project.mkdir()
    (project / 'project.yaml').write_text('slug: p\n', encoding='utf-8')
    monkeypatch.setattr(visual_review, 'resolve_project_layout', lambda _: SimpleNamespace(artifact_root=rev))
    manifest = AssetManifest.model_validate({'assets': [illustration_record()]})
    ensure_candidates(rev, _board(), manifest, generate=_generate)
    submit(rev)
    (rev / REPORT).unlink()
    assert visual_review.review_pending(project)
    monkeypatch.setattr(product_review, 'render_is_stale', lambda _project: True)
    assert visual_review.review_pending(project)  # no cut yet: the review may run on candidates
    (rev / product_review.RENDER_MANIFEST).parent.mkdir(parents=True, exist_ok=True)
    (rev / product_review.RENDER_MANIFEST).write_text('{}', encoding='utf-8')
    assert not visual_review.review_pending(project)


def test_unreserved_report_is_archived_not_fatal(tmp_path):
    # PYH-001 2026-12-12: pausing cancelled a visual review after it wrote its report; produce then
    # failed on "Review budget reservation missing" until a dev ticket was closed.
    from healthvideo.workflows import review_budget
    from healthvideo.workflows.visual_review import REPORT, ensure_candidates

    rev = tmp_path / 'rev'
    manifest = AssetManifest.model_validate({'assets': [illustration_record()]})
    ensure_candidates(rev, _board(), manifest, generate=_generate)
    review_budget.consume_review_budget(rev, 'visual', 'cancelled')
    submit(rev)
    report = read_yaml(rev / REPORT)
    report['scenes'][0]['reason'] = 'written by a cancelled job'
    write_yaml_atomic(rev / REPORT, report)

    ensure_candidates(rev, _board(), manifest, generate=_generate)
    assert not (rev / REPORT).exists()
    assert list((rev / 'reviews/visual').glob('unreserved-*.yaml'))


def test_reapproved_narration_invalidates_visual_review(tmp_path):
    from healthvideo.workflows.visual_review import (
        REPORT,
        ensure_candidates,
        review_complete,
    )

    manifest = AssetManifest.model_validate({'assets': [illustration_record()]})
    board = _board()
    ensure_candidates(tmp_path, board, manifest, generate=_generate)
    submit(tmp_path)
    ensure_candidates(tmp_path, board, manifest, generate=_generate)
    changed = board.model_copy(update={'scenes': (board.scenes[0].model_copy(update={
        'narration': 'Gout cần giải thích lại bằng ngữ cảnh đã duyệt mới.',
    }),)})
    ensure_candidates(tmp_path, changed, manifest, generate=_generate)
    assert not review_complete(tmp_path)
    assert not (tmp_path / REPORT).exists()
    assert list((tmp_path / 'reviews/visual').glob('stale-review-*.yaml'))


def test_contact_sheets_sample_each_scene_and_beat_and_bind_final_render(tmp_path):
    from healthvideo.workflows.visual_review import CANDIDATES, prepare_contact_sheet

    (tmp_path / 'renders').mkdir()
    (tmp_path / 'renders/video.mp4').write_bytes(b'final selected candidate render')
    (tmp_path / 'renders/render-manifest.json').write_text('{}')
    (tmp_path / 'renders/render-input.json').write_text(json.dumps({'fps': 30, 'scenes': [
        {'start_frame': 0, 'duration_frames': 30, 'beats': []},
        {'start_frame': 30, 'duration_frames': 17000, 'beats': [{'start_frame': 90}]},
    ]}))
    write_yaml_atomic(tmp_path / CANDIDATES, {'assets': []})
    index_bytes = (tmp_path / CANDIDATES).read_bytes()

    def ffmpeg(argv, **kwargs):
        assert 'eq(n\\,15)' in argv[argv.index('-vf') + 1]
        assert 'eq(n\\,129)' in argv[argv.index('-vf') + 1]
        assert 'eq(n\\,8530)' in argv[argv.index('-vf') + 1]
        Path(argv[-1].replace('%03d', '001')).write_bytes(b'contact sheet')
        return CompletedProcess(argv, 0, '', '')

    prepare_contact_sheet(tmp_path, runner=ffmpeg, final=True)
    final = read_yaml(tmp_path / 'reviews/visual/final-contact-sheets.yaml')
    assert final['render_sha256'] == sha256_file(tmp_path / 'renders/video.mp4')
    assert final['render_manifest_sha256'] == sha256_file(tmp_path / 'renders/render-manifest.json')
    assert (tmp_path / CANDIDATES).read_bytes() == index_bytes


@pytest.mark.skipif(shutil.which('ffmpeg') is None, reason='needs ffmpeg')
@pytest.mark.real_process
def test_contact_sheet_survives_more_than_100_sampled_frames(tmp_path):
    """Regression 2026-11-13: gout's beats produced >100 select terms and FFmpeg refused them."""
    import subprocess

    from healthvideo.workflows.visual_review import CANDIDATES, prepare_contact_sheet

    (tmp_path / 'renders').mkdir()
    subprocess.run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-y', '-f', 'lavfi',
                    '-i', 'testsrc=size=160x90:rate=30', '-t', '20', str(tmp_path / 'renders/video.mp4')],
                   check=True)
    beats = [{'start_frame': frame} for frame in range(0, 560, 4)]
    (tmp_path / 'renders/render-input.json').write_text(json.dumps({'fps': 30, 'scenes': [
        {'start_frame': 0, 'duration_frames': 600, 'beats': beats}]}))
    write_yaml_atomic(tmp_path / CANDIDATES, {'assets': []})

    prepare_contact_sheet(tmp_path)

    assert len(list((tmp_path / 'reviews/visual').glob('contact-sheet-*.jpg'))) == 6


def test_visual_review_accepts_valid_style_codes_and_mascot_pose(tmp_path):
    from healthvideo.workflows.visual_review import (
        REPORT,
        STYLE_ERROR_CODES,
        ensure_candidates,
        review_complete,
        validate_style_issues,
    )

    manifest = AssetManifest.model_validate({'assets': [illustration_record()]})
    ensure_candidates(tmp_path, _board(), manifest, generate=_generate)
    submit(tmp_path)
    report = read_yaml(tmp_path / REPORT)
    report['scenes'][0].update(
        mascot_pose='explain',
        style_issues=[
            'style_palette: có màu đỏ báo động',
            {'code': 'style_stroke', 'detail': 'có bóng đổ 3D'},
        ],
        layout_issues=['style_caption: phụ đề chạm nhãn'],
    )
    write_yaml_atomic(tmp_path / REPORT, report)
    assert validate_style_issues(report['scenes'][0]) == [
        'style_palette', 'style_stroke', 'style_caption',
    ]
    assert {'style_palette', 'style_typography', 'style_mascot_pose', 'style_stroke',
            'style_medical_art', 'style_caption', 'style_zoom', 'style_hands', 'style_rights'} <= set(STYLE_ERROR_CODES)
    ensure_candidates(tmp_path, _board(), manifest, generate=_generate)
    assert review_complete(tmp_path)


def test_visual_review_accepts_style_hands_on_reject(tmp_path):
    from healthvideo.workflows.visual_review import (
        REPORT,
        STYLE_ERROR_CODES,
        ensure_candidates,
        review_complete,
        validate_style_issues,
    )

    assert 'style_hands' in STYLE_ERROR_CODES
    assert STYLE_ERROR_CODES['style_hands']
    assert validate_style_issues({
        'decision': 'reject',
        'style_issues': [
            'style_hands: bàn tay 6 ngón',
            {'code': 'style_hands', 'detail': 'ngón dính vào tờ giấy'},
        ],
    }) == ['style_hands']

    manifest = AssetManifest.model_validate({'assets': [illustration_record()]})
    board = _board()
    ensure_candidates(tmp_path, board, manifest, generate=_generate)
    submit(tmp_path, reject=True)
    report = read_yaml(tmp_path / REPORT)
    report['scenes'][0].update(
        style_issues=['style_hands: cả ba ứng viên đều có 6 ngón dính tờ giấy'],
        new_prompt='Lab report resting flat on wooden desk, no hands in frame, no text',
    )
    write_yaml_atomic(tmp_path / REPORT, report)
    index = ensure_candidates(tmp_path, board, manifest, generate=_generate)
    assert index['assets'][0]['round'] == 1
    assert index['assets'][0]['prompt'] == (
        'Lab report resting flat on wooden desk, no hands in frame, no text'
    )
    assert not review_complete(tmp_path)


@pytest.mark.parametrize('patch', [
    {'style_issues': ['style_hands: bàn tay 4 ngón']},
    {'style_issues': [{'code': 'style_hands', 'detail': 'ngón quá dài, dính nhau'}]},
    {'layout_issues': ['style_hands: cổ tay không liền mạch']},
])
def test_visual_review_rejects_select_with_style_hands(tmp_path, patch):
    from healthvideo.workflows.visual_review import (
        REPORT,
        ensure_candidates,
        review_complete,
    )

    manifest = AssetManifest.model_validate({'assets': [illustration_record()]})
    board = _board()
    ensure_candidates(tmp_path, board, manifest, generate=_generate)
    submit(tmp_path)
    report = read_yaml(tmp_path / REPORT)
    report['scenes'][0].update(patch)
    write_yaml_atomic(tmp_path / REPORT, report)
    with pytest.raises(ValueError, match='style_hands'):
        ensure_candidates(tmp_path, board, manifest, generate=_generate)
    assert not review_complete(tmp_path)


def test_visual_review_prompt_requires_hand_anatomy_check():
    repo_root = Path(__file__).resolve().parents[2]
    vr_prompt = (repo_root / 'src/healthvideo/prompts/visual_review.md').read_text(encoding='utf-8')
    sb_prompt = (repo_root / 'src/healthvideo/prompts/storyboard_design.md').read_text(encoding='utf-8')
    for token in ('style_hands', '5 ngón', 'ngón cái', 'cổ tay', 'reject', 'new_prompt'):
        assert token in vr_prompt
    assert 'hands partially out of frame / hidden' in sb_prompt


def test_visual_review_accepts_style_rights_on_reject(tmp_path):
    from healthvideo.workflows.visual_review import (
        REPORT,
        STYLE_ERROR_CODES,
        ensure_candidates,
        review_complete,
        validate_style_issues,
    )

    assert 'style_rights' in STYLE_ERROR_CODES
    assert STYLE_ERROR_CODES['style_rights']
    assert validate_style_issues({
        'decision': 'reject',
        'style_issues': [
            'style_rights: chai thuốc có logo và nhãn thương hiệu',
            {'code': 'style_rights', 'detail': 'khuôn mặt người thật dễ nhận ra'},
        ],
    }) == ['style_rights']

    manifest = AssetManifest.model_validate({'assets': [illustration_record()]})
    board = _board()
    ensure_candidates(tmp_path, board, manifest, generate=_generate)
    submit(tmp_path, reject=True)
    report = read_yaml(tmp_path / REPORT)
    report['scenes'][0].update(
        style_issues=['style_rights: lọ thuốc in nhãn thương hiệu rõ nét'],
        new_prompt='Plain medicine bottle with blank unbranded label on wooden desk, no text',
    )
    write_yaml_atomic(tmp_path / REPORT, report)
    index = ensure_candidates(tmp_path, board, manifest, generate=_generate)
    assert index['assets'][0]['round'] == 1
    assert index['assets'][0]['prompt'] == (
        'Plain medicine bottle with blank unbranded label on wooden desk, no text'
    )
    assert not review_complete(tmp_path)


@pytest.mark.parametrize('patch', [
    {'style_issues': ['style_rights: có logo thương hiệu trên hộp thuốc']},
    {'style_issues': [{'code': 'style_rights', 'detail': 'nhân vật hoạt hình có bản quyền'}]},
    {'layout_issues': ['style_rights: khuôn mặt người thật dễ nhận ra']},
])
def test_visual_review_rejects_select_with_style_rights(tmp_path, patch):
    from healthvideo.workflows.visual_review import (
        REPORT,
        ensure_candidates,
        review_complete,
    )

    manifest = AssetManifest.model_validate({'assets': [illustration_record()]})
    board = _board()
    ensure_candidates(tmp_path, board, manifest, generate=_generate)
    submit(tmp_path)
    report = read_yaml(tmp_path / REPORT)
    report['scenes'][0].update(patch)
    write_yaml_atomic(tmp_path / REPORT, report)
    with pytest.raises(ValueError, match='style_rights'):
        ensure_candidates(tmp_path, board, manifest, generate=_generate)
    assert not review_complete(tmp_path)


def test_visual_review_prompt_requires_rights_and_brand_check():
    repo_root = Path(__file__).resolve().parents[2]
    vr_prompt = (repo_root / 'src/healthvideo/prompts/visual_review.md').read_text(encoding='utf-8')
    for token in (
        'style_rights',
        'logo',
        'nhãn hiệu',
        'thương hiệu',
        'khuôn mặt người thật',
        'bản quyền',
        'reject',
        'new_prompt',
    ):
        assert token in vr_prompt


def test_image_prompting_guide_follows_style_a_and_affirmative_flux_rules():
    repo_root = Path(__file__).resolve().parents[2]
    guide = (repo_root / 'docs/reference/image-prompting.md').read_text(encoding='utf-8')
    lowered = guide.lower()
    for forbidden in ('directional shading', 'cel-shading', 'warm cream', 'two-tone shading'):
        assert forbidden not in lowered
    assert '#F7F4EC' in guide
    assert '#12304A' in guide


@pytest.mark.parametrize(('patch', 'match'), [
    ({'style_issues': ['style_unknown_code']}, 'Unknown style error code'),
    ({'style_issues': [{'code': 'not_a_style_code'}]}, 'Unknown style error code'),
    ({'layout_issues': ['style_bogus: sai']}, 'Unknown style error code'),
    ({'mascot_pose': 'dancing_wildly'}, 'Unknown mascot_pose'),
])
def test_visual_review_rejects_invalid_style_code_or_pose(tmp_path, patch, match):
    from healthvideo.workflows.visual_review import REPORT, ensure_candidates

    manifest = AssetManifest.model_validate({'assets': [illustration_record()]})
    ensure_candidates(tmp_path, _board(), manifest, generate=_generate)
    submit(tmp_path)
    report = read_yaml(tmp_path / REPORT)
    report['scenes'][0].update(patch)
    write_yaml_atomic(tmp_path / REPORT, report)
    with pytest.raises(ValueError, match=match):
        ensure_candidates(tmp_path, _board(), manifest, generate=_generate)


def test_ensure_candidates_restores_locked_across_renumbering_and_narrow_hash(tmp_path):
    """Reproduce thay-men-gan regression: slot shift preserves locked candidates & narrows recipes hash."""
    import hashlib

    from healthvideo.workflows.visual_review import (
        CANDIDATES,
        ensure_candidates,
        prepare_contact_sheet,
        review_complete,
    )

    def solid_png(path: Path, color: str) -> str:
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new('RGB', (1080, 1920), color).save(path)
        return sha256_file(path)

    # Prior layout: asset-00 = lab-slip (selected candidate-2), asset-01 = product-choice (removed),
    # asset-02 = prescription-review (round-1 candidate-3 locked!).
    lab_cand2 = tmp_path / 'reviews/visual/asset-00/round-0/candidate-2.png'
    lab_cand1 = tmp_path / 'reviews/visual/asset-00/round-0/candidate-1.png'
    lab_sha = solid_png(lab_cand2, 'green')
    solid_png(lab_cand1, 'red')

    pr_cand3 = tmp_path / 'reviews/visual/asset-02/round-1/candidate-3.png'
    pr_cand1 = tmp_path / 'reviews/visual/asset-02/round-1/candidate-1.png'
    pr_sha = solid_png(pr_cand3, 'blue')
    solid_png(pr_cand1, 'yellow')

    # Corrupt working copies on disk (as observed on thay-men-gan 2026-11-19 15:50:58).
    solid_png(tmp_path / 'assets/illustrations/lab-slip.png', 'red')
    solid_png(tmp_path / 'assets/illustrations/prescription-review.png', 'yellow')

    board = Storyboard.model_validate({
        'title': 'Men gan',
        'scenes': [
            {
                'id': 'S01', 'start_frame': 0, 'duration_frames': 90,
                'narration': 'Xét nghiệm', 'visual': 'whiteboard', 'on_screen_text': 'Lab slip',
                'visual_assets': [{'path': 'assets/illustrations/lab-slip.png', 'role': 'whiteboard'}],
            },
            {
                'id': 'S02', 'start_frame': 90, 'duration_frames': 90,
                'narration': 'Không dùng minh họa', 'visual': 'whiteboard', 'on_screen_text': 'Text only',
            },
            {
                'id': 'S03', 'start_frame': 180, 'duration_frames': 90,
                'narration': 'Đơn thuốc', 'visual': 'whiteboard', 'on_screen_text': 'Rx',
                'visual_assets': [{'path': 'assets/illustrations/prescription-review.png', 'role': 'whiteboard'}],
            },
            {
                'id': 'S04', 'start_frame': 270, 'duration_frames': 90,
                'narration': 'Đi khám', 'visual': 'whiteboard', 'on_screen_text': 'Clinic',
                'visual_assets': [{'path': 'assets/illustrations/clinic-preparation.png', 'role': 'whiteboard'}],
            },
        ],
    })
    manifest = AssetManifest.model_validate({
        'assets': [
            {**illustration_record(), 'path': 'assets/illustrations/lab-slip.png', 'sha256': lab_sha, 'seed': 10},
            {
                **illustration_record(),
                'path': 'assets/illustrations/prescription-review.png',
                'sha256': pr_sha,
                'seed': 20,
            },
            {
                **illustration_record(),
                'path': 'assets/illustrations/clinic-preparation.png',
                'prompt': 'Clinic desk',
                'seed': 30,
            },
        ],
    })
    write_yaml_atomic(tmp_path / CANDIDATES, {
        'recipes_sha256': 'older-revision-hash',
        'review_count': 2,
        'assets': [
            {
                'path': 'assets/illustrations/lab-slip.png',
                'candidates': [
                    {'path': 'reviews/visual/asset-00/round-0/candidate-1.png', 'sha256': sha256_file(lab_cand1), 'seed': 10},
                    {'path': 'reviews/visual/asset-00/round-0/candidate-2.png', 'sha256': lab_sha, 'seed': 11},
                ],
                'selected': 'reviews/visual/asset-00/round-0/candidate-2.png',
            },
            {
                'path': 'assets/illustrations/prescription-review.png',
                'candidates': [
                    {'path': 'reviews/visual/asset-02/round-1/candidate-1.png', 'sha256': sha256_file(pr_cand1), 'seed': 23},
                    {'path': 'reviews/visual/asset-02/round-1/candidate-3.png', 'sha256': pr_sha, 'seed': 25},
                ],
                'selected': 'reviews/visual/asset-02/round-1/candidate-3.png',
            },
        ],
    })

    flux_calls = []

    def gen(prompt, *, out, width, height, seed):
        flux_calls.append((prompt, seed))
        solid_png(out, 'purple')
        return out

    data = ensure_candidates(tmp_path, board, manifest, generate=gen)
    # Only the new unlocked clinic-preparation triggers generation (1 candidate on default CLI), never locked assets!
    assert [p for p, _ in flux_calls] == ['Clinic desk']
    assert sha256_file(tmp_path / 'assets/illustrations/lab-slip.png') == lab_sha
    assert sha256_file(tmp_path / 'assets/illustrations/prescription-review.png') == pr_sha
    assert sha256_file(pr_cand3) == pr_sha
    assert hashlib.sha256(pr_cand3.read_bytes()).hexdigest() == pr_sha
    assert data['assets'][0]['selected'] == 'reviews/visual/asset-00/round-0/candidate-2.png'
    assert data['assets'][1]['selected'] == 'reviews/visual/asset-02/round-1/candidate-3.png'
    assert data['assets'][2]['selected'] is None
    assert not review_complete(tmp_path)

    # Approve clinic-preparation once; later changing non-illustrated S02 keeps recipes_sha256 intact.
    from healthvideo.workflows.visual_review import REPORT

    contact = tmp_path / 'reviews/visual/contact-sheet.jpg'
    contact.write_bytes(b'synthetic contact sheet')
    data['contact_sheet'] = {'path': 'reviews/visual/contact-sheet.jpg', 'sha256': sha256_file(contact)}
    write_yaml_atomic(tmp_path / CANDIDATES, data)
    clinic_cands = data['assets'][2]['candidates']
    write_yaml_atomic(tmp_path / REPORT, {
        'candidate_index_sha256': sha256_file(tmp_path / CANDIDATES),
        'inspected_images': [c['path'] for c in clinic_cands] + ['reviews/visual/contact-sheet.jpg'],
        'scenes': [{
            'scene': 'S04',
            'decision': 'select',
            'selected': clinic_cands[0]['path'],
            'reason': 'clinic preparation scene clear',
            'layout_issues': [],
            'new_prompt': None,
        }],
    })
    ensure_candidates(tmp_path, board, manifest, generate=lambda *a, **k: pytest.fail('unexpected regen'))
    assert review_complete(tmp_path)

    changed_s02 = board.model_copy(update={'scenes': (
        board.scenes[0],
        board.scenes[1].model_copy(update={'narration': 'Chỉnh lời cảnh không minh họa', 'duration_frames': 120}),
        board.scenes[2],
        board.scenes[3],
    )})
    ensure_candidates(tmp_path, changed_s02, manifest, generate=lambda *a, **k: pytest.fail('S02 drift regen'))
    assert review_complete(tmp_path)

    # Also verify prepare_contact_sheet filters stay batched <= 50 frames per FFmpeg invocation.
    sheet_batches: list[int] = []

    def fake_ffmpeg(argv, **kwargs):
        del kwargs
        import re

        vf_expr = argv[argv.index('-vf') + 1]
        sheet_batches.append(len(re.findall(r'eq\(n\\,\d+\)', vf_expr)))
        expected_count = int(argv[argv.index('-frames:v') + 1])
        for idx in range(expected_count):
            Image.new('RGB', (160, 90), 'white').save(argv[-1] % (idx + 1))
        return CompletedProcess(argv, 0, '', '')

    (tmp_path / 'renders').mkdir(exist_ok=True)
    (tmp_path / 'renders/video.mp4').write_bytes(b'fake-mp4')
    (tmp_path / 'renders/render-input.json').write_text(json.dumps({
        'fps': 30,
        'scenes': [{'start_frame': 0, 'duration_frames': 600, 'beats': [{'start_frame': f} for f in range(0, 560, 4)]}],
    }))
    prepare_contact_sheet(tmp_path, runner=fake_ffmpeg)
    assert sheet_batches == [50, 50, 42]
    assert all(1 <= count <= 50 for count in sheet_batches)


def test_restore_locked_illustrations_from_imported_and_fail_closed(tmp_path):
    """Locked asset restores from assets/imported; fails closed on missing match without outside symlink."""
    from healthvideo.workflows.visual_review import (
        ensure_candidates,
        restore_locked_illustrations,
    )

    imported = tmp_path / 'assets/imported/approved-diagram.png'
    imported.parent.mkdir(parents=True, exist_ok=True)
    Image.new('RGB', (1080, 1920), 'teal').save(imported)
    imported_sha = sha256_file(imported)

    board = _board()
    manifest = AssetManifest.model_validate({
        'assets': [{**illustration_record(), 'sha256': imported_sha}],
    })
    resolved = restore_locked_illustrations(tmp_path, board, manifest)
    assert resolved['assets/illustrations/park.png'] == imported
    assert sha256_file(tmp_path / 'assets/illustrations/park.png') == imported_sha

    # Unmatched locked hash raises immediately without invoking FLUX.
    missing_manifest = AssetManifest.model_validate({
        'assets': [{**illustration_record(), 'sha256': 'f' * 64}],
    })
    with pytest.raises(ValueError, match='Generated illustration sha256 mismatch: assets/illustrations/park.png'):
        ensure_candidates(
            tmp_path,
            board,
            missing_manifest,
            generate=lambda *a, **k: pytest.fail('FLUX must not run when locked hash is unrecoverable'),
        )


@pytest.mark.parametrize('locked', [False, True])
def test_stale_selection_requires_bounded_fresh_review(tmp_path, locked):
    from healthvideo.workflows.visual_review import (
        CANDIDATES,
        REPORT,
        ensure_candidates,
        review_complete,
    )

    manifest = AssetManifest.model_validate({'assets': [illustration_record()]})
    board = _board()
    ensure_candidates(tmp_path, board, manifest, generate=_generate)
    submit(tmp_path)
    ensure_candidates(tmp_path, board, manifest, generate=_generate)
    index = read_yaml(tmp_path / CANDIDATES)
    selected = index['assets'][0]['selected']
    image_hash = sha256_file(tmp_path / index['assets'][0]['path'])
    if locked:
        index['assets'][0]['locked'] = True
        write_yaml_atomic(tmp_path / CANDIDATES, index)
        manifest = AssetManifest.model_validate({'assets': [{**illustration_record(), 'sha256': image_hash}]})
        # Keep the same recipes so this tests stale reports, rather than a recipe rebuild.
        from healthvideo.workflows.visual_review import _illustrated_recipes_hash
        index['recipes_sha256'] = _illustrated_recipes_hash(board, list(manifest.assets), 1080, 1920)
        write_yaml_atomic(tmp_path / CANDIDATES, index)

    for attempt in range(3):
        report = read_yaml(tmp_path / REPORT) if (tmp_path / REPORT).exists() else {
            'candidate_index_sha256': sha256_file(tmp_path / CANDIDATES),
            'inspected_images': [c['path'] for c in index['assets'][0]['candidates']] +
                                [index['contact_sheet']['path']],
            'scenes': [{'scene': 'S01', 'decision': 'select', 'reason': 'reviewed', 'layout_issues': []}],
        }
        report['scenes'][0]['selected'] = 'reviews/visual/asset-99/round-0/candidate-1.png'
        write_yaml_atomic(tmp_path / REPORT, report)
        if attempt == 0:
            index['review_sha256'] = sha256_file(tmp_path / REPORT)
            write_yaml_atomic(tmp_path / CANDIDATES, index)
            before = (tmp_path / CANDIDATES).read_bytes()
            assert not review_complete(tmp_path)
            assert not review_complete(tmp_path)  # Read-only polling must not spend retries.
            assert (tmp_path / CANDIDATES).read_bytes() == before
        if attempt == 2:
            with pytest.raises(ValueError, match='S01.*asset-99.*' + selected):
                ensure_candidates(tmp_path, board, manifest, generate=_generate)
            break
        index = ensure_candidates(tmp_path, board, manifest, generate=_generate)
        assert not review_complete(tmp_path)
        assert not (tmp_path / REPORT).exists()
        assert index['assets'][0]['selected'] == selected
        assert sha256_file(tmp_path / index['assets'][0]['path']) == image_hash


@pytest.mark.parametrize('locked', [False, True])
def test_stale_review_recovers_only_after_inspection(tmp_path, locked):
    from healthvideo.workflows.visual_review import (
        CANDIDATES,
        REPORT,
        ensure_candidates,
        review_complete,
    )

    manifest = AssetManifest.model_validate({'assets': [illustration_record()]})
    ensure_candidates(tmp_path, _board(), manifest, generate=_generate)
    submit(tmp_path)
    ensure_candidates(tmp_path, _board(), manifest, generate=_generate)
    index = read_yaml(tmp_path / CANDIDATES)
    index['assets'][0]['locked'] = locked
    report = read_yaml(tmp_path / REPORT)
    report['scenes'][0]['selected'] = 'old/path.png'
    write_yaml_atomic(tmp_path / REPORT, report)
    index['review_sha256'] = sha256_file(tmp_path / REPORT)
    write_yaml_atomic(tmp_path / CANDIDATES, index)
    ensure_candidates(tmp_path, _board(), manifest, generate=_generate)
    submit(tmp_path)
    report = read_yaml(tmp_path / REPORT)
    report['inspected_images'] = []
    write_yaml_atomic(tmp_path / REPORT, report)
    with pytest.raises(ValueError, match='inspect'):
        ensure_candidates(tmp_path, _board(), manifest, generate=_generate)
    submit(tmp_path)
    ensure_candidates(tmp_path, _board(), manifest, generate=_generate)
    assert review_complete(tmp_path)
    assert not read_yaml(tmp_path / CANDIDATES).get('stale_review_count')


@pytest.mark.parametrize('problem', ['candidate', 'style'])
def test_stale_review_does_not_hide_invalid_selection_or_style(tmp_path, problem):
    from healthvideo.workflows.visual_review import (
        CANDIDATES,
        REPORT,
        ensure_candidates,
        review_complete,
    )

    manifest = AssetManifest.model_validate({'assets': [illustration_record()]})
    ensure_candidates(tmp_path, _board(), manifest, generate=_generate)
    submit(tmp_path)
    ensure_candidates(tmp_path, _board(), manifest, generate=_generate)
    index = read_yaml(tmp_path / CANDIDATES)
    report = read_yaml(tmp_path / REPORT)
    report['scenes'][0]['selected'] = 'old/path.png'
    if problem == 'candidate':
        index['assets'][0]['selected'] = 'not/a/candidate.png'
    else:
        report['scenes'][0]['style_issues'] = ['style_hands']
    write_yaml_atomic(tmp_path / REPORT, report)
    index['review_sha256'] = sha256_file(tmp_path / REPORT)
    write_yaml_atomic(tmp_path / CANDIDATES, index)
    with pytest.raises(ValueError, match='reviewed candidate|style_hands'):
        review_complete(tmp_path)


def test_runner_prepares_stale_report_before_agent_prompt(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from healthvideo.workflows import runner
    from healthvideo.workflows.visual_review import (
        CANDIDATES,
        REPORT,
        ensure_candidates,
    )

    manifest = AssetManifest.model_validate({'assets': [illustration_record()]})
    ensure_candidates(tmp_path, _board(), manifest, generate=_generate)
    submit(tmp_path)
    ensure_candidates(tmp_path, _board(), manifest, generate=_generate)
    index = read_yaml(tmp_path / CANDIDATES)
    selected = index['assets'][0]['selected']
    report = read_yaml(tmp_path / REPORT)
    report['scenes'][0]['selected'] = 'old/path.png'
    write_yaml_atomic(tmp_path / REPORT, report)
    index['review_sha256'] = sha256_file(tmp_path / REPORT)
    write_yaml_atomic(tmp_path / CANDIDATES, index)
    (tmp_path / 'project.yaml').write_text('synthetic')
    monkeypatch.setattr(runner, 'resolve_project_layout', lambda _: SimpleNamespace(artifact_root=tmp_path))
    monkeypatch.setattr(runner, 'render_prompt', lambda *a, **k: 'normal prompt\n## Quy tắc cứng\nKEEP GATES')
    monkeypatch.setattr(runner, 'prompt_block', lambda *a, **k: '')
    prompt = runner._build_step_prompt(
        tmp_path, SimpleNamespace(company=None),
        SimpleNamespace(slug='test', title='test', question='test', doctor_note=''),
        tmp_path, 'visual_review',
    )
    assert 'Báo cáo cũ lệch chỉ mục' in prompt
    assert selected in prompt
    assert (tmp_path / REPORT).exists()
    assert list((tmp_path / 'reviews/visual').glob('stale-visual-review-1-*.yaml'))
    assert read_yaml(tmp_path / CANDIDATES)['stale_review_count'] == 1
    assert 'KEEP GATES' in prompt


def test_visual_review_deadlock_guard_and_premature_report_archive(tmp_path: Path) -> None:
    from healthvideo.workflows.visual_review import (
        CANDIDATES,
        REPORT,
        ensure_candidates,
        has_current_contact_sheet,
        review_pending,
    )

    project = tmp_path / 'proj'
    rev = project / 'revisions/001'
    rev.mkdir(parents=True)
    write_yaml_atomic(project / 'project.yaml', {
        'schema_version': '2.0',
        'slug': 'proj',
        'active_revision': '001',
        'state': 'medically_approved',
    })
    manifest = AssetManifest.model_validate({'assets': [illustration_record()]})
    board = _board()
    ensure_candidates(rev, board, manifest, generate=_generate)

    # Without a rendered contact sheet, review_pending must return False so produce runs first.
    assert has_current_contact_sheet(rev) is False
    assert review_pending(project) is False

    # A premature visual-review.yaml without a contact sheet must be archived instead of crashing produce.
    write_yaml_atomic(rev / REPORT, {
        'candidate_index_sha256': sha256_file(rev / CANDIDATES),
        'inspected_images': [],
        'scenes': [],
    })
    ensure_candidates(rev, board, manifest, generate=_generate)
    assert not (rev / REPORT).exists()
    assert list((rev / 'reviews/visual').glob('premature-review-*.yaml'))

    # Once a current contact sheet exists on disk matching sha256, review_pending becomes True.
    submit(rev)
    (rev / REPORT).unlink()
    assert has_current_contact_sheet(rev) is True
    assert review_pending(project) is True


def test_r5_visual_stops_repeated_rejection_before_fallback(tmp_path):
    from healthvideo.workflows.review_budget import review_budget_status
    from healthvideo.workflows.visual_review import ensure_candidates
    write_yaml_atomic(tmp_path / 'workflow/standards.yaml',
                      {'quality_standard': {'profile': 'r5_v1'}})
    board = _board()
    manifest = AssetManifest.model_validate({'assets': [illustration_record()]})
    ensure_candidates(tmp_path, board, manifest, generate=_generate)
    submit(tmp_path, reject=True)
    ensure_candidates(tmp_path, board, manifest, generate=_generate)
    submit(tmp_path, reject=True)
    with pytest.raises(ValueError, match='budget'):
        ensure_candidates(tmp_path, board, manifest, generate=_generate)
    status = review_budget_status(tmp_path, 'visual')
    assert status['used'] == 2
    assert status['repeated_issues']


def test_r5_visual_result_recovers_after_archive_write_failure(tmp_path, monkeypatch):
    from healthvideo.workflows import visual_review
    from healthvideo.workflows.review_budget import review_budget_status

    write_yaml_atomic(tmp_path / 'workflow/standards.yaml',
                      {'quality_standard': {'profile': 'r5_v1'}})
    board = _board()
    manifest = AssetManifest.model_validate({'assets': [illustration_record()]})
    visual_review.ensure_candidates(tmp_path, board, manifest, generate=_generate)
    submit(tmp_path)
    original = visual_review.shutil.copyfile

    def fail_archive(source, destination, **kwargs):
        if source == tmp_path / visual_review.REPORT:
            raise OSError('Fixture interrupted archive write')
        return original(source, destination, **kwargs)

    monkeypatch.setattr(visual_review.shutil, 'copyfile', fail_archive)
    with pytest.raises(OSError):
        visual_review.ensure_candidates(tmp_path, board, manifest, generate=_generate)
    monkeypatch.setattr(visual_review.shutil, 'copyfile', original)
    result = visual_review.ensure_candidates(tmp_path, board, manifest, generate=_generate)
    assert result['assets'][0]['selected']
    assert result['review_count'] == 1
    status = review_budget_status(tmp_path, 'visual')
    assert status['used'] == 0
    assert len(status['events']) == 1
