"""Route reviewed issues and execute a single bounded case conference."""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from subprocess import TimeoutExpired

import yaml

from healthvideo.company import FIXER_ROLE, Company
from healthvideo.domain.asset_manifest import AssetKind, AssetManifest
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.storage.files import read_agent_yaml, read_yaml, write_yaml_atomic
from healthvideo.storage.project_layout import ProjectLayout, resolve_project_layout
from healthvideo.storage.revision_lock import revision_lock
from healthvideo.workflows import (
    auto_resolution,
    doctor_questions,
    holds,
    incidents,
    review_budget,
    scoped_review,
)
from healthvideo.workflows import case_conference as cc

_SCRIPT = 'script/script.yaml'
_BOARD = 'storyboard/storyboard.yaml'
_ASSET_MANIFEST = 'assets/asset-manifest.yaml'
ILLUSTRATION_BRIEF = (
    'Tạo yêu cầu sinh ảnh FLUX đời thường riêng cho từng cảnh được giao. '
    'Chỉ thêm mục mới vào assets/asset-manifest.yaml: kind=illustration, semantic=false, '
    'rights_required=false, source=generated:flux2-klein-4b, license=Apache-2.0, '
    'storyboard_role=whiteboard, đường dẫn PNG mới trong assets/illustrations/, '
    'prompt, seed, creator và revision hiện hành. Để trống sha256 cho Python sinh và duyệt hình. '
    'Gắn mỗi ảnh mới vào visual_assets (role=whiteboard) và asset_paths của shot StoryShot hoặc '
    'TakeawayCard đời thường tương ứng. Giữ các mục cũ và dùng asset_paths để chọn ảnh theo shot. '
    'Giữ nguyên lời đọc, trường y khoa, mã dùng chung và mọi cảnh ngoài phạm vi. '
    'FLUX chỉ dùng cho bối cảnh đời thường. Hệ thống sinh PNG qua luồng dựng và duyệt hình.'
)
_LINE = re.compile(r'script/script\.yaml:lines\.([A-Za-z0-9_-]+)')
_SCENE = re.compile(r'storyboard/storyboard\.yaml:scenes\.([A-Za-z0-9_-]+)')
_SCENE_SPAN = re.compile(r'\bS(\d{1,3})\b(?:\s*[-–—]\s*S(\d{1,3})\b)?', re.IGNORECASE)
_NAMED_SCENE = re.compile(r'\b(?:HOOK|OUTRO)\b')
_NEW_VISUAL = re.compile(
    r'(?<!không )\b(?:(?:sinh|tạo) (?:thêm )?(?:minh h(?:ọa|oạ)|(?:hình|ảnh) mới)'
    r'|sinh (?:hình|ảnh)'
    r'|(?:re)?generate (?:a |new )*(?:image|visual|illustration))\b', re.IGNORECASE,
)
_STEPS = {'script_critic': 'script_review', 'product_critic': 'product_review', 'art_director': 'visual_review'}
_PRODUCTION = {WorkflowState.MEDICALLY_APPROVED, WorkflowState.PRODUCTION_IN_PROGRESS}
_PRODUCT_RECOVERY_STATES = _PRODUCTION | {
    WorkflowState.AWAITING_VIDEO_REVIEW,
    WorkflowState.NEEDS_PRODUCTION_REVISION,
    WorkflowState.BLOCKED,
}
_DIRECTION = 'Chỉ định hướng xử lý'
_DROP = 'Bỏ issue này'
_PAUSE = 'Tạm dừng dự án'
_PAUSE_DETAIL = 'Giữ bản hiện tại. Bấm Tiếp tục trên trang dự án để mở lại hướng xử lý.'
_DEV = 'Chuyển dev lead xử lý'
_SHARED_FILE = re.compile(
    r'(?<![\w./\\-])(?:video[/\\]src|src[/\\]healthvideo)(?:[/\\][\w.-]+)+', re.IGNORECASE,
)
DEV_CODE = 'conference.shared_code'


@dataclass(frozen=True)
class Work:
    request: cc.ConferenceRequest
    issue: dict
    latest: dict
    log: Path | None
    saved: dict
    step: str
    role: str
    related: tuple[dict, ...] = ()

    @property
    def issues(self) -> tuple[dict, ...]:
        return (self.issue, *self.related)

    @property
    def blocking_safety(self) -> bool:
        ids = {issue['issue_id'] for issue in self.issues}
        return any(issue.get('blocking_safety') and issue.get('issue_id') in ids
                   for issue in (*self.issues, *self.latest.get('issues', ())))

    def output_dir(self, project: Path) -> Path:
        return project / 'revisions' / self.request.revision / 'reviews/conferences' / self.request.conference_id


def _saved(root: Path, slug: str) -> dict:
    return holds.read(holds.path_for(root, slug), 'conferences') or {}


def _save(root: Path, work: Work, **changes) -> None:
    with holds.edit(holds.path_for(root, work.request.slug)) as ledger:
        record = ledger.setdefault('conferences', {}).setdefault(work.request.conference_id, {})
        record.update(revision=work.request.revision, requester=work.request.requester_role,
                      issue_id=work.request.issue.issue_id, **changes)


def _safe_render_hash(project: Path) -> str | None:
    from healthvideo.workflows import product_review

    try:
        return product_review.render_hash(project)
    except (OSError, ValueError):
        return None


def _resolve_company(company: Company | None) -> Company:
    if company is not None:
        return company
    from healthvideo.workflows.decision import _company

    return _company()


def _review_sources(
    layout: ProjectLayout, *, saved: dict | None = None, ignore_state: bool = False,
) -> Iterator[tuple[str, Path | None, list[dict], str, bool]]:
    from healthvideo.workflows import product_review, script_review, visual_review
    from healthvideo.workflows.external_revision import is_external

    project, rev = layout.project_dir, layout.artifact_root
    if is_external(rev):
        return
    if ignore_state or layout.manifest.state == WorkflowState.DRAFT_READY:
        log = script_review._log(rev)
        start = max(int(log.get('submitted', 0)), int(log.get('guidance_start', 0)))
        rounds = log.get('rounds', [])[start:]
        if rounds and (rev / _SCRIPT).is_file():
            try:
                script_sha = script_review.script_hash(project)
            except (OSError, ValueError):
                if not ignore_state:
                    raise
                script_sha = None
            yield ('script_critic', rev / script_review.LOG, rounds, 'line',
                   script_sha is not None and rounds[-1].get('script_sha256') == script_sha)
    has_saved_product = bool(
        saved and any(
            row.get('revision') == layout.manifest.active_revision
            and row.get('requester') == 'product_critic'
            and row.get('status') not in {'dropped', 'scope_requested'}
            for row in saved.values()
        )
    )
    if (
        ignore_state
        or layout.manifest.state in _PRODUCTION
        or (has_saved_product and layout.manifest.state in _PRODUCT_RECOVERY_STATES)
    ):
        rounds = product_review._cycle(rev)
        if not rounds and (ignore_state or has_saved_product):
            rounds = product_review._log(rev)['rounds']
        if rounds:
            render_sha = _safe_render_hash(project)
            current = (
                (rev / product_review.PENDING).is_file()
                and not product_review.render_is_stale(project)
                and render_sha is not None
                and render_sha == rounds[-1].get('render_sha256')
            )
            yield ('product_critic', rev / product_review.LOG, rounds, 'at', current)
    if ignore_state or layout.manifest.state in _PRODUCTION:
        visual_index = rev / visual_review.CANDIDATES
        if visual_index.is_file() and not visual_review.review_complete(rev):
            open_scenes = {scene for asset in read_yaml(visual_index).get('assets', [])
                           if not (asset.get('selected') or asset.get('fallback')) for scene in asset['scenes']}
            archives = sorted((rev / 'reviews/visual').glob('review-[0-9][0-9].yaml'))[-2:]
            rounds = []
            for path in archives:
                issues = [
                    {'at': row['scene'], 'criterion': str(cause), 'problem': row['reason'],
                     'fix': row.get('new_prompt') or row['reason'], 'blocking_safety': row.get('blocking_safety')}
                    for row in read_yaml(path)['scenes'] if row['decision'] == 'reject'
                    for cause in (row.get('layout_issues') or ['visual_selection'])
                ]
                rounds.append({'round': int(path.stem.split('-')[-1]),
                               'issues': [item for item in issues if item['at'] in open_scenes]})
            if rounds:
                yield 'art_director', None, rounds, 'at', True


def _scoped_ready_can_dispatch(layout: ProjectLayout, role: str, latest: dict, previous: dict) -> bool:
    from healthvideo.workflows import product_review

    if (
        role != 'product_critic'
        or not previous.get('scoped_issue')
        or latest.get('round') != previous.get('round')
        or product_review.rebuild_requested(layout.artifact_root)
    ):
        return False
    manifest_path = layout.artifact_root / product_review.RENDER_MANIFEST
    if not manifest_path.is_file():
        return True
    render_sha = _safe_render_hash(layout.project_dir)
    return render_sha is not None and render_sha == latest.get('render_sha256')


