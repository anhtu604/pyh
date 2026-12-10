"""Doctor question gate outside medical/video approvals; never touches PINs or approvals."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import wraps
from pathlib import Path
from types import MappingProxyType
from typing import Any
from uuid import uuid4

import yaml

from healthvideo.storage.files import canonical_json_hash, read_yaml, write_yaml_atomic
from healthvideo.storage.revision_lock import revision_lock
from healthvideo.workflows import holds, incidents

QUESTION_FILE = 'doctor-question.yaml'
HISTORY_FILE = 'doctor-questions-history.yaml'
MAX_SUMMARY_CHARS = 200
MAX_FREE_TEXT_CHARS = 4000
ALLOWED_KINDS = frozenset({'pronunciation', 'tts_qa', 'medical_content', 'feedback_clarification'})
DOCTOR_DECISION_CODE_TO_KIND: Mapping[str, str] = MappingProxyType({
    'pronunciation': 'pronunciation',
    'tts_qa': 'tts_qa',
    'medical_content': 'medical_content',
    'feedback_clarification': 'feedback_clarification',
    'medical_revision.missing_location': 'feedback_clarification',
    'medical_feedback.missing_location': 'feedback_clarification',
})
_SLUG_RE = re.compile(r'^[a-z0-9-]+$')


def doctor_question_kind_for_incident(incident: incidents.Incident | Mapping[str, Any]) -> str | None:
    """Resolve an incident (or serialized incident dict) to an allowed doctor question kind."""
    if isinstance(incident, incidents.Incident):
        resolved_code = incidents.routing_code(incident)
    elif isinstance(incident, Mapping):
        code = str(incident.get('code') or '')
        if code.startswith('legacy:'):
            details = incident.get('details')
            legacy_code = details.get('legacy_code') if isinstance(details, Mapping) else None
            resolved_code = str(legacy_code or incidents.legacy_incident(code).code)
        else:
            resolved_code = code
    else:
        return None
    kind = DOCTOR_DECISION_CODE_TO_KIND.get(resolved_code)
    return kind if kind in ALLOWED_KINDS else None


def can_create_valid_question(incident: incidents.Incident | Mapping[str, Any]) -> bool:
    """Return True iff the incident maps to an allowed doctor question kind."""
    return doctor_question_kind_for_incident(incident) is not None


def inside(base: Path, path: Path) -> Path:
    resolved = path.resolve()
    if not resolved.is_relative_to(base.resolve()):
        raise ValueError('Đường dẫn nằm ngoài thư mục cho phép.')
    return resolved


def _validate_slug(slug: str) -> str:
    if (
        not isinstance(slug, str)
        or not slug
        or len(slug) > 80
        or '/' in slug
        or '\\' in slug
        or '..' in slug
        or not _SLUG_RE.fullmatch(slug)
    ):
        raise ValueError(f'Slug không hợp lệ: {slug!r}')
    return slug


def question_path(root: Path, slug: str) -> Path:
    _validate_slug(slug)
    logs_base = root / 'topics' / 'logs'
    log_dir = inside(logs_base, logs_base / slug)
    return inside(log_dir, log_dir / QUESTION_FILE)


def history_path(root: Path, slug: str) -> Path:
    _validate_slug(slug)
    logs_base = root / 'topics' / 'logs'
    log_dir = inside(logs_base, logs_base / slug)
    return inside(log_dir, log_dir / HISTORY_FILE)


def history(root: Path, slug: str) -> list[dict[str, Any]]:
    path = history_path(root, slug)
    if not path.is_file():
        return []
    try:
        data = read_yaml(path)
    except (OSError, TypeError, ValueError, yaml.YAMLError):
        return []
    entries = data.get('entries')
    return [dict(item) for item in entries if isinstance(item, Mapping)] if isinstance(entries, list) else []


def open_question(root: Path, slug: str) -> dict[str, Any] | None:
    """Return the active open question for ``slug``, or None if none is open."""
    path = question_path(root, slug)
    if not path.is_file():
        return None
    try:
        data = read_yaml(path)
    except (OSError, TypeError, ValueError, yaml.YAMLError):
        return None
    if data.get('status') != 'open':
        return None
    return data


def _normalize_context(items: Sequence[Mapping[str, Any]] | None) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for item in items or ():
        if not isinstance(item, Mapping):
            continue
        code = str(item.get('code') or item.get('id') or '').strip()[:40]
        location = str(item.get('location') or item.get('at') or '').strip()[:80]
        summary = ' '.join(str(item.get('summary') or item.get('description') or '').split()).strip()
        if len(summary) > MAX_SUMMARY_CHARS:
            summary = summary[: MAX_SUMMARY_CHARS - 1].rstrip() + '…'
        entry = {'code': code, 'location': location, 'summary': summary}
        for field in ('owner_role', 'owner', 'criterion', 'file', 'scene'):
            if isinstance(item.get(field), str) and item[field].strip():
                entry[field] = item[field].strip()
        if item.get('kind') == 'open_review_issue':
            entry['kind'] = 'open_review_issue'
        if type(item.get('used')) is int and type(item.get('limit')) is int:
            entry.update(used=item['used'], limit=item['limit'])
        normalized.append(entry)
    return normalized


def _normalize_options(options: Sequence[Mapping[str, Any]]) -> list[dict[str, str]]:
    if not isinstance(options, Sequence) or isinstance(options, (str, bytes)) or not 2 <= len(options) <= 4:
        raise ValueError('Câu hỏi bác sĩ cần từ 2 đến 4 phương án.')
    normalized: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    for item in options:
        if not isinstance(item, Mapping):
            raise TypeError('Mỗi phương án phải là đối tượng hợp lệ.')
        opt_id = str(item.get('id') or '').strip()
        label = str(item.get('label') or '').strip()
        detail = str(item.get('detail') or '').strip()
        if not opt_id or not label:
            raise ValueError('Mỗi phương án cần có id và label không rỗng.')
        if opt_id in seen_ids:
            raise ValueError(f'Trùng mã phương án: {opt_id}')
        seen_ids.add(opt_id)
        if opt_id == 'pause_project' and 'Tiếp tục' not in detail:
            detail = f'{detail} Bấm Tiếp tục trên trang dự án để chạy lại.'.strip()
        entry: dict[str, str] = {'id': opt_id, 'label': label, 'detail': detail}
        for extra_key in ('action', 'delegate_role', 'direction'):
            val = str(item.get(extra_key) or '').strip()
            if val:
                entry[extra_key] = val
        normalized.append(entry)
    return normalized


def _parse_iso_datetime(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _context_signature(items: Sequence[Mapping[str, Any]] | None) -> list[tuple[str, str]]:
    normalized = _normalize_context(items)
    return sorted((item['code'], item['location']) for item in normalized)


def _stuck_inputs(reviewed_hash: str, context: Sequence[Mapping[str, Any]]) -> tuple[str, list[tuple[str, str]]]:
    return reviewed_hash, _context_signature(context)


@dataclass(frozen=True)
class ScriptAnswer:
    incident: incidents.Incident
    row: dict
    writer: list[dict]
    visual: dict[str, set[str]]
    pending_scenes: dict[str, set[str]]
    released: bool
    wrong_owner_at: datetime | None

    @property
    def step(self) -> str:
        if self.pending_scenes:
            return 'storyboard_design'
        return 'draft' if self.writer else 'script_review'

    def obsolete_ticket(self, ticket: dict) -> bool:
        opened = _parse_iso_datetime(ticket.get('opened_at'))
        return bool(
            not self.writer and self.wrong_owner_at and opened and opened >= self.wrong_owner_at
            and (ticket.get('revision'), ticket.get('station'), ticket.get('code'))
            == (self.incident.revision, 'draft', 'dispatch')
            and (ticket.get('target') or {}).get('file') == 'script/script.yaml'
        )


_PART_PATH = re.compile(r'\bstoryboard[\\/]parts[\\/](S\d+)\.yaml\b', re.IGNORECASE)
_SCENE_ID = re.compile(r'\bS\d+\b', re.IGNORECASE)


def _visual_issue(item: dict, issue: dict, scene_for_line: dict[str, str]) -> list[str]:
    owner = issue.get('owner_role') or issue.get('owner') or item.get('owner_role') or item.get('owner')
    file = str(issue.get('file') or item.get('file') or '').replace('\\', '/')
    criterion = issue.get('criterion') or item.get('criterion')
    text = ' '.join(str(value or '') for value in (
        file, issue.get('problem'), issue.get('fix'), item.get('summary'), item.get('location'),
    ))
    if owner:
        visual = owner == 'storyboard_director'
    elif file:
        visual = file.startswith('storyboard/')
    elif criterion:
        visual = criterion == 'hinh_anh'
    else:
        visual = bool(re.search(r'\bstoryboard\b|\bvisual_takeaway\b', text, re.IGNORECASE)
                      or _SCENE_ID.search(text)
                      or text.lstrip().startswith('Hình ảnh'))
    if not visual:
        return []
    scene = issue.get('scene') or item.get('scene')
    targets = [scene] if scene else _PART_PATH.findall(text) or _SCENE_ID.findall(text)
    known = set(scene_for_line.values())
    targets = list(dict.fromkeys(scene.upper() for scene in targets if scene.upper() in known))
    if not targets and (scene := scene_for_line.get(issue.get('line') or item['location'])):
        return [scene]
    return targets


def script_scope_return(root: Path, project: Path, question_id: str, reason: str) -> tuple[list[str], list[str]]:
    """Identify a writer's explicit return of a visual task with a concrete part target."""
    from healthvideo.workflows import script_review

    if not incidents.reports_scope_expansion(reason):
        return [], []
    scenes = list(dict.fromkeys(scene.upper() for scene in
                               (_PART_PATH.findall(reason) or _SCENE_ID.findall(reason))))
    if not scenes or not re.search(r'\bstoryboard\b|\bvisual_takeaway\b', reason, re.IGNORECASE):
        return [], []
    row = next((row for row in reversed(history(root, project.name)) if row.get('id') == question_id), {})
    context = row.get('context') or []
    count = len(read_yaml(script_review.script_path(project)).get('lines', []))
    scenes = [scene for scene in scenes if scene in {f'S{index:02}' for index in range(1, count + 1)}]
    log = script_review._log(script_review._root(project))
    rounds = log.get('rounds') or []
    current = rounds[-1].get('issues', []) if rounds else []
    issues = []
    for item in context:
        code = item['code']
        issue = next((issue for issue in current if issue.get('issue_id') == code
                      and issue.get('line') == item['location']), {})
        if (len(context) == 1 or (code and re.search(rf'\b{re.escape(code)}\b', reason))) and not any(
            source.get(field) for source in (issue, item) for field in ('owner_role', 'owner', 'file')
        ):
            issues.append(code)
    if not scenes or not issues:
        return [], []
    return scenes, issues


