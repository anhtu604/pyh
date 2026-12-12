"""Route workflow stops to a permitted owner, bounded critic credit, or dev."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import TYPE_CHECKING

import yaml

from healthvideo.domain.project_v2 import ProjectManifestV2, WorkflowState
from healthvideo.domain.state_graph import TransitionContext, transition_v2
from healthvideo.storage.files import canonical_json_hash, read_yaml, write_yaml_atomic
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
MISSING_COMPONENT = 'owner.missing_component'
VISUAL_ASSET_REPAIR_BRIEF = (
    'Quyền sửa cho lỗi hình/asset ở các cảnh được giao: '
    'được thay hình minh họa hỏng, thiếu hoặc trùng bằng thành phần có sẵn trong '
    '`library/medanim/` hoặc `video/src/anatomy/library.json`, hoặc dùng asset khác đã được duyệt '
    'trong cùng revision; được sửa mục tương ứng trong `assets/asset-manifest.yaml` của đúng các cảnh '
    'được giao (theo phạm vi 3D.31). '
    'Giữ nguyên lời đọc và mọi trường y khoa đã khóa.'
)
if TYPE_CHECKING:
    from healthvideo.workflows.repair_service import Diagnosis


@dataclass(frozen=True)
class Resolution:
    role: str | None = None
    ticket_id: str | None = None
    question_id: str | None = None
    doctor_decision: bool = False


@dataclass(frozen=True)
class ComponentNeed:
    scenes: tuple[str, ...]
    subject: str | None
    available: bool


def visual_asset_repair_brief(root: Path) -> str:
    from healthvideo.visuals.illustration import select_provider

    sources = ' → '.join(select_provider(root).names)
    return (
        f'{VISUAL_ASSET_REPAIR_BRIEF} Nguồn ảnh cấu hình hiện hành là {sources} '
        'theo `profiles/illustration.yaml`. Xưởng quản lý lượt tạo ảnh theo nguồn này.'
    )


def _agent_logs(layout, failure: incidents.Incident) -> str:
    """Read only the repair logs named by the incident, inside this factory's snapshot."""
    logs = layout.project_dir.parent.parent / 'topics/logs' / layout.project_dir.name
    excerpts = [failure.message]
    for entry in reversed(failure.evidence):
        name = PureWindowsPath(entry).name
        if not re.fullmatch(r'\d{8}T\d{12}-[\w-]+\.log', name):
            continue
        path = logs / name
        if path.is_file() and not path.is_symlink():
            try:
                with path.open(encoding='utf-8', errors='replace') as stream:
                    excerpts.append(stream.read(24_000))
            except OSError:
                continue
    return '\n'.join(excerpts)


