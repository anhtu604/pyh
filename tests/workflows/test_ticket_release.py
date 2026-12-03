"""Tests for FIX.TICKET: scoped fixer role, fix ledger, validation/asset routing, ticket auto-release, and review-budget doctor escalation."""

from __future__ import annotations

import json
from contextlib import nullcontext
from dataclasses import replace
from datetime import datetime, timedelta
from hashlib import sha256
from os import utime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from healthvideo.agents import AgentResult
from healthvideo.cli import app
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.domain.queue import QueueEntry
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.storage.queue import add_to_queue
from healthvideo.telemetry import ACTIVITY_FILE
from healthvideo.workflows import (
    app_update,
    dashboard,
    doctor_questions,
    factory,
    incidents,
    repair_service,
    review_budget,
    runner,
    script_review,
)
from tests.helpers import (
    clear_block_fixture,
    clear_hold_fixture,
    create_v2_project_fixture,
    write_block_fixture,
    write_hold_yaml,
)
from tests.workflows.test_repair_service import _make_v2_project_in_state
from tests.workflows.test_runner import _setup_station12_revise_project


@pytest.mark.parametrize('change', ['png', 'sidecar', 'manifest', 'legacy'])
def test_asset_ticket_requires_changes_to_each_named_png_and_releases_produce(tmp_path, change):
    from healthvideo.workflows import production_retry
    from tests.workflows.test_repair_service import _answered_existing_asset_repair

    project = create_v2_project_fixture(tmp_path / 'projects')
    rev = project / 'revisions/001'
    first = 'assets/illustrations/first.png'
    second = 'assets/illustrations/second.png'
    manifest = rev / 'assets/asset-manifest.yaml'
    write_yaml_atomic(manifest, {'assets': [
        {'path': name, 'prompt': 'old', 'seed': 1} for name in (first, second)
    ]})
    for name in (first, second):
        path = rev / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'old image')
        utime(path, (1, 1))
    state = WorkflowState.MEDICALLY_APPROVED
    error = incidents.IncidentError(incidents.Incident(
        '001', 'produce', 'needs_asset.visual_exhausted',
        incidents.Target(file='storyboard/storyboard.yaml'), '', 'content_quality',
    ))
    production_retry.record_failure(tmp_path, project, state, error)
    held = production_retry.production_incident(tmp_path, project.name)
    guidance = tmp_path / 'topics/logs' / project.name / 'leader-guidance.yaml'
    guide = _answered_existing_asset_repair(tmp_path, project)
    escalation = replace(held, input_hash='doctor-escalation-input', klass='code_defect')
    ticket = incidents.open_ticket(tmp_path, project.name, escalation, cause=f'Thay {first}, {second}')
    # A recovery can recreate the guidance after the ticket was opened.
    opened = datetime.fromisoformat(read_yaml(ticket)['opened_at'])
    write_yaml_atomic(guidance, {**guide, 'at': (opened + timedelta(seconds=1)).isoformat()})
    if change == 'png':
        question = doctor_questions.ask(
            tmp_path, project.name, station='produce', kind='escalation',
            question='Còn cảnh cần thay hình?', fingerprint=f"asset-handoff:{guide['question_id']}",
            options=[{'id': 'open_asset_ticket', 'label': 'Mở phiếu', 'detail': 'Dựng hình mới.'},
                     {'id': 'pause_project', 'label': 'Tạm dừng', 'detail': 'Giữ bản hiện tại.'}],
        )
        assert question['status'] == 'open'
    if change == 'legacy':
        payload = read_yaml(ticket)
        payload.pop('asset_baseline', None)
        write_yaml_atomic(ticket, payload)

    cli = CliRunner()
    args = ['ticket', 'close', ticket.stem, '--root', str(tmp_path), '--assets']
    (rev / first).write_bytes(b'first replacement')
    assert cli.invoke(app, args).exit_code == 1
    assert read_yaml(ticket)['status'] == 'open'
    assert production_retry.retry_status(tmp_path, project, state)['allowed'] is False
    if change == 'manifest':
        data = read_yaml(manifest)
        data['assets'][1]['seed'] = 2
        write_yaml_atomic(manifest, data)
    elif change == 'sidecar':
        (rev / second).with_suffix('.flux.json').write_text(json.dumps({
            'recipe_sha256': 'a' * 64, 'sha256': sha256(b'old image').hexdigest(),
        }), encoding='utf-8')
    else:
        (rev / second).write_bytes(b'second replacement')
    result = cli.invoke(app, args)
    assert result.exit_code == 0, result.output
    fixed = read_yaml(ticket)
    assert fixed['status'] == 'fixed'
    assert fixed['fixed_by'].startswith(f"assets:{sha256(b'first replacement').hexdigest()},")
    assert production_retry.retry_status(tmp_path, project, state)['allowed'] is True
    assert not guidance.exists()
    assert doctor_questions.open_question(tmp_path, project.name) is None