def pending_script_answer(root: Path, project: Path, revision: str) -> ScriptAnswer | None:
    """Route the current Station 07 decision, including legacy releases spent on the wrong role."""
    from healthvideo.workflows import change_request, runner, script_review

    candidates = [
        row for row in reversed(history(root, project.name))
        if (row.get('status'), row.get('station'), row.get('kind'), row.get('revision'))
        == ('answered', '07', 'stuck_issue', revision)
        and row.get('id') and isinstance(row.get('answer'), dict)
    ]
    if not candidates:
        return None
    log = script_review._log(script_review._root(project))
    rounds = log.get('rounds') or []
    if not rounds or rounds[-1].get('passed'):
        return None
    current_hash = script_review.script_hash(project)
    for row in candidates:
        context = row.get('context') or []
        failure = incidents.Incident(
            revision, '07', 'stuck_issue', incidents.Target(),
            canonical_json_hash(_stuck_inputs(current_hash, context)),
            'doctor_decision',
        )
        if failure.key() != row.get('incident_key'):
            continue
        if log.get('doctor_guidance_id') == row['id'] and len(rounds) > int(log.get('guidance_start', 0)):
            return None
        released = incidents.preview_decision(root, project.name, failure).action == 'run'
        answered_at = _parse_iso_datetime(row['answer'].get('at'))
        if answered_at is None:
            return None
        # Older answers round to seconds. Their journal release records the exact time.
        journal = holds.read(holds.path_for(root, project.name), 'journal') or {}
        for entry in journal.get('incidents', []):
            if entry['key'] != failure.key():
                continue
            release_at = next((_parse_iso_datetime(release.get('at')) for release in entry['releases']
                               if release.get('source') == row['id']), None)
            if release_at and release_at.replace(microsecond=0) == answered_at:
                answered_at = release_at
            break
        if rounds[-1].get('script_sha256') != current_hash:
            return None
        scene_for_line = {
            line['id']: f'S{index:02}' for index, line in enumerate(
                read_yaml(script_review.script_path(project)).get('lines', []), 1,
            )
        }
        issues = {(item.get('issue_id'), item.get('line')): item for item in rounds[-1].get('issues', [])}
        ledger = [
            (item, at) for item in runner.read_fix_ledger(root, project.name)
            if item.get('revision') == revision and (at := _parse_iso_datetime(item.get('at')))
            and at > answered_at
        ]
        writer, visual = [], {}
        for item in context:
            code = item['code']
            issue = issues.get((code, item['location']), {})
            scenes = _visual_issue(item, issue, scene_for_line)
            if not scenes and not any(
                source.get(field) for source in (issue, item) for field in ('owner_role', 'owner', 'file')
            ):
                scenes = [
                    scene for fix, _ in ledger if fix.get('owner_role') == 'writer'
                    and fix.get('outcome') == 'no_change' and code in (fix.get('issues') or [])
                    and incidents.reports_scope_expansion(fix.get('rejection', ''))
                    for scene in fix.get('scenes') or [] if scene in scene_for_line.values()
                ]
            if not scenes:
                writer.append(item)
            for scene in scenes:
                visual.setdefault(scene, set()).add(code)
        if not visual and not released:
            return None
        pending = {
            scene: codes for scene, codes in visual.items()
            if not all(any(
                fix.get('owner_role') == 'storyboard_director' and fix.get('outcome') == 'accepted'
                and (scene in (fix.get('scenes') or []) or
                     (not fix.get('scenes') and code in (fix.get('issues') or [])))
                and (not fix.get('issues') or code in fix['issues'])
                for fix, _ in ledger
            ) for code in codes)
        }
        # A mixed answer finishes its visual work before queuing the original writer release.
        if writer and not pending and not released and not any(
            record['context'].get('station07_question') == row['id']
            for _, record in change_request.pending(project)
        ):
            return None
        visual_codes = set().union(*visual.values())
        wrong_owner_at = max((
            at for fix, at in ledger if fix.get('step') == 'draft' and fix.get('owner_role') == 'writer'
            and fix.get('outcome') == 'rejected'
            and set(fix.get('issues') or []).intersection(visual_codes)
        ), default=None)
        return ScriptAnswer(failure, row, writer, visual, pending, released, wrong_owner_at)
    return None


