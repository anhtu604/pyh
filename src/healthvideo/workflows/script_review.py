"""Bounded script review: a critic agent scores, Python decides rewrite or submit."""

from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from healthvideo.storage.files import (
    canonical_json_hash,
    read_agent_yaml,
    read_yaml,
    sha256_file,
    validate_agent_text,
    write_yaml_atomic,
)
from healthvideo.storage.project_layout import resolve_project_layout
from healthvideo.workflows import (
    auto_resolution,
    incidents,
    review_budget,
    scoped_review,
)
from healthvideo.workflows.adopt_r5 import r5_active
from healthvideo.workflows.decision_card import (
    MAX_DECISIONS,
    Decision,
    validate_decisions,
)

REPORT = 'reviews/script-review.yaml'
LOG = 'reviews/script-review-log.yaml'
REREVIEW_FILE = 'reviews/script-rereview.yaml'
PASS_SCORE = 7
MAX_REVIEWS = 2
MAX_CYCLES = 3
CYCLE_LIMIT_REASON = f'Trạm 07 chưa đạt sau {MAX_CYCLES} chu kỳ'
CRITERIA: dict[str, str] = {
    'giong_nguoi_that': 'Giọng người thật, không lộ ngôn ngữ rào đón nguồn',
    'nhip_cau': 'Nhịp câu đa dạng, không lặp khuôn rào đón',
    'khong_lap_y': 'Không lặp ý, phần cơ chế gọn',
    'hinh_anh': 'Hình ảnh so sánh đời thường dễ hiểu',
    'ca_tinh': 'Vui, hài, châm biếm đúng đối tượng, không như nghe giảng',
    'dung_yeu_cau': 'Bám câu hỏi, ghi chú bác sĩ và đúng nghĩa claim',
}
ScriptAction = Literal['script_review', 'draft', 'submit_medical', 'wait_doctor', 'retry_auto']
class ScriptIssue(BaseModel):
    model_config = ConfigDict(extra='forbid')

    line: str
    criterion: str
    problem: str = Field(min_length=1)
    fix: str = Field(min_length=1)
    issue_id: str = ''
    blocking_safety: bool = False
    requires_medical_change: bool = Field(default=False, exclude_if=lambda value: not value)
    related_lines: list[str] = Field(default_factory=list)


class ResolvedScriptIssue(BaseModel):
    model_config = ConfigDict(extra='forbid')

    line: str
    criterion: str


class KeyPoint(BaseModel):
    model_config = ConfigDict(extra='forbid')

    where: str
    claim_id: str | None = None
    point: str
    risk: str

    @field_validator('point')
    @classmethod
    def limit_point_words(cls, value: str) -> str:
        if len(value.split()) > 40:
            raise ValueError('Mỗi key point tối đa 40 từ.')
        return value


class ScriptReviewReport(BaseModel):
    model_config = ConfigDict(extra='forbid')

    scores: dict[str, int]
    summary: str = Field(min_length=1)
    issues: list[ScriptIssue] = Field(default_factory=list)
    dropped_issues: list[dict] = Field(default_factory=list)
    resolved_issues: list[ResolvedScriptIssue] = Field(default_factory=list)
    checked: list[str] = Field(default_factory=list)
    decisions: list[Decision] = Field(default_factory=list)
    key_points: list[KeyPoint] = Field(default_factory=list, max_length=10)
    issue_statuses: dict[str, Literal['resolved', 'still_open']] = Field(default_factory=dict)
    overall: str = ''

    _normalize_issue_statuses = field_validator('issue_statuses', mode='before')(
        scoped_review.normalize_issue_statuses
    )


def _root(project: Path) -> Path:
    return resolve_project_layout(project).artifact_root


def script_path(project: Path) -> Path:
    return _root(project) / 'script/script.yaml'


def script_hash(project: Path) -> str:
    return canonical_json_hash(read_yaml(script_path(project)))


def review_bundle_hash(project: Path) -> str:
    """Hash the complete review bundle read by script_critic."""
    root = _root(project)
    files = {
        rel: sha256_file(root / rel)
        for rel in ('script/outline.yaml', 'evidence/ledger.yaml', 'explainer/explainer.yaml')
        if (root / rel).is_file()
    }
    return canonical_json_hash({'script_sha256': script_hash(project), 'files': files})


def rubric_version(root: Path) -> str:
    """Identify the active Station 07 rubric version."""
    digest = canonical_json_hash({
        'criteria': sorted(CRITERIA.items()),
        'pass_score': PASS_SCORE,
        'max_decisions': MAX_DECISIONS,
        'r5': r5_active(root),
    })
    return f'script:{digest[:16]}'


