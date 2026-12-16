from datetime import UTC, datetime, timedelta

import pytest

from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.storage.project_layout import resolve_project_layout
from healthvideo.workflows.change_request import (
    mark_applied,
    pending_note,
    request_change,
)
from healthvideo.workflows.factory_deps import reject_note
from healthvideo.workflows.script_review import (
    mark_submitted,
    next_script_action,
)
from tests.helpers import create_v2_project_fixture as _fixture
from tests.helpers import write_critic_review_fixture


def create_v2_project_fixture(root, *, state=WorkflowState.DRAFT_READY):
    project = _fixture(root)
    data = read_yaml(project / "project.yaml")
    write_yaml_atomic(project / "project.yaml", {**data, "state": state.value})
    return project

NOW = datetime(2026, 11, 8, 15, tzinfo=UTC)
CONTEXT = {'scene': 'S07', 'time_s': 192, 'revision': '001'}


def test_production_change_enters_needs_production_revision(tmp_path):
    project = create_v2_project_fixture(tmp_path, state=WorkflowState.PRODUCTION_IN_PROGRESS)
    record = request_change(project, 'edit_production', 'Đổi hình kim', CONTEXT, now=NOW)
    layout = resolve_project_layout(project)
    assert layout.manifest.state == WorkflowState.NEEDS_PRODUCTION_REVISION
    assert layout.manifest.side_state.resume_state == WorkflowState.PRODUCTION_IN_PROGRESS
    assert record['by'] == 'doctor-chat' and record['applied'] is False
    assert 'S07 @ 03:12' in pending_note(project)
    assert len(list((layout.artifact_root / 'reviews/changes').glob('*-requested.yaml'))) == 1
    mark_applied(project)
    assert pending_note(project) is None


def test_script_change_after_medical_approval_reopens_without_pin(tmp_path):
    project = create_v2_project_fixture(tmp_path, state=WorkflowState.MEDICALLY_APPROVED)
    rev = project / 'revisions/001'
    approval = rev / 'reviews/medical-approval.yaml'
    write_yaml_atomic(approval, {'history': 'unchanged'})
    request_change(project, 'edit_script', 'Đổi câu N01', CONTEXT, now=NOW)
    manifest = resolve_project_layout(project).manifest
    assert manifest.state == WorkflowState.NEEDS_MEDICAL_REVISION
    assert manifest.side_state.reason_code == 'chat_change'
    assert manifest.side_state.resume_state == WorkflowState.DRAFT_READY
    assert not approval.exists()
    assert read_yaml(next((rev / 'reviews/medical').glob('*-superseded-approval*.yaml'))) == {'history': 'unchanged'}


def test_doctor_can_clarify_scope_while_medical_repair_is_waiting(tmp_path):
    project = create_v2_project_fixture(tmp_path, state=WorkflowState.MEDICALLY_APPROVED)
    request_change(project, 'edit_script', 'Sửa câu cần làm rõ', CONTEXT, now=NOW)
    before = (project / 'project.yaml').read_bytes()
    request_change(project, 'edit_script', 'Chỉ sửa L01', CONTEXT, now=NOW + timedelta(seconds=1))
    assert (project / 'project.yaml').read_bytes() == before
    assert 'L01' in pending_note(project)
    assert not (project / 'revisions/001/reviews/medical-approval.yaml').exists()


def test_script_change_at_draft_ready_restarts_review(tmp_path):
    project = create_v2_project_fixture(tmp_path)
    rev = project / 'revisions/001'
    write_critic_review_fixture(project)
    assert next_script_action(project) == 'submit_medical'
    request_change(project, 'edit_script', 'Viết lại N01', CONTEXT, now=NOW)
    assert resolve_project_layout(project).manifest.state == WorkflowState.DRAFT_READY
    assert next_script_action(project) == 'script_review'
    mark_submitted(rev)


def test_dispatch_cleanup_preserves_confirmed_doctor_request(tmp_path):
    from healthvideo.workflows import decision

    project = create_v2_project_fixture(tmp_path / 'projects')
    request_change(project, 'edit_script', 'Giải thích rõ câu N01.', {'cause': 'dispatch'}, now=NOW)
    request_change(
        project, 'edit_script', 'Sửa đích script/script.yaml. dispatch',
        {'source': 'leader-repair', 'cause': 'Sửa đích script/script.yaml. dispatch'},
        now=NOW + timedelta(seconds=1),
    )
    directory = resolve_project_layout(project).artifact_root / 'reviews/changes'
    doctor, placeholder = sorted(directory.glob('*-requested.yaml'))
    before = doctor.read_bytes()

    decision.prepare_action(tmp_path, project.name)

    assert doctor.read_bytes() == before
    assert pending_note(project) == 'Giải thích rõ câu N01.'
    assert read_yaml(placeholder)['outcome'] == 'superseded_dispatch'


