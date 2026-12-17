"""Revision-local D4 ledger. Submission markers and model choices grant no credit."""

import hashlib
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from functools import wraps
from pathlib import Path
from typing import Any

from healthvideo.domain.quality_standards import (
    D4_EXHAUSTED_POLICY,
    D4_PRODUCT_REVIEW_ROUNDS,
    D4_SCRIPT_REVIEW_ROUNDS,
    D4_VISUAL_REVIEW_ROUNDS,
)
from healthvideo.storage.files import (
    canonical_json_hash,
    read_yaml,
    sha256_file,
    write_yaml_atomic,
)
from healthvideo.storage.project_layout import resolve_project_layout
from healthvideo.storage.revision_lock import revision_lock
from healthvideo.workflows import incidents

LEDGER = 'reviews/review-budget.yaml'
LIMITS = {'script': D4_SCRIPT_REVIEW_ROUNDS, 'visual': D4_VISUAL_REVIEW_ROUNDS,
          'product': D4_PRODUCT_REVIEW_ROUNDS}
ROLES = {'script': 'writer', 'visual': 'storyboard_director', 'product': 'editor'}
MAX_AUTO_ROUNDS_PER_ISSUE = 2
MAX_AUTO_ROUNDS_PER_REVISION = 6
VISUAL_REJECTED_RECHECK_EXEMPT = 'rejected_candidates_recheck'
DISK_REPLACEMENT_GRANT_SOURCE = 'disk_candidate_replacement'


def _is_exempt_visual_result(stage: str, result: object) -> bool:
    """Return True when a visual review round only re-rejected previously rejected candidates."""
    if stage != 'visual' or not isinstance(result, dict):
        return False
    if result.get('budget_exempt_reason') != VISUAL_REJECTED_RECHECK_EXEMPT:
        return False
    if any(isinstance(row, dict) and row.get('blocking_safety') for row in result.get('scenes', ())):
        return False
    return not any(isinstance(item, dict) and item.get('blocking_safety') for item in result.get('issues', ()))


def enabled(revision: Path) -> bool:
    """Opt in through the revision pin/board; a created ledger keeps the opt-in sticky."""
    if (revision / LEDGER).exists():
        return True
    for relative in ('workflow/standards.yaml', 'storyboard/storyboard.yaml'):
        path = revision / relative
        if path.is_file():
            data = read_yaml(path)
            if (data.get('quality_profile') == 'r5_v1'
                    or data.get('quality_standard', {}).get('profile') == 'r5_v1'):
                return True
    return False


def _limit(stage: str) -> int:
    if stage in LIMITS:
        return LIMITS[stage]
    if stage.startswith('diagnosis:') and stage.removeprefix('diagnosis:').strip():
        return 2
    raise ValueError(f'Unknown review budget stage: {stage}')


def _read(revision: Path) -> dict:
    path = revision / LEDGER
    if not path.exists():
        return {'version': 1, 'stages': {}}
    data = read_yaml(path)
    if (data.get('version') != 1 or not isinstance(data.get('stages'), dict)):
        raise ValueError('Invalid review budget ledger; requires operator investigation')
    for stage, events in data['stages'].items():
        _limit(stage)
        if (not isinstance(events, list) or any(not isinstance(e, dict)
                or not isinstance(e.get('event_id'), str) for e in events)
                or len({e['event_id'] for e in events}) != len(events)):
            raise ValueError('Invalid review budget events')
    grants = data.get('grants')
    if grants is not None:
        if not isinstance(grants, dict):
            raise ValueError('Invalid review budget grants')
        for stage, rows in grants.items():
            _limit(stage)
            if (not isinstance(rows, list) or any(
                not isinstance(g, dict)
                or not isinstance(g.get('grant_id'), str)
                or not g['grant_id'].strip()
                or g.get('extra_rounds') != 1
                or not isinstance(g.get('source'), str)
                or not g['source'].strip()
                for g in rows
            ) or len({g['grant_id'] for g in rows}) != len(rows)):
                raise ValueError('Invalid review budget grant entries')
    return data