def _capabilities(
    company: Company, layout: ProjectLayout, role: str, issue: dict, location: str,
) -> tuple[dict[str, cc.RoleCapability], list[str]]:
    from healthvideo.workflows import gate_review, product_review, visual_review

    roles = {role: cc.RoleCapability()}
    locked = ['evidence/**', 'explainer/**', 'assets/license-ledger.yaml']
    approval = layout.artifact_root / gate_review.MEDICAL_APPROVAL_ARTIFACT
    if approval.is_file():
        locked.extend(read_yaml(approval).get('artifact_hashes', {}))
    if role == 'script_critic':
        maker = company.scope_role_for_step('draft').id
        lines = [issue[location], *issue.get('related_lines', [])]
        roles[maker] = cc.RoleCapability(can_edit=[f'{_SCRIPT}:lines.{line}' for line in lines])
    else:
        maker = company.scope_role_for_step('revise_product').id
        locked += [_SCRIPT, 'script/outline.yaml', 'script/questions.yaml']
        locked += [f'{_BOARD}:{field}' for field in product_review._LOCKED_SCENE_FIELDS]
        if approval.is_file():
            locked.extend(product_review._PRESENTATION_APPROVAL_KEYS)
        roles[maker] = cc.RoleCapability()
        if role == 'product_critic':
            scenes = sorted(product_review._allowed_scene_ids([{**issue, 'fixable': True}]))
            targets = [f'{_BOARD}:scenes.{scene}' for scene in scenes]
            targets = [target for target in targets if not cc._target_is_locked(target, locked)]
            prefix = _revision_prefix(layout)
            edits = [path.removeprefix(prefix + '/') for path in _product_edits(layout, issue)]
            roles[maker] = cc.RoleCapability(
                can_edit=[*targets, *(path for path in edits if path != _BOARD
                                      and not cc._target_is_locked(path, locked))],
            )
            director = company.scope_role_for_step('storyboard_design').id
            # The generator handles dedicated decorative recipes through normal production.
            generator = company.scope_role_for_step('visual_review').id
            index = layout.artifact_root / visual_review.CANDIDATES
            assets = read_yaml(index).get('assets', []) if index.is_file() else []
            single_scene_assets = [
                asset for asset in assets
                if len(asset.get('scenes', [])) == 1 and asset['scenes'][0] in scenes
                and not asset.get('locked') and not cc._target_is_locked(asset['path'], locked)
            ]
            single_scene_paths = [asset['path'] for asset in single_scene_assets]
            covered_scenes = {asset['scenes'][0] for asset in single_scene_assets}
            all_scenes_have_flux = bool(scenes) and set(scenes) <= covered_scenes
            if issue.get('kind') == 'needs_new_visual':
                roles[generator] = cc.RoleCapability(
                    can_edit=single_scene_paths if all_scenes_have_flux else [],
                    can_generate=all_scenes_have_flux,
                )
                if not all_scenes_have_flux:
                    roles[director] = cc.RoleCapability(can_edit=targets, can_generate=bool(targets))
            else:
                roles[director] = cc.RoleCapability(can_edit=targets)
    if FIXER_ROLE in company.roles:
        roles[FIXER_ROLE] = roles[maker]
    return roles, locked


def _open_issues(row: dict, location: str) -> list[dict]:
    statuses = row.get('issue_statuses') or {}
    issues = [scoped_review.identify(item, location) for item in row.get('issues', [])]
    return [item for item in issues if item.get('kind') != 'unverified'
            and statuses.get(item['issue_id'], 'still_open') == 'still_open']


def _scenes(location: str) -> list[str]:
    ids = (f'S{number:02d}' for start, end in _SCENE_SPAN.findall(location)
           for number in range(int(start), int(end or start) + 1))
    return list(dict.fromkeys([*ids, *_NAMED_SCENE.findall(location)]))


def _issue_locations(work: Work) -> str:
    return ', '.join(f"{issue['issue_id']} ({', '.join(_scenes(issue['at'])) or issue['at']})"
                     for issue in work.issues)


def _root_cause(issue: dict, blank_scale_scenes: set[str]) -> tuple[str, str]:
    problem = ' '.join(issue['problem'].casefold().split())
    scenes = _scenes(issue['at'])
    # The symptom alone is insufficient. Confirm the component and its missing input in every scene.
    if (scenes and set(scenes) <= blank_scale_scenes
            and any(symptom in problem for symptom in ('trống trắng', 'trắng trơn'))):
        return 'component', 'ScaleChain:whiteboard:no_anatomy'
    return 'problem', problem


def _related_issues(layout: ProjectLayout, lead: dict, issues: list[dict], saved: dict) -> tuple[dict, ...]:
    candidates = [issue for issue in issues if issue['criterion'] == lead['criterion']
                  and issue['issue_id'] != lead['issue_id'] and cc.conference_id_for(
                      layout.project_dir.name, layout.manifest.active_revision, issue['issue_id']) not in saved]
    if not candidates:
        return ()
    path = layout.artifact_root / _BOARD
    scenes = read_yaml(path).get('scenes', []) if path.is_file() else []
    blank_scale_scenes = {scene['id'] for scene in scenes
                          if scene.get('visual') == 'whiteboard' and not scene.get('anatomy')
                          and scene.get('shots')
                          and all(shot.get('component') == 'ScaleChain' for shot in scene['shots'])}
    cause = _root_cause(lead, blank_scale_scenes)
    return tuple(issue for issue in candidates if _root_cause(issue, blank_scale_scenes) == cause)


def _request_issue(issue: dict, location: str) -> cc.ConferenceIssue:
    return cc.ConferenceIssue(issue_id=issue['issue_id'], at=issue[location], criterion=issue['criterion'],
                              problem=issue['problem'], requested_fix=issue['fix'])


