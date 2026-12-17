"""Bounded product review: a critic agent scores the finished video before the doctor sees it.

Production holds a fresh final render at ``production_in_progress`` with a pending marker.
The critic scores it; fixable issues return for correction and another review.
Only a passing current review allows submission to the doctor.
"""

import hashlib
import json
import re
import threading
import time
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from fractions import Fraction
from pathlib import Path, PurePosixPath
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from healthvideo.domain.asset_manifest import (
    AssetKind,
    AssetManifest,
    load_asset_manifest,
    validate_asset_manifest,
)
from healthvideo.domain.clip_plan import (
    CLIP_MAX_FRAMES,
    CTA_FRAMES,
    SERIES_MIN_FRAMES,
    ClipPlan,
    resolve_clip_scenes,
    series_render_plan,
    validate_clip_plan,
)
from healthvideo.domain.evidence import EvidenceClaim
from healthvideo.domain.explainer import scene_visual_matches_layer
from healthvideo.domain.gate_review import GateApprovalRecord, GateKind
from healthvideo.domain.hook_outro import validate_hook_outro
from healthvideo.domain.queue import SERIES_DISTRIBUTION, TIKTOK_FULL_DISTRIBUTION
from healthvideo.domain.script import Script
from healthvideo.domain.storyboard import (
    Storyboard,
    validate_anatomy_subjects,
    validate_style_a_mascot_poses,
)
from healthvideo.storage.explainer import read_explainer
from healthvideo.storage.files import (
    canonical_json_hash,
    read_agent_yaml,
    read_yaml,
    sha256_file,
    validate_agent_text,
    write_text_atomic,
    write_yaml_atomic,
)
from healthvideo.storage.project_layout import resolve_project_layout
from healthvideo.storage.revision_lock import revision_lock
from healthvideo.tts import pronunciation as pronunciation_module
from healthvideo.tts.pronunciation import load_pronunciation_lexicon, pronunciation_hash
from healthvideo.visuals.anatomy_library import LIBRARY_PATH, load_library
from healthvideo.workflows import (
    auto_resolution,
    doctor_questions,
    incidents,
    review_budget,
    scoped_review,
)
from healthvideo.workflows.citations import resolve_citations
from healthvideo.workflows.decision_card import (
    MAX_DECISIONS,
    Decision,
    validate_decisions,
)
from healthvideo.workflows.draft import validate_estimated_layout
from healthvideo.workflows.factory_standards import style_a_active
from healthvideo.workflows.shorts_plan import ShortsPlan
from healthvideo.workflows.visual_review import allowed_unreferenced_assets
from healthvideo.workflows.voice_prep import VoicePrepSheet, load_voice_prep_lexicon

PENDING = 'reviews/product/pending.yaml'
REBUILD_MARKER = 'reviews/product/rebuild-requested.yaml'
PRODUCT_STATE_LOCK = 'reviews/product-state'
REREVIEW_FILE = 'reviews/product/rereview.yaml'
APPLIED_ANSWERS_FILE = 'reviews/product/applied-doctor-answers.yaml'
REPORT = 'reviews/product-review.yaml'
LOG = 'reviews/product-review-log.yaml'
MEDICAL_HASH_SYNC_LOG = 'reviews/product/medical-hash-sync-log.yaml'
REPAIR_CHECKPOINT = 'reviews/product/repair-checkpoint.yaml'
PRESENTATION_BASELINES = 'reviews/product/presentation-baselines.yaml'
_PRESENTATION_BASELINES_MAX_PER_FILE = 5
RENDER_MANIFEST = 'renders/render-manifest.json'
PASS_SCORE = 7
MAX_REVIEWS = 4  # one first look plus three surgical fixes, then the doctor sees the score
STYLE_CRITERION = 'dung_phong_cach_pyh'
LEGACY_CRITERIA: dict[str, str] = {
    'hinh_khop_loi': 'Hình khớp lời đọc từng cảnh, đúng cơ chế',
    'hinh_ro': 'Hình rõ, nhãn tiếng Việt đọc được, không chồng hay cắt chữ',
    'nhip_dung': 'Nhịp dựng nhanh, không giữ một hình quá lâu',
    'am_thanh_phu_de': 'Phụ đề khớp lời, phát âm thuật ngữ đúng, nhạc không lấn giọng',
    'mo_ket': 'Mở đầu cuốn hút, kết rõ ràng có nhận diện kênh',
    'bai_dang': 'Bài đăng đúng nội dung video, không hứa hẹn quá đà',
}
CRITERIA: dict[str, str] = {
    **LEGACY_CRITERIA,
    STYLE_CRITERION: 'Đúng phong cách PYH (màu, chữ, mascot đúng nghĩa, sơ đồ dựng dần, phụ đề)',
}
ProductAction = Literal['product_review', 'revise_product', 'submit_video', 'wait_doctor', 'produce', 'retry_auto']

_REBUILD_TEXT_RE = re.compile(
    r'dựng\s+lại|dung\s+lai|chấm\s+lại|cham\s+lai|từ\s+đầu|tu\s+dau'
    r'|render\s+lại|sửa\s+hình|sua\s+hinh|tách\s+cảnh|tach\s+canh'
    r'|kể\s+cả\s+giọng|tạo\s+lại\s+giọng|làm\s+lại\s+giọng|rebuild|rerender',
    re.IGNORECASE,
)

_REPO_ROOT = Path(__file__).resolve().parents[3]
_SCENE_ID_RE = re.compile(r'\b(?:S\d+|HOOK|OUTRO)\b')
_D1_LAYOUT_RATIO = re.compile(r'\bD1 text (\d+)/([1-9]\d*)(?:\s*\([^)]*\))? exceeds \d+(?:\.\d+)?%')
_CLIP_ID_RE = re.compile(r'\bCL\d+\b')
_LOCAL_VALUE_IMPORT_RE = re.compile(
    r"^\s*import\s+(?!type\b).*?\s+from\s+['\"](\./[^'\"]+)['\"]",
    re.MULTILINE,
)
_VIDEO_SRC_DIRS = ('video/src/anatomy', 'video/src/components', 'video/src/scenes')
_REVISION_YAML_DIRS = ('script', 'storyboard', 'assets', 'evidence', 'explainer', 'posts')
_LOCKED_SCENE_FIELDS = (
    'id',
    'script_line_id',
    'narration',
    'claim_id',
    'chapter_id',
    'clip_only',
    'source_marker',
    'source_card',
    'evidence_highlight',
)
_EDITABLE_REV_YAMLS = frozenset({
    'storyboard/storyboard.yaml',
    'assets/asset-manifest.yaml',
    'script/clip-plan.yaml',
    'script/voice-prep.yaml',
    'posts/posts.yaml',
    'posts/shorts-plan.yaml',
})
_PRESENTATION_APPROVAL_KEYS = frozenset({
    'storyboard/storyboard.yaml',
    'assets/asset-manifest.yaml',
    'script/clip-plan.yaml',
})
_VIDEO_VISUAL_CRITERIA = frozenset({
    'hinh_khop_loi',
    'hinh_ro',
    'nhip_dung',
    'mo_ket',
    STYLE_CRITERION,
})
_SHARED_ANATOMY_INFRA = frozenset({'annotations.tsx', 'palette.ts', 'shade.ts', 'registry.ts'})
_POSTSET_KEYS = frozenset({
    'schema_version',
    'youtube_titles',
    'youtube_description',
    'youtube_tags',
    'clip_captions',
    'facebook_post',
    'youtube_community',
})
_BROKEN_RENDER_ISSUE_RE = re.compile(
    r'màn\s+hình\s+đen|khung\s+(?:hình\s+)?đen|black\s+frame'
    r'|mất\s+(?:tiếng|âm\s+thanh)|không\s+có\s+âm\s+thanh|audio\s+(?:missing|corrupt)'
    r'|bản\s+dựng\s+hỏng|video\s+hỏng|(?:file|tệp)\s+hỏng|clip\s+hỏng'
    r'|thiếu\s+(?:file|tệp|video|clip|âm\s+thanh|audio)|không\s+phát\s+được'
    r'|\b(?:corrupt|unplayable)\b|missing\s+(?:file|video|clip|audio|asset)',
    re.IGNORECASE,
)
_LOCKED_MEDICAL_PATH_RE = re.compile(
    r'(?:^|/)(?:script/script\.yaml|evidence/(?:claims|ledger|records)\.yaml)(?::|$)',
)


def is_blocking_product_issue(issue: Mapping[str, Any]) -> bool:
    """Return True when a Trạm 12 issue must still stop instead of becoming a video-gate warning."""
    if not isinstance(issue, Mapping):
        return True
    if issue.get('blocking_safety') or issue.get('requires_medical_change'):
        return True
    if issue.get('kind', 'defect') == 'needs_new_visual':
        return True
    if issue.get('missing_files') or issue.get('broken_render'):
        return True
    if issue.get('fixable') is not True:
        paths = [
            str(issue.get('file') or ''),
            *(
                str(edit.get('path') or '')
                for edit in (issue.get('edits') or ())
                if isinstance(edit, Mapping)
            ),
        ]
        if any(_LOCKED_MEDICAL_PATH_RE.search(path.replace('\\', '/')) for path in paths):
            return True
    return bool(_BROKEN_RENDER_ISSUE_RE.search(str(issue.get('problem') or '')))


def exhausted_presentation_warnings_for_revision(
    revision_root: Path,
    *,
    project_dir: Path | None = None,
    recover: bool = True,
) -> tuple[bool, list[dict[str, Any]]]:
    """Return ``(eligible, warning_issues)`` when Trạm 12 is out of budget with presentation-only issues.

    Fail closed on missing/broken/stale renders, invalid video QA, missing/stale medical approval,
    invalid posts, excessive decisions, or any safety/medical/broken-render open issue.
    """
    from healthvideo.domain.posts import is_chapter_timestamp_issue
    from healthvideo.workflows import conference_run, gate_review
    from healthvideo.workflows.external_revision import is_external

    if is_external(revision_root) or not review_budget.enabled(revision_root):
        return False, []
    if recover:
        review_budget.recover_results(revision_root)
    status = review_budget.review_budget_status(revision_root, 'product')
    if not status['exhausted']:
        return False, []

    rounds = _log(revision_root)['rounds']
    if not recover:
        rounds = [*rounds, *review_budget.unprojected_results(revision_root, 'product', rounds)]
    if not rounds:
        return False, []
    latest = rounds[-1]
    if latest.get('passed') is True:
        return False, []

    try:
        report = ProductReviewReport.model_validate({
            key: latest[key] for key in ProductReviewReport.model_fields if key in latest
        })
        style_required = style_a_active(revision_root)
        unchecked = _recorded_unverified_criteria(latest)
        _validated(
            report,
            allow_legacy=not style_required,
            style_required=style_required,
            unverified_criteria=unchecked,
        )
    except (OSError, TypeError, ValueError, yaml.YAMLError):
        return False, []
    if len(report.decisions) > MAX_DECISIONS:
        return False, []

    if not (revision_root / 'renders/video.mp4').is_file() or not (revision_root / RENDER_MANIFEST).is_file():
        return False, []
    if latest.get('render_sha256') != sha256_file(revision_root / RENDER_MANIFEST):
        return False, []
    if (review_budget.has_open_fixable_posts_issue(latest, revision_root)
            and review_budget.posts_changed_from_round(latest, revision_root)):
        return False, []
    try:
        verify_series_render(revision_root)
    except (OSError, KeyError, TypeError, ValueError):
        return False, []
    if project_dir is not None and (project_dir / 'project.yaml').is_file() and render_is_stale(project_dir):
        return False, []
    if gate_review.video_qa_blockers(revision_root):
        return False, []
    try:
        gate_review.require_current_approval(
            revision_root,
            GateKind.MEDICAL,
            missing_error='Thiếu phê duyệt y khoa.',
            kind_error='Hồ sơ phê duyệt y khoa không hợp lệ.',
            stale_error='Phê duyệt y khoa đã hết hiệu lực.',
        )
    except (OSError, TypeError, ValueError, yaml.YAMLError):
        return False, []
    if gate_review.check_revision_posts(
        revision_root,
        require_medical_approval=False,
        check_thumbnail_prompt=False,
    ):
        return False, []

    open_issues = conference_run._open_issues(latest, 'at')
    statuses = latest.get('issue_statuses') or {}
    for raw_issue in latest.get('issues') or ():
        if not isinstance(raw_issue, Mapping):
            continue
        iid = str(raw_issue.get('issue_id') or '')
        if iid and statuses.get(iid) == 'resolved':
            continue
        if is_blocking_product_issue(raw_issue):
            return False, []
    if any(is_blocking_product_issue(issue) for issue in open_issues):
        return False, []

    chapters_synced = gate_review.revision_post_chapters_synced(revision_root)
    warnings = [
        dict(issue)
        for issue in open_issues
        if not (is_chapter_timestamp_issue(issue) and chapters_synced)
    ]
    return True, warnings


def exhausted_presentation_warnings_eligible(
    project: Path,
    *,
    recover: bool = True,
) -> tuple[bool, list[dict[str, Any]]]:
    """Check whether ``project`` can advance from an exhausted Trạm 12 to the video gate with warnings."""
    return exhausted_presentation_warnings_for_revision(
        _root(project),
        project_dir=project,
        recover=recover,
    )


class ProductIssue(BaseModel):
    model_config = ConfigDict(extra='forbid')

    at: str = Field(min_length=1)  # scene id, mm:ss, or 'posts'
    criterion: str
    kind: Literal['defect', 'unverified', 'needs_new_visual'] = 'defect'
    problem: str = Field(min_length=1)
    fix: str = Field(min_length=1)
    fixable: bool  # the production agent may fix it without reopening the medical gate
    issue_id: str = ''
    blocking_safety: bool = False
    requires_medical_change: bool = Field(default=False, exclude_if=lambda value: not value)
    edits: list[scoped_review.EditScope] = Field(default_factory=list)
    evidence_frames: list[str] = Field(default_factory=list, exclude_if=lambda value: not value)
    verification_note: str = Field(default='', exclude_if=lambda value: not value)

    @model_validator(mode='after')
    def _validate_kind(self) -> 'ProductIssue':
        if self.kind == 'unverified' and (self.edits or self.blocking_safety):
            raise ValueError('unverified không được kèm edits hoặc blocking_safety')
        if self.kind == 'needs_new_visual' and self.edits:
            raise ValueError('needs_new_visual không được kèm edits')
        return self


class ProductReviewReport(BaseModel):
    model_config = ConfigDict(extra='forbid')

    scores: dict[str, int]
    summary: str = Field(min_length=1)
    issues: list[ProductIssue] = Field(default_factory=list)
    dropped_issues: list[dict] = Field(default_factory=list)
    checked: list[str] = Field(default_factory=list)
    decisions: list[Decision] = Field(default_factory=list)
    issue_statuses: dict[str, Literal['resolved', 'still_open']] = Field(default_factory=dict)
    overall: str = ''

    _normalize_issue_statuses = field_validator('issue_statuses', mode='before')(
        scoped_review.normalize_issue_statuses
    )


def _root(project: Path) -> Path:
    return resolve_project_layout(project).artifact_root


def _log(root: Path) -> dict:
    path = root / LOG
    data = read_yaml(path) if path.is_file() else {}
    return {'rounds': list(data.get('rounds', [])), 'submitted': int(data.get('submitted', 0))}


def _cycle(root: Path) -> list[dict]:
    """Rounds since the last submission to the doctor."""
    log = _log(root)
    return log['rounds'][log['submitted']:]


def storyboard_repair_issues(root: Path) -> list[dict]:
    """Read visual issues left out of the critic's normal surgical repair route."""
    rounds = _log(root)['rounds']
    if not rounds or rounds[-1].get('passed'):
        return []
    issues = rounds[-1].get('issues', [])
    if any(item.get('blocking_safety') for item in issues):
        return []
    return [
        item for item in issues
        if item.get('kind', 'defect') == 'defect'
        and not item.get('fixable') and not item.get('edits')
        and item.get('criterion') in _VIDEO_VISUAL_CRITERIA
    ]


def render_hash(project: Path) -> str:
    rev = _root(project)
    from healthvideo.workflows.external_revision import is_external

    if is_external(rev):
        # The external critic also reads posts/thumbnail; editing them needs a new round.
        paths = [RENDER_MANIFEST, 'posts/posts.yaml', 'posts/thumbnail.png',
                 'posts/thumbnail-background.png', 'posts/license-ledger.yaml']
        return canonical_json_hash({name: sha256_file(rev / name)
                                    for name in paths if (rev / name).is_file()})
    return sha256_file(rev / RENDER_MANIFEST)