def _historical_events(revision: Path, stage: str) -> list[dict]:
    """Import counts without modifying or trusting submitted/cycle offsets."""
    if stage in {'script', 'product'}:
        path = revision / f'reviews/{stage}-review-log.yaml'
        rows = read_yaml(path).get('rounds', []) if path.is_file() else []
        return [{'event_id': f'legacy:{index}', 'evidence': row}
                for index, row in enumerate(rows)]
    if stage == 'visual':
        return [{'event_id': f'legacy:{p.name}', 'evidence': read_yaml(p)}
                for p in sorted((revision / 'reviews/visual').glob('review-[0-9][0-9].yaml'))]
    return []


def review_budget_status(revision: Path, stage: str) -> dict:
    """Read only, including when no ledger has been created yet."""
    data = _read(revision)
    base_limit = _limit(stage)
    events = data['stages'].get(stage)
    if events is None:
        events = _historical_events(revision, stage)
    counted = [event for event in events if _counts_as_round(stage, event)]
    grants = list((data.get('grants') or {}).get(stage) or [])
    limit = base_limit
    for grant in grants:
        if grant['source'] in {'auto', DISK_REPLACEMENT_GRANT_SOURCE} and isinstance(grant.get('at_used'), int):
            # A legacy review log can already contain more results than the base limit.
            # A grant buys one future result, while all those historical results stay counted.
            limit = max(limit, grant['at_used'])
        limit += grant['extra_rounds']
    # A passed round blocks nothing: issues it leaves open are non-blocking notes and
    # cannot form a repeated block with the round before it (PYH-001 2026-12-12, PR4-08).
    issue_sets = [set() if (e.get('recorded_result') or e.get('evidence') or {}).get('passed') is True
                  else {i.get('issue_id') for i in e.get('evidence', {}).get('issues', [])
                        if i.get('issue_id') and i.get('kind') != 'unverified'} for e in counted]
    repeated = sorted(issue_sets[-1] & issue_sets[-2]) if len(issue_sets) >= 2 else []
    pending_grant = any(
        isinstance(g.get('at_used'), int) and len(counted) <= g['at_used']
        for g in grants
    )
    repeated_blocks = bool(repeated) and not pending_grant
    if stage == 'product' and repeated_blocks and len(counted) < limit:
        from healthvideo.workflows import product_review
        from healthvideo.workflows.repair_service import completed_product_direction

        latest = counted[-1]
        result = latest.get('recorded_result') or latest['evidence']
        reviewed_hash = result.get('render_sha256')
        render = revision / product_review.RENDER_MANIFEST
        if (reviewed_hash and render.is_file() and sha256_file(render) != reviewed_hash
                and completed_product_direction(revision, latest) is not None):
            # Prior approval of scoped changes permits rechecking the new cut
            # within the remaining count. The next result evaluates repetition anew.
            repeated_blocks = False
        elif len(counted) >= 2:
            previous = counted[-2]
            prev_result = previous.get('recorded_result') or previous.get('evidence')
            if unattempted_posts_repeat(revision, prev_result, result):
                repeated_blocks = False
    return {'stage': stage, 'limit': limit, 'used': len(counted), 'events': events,
            'grants': grants, 'repeated_issues': repeated,
            'exhausted': len(counted) >= limit or repeated_blocks,
            'policy': D4_EXHAUSTED_POLICY}


def _counts_as_round(stage: str, event: dict) -> bool:
    if stage.startswith('diagnosis:'):
        return True
    result = event.get('recorded_result')
    if result is None and event['event_id'].startswith('legacy:'):
        # Pre-ledger canonical histories were written by the Python reviewers.
        result = event.get('evidence')
        scenes = result.get('scenes') if isinstance(result, dict) else None
        if stage == 'visual' and isinstance(scenes, list):
            return any(isinstance(row, dict) and (row.get('decision') == 'reject' or row.get('blocking_safety'))
                       for row in scenes)
    if _is_exempt_visual_result(stage, result):
        return False
    if (stage == 'product' and event.get('recheck_render_sha256') and isinstance(result, dict)
            and result.get('render_sha256') == event['recheck_render_sha256']):
        return False
    if (stage == 'product' and event.get('recheck_posts_sha256') and isinstance(result, dict)
            and event.get('posts_sha256') == event['recheck_posts_sha256']):
        return False
    passed = result.get('passed') if isinstance(result, dict) else None
    return passed is False if stage == 'visual' else isinstance(passed, bool)


