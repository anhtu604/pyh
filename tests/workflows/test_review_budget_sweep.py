"""Regression tests for PYH-004 2026-12-12 review-budget ticket sweeping."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.telemetry import ACTIVITY_FILE
from healthvideo.workflows import (
    doctor_questions,
    holds,
    incidents,
    repair_service,
    review_budget,
    runner,
)
from tests.helpers import create_v2_project_fixture, legacy_doctor_question

PRODUCT_BLOCK_REASON = (
    'duyệt sản phẩm lỗi: Review budget exhausted: product; 10/10; stop_and_present_to_doctor; '
    'assigned_role=editor; evidence=reviews/review-budget.yaml; '
    "issues=['PR8-02']. Route the open issues to a permitted owner, then use bounded review credit or a dev ticket."
)


def _read_activity(root: Path) -> list[dict[str, Any]]:
    path = root / ACTIVITY_FILE
    if not path.is_file():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding='utf-8').splitlines()
        if line.strip()
    ]


def _setup_product_budget_case(
    root: Path,
    *,
    with_block: bool = True,
    block_stage: str = 'product',
    used_rounds: int = 10,
    auto_grants: int = 6,
    doctor_grants: int = 1,
    paused: bool = False,
    with_manifest: bool = True,
    with_ledger: bool = True,
) -> tuple[Path, str, str]:
    """Create a v2 project with a product review-budget ticket, ledger, and holds."""
    project = create_v2_project_fixture(
        root / 'projects',
        state=WorkflowState.DRAFT_READY,
    )
    manifest_path = project / 'project.yaml'
    write_yaml_atomic(
        manifest_path,
        {**read_yaml(manifest_path), 'state': WorkflowState.PRODUCTION_IN_PROGRESS.value},
    )
    slug = project.name
    rev = project / 'revisions' / '001'

    events = [
        {
            'event_id': f'prod-r{i}',
            'recorded_result': {
                'round': i,
                'passed': False,
                'issues': [{'issue_id': 'PR8-02', 'at': 'S19'}],
            },
            'evidence': {
                'round': i,
                'passed': False,
                'issues': [{'issue_id': 'PR8-02', 'at': 'S19'}],
            },
        }
        for i in range(1, used_rounds + 1)
    ]
    grants = [
        {
            'grant_id': f'auto:product:g{i}',
            'extra_rounds': 1,
            'source': 'auto',
            'issue_key': 'product:PR8-02',
            'at_used': 3 + i,
        }
        for i in range(auto_grants)
    ] + [
        {
            'grant_id': f'doctor:dq-{i}',
            'extra_rounds': 1,
            'source': 'doctor',
            'issue_key': 'product:PR8-02',
            'at_used': 3 + auto_grants + i,
        }
        for i in range(doctor_grants)
    ]
    ledger_payload: dict[str, Any] = {'version': 1, 'stages': {'product': events}}
    if grants:
        ledger_payload['grants'] = {'product': grants}
    if with_ledger:
        write_yaml_atomic(rev / review_budget.LEDGER, ledger_payload)
    else:
        for rel in ('workflow/standards.yaml', 'storyboard/storyboard.yaml'):
            candidate = rev / rel
            if candidate.is_file():
                candidate.unlink()

    ticket_inc = incidents.Incident(
        revision='001',
        station='product_review',
        code='auto_resolution.review_budget.exhausted.product',
        target=incidents.Target(file=review_budget.LEDGER, field='product'),
        input_hash='a' * 64,
        klass='code_defect',
        message='Review budget exhausted: product; 10/10.',
        evidence=(review_budget.LEDGER,),
    )
    ticket_path = incidents.open_ticket(
        root,
        slug,
        ticket_inc,
        cause='Review budget exhausted: product; 10/10.',
    )
    ticket_id = ticket_path.stem

    logs_dir = root / 'topics' / 'logs' / slug
    logs_dir.mkdir(parents=True, exist_ok=True)
    hold_path = holds.path_for(root, slug)
    with holds.edit(hold_path) as ledger:
        ledger['repair'] = {
            'revision': '001',
            'attempts': 1,
            'phase': 'awaiting_dev',
            'dev_ticket': f'topics/dev-tickets/{ticket_id}.yaml',
            'incident_key': ticket_inc.key(),
        }
        ledger['dispatch'] = {
            'incident_key': ticket_inc.key(),
            'station': 'product_review',
            'fingerprint': ticket_inc.input_hash,
            'owner': 'dev',
            'kind': 'await_dev',
            'exit': {'ticket': ticket_id},
            'reason': 'Review budget exhausted: product; 10/10.',
        }

    if with_block:
        block_reason = (
            PRODUCT_BLOCK_REASON
            if block_stage == 'product'
            else f'bước {block_stage}_review lỗi: Review budget exhausted: {block_stage}; 3/3; stop_and_present_to_doctor.'
        )
        block_inc = incidents.Incident(
            revision='001',
            station=f'{block_stage}_review',
            code=f'review_budget.exhausted.{block_stage}',
            target=incidents.Target(file=review_budget.LEDGER, field=block_stage),
            input_hash='',
            klass='content_quality',
            message=block_reason,
            evidence=(review_budget.LEDGER,),
        )
        incidents.write_blocked(logs_dir / 'blocked.txt', block_reason, block_inc)

    if paused:
        write_yaml_atomic(
            logs_dir / runner.PAUSED_FILE,
            {'paused_at': '2026-12-06T10:38:52+00:00', 'by': 'doctor'},
        )

    if not with_manifest:
        (project / 'project.yaml').unlink()

    return project, slug, ticket_id


def _open_escalation_question(root: Path, slug: str) -> dict[str, Any]:
    return legacy_doctor_question(
        root,
        slug,
        station='repair',
        kind='escalation',
        question='Hết lượt chấm sản phẩm 10/10; cần bác sĩ chọn hướng xử lý.',
        options=[
            {'id': 'delegate_fixer', 'label': 'Giao Thợ sửa xử lý', 'detail': 'Sửa các cảnh còn lỗi.'},
            {'id': 'pause_project', 'label': 'Tạm dừng dự án', 'detail': 'Xem sau.'},
        ],
        fingerprint='escalation:product-10-10',
    )


def test_sweep_obsoletes_ticket_after_escalation_creates_question(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test 1: exhausted 10/10 product budget, escalation succeeds -> ticket obsolete & open escalation question."""
    _project, slug, ticket_id = _setup_product_budget_case(tmp_path)
    seen_during_escalation: dict[str, Any] = {}

    def fake_escalate(root: Path, esc_slug: str, project_dir: Path, *, detail: str, invoke=None) -> dict[str, Any]:
        # PYH-004 2026-12-12: ticket and block must still be intact while escalation runs.
        seen_during_escalation['ticket_status'] = incidents.read_ticket(root, ticket_id)['status']
        seen_during_escalation['block_present'] = holds.block(root, esc_slug) is not None
        seen_during_escalation['detail'] = detail
        return _open_escalation_question(root, esc_slug)

    monkeypatch.setattr(repair_service, 'escalate_review_budget_exhausted', fake_escalate)

    obsoleted = repair_service.sweep_review_budget_tickets(tmp_path, slug=slug)

    assert seen_during_escalation['ticket_status'] == 'open'
    assert seen_during_escalation['block_present'] is True
    assert obsoleted == [ticket_id]
    assert incidents.read_ticket(tmp_path, ticket_id)['status'] == 'obsolete'
    assert holds.block(tmp_path, slug) is None
    open_q = doctor_questions.open_question(tmp_path, slug)
    assert open_q is not None and open_q['kind'] == 'escalation'
    events = _read_activity(tmp_path)
    assert any(e.get('event') == 'review_budget_ticket_swept' and e.get('ticket_id') == ticket_id for e in events)
    assert not any(e.get('event') == 'review_budget_sweep_skipped' for e in events)


