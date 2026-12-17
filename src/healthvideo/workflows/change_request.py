"""Confirmed doctor chat requests, applied only between factory steps."""

import os
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from uuid import uuid4

from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.domain.state_graph import TransitionContext, transition_v2
from healthvideo.storage.files import canonical_json_hash, read_yaml, write_yaml_atomic
from healthvideo.storage.project_layout import resolve_project_layout
from healthvideo.workflows import product_review
from healthvideo.workflows.script_review import mark_submitted

EARLY = frozenset({WorkflowState.TOPIC_SELECTED, WorkflowState.RESEARCH_IN_PROGRESS,
                   WorkflowState.EVIDENCE_READY, WorkflowState.DRAFT_READY})
PRODUCTION = frozenset({WorkflowState.PRODUCTION_IN_PROGRESS, WorkflowState.AWAITING_VIDEO_REVIEW,
                        WorkflowState.VIDEO_APPROVED, WorkflowState.PACKAGED})
MEDICAL = PRODUCTION | {
    WorkflowState.MEDICALLY_APPROVED,
    WorkflowState.AWAITING_MEDICAL_REVIEW,
    WorkflowState.NEEDS_PRODUCTION_REVISION,
}
MAX_EDIT_SCRIPT_ATTEMPTS = 2
_FULL_SCRIPT_RESTRUCTURE = re.compile(
    r'^[ \t]*(?:[-*]|\d+[.)])?[ \t]*'
    r'(?:sửa cả trình tự kịch bản|sắp lại toàn bài|'
    r'sắp xếp lại mạch nội dung và trình tự giải thích từ đầu đến cuối)\b',
    re.IGNORECASE | re.MULTILINE,
)


def whole_script_requested(project_dir: Path, note: str) -> bool:
    requests = pending(project_dir)
    if not requests:
        return False
    record = requests[-1][1]
    return (
        record['kind'] == 'edit_script'
        and record.get('by') == 'doctor-chat'
        and (record.get('context') or {}).get('source') in {None, 'doctor-chat'}
        and record['brief'] in note
        and bool(_FULL_SCRIPT_RESTRUCTURE.search(record['brief']))
    )


def grant_script_review_credit(revision: Path, request_path: Path) -> list[dict]:
    """Grant 2 script critic rounds for a post-gate/revising edit_script request (idempotent)."""
    from healthvideo.workflows import review_budget

    return review_budget.grant_script_rewrite_rounds(
        revision,
        source='doctor-change-request',
        issue_key=f'change-request:{request_path.name}',
    )


def _parse_timestamp(raw: object) -> datetime | None:
    if isinstance(raw, datetime):
        return raw.astimezone(UTC) if raw.tzinfo is not None else raw.replace(tzinfo=UTC)
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        parsed = datetime.fromisoformat(raw.strip())
    except ValueError:
        return None
    return parsed.astimezone(UTC) if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _has_doctor_script_grant_since(grants: list[dict], request_path: Path, record: dict) -> bool:
    requested_at = _parse_timestamp(record.get('at'))
    if requested_at is None:
        return False
    own_issue_key = f'change-request:{request_path.name}'
    own_prefix = f'{own_issue_key}:'
    for grant in grants:
        if not isinstance(grant, dict):
            continue
        source = str(grant.get('source') or '').strip()
        if not (source == 'doctor' or source.startswith('doctor')):
            continue
        if source == 'doctor-change-request' and (
            grant.get('issue_key') == own_issue_key
            or str(grant.get('grant_id') or '').startswith(own_prefix)
        ):
            continue
        granted_at = _parse_timestamp(grant.get('granted_at'))
        if granted_at is not None and granted_at >= requested_at:
            return True
    return False


def ensure_pending_script_review_credit(project_dir: Path) -> list[dict]:
    """Ensure every unapplied non-early edit_script request has its script review credit."""
    from healthvideo.workflows import review_budget

    if not (project_dir / 'project.yaml').is_file():
        return []
    requests = [
        (request_path, record)
        for request_path, record in pending(project_dir)
        if isinstance(record, dict)
        and record.get('kind') == 'edit_script'
        and not is_dispatch_request(record)
    ]
    if not requests:
        return []
    layout = resolve_project_layout(project_dir)
    if layout.manifest.state in EARLY or not review_budget.enabled(layout.artifact_root):
        return []
    existing_grants = review_budget.review_budget_status(layout.artifact_root, 'script')['grants']
    granted: list[dict] = []
    for request_path, record in requests:
        if _has_doctor_script_grant_since(existing_grants, request_path, record):
            continue
        granted.extend(grant_script_review_credit(layout.artifact_root, request_path))
    return granted


