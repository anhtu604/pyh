"""Route reviewed issues and execute a single bounded case conference."""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from subprocess import TimeoutExpired

import yaml

from healthvideo.company import FIXER_ROLE, Company
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.storage.files import read_agent_yaml, read_yaml, write_yaml_atomic
from healthvideo.storage.project_layout import ProjectLayout, resolve_project_layout
from healthvideo.workflows import case_conference as cc
from healthvideo.workflows import doctor_questions, holds, incidents, scoped_review

_SCRIPT = 'script/script.yaml'
_BOARD = 'storyboard/storyboard.yaml'
_LINE = re.compile(r'script/script\.yaml:lines\.([A-Za-z0-9_-]+)')
_SCENE = re.compile(r'storyboard/storyboard\.yaml:scenes\.([A-Za-z0-9_-]+)')
_STEPS = {'script_critic': 'script_review', 'product_critic': 'product_review', 'art_director': 'visual_review'}
_PRODUCTION = {WorkflowState.MEDICALLY_APPROVED, WorkflowState.PRODUCTION_IN_PROGRESS}


@dataclass(frozen=True)
class Work:
    request: cc.ConferenceRequest
    issue: dict
    latest: dict
    log: Path | None
    saved: dict
    step: str
    role: str

    def output_dir(self, project: Path) -> Path:
        return project / 'revisions' / self.request.revision / 'reviews/conferences' / self.request.conference_id


def _saved(root: Path, slug: str) -> dict:
    return holds.read(holds.path_for(root, slug), 'conferences') or {}


def _save(root: Path, work: Work, **changes) -> None:
    with holds.edit(holds.path_for(root, work.request.slug)) as ledger:
        record = ledger.setdefault('conferences', {}).setdefault(work.request.conference_id, {})
        record.update(revision=work.request.revision, requester=work.request.requester_role,
                      issue_id=work.request.issue.issue_id, **changes)


def _review_sources(layout: ProjectLayout) -> Iterator[tuple[str, Path | None, list[dict], str, bool]]:
    from healthvideo.workflows import product_review, script_review, visual_review
    from healthvideo.workflows.external_revision import is_external

    project, rev = layout.project_dir, layout.artifact_root
    if is_external(rev):
        return
    if layout.manifest.state == WorkflowState.DRAFT_READY:
        log = script_review._log(rev)
        start = max(int(log.get('submitted', 0)), int(log.get('guidance_start', 0)))
        rounds = log.get('rounds', [])[start:]
        if rounds and (rev / _SCRIPT).is_file():
            yield ('script_critic', rev / script_review.LOG, rounds, 'line',
                   rounds[-1].get('script_sha256') == script_review.script_hash(project))
    if layout.manifest.state in _PRODUCTION:
        rounds = product_review._cycle(rev)
        if rounds:
            current = (rev / product_review.PENDING).is_file() and not product_review.render_is_stale(project)
            yield ('product_critic', rev / product_review.LOG, rounds, 'at',
                   current and rounds[-1].get('render_sha256') == product_review.render_hash(project))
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
            paths = [asset['path'] for asset in assets
                     if len(asset.get('scenes', [])) == 1 and asset['scenes'][0] in scenes
                     and not asset.get('locked')]
            if issue.get('kind') == 'needs_new_visual':
                roles[generator] = cc.RoleCapability(can_edit=paths, can_generate=bool(paths))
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