def pending(
    root: Path, layout: ProjectLayout, company: Company, *, has_hold: bool = False, allow_new: bool = True,
    conference_id: str | None = None, ignore_state: bool = False,
) -> Work | None:
    slug, revision = layout.project_dir.name, layout.manifest.active_revision
    saved = _saved(root, slug)
    for role, log, rounds, location, current in _review_sources(
        layout, saved=saved, ignore_state=ignore_state,
    ):
        if role == 'product_critic':
            from healthvideo.workflows import product_review

            if product_review.exhausted_presentation_warnings_eligible(layout.project_dir, recover=False)[0]:
                continue
        latest = rounds[-1]
        issues = _open_issues(latest, location)
        open_ids = {issue['issue_id'] for issue in issues}
        grouped = set()
        for row in saved.values():
            if (row['revision'], row['requester']) != (revision, role):
                continue
            members = {item['issue_id'] for item in row.get('related', [])}
            scoped = row.get('scoped_issue')
            if scoped and members & open_ids and row['issue_id'] not in open_ids:
                # The lead can close while another member reopens. Keep the group's conference ID.
                issues.insert(0, scoped)
            if (row['round'] == latest['round'] or (scoped and members & open_ids)
                    or (row['issue_id'] in open_ids and row['status'] in {'ready', 'review', 'attempted'})):
                grouped.update(members)
        open_issues = [issue for issue in issues if issue['issue_id'] not in grouped]
        for item in latest.get('conference_dropped', []):
            row = saved.get(item['conference_id'], {})
            issue = row.get('scoped_issue') or item['issue']
            if row.get('round') == latest['round'] and issue not in issues:
                issues.append(issue)
        for issue in issues:
            iid = issue['issue_id']
            if iid in grouped:
                continue
            cid = cc.conference_id_for(slug, revision, iid)
            if conference_id and cid != conference_id:
                continue
            previous = saved.get(cid, {})
            if not (previous or allow_new):
                continue
            status = previous.get('status')
            stage = _STEPS[role]
            step, dispatch_role = cc.STATION, 'coordinator_senior'
            scoped = bool(previous.get('scoped_issue'))
            if status == 'ready':
                dispatch_role = previous['decision']['owner_role']
                step = 'draft' if role == 'script_critic' else 'revise_product'
                if (
                    previous['trigger'] == 'needs_new_visual'
                    and not scoped
                    and dispatch_role == company.scope_role_for_step('visual_review').id
                ):
                    step = 'conference_followup'
                if latest['round'] > previous['round'] and current:
                    step, dispatch_role = 'conference_followup', 'coordinator_senior'
                elif not current and not _scoped_ready_can_dispatch(layout, role, latest, previous):
                    continue
            elif status in {'interrupted', 'attempted', 'question', 'answered'}:
                if scoped and status == 'attempted' and not current:
                    continue  # Let a started rebuild finish before asking about the result.
                step = 'conference_followup'
            elif status == 'question_error':
                step = 'conference_question_error'
            elif status == 'paused':
                if holds.path_for(root, slug).with_name('paused.yaml').is_file():
                    continue
                step = 'conference_followup'
            elif status == 'dev':
                ticket = incidents.read_ticket(root, previous['ticket_id'])
                if ticket['status'] != 'fixed':
                    continue
                if role == 'product_critic' and incidents.production_ticket_retry_pending(
                    root, slug, ticket['incident_key'],
                ):
                    step, dispatch_role = 'produce', 'factory'
                elif latest['round'] <= previous['round'] and (current or role != 'product_critic'):
                    if role == 'product_critic' and not _product_ready(layout):
                        continue
                    step, dispatch_role = stage, role
                elif latest['round'] > previous['round'] and current:
                    step = 'conference_unresolved'
                else:
                    continue
            elif status in {'scope_requested', 'auto'}:
                continue
            elif status == 'review':
                if scoped and has_hold and not current:
                    continue  # Leave a failed rebuild to production's normal retry rules.
                if latest['round'] <= previous['round'] and not has_hold:
                    if role == 'product_critic' and not _product_ready(layout):
                        continue  # normal render/visual pipeline, then the next product round
                    step, dispatch_role = stage, role
                elif latest['round'] > previous['round'] and not current:
                    continue
                elif previous.get('doctor_assignment') and latest['round'] > previous['round'] and not scoped:
                    step = 'conference_unresolved'
                else:
                    step = 'conference_followup'
            elif status in {'drop', 'dropped'}:
                if status == 'drop':
                    step = 'conference_followup'
                elif latest['round'] == previous['round'] and role != 'art_director' and not has_hold:
                    step, dispatch_role = stage, role
                else:
                    continue
            elif not current or (latest.get('passed') and not issue.get('blocking_safety')):
                continue
            roles, locked = _capabilities(company, layout, role, issue, location)
            new_visual = issue.get('kind') == 'needs_new_visual'
            outside = issue.get('fixable') is False or (
                role == 'product_critic' and _outside_product_scope(layout, issue)
            )
            trigger = previous.get('trigger') or (
                'needs_new_visual' if new_visual else 'out_of_scope' if outside else 'repeat_issue'
            )
            history = [
                f"Vòng {row['round']}: {item['problem']} | {item['fix']}"
                for row in rounds[-2:] for item in _open_issues(row, location) if item['issue_id'] == iid
            ]
            if not previous and not cc.should_convene(
                [{'issues': [item for item in _open_issues(row, location) if item['issue_id'] == iid],
                  'slug': slug, 'revision': revision} for row in rounds[-2:]],
                out_of_scope=outside or new_visual, already_held=set(saved),
            ):
                continue
            related = tuple(previous.get('related', ())) if previous else ()
            if not previous and role == 'product_critic':
                related = _related_issues(layout, issue, open_issues, saved)
            for member in related:
                member_roles, _ = _capabilities(company, layout, role, member, location)
                for owner, capability in member_roles.items():
                    base = roles.get(owner, cc.RoleCapability())
                    roles[owner] = cc.RoleCapability(
                        can_edit=list(dict.fromkeys([*base.can_edit, *capability.can_edit])),
                        can_generate=base.can_generate or capability.can_generate,
                    )
            if status == 'ready' and not scoped:
                assignment = cc.Decision.model_validate(previous['decision'])
                capability = roles.get(assignment.owner_role, cc.RoleCapability())
                cannot_generate = trigger == 'needs_new_visual' and not capability.can_generate
                invalid_target = any(
                    cc._target_is_locked(target, locked) or not cc._target_matches_can_edit(target, capability.can_edit)
                    for target in assignment.targets
                )
                if cannot_generate or invalid_target:
                    step, dispatch_role = 'conference_followup', 'coordinator_senior'
            request = cc.ConferenceRequest(
                slug=slug, revision=revision, requester_role=role, trigger=trigger, roles=roles, locked=locked,
                issue=_request_issue(issue, location),
                related_issues=[_request_issue(member, location) for member in related],
                history=history,
            )
            return Work(request, issue, latest, log, previous, step, dispatch_role, related)
    return None


def _product_ready(layout: ProjectLayout) -> bool:
    from healthvideo.workflows import product_review

    return product_review.pending(layout.project_dir)


def _outside_product_scope(layout: ProjectLayout, issue: dict) -> bool:
    return bool(issue.get('edits') and not _product_edits(layout, issue))


def _revision_prefix(layout: ProjectLayout) -> str:
    return layout.artifact_root.relative_to(layout.project_dir.parent.parent).as_posix()


def _product_edits(layout: ProjectLayout, issue: dict) -> dict[str, list[dict]]:
    from healthvideo.workflows import product_review

    try:
        return product_review._check_edit_targets([issue], _revision_prefix(layout))
    except ValueError:
        return {}


def _activity(root: Path, work: Work, text: str) -> None:
    from healthvideo.workflows.repair_service import _record_activity_event

    _record_activity_event(root, {
        'at': datetime.now(UTC).isoformat(), 'slug': work.request.slug, 'step': cc.STATION,
        'role': 'coordinator_senior', 'event': 'end', 'reason': text, 'ok': True,
        'conference_id': work.request.conference_id,
    })


def _fallback(work: Work, reason: str) -> cc.ConferenceRecord:
    request = work.request
    return cc.ConferenceRecord(
        conference_id=request.conference_id,
        positions=[cc.Position(role=role, proposal='Cần bác sĩ chọn hướng xử lý.') for role in request.roles],
        decision=cc.Decision(
            kind='ask_doctor', reason=reason,
            question=f'Issue {request.issue.issue_id} tại {request.issue.at} cần xử lý thế nào?',
            options=[
                cc.DecisionOption(label=_DIRECTION,
                                  effect='Ghi hướng xử lý ở ô ý kiến để kiểm định lại đúng điểm này.'),
                cc.DecisionOption(label=_PAUSE, effect=_PAUSE_DETAIL),
            ],
        ),
    )


def _can_act(request: cc.ConferenceRequest) -> bool:
    return any(capability.can_generate or any(not cc._target_is_locked(target, request.locked)
                                               for target in capability.can_edit)
               for role, capability in request.roles.items() if role != request.requester_role)


def _scope_description(project: Path, work: Work, company: Company) -> str:
    layout = resolve_project_layout(project)
    prefix = _revision_prefix(layout) + '/'
    targets = {path.removeprefix(prefix) for issue in work.issues
               for path in (_product_edits(layout, issue) or [_BOARD])}
    fixes = '\n'.join(f"{issue['issue_id']}: {issue['fix']}" for issue in work.issues)
    if _scope_needs_visual(work, fixes):
        owner = company.scope_role_for_step('storyboard_design').id
        return (f'Mở lại quy trình sinh minh họa riêng cho {_issue_locations(work)} '
                f'nếu có recipe trang trí đủ điều kiện; nếu không có recipe FLUX riêng, '
                f'chuyển {owner} sửa trực tiếp các cảnh tại {_BOARD}.\n{fixes}')
    if targets != {_BOARD}:
        return f'Xác nhận cảnh và đích sửa cho {_issue_locations(work)}.\n{fixes}'
    owner = company.scope_role_for_step('storyboard_design').id
    return (f'Giao {owner} sửa phần hình tại {_BOARD} '
            f'cho {_issue_locations(work)}. '
            f'Giữ khóa y khoa và chấm lại sau khi dựng.\n{fixes}')


def _scope_needs_visual(work: Work, direction: str) -> bool:
    return any(issue.get('kind') == 'needs_new_visual' for issue in work.issues) or bool(
        _NEW_VISUAL.search(direction),
    )


def _scope_record(project: Path, work: Work, company: Company) -> cc.ConferenceRecord:
    reason = 'Hiện chưa có vai nào được phép sửa đích này hay sinh hình cho issue.'
    record = _fallback(work, reason)
    record.positions = [
        cc.Position(role=role, absent=True, absence_reason=reason, proposal='Bỏ qua lượt gọi.')
        for role in work.request.roles
    ]
    suggestion = cc.DecisionOption(label='Mở phạm vi có kiểm soát', effect=_scope_description(project, work, company))
    record.decision.options[0] = suggestion
    record.decision.recommended = suggestion
    if not work.blocking_safety:
        record.decision.options.insert(1, cc.DecisionOption(
            label=_DROP, effect='Đóng các điểm trong câu hỏi và tiếp tục kiểm tra bản hiện tại.',
        ))
    locations = ', '.join(issue['at'] for issue in work.issues)
    record.decision.question = f'{reason} Bác sĩ muốn xử lý các điểm tại {locations} thế nào?'
    write_yaml_atomic(work.output_dir(project) / 'record.yaml', record.model_dump(mode='json', exclude_none=True))
    return record