def component_need(layout, failure: incidents.Incident, issues: Sequence[dict] = ()) -> ComponentNeed | None:
    """Use the assigned scenes and current validator before consulting a repair log."""
    from healthvideo.domain.quality_standards import (
        R5_COMPONENT_IDS,
        anatomy_subject_candidates,
        scene_anatomy_topic_findings,
    )
    from healthvideo.domain.storyboard import Scene
    from healthvideo.visuals.anatomy_library import LIBRARY_PATH, load_library
    from healthvideo.workflows import conference_run, guidance, storyboard_parts

    if failure.station not in {'produce', 'revise_product', 'storyboard_design'}:
        return None
    board_path = layout.artifact_root / BOARD
    if not board_path.is_file():
        return None
    root = layout.project_dir.parent.parent
    guide = guidance.read(holds.path_for(root, layout.project_dir.name).with_name('leader-guidance.yaml'),
                          layout.project_dir, failure.revision) or {}
    details = failure.details or {}
    located = storyboard_parts.incident_scenes(failure)
    assigned = set(details.get('scenes') or located or guide.get('scenes') or ())
    if issues:
        requested = {scene for issue in issues if issue.get('kind') == 'needs_new_visual'
                     for scene in conference_run._scenes(str(issue.get('at') or issue.get('scene') or ''))}
        if requested:
            assigned = (assigned & requested) if assigned else requested
    repo = Path(__file__).resolve().parents[3]
    try:
        board = read_yaml(board_path)
        library = load_library(repo)
        registry = (repo / LIBRARY_PATH.parent / 'registry.ts').read_text(encoding='utf-8')
        scenes = {row['id']: row for row in board['scenes']}
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, yaml.YAMLError):
        return None

    def available(subject: str | None) -> bool:
        return subject in R5_COMPONENT_IDS or bool(
            subject and subject in library
            and re.search(rf"(?m)^\s*{re.escape(subject)}: entry\(", registry)
            and (repo / LIBRARY_PATH.parent / library[subject]['file']).is_file()
        )

    desired = details.get('missing_subject')
    if isinstance(desired, str) and assigned and assigned <= scenes.keys():
        return ComponentNeed(tuple(s for s in scenes if s in assigned), desired, available(desired))
    mismatched = {}
    for scene_id, raw in scenes.items():
        if scene_id not in assigned:
            continue
        for shot in raw.get('shots') or ():
            name = shot.get('component') if isinstance(shot, dict) else None
            if isinstance(name, str) and not available(name):
                return ComponentNeed((scene_id,), name, False)
        if not (raw.get('anatomy') or raw.get('anatomy3d')):
            continue
        try:
            scene = Scene.model_validate(raw, context={'allow_legacy_render_parity': True})
        except ValueError:
            continue
        if scene.anatomy and not available(scene.anatomy.subject):
            return ComponentNeed((scene_id,), scene.anatomy.subject, False)
        if scene.anatomy and any(row['rule'] == 'anatomy.topic_mismatch'
                                 for row in scene_anatomy_topic_findings(scene)):
            candidates = anatomy_subject_candidates(scene.narration)
            candidates.discard(scene.anatomy.subject)
            mismatched[scene_id] = candidates
    if mismatched:
        common = set.intersection(*mismatched.values())
        subject = next(iter(common)) if len(common) == 1 else None
        if subject or not failure.evidence:
            return ComponentNeed(tuple(s for s in scenes if s in mismatched), subject, available(subject))

    log = _agent_logs(layout, failure)
    match = re.search(r'thành phần giải phẫu[^\n]{0,100}`([a-z][a-z0-9_]+)`[^\n]{0,80}'
                      r'(?:chưa|không)', log, re.IGNORECASE)
    if match:
        subject = match[1]
        located = assigned or set(conference_run._scenes(log.split('###', 1)[0].replace('`', '')))
        if located and located <= scenes.keys():
            return ComponentNeed(tuple(s for s in scenes if s in located), subject, available(subject))
    if mismatched:
        return ComponentNeed(tuple(s for s in scenes if s in mismatched), None, False)
    return None


def _d1_illustration_scenes(layout, failure: incidents.Incident) -> tuple[str, ...]:
    """Return everyday D1 scenes needing new recipes (none: r5.d1.* is a video-gate warning)."""
    del layout, failure
    return ()


def illustration_need(layout, failure: incidents.Incident, issues: Sequence[dict] = ()) -> tuple[str, ...]:
    """Identify a stopped request for new everyday stage visuals in specific scenes."""
    from healthvideo.workflows import conference_run

    details = failure.details or {}
    if details.get('loop_kind') == 'no_change' and details.get('needs_asset'):
        return ()
    d1_needed = _d1_illustration_scenes(layout, failure)
    if failure.station != 'revise_product':
        return d1_needed
    scenes = details.get('illustration_scenes')
    if scenes is None and failure.code == incidents.AGENT_LOOP_CODE:
        match = re.search(
            r'thiếu\s+minh h(?:ọa|oạ) đời thường mới cho\s+'
            r'(`?S\d+`?(?:\s*,\s*`?S\d+`?)*)[^\n]*asset-manifest\.yaml',
            _agent_logs(layout, failure), re.IGNORECASE,
        )
        scenes = re.findall(r'S\d+', match[1]) if match else ()
    if not isinstance(scenes, (list, tuple)) or not scenes or not all(isinstance(s, str) for s in scenes):
        return d1_needed
    try:
        board = read_yaml(layout.artifact_root / BOARD)
        known = {
            row['id'] for row in board['scenes']
            if row.get('visual') not in {'anatomy_3d', 'brand_outro'}
            and any(shot.get('kind') != 'mechanism' and shot.get('component') in {'StoryShot', 'TakeawayCard'}
                   for shot in row.get('shots') or ())
        }
    except (OSError, ValueError, KeyError, TypeError, AttributeError, yaml.YAMLError):
        return d1_needed
    requested = {s for issue in issues if issue.get('kind') == 'needs_new_visual'
                 for s in conference_run._scenes(str(issue.get('at') or issue.get('scene') or ''))}
    if set(scenes) <= known and (not requested or set(scenes) <= requested):
        return tuple(dict.fromkeys(scenes))
    return d1_needed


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