def test_invalid_state_raises(tmp_path):
    project = create_v2_project_fixture(tmp_path, state=WorkflowState.IDEA)
    before = (project / 'project.yaml').read_bytes()
    with pytest.raises(ValueError, match='trạng thái'):
        request_change(project, 'edit_script', 'Sửa câu', {}, now=NOW)
    assert (project / 'project.yaml').read_bytes() == before
    assert not list(project.rglob('*-requested.yaml'))


def test_reject_note_includes_pending_brief(tmp_path):
    project = create_v2_project_fixture(tmp_path, state=WorkflowState.EVIDENCE_READY)
    request_change(project, 'edit_script', 'Giải thích rõ hơn', CONTEXT, now=NOW)
    assert 'Giải thích rõ hơn' in reject_note(project)
    assert 'S07 @ 03:12' in reject_note(project)


def test_production_request_restarts_critic_cycle(tmp_path):
    from healthvideo.workflows import product_review

    project = create_v2_project_fixture(tmp_path, state=WorkflowState.PRODUCTION_IN_PROGRESS)
    rev = project / 'revisions/001'
    (rev / 'renders').mkdir(parents=True, exist_ok=True)
    (rev / product_review.RENDER_MANIFEST).write_text('{"render": 1}', encoding='utf-8')
    for _ in range(product_review.MAX_REVIEWS):
        write_critic_review_fixture(project, product=True)
    assert product_review.next_product_action(project) == 'submit_video'
    request_change(project, 'edit_production', 'Đổi hình S07', CONTEXT, now=NOW)
    assert read_yaml(rev / product_review.LOG)['submitted'] == product_review.MAX_REVIEWS


def _create_pb_n01_needs_production_revision_fixture(root):
    from healthvideo.workflows import product_review

    # Mirrors real PB-N01 project.yaml (rev 002, distribution_changed); shortened slug stays under Windows MAX_PATH in tmp_path.
    slug = 'pb-n01-than-hoat-tinh'
    project = root / 'projects' / slug
    rev = project / 'revisions/002'
    (rev / 'reviews/video').mkdir(parents=True, exist_ok=True)
    write_yaml_atomic(
        project / 'project.yaml',
        {
            'schema_version': '2.0',
            'slug': slug,
            'language': 'vi',
            'content_profile': 'explain_first_v1',
            'state': 'needs_production_revision',
            'active_revision': '002',
            'side_state': {
                'type': 'needs_production_revision',
                'resume_state': 'production_in_progress',
                'reason_code': 'distribution_changed',
                'entered_at': '2026-12-16T21:43:18.600271+07:00',
            },
            'artifact_hashes': {
                'production': '34453968b58b7a11c3bd534041cea94608adb88ce2efca8889ec129c392a4df3',
            },
        },
    )
    medical_approval = {
        'schema_version': '2.0',
        'kind': 'medical',
        'reviewer': 'BS Test',
        'reviewed_at': '2026-12-15T15:23:28.316848+07:00',
        'artifact_hashes': {'script/script.yaml': 'a' * 64},
    }
    write_yaml_atomic(rev / 'reviews/medical-approval.yaml', medical_approval)
    write_yaml_atomic(
        rev / 'reviews/video/20261216T214318600271-rejected.yaml',
        {'reason': 'distribution_changed'},
    )
    write_yaml_atomic(
        rev / product_review.LOG,
        {'version': 1, 'rounds': [{'round': 1, 'passed': False}], 'submitted': 0},
    )
    return project, rev, medical_approval