def verify_series_render(revision: Path) -> None:
    """Trạm 12 kiểm toàn bộ phần (youtube_tiktok_series) hoặc bản dọc trọn bộ (tiktok_full)."""
    from healthvideo.domain.format_profile import FORMAT_SPECS
    from healthvideo.workflows.create_project_v2 import revision_distribution
    from healthvideo.workflows.produce import _clip_qa_is_valid

    dist = revision_distribution(revision)
    if dist == TIKTOK_FULL_DISTRIBUTION:
        manifest = json.loads((revision / RENDER_MANIFEST).read_text(encoding='utf-8'))
        renders = revision / 'renders'
        if manifest.get('format_profile') != 'vertical_full' or manifest.get('clips'):
            raise ValueError('Trạm 12: bản dựng TikTok dọc trọn bộ phải có format_profile=vertical_full và không có clip cắt.')
        if not (renders / 'video.mp4').is_file() or not (renders / 'render-input.json').is_file():
            raise ValueError('Trạm 12: thiếu video.mp4 hoặc render-input.json cho bản dọc trọn bộ.')
        ri = json.loads((renders / 'render-input.json').read_text(encoding='utf-8'))
        if manifest.get('render_input_sha256') != canonical_json_hash(ri):
            raise ValueError('Trạm 12: render-input.json không khớp manifest bản dựng.')
        spec = FORMAT_SPECS['vertical_full']
        scenes = ri.get('scenes') or []
        total_frames = sum(int(scene.get('duration_frames', 0)) for scene in scenes)
        if (
            ri.get('format_profile') != 'vertical_full'
            or ri.get('width') != spec.width
            or ri.get('height') != spec.height
            or ri.get('youtube_cta') is not None
            or not scenes
            or not spec.min_frames <= total_frames <= spec.max_frames
        ):
            raise ValueError('Trạm 12: bản dựng không khớp định dạng dọc trọn bộ (1080×1920, 60–600s, không thẻ cuối YouTube).')
        return
    if dist != SERIES_DISTRIBUTION:
        return
    manifest = json.loads((revision / RENDER_MANIFEST).read_text(encoding='utf-8'))
    series = series_render_plan(manifest)
    if not series:
        raise ValueError('Trạm 12: manifest bản dựng thiếu kế hoạch bộ phần.')

    renders = revision / 'renders'
    long_input = json.loads((renders / 'render-input.json').read_text(encoding='utf-8'))
    if manifest.get('render_input_sha256') != canonical_json_hash(long_input):
        raise ValueError('Trạm 12: timeline bản dài đã đổi sau khi dựng.')
    long_scenes = [(scene['id'], scene['duration_frames']) for scene in long_input['scenes']]
    clip_hashes = manifest.get('clip_artifact_sha256', {})
    reviewed_scenes = []
    for clip in series.clips:
        relative = manifest['clips'][clip.id]
        input_relative = f'clips/{clip.id}.render-input.json'
        raw_input = (renders / input_relative).read_bytes()
        render_input = json.loads(raw_input)
        scenes = [(scene['id'], scene['duration_frames']) for scene in render_input['scenes']]
        frames = sum(duration for _, duration in scenes) + CTA_FRAMES
        if (
            not scenes
            or (scenes[0][0], scenes[-1][0]) != (clip.first_scene_id, clip.last_scene_id)
            or render_input.get('format_profile') != 'vertical_clip'
            or not SERIES_MIN_FRAMES <= frames <= CLIP_MAX_FRAMES
            or clip_hashes.get(input_relative) != hashlib.sha256(raw_input).hexdigest()
            or manifest.get('series_clip_sha256', {}).get(clip.id) != sha256_file(renders / relative)
            or not _clip_qa_is_valid(renders, clip.id)
        ):
            raise ValueError(f'Trạm 12: bản dựng hoặc QA của {clip.id} không hợp lệ.')
        reviewed_scenes.extend(scenes)
    if reviewed_scenes != long_scenes:
        raise ValueError('Trạm 12: bản dựng các phần không phủ đúng timeline của video dài.')


def review_bundle_hash(project: Path) -> str:
    """Hash the full bundle inspected by product_critic."""
    from healthvideo.workflows.create_project_v2 import revision_distribution

    rev = _root(project)
    is_tiktok_full = revision_distribution(rev) == TIKTOK_FULL_DISTRIBUTION
    bundle_paths = (
        'renders/video.mp4',
        'posts/posts.yaml',
        *( () if is_tiktok_full else ('posts/shorts-plan.yaml',) ),
        'posts/thumbnail.png',
        'reviews/video-qa.json',
        'renders/pronunciation-qa.json',
        'reviews/motion-report.json',
        'storyboard/storyboard.yaml',
    )
    files = {rel: sha256_file(rev / rel) for rel in bundle_paths if (rev / rel).is_file()}
    return canonical_json_hash({'render_sha256': render_hash(project), 'files': files})


def rubric_version(root: Path) -> str:
    """Identify the active Station 12 rubric version."""
    criteria = criteria_for_revision(root)
    digest = canonical_json_hash({
        'criteria': sorted(criteria.items()),
        'pass_score': PASS_SCORE,
        'max_decisions': MAX_DECISIONS,
        'style_a': style_a_active(root),
        'issue_kinds': 1,
    })
    return f'product:{digest[:16]}'


def explicit_rereview_reason(project: Path) -> str | None:
    """Return explicit dev-lead/doctor re-review reason if recorded for Station 12."""
    rev = _root(project)
    marker = rev / REREVIEW_FILE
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
                    and guidance.get('step') == 'product_review'):
                reason = str(guidance.get('rereview_reason') or guidance.get('reason')
                             or guidance.get('brief') or '').strip()
                if reason:
                    return reason
    except (OSError, TypeError, ValueError, IndexError, yaml.YAMLError):
        pass
    wf_path = rev / 'workflow.yaml'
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
    """Record an explicit Station 12 re-review reason for the current bundle."""
    clean = str(reason or '').strip()
    if not clean:
        raise ValueError('Yêu cầu chấm lại phải ghi rõ lý do.')
    rev = _root(project)
    path = rev / REREVIEW_FILE
    write_yaml_atomic(path, {
        'version': 1,
        'reason': clean,
        'requested_by': str(requested_by or 'dev_lead').strip(),
        'bundle_sha256': review_bundle_hash(project),
        'rubric_version': rubric_version(rev),
    })
    return path


def reusable_review(project: Path, *, rereview_reason: str | None = None) -> dict | None:
    """Return an existing valid Station 12 report when bundle hash + rubric version match (Q8)."""
    if str(rereview_reason or '').strip() or explicit_rereview_reason(project):
        return None
    if render_is_stale(project):
        return None
    rev = _root(project)
    review_budget.recover_results(rev)
    log = _log(rev)
    start = int(log.get('submitted', 0))
    rounds = list(log['rounds'])[start:]
    if not rounds:
        return None
    latest = rounds[-1]
    if latest.get('render_sha256') != render_hash(project):
        return None
    if latest.get('bundle_sha256') != review_bundle_hash(project):
        return None
    style_required = style_a_active(rev)
    if latest.get('rubric_version') != rubric_version(rev):
        return None
    try:
        report = ProductReviewReport.model_validate({
            key: latest[key] for key in ProductReviewReport.model_fields if key in latest
        })
        _validated(report, allow_legacy=not style_required, style_required=style_required,
                   unverified_criteria=_recorded_unverified_criteria(latest))
    except (OSError, TypeError, ValueError, yaml.YAMLError):
        return None
    return dict(latest)


def _allows_posts_rereview(rev: Path, history: Sequence[Mapping[str, Any]], current_render: str) -> bool:
    if not history:
        return False
    latest = history[-1]
    if latest.get('passed') is not False or latest.get('render_sha256') != current_render:
        return False
    if not review_budget.has_open_fixable_posts_issue(latest, rev):
        return False
    if not review_budget.posts_changed_from_round(latest, rev):
        return False
    cur_posts, cur_thumb = review_budget._posts_files_hashes(rev)
    return not any(
        row.get('render_sha256') == current_render
        and review_budget._round_matches_posts_state(row, cur_posts, cur_thumb)
        for row in history
    )


def _posts_recheck_candidate(
    rev: Path,
    latest: Mapping[str, Any] | None,
    render_sha: str,
) -> str | None:
    if latest is None or latest.get('passed') is not False or latest.get('render_sha256') != render_sha:
        return None
    if not review_budget.has_open_fixable_posts_issue(latest, rev):
        return None
    if not review_budget.posts_changed_from_round(latest, rev):
        return None
    cur_posts, cur_thumb = review_budget._posts_files_hashes(rev)
    return review_budget._posts_recheck_digest(render_sha, cur_posts, cur_thumb)


def dispatch_review_block_reason(project: Path, *, allow_rereview: bool = False) -> str | None:
    """Fail closed before reserving a product-review attempt for a stale or unchanged cut."""
    from healthvideo.workflows.external_revision import is_external

    rev = _root(project)
    if not is_external(rev) and render_is_stale(project):
        return 'Bản dựng chưa khớp đầu vào hiện tại; cần dựng lại trước khi chấm.'
    if allow_rereview or explicit_rereview_reason(project):
        return None
    history = _log(rev)['rounds']
    if not history:
        return None
    current = render_hash(project)
    # A rebuild may archive the prior cycle without replacing the rendered cut.
    if (any(not row.get('passed') and row.get('render_sha256') == current for row in history)
            and not _allows_posts_rereview(rev, history, current)):
        return 'Bản dựng chưa đổi từ lượt chấm không đạt; cần dựng bản mới trước khi chấm.'
    unchanged = unchanged_review_incident(project)
    if unchanged is not None:
        return unchanged.message
    return None


UNCHANGED_PRODUCT_CODE = 'product_review.unchanged_product'


def _render_manifest_data(rev: Path) -> Mapping[str, Any]:
    try:
        data = json.loads((rev / RENDER_MANIFEST).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, Mapping) else {}


def product_inputs(rev: Path) -> dict[str, Any]:
    """Fingerprint what a Station 12 repair can change, plus the identity of the rendered cut.

    ``renders/video.mp4`` is re-encoded on every render, so its hash cannot tell a real
    repair from a re-render of the same inputs (PYH-006 2026-12-16).
    """
    manifest = _render_manifest_data(rev)
    renderer = manifest.get('renderer_identity')
    assets = manifest.get('asset_sha256')
    thumbnail = rev / 'posts/thumbnail.png'
    return {
        'files': {rel: sha256_file(rev / rel) for rel in sorted(_EDITABLE_REV_YAMLS) if (rev / rel).is_file()},
        'renderer_source_sha256': renderer.get('source_sha256') if isinstance(renderer, Mapping) else None,
        'pronunciation_sha256': manifest.get('pronunciation_sha256'),
        'asset_sha256': canonical_json_hash(dict(assets)) if isinstance(assets, Mapping) else None,
        'thumbnail_sha256': sha256_file(thumbnail) if thumbnail.is_file() else None,
    }


def _round_has_current_inputs(row: Mapping[str, Any], project: Path, rev: Path,
                              current: Mapping[str, Any]) -> bool:
    recorded = row.get('product_inputs')
    if isinstance(recorded, Mapping):
        return dict(recorded) == dict(current)
    # Rounds recorded before FX.19 keep the reviewed YAML text and renderer sources.
    snapshot = row.get('snapshot')
    if not isinstance(snapshot, Mapping):
        return False
    repo = project.parent.parent
    prefix = rev.relative_to(repo).as_posix()
    files = {
        rel: hashlib.sha256(text.encode('utf-8')).hexdigest()
        for rel in sorted(_EDITABLE_REV_YAMLS)
        if isinstance(text := snapshot.get(f'{prefix}/{rel}'), str)
    }
    if 'storyboard/storyboard.yaml' not in files or files != current['files']:
        return False
    for rel, text in snapshot.items():
        if isinstance(rel, str) and rel.startswith('video/src/'):
            path = repo / rel
            if not isinstance(text, str) or not path.is_file() or path.read_bytes() != text.encode('utf-8'):
                return False
    return True


def unchanged_review_incident(
    project: Path, *, allow_rereview: bool = False, station: str = 'product_review',
) -> incidents.Incident | None:
    """Return a factory incident when the product equals a cut Station 12 already failed.

    Grading the same storyboard again only repeats the same issues and spends the
    product budget (PYH-006 2026-12-16, rounds 6 and 7). The stop is a factory fault
    owned by the repair role, never a new review round.
    """
    from healthvideo.workflows.external_revision import is_external

    if allow_rereview or not (project / 'project.yaml').is_file():
        return None
    try:
        rev = _root(project)
    except (OSError, TypeError, ValueError, yaml.YAMLError):
        return None
    if is_external(rev) or explicit_rereview_reason(project):
        return None
    history = _log(rev)['rounds']
    if not history:
        return None
    current = product_inputs(rev)
    rubric = rubric_version(rev)
    failed = next((
        row for row in reversed(history)
        if not row.get('passed') and row.get('rubric_version') in (None, rubric)
        and _round_has_current_inputs(row, project, rev, current)
    ), None)
    if failed is None:
        return None
    layout = resolve_project_layout(project)
    guidance_data = _revise_product_guidance(project, layout.manifest.active_revision, verify_input=False)
    owner = str((guidance_data or {}).get('role') or 'storyboard_director')
    board_sha = current['files'].get('storyboard/storyboard.yaml', '')
    open_ids = [str(item.get('issue_id')) for item in failed.get('issues') or ()
                if isinstance(item, Mapping) and item.get('issue_id')]
    message = (
        f"Trạm 12 không chấm lại: storyboard ({board_sha[:12]}) và các đầu vào sản phẩm giống hệt "
        f"vòng {failed.get('round')} đã chấm trượt. Đây là lỗi xưởng, không phải vòng chấm mới; "
        f"trả {owner} sửa các issue còn mở"
        + (f" ({', '.join(open_ids)})" if open_ids else '') + '.'
    )
    return incidents.Incident(
        layout.manifest.active_revision, station, UNCHANGED_PRODUCT_CODE,
        incidents.Target(file='storyboard/storyboard.yaml'),
        canonical_json_hash([current, failed.get('round')]), 'deterministic_data', message,
        evidence=(LOG,),
        details={'owner_role': owner, 'round': failed.get('round'),
                 'storyboard_sha256': board_sha, 'issues': open_ids},
    )


def _parse_utc_dt(value: object) -> datetime | None:
    if isinstance(value, datetime):
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def current_pronunciation_sha256(rev: Path) -> str | None:
    """Compute the active pronunciation lexicon hash (shared profile + revision voice-prep)."""
    profile_path = pronunciation_module.PRONUNCIATION_PROFILE_PATH
    if not profile_path.is_file():
        return None
    lexicon = load_pronunciation_lexicon(profile_path)
    if (rev / 'script/voice-prep.yaml').is_file():
        lexicon = load_voice_prep_lexicon(rev, lexicon)
    return pronunciation_hash(lexicon)


def rebuild_requested(artifact_root: Path) -> bool:
    """Return True when a doctor decision or stale-render reset requires re-running produce."""
    marker = artifact_root / REBUILD_MARKER
    if not marker.is_file():
        return False
    try:
        data = read_yaml(marker)
    except (OSError, TypeError, ValueError, yaml.YAMLError):
        return True
    before_sha = str(data.get('before_render_sha256') or '').strip()
    manifest_path = artifact_root / RENDER_MANIFEST
    if not before_sha or not manifest_path.is_file():
        return True
    try:
        return sha256_file(manifest_path) == before_sha
    except OSError:
        return True


def _medical_approval_time(rev: Path) -> datetime | None:
    approval_path = rev / 'reviews/medical-approval.yaml'
    if not approval_path.is_file():
        return None
    try:
        data = read_yaml(approval_path)
    except (OSError, TypeError, ValueError, yaml.YAMLError):
        return None
    return _parse_utc_dt(data.get('reviewed_at'))


def _render_mtime_utc(rev: Path) -> datetime | None:
    video_path = rev / 'renders/video.mp4'
    manifest_path = rev / RENDER_MANIFEST
    target = video_path if video_path.is_file() else manifest_path if manifest_path.is_file() else None
    if target is None:
        return None
    try:
        return datetime.fromtimestamp(target.stat().st_mtime, tz=UTC)
    except OSError:
        return None


def render_is_stale(project: Path) -> bool:
    """Check that the rendered cut matches the current production inputs."""
    try:
        rev = _root(project)
    except (OSError, ValueError):
        return False
    from healthvideo.workflows.external_revision import is_external, validate_render

    if is_external(rev):
        try:
            validate_render(rev)
            return False
        except (OSError, ValueError, TypeError, KeyError):
            return True
    if rebuild_requested(rev):
        return True
    manifest_path = rev / RENDER_MANIFEST
    if not manifest_path.is_file():
        return True
    try:
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        return True
    if not isinstance(manifest, Mapping):
        return True
    from healthvideo.workflows.create_project_v2 import revision_distribution

    if revision_distribution(rev) == TIKTOK_FULL_DISTRIBUTION and (
        manifest.get('format_profile') != 'vertical_full' or manifest.get('clips')
    ):
        return True

    if 'pronunciation_sha256' in manifest:
        try:
            current_pron = current_pronunciation_sha256(rev)
        except (OSError, TypeError, ValueError):
            current_pron = None
        if current_pron is not None and manifest.get('pronunciation_sha256') != current_pron:
            return True

    asset_hashes = manifest.get('asset_sha256', {})
    if not isinstance(asset_hashes, Mapping):
        return True
    for rel, expected in asset_hashes.items():
        path = (rev / rel).resolve()
        if not path.is_relative_to(rev.resolve()) or not path.is_file() or sha256_file(path) != expected:
            return True

    renderer = manifest.get('renderer_identity') or {}
    if not isinstance(renderer, Mapping):
        return True
    if renderer.get('name') == 'remotion' and renderer.get('source_sha256'):
        from healthvideo.render.remotion import renderer_identity

        if renderer_identity()['source_sha256'] != renderer['source_sha256']:
            return True
    elif not renderer:
        # Older manifests can still use the source recorded by the critic for this cut.
        rounds = _log(rev)['rounds']
        if rounds and rounds[-1].get('render_sha256') == sha256_file(manifest_path):
            repo = project.parent.parent
            for rel, original in (rounds[-1].get('snapshot') or {}).items():
                if rel.startswith('video/src/'):
                    path = (repo / rel).resolve()
                    if (not path.is_relative_to((repo / 'video/src').resolve())
                            or not path.is_file() or path.read_bytes() != original.encode('utf-8')):
                        return True

    video_path = rev / 'renders/video.mp4'
    has_real_render = video_path.is_file() or 'input_hash' in manifest
    if not has_real_render:
        return False

    render_target = video_path if video_path.is_file() else manifest_path
    try:
        render_mtime = render_target.stat().st_mtime
    except OSError:
        return True

    approved_at = _medical_approval_time(rev)
    if approved_at is not None and approved_at > datetime.fromtimestamp(render_mtime, tz=UTC):
        return True

    for rel in (
        'storyboard/storyboard.yaml',
        'script/script.yaml',
        'script/voice-prep.yaml',
        'assets/asset-manifest.yaml',
    ):
        candidate = rev / rel
        if candidate.is_file():
            try:
                if candidate.stat().st_mtime > render_mtime:
                    return True
            except OSError:
                continue
    return False