def pending(
    root: Path, layout: ProjectLayout, company: Company, *, has_hold: bool = False, allow_new: bool = True,
    conference_id: str | None = None,
) -> Work | None:
    slug, revision = layout.project_dir.name, layout.manifest.active_revision
    saved = _saved(root, slug)
    for role, log, rounds, location, current in _review_sources(layout):
        latest = rounds[-1]
        issues = _open_issues(latest, location)
        for item in latest.get('conference_dropped', []):
            issue = item['issue']
            if saved.get(item['conference_id'], {}).get('round') == latest['round']:
                issues.append(issue)
        for issue in issues:
            iid = issue['issue_id']
            cid = cc.conference_id_for(slug, revision, iid)
            if conference_id and cid != conference_id:
                continue
            previous = saved.get(cid, {})
            if not (previous or allow_new):
                continue
            status = previous.get('status')
            stage = _STEPS[role]
            step, dispatch_role = cc.STATION, 'coordinator_senior'
            if status == 'ready':
                dispatch_role = previous['decision']['owner_role']
                step = 'draft' if role == 'script_critic' else 'revise_product'
                if previous['trigger'] == 'needs_new_visual':
                    step = 'conference_followup'
                if latest['round'] > previous['round'] and current:
                    step, dispatch_role = 'conference_followup', 'coordinator_senior'
                elif not current:
                    continue
            elif status in {'interrupted', 'attempted', 'question'}:
                step = 'conference_followup'
            elif status == 'review':
                if latest['round'] <= previous['round'] and not has_hold:
                    if role == 'product_critic' and not _product_ready(layout):
                        continue  # normal render/visual pipeline, then the next product round
                    step, dispatch_role = stage, role
                elif latest['round'] > previous['round'] and not current:
                    continue
                else:
                    step = 'conference_followup'
            elif status == 'answered':
                if latest['round'] > previous['round'] or has_hold:
                    step = 'conference_unresolved'
                elif role != 'product_critic' or _product_ready(layout):
                    step, dispatch_role = stage, role
                else:
                    continue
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
            if status == 'ready':
                assignment = cc.Decision.model_validate(previous['decision'])
                if any(cc._target_is_locked(target, locked) or not cc._target_matches_can_edit(
                    target, roles.get(assignment.owner_role, cc.RoleCapability()).can_edit,
                ) for target in assignment.targets):
                    step, dispatch_role = 'conference_followup', 'coordinator_senior'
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
            request = cc.ConferenceRequest(
                slug=slug, revision=revision, requester_role=role, trigger=trigger, roles=roles, locked=locked,
                issue=cc.ConferenceIssue(issue_id=iid, at=issue[location], criterion=issue['criterion'],
                                         problem=issue['problem'], requested_fix=issue['fix']),
                history=history,
            )
            return Work(request, issue, latest, log, previous, step, dispatch_role)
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
                cc.DecisionOption(label='Chỉ định hướng xử lý',
                                  effect='Ghi hướng xử lý ở ô ý kiến để kiểm định lại đúng điểm này.'),
                cc.DecisionOption(label='Tạm dừng dự án',
                                  effect='Giữ bản hiện tại để bác sĩ xem và quyết định bước tiếp theo.'),
            ],
        ),
    )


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
                if record.decision.kind == 'drop_issue' and work.issue.get('blocking_safety'):
                    raise ValueError('Issue an toàn cần được giữ mở để bác sĩ xử lý.')
                return record
            except (ValueError, incidents.IncidentError) as exc:
                correction = f'\n\nLỗi kiểm tra biên bản lần trước: {exc}\n'
    except (AllAgentsExhausted, OSError) as exc:
        correction = f'Không gọi được agent hội chẩn: {exc}'
    return _fallback(work, correction.strip())


def _ask(root: Path, project: Path, work: Work, record: cc.ConferenceRecord) -> None:
    from healthvideo.workflows.runner import _leader_guidance_path

    path = _leader_guidance_path(root, project.name)
    if path.is_file() and read_yaml(path).get('conference_id') == work.request.conference_id:
        path.unlink(missing_ok=True)
    payload = cc.to_doctor_question(work.request, record)
    _save(root, work, status='question', question=payload, escalation_reason=record.decision.reason)
    _apply_question(root, work, payload)


def _apply_question(root: Path, work: Work, payload: dict) -> None:
    from healthvideo.workflows.runner import PAUSED_FILE

    question = doctor_questions.ask(root, **payload)
    if question.get('status') == 'answered':
        answer = question.get('answer') or {}
        option = next((row for row in payload['options'] if row['id'] == answer.get('option_id')), {})
        if option.get('label') == 'Tạm dừng dự án':
            write_yaml_atomic(holds.path_for(root, work.request.slug).with_name(PAUSED_FILE),
                              {'reason': option['label'], 'question_id': question['id']})
        _save(root, work, status='answered', round=work.latest['round'],
              answer=' '.join(str(value) for value in (option.get('label'), option.get('detail'),
                                                       answer.get('text')) if value))
    elif question.get('status') != 'open':
        _save(root, work, status='answered', round=-1, answer='Không mở được câu hỏi hội chẩn.')


def _drop(root: Path, work: Work, verdict: cc.Decision) -> None:
    if work.log:
        log = read_yaml(work.log)
        latest = log['rounds'][-1]
        iid, cid = work.request.issue.issue_id, work.request.conference_id
        latest['issues'] = [item for item in latest['issues'] if scoped_review.identify(
            item, 'line' if work.request.requester_role == 'script_critic' else 'at')['issue_id'] != iid]
        latest.setdefault('issue_statuses', {})[iid] = 'resolved'
        dropped = latest.setdefault('conference_dropped', [])
        if not any(item['conference_id'] == cid for item in dropped):
            dropped.append({'conference_id': cid, 'issue': work.issue, 'reason': verdict.reason})
        write_yaml_atomic(work.log, log)
    _save(root, work, status='dropped', location=work.request.issue.at, criterion=work.request.issue.criterion)


