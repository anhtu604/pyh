"""FX.31 (2026-12-17, PB-N01): edit_script change requests must grant 2 script review rounds."""

from __future__ import annotations

import copy
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

import pytest

from healthvideo.domain.gate_review import GateKind
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.workflows import (
    change_request,
    decision,
    factory,
    gate_review,
    holds,
    incidents,
    repair_service,
    review_budget,
    script_review,
)
from tests.helpers import create_v2_project_fixture

_PB_N01_SLUG = 'dung-than-de-giai-doc-chua-benh-khi-nao-than-hoat-tinh-moi-co-ich'
_PB_N01_REV_REL = Path('projects') / _PB_N01_SLUG / 'revisions/002'
_PB_N01_REQUEST_NAME = '20261216T235450948312-337338f129084386bc725696f401e6e1-requested.yaml'
_NOW = datetime(2026, 12, 17, 6, 34, tzinfo=UTC)


def _find_pb_n01_file(rel: Path) -> Path | None:
    """Locate a real PB-N01 rev 002 file read-only in this repo or the main worktree."""
    repo_root = Path(__file__).resolve().parents[2]
    direct = repo_root / rel
    if direct.is_file():
        return direct
    dot_git = repo_root / '.git'
    if dot_git.is_file():
        for line in dot_git.read_text(encoding='utf-8', errors='replace').splitlines():
            if line.lower().startswith('gitdir:'):
                gitdir = Path(line.split(':', 1)[1].strip())
                if not gitdir.is_absolute():
                    gitdir = (repo_root / gitdir).resolve()
                if gitdir.parent.name == 'worktrees' and gitdir.parents[1].name == '.git':
                    candidate = gitdir.parents[2] / rel
                    if candidate.is_file():
                        return candidate
    return None


@lru_cache(maxsize=1)
def _pb_n01_budget_template() -> dict[str, Any]:
    """Read real PB-N01 rev 002 review-budget.yaml once (read-only) at the 2026-12-17 13:34 2/2 state."""
    source = _find_pb_n01_file(_PB_N01_REV_REL / review_budget.LEDGER)
    if source is not None:
        raw = copy.deepcopy(read_yaml(source))
        # Reproduce 2026-12-17 13:34 before any manual doctor grant or subsequent live rounds:
        # preserve the real rev 002 script rounds 1–2 (round 2 passed=True) verbatim.
        return {
            'version': raw.get('version', 1),
            'stages': {
                'script': list((raw.get('stages') or {}).get('script') or [])[:2],
            },
        }
    return {
        'version': 1,
        'stages': {
            'script': [
                {
                    'event_id': 'a153d93e69f84ba29e0be919b8284c95',
                    'consumed_at': '2026-12-15T07:54:08.860224+00:00',
                    'recorded_result': {
                        'round': 1,
                        'script_sha256': '1' * 64,
                        'passed': False,
                        'issues': [{'issue_id': 'SR-01', 'line': 'N48'}],
                    },
                    'evidence': {
                        'outcome': 'reported',
                        'round': 1,
                        'script_sha256': '1' * 64,
                        'passed': False,
                        'issues': [{'issue_id': 'SR-01', 'line': 'N48'}],
                    },
                },
                {
                    'event_id': '3c37ceed80944f1abd60f974b86272fc',
                    'consumed_at': '2026-12-15T08:09:12.652655+00:00',
                    'recorded_result': {
                        'round': 2,
                        'script_sha256': '2' * 64,
                        'passed': True,
                        'issues': [],
                    },
                    'evidence': {
                        'outcome': 'reported',
                        'round': 2,
                        'script_sha256': '2' * 64,
                        'passed': True,
                        'issues': [],
                    },
                },
            ],
        },
    }


def _load_pb_n01_exhausted_budget() -> dict[str, Any]:
    return copy.deepcopy(_pb_n01_budget_template())


