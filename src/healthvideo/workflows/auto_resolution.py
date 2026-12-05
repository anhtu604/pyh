"""Route workflow stops to a permitted owner, bounded critic credit, or dev."""

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.storage.files import canonical_json_hash, read_yaml
from healthvideo.storage.project_layout import resolve_project_layout
from healthvideo.workflows import (
    chat,
    doctor_questions,
    holds,
    incidents,
    review_budget,
)

BOARD = 'storyboard/storyboard.yaml'
MEDICAL_APPROVAL = 'reviews/medical-approval.yaml'


@dataclass(frozen=True)
class Resolution:
    role: str | None = None
    ticket_id: str | None = None
    question_id: str | None = None


def _notice(root: Path, slug: str, revision: str, text: str) -> None:
    project = root / 'projects' / slug
    context = {'slug': slug, 'revision': revision}
    try:
        chat.post_coordinator_notice(root, slug if (project / 'project.yaml').is_file() else None, text, context)
    except FileNotFoundError:
        chat.post_coordinator_notice(root, None, text, context)


def review_issues(revision: Path, stage: str) -> list[dict]:
    from healthvideo.workflows import conference_run

    events = review_budget.review_budget_status(revision, stage)['events']
    latest_event = next(({**row.get('evidence', {}), **row.get('recorded_result', {})}
                         for row in reversed(events)
                         if row.get('recorded_result') or 'passed' in row.get('evidence', {})), {})
    if stage == 'visual':
        if latest_event.get('passed'):
            return []
        if latest_event.get('issues'):
            return conference_run._open_issues(latest_event, 'scene')
        return [
            {'issue_id': row['scene'], 'scene': row['scene'], 'problem': row.get('reason', ''),
             'blocking_safety': bool(row.get('blocking_safety'))}
            for row in latest_event.get('scenes', [])
            if row.get('scene') and (row.get('decision') == 'reject' or row.get('blocking_safety'))
        ]
    path = revision / f'reviews/{stage}-review-log.yaml'
    rows = read_yaml(path).get('rounds', []) if path.is_file() else []
    latest = rows[-1] if rows else latest_event
    return (conference_run._open_issues(latest, 'line' if stage == 'script' else 'at')
            if not latest.get('passed') else [])


def review_failure(project: Path, stage: str, issues: Sequence[dict]) -> incidents.Incident:
    layout = resolve_project_layout(project)
    return incidents.Incident(
        layout.manifest.active_revision, f'{stage}_review', f'{stage}_review.stuck_issue',
        incidents.Target(file=f'reviews/{stage}-review-log.yaml'),
        canonical_json_hash([review_budget.review_budget_status(layout.artifact_root, stage)['used'], issues]),
        'content_quality', 'Critic vẫn ghi nhận issue sau các lượt sửa.',
        (f'reviews/{stage}-review-log.yaml',),
    )


def _locked_content(approval: bool, failure: incidents.Incident, issues: Sequence[dict]) -> bool:
    if not approval:
        return False
    if (failure.details or {}).get('requires_medical_change') is True:
        return True
    if failure.station == 'storyboard_design' and failure.target.file in {
        'script/script.yaml', 'evidence/claims.yaml', 'evidence/ledger.yaml', 'evidence/records.yaml',
    } and failure.code != 'missing_inputs':
        return True
    # A bad value in the board can generally be restored from the approved script.
    # A scoped fix targeting the approved source itself is a different operation.
    for issue in issues:
        if issue.get('fixable') is True:
            continue
        if issue.get('requires_medical_change') is True:
            return True
        paths = [str(issue.get('file') or ''), *(str(edit.get('path') or '') for edit in issue.get('edits', []))]
        if any(re.search(r'(?:^|/)(?:script/script\.yaml|evidence/(?:claims|ledger|records)\.yaml)(?::|$)',
                         path.replace('\\', '/')) for path in paths):
            return True
    return False