def apply_script_answer(root: Path, project: Path, pending: ScriptAnswer) -> bool:
    """Persist a scoped writer request before spending the Station 07 release."""
    from healthvideo.workflows import change_request

    failure, row = pending.incident, pending.row
    slug, qid = project.name, row['id']
    with incidents.claim_incident(root, slug, failure.key()) as claimed:
        if not claimed:
            return False
        existing = next(((path, record) for path, record in reversed(change_request.pending(project))
                         if record['context'].get('station07_question') == qid), None)
        released = incidents.preview_decision(root, slug, failure).action == 'run'
        if not released and existing is None:
            return False
        answer = row['answer']
        option = next((item for item in row['options'] if item['id'] == answer['option_id']), {})
        directions = [option.get('label'), option.get('detail'), answer.get('text')]
        lines = [f"- {item['location']} ({item['code']}): {item['summary']}" for item in pending.writer]
        brief = '\n'.join(['Bác sĩ giao Biên kịch xử lý các dòng kẹt ở Trạm 07.',
                           *(part for part in directions if part), *lines])
        if existing is None:
            change_request.request_change(
                project, 'edit_script', brief,
                {'revision': failure.revision, 'view': 'script', 'station07_question': qid},
                now=datetime.now(UTC),
            )
        elif pending.visual and existing[1]['brief'] != brief:
            write_yaml_atomic(existing[0], {**existing[1], 'brief': brief})
        return not released or incidents.decide(root, slug, failure).action == 'run'