def test_section_e_fixer_runs_all_revise_and_rework_steps_with_owner_scope(tmp_path: Path) -> None:
    company = runner.load_company()
    fixer_slots = company.chain('fixer')

    # 1. revise_medical invokes fixer (writer's scope, writer's first model != fixer's first model).
    add_to_queue(tmp_path, QueueEntry(slug='muoi-va-huyet-ap-v2', title='Fixer test', question='Q?', added='2026-12-01'))
    project = create_v2_project_fixture(tmp_path / 'projects', state=WorkflowState.DRAFT_READY)
    calls: list[tuple[str, str, list, str]] = []

    def invoke_rework(slots, prompt, *, role, step, log_dir, **_):
        calls.append((step, role, list(slots), prompt))
        log_dir.mkdir(parents=True, exist_ok=True)
        return AgentResult(slots[0].cli, True, False, log_dir / f'{step}.log')

    deps_med = runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda _: WorkflowState.NEEDS_MEDICAL_REVISION,
        reject_note=lambda _: 'L01: làm rõ liều dùng.',
        python_steps={},
        changed_code_paths=lambda _: [],
        invoke=invoke_rework,
    )
    runner._run_agent_invocation(
        tmp_path, deps_med,
        QueueEntry(slug=project.name, title='Fixer test', question='Q?', added='2026-12-01'),
        project, runner.RunReport(),
        step='revise_medical', brief_context='', log_dir=tmp_path / 'topics/logs' / project.name,
    )
    step, role, slots, prompt = calls[-1]
    assert step == 'revise_medical'
    assert role == 'fixer'
    assert slots == fixer_slots
    assert slots[0].model_identity != company.chain('writer')[0].model_identity
    assert 'pyh-fixer' in prompt and 'pyh-writer' in prompt

    # 2. revise_production invokes fixer with editor's scope.
    runner._run_agent_invocation(
        tmp_path,
        replace(deps_med, read_state=lambda _: WorkflowState.NEEDS_PRODUCTION_REVISION),
        QueueEntry(slug=project.name, title='Fixer test', question='Q?', added='2026-12-01'),
        project, runner.RunReport(),
        step='revise_production', brief_context='', log_dir=tmp_path / 'topics/logs' / project.name,
    )
    assert calls[-1][0] == 'revise_production'
    assert calls[-1][1] == 'fixer'
    assert calls[-1][2] == fixer_slots
    assert 'pyh-fixer' in calls[-1][3] and 'pyh-editor' in calls[-1][3]

    # 3. draft rework after script_review invokes fixer while keeping writer's script-only scope.
    rev = project / 'revisions/001'
    (rev / 'evidence/expert-brief.md').parent.mkdir(parents=True, exist_ok=True)
    (rev / 'evidence/expert-brief.md').write_text('# Brief\n', encoding='utf-8')
    write_yaml_atomic(rev / 'reviews/script-review-log.yaml', {
        'version': 1,
        'rounds': [{
            'round': 1, 'passed': False,
            'script_sha256': script_review.script_hash(project),
            'issues': [{'issue_id': 'SR1-01', 'line': 'L01', 'problem': 'Cứng.', 'fix': 'Sửa.', 'fixable': True}],
            'issue_statuses': {'SR1-01': 'still_open'},
        }],
    })
    res = runner._run_agent_invocation(
        tmp_path,
        replace(deps_med, read_state=lambda _: WorkflowState.DRAFT_READY),
        QueueEntry(slug=project.name, title='Fixer test', question='Q?', added='2026-12-01'),
        project, runner.RunReport(),
        step='draft', brief_context='', log_dir=tmp_path / 'topics/logs' / project.name,
        rewriting=True, answering=False,
    )
    assert res[0] == 'ok', res
    assert calls[-1][0] == 'draft'
    assert calls[-1][1] == 'fixer'
    assert calls[-1][2] == fixer_slots
    assert 'pyh-fixer' in calls[-1][3]

    # 4. storyboard_design rework after failed visual_review invokes fixer with storyboard_director skills.
    write_yaml_atomic(rev / 'reviews/visual-review.yaml', {'passed': False, 'scenes': []})
    runner._run_agent_invocation(
        tmp_path,
        replace(deps_med, read_state=lambda _: WorkflowState.DRAFT_READY),
        QueueEntry(slug=project.name, title='Fixer test', question='Q?', added='2026-12-01'),
        project, runner.RunReport(),
        step='storyboard_design', brief_context='', log_dir=tmp_path / 'topics/logs' / project.name,
    )
    assert calls[-1][0] == 'storyboard_design'
    assert calls[-1][1] == 'fixer'
    assert calls[-1][2] == fixer_slots
    assert 'pyh-fixer' in calls[-1][3] and 'pyh-storyboard-director' in calls[-1][3]


def test_section_e_fix_ledger_records_rejection_and_injects_into_next_prompt(tmp_path: Path) -> None:
    project, rev, _ = _setup_station12_revise_project(tmp_path)
    slug = project.name
    prompts: list[str] = []
    attempt = 0

    def invoke(slots, prompt, *, role, step, log_dir, **_):
        nonlocal attempt
        attempt += 1
        assert role == 'fixer'
        assert step == 'revise_product'
        prompts.append(prompt)
        board = rev / 'storyboard/storyboard.yaml'
        data = read_yaml(board)
        if attempt == 1:
            # Violation: mutate locked narration on S01 -> rejected + restored.
            data['scenes'][0]['narration'] = 'Mutated locked narration'
            write_yaml_atomic(board, data)
        else:
            # Valid scoped edit on S02 presentation.
            data['scenes'][1]['anatomy']['motion'] = 'Adjusted motion in S02'
            write_yaml_atomic(board, data)
        return AgentResult(slots[0].cli, True, False, log_dir / f'run-{attempt}.log')

    deps = runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda _: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda _: None,
        python_steps={'produce': lambda _: None},
        changed_code_paths=lambda _: [],
        invoke=invoke,
        visual_review_pending=lambda _: False,
    )
    report = runner.run_queue(tmp_path, deps, once=True)
    assert not report.blocked
    assert attempt == 2

    ledger = runner.read_fix_ledger(tmp_path, slug)
    assert [row['outcome'] for row in ledger] == ['rejected', 'accepted']
    first = ledger[0]
    assert set(first) >= {'at', 'revision', 'step', 'owner_role', 'scenes', 'issues', 'outcome', 'rejection'}
    assert first['revision'] == '001'
    assert first['step'] == 'revise_product'
    assert first['owner_role'] == 'editor'
    assert 'Repair scope violation' in first['rejection']
    # Prompt of 2nd attempt (inline retry) includes the rejected ledger entry.
    assert 'Các lượt sửa trước đã bị trả về' in prompts[1]
    assert 'Repair scope violation' in prompts[1]


def test_section_e_cli_validate_is_readonly_and_uses_runner_validators(tmp_path: Path) -> None:
    project = create_v2_project_fixture(tmp_path / 'projects', state=WorkflowState.DRAFT_READY)
    slug = project.name
    rev = project / 'revisions/001'
    cli = CliRunner()

    # Valid script passes with exit code 0 without modifying any file.
    before = {p.relative_to(project): p.read_bytes() for p in project.rglob('*') if p.is_file()}
    ok = cli.invoke(app, ['validate', slug, '--step', 'draft', '--root', str(tmp_path)])
    assert ok.exit_code == 0, ok.stdout
    assert 'Đạt kiểm tra bước draft' in ok.stdout
    after = {p.relative_to(project): p.read_bytes() for p in project.rglob('*') if p.is_file()}
    assert before == after

    # Corrupt script.yaml -> exits 1 with Vietnamese message.
    script_path = rev / 'script/script.yaml'
    write_yaml_atomic(script_path, {'title': 'Broken', 'lines': []})
    bad = cli.invoke(app, ['validate', slug, '--step', 'draft', '--root', str(tmp_path)])
    assert bad.exit_code == 1
    assert 'chưa có dòng lời thoại' in bad.stdout or 'chưa hợp lệ' in bad.stdout