def explicit_rereview_reason(project: Path) -> str | None:
    """Return explicit dev-lead/doctor re-review reason if recorded for Station 07."""
    root = _root(project)
    marker = root / REREVIEW_FILE
    if marker.is_file():
        try:
            data = read_yaml(marker)
            reason = str(data.get('reason') or '').strip() if isinstance(data, dict) else ''
            if reason:
                return reason
        except (OSError, TypeError, ValueError, yaml.YAMLError):
            pass
    try:
        layout = resolve_project_layout(project)
        guidance_path = project.parents[1] / 'topics/logs' / project.name / 'leader-guidance.yaml'
        if guidance_path.is_file():
            from healthvideo.workflows.guidance import read

            guidance = read(guidance_path, project, layout.manifest.active_revision)
            if (isinstance(guidance, dict)
                    and guidance.get('revision') == layout.manifest.active_revision
                    and guidance.get('step') == 'script_review'):
                reason = str(guidance.get('rereview_reason') or guidance.get('reason')
                             or guidance.get('brief') or '').strip()
                if reason:
                    return reason
    except (OSError, TypeError, ValueError, IndexError, yaml.YAMLError):
        pass
    wf_path = root / 'workflow.yaml'
    if wf_path.is_file():
        try:
            wf = read_yaml(wf_path)
            reason = str(wf.get('rereview_reason') or '').strip() if isinstance(wf, dict) else ''
            if reason:
                return reason
        except (OSError, TypeError, ValueError, yaml.YAMLError):
            pass
    return None


def request_rereview(project: Path, *, reason: str, requested_by: str = 'dev_lead') -> Path:
    """Record an explicit Station 07 re-review reason for the current bundle."""
    clean = str(reason or '').strip()
    if not clean:
        raise ValueError('Yêu cầu chấm lại phải ghi rõ lý do.')
    root = _root(project)
    path = root / REREVIEW_FILE
    write_yaml_atomic(path, {
        'version': 1,
        'reason': clean,
        'requested_by': str(requested_by or 'dev_lead').strip(),
        'bundle_sha256': review_bundle_hash(project),
        'rubric_version': rubric_version(root),
    })
    return path


def reusable_review(project: Path, *, rereview_reason: str | None = None) -> dict | None:
    """Return an existing valid Station 07 report when bundle hash + rubric version match (Q8)."""
    if str(rereview_reason or '').strip() or explicit_rereview_reason(project):
        return None
    from healthvideo.workflows import change_request

    if (project / 'project.yaml').is_file() and change_request.pending(project):
        return None
    root = _root(project)
    review_budget.recover_results(root)
    log = _log(root)
    start = max(int(log.get('submitted', 0)), int(log.get('guidance_start', 0)))
    rounds = list(log.get('rounds', []))[start:]
    if not rounds:
        return None
    latest = rounds[-1]
    if latest.get('script_sha256') != script_hash(project):
        return None
    if latest.get('bundle_sha256') != review_bundle_hash(project):
        return None
    if latest.get('rubric_version') != rubric_version(root):
        return None
    try:
        report = ScriptReviewReport.model_validate({
            key: latest[key] for key in ScriptReviewReport.model_fields if key in latest
        })
        script = read_yaml(script_path(project))
        _validated(report, {str(line.get('id')) for line in script.get('lines', [])})
    except (OSError, TypeError, ValueError, yaml.YAMLError):
        return None
    return dict(latest)


def _rounds(root: Path) -> list[dict]:
    path = root / LOG
    return list(read_yaml(path).get('rounds', [])) if path.is_file() else []


def _log(root: Path) -> dict:
    path = root / LOG
    return read_yaml(path) if path.is_file() else {}


def _cycle(root: Path) -> list[dict]:
    log = _log(root)
    start = max(int(log.get('submitted', 0)), int(log.get('cycle_start', 0)))
    return list(log.get('rounds', []))[start:]