def pending(project: Path) -> bool:
    try:
        rev = _root(project)
        if not (rev / PENDING).is_file():
            return False
        return not render_is_stale(project)
    except (OSError, ValueError):
        return False


def hold(artifact_root: Path, input_hash: str) -> None:
    """Called by production after a final render: wait for the critic, not the doctor."""
    (artifact_root / REBUILD_MARKER).unlink(missing_ok=True)
    write_yaml_atomic(artifact_root / PENDING, {'version': 1, 'input_hash': input_hash})


def _applied_answers_set(rev: Path) -> set[str]:
    path = rev / APPLIED_ANSWERS_FILE
    if not path.is_file():
        return set()
    try:
        data = read_yaml(path)
    except (OSError, TypeError, ValueError, yaml.YAMLError):
        return set()
    ids = data.get('question_ids')
    return {str(item) for item in ids if item} if isinstance(ids, list) else set()


def _mark_answer_applied(rev: Path, question_id: str) -> None:
    qid = str(question_id or '').strip()
    if not qid:
        return
    ids = _applied_answers_set(rev)
    if qid in ids:
        return
    ids.add(qid)
    write_yaml_atomic(rev / APPLIED_ANSWERS_FILE, {'version': 1, 'question_ids': sorted(ids)})


def classify_doctor_answer(answered: Mapping[str, Any]) -> Literal['rebuild', 'accept', 'other']:
    """Classify a doctor's Station 12 decision into rebuild, accept, or other."""
    ans = answered.get('answer')
    if not isinstance(ans, Mapping):
        return 'other'
    opt_id = str(ans.get('option_id') or '').strip()
    text = str(ans.get('text') or '').strip()
    if opt_id == 'accept_for_video_gate':
        return 'accept'
    if opt_id in {'fix_visuals', 'split_long_scenes'}:
        return 'rebuild'
    if text and _REBUILD_TEXT_RE.search(text):
        return 'rebuild'
    return 'other'


_PRODUCT_STATE_LOCKS_GUARD = threading.Lock()
_PRODUCT_STATE_LOCKS: dict[Path, threading.Lock] = {}
_PRODUCT_STATE_WRITER_LOCAL = threading.local()


def _product_state_lock_target(project_or_rev: Path) -> Path:
    rev = _root(project_or_rev) if (project_or_rev / 'project.yaml').is_file() else project_or_rev
    return (rev / PRODUCT_STATE_LOCK).resolve()


def _product_state_thread_lock(target: Path) -> threading.Lock:
    with _PRODUCT_STATE_LOCKS_GUARD:
        lock = _PRODUCT_STATE_LOCKS.get(target)
        if lock is None:
            lock = threading.Lock()
            _PRODUCT_STATE_LOCKS[target] = lock
        return lock


def _writer_held_set() -> set[Path]:
    held: set[Path] | None = getattr(_PRODUCT_STATE_WRITER_LOCAL, 'held', None)
    if held is None:
        held = set()
        _PRODUCT_STATE_WRITER_LOCAL.held = held
    return held


@contextmanager
def product_state_checkpoint(project_or_rev: Path, *, timeout: float = 5.0) -> Iterator[None]:
    """Hold the independent product-state lock across a revise_product checkpoint."""
    target = _product_state_lock_target(project_or_rev)
    thread_lock = _product_state_thread_lock(target)
    deadline = time.monotonic() + max(0.0, timeout)
    acquired = (
        thread_lock.acquire(blocking=False)
        if timeout <= 0
        else thread_lock.acquire(timeout=timeout)
    )
    if not acquired:
        raise TimeoutError('Timed out waiting for product-state checkpoint lock')
    try:
        remaining = max(0.0, deadline - time.monotonic())
        with revision_lock(target, timeout=remaining):
            yield
    finally:
        thread_lock.release()


@contextmanager
def _try_product_state_writer(rev: Path) -> Iterator[bool]:
    """Try acquiring the product-state lock with timeout=0 for cooperating writers."""
    target = (rev / PRODUCT_STATE_LOCK).resolve()
    held = _writer_held_set()
    if target in held:
        yield True
        return
    thread_lock = _product_state_thread_lock(target)
    if not thread_lock.acquire(blocking=False):
        yield False
        return
    try:
        with ExitStack() as stack:
            try:
                stack.enter_context(revision_lock(target, timeout=0))
            except TimeoutError:
                yield False
                return
            held.add(target)
            try:
                yield True
            finally:
                held.discard(target)
    finally:
        thread_lock.release()


def reset_cycle_for_rebuild(
    project: Path,
    *,
    question_id: str | None = None,
    reason: str = '',
    advance_cycle: bool = True,
) -> bool:
    """Clear the pending hold and request a rebuild, optionally starting a new cycle."""
    rev = _root(project)
    with _try_product_state_writer(rev) as acquired:
        if not acquired:
            return False
        if question_id:
            _mark_answer_applied(rev, question_id)
        manifest_path = rev / RENDER_MANIFEST
        before_sha = sha256_file(manifest_path) if manifest_path.is_file() else ''
        write_yaml_atomic(
            rev / REBUILD_MARKER,
            {
                'version': 1,
                'before_render_sha256': before_sha,
                'question_id': question_id or None,
                'reason': str(reason or '').strip(),
                'requested_at': datetime.now(UTC).isoformat(timespec='seconds'),
            },
        )
        log_path = rev / LOG
        if advance_cycle and log_path.is_file():
            log = _log(rev)
            if log['submitted'] < len(log['rounds']):
                if not review_budget.enabled(rev):
                    for old_round in log['rounds']:
                        old_round.pop('snapshot', None)
                log['submitted'] = len(log['rounds'])
                write_yaml_atomic(log_path, {'version': 1, **log})
        (rev / PENDING).unlink(missing_ok=True)
        return True


def apply_doctor_answer(project: Path, answered: Mapping[str, Any]) -> str:
    """Apply a doctor's answered Station 12 stuck_issue decision to the revision state."""
    if str(answered.get('station') or '') != '12' or str(answered.get('kind') or '') != 'stuck_issue':
        return 'other'
    rev = _root(project)
    qid = str(answered.get('id') or '').strip()
    action = classify_doctor_answer(answered)
    with _try_product_state_writer(rev) as acquired:
        if not acquired:
            return action
        if action == 'rebuild':
            ans = answered.get('answer') or {}
            reason = str(ans.get('text') or ans.get('option_label') or ans.get('option_id') or '').strip()
            reset_cycle_for_rebuild(project, question_id=qid or None, reason=reason)
        elif qid:
            _mark_answer_applied(rev, qid)
    return action


def _stuck_fingerprint(latest_round: Mapping[str, Any], context: Sequence[Mapping[str, Any]]) -> str:
    return canonical_json_hash({
        'station': '12',
        'kind': 'stuck_issue',
        'round': latest_round.get('round'),
        'render_sha256': str(latest_round.get('render_sha256') or ''),
        'issues': sorted((str(c.get('code') or ''), str(c.get('location') or '')) for c in context),
    })


def _stuck_context_and_options(latest_round: Mapping[str, Any]) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    statuses = latest_round.get('issue_statuses') or {}
    issues = [item for item in latest_round.get('issues', []) if item.get('kind') != 'unverified']
    open_issues = [
        item for item in issues
        if not statuses or statuses.get(item.get('issue_id', '')) == 'still_open'
    ] or issues
    context = [
        {
            'code': str(item.get('issue_id') or ''),
            'location': str(item.get('at') or ''),
            'summary': str(item.get('problem') or '').strip()[:200],
        }
        for item in open_issues
    ]
    options = [
        {
            'id': 'fix_visuals',
            'label': 'Sửa hình các cảnh bị nêu',
            'detail': 'Giao Thợ dựng sửa lại hình ảnh và bố cục các cảnh còn mở ở vòng cuối.',
        },
        {
            'id': 'split_long_scenes',
            'label': 'Tách cảnh dài',
            'detail': 'Tách các cảnh dài để cải thiện nhịp dựng và khớp lời đọc.',
        },
    ]
    if all(not bool(item.get('blocking_safety', False)) for item in open_issues):
        options.append({
            'id': 'accept_for_video_gate',
            'label': 'Chấp nhận như hiện tại và nộp bác sĩ duyệt video',
            'detail': 'Giữ bản dựng hiện tại và chuyển chỉ đạo cho Điều phối viên xem xét trước cổng duyệt video.',
        })
    return context, options


def reconcile_doctor_question(root: Path, project: Path) -> None:
    """Clear obsolete Station 12 stuck questions and apply unapplied doctor rebuild directives."""
    try:
        rev = _root(project)
    except (OSError, ValueError):
        return
    from healthvideo.workflows.external_revision import is_external

    if is_external(rev):
        return  # External revisions never consume internal rewrite/rebuild answers.
    with _try_product_state_writer(rev) as acquired:
        if not acquired:
            return
        slug = project.name
        open_q = doctor_questions.open_question(root, slug)
        render_dt = _render_mtime_utc(rev)
        stale = render_is_stale(project)

        if (
            open_q is not None
            and str(open_q.get('station') or '') == '12'
            and str(open_q.get('kind') or '') == 'stuck_issue'
        ):
            approved_at = _medical_approval_time(rev)
            created_at = _parse_utc_dt(open_q.get('created_at'))
            approval_newer = (
                approved_at is not None and created_at is not None and approved_at > created_at
            )
            matched_hist = doctor_questions.has_matching_answered_history(
                root, slug, open_q, min_answered_at=render_dt,
            )
            if approval_newer or stale or matched_hist is not None:
                reason = (
                    'medical_approval_newer' if approval_newer
                    else 'stale_render' if stale
                    else 'already_answered_in_history'
                )
                doctor_questions.supersede(root, slug, reason=reason)
                if approval_newer or stale:
                    reset_cycle_for_rebuild(project, reason=reason)
                open_q = None

        if open_q is None:
            applied = _applied_answers_set(rev)
            for entry in reversed(doctor_questions.history(root, slug)):
                if (
                    entry.get('status') == 'answered'
                    and str(entry.get('station') or '') == '12'
                    and str(entry.get('kind') or '') == 'stuck_issue'
                ):
                    qid = str(entry.get('id') or '').strip()
                    ans = entry.get('answer')
                    ans_at = _parse_utc_dt(ans.get('at')) if isinstance(ans, Mapping) else None
                    if qid and qid not in applied and (render_dt is None or ans_at is None or ans_at >= render_dt):
                        apply_doctor_answer(project, entry)
                    break

        if (rev / PENDING).is_file() and render_is_stale(project):
            reset_cycle_for_rebuild(project, reason='stale_render')


def next_product_action(
    project: Path,
    *,
    root: Path | None = None,
    create_question: bool = True,
) -> ProductAction:
    rev = _root(project)
    review_budget.recover_results(rev)
    from healthvideo.workflows.external_revision import is_external, validate_render

    if is_external(rev):
        validate_render(rev)
        history = _log(rev)['rounds']
        if not history or history[-1].get('render_sha256') != render_hash(project):
            blocked = dispatch_review_block_reason(project)
            if blocked is not None:
                raise ValueError(blocked)
            return 'product_review'
        require_passed_review(project)
        return 'submit_video'
    if render_is_stale(project):
        if create_question:
            reset_cycle_for_rebuild(project, reason='stale_render')
        return 'produce'
    render_sha = render_hash(project)
    rounds = _cycle(rev)
    latest = rounds[-1] if rounds else None
    posts_recheck = _posts_recheck_candidate(rev, latest, render_sha)
    if posts_recheck is not None:
        blocked = dispatch_review_block_reason(project)
        if blocked is not None:
            unchanged = unchanged_review_incident(project)
            if unchanged is not None and unchanged.message == blocked:
                raise incidents.ValidationIncidentError(unchanged)
            raise ValueError(blocked)
        if review_budget.enabled(rev):
            status = review_budget.review_budget_status(rev, 'product')
            if status['exhausted'] and review_budget.product_posts_recheck_hash(rev, status) != posts_recheck:
                raise review_budget.ReviewBudgetExhausted(rev, status)
        return 'product_review'
    if latest and latest['render_sha256'] == render_sha and not latest['passed']:
        attempts = _fix_attempt_count(latest)
        if attempts == 1:
            return 'revise_product'
        if attempts >= 2:
            issues = '\n'.join(f"- {item['at']}: {item['problem']}" for item in latest['issues'])
            reason = 'Hai lần sửa ở Trạm 12 không làm đổi bản dựng. Dev lead cần đối soát với thợ dựng.'
            if issues:
                reason += '\n' + issues
            if create_question:
                from healthvideo.workflows.production_retry import record_failure

                layout = resolve_project_layout(project)
                incident = incidents.Incident(
                    revision=layout.manifest.active_revision,
                    station='revise_product',
                    code='product_repair_unchanged',
                    target=incidents.Target(file=RENDER_MANIFEST),
                    input_hash=render_sha,
                    klass='code_defect',
                    message=reason,
                    evidence=(LOG,),
                )
                factory_root = root or project.resolve().parents[1]
                record_failure(factory_root, project, layout.manifest.state, incidents.IncidentError(incident))
            raise ValueError(reason)
    # A rebuilt render deserves a fresh review: "stuck" only applies to the render already reviewed.
    if latest is None or latest['render_sha256'] != render_sha:
        blocked = dispatch_review_block_reason(project)
        if blocked is not None:
            unchanged = unchanged_review_incident(project)
            if unchanged is not None and unchanged.message == blocked:
                raise incidents.ValidationIncidentError(unchanged)
            raise ValueError(blocked)
        if review_budget.enabled(rev):
            status = review_budget.review_budget_status(rev, 'product')
            if (status['exhausted']
                    and review_budget.product_recheck_hash(rev, status) != render_sha
                    and review_budget.product_posts_recheck_hash(rev, status) is None):
                raise review_budget.ReviewBudgetExhausted(rev, status)
        return 'product_review'
    if not latest['passed'] and review_budget.enabled(rev):
        if (
            review_budget.review_budget_status(rev, 'product')['exhausted']
            and exhausted_presentation_warnings_eligible(project)[0]
        ):
            if create_question:
                from healthvideo.workflows.gate_review import (
                    sync_revision_post_chapters,
                )

                sync_revision_post_chapters(rev)
            return 'submit_video'
        review_budget.require_available(rev, 'product')
    new_visuals = [item for item in latest['issues'] if item.get('kind') == 'needs_new_visual']
    if new_visuals and not any(item.get('blocking_safety') for item in latest['issues']):
        from healthvideo.workflows.visual_review import reopen_product_visuals

        reopen_product_visuals(project, latest, new_visuals, write=create_question)
        return 'produce'
    status = review_budget.review_budget_status(rev, 'product')
    pending_grant = any(grant['source'] == 'auto' and grant.get('at_used') == status['used']
                        for grant in status['grants'])
    if (scoped_review.stuck(rounds) and not latest['passed'] and not pending_grant
            and not (len(rounds) >= 2 and review_budget.unattempted_posts_repeat(rev, rounds[-2], rounds[-1]))):
        if not create_question:
            return 'retry_auto'
        factory_root = root or project.resolve().parents[1]
        context, _ = _stuck_context_and_options(latest)
        answered = doctor_questions.has_matching_answered_history(
            factory_root, project.name,
            {'station': '12', 'kind': 'stuck_issue', 'context': context,
             'fingerprint': _stuck_fingerprint(latest, context)},
            min_answered_at=_render_mtime_utc(rev),
        )
        if answered is not None:
            choice = classify_doctor_answer(answered)
            if choice == 'rebuild':
                apply_doctor_answer(project, answered)
                return 'produce'
            if choice == 'accept':
                apply_doctor_answer(project, answered)
                require_passed_review(project, root=factory_root)
                return 'submit_video'
        issues = auto_resolution.review_issues(rev, 'product')
        failure = auto_resolution.review_failure(project, 'product', issues)
        result = auto_resolution.auto_resolve(factory_root, project.name, failure, stage='product', issues=issues)
        return 'wait_doctor' if result.question_id else 'retry_auto'
    if pending_grant and not latest['passed']:
        return 'revise_product'
    if latest['passed']:
        require_passed_review(project)
        return 'submit_video'
    if len(rounds) >= MAX_REVIEWS:
        raise incidents.validation_error("product_review", "product_review.editorial_stop",
                    incidents.Target(file=LOG),
                    'Trạm 12 chưa đạt sau các vòng sửa; cần xử lý nhận xét trước khi nộp bác sĩ.', klass='content_quality')
    if len(latest.get('decisions', [])) > MAX_DECISIONS:
        return 'revise_product'
    if not any(item['fixable'] for item in latest['issues']):
        raise incidents.validation_error("product_review", "product_review.outside_scope",
                    incidents.Target(file=LOG),
                    'Trạm 12 chưa đạt; lỗi vượt phạm vi thợ dựng, cần xử lý trước khi nộp bác sĩ.', klass='content_quality')
    return 'revise_product'


def criteria_for_revision(root: Path) -> dict[str, str]:
    """Return blocking Station 12 criteria: 7 for Style A revisions, 6 for legacy revisions."""
    return CRITERIA if style_a_active(root) else LEGACY_CRITERIA


def _has_doctor_video_gate_override(
    project: Path,
    latest_round: Mapping[str, Any],
    *,
    root: Path | None = None,
) -> bool:
    """Return True when the doctor explicitly accepted the current non-safety stuck round for the video gate."""
    issues = list(latest_round.get('issues') or [])
    if any(bool(item.get('blocking_safety', False)) for item in issues if isinstance(item, Mapping)):
        return False
    if latest_round.get('render_sha256') != render_hash(project):
        return False
    rev = _root(project)
    context, _ = _stuck_context_and_options(latest_round)
    fingerprint = _stuck_fingerprint(latest_round, context)
    factory_root = root if root is not None else project.resolve().parents[1]
    probe = {'station': '12', 'kind': 'stuck_issue', 'context': context, 'fingerprint': fingerprint}
    answered = doctor_questions.has_matching_answered_history(
        factory_root,
        project.name,
        probe,
        min_answered_at=_render_mtime_utc(rev),
    )
    return answered is not None and classify_doctor_answer(answered) == 'accept'