def answered_for_fingerprint(root: Path, slug: str, fingerprint: str) -> dict[str, Any] | None:
    """Return the latest answered history entry matching ``fingerprint``, if any."""
    fp = str(fingerprint or '').strip()
    if not fp:
        return None
    for entry in reversed(history(root, slug)):
        if entry.get('status') == 'answered' and str(entry.get('fingerprint') or '').strip() == fp:
            return entry
    return None


def has_matching_answered_history(
    root: Path,
    slug: str,
    question: Mapping[str, Any],
    *,
    min_answered_at: datetime | None = None,
) -> dict[str, Any] | None:
    """Match an answered history entry by fingerprint or same station+kind+context."""
    fp = str(question.get('fingerprint') or '').strip()
    if fp:
        matched = answered_for_fingerprint(root, slug, fp)
        if matched is not None:
            return matched

    station = str(question.get('station') or '').strip()
    kind = str(question.get('kind') or '').strip()
    target_sig = _context_signature(question.get('context') if isinstance(question.get('context'), Sequence) else None)
    if not station or not kind or not target_sig:
        return None

    min_utc = min_answered_at.astimezone(UTC) if min_answered_at is not None else None
    for entry in reversed(history(root, slug)):
        if entry.get('status') != 'answered':
            continue
        if str(entry.get('station') or '').strip() != station or str(entry.get('kind') or '').strip() != kind:
            continue
        ans = entry.get('answer')
        ans_at = _parse_iso_datetime(ans.get('at')) if isinstance(ans, Mapping) else None
        if min_utc is not None and (ans_at is None or ans_at < min_utc):
            continue
        entry_ctx = entry.get('context') if isinstance(entry.get('context'), Sequence) else None
        if _context_signature(entry_ctx) == target_sig:
            return entry
    return None