def _collect(root: Path, project: Path, work: Work, company, invoke) -> cc.ConferenceRecord:
    from healthvideo.agents import AllAgentsExhausted
    from healthvideo.workflows.runner import HARD_RULES

    request = work.request
    folder = work.output_dir(project)
    folder.mkdir(parents=True, exist_ok=True)
    log_dir = holds.path_for(root, request.slug).parent
    positions = []

    def call(kind, role, path, correction=''):
        path.unlink(missing_ok=True)
        prompt = cc.render_prompt(kind, request, positions, output_path=path, role=role)
        return invoke(company.chain(role), prompt + correction + '\n\n## Quy tắc cứng\n'
               + '- Chỉ đọc hồ sơ, ghi đúng tệp đầu ra. Không gọi NCBI hoặc tìm nguồn mới.\n'
               + '\n'.join(f'- {rule}' for rule in HARD_RULES), cwd=root, log_dir=log_dir,
               role=role, slug=request.slug, step=cc.STATION)

    try:
        for role in request.roles:
            path = folder / f'position-{role}.yaml'
            kind = 'critic' if role == request.requester_role else 'owner'
            reason = ''
            for _ in range(2):
                correction = f'\n\nLượt trước chưa có position hợp lệ: {reason}\n' if reason else ''
                try:
                    result = call(kind, role, path, correction)
                    if result.timed_out:
                        raise TimeoutError('Agent hết giờ.')
                    if not result.ok:
                        raise ValueError(f'Agent lỗi ({result.failure_kind or "không nộp kết quả"}).')
                    position = cc.Position.model_validate(read_agent_yaml(path))
                    if position.role != role or position.absent:
                        raise ValueError('Position phải do đúng vai được mời nộp.')
                    positions.append(position)
                    break
                except (TimeoutError, TimeoutExpired):
                    reason = 'Agent hết giờ.'
                except (AllAgentsExhausted, OSError, ValueError, yaml.YAMLError) as exc:
                    reason = f'Agent không nộp position hợp lệ ({type(exc).__name__}).'
            else:
                position = cc.Position(role=role, absent=True, absence_reason=reason,
                                       proposal='Vai vắng mặt sau hai lượt gọi.')
                write_yaml_atomic(path, position.model_dump(mode='json', exclude_unset=True))
                positions.append(position)
        path = folder / 'record.yaml'
        correction = ''
        for _ in range(2):
            call('chair', 'coordinator_senior', path, correction)
            try:
                record = cc.load_record(path, request)
                if record.positions != positions:
                    raise ValueError('Biên bản phải giữ nguyên các ý kiến đã thu thập theo đúng thứ tự.')
                if record.decision.kind == 'drop_issue' and work.blocking_safety:
                    raise ValueError('Issue an toàn cần được giữ mở để bác sĩ xử lý.')
                return record
            except (ValueError, incidents.IncidentError) as exc:
                correction = f'\n\nLỗi kiểm tra biên bản lần trước: {exc}\n'
    except (AllAgentsExhausted, OSError) as exc:
        correction = f'Không gọi được agent hội chẩn: {exc}'
    return _fallback(work, correction.strip())


def _resolve_work(
    root: Path, work: Work, reason: str, *, company: Company | None = None,
    verdict: cc.Decision | None = None, legacy: dict | None = None, retry_existing: bool = False,
) -> auto_resolution.Resolution:
    from healthvideo.workflows import product_review

    project = root / 'projects' / work.request.slug
    stage = {'script_critic': 'script', 'product_critic': 'product', 'art_director': 'visual'}[
        work.request.requester_role
    ]
    layout = resolve_project_layout(project) if (project / 'project.yaml').is_file() else None
    production_state = layout is not None and layout.manifest.state in _PRODUCTION | {
        WorkflowState.NEEDS_PRODUCTION_REVISION,
    }
    # Script edits still require a writable line in the conference contract. Product and
    # visual issues can use scoped production owners when the old capabilities were empty.
    owner_allowed = _can_act(work.request) or (stage != 'script' and production_state)
    fixes = '\n'.join(str(issue.get('fix') or '') for issue in work.issues)
    files = _shared_files(fixes)
    failure = incidents.Incident(
        work.request.revision, 'produce' if stage == 'product' else _STEPS[work.request.requester_role],
        'conference.unresolved',
        incidents.Target(), f"{work.request.conference_id}:{work.latest['round']}",
        'content_quality', reason, tuple(path for path in (str(work.log) if work.log else '',) if path),
    )
    route = None
    if verdict and verdict.kind == 'assign':
        def route():
            _save(root, work, status='ready', decision=verdict.model_dump(mode='json'))
            return verdict.owner_role
    elif (
        layout and not retry_existing and stage == 'product' and not files and (legacy or production_state)
        and work.saved.get('status') not in {'review', 'attempted', 'question_error', 'dev'}
        and all(issue['criterion'] in product_review._VIDEO_VISUAL_CRITERIA for issue in work.issues)
        and _resolve_visual_scenes(layout, work) is not None
    ):
        def route():
            try:
                routed, assignment = _route_product_visual(
                    root, project, work, _resolve_company(company),
                    try_flux=legacy is None and _scope_needs_visual(work, fixes),
                    allow_stale_render=legacy is not None, write_record=True,
                )
            except (ValueError, incidents.IncidentError):
                return None
            return assignment.owner_role if routed and assignment else None

    routed_by_conference = False

    def try_conference_route():
        nonlocal routed_by_conference
        role = route()
        routed_by_conference = bool(role)
        return role

    result = auto_resolution.auto_resolve(
        root, work.request.slug, failure, stage=stage, issues=work.issues,
        route=try_conference_route if route else None, infer_owner=owner_allowed and not files,
        files=files, retry_existing=retry_existing,
    )
    if result.ticket_id:
        _save(root, work, status='dev', ticket_id=result.ticket_id,
              dev_direction=reason, round=work.latest['round'])
    elif result.role and not routed_by_conference:
        _save(root, work, status='auto', round=work.latest['round'])
    from healthvideo.workflows.runner import _leader_guidance_path

    path = _leader_guidance_path(root, work.request.slug)
    if (result.role or result.ticket_id or result.question_id) and (
        path.is_file() and read_yaml(path).get('conference_id') == work.request.conference_id
    ):
        path.unlink(missing_ok=True)
    return result


def retry_process_stop(
    root: Path, layout: ProjectLayout, cid: str, *, retry_existing: bool = False,
) -> auto_resolution.Resolution:
    """Re-run the exact conference issue from the current critic report."""
    slug = layout.project_dir.name
    saved = _saved(root, slug).get(cid, {})
    role = saved.get('requester')
    if saved.get('revision') != layout.manifest.active_revision or role not in _STEPS:
        return auto_resolution.Resolution()
    for requester, log, rounds, location, _ in _review_sources(
        layout, saved={cid: saved}, ignore_state=True,
    ):
        if requester != role:
            continue
        latest = rounds[-1]
        if latest['round'] < saved.get('round', 0):
            break
        issues = {issue['issue_id']: issue for issue in _open_issues(latest, location)
                  if not latest.get('passed') or issue.get('blocking_safety')}
        issue = issues.get(saved.get('issue_id'))
        if issue is None:
            issue = next((issues[row['issue_id']] for row in saved.get('related', [])
                          if row['issue_id'] in issues), None)
        if issue is None:
            break
        roles, locked = _capabilities(_resolve_company(None), layout, role, issue, location)
        request = cc.ConferenceRequest(
            slug=slug, revision=layout.manifest.active_revision, requester_role=role,
            trigger=saved.get('trigger', 'out_of_scope'), issue=_request_issue(issue, location),
            roles=roles, locked=locked,
        )
        related = tuple(issues[row['issue_id']] for row in saved.get('related', [])
                        if row['issue_id'] in issues and row['issue_id'] != issue['issue_id'])
        work = Work(request, issue, latest, log, saved, cc.STATION, 'coordinator_senior', related)
        return _resolve_work(root, work, 'Hội chẩn chuyển issue còn mở sang luồng tự xử lý.',
                             retry_existing=retry_existing)
    return auto_resolution.Resolution()


def _ask(root: Path, work: Work, record: cc.ConferenceRecord, *, company: Company | None = None) -> None:
    _resolve_work(root, work, record.decision.reason or 'Hội chẩn cần xử lý issue còn mở.', company=company)


def _apply_question(root: Path, work: Work, payload: dict, *, company: Company | None = None) -> None:
    _resolve_work(root, work, payload['question'], company=company)


def _owner_targets(project: Path, work: Work) -> tuple[str | None, list[str]]:
    for role, capability in work.request.roles.items():
        position = work.output_dir(project) / f'position-{role}.yaml'
        if role == work.request.requester_role or not position.is_file() or read_yaml(position).get('absent'):
            continue
        if work.request.trigger == 'needs_new_visual' and not capability.can_generate:
            continue
        targets = [target for target in capability.can_edit if not cc._target_is_locked(target, work.request.locked)]
        if targets:
            return role, targets
    return None, []


def _ask_again(
    root: Path, work: Work, question: dict, *, reason: str, allow_text: bool, company: Company | None = None,
) -> None:
    _resolve_work(root, work, reason, company=company, legacy=question)


def _shared_files(direction: str) -> tuple[str, ...]:
    paths = (match.replace('\\', '/').rstrip('.') for match in _SHARED_FILE.findall(direction))
    return tuple(dict.fromkeys(path for path in paths if all(
        part not in {'.', '..'} for part in path.split('/')
    )))


def _selected_direction(question: dict) -> tuple[str, str, tuple[str, ...]]:
    answer = question['answer']
    option = next((row for row in question['options'] if row['id'] == answer.get('option_id')), {})
    label = option.get('label', '')
    action = option.get('action') or cc.option_action(label)
    text = (answer.get('text') or '').strip()
    direction = '\n'.join(filter(None, (label, option.get('detail'), text)))
    # Its detail can explicitly list locked files to preserve.
    files = _shared_files(direction) if action not in {'pause', 'drop_issue', 'request_scope'} else ()
    return action, direction, files