def _product_render_reviewed(revision: Path, render_sha256: str, events: list[dict]) -> bool:
    return any(
        (event.get('recorded_result') or event.get('evidence') or {}).get('render_sha256') == render_sha256
        for event in [*events, *_historical_events(revision, 'product')]
    )


def _posts_files_hashes(revision: Path) -> tuple[str | None, str | None]:
    posts_path = revision / 'posts/posts.yaml'
    thumb_path = revision / 'posts/thumbnail.png'
    return (
        sha256_file(posts_path) if posts_path.is_file() else None,
        sha256_file(thumb_path) if thumb_path.is_file() else None,
    )


def _posts_recheck_digest(render_sha256: str, posts_sha: str | None, thumb_sha: str | None) -> str:
    return canonical_json_hash({
        'render_sha256': render_sha256,
        'posts_yaml_sha256': posts_sha,
        'thumbnail_sha256': thumb_sha,
    })


def _round_posts_hashes(row: Mapping[str, Any]) -> tuple[bool, str | None, bool, str | None]:
    pi = row.get('product_inputs')
    if isinstance(pi, Mapping):
        files = pi.get('files')
        has_posts = isinstance(files, Mapping)
        posts_sha = files.get('posts/posts.yaml') if has_posts else None
        has_thumb = 'thumbnail_sha256' in pi
        thumb_sha = pi.get('thumbnail_sha256') if has_thumb else None
        return has_posts, posts_sha, has_thumb, thumb_sha
    snapshot = row.get('snapshot')
    if isinstance(snapshot, Mapping):
        for key, value in snapshot.items():
            if isinstance(key, str) and isinstance(value, str) and (
                key == 'posts/posts.yaml' or key.endswith('/posts/posts.yaml')
            ):
                return True, hashlib.sha256(value.encode('utf-8')).hexdigest(), False, None
    return False, None, False, None


def posts_changed_from_round(row: Mapping[str, Any], revision: Path) -> bool:
    """Return True when current ``posts/posts.yaml`` or ``posts/thumbnail.png`` differs from ``row``."""
    cur_posts, cur_thumb = _posts_files_hashes(revision)
    if cur_posts is None and cur_thumb is None:
        return False
    has_posts, rec_posts, has_thumb, rec_thumb = _round_posts_hashes(row)
    if not has_posts and not has_thumb:
        return False
    return (has_posts and rec_posts != cur_posts) or (has_thumb and rec_thumb != cur_thumb)


def _round_matches_posts_state(
    row: Mapping[str, Any],
    cur_posts: str | None,
    cur_thumb: str | None,
) -> bool:
    has_posts, rec_posts, has_thumb, rec_thumb = _round_posts_hashes(row)
    if not has_posts and not has_thumb:
        return False
    if has_posts and rec_posts != cur_posts:
        return False
    return not (has_thumb and rec_thumb != cur_thumb)


def has_open_fixable_posts_issue(row: Mapping[str, Any], revision: Path) -> bool:
    """Return True when ``row`` failed with an open fixable ``posts`` issue needing review/repair."""
    if not isinstance(row, Mapping) or row.get('passed') is not False:
        return False
    from healthvideo.domain.posts import is_chapter_timestamp_issue
    from healthvideo.workflows import gate_review

    statuses = row.get('issue_statuses') or {}
    chapters_synced: bool | None = None
    for issue in row.get('issues') or ():
        if not isinstance(issue, Mapping):
            continue
        if issue.get('kind', 'defect') != 'defect' or issue.get('fixable') is not True:
            continue
        iid = str(issue.get('issue_id') or '')
        if iid and statuses.get(iid) == 'resolved':
            continue
        at = str(issue.get('at') or '').strip().casefold().replace('\\', '/')
        if at == 'posts' or at.startswith('posts/'):
            if is_chapter_timestamp_issue(issue):
                if chapters_synced is None:
                    chapters_synced = gate_review.revision_post_chapters_synced(revision)
                if chapters_synced:
                    continue
            return True
    return False