def require_passed_review(project: Path, *, root: Path | None = None, recover: bool = True) -> None:
    """Require a current pass, or a valid non-safety advisory round for external cuts."""
    rev_root = _root(project)
    verify_series_render(rev_root)
    if recover:
        review_budget.recover_results(rev_root)
    rounds = _log(rev_root)['rounds']
    if not recover:
        rounds = [*rounds, *review_budget.unprojected_results(rev_root, 'product', rounds)]
    if not rounds:
        raise ValueError('Trạm 12 chưa có kết quả kiểm định sản phẩm.')
    latest = rounds[-1]
    if latest.get('render_sha256') != render_hash(project):
        raise ValueError('Trạm 12 cần kiểm định lại bản dựng hiện hành.')
    report = ProductReviewReport.model_validate({
        key: latest[key] for key in ProductReviewReport.model_fields if key in latest
    })
    style_required = style_a_active(rev_root)
    unchecked = _recorded_unverified_criteria(latest)
    _validated(report, allow_legacy=not style_required, style_required=style_required,
               unverified_criteria=unchecked)
    unchecked_only = unchecked - {issue.criterion for issue in report.issues}
    if any(issue.kind == 'needs_new_visual' for issue in report.issues):
        raise incidents.validation_error("product_review", "needs_new_visual.unavailable",
                    incidents.Target(file=LOG),
                    'Trạm 12 còn needs_new_visual; chưa được nộp bác sĩ duyệt video.', klass='content_quality')
    from healthvideo.workflows.external_revision import is_external, validate_render

    if is_external(rev_root):
        validate_render(rev_root)
        if any(i.blocking_safety for i in report.issues):
            raise ValueError('Trạm 12 có lỗi an toàn đang mở; bác sĩ cần xem và sửa ở nguồn.')
        return
    if (
        len(report.decisions) <= MAX_DECISIONS
        and not any(i.blocking_safety for i in report.issues)
        and _has_doctor_video_gate_override(project, latest, root=root)
    ):
        return
    if exhausted_presentation_warnings_eligible(project, recover=recover)[0]:
        return
    blocking = criteria_for_revision(rev_root)
    if (latest.get('passed') is not True
            or any(report.scores[key] < PASS_SCORE for key in blocking if key not in unchecked_only)
            or len(report.decisions) > MAX_DECISIONS
            or any(i.blocking_safety for i in report.issues)):
        raise incidents.validation_error("product_review", "product_review.editorial_stop",
                    incidents.Target(file=LOG),
                    'Trạm 12 chưa đạt; chưa được nộp bác sĩ duyệt video.', klass='content_quality')


def _recorded_unverified_criteria(round_: Mapping[str, Any]) -> frozenset[str]:
    return frozenset(item['criterion'] for item in round_.get('unverified_checks', [])
                     if item.get('kind') == 'unverified')


def _validated(
    report: ProductReviewReport,
    *,
    allow_legacy: bool = False,
    style_required: bool | None = None,
    unverified_criteria: frozenset[str] = frozenset(),
) -> None:
    if style_required is None:
        style_required = not allow_legacy
    validate_decisions(report.decisions)
    allowed_keys = (set(CRITERIA), set(LEGACY_CRITERIA)) if allow_legacy else (set(CRITERIA),)
    if set(report.scores) not in allowed_keys:
        expected = set(CRITERIA) if style_required else set(LEGACY_CRITERIA)
        missing_keys = sorted(expected - set(report.scores))
        extra_keys = sorted(set(report.scores) - set(CRITERIA))
        parts = []
        if missing_keys:
            parts.append('thiếu: ' + ', '.join(missing_keys))
        if extra_keys:
            parts.append('thừa: ' + ', '.join(extra_keys))
        detail = f" ({'; '.join(parts)})" if parts else ''
        raise ValueError(f'Báo cáo duyệt sản phẩm phải có đủ đúng các tiêu chí{detail}.')
    bad_scores = [f'{key}={score}' for key, score in report.scores.items() if not 1 <= score <= 10]
    if bad_scores:
        raise ValueError(f"Điểm duyệt sản phẩm phải từ 1 đến 10 ({', '.join(bad_scores)}).")
    for issue in report.issues:
        if issue.criterion not in CRITERIA:
            raise ValueError(f'Tiêu chí không tồn tại: {issue.criterion}')
    covered = {issue.criterion for issue in report.issues} | unverified_criteria
    checked_keys = CRITERIA if style_required else LEGACY_CRITERIA
    missing = [key for key in checked_keys
               if report.scores.get(key, PASS_SCORE) < PASS_SCORE and key not in covered]
    if missing:
        raise ValueError('Tiêu chí chưa đạt thiếu chỗ cần sửa: ' + ', '.join(missing))


def _allowed_scene_ids(issues: Sequence[Mapping[str, Any] | ProductIssue]) -> set[str]:
    """Extract scene IDs (S\\d+) from ``at`` and ``edits`` of open fixable issues."""
    allowed: set[str] = set()
    for item in issues:
        fixable = item['fixable'] if isinstance(item, Mapping) else item.fixable
        if not fixable:
            continue
        at = item.get('at', '') if isinstance(item, Mapping) else item.at
        allowed.update(_SCENE_ID_RE.findall(str(at)))
        edits = (item.get('edits') if isinstance(item, Mapping) else item.edits) or []
        for scope in edits:
            if isinstance(scope, Mapping):
                allowed.update(_SCENE_ID_RE.findall(str(scope.get('path', ''))))
                allowed.update(_SCENE_ID_RE.findall(str(scope.get('scene_id', ''))))
            else:
                allowed.update(_SCENE_ID_RE.findall(str(getattr(scope, 'path', ''))))
    return allowed


def _is_test_source(path: Path) -> bool:
    return '.test.' in path.name


def _open_edit_paths(root: Path) -> set[str]:
    rounds = _cycle(root)
    if not rounds or rounds[-1].get('passed'):
        return set()
    issues = rounds[-1].get('issues', [])
    paths = {
        scope['path']
        for item in issues
        for scope in item.get('edits', [])
        if isinstance(scope, Mapping) and scope.get('path')
    }
    if _allowed_scene_ids(issues) and (root / 'assets/asset-manifest.yaml').is_file():
        paths.add('assets/asset-manifest.yaml')
    return paths


def _load_anatomy_library(repo: Path) -> dict[str, dict[str, Any]]:
    if (repo / LIBRARY_PATH).is_file():
        return load_library(repo)
    if (_REPO_ROOT / LIBRARY_PATH).is_file():
        return load_library(_REPO_ROOT)
    return {}


def _anatomy_component_paths(repo: Path, subjects: Iterable[str]) -> set[str]:
    """Resolve anatomy TSX files for ``subjects`` and their non-infra diagram imports."""
    library = _load_anatomy_library(repo)
    resolved: set[str] = set()
    queue: list[str] = []
    for subject in subjects:
        info = library.get(subject)
        if not info or not info.get('file'):
            continue
        rel = f"video/src/anatomy/{info['file']}"
        if rel not in resolved:
            resolved.add(rel)
            queue.append(rel)
    while queue:
        rel = queue.pop()
        file_path = repo / rel
        if not file_path.is_file():
            continue
        try:
            text = file_path.read_text(encoding='utf-8')
        except (OSError, UnicodeError):
            continue
        for imp in _LOCAL_VALUE_IMPORT_RE.findall(text):
            stem = imp[2:]
            for suffix in ('.tsx', '.ts'):
                candidate_name = f'{stem}{suffix}'
                if candidate_name in _SHARED_ANATOMY_INFRA:
                    continue
                candidate = (file_path.parent / candidate_name).resolve()
                try:
                    cand_rel = candidate.relative_to(repo.resolve()).as_posix()
                except ValueError:
                    continue
                if candidate.is_file() and cand_rel not in resolved:
                    resolved.add(cand_rel)
                    queue.append(cand_rel)
                    break
    return resolved


def _storyboard_related_video_src(
    repo: Path,
    root: Path,
    available_video_src: Iterable[str],
) -> set[str]:
    sb_path = root / 'storyboard/storyboard.yaml'
    if not sb_path.is_file():
        return set()
    try:
        sb_text = sb_path.read_text(encoding='utf-8')
        sb_data = yaml.safe_load(sb_text) or {}
    except (OSError, UnicodeError, yaml.YAMLError):
        return set()
    scenes = sb_data.get('scenes', []) if isinstance(sb_data, Mapping) else []
    subjects = {
        scene['anatomy']['subject']
        for scene in scenes
        if isinstance(scene, Mapping)
        and isinstance(scene.get('anatomy'), Mapping)
        and scene['anatomy'].get('subject')
    }
    related = _anatomy_component_paths(repo, subjects)
    assets_path = root / 'assets/asset-manifest.yaml'
    combined_text = sb_text
    if assets_path.is_file():
        try:
            combined_text += '\n' + assets_path.read_text(encoding='utf-8')
        except (OSError, UnicodeError):
            pass
    for rel in available_video_src:
        if rel in combined_text or Path(rel).name in combined_text:
            related.add(rel)
    return related


@review_budget.serialized_record
def record_review(
    project: Path,
    reviewed_hash: str,
    *,
    event_id: str | None = None,
    frame_extractor=None,
    model_verifier=None,
    company=None,
    enable_model_verifier: bool = True,
) -> dict:
    """Validate the critic's report, append it to the log and consume the report."""
    from healthvideo.workflows import visual_evidence

    root = _root(project)
    if render_hash(project) != reviewed_hash:
        raise ValueError('Agent duyệt sản phẩm không được dựng lại hay sửa bản dựng.')
    verify_series_render(root)
    budget_event = None
    if review_budget.enabled(root):
        recorded = review_budget.recorded_result(root, 'product', event_id)
        if recorded is not None:
            return recorded
        budget_event = review_budget.report_event(
            root, 'product', root / REPORT, event_id=event_id)
    report_file = root / REPORT
    if not report_file.is_file():
        raise ValueError('Agent duyệt sản phẩm chưa ghi báo cáo (thiếu reviews/product-review.yaml).')
    try:
        report = ProductReviewReport.model_validate(read_agent_yaml(report_file))
    except yaml.YAMLError as exc:
        raise ValueError(f'Báo cáo duyệt sản phẩm sai YAML: {exc}') from exc
    log = _log(root)
    previous = log['rounds'][-1] if len(log['rounds']) > log['submitted'] else None
    prior = previous if previous and not previous['passed'] and previous.get('snapshot') is not None else None
    full_recheck = budget_event is not None and review_budget.is_product_recheck(root, budget_event)
    prior_safety_ids = (
        {
            scoped_review.identify(item, 'at')['issue_id']
            for item in prior['issues']
            if item.get('blocking_safety')
        }
        if prior else set()
    )
    raw = report.model_dump(mode='json')
    if prior_safety_ids:
        for item in raw['issues']:
            if scoped_review.identify(item, 'at')['issue_id'] in prior_safety_ids:
                item['blocking_safety'] = True
    raw, visual_checks = visual_evidence.verify_product_review_issues(
        root,
        raw,
        round_number=len(log['rounds']) + 1,
        frame_extractor=frame_extractor,
        model_verifier=model_verifier,
        company=company,
        enable_model_verifier=enable_model_verifier,
    )
    unverified = [scoped_review.identify(item, 'at') for item in raw['issues']
                  if item['kind'] == 'unverified']
    raw['issues'] = [item for item in raw['issues'] if item['kind'] != 'unverified']
    ids = [scoped_review.identify(item, 'at')['issue_id'] for item in raw['issues']] + [
        item['issue_id'] for item in unverified]
    if len(set(ids)) != len(ids):
        raise ValueError('Duplicate issue_id')
    if prior:
        unchecked_ids = {item['issue_id'] for item in unverified}
        visual_ids = {scoped_review.identify(item, 'at')['issue_id'] for item in raw['issues']
                      if item['kind'] == 'needs_new_visual'}
        old_issues = [scoped_review.identify(item, 'at') for item in prior['issues']]
        if any(item.get('blocking_safety') and item['issue_id'] in unchecked_ids for item in old_issues):
            raise ValueError('Không thể chuyển blocking_safety sang unverified')
        # On a new report, the critic can send a previously scoped issue to visual generation.
        # Keep the historical round and its original edit scope in the log.
        prior = {**prior, 'issues': [
            {**item, 'edits': []} if item['issue_id'] in visual_ids and not item.get('blocking_safety') else item
            for item in old_issues
        ]}
    unchecked_criteria = frozenset(item['criterion'] for item in unverified)
    unknown = unchecked_criteria - CRITERIA.keys()
    if unknown:
        raise ValueError('Tiêu chí không tồn tại: ' + ', '.join(sorted(unknown)))
    report = ProductReviewReport.model_validate(scoped_review.reconcile(
        None if full_recheck else prior, raw, 'at',
        closed=previous.get('conference_dropped', []) if previous and not full_recheck else [],
    ))
    # An unchecked criterion must not inherit a stale score that its own report did not assign.
    for key in unchecked_criteria & raw['scores'].keys():
        report.scores[key] = raw['scores'][key]
    style_required = style_a_active(root)
    _validated(report, allow_legacy=not style_required, style_required=style_required,
               unverified_criteria=unchecked_criteria - {item['criterion'] for item in raw['issues']})
    unchecked_only = unchecked_criteria - {item.criterion for item in report.issues}
    blocking = criteria_for_revision(root)
    edit_paths = {scope.path for item in report.issues for scope in item.edits}
    entry = {
        'round': len(log['rounds']) + 1,
        'render_sha256': reviewed_hash,
        'bundle_sha256': review_bundle_hash(project),
        'rubric_version': rubric_version(root),
        'passed': (all(score >= PASS_SCORE for key, score in report.scores.items()
                       if key in blocking and key not in unchecked_only)
                   and len(report.decisions) <= MAX_DECISIONS
                   and not any(i.blocking_safety or i.kind == 'needs_new_visual' for i in report.issues)
                   and not (full_recheck and any(is_blocking_product_issue(i) for i in raw['issues']))),
        **report.model_dump(mode='json'),
        'unverified_checks': [
            {key: value for key, value in item.items() if key not in {'edits', 'blocking_safety'}}
            for item in unverified
        ],
        **({'visual_evidence_checks': visual_checks} if visual_checks else {}),
        'snapshot': snapshot(project, extra_paths=edit_paths),
        'product_inputs': product_inputs(root),
    }
    if budget_event:
        entry['budget_event_id'] = budget_event
        review_budget.record_evidence(root, 'product', budget_event, entry, result=True)
    log['rounds'].append(entry)
    if not review_budget.enabled(root):
        for old_round in log['rounds'][:-1]:
            old_round.pop('snapshot', None)
    write_yaml_atomic(root / LOG, {'version': 1, **log})
    (root / REREVIEW_FILE).unlink(missing_ok=True)
    report_file.unlink()
    return entry


def _video_src_files(repo: Path, edit_paths: set[str]) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    for subdir in _VIDEO_SRC_DIRS:
        base = repo / subdir
        if not base.is_dir():
            continue
        for p in base.rglob('*'):
            if not p.is_file() or p.suffix not in {'.ts', '.tsx'}:
                continue
            rel = p.relative_to(repo).as_posix()
            if _is_test_source(p) and rel not in edit_paths:
                continue
            files[rel] = p.read_bytes()
    return files


def repair_files(project: Path, *, include_guidance: bool = True) -> dict[str, bytes]:
    """Capture revision YAML files (plus optional read-only guidance), never shared repository code."""
    root = _root(project)
    repo = project.parent.parent
    files: dict[str, bytes] = {}
    for directory in _REVISION_YAML_DIRS:
        dir_path = root / directory
        if not dir_path.is_dir():
            continue
        for p in dir_path.rglob('*.yaml'):
            if p.is_file():
                files[p.relative_to(repo).as_posix()] = p.read_bytes()
    guidance = _revise_product_guidance_path(project)
    if include_guidance and guidance.is_file():
        files[guidance.relative_to(repo).as_posix()] = guidance.read_bytes()
    return files


def snapshot(project: Path, *, extra_paths: Iterable[str] | None = None) -> dict[str, str]:
    """Keep revision YAMLs plus storyboard-relevant and edit-scoped ``video/src/`` files."""
    root = _root(project)
    repo = project.parent.parent
    files = repair_files(project, include_guidance=False)
    edit_paths = _open_edit_paths(root) | set(extra_paths or ())
    files.update(_video_src_files(repo, edit_paths))
    for rel in edit_paths:
        if rel not in files and rel.startswith('video/src/') and (repo / rel).is_file():
            files[rel] = (repo / rel).read_bytes()
    keep_video_src = edit_paths | _storyboard_related_video_src(
        repo,
        root,
        [path for path in files if path.startswith('video/src/')],
    )
    return {
        path: raw.decode('utf-8')
        for path, raw in files.items()
        if not path.startswith('video/src/') or path in keep_video_src
    }