def _ask_medical(root: Path, slug: str, failure: incidents.Incident, issues: Sequence[dict]) -> Resolution:
    question = doctor_questions.ask(
        root, slug, station=failure.station, kind='medical_content',
        question=f'Cần đổi nội dung đã duyệt y khoa. {failure.message}',
        context=[{'code': row.get('issue_id'), 'location': row.get('line') or row.get('at'),
                  'summary': row.get('problem')} for row in issues],
        options=[
            {'id': 'reopen_for_writer', 'action': 'revise_script', 'label': 'Mở lại để sửa kịch bản',
             'detail': 'Mở lại cổng y khoa về bước Biên kịch. Sửa lời dựa trên bằng chứng hiện có và nộp lại.'},
            {'id': 'reopen_for_evidence', 'action': 'reassess_evidence', 'label': 'Mở lại để rà bằng chứng',
             'detail': 'Mở lại cổng y khoa về bước Nghiên cứu. Rà lại nguồn trước khi sửa claim và nộp lại.'},
        ],
        allow_free_text=False, incident=replace(failure, code='medical_content', klass='doctor_decision'),
    )
    return Resolution(question_id=question.get('id') if question.get('status') == 'open' else None)


def _owner_plan(layout, failure: incidents.Incident, stage: str | None, issues: Sequence[dict]):
    from healthvideo.workflows import (
        conference_run,
        external_revision,
        repair_service,
        storyboard_parts,
    )

    if external_revision.is_external(layout.artifact_root) or layout.manifest.state in {
        WorkflowState.AWAITING_MEDICAL_REVIEW, WorkflowState.AWAITING_VIDEO_REVIEW,
        WorkflowState.VIDEO_APPROVED, WorkflowState.PACKAGED, WorkflowState.PUBLISHED_MANUAL,
    }:
        return None
    evidence = list(failure.evidence) or [review_budget.LEDGER if stage else holds.FILE]
    approval = (layout.artifact_root / MEDICAL_APPROVAL).is_file()
    if stage == 'script' and not approval and issues and all(item.get('line') for item in issues):
        # Route one issue at a time so a visual issue cannot expand a writer's edit scope.
        script = layout.artifact_root / 'script/script.yaml'
        known = {row['id'] for row in read_yaml(script).get('lines', [])} if script.is_file() else set()
        if issues[0]['line'] in known:
            return repair_service._station07_issue_plan(layout, [issues[0]])

    scenes = list(storyboard_parts.incident_scenes(failure))
    if not scenes and stage == 'visual':
        scenes = sorted({scene for row in issues
                         for scene in ([row['scene']] if row.get('scene') else conference_run._scenes(row.get('at', '')))})
    if stage == 'product' and issues and all(conference_run._scenes(row.get('at', '')) for row in issues):
        from healthvideo.workflows import product_review

        if all(row.get('criterion') in product_review._VIDEO_VISUAL_CRITERIA
               and (not row.get('edits') or conference_run._product_edits(layout, row).keys()
                    == {conference_run._revision_prefix(layout) + '/' + BOARD}) for row in issues):
            scenes = sorted({scene for row in issues for scene in conference_run._scenes(row['at'])})
        elif all(row.get('fixable') and (not row.get('edits') or conference_run._product_edits(layout, row))
                 for row in issues):
            return repair_service.Diagnosis(
                action='delegate', delegate_role='editor', cause=failure.message,
                brief=_brief(failure, issues), evidence=evidence,
            )
    if stage == 'product' and not scenes and issues and all(
        row.get('fixable') and (not row.get('edits') or conference_run._product_edits(layout, row))
        for row in issues
    ):
        return repair_service.Diagnosis(
            action='delegate', delegate_role='editor', cause=failure.message,
            brief=_brief(failure, issues), evidence=evidence,
        )
    if scenes and (stage in {'product', 'visual'} or failure.station == 'storyboard_design'):
        board = layout.artifact_root / BOARD
        known = {row['id'] for row in read_yaml(board).get('scenes', [])} if board.is_file() else set()
        if set(scenes) <= known:
            return repair_service.Diagnosis(
                action='delegate', delegate_role='storyboard_director', cause=failure.message,
                brief=_brief(failure, issues), evidence=evidence,
                target=incidents.Target(file=BOARD, scene=scenes[0]), scenes=scenes,
            )
    if failure.klass in {'deterministic_data', 'content_quality'} and failure.target.file:
        dispatch = incidents.preview_decision(
            layout.project_dir.parent.parent, layout.project_dir.name, failure, writable=lambda _: False,
        )
        if dispatch.action == 'route_to_owner' and not (
            approval and dispatch.owner_role == 'writer'
        ) and layout.manifest.state != WorkflowState.AWAITING_MEDICAL_REVIEW:
            return repair_service.Diagnosis(
                action='delegate', delegate_role=dispatch.owner_role, cause=failure.message or failure.code,
                brief=_brief(failure, issues), evidence=evidence, target=failure.target,
            )
    return None