@pytest.mark.parametrize('step,state,owner_role', [
    ('revise_product', WorkflowState.PRODUCTION_IN_PROGRESS, 'storyboard_director'),
    ('revise_medical', WorkflowState.NEEDS_MEDICAL_REVISION, 'writer'),
])
def test_section_a_validation_rejection_never_opens_ticket(
    tmp_path: Path, monkeypatch, step: str, state: WorkflowState, owner_role: str, fake_coordinator,
) -> None:
    project = _make_v2_project_in_state(tmp_path / 'projects', state)
    slug = project.name
    logs = tmp_path / 'topics/logs' / slug
    logs.mkdir(parents=True)
    brief = 'Sửa đúng phạm vi cảnh S02/dòng L01.'
    write_yaml_atomic(logs / 'leader-guidance.yaml', {
        'revision': '001', 'role': owner_role, 'step': step, 'brief': brief,
    })
    rejection = 'Repair scope violation: locked field modified on S01'
    (logs / 'repair-scope-rejection.txt').write_text(rejection, encoding='utf-8')
    write_block_fixture(logs / 'blocked.txt', f'bước {step} lỗi: {rejection}', encoding='utf-8')

    released = []
    monkeypatch.setattr(repair_service, '_active', lambda *_: False)
    monkeypatch.setattr(repair_service, '_release', lambda r, s: (
        released.append((r, s)),
        clear_block_fixture(logs / 'blocked.txt', missing_ok=True),
    ))

    # 1st occurrence -> records validation_feedback in guidance, releases without opening a ticket.
    assert repair_service.repair_once(tmp_path, slug) == 'retry_requested'
    assert not incidents.open_tickets(tmp_path)
    assert read_yaml(logs / 'leader-guidance.yaml')['validation_feedback'] == rejection
    assert len(released) == 1

    # 2nd occurrence with same error -> 3-option escalation question, still NO ticket.
    write_block_fixture(logs / 'blocked.txt', f'bước {step} lỗi: {rejection}', encoding='utf-8')
    assert repair_service.repair_once(tmp_path, slug) == 'needs_attention'
    assert not incidents.open_tickets(tmp_path)
    question = doctor_questions.open_question(tmp_path, slug)
    assert question is not None
    assert question['kind'] == 'escalation'
    assert len(question['options']) == 3
    assert question['options'][0]['id'] == 'fixer_retry_directed'
    assert 'Thợ sửa làm lại theo chỉ đạo' in question['options'][0]['label']
    assert question['options'][1]['id'] == 'keep_existing_drop_fix'
    assert question['options'][2]['id'] == 'pause_project'

    # Selecting option 2 keeps files on disk, drops guidance, and releases without opening a ticket.
    monkeypatch.setattr(factory, 'wake_background', lambda *_: None)
    dashboard.answer_doctor_question(tmp_path, slug, {
        'question_id': question['id'],
        'option_id': 'keep_existing_drop_fix',
        'expected_revision': '001',
    })
    assert len(fake_coordinator) == 1
    assert not (logs / 'leader-guidance.yaml').exists()
    assert not (logs / 'blocked.txt').exists()
    assert not incidents.open_tickets(tmp_path)


def test_section_b_needs_asset_never_opens_ticket_unless_doctor_chooses_option_2(
    tmp_path: Path, monkeypatch, fake_coordinator,
) -> None:
    project = _make_v2_project_in_state(tmp_path / 'projects', WorkflowState.DRAFT_READY)
    slug = project.name
    logs = tmp_path / 'topics/logs' / slug
    logs.mkdir(parents=True)
    # The agent reports the missing asset with an explicit code and scene.
    write_block_fixture(logs / 'blocked.txt', 'agent storyboard_director thất bại ở bước storyboard_design', encoding='utf-8')

    monkeypatch.setattr(repair_service, '_active', lambda *_: False)
    monkeypatch.setattr(repair_service, '_maintenance', lambda *a, **kw: nullcontext(({}, set())))
    monkeypatch.setattr(repair_service, '_release', lambda r, s: clear_block_fixture(logs / 'blocked.txt', missing_ok=True))
    monkeypatch.setattr(factory, 'wake_background', lambda *_: None)
    monkeypatch.setattr(
        repair_service,
        '_ask',
        lambda *a, **kw: repair_service.Diagnosis(
            action='repair',
            cause='Part S03 needs_asset: thiếu component anatomy (skin_barrier_cross_section, helper_t_cell_signaling).',
            evidence=['topics/logs/fixture/storyboard.log'],
            files=['src/healthvideo/workflows/storyboard_design.py', 'video/src/anatomy/library.json'],
            tests=['tests/test_company.py'],
            brief='Cần thêm component anatomy mới.',
            code='needs_asset.missing',
            klass='deterministic_data',
            target=incidents.Target(scene='S03'),
        ),
    )

    # 1st occurrence (even though diagnosis returned action='repair') -> delegates to fixer, NO ticket.
    assert repair_service.repair_once(tmp_path, slug) == 'retry_requested'
    assert not incidents.open_tickets(tmp_path)
    guidance = read_yaml(logs / 'leader-guidance.yaml')
    assert guidance['step'] == 'storyboard_design'
    assert guidance['role'] == 'storyboard_director'
    assert guidance['source'] == 'repair-needs-asset'
    assert 'library/medanim/' in guidance['brief']

    # 2nd occurrence -> 3-option doctor question, still NO ticket.
    write_block_fixture(logs / 'blocked.txt',
        'Phân cảnh chưa hoàn tất: Scene S03 needs_asset thiếu component anatomy: skin_barrier_cross_section',
        encoding='utf-8',
    )
    assert repair_service.repair_once(tmp_path, slug) == 'needs_attention'
    assert not incidents.open_tickets(tmp_path)
    question = doctor_questions.open_question(tmp_path, slug)
    assert question is not None
    assert len(question['options']) == 3
    assert question['options'][0]['id'] == 'fixer_replace_existing_asset'
    assert question['options'][1]['id'] == 'open_asset_ticket'
    assert question['options'][2]['id'] == 'pause_project'

    # Selecting option 2 opens a dev ticket naming the missing component.
    dashboard.answer_doctor_question(tmp_path, slug, {
        'question_id': question['id'],
        'option_id': 'open_asset_ticket',
        'expected_revision': '001',
    })
    assert len(fake_coordinator) == 1
    tickets = incidents.open_tickets(tmp_path)
    assert len(tickets) == 1
    assert 'skin_barrier_cross_section' in tickets[0]['cause']