def test_edit_script_from_needs_production_revision_supersedes_approvals(tmp_path):
    from healthvideo.domain.gate_review import GateKind
    from healthvideo.workflows import decision, product_review
    from healthvideo.workflows.review import latest_approval

    project, rev, medical_approval = _create_pb_n01_needs_production_revision_fixture(tmp_path)
    video_approval = {
        'schema_version': '2.0',
        'kind': 'video',
        'reviewer': 'BS Test',
        'reviewed_at': '2026-12-16T10:00:00+07:00',
        'artifact_hashes': {'renders/video.mp4': 'b' * 64},
    }
    write_yaml_atomic(rev / 'reviews/video-approval.yaml', video_approval)

    record = request_change(
        project,
        'edit_script',
        'Thêm cảnh mở đầu FX.22',
        {'revision': '002', 'view': 'script'},
        now=NOW,
    )

    manifest = resolve_project_layout(project).manifest
    assert manifest.state == WorkflowState.NEEDS_MEDICAL_REVISION
    assert manifest.side_state is not None
    assert manifest.side_state.type == WorkflowState.NEEDS_MEDICAL_REVISION
    assert manifest.side_state.reason_code == 'chat_change'
    assert manifest.side_state.resume_state == WorkflowState.DRAFT_READY
    assert manifest.side_state.entered_at == NOW
    assert record['kind'] == 'edit_script' and record['applied'] is False

    assert not (rev / 'reviews/medical-approval.yaml').exists()
    assert not (rev / 'reviews/video-approval.yaml').exists()
    superseded_med = list((rev / 'reviews/medical').glob('*-superseded-approval*.yaml'))
    superseded_vid = list((rev / 'reviews/video').glob('*-superseded-approval*.yaml'))
    assert len(superseded_med) == 1
    assert read_yaml(superseded_med[0]) == medical_approval
    assert len(superseded_vid) == 1
    assert read_yaml(superseded_vid[0]) == video_approval
    assert latest_approval(project, GateKind.MEDICAL) is None
    assert latest_approval(project, GateKind.VIDEO) is None
    assert read_yaml(rev / product_review.LOG)['submitted'] == 1
    assert 'Thêm cảnh mở đầu FX.22' in (pending_note(project) or '')
    assert 'distribution_changed' not in (reject_note(project) or '')
    assert decision.next_action(tmp_path, project.name).step == 'revise_medical'


def test_edit_production_in_needs_production_revision_keeps_state_and_medical_approval(tmp_path):
    from healthvideo.domain.gate_review import GateKind
    from healthvideo.workflows import product_review
    from healthvideo.workflows.review import latest_approval

    project, rev, _ = _create_pb_n01_needs_production_revision_fixture(tmp_path)
    before_manifest = (project / 'project.yaml').read_bytes()
    before_approval = (rev / 'reviews/medical-approval.yaml').read_bytes()

    request_change(
        project,
        'edit_production',
        'Chỉnh nhịp cảnh S02',
        {'revision': '002', 'scene': 'S02'},
        now=NOW,
    )

    assert (project / 'project.yaml').read_bytes() == before_manifest
    assert (rev / 'reviews/medical-approval.yaml').read_bytes() == before_approval
    assert latest_approval(project, GateKind.MEDICAL) is not None
    assert not (rev / 'reviews/medical').exists()
    assert read_yaml(rev / product_review.LOG)['submitted'] == 1
    assert 'Chỉnh nhịp cảnh S02' in (pending_note(project) or '')


def test_edit_script_from_needs_production_revision_cannot_grant_approval(tmp_path):
    from healthvideo.domain.gate_review import GateKind
    from healthvideo.domain.state_graph import (
        TransitionContext,
        TransitionError,
        transition_v2,
    )
    from healthvideo.workflows.review import latest_approval

    project, rev, _ = _create_pb_n01_needs_production_revision_fixture(tmp_path)
    request_change(
        project,
        'edit_script',
        'Thêm cảnh mở đầu FX.22',
        {'revision': '002'},
        now=NOW,
    )

    manifest = resolve_project_layout(project).manifest
    assert latest_approval(project, GateKind.MEDICAL) is None
    assert latest_approval(project, GateKind.VIDEO) is None
    assert not (rev / 'reviews/medical-approval.yaml').exists()
    assert not (rev / 'reviews/video-approval.yaml').exists()
    ctx = TransitionContext(
        active_revision='002',
        current_input_hash='0' * 64,
        validated_artifacts=frozenset({'reviews/medical-approval.yaml', 'reviews/video-approval.yaml'}),
    )
    for forbidden in (
        WorkflowState.MEDICALLY_APPROVED,
        WorkflowState.VIDEO_APPROVED,
        WorkflowState.PRODUCTION_IN_PROGRESS,
    ):
        with pytest.raises(TransitionError):
            transition_v2(manifest, forbidden, ctx)