def reset_for_doctor_guidance(
    project: Path,
    request_id: str,
    *,
    require_script_rewrite: bool = True,
) -> None:
    """A new confirmed chat request grants three fresh cycles, once per request."""
    root = _root(project)
    log = _log(root)
    if log.get('doctor_guidance_id') == request_id:
        if not require_script_rewrite and 'rewrite_pending_hash' in log:
            updated = dict(log)
            updated.pop('rewrite_pending_hash', None)
            write_yaml_atomic(root / LOG, updated)
        return
    count = len(log.get('rounds', []))
    baseline = (dict(log['rounds'][-1]) if count else None)
    if baseline:
        baseline['issues'] = [scoped_review.identify(item, 'line') for item in baseline['issues']]
        baseline['snapshot'] = {'script/script.yaml': script_path(project).read_bytes().decode('utf-8')}
    updated = {
        **log, 'version': 1, 'cycles': 1, 'cycle_start': count,
        'guidance_start': count, 'doctor_guidance_id': request_id,
        'guidance_baseline': baseline,
    }
    if require_script_rewrite:
        updated['rewrite_pending_hash'] = script_hash(project)
    else:
        updated.pop('rewrite_pending_hash', None)
    write_yaml_atomic(root / LOG, updated)


def in_rewrite_loop(project: Path) -> bool:
    """Defer visual/voice work after rejection, across automatic cycle boundaries."""
    log = _log(_root(project))
    start = max(int(log.get('submitted', 0)), int(log.get('guidance_start', 0)))
    return any(not row['passed'] for row in log.get('rounds', [])[start:])


def mark_submitted(artifact_root: Path) -> None:
    """Keep history visible while resetting the critic budget for the next submission."""
    rounds = _rounds(artifact_root)
    write_yaml_atomic(artifact_root / LOG,
                      {'version': 1, 'rounds': rounds, 'submitted': len(rounds)})
    from healthvideo.workflows.rework import PLAN

    (artifact_root / PLAN).unlink(missing_ok=True)


def next_script_action(
    project: Path,
    *,
    root: Path | None = None,
    create_question: bool = True,
) -> ScriptAction:
    """Choose the next step for a draft_ready script from the recorded rounds."""
    artifact_root = _root(project)
    review_budget.recover_results(artifact_root)
    from healthvideo.workflows.external_revision import is_external

    if is_external(artifact_root):
        rounds = _rounds(artifact_root)
        if not rounds or rounds[-1].get('script_sha256') != script_hash(project):
            return 'script_review'
        require_passed_review(project)
        return 'submit_medical'
    log = _log(artifact_root)
    current = script_hash(project)
    if review_budget.enabled(artifact_root):
        all_rounds = _rounds(artifact_root)
        if not (all_rounds and all_rounds[-1].get('passed')
                and all_rounds[-1].get('script_sha256') == current):
            review_budget.require_available(artifact_root, 'script')
    active = _rounds(artifact_root)[max(int(log.get('submitted', 0)),
                                        int(log.get('guidance_start', 0))):]
    stuck = scoped_review.stuck(active)
    latest = active[-1] if active else {}
    status = review_budget.review_budget_status(artifact_root, 'script')
    pending_grant = any(grant['source'] == 'auto' and grant.get('at_used') == status['used']
                        for grant in status['grants'])
    if stuck and not pending_grant and not latest['passed']:
        if not create_question:
            return 'retry_auto'
        issues = auto_resolution.review_issues(artifact_root, 'script')
        failure = auto_resolution.review_failure(project, 'script', issues)
        result = auto_resolution.auto_resolve(root or project.resolve().parents[1], project.name,
                                              failure, stage='script', issues=issues)
        return 'wait_doctor' if result.question_id else 'retry_auto'
    if pending_grant and latest and latest.get('script_sha256') != current:
        return 'script_review'
    if log.get('rewrite_pending_hash') == current:
        return 'draft'
    rounds = _cycle(artifact_root)
    if rounds and not rounds[-1]['passed'] and len(rounds) >= MAX_REVIEWS:
        cycles = int(log.get('cycles', 1))
        if cycles < MAX_CYCLES:
            rewritten = current != rounds[-1]['script_sha256']
            updated = {
                **log, 'cycles': cycles + 1, 'cycle_start': len(log['rounds']),
            }
            if rewritten:
                updated.pop('rewrite_pending_hash', None)
            else:
                updated['rewrite_pending_hash'] = current
            write_yaml_atomic(artifact_root / LOG, updated)
            return 'script_review' if rewritten else 'draft'
        stuck = ', '.join(f'{CRITERIA[key]} ({score}/10)'
                          for key, score in rounds[-1]['scores'].items() if score < PASS_SCORE)
        if not stuck:
            stuck = 'còn quá 5 điểm khó cần bác sĩ quyết định'
        start = max(int(log.get('submitted', 0)), int(log.get('guidance_start', 0)))
        total = len(log['rounds']) - start
        raise incidents.validation_error("script_review", "script_review.editorial_stop",
                    incidents.Target(file=LOG),
                    f'{CYCLE_LIMIT_REASON} ({total} vòng); tiêu chí kẹt: {stuck}. '
                         'Xưởng chuyển các issue còn mở sang luồng tự xử lý.', klass='content_quality')
    if not rounds:
        # Resubmitting a byte-identical script (e.g. after a storyboard-only reopen) keeps its
        # passed review; a new critic round would only burn the revision budget. A pending
        # change request still forces a fresh review.
        from healthvideo.workflows import change_request

        rounds = _rounds(artifact_root)[-1:]
        if not (rounds and rounds[-1]['passed']) or change_request.pending(project):
            return 'script_review'
    if rounds[-1]['script_sha256'] != current:
        return 'script_review'
    if rounds[-1]['passed']:
        require_passed_review(project)
        return 'submit_medical'
    return 'draft'


