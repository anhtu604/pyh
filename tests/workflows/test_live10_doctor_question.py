"""Tests for LIVE10 Requirement 4: doctor question option ordering and repair-needs-asset handoff."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from healthvideo.domain.gate_review import GateKind
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.workflows import (
    doctor_questions,
    gate_review,
    holds,
    incidents,
    production_retry,
    repair_service,
    runner,
)
from tests.helpers import create_v2_project_fixture, write_critic_review_fixture


def _setup_needs_asset_project(
    tmp_path: Path,
    *,
    state: WorkflowState = WorkflowState.PRODUCTION_IN_PROGRESS,
    scenes: list[str] | None = None,
    missing: list[str] | None = None,
):
    project = create_v2_project_fixture(tmp_path / 'projects', state=WorkflowState.AWAITING_MEDICAL_REVIEW)
    if state == WorkflowState.PRODUCTION_IN_PROGRESS:
        write_critic_review_fixture(project)
        gate_review.approve_gate(
            project, GateKind.MEDICAL, reviewer='BS An', now=datetime(2026, 12, 1, tzinfo=UTC),
        )
        manifest = read_yaml(project / 'project.yaml')
        manifest['state'] = WorkflowState.PRODUCTION_IN_PROGRESS.value
        write_yaml_atomic(project / 'project.yaml', manifest)
    slug = project.name
    logs = tmp_path / 'topics/logs' / slug
    logs.mkdir(parents=True, exist_ok=True)
    layout = repair_service.resolve_project_layout(project)
    scene_list = list(scenes or ['S02'])
    missing_list = list(missing or ['assets/illustrations/missing-scene.png'])
    failure = incidents.Incident(
        '001',
        'produce',
        'needs_asset.visual_exhausted',
        incidents.Target(file='storyboard/storyboard.yaml'),
        'fixture-exhausted',
        'content_quality',
        message=f"needs_asset.visual_exhausted: {', '.join(scene_list)}",
        details={'scenes': scene_list, 'missing': missing_list},
    )
    detected = {
        'key': 'abcd1234abcd1234',
        'scenes': scene_list,
        'missing': missing_list,
        'summary': failure.message,
        'visual_evidence': [],
        'credit_card': False,
    }
    record_path = logs / repair_service.REPORT
    record = {'revision': '001', 'attempts': 0, 'needs_asset_counts': {detected['key']: 1}}
    return project, slug, layout, logs, failure, detected, record, record_path


def test_existing_asset_assignment_supports_repair_needs_asset_and_doctor_escalation(
    tmp_path: Path,
) -> None:
    project, slug, _, _, failure, _, _, _ = _setup_needs_asset_project(tmp_path)

    # 1. doctor-escalation source
    doc_failure = incidents.Incident(
        '001',
        'produce',
        'needs_asset.visual_exhausted',
        incidents.Target(file='storyboard/storyboard.yaml'),
        'fixture-doc-escalation',
        'doctor_decision',
        message='needs_asset.visual_exhausted: S02',
    )
    q = doctor_questions.ask(
        tmp_path,
        slug,
        station='repair',
        kind='escalation',
        question='Thay hình?',
        options=[
            {'id': 'fixer_replace_existing_asset', 'label': 'Thay hình', 'detail': 'Dùng hình có sẵn.'},
            {'id': 'pause_project', 'label': 'Tạm dừng', 'detail': 'Dừng.'},
        ],
        fingerprint='escalation:needs_asset:abcd1234abcd1234:1',
        incident=doc_failure,
    )
    doctor_questions.answer(tmp_path, slug, q['id'], 'fixer_replace_existing_asset')
    doc_guide = {
        'source': 'doctor-escalation',
        'question_id': q['id'],
        'revision': '001',
        'scenes': ['S02'],
    }
    doc_assigned = repair_service.existing_asset_assignment(tmp_path, slug, doc_guide)
    assert doc_assigned is not None
    assert doc_assigned[0].key() == doc_failure.key()
    assert doc_assigned[1] == ['S02']

    # 2. repair-needs-asset source resolving via production_incident fallback
    production_retry.record_failure(
        tmp_path, project, WorkflowState.PRODUCTION_IN_PROGRESS, incidents.IncidentError(failure),
    )
    guide_from_prod = {
        'source': 'repair-needs-asset',
        'revision': '001',
        'step': 'revise_product',
        'role': 'storyboard_director',
        'needs_asset_key': 'abcd1234abcd1234',
        'scenes': ['S02'],
        'missing_assets': ['assets/illustrations/missing-scene.png'],
    }
    prod_assigned = repair_service.existing_asset_assignment(tmp_path, slug, guide_from_prod)
    assert prod_assigned is not None
    assert prod_assigned[0].key() == failure.key()
    assert prod_assigned[1] == ['S02']

    # 3. repair-needs-asset source reconstructing minimal Incident when no stored incident exists
    holds.set_section(holds.path_for(tmp_path, slug), 'production', None)
    guide_minimal = {
        'source': 'repair-needs-asset',
        'revision': '001',
        'step': 'revise_product',
        'role': 'storyboard_director',
        'needs_asset_key': 'deadbeef12345678',
        'scenes': ['S03'],
        'missing_assets': ['assets/illustrations/other.png'],
        'brief': 'Dựng lại cảnh S03.',
    }
    min_assigned = repair_service.existing_asset_assignment(tmp_path, slug, guide_minimal)
    assert min_assigned is not None
    assert min_assigned[0].code == 'needs_asset.visual_exhausted'
    assert min_assigned[0].revision == '001'
    assert min_assigned[1] == ['S03']


def test_ask_asset_handoff_failure_puts_open_asset_ticket_recommended_first(
    tmp_path: Path,
) -> None:
    _, slug, _, _, _, _, _, _ = _setup_needs_asset_project(tmp_path)
    guide = {
        'source': 'repair-needs-asset',
        'revision': '001',
        'step': 'revise_product',
        'role': 'storyboard_director',
        'needs_asset_key': 'abcd1234abcd1234',
        'scenes': ['S02'],
        'missing_assets': ['assets/illustrations/missing-scene.png'],
        'brief': 'Thay hình S02.',
    }
    assert repair_service.ask_after_existing_asset_repair(
        tmp_path,
        slug,
        guide,
        'Cần mở phạm vi sửa đồng thời storyboard và manifest.',
    )
    question = doctor_questions.open_question(tmp_path, slug)
    assert question is not None
    assert question['fingerprint'] == 'asset-handoff:repair-needs-asset:abcd1234abcd1234'
    assert [opt['id'] for opt in question['options']] == ['open_asset_ticket', 'pause_project']
    assert question['options'][0]['label'] == 'Mở phiếu dựng hình cho dev lead (đề xuất)'
    assert '(đề xuất)' in question['options'][0]['label']
    assert 'assets/illustrations/missing-scene.png' in question['options'][0].get('direction', '')


def test_handle_needs_asset_orders_fixer_first_on_fresh_exhaustion_and_ignores_pre_ticket_failures(
    tmp_path: Path,
) -> None:
    _, slug, layout, logs, failure, detected, record, record_path = _setup_needs_asset_project(tmp_path)
    fixed_at = datetime(2026, 12, 3, 10, 55, 31, tzinfo=UTC)
    before_ticket = fixed_at - timedelta(minutes=30)

    # Closed asset ticket at 10:55:31Z + pre-ticket failures before fixed_at
    write_yaml_atomic(
        tmp_path / f'topics/dev-tickets/{slug}-f1d3a53bf7b0.yaml',
        {
            'incident_key': 'f1d3a53bf7b0',
            'slug': slug,
            'revision': '001',
            'station': 'produce',
            'code': 'needs_asset.visual_exhausted',
            'target': {'file': 'storyboard/storyboard.yaml'},
            'status': 'fixed',
            'fixed_at': fixed_at.isoformat(),
            'fixed_by': 'assets:1111,2222',
            'evidence': ['reviews/visual/candidates.yaml'],
            'files': [],
            'asset_baseline': {'assets/illustrations/missing-scene.png': {'png': '1111'}},
        },
    )
    write_yaml_atomic(
        runner.fix_ledger_path(tmp_path, slug),
        {
            'version': 1,
            'entries': [
                {
                    'at': before_ticket.isoformat(),
                    'revision': '001',
                    'step': 'revise_product',
                    'owner_role': 'storyboard_director',
                    'scenes': ['S02'],
                    'issues': ['PR1-01'],
                    'outcome': 'no_change',
                    'rejection': 'Pre-ticket failure before fixed_at.',
                },
                {
                    'at': (fixed_at + timedelta(minutes=10)).isoformat(),
                    'revision': '001',
                    'step': 'revise_product',
                    'owner_role': 'storyboard_director',
                    'scenes': ['S02'],
                    'issues': ['PR1-01'],
                    'outcome': 'rejected',
                    'rejection': 'Thợ sửa chưa đổi asset hoặc thành phần hình ở các cảnh này.',
                },
                {
                    'at': (fixed_at + timedelta(minutes=20)).isoformat(),
                    'revision': '001',
                    'step': 'revise_product',
                    'owner_role': 'storyboard_director',
                    'scenes': ['S02'],
                    'issues': ['PR1-01'],
                    'outcome': 'accepted',
                    'rejection': '',
                },
            ],
        },
    )

    assert repair_service._handle_needs_asset(
        tmp_path, slug, layout, logs, failure, failure.message, record, record_path, detected,
    ) == 'needs_attention'
    question = doctor_questions.open_question(tmp_path, slug)
    assert question is not None
    assert [opt['id'] for opt in question['options']] == [
        'fixer_replace_existing_asset', 'open_asset_ticket', 'pause_project',
    ]
    assert '(đề xuất)' in question['options'][0]['label']
    assert '(đề xuất)' not in question['options'][1]['label']


def test_handle_needs_asset_puts_open_asset_ticket_first_after_no_change_or_prior_fixer_answer(
    tmp_path: Path,
) -> None:
    # Case A: fix-ledger has un-superseded no_change for storyboard_director on overlapping scene
    root_a = tmp_path / 'ledger_no_change'
    _, slug_a, layout_a, logs_a, failure_a, detected_a, record_a, record_path_a = _setup_needs_asset_project(
        root_a,
    )
    write_yaml_atomic(
        runner.fix_ledger_path(root_a, slug_a),
        {
            'version': 1,
            'entries': [
                {
                    'at': datetime(2026, 12, 4, 2, 51, 36, tzinfo=UTC).isoformat(),
                    'revision': '001',
                    'step': 'revise_product',
                    'owner_role': 'storyboard_director',
                    'scenes': ['S02'],
                    'issues': ['PR1-01'],
                    'outcome': 'no_change',
                    'rejection': 'Cần mở phạm vi sửa đồng thời storyboard và manifest.',
                },
            ],
        },
    )
    assert repair_service._handle_needs_asset(
        root_a, slug_a, layout_a, logs_a, failure_a, failure_a.message, record_a, record_path_a, detected_a,
    ) == 'needs_attention'
    q_a = doctor_questions.open_question(root_a, slug_a)
    assert q_a is not None
    assert [opt['id'] for opt in q_a['options']] == [
        'open_asset_ticket', 'pause_project', 'fixer_replace_existing_asset',
    ]
    assert q_a['options'][0]['label'] == 'Mở phiếu dựng hình mới cho dev lead (đề xuất)'
    assert '(đề xuất)' in q_a['options'][0]['label']
    assert '(đề xuất)' not in q_a['options'][2]['label']

    # Case B: doctor_questions.history already has an answered fixer_replace_existing_asset
    root_b = tmp_path / 'prior_fixer_answer'
    _, slug_b, layout_b, logs_b, failure_b, detected_b, record_b, record_path_b = _setup_needs_asset_project(
        root_b,
    )
    prev_failure_b = repair_service._needs_asset_escalation(failure_b, detected_b['key'], 1)
    prev_q = doctor_questions.ask(
        root_b,
        slug_b,
        station='repair',
        kind='escalation',
        question='Thiếu asset ở S02',
        options=[
            {'id': 'fixer_replace_existing_asset', 'label': 'Thợ sửa thay hình (đề xuất)', 'detail': 'Thay.'},
            {'id': 'open_asset_ticket', 'label': 'Mở phiếu', 'detail': 'Mở.'},
        ],
        fingerprint=f"escalation:needs_asset:{detected_b['key']}:{prev_failure_b.key()[:12]}",
        incident=prev_failure_b,
    )
    doctor_questions.answer(root_b, slug_b, prev_q['id'], 'fixer_replace_existing_asset')
    assert repair_service._handle_needs_asset(
        root_b, slug_b, layout_b, logs_b, failure_b, failure_b.message, record_b, record_path_b, detected_b,
    ) == 'needs_attention'
    q_b = doctor_questions.open_question(root_b, slug_b)
    assert q_b is not None
    assert [opt['id'] for opt in q_b['options']] == [
        'open_asset_ticket', 'pause_project', 'fixer_replace_existing_asset',
    ]
    assert '(đề xuất)' in q_b['options'][0]['label']
    assert '(đề xuất)' not in q_b['options'][2]['label']