def _load_pb_n01_change_request() -> dict[str, Any]:
    """Read real PB-N01 rev 002 edit_script request (read-only), resetting applied=False."""
    source = _find_pb_n01_file(_PB_N01_REV_REL / 'reviews/changes' / _PB_N01_REQUEST_NAME)
    if source is not None:
        raw = copy.deepcopy(read_yaml(source))
        raw['applied'] = False
        raw.pop('outcome', None)
        raw.pop('attempts', None)
        return raw
    return {
        'at': '2026-12-16T23:54:50.948312+07:00',
        'by': 'doctor-chat',
        'kind': 'edit_script',
        'brief': 'Chỉ thêm cảnh mở đầu series PB theo FX.22: thêm 1 dòng đầu bản dài purpose: myth_quote.',
        'context': {'revision': '002', 'source': 'doctor-chat'},
        'applied': False,
    }


def _seed_pb_n01_copy(
    root: Path,
    *,
    state: WorkflowState = WorkflowState.NEEDS_MEDICAL_REVISION,
    with_pending_request: bool = True,
    with_exhausted_hold: bool = False,
    repair_phase: str | None = None,
) -> tuple[Path, Path]:
    """Build a PB-N01 rev 002 copy under tmp_path using the real review-budget.yaml data."""
    # Short slug keeps tmp_path safely under Windows MAX_PATH.
    slug = 'pb-n01-than-hoat-tinh'
    project = root / 'projects' / slug
    rev = project / 'revisions/002'
    (rev / 'reviews').mkdir(parents=True, exist_ok=True)
    side_state: dict[str, Any] | None = None
    if state is WorkflowState.NEEDS_MEDICAL_REVISION:
        side_state = {
            'type': WorkflowState.NEEDS_MEDICAL_REVISION.value,
            'resume_state': WorkflowState.DRAFT_READY.value,
            'reason_code': 'chat_change',
            'entered_at': '2026-12-16T23:54:50.948312+07:00',
        }
    elif state is WorkflowState.NEEDS_PRODUCTION_REVISION:
        side_state = {
            'type': WorkflowState.NEEDS_PRODUCTION_REVISION.value,
            'resume_state': WorkflowState.PRODUCTION_IN_PROGRESS.value,
            'reason_code': 'distribution_changed',
            'entered_at': '2026-12-16T21:43:18.600271+07:00',
        }
    write_yaml_atomic(
        project / 'project.yaml',
        {
            'schema_version': '2.0',
            'slug': slug,
            'language': 'vi',
            'content_profile': 'explain_first_v1',
            'state': state.value,
            'active_revision': '002',
            'side_state': side_state,
            'artifact_hashes': {
                'production': '34453968b58b7a11c3bd534041cea94608adb88ce2efca8889ec129c392a4df3',
            },
        },
    )
    write_yaml_atomic(rev / review_budget.LEDGER, _load_pb_n01_exhausted_budget())
    if with_pending_request:
        write_yaml_atomic(rev / 'reviews/changes' / _PB_N01_REQUEST_NAME, _load_pb_n01_change_request())
    if with_exhausted_hold:
        failure = incidents.Incident(
            '002',
            'script_review',
            'review_budget.exhausted.script',
            incidents.Target(file=review_budget.LEDGER, field='script'),
            '',
            'content_quality',
            f'Review budget exhausted: script; 2/2; stop_and_present_to_doctor; '
            f'assigned_role=writer; evidence={rev / review_budget.LEDGER}; issues=[]. '
            'Route the open issues to a permitted owner, then use bounded review credit or a dev ticket.',
            (review_budget.LEDGER,),
            {'usage': [2, 2], 'issues': []},
        )
        hold_path = holds.path_for(root, slug)
        incidents.write_blocked(hold_path.with_name('blocked.txt'), failure.message, failure)
        if repair_phase is not None:
            holds.write_repair(
                hold_path,
                {
                    'revision': '002',
                    'attempts': 0,
                    'phase': repair_phase,
                    'incident_key': failure.key(),
                    'incident': {'state': state.value, 'reason': failure.message},
                },
            )
    return project, rev