def _serialized(function):
    @wraps(function)
    def call(root, slug, *args, **kwargs):
        with revision_lock(question_path(root, slug), timeout=5):
            return function(root, slug, *args, **kwargs)
    return call


def _supersede(
    root: Path,
    slug: str,
    *,
    reason: str,
    now: datetime | None = None,
    expected_id: str | None = None,
) -> dict[str, Any] | None:
    """Archive an obsolete open question as superseded and clear ``doctor-question.yaml``."""
    path = question_path(root, slug)
    if not path.is_file():
        return None
    try:
        data = read_yaml(path)
    except (OSError, TypeError, ValueError, yaml.YAMLError):
        return None
    if not isinstance(data, Mapping) or data.get('status') != 'open':
        return None
    if expected_id is not None and data.get('id') != expected_id:
        return None
    superseded_at = (now or datetime.now(UTC)).isoformat(timespec='seconds')
    archived: dict[str, Any] = {
        **dict(data),
        'status': 'superseded',
        'superseded_reason': str(reason or '').strip(),
        'superseded_at': superseded_at,
    }
    hist_entries = history(root, slug)
    hist_entries.append(archived)
    write_yaml_atomic(history_path(root, slug), {'version': 1, 'entries': hist_entries})
    path.unlink(missing_ok=True)
    return archived


supersede = _serialized(_supersede)