def external_review_needed(project: Path) -> bool:
    artifact_root = _root(project)
    rounds = _rounds(artifact_root)
    rounds = [*rounds, *review_budget.unprojected_results(artifact_root, "script", rounds)]
    return not rounds or rounds[-1].get("script_sha256") != script_hash(project)


def require_passed_review(project: Path, *, recover: bool = True) -> None:
    """Require a current pass, or a valid non-safety advisory round for external cuts."""
    artifact_root = _root(project)
    if recover:
        review_budget.recover_results(artifact_root)
    rounds = _rounds(artifact_root)
    if not recover:
        rounds = [*rounds, *review_budget.unprojected_results(artifact_root, "script", rounds)]
    if not rounds:
        raise ValueError('Trạm 07 chưa có kết quả kiểm duyệt kịch bản.')
    latest = rounds[-1]
    if latest.get('script_sha256') != script_hash(project):
        raise ValueError('Trạm 07 cần kiểm duyệt lại kịch bản hiện hành.')
    report = ScriptReviewReport.model_validate({
        key: latest[key] for key in ScriptReviewReport.model_fields if key in latest
    })
    script = read_yaml(script_path(project))
    _validated(report, {str(line.get('id')) for line in script.get('lines', [])})
    from healthvideo.workflows.external_revision import is_external

    if is_external(_root(project)):
        if any(i.blocking_safety for i in report.issues):
            raise ValueError('Trạm 07 có lỗi an toàn đang mở; bác sĩ cần xem và sửa ở nguồn.')
        return
    if (latest.get('passed') is not True
            or any(score < PASS_SCORE for score in report.scores.values())
            or len(report.decisions) > MAX_DECISIONS
            or any(i.blocking_safety for i in report.issues)):
        raise ValueError('Trạm 07 chưa đạt; chưa được nộp bác sĩ duyệt y khoa.')


def _validated(report: ScriptReviewReport, line_ids: set[str]) -> None:
    validate_decisions(report.decisions, line_ids)
    if len({item.where for item in report.key_points}) != len(report.key_points):
        raise ValueError('Dòng key_points không được trùng.')
    for item in report.key_points:
        if item.where not in line_ids:
            raise ValueError(f'Dòng không có trong kịch bản: {item.where}')
    if set(report.scores) != set(CRITERIA):
        missing_keys = sorted(set(CRITERIA) - set(report.scores))
        extra_keys = sorted(set(report.scores) - set(CRITERIA))
        parts = []
        if missing_keys:
            parts.append('thiếu: ' + ', '.join(missing_keys))
        if extra_keys:
            parts.append('thừa: ' + ', '.join(extra_keys))
        detail = f" ({'; '.join(parts)})" if parts else ''
        raise ValueError(f'Báo cáo chấm kịch bản phải có đủ đúng các tiêu chí{detail}.')
    bad_scores = [f'{key}={score}' for key, score in report.scores.items() if not 1 <= score <= 10]
    if bad_scores:
        raise ValueError(f"Điểm chấm kịch bản phải từ 1 đến 10 ({', '.join(bad_scores)}).")
    for issue in report.issues:
        if issue.criterion not in CRITERIA:
            raise ValueError(f'Tiêu chí không tồn tại: {issue.criterion}')
        if issue.line not in line_ids:
            raise ValueError(f'Dòng không có trong kịch bản: {issue.line}')
        if not set(issue.related_lines).issubset(line_ids):
            raise ValueError('Related lines must identify real script lines')
    open_keys = {(issue.line, issue.criterion) for issue in report.issues}
    for issue in report.resolved_issues:
        if issue.line not in line_ids or issue.criterion not in CRITERIA:
            raise ValueError('Lỗi đã sửa phải trỏ tới dòng và tiêu chí có thật.')
        if (issue.line, issue.criterion) in open_keys:
            raise ValueError('Một lỗi không thể vừa còn mở vừa đã sửa.')
    covered = {issue.criterion for issue in report.issues}
    missing = [key for key, score in report.scores.items()
               if score < PASS_SCORE and key not in covered]
    if missing:
        raise ValueError('Tiêu chí chưa đạt thiếu chỗ cần sửa: ' + ', '.join(missing))