def _post_target(location: str) -> str | None:
    at = location.strip().casefold().replace('\\', '/')
    if at in {'shorts-plan', 'shorts-plan.yaml'} or re.fullmatch(r'cl\d+(?:@\S+)?', at):
        return 'posts/shorts-plan.yaml'
    if at in {'posts', 'description', 'mô tả'}:
        return 'posts/posts.yaml'
    if at == 'thumbnail':
        return 'posts/thumbnail.png'
    path = PurePosixPath(at)
    if (len(path.parts) >= 2 and path.parts[0] == 'posts' and '..' not in path.parts and ':' not in at
            and path.as_posix() != 'posts/license-ledger.yaml'):
        return path.as_posix()
    return None


def _owner_plan(
    layout, failure: incidents.Incident, stage: str | None, issues: Sequence[dict],
    *, component: ComponentNeed | None = None,
    illustrations: tuple[str, ...] = (),
) -> Diagnosis | str:
    from healthvideo.workflows import (
        conference_run,
        external_revision,
        repair_service,
        storyboard_parts,
    )

    state = layout.manifest.state
    if external_revision.is_external(layout.artifact_root):
        return 'owner.external_revision'
    # 3D.51: a visual/asset content failure never becomes a code ticket.
    # 3D.49: an agent loop that changed nothing keeps its own owner reason.
    # ``is_visual_content_incident`` is False for no_change loops, so both hold.
    visual_content = incidents.is_visual_content_incident(failure)
    is_no_change_loop = (
        failure.code == incidents.AGENT_LOOP_CODE
        and (failure.details or {}).get('loop_kind') == 'no_change'
    )
    post_gate_scope_handoff = (
        is_no_change_loop
        and failure.station == 'revise_production'
        and (failure.details or {}).get('needs_scope_expansion') is True
        and state == WorkflowState.NEEDS_PRODUCTION_REVISION
        and (layout.artifact_root / MEDICAL_APPROVAL).is_file()
        and repair_service._can_delegate_revise_product(layout, 'storyboard_director')
        and (
            failure.target.file in {None, BOARD}
            or incidents.is_visual_content_target(failure.target.file)
        )
    )
    if (((failure.klass == 'code_defect' and not visual_content)
         or (is_no_change_loop and not post_gate_scope_handoff))
            and not (component or illustrations)):
        return 'owner.no_change_loop' if is_no_change_loop else 'owner.code_defect'
    if state in {
        WorkflowState.AWAITING_MEDICAL_REVIEW, WorkflowState.AWAITING_VIDEO_REVIEW,
        WorkflowState.VIDEO_APPROVED, WorkflowState.PACKAGED, WorkflowState.PUBLISHED_MANUAL,
    }:
        return 'owner.gate_locked'
    if component and not component.available:
        return MISSING_COMPONENT
    evidence = list(failure.evidence) or [review_budget.LEDGER if stage else holds.FILE]
    approval = (layout.artifact_root / MEDICAL_APPROVAL).is_file()
    if stage == 'script' and not approval and issues and all(item.get('line') for item in issues):
        # Route one issue at a time so a visual issue cannot expand a writer's edit scope.
        script = layout.artifact_root / 'script/script.yaml'
        known = {row['id'] for row in read_yaml(script).get('lines', [])} if script.is_file() else set()
        if issues[0]['line'] in known and (plan := repair_service._station07_issue_plan(layout, [issues[0]])):
            return plan

    def plan(
        role: str,
        target: incidents.Target | None = None,
        *,
        rows=issues,
        scenes=None,
        r5_summary: str = '',
    ):
        if (not repair_service._can_delegate_revise_product(layout, role)
                and (role, state) not in repair_service._DELEGATION_STEPS):
            return 'owner.stage_not_writable'
        brief = _brief(failure, rows)
        if target and target.file:
            locator = f'{target.file}:{target.field}' if target.field else target.file
            brief += f'\nĐích sửa: {locator}.'
        if scenes:
            scope = 'Cảnh được giao: ' + ', '.join(scenes) + '.'
            if illustrations:
                brief = f'{scope}\n{conference_run.ILLUSTRATION_BRIEF}\n{brief}'
            elif role == 'storyboard_director' and visual_content:
                brief += f'\n{scope}\n{visual_asset_repair_brief(layout.project_dir.parent.parent)}'
            else:
                brief += (f'\n{scope} Chỉ sửa cách trình bày trong các cảnh này bằng thành phần có sẵn.'
                          ' Giữ nguyên lời đọc, trường y khoa và mã dùng chung.')
        elif role == 'storyboard_director' and visual_content:
            brief += f'\n{visual_asset_repair_brief(layout.project_dir.parent.parent)}'
        if r5_summary:
            brief += f'\nLỗi hợp đồng R5 đang chặn bước dựng:\n{r5_summary}'
        return repair_service.Diagnosis(
            action='delegate', delegate_role=role, cause=failure.message or failure.code,
            brief=brief, evidence=evidence, target=target, scenes=scenes,
        )

    def scene_plan(scenes, rows):
        from healthvideo.workflows import storyboard_design
        from healthvideo.workflows.gate_review import is_presentation_warning

        board = layout.artifact_root / BOARD
        known = {row['id'] for row in read_yaml(board).get('scenes', [])} if board.is_file() else set()
        if not set(scenes) <= known:
            return 'owner.unknown_scene'
        r5_findings = storyboard_design.r5_contract_findings(layout.artifact_root)
        if state in {
            WorkflowState.MEDICALLY_APPROVED,
            WorkflowState.PRODUCTION_IN_PROGRESS,
            WorkflowState.NEEDS_PRODUCTION_REVISION,
            WorkflowState.AWAITING_VIDEO_REVIEW,
        }:
            r5_findings = [row for row in r5_findings if not is_presentation_warning(row.get('rule'))]
        r5_scenes = [sid for sid in storyboard_design.r5_contract_scenes(r5_findings) if sid in known]
        merged_scenes = sorted(set(scenes) | set(r5_scenes)) if r5_scenes else list(scenes)
        r5_summary = (
            storyboard_design.format_r5_contract_findings(
                r5_findings,
                revision_root=None if illustrations else layout.artifact_root,
            )
            if r5_findings else ''
        )
        return plan('storyboard_director', incidents.Target(file=BOARD, scene=merged_scenes[0]),
                    rows=rows, scenes=merged_scenes, r5_summary=r5_summary)

    if component and component.subject:
        return scene_plan(component.scenes, ())
    if illustrations:
        if not repair_service._can_delegate_revise_product(layout, 'storyboard_director'):
            return 'owner.stage_not_writable'
        return scene_plan(list(illustrations), issues)

    if post_gate_scope_handoff:
        from healthvideo.workflows import change_request, product_review

        board = layout.artifact_root / BOARD
        known = {row['id'] for row in read_yaml(board).get('scenes', [])} if board.is_file() else set()
        candidate_scenes: set[str] = set()
        for _, req in change_request.pending(layout.project_dir):
            if not isinstance(req, dict):
                continue
            ctx = req.get('context') or {}
            req_scene = str(ctx.get('scene') or '').strip()
            if req_scene:
                candidate_scenes.update(repair_service._presentation_scenes(req_scene))
            candidate_scenes.update(repair_service._presentation_scenes(str(req.get('brief') or '')))
        candidate_scenes.update(repair_service._presentation_scenes(_agent_logs(layout, failure)))
        for row in product_review.storyboard_repair_issues(layout.artifact_root):
            candidate_scenes.update(repair_service._presentation_scenes(str(row.get('at') or '')))
        if known:
            candidate_scenes &= known
        if not candidate_scenes:
            return 'owner.no_change_loop'
        handoff_scenes = sorted(candidate_scenes)
        if not repair_service._has_pending_doctor_production_request(layout):
            pres_sig = repair_service._presentation_signature(
                {(sc, 'storyboard.scope_handoff') for sc in handoff_scenes},
            )
            repair_row = holds.read_repair(
                holds.path_for(layout.project_dir.parent.parent, layout.project_dir.name),
            )
            if repair_service._presentation_limit_reached(
                repair_service._presentation_counts(repair_row.get('playbook_auto_counts', {})),
                pres_sig,
            ):
                return 'owner.presentation_budget_exhausted'
        return scene_plan(handoff_scenes, issues)

    if (scenes := storyboard_parts.incident_scenes(failure)) and (
        stage or failure.station == 'storyboard_design' or failure.target.file in {None, BOARD}
        or visual_content
    ):
        return scene_plan(scenes, issues)

    if visual_content:
        board = layout.artifact_root / BOARD
        known = {row['id'] for row in read_yaml(board).get('scenes', [])} if board.is_file() else set()
        extracted = incidents.extract_scene_ids(failure.message, valid=known or None)
        if not extracted and failure.evidence:
            extracted = incidents.extract_scene_ids('\n'.join(failure.evidence), valid=known or None)
        if extracted:
            return scene_plan(extracted, issues)

    reason = 'owner.unlocated_target'
    if stage or _post_target(failure.target.file or ''):
        for row in issues or ({'at': failure.target.file or ''},):
            at = str(row.get('at') or row.get('scene') or row.get('line') or row.get('file') or '')
            editable = conference_run._product_edits(layout, row) if row.get('edits') else {}
            scoped_paths = {path.removeprefix(conference_run._revision_prefix(layout) + '/')
                            for path in editable}
            if row.get('edits') and not editable:
                reason = 'owner.target_out_of_scope'
                continue
            scenes = conference_run._scenes(at)
            post = _post_target(at)
            if not post and len(scoped_paths) == 1:
                post = _post_target(next(iter(scoped_paths)))
            if post and (not scoped_paths or scoped_paths == {post}):
                role = 'shorts_producer' if post == 'posts/shorts-plan.yaml' else 'copywriter'
                target = (incidents.Target(file='posts/posts.yaml', field='thumbnail')
                          if post in {'posts/thumbnail.png', 'posts/thumbnail-background.png',
                                      'posts/thumbnail.json'} else incidents.Target(file=post))
                candidate = plan(role, target, rows=[row])
            elif scenes and (not scoped_paths or scoped_paths == {BOARD}):
                candidate = scene_plan(scenes, [row])
            elif stage == 'product' and row.get('fixable'):
                candidate = plan('editor', rows=[row])
            else:
                continue
            if not isinstance(candidate, str):
                return candidate
            reason = candidate

    if failure.klass in {'deterministic_data', 'content_quality'} and failure.target.file:
        dispatch = incidents.preview_decision(
            layout.project_dir.parent.parent, layout.project_dir.name, failure, writable=lambda _: False,
        )
        if dispatch.action == 'route_to_owner' and not (
            approval and dispatch.owner_role == 'writer'
        ) and layout.manifest.state != WorkflowState.AWAITING_MEDICAL_REVIEW:
            return plan(dispatch.owner_role, failure.target)
    return reason