def test_section_c_ticket_auto_releases_once_per_new_commit(tmp_path: Path, monkeypatch) -> None:
    project = _make_v2_project_in_state(tmp_path / 'projects', WorkflowState.PRODUCTION_IN_PROGRESS)
    slug = project.name
    logs = tmp_path / 'topics/logs' / slug
    logs.mkdir(parents=True)
    monkeypatch.setattr(repair_service, '_active', lambda *_: False)
    monkeypatch.setattr(
        repair_service,
        '_release',
        lambda r, s: (
            clear_block_fixture(logs / 'blocked.txt', missing_ok=True),
            clear_hold_fixture(logs / 'agent-retry.yaml', missing_ok=True),
        ),
    )

    inc = incidents.Incident(
        revision='001',
        station='produce',
        code='legacy:render_crash',
        target=incidents.Target(file='src/healthvideo/workflows/produce.py'),
        input_hash='h1',
        klass='code_defect',
    )

    # Opened on commit aaaaaaa.
    monkeypatch.setattr(app_update, 'startup_version', lambda: {'hash': 'aaaaaaa', 'date': '2026-12-01T10:00:00+00:00'})
    ticket_path = incidents.open_ticket(tmp_path, slug, inc, cause='render crash')
    assert read_yaml(ticket_path)['code_version'] == 'aaaaaaa'
    write_hold_yaml(logs / repair_service.REPORT, {
        'revision': '001', 'phase': 'awaiting_dev', 'dev_ticket': ticket_path.relative_to(tmp_path).as_posix(),
        'incident_key': inc.key(),
    })
    write_block_fixture(logs / 'blocked.txt', 'Chờ dev lead sửa code: render crash\n', encoding='utf-8')

    # Same commit aaaaaaa -> stays awaiting_dev.
    assert repair_service.repair_once(tmp_path, slug) == 'awaiting_dev'
    assert read_yaml(ticket_path)['status'] == 'open'

    # Unreadable hash -> stays awaiting_dev.
    monkeypatch.setattr(app_update, 'startup_version', lambda: {'hash': None, 'date': None})
    assert repair_service.repair_once(tmp_path, slug) == 'awaiting_dev'

    monkeypatch.setattr(repair_service, "_ticket_code_changed", lambda *_: True)
    # Running on new commit bbbbbbb -> auto-closes ticket with bbbbbbb, logs activity, returns retry_requested.
    monkeypatch.setattr(app_update, 'startup_version', lambda: {'hash': 'bbbbbbb', 'date': '2026-12-01T11:00:00+00:00'})
    assert repair_service.repair_once(tmp_path, slug) == 'retry_requested'
    ticket_data = read_yaml(ticket_path)
    assert ticket_data['status'] == 'fixed'
    assert ticket_data['fixed_by'] == 'bbbbbbb'
    assert not (logs / 'blocked.txt').exists()
    events = [json.loads(line) for line in (tmp_path / ACTIVITY_FILE).read_text(encoding='utf-8').splitlines() if line.strip()]
    assert any(ev.get('event') == 'ticket_auto_release' and ev.get('commit') == 'bbbbbbb' for ev in events)

    # If the same error recurs and reopens the ticket on bbbbbbb, running on bbbbbbb stays awaiting_dev (no loop).
    incidents.record_attempt(tmp_path, slug, inc, 'failed')
    incidents.open_ticket(tmp_path, slug, inc, cause='render crash again')
    assert read_yaml(ticket_path)['code_version'] == 'bbbbbbb'
    write_hold_yaml(logs / repair_service.REPORT, {
        'revision': '001', 'phase': 'awaiting_dev', 'dev_ticket': ticket_path.relative_to(tmp_path).as_posix(),
        'incident_key': inc.key(),
    })
    write_block_fixture(logs / 'blocked.txt', 'Chờ dev lead sửa code: render crash again\n', encoding='utf-8')
    assert repair_service.repair_once(tmp_path, slug) == 'awaiting_dev'

    # Legacy ticket without code_version, opened_at before startup_version date -> auto-released once.
    legacy_inc = replace(inc, code='legacy:old_crash')
    legacy_path = incidents.open_ticket(tmp_path, slug, legacy_inc, cause='old crash')
    legacy_raw = read_yaml(legacy_path)
    legacy_raw.pop('code_version', None)
    legacy_raw['opened_at'] = '2026-12-01T08:00:00+00:00'
    write_yaml_atomic(legacy_path, legacy_raw)
    write_hold_yaml(logs / repair_service.REPORT, {
        'revision': '001', 'phase': 'awaiting_dev', 'dev_ticket': legacy_path.relative_to(tmp_path).as_posix(),
        'incident_key': legacy_inc.key(),
    })
    write_block_fixture(logs / 'blocked.txt', 'Chờ dev lead sửa code: old crash\n', encoding='utf-8')
    assert repair_service.repair_once(tmp_path, slug) == 'retry_requested'
    assert read_yaml(legacy_path)['fixed_by'] == 'bbbbbbb'


@pytest.mark.usefixtures("fake_factory_wake")
def test_section_d_obsolete_review_budget_ticket_persisted_and_excluded(tmp_path: Path, monkeypatch) -> None:
    project = _make_v2_project_in_state(tmp_path / 'projects', WorkflowState.PRODUCTION_IN_PROGRESS)
    slug = project.name
    rev = project / 'revisions/001'
    logs = tmp_path / 'topics/logs' / slug
    logs.mkdir(parents=True)
    write_yaml_atomic(rev / review_budget.LEDGER, {
        'version': 1,
        'stages': {'visual': [{'event_id': 'v1', 'recorded_result': {'passed': False}}]},
    })
    failure = incidents.Incident(
        '001', 'visual_review', 'legacy:reviewbudgetexhausted: review budget exhausted: visual; <n>/<n>',
        incidents.Target(file='reviews/visual-review.yaml'), 'old-fp', 'deterministic_data',
    )
    ticket_path = incidents.open_ticket(tmp_path, slug, failure, cause='Review budget exhausted: visual; 3/3')
    write_block_fixture(logs / 'blocked.txt',
        'bước visual_review lỗi: ReviewBudgetExhausted: Review budget exhausted: visual; 3/3',
        encoding='utf-8',
    )
    monkeypatch.setattr(repair_service, '_active', lambda *_: False)
    assert repair_service.repair_once(tmp_path, slug) == 'retry_requested'
    ticket_data = read_yaml(ticket_path)
    assert ticket_data['status'] == 'obsolete'
    assert ticket_data.get('obsolete_at')
    assert not incidents.open_tickets(tmp_path)
    with pytest.raises(ValueError, match='obsolete'):
        incidents.close_ticket(tmp_path, ticket_path.stem, commit='abc1234')