def _handoff_dev(root: Path, work: Work, question: dict, direction: str, files: tuple[str, ...]) -> None:
    slug = work.request.slug
    scope = '; '.join(f"{issue['issue_id']} tại {issue.get('at') or issue.get('line')}"
                      for issue in work.issues)
    evidence = tuple(f"{issue['issue_id']}: {issue['problem']} | {issue['fix']}" for issue in work.issues)
    if not files:
        files = _shared_files('\n'.join(evidence))
    station = 'produce' if work.request.requester_role == 'product_critic' else _STEPS[work.request.requester_role]
    cause = f'Issue {scope}. Hướng bác sĩ chọn ({question["id"]})\n{direction}'
    failure = incidents.Incident(
        work.request.revision, station, DEV_CODE, incidents.Target(file=files[0] if files else None),
        f'{work.request.conference_id}:{question["id"]}', 'code_defect', cause, evidence,
    )
    incidents.record_evidence(root, slug, failure)
    ticket_id = f'{slug}-{failure.key()[:12]}'
    if not (incidents._ticket_directory(root) / f'{ticket_id}.yaml').is_file():
        ticket_id = incidents.open_ticket(root, slug, failure, cause=cause, files=files).stem
    _save(root, work, status='dev', ticket_id=ticket_id, doctor_assignment=question['id'],
          dev_direction=direction, round=work.latest['round'])


def recover_dead_end(root: Path, project: Path, company: Company) -> bool:
    """Migrate both first questions and follow-ups, independently of manifest state."""
    slug = project.name
    question = doctor_questions.open_question(root, slug)
    if not question or question.get('kind') != 'case_conference':
        return False
    cid = question.get('fingerprint')
    layout = resolve_project_layout(project)
    if not cid or question.get('revision') != layout.manifest.active_revision:
        return False
    saved = _saved(root, slug).get(cid, {})
    if saved.get('status') == 'dev' and saved.get('ticket_id'):
        ticket = incidents.read_ticket(root, saved['ticket_id'])
        if ticket:
            doctor_questions.supersede(root, slug, expected_id=question['id'],
                                       reason=f'Đã chuyển câu hỏi hội chẩn cũ sang phiếu {ticket["id"]}.')
            return True
    work = pending(root, layout, company, conference_id=cid, allow_new=True, ignore_state=True)
    if work is None:
        return False
    _resolve_work(root, work, question['question'], company=company, legacy=question)
    doctor_questions.supersede(root, slug, expected_id=question['id'],
                               reason='Chuyển câu hỏi hội chẩn cũ sang luồng tự xử lý.')
    return True


def dev_incident(root: Path, work: Work) -> incidents.Incident | None:
    if work.saved.get('status') != 'dev':
        return None
    ticket = incidents.read_ticket(root, work.saved['ticket_id'])
    return incidents.incident_by_key(root, work.request.slug, ticket['incident_key'])


def _assignment_needs_doctor(
    root: Path, project: Path, work: Work, reason: str, *, company: Company | None = None,
) -> None:
    question_id = work.saved.get('doctor_assignment')
    prior = next((row for row in reversed(doctor_questions.history(root, project.name))
                  if row['id'] == question_id), None) if question_id else None
    if prior:
        reappeared = work.saved.get('scoped_issue') and work.latest['round'] > work.saved['round']
        if reappeared:
            open_ids = {issue['issue_id'] for issue in _open_issues(work.latest, 'at')}
            prior = {**prior, 'context': [item for item in prior['context'] if item['code'] in open_ids]}
        saved_status = work.saved.get('status')
        if saved_status == 'attempted':
            reason = 'Lượt giao sửa trước đó thất bại hoặc chưa áp dụng được thay đổi. Bác sĩ muốn xử lý thế nào?'
        elif reappeared:
            reason = 'Trạm 12 vẫn thấy lỗi sau khi dựng lại. Bác sĩ muốn xử lý thế nào?'
        else:
            reason = 'Lượt sửa chưa được kiểm tra xong. Bác sĩ muốn xử lý thế nào?'
        _ask_again(root, work, prior, reason=reason,
                   allow_text=bool(_owner_targets(project, work)[0]), company=company)
    else:
        _ask(root, work, _fallback(work, reason), company=company)


def _resolve_visual_scenes(
    layout: ProjectLayout, work: Work, text: str = '',
) -> tuple[dict[str, list[str]], list[str], list[dict], dict[str, dict]] | None:
    from healthvideo.workflows import product_review

    board_path = layout.artifact_root / _BOARD
    if not board_path.is_file():
        return None
    try:
        board = read_yaml(board_path)
    except (OSError, ValueError, yaml.YAMLError):
        return None
    if not isinstance(board, dict) or not isinstance(board.get('scenes'), list):
        return None
    scenes_by_id = {
        scene['id']: scene for scene in board.get('scenes', [])
        if isinstance(scene, dict) and 'id' in scene
    }
    locations = []
    for issue in work.issues:
        scenes = _scenes(issue['at'])
        if not scenes and issue.get('edits'):
            scenes = sorted(product_review._allowed_scene_ids([{**issue, 'at': '', 'fixable': True}]))
        locations.append(scenes if scenes and set(scenes) <= scenes_by_id.keys() else [])
    clarification = _scenes(text) if locations.count([]) == 1 else []
    by_scene: dict[str, list[str]] = {}
    close_criteria: list[str] = []
    visual_issues: list[dict] = []
    for issue, scenes in zip(work.issues, locations, strict=True):
        scenes = scenes or clarification
        if not scenes or not set(scenes) <= scenes_by_id.keys():
            return None
        fix = f"{issue['issue_id']}: {issue['fix']}"
        detail = f"{issue['issue_id']} [{issue['criterion']}]: {issue['problem']}\nHướng sửa: {issue['fix']}"
        note = f'{detail}\nÝ kiến bác sĩ: {text}' if text else detail
        note += '\nGiữ nguyên lời đọc, claim và các khóa y khoa.'
        visual_fix = f'{fix}\nÝ kiến bác sĩ: {text}' if text else fix
        for scene in scenes:
            by_scene.setdefault(scene, []).append(note)
            visual_issues.append({**issue, 'at': scene, 'fix': visual_fix})
        close_criteria.append(f"{fix} ({', '.join(scenes)})")
    return by_scene, close_criteria, visual_issues, {s: scenes_by_id[s] for s in by_scene}


def _assign_storyboard_visual(
    root: Path,
    project: Path,
    work: Work,
    company: Company,
    by_scene: dict[str, list[str]],
    close_criteria: list[str],
    target_scenes: dict[str, dict],
    *,
    text: str = '',
    question_id: str | None = None,
    allow_stale_render: bool = False,
    write_record: bool = False,
) -> cc.Decision:
    from healthvideo.workflows import gate_review, product_review, storyboard_parts
    from healthvideo.workflows.produce import _ensure_v2_medical_approval_current

    layout = resolve_project_layout(project)
    revision = layout.artifact_root
    if (revision / product_review.RENDER_MANIFEST).is_file():
        if product_review.rebuild_requested(revision):
            raise ValueError('Bản dựng đang chờ dựng lại.')
        if not allow_stale_render and product_review.render_hash(project) != work.latest['render_sha256']:
            raise ValueError('Bản dựng đã thay đổi kể từ vòng chấm này.')
    has_3d = any(
        sc.get('visual') == 'anatomy_3d' or sc.get('anatomy3d') is not None
        for sc in target_scenes.values()
    )
    has_2d_anatomy = any(
        sc.get('anatomy') is not None or sc.get('visual') in {'anatomy_animation', 'process_animation'}
        for sc in target_scenes.values()
    )
    action = 'Chỉ sửa phần trình bày, hình và shot ở các cảnh được giao. Giữ nguyên lời đọc, claim và các khóa y khoa.'
    if has_3d:
        action += ' Với cảnh anatomy_3d, storyboard_director được chọn/sửa preset và nhãn 3D khớp đúng cấu trúc lời đọc nêu.'
    elif has_2d_anatomy:
        action += ' Với cảnh giải phẫu, storyboard_director được chọn/sửa preset và nhãn khớp đúng cấu trúc lời đọc nêu.'
    if text:
        action += f'\nÝ kiến bác sĩ: {text}'
    illustration_scenes = []
    if _scope_needs_visual(work, text):
        illustration_scenes = [
            sid for sid, scene in target_scenes.items()
            if scene.get('visual') != 'anatomy_3d'
            and any(shot.get('kind') != 'mechanism' and shot.get('component') in {'StoryShot', 'TakeawayCard'}
                   for shot in scene.get('shots') or ())
        ]
        if illustration_scenes:
            action += f'\nCảnh được giao sinh ảnh: {", ".join(illustration_scenes)}. {ILLUSTRATION_BRIEF}'
    with revision_lock(revision):
        if (revision / gate_review.MEDICAL_APPROVAL_ARTIFACT).is_file():
            _ensure_v2_medical_approval_current(revision)
        failure = incidents.Incident(
            work.request.revision,
            _STEPS[work.request.requester_role] if work.request.requester_role != 'product_critic' else '12',
            'r5.presentation',
            incidents.Target(file=_BOARD),
            question_id or work.request.conference_id,
            'content_quality',
        )
        storyboard_parts.invalidate_scene(
            revision,
            failure,
            scene_errors={scene: '\n'.join(notes) for scene, notes in by_scene.items()},
            post_gate=True,
        )
    verdict = cc.Decision(
        kind='assign',
        owner_role=company.scope_role_for_step('storyboard_design').id,
        action=action,
        targets=[f'{_BOARD}:scenes.{scene}' for scene in by_scene],
        close_criteria=close_criteria,
    )
    if write_record:
        positions = [
            cc.Position(
                role=r,
                absent=True,
                absence_reason='Tự động định tuyến về storyboard_director vì không có recipe FLUX riêng.',
                proposal='Chuyển storyboard_director sửa trực tiếp các cảnh được chỉ định.',
            )
            for r in work.request.roles
        ]
        write_yaml_atomic(
            work.output_dir(project) / 'record.yaml',
            {
                'conference_id': work.request.conference_id,
                'positions': [pos.model_dump(mode='json', exclude_none=True) for pos in positions],
                'decision': verdict.model_dump(mode='json', exclude_none=True),
            },
        )
    _save(
        root, work, status='ready', scoped_issue=work.issue, scope_clarification=False,
        round=work.latest['round'], decision=verdict.model_dump(mode='json'),
        illustration_scenes=illustration_scenes,
        **({'doctor_assignment': question_id} if question_id else {}),
    )
    return verdict