def test_pb_n01_prepatch_pending_edit_script_grants_two_rounds_idempotently_and_unblocks_decision(
    tmp_path: Path,
) -> None:
    # PB-N01 2026-12-17: real rev 002 review-budget.yaml (2/2 exhausted) + needs_medical_revision + pending edit_script.
    project, rev = _seed_pb_n01_copy(
        tmp_path,
        state=WorkflowState.NEEDS_MEDICAL_REVISION,
        with_pending_request=True,
        with_exhausted_hold=True,
    )

    before = review_budget.review_budget_status(rev, 'script')
    assert before['used'] == 2
    assert before['limit'] == 2
    assert before['exhausted'] is True
    assert before['repeated_issues'] == []

    action_before = decision.next_action(tmp_path, project.name, now=_NOW)
    assert action_before.step == 'repair'
    assert action_before.incident is not None
    assert action_before.incident.code == 'review_budget.exhausted.script'

    granted = change_request.ensure_pending_script_review_credit(project)
    assert len(granted) == 2

    after = review_budget.review_budget_status(rev, 'script')
    assert after['exhausted'] is False
    assert after['used'] == 2
    assert after['limit'] == 4
    assert len(after['grants']) == 2
    assert [g['grant_id'] for g in after['grants']] == [
        f'change-request:{_PB_N01_REQUEST_NAME}:1',
        f'change-request:{_PB_N01_REQUEST_NAME}:2',
    ]
    assert {g['source'] for g in after['grants']} == {'doctor-change-request'}
    assert {g['issue_key'] for g in after['grants']} == {f'change-request:{_PB_N01_REQUEST_NAME}'}
    assert all(g['extra_rounds'] == 1 for g in after['grants'])

    # Idempotent replay does not grant any further rounds or rewrite the ledger.
    ledger_bytes = (rev / review_budget.LEDGER).read_bytes()
    change_request.ensure_pending_script_review_credit(project)
    after_repeat = review_budget.review_budget_status(rev, 'script')
    assert after_repeat['limit'] == 4
    assert len(after_repeat['grants']) == 2
    assert (rev / review_budget.LEDGER).read_bytes() == ledger_bytes

    # Without manually removing the hold, decision.next_action advances to revise_medical.
    assert holds.block(tmp_path, project.name) is not None
    action_after = decision.next_action(tmp_path, project.name, now=_NOW)
    assert (action_after.kind, action_after.step, action_after.role) == ('run', 'revise_medical', 'fixer')
    assert 'review_budget.exhausted.script' not in action_after.reason


@pytest.mark.parametrize(
    'state',
    [
        WorkflowState.AWAITING_MEDICAL_REVIEW,
        WorkflowState.MEDICALLY_APPROVED,
        WorkflowState.PRODUCTION_IN_PROGRESS,
        WorkflowState.NEEDS_PRODUCTION_REVISION,
        WorkflowState.NEEDS_MEDICAL_REVISION,
    ],
)
def test_pb_n01_request_change_non_early_edit_script_grants_two_rounds(
    tmp_path: Path,
    state: WorkflowState,
) -> None:
    # PB-N01 2026-12-17: non-early edit_script grants 2 script review rounds immediately.
    project, rev = _seed_pb_n01_copy(tmp_path, state=state, with_pending_request=False)
    assert review_budget.review_budget_status(rev, 'script')['exhausted'] is True

    change_request.request_change(
        project,
        'edit_script',
        'Thêm 1 dòng myth_quote đầu bản dài theo FX.22.',
        {'revision': '002', 'source': 'doctor-chat'},
        now=_NOW,
    )

    req_files = list((rev / 'reviews/changes').glob('*-requested.yaml'))
    assert len(req_files) == 1
    req_name = req_files[0].name

    status = review_budget.review_budget_status(rev, 'script')
    assert status['exhausted'] is False
    assert status['used'] == 2
    assert status['limit'] == 4
    assert len(status['grants']) == 2
    assert [g['grant_id'] for g in status['grants']] == [
        f'change-request:{req_name}:1',
        f'change-request:{req_name}:2',
    ]
    assert {g['source'] for g in status['grants']} == {'doctor-change-request'}
    assert {g['issue_key'] for g in status['grants']} == {f'change-request:{req_name}'}

    # Re-running the pending credit check is idempotent.
    change_request.ensure_pending_script_review_credit(project)
    assert review_budget.review_budget_status(rev, 'script')['limit'] == 4
    assert len(review_budget.review_budget_status(rev, 'script')['grants']) == 2