@review_budget.serialized_record
def record_review(project: Path, reviewed_hash: str, *, event_id: str | None = None) -> dict:
    """Validate the critic's report, append it to the log and consume the report."""
    root = _root(project)
    current = script_hash(project)
    if current != reviewed_hash:
        raise ValueError('Agent chấm điểm không được sửa kịch bản.')
    budget_event = None
    if review_budget.enabled(root):
        recorded = review_budget.recorded_result(root, 'script', event_id)
        if recorded is not None:
            return recorded
        budget_event = review_budget.report_event(
            root, 'script', root / REPORT, event_id=event_id)
    report_file = root / REPORT
    if not report_file.is_file():
        raise ValueError('Agent chấm điểm chưa ghi báo cáo (thiếu reviews/script-review.yaml).')
    try:
        report = ScriptReviewReport.model_validate(read_agent_yaml(report_file))
    except yaml.YAMLError as exc:
        raise ValueError(f'Báo cáo chấm kịch bản sai YAML: {exc}') from exc
    script = read_yaml(script_path(project))
    line_ids = {str(line.get('id')) for line in script.get('lines', [])}
    for issue in report.issues:
        if issue.line not in line_ids or not set(issue.related_lines).issubset(line_ids):
            raise ValueError(f'Dòng không có trong kịch bản: {issue.line}; related_lines={issue.related_lines}')
    rounds = _rounds(root)
    log = _log(root)
    start = max(int(log.get('submitted', 0)), int(log.get('guidance_start', 0)))
    previous, failed_round = _comparison_baseline(project, log)
    base_allowed = _editable_lines(previous) if previous else set()
    coordinator_edits = (
        _matching_coordinator_edits(log, previous, current)
        if previous and not previous.get('whole_script') and (base_allowed or failed_round)
        else []
    )
    coordinator_lines = {line for item in coordinator_edits for line in item['lines']}
    prepend_lines = set(previous.get('prepend_lines') or ()) if previous else set()
    # A failed round without issues (decisions only) still freezes every accepted line.
    allowed = base_allowed | coordinator_lines | prepend_lines
    structural_allowed = coordinator_lines | prepend_lines
    if previous and not previous.get('whole_script') and (allowed or failed_round):
        scoped_review.check_script(
            previous['snapshot']['script/script.yaml'].encode('utf-8'),
            script_path(project).read_bytes(),
            allowed,
            allow_add_remove=structural_allowed or None,
        )
    has_extra_scope = bool(
        previous and (previous.get('scope', {}).get('script/script.yaml') or coordinator_lines or prepend_lines)
    )
    report = ScriptReviewReport.model_validate(scoped_review.reconcile(
        previous if not (previous and previous.get('whole_script')) else None,
        report.model_dump(mode='json'), 'line',
        closed=rounds[-1].get('conference_dropped', []) if len(rounds) > start else [],
        scope=allowed if has_extra_scope else None,
    ))
    if not report.key_points:
        # Scoped critics may omit these; older intermediate rounds may have none either.
        points = next((row['key_points'] for row in reversed(rounds)
                       if row.get('key_points')), [])
        live = {str(line.get('id')) for line in script.get('lines', [])}  # writer may have deleted a carried line
        report.key_points = [KeyPoint.model_validate(item) for item in points if item["where"] in live]
    _validated(report, {str(line.get('id')) for line in script.get('lines', [])})
    entry = {
        'round': len(rounds) + 1,
        'script_sha256': current,
        'bundle_sha256': review_bundle_hash(project),
        'rubric_version': rubric_version(root),
        'passed': (all(score >= PASS_SCORE for score in report.scores.values())
                   and len(report.decisions) <= MAX_DECISIONS
                   and not any(i.blocking_safety for i in report.issues)),
        **report.model_dump(mode='json'),
        'snapshot': {'script/script.yaml': script_path(project).read_bytes().decode('utf-8')},
    }
    if budget_event:
        entry['budget_event_id'] = budget_event
        review_budget.record_evidence(root, 'script', budget_event, entry, result=True)
    log = read_yaml(root / LOG) if (root / LOG).is_file() else {}
    log.pop('rewrite_pending_hash', None)
    write_yaml_atomic(root / LOG, {**log, 'version': 1, 'rounds': [*rounds, entry],
                                 'cycles': int(log.get('cycles', 1)),
                                 'submitted': int(log.get('submitted', 0))})
    (root / REREVIEW_FILE).unlink(missing_ok=True)
    report_file.unlink()
    return entry