def _route_product_visual(
    root: Path,
    project: Path,
    work: Work,
    company: Company,
    *,
    text: str = '',
    question_id: str | None = None,
    try_flux: bool = True,
    allow_stale_render: bool = False,
    write_record: bool = False,
) -> tuple[bool, cc.Decision | None]:
    from healthvideo.workflows import product_review, visual_review

    layout = resolve_project_layout(project)
    revision = layout.artifact_root
    resolved = _resolve_visual_scenes(layout, work, text)
    if resolved is None:
        return False, None
    by_scene, close_criteria, visual_issues, target_scenes = resolved
    if try_flux:
        with product_review._try_product_state_writer(revision) as acquired:
            if not acquired:
                return True, None
            try:
                if (
                    (revision / product_review.RENDER_MANIFEST).is_file()
                    and not allow_stale_render
                    and product_review.render_hash(project) != work.latest['render_sha256']
                ):
                    raise ValueError('Bản dựng đã thay đổi kể từ vòng chấm này.')
                visual_review.reopen_product_visuals(project, work.latest, visual_issues, write=True)
                product_review.reset_cycle_for_rebuild(project, reason=cc.STATION, advance_cycle=False)
            except incidents.IncidentError as exc:
                if exc.incident.code != 'needs_new_visual.unavailable':
                    raise
            else:
                action = 'Kiểm tra hình mới cho đúng cảnh và giữ nguyên ý nghĩa y khoa.'
                if text:
                    action += f'\nÝ kiến bác sĩ: {text}'
                verdict = cc.Decision(
                    kind='assign',
                    owner_role=company.scope_role_for_step('visual_review').id,
                    action=action,
                    targets=[f'{_BOARD}:scenes.{scene}' for scene in by_scene],
                    close_criteria=close_criteria,
                )
                _save(
                    root, work, status='review', scoped_issue=work.issue, scope_clarification=False,
                    round=work.latest['round'], decision=verdict.model_dump(mode='json'),
                    **({'doctor_assignment': question_id} if question_id else {}),
                )
                return True, verdict
    verdict = _assign_storyboard_visual(
        root, project, work, company, by_scene, close_criteria, target_scenes,
        text=text, question_id=question_id, allow_stale_render=allow_stale_render, write_record=write_record,
    )
    return True, verdict


def _apply_answer(
    root: Path, project: Path, work: Work, question: dict, *, company: Company | None = None,
) -> None:
    from healthvideo.workflows.runner import PAUSED_FILE

    answer = question['answer']
    option = next((row for row in question['options'] if row['id'] == answer.get('option_id')), {})
    label = option.get('label', '')
    action = option.get('action') or cc.option_action(label)
    if action == 'pause':
        write_yaml_atomic(holds.path_for(root, work.request.slug).with_name(PAUSED_FILE),
                          {'reason': label, 'question_id': question['id'], 'resume': _PAUSE_DETAIL})
        _save(root, work, status='paused', doctor_assignment=question['id'])
        return
    if action == 'drop_issue' and not work.blocking_safety:
        verdict = cc.Decision(kind='drop_issue', reason=f'Bác sĩ chọn {label} ({question["id"]}).')
        _save(root, work, status='drop', round=work.latest['round'], decision=verdict.model_dump(mode='json'))
        _drop(root, work, verdict, review_round=work.latest['round'])
        return
    _, direction, files = _selected_direction(question)
    if files or action == 'open_dev_ticket':
        _handoff_dev(root, work, question, direction, files)
        return
    text = (answer.get('text') or '').strip()
    clarifying = work.saved.get('scope_clarification') and not option and text
    if work.request.requester_role == 'product_critic' and (action == 'request_scope' or clarifying):
        direction = text if clarifying else f"{label}\n{option.get('detail', '')}"
        visual = (bool(clarifying and work.saved.get('scope_visual'))
                  or _scope_needs_visual(work, direction))
        _apply_request_scope(root, project, work, question, text, visual=visual, company=company)
        return
    owner, targets = _owner_targets(project, work)
    if not text and label != _DIRECTION and action != 'drop_issue':
        text = option.get('detail', '')
    if not text:
        _ask_again(root, work, question, reason='Bác sĩ muốn xử lý điểm này cụ thể thế nào?',
                   allow_text=True, company=company)
    elif not owner:
        from healthvideo.workflows import product_review

        if work.request.requester_role == 'product_critic' and (
            work.request.trigger == 'needs_new_visual'
            or _scope_needs_visual(work, text)
            or all(issue.get('criterion') in product_review._VIDEO_VISUAL_CRITERIA for issue in work.issues)
        ):
            try:
                routed, _ = _route_product_visual(
                    root, project, work, _resolve_company(company),
                    text=text, question_id=question['id'], try_flux=_scope_needs_visual(work, text),
                )
            except (OSError, ValueError, incidents.IncidentError, yaml.YAMLError):
                routed = False
            if routed:
                return
        _ask_again(root, work, question,
                   reason='Chưa có vai phù hợp để thực hiện hướng này. Bác sĩ chọn phương án nào?',
                   allow_text=False, company=company)
    else:
        verdict = cc.Decision(kind='assign', owner_role=owner, action=text, targets=targets, close_criteria=[text])
        _save(root, work, status='ready', round=work.latest['round'], decision=verdict.model_dump(mode='json'),
              doctor_assignment=question['id'])


def _apply_request_scope(
    root: Path, project: Path, work: Work, question: dict, text: str, *, visual: bool,
    company: Company | None = None,
) -> None:
    from healthvideo.workflows import product_review

    layout = resolve_project_layout(project)
    if (layout.manifest.state not in _PRODUCTION
            or work.latest['round'] != work.saved.get('round', work.latest['round'])):
        _ask_again(root, work, question,
                   reason='Cần xác nhận cảnh và đích sửa trên bản dựng hiện hành.',
                   allow_text=False, company=company)
        return

    resolved_company = _resolve_company(company)
    if visual:
        try:
            routed, _ = _route_product_visual(
                root, project, work, resolved_company,
                text=text, question_id=question['id'], try_flux=True,
            )
        except (OSError, ValueError, incidents.IncidentError, yaml.YAMLError) as exc:
            _save(root, work, scope_clarification=True, scope_visual=visual)
            _ask_again(root, work, question, reason=f'Chưa mở được phạm vi sửa. {exc}',
                       allow_text=True, company=company)
            return
        if not routed:
            _save(root, work, scope_clarification=True, scope_visual=visual)
            _ask_again(
                root, work, question,
                reason='Bác sĩ vui lòng chỉ rõ ID cảnh và đích cần sửa trong storyboard hoặc hình cần sinh.',
                allow_text=True, company=company,
            )
        return

    resolved = _resolve_visual_scenes(layout, work, text)
    prefix = _revision_prefix(layout) + '/'
    non_storyboard = any(
        issue['criterion'] not in product_review._VIDEO_VISUAL_CRITERIA
        or (issue.get('edits') and _product_edits(layout, issue).keys() != {prefix + _BOARD})
        for issue in work.issues
    )
    if resolved is None or non_storyboard:
        _save(root, work, scope_clarification=True, scope_visual=visual)
        _ask_again(
            root, work, question,
            reason='Bác sĩ vui lòng chỉ rõ ID cảnh và đích cần sửa trong storyboard hoặc hình cần sinh.',
            allow_text=True, company=company,
        )
        return
    by_scene, close_criteria, _, target_scenes = resolved
    try:
        if (
            product_review.render_hash(project) != work.latest['render_sha256']
            or product_review.render_is_stale(project)
        ):
            raise ValueError('Bản dựng đã thay đổi kể từ vòng chấm này.')
        _assign_storyboard_visual(
            root, project, work, resolved_company,
            by_scene, close_criteria, target_scenes,
            text=text, question_id=question['id'], allow_stale_render=False,
        )
    except (OSError, ValueError, incidents.IncidentError, yaml.YAMLError) as exc:
        _save(root, work, scope_clarification=True, scope_visual=visual)
        _ask_again(root, work, question, reason=f'Chưa mở được phạm vi sửa. {exc}',
                   allow_text=True, company=company)