def supersede_kind(
    root: Path,
    slug: str,
    kind: str,
    *,
    reason: str,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """Supersede an active open question only when its ``kind`` matches ``kind``."""
    existing = open_question(root, slug)
    if existing is None or str(existing.get('kind') or '').strip() != str(kind or '').strip():
        return None
    return supersede(root, slug, reason=reason, now=now)


@_serialized
def ask(
    root: Path,
    slug: str,
    *,
    station: str,
    kind: str,
    question: str,
    context: Sequence[Mapping[str, Any]] | None = None,
    options: Sequence[Mapping[str, Any]],
    allow_free_text: bool = True,
    fingerprint: str | None = None,
    signature: str | None = None,
    now: datetime | None = None,
    pronunciation_terms: Sequence[Mapping[str, Any]] | None = None,
    tts_lines: Sequence[Mapping[str, Any]] | None = None,
    incident: incidents.Incident | None = None,
) -> dict[str, Any]:
    """Create an open question atomically; deduplicate open or answered questions."""
    path = question_path(root, slug)
    station_clean = str(station or '').strip()
    kind_clean = str(kind or '').strip()
    question_clean = str(question or '').strip()
    if not station_clean:
        raise ValueError('Thiếu mã trạm cho câu hỏi bác sĩ.')
    if kind_clean not in ALLOWED_KINDS:
        raise ValueError(f'Loại câu hỏi bác sĩ không hợp lệ: {kind_clean!r}')
    if not question_clean:
        raise ValueError('Thiếu nội dung câu hỏi bác sĩ.')

    normalized_options = _normalize_options(options)
    if kind_clean == 'medical_content' and (
        sum(opt.get('action') in {'revise_script', 'reassess_evidence'} for opt in normalized_options) < 2
        or any(opt['id'] in {'pause_project', 'drop', 'drop_issue'} for opt in normalized_options)
    ):
        raise ValueError('Câu hỏi y khoa cần ít nhất hai hướng sửa có thể thực hiện.')
    normalized_context = _normalize_context(context)
    fp_clean = str(fingerprint or '').strip()
    sig_clean = str(signature or '').strip()
    project_dir = root / 'projects' / slug
    manifest = project_dir / 'project.yaml'
    active_revision = str(read_yaml(manifest).get('active_revision') or '') if manifest.is_file() else ''
    if incident is None:
        direct_inputs = normalized_context
        if tts_lines is not None:
            direct_inputs = [
                (line.get('line'), line.get('text'), sorted(
                    (str(flag.get('script_word') or ''), str(flag.get('heard') or ''))
                    for flag in line.get('flags', ()) if isinstance(flag, Mapping)
                )) for line in tts_lines
            ]
        elif pronunciation_terms is not None:
            direct_inputs = list(pronunciation_terms)
        elif fp_clean:
            direct_inputs = fp_clean
        if kind_clean == 'stuck_issue' and station_clean in {'07', '12'} and re.fullmatch(r'\d{3}', active_revision):
            critic = 'script' if station_clean == '07' else 'product'
            report = project_dir / 'revisions' / active_revision / f'reviews/{critic}-review-log.yaml'
            rounds = read_yaml(report).get('rounds') or [] if report.is_file() else []
            if rounds and isinstance(rounds[-1], dict):
                bound_hash = rounds[-1].get('script_sha256' if critic == 'script' else 'render_sha256')
                if bound_hash:
                    direct_inputs = _stuck_inputs(bound_hash, normalized_context)
        incident = incidents.Incident(active_revision, station_clean, kind_clean, incidents.Target(),
                                      canonical_json_hash(direct_inputs), 'doctor_decision')
    key = incident.key()

    existing = open_question(root, slug)
    if (
        existing is not None
        and str(existing.get('kind') or '') == kind_clean
        and str(existing.get('station') or '') == station_clean
        and existing.get('revision') in {None, active_revision}
    ):
        if existing.get('incident_key') in {None, key}:
            incidents.record_evidence(root, slug, incident)
        return existing

    prior = next((item for item in reversed(history(root, slug))
                  if item.get('incident_key') == key), None)
    if prior is not None:
        incidents.record_evidence(root, slug, incident)
        return prior
    if fp_clean:
        prior = answered_for_fingerprint(root, slug, fp_clean)
        if prior is not None and prior.get('incident_key') in {None, key}:
            return prior
    decision = incidents.decide(root, slug, incident)
    if decision.action != 'ask_doctor':
        return {'status': 'suppressed', 'incident_key': key}

    payload: dict[str, Any] = {
        'id': f'dq-{uuid4().hex[:12]}',
        'station': station_clean,
        'kind': kind_clean,
        'question': question_clean,
        'context': normalized_context,
        'options': normalized_options,
        'allow_free_text': bool(allow_free_text),
        **({'fingerprint': fp_clean} if fp_clean else {}),
        **({'signature': sig_clean} if sig_clean else {}),
        'incident_key': key,
        'created_at': (now or datetime.now(UTC)).isoformat(timespec='seconds'),
        'status': 'open',
        'answer': None,
        **({'pronunciation_terms': list(pronunciation_terms)} if pronunciation_terms is not None else {}),
        **({'tts_lines': list(tts_lines)} if tts_lines is not None else {}),
    }
    if active_revision:
        payload['revision'] = active_revision
    if existing is not None:
        _supersede(root, slug, reason='Đã mở câu hỏi khác cho dự án.')
    write_yaml_atomic(path, payload)
    return payload


@_serialized
def answer(
    root: Path,
    slug: str,
    question_id: str,
    option_id: str | None = None,
    text: str = '',
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Record the doctor's answer, append it to history, and clear the waiting marker."""
    path = question_path(root, slug)
    qid = str(question_id or '').strip()
    if not qid:
        raise ValueError('Thiếu mã câu hỏi (question_id).')

    if not path.is_file():
        if any(str(item.get('id') or '') == qid for item in history(root, slug)):
            raise ValueError('Câu hỏi này đã được trả lời.')
        raise LookupError('Không có câu hỏi nào đang chờ bác sĩ.')

    data = read_yaml(path)
    if data.get('status') != 'open':
        raise ValueError('Câu hỏi này đã được trả lời.')
    if str(data.get('id') or '') != qid:
        raise ValueError('Mã câu hỏi không khớp; vui lòng tải lại trang.')
    manifest = root / 'projects' / slug / 'project.yaml'
    if data.get('revision') and manifest.is_file() and (
            str(read_yaml(manifest).get('active_revision')) != data['revision']):
        raise ValueError('Revision của câu hỏi đã thay đổi; tải lại trước khi trả lời.')

    opt_id = str(option_id).strip() if option_id is not None else ''
    clean_text = str(text or '').strip()[:MAX_FREE_TEXT_CHARS]
    options = data.get('options') or []
    matched = next((o for o in options if isinstance(o, Mapping) and o.get('id') == opt_id), None) if opt_id else None
    if opt_id and matched is None:
        raise ValueError(f'Phương án không hợp lệ: {opt_id}')
    if not opt_id:
        if not data.get('allow_free_text'):
            raise ValueError('Câu hỏi này yêu cầu chọn một phương án.')
        if not clean_text:
            raise ValueError('Chọn một phương án hoặc nhập ý kiến trả lời.')
    elif clean_text and not data.get('allow_free_text'):
        raise ValueError('Câu hỏi này không cho phép nhập chữ tự do.')
    if (data.get('kind') == 'feedback_clarification' and not clean_text
            and opt_id in {'specify_lines', 'quote_feedback_target'}):
        raise ValueError('Nhập ID dòng, cảnh hoặc trích đoạn cần sửa.')

    answered_at = (now or datetime.now(UTC)).isoformat(timespec='seconds')
    if data.get('kind') == 'tts_qa':
        if opt_id not in {'accept', 'change', 'retry'}:
            raise ValueError('Chọn dùng tiếp, đổi cách đọc hoặc đọc lại.')
        if opt_id == 'change':
            from healthvideo.tts import pronunciation as pronunciation_module

            try:
                choices = json.loads(clean_text)
            except (ValueError, TypeError):
                raise ValueError('Nhập cách đọc dạng JSON: {"từ": "cách đọc"}. Cần duyệt lại y khoa.') from None
            if (len(str(text or '')) > MAX_FREE_TEXT_CHARS or not isinstance(choices, dict) or not choices
                    or any(not isinstance(k, str) or not k.strip() or len(k) > 200
                           or not isinstance(v, str) or not v.strip() or len(v) > 200
                           or any(ord(c) < 32 for c in k + v) for k, v in choices.items())):
                raise ValueError('Cách đọc không hợp lệ; cần nhập từ và cách đọc đầy đủ.')
            # The profile is a medical-reviewed artifact. Updating it deliberately
            # invalidates the medical approval; produce checks it before any TTS.
            pronunciation_module.save_doctor_pronunciations(
                pronunciation_module.PRONUNCIATION_PROFILE_PATH, choices, answered_at[:10])
    if data.get('kind') == 'pronunciation':
        from healthvideo.tts.pronunciation import save_doctor_pronunciations

        terms = data.get('pronunciation_terms') or []
        if opt_id and not clean_text:
            index = {'spelling': 0, 'joined': 1}.get(opt_id)
            if index is None:
                raise ValueError('Phương án cách đọc không hợp lệ.')
            choices = {term['written']: term['options'][index] for term in terms}
        else:
            try:
                choices = json.loads(clean_text)
            except (ValueError, TypeError):
                raise ValueError('Câu trả lời cách đọc không đúng định dạng; vui lòng chọn hoặc nhập từng từ.') from None
        if (
            len(str(text or '')) > MAX_FREE_TEXT_CHARS
            or not isinstance(choices, dict)
            or set(choices) != {term['written'] for term in terms}
            or not choices
            or any(not isinstance(value, str) or not value.strip() or len(value) > 200
                   or any(ord(ch) < 32 for ch in value) for value in choices.values())
        ):
            raise ValueError('Cần nhập đầy đủ cách đọc hợp lệ cho từng từ (tối đa 200 ký tự mỗi từ).')
        save_doctor_pronunciations(root / 'profiles/pronunciation.vi.yaml', choices, answered_at[:10])
    answered: dict[str, Any] = {
        **data,
        'status': 'answered',
        'answer': {
            'option_id': opt_id or None,
            'option_label': str(matched.get('label') or '') if matched else '',
            'text': clean_text,
            'at': answered_at,
        },
    }
    write_yaml_atomic(path, answered)

    hist_entries = history(root, slug)
    hist_entries.append(answered)
    write_yaml_atomic(history_path(root, slug), {'version': 1, 'entries': hist_entries})
    path.unlink(missing_ok=True)
    if data.get('kind') in {'pronunciation', 'tts_qa', 'stuck_issue'} and data.get('incident_key'):
        incidents.record_release(root, slug, data['incident_key'], 'doctor_decision',
                                 source=data['id'], answer=answered['answer'])
    if data.get('kind') == 'tts_qa' and opt_id in {'accept', 'retry'}:
        from healthvideo.workflows.production_retry import (
            clear_retry,
            production_incident,
        )

        # The runner records a validation hold after produce raises. The doctor's
        # explicit listening/retry decision releases only this TTS hold, so the
        # normal scheduler can resume without a separate technical retry button.
        marker = 'Whisper TTS QA blocked before render'
        retry = holds.read(holds.path_for(root, slug), 'production') or {}
        if marker in str(retry.get('reason', '')):
            if 'incident' in retry and (failure := production_incident(root, slug)) is not None:
                incidents.record_release(root, slug, failure.key(), 'doctor_decision',
                                         source=data['id'], answer=answered['answer'])
                if incidents.decide(root, slug, failure).action != 'run':
                    return answered
            clear_retry(root, slug)
        blocked = holds.block(root, slug)
        if blocked and marker in blocked['reason']:
            holds.clear_block(root, slug)
    if opt_id in incidents.AGENT_ACCOUNT_OPTIONS and data.get('incident_key'):
        from healthvideo.agents import clear_account_block
        from healthvideo.workflows.production_retry import (
            agent_records,
            clear_agent_retry,
        )

        incidents.record_release(root, slug, data['incident_key'], 'doctor_decision',
                                 source=data['id'], answer=answered['answer'])
        inc = incidents.incident_by_key(root, slug, data['incident_key'])
        if inc is not None and inc.target.field == incidents.AGENT_ACCOUNT_FIELD:
            details = inc.details or {}
            cli = str(details.get('cli') or '')
            if cli:
                clear_account_block(
                    root, cli, answered_at=_parse_iso_datetime(answered_at),
                    blocked_at=str(details.get('blocked_at') or '') or None,
                )
            step_rec = agent_records(root, slug).get(inc.station) or {}
            step_inc = step_rec.get('incident')
            if (isinstance(step_inc, Mapping)
                    and (step_inc.get('target') or {}).get('field') == incidents.AGENT_ACCOUNT_FIELD):
                clear_agent_retry(root, slug, inc.station)
            blocked = holds.block(root, slug)
            blocked_inc = (blocked or {}).get('incident')
            if (isinstance(blocked_inc, Mapping)
                    and (blocked_inc.get('target') or {}).get('field') == incidents.AGENT_ACCOUNT_FIELD):
                holds.clear_block(root, slug)
    return answered