def _brief(failure: incidents.Incident, issues: Sequence[dict]) -> str:
    return '\n'.join([failure.message or failure.code, *(
        f"{row.get('issue_id', '')} ({row.get('line') or row.get('at') or row.get('scene') or ''}): "
        f"{row.get('problem', '')}\nYêu cầu sửa: {row.get('fix', '')}" for row in issues
    )])


def _delegate(root: Path, slug: str, layout, plan, failure: incidents.Incident, *,
              illustrations: tuple[str, ...] = ()) -> str | None:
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
        illustration_scenes=illustrations,
    )
    if outcome == 'retry_requested':
        if plan.scenes and plan.delegate_role == 'storyboard_director' and plan.target and plan.target.file == BOARD:
            from healthvideo.storage.revision_lock import revision_lock

            with revision_lock(layout.artifact_root):
                storyboard_parts.invalidate_scene(
                    layout.artifact_root, failure, scene_errors=dict.fromkeys(plan.scenes, plan.brief),
                    post_gate=True,
                )
        return handoff['role']
    return None


def auto_resolve(
    root: Path, slug: str, failure: incidents.Incident, *,
    stage: str | None = None, issues: Sequence[dict] = (),
    route: Callable[[], str | None] | None = None, infer_owner: bool = True,
    files: tuple[str, ...] = (), retry_existing: bool = False,
    component_only: bool = False,
    presentation_budget_exhausted: bool = False,
) -> Resolution:
    """Apply one transition at a worker boundary. Issue records stay with the critic."""

    project = root / 'projects' / slug
    layout = resolve_project_layout(project) if (project / 'project.yaml').is_file() else None
    if layout and failure.revision == layout.manifest.active_revision:
        from healthvideo.workflows.repair_service import (
            _is_post_medical_presentation_warning,
            presentation_repair_released,
        )

        stage = stage or incidents.review_stage(failure)
        issues = issues or (review_issues(layout.artifact_root, stage) if stage else ())
        if _locked_content((layout.artifact_root / MEDICAL_APPROVAL).is_file(), failure, issues):
            if retry_existing:
                return Resolution()
            return _ask_medical(root, slug, failure, issues)
        if presentation_repair_released(root, slug, failure):
            return Resolution()
        if _is_post_medical_presentation_warning(layout, failure):
            if not retry_existing:
                release_presentation_warning(root, slug, failure)
            return Resolution()
    else:
        layout, route = None, None

    component = component_need(layout, failure, issues) if layout and infer_owner else None
    illustrations = illustration_need(layout, failure, issues) if layout and infer_owner and not component else ()
    if illustrations and not issues:
        issues = tuple(row for row in review_issues(layout.artifact_root, 'product')
                       if row.get('kind') == 'needs_new_visual')
        illustrations = illustration_need(layout, failure, issues)
        if _locked_content((layout.artifact_root / MEDICAL_APPROVAL).is_file(), failure, issues):
            return Resolution() if retry_existing else _ask_medical(root, slug, failure, issues)
    if component_only and not (component or illustrations):
        return Resolution()
    if component:
        asset = component.subject or 'thành phần giải phẫu phù hợp'
        failure = replace(failure, message=f'{failure.message}\nThành phần: {asset}.'
                          f' Cảnh: {", ".join(component.scenes)}.')
        if not component.available:
            route = None
    key = canonical_json_hash(['auto-resolution', failure.revision, stage or failure.key()])
    with incidents.claim_incident(root, slug, key) as claimed:
        if not claimed:
            return Resolution()
        owner = _owner_plan(layout, failure, stage, issues, component=component,
                            illustrations=illustrations) if layout and infer_owner else 'owner.not_attempted'
        plan = None if isinstance(owner, str) else owner
        if retry_existing and not plan:
            return Resolution()
        status = review_budget.review_budget_status(layout.artifact_root, stage) if layout and stage else None
        issue_keys = tuple(sorted({f'{stage}:{row.get("issue_id") or row.get("code")}' for row in issues
                                   if row.get('issue_id') or row.get('code')}))
        issue_key = canonical_json_hash(issue_keys) if issue_keys else f'{stage}:{failure.code}'
        gid = f'auto:{stage}:{issue_key}:{status["used"]}' if status else None
        state = holds.path_for(root, slug)
        route_key = (canonical_json_hash(['component', failure.key(), component.subject]) if component else
                     canonical_json_hash(['illustrations', failure.key(), illustrations]) if illustrations else
                     gid or failure.key())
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
                role = (route() if route and not illustrations else None) or (
                    _delegate(root, slug, layout, plan, failure, illustrations=illustrations) if plan else None)
                if role:
                    from healthvideo.workflows import production_retry, repair_service

                    production_retry.clear_retry(root, slug)
                    holds.clear_retry_holds(root, slug, keep_model=True)
                    holds.clear_block(root, slug)
                    if (component or illustrations or incidents.is_visual_content_incident(failure)
                            or (failure.station == 'revise_production' and role == 'storyboard_director')) and (
                        failure.code == incidents.AGENT_LOOP_CODE
                    ):
                        incidents.record_evidence(root, slug, failure)
                        incidents.record_release(root, slug, failure.key(), 'ticket_fixed', source=route_key)
                    if role in {'storyboard_director', 'editor'}:
                        repair_service._obsolete_stale_presentation_budget_tickets(root, slug, failure.revision)
                    repair = holds.read_repair(state)
                    if repair:
                        updated_repair = {**repair, 'phase': 'retry_requested'}
                        updated_repair.pop('attention_reason', None)
                        updated_repair.pop('doctor_decision_ticket', None)
                        holds.write_repair(state, updated_repair)
                    with holds.edit(state) as ledger:
                        ledger.setdefault('auto_resolutions', {})[route_key] = {
                            'revision': failure.revision, 'role': role,
                        }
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
        if retry_existing:
            return Resolution()
        from healthvideo.workflows.gate_review import presentation_warning_only

        if (
            layout
            and layout.manifest.state in {
                WorkflowState.MEDICALLY_APPROVED,
                WorkflowState.PRODUCTION_IN_PROGRESS,
                WorkflowState.NEEDS_PRODUCTION_REVISION,
                WorkflowState.AWAITING_VIDEO_REVIEW,
            }
            and failure.station == 'produce'
            and presentation_warning_only(failure)
        ):
            release_presentation_warning(root, slug, failure)
            return Resolution()
        exhausted_stage = incidents.review_stage(failure, exhausted=True)
        is_presentation_exhausted = bool(
            presentation_budget_exhausted
            or owner == 'owner.presentation_budget_exhausted'
            or (failure.details or {}).get('presentation_budget_exhausted')
            or incidents.routing_code(failure) == 'presentation_budget.exhausted'
        )
        is_visual_content = (
            incidents.is_visual_content_incident(failure)
            and owner != MISSING_COMPONENT
            and not any(
                isinstance(p, str)
                and p.replace('\\', '/').lstrip('./').startswith(('src/', 'tools/', 'video/'))
                for p in files
            )
        )
        cause = _brief(failure, issues)
        if isinstance(owner, str):
            cause += f'\nĐịnh tuyến: {owner}.'
        if status:
            cause += f'\nLượt chấm {stage}: {status["used"]}/{status["limit"]}.'
        if exhausted_stage is not None:
            cause += (
                f'\nPhân loại: hết lượt chấm {exhausted_stage} là quyết định của bác sĩ '
                '(không đưa vào hàng đợi sửa mã của dev_loop).'
            )
            ticket_code = f'auto_resolution.review_budget.exhausted.{exhausted_stage}'
            ticket_klass: incidents.Klass = 'content_quality'
            ticket_files: tuple[str, ...] = ()
        elif is_presentation_exhausted or is_visual_content:
            cause += (
                '\nPhân loại: hết lượt tự sửa phần trình bày là quyết định của bác sĩ '
                '(không đưa vào hàng đợi sửa mã của dev_loop).'
                if is_presentation_exhausted else
                '\nPhân loại: lỗi hình/asset/trình bày thuộc nội dung cần điều phối hoặc quyết định '
                'của bác sĩ (không đưa vào hàng đợi sửa mã của dev_loop).'
            )
            ticket_code = 'auto_resolution.presentation_budget.exhausted'
            ticket_klass = 'content_quality'
            ticket_files = ()
        elif owner == MISSING_COMPONENT:
            ticket_code = MISSING_COMPONENT
            ticket_klass = 'code_defect'
            ticket_files = files
            failure = replace(failure, details={**(failure.details or {}),
                                               'missing_subject': component.subject,
                                               'scenes': list(component.scenes),
                                               'previous_code': failure.code})
        else:
            ticket_code = (failure.code if failure.code == incidents.AGENT_LOOP_CODE
                           else f'auto_resolution.{failure.code}')
            ticket_klass = 'code_defect'
            ticket_files = files
        ticket = replace(failure, code=ticket_code, klass=ticket_klass,
                         evidence=tuple(dict.fromkeys((*failure.evidence, *(
                             f"{row.get('issue_id')}: {row.get('problem')}" for row in issues
                         ), *([review_budget.LEDGER] if status else [])))), message=cause)
        ticket_id = f'{slug}-{ticket.key()[:12]}'
        existing = incidents.read_ticket(root, ticket_id) if (
            incidents._ticket_directory(root) / f'{ticket_id}.yaml'
        ).is_file() else None
        if not existing or existing['status'] not in {'open', 'wontfix'}:
            incidents.record_evidence(root, slug, ticket)
            if ticket_files:
                from healthvideo.workflows import repair_service

                repair_service.prepare_auto_ticket_diagnosis(root, slug, ticket, files=ticket_files)
            opened = incidents.open_ticket(root, slug, ticket, cause=cause, files=ticket_files)
            _notice(root, slug, failure.revision, f'Đã mở phiếu dev {opened.stem} cho {failure.station}.')
        if owner == 'owner.presentation_budget_exhausted' and layout is not None:
            from healthvideo.workflows import repair_service

            repair = holds.read_repair(state) if state.is_file() else {}
            updated_repair = {
                **(repair if isinstance(repair, dict) else {}),
                'revision': failure.revision,
                'attempts': int((repair or {}).get('attempts') or 0) if isinstance(repair, dict) else 0,
                'phase': 'needs_attention',
                'attention_reason': repair_service._PRESENTATION_LIMIT_REASON,
                'incident_key': failure.key(),
                'incident': {'state': layout.manifest.state.value, 'reason': failure.message or failure.code},
                'doctor_decision_ticket': f'topics/dev-tickets/{ticket_id}.yaml',
            }
            holds.write_repair(state, updated_repair)
        return Resolution(
            ticket_id=ticket_id,
            doctor_decision=(exhausted_stage is not None or is_presentation_exhausted or is_visual_content),
        )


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
        context = question.get('context', [])
        if kind == 'case_conference':
            issue_ids = {row.get('code') for row in context if row.get('location')}
            if issue_ids:
                issues = [issue for issue in issues if issue.get('issue_id') in issue_ids]
        if not issues:
            location = {'script': 'line', 'visual': 'scene'}.get(stage, 'at')
            issues = [
                {**row, 'issue_id': row.get('issue_id') or row.get('code'),
                 location: row.get(location) or row.get('location'),
                 'problem': row.get('problem') or row.get('summary')}
                for row in context
                if row.get('kind') == 'open_review_issue' or kind == 'case_conference' and row.get('location')
            ]
        result = auto_resolve(root, slug, failure, stage=stage, issues=issues)
        reason = (f'Chuyển câu hỏi quy trình cũ sang phiếu {result.ticket_id}.' if result.ticket_id
                  else 'Chuyển câu hỏi cũ sang luồng tự xử lý.')
    doctor_questions.supersede(root, slug, reason=reason, expected_id=qid)