def _drop(root: Path, work: Work, verdict: cc.Decision, *, review_round: int | None = None) -> None:
    if work.log:
        log = read_yaml(work.log)
        latest = log['rounds'][-1]
        if review_round is None:
            review_round = work.saved.get('round', work.latest['round'])
        if latest['round'] == review_round:
            ids = {issue['issue_id'] for issue in work.issues}
            location = 'line' if work.request.requester_role == 'script_critic' else 'at'
            current = [(scoped_review.identify(item, location)['issue_id'], item) for item in latest['issues']]
            if work.saved.get('scoped_issue'):
                ids &= {iid for iid, _ in current}
            ids -= {iid for iid, item in current if item.get('blocking_safety')}
            latest['issues'] = [item for iid, item in current if iid not in ids]
            dropped = latest.setdefault('conference_dropped', [])
            already_dropped = {item['issue']['issue_id'] for item in dropped}
            for issue in work.issues:
                iid = issue['issue_id']
                if iid in ids:
                    latest.setdefault('issue_statuses', {})[iid] = 'resolved'
                    if iid not in already_dropped:
                        dropped.append({'conference_id': work.request.conference_id,
                                        'issue': issue, 'reason': verdict.reason})
            write_yaml_atomic(work.log, log)
    _save(root, work, status='dropped', location=work.request.issue.at, criterion=work.request.issue.criterion)


def _generate(
    root: Path, project: Path, work: Work, verdict: cc.Decision, company: Company | None = None,
) -> None:
    from healthvideo.workflows import product_review, visual_review

    _save(root, work, status='attempted')
    try:
        visual_review.reopen_product_visuals(
            project, work.latest, [{**issue, 'fix': _assignment_brief(verdict)} for issue in work.issues],
            write=True, targets=set(verdict.targets),
        )
        product_review.reset_cycle_for_rebuild(project, reason=cc.STATION, advance_cycle=False)
    except incidents.IncidentError as exc:
        if exc.incident.code == 'needs_new_visual.unavailable':
            try:
                routed, routed_verdict = _route_product_visual(
                    root, project, work, _resolve_company(company),
                    try_flux=False, question_id=work.saved.get('doctor_assignment'),
                )
            except (OSError, ValueError, incidents.IncidentError, yaml.YAMLError):
                routed, routed_verdict = False, None
            if routed and routed_verdict is not None:
                return
        _assignment_needs_doctor(root, project, work, str(exc), company=company)
    except (OSError, ValueError) as exc:
        _assignment_needs_doctor(root, project, work, str(exc), company=company)
    else:
        finish_assignment(root, work)


def run(root: Path, project: Path, work: Work, company, invoke) -> None:
    if work.step == cc.STATION:
        with holds.edit(holds.path_for(root, project.name)) as ledger:
            rows = ledger.setdefault('conferences', {})
            if work.request.conference_id in rows:
                return
            rows[work.request.conference_id] = {
                'status': 'interrupted', 'round': work.latest['round'], 'trigger': work.request.trigger,
                'revision': work.request.revision, 'requester': work.request.requester_role,
                'issue_id': work.request.issue.issue_id, 'related': list(work.related),
            }
        if work.request.requester_role == 'product_critic' and not _can_act(work.request):
            if work.request.trigger == 'needs_new_visual' or _scope_needs_visual(work, ''):
                try:
                    routed, verdict = _route_product_visual(
                        root, project, work, company, try_flux=True, write_record=True,
                    )
                except (OSError, ValueError, incidents.IncidentError, yaml.YAMLError):
                    routed, verdict = False, None
                if routed:
                    if verdict is not None:
                        _activity(
                            root, work,
                            f'Hội chẩn quyết định giao {verdict.owner_role} sửa cho issue {work.request.issue.issue_id}.',
                        )
                    return
            record = _scope_record(project, work, company)
            _activity(root, work, 'Bỏ qua lượt gọi hội chẩn vì các vai chưa có quyền xử lý issue.')
        else:
            _activity(root, work, f'Họp hội chẩn issue {work.request.issue.issue_id} tại {work.request.issue.at}.')
            record = _collect(root, project, work, company, invoke)
        verdict = record.decision
        if verdict.kind == 'assign':
            stage = {'script_critic': 'script', 'product_critic': 'product', 'art_director': 'visual'}[
                work.request.requester_role
            ]
            if review_budget.review_budget_status(resolve_project_layout(project).artifact_root, stage)['exhausted']:
                _resolve_work(root, work, verdict.reason or 'Cần lượt chấm sau khi sửa.',
                              company=company, verdict=verdict)
            else:
                _save(root, work, status='ready', decision=verdict.model_dump(mode='json'))
                _activity(root, work, f'Hội chẩn giao {verdict.owner_role} sửa issue {work.request.issue.issue_id}.')
        else:
            _ask(root, work, record, company=company)
    elif (work.saved['status'] == 'ready' and work.request.trigger == 'needs_new_visual'
          and work.role == company.scope_role_for_step('visual_review').id):
        _generate(root, project, work, cc.Decision.model_validate(work.saved['decision']), company=company)
    elif work.saved['status'] == 'drop':
        _resolve_work(root, work, 'Cần chấm lại issue còn mở.', company=company)
    elif work.saved['status'] == 'question':
        _apply_question(root, work, work.saved['question'], company=company)
    elif work.saved['status'] == 'paused':
        _assignment_needs_doctor(root, project, work, 'Dự án đã tiếp tục.', company=company)
    elif work.saved['status'] == 'interrupted' and _resume_question(root, project, work, company):
        return
    elif work.saved['status'] == 'answered':
        answer = doctor_questions.answered_for_fingerprint(root, project.name, work.request.conference_id)
        if answer:
            _apply_answer(root, project, work, answer, company=company)
        else:
            _ask(root, work, _fallback(work, 'Cần xác nhận lại hướng xử lý của bác sĩ.'), company=company)
    else:
        saved_status = work.saved.get('status')
        if saved_status == 'interrupted':
            reason = 'Hội chẩn bị gián đoạn trước khi có quyết định.'
        elif saved_status == 'attempted':
            reason = 'Lượt giao sửa trước đó thất bại hoặc chưa áp dụng được bản sửa.'
        elif saved_status == 'ready':
            reason = 'Hội chẩn đã giao sửa nhưng lượt sửa chưa được thực thi.'
        elif work.latest.get('round', 0) <= work.saved.get('round', 0):
            reason = 'Đã giao sửa nhưng chưa có lượt dựng lại và chấm lại mới.'
        else:
            reason = 'Issue vẫn mở sau khi đã sửa và chấm lại.'
        _activity(root, work, f'Hội chẩn chuyển issue {work.request.issue.issue_id} sang luồng tự xử lý. {reason}')
        _assignment_needs_doctor(root, project, work, reason, company=company)


def _resume_question(root: Path, project: Path, work: Work, company: Company) -> bool:
    saved = work.saved.get('decision') or {}
    try:
        record = cc.load_record(work.output_dir(project) / 'record.yaml', work.request)
    except incidents.IncidentError:
        if saved.get('kind') == 'ask_doctor':
            record = _fallback(work, saved.get('reason') or '')
            record.decision = cc.Decision.model_validate(saved)
        elif work.request.requester_role == 'product_critic' and not _can_act(work.request):
            record = _scope_record(project, work, company)
        else:
            return False
    if record.decision.kind != 'ask_doctor':
        return False
    _ask(root, work, record, company=company)
    return True


def _assignment_brief(verdict: cc.Decision) -> str:
    return (f'{verdict.action}\nĐích sửa: {", ".join(verdict.targets)}\nTiêu chí đóng:\n'
            + '\n'.join(f'- {item}' for item in verdict.close_criteria))