def test_section_f_review_budget_exhausted_never_opens_ticket_and_converts_legacy_ticket(
    tmp_path: Path, monkeypatch,
) -> None:
    add_to_queue(tmp_path, QueueEntry(slug='muoi-va-huyet-ap-v2', title='Visual budget', question='Q?', added='2026-12-01'))
    project = _make_v2_project_in_state(tmp_path / 'projects', WorkflowState.PRODUCTION_IN_PROGRESS)
    slug = project.name
    rev = project / 'revisions/001'
    logs = tmp_path / 'topics/logs' / slug
    logs.mkdir(parents=True)

    # Seed exhausted visual review budget (3/3) with open issues.
    write_yaml_atomic(rev / review_budget.LEDGER, {
        'version': 1,
        'stages': {
            'visual': [
                {
                    'event_id': f'v{i}',
                    'recorded_result': {'passed': False},
                    'evidence': {'issues': [{'issue_id': 'VR1-01', 'scene': 'S02'}]},
                }
                for i in range(3)
            ],
        },
    })
    budget_before = (rev / review_budget.LEDGER).read_bytes()

    diag_calls: list[str] = []

    def fake_ask(root, slug_arg, role, step, prompt, report_path, model, invoke):
        diag_calls.append(step)
        return repair_service.Diagnosis(
            action='hold',
            cause='Ảnh cảnh S02 vẫn sai bố cục sau 3 lượt kiểm duyệt.',
            evidence=['reviews/review-budget.yaml'],
            brief='Chọn hướng xử lý bố cục cảnh S02.',
            doctor_options=[
                repair_service.DoctorOption(
                    label='Giao Thợ sửa chỉnh lại bố cục cảnh S02 theo ảnh mẫu',
                    detail='Sửa đúng cảnh S02 giữ nguyên kịch bản.',
                    action='delegate',
                    delegate_role='storyboard_director',
                    direction='Chỉnh lại bố cục cảnh S02 theo VR1-01.',
                ),
                repair_service.DoctorOption(
                    label='Giữ bố cục S02 hiện tại để bác sĩ tự xem ở cổng video',
                    detail='Chấp nhận phương án hình hiện tại.',
                    action='retry_cycle',
                    direction='Tiếp tục giai đoạn sau với bố cục S02 hiện tại.',
                ),
            ],
        )

    monkeypatch.setattr(repair_service, '_ask', fake_ask)

    deps = runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda _: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda _: None,
        python_steps={},
        changed_code_paths=lambda _: [],
        invoke=lambda *a, **kw: pytest.fail('exhausted budget must raise before invoke'),
        visual_review_pending=lambda _: True,
    )
    report = runner.run_queue(tmp_path, deps, once=True)
    assert report.blocked == [slug]
    assert diag_calls == ['repair_diagnose']
    # Zero dev tickets created; 1 doctor question with concrete diagnosed options; budget untouched; no approval.
    assert not list((tmp_path / 'topics/dev-tickets').glob('*.yaml'))
    question = doctor_questions.open_question(tmp_path, slug)
    assert question is not None
    assert question['kind'] == 'escalation'
    opt_ids = [o['id'] for o in question['options']]
    assert opt_ids == ['opt-1', 'opt-2', 'pause_project']
    assert 'retry_repair_cycle' not in opt_ids
    assert question['options'][0]['action'] == 'delegate'
    assert question['options'][0]['delegate_role'] == 'storyboard_director'
    assert 'VR1-01' in question['options'][0]['direction']
    assert any(review_budget.LEDGER in row.get('summary', '') for row in question['context'])
    assert any(row.get('code') == 'VR1-01' for row in question['context'])
    assert (rev / review_budget.LEDGER).read_bytes() == budget_before
    assert not (rev / 'reviews/video-approval.yaml').exists()

    # Legacy open ReviewBudgetExhausted ticket with still-exhausted budget -> marked obsolete + doctor question,
    # diagnosing once for the new blocked.txt detail without repeating on a second repair_once.
    doctor_questions.supersede(tmp_path, slug, reason='Reset for legacy ticket test')
    legacy_inc = incidents.Incident(
        '001', 'visual_review', 'legacy:reviewbudgetexhausted: review budget exhausted: visual; <n>/<n>',
        incidents.Target(file='reviews/visual-review.yaml'), 'legacy-fp', 'deterministic_data',
    )
    legacy_ticket = incidents.open_ticket(
        tmp_path, slug, legacy_inc, cause='Review budget exhausted: visual; 3/3; stop_and_present_to_doctor.',
    )
    write_hold_yaml(logs / repair_service.REPORT, {
        'revision': '001', 'phase': 'awaiting_dev', 'dev_ticket': legacy_ticket.relative_to(tmp_path).as_posix(),
    })
    write_block_fixture(logs / 'blocked.txt', 'Chờ dev lead sửa code: Review budget exhausted: visual; 3/3', encoding='utf-8')
    monkeypatch.setattr(repair_service, '_active', lambda *_: False)

    assert repair_service.repair_once(tmp_path, slug) == 'needs_attention'
    assert repair_service.repair_once(tmp_path, slug) == 'needs_attention'
    assert diag_calls == ['repair_diagnose', 'repair_diagnose']
    assert read_yaml(legacy_ticket)['status'] == 'obsolete'
    assert not incidents.open_tickets(tmp_path)
    q2 = doctor_questions.open_question(tmp_path, slug)
    assert q2 is not None and [o['id'] for o in q2['options']] == ['opt-1', 'opt-2', 'pause_project']