def incremental_context(project: Path, *, writer: bool = False) -> str:
    root = _root(project)
    if writer:
        revision = resolve_project_layout(project).manifest.active_revision
        if failure := r5_guidance_incident(project, _revise_product_guidance(project, revision)):
            return r5_scope_brief(failure)
    rounds = _cycle(root)
    if not rounds or rounds[-1]['passed'] or 'snapshot' not in rounds[-1]:
        return ''
    latest = rounds[-1]
    if not writer and review_budget.enabled(root):
        status = review_budget.review_budget_status(root, 'product')
        if (review_budget.product_recheck_hash(root, status) is not None
                or review_budget.product_posts_recheck_hash(root, status) is not None):
            return ''
    if writer:
        editor_issues = [item for item in latest['issues'] if item.get('kind', 'defect') == 'defect']
        current = snapshot(project)
        fragments: dict[str, str] = {}
        for item in editor_issues:
            for scope in item.get('edits', []):
                path = scope['path']
                fragments[f"{path}:{scope['start_line']}-{scope['end_line']}"] = ''.join(
                    current.get(path, '').splitlines(keepends=True)[scope['start_line']-1:scope['end_line']])
        parts = [
            'Open issues:\n' + yaml.safe_dump(editor_issues, allow_unicode=True),
            '\nEditable fragments:\n' + yaml.safe_dump(fragments, allow_unicode=True),
        ]
        allowed_scenes = sorted(_allowed_scene_ids(editor_issues))
        layout = resolve_project_layout(project)
        guidance_data = _revise_product_guidance(
            project, layout.manifest.active_revision, verify_input=False,
        )
        if not _has_explicit_scoped_guidance(guidance_data):
            from healthvideo.workflows import storyboard_design
            from healthvideo.workflows.gate_review import is_presentation_warning

            r5_findings = [
                row for row in storyboard_design.r5_contract_findings(root)
                if not is_presentation_warning(row.get('rule'))
            ]
            allowed_scenes = sorted(set(allowed_scenes) | set(storyboard_design.r5_contract_scenes(r5_findings)))
        sb_path = root / 'storyboard/storyboard.yaml'
        if allowed_scenes and sb_path.is_file():
            sb_data = read_yaml(sb_path)
            scenes = [
                scene for scene in sb_data.get('scenes', [])
                if isinstance(scene, Mapping) and scene.get('id') in allowed_scenes
            ]
            if scenes:
                parts.append(
                    '\nEditable storyboard scenes:\n'
                    + yaml.safe_dump(scenes, allow_unicode=True, sort_keys=False)
                )
        notes = revision_notes(project)
        if notes:
            parts.append('\n' + notes)
        return ''.join(parts)
    return (scoped_review.packet(latest['issues'], latest['snapshot'], snapshot(project))
            + _motion_evidence(root)
            + '\nPhân loại theo skill pyh-product-critic. Ghi criterion và kind cho mỗi issue. '
            'Chỉ chấm điều đã kiểm. Với unverified, ghi at, problem và fix là cách bác sĩ xem/nghe; '
            'bỏ edits và issue_statuses cho các mục đó. Ghi lại mục vòng trước nếu vẫn chưa kiểm được. '
            'Với needs_new_visual, ghi ID cảnh và mô tả bố cục mới trong fix, bỏ edits.\n'
            + '\nĐiểm và điểm khó đã ghi (chỉ đọc):\n' + yaml.safe_dump(
                {'scores': latest['scores'], 'decisions': latest.get('decisions', []),
                 'unverified_checks': latest.get('unverified_checks', [])}, allow_unicode=True))


def _motion_evidence(root: Path) -> str:
    """Attach measured intervals to the critic's incremental evidence packet."""
    path = root / 'reviews/motion-report.json'
    if not path.is_file():
        return '\nMotion evidence: motion-report.json unavailable; do not infer motion from stills.\n'
    try:
        report = json.loads(path.read_text(encoding='utf-8'))
        if report['video_sha256'] != sha256_file(root / 'renders/video.mp4'):
            return '\nMotion evidence: stale motion-report.json; video hash differs.\n'
        summary = {key: report[key] for key in ('passed', 'max_static_s', 'scenes_with_violation')}
        summary['static_runs'] = [
            {key: run[key] for key in ('scene_ids', 'start_s', 'end_s', 'duration_s')}
            for run in report['static_runs']
        ]
        return '\nMeasured motion-report.json evidence:\n' + json.dumps(summary, ensure_ascii=False)
    except (OSError, ValueError, KeyError, TypeError) as error:
        return f'\nMotion evidence unavailable: {error}\n'


def _is_locked_medical_rel(rel: str) -> bool:
    return (
        rel in {'script/script.yaml', 'assets/license-ledger.yaml', 'script/outline.yaml', 'script/questions.yaml'}
        or rel.startswith(('evidence/', 'explainer/'))
    )


def _normalize_scope_path(path: str, rev_prefix: str) -> str:
    if path.startswith(('video/src/', rev_prefix + '/')):
        return path
    if path in _EDITABLE_REV_YAMLS or _is_locked_medical_rel(path):
        return f'{rev_prefix}/{path}'
    return path


def _validate_storyboard_explainer_bindings(root: Path, storyboard: Storyboard) -> None:
    explainer = read_explainer(root)
    layers = {layer.id: layer for layer in explainer.layers}
    for scene in storyboard.scenes:
        if scene.explainer_layer_id is None:
            continue
        layer = layers.get(scene.explainer_layer_id)
        if layer is None:
            raise ValueError(f'Scene {scene.id}: unknown explainer layer {scene.explainer_layer_id}')
        if not scene_visual_matches_layer(scene.visual, layer.visual.kind):
            raise ValueError(
                f'Scene {scene.id}: visual must match explainer layer '
                f'{layer.id}: {layer.visual.kind}'
            )


def _scene_asset_refs(sb_data: Mapping[str, Any] | None) -> dict[str, set[str]]:
    refs: dict[str, set[str]] = {}
    if not isinstance(sb_data, Mapping):
        return refs
    for scene in sb_data.get('scenes', []):
        if not isinstance(scene, Mapping) or not scene.get('id'):
            continue
        sid = str(scene['id'])
        for asset_ref in scene.get('visual_assets') or ():
            if isinstance(asset_ref, Mapping) and asset_ref.get('path'):
                norm = PurePosixPath(str(asset_ref['path'])).as_posix()
                refs.setdefault(norm, set()).add(sid)
        for shot in scene.get('shots') or ():
            if not isinstance(shot, Mapping):
                continue
            for shot_path in shot.get('asset_paths') or ():
                if isinstance(shot_path, str) and shot_path.strip():
                    norm = PurePosixPath(shot_path).as_posix()
                    refs.setdefault(norm, set()).add(sid)
    return refs


def _is_audio_related_at(at: str) -> bool:
    low = at.lower()
    return any(token in low for token in (
        'voice-prep', 'pronunciation', 'video-qa', 'audio', 'âm thanh', 'phát âm', 'phụ đề',
    ))


def _is_shorts_related_issue(item: Mapping[str, Any]) -> bool:
    text = f"{item.get('at', '')} {item.get('problem', '')} {item.get('fix', '')}".lower()
    return 'short' in text or 'clip' in text or bool(_CLIP_ID_RE.search(str(item.get('at', ''))))


def _shorts_revision_hash(root: Path) -> str:
    return canonical_json_hash({
        'script': read_yaml(root / 'script/script.yaml'),
        'storyboard': read_yaml(root / 'storyboard/storyboard.yaml'),
    })


def _check_edit_targets(
    fixable_issues: Sequence[Mapping[str, Any]],
    rev_prefix: str,
) -> dict[str, list[dict]]:
    by_path: dict[str, list[dict]] = {}
    for item in fixable_issues:
        for raw_scope in item.get('edits', []):
            norm = _normalize_scope_path(raw_scope['path'], rev_prefix)
            scope = {**raw_scope, 'path': norm}
            if norm.startswith(rev_prefix + '/'):
                rel = norm[len(rev_prefix) + 1:]
                if _is_locked_medical_rel(rel):
                    raise ValueError('Repair scope violation: medical artifact is locked')
                if rel not in _EDITABLE_REV_YAMLS:
                    raise ValueError('Repair scope violation: product target is locked')
            elif not (norm.startswith(('video/src/anatomy/', 'video/src/components/', 'video/src/scenes/'))
                      and norm.endswith(('.ts', '.tsx'))):
                raise ValueError('Repair scope violation: product target is locked')
            by_path.setdefault(norm, []).append(scope)
    return by_path


def _validate_storyboard_domain_and_refs(
    root: Path,
    before_data: Mapping[str, Any],
    after_data: Mapping[str, Any],
) -> Storyboard:
    storyboard = Storyboard.model_validate(after_data)
    validate_anatomy_subjects(storyboard)
    if style_a_active(root):
        validate_style_a_mascot_poses(storyboard)
    script_path = root / 'script/script.yaml'
    ledger_path = root / 'evidence/ledger.yaml'
    script = Script.model_validate(read_yaml(script_path)) if script_path.is_file() else None
    if script is not None:
        validate_hook_outro(
            script,
            storyboard,
            require_brand=script.format_profile == 'hook_outro_v1',
            allow_line_references=True,
        )
    if script is not None and ledger_path.is_file():
        resolve_citations(
            script,
            read_yaml(ledger_path),
            storyboard.scenes,
            strict_line_ids=script.format_profile == 'hook_outro_v1',
        )
    assets_path = root / 'assets/asset-manifest.yaml'
    manifest = load_asset_manifest(assets_path) if assets_path.is_file() else None
    if manifest is not None:
        validate_asset_manifest(root, manifest)
        manifest_paths = {PurePosixPath(a.path).as_posix() for a in manifest.assets}
        before_refs = {
            PurePosixPath(ref['path']).as_posix()
            for scene in before_data.get('scenes', [])
            if isinstance(scene, Mapping)
            for ref in (scene.get('visual_assets') or ())
            if isinstance(ref, Mapping) and isinstance(ref.get('path'), str)
        }
        after_refs = {
            PurePosixPath(ref.path).as_posix()
            for s in storyboard.scenes
            for ref in s.visual_assets
        }
        retired_allowed = allowed_unreferenced_assets(root)
        allowed_orphans = {
            PurePosixPath(a.path).as_posix()
            for a in manifest.assets
            if not a.semantic
            and a.storyboard_role != 'brand'
            and a.kind is AssetKind.ILLUSTRATION
            and PurePosixPath(a.path).as_posix() in retired_allowed
        }
        orphaned = sorted((before_refs & manifest_paths) - after_refs - allowed_orphans)
        if orphaned:
            raise ValueError(f'visual asset is not referenced by storyboard: {orphaned[0]}')
    if (root / 'explainer/explainer.yaml').is_file():
        _validate_storyboard_explainer_bindings(root, storyboard)
    return storyboard


class PresentationContractRegressionError(ValueError):
    """Raised when a revise_product edit worsens the presentation contract or fails to reduce assigned contract faults."""


def _check_storyboard_layout_regression(
    project: Path,
    root: Path,
    before_data: Mapping[str, Any],
    storyboard: Storyboard,
    before_manifest_raw: bytes | None,
) -> None:
    script_path = root / 'script/script.yaml'
    if not script_path.is_file():
        return
    script = Script.model_validate(read_yaml(script_path))
    assets_path = root / 'assets/asset-manifest.yaml'
    manifest = load_asset_manifest(assets_path) if assets_path.is_file() else None
    before_manifest = manifest
    if before_manifest_raw is not None:
        try:
            before_manifest = AssetManifest.model_validate(yaml.safe_load(before_manifest_raw))
        except (TypeError, ValueError, yaml.YAMLError):
            before_manifest = manifest
    _check_no_new_layout_errors(
        project, script, before_data, storyboard, manifest, before_manifest=before_manifest,
    )


def _check_storyboard_repair(
    project: Path,
    root: Path,
    before_raw: bytes | None,
    after_raw: bytes | None,
    allowed_scenes: set[str],
    *,
    before_manifest_raw: bytes | None = None,
    check_layout: bool = True,
) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
    before_data = yaml.safe_load(before_raw) if before_raw is not None else {}
    after_data = yaml.safe_load(after_raw) if after_raw is not None else {}
    if before_raw == after_raw:
        return before_data, after_data
    if before_raw is None or after_raw is None or not allowed_scenes:
        raise ValueError('Repair scope violation: product target is locked')
    scoped_review.check_nodes(before_raw, after_raw, allowed_scenes, 'scenes')
    before_scenes = {
        s['id']: s for s in before_data.get('scenes', []) if isinstance(s, Mapping) and 'id' in s
    }
    after_scenes = {
        s['id']: s for s in after_data.get('scenes', []) if isinstance(s, Mapping) and 'id' in s
    }
    for sid in allowed_scenes:
        if sid not in before_scenes or sid not in after_scenes:
            continue
        for field in _LOCKED_SCENE_FIELDS:
            if before_scenes[sid].get(field) != after_scenes[sid].get(field):
                raise ValueError(f'Repair scope violation: medical field {field} in scene {sid} is locked')
    storyboard = _validate_storyboard_domain_and_refs(root, before_data, after_data)
    if check_layout:
        _check_storyboard_layout_regression(project, root, before_data, storyboard, before_manifest_raw)
    return before_data, after_data


def _layout_errors(project: Path, script: Script, storyboard: Storyboard, manifest) -> set[str]:
    try:
        validate_estimated_layout(project, script, storyboard, manifest)
    except ValueError as error:
        return {line.strip() for line in str(error).splitlines()[1:] if line.strip()}
    return set()


def _check_no_new_layout_errors(
    project: Path,
    script: Script,
    before_data: Mapping[str, Any],
    storyboard: Storyboard,
    manifest,
    *,
    before_manifest=None,
) -> None:
    # PYH-002 2026-11-28: a correct S19 fix was rolled back twice because the +-10% voice estimate
    # flagged locked S10, which passed on the real voice. A scoped repair must not add faults;
    # faults in scenes it may not touch are not its to fix, and produce re-measures the real voice.
    baseline_manifest = before_manifest if before_manifest is not None else manifest
    try:
        baseline = _layout_errors(project, script, Storyboard.model_validate(before_data), baseline_manifest)
    except ValueError:
        baseline = set()
    new = _layout_errors(project, script, storyboard, manifest) - baseline
    if not new:
        return
    # The whole-video D1 message changes when a repair removes contributing shots.
    # Compare the worst reported ratio across the estimate and its speed variants.
    baseline_d1 = max(
        (Fraction(int(match[1]), int(match[2]))
         for issue in baseline if (match := _D1_LAYOUT_RATIO.search(issue))),
        default=Fraction(0),
    )
    new = {
        issue for issue in new
        if not (match := _D1_LAYOUT_RATIO.search(issue)) or Fraction(int(match[1]), int(match[2])) > baseline_d1
    }
    if new:
        raise ValueError('Estimated layout precheck failed:\n' + '\n'.join(sorted(new)))


def _verify_asset_manifest_scene_scope(
    before_manifest: AssetManifest,
    after_manifest: AssetManifest,
    before_sb: Mapping[str, Any],
    after_sb: Mapping[str, Any],
    allowed_scenes: set[str],
    *,
    illustrations_only: bool = True,
) -> None:
    before_by_path = {PurePosixPath(asset.path).as_posix(): asset for asset in before_manifest.assets}
    after_by_path = {PurePosixPath(asset.path).as_posix(): asset for asset in after_manifest.assets}
    for path, asset in before_by_path.items():
        if asset.semantic or asset.storyboard_role == 'brand':
            updated = after_by_path.get(path)
            if (updated is None
                    or updated.sha256 != asset.sha256
                    or updated.semantic != asset.semantic
                    or updated.storyboard_role != asset.storyboard_role
                    or updated != asset):
                msg = ('Repair scope violation: medical artifact is locked'
                       if asset.semantic else f'Repair scope violation: product target is locked (brand asset {path})')
                raise ValueError(msg)
    refs_before = _scene_asset_refs(before_sb)
    refs_after = _scene_asset_refs(after_sb)
    for path in sorted(before_by_path.keys() | after_by_path.keys()):
        old_asset = before_by_path.get(path)
        new_asset = after_by_path.get(path)
        if old_asset == new_asset:
            continue
        if new_asset is not None and (new_asset.semantic or new_asset.storyboard_role == 'brand'):
            raise ValueError(f'Repair scope violation: product target is locked (semantic/brand asset {path})')
        if illustrations_only and (
            (old_asset is not None and old_asset.kind is not AssetKind.ILLUSTRATION)
            or (new_asset is not None and new_asset.kind is not AssetKind.ILLUSTRATION)
        ):
            raise ValueError(f'Repair scope violation: product target is locked (only illustration assets editable: {path})')
        referencing = refs_before.get(path, set()) | refs_after.get(path, set())
        if not allowed_scenes or not referencing or not referencing.issubset(allowed_scenes):
            raise ValueError(
                f'Repair scope violation: product target is locked '
                f'(assets/asset-manifest.yaml entry {path} outside assigned scenes)'
            )


def _check_asset_manifest_repair(
    root: Path,
    before_raw: bytes | None,
    after_raw: bytes | None,
    before_sb: Mapping[str, Any],
    after_sb: Mapping[str, Any],
    allowed_scenes: set[str],
) -> None:
    if before_raw == after_raw:
        return
    if before_raw is None or after_raw is None:
        raise ValueError('Repair scope violation: product target is locked')
    before_manifest = AssetManifest.model_validate(yaml.safe_load(before_raw))
    after_manifest = AssetManifest.model_validate(yaml.safe_load(after_raw))
    validate_asset_manifest(root, after_manifest)
    _verify_asset_manifest_scene_scope(
        before_manifest, after_manifest, before_sb, after_sb, allowed_scenes,
    )