def release_presentation_warning(
    root: Path, slug: str, failure: incidents.Incident, *, clear_holds: bool = True,
) -> None:
    """Retain the current measurements and allow the runner to produce this storyboard."""
    from healthvideo.workflows import production_retry

    path = holds.path_for(root, slug)
    record = holds.read_repair(path)
    if record.get('revision') != failure.revision:
        record = {'revision': failure.revision, 'attempts': 0}
    if record.get('presentation_warning_key') == failure.key():
        if clear_holds:
            production_retry.clear_retry(root, slug)
            holds.clear_retry_holds(root, slug, keep_model=True)
        return
    incidents.record_evidence(root, slug, failure)
    record.update(
        phase='retry_requested', incident_key=failure.key(), presentation_warning_key=failure.key(),
        retry_requested_at=datetime.now(UTC).isoformat(),
    )
    record.pop('attention_reason', None)
    for ticket in incidents.open_tickets(root):
        if (ticket.get('slug') == slug and ticket.get('revision') == failure.revision
                and ticket.get('incident_key') == failure.key()):
            incidents.mark_ticket_obsolete(
                root, ticket['id'], reason='Tiêu chí trình bày được hiển thị ở cổng video.', clear_block=False,
            )
            record.pop('dev_ticket', None)
            record.pop('doctor_decision_ticket', None)
    holds.write_repair(path, record)
    if clear_holds:
        production_retry.clear_retry(root, slug)
        holds.clear_retry_holds(root, slug, keep_model=True)
    _notice(root, slug, failure.revision, 'Tiếp tục dựng. Các lỗi trình bày còn lại sẽ hiện ở cổng video.')