def _brief(failure: incidents.Incident, issues: Sequence[dict]) -> str:
    return '\n'.join([failure.message or failure.code, *(
        f"{row.get('issue_id', '')} ({row.get('line') or row.get('at') or ''}): "
        f"{row.get('problem', '')}\nYêu cầu sửa: {row.get('fix', '')}" for row in issues
    )])


def _delegate(root: Path, slug: str, layout, plan, failure: incidents.Incident) -> str | None:
    from healthvideo.workflows import repair_service, script_review, storyboard_parts

    if (plan.scenes and plan.target and plan.target.file.startswith('storyboard/parts/')
            and not (layout.artifact_root / MEDICAL_APPROVAL).is_file()):
        storyboard_parts.enabled(layout.artifact_root)
        storyboard_parts.invalidate_scene(
            layout.artifact_root, failure, scene_errors=dict.fromkeys(plan.scenes, plan.brief),
        )
        script_review.reset_for_doctor_guidance(layout.project_dir, failure.key(), require_script_rewrite=False)
    outcome, handoff = repair_service._delegate_content_fix(
        root, slug, layout, plan, 0, source='auto-resolution', failure=failure, release_hold=False,
        owner_targets=[f'{plan.target.file}:{plan.target.field}'] if plan.delegate_role == 'writer'
        and plan.target and plan.target.field else None,
    )
    if outcome == 'retry_requested':
        return handoff['role']
    return None


def auto_resolve(
    root: Path, slug: str, failure: incidents.Incident, *,
    stage: str | None = None, issues: Sequence[dict] = (),
    route: Callable[[], str | None] | None = None, infer_owner: bool = True,
    files: tuple[str, ...] = (),
) -> Resolution:
    """Apply one transition at a worker boundary. Issue records stay with the critic."""

    project = root / 'projects' / slug
    layout = resolve_project_layout(project) if (project / 'project.yaml').is_file() else None
    if layout and failure.revision == layout.manifest.active_revision:
        stage = stage or incidents.review_stage(failure)
        issues = issues or (review_issues(layout.artifact_root, stage) if stage else ())
        if _locked_content((layout.artifact_root / MEDICAL_APPROVAL).is_file(), failure, issues):
            return _ask_medical(root, slug, failure, issues)
    else:
        layout, route = None, None

    key = canonical_json_hash(['auto-resolution', failure.revision, stage or failure.key()])
    with incidents.claim_incident(root, slug, key) as claimed:
        if not claimed:
            return Resolution()
        plan = _owner_plan(layout, failure, stage, issues) if layout and infer_owner else None
        status = review_budget.review_budget_status(layout.artifact_root, stage) if layout and stage else None
        issue_keys = tuple(sorted({f'{stage}:{row.get("issue_id") or row.get("code")}' for row in issues
                                   if row.get('issue_id') or row.get('code')}))
        issue_key = canonical_json_hash(issue_keys) if issue_keys else f'{stage}:{failure.code}'
        gid = f'auto:{stage}:{issue_key}:{status["used"]}' if status else None
        state = holds.path_for(root, slug)
        route_key = gid or failure.key()
        prior = (holds.read(state, 'auto_resolutions') or {}).get(route_key)
        if prior and prior.get('revision') == failure.revision:
            return Resolution(role=prior['role'])
        if plan or route:
            grant = None
            if status and status['exhausted']:
                grant = review_budget.grant_extra_round(
                    layout.artifact_root, stage, source='auto', issue_key=issue_key, grant_id=gid,
                    expected_used=status['used'], issue_keys=issue_keys,
                )
            if not status or not status['exhausted'] or grant:
                role = (route() if route else None) or (_delegate(root, slug, layout, plan, failure) if plan else None)
                if role:
                    with holds.edit(state) as ledger:
                        ledger.setdefault('auto_resolutions', {})[route_key] = {
                            'revision': failure.revision, 'role': role,
                        }
                    from healthvideo.workflows import production_retry

                    production_retry.clear_retry(root, slug)
                    holds.clear_retry_holds(root, slug, keep_model=True)
                    repair = holds.read_repair(state)
                    if repair:
                        holds.write_repair(state, {**repair, 'phase': 'retry_requested'})
                    _notice(root, slug, failure.revision, f'Đã giao {role} xử lý {failure.station}.')
                    if grant:
                        _notice(root, slug, failure.revision, f'Đã cấp thêm một lượt chấm {stage}.')
                    return Resolution(role=role)

        if layout and (failure.details or {}).get('needs_asset'):
            guidance = state.with_name('leader-guidance.yaml')
            stored = read_yaml(guidance) if guidance.is_file() else {}
            missing = [name for name in stored.get('missing_assets', []) if isinstance(name, str)]
            if missing:
                failure = replace(failure, message=f'{failure.message}\nThiếu: {", ".join(missing)}',
                                  evidence=(*failure.evidence, *missing))
        cause = _brief(failure, issues)
        if status:
            cause += f'\nLượt chấm {stage}: {status["used"]}/{status["limit"]}.'
        ticket_code = (failure.code if failure.code == incidents.AGENT_LOOP_CODE
                       else f'auto_resolution.{failure.code}')
        ticket = replace(failure, code=ticket_code, klass='code_defect',
                         evidence=tuple(dict.fromkeys((*failure.evidence, *(
                             f"{row.get('issue_id')}: {row.get('problem')}" for row in issues
                         ), *([review_budget.LEDGER] if status else [])))), message=cause)
        ticket_id = f'{slug}-{ticket.key()[:12]}'
        existing = incidents.read_ticket(root, ticket_id) if (
            incidents._ticket_directory(root) / f'{ticket_id}.yaml'
        ).is_file() else None
        if not existing or existing['status'] not in {'open', 'wontfix'}:
            incidents.record_evidence(root, slug, ticket)
            if files:
                from healthvideo.workflows import repair_service

                repair_service.prepare_auto_ticket_diagnosis(root, slug, ticket, files=files)
            opened = incidents.open_ticket(root, slug, ticket, cause=cause, files=files)
            _notice(root, slug, failure.revision, f'Đã mở phiếu dev {opened.stem} cho {failure.station}.')
        return Resolution(ticket_id=ticket_id)