def _check_clip_plan_repair(
    root: Path,
    cp_key: str,
    before_raw: bytes | None,
    after_raw: bytes | None,
    before_sb: Mapping[str, Any],
    after_sb: Mapping[str, Any],
    fixable_issues: Sequence[Mapping[str, Any]],
    allowed_scenes: set[str],
    edits_by_path: Mapping[str, list[dict]],
) -> None:
    if before_raw == after_raw:
        return
    if before_raw is None or after_raw is None:
        raise ValueError('Repair scope violation: product target is locked')
    before_cp = ClipPlan.model_validate(yaml.safe_load(before_raw))
    after_cp = ClipPlan.model_validate(yaml.safe_load(after_raw))
    if cp_key in edits_by_path:
        scoped_review.check_edits({cp_key: before_raw}, {cp_key: after_raw}, edits_by_path[cp_key])
    else:
        explicit_clips = {
            cid for item in fixable_issues for cid in _CLIP_ID_RE.findall(str(item.get('at', '')))
        }
        sb_before = Storyboard.model_validate(before_sb) if before_sb else None
        sb_after = Storyboard.model_validate(after_sb) if after_sb else None
        allowed_clips = set(explicit_clips)
        for plan, sb in ((before_cp, sb_before), (after_cp, sb_after)):
            if sb is None:
                continue
            for clip in plan.clips:
                try:
                    scenes = resolve_clip_scenes(clip, sb)
                except ValueError:
                    allowed_clips.add(clip.id)
                    continue
                if any(scene.id in allowed_scenes for scene in scenes):
                    allowed_clips.add(clip.id)
        if not allowed_clips:
            raise ValueError('Repair scope violation: product target is locked')
        scoped_review.check_nodes(before_raw, after_raw, allowed_clips, 'clips')
    if after_sb:
        sb_after = Storyboard.model_validate(after_sb)
        if sb_after.format_profile == 'youtube_long':
            ledger = read_yaml(root / 'evidence/ledger.yaml')
            claims = {
                c.id: c
                for c in (EvidenceClaim.model_validate(item) for item in ledger.get('claims', []))
            }
            validate_clip_plan(after_cp, sb_after, claims)


def _check_voice_prep_repair(
    root: Path,
    vp_key: str,
    before_raw: bytes | None,
    after_raw: bytes | None,
    fixable_issues: Sequence[Mapping[str, Any]],
    edits_by_path: Mapping[str, list[dict]],
) -> None:
    if before_raw == after_raw:
        return
    if before_raw is None or after_raw is None:
        raise ValueError('Repair scope violation: product target is locked')
    has_audio_issue = any(
        item.get('criterion') == 'am_thanh_phu_de' or _is_audio_related_at(str(item.get('at', '')))
        for item in fixable_issues
    )
    if not has_audio_issue and vp_key not in edits_by_path:
        raise ValueError('Repair scope violation: product target is locked')
    if vp_key in edits_by_path and not any(
        not item.get('edits') and (item.get('criterion') == 'am_thanh_phu_de'
                                   or _is_audio_related_at(str(item.get('at', ''))))
        for item in fixable_issues
    ):
        scoped_review.check_edits({vp_key: before_raw}, {vp_key: after_raw}, edits_by_path[vp_key])
    sheet = VoicePrepSheet.model_validate(yaml.safe_load(after_raw))
    expected_hash = canonical_json_hash(read_yaml(root / 'script/script.yaml'))
    if sheet.script_hash != expected_hash:
        raise ValueError('script/voice-prep.yaml script_hash không khớp script/script.yaml')


def _check_posts_repairs(
    root: Path,
    rev_prefix: str,
    before: Mapping[str, bytes],
    after: Mapping[str, bytes],
    fixable_issues: Sequence[Mapping[str, Any]],
    edits_by_path: Mapping[str, list[dict]],
) -> None:
    from healthvideo.workflows.gate_review import check_revision_posts

    posts_key = f'{rev_prefix}/posts/posts.yaml'
    if before.get(posts_key) != after.get(posts_key):
        before_raw, after_raw = before.get(posts_key), after.get(posts_key)
        if before_raw is None or after_raw is None:
            raise ValueError('Repair scope violation: product target is locked')
        has_posts_issue = any(
            item.get('criterion') == 'bai_dang' or 'posts' in str(item.get('at', '')).lower()
            for item in fixable_issues
        )
        if not has_posts_issue and posts_key not in edits_by_path:
            raise ValueError('Repair scope violation: product target is locked')
        if posts_key in edits_by_path and not any(
            not item.get('edits') and (item.get('criterion') == 'bai_dang'
                                       or 'posts' in str(item.get('at', '')).lower())
            for item in fixable_issues
        ):
            scoped_review.check_edits(
                {posts_key: before_raw}, {posts_key: after_raw}, edits_by_path[posts_key]
            )
        before_posts = yaml.safe_load(before_raw)
        is_postset = isinstance(before_posts, Mapping) and bool(set(before_posts) & _POSTSET_KEYS)
        if is_postset:
            errors = check_revision_posts(root)
            if errors:
                raise ValueError('; '.join(errors))

    sp_key = f'{rev_prefix}/posts/shorts-plan.yaml'
    if before.get(sp_key) != after.get(sp_key):
        before_raw, after_raw = before.get(sp_key), after.get(sp_key)
        if before_raw is None or after_raw is None:
            raise ValueError('Repair scope violation: product target is locked')
        before_sp = ShortsPlan.model_validate(yaml.safe_load(before_raw))
        after_sp = ShortsPlan.model_validate(yaml.safe_load(after_raw))
        has_shorts_issue = any(_is_shorts_related_issue(item) for item in fixable_issues)
        if sp_key in edits_by_path and not any(
            not item.get('edits') and _is_shorts_related_issue(item) for item in fixable_issues
        ):
            scoped_review.check_edits(
                {sp_key: before_raw}, {sp_key: after_raw}, edits_by_path[sp_key]
            )
        elif not has_shorts_issue and sp_key not in edits_by_path:
            expected_rev_hash = _shorts_revision_hash(root)
            if after_sp != before_sp.model_copy(update={'revision_hash': expected_rev_hash}):
                raise ValueError('Repair scope violation: product target is locked')


def _revise_product_guidance_path(project: Path) -> Path:
    return project.parent.parent / 'topics/logs' / project.name / 'leader-guidance.yaml'


def _revise_product_guidance(
    project: Path, active_revision: str, *, verify_input: bool = True,
) -> dict[str, Any] | None:
    """Return active Coordinator guidance dict targeting ``revise_product`` for this revision, if any."""
    from healthvideo.workflows.guidance import read

    data = read(_revise_product_guidance_path(project), project, active_revision, verify_input=verify_input)
    if not data or data.get('step') != 'revise_product':
        return None
    return dict(data)


def _has_explicit_scoped_guidance(guidance_data: Mapping[str, Any] | None) -> bool:
    if not isinstance(guidance_data, Mapping):
        return False
    scoped = bool(
        guidance_data.get('role') == 'storyboard_director'
        or guidance_data.get('source') in {'auto-resolution', 'case_conference', 'repair-needs-asset'}
    )
    if not scoped:
        return False
    if isinstance(guidance_data.get('scenes'), list) and any(
        _SCENE_ID_RE.fullmatch(str(s)) for s in guidance_data['scenes']
    ):
        return True
    target = guidance_data.get('target')
    return bool(isinstance(target, Mapping) and target.get('scene'))


def checkpoint_r5_contract_scenes(revision_root: Path) -> set[str]:
    """Return R5 contract failing scene IDs from the pre-turn repair checkpoint (or current storyboard)."""
    from healthvideo.workflows import storyboard_design

    sb_raw: bytes | Mapping[str, Any] | None = None
    am_raw: bytes | Mapping[str, Any] | None = None
    cp_path = revision_root / REPAIR_CHECKPOINT
    if cp_path.is_file():
        try:
            cp_data = read_yaml(cp_path)
            cp_files = cp_data.get('files') if isinstance(cp_data, Mapping) else None
            if isinstance(cp_files, Mapping):
                if isinstance(cp_files.get('storyboard/storyboard.yaml'), str):
                    sb_raw = cp_files['storyboard/storyboard.yaml'].encode('utf-8')
                if isinstance(cp_files.get('assets/asset-manifest.yaml'), str):
                    am_raw = cp_files['assets/asset-manifest.yaml'].encode('utf-8')
        except (OSError, TypeError, ValueError, yaml.YAMLError):
            sb_raw = None
            am_raw = None
    from healthvideo.workflows.gate_review import is_presentation_warning

    findings = [
        row for row in storyboard_design.r5_contract_findings(
            revision_root, storyboard_raw=sb_raw, asset_manifest_raw=am_raw,
        )
        if not is_presentation_warning(row.get('rule'))
    ]
    return set(storyboard_design.r5_contract_scenes(findings))


def _revise_product_guidance_brief(
    project: Path, active_revision: str, *, verify_input: bool = True,
) -> str:
    """Return active Coordinator brief targeting ``revise_product`` for this revision, if any."""
    data = _revise_product_guidance(project, active_revision, verify_input=verify_input)
    if not data:
        return ''
    return str(data.get('brief') or '').strip()


def r5_guidance_incident(project: Path, guide: Mapping[str, Any] | None) -> incidents.Incident | None:
    """Read the scoped production incident behind an assignment, including old handoffs."""
    if (not guide or guide.get('step') != 'revise_product' or guide.get('role') != 'storyboard_director'
            or guide.get('source') not in {'r5-production', 'factory-repair'}):
        return None
    origin = (guide.get('origin') or {}).get('incident_key', '')
    failure = incidents.incident_by_key(project.parent.parent, project.name, origin)
    if (failure and failure.revision == guide.get('revision') and incidents.r5_presentation_scope(failure)):
        return failure
    return None


def r5_scope_brief(failure: incidents.Incident) -> str:
    from healthvideo.workflows import storyboard_design
    from healthvideo.workflows.gate_review import is_presentation_warning

    scope = incidents.r5_presentation_scope(failure)
    shots = sorted({shot for ids in scope.values() for shot in ids})
    rows = [row for row in (failure.details or {}).get('findings', ())
            if isinstance(row, Mapping) and not is_presentation_warning(row.get('rule'))]
    return (f"Cảnh được giao: {', '.join(sorted(scope))}.\n"
            f"Shot được giao: {', '.join(shots) or 'theo cảnh'}.\n"
            'Chỉ sửa storyboard hoặc asset trong phạm vi dưới đây. Giữ nguyên lời đọc và dữ kiện đã duyệt.\n'
            f'Xử lý lỗi R5 sau:\n{storyboard_design.format_r5_contract_findings(rows)}')


def _check_r5_shot_scope(before: Mapping[str, Any], after: Mapping[str, Any],
                         scope: Mapping[str, set[str]]) -> None:
    after_scenes = {scene['id']: scene for scene in after.get('scenes', ())}
    for scene in before.get('scenes', ()):
        allowed = scope.get(scene['id'])
        if not allowed:
            continue
        edited = after_scenes[scene['id']]
        for field in ('shots', 'resolved_shots'):
            old = scene.get(field) or ()
            new = edited.get(field) or ()
            if ([shot['id'] for shot in old] != [shot['id'] for shot in new]
                    or any(a != b for a, b in zip(old, new) if a['id'] not in allowed)):
                raise ValueError(f"Repair scope violation: unassigned shots in scene {scene['id']} are locked")


def check_repair(project: Path, before: dict[str, bytes], *, guidance_brief: str | None = None) -> None:
    """Verify surgical Station 12 repair stayed strictly within permitted product targets."""
    root = _root(project)
    layout = resolve_project_layout(project)
    repo = project.parent.parent
    after = repair_files(project)
    guidance_key = _revise_product_guidance_path(project).relative_to(repo).as_posix()
    if after.get(guidance_key) != before.get(guidance_key):
        raise ValueError('Repair scope violation: leader guidance is read-only')
    guidance_data = _revise_product_guidance(
        project, layout.manifest.active_revision, verify_input=False,
    )
    if guidance_brief is None:
        guidance_brief = str(guidance_data.get('brief') or '').strip() if guidance_data else ''
    rounds = _cycle(root)
    if not rounds and not guidance_brief:
        return
    if rounds:
        latest = rounds[-1]
    else:
        all_rounds = _log(root)['rounds']
        latest = all_rounds[-1] if all_rounds else {'issues': []}
    fixable_issues = [item for item in latest.get('issues', [])
                      if item.get('kind', 'defect') == 'defect' and item.get('fixable')]
    if guidance_brief:
        fixable_issues.append({
            'at': guidance_brief,
            'criterion': 'mo_ket',
            'fixable': True,
            'edits': [],
        })
    rev_prefix = root.relative_to(repo).as_posix()
    edits_by_path = _check_edit_targets(fixable_issues, rev_prefix)
    for key, raw in after.items():
        if key.startswith(rev_prefix + '/') and key.endswith('.yaml') and before.get(key) != raw:
            validate_agent_text(yaml.safe_load(raw), key)

    for key in before.keys() | after.keys():
        if not key.startswith(rev_prefix + '/'):
            continue
        rel = key[len(rev_prefix) + 1:]
        if _is_locked_medical_rel(rel):
            if before.get(key) != after.get(key):
                raise ValueError('Repair scope violation: medical artifact is locked')
        elif (rel not in _EDITABLE_REV_YAMLS and before.get(key) != after.get(key)) or (
            rel in _EDITABLE_REV_YAMLS and (key in before) != (key in after)
        ):
            raise ValueError('Repair scope violation: product target is locked')

    allowed_scenes = _allowed_scene_ids(latest.get('issues', []))
    guidance_matches_brief = (
        guidance_data is not None
        and (guidance_brief == '' or guidance_brief == str(guidance_data.get('brief') or '').strip())
    )
    scoped_guidance = bool(
        guidance_data is not None
        and (
            guidance_data.get('role') == 'storyboard_director'
            or guidance_data.get('source') in {'auto-resolution', 'case_conference', 'repair-needs-asset'}
        )
    )
    if guidance_matches_brief and isinstance(guidance_data.get('scenes'), list):
        explicit_scenes = {
            str(s) for s in guidance_data['scenes'] if _SCENE_ID_RE.fullmatch(str(s))
        }
        allowed_scenes = explicit_scenes if scoped_guidance else (allowed_scenes | explicit_scenes)
    elif (
        guidance_matches_brief
        and isinstance(guidance_data.get('target'), Mapping)
        and guidance_data['target'].get('scene')
    ):
        target_scene = {str(guidance_data['target']['scene'])}
        allowed_scenes = target_scene if scoped_guidance else (allowed_scenes | target_scene)
    elif guidance_brief:
        allowed_scenes |= set(_SCENE_ID_RE.findall(guidance_brief))
    sb_key = f'{rev_prefix}/storyboard/storyboard.yaml'
    am_key = f'{rev_prefix}/assets/asset-manifest.yaml'
    from healthvideo.workflows import storyboard_design

    if not (guidance_matches_brief and _has_explicit_scoped_guidance(guidance_data)):
        from healthvideo.workflows.gate_review import is_presentation_warning

        r5_before_findings = [
            row for row in storyboard_design.r5_contract_findings(
                root,
                storyboard_raw=before.get(sb_key),
                asset_manifest_raw=before.get(am_key),
            )
            if not is_presentation_warning(row.get('rule'))
        ]
        allowed_scenes |= set(storyboard_design.r5_contract_scenes(r5_before_findings))
    r5_incident = r5_guidance_incident(project, guidance_data) if guidance_matches_brief else None
    shot_scope = incidents.r5_presentation_scope(r5_incident) if r5_incident else {}
    if shot_scope:
        allowed_scenes = set(shot_scope)
    before_sb, after_sb = _check_storyboard_repair(
        project, root, before.get(sb_key), after.get(sb_key), allowed_scenes,
        before_manifest_raw=before.get(am_key),
        check_layout=False,
    )
    if shot_scope:
        _check_r5_shot_scope(before_sb, after_sb, shot_scope)
    _check_asset_manifest_repair(
        root, before.get(am_key), after.get(am_key), before_sb, after_sb, allowed_scenes
    )
    targets_contract = storyboard_design.brief_targets_presentation_contract(
        guidance_brief, guidance_data,
    )
    _check_presentation_contract(
        root, before.get(sb_key), after.get(sb_key),
        before.get(am_key), after.get(am_key), allowed_scenes,
        require_improvement=targets_contract,
    )
    if before.get(sb_key) != after.get(sb_key):
        _check_storyboard_layout_regression(
            project, root, before_sb, Storyboard.model_validate(after_sb), before.get(am_key),
        )
    cp_key = f'{rev_prefix}/script/clip-plan.yaml'
    _check_clip_plan_repair(
        root, cp_key, before.get(cp_key), after.get(cp_key),
        before_sb, after_sb, fixable_issues, allowed_scenes, edits_by_path,
    )
    vp_key = f'{rev_prefix}/script/voice-prep.yaml'
    _check_voice_prep_repair(
        root, vp_key, before.get(vp_key), after.get(vp_key), fixable_issues, edits_by_path
    )
    _check_posts_repairs(root, rev_prefix, before, after, fixable_issues, edits_by_path)


def _check_presentation_contract(
    root: Path,
    before_board: bytes | Mapping[str, Any] | None,
    after_board: bytes | Mapping[str, Any] | None,
    before_manifest: bytes | Mapping[str, Any] | None,
    after_manifest: bytes | Mapping[str, Any] | None,
    assigned_scenes: set[str],
    *,
    require_improvement: bool = True,
) -> None:
    """3D.52 no-regression: a presentation turn may not trade one criterion for another.

    Raising ``PresentationContractRegressionError`` (a ``ValueError``) makes the runner
    restore the checkpoint and return the turn to the agent in the same round with this
    message (no render, no new review round).
    """
    if before_board is None or (before_board == after_board and before_manifest == after_manifest):
        return
    from healthvideo.workflows import storyboard_design

    contract_before = storyboard_design.presentation_contract_findings(
        root, before_board, asset_manifest=before_manifest,
    )
    contract_after = storyboard_design.presentation_contract_findings(
        root, after_board, asset_manifest=after_manifest,
    )
    problems = storyboard_design.contract_regressions(
        contract_before,
        contract_after,
        assigned_scenes=assigned_scenes,
        require_improvement=require_improvement,
    )
    if problems:
        raise PresentationContractRegressionError(
            'Presentation contract regression: lượt sửa làm xấu hợp đồng trình bày, chưa dựng, '
            'sửa tiếp trong lượt này (cảnh · tiêu chí: trước → sau):\n'
            + '\n'.join(f'- {item}' for item in problems)
            + '\n' + storyboard_design.PRESENTATION_CRITERIA
        )