@pytest.mark.parametrize(
    ('state', 'expected_step', 'expected_role'),
    [
        (WorkflowState.NEEDS_MEDICAL_REVISION, 'revise_medical', 'fixer'),
        (WorkflowState.DRAFT_READY, 'script_review', 'script_critic'),
    ],
)
def test_decision_next_action_advances_after_credit_even_with_needs_attention_hold(
    tmp_path: Path,
    state: WorkflowState,
    expected_step: str,
    expected_role: str,
) -> None:
    # PB-N01 2026-12-17: no manual hold clearing; once granted, next_action leaves exhausted repair stop.
    project, rev = _seed_pb_n01_copy(
        tmp_path,
        state=state,
        with_pending_request=True,
        with_exhausted_hold=True,
        repair_phase='needs_attention',
    )
    before = decision.next_action(tmp_path, project.name, now=_NOW)
    assert before.step == 'repair'
    assert before.incident is not None and before.incident.code == 'review_budget.exhausted.script'

    change_request.grant_script_review_credit(rev, rev / 'reviews/changes' / _PB_N01_REQUEST_NAME)
    assert holds.block(tmp_path, project.name) is not None

    after = decision.next_action(tmp_path, project.name, now=_NOW)
    assert (after.kind, after.step, after.role) == ('run', expected_step, expected_role)
    assert after.incident is None