def test_r2_item3_runner_storyboard_needs_asset_never_opens_ticket_and_routes_to_fixer(
    tmp_path: Path, monkeypatch,
) -> None:
    from healthvideo.workflows import storyboard_parts

    add_to_queue(
        tmp_path,
        QueueEntry(slug='muoi-va-huyet-ap-v2', title='HIV asset', question='Q?', added='2026-12-01'),
    )
    project = create_v2_project_fixture(tmp_path / 'projects', state=WorkflowState.DRAFT_READY)
    slug = project.name
    rev = project / 'revisions/001'
    # Remove full storyboard so granular storyboard_parts mode is active.
    (rev / 'storyboard/storyboard.yaml').unlink()
    script_data = read_yaml(rev / 'script/script.yaml')
    hashes = storyboard_parts.script_hashes(rev)
    first_line = script_data['lines'][0]
    (rev / 'storyboard/parts').mkdir(parents=True, exist_ok=True)
    write_yaml_atomic(rev / 'storyboard/parts/S01.yaml', {
        'id': 'S01',
        'script_line_id': first_line['id'],
        'script_sha256': hashes['S01'],
        'narration': first_line['text'],
        'status': 'needs_asset',
        'missing': 'thiếu component anatomy: skin_barrier_cross_section',
    })

    # 1. Granular storyboard_design where agent leaves part in needs_asset -> NO dev ticket.
    deps_no_progress = runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda _: WorkflowState.DRAFT_READY,
        reject_note=lambda _: None,
        python_steps={},
        changed_code_paths=lambda _: [],
        invoke=lambda slots, *a, log_dir, **kw: (
            log_dir.mkdir(parents=True, exist_ok=True),
            AgentResult(slots[0].cli, True, False, log_dir / 'sb.log'),
        )[1],
    )
    report1 = runner.run_queue(tmp_path, deps_no_progress, once=True)
    assert report1.blocked == [slug]
    assert not list((tmp_path / 'topics/dev-tickets').glob('*.yaml'))

    # 2. A separate unexpected exception still needs a dev ticket.
    root_exc = tmp_path / 'exc_case'
    add_to_queue(
        root_exc,
        QueueEntry(slug='muoi-va-huyet-ap-v2', title='HIV asset', question='Q?', added='2026-12-01'),
    )
    project_exc = create_v2_project_fixture(root_exc / 'projects', state=WorkflowState.DRAFT_READY)
    rev_exc = project_exc / 'revisions/001'
    (rev_exc / 'storyboard/storyboard.yaml').unlink()
    (rev_exc / 'storyboard/parts').mkdir(parents=True, exist_ok=True)
    write_yaml_atomic(rev_exc / 'storyboard/parts/S01.yaml', {
        'id': 'S01',
        'script_line_id': first_line['id'],
        'script_sha256': storyboard_parts.script_hashes(rev_exc)['S01'],
        'narration': first_line['text'],
        'status': 'needs_asset',
        'missing': 'thiếu component anatomy: skin_barrier_cross_section',
    })

    def boom(*a, **kw):
        raise RuntimeError('unexpected storyboard wrapper error')

    deps_exc = replace(deps_no_progress, create_project=lambda *_: project_exc, invoke=boom)
    runner._run_agent_invocation(
        root_exc,
        deps_exc,
        QueueEntry(slug=project_exc.name, title='HIV asset', question='Q?', added='2026-12-01'),
        project_exc,
        runner.RunReport(),
        step='storyboard_design',
        brief_context='',
        log_dir=root_exc / 'topics/logs' / project_exc.name,
    )
    ticket, = incidents.open_tickets(root_exc)
    assert ticket['code'] == 'unclassified.RuntimeError'
    assert ticket['target']['field'].endswith(':boom')

    # 3. Repair detects needs_asset and routes to fixer (scope storyboard_director) without LLM diagnosis.
    logs = tmp_path / 'topics/logs' / slug
    monkeypatch.setattr(repair_service, '_active', lambda *_: False)
    monkeypatch.setattr(factory, 'wake_background', lambda *_: None)
    assert repair_service.repair_once(
        tmp_path, slug, invoke=lambda *a, **kw: pytest.fail('must not call diagnose'),
    ) == 'retry_requested'
    assert not list((tmp_path / 'topics/dev-tickets').glob('*.yaml'))
    guidance = read_yaml(logs / 'leader-guidance.yaml')
    assert guidance['step'] == 'storyboard_design'
    assert guidance['role'] == 'storyboard_director'

    calls: list[str] = []
    deps_fixer = replace(
        deps_no_progress,
        invoke=lambda slots, *a, log_dir, role, **kw: (
            calls.append(role),
            log_dir.mkdir(parents=True, exist_ok=True),
            AgentResult(slots[0].cli, True, False, log_dir / 'fixer.log'),
        )[2],
    )
    runner._run_agent_invocation(
        tmp_path,
        deps_fixer,
        QueueEntry(slug=slug, title='HIV asset', question='Q?', added='2026-12-01'),
        project,
        runner.RunReport(),
        step='storyboard_design',
        brief_context='',
        log_dir=logs,
    )
    assert calls == ['fixer']