def finalize_product_repair(project: Path, before: dict[str, bytes], *, guidance_brief: str | None = None) -> None:
    """Sync derived presentation hashes after surgical Station 12 repairs pass check_repair."""
    from healthvideo.workflows.gate_review import (
        MEDICAL_APPROVAL_ARTIFACT,
        hash_reviewed_artifacts,
        medical_reviewed_paths,
        verify_approval_hashes,
    )

    layout = resolve_project_layout(project)
    root = layout.artifact_root
    repo = project.parent.parent
    rev_prefix = root.relative_to(repo).as_posix()
    sb_path = root / 'storyboard/storyboard.yaml'
    sb_changed = (
        sb_path.is_file()
        and before.get(f'{rev_prefix}/storyboard/storyboard.yaml') != sb_path.read_bytes()
    )
    shorts_path = root / 'posts/shorts-plan.yaml'
    if sb_changed and shorts_path.is_file():
        plan = ShortsPlan.model_validate(read_yaml(shorts_path))
        new_rev_hash = _shorts_revision_hash(root)
        if plan.revision_hash != new_rev_hash:
            updated_plan = plan.model_copy(update={'revision_hash': new_rev_hash})
            write_yaml_atomic(shorts_path, updated_plan.model_dump(mode='json'))

    changed_presentation: list[str] = []
    for rel in sorted(_PRESENTATION_APPROVAL_KEYS):
        path = root / rel
        current_raw = path.read_bytes() if path.is_file() else None
        if before.get(f'{rev_prefix}/{rel}') != current_raw:
            changed_presentation.append(rel)

    approval_path = root / MEDICAL_APPROVAL_ARTIFACT
    if not (approval_path.is_file() and changed_presentation):
        return
    approval = GateApprovalRecord.model_validate(read_yaml(approval_path))
    if approval.kind is not GateKind.MEDICAL:
        raise ValueError('reviews/medical-approval.yaml phải là bản duyệt y khoa')
    check = verify_approval_hashes(root, approval)
    for key in check['mismatched_files']:
        if key not in _PRESENTATION_APPROVAL_KEYS:
            raise ValueError(f'Khóa y khoa lõi không khớp bản duyệt gốc: {key}')
    reviewed_paths = medical_reviewed_paths(root)
    presentation_paths = {
        rel: reviewed_paths[rel]
        for rel in _PRESENTATION_APPROVAL_KEYS
        if rel in reviewed_paths
    }
    current_hashes = hash_reviewed_artifacts(
        presentation_paths, hash_scheme=approval.hash_scheme, revision_root=root,
    )
    old_hashes = dict(approval.artifact_hashes)
    new_hashes = dict(approval.artifact_hashes)
    for rel in _PRESENTATION_APPROVAL_KEYS:
        if rel in current_hashes:
            new_hashes[rel] = current_hashes[rel]
        elif not (root / rel).is_file():
            new_hashes.pop(rel, None)
    write_yaml_atomic(
        approval_path,
        approval.model_copy(update={'artifact_hashes': new_hashes}).model_dump(mode='json'),
    )
    sync_log_path = root / MEDICAL_HASH_SYNC_LOG
    existing = read_yaml(sync_log_path) if sync_log_path.is_file() else {}
    entries = list(existing.get('entries', []))
    rounds = _cycle(root)
    if guidance_brief is None:
        guidance_brief = _revise_product_guidance_brief(project, layout.manifest.active_revision)
    scope_rounds = rounds or (_log(root)['rounds'] if guidance_brief else [])
    allowed_scenes = set(_SCENE_ID_RE.findall(guidance_brief))
    if scope_rounds:
        allowed_scenes |= _allowed_scene_ids(scope_rounds[-1].get('issues', []))
    entries.append({
        'at': datetime.now(UTC).isoformat(),
        'round': rounds[-1]['round'] if rounds else None,
        'allowed_scenes': sorted(allowed_scenes),
        'changed_artifacts': changed_presentation,
        'updated_hashes': {
            rel: {'before': old_hashes.get(rel), 'after': new_hashes.get(rel)}
            for rel in changed_presentation
        },
    })
    write_yaml_atomic(sync_log_path, {'version': 1, 'entries': entries})
    _record_presentation_baselines(root, changed_presentation, new_hashes)


def _record_presentation_baselines(
    root: Path,
    rels: Iterable[str],
    expected_hashes: Mapping[str, str] | None = None,
    *,
    max_per_file: int = _PRESENTATION_BASELINES_MAX_PER_FILE,
) -> Path | None:
    """Persist synced presentation YAML contents keyed by hash so subsequent drift syncs find their baseline."""
    targets = [rel for rel in sorted(set(rels)) if rel in _PRESENTATION_APPROVAL_KEYS]
    if not targets:
        return None
    path = root / PRESENTATION_BASELINES
    snapshots: dict[str, list[dict[str, str]]] = {}
    if path.is_file():
        try:
            raw = read_yaml(path)
        except (OSError, TypeError, ValueError, yaml.YAMLError):
            raw = None
        if isinstance(raw, Mapping) and isinstance(raw.get('snapshots'), Mapping):
            for k, rows in raw['snapshots'].items():
                if isinstance(k, str) and isinstance(rows, list):
                    snapshots[k] = [
                        dict(row) for row in rows
                        if isinstance(row, Mapping)
                        and isinstance(row.get('hash'), str)
                        and isinstance(row.get('content'), str)
                    ]
    now_iso = datetime.now(UTC).isoformat()
    changed = False
    for rel in targets:
        file_path = root / rel
        if not file_path.is_file():
            continue
        raw_text = file_path.read_text(encoding='utf-8')
        try:
            parsed = yaml.safe_load(raw_text)
        except yaml.YAMLError:
            continue
        if not isinstance(parsed, Mapping):
            continue
        digest = canonical_json_hash(parsed)
        expected = expected_hashes.get(rel) if expected_hashes else None
        if expected and digest != expected:
            digest = expected
        rows = [row for row in snapshots.get(rel, []) if row.get('hash') != digest]
        rows.append({'hash': digest, 'content': raw_text, 'at': now_iso})
        if max_per_file > 0:
            rows = rows[-max_per_file:]
        snapshots[rel] = rows
        changed = True
    if not changed:
        return None
    write_yaml_atomic(
        path,
        {
            'version': 1,
            'updated_at': now_iso,
            'snapshots': snapshots,
        },
    )
    return path


def save_repair_checkpoint(project: Path, before: Mapping[str, bytes]) -> Path | None:
    """Persist pre-turn presentation YAMLs so interrupted repairs can roll back or recover."""
    root = _root(project)
    repo = project.parent.parent
    rev_prefix = root.relative_to(repo).as_posix()
    files: dict[str, str] = {}
    for rel in sorted(_PRESENTATION_APPROVAL_KEYS):
        raw = before.get(f'{rev_prefix}/{rel}')
        if raw is None:
            continue
        files[rel] = raw.decode('utf-8')
    if not files:
        return None
    target = root / REPAIR_CHECKPOINT
    write_yaml_atomic(
        target,
        {
            'version': 1,
            'at': datetime.now(UTC).isoformat(),
            'files': files,
        },
    )
    return target


def clear_repair_checkpoint(project: Path) -> None:
    """Remove any temporary Station 12 repair checkpoint for the active revision."""
    (_root(project) / REPAIR_CHECKPOINT).unlink(missing_ok=True)


def _load_approved_presentation_baselines(
    root: Path,
    approval: GateApprovalRecord,
    keys: set[str],
) -> dict[str, Mapping[str, Any]]:
    baselines: dict[str, Mapping[str, Any]] = {}
    cp_path = root / REPAIR_CHECKPOINT
    cp_files: Mapping[str, Any] = {}
    if cp_path.is_file():
        try:
            cp_raw = read_yaml(cp_path)
            if isinstance(cp_raw, Mapping) and isinstance(cp_raw.get('files'), Mapping):
                cp_files = cp_raw['files']
        except (OSError, TypeError, ValueError, yaml.YAMLError):
            cp_files = {}

    rounds: list[Mapping[str, Any]] = []
    log_path = root / LOG
    if log_path.is_file():
        try:
            log_data = read_yaml(log_path)
            if isinstance(log_data, Mapping) and isinstance(log_data.get('rounds'), list):
                rounds = [r for r in log_data['rounds'] if isinstance(r, Mapping)]
        except (OSError, TypeError, ValueError, yaml.YAMLError):
            rounds = []

    saved_snapshots: Mapping[str, Any] = {}
    baselines_path = root / PRESENTATION_BASELINES
    if baselines_path.is_file():
        try:
            raw_baselines = read_yaml(baselines_path)
            if isinstance(raw_baselines, Mapping) and isinstance(raw_baselines.get('snapshots'), Mapping):
                saved_snapshots = raw_baselines['snapshots']
        except (OSError, TypeError, ValueError, yaml.YAMLError):
            saved_snapshots = {}

    for rel in sorted(keys):
        expected_hash = approval.artifact_hashes.get(rel)
        if not expected_hash:
            continue
        candidates: list[str] = []
        raw_saved = saved_snapshots.get(rel)
        if isinstance(raw_saved, list):
            matching = [
                row['content']
                for row in reversed(raw_saved)
                if isinstance(row, Mapping)
                and row.get('hash') == expected_hash
                and isinstance(row.get('content'), str)
            ]
            fallback = [
                row['content']
                for row in reversed(raw_saved)
                if isinstance(row, Mapping)
                and row.get('hash') != expected_hash
                and isinstance(row.get('content'), str)
            ]
            candidates.extend(matching)
            candidates.extend(fallback)
        if isinstance(cp_files.get(rel), str):
            candidates.append(cp_files[rel])
        for round_entry in reversed(rounds):
            snap = round_entry.get('snapshot')
            if not isinstance(snap, Mapping):
                continue
            for snap_key, snap_val in snap.items():
                if isinstance(snap_val, str) and (snap_key == rel or snap_key.endswith('/' + rel)):
                    candidates.append(snap_val)
        for text in candidates:
            try:
                parsed = yaml.safe_load(text)
            except yaml.YAMLError:
                continue
            if isinstance(parsed, Mapping) and canonical_json_hash(parsed) == expected_hash:
                baselines[rel] = parsed
                break
    return baselines


def _verify_presentation_recovery_invariants(
    root: Path,
    mismatched: set[str],
    baselines: Mapping[str, Mapping[str, Any]],
) -> list[str]:
    checked_fields: list[str] = []
    for rel in sorted(mismatched):
        if rel not in baselines:
            raise ValueError(f'Không tìm thấy bản snapshot đã duyệt khớp hash cho {rel}')
        path = root / rel
        if not path.is_file():
            raise ValueError(f'Thiếu tệp trình bày {rel}')
        after_data = read_yaml(path)
        if not isinstance(after_data, Mapping):
            raise TypeError(f'Tệp trình bày {rel} không hợp lệ')
        validate_agent_text(after_data, rel)

    if 'storyboard/storyboard.yaml' in mismatched:
        before_sb = baselines['storyboard/storyboard.yaml']
        after_sb = read_yaml(root / 'storyboard/storyboard.yaml')
        for key in (before_sb.keys() | after_sb.keys()) - {'scenes'}:
            if before_sb.get(key) != after_sb.get(key):
                raise ValueError(f'Trường metadata {key} của storyboard/storyboard.yaml bị khóa đã thay đổi')
        checked_fields.append('storyboard.metadata')

        before_scenes = before_sb.get('scenes', [])
        after_scenes = after_sb.get('scenes', [])
        if [s.get('id') for s in before_scenes] != [s.get('id') for s in after_scenes]:
            raise ValueError('Danh sách hoặc thứ tự cảnh của storyboard/storyboard.yaml đã thay đổi')
        checked_fields.append('storyboard.scene_order')

        for bs, as_ in zip(before_scenes, after_scenes, strict=True):
            sid = bs.get('id')
            for field in _LOCKED_SCENE_FIELDS:
                if bs.get(field) != as_.get(field):
                    raise ValueError(f'Trường y khoa bị khóa {field} ở cảnh {sid} đã thay đổi')
        checked_fields.extend(f'storyboard.scenes[].{f}' for f in _LOCKED_SCENE_FIELDS)

        storyboard = _validate_storyboard_domain_and_refs(root, before_sb, after_sb)
        checked_fields.extend(['storyboard.schema_and_subjects', 'storyboard.citations_and_assets'])
        clip_path = root / 'script/clip-plan.yaml'
        from healthvideo.workflows.create_project_v2 import revision_distribution

        if (
            clip_path.is_file()
            and storyboard.format_profile == 'youtube_long'
            and revision_distribution(root) != TIKTOK_FULL_DISTRIBUTION
        ):
            clip_plan = ClipPlan.model_validate(read_yaml(clip_path))
            sb_before_model = Storyboard.model_validate(before_sb)
            for clip in clip_plan.clips:
                before_ids = [s.id for s in resolve_clip_scenes(clip, sb_before_model)]
                after_ids = [s.id for s in resolve_clip_scenes(clip, storyboard)]
                if before_ids != after_ids:
                    raise ValueError(f'Danh sách cảnh thuộc clip {clip.id} đã thay đổi')
            checked_fields.append('storyboard.clip_scenes')

    if 'assets/asset-manifest.yaml' in mismatched:
        before_manifest = AssetManifest.model_validate(baselines['assets/asset-manifest.yaml'])
        after_manifest = AssetManifest.model_validate(read_yaml(root / 'assets/asset-manifest.yaml'))
        validate_asset_manifest(root, after_manifest)
        before_by_path = {asset.path: asset for asset in before_manifest.assets}
        after_by_path = {asset.path: asset for asset in after_manifest.assets}
        for path, asset in before_by_path.items():
            if asset.semantic or asset.storyboard_role == 'brand':
                updated = after_by_path.get(path)
                if (updated is None
                        or updated.sha256 != asset.sha256
                        or updated.semantic != asset.semantic
                        or updated.storyboard_role != asset.storyboard_role):
                    raise ValueError(f'Tài sản khóa {path} trong assets/asset-manifest.yaml đã thay đổi')
        for path, asset in after_by_path.items():
            if before_by_path.get(path) != asset and (asset.semantic or asset.storyboard_role == 'brand'):
                raise ValueError(f'Không được thay đổi tài sản semantic/brand {path}')
        checked_fields.append('asset_manifest.semantic_and_brand_locks')

    if 'script/clip-plan.yaml' in mismatched:
        before_cp = ClipPlan.model_validate(baselines['script/clip-plan.yaml'])
        after_cp = ClipPlan.model_validate(read_yaml(root / 'script/clip-plan.yaml'))
        fields = {'first_scene_id', 'last_scene_id', 'hook_scene_id', 'outro_scene_id'}
        if [c.id for c in before_cp.clips] != [c.id for c in after_cp.clips]:
            raise ValueError('Danh sách clip trong script/clip-plan.yaml đã thay đổi')
        for bc, ac in zip(before_cp.clips, after_cp.clips, strict=True):
            if bc.model_dump(include=fields) != ac.model_dump(include=fields):
                raise ValueError(f'Phạm vi cảnh khóa của clip {bc.id} đã thay đổi')
        sb_path = root / 'storyboard/storyboard.yaml'
        if sb_path.is_file():
            sb_model = Storyboard.model_validate(read_yaml(sb_path))
            if sb_model.format_profile == 'youtube_long' and (root / 'evidence/ledger.yaml').is_file():
                ledger = read_yaml(root / 'evidence/ledger.yaml')
                claims = {
                    c.id: c
                    for c in (EvidenceClaim.model_validate(item) for item in ledger.get('claims', []))
                }
                validate_clip_plan(after_cp, sb_model, claims)
        checked_fields.append('clip_plan.locked_ranges')

    return checked_fields


_NO_BASELINE = object()