def unattempted_posts_repeat(revision: Path, prev_result: object, cur_result: object) -> bool:
    """Return True when a repeated fixable posts issue only recurred across a rebuild without posts edits."""
    from healthvideo.workflows.product_review import RENDER_MANIFEST

    if not isinstance(prev_result, Mapping) or not isinstance(cur_result, Mapping):
        return False
    if cur_result.get('passed') is not False:
        return False
    manifest = revision / RENDER_MANIFEST
    if not manifest.is_file():
        return False
    cur_render = cur_result.get('render_sha256')
    prev_render = prev_result.get('render_sha256')
    if not cur_render or cur_render != sha256_file(manifest) or not prev_render or prev_render == cur_render:
        return False
    if prev_result.get('fix_attempts') or prev_result.get('fix_attempted'):
        return False
    if not has_open_fixable_posts_issue(cur_result, revision):
        return False
    if posts_changed_from_round(cur_result, revision):
        return False
    p_has_posts, p_posts, p_has_thumb, p_thumb = _round_posts_hashes(prev_result)
    c_has_posts, c_posts, c_has_thumb, c_thumb = _round_posts_hashes(cur_result)
    if p_has_posts and c_has_posts and p_posts != c_posts:
        return False
    return not (p_has_thumb and c_has_thumb and p_thumb != c_thumb)


def _latest_product_round(revision: Path, events: list[dict]) -> dict | None:
    log_path = revision / 'reviews/product-review-log.yaml'
    rounds = list(read_yaml(log_path).get('rounds', [])) if log_path.is_file() else []
    committed = [event['recorded_result'] for event in events if isinstance(event.get('recorded_result'), dict)]
    rounds = [*rounds, *_unprojected(rounds, committed)]
    return rounds[-1] if rounds else None


def _evidence_posts_pair(revision: Path, evidence: Mapping[str, Any]) -> tuple[str | None, str | None]:
    pi = evidence.get('product_inputs')
    if isinstance(pi, Mapping):
        files = pi.get('files')
        posts_sha = files.get('posts/posts.yaml') if isinstance(files, Mapping) else None
        thumb_sha = pi.get('thumbnail_sha256')
        return posts_sha, thumb_sha
    return _posts_files_hashes(revision)


def _product_posts_recheck_consumed(
    revision: Path,
    render_sha256: str,
    cur_posts: str | None,
    cur_thumb: str | None,
    posts_hash: str,
    events: list[dict],
) -> bool:
    for event in events:
        if event.get('recheck_posts_sha256') == posts_hash:
            outcome = (event.get('evidence') or {}).get('outcome')
            if 'recorded_result' in event or outcome != 'failed':
                return True
    for event in [*events, *_historical_events(revision, 'product')]:
        res = event.get('recorded_result') or event.get('evidence')
        if (isinstance(res, Mapping)
                and res.get('render_sha256') == render_sha256
                and _round_matches_posts_state(res, cur_posts, cur_thumb)):
            return True
    return False


def product_recheck_hash(revision: Path, status: dict) -> str | None:
    """Find a rebuilt cut eligible for one Station 12 result outside the regular budget."""
    from healthvideo.workflows.external_revision import is_external
    from healthvideo.workflows.product_review import RENDER_MANIFEST

    manifest = revision / RENDER_MANIFEST
    if (not status['exhausted'] or is_external(revision)
            or not manifest.is_file() or not (revision / 'renders/video.mp4').is_file()):
        return None
    render_sha256 = sha256_file(manifest)
    return None if _product_render_reviewed(revision, render_sha256, status['events']) else render_sha256


def product_posts_recheck_hash(revision: Path, status: dict) -> str | None:
    """Find an edited posts/thumbnail state eligible for one Station 12 recheck outside the budget."""
    from healthvideo.workflows.external_revision import is_external
    from healthvideo.workflows.product_review import RENDER_MANIFEST

    manifest = revision / RENDER_MANIFEST
    if (not status['exhausted'] or is_external(revision)
            or not manifest.is_file() or not (revision / 'renders/video.mp4').is_file()):
        return None
    render_sha256 = sha256_file(manifest)
    latest = _latest_product_round(revision, status['events'])
    if latest is None or latest.get('passed') is not False or latest.get('render_sha256') != render_sha256:
        return None
    if not has_open_fixable_posts_issue(latest, revision):
        return None
    if not posts_changed_from_round(latest, revision):
        return None
    cur_posts, cur_thumb = _posts_files_hashes(revision)
    posts_hash = _posts_recheck_digest(render_sha256, cur_posts, cur_thumb)
    if _product_posts_recheck_consumed(
        revision, render_sha256, cur_posts, cur_thumb, posts_hash, status['events'],
    ):
        return None
    return posts_hash