def test_prepare_action_and_repair_once_cover_prepatch_pending_edit_script(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # PB-N01 2026-12-17: runner/decision boundary and repair_service both backfill pre-patch grants.
    root_a = tmp_path / 'a'
    project_a, rev_a = _seed_pb_n01_copy(
        root_a,
        state=WorkflowState.NEEDS_MEDICAL_REVISION,
        with_pending_request=True,
        with_exhausted_hold=True,
    )
    action = decision.prepare_action(root_a, project_a.name, at_step_boundary=True, now=_NOW)
    assert (action.kind, action.step, action.role) == ('run', 'revise_medical', 'fixer')
    assert review_budget.review_budget_status(rev_a, 'script')['limit'] == 4

    root_b = tmp_path / 'b'
    project_b, rev_b = _seed_pb_n01_copy(
        root_b,
        state=WorkflowState.NEEDS_MEDICAL_REVISION,
        with_pending_request=True,
        with_exhausted_hold=True,
    )
    monkeypatch.setattr(repair_service, '_active', lambda *_: False)
    monkeypatch.setattr(factory, 'wake_background', lambda *_: None)
    outcome = repair_service.repair_once(
        root_b,
        project_b.name,
        invoke=lambda *a, **kw: pytest.fail('repair_once must not invoke an agent after backfilling credit'),
    )
    assert outcome == 'retry_requested'
    status_b = review_budget.review_budget_status(rev_b, 'script')
    assert status_b['exhausted'] is False
    assert status_b['limit'] == 4
    assert len(status_b['grants']) == 2


@pytest.mark.parametrize(
    'state',
    [
        WorkflowState.PRODUCTION_IN_PROGRESS,
        WorkflowState.NEEDS_PRODUCTION_REVISION,
        WorkflowState.AWAITING_VIDEO_REVIEW,
    ],
)
def test_edit_production_never_grants_script_review_rounds(tmp_path: Path, state: WorkflowState) -> None:
    # PB-N01 2026-12-17: edit_production must not grant script review budget.
    project, rev = _seed_pb_n01_copy(tmp_path, state=state, with_pending_request=False)
    change_request.request_change(
        project,
        'edit_production',
        'Chỉnh nhịp cảnh S02.',
        {'revision': '002', 'scene': 'S02'},
        now=_NOW,
    )
    change_request.ensure_pending_script_review_credit(project)

    status = review_budget.review_budget_status(rev, 'script')
    assert status['used'] == 2
    assert status['limit'] == 2
    assert status['grants'] == []
    assert status['exhausted'] is True


@pytest.mark.parametrize('state', sorted(change_request.EARLY, key=lambda item: item.value))
def test_early_edit_script_never_grants_script_review_rounds(tmp_path: Path, state: WorkflowState) -> None:
    # PB-N01 2026-12-17: early edit_script (before medical gate) must not grant extra rounds.
    project, rev = _seed_pb_n01_copy(tmp_path, state=state, with_pending_request=False)
    change_request.request_change(
        project,
        'edit_script',
        'Chỉnh câu N01 trước khi nộp cổng.',
        {'revision': '002'},
        now=_NOW,
    )
    change_request.ensure_pending_script_review_credit(project)

    status = review_budget.review_budget_status(rev, 'script')
    assert status['used'] == 2
    assert status['limit'] == 2
    assert status['grants'] == []
    assert status['exhausted'] is True


def test_medical_gate_rejection_behavior_unchanged(tmp_path: Path) -> None:
    # PB-N01 2026-12-17: shared helper keeps doctor-medical-reject grant fields identical.
    project = create_v2_project_fixture(tmp_path / 'projects', state=WorkflowState.AWAITING_MEDICAL_REVIEW)
    rev = project / 'revisions/001'
    write_yaml_atomic(rev / review_budget.LEDGER, _load_pb_n01_exhausted_budget())
    assert review_budget.review_budget_status(rev, 'script')['exhausted'] is True

    gate_review.reject_gate(
        project,
        GateKind.MEDICAL,
        reviewer='BS Test',
        reason='Thêm câu dẫn mở đầu.',
        resume_state=WorkflowState.DRAFT_READY,
        now=_NOW,
    )
    rejection_files = list((rev / 'reviews/medical').glob('*-rejected.yaml'))
    assert len(rejection_files) == 1
    rej_name = rejection_files[0].name

    status = review_budget.review_budget_status(rev, 'script')
    assert status['exhausted'] is False
    assert status['limit'] == 4
    assert [g['grant_id'] for g in status['grants']] == [
        f'medical-reject:{rej_name}:1',
        f'medical-reject:{rej_name}:2',
    ]
    assert {g['source'] for g in status['grants']} == {'doctor-medical-reject'}
    assert {g['issue_key'] for g in status['grants']} == {f'medical-reject:{rej_name}'}


def _fixture_in_state(root: Path, state: WorkflowState) -> Path:
    project = create_v2_project_fixture(root)
    data = read_yaml(project / 'project.yaml')
    write_yaml_atomic(project / 'project.yaml', {**data, 'state': state.value})
    return project


def test_request_change_does_not_enable_budget_on_non_r5_revision_and_documents_credit(tmp_path: Path) -> None:
    project = _fixture_in_state(tmp_path / 'projects', WorkflowState.MEDICALLY_APPROVED)
    rev = project / 'revisions/001'
    assert not review_budget.enabled(rev)

    change_request.request_change(project, 'edit_script', 'Sửa câu N01', {'revision': '001'}, now=_NOW)
    assert not (rev / review_budget.LEDGER).exists()

    doc = (change_request.request_change.__doc__ or '').casefold()
    assert 'không cấp duyệt cổng' in doc
    assert 'cấp lượt chấm kịch bản' in doc


def test_script_review_next_action_accepts_rewritten_script_after_change_request_credit(tmp_path: Path) -> None:
    # PB-N01 2026-12-17: after revise_medical updates script and marks request applied, script_review can run.
    project = _fixture_in_state(tmp_path / 'projects', WorkflowState.MEDICALLY_APPROVED)
    rev = project / 'revisions/001'
    write_yaml_atomic(rev / review_budget.LEDGER, _load_pb_n01_exhausted_budget())

    change_request.request_change(project, 'edit_script', 'Thêm dòng myth_quote đầu bài.', {'revision': '001'}, now=_NOW)
    script_file = rev / 'script/script.yaml'
    script_data = read_yaml(script_file)
    script_data['lines'][0]['text'] = 'Mẹo truyền miệng: uống than hoạt tính để giải độc.'
    write_yaml_atomic(script_file, script_data)
    change_request.mark_applied(project, outcome='submitted')
    manifest = read_yaml(project / 'project.yaml')
    write_yaml_atomic(project / 'project.yaml', {**manifest, 'state': WorkflowState.DRAFT_READY.value, 'side_state': None})

    assert script_review.next_script_action(project, create_question=False) == 'script_review'


def test_runner_revise_medical_backfills_prepatch_edit_script_credit(tmp_path: Path) -> None:
    # PB-N01 2026-12-17: runner revise_medical path grants 2 script review rounds for pre-patch pending edit_script.
    from healthvideo.agents import AgentResult
    from healthvideo.domain.queue import QueueEntry
    from healthvideo.workflows import runner

    project = _fixture_in_state(tmp_path / 'projects', WorkflowState.MEDICALLY_APPROVED)
    rev = project / 'revisions/001'
    manifest = read_yaml(project / 'project.yaml')
    write_yaml_atomic(
        project / 'project.yaml',
        {
            **manifest,
            'state': WorkflowState.NEEDS_MEDICAL_REVISION.value,
            'side_state': {
                'type': WorkflowState.NEEDS_MEDICAL_REVISION.value,
                'resume_state': WorkflowState.DRAFT_READY.value,
                'reason_code': 'chat_change',
                'entered_at': '2026-12-16T23:54:50.948312+07:00',
            },
        },
    )
    write_yaml_atomic(rev / review_budget.LEDGER, _load_pb_n01_exhausted_budget())
    req = _load_pb_n01_change_request()
    req['context'] = {'revision': '001', 'source': 'doctor-chat'}
    write_yaml_atomic(rev / 'reviews/changes' / _PB_N01_REQUEST_NAME, req)
    assert review_budget.review_budget_status(rev, 'script')['exhausted'] is True

    seen_status: dict[str, Any] = {}

    def fake_invoke(slots, prompt, **kwargs):
        seen_status.update(review_budget.review_budget_status(rev, 'script'))
        return AgentResult('fixture', True, False, kwargs['log_dir'] / 'agent.log')

    entry = QueueEntry(slug=project.name, title='Than hoạt tính', question='Uống than?', added='2026-12-17')
    deps = runner.RunDeps(
        create_project=lambda *a: project,
        read_state=lambda _: WorkflowState.NEEDS_MEDICAL_REVISION,
        reject_note=lambda _: req['brief'],
        python_steps={},
        invoke=fake_invoke,
        changed_code_paths=lambda _: [],
    )
    runner._run_agent_invocation(
        tmp_path,
        deps,
        entry,
        project,
        runner.RunReport(),
        step='revise_medical',
        brief_context='test',
        log_dir=tmp_path / 'logs',
        defer_validation_record=True,
    )

    assert seen_status['exhausted'] is False
    assert seen_status['limit'] == 4
    assert len(seen_status['grants']) == 2
    assert {g['source'] for g in seen_status['grants']} == {'doctor-change-request'}
    assert [g['grant_id'] for g in seen_status['grants']] == [
        f'change-request:{_PB_N01_REQUEST_NAME}:1',
        f'change-request:{_PB_N01_REQUEST_NAME}:2',
    ]


@pytest.mark.parametrize(
    ('source', 'grant_id', 'granted_at'),
    [
        # PB-N01 2026-12-17: real manual doctor grant after 2026-12-16T23:54:50.948312+07:00 (16:54:50.948312Z).
        ('doctor', 'doctor:bd68f75e610042d0a4f3da9839a1d6e5', '2026-12-17T06:37:18.742999+00:00'),
        # Boundary: exact same instant in UTC ("không sớm hơn") also skips backfill.
        ('doctor', 'doctor:same-instant', '2026-12-16T16:54:50.948312+00:00'),
        # Any source starting with "doctor" (other than this request's own doctor-change-request) skips backfill.
        ('doctor-medical-reject', 'medical-reject:20261217T063700000000-rejected.yaml:1', '2026-12-17T06:37:00+00:00'),
    ],
)
def test_pb_n01_backfill_skips_when_doctor_grant_at_or_after_request(
    tmp_path: Path,
    source: str,
    grant_id: str,
    granted_at: str,
) -> None:
    # FX.31 r2 (PB-N01 2026-12-17): manual doctor grant at/after request time prevents duplicate +2 backfill.
    project, rev = _seed_pb_n01_copy(
        tmp_path,
        state=WorkflowState.NEEDS_MEDICAL_REVISION,
        with_pending_request=True,
    )
    ledger_path = rev / review_budget.LEDGER
    ledger = read_yaml(ledger_path)
    ledger['grants'] = {
        'script': [
            {
                'grant_id': grant_id,
                'extra_rounds': 1,
                'source': source,
                'issue_key': 'doctor:script',
                'at_used': 2,
                'granted_at': granted_at,
            },
        ],
    }
    write_yaml_atomic(ledger_path, ledger)
    before_bytes = ledger_path.read_bytes()

    assert change_request.ensure_pending_script_review_credit(project) == []
    assert ledger_path.read_bytes() == before_bytes
    status = review_budget.review_budget_status(rev, 'script')
    assert status['limit'] == 3
    assert [g['grant_id'] for g in status['grants']] == [grant_id]

    # Repeated backfill remains idempotent and leaves the ledger untouched.
    assert change_request.ensure_pending_script_review_credit(project) == []
    assert ledger_path.read_bytes() == before_bytes


def test_pb_n01_backfill_grants_when_doctor_grant_predates_request_and_is_idempotent(tmp_path: Path) -> None:
    # FX.31 r2 (PB-N01 2026-12-17): an earlier doctor grant (< record['at']) must NOT suppress backfill.
    project, rev = _seed_pb_n01_copy(
        tmp_path,
        state=WorkflowState.NEEDS_MEDICAL_REVISION,
        with_pending_request=True,
    )
    ledger_path = rev / review_budget.LEDGER
    ledger = read_yaml(ledger_path)
    prior_grant = {
        'grant_id': 'doctor:prior-before-request',
        'extra_rounds': 1,
        'source': 'doctor',
        'issue_key': 'doctor:script',
        'at_used': 2,
        # Strictly earlier than 2026-12-16T23:54:50.948312+07:00 (= 2026-12-16T16:54:50.948312+00:00).
        'granted_at': '2026-12-16T16:54:50.000000+00:00',
    }
    ledger['grants'] = {'script': [prior_grant]}
    write_yaml_atomic(ledger_path, ledger)

    granted = change_request.ensure_pending_script_review_credit(project)
    assert len(granted) == 2
    status = review_budget.review_budget_status(rev, 'script')
    assert status['limit'] == 5
    assert [g['grant_id'] for g in status['grants']] == [
        'doctor:prior-before-request',
        f'change-request:{_PB_N01_REQUEST_NAME}:1',
        f'change-request:{_PB_N01_REQUEST_NAME}:2',
    ]

    # Running backfill again is idempotent (own doctor-change-request grants do not cause extra grants).
    after_bytes = ledger_path.read_bytes()
    change_request.ensure_pending_script_review_credit(project)
    assert ledger_path.read_bytes() == after_bytes
    assert review_budget.review_budget_status(rev, 'script')['limit'] == 5


def test_pb_n01_new_request_change_still_grants_independently_of_backfill_guard(tmp_path: Path) -> None:
    # FX.31 r2: only the backfill path checks existing doctor grants; a newly created request_change always grants 2.
    project, rev = _seed_pb_n01_copy(
        tmp_path,
        state=WorkflowState.NEEDS_MEDICAL_REVISION,
        with_pending_request=False,
    )
    ledger_path = rev / review_budget.LEDGER
    ledger = read_yaml(ledger_path)
    ledger['grants'] = {
        'script': [
            {
                'grant_id': 'doctor:bd68f75e610042d0a4f3da9839a1d6e5',
                'extra_rounds': 1,
                'source': 'doctor',
                'issue_key': 'doctor:script',
                'at_used': 2,
                'granted_at': '2026-12-17T06:37:18.742999+00:00',
            },
        ],
    }
    write_yaml_atomic(ledger_path, ledger)

    change_request.request_change(
        project,
        'edit_script',
        'Yêu cầu sửa kịch bản mới sau khi bác sĩ đã cấp 1 lượt trước đó.',
        {'revision': '002', 'source': 'doctor-chat'},
        now=_NOW,
    )
    status = review_budget.review_budget_status(rev, 'script')
    assert status['limit'] == 5
    assert len(status['grants']) == 3
    assert sum(g['source'] == 'doctor-change-request' for g in status['grants']) == 2