def begin_assignment(root: Path, project: Path, work: Work) -> dict:
    from healthvideo.workflows import guidance
    from healthvideo.workflows.runner import _leader_guidance_path

    verdict = cc.Decision.model_validate(work.saved['decision'])
    target_file, target_field = cc._split_target_locator(verdict.targets[0])
    target_scene = _SCENE.fullmatch(_locator(verdict.targets[0]))
    guide = {
        'guidance_version': guidance.VERSION, 'revision': work.request.revision, 'step': work.step,
        'role': verdict.owner_role, 'source': cc.STATION, 'conference_id': work.request.conference_id,
        'brief': _assignment_brief(verdict), 'targets': verdict.targets, 'close_criteria': verdict.close_criteria,
        'target': {'file': target_file, 'field': target_field,
                   'scene': target_scene[1] if target_scene else None},
        'scenes': [match[1] for target in verdict.targets if (match := _SCENE.fullmatch(_locator(target)))],
    }
    if work.step == 'revise_product':
        guide['edits'] = {}
        if work.saved.get('illustration_scenes'):
            guide['illustration_scenes'] = work.saved['illustration_scenes']
        if verdict.owner_role in {'storyboard_director', 'editor'} and (
            guide['scenes'] or target_file == _BOARD
        ):
            from healthvideo.workflows import storyboard_design
            from healthvideo.workflows.gate_review import is_presentation_warning

            layout = resolve_project_layout(project)
            r5_findings = [
                row for row in storyboard_design.r5_contract_findings(layout.artifact_root)
                if not is_presentation_warning(row.get('rule'))
            ]
            if r5_findings:
                r5_scenes = storyboard_design.r5_contract_scenes(r5_findings)
                guide['scenes'] = sorted(set(guide['scenes']) | set(r5_scenes))
                summary = storyboard_design.format_r5_contract_findings(
                    r5_findings, revision_root=layout.artifact_root,
                )
                if summary:
                    guide['brief'] += f'\nLỗi hợp đồng R5 đang chặn bước dựng:\n{summary}'
                if verdict.owner_role == 'storyboard_director' and not guide.get('illustration_scenes'):
                    d1_inv = storyboard_design.d1_illustration_inventory(layout.artifact_root, r5_findings)
                    if d1_inv and d1_inv.get('needed_scenes'):
                        guide['illustration_scenes'] = list(d1_inv['needed_scenes'])
    if work.step == 'revise_product' and not work.saved.get('scoped_issue'):
        layout = resolve_project_layout(project)
        prefix = _revision_prefix(layout)
        selected = {_locator(target) for target in verdict.targets}
        edits: dict[str, list[dict]] = {}
        for issue in work.issues:
            for path, scopes in _product_edits(layout, issue).items():
                if path.removeprefix(prefix + '/') in selected:
                    edits.setdefault(path, []).extend(scope for scope in scopes if scope not in edits[path])
        guide['edits'] = edits
    _save(root, work, status='attempted')
    write_yaml_atomic(_leader_guidance_path(root, project.name), guide)
    return guide


def finish_assignment(root: Path, work: Work) -> None:
    _save(root, work, status='review')


def review_note(work: Work) -> str:
    issue_ids = ', '.join(issue['issue_id'] for issue in work.issues)
    if work.saved.get('status') == 'dev':
        return (f'Chấm lại issue {issue_ids} theo bản hiện hành sau phiếu {work.saved["ticket_id"]}. '
                f'Phạm vi phiếu: {work.saved["dev_direction"]}')
    if work.saved.get('status') == 'dropped':
        return (f'Issue {issue_ids} đã đóng qua hội chẩn. Giữ trạng thái resolved '
                'và chấm lại tiêu chí theo bằng chứng hiện hành. Vẫn báo lỗi an toàn nếu có.')
    verdict = cc.Decision.model_validate(work.saved['decision'])
    return f'Kiểm tra lại issue {issue_ids}. {_assignment_brief(verdict)}'


def visual_closure_notes(root: Path, project: Path, revision: str) -> str:
    rows = [row for row in _saved(root, project.name).values()
            if row['revision'] == revision and row['requester'] == 'art_director' and row['status'] == 'dropped']
    if not rows:
        return ''
    recent = rows[-5:]
    return ('Hội chẩn đã đóng các issue dưới đây. Không lặp lại cùng nhận xét trên cùng bằng chứng. '
            'Vẫn phải kiểm hình hiện hành và báo lỗi an toàn.\n'
            + '\n'.join(f"- {row['location']} ({row['criterion']}): {row['decision']['reason']}" for row in recent))


def check_script_assignment(guide: dict, before: bytes, after: bytes) -> None:
    scoped_review.check_script(before, after, {match[1] for target in guide['targets']
                                               if (match := _LINE.fullmatch(_locator(target)))})


def check_product_assignment(guide: dict, board: str, before: dict[str, bytes], after: dict[str, bytes]) -> None:
    from healthvideo.workflows import product_review

    edits = guide['edits']
    allowed = set(edits)
    if guide['scenes']:
        allowed.add(board)
    illustrations = set(guide.get('illustration_scenes') or ())
    manifest = board.removesuffix(_BOARD) + _ASSET_MANIFEST
    if illustrations or guide['scenes']:
        allowed.add(manifest)
    changed = {key for key in before.keys() | after.keys() if before.get(key) != after.get(key)}
    target = incidents.Target(**guide.get('target', {}))
    if not changed:
        raise incidents.validation_error(
            'revise_product', 'scope.no_change', target, 'Lượt sửa chưa thay đổi đích ghi trong biên bản.',
        )
    try:
        outside = sorted(changed - allowed)
        if outside:
            raise ValueError('Việc giao qua hội chẩn cần sửa đúng đích đã ghi trong biên bản. '
                             f'Tệp ngoài đích: {", ".join(outside)}.')
        if illustrations:
            _check_new_scene_illustrations(guide, illustrations, board, manifest, before, after)
        for path in sorted(changed):
            if path not in before or path not in after:
                raise ValueError(f'Không được thêm hoặc xóa đích đã giao {path}.')
            if path == board and guide['scenes']:
                scoped_review.check_nodes(before[path], after[path], set(guide['scenes']), 'scenes')
            if path == manifest and not illustrations and guide['scenes']:
                old_manifest = AssetManifest.model_validate(yaml.safe_load(before[manifest]))
                new_manifest = AssetManifest.model_validate(yaml.safe_load(after[manifest]))
                before_sb = yaml.safe_load(before[board]) if board in before else {}
                after_sb = yaml.safe_load(after[board]) if board in after else {}
                product_review._verify_asset_manifest_scene_scope(
                    old_manifest, new_manifest, before_sb, after_sb, set(guide['scenes']),
                )
            if path in edits:
                scoped_review.check_edits({path: before[path]}, {path: after[path]}, edits[path])
    except (ValueError, TypeError, KeyError, AttributeError, yaml.YAMLError) as exc:
        raise incidents.validation_error('revise_product', 'scope.locked', target, str(exc)) from exc


def _check_new_scene_illustrations(
    guide: dict, assigned: set[str], board: str, manifest: str,
    before: dict[str, bytes], after: dict[str, bytes],
) -> None:
    if not assigned <= set(guide['scenes']) or not all(path in before and path in after for path in (board, manifest)):
        raise ValueError('Cần storyboard và manifest hiện hành trong phạm vi giao sinh ảnh.')
    try:
        old = yaml.safe_load(before[manifest])
        new = yaml.safe_load(after[manifest])
        old_manifest = AssetManifest.model_validate(old)
        new_manifest = AssetManifest.model_validate(new)
        count = len(old_manifest.assets)
        if old.get('assets', []) != new.get('assets', [])[:count]:
            raise ValueError('Chỉ được thêm recipe mới, giữ nguyên các mục manifest hiện hành.')
        scenes = yaml.safe_load(after[board])['scenes']
    except (TypeError, KeyError, yaml.YAMLError) as exc:
        raise ValueError('Storyboard hoặc manifest của lượt sinh ảnh không hợp lệ.') from exc
    new_assets = new_manifest.assets[count:]
    locations = set()
    for asset in new_assets:
        if (asset.kind is not AssetKind.ILLUSTRATION or asset.sha256 is not None
                or asset.revision != guide['revision'] or asset.storyboard_role != 'whiteboard'):
            raise ValueError(f'Chỉ được thêm recipe FLUX đời thường của revision hiện hành: {asset.path}')
        referenced = set()
        for scene in scenes:
            refs = [ref for ref in scene.get('visual_assets') or () if ref['path'] == asset.path]
            shots = [shot for shot in scene.get('shots') or () if asset.path in shot.get('asset_paths', ())]
            if not (refs or shots):
                continue
            if (scene['id'] not in assigned or not refs or not shots
                    or any(ref['role'] != 'whiteboard' for ref in refs)
                    or any(shot['kind'] == 'mechanism' or shot['component'] not in {'StoryShot', 'TakeawayCard'}
                           for shot in shots)
                    or any(row.get('asset_path') == asset.path for field in ('labels', 'annotations')
                           for row in scene.get(field) or ())):
                raise ValueError(f'Recipe FLUX phải gắn với shot đời thường trong cảnh được giao: {asset.path}')
            referenced.add(scene['id'])
        if len(referenced) != 1:
            raise ValueError(f'Mỗi recipe FLUX mới phải thuộc đúng một cảnh được giao: {asset.path}')
        locations.update(referenced)
    if locations != assigned:
        raise ValueError(f'Thiếu recipe FLUX mới cho cảnh {", ".join(sorted(assigned - locations))}.')


def _locator(target: str) -> str:
    file, field = cc._split_target_locator(target)
    return f'{file}:{field}' if field else file