def grant_extra_round(
    revision: Path,
    stage: str,
    *,
    source: str,
    issue_key: str,
    grant_id: str,
    expected_used: int | None = None,
    issue_keys: tuple[str, ...] = (),
) -> dict | None:
    """Grant exactly 1 extra review round for a matched issue with durable audit evidence."""
    _limit(stage)
    source_clean = str(source or '').strip()
    issue_clean = str(issue_key or '').strip()
    gid_clean = str(grant_id or '').strip()
    if not source_clean or not issue_clean or not gid_clean:
        raise ValueError('grant_extra_round requires nonempty source, issue_key, and grant_id')
    with revision_lock(revision / 'reviews/budget'):
        data = _read(revision)
        events = data['stages'].setdefault(stage, _historical_events(revision, stage))
        grants_map = data.setdefault('grants', {})
        stage_grants = grants_map.setdefault(stage, [])
        for existing in stage_grants:
            if existing['grant_id'] == gid_clean:
                return dict(existing)
        used = sum(_counts_as_round(stage, event) for event in events)
        if source_clean == 'auto':
            auto = [row for grants in grants_map.values() for row in grants if row['source'] == 'auto']
            issue_keys = issue_keys or (issue_clean,)
            if (used != expected_used or len(auto) >= MAX_AUTO_ROUNDS_PER_REVISION
                    or any(sum(key in row.get('issue_keys', [row.get('issue_key')]) for row in auto)
                           >= MAX_AUTO_ROUNDS_PER_ISSUE for key in issue_keys)):
                return None
        entry = {
            'grant_id': gid_clean,
            'extra_rounds': 1,
            'source': source_clean,
            'issue_key': issue_clean,
            'at_used': used,
            'granted_at': datetime.now(UTC).isoformat(),
            **({'issue_keys': list(issue_keys)} if issue_keys else {}),
        }
        stage_grants.append(entry)
        write_yaml_atomic(revision / LEDGER, data)
        return dict(entry)


def grant_script_rewrite_rounds(
    revision: Path,
    *,
    source: str,
    issue_key: str,
    rounds: int = 2,
) -> list[dict]:
    """Grant script critic rounds (first check + fix round) when enabled, idempotently."""
    if not enabled(revision):
        return []
    granted: list[dict] = []
    for index in range(1, rounds + 1):
        entry = grant_extra_round(
            revision,
            'script',
            source=source,
            issue_key=issue_key,
            grant_id=f'{issue_key}:{index}',
        )
        if entry is not None:
            granted.append(entry)
    return granted


def consume_review_budget(revision: Path, stage: str, event_id: str) -> int:
    """Reserve one attempt atomically; replay returns its original ordinal."""
    _limit(stage)
    if not isinstance(event_id, str) or not event_id.strip():
        raise ValueError('Review budget event_id must be nonempty')
    with revision_lock(revision / 'reviews/budget'):
        data = _read(revision)
        events = data['stages'].setdefault(stage, _historical_events(revision, stage))
        for index, event in enumerate(events):
            if event['event_id'] == event_id:
                return index + 1
        status = review_budget_status(revision, stage)
        event = {'event_id': event_id, 'consumed_at': datetime.now(UTC).isoformat()}
        if status['exhausted']:
            recheck_hash = product_recheck_hash(revision, status) if stage == 'product' else None
            posts_recheck = (
                product_posts_recheck_hash(revision, status)
                if stage == 'product' and recheck_hash is None
                else None
            )
            if recheck_hash is not None:
                event['recheck_render_sha256'] = recheck_hash
            elif posts_recheck is not None:
                event['recheck_posts_sha256'] = posts_recheck
            else:
                raise ReviewBudgetExhausted(revision, status)
        events.append(event)
        write_yaml_atomic(revision / LEDGER, data)
        return len(events)