def test_chat_dispatch_in_needs_production_revision_requires_confirmation(tmp_path):
    from healthvideo.workflows import chat

    project, _, _ = _create_pb_n01_needs_production_revision_fixture(tmp_path)
    reply = chat.CoordinatorReply(
        reply='Sẽ mở lại để biên kịch thêm cảnh mở đầu.',
        action='dispatch',
        assignments=[
            chat.TaskAssignment(
                role='writer',
                step='edit_script',
                action='edit_script',
                slug=project.name,
                task='Thêm cảnh mở đầu FX.22',
                brief='Thêm cảnh mở đầu FX.22',
            )
        ],
    )
    assert chat._needs_doctor_confirmation(tmp_path, project.name, reply) is True


def _set_project_state(project, state: WorkflowState) -> None:
    data = read_yaml(project / 'project.yaml')
    if state is WorkflowState.PRODUCTION_IN_PROGRESS:
        data = {**data, 'state': state.value, 'side_state': None}
    write_yaml_atomic(project / 'project.yaml', data)


@pytest.mark.parametrize('state', [WorkflowState.PRODUCTION_IN_PROGRESS, WorkflowState.NEEDS_PRODUCTION_REVISION])
@pytest.mark.parametrize('source', ['leader-repair', 'auto-resolution', 'playbook:PB-099'])
def test_automated_repair_sources_never_reopen_medical_gate_from_production_states(
    tmp_path, monkeypatch, state, source,
):
    from healthvideo.domain.gate_review import GateKind
    from healthvideo.workflows import repair_service
    from healthvideo.workflows.review import latest_approval

    project, rev, _ = _create_pb_n01_needs_production_revision_fixture(tmp_path)
    _set_project_state(project, state)
    before_approval = (rev / 'reviews/medical-approval.yaml').read_bytes()
    (tmp_path / 'topics/logs' / project.name).mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(repair_service, '_release', lambda root, slug: None)

    note = repair_service.apply_reopen_or_delegate(
        tmp_path,
        project.name,
        resolve_project_layout(project),
        direction='Tự sửa kịch bản',
        source=source,
        delegate_role='writer',
        wake=False,
    )

    assert note == ''
    assert resolve_project_layout(project).manifest.state == WorkflowState.NEEDS_PRODUCTION_REVISION
    assert (rev / 'reviews/medical-approval.yaml').read_bytes() == before_approval
    assert latest_approval(project, GateKind.MEDICAL) is not None
    assert not (rev / 'reviews/medical').exists()


@pytest.mark.parametrize('state', [WorkflowState.PRODUCTION_IN_PROGRESS, WorkflowState.NEEDS_PRODUCTION_REVISION])
def test_doctor_escalation_writer_delegate_reopens_medical_gate_from_production_states(
    tmp_path, monkeypatch, state,
):
    from healthvideo.domain.gate_review import GateKind
    from healthvideo.workflows import repair_service
    from healthvideo.workflows.review import latest_approval

    project, rev, medical_approval = _create_pb_n01_needs_production_revision_fixture(tmp_path)
    _set_project_state(project, state)
    (tmp_path / 'topics/logs' / project.name).mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(repair_service, '_release', lambda root, slug: None)

    note = repair_service.apply_reopen_or_delegate(
        tmp_path,
        project.name,
        resolve_project_layout(project),
        direction='Thêm cảnh mở đầu FX.22',
        source='doctor-escalation',
        delegate_role='writer',
        wake=False,
    )

    assert note == ''
    manifest = resolve_project_layout(project).manifest
    assert manifest.state == WorkflowState.NEEDS_MEDICAL_REVISION
    assert manifest.side_state is not None
    assert manifest.side_state.resume_state == WorkflowState.DRAFT_READY
    assert not (rev / 'reviews/medical-approval.yaml').exists()
    assert latest_approval(project, GateKind.MEDICAL) is None
    superseded = list((rev / 'reviews/medical').glob('*-superseded-approval*.yaml'))
    assert len(superseded) == 1 and read_yaml(superseded[0]) == medical_approval
    guidance = read_yaml(tmp_path / 'topics/logs' / project.name / 'leader-guidance.yaml')
    assert (guidance['role'], guidance['step']) == ('writer', 'revise_medical')