def _generate(root: Path, project: Path, work: Work, verdict: cc.Decision) -> None:
    from healthvideo.workflows import product_review, visual_review

    _save(root, work, status='attempted')
    try:
        visual_review.reopen_product_visuals(
            project, work.latest, [{**work.issue, 'fix': _assignment_brief(verdict)}],
            write=True, targets=set(verdict.targets),
        )
        product_review.reset_cycle_for_rebuild(project, reason=cc.STATION, advance_cycle=False)
    except (OSError, ValueError, incidents.IncidentError) as exc:
        _ask(root, project, work, _fallback(work, str(exc)))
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
                'issue_id': work.request.issue.issue_id,
            }
        _activity(root, work, f'Họp hội chẩn issue {work.request.issue.issue_id} tại {work.request.issue.at}.')
        record = _collect(root, project, work, company, invoke)
        verdict = record.decision
        _save(root, work, decision=verdict.model_dump(mode='json'))
        label = {'assign': f'giao {verdict.owner_role} sửa', 'ask_doctor': 'hỏi bác sĩ',
                 'drop_issue': 'đóng issue'}[verdict.kind]
        _activity(root, work, f'Hội chẩn quyết định {label} cho issue {work.request.issue.issue_id}.')
        if verdict.kind == 'assign':
            _save(root, work, status='ready')
        elif verdict.kind == 'drop_issue':
            _save(root, work, status='drop')
            _drop(root, work, verdict)
        else:
            _ask(root, project, work, record)
    elif (work.saved['status'] == 'ready' and work.request.trigger == 'needs_new_visual'
          and work.role != 'coordinator_senior'):
        _generate(root, project, work, cc.Decision.model_validate(work.saved['decision']))
    elif work.saved['status'] == 'drop':
        _drop(root, work, cc.Decision.model_validate(work.saved['decision']))
    elif work.saved['status'] == 'question':
        _apply_question(root, work, work.saved['question'])
    else:
        reason = ('Issue vẫn mở sau khi giao sửa.' if work.saved['status'] != 'interrupted'
                  else 'Hội chẩn bị gián đoạn trước khi có quyết định.')
        _activity(root, work, f'Hội chẩn chuyển issue {work.request.issue.issue_id} cho bác sĩ. {reason}')
        _ask(root, project, work, _fallback(work, reason))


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
        layout = resolve_project_layout(project)
        prefix = _revision_prefix(layout)
        selected = {_locator(target) for target in verdict.targets}
        guide['edits'] = {
            path: scopes for path, scopes in _product_edits(layout, work.issue).items()
            if path.removeprefix(prefix + '/') in selected
        }
    _save(root, work, status='attempted')
    write_yaml_atomic(_leader_guidance_path(root, project.name), guide)
    return guide


def finish_assignment(root: Path, work: Work) -> None:
    _save(root, work, status='review')


def review_note(work: Work) -> str:
    if work.saved.get('status') == 'dropped':
        return (f'Issue {work.request.issue.issue_id} đã đóng qua hội chẩn. Giữ trạng thái resolved '
                'và chấm lại tiêu chí theo bằng chứng hiện hành. Vẫn báo lỗi an toàn nếu có.')
    if work.saved.get('status') == 'answered':
        return f'Ý kiến bác sĩ cho issue {work.request.issue.issue_id}: {work.saved["answer"]}'
    verdict = cc.Decision.model_validate(work.saved['decision'])
    return f'Kiểm tra lại issue {work.request.issue.issue_id}. {_assignment_brief(verdict)}'


def visual_closure_notes(root: Path, project: Path, revision: str) -> str:
    rows = [row for row in _saved(root, project.name).values()
            if row['revision'] == revision and row['requester'] == 'art_director' and row['status'] == 'dropped']
    if not rows:
        return ''
    return ('Hội chẩn đã đóng các issue dưới đây. Không lặp lại cùng nhận xét trên cùng bằng chứng. '
            'Vẫn phải kiểm hình hiện hành và báo lỗi an toàn.\n'
            + '\n'.join(f"- {row['location']} ({row['criterion']}): {row['decision']['reason']}" for row in rows))


def check_script_assignment(guide: dict, before: bytes, after: bytes) -> None:
    scoped_review.check_script(before, after, {match[1] for target in guide['targets']
                                               if (match := _LINE.fullmatch(_locator(target)))})


def check_product_assignment(guide: dict, board: str, before: dict[str, bytes], after: dict[str, bytes]) -> None:
    edits = guide['edits']
    allowed = set(edits)
    if guide['scenes']:
        allowed.add(board)
    changed = {key for key in before.keys() | after.keys() if before.get(key) != after.get(key)}
    if not changed or not changed <= allowed:
        raise ValueError('Việc giao qua hội chẩn cần sửa đúng đích đã ghi trong biên bản.')
    if board in changed:
        scoped_review.check_nodes(before[board], after[board], set(guide['scenes']), 'scenes')
    for path in changed - {board}:
        if path not in before or path not in after:
            raise ValueError(f'Không được thêm hoặc xóa đích đã giao {path}.')
        scoped_review.check_edits({path: before[path]}, {path: after[path]}, edits[path])


def _locator(target: str) -> str:
    file, field = cc._split_target_locator(target)
    return f'{file}:{field}' if field else file