def record_evidence(revision: Path, stage: str, event_id: str, evidence: dict, *,
                    result: bool = False) -> None:
    with revision_lock(revision / 'reviews/budget'):
        data = _read(revision)
        for event in data['stages'][stage]:
            if event['event_id'] == event_id:
                if result:
                    if 'recorded_result' in event:
                        return
                    if not isinstance(evidence.get('passed'), bool):
                        raise ValueError('Review result requires a boolean passed verdict')
                    input_hash = evidence.get('script_sha256') or evidence.get('render_sha256')
                    if stage == 'visual':
                        index = revision / 'reviews/visual/candidates.yaml'
                        if index.is_file():
                            input_hash = sha256_file(index)
                    if (not event.get('report_sha256') or not isinstance(input_hash, str)
                            or not re.fullmatch(r'[0-9a-f]{64}', input_hash)):
                        raise ValueError('Review result requires a report binding and input hash')
                    # Check again under the ledger lock: a concurrent result may have used the last round.
                    recheck_hash = event.get('recheck_render_sha256') if stage == 'product' else None
                    recheck_posts_hash = event.get('recheck_posts_sha256') if stage == 'product' else None
                    if recheck_hash:
                        if input_hash != recheck_hash:
                            raise ValueError('Station 12 recheck result does not match its reserved render')
                        events = data['stages'][stage]
                        if _product_render_reviewed(revision, recheck_hash, events):
                            raise ReviewBudgetExhausted(revision, review_budget_status(revision, stage))
                    elif recheck_posts_hash:
                        ev_posts, ev_thumb = _evidence_posts_pair(revision, evidence)
                        actual_posts_hash = _posts_recheck_digest(input_hash, ev_posts, ev_thumb)
                        if actual_posts_hash != recheck_posts_hash:
                            raise ValueError('Station 12 posts recheck result does not match its reserved posts')
                        events = data['stages'][stage]
                        other_events = [item for item in events if item['event_id'] != event_id]
                        if _product_posts_recheck_consumed(
                            revision, input_hash, ev_posts, ev_thumb, recheck_posts_hash, other_events,
                        ):
                            raise ReviewBudgetExhausted(revision, review_budget_status(revision, stage))
                        event['posts_sha256'] = recheck_posts_hash
                    elif stage != 'visual' or (
                        evidence['passed'] is False and not _is_exempt_visual_result(stage, evidence)
                    ):
                        require_available(revision, stage)
                    event['input_sha256'] = input_hash
                    event['recorded_result'] = evidence
                event['evidence'] = {**event.get('evidence', {}), **evidence}
                write_yaml_atomic(revision / LEDGER, data)
                return
        raise ValueError('Unknown budget event')


class ReviewBudgetExhausted(incidents.ValidationIncidentError):
    """A failed stage remains blocked; this brief asks for guidance, never approval."""

    def __init__(self, revision: Path, status: dict):
        role = ROLES.get(status['stage'], 'repair_engineer')
        self.brief = {
            'assigned_role': role, 'policy': D4_EXHAUSTED_POLICY, 'passed': False,
            'stage': status['stage'], 'used': status['used'], 'limit': status['limit'],
            'repeated_issues': status['repeated_issues'], 'evidence_path': str(revision / LEDGER),
            'events': [{'event_id': e['event_id'], 'consumed_at': e.get('consumed_at'),
                        'issues': e.get('evidence', {}).get('issues', []),
                        'outcome': e.get('evidence', {}).get('outcome', 'interrupted_or_legacy'),
                        'detail': e.get('evidence', {}).get('detail', ''),
                        'cause': e.get('evidence', {}).get('cause', ''),
                        'incident': e.get('evidence', {}).get('incident', {})}
                       for e in status['events']],
            'request': 'Route the open issues to a permitted owner, then use bounded review credit or a dev ticket.',
        }
        message = (f'Review budget exhausted: {status["stage"]}; '
                         f'{status["used"]}/{status["limit"]}; {D4_EXHAUSTED_POLICY}; '
                         f'assigned_role={role}; evidence={revision / LEDGER}; '
                         f'issues={status["repeated_issues"]}. {self.brief["request"]}')
        stage = status['stage']
        super().__init__(incidents.Incident(
            revision.name if revision.name.isdecimal() else '', f'{stage}_review',
            f'review_budget.exhausted.{stage}', incidents.Target(file=LEDGER, field=stage),
            '', 'content_quality', message, (LEDGER,),
            {'usage': [status['used'], status['limit']], 'issues': status['repeated_issues']},
        ))