def test_r2_item4_stuck_review_budget_projects_diagnose_once_and_obsolete_tickets(
    tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.setattr(repair_service, '_active', lambda *_: False)
    diag_calls: list[tuple[str, str]] = []

    def fake_ask(root, slug_arg, role, step, prompt, report_path, model, invoke):
        diag_calls.append((slug_arg, step))
        return repair_service.Diagnosis(
            action='hold',
            cause='Hình ảnh cảnh S01 chưa khớp mô tả VR4-01 sau 4 lượt chấm.',
            evidence=['reviews/review-budget.yaml'],
            brief='Chọn hướng sửa cảnh S01.',
            doctor_options=[
                repair_service.DoctorOption(
                    label='Giao Thợ sửa dựng lại cảnh S01 theo VR4-01',
                    detail='Chỉnh lại bố cục cảnh S01 bằng asset có sẵn.',
                    action='delegate',
                    delegate_role='storyboard_director',
                    direction='Sửa cảnh S01 xử lý issue VR4-01.',
                ),
                repair_service.DoctorOption(
                    label='Chấp nhận bản hiện tại cho cảnh S01',
                    detail='Giữ nguyên cảnh S01 hiện có.',
                    action='retry_cycle',
                    direction='Tiếp tục với cảnh S01 hiện tại.',
                ),
            ],
        )

    monkeypatch.setattr(repair_service, '_ask', fake_ask)

    # Case A (Gạo lứt rev 003): blocked.txt = ReviewBudgetExhausted 4/4, phase retry_requested, open deterministic_data ticket.
    root_gao = tmp_path / 'gao'
    p_gao = _make_v2_project_in_state(root_gao / 'projects', WorkflowState.PRODUCTION_IN_PROGRESS)
    rev_gao = p_gao / 'revisions/003'
    (p_gao / 'revisions/001').rename(rev_gao)
    manifest_gao = read_yaml(p_gao / 'project.yaml')
    manifest_gao['active_revision'] = '003'
    write_yaml_atomic(p_gao / 'project.yaml', manifest_gao)
    write_yaml_atomic(rev_gao / review_budget.LEDGER, {
        'version': 1,
        'stages': {
            'visual': [
                {'event_id': f'v{i}', 'recorded_result': {'passed': False},
                 'evidence': {'issues': [{'issue_id': 'VR4-01', 'scene': 'S01'}]}}
                for i in range(4)
            ],
        },
        'grants': {'visual': [{'grant_id': 'doctor:q0', 'extra_rounds': 1, 'source': 'doctor'}]},
    })
    logs_gao = root_gao / 'topics/logs' / p_gao.name
    logs_gao.mkdir(parents=True)
    inc_gao = incidents.Incident(
        '003', 'visual_review', 'legacy:reviewbudgetexhausted: review budget exhausted: visual; <n>/<n>',
        incidents.Target(file='reviews/visual-review.yaml'), 'fp-gao', 'deterministic_data',
    )
    t_gao = incidents.open_ticket(root_gao, p_gao.name, inc_gao, cause='Review budget exhausted: visual; 4/4')
    write_hold_yaml(logs_gao / repair_service.REPORT, {'revision': '003', 'phase': 'retry_requested'})
    write_block_fixture(logs_gao / 'blocked.txt',
        'bước visual_review lỗi: ReviewBudgetExhausted: Review budget exhausted: visual; 4/4; stop_and_present_to_doctor.',
        encoding='utf-8',
    )

    assert repair_service.repair_once(root_gao, p_gao.name) == 'needs_attention'
    assert repair_service.repair_once(root_gao, p_gao.name) == 'needs_attention'
    assert diag_calls == [(p_gao.name, 'repair_diagnose')]
    assert read_yaml(t_gao)['status'] == 'obsolete'
    assert dashboard._awaiting_dev(root_gao, p_gao.name, '003') is None
    q_gao = doctor_questions.open_question(root_gao, p_gao.name)
    assert q_gao is not None
    opt_ids = [o['id'] for o in q_gao['options']]
    assert opt_ids == ['opt-1', 'opt-2', 'pause_project']
    assert 'retry_repair_cycle' not in opt_ids
    assert 'VR4-01' in q_gao['options'][0]['direction']

    # Case B (Uống 1 viên C rev 001): NO blocked.txt, phase retry_requested, open visual 3/3 ticket.
    root_c = tmp_path / 'vien_c'
    p_c = _make_v2_project_in_state(root_c / 'projects', WorkflowState.PRODUCTION_IN_PROGRESS)
    rev_c = p_c / 'revisions/001'
    write_yaml_atomic(rev_c / review_budget.LEDGER, {
        'version': 1,
        'stages': {
            'visual': [{'event_id': f'c{i}', 'recorded_result': {'passed': False}} for i in range(3)],
        },
    })
    logs_c = root_c / 'topics/logs' / p_c.name
    logs_c.mkdir(parents=True)
    inc_c = incidents.Incident(
        '001', 'visual_review', 'legacy:reviewbudgetexhausted: review budget exhausted: visual; <n>/<n>',
        incidents.Target(file='reviews/visual-review.yaml'), 'fp-c', 'deterministic_data',
    )
    t_c = incidents.open_ticket(root_c, p_c.name, inc_c, cause='Review budget exhausted: visual; 3/3')
    write_hold_yaml(logs_c / repair_service.REPORT, {'revision': '001', 'phase': 'retry_requested'})

    assert dashboard._awaiting_dev(root_c, p_c.name, '001') is None
    assert repair_service.repair_once(root_c, p_c.name) == 'waiting_retry'
    assert diag_calls == [(p_gao.name, 'repair_diagnose')]
    assert read_yaml(t_c)['status'] == 'obsolete'
    assert not incidents.open_tickets(root_c)
    assert dashboard._awaiting_dev(root_c, p_c.name, '001') is None


def test_r3_review_budget_diagnosis_failure_uses_delegate_fallback_with_open_issues(
    tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.setattr(repair_service, '_active', lambda *_: False)
    monkeypatch.setattr(factory, 'wake_background', lambda *_: None)

    # 1. repair_once path (script stage): diagnosis fails -> 3 fallback options, option 1 delegates to writer with issue list.
    root_s = tmp_path / 'script_fallback'
    p_s = _make_v2_project_in_state(root_s / 'projects', WorkflowState.DRAFT_READY)
    rev_s = p_s / 'revisions/001'
    logs_s = root_s / 'topics/logs' / p_s.name
    logs_s.mkdir(parents=True)
    write_yaml_atomic(rev_s / review_budget.LEDGER, {
        'version': 1,
        'stages': {
            'script': [
                {'event_id': f's{i}', 'input_sha256': f'{i}' * 64, 'recorded_result': {'passed': False}}
                for i in range(2)
            ],
        },
    })
    write_yaml_atomic(rev_s / 'reviews/script-review-log.yaml', {
        'version': 1,
        'rounds': [{
            'round': 2,
            'passed': False,
            'issues': [
                {'issue_id': 'SR2-01', 'line': 'L03', 'problem': 'Thiếu ví dụ cụ thể.'},
                {'issue_id': 'SR2-02', 'line': 'L08', 'problem': 'Câu chuyển còn cứng.'},
                {'issue_id': 'SR2-03', 'line': 'L01', 'problem': 'Đã sửa xong.'},
            ],
            'issue_statuses': {'SR2-01': 'still_open', 'SR2-02': 'still_open', 'SR2-03': 'resolved'},
        }],
    })
    write_block_fixture(logs_s / 'blocked.txt',
        'bước script_review lỗi: ReviewBudgetExhausted: Review budget exhausted: script; 2/2; issues=[SR2-01, SR2-02].',
        encoding='utf-8',
    )

    ask_attempts: list[str] = []

    def failing_ask(*args, **kwargs):
        ask_attempts.append('called')
        raise RuntimeError('diagnosis CLI unavailable')

    monkeypatch.setattr(repair_service, '_ask', failing_ask)

    assert repair_service.repair_once(root_s, p_s.name) == 'needs_attention'
    assert ask_attempts == ['called']
    assert not incidents.open_tickets(root_s)
    q_s = doctor_questions.open_question(root_s, p_s.name)
    assert q_s is not None
    opt_ids_s = [o['id'] for o in q_s['options']]
    assert len(opt_ids_s) == 3
    assert 'retry_repair_cycle' not in opt_ids_s
    assert opt_ids_s[1:] == ['accept_current_stage', 'pause_project']
    opt1_s = q_s['options'][0]
    assert opt1_s['action'] == 'delegate'
    assert opt1_s['delegate_role'] == 'writer'
    assert 'SR2-01' in opt1_s['direction'] and 'L03' in opt1_s['direction']
    assert 'SR2-02' in opt1_s['direction'] and 'L08' in opt1_s['direction']
    assert 'SR2-03' not in opt1_s['direction']

    # 2. runner path (escalate_review_budget_exhausted on visual stage): diagnosis returns <2 options -> same fallback.
    root_v = tmp_path / 'visual_fallback'
    add_to_queue(root_v, QueueEntry(slug='muoi-va-huyet-ap-v2', title='Visual fallback', question='Q?', added='2026-12-01'))
    p_v = _make_v2_project_in_state(root_v / 'projects', WorkflowState.PRODUCTION_IN_PROGRESS)
    rev_v = p_v / 'revisions/001'
    write_yaml_atomic(rev_v / review_budget.LEDGER, {
        'version': 1,
        'stages': {
            'visual': [
                {
                    'event_id': f'v{i}',
                    'recorded_result': {'passed': False},
                    'evidence': {'issues': [{'issue_id': 'VR3-01', 'scene': 'S04'}]},
                }
                for i in range(3)
            ],
        },
    })

    insufficient_calls: list[str] = []

    def insufficient_ask(*args, **kwargs):
        insufficient_calls.append('called')
        return repair_service.Diagnosis(
            action='hold',
            cause='Chưa đủ phương án.',
            evidence=['reviews/review-budget.yaml'],
            brief='Cần xem lại.',
            doctor_options=[
                repair_service.DoctorOption(
                    label='Chỉ có 1 phương án',
                    detail='Không đủ 2-3 phương án.',
                    action='delegate',
                    delegate_role='storyboard_director',
                    direction='Sửa S04.',
                ),
            ],
        )

    monkeypatch.setattr(repair_service, '_ask', insufficient_ask)

    deps = runner.RunDeps(
        create_project=lambda *_: p_v,
        read_state=lambda _: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda _: None,
        python_steps={},
        changed_code_paths=lambda _: [],
        invoke=lambda *a, **kw: pytest.fail('exhausted budget must raise before invoke'),
        visual_review_pending=lambda _: True,
    )
    report_v = runner.run_queue(root_v, deps, once=True)
    assert report_v.blocked == [p_v.name]
    assert insufficient_calls == ['called']
    assert not incidents.open_tickets(root_v)
    q_v = doctor_questions.open_question(root_v, p_v.name)
    assert q_v is not None
    opt_ids_v = [o['id'] for o in q_v['options']]
    assert len(opt_ids_v) == 3
    assert 'retry_repair_cycle' not in opt_ids_v
    assert opt_ids_v[1:] == ['accept_current_stage', 'pause_project']
    opt1_v = q_v['options'][0]
    assert opt1_v['action'] == 'delegate'
    assert opt1_v['delegate_role'] == 'storyboard_director'
    assert 'VR3-01' in opt1_v['direction'] and 'S04' in opt1_v['direction']


def test_r2_item5_legacy_revise_product_ticket_auto_releases_to_fixer(
    tmp_path: Path, monkeypatch,
) -> None:
    project, _, _ = _setup_station12_revise_project(tmp_path)
    slug = project.name
    logs = tmp_path / 'topics/logs' / slug
    guidance = logs / 'leader-guidance.yaml'
    brief = 'Khôi phục mascot_pose ở S01–S04 trong storyboard/storyboard.yaml.'
    write_yaml_atomic(guidance, {
        'revision': '001', 'role': 'storyboard_director', 'step': 'revise_product', 'brief': brief,
    })
    rejection = 'Storyboard không đạt chuẩn phong cách A — thiếu mascot_pose tại: Scene S01, S02'
    (logs / 'repair-scope-rejection.txt').write_text(rejection, encoding='utf-8')
    monkeypatch.setattr(app_update, 'startup_version', lambda: {'hash': None, 'date': None})
    inc = incidents.Incident(
        revision='001',
        station='revise_product',
        code=f'legacy:{incidents.normalize_legacy_reason(rejection)}',
        target=incidents.Target(),
        input_hash='h-fishbone',
        klass='code_defect',
    )
    ticket_path = incidents.open_ticket(tmp_path, slug, inc, cause=rejection)
    raw_ticket = read_yaml(ticket_path)
    raw_ticket.pop('code_version', None)
    raw_ticket['opened_at'] = '2026-11-30T08:00:00+00:00'
    write_yaml_atomic(ticket_path, raw_ticket)
    write_hold_yaml(logs / repair_service.REPORT, {
        'revision': '001', 'phase': 'awaiting_dev', 'dev_ticket': ticket_path.relative_to(tmp_path).as_posix(),
        'incident_key': inc.key(),
    })
    write_block_fixture(logs / 'blocked.txt', 'Chờ dev lead sửa code: ' + rejection, encoding='utf-8')

    monkeypatch.setattr(repair_service, '_active', lambda *_: False)
    monkeypatch.setattr(
        repair_service,
        '_release',
        lambda r, s: (
            clear_block_fixture(logs / 'blocked.txt', missing_ok=True),
            clear_hold_fixture(logs / 'agent-retry.yaml', missing_ok=True),
        ),
    )
    monkeypatch.setattr(repair_service, "_ticket_code_changed", lambda *_: True)
    monkeypatch.setattr(
        app_update, 'startup_version', lambda: {'hash': 'c0ffee99', 'date': '2026-12-02T00:00:00+00:00'},
    )

    assert repair_service.repair_once(tmp_path, slug) == 'retry_requested'
    assert read_yaml(ticket_path)['status'] == 'fixed'
    assert read_yaml(ticket_path)['fixed_by'] == 'c0ffee99'
    assert read_yaml(guidance)['validation_feedback'] == rejection

    seen_calls: list[tuple[str, str]] = []
    deps = runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda _: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda _: None,
        python_steps={'produce': lambda _: None},
        changed_code_paths=lambda _: [],
        invoke=lambda slots, prompt, *, role, log_dir, **_: (
            seen_calls.append((role, slots[0].model)),
            log_dir.mkdir(parents=True, exist_ok=True),
            AgentResult(slots[0].cli, True, False, log_dir / 'ok.log'),
        )[2],
        visual_review_pending=lambda _: False,
    )
    runner._run_agent_invocation(
        tmp_path,
        deps,
        QueueEntry(slug=slug, title='Hóc xương cá', question='Q?', added='2026-12-01'),
        project,
        runner.RunReport(),
        step='revise_product',
        brief_context='',
        log_dir=logs,
    )
    assert seen_calls == [('fixer', 'gemini-4-neon-medium')]