def validate_revise_product_storyboard(project: Path) -> str | None | object:
    """Validate storyboard during a post-gate ``revise_product`` turn against its pre-turn baseline.

    Mirrors ``_check_storyboard_repair`` (domain/ref/manifest checks + ``_check_no_new_layout_errors``)
    so pre-existing baseline R5 issues on already-medically-approved revisions do not block scoped
    presentation repairs, while any schema/ref/orphan or newly introduced layout/R5 error still fails.
    Returns ``_NO_BASELINE`` when no post-gate baseline exists (caller should fall back to full validation).
    """
    from healthvideo.domain.outline import Outline, validate_outline
    from healthvideo.workflows.gate_review import (
        MEDICAL_APPROVAL_ARTIFACT,
        verify_approval_hashes,
    )

    root = _root(project)
    sb_path = root / 'storyboard/storyboard.yaml'
    if not sb_path.is_file():
        return _NO_BASELINE

    before_data: Mapping[str, Any] | None = None
    before_manifest_data: Mapping[str, Any] | None = None
    cp_path = root / REPAIR_CHECKPOINT
    if cp_path.is_file():
        try:
            cp_raw = read_yaml(cp_path)
            cp_files = cp_raw.get('files') if isinstance(cp_raw, Mapping) else None
            if isinstance(cp_files, Mapping):
                if isinstance(cp_files.get('storyboard/storyboard.yaml'), str):
                    parsed_cp = yaml.safe_load(cp_files['storyboard/storyboard.yaml'])
                    if isinstance(parsed_cp, Mapping):
                        before_data = parsed_cp
                if isinstance(cp_files.get('assets/asset-manifest.yaml'), str):
                    parsed_am = yaml.safe_load(cp_files['assets/asset-manifest.yaml'])
                    if isinstance(parsed_am, Mapping):
                        before_manifest_data = parsed_am
        except (OSError, TypeError, ValueError, yaml.YAMLError):
            before_data = None
            before_manifest_data = None

    try:
        after_data = read_yaml(sb_path)
        if not isinstance(after_data, Mapping):
            return 'storyboard/storyboard.yaml phải là mapping YAML'
    except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
        return f'storyboard/storyboard.yaml lỗi: {exc}'

    if before_data is None:
        approval_path = root / MEDICAL_APPROVAL_ARTIFACT
        if approval_path.is_file():
            try:
                approval = GateApprovalRecord.model_validate(read_yaml(approval_path))
                if approval.kind is GateKind.MEDICAL:
                    baselines = _load_approved_presentation_baselines(
                        root, approval, {'storyboard/storyboard.yaml', 'assets/asset-manifest.yaml'},
                    )
                    if isinstance(baselines.get('storyboard/storyboard.yaml'), Mapping):
                        before_data = baselines['storyboard/storyboard.yaml']
                    elif 'storyboard/storyboard.yaml' not in verify_approval_hashes(root, approval)['mismatched_files']:
                        before_data = after_data
                    if before_manifest_data is None and isinstance(baselines.get('assets/asset-manifest.yaml'), Mapping):
                        before_manifest_data = baselines['assets/asset-manifest.yaml']
            except (OSError, TypeError, ValueError, yaml.YAMLError):
                before_data = None

    if before_data is None:
        return _NO_BASELINE

    try:
        storyboard = _validate_storyboard_domain_and_refs(root, before_data, after_data)
        script_path = root / 'script/script.yaml'
        script = Script.model_validate(read_yaml(script_path)) if script_path.is_file() else None
        assets_path = root / 'assets/asset-manifest.yaml'
        manifest = load_asset_manifest(assets_path) if assets_path.is_file() else None
        before_manifest = manifest
        if before_manifest_data is not None:
            try:
                before_manifest = AssetManifest.model_validate(before_manifest_data)
            except (TypeError, ValueError):
                before_manifest = manifest
        after_manifest_data = read_yaml(assets_path) if assets_path.is_file() else None
        _check_presentation_contract(
            root, before_data, after_data, before_manifest_data, after_manifest_data, set(),
            require_improvement=False,
        )
        if script is not None:
            _check_no_new_layout_errors(
                project, script, before_data, storyboard, manifest, before_manifest=before_manifest,
            )
        clip_path = root / 'script/clip-plan.yaml'
        from healthvideo.workflows.create_project_v2 import revision_distribution

        if (
            storyboard.format_profile == 'youtube_long'
            and clip_path.is_file()
            and revision_distribution(root) != TIKTOK_FULL_DISTRIBUTION
        ):
            ClipPlan.model_validate(read_yaml(clip_path))
        outline_path = root / 'script/outline.yaml'
        if outline_path.is_file():
            ledger = read_yaml(root / 'evidence/ledger.yaml')
            claim_ids = [
                str(item.get('id'))
                for item in ledger.get('claims', [])
                if isinstance(item, dict) and item.get('id')
            ]
            validate_outline(Outline.model_validate(read_yaml(outline_path)), storyboard, claim_ids)
    except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
        return str(exc)
    return None


def verify_presentation_approval_drift(
    root: Path,
    approval: GateApprovalRecord,
    *,
    allowed_scenes: set[str] | None = None,
) -> dict[str, Any]:
    """Verify medical-approval hash drift using the shared 3D.28 presentation invariants."""
    from healthvideo.workflows.gate_review import verify_approval_hashes

    check = verify_approval_hashes(root, approval)
    if check['valid']:
        return {'status': 'valid', 'mismatched_files': [], 'checked_fields': []}
    mismatched = set(check['mismatched_files'])
    if not mismatched or not mismatched.issubset(_PRESENTATION_APPROVAL_KEYS):
        return {'status': 'core_mismatch', 'mismatched_files': sorted(mismatched), 'checked_fields': []}

    baselines = _load_approved_presentation_baselines(root, approval, mismatched)
    try:
        checked_fields = _verify_presentation_recovery_invariants(root, mismatched, baselines)
        if allowed_scenes is not None:
            if 'storyboard/storyboard.yaml' in mismatched:
                before_sb = baselines['storyboard/storyboard.yaml']
                after_sb = read_yaml(root / 'storyboard/storyboard.yaml')
                for bs, as_ in zip(
                    before_sb.get('scenes', []),
                    after_sb.get('scenes', []),
                    strict=True,
                ):
                    sid = bs.get('id')
                    if sid not in allowed_scenes and bs != as_:
                        raise ValueError(
                            f'Cảnh ngoài phạm vi được giao {sid} trong storyboard/storyboard.yaml đã thay đổi'
                        )
            if 'assets/asset-manifest.yaml' in mismatched:
                before_manifest = AssetManifest.model_validate(baselines['assets/asset-manifest.yaml'])
                after_manifest = AssetManifest.model_validate(read_yaml(root / 'assets/asset-manifest.yaml'))
                before_sb = (
                    baselines.get('storyboard/storyboard.yaml')
                    or (read_yaml(root / 'storyboard/storyboard.yaml')
                        if (root / 'storyboard/storyboard.yaml').is_file() else {})
                )
                after_sb = (
                    read_yaml(root / 'storyboard/storyboard.yaml')
                    if (root / 'storyboard/storyboard.yaml').is_file() else {}
                )
                _verify_asset_manifest_scene_scope(
                    before_manifest, after_manifest, before_sb, after_sb, allowed_scenes,
                )
    except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
        return {
            'status': 'invariant_failed',
            'mismatched_files': sorted(mismatched),
            'reason': str(exc),
            'checked_fields': [],
        }
    return {
        'status': 'presentation_ok',
        'mismatched_files': sorted(mismatched),
        'checked_fields': checked_fields,
    }


def recover_presentation_approval_drift(project: Path) -> dict[str, Any]:
    """Recover from interrupted presentation repairs when all locked medical fields match approval."""
    from healthvideo.workflows.gate_review import (
        MEDICAL_APPROVAL_ARTIFACT,
        hash_reviewed_artifacts,
        medical_reviewed_paths,
    )

    try:
        layout = resolve_project_layout(project)
    except (OSError, TypeError, ValueError, yaml.YAMLError):
        return {'status': 'not_applicable'}
    root = layout.artifact_root
    approval_path = root / MEDICAL_APPROVAL_ARTIFACT
    if not approval_path.is_file():
        return {'status': 'not_applicable'}
    approval = GateApprovalRecord.model_validate(read_yaml(approval_path))
    if approval.kind is not GateKind.MEDICAL:
        return {'status': 'not_applicable'}
    verification = verify_presentation_approval_drift(root, approval)
    status = verification['status']
    if status == 'valid':
        return {'status': 'already_valid'}
    mismatched = set(verification['mismatched_files'])
    if status == 'core_mismatch':
        return {'status': 'core_mismatch', 'mismatched_files': sorted(mismatched)}
    if status == 'invariant_failed':
        reason = str(verification.get('reason') or '')
        cp_path = root / REPAIR_CHECKPOINT
        if cp_path.is_file():
            try:
                cp_raw = read_yaml(cp_path)
            except (OSError, TypeError, ValueError, yaml.YAMLError):
                cp_raw = None
            cp_files = cp_raw.get('files') if isinstance(cp_raw, Mapping) else None
            if isinstance(cp_files, Mapping) and all(
                isinstance(cp_files.get(rel), str) for rel in mismatched
            ):
                root_resolved = root.resolve()
                for rel in sorted(mismatched):
                    target = (root / rel).resolve()
                    if target.is_relative_to(root_resolved):
                        write_text_atomic(target, cp_files[rel])
                cp_path.unlink(missing_ok=True)
                return {
                    'status': 'restored',
                    'reason': reason,
                    'restored_artifacts': sorted(mismatched),
                }
        return {
            'status': 'needs_revise_product',
            'reason': reason,
            'mismatched_files': sorted(mismatched),
        }

    checked_fields = list(verification['checked_fields'])

    if 'storyboard/storyboard.yaml' in mismatched:
        shorts_path = root / 'posts/shorts-plan.yaml'
        if shorts_path.is_file():
            plan = ShortsPlan.model_validate(read_yaml(shorts_path))
            new_rev_hash = _shorts_revision_hash(root)
            if plan.revision_hash != new_rev_hash:
                write_yaml_atomic(
                    shorts_path,
                    plan.model_copy(update={'revision_hash': new_rev_hash}).model_dump(mode='json'),
                )

    reviewed_paths = medical_reviewed_paths(root)
    presentation_paths = {
        rel: reviewed_paths[rel]
        for rel in mismatched
        if rel in reviewed_paths
    }
    current_hashes = hash_reviewed_artifacts(
        presentation_paths, hash_scheme=approval.hash_scheme, revision_root=root,
    )
    old_hashes = dict(approval.artifact_hashes)
    new_hashes = dict(approval.artifact_hashes)
    for rel in sorted(mismatched):
        if rel in current_hashes:
            new_hashes[rel] = current_hashes[rel]
        elif not (root / rel).is_file():
            new_hashes.pop(rel, None)

    write_yaml_atomic(
        approval_path,
        approval.model_copy(update={'artifact_hashes': new_hashes}).model_dump(mode='json'),
    )
    sync_log_path = root / MEDICAL_HASH_SYNC_LOG
    existing = read_yaml(sync_log_path) if sync_log_path.is_file() else {}
    entries = list(existing.get('entries', []))
    rounds = _cycle(root)
    updated_hashes = {
        rel: {'before': old_hashes.get(rel), 'after': new_hashes.get(rel)}
        for rel in sorted(mismatched)
    }
    entries.append({
        'at': datetime.now(UTC).isoformat(),
        'round': rounds[-1]['round'] if rounds else None,
        'reason': 'interrupted_presentation_repair_recovery',
        'checked_fields': checked_fields,
        'changed_artifacts': sorted(mismatched),
        'updated_hashes': updated_hashes,
    })
    write_yaml_atomic(sync_log_path, {'version': 1, 'entries': entries})
    _record_presentation_baselines(root, mismatched, new_hashes)
    clear_repair_checkpoint(project)
    return {
        'status': 'synced',
        'changed_artifacts': sorted(mismatched),
        'checked_fields': checked_fields,
        'updated_hashes': updated_hashes,
    }


def _fix_attempt_count(round_: Mapping[str, Any]) -> int:
    return int(round_.get('fix_attempts', bool(round_.get('fix_attempted'))))


def mark_fix_attempted(project: Path) -> None:
    root = _root(project)
    log = _log(root)
    if not log['rounds']:
        return
    latest = log['rounds'][-1]
    latest['fix_attempts'] = _fix_attempt_count(latest) + 1
    latest['fix_attempted'] = True
    write_yaml_atomic(root / LOG, {'version': 1, **log})


def mark_submitted(artifact_root: Path) -> None:
    """A new submission starts a new review cycle; the latest score stays visible."""
    log = _log(artifact_root)
    if not review_budget.enabled(artifact_root):
        for old_round in log['rounds'][:-1]:
            old_round.pop('snapshot', None)
    log['submitted'] = len(log['rounds'])
    write_yaml_atomic(artifact_root / LOG, {'version': 1, **log})
    (artifact_root / PENDING).unlink(missing_ok=True)


def revision_notes(project: Path) -> str:
    """Render the fixable issues of the latest round as instructions for the fixer."""
    from healthvideo.workflows import storyboard_design

    root = _root(project)
    layout = resolve_project_layout(project)
    if failure := r5_guidance_incident(project, _revise_product_guidance(project, layout.manifest.active_revision)):
        return r5_scope_brief(failure)
    guidance_data = _revise_product_guidance(project, layout.manifest.active_revision, verify_input=False)
    explicit_scoped_guidance = _has_explicit_scoped_guidance(guidance_data)
    guidance_brief = _revise_product_guidance_brief(project, layout.manifest.active_revision)
    from healthvideo.workflows.gate_review import is_presentation_warning

    all_contract_findings = storyboard_design.presentation_contract_findings(root)
    r5_findings = (
        []
        if explicit_scoped_guidance
        else [row for row in all_contract_findings if not is_presentation_warning(row.get('rule'))]
    )
    r5_scenes = set(storyboard_design.r5_contract_scenes(r5_findings))
    rounds = _cycle(root)
    if not rounds and not guidance_brief and not r5_findings:
        return ''
    if not rounds:
        all_rounds = _log(root)['rounds']
        latest = all_rounds[-1] if all_rounds else {'round': 0, 'summary': '', 'issues': []}
        allowed_scenes = sorted(
            _allowed_scene_ids(latest.get('issues', []))
            | set(_SCENE_ID_RE.findall(guidance_brief))
            | r5_scenes
        )
        r5_summary = (
            storyboard_design.format_r5_contract_findings(
                r5_findings, revision_root=root, assigned_scenes=allowed_scenes,
            )
            if r5_findings else ''
        )
        rows = [f'- Yêu cầu điều phối từ Leader: {guidance_brief}'] if guidance_brief else []
        if r5_summary:
            rows.append(
                'Tiêu chí trình bày R5 cần cải thiện cùng lượt:\n' + r5_summary
            )
        elif allowed_scenes:
            rows.append(storyboard_design.format_scene_measures(all_contract_findings, allowed_scenes[:16]))
        if allowed_scenes:
            rows.append(
                f"Cảnh được phép sửa trong storyboard/assets: {', '.join(allowed_scenes)}. "
                'Giữ nguyên tuyệt đối các trường y khoa và xuất xứ '
                '(id, script_line_id, narration, claim_id, chapter_id, source_marker, source_card, evidence_highlight), '
                'không sửa script.yaml, ledger.yaml, explainer.yaml hay outline.yaml.'
            )
        return '\n'.join(rows)
    latest = rounds[-1]
    style_required = style_a_active(root)
    active_issues = [
        item for item in latest['issues']
        if item.get('kind', 'defect') == 'defect' and item['fixable']
        and (style_required or item['criterion'] != STYLE_CRITERION)
    ]
    allowed_scenes = sorted(
        _allowed_scene_ids(active_issues)
        | (set(_SCENE_ID_RE.findall(guidance_brief)) if guidance_brief else set())
        | r5_scenes
    )
    r5_summary = (
        storyboard_design.format_r5_contract_findings(
            r5_findings, revision_root=root, assigned_scenes=allowed_scenes,
        )
        if r5_findings else ''
    )
    rows = [f"- {item['at']} ({CRITERIA[item['criterion']]}): {item['problem']} "
            f"Hướng sửa: {item['fix']}"
            for item in active_issues]
    if r5_summary:
        rows.append(
            'Tiêu chí trình bày R5 cần cải thiện cùng lượt:\n' + r5_summary
        )
    elif allowed_scenes:
        rows.append(storyboard_design.format_scene_measures(all_contract_findings, allowed_scenes[:16]))
    if (_fix_attempt_count(latest) and (root / RENDER_MANIFEST).is_file()
            and latest.get('render_sha256') == render_hash(project)):
        rows.insert(0, '- Lần sửa trước không làm đổi bản dựng. Xử lý các lỗi còn mở dưới đây.')
    if len(latest.get('decisions', [])) > MAX_DECISIONS:
        rows.append('Còn quá 5 điểm khó: tự xử lý các lỗi thuộc thẩm quyền; '
                    'không tự quyết điểm cần bác sĩ. Xếp điểm nặng nhất trước.')
    if allowed_scenes:
        rows.append(
            f"Cảnh được phép sửa trong storyboard/assets: {', '.join(allowed_scenes)}. "
            'Giữ nguyên tuyệt đối các trường y khoa và xuất xứ '
            '(id, script_line_id, narration, claim_id, chapter_id, source_marker, source_card, evidence_highlight), '
            'không sửa script.yaml, ledger.yaml, explainer.yaml hay outline.yaml.'
        )
    else:
        rows.append(
            'Không có cảnh storyboard nào được phép sửa. '
            'Giữ nguyên tuyệt đối các trường và tài liệu y khoa '
            '(script.yaml, ledger.yaml, explainer.yaml, outline.yaml, license-ledger.yaml).'
        )
    return '\n'.join([f"Người duyệt sản phẩm chấm lần {latest['round']}: {latest['summary']}", *rows])


def style_score(root: Path) -> dict | None:
    """Return the latest PYH style score from Station 12 if present."""
    rounds = _log(root)['rounds']
    if not rounds:
        return None
    latest = rounds[-1]
    scores = latest.get('scores') or {}
    if STYLE_CRITERION not in scores:
        return None
    value = int(scores[STYLE_CRITERION])
    return {
        'key': STYLE_CRITERION,
        'label': CRITERIA[STYLE_CRITERION],
        'score': value,
        'pass_score': PASS_SCORE,
        'passed': value >= PASS_SCORE,
        'round': latest.get('round'),
    }


def video_gate_checks(project: Path) -> list[dict]:
    """Return checks from the review of the cut currently at the video gate."""
    rounds = _log(_root(project))['rounds']
    checks = rounds[-1].get('unverified_checks', []) if rounds else []
    return checks if checks and rounds[-1].get('render_sha256') == render_hash(project) else []


def review_view(root: Path) -> dict | None:
    """Latest score in display form for the app and the video packet."""
    rounds = _log(root)['rounds']
    if not rounds:
        return None
    latest = rounds[-1]
    return {
        'title': 'Người duyệt sản phẩm',
        'round': latest['round'],
        'passed': latest['passed'],
        'summary': latest.get('overall') or latest['summary'],
        'scores': [
            {'key': key, 'label': label, 'score': latest['scores'][key]}
            for key, label in CRITERIA.items()
            if key in latest['scores']
        ],
        'style_score': style_score(root),
        'issues': [{**item, 'line': item['at'], 'criterion': CRITERIA[item['criterion']],
                    'fix': item['fix'] + ('' if item['fixable'] else ' (cần bác sĩ mở cổng y khoa)')}
                   for item in latest['issues']],
        'pass_score': PASS_SCORE,
    }