def request_change(project_dir: Path, kind: Literal['edit_production', 'edit_script'],
                   brief: str, context: dict, *, now: datetime) -> dict:
    """Record a confirmed request and invalidate approvals.

    Không cấp duyệt cổng; cấp lượt chấm kịch bản như từ chối y khoa
    khi yêu cầu ``edit_script`` không phải ``early``.
    """
    layout = resolve_project_layout(project_dir)
    project, revision = layout.manifest, layout.artifact_root
    if not brief.strip():
        raise ValueError('Yêu cầu sửa cần mô tả công việc.')
    if context.get('revision') not in (None, project.active_revision):
        raise ValueError('Revision đã thay đổi; gửi lại yêu cầu sửa.')
    if now.tzinfo is None:
        raise ValueError('Thời điểm yêu cầu phải có múi giờ.')
    early = kind == 'edit_script' and project.state in EARLY
    already_revising = ((kind == 'edit_script' and project.state == WorkflowState.NEEDS_MEDICAL_REVISION)
                        or (kind == 'edit_production'
                            and project.state == WorkflowState.NEEDS_PRODUCTION_REVISION))
    if not early and not already_revising and not ((kind == 'edit_production' and project.state in PRODUCTION)
                          or (kind == 'edit_script' and project.state in MEDICAL)):
        raise ValueError(f'Không thể yêu cầu sửa ở trạng thái {project.state.value}.')
    record = {'at': now.isoformat(), 'by': 'doctor-chat', 'kind': kind,
              'brief': brief.strip(), 'context': context, 'applied': False}
    updated = project
    if not early and not already_revising:
        target, resume = (
            (WorkflowState.NEEDS_MEDICAL_REVISION, WorkflowState.DRAFT_READY)
            if kind == 'edit_script' else
            (WorkflowState.NEEDS_PRODUCTION_REVISION, WorkflowState.PRODUCTION_IN_PROGRESS)
        )
        updated = transition_v2(project, target, TransitionContext(
            active_revision=project.active_revision, current_input_hash=canonical_json_hash(record),
            validated_artifacts=frozenset()), reason_code='chat_change',
            resume_state=resume, entered_at=now)
    stamp = now.strftime('%Y%m%dT%H%M%S%f') + '-' + uuid4().hex
    # Preserve approvals as audit history; active approval filenames must cease to exist.
    gates = ('medical', 'video') if kind == 'edit_script' and not early else ('video',)
    for gate in gates:
        approval = revision / 'reviews' / f'{gate}-approval.yaml'
        if approval.exists():
            destination = revision / 'reviews' / gate / f'{stamp}-superseded-approval.yaml'
            destination.parent.mkdir(parents=True, exist_ok=True)
            os.replace(approval, destination)
    if kind == 'edit_script' and project.state in {
        WorkflowState.DRAFT_READY, WorkflowState.NEEDS_MEDICAL_REVISION,
    }:
        mark_submitted(revision)
        from healthvideo.workflows.rework import STORYBOARD_PLAN

        (revision / STORYBOARD_PLAN).unlink(missing_ok=True)
    if not early:
        product_review.mark_submitted(revision)
    request_path = revision / 'reviews/changes' / f'{stamp}-requested.yaml'
    write_yaml_atomic(request_path, record)
    if updated is not project:
        write_yaml_atomic(project_dir / 'project.yaml', updated.model_dump(mode='json'))
        if project_dir.parent.name == 'projects':
            from healthvideo.workflows.decision import retire_route_tickets

            retire_route_tickets(project_dir.parent.parent, project_dir, updated, changed_at=now)
    if kind == 'edit_script' and not early:
        grant_script_review_credit(revision, request_path)
    return record


def pending(project_dir: Path) -> list[tuple[Path, dict]]:
    if not any((project_dir / 'revisions').glob('*/reviews/changes/*-requested.yaml')):
        return []
    directory = resolve_project_layout(project_dir).artifact_root / 'reviews/changes'
    return [(path, data) for path in sorted(directory.glob('*-requested.yaml'))
            if not (data := read_yaml(path)).get('applied')]


def context_label(context: dict) -> str:
    scene = str(context.get('scene') or '')
    seconds = context.get('time_s')
    if isinstance(seconds, (int, float)) and seconds >= 0:
        scene += f' @ {int(seconds) // 60:02d}:{int(seconds) % 60:02d}'
    return scene.strip()


def pending_note(project_dir: Path) -> str | None:
    requests = pending(project_dir)
    if not requests:
        return None
    record = requests[-1][1]
    return f"{record['brief']}\n{context_label(record['context'])}".strip()


def record_attempt(path: Path) -> int:
    record = read_yaml(path)
    if record.get('applied'):
        return int(record.get('attempts') or 0)
    attempts = int(record.get('attempts') or 0) + 1
    write_yaml_atomic(path, {**record, 'attempts': attempts})
    return attempts


def mark_applied(project_dir: Path, *, outcome: str | None = None,
                 kind: str | None = None, request_path: Path | None = None) -> None:
    extra = {'outcome': outcome} if outcome else {}
    requests = pending(project_dir)
    if request_path is not None:
        selected = next((record for path, record in requests if path == request_path), None)
        if selected is None:
            return
        kind = selected['kind']
    for path, record in requests:
        if kind is not None and record['kind'] != kind:
            continue
        if request_path is not None and path > request_path:
            continue
        result = {'outcome': 'superseded'} if request_path is not None and path < request_path else extra
        write_yaml_atomic(path, {**record, 'applied': True, **result})


def is_dispatch_placeholder(text: str | None) -> bool:
    cause = (text or '').strip().casefold()
    return cause == 'dispatch' or bool(re.fullmatch(r'sửa đích .+\.\s*dispatch', cause))


def is_dispatch_request(record: dict) -> bool:
    context = record.get('context') or {}
    return context.get('source') == 'leader-repair' and is_dispatch_placeholder(context.get('cause'))


def supersede_station07_writer(project_dir: Path, question_id: str, *, obsolete_ticket_at: str | None) -> None:
    """Retire requests generated by the old writer route for this answer."""
    for path, record in pending(project_dir):
        context = record['context']
        if record['kind'] == 'edit_script' and (
            context.get('station07_question') == question_id
            or (obsolete_ticket_at and record['at'] >= obsolete_ticket_at
                and is_dispatch_request(record))
        ):
            write_yaml_atomic(path, {**record, 'applied': True, 'outcome': 'routed_to_storyboard'})