def migrate_question(root: Path, slug: str, question: dict) -> None:
    """Convert a stored legacy question without interpreting its options as choices."""
    from healthvideo.workflows import rework

    project = root / 'projects' / slug
    layout = resolve_project_layout(project) if (project / 'project.yaml').is_file() else None
    revision = layout.manifest.active_revision if layout else ''
    qid, kind = question['id'], question.get('kind')
    if layout and question.get('revision') not in {None, '', revision}:
        reason = 'Câu hỏi cũ thuộc revision đã được thay thế.'
    elif layout and kind == 'medical_feedback_location':
        from healthvideo.workflows.factory_deps import reject_note

        note = reject_note(project) or next(
            (item['summary'] for item in question.get('context', []) if item.get('code') == 'legacy_rejection'), '',
        )
        doctor_questions.supersede(root, slug, reason='Kiểm tra lại vị trí trong góp ý cũ.', expected_id=qid)
        if note and not any(rework.prepare(project, note)['scope'].values()):
            rework.request_legacy_location_clarification(project, note)
        return
    else:
        stage = {'07': 'script', '12': 'product', 'script_review': 'script',
                 'product_review': 'product', 'visual_review': 'visual'}.get(question.get('station'))
        failure = incidents.incident_by_key(root, slug, question.get('incident_key') or '')
        if layout and kind == 'escalation' and (not failure or failure.code == 'escalation'):
            from healthvideo.workflows import repair_service

            if block := holds.block(root, slug):
                failure = repair_service._blocked_incident(root, slug, layout, block['reason'])
        if failure is None:
            failure = incidents.Incident(
                revision, question.get('station') or 'repair', 'legacy_question', incidents.Target(),
                qid, 'content_quality', question.get('question') or 'Câu hỏi quy trình cũ.',
            )
        if layout and kind == 'storyboard_medical_lock':
            from healthvideo.workflows.storyboard_design import storyboard_failure

            failure = storyboard_failure(project) or failure
        issues = review_issues(layout.artifact_root, stage) if layout and stage else []
        if not issues:
            issues = [row for row in question.get('context', []) if row.get('kind') == 'open_review_issue']
        result = auto_resolve(root, slug, failure, stage=stage, issues=issues)
        reason = (f'Chuyển câu hỏi quy trình cũ sang phiếu {result.ticket_id}.' if result.ticket_id
                  else 'Chuyển câu hỏi cũ sang luồng tự xử lý.')
    doctor_questions.supersede(root, slug, reason=reason, expected_id=qid)