def test_sweep_obsoletes_ticket_when_escalation_question_already_open(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exception: an already-open escalation question allows obsoleting without re-escalating."""
    _project, slug, ticket_id = _setup_product_budget_case(tmp_path, with_block=False)
    existing = _open_escalation_question(tmp_path, slug)

    monkeypatch.setattr(
        repair_service,
        'escalate_review_budget_exhausted',
        lambda *a, **kw: pytest.fail('must not re-escalate when an escalation question is already open'),
    )

    obsoleted = repair_service.sweep_review_budget_tickets(tmp_path, slug=slug)

    assert obsoleted == [ticket_id]
    assert incidents.read_ticket(tmp_path, ticket_id)['status'] == 'obsolete'
    open_q = doctor_questions.open_question(tmp_path, slug)
    assert open_q is not None and open_q['id'] == existing['id'] and open_q['kind'] == 'escalation'


def test_sweep_skips_when_block_missing(tmp_path: Path) -> None:
    """Test 2a: missing block -> ticket stays open and review_budget_sweep_skipped is logged."""
    _project, slug, ticket_id = _setup_product_budget_case(tmp_path, with_block=False)

    obsoleted = repair_service.sweep_review_budget_tickets(tmp_path, slug=slug)

    assert obsoleted == []
    assert incidents.read_ticket(tmp_path, ticket_id)['status'] == 'open'
    assert holds.read_repair(holds.path_for(tmp_path, slug))['phase'] == 'awaiting_dev'
    skipped = [e for e in _read_activity(tmp_path) if e.get('event') == 'review_budget_sweep_skipped']
    assert len(skipped) == 1
    assert skipped[0]['slug'] == slug
    assert skipped[0]['ticket_id'] == ticket_id
    assert skipped[0]['reason'] == 'missing_block'


def test_sweep_skips_when_escalation_raises(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test 2b: escalate_review_budget_exhausted raises -> ticket & block stay, skip event logged."""
    _project, slug, ticket_id = _setup_product_budget_case(tmp_path)

    def boom(*args, **kwargs):
        raise RuntimeError('escalation service unavailable')

    monkeypatch.setattr(repair_service, 'escalate_review_budget_exhausted', boom)

    obsoleted = repair_service.sweep_review_budget_tickets(tmp_path, slug=slug)

    assert obsoleted == []
    assert incidents.read_ticket(tmp_path, ticket_id)['status'] == 'open'
    assert holds.block(tmp_path, slug) is not None
    assert (tmp_path / 'topics' / 'logs' / slug / 'blocked.txt').is_file()
    assert holds.read_repair(holds.path_for(tmp_path, slug))['phase'] == 'awaiting_dev'
    skipped = [e for e in _read_activity(tmp_path) if e.get('event') == 'review_budget_sweep_skipped']
    assert len(skipped) == 1
    assert skipped[0]['slug'] == slug
    assert skipped[0]['ticket_id'] == ticket_id
    assert 'RuntimeError' in skipped[0]['reason']


@pytest.mark.parametrize('mode', ['stub_noop', 'real_escalate'])
def test_sweep_skips_when_escalation_leaves_no_question(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
) -> None:
    """Test 2c: escalation returns without leaving an open escalation question -> ticket & block stay."""
    _project, slug, ticket_id = _setup_product_budget_case(tmp_path)
    if mode == 'stub_noop':
        monkeypatch.setattr(repair_service, 'escalate_review_budget_exhausted', lambda *a, **kw: None)
    else:
        monkeypatch.setattr(
            repair_service,
            '_ask',
            lambda *a, **kw: repair_service.Diagnosis(
                action='hold',
                cause='Hết lượt chấm product 10/10.',
                evidence=[review_budget.LEDGER],
                brief='Cần quyết định cho PR8-02.',
            ),
        )

    obsoleted = repair_service.sweep_review_budget_tickets(tmp_path, slug=slug)

    assert obsoleted == []
    assert incidents.read_ticket(tmp_path, ticket_id)['status'] == 'open'
    assert holds.block(tmp_path, slug) is not None
    assert doctor_questions.open_question(tmp_path, slug) is None
    skipped = [e for e in _read_activity(tmp_path) if e.get('event') == 'review_budget_sweep_skipped']
    assert len(skipped) == 1
    assert skipped[0]['slug'] == slug
    assert skipped[0]['ticket_id'] == ticket_id
    assert skipped[0]['reason'] == 'no_escalation_question'


@pytest.mark.parametrize(
    ('case', 'expected_reason_prefix'),
    [
        ('stage_mismatch', 'stage_mismatch:'),
        ('budget_disabled', 'review_budget_disabled'),
        ('not_exhausted', 'review_budget_not_exhausted'),
        ('missing_manifest', 'missing_project_manifest'),
        ('escalate_false', 'escalation_disabled'),
    ],
)
def test_sweep_skips_on_preflight_or_disabled_escalation(
    tmp_path: Path,
    case: str,
    expected_reason_prefix: str,
) -> None:
    """Every preflight failure or escalate=False on an unpaused project keeps ticket + block."""
    kwargs: dict[str, Any] = {}
    escalate = True
    if case == 'stage_mismatch':
        kwargs['block_stage'] = 'visual'
    elif case == 'budget_disabled':
        kwargs['with_ledger'] = False
    elif case == 'not_exhausted':
        kwargs.update(used_rounds=1, auto_grants=0, doctor_grants=0)
    elif case == 'missing_manifest':
        kwargs['with_manifest'] = False
    elif case == 'escalate_false':
        escalate = False

    _project, slug, ticket_id = _setup_product_budget_case(tmp_path, **kwargs)

    obsoleted = repair_service.sweep_review_budget_tickets(tmp_path, slug=slug, escalate=escalate)

    assert obsoleted == []
    assert incidents.read_ticket(tmp_path, ticket_id)['status'] == 'open'
    assert holds.block(tmp_path, slug) is not None
    skipped = [e for e in _read_activity(tmp_path) if e.get('event') == 'review_budget_sweep_skipped']
    assert len(skipped) == 1
    assert skipped[0]['slug'] == slug
    assert skipped[0]['ticket_id'] == ticket_id
    assert skipped[0]['reason'].startswith(expected_reason_prefix)


def test_sweep_paused_project_unchanged(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test 3: paused project keeps today's behaviour (obsolete ticket, clear block, stay paused)."""
    _project, slug, ticket_id = _setup_product_budget_case(tmp_path, paused=True)

    monkeypatch.setattr(
        repair_service,
        'escalate_review_budget_exhausted',
        lambda *a, **kw: pytest.fail('paused project must never be escalated'),
    )

    obsoleted = repair_service.sweep_review_budget_tickets(tmp_path, slug=slug)

    assert obsoleted == [ticket_id]
    assert incidents.read_ticket(tmp_path, ticket_id)['status'] == 'obsolete'
    assert holds.block(tmp_path, slug) is None
    assert holds.read_repair(holds.path_for(tmp_path, slug))['phase'] == 'resolved'
    assert runner.is_project_paused(tmp_path, slug) is True
    assert doctor_questions.open_question(tmp_path, slug) is None
    events = _read_activity(tmp_path)
    assert any(e.get('event') == 'review_budget_ticket_swept' and e.get('ticket_id') == ticket_id for e in events)
    assert not any(e.get('event') == 'review_budget_sweep_skipped' for e in events)


def test_sweep_skip_event_deduplicated_until_reason_changes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PYH-004 2026-12-12: repeated sweeps with the same skip reason log once; a new reason logs a new event."""
    _project, slug, ticket_id = _setup_product_budget_case(tmp_path, with_block=False)

    for _ in range(3):
        assert repair_service.sweep_review_budget_tickets(tmp_path, slug=slug) == []

    skipped = [e for e in _read_activity(tmp_path) if e.get('event') == 'review_budget_sweep_skipped']
    assert [(e['ticket_id'], e['reason']) for e in skipped] == [(ticket_id, 'missing_block')]
    assert incidents.read_ticket(tmp_path, ticket_id)['sweep_skip_reason'] == 'missing_block'

    # Change reason: restore block, but make escalation raise RuntimeError.
    logs_dir = tmp_path / 'topics' / 'logs' / slug
    block_inc = incidents.Incident(
        revision='001',
        station='product_review',
        code='review_budget.exhausted.product',
        target=incidents.Target(file=review_budget.LEDGER, field='product'),
        input_hash='',
        klass='content_quality',
        message=PRODUCT_BLOCK_REASON,
        evidence=(review_budget.LEDGER,),
    )
    incidents.write_blocked(logs_dir / 'blocked.txt', PRODUCT_BLOCK_REASON, block_inc)
    monkeypatch.setattr(
        repair_service,
        'escalate_review_budget_exhausted',
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError('escalation offline')),
    )

    for _ in range(2):
        assert repair_service.sweep_review_budget_tickets(tmp_path, slug=slug) == []

    skipped_after = [e for e in _read_activity(tmp_path) if e.get('event') == 'review_budget_sweep_skipped']
    assert [(e['ticket_id'], e['reason']) for e in skipped_after] == [
        (ticket_id, 'missing_block'),
        (ticket_id, 'escalation_error:RuntimeError'),
    ]
    assert incidents.read_ticket(tmp_path, ticket_id)['sweep_skip_reason'] == 'escalation_error:RuntimeError'
    assert incidents.read_ticket(tmp_path, ticket_id)['status'] == 'open'
    assert holds.block(tmp_path, slug) is not None


def test_sweep_attempts_escalation_at_most_once_per_ticket(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PYH-004 2026-12-12: escalate_review_budget_exhausted is called at most once per ticket."""
    _project, slug, ticket_id = _setup_product_budget_case(tmp_path)
    calls = 0

    def counting_escalate(*args, **kwargs):
        nonlocal calls
        calls += 1

    monkeypatch.setattr(repair_service, 'escalate_review_budget_exhausted', counting_escalate)

    for _ in range(3):
        assert repair_service.sweep_review_budget_tickets(tmp_path, slug=slug, escalate=True) == []

    assert calls == 1
    ticket_after = incidents.read_ticket(tmp_path, ticket_id)
    assert ticket_after['status'] == 'open'
    assert ticket_after['sweep_skip_reason'] == 'no_escalation_question'
    assert holds.block(tmp_path, slug) is not None
    skipped = [e for e in _read_activity(tmp_path) if e.get('event') == 'review_budget_sweep_skipped']
    assert [(e['ticket_id'], e['reason']) for e in skipped] == [(ticket_id, 'no_escalation_question')]