def recover_blocked_video_gates(
    root: Path,
    *,
    now: datetime | None = None,
) -> list[str]:
    """Return projects stuck at ``awaiting_video_review`` with failing video QA back to production."""
    from healthvideo.workflows import gate_review

    projects_dir = root / 'projects'
    if not projects_dir.is_dir():
        return []
    recovered: list[str] = []
    ts = now or datetime.now(UTC)
    for project_dir in sorted(projects_dir.iterdir()):
        manifest_path = project_dir / 'project.yaml'
        if not manifest_path.is_file():
            continue
        try:
            raw = read_yaml(manifest_path)
            if not isinstance(raw, dict) or raw.get('schema_version') != '2.0':
                continue
            project = ProjectManifestV2.model_validate(raw)
        except (OSError, ValueError, TypeError, yaml.YAMLError):
            continue
        if project.state is not WorkflowState.AWAITING_VIDEO_REVIEW:
            continue
        revision_root = project_dir / 'revisions' / project.active_revision
        blockers = gate_review.video_qa_blockers(revision_root)
        if not blockers:
            gate_review.refresh_presentation_warnings(revision_root)
            continue
        reason_text = '; '.join(blockers)
        ctx = TransitionContext(
            active_revision=project.active_revision,
            current_input_hash=canonical_json_hash({
                'video_qa_blockers': blockers,
                'revision': project.active_revision,
                'at': ts.isoformat(),
            }),
            validated_artifacts=frozenset(),
        )
        in_side = transition_v2(
            project,
            WorkflowState.NEEDS_PRODUCTION_REVISION,
            ctx,
            reason_code='video_qa_blocked',
            resume_state=WorkflowState.PRODUCTION_IN_PROGRESS,
            entered_at=ts,
        )
        resumed = transition_v2(
            in_side,
            WorkflowState.PRODUCTION_IN_PROGRESS,
            ctx,
        )
        write_yaml_atomic(manifest_path, resumed.model_dump(mode='json'))
        _notice(
            root,
            project_dir.name,
            project.active_revision,
            (
                'Video chưa đạt QA nên xưởng tự đưa dự án từ cổng duyệt video về sản xuất để xử lý lỗi kỹ thuật: '
                f'{reason_text}.'
            ),
        )
        recovered.append(project_dir.name)
    return recovered