def _comparison_baseline(project: Path, log: dict) -> tuple[dict | None, bool]:
    """Select the comparison round using the exact same policy as record_review."""
    rounds = list(log.get('rounds', []))
    start = max(int(log.get('submitted', 0)), int(log.get('guidance_start', 0)))
    previous = (
        rounds[-1]
        if len(rounds) > start and rounds[-1].get('snapshot') and not rounds[-1]['passed']
        else None
    )
    failed_round = previous is not None
    if previous is None:
        previous = medical_baseline(project) or log.get('guidance_baseline')
    return previous, failed_round


def _valid_round_number(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _matching_coordinator_edits(
    log: dict, previous: dict | None, current_hash: str
) -> list[dict]:
    """Return coordinator_edits entries matching both the active script hash and base round."""
    if previous is None or previous.get('whole_script'):
        return []
    base_round = _valid_round_number(previous.get('round'))
    if base_round is None:
        return []
    raw = log.get('coordinator_edits')
    if not isinstance(raw, list):
        return []
    matched: list[dict] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        if _valid_round_number(item.get('base_round')) != base_round:
            continue
        if item.get('script_sha256') != current_hash:
            continue
        lines = item.get('lines')
        if (
            not isinstance(lines, list)
            or not lines
            or not all(isinstance(line, str) and line.strip() for line in lines)
        ):
            continue
        reason = item.get('reason')
        at = item.get('at')
        if (
            not isinstance(reason, str)
            or not reason.strip()
            or not isinstance(at, str)
            or not at.strip()
        ):
            continue
        matched.append(item)
    return matched


@review_budget.serialized_record
def record_coordinator_edit(project: Path, line_ids: Iterable[str], reason: str) -> dict:
    """Record intentional pre-gate script edits verified against the comparison snapshot."""
    from healthvideo.workflows.gate_review import MEDICAL_APPROVAL_ARTIFACT

    root = _root(project)
    if (root / MEDICAL_APPROVAL_ARTIFACT).exists():
        raise ValueError(
            'Revision đã có duyệt y khoa; sau cổng y khoa cần đi đường mở lại cổng '
            'thay vì ghi nhận sửa trực tiếp.'
        )
    clean_reason = str(reason or '').strip()
    if not clean_reason:
        raise ValueError('Phải ghi lý do sửa kịch bản (--reason).')
    validate_agent_text(clean_reason, 'reason')

    if isinstance(line_ids, str):
        raw_lines = [part.strip() for part in line_ids.split(',') if part.strip()]
    else:
        items = sorted(line_ids) if isinstance(line_ids, (set, frozenset)) else list(line_ids)
        raw_lines = []
        for item in items:
            if not isinstance(item, str) or not item.strip():
                raise ValueError('Mỗi ID dòng trong --lines phải là chuỗi không rỗng.')
            raw_lines.append(item.strip())
    declared_list = list(dict.fromkeys(raw_lines))
    if not declared_list:
        raise ValueError('Phải khai báo ít nhất một ID dòng đã sửa (--lines).')

    log = _log(root)
    previous, failed_round = _comparison_baseline(project, log)
    if previous is None:
        raise ValueError(
            'Chưa có vòng so sánh để ghi nhận sửa kịch bản; lượt chấm kế tiếp sẽ chấm toàn bài.'
        )
    if previous.get('whole_script'):
        raise ValueError('Vòng so sánh hiện tại là chấm toàn bài; không cần ghi nhận sửa kịch bản.')
    snapshot_text = (previous.get('snapshot') or {}).get('script/script.yaml')
    if not isinstance(snapshot_text, str) or not snapshot_text:
        raise ValueError('Vòng so sánh hiện tại không có snapshot script/script.yaml.')
    base_round = _valid_round_number(previous.get('round'))
    if base_round is None:
        raise ValueError('Vòng so sánh hiện tại thiếu số vòng (round) hợp lệ.')
    base_allowed = _editable_lines(previous)
    if not failed_round and not base_allowed:
        raise ValueError('Vòng so sánh hiện tại không khóa phạm vi dòng kịch bản.')

    diff = scoped_review.diff_script(snapshot_text.encode('utf-8'), script_path(project).read_bytes())
    modified = set(diff['modified'])
    added = set(diff['added'])
    removed = set(diff['removed'])
    actual_changed = modified | added | removed
    if not actual_changed:
        raise ValueError('Kịch bản hiện hành không có dòng nào thay đổi so với snapshot vòng so sánh.')

    declared = set(declared_list)
    unchanged = sorted(declared - actual_changed)
    if unchanged:
        raise ValueError('Danh sách --lines liệt kê dòng không đổi: ' + ', '.join(unchanged))

    undeclared_added = sorted(added - declared)
    undeclared_removed = sorted(removed - declared)
    if undeclared_added or undeclared_removed:
        parts = []
        if undeclared_added:
            parts.append('thêm ' + ', '.join(undeclared_added))
        if undeclared_removed:
            parts.append('xóa ' + ', '.join(undeclared_removed))
        raise ValueError('Kịch bản có thêm/xóa dòng chưa khai báo: ' + '; '.join(parts))

    missing_modified = sorted((modified - base_allowed) - declared)
    if missing_modified:
        raise ValueError('Danh sách --lines thiếu dòng đã đổi: ' + ', '.join(missing_modified))

    entry = {
        'lines': declared_list,
        'reason': clean_reason,
        'at': datetime.now().astimezone().isoformat(),
        'script_sha256': script_hash(project),
        'base_round': base_round,
    }
    existing_edits = list(log.get('coordinator_edits') or [])
    write_yaml_atomic(
        root / LOG,
        {**log, 'version': int(log.get('version', 1)), 'coordinator_edits': [*existing_edits, entry]},
    )
    return entry


def _editable_lines(baseline: dict) -> set[str]:
    return set(baseline.get('scope', {}).get('script/script.yaml', ())) | {
        line for item in baseline['issues'] for line in [item['line'], *item.get('related_lines', [])]
    }


def revision_notes(project: Path) -> str:
    """Merge open issues from three recent reports; explicit resolutions remove them."""
    rounds = _rounds(_root(project))
    if not rounds:
        return ''
    latest = rounds[-1]
    if latest.get('snapshot'):
        return incremental_context(project, writer=True)
    recent = rounds[-3:]
    issues = {}
    for row in recent:
        for item in row.get('resolved_issues', []):
            issues.pop((item['line'], item['criterion']), None)
        for item in row['issues']:
            issues[item['line'], item['criterion']] = item
    rows = [f"- {item['line']} ({CRITERIA[item['criterion']]}): {item['problem']} "
            f"Hướng sửa: {item['fix']}" for item in issues.values()]
    trends = [f"- {label}: " + ' → '.join(str(row['scores'][key]) for row in recent)
              for key, label in CRITERIA.items()]
    if len(latest.get('decisions', [])) > MAX_DECISIONS:
        rows.append('Còn quá 5 điểm khó: tự xử lý các lỗi thuộc thẩm quyền; '
                    'không tự quyết điểm cần bác sĩ. Xếp điểm nặng nhất trước.')
    return '\n'.join([f"Biên tập viên chấm lần {latest['round']}: {latest['summary']}",
                      'Lỗi còn mở (tối đa 3 vòng gần nhất, vòng mới nhất thắng):', *rows,
                      'Xu hướng điểm (cũ → mới):', *trends,
                      ('Chỉ sửa các dòng trong danh sách lỗi và dòng kề cần nối ý; '
                       'giữ nguyên id dòng; không thêm dòng mới lặp lại ý đã có ở dòng khác; '
                       'không viết lại toàn bài.')])


def previous_review_notes(project: Path) -> str:
    """Give Critic exact previous issue identities for comparison, including old logs."""
    rounds = _rounds(_root(project))
    if not rounds:
        return ''
    latest = rounds[-1]
    return 'Issues của vòng trước (đối chiếu với bản hiện hành):\n' + yaml.safe_dump(
        latest.get('issues', []), allow_unicode=True, sort_keys=False)


def incremental_context(project: Path, *, writer: bool = False) -> str:
    root = _root(project)
    log = _log(root)
    rounds = log.get('rounds', [])
    start = max(int(log.get('submitted', 0)), int(log.get('guidance_start', 0)))
    latest = (rounds[-1] if len(rounds) > start and not rounds[-1]['passed']
              else medical_baseline(project) or log.get('guidance_baseline'))
    if latest is None or latest.get('whole_script'):
        return ''
    if not latest.get('snapshot'):
        return ''  # Old logs have no trustworthy baseline; take one full review first.
    before = latest['snapshot']
    current = {'script/script.yaml': script_path(project).read_bytes().decode('utf-8')}
    issues = latest['issues']
    if writer:
        script = read_yaml(script_path(project))
        allowed = _editable_lines(latest)
        fragments = [line for line in script['lines'] if line['id'] in allowed]
        return ('Open issues:\n' + yaml.safe_dump(issues, allow_unicode=True)
                + '\nEditable lines only:\n' + yaml.safe_dump(fragments, allow_unicode=True))
    failed_round = len(rounds) > start and not rounds[-1]['passed']
    base_allowed = _editable_lines(latest)
    coordinator_edits = (
        _matching_coordinator_edits(log, latest, script_hash(project))
        if failed_round or base_allowed
        else []
    )
    coordinator_lines = {line for item in coordinator_edits for line in item['lines']}
    prepend_lines = set(latest.get('prepend_lines') or ())
    allowed = base_allowed | coordinator_lines | prepend_lines
    extra_scope = ''
    if latest.get('scope', {}).get('script/script.yaml') or coordinator_lines or prepend_lines:
        extra_scope += '\nDòng được giao thêm trong phạm vi sửa: ' + ', '.join(sorted(allowed))
    if coordinator_edits:
        edit_notes = [
            {'lines': list(item['lines']), 'reason': item['reason']}
            for item in coordinator_edits
        ]
        extra_scope += (
            '\nThay đổi có chủ đích đã ghi nhận (cần chấm theo diff):\n'
            + yaml.safe_dump(edit_notes, allow_unicode=True, sort_keys=False, width=1000).rstrip()
        )
    return (scoped_review.packet(issues, before, current)
            + extra_scope
            + '\nĐiểm và điểm khó đã ghi (chỉ đọc):\n' + yaml.safe_dump(
                {'scores': latest['scores'], 'decisions': latest.get('decisions', [])}, allow_unicode=True))


def ensure_repair_baseline(project: Path) -> None:
    """Upgrade a legacy rejected report only while its reviewed script is still present."""
    root = _root(project)
    log = _log(root)
    rounds = log.get('rounds', [])
    start = max(int(log.get('submitted', 0)), int(log.get('guidance_start', 0)))
    if len(rounds) <= start:
        return
    latest = rounds[-1]
    if (latest['passed'] or latest.get('snapshot')
            or latest['script_sha256'] != script_hash(project)):
        return
    latest['issues'] = [scoped_review.identify(item, 'line') for item in latest['issues']]
    latest['issue_statuses'] = dict.fromkeys((item['issue_id'] for item in latest['issues']), 'still_open')
    latest['snapshot'] = {'script/script.yaml': script_path(project).read_bytes().decode('utf-8')}
    write_yaml_atomic(root / LOG, log)


def medical_baseline(project: Path) -> dict | None:
    from healthvideo.workflows.rework import PLAN, effective_prepend_declaration

    path = _root(project) / PLAN
    rounds = _rounds(_root(project))
    if not path.is_file() or not rounds:
        return None
    plan = read_yaml(path)
    added_lines, _, _ = effective_prepend_declaration(plan)
    return {**rounds[-1], 'snapshot': {'script/script.yaml': plan['snapshot']['script/script.yaml']},
            'issues': plan['issues'], 'scope': plan.get('scope', {}),
            'issue_statuses': {}, 'whole_script': bool(plan.get('whole_script')),
            **({'prepend_lines': sorted(added_lines)} if added_lines else {})}


def check_rewrite(project: Path, before: bytes, after: bytes) -> None:
    log = _log(_root(project))
    rounds = log.get('rounds', [])
    start = max(int(log.get('submitted', 0)), int(log.get('guidance_start', 0)))
    latest = rounds[-1] if len(rounds) > start else log.get('guidance_baseline')
    if not latest or latest['passed']:
        return
    allowed = {line for item in latest['issues']
               for line in [item['line'], *item.get('related_lines', [])]}
    scoped_review.check_script(before, after, allowed)


def review_view(root: Path) -> dict | None:
    """Latest score in display form for the app and the medical packet."""
    rounds = _rounds(root)
    if not rounds:
        return None
    latest = rounds[-1]
    return {
        'round': latest['round'],
        'passed': latest['passed'],
        'summary': latest.get('overall') or latest['summary'],
        'scores': [{'label': label, 'score': latest['scores'][key]}
                   for key, label in CRITERIA.items()],
        'issues': [{**item, 'criterion': CRITERIA[item['criterion']]}
                   for item in latest['issues']],
        'pass_score': PASS_SCORE,
    }