def require_available(revision: Path, stage: str) -> None:
    status = review_budget_status(revision, stage)
    if status['exhausted']:
        raise ReviewBudgetExhausted(revision, status)


def finish_attempt(revision: Path, stage: str, event_id: str, *,
                   outcome: str, detail: str, report: Path | None = None) -> None:
    """Persist invocation outcome, including a report binding across process restart."""
    with revision_lock(revision / 'reviews/budget'):
        data = _read(revision)
        event = next(e for e in data['stages'][stage] if e['event_id'] == event_id)
        event['evidence'] = {'outcome': outcome, 'detail': detail}
        if report is not None and report.is_file():
            event['report_sha256'] = sha256_file(report)
            event['report_path'] = report.relative_to(revision).as_posix()
        write_yaml_atomic(revision / LEDGER, data)


def report_event(revision: Path, stage: str, report: Path, *, event_id: str | None = None,
                 allow_recorded: bool = False) -> str:
    """Match the invocation ID; the digest validates its bound output, never its identity."""
    if report.is_file():
        digest = sha256_file(report)
        events = review_budget_status(revision, stage)['events']
        for event in events:
            if event_id is not None and event['event_id'] != event_id:
                continue
            if event.get('report_sha256') == digest and 'recorded_result' not in event:
                return event['event_id']
        if allow_recorded:
            for event in reversed(events):
                if event.get('report_sha256') == digest:
                    return event['event_id']
    raise ValueError(f'Review budget reservation missing for {stage}; no critic result accepted')


def recorded_result(revision: Path, stage: str, event_id: str | None) -> dict | None:
    if event_id is None:
        return None
    return next((e.get('recorded_result') for e in review_budget_status(revision, stage)['events']
                 if e['event_id'] == event_id), None)


def is_product_recheck(revision: Path, event_id: str) -> bool:
    return any(
        event['event_id'] == event_id
        and (event.get('recheck_render_sha256') or event.get('recheck_posts_sha256'))
        for event in _read(revision)['stages'].get('product', [])
    )


def _committed_results(ledger: dict, stage: str) -> list[dict]:
    return [event['recorded_result'] for event in ledger['stages'].get(stage, [])
            if 'recorded_result' in event]


def _unprojected(rounds: list[dict], results: list[dict]) -> list[dict]:
    known = {row.get('budget_event_id') for row in rounds}
    return [item for item in results if item.get('budget_event_id') not in known]


def unprojected_results(revision: Path, stage: str, rounds: list[dict]) -> list[dict]:
    """Read results already committed to the budget but absent from the review log."""
    if not enabled(revision):
        return []
    return _unprojected(rounds, _committed_results(_read(revision), stage))


def _recover_results(revision: Path) -> None:
    """Replay committed result journals into missing canonical history, never re-score."""
    ledger = _read(revision)
    for stage in ('script', 'product'):
        results = _committed_results(ledger, stage)
        if not results:
            continue
        path = revision / f'reviews/{stage}-review-log.yaml'
        log = read_yaml(path) if path.is_file() else {'version': 1, 'rounds': [], 'submitted': 0}
        rounds = log.get('rounds', [])
        if missing := _unprojected(rounds, results):
            log['rounds'] = [*rounds, *missing]
            write_yaml_atomic(path, log)


def recover_results(revision: Path) -> None:
    if enabled(revision):
        with revision_lock(revision / 'reviews/results'):
            _recover_results(revision)


def serialized_record(function):
    """Serialize R5 result claims and history writes; preserve legacy entry points."""
    @wraps(function)
    def record(path: Path, *args, **kwargs):
        revision = (resolve_project_layout(path).artifact_root
                    if (path / 'project.yaml').is_file() else path)
        if not enabled(revision):
            return function(path, *args, **kwargs)
        with revision_lock(revision / 'reviews/results'):
            _recover_results(revision)
            return function(path, *args, **kwargs)
    return record
