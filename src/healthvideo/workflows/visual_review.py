"""Bounded visual selection on derived assets; never edit medically approved recipes."""

import json
import math
import os
import re
import shutil
import subprocess
import time
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from typing import Any

import yaml

from healthvideo.domain.asset_manifest import AssetKind, AssetManifest, AssetRecord
from healthvideo.domain.format_profile import FORMAT_SPECS
from healthvideo.domain.storyboard import SceneAnatomy, SceneBeat, Storyboard
from healthvideo.process import run_with_deadline, timeout_diagnostic
from healthvideo.render.input import with_shot_illustrations
from healthvideo.storage.files import (
    canonical_json_hash,
    read_agent_yaml,
    read_yaml,
    sha256_file,
    write_yaml_atomic,
)
from healthvideo.storage.project_layout import resolve_project_layout
from healthvideo.visuals import flux
from healthvideo.visuals.flux import (
    illustration_recipe_hash,
    validate_illustration_png,
)
from healthvideo.visuals.illustration import (
    CLI_SOURCES,
    ILLUSTRATION_INVALID_CODE,
    LEGACY_SOURCES,
    candidate_count_for,
    candidate_generation_stamp,
    illustration_provider_name,
    read_receipt,
    receipt_matches_provider,
    select_provider,
)
from healthvideo.workflows import incidents, review_budget

CANDIDATES = 'reviews/visual/candidates.yaml'
REPORT = 'reviews/visual-review.yaml'
RETIRED_NEEDS_ASSETS = 'reviews/visual/retired-needs-assets.yaml'
REJECTED_CANDIDATES = 'reviews/visual/rejected-candidates.yaml'
TICKET_REPLACEMENTS_DIR = 'reviews/visual/ticket-replacements'
MAX_REGENERATIONS = 2
# FX.28 (2026-12-17): PYH-006 rev 001 (146 ảnh / 68 asset) vượt ngưỡng 900 s của agy,
# còn lượt ≤ 30 ảnh hoàn tất < 600 s. Giới hạn 40 ảnh/lần gọi để chia lô tuần tự trong
# cùng một vòng chấm mà không tăng timeout hay đổi ngân sách review_budget.
VISUAL_REVIEW_MAX_IMAGES_PER_CALL = 40
EXHAUSTED_CODE = 'needs_asset.visual_exhausted'
EXHAUSTED_CODES = frozenset({EXHAUSTED_CODE, 'needs_new_visual.exhausted'})
CONTACT_SHEET_TIMEOUT = 15 * 60  # Decode the full video and sample every scene/beat.
_FFMPEG_SELECT_BATCH_SIZE = 50
_WINDOWS_RETRY_ERRORS = frozenset({5, 32})
_HEX_SHA256 = re.compile(r'[0-9a-f]{64}')
STYLE_ERROR_CODES: dict[str, str] = {
    'style_palette': 'Sai bảng màu PYH (off_white/navy/teal/yellow/night, >3 màu nổi hoặc đỏ báo động)',
    'style_typography': 'Sai font Be Vietnam Pro, cỡ chữ nhỏ dưới ngưỡng hoặc tương phản < 4.5:1',
    'style_mascot_pose': 'Tư thế mascot không khớp ý lời đọc hoặc sai bảng 9 tư thế mục 2',
    'style_stroke': 'Sai nét 2D phẳng matte (gradient, bóng đổ, grain, ảnh stock hoặc lệch nét navy)',
    'style_medical_art': 'Dùng ảnh sinh/tự vẽ thay hình y khoa chuẩn khoa học hoặc sai màu giải phẫu thực tế',
    'style_caption': 'Phụ đề đè hình/nhãn/mascot, vượt dòng/ký tự hoặc có tô sáng từng chữ',
    'style_zoom': 'Phóng to y khoa dùng cross-fade chồng mờ thay vì kính lúp hoặc lệch vùng nguồn',
    'style_hands': 'Bàn tay sai giải phẫu (sai số ngón, ngón cái lệch chỗ, ngón quá dài/dính/chồng, cổ tay đứt khúc)',
    'style_rights': 'Ảnh có logo, nhãn thương hiệu, chữ thương hiệu, khuôn mặt người thật dễ nhận ra hoặc nhân vật có bản quyền',
    'style_anatomy_defect': 'Lỗi tạo hình AI (mặt trống không mắt mũi miệng, tay cụt/lơ lửng, vật thể xuyên/dính phi lý như bút xuyên đồng hồ cát, cân không kim, thước đứt rời, sổ đặt đè đĩa)',
    'style_content_mismatch': 'Hình nghèo nàn (khối/bìa hồ sơ trống) hoặc lệch/trái ngược lời đọc (ví dụ sơ đồ mũi tên ngược câu phủ định như Cơ xương -> Máu -> Khối u khi lời nói không ngoạm cơ)',
}
MASCOT_POSES: frozenset[str] = frozenset({
    'welcome', 'explain', 'point_up', 'thinking', 'surprised',
    'caution', 'myth_bust', 'blank_board', 'thumbs_up',
})


def _extract_style_code(raw: str) -> str:
    return raw.split(':', 1)[0].strip()


def validate_style_issues(row: dict) -> list[str]:
    """Validate optional style_issues/mascot_pose fields and any style_* codes in layout_issues."""
    codes: list[str] = []
    pose = row.get('mascot_pose')
    if pose is not None and (not isinstance(pose, str) or pose not in MASCOT_POSES):
        raise ValueError(f'Unknown mascot_pose: {pose!r}')
    raw_style = row.get('style_issues')
    if raw_style is not None:
        if not isinstance(raw_style, list):
            raise TypeError('Visual review style_issues must be a list')
        for item in raw_style:
            if isinstance(item, str):
                code = _extract_style_code(item)
            elif isinstance(item, dict):
                code = item.get('code', '')
                if not isinstance(code, str):
                    raise TypeError('Visual review style_issues entry code must be a string')
                for note_key in ('detail', 'note'):
                    if note_key in item and item[note_key] is not None and not isinstance(item[note_key], str):
                        raise TypeError(f'Visual review style_issues {note_key} must be a string')
            else:
                raise TypeError('Visual review style_issues items must be strings or mappings')
            if code not in STYLE_ERROR_CODES:
                raise ValueError(f'Unknown style error code: {code!r}')
            if code not in codes:
                codes.append(code)
    for issue in row.get('layout_issues', []):
        if isinstance(issue, str) and issue.lstrip().startswith('style_'):
            code = _extract_style_code(issue.lstrip())
            if code not in STYLE_ERROR_CODES:
                raise ValueError(f'Unknown style error code: {code!r}')
            if code not in codes:
                codes.append(code)
    for blocking_code in ('style_hands', 'style_rights', 'style_anatomy_defect', 'style_content_mismatch'):
        if blocking_code in codes and row.get('decision') == 'select':
            raise ValueError(
                f'Visual review cannot select a candidate with {blocking_code}; reject and provide new_prompt'
            )
    return codes


def has_current_contact_sheet(root: Path, data: dict | None = None) -> bool:
    """Return True only when candidates.yaml lists existing contact sheet(s) matching sha256."""
    if data is None:
        index_path = root / CANDIDATES
        if not index_path.is_file():
            return False
        data = read_yaml(index_path)
    if not isinstance(data, dict):
        return False
    raw_sheets = data.get('contact_sheets')
    if isinstance(raw_sheets, list) and raw_sheets:
        sheets = raw_sheets
    elif isinstance(data.get('contact_sheet'), dict):
        sheets = [data['contact_sheet']]
    else:
        return False
    for sheet in sheets:
        if not isinstance(sheet, dict):
            return False
        rel = sheet.get('path')
        digest = sheet.get('sha256')
        if not isinstance(rel, str) or not rel.strip() or not isinstance(digest, str) or not digest.strip():
            return False
        try:
            path = _safe_path(root, rel)
        except ValueError:
            return False
        if not path.is_file() or sha256_file(path) != digest:
            return False
    return True


def has_exhausted_assets(root: Path, data: dict | None = None) -> bool:
    """Return True when candidates.yaml currently marks at least one asset needs_asset."""
    if data is None:
        index_path = root / CANDIDATES
        if not index_path.is_file():
            return False
        data = read_yaml(index_path)
    if not isinstance(data, dict):
        return False
    return any(isinstance(asset, dict) and asset.get('needs_asset') for asset in data.get('assets', ()))


def has_pending_replacements(root: Path, data: dict | None = None) -> bool:
    """Return True when ticket replacement images are queued and awaiting visual review."""
    if data is None:
        index_path = root / CANDIDATES
        if not index_path.is_file():
            return False
        data = read_yaml(index_path)
    if not isinstance(data, dict) or has_exhausted_assets(root, data):
        return False
    return any(
        isinstance(asset, dict)
        and 'ticket_replacement_sha256' in asset
        and not asset.get('selected')
        and not asset.get('fallback')
        for asset in data.get('assets', ())
    )


def review_pending(project: Path) -> bool:
    if not (project / 'project.yaml').is_file():
        return False
    root = resolve_project_layout(project).artifact_root
    if not (root / CANDIDATES).is_file():
        return False
    data = read_yaml(root / CANDIDATES)
    if not (data.get('assets') or []):
        return False
    if not has_current_contact_sheet(root, data):
        return False
    from healthvideo.workflows.product_review import (
        RENDER_MANIFEST,
        rebuild_requested,
        render_is_stale,
    )

    # A repair changed the board after this contact sheet was rendered: re-render first, or the
    # reviewer judges the old frames (PYH-001 S13 re-flagged from the 22:27 sheet, 2026-12-12;
    # S14/S15 reviewed on the 00:25 cut after a revise_production board edit, 2026-12-12).
    if rebuild_requested(root) or ((root / RENDER_MANIFEST).is_file() and render_is_stale(project)):
        return False
    if any(asset.get('needs_asset') for asset in data.get('assets', [])):
        return False
    if any(
        not asset.get('candidates') and not asset.get('fallback') and not asset.get('needs_asset')
        for asset in data.get('assets', [])
    ):
        return False
    if review_complete(root):
        return False
    report_path = unprocessed_report(root, data)
    if report_path is not None:
        try:
            report = read_agent_yaml(report_path)
            if report.get('candidate_index_sha256') == sha256_file(root / CANDIDATES):
                return False  # Produce validates the submitted decisions before using them.
        except (OSError, TypeError, ValueError, yaml.YAMLError):
            pass
    return not _needs_candidate_refresh(project, root, data)


def unprocessed_report(root: Path, data: dict) -> Path | None:
    report = root / REPORT
    if report.is_file() and data.get('review_sha256') != sha256_file(report):
        return report
    return None


def reopen_product_visuals(
    project: Path, product_round: dict, issues: list[dict], *, write: bool, targets: set[str] | None = None,
) -> None:
    """Reopen existing decorative recipes using the normal candidate regeneration state."""
    from healthvideo.domain.asset_manifest import load_asset_manifest
    from healthvideo.workflows.produce import _ensure_v2_medical_approval_current

    root = resolve_project_layout(project).artifact_root
    locations = ', '.join(item['at'] for item in issues)
    stop = f'needs_new_visual ({locations})'
    target = incidents.Target(file='storyboard/storyboard.yaml')
    details = {'locations': [issue['at'] for issue in issues]}

    try:
        _ensure_v2_medical_approval_current(root)
    except (OSError, ValueError) as exc:
        raise incidents.validation_error('visual_review', 'needs_new_visual.unavailable',
                                             target, f'{stop}: cần duyệt y khoa còn hiệu lực.',
                                             klass='content_quality', details=details) from exc
    index_path = root / CANDIDATES
    if not index_path.is_file():
        raise incidents.validation_error('visual_review', 'needs_new_visual.unavailable',
                                             target, f'{stop}: không có recipe ảnh đã duyệt cho cảnh cần hình mới.',
                                             klass='content_quality', details=details)
    data = read_yaml(index_path)
    request = canonical_json_hash([product_round['round'], product_round['render_sha256'], issues])
    if data.get('product_visual_request') == request:
        return
    if not review_complete(root):
        raise incidents.validation_error('visual_review', 'needs_new_visual.unavailable',
                                             target, f'{stop}: lượt duyệt hình hiện hành chưa hoàn tất.',
                                             klass='content_quality', details=details)
    manifest = load_asset_manifest(root / 'assets/asset-manifest.yaml')
    board = Storyboard.model_validate(read_yaml(root / 'storyboard/storyboard.yaml'),
                                     context={'allow_legacy_render_parity': True})
    board = with_shot_illustrations(board, manifest)
    spec = FORMAT_SPECS[board.format_profile]
    references = {ref.path for scene in board.scenes for ref in scene.visual_assets}
    illustrations = [a for a in manifest.assets if a.kind is AssetKind.ILLUSTRATION and a.path in references]
    if data.get('recipes_sha256') != _illustrated_recipes_hash(board, illustrations, spec.width, spec.height):
        raise incidents.validation_error('visual_review', 'needs_new_visual.unavailable',
                                             target, f'{stop}: chỉ mục hình lệch recipe đã duyệt.',
                                             klass='content_quality', details=details)
    unlocked = {a.path: a for a in illustrations if a.sha256 is None and a.storyboard_role != 'brand'}
    scene_ids = [scene.id for scene in board.scenes]
    requested: dict[str, list[str]] = {}
    for issue in issues:
        match = re.fullmatch(r'(S\d+|HOOK|OUTRO)(?:\s*[-–—]\s*(S\d+|HOOK|OUTRO))?(?:@\S+)?',
                             issue['at'].strip())
        if match is None or any(s not in scene_ids for s in match.groups() if s):
            raise incidents.validation_error('visual_review', 'needs_new_visual.unavailable',
                                             target, f'{stop}: cần ID cảnh cụ thể trong storyboard.',
                                             klass='content_quality', details=details)
        start, end = match.groups()
        scenes = scene_ids[scene_ids.index(start):scene_ids.index(end or start) + 1]
        if not scenes:
            raise incidents.validation_error('visual_review', 'needs_new_visual.unavailable',
                                             target, f'{stop}: dải cảnh bị đảo ngược.',
                                             klass='content_quality', details=details)
        for scene in scenes:
            choices = [a for a in data['assets'] if scene in a['scenes'] and a['path'] in unlocked]
            if len(choices) != 1:
                raise incidents.validation_error('visual_review', 'needs_new_visual.unavailable',
                                             target, f'{stop}: cảnh {scene} thiếu một recipe ảnh trang trí có thể mở lại.',
                                             klass='content_quality', details=details)
            directions = requested.setdefault(choices[0]['path'], [])
            if issue['fix'] not in directions:
                directions.append(issue['fix'])
    if targets is not None and requested.keys() != targets:
        raise incidents.validation_error(
            'visual_review', 'needs_new_visual.unavailable', target,
            f'{stop}: đích giao qua hội chẩn không khớp recipe của cảnh.', klass='content_quality', details=details,
        )
    for asset in data['assets']:
        if asset['path'] not in requested:
            continue
        if (asset.get('locked') or not asset.get('selected')
                or asset['round'] >= MAX_REGENERATIONS or len(asset['scenes']) != 1):
            raise incidents.validation_error('visual_review', 'needs_new_visual.unavailable',
                                             target, f"{stop}: asset {asset['path']} bị khóa, dùng chung giữa các cảnh hoặc hết lượt tạo.",
                                             klass='content_quality', details=details)
        prompt = (
            f"{unlocked[asset['path']].prompt}\n"
            'Replacement composition for the same decorative subject. No anatomy, labels, or new medical meaning.\n'
            + '\n'.join(requested[asset['path']])
        )
        asset.update(round=asset['round'] + 1, prompt=prompt, candidates=[], selected=None,
                     product_visual_request=request)
    if review_budget.enabled(root):
        review_budget.require_available(root, 'visual')
    if write:
        data.pop('contact_sheet', None)
        data.pop('contact_sheets', None)
        data['product_visual_request'] = request
        write_yaml_atomic(index_path, data)


def _scene_illustrations(data: dict) -> dict[str, set[str]]:
    paths: dict[str, set[str]] = {}
    for asset in data['assets']:
        for scene in asset['scenes']:
            paths.setdefault(scene, set()).add(asset['path'])
    return paths


def _decision_key(row: dict, paths: dict[str, set[str]]) -> tuple[str, str] | None:
    scene = row.get('scene')
    choices = paths.get(scene, set())
    path = row.get('asset_path')
    if path is None and len(choices) == 1:
        path = next(iter(choices))
    return (scene, path) if isinstance(path, str) and path in choices else None


def _report_selection_mismatches(data: dict, report: dict) -> list[str]:
    """Check real validation errors before classifying report/index drift as stale."""
    paths = _scene_illustrations(data)
    rows = {_decision_key(row, paths): row for row in report.get('scenes', [])}
    mismatches = []
    for asset in data.get('assets', []):
        selected = asset.get('selected')
        if selected and selected not in {c['path'] for c in asset['candidates']}:
            raise ValueError('Visual review selection is not a reviewed candidate')
        if asset.get('locked') and not selected:
            raise ValueError('Visual review selection is not a reviewed candidate')
        if asset.get('fallback') and asset['round'] != MAX_REGENERATIONS:
            raise ValueError('Visual fallback requires exhausted reviewed candidates')
        for scene in asset['scenes']:
            row = rows.get((scene, asset['path']), {})
            validate_style_issues(row)
            if row.get('blocking_safety'):
                raise ValueError(f'blocking_safety: {scene}; cần bác sĩ kiểm tra hình đã chọn')
            expected = 'select' if selected else 'reject'
            if (selected or asset.get('fallback')) and (
                row.get('decision') != expected or (selected and row.get('selected') != selected)
            ):
                mismatches.append(
                    f"{scene}: report {row.get('decision')!r} {row.get('selected')!r}; "
                    f"index {expected!r} {selected!r}"
                )
    return mismatches


def _archive_stale_selection(root: Path, data: dict, mismatches: list[str], *,
                             report: Path | None = None, preserve: bool = False) -> None:
    """Spend a retry only when retiring a report, never during read-only polling."""
    count = data.get('stale_review_count', 0)
    if count >= 2:
        raise ValueError('Visual review selection changed after 2 re-reviews: ' + '; '.join(mismatches))
    report = report if report is not None else root / REPORT
    archive = root / 'reviews/visual' / f'stale-visual-review-{count + 1}-{sha256_file(report)}.yaml'
    if preserve:
        _copy_file_atomic(report, archive)
    else:
        _replace_atomic_with_retry(report, archive)
        if report == root / REPORT:
            data.pop('review_sha256', None)
    data['stale_review_count'] = count + 1


def review_complete(root: Path) -> bool:
    if not (root / CANDIDATES).is_file():
        return True
    data = read_yaml(root / CANDIDATES)
    if has_exhausted_assets(root, data):
        return False
    _check_candidates(root, data)
    assets = data.get('assets') or []
    if not assets:
        return True
    all_locked = all(asset.get('locked') for asset in assets)
    if all_locked:
        for asset in assets:
            if not asset.get('selected') or asset['selected'] not in {
                c['path'] for c in asset.get('candidates', [])
            }:
                raise ValueError('Visual review selection is not a reviewed candidate')
    consumed = (root / REPORT).is_file() and data.get('review_sha256') == sha256_file(root / REPORT)
    complete = bool(assets) and all(
        asset.get('selected') or asset.get('fallback') for asset in assets
    ) and consumed
    if complete and _report_selection_mismatches(data, read_yaml(root / REPORT)):
        return False
    if data.get('stale_review_count'):
        return False
    return all_locked or complete


def prepare_stale_review(root: Path, *, asset_paths: Collection[str] | None = None) -> str:
    """Prepare the candidate review and retire any consumed stale report."""
    if not (root / CANDIDATES).is_file():
        return ''
    data = read_yaml(root / CANDIDATES)
    _check_candidates(root, data)
    multi_image_note = ''
    if any(len(paths) > 1 for paths in _scene_illustrations(data).values()):
        multi_image_note = (
            'Cảnh có nhiều ảnh cần một dòng cho mỗi cặp scene và asset_path còn chờ. '
            'Lấy asset_path từ assets[].path trong chỉ mục và đối chiếu ảnh với shot tương ứng.\n'
        )
    if (not data.get('stale_review_count') and (root / REPORT).is_file()
            and data.get('review_sha256') == sha256_file(root / REPORT)):
        mismatches = _report_selection_mismatches(data, read_yaml(root / REPORT))
        if mismatches:
            _archive_stale_selection(root, data, mismatches, preserve=True)
            write_yaml_atomic(root / CANDIDATES, data)
    if not data.get('stale_review_count'):
        return multi_image_note
    target_assets = (
        [asset for asset in data['assets'] if asset['path'] in asset_paths]
        if asset_paths is not None
        else data['assets']
    )
    selections = [
        {'scenes': asset['scenes'], 'decision': 'select' if asset.get('selected') else 'reject',
         'asset_path': asset['path'], 'selected': asset.get('selected'), 'locked': bool(asset.get('locked'))}
        for asset in target_assets
    ]
    scope_phrase = (
        'Phải mở lại mọi candidate của lô này và mọi contact sheet hiện tại; '
        'báo cáo đủ mọi cảnh của lô này, kể cả cảnh đã có selected/fallback. '
        if asset_paths is not None
        else 'Phải mở lại mọi candidate và contact sheet hiện tại; báo cáo đủ mọi cảnh, '
        'kể cả cảnh đã có selected/fallback. '
    )
    return (
        multi_image_note
        + 'Báo cáo cũ lệch chỉ mục: đây là ngoại lệ cho quy tắc bỏ qua cảnh đã chọn. '
        + scope_phrase
        + 'Đối chiếu đường dẫn trong chỉ mục hiện tại, '
        'không sao chép báo cáo cũ. Giữ nguyên ảnh đã chọn, đặc biệt ảnh locked; '
        'nếu phát hiện lỗi an toàn, ghi blocking_safety và dừng, không chọn cho xong. '
        'Ghi reason, layout_issues và inspected_images trung thực. Quyết định cần đối chiếu:\n'
        + json.dumps(selections, ensure_ascii=False)
    )


@dataclass(frozen=True)
class InspectionBatch:
    """One sequential agent call inside a single visual_review round."""

    index: int
    total: int
    assets: tuple[Mapping[str, Any], ...]
    candidate_paths: tuple[str, ...]
    contact_sheet_paths: tuple[str, ...]

    @property
    def image_paths(self) -> tuple[str, ...]:
        seen: set[str] = set()
        ordered: list[str] = []
        for rel in (*self.candidate_paths, *self.contact_sheet_paths):
            if rel not in seen:
                seen.add(rel)
                ordered.append(rel)
        return tuple(ordered)

    @property
    def image_count(self) -> int:
        return len(self.image_paths)

    @property
    def asset_paths(self) -> frozenset[str]:
        return frozenset(
            asset['path']
            for asset in self.assets
            if isinstance(asset.get('path'), str)
        )


def _contact_sheet_paths(data: Mapping[str, Any]) -> list[str]:
    raw_sheets = data.get('contact_sheets')
    if isinstance(raw_sheets, list) and raw_sheets:
        sheets = raw_sheets
    elif isinstance(data.get('contact_sheet'), Mapping):
        sheets = [data['contact_sheet']]
    else:
        return []
    seen: set[str] = set()
    paths: list[str] = []
    for sheet in sheets:
        if not isinstance(sheet, Mapping):
            continue
        rel = sheet.get('path')
        if isinstance(rel, str) and rel.strip() and rel not in seen:
            seen.add(rel)
            paths.append(rel)
    return paths


def _pending_inspection_assets(data: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    include_all = bool(data.get('stale_review_count'))
    return [
        asset
        for asset in (data.get('assets') or ())
        if isinstance(asset, Mapping)
        and (include_all or (not asset.get('selected') and not asset.get('fallback')))
    ]


def _asset_candidate_paths(asset: Mapping[str, Any]) -> list[str]:
    seen: set[str] = set()
    paths: list[str] = []
    for candidate in asset.get('candidates') or ():
        if not isinstance(candidate, Mapping):
            continue
        rel = candidate.get('path')
        if isinstance(rel, str) and rel.strip() and rel not in seen:
            seen.add(rel)
            paths.append(rel)
    return paths


def required_inspection_paths(root: Path, data: Mapping[str, Any] | None = None) -> set[str]:
    """Return the exact relative image paths required in inspected_images for this round."""
    if data is None:
        index_path = root / CANDIDATES
        if not index_path.is_file():
            return set()
        data = read_yaml(index_path)
    if not isinstance(data, Mapping):
        return set()
    pending = _pending_inspection_assets(data)
    candidate_paths = {rel for asset in pending for rel in _asset_candidate_paths(asset)}
    return candidate_paths | set(_contact_sheet_paths(data))


def plan_inspection_batches(
    root: Path,
    data: Mapping[str, Any] | None = None,
    *,
    max_images: int = VISUAL_REVIEW_MAX_IMAGES_PER_CALL,
) -> list[InspectionBatch]:
    """Split pending visual_review assets into sequential batches capped at max_images per call."""
    if max_images < 1:
        raise ValueError('VISUAL_REVIEW_MAX_IMAGES_PER_CALL must be >= 1')
    if data is None:
        index_path = root / CANDIDATES
        if not index_path.is_file():
            return []
        data = read_yaml(index_path)
    if not isinstance(data, Mapping):
        return []
    pending = _pending_inspection_assets(data)
    sheet_paths = tuple(_contact_sheet_paths(data))
    if not pending:
        if not sheet_paths:
            return []
        return [
            InspectionBatch(
                index=1,
                total=1,
                assets=(),
                candidate_paths=(),
                contact_sheet_paths=sheet_paths,
            )
        ]
    all_required = required_inspection_paths(root, data)
    if len(all_required) <= max_images:
        ordered_cands: list[str] = []
        seen_cands: set[str] = set()
        for asset in pending:
            for rel in _asset_candidate_paths(asset):
                if rel not in seen_cands:
                    seen_cands.add(rel)
                    ordered_cands.append(rel)
        return [
            InspectionBatch(
                index=1,
                total=1,
                assets=tuple(pending),
                candidate_paths=tuple(ordered_cands),
                contact_sheet_paths=sheet_paths,
            )
        ]
    sheet_set = set(sheet_paths)
    chunks: list[tuple[list[Mapping[str, Any]], list[str]]] = []
    cur_assets: list[Mapping[str, Any]] = []
    cur_cands: list[str] = []
    cur_cand_set: set[str] = set()
    for asset in pending:
        asset_cands = _asset_candidate_paths(asset)
        proposed_total = len((cur_cand_set | set(asset_cands)) | sheet_set)
        if cur_assets and proposed_total > max_images:
            chunks.append((cur_assets, cur_cands))
            cur_assets = []
            cur_cands = []
            cur_cand_set = set()
        cur_assets.append(asset)
        for rel in asset_cands:
            if rel not in cur_cand_set:
                cur_cand_set.add(rel)
                cur_cands.append(rel)
    if cur_assets:
        chunks.append((cur_assets, cur_cands))
    total = len(chunks)
    return [
        InspectionBatch(
            index=idx + 1,
            total=total,
            assets=tuple(assets_chunk),
            candidate_paths=tuple(cands_chunk),
            contact_sheet_paths=sheet_paths,
        )
        for idx, (assets_chunk, cands_chunk) in enumerate(chunks)
    ]


def inspection_prompt_parts(
    root: Path,
    data: Mapping[str, Any] | None = None,
    *,
    batch: InspectionBatch | None = None,
    max_images: int = VISUAL_REVIEW_MAX_IMAGES_PER_CALL,
) -> tuple[str, str]:
    """Return (top_header, scope_section) listing the exact images to open in this call."""
    if data is None:
        index_path = root / CANDIDATES
        if not index_path.is_file():
            return '', ''
        data = read_yaml(index_path)
    if not isinstance(data, Mapping):
        return '', ''
    all_assets = [a for a in (data.get('assets') or ()) if isinstance(a, Mapping)]
    pending_all = _pending_inspection_assets(data)
    all_required = required_inspection_paths(root, data)
    if batch is None:
        batches = plan_inspection_batches(root, data, max_images=max_images)
        active = (
            batches[0]
            if batches
            else InspectionBatch(index=1, total=1, assets=(), candidate_paths=(), contact_sheet_paths=())
        )
    else:
        active = batch

    header_lines = [f'Ảnh cần mở: {active.image_count}']
    if active.total > 1:
        header_lines.append(
            f'Số lô: {active.index}/{active.total} (tổng vòng: {len(all_required)} ảnh)'
        )
    else:
        header_lines.append(f'Số lô: {active.index}/{active.total}')
    header = '\n'.join(header_lines)

    heading = (
        f'## Danh sách ảnh cần mở ở lượt này (Lô {active.index}/{active.total})'
        if active.total > 1
        else '## Danh sách ảnh cần mở ở lượt này'
    )
    lines = [
        heading,
        (
            f'- Tổng số ảnh cần mở ở lượt này: {active.image_count} ảnh '
            f'({len(active.candidate_paths)} ảnh ứng viên của {len(active.assets)} asset '
            f'+ {len(active.contact_sheet_paths)} contact sheet).'
        ),
    ]
    stale_mode = bool(data.get('stale_review_count'))
    skipped_assets = max(0, len(all_assets) - len(pending_all))
    if active.total > 1:
        lines.append(
            f'- Lô {active.index}/{active.total} trong cùng một vòng chấm '
            f'(tổng vòng: {len(pending_all)} asset cần chấm, {len(all_required)} ảnh). '
            f'Chỉ mở đúng {active.image_count} ảnh bên dưới; không mở ảnh của các lô khác'
            + (f' hay {skipped_assets} asset đã chọn/fallback.' if skipped_assets and not stale_mode else '.')
        )
        lines.append(
            f'- Chỉ ghi quyết định trong `scenes` cho đúng {len(active.assets)} asset thuộc lô này '
            f'vào `reviews/visual-review.yaml` và liệt kê đủ {active.image_count} đường dẫn đã mở '
            f'vào `inspected_images`. Python sẽ tự gộp báo cáo của cả {active.total} lô thành một báo cáo vòng.'
        )
    elif stale_mode:
        lines.append(
            '- Chế độ đối chiếu báo cáo cũ (stale_review_count): mở toàn bộ ảnh ứng viên và contact sheet bên dưới.'
        )
    else:
        skip_note = (
            f' Không mở ảnh ứng viên của {skipped_assets} asset đã chọn/fallback.'
            if skipped_assets
            else ''
        )
        lines.append(
            f'- Chỉ mở đúng các đường dẫn ứng viên và contact sheet liệt kê dưới đây.{skip_note}'
        )

    lines.append('')
    lines.append(
        f'### Ảnh ứng viên theo asset/cảnh ({len(active.assets)} asset, {len(active.candidate_paths)} ảnh)'
    )
    if active.assets:
        for asset in active.assets:
            scenes_label = ', '.join(str(s) for s in (asset.get('scenes') or ())) or '(không rõ cảnh)'
            asset_path = str(asset.get('path') or '')
            round_num = asset.get('round', 0)
            cands = _asset_candidate_paths(asset)
            lines.append(f'- Cảnh {scenes_label} | `{asset_path}` (vòng {round_num}, {len(cands)} ảnh):')
            for cand_rel in cands:
                lines.append(f'  - `{cand_rel}`')
    else:
        lines.append('- Không có ảnh ứng viên nào còn chờ chấm ở lượt này.')

    lines.append('')
    lines.append(f'### Contact sheet ({len(active.contact_sheet_paths)} ảnh)')
    if active.contact_sheet_paths:
        for sheet_rel in active.contact_sheet_paths:
            lines.append(f'- `{sheet_rel}`')
    else:
        lines.append('- Chưa có contact sheet trong chỉ mục.')

    return header, '\n'.join(lines)


def report_has_blocking_safety(report: Mapping[str, Any]) -> bool:
    """Return True if a visual review report raises a top-level or per-scene safety stop."""
    if report.get('blocking_safety'):
        return True
    rows = report.get('scenes')
    if not isinstance(rows, list):
        return False
    return any(isinstance(row, Mapping) and row.get('blocking_safety') for row in rows)


def _batch_decision_keys(batch: InspectionBatch) -> set[tuple[str, str]]:
    return {
        (str(scene), str(asset['path']))
        for asset in batch.assets
        if isinstance(asset.get('path'), str)
        for scene in (asset.get('scenes') or ())
    }


def validate_batch_report(
    root: Path,
    data: Mapping[str, Any],
    batch: InspectionBatch,
    report: Mapping[str, Any],
    *,
    expected_index_sha: str | None = None,
) -> dict[str, Any]:
    """Validate one batch report before accepting it for merging into the round report."""
    if not isinstance(report, Mapping):
        raise TypeError(f'Visual review batch {batch.index}/{batch.total} report must be a mapping')
    index_sha = expected_index_sha
    if index_sha is None and (root / CANDIDATES).is_file():
        index_sha = sha256_file(root / CANDIDATES)
    if index_sha is not None and report.get('candidate_index_sha256') != index_sha:
        raise ValueError('Visual review does not match current candidate index')
    if report_has_blocking_safety(report):
        return dict(report)
    raw_inspected = report.get('inspected_images')
    if not isinstance(raw_inspected, list):
        raise TypeError('Agent must inspect all candidates and the rendered contact sheet')
    inspected = {item for item in raw_inspected if isinstance(item, str)}
    if not set(batch.image_paths).issubset(inspected):
        raise ValueError('Agent must inspect all candidates and the rendered contact sheet')
    decisions = report.get('scenes')
    if not isinstance(decisions, list):
        raise TypeError('Visual review needs exactly one decision for each illustration in a scene')
    paths = _scene_illustrations(dict(data))
    keys = [_decision_key(dict(row), paths) if isinstance(row, Mapping) else None for row in decisions]
    if None in keys or len(keys) != len(set(keys)):
        raise ValueError(
            'Visual review has duplicate or nonexistent scene/asset; use asset_path for multi-image scenes'
        )
    expected_keys = _batch_decision_keys(batch)
    if not expected_keys.issubset(set(keys)):
        raise ValueError('Visual review needs exactly one decision for each illustration in a scene')
    return dict(report)


def merge_batch_reports(
    root: Path,
    data: Mapping[str, Any],
    batches: Sequence[InspectionBatch],
    batch_reports: Sequence[Mapping[str, Any]],
    *,
    expected_index_sha: str | None = None,
    allow_early_safety_stop: bool = False,
) -> dict[str, Any]:
    """Merge sequential batch reports from one visual_review round into one canonical report."""
    if not batches or not batch_reports:
        raise ValueError('Visual review batch merge requires at least one batch report')
    if len(batch_reports) > len(batches):
        raise ValueError('Visual review batch merge received more reports than planned batches')
    if len(batch_reports) < len(batches) and not allow_early_safety_stop:
        raise ValueError('Visual review batch merge is incomplete')
    index_sha = expected_index_sha
    if index_sha is None and (root / CANDIDATES).is_file():
        index_sha = sha256_file(root / CANDIDATES)
    paths = _scene_illustrations(dict(data))
    merged_inspected: list[str] = []
    seen_inspected: set[str] = set()
    merged_scenes: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str]] = set()
    blocking_safety = False
    blocking_reasons: list[str] = []
    resolved_sha: str | None = index_sha

    for batch, raw_report in zip(batches, batch_reports, strict=False):
        validated = validate_batch_report(
            root, data, batch, raw_report, expected_index_sha=resolved_sha,
        )
        if resolved_sha is None and isinstance(validated.get('candidate_index_sha256'), str):
            resolved_sha = validated['candidate_index_sha256']
        for item in validated.get('inspected_images') or ():
            if isinstance(item, str) and item not in seen_inspected:
                seen_inspected.add(item)
                merged_inspected.append(item)
        if validated.get('blocking_safety'):
            blocking_safety = True
            reason_text = str(validated.get('blocking_reason') or '').strip()
            if reason_text and reason_text not in blocking_reasons:
                blocking_reasons.append(reason_text)
        expected_keys = _batch_decision_keys(batch)
        is_safety_batch = report_has_blocking_safety(validated)
        for row in validated.get('scenes') or ():
            if not isinstance(row, Mapping):
                continue
            key = _decision_key(dict(row), paths)
            if key is None:
                if is_safety_batch and row.get('blocking_safety'):
                    merged_scenes.append(dict(row))
                    continue
                raise ValueError(
                    'Visual review has duplicate or nonexistent scene/asset; use asset_path for multi-image scenes'
                )
            keep = (key in expected_keys) or bool(row.get('blocking_safety'))
            if not keep:
                continue
            if key in seen_keys:
                if row.get('blocking_safety'):
                    merged_scenes = [
                        dict(row) if _decision_key(existing, paths) == key else existing
                        for existing in merged_scenes
                    ]
                continue
            seen_keys.add(key)
            merged_scenes.append(dict(row))

    if len(batch_reports) < len(batches) and not (
        blocking_safety or any(row.get('blocking_safety') for row in merged_scenes)
    ):
        raise ValueError('Visual review batch merge stopped early without blocking_safety')

    merged: dict[str, Any] = {
        'candidate_index_sha256': resolved_sha or '',
        'inspected_images': merged_inspected,
        'scenes': merged_scenes,
    }
    if blocking_safety:
        merged['blocking_safety'] = True
        if blocking_reasons:
            merged['blocking_reason'] = '; '.join(blocking_reasons)
    return merged


def _safe_path(root: Path, relative: str) -> Path:
    if not isinstance(relative, str) or not relative.strip():
        raise ValueError('Visual review path must remain within the active revision')
    rel = PurePosixPath(relative)
    if (
        rel.is_absolute()
        or '\\' in relative
        or '..' in rel.parts
        or (rel.parts and ':' in rel.parts[0])
    ):
        raise ValueError('Visual review path must remain within the active revision')
    path = root.joinpath(*rel.parts)
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError('Visual review path must remain within the active revision')
    return path


def _check_candidates(root: Path, data: dict) -> None:
    for asset in data['assets']:
        for candidate in asset['candidates']:
            path = _safe_path(root, candidate['path'])
            if not path.is_file() or sha256_file(path) != candidate['sha256']:
                raise ValueError(f"Visual review candidate changed: {candidate['path']}")


def _fallback_subject(board: Storyboard, scenes: list[str]) -> str | None:
    narrated = ' '.join(scene.narration for scene in board.scenes if scene.id in scenes).casefold()
    if not any(term in (board.title + ' ' + narrated).casefold() for term in ('gout', 'gút', 'urat')):
        return None
    return ('gout_foot_overview' if any(term in narrated for term in
                                     ('bàn chân', 'ngón chân', 'toe', 'foot'))
            else 'joint_fluid_urate_to_inflammation')


def _raise_safety_stop(root: Path, report_path: Path, report: Mapping[str, Any]) -> None:
    rows = [row for row in report.get('scenes') or () if isinstance(row, Mapping) and row.get('blocking_safety')]
    if not report.get('blocking_safety') and not rows:
        return
    scenes = sorted({str(row['scene']) for row in rows if row.get('scene')})
    reason = str(report.get('blocking_reason') or '; '.join(str(row.get('reason') or '') for row in rows)).strip()
    try:
        file = report_path.relative_to(root).as_posix()
    except ValueError:
        file = REPORT
    # The stop consumes the report: after the repair the rebuild must get a fresh review,
    # not re-read this one (PYH-001 S13 was re-blocked by the same report at 23:40).
    archive = root / 'reviews/visual' / f'safety-stop-{sha256_file(report_path)[:16]}.yaml'
    archive.parent.mkdir(parents=True, exist_ok=True)
    _replace_atomic_with_retry(report_path, archive)
    raise incidents.validation_error(
        'visual_review', 'visual_review.editorial_stop',
        incidents.Target(file=file, scene=scenes[0] if len(scenes) == 1 else None),
        f"blocking_safety: {', '.join(scenes) or 'toàn bộ'}; cần bác sĩ kiểm tra hình. {reason}".strip(),
        klass='content_quality', details={'blocking_safety': True, 'scenes': scenes},
    )


@review_budget.serialized_record
def _consume_report(
    root: Path,
    data: dict,
    board: Storyboard,
    *,
    rejection_history: '_RejectionHistory | None' = None,
) -> bool:
    report_path = unprocessed_report(root, data)
    if report_path is None:
        return False
    budget_event = None
    if review_budget.enabled(root):
        try:
            budget_event = review_budget.report_event(
                root, 'visual', report_path, allow_recorded=True)
        except ValueError:
            # No reservation binds this report (its job was cancelled, PYH-001 2026-12-12): keep it
            # for audit and review again under a reservation instead of failing produce forever.
            archive = root / 'reviews/visual' / f'unreserved-{sha256_file(report_path)[:16]}.yaml'
            archive.parent.mkdir(parents=True, exist_ok=True)
            _replace_atomic_with_retry(report_path, archive)
            return False
    report = read_agent_yaml(report_path)
    if report.get('candidate_index_sha256') != sha256_file(root / CANDIDATES):
        raise ValueError('Visual review does not match current candidate index')
    sheets = data.get('contact_sheets') or [data.get('contact_sheet')]
    for sheet in sheets:
        if not sheet or not _safe_path(root, sheet['path']).is_file() or (
            sha256_file(root / sheet['path']) != sheet['sha256']
        ):
            raise ValueError('Visual review requires current rendered contact sheet')
    # A safety stop may end the review early (prompt: "ghi blocking_safety và dừng"),
    # so route it as a content stop before the completeness checks.
    _raise_safety_stop(root, report_path, report)
    required = required_inspection_paths(root, data)
    if not required.issubset(set(report.get('inspected_images', []))):
        raise ValueError('Agent must inspect all candidates and the rendered contact sheet')
    decisions = list(report.get('scenes', []))
    paths = _scene_illustrations(data)
    keys = [_decision_key(row, paths) for row in decisions]
    if None in keys or len(keys) != len(set(keys)):
        raise ValueError('Visual review has duplicate or nonexistent scene/asset; use asset_path for multi-image scenes')
    if data.get('stale_review_count'):
        mismatches = _report_selection_mismatches(data, report)
        if mismatches:
            _archive_stale_selection(root, data, mismatches, report=report_path)
            return False
        for row in decisions:
            if not str(row.get('reason', '')).strip() or not isinstance(row.get('layout_issues'), list):
                raise ValueError('Visual review requires a reason and layout_issues list')
    by_key = dict(zip(keys, decisions, strict=True))
    previous_path = root / 'reviews/visual' / f"review-{data.get('review_count', 0) - 1:02d}.yaml"
    previous_rows = ({_decision_key(row, paths): row for row in read_yaml(previous_path).get('scenes', [])}
                     if previous_path.is_file() else {})
    for asset in data['assets']:
        if not asset.get('selected') and not asset.get('fallback'):
            continue
        for scene in asset['scenes']:
            key = scene, asset['path']
            row = by_key.get(key)
            if row and row.get('blocking_safety'):
                raise ValueError(f'blocking_safety: {scene}; cần bác sĩ kiểm tra hình đã chọn')
            expected = 'select' if asset.get('selected') else 'reject'
            prev_row = previous_rows.get(key)
            if prev_row is not None and (
                prev_row.get('decision') != expected
                or (asset.get('selected') and prev_row.get('selected') != asset.get('selected'))
            ):
                prev_row = None
            accepted = (row if data.get('stale_review_count') else prev_row) or {
                'scene': scene, 'decision': expected, 'selected': asset.get('selected'),
                'reason': 'Giữ nguyên quyết định đã duyệt.', 'layout_issues': []}
            if len(paths[scene]) > 1:
                accepted = {**accepted, 'asset_path': asset['path']}
            if row and row != accepted:
                report.setdefault('dropped_issues', []).append({
                    'issue': row, 'reason': 'Cannot reopen an accepted scene; kept previous selection'})
                decisions.remove(row)
                row = None
            if not row:
                decisions.append(accepted)
    by_key = {_decision_key(row, paths): row for row in decisions}
    if by_key.keys() != {(scene, path) for scene, assets in paths.items() for path in assets}:
        raise ValueError('Visual review needs exactly one decision for each illustration in a scene')
    prior_history = (
        rejection_history
        if rejection_history is not None
        else _load_rejection_history(
            root,
            known_indexes=_known_candidate_indexes(root, data),
            exclude_report=report_path,
        )
    )
    shot_paths = {path for scene in board.scenes for shot in scene.shots for path in shot.asset_paths}
    rejected_to_persist: list[tuple[str, list[dict[str, Any]]]] = []
    rejected_all_prior_flags: list[bool] = []
    pending_updates: list[tuple[dict[str, Any], str, Any]] = []
    for asset in data['assets']:
        if asset.get('selected') or asset.get('fallback'):
            continue
        rows = [by_key[scene, asset['path']] for scene in asset['scenes']]
        if any(not str(row.get('reason', '')).strip() or
               not isinstance(row.get('layout_issues'), list) for row in rows):
            raise ValueError('Visual review requires a reason and layout_issues list')
        for row in rows:
            if row.get('blocking_safety'):
                raise ValueError(f'blocking_safety: {row["scene"]}; cần bác sĩ kiểm tra hình')
            validate_style_issues(row)
        selections = {row.get('selected') for row in rows}
        kinds = {row.get('decision') for row in rows}
        if kinds == {'select'} and len(selections) == 1:
            selected = selections.pop()
            selected_row = next((c for c in asset['candidates'] if c['path'] == selected), None)
            if selected_row is None:
                raise ValueError('Visual review must select an existing candidate')
            is_active_ticket_replacement = (
                isinstance(asset.get('ticket_replacement_sha256'), str)
                and asset['ticket_replacement_sha256'] == selected_row.get('sha256')
            )
            if not is_active_ticket_replacement and prior_history.is_candidate_rejected(
                asset['path'],
                asset['scenes'],
                cand_path=selected_row.get('path'),
                cand_sha256=selected_row.get('sha256'),
            ):
                raise ValueError(f'Visual review cannot select a previously rejected candidate: {selected}')
            pending_updates.append((asset, 'select', selected))
        elif kinds == {'reject'}:
            prompts = {row.get('new_prompt') for row in rows}
            if len(prompts) != 1 or not str(next(iter(prompts)) or '').strip():
                raise ValueError('Rejected illustrations require one concrete new_prompt')
            old_candidates = [dict(c) for c in asset['candidates']]
            all_prior_rejected = bool(old_candidates) and all(
                prior_history.is_candidate_rejected(
                    asset['path'],
                    asset['scenes'],
                    cand_path=c.get('path'),
                    cand_sha256=c.get('sha256'),
                )
                for c in old_candidates
            )
            rejected_all_prior_flags.append(all_prior_rejected)
            rejected_to_persist.append((asset['path'], old_candidates))
            pending_updates.append((asset, 'reject', prompts.pop()))
        else:
            raise ValueError('Scenes sharing one asset must agree on select/reject and candidate')
    for asset, action, value in pending_updates:
        if action == 'select':
            asset['selected'] = value
            asset.pop('ticket_replacement_sha256', None)
        else:
            had_ticket_replacement = bool(asset.pop('ticket_replacement_sha256', None))
            if not had_ticket_replacement and asset['round'] < MAX_REGENERATIONS:
                asset.update(round=asset['round'] + 1, prompt=value, candidates=[], selected=None)
            else:
                subject = (None if asset.get('product_visual_request') or asset['path'] in shot_paths
                           else _fallback_subject(board, asset['scenes']))
                if subject is None:
                    asset['needs_asset'] = True
                else:
                    asset['fallback'] = subject
                    asset['fallback_reason'] = ('Normal qualitative overview only; no new disease state, '
                                                'labels or unsupported foot localization added.')
    if rejected_to_persist:
        _record_rejected_candidates(root, rejected_to_persist, history=prior_history)
    rechecked_rejected_only = (
        bool(rejected_all_prior_flags)
        and all(rejected_all_prior_flags)
        and not any(row.get('blocking_safety') for row in decisions)
    )
    issues: list[dict[str, Any]] = []
    if budget_event:
        issues = [{'issue_id': canonical_json_hash({
                       'scene': row['scene'], 'cause': cause,
                       **({'asset_path': row['asset_path']} if len(paths[row['scene']]) > 1 else {}),
                   }),
                   'scene': row['scene'], 'criterion': cause,
                   'blocking_safety': bool(row.get('blocking_safety'))}
                  for row in decisions if row.get('decision') == 'reject' or row.get('blocking_safety')
                  for cause in (row.get('layout_issues') or ['illustration_rejected'])]
        evidence: dict[str, Any] = {'issues': issues, 'scenes': decisions, 'passed': not issues}
        if rechecked_rejected_only:
            evidence['budget_exempt_reason'] = review_budget.VISUAL_REJECTED_RECHECK_EXEMPT
        review_budget.record_evidence(root, 'visual', budget_event, evidence, result=True)
    # Archive before rewriting report_path so an archive I/O error never breaks report_sha256 matching on retry.
    archive = root / 'reviews/visual' / f"review-{data.get('review_count', 0):02d}.yaml"
    archive.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(report_path, archive)
    if decisions != report.get('scenes', []) or report.get('dropped_issues'):
        expanded = {**report, 'scenes': decisions}
        write_yaml_atomic(report_path, expanded)
        write_yaml_atomic(archive, expanded)
    data.pop('stale_review_count', None)
    data['review_sha256'] = sha256_file(report_path)
    data['review_count'] = data.get('review_count', 0) + 1
    if any(
        not asset.get('candidates') and not asset.get('fallback') and not asset.get('needs_asset')
        for asset in data['assets']
    ):
        data.pop('contact_sheet', None)
        data.pop('contact_sheets', None)
    _sync_selected_official_pngs(root, data['assets'])
    write_yaml_atomic(root / CANDIDATES, data)
    # Persist accepted selections and archive review-NN.yaml BEFORE raising budget exhaustion,
    # otherwise the next rebuild sees selected=None on every asset (PYH-001 2026-12-12).
    if (
        budget_event
        and issues
        and not rechecked_rejected_only
        and not any(asset.get('needs_asset') for asset in data['assets'])
    ):
        review_budget.require_available(root, 'visual')
    return bool(rejected_to_persist)


def _win_io_path(path: Path) -> Path:
    if os.name == 'nt':
        raw = str(path.absolute() if not path.is_absolute() else path)
        if not raw.startswith('\\\\?\\') and len(raw) >= 240:
            return Path('\\\\?\\' + raw)
    return path


def _replace_atomic_with_retry(source: Path, destination: Path) -> None:
    """Replace destination atomically with short backoff for transient Windows file locks."""
    src_io = _win_io_path(source)
    dst_io = _win_io_path(destination)
    for attempt in range(6):
        try:
            os.replace(src_io, dst_io)
            return
        except PermissionError as error:
            if os.name != 'nt' or getattr(error, 'winerror', None) not in _WINDOWS_RETRY_ERRORS or attempt == 5:
                raise
            time.sleep(min(0.005 * (2 ** attempt), 0.15))


def _copy_file_atomic(source: Path, destination: Path) -> None:
    """Copy a file to destination atomically via a sibling temporary file."""
    src_io = _win_io_path(source)
    dst_io = _win_io_path(destination)
    dst_io.parent.mkdir(parents=True, exist_ok=True)
    staged = dst_io.parent / f'.{dst_io.name}.{os.urandom(4).hex()}.tmp'
    try:
        with src_io.open('rb') as src, staged.open('wb') as dst:
            shutil.copyfileobj(src, dst)
            dst.flush()
            os.fsync(dst.fileno())
        _replace_atomic_with_retry(staged, dst_io)
        staged = None
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)


def _valid_illustration_png(path: Path, width: int, height: int) -> bool:
    if not path.is_file():
        return False
    try:
        validate_illustration_png(path, width, height)
    except (OSError, ValueError):
        return False
    return True


def _internal_png_candidates(root: Path) -> list[Path]:
    """Return sorted revision-internal candidate/imported PNG paths safely inside ``root``."""
    resolved_root = root.resolve()
    candidates: list[Path] = []
    for base, pattern in (
        (root / 'reviews/visual', 'candidate-*.png'),
        (root / 'assets/imported', '*.png'),
    ):
        if not base.is_dir():
            continue
        iterator = base.rglob(pattern) if base.name == 'visual' else base.glob(pattern)
        for path in sorted(iterator):
            if path.is_file() and path.resolve().is_relative_to(resolved_root):
                candidates.append(path)
    return candidates


def _find_locked_illustration_match(
    root: Path,
    locked_sha256: str,
    width: int,
    height: int,
) -> Path | None:
    for candidate in _internal_png_candidates(root):
        if sha256_file(candidate) == locked_sha256 and _valid_illustration_png(candidate, width, height):
            return candidate
    return None


def _ticket_replacement_backup_path(root: Path, sha256_hex: str) -> Path:
    if not isinstance(sha256_hex, str) or not _HEX_SHA256.fullmatch(sha256_hex):
        raise ValueError('Ticket replacement SHA-256 must be 64 lowercase hex characters')
    return _safe_path(root, f'{TICKET_REPLACEMENTS_DIR}/{sha256_hex}.png')


def store_ticket_replacement_png(root: Path, source: Path, expected_sha256: str) -> Path:
    """Persist a SHA-addressed copy of a ticket replacement PNG inside reviews/visual."""
    backup = _ticket_replacement_backup_path(root, expected_sha256)
    src_io = _win_io_path(source)
    backup_io = _win_io_path(backup)
    if not src_io.is_file() or sha256_file(src_io) != expected_sha256:
        raise ValueError(f'Ticket replacement PNG does not match expected SHA-256: {expected_sha256}')
    if not backup_io.is_file() or sha256_file(backup_io) != expected_sha256:
        _copy_file_atomic(src_io, backup_io)
    return backup


def _resolve_ticket_replacement_source(
    root: Path,
    asset_path: str,
    replacement_sha: str,
    width: int,
    height: int,
) -> Path | None:
    if not isinstance(replacement_sha, str) or not _HEX_SHA256.fullmatch(replacement_sha):
        return None
    official = _win_io_path(_safe_path(root, asset_path))
    if _valid_illustration_png(official, width, height) and sha256_file(official) == replacement_sha:
        store_ticket_replacement_png(root, official, replacement_sha)
        return official
    backup = _win_io_path(_ticket_replacement_backup_path(root, replacement_sha))
    if _valid_illustration_png(backup, width, height) and sha256_file(backup) == replacement_sha:
        return backup
    for candidate in _internal_png_candidates(root):
        cand_io = _win_io_path(candidate)
        if sha256_file(cand_io) == replacement_sha and _valid_illustration_png(cand_io, width, height):
            store_ticket_replacement_png(root, cand_io, replacement_sha)
            return cand_io
    return None


def has_unmaterialized_ticket_replacement(root: Path, data: dict | None = None) -> bool:
    """Return True when any asset carries a ticket replacement not yet materialized on disk."""
    if data is None:
        index_path = root / CANDIDATES
        if not index_path.is_file():
            return False
        data = read_yaml(index_path)
    if not isinstance(data, dict):
        return False
    for asset in data.get('assets', ()):
        if not isinstance(asset, dict) or 'ticket_replacement_sha256' not in asset:
            continue
        sha = asset['ticket_replacement_sha256']
        if sha is None:
            if asset.get('needs_asset') or not asset.get('candidates'):
                return True
            continue
        if not isinstance(sha, str) or not _HEX_SHA256.fullmatch(sha):
            return True
        if asset.get('needs_asset'):
            return True
        cands = asset.get('candidates') or []
        if len(cands) != 1 or not isinstance(cands[0], dict) or cands[0].get('sha256') != sha:
            return True
        try:
            cand_path = _safe_path(root, cands[0].get('path', ''))
            dest_path = _safe_path(root, asset.get('path', ''))
        except ValueError:
            return True
        if (not cand_path.is_file() or sha256_file(cand_path) != sha
                or not dest_path.is_file() or sha256_file(dest_path) != sha):
            return True
    return False


def restore_ticket_replacements(
    root: Path,
    board: Storyboard,
    manifest: AssetManifest,
) -> None:
    """Restore any overwritten official PNG covered by an active ticket_replacement_sha256."""
    index_path = root / CANDIDATES
    if not index_path.is_file():
        return
    spec = FORMAT_SPECS[board.format_profile]
    referenced = {PurePosixPath(ref.path).as_posix() for scene in board.scenes for ref in scene.visual_assets}
    unlocked = {
        a.path for a in manifest.assets
        if a.kind is AssetKind.ILLUSTRATION and a.path in referenced and a.sha256 is None
    }
    data = read_yaml(index_path)
    for asset in data.get('assets', ()) if isinstance(data, dict) else ():
        if not isinstance(asset, dict):
            continue
        path = asset.get('path')
        sha = asset.get('ticket_replacement_sha256')
        if path not in unlocked or not isinstance(sha, str) or not _HEX_SHA256.fullmatch(sha):
            continue
        destination = _safe_path(root, path)
        if _valid_illustration_png(destination, spec.width, spec.height) and sha256_file(destination) == sha:
            store_ticket_replacement_png(root, destination, sha)
            continue
        source = _resolve_ticket_replacement_source(root, path, sha, spec.width, spec.height)
        if source is not None:
            _copy_file_atomic(source, destination)


def restore_locked_illustrations(
    root: Path,
    board: Storyboard,
    manifest: AssetManifest,
) -> dict[str, Path]:
    """Verify or atomically restore every sha256-locked illustration; fail closed if unmatched."""
    spec = FORMAT_SPECS[board.format_profile]
    referenced = {PurePosixPath(ref.path).as_posix() for scene in board.scenes for ref in scene.visual_assets}
    resolved: dict[str, Path] = {}
    for record in manifest.assets:
        if record.kind is not AssetKind.ILLUSTRATION or record.path not in referenced or record.sha256 is None:
            continue
        destination = _safe_path(root, record.path)
        if (
            destination.is_file()
            and _valid_illustration_png(destination, spec.width, spec.height)
            and sha256_file(destination) == record.sha256
        ):
            matched = _find_locked_illustration_match(root, record.sha256, spec.width, spec.height)
            resolved[record.path] = matched or destination
            continue
        matched = _find_locked_illustration_match(root, record.sha256, spec.width, spec.height)
        if matched is None:
            raise ValueError(f'Generated illustration sha256 mismatch: {record.path}')
        _copy_file_atomic(matched, destination)
        if not _valid_illustration_png(destination, spec.width, spec.height) or sha256_file(destination) != record.sha256:
            raise ValueError(f'Generated illustration sha256 mismatch: {record.path}')
        resolved[record.path] = matched
    return resolved


def _illustrated_recipes_hash(
    board: Storyboard,
    assets: list[AssetRecord],
    width: int,
    height: int,
) -> str:
    """Keep the reviewed storyboard recipe hash compatible with existing indexes."""
    illustrated_paths = {a.path for a in assets}
    illustrated_scenes = [
        scene.model_dump(mode='json', exclude={'start_frame'})
        for scene in board.scenes
        if any(PurePosixPath(ref.path).as_posix() in illustrated_paths for ref in scene.visual_assets)
    ]
    return canonical_json_hash({
        'format_profile': board.format_profile,
        'scenes': illustrated_scenes,
        'assets': [
            [a.path, a.sha256, illustration_recipe_hash(a.prompt, width, height, a.seed)]
            for a in assets
        ],
    })


def candidate_generation_changed(index: Mapping[str, Any], stamp: str | None, unlocked_paths: set[str]) -> bool:
    if index.get('generation_sha256') == stamp:
        return False
    return any(
        row.get('path') in unlocked_paths
        and not (
            row.get('selected') or row.get('candidates')
            or row.get('ticket_replacement_sha256') or row.get('needs_asset')
        )
        for row in index.get('assets', ()) if isinstance(row, dict)
    )


def exhausted_source_retries(root: Path, index: Mapping[str, Any], provider) -> dict[str, str]:
    """Identify exhausted images with one unused retry under a different source."""
    current = getattr(provider, 'names', None) or (illustration_provider_name(provider),)
    model_sources = {model: name for name, (_, model, _) in CLI_SOURCES.items()}
    model_sources.update({backend.MODEL_ID: name for name, backend in LEGACY_SOURCES.items()})
    known_sources = set(model_sources.values())
    retries = {}
    for row in index.get('assets', ()):
        if not row.get('needs_asset') or any(row.get(key) for key in (
            'locked', 'selected', 'fallback', 'ticket_replacement_sha256', 'source_retry',
        )):
            continue
        sources = set()
        for candidate in row.get('candidates', ()):
            if candidate.get('ticket_replacement'):
                sources.add(None)
                continue
            receipt = read_receipt(_safe_path(root, candidate['path']), candidate['sha256'])
            model = receipt.get('model_id') or candidate.get('model_id')
            source = receipt.get('provider') or candidate.get('provider') or model_sources.get(model)
            if source is None and not model and not index.get('generation_sha256'):
                # V1 FLUX candidates may have no surviving sidecar or model stamp.
                source = 'flux'
            sources.add(source)
        if sources and sources <= known_sources and sources.isdisjoint(current):
            retries[row['path']] = ' + '.join(sorted(sources))
    return retries


def pending_source_retries(factory: Path, revision: Path) -> dict[str, str]:
    index = revision / CANDIDATES
    data = read_yaml(index) if index.is_file() else {}
    if not has_exhausted_assets(revision, data):
        return {}
    return exhausted_source_retries(revision, data, select_provider(factory))


class _RejectionHistory:
    """Revision-local record of candidate PNGs that received ``decision: reject`` in any visual review."""

    def __init__(self) -> None:
        self.exact_shas_by_asset: dict[str, set[str]] = {}
        self.exact_paths_by_asset: dict[str, set[str]] = {}
        self.exact_recipes_by_asset: dict[str, set[str]] = {}
        self.report_entries: list[
            tuple[set[tuple[str, str | None]], set[str], set[str], set[str]]
        ] = []

    def record_exact(
        self,
        asset_path: str,
        *,
        cand_path: str | None = None,
        cand_sha256: str | None = None,
        recipe_sha256: str | None = None,
    ) -> None:
        if isinstance(cand_sha256, str) and _HEX_SHA256.fullmatch(cand_sha256):
            self.exact_shas_by_asset.setdefault(asset_path, set()).add(cand_sha256)
        elif isinstance(cand_path, str) and cand_path.strip():
            self.exact_paths_by_asset.setdefault(asset_path, set()).add(cand_path)
        if isinstance(recipe_sha256, str) and _HEX_SHA256.fullmatch(recipe_sha256):
            self.exact_recipes_by_asset.setdefault(asset_path, set()).add(recipe_sha256)

    def is_candidate_rejected(
        self,
        asset_path: str,
        scenes: Iterable[str],
        *,
        cand_path: str | None = None,
        cand_sha256: str | None = None,
    ) -> bool:
        if cand_sha256 and cand_sha256 in self.exact_shas_by_asset.get(asset_path, ()):
            return True
        if cand_path and cand_path in self.exact_paths_by_asset.get(asset_path, ()):
            return True
        scene_set = set(scenes)
        for reject_scenes, paths, shas, _recipes in self.report_entries:
            if not any(
                (scene in scene_set and (opt_path is None or opt_path == asset_path))
                or (opt_path == asset_path)
                for scene, opt_path in reject_scenes
            ):
                continue
            if (cand_path and cand_path in paths) or (cand_sha256 and cand_sha256 in shas):
                return True
        return False

    def is_recipe_rejected(
        self,
        asset_path: str,
        scenes: Iterable[str],
        recipe_sha256: str,
    ) -> bool:
        if recipe_sha256 in self.exact_recipes_by_asset.get(asset_path, ()):
            return True
        scene_set = set(scenes)
        for reject_scenes, _paths, _shas, recipes in self.report_entries:
            if recipe_sha256 not in recipes:
                continue
            if any(
                (scene in scene_set and (opt_path is None or opt_path == asset_path))
                or (opt_path == asset_path)
                for scene, opt_path in reject_scenes
            ):
                return True
        return False


def _known_candidate_indexes(
    root: Path,
    *extra_indexes: Mapping[str, Any] | None,
) -> dict[str, Mapping[str, Any]]:
    """Map on-disk candidate index sha256 -> parsed index data (current + archived)."""
    by_sha: dict[str, Mapping[str, Any]] = {}
    current = root / CANDIDATES
    if current.is_file():
        try:
            digest = sha256_file(current)
            parsed = read_yaml(current)
            if isinstance(parsed, Mapping):
                by_sha[digest] = parsed
        except (OSError, ValueError, yaml.YAMLError):
            pass
    archive_dir = root / 'reviews/visual/archive'
    if archive_dir.is_dir():
        for archived in sorted(archive_dir.glob('candidates-*.yaml')):
            if not archived.is_file():
                continue
            try:
                digest = sha256_file(archived)
                parsed = read_yaml(archived)
                if isinstance(parsed, Mapping):
                    by_sha.setdefault(digest, parsed)
            except (OSError, ValueError, yaml.YAMLError):
                continue
    del extra_indexes  # Disk digests stay authoritative for candidate_index_sha256 matching.
    return by_sha


def _report_already_recorded_in_budget(root: Path, report_path: Path) -> bool:
    if not report_path.is_file() or not review_budget.enabled(root):
        return False
    try:
        digest = sha256_file(report_path)
        events = review_budget.review_budget_status(root, 'visual')['events']
    except (OSError, ValueError, yaml.YAMLError):
        return False
    return any(
        isinstance(event, dict)
        and event.get('report_sha256') == digest
        and 'recorded_result' in event
        for event in events
    )


def _report_matches_index(root: Path, report_path: Path) -> bool:
    index_path = root / CANDIDATES
    if not report_path.is_file() or not index_path.is_file():
        return False
    try:
        report = read_yaml(report_path)
        return isinstance(report, Mapping) and report.get('candidate_index_sha256') == sha256_file(index_path)
    except (OSError, ValueError, yaml.YAMLError):
        return False


def _load_rejection_history(
    root: Path,
    *,
    known_indexes: Mapping[str, Mapping[str, Any]] | None = None,
    exclude_report: Path | None = None,
) -> _RejectionHistory:
    """Collect rejected candidates across rejected-candidates.yaml and all visual review reports."""
    history = _RejectionHistory()
    index_map = known_indexes if known_indexes is not None else _known_candidate_indexes(root)
    sha_cache: dict[Path, str] = {}

    def cached_sha(path: Path) -> str:
        digest = sha_cache.get(path)
        if digest is None:
            digest = sha256_file(path)
            sha_cache[path] = digest
        return digest

    ledger_path = root / REJECTED_CANDIDATES
    if ledger_path.is_file():
        try:
            ledger = read_yaml(ledger_path)
        except (OSError, ValueError, yaml.YAMLError):
            ledger = {}
        if isinstance(ledger, Mapping):
            for entry in ledger.get('entries') or ():
                if not isinstance(entry, Mapping):
                    continue
                asset_path = entry.get('asset_path')
                if not isinstance(asset_path, str) or not asset_path.strip():
                    continue
                history.record_exact(
                    asset_path,
                    cand_path=entry.get('path') if isinstance(entry.get('path'), str) else None,
                    cand_sha256=entry.get('sha256') if isinstance(entry.get('sha256'), str) else None,
                    recipe_sha256=(
                        entry.get('recipe_sha256') if isinstance(entry.get('recipe_sha256'), str) else None
                    ),
                )

    visual_dir = root / 'reviews/visual'
    report_files: list[Path] = []
    if visual_dir.is_dir():
        report_files.extend(sorted(visual_dir.glob('review-*.yaml')))
        report_files.extend(sorted(visual_dir.glob('stale-*.yaml')))
    active_report = root / REPORT
    if active_report.is_file():
        report_files.append(active_report)
    excluded_resolved = exclude_report.resolve() if exclude_report is not None else None

    for report_file in report_files:
        if not report_file.is_file():
            continue
        if excluded_resolved is not None and report_file.resolve() == excluded_resolved:
            continue
        try:
            report = read_yaml(report_file)
        except (OSError, ValueError, yaml.YAMLError):
            continue
        if not isinstance(report, Mapping):
            continue
        scene_rows = report.get('scenes')
        if not isinstance(scene_rows, list):
            continue
        reject_rows = [
            row for row in scene_rows
            if isinstance(row, Mapping)
            and row.get('decision') == 'reject'
            and isinstance(row.get('scene'), str)
            and row['scene'].strip()
        ]
        if not reject_rows:
            continue
        idx_sha = report.get('candidate_index_sha256')
        matched_index = index_map.get(idx_sha) if isinstance(idx_sha, str) else None
        if matched_index is not None and isinstance(matched_index.get('assets'), list):
            idx_paths = _scene_illustrations(dict(matched_index))
            assets_by_path = {
                a['path']: a for a in matched_index['assets']
                if isinstance(a, Mapping) and isinstance(a.get('path'), str)
            }
            for row in reject_rows:
                key = _decision_key(dict(row), idx_paths)
                if key is None:
                    continue
                _, asset_path = key
                asset = assets_by_path.get(asset_path)
                if not isinstance(asset, Mapping):
                    continue
                for cand in asset.get('candidates') or ():
                    if not isinstance(cand, Mapping):
                        continue
                    rel = cand.get('path') if isinstance(cand.get('path'), str) else None
                    digest = cand.get('sha256') if isinstance(cand.get('sha256'), str) else None
                    recipe_sha = None
                    if rel and digest:
                        try:
                            cand_file = _safe_path(root, rel)
                        except ValueError:
                            cand_file = None
                        if cand_file is not None and cand_file.is_file():
                            receipt = read_receipt(cand_file, digest)
                            if receipt.get('recipe_sha256'):
                                recipe_sha = receipt['recipe_sha256']
                    history.record_exact(
                        asset_path,
                        cand_path=rel,
                        cand_sha256=digest,
                        recipe_sha256=recipe_sha,
                    )
            continue

        # Historical / stale report without an archived candidates.yaml snapshot:
        # candidate dirs inspected in this report and NOT selected by any scene in it.
        inspected = [
            p for p in (report.get('inspected_images') or ())
            if isinstance(p, str) and p.strip()
        ]
        selected_dirs = {
            PurePosixPath(row['selected']).parent.as_posix()
            for row in scene_rows
            if isinstance(row, Mapping)
            and row.get('decision') == 'select'
            and isinstance(row.get('selected'), str)
            and row['selected'].strip()
        }
        rejected_paths = {
            p for p in inspected
            if PurePosixPath(p).name.startswith('candidate-')
            and PurePosixPath(p).parent.as_posix() not in selected_dirs
        }
        if not rejected_paths:
            continue
        rejected_shas: set[str] = set()
        rejected_recipes: set[str] = set()
        for rel in rejected_paths:
            try:
                cand_file = _safe_path(root, rel)
            except ValueError:
                continue
            if not cand_file.is_file():
                continue
            try:
                digest = cached_sha(cand_file)
            except OSError:
                continue
            rejected_shas.add(digest)
            receipt = read_receipt(cand_file, digest)
            if receipt.get('recipe_sha256'):
                rejected_recipes.add(receipt['recipe_sha256'])
        reject_scene_pairs = {
            (row['scene'], row['asset_path'] if isinstance(row.get('asset_path'), str) else None)
            for row in reject_rows
        }
        history.report_entries.append((reject_scene_pairs, rejected_paths, rejected_shas, rejected_recipes))
    return history


def _record_rejected_candidates(
    root: Path,
    entries: Iterable[tuple[str, Sequence[Mapping[str, Any]]]],
    *,
    history: _RejectionHistory | None = None,
) -> None:
    """Persist rejected candidate digests/paths so they can never be reused for the same asset."""
    ledger_path = root / REJECTED_CANDIDATES
    existing: list[dict[str, Any]] = []
    seen: set[tuple[str, str | None, str | None, str | None]] = set()
    if ledger_path.is_file():
        try:
            loaded = read_yaml(ledger_path)
        except (OSError, ValueError, yaml.YAMLError):
            loaded = {}
        if isinstance(loaded, Mapping) and isinstance(loaded.get('entries'), list):
            for item in loaded['entries']:
                if not isinstance(item, Mapping) or not isinstance(item.get('asset_path'), str):
                    continue
                row = {
                    'asset_path': item['asset_path'],
                    **({'path': item['path']} if isinstance(item.get('path'), str) else {}),
                    **({'sha256': item['sha256']} if isinstance(item.get('sha256'), str) else {}),
                    **({'recipe_sha256': item['recipe_sha256']} if isinstance(item.get('recipe_sha256'), str) else {}),
                }
                sig = (row['asset_path'], row.get('path'), row.get('sha256'), row.get('recipe_sha256'))
                if sig not in seen:
                    seen.add(sig)
                    existing.append(row)
    changed = False
    for asset_path, candidates in entries:
        for cand in candidates:
            rel = cand.get('path') if isinstance(cand.get('path'), str) else None
            digest = cand.get('sha256') if isinstance(cand.get('sha256'), str) else None
            recipe_sha = None
            if rel and digest:
                try:
                    cand_file = _safe_path(root, rel)
                except ValueError:
                    cand_file = None
                if cand_file is not None and cand_file.is_file():
                    receipt = read_receipt(cand_file, digest)
                    if receipt.get('recipe_sha256'):
                        recipe_sha = receipt['recipe_sha256']
            if history is not None:
                history.record_exact(
                    asset_path, cand_path=rel, cand_sha256=digest, recipe_sha256=recipe_sha,
                )
            row = {
                'asset_path': asset_path,
                **({'path': rel} if rel else {}),
                **({'sha256': digest} if digest else {}),
                **({'recipe_sha256': recipe_sha} if recipe_sha else {}),
            }
            sig = (row['asset_path'], row.get('path'), row.get('sha256'), row.get('recipe_sha256'))
            if sig not in seen:
                seen.add(sig)
                existing.append(row)
                changed = True
    if changed:
        write_yaml_atomic(ledger_path, {'version': 1, 'entries': existing})


def _candidate_has_current_receipt(
    root: Path,
    cand: Mapping[str, Any],
    *,
    prompt: str,
    width: int,
    height: int,
    provider,
) -> bool:
    rel = cand.get('path')
    digest = cand.get('sha256')
    seed = cand.get('seed')
    if not isinstance(rel, str) or not isinstance(digest, str) or not isinstance(seed, int):
        return False
    try:
        cand_path = _safe_path(root, rel)
    except ValueError:
        return False
    if not cand_path.is_file():
        return False
    receipt = read_receipt(cand_path, digest)
    if not receipt:
        return False
    expected_recipe = provider.illustration_recipe_hash(prompt, width, height, seed)
    return receipt_matches_provider(receipt, provider, expected_recipe)


def _provider_for_project(project: Path):
    factory_root = project.parent.parent
    if (factory_root / 'profiles/illustration.yaml').is_file():
        return select_provider(factory_root)
    return select_provider()


def pending_disk_replacements(
    factory: Path,
    revision: Path,
    *,
    provider=None,
) -> dict[str, list[str]]:
    """Return {asset_path: [replacement_rel_paths]} for rejected or legacy unselected assets with valid disk matches."""
    index = revision / CANDIDATES
    if not index.is_file():
        return {}
    try:
        data = read_yaml(index)
    except (OSError, ValueError, yaml.YAMLError):
        return {}
    if not isinstance(data, Mapping):
        return {}
    assets = data.get('assets') or ()
    if not isinstance(assets, list) or not assets:
        return {}
    disk_index = _disk_receipt_index(revision)
    if not disk_index:
        return {}
    provider = provider or select_provider(factory)
    count = candidate_count_for(provider)
    stride = max(3, count)
    rejection_history = _load_rejection_history(
        revision,
        known_indexes=_known_candidate_indexes(revision, data),
    )
    assigned_paths = {
        c['path']
        for item in assets
        if isinstance(item, Mapping)
        for c in item.get('candidates') or ()
        if isinstance(c, Mapping) and isinstance(c.get('path'), str)
    }
    replacements: dict[str, list[str]] = {}
    for asset in assets:
        if not isinstance(asset, Mapping):
            continue
        asset_path = asset.get('path')
        if (
            not isinstance(asset_path, str)
            or asset.get('locked')
            or asset.get('fallback')
            or asset.get('needs_asset')
            or 'ticket_replacement_sha256' in asset
        ):
            continue
        cands = asset.get('candidates') or []
        if not isinstance(cands, list) or not cands:
            continue
        if any(isinstance(c, Mapping) and c.get('ticket_replacement') for c in cands):
            continue
        selected = asset.get('selected')
        if selected:
            sel_row = next((c for c in cands if isinstance(c, Mapping) and c.get('path') == selected), None)
            if sel_row is None or not rejection_history.is_candidate_rejected(
                asset_path,
                asset.get('scenes') or (),
                cand_path=sel_row.get('path'),
                cand_sha256=sel_row.get('sha256'),
            ):
                continue
        prompt = asset.get('prompt')
        seed = asset.get('seed')
        width = asset.get('width')
        height = asset.get('height')
        round_number = asset.get('round', 0)
        if not (
            isinstance(prompt, str) and prompt.strip()
            and isinstance(seed, int)
            and isinstance(width, int) and width > 0
            and isinstance(height, int) and height > 0
            and isinstance(round_number, int) and round_number >= 0
        ):
            continue
        scenes = asset.get('scenes') or ()
        kept = [
            c for c in cands
            if isinstance(c, Mapping)
            and not rejection_history.is_candidate_rejected(
                asset_path, scenes, cand_path=c.get('path'), cand_sha256=c.get('sha256'),
            )
        ]
        had_rejected = len(kept) < len(cands)
        all_legacy_unmatched = bool(kept) and not any(
            _candidate_has_current_receipt(
                revision, c, prompt=prompt, width=width, height=height, provider=provider,
            )
            for c in kept
        )
        if not had_rejected and not all_legacy_unmatched:
            continue
        base_seed = (seed + round_number * stride) % 2**63
        recovered = _recover_disk_candidates(
            revision,
            prompt=prompt,
            width=width,
            height=height,
            base_seed=base_seed,
            stride=stride,
            round_number=round_number,
            provider=provider,
            disk_index=disk_index,
            assigned_paths=assigned_paths,
            asset_path=asset_path,
            scenes=scenes,
            rejection_history=rejection_history,
        )
        if len(recovered) >= count:
            rel_paths = [
                cand_path.relative_to(revision).as_posix()
                for _, (cand_path, _, _, _) in sorted(recovered.items())
            ]
            replacements[asset_path] = rel_paths
            for old in cands:
                if isinstance(old, Mapping) and isinstance(old.get('path'), str):
                    assigned_paths.discard(old['path'])
            assigned_paths.update(rel_paths)
    return replacements


def _needs_candidate_refresh(project: Path, root: Path, data: Mapping[str, Any]) -> bool:
    """Return True when produce must refresh rejected or disk-replaceable legacy candidates before visual review."""
    assets = data.get('assets') or ()
    if not isinstance(assets, list) or not assets:
        return False
    rejection_history = _load_rejection_history(
        root,
        known_indexes=_known_candidate_indexes(root, data),
    )
    for asset in assets:
        if not isinstance(asset, Mapping):
            continue
        asset_path = asset.get('path')
        if (
            not isinstance(asset_path, str)
            or asset.get('locked')
            or asset.get('selected')
            or asset.get('fallback')
            or asset.get('needs_asset')
            or 'ticket_replacement_sha256' in asset
        ):
            continue
        scenes = asset.get('scenes') or ()
        for cand in asset.get('candidates') or ():
            if isinstance(cand, Mapping) and rejection_history.is_candidate_rejected(
                asset_path, scenes, cand_path=cand.get('path'), cand_sha256=cand.get('sha256'),
            ):
                return True
    if not _disk_receipt_index(root):
        return False
    try:
        provider = _provider_for_project(project)
    except ValueError:
        return False
    return bool(pending_disk_replacements(project.parent.parent, root, provider=provider))


def _asset_scene_signature(board: Storyboard, asset_path: str) -> str:
    scenes = [
        scene.model_dump(mode='json', exclude={'start_frame'})
        for scene in board.scenes
        if any(PurePosixPath(ref.path).as_posix() == asset_path for ref in scene.visual_assets)
    ]
    return canonical_json_hash(scenes)


def _strip_scene_timing(scene_data: dict[str, Any]) -> dict[str, Any]:
    """Remove purely temporal fields so timing-only edits do not invalidate approved selections."""
    cleaned = {
        key: value
        for key, value in scene_data.items()
        if key not in {'start_frame', 'duration_frames', 'words', 'entrances', 'resolved_shots'}
    }
    if isinstance(cleaned.get('shots'), list):
        shots: list[Any] = []
        for shot in cleaned['shots']:
            if not isinstance(shot, dict):
                shots.append(shot)
                continue
            shot_clean = {k: v for k, v in shot.items() if k not in {'start', 'end'}}
            if isinstance(shot_clean.get('actions'), list):
                shot_clean['actions'] = [
                    {k: v for k, v in action.items() if k not in {'start', 'end'}}
                    if isinstance(action, dict) else action
                    for action in shot_clean['actions']
                ]
            if isinstance(shot_clean.get('text_windows'), list):
                shot_clean['text_windows'] = [
                    {k: v for k, v in tw.items() if k not in {'start', 'end'}}
                    if isinstance(tw, dict) else tw
                    for tw in shot_clean['text_windows']
                ]
            shots.append(shot_clean)
        cleaned['shots'] = shots
    if isinstance(cleaned.get('beats'), list):
        cleaned['beats'] = [
            {k: v for k, v in beat.items() if k not in {'start_frame', 'at'}}
            if isinstance(beat, dict) else beat
            for beat in cleaned['beats']
        ]
    if isinstance(cleaned.get('anatomy'), dict) and isinstance(cleaned['anatomy'].get('cues'), list):
        cleaned['anatomy'] = {
            **cleaned['anatomy'],
            'cues': [
                {k: v for k, v in cue.items() if k != 'start_frame'}
                if isinstance(cue, dict) else cue
                for cue in cleaned['anatomy']['cues']
            ],
        }
    if isinstance(cleaned.get('sfx'), list):
        cleaned['sfx'] = [
            {k: v for k, v in item.items() if k != 'at'}
            if isinstance(item, dict) else item
            for item in cleaned['sfx']
        ]
    return cleaned


def _asset_scene_content_signature(board: Storyboard, asset_path: str) -> str:
    """Hash scene narration and visual presentation content without timing/frame anchors."""
    scenes = [
        _strip_scene_timing(scene.model_dump(mode='json', exclude={'start_frame'}))
        for scene in board.scenes
        if any(PurePosixPath(ref.path).as_posix() == asset_path for ref in scene.visual_assets)
    ]
    return canonical_json_hash(scenes)


def _same_scene_signature(
    prev: Mapping[str, Any],
    *,
    scene_sig: str,
    scene_content_sig: str | None = None,
) -> bool:
    if scene_content_sig is not None:
        prev_content = prev.get('scene_content_signature')
        if isinstance(prev_content, str) and prev_content == scene_content_sig:
            return True
    return prev.get('scene_signature') == scene_sig


def _sync_selected_official_pngs(root: Path, assets: Iterable[Mapping[str, Any]]) -> None:
    """Ensure every accepted unlocked selection is materialized at its official asset path."""
    for asset in assets:
        if (
            not isinstance(asset, Mapping)
            or not asset.get('selected')
            or asset.get('locked')
            or asset.get('fallback')
            or asset.get('needs_asset')
        ):
            continue
        source = _safe_path(root, asset['selected'])
        destination = _safe_path(root, asset['path'])
        if source.is_file() and (not destination.is_file() or sha256_file(destination) != sha256_file(source)):
            _copy_file_atomic(source, destination)


def _prior_index_sha256(
    root: Path,
    prior: Mapping[str, Any],
    *,
    prior_exists: bool,
    known_indexes: Mapping[str, Mapping[str, Any]] | None = None,
) -> str | None:
    if prior_exists and (root / CANDIDATES).is_file():
        try:
            return sha256_file(root / CANDIDATES)
        except OSError:
            return None
    index_map = known_indexes if known_indexes is not None else _known_candidate_indexes(root)
    for digest, candidate_index in index_map.items():
        if candidate_index == prior:
            return digest
    return None


def _carryover_unprocessed_report_selections(
    root: Path,
    prior: Mapping[str, Any],
    assets: list[dict[str, Any]],
    *,
    prior_index_sha: str | None,
    skip_paths: set[str] | None = None,
    known_indexes: Mapping[str, Mapping[str, Any]] | None = None,
) -> bool:
    """Carry over validated `select` decisions from an unprocessed report before it is archived."""
    if not prior_index_sha or not isinstance(prior, Mapping):
        return False
    report_path = unprocessed_report(root, dict(prior))
    if report_path is None or not report_path.is_file():
        return False
    if review_budget.enabled(root):
        try:
            review_budget.report_event(root, 'visual', report_path, allow_recorded=True)
        except ValueError:
            return False
    if not has_current_contact_sheet(root, dict(prior)):
        return False
    raw_sheets = prior.get('contact_sheets')
    if isinstance(raw_sheets, list) and raw_sheets:
        sheets = raw_sheets
    elif isinstance(prior.get('contact_sheet'), dict):
        sheets = [prior['contact_sheet']]
    else:
        return False
    try:
        report = read_agent_yaml(report_path)
    except (OSError, TypeError, ValueError, yaml.YAMLError):
        return False
    if not isinstance(report, Mapping):
        return False
    if report.get('candidate_index_sha256') != prior_index_sha:
        return False
    if report.get('blocking_safety'):
        return False
    decisions = report.get('scenes')
    if not isinstance(decisions, list) or not decisions:
        return False
    if any(isinstance(row, Mapping) and row.get('blocking_safety') for row in decisions):
        return False
    raw_inspected = report.get('inspected_images')
    if not isinstance(raw_inspected, list):
        return False
    inspected = {item for item in raw_inspected if isinstance(item, str)}
    sheet_paths = {s['path'] for s in sheets if isinstance(s, Mapping) and isinstance(s.get('path'), str)}
    if not sheet_paths or not sheet_paths.issubset(inspected):
        return False
    prior_paths = _scene_illustrations(dict(prior))
    keys = [_decision_key(dict(row), prior_paths) if isinstance(row, Mapping) else None for row in decisions]
    if None in keys or len(keys) != len(set(keys)):
        return False
    by_key = dict(zip(keys, decisions, strict=True))
    prior_history = _load_rejection_history(
        root,
        known_indexes=known_indexes if known_indexes is not None else _known_candidate_indexes(root, prior),
        exclude_report=report_path,
    )
    blocked_paths = skip_paths or set()
    changed = False
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        asset_path = asset.get('path')
        if (
            not isinstance(asset_path, str)
            or asset_path in blocked_paths
            or asset.get('locked')
            or asset.get('selected')
            or asset.get('fallback')
            or asset.get('needs_asset')
        ):
            continue
        scenes = asset.get('scenes') or []
        cands = asset.get('candidates') or []
        if not scenes or not cands:
            continue
        rows = [by_key.get((scene, asset_path)) for scene in scenes]
        if any(not isinstance(row, Mapping) for row in rows):
            continue
        if any(
            not str(row.get('reason', '')).strip() or not isinstance(row.get('layout_issues'), list)
            for row in rows
        ):
            continue
        try:
            for row in rows:
                validate_style_issues(dict(row))
        except (TypeError, ValueError):
            continue
        kinds = {row.get('decision') for row in rows}
        selections = {row.get('selected') for row in rows}
        if kinds != {'select'} or len(selections) != 1:
            continue
        cand_paths = {c['path'] for c in cands if isinstance(c, Mapping) and isinstance(c.get('path'), str)}
        if not cand_paths or not cand_paths.issubset(inspected):
            continue
        selected = selections.pop()
        selected_row = next(
            (c for c in cands if isinstance(c, Mapping) and c.get('path') == selected),
            None,
        )
        if selected_row is None:
            continue
        try:
            cand_file = _safe_path(root, selected)
        except ValueError:
            continue
        width = asset.get('width')
        height = asset.get('height')
        if (
            not isinstance(width, int)
            or not isinstance(height, int)
            or not _valid_illustration_png(cand_file, width, height)
            or sha256_file(cand_file) != selected_row.get('sha256')
        ):
            continue
        is_active_ticket_replacement = (
            isinstance(asset.get('ticket_replacement_sha256'), str)
            and asset['ticket_replacement_sha256'] == selected_row.get('sha256')
        )
        if not is_active_ticket_replacement and prior_history.is_candidate_rejected(
            asset_path,
            scenes,
            cand_path=selected_row.get('path'),
            cand_sha256=selected_row.get('sha256'),
        ):
            continue
        asset['selected'] = selected
        asset.pop('ticket_replacement_sha256', None)
        changed = True
    return changed


def _locked_candidate_entries(
    root: Path,
    *,
    matched: Path,
    locked_sha256: str,
    seed: int,
    width: int,
    height: int,
    prior_assets: list[dict],
) -> tuple[list[dict], str]:
    prior_by_rel = {
        c['path']: c
        for prev in prior_assets
        for c in prev.get('candidates', [])
        if isinstance(c, dict) and isinstance(c.get('path'), str)
    }
    matched_rel = matched.relative_to(root).as_posix()
    visual_dir = (root / 'reviews/visual').resolve()
    if matched.resolve().is_relative_to(visual_dir) and matched.name.startswith('candidate-'):
        round_files = [
            p for p in sorted(matched.parent.glob('candidate-*.png'))
            if p.resolve().is_relative_to(root.resolve()) and _valid_illustration_png(p, width, height)
        ]
        if round_files and matched in round_files:
            matched_receipt = read_receipt(matched, locked_sha256)
            entries = []
            for p in round_files:
                rel = p.relative_to(root).as_posix()
                digest = locked_sha256 if p == matched else sha256_file(p)
                receipt = matched_receipt if p == matched else read_receipt(p, digest)
                if (
                    p != matched and matched_receipt and receipt
                    and isinstance(matched_receipt.get('seed'), int)
                    and isinstance(receipt.get('seed'), int)
                    and abs(receipt['seed'] - matched_receipt['seed']) >= 10
                ):
                    continue
                prior_row = prior_by_rel.get(rel, {})
                cand_seed = (
                    prior_row['seed']
                    if isinstance(prior_row.get('seed'), int)
                    else receipt.get('seed', seed)
                )
                row = {'path': rel, 'sha256': digest, 'seed': cand_seed}
                model_id = receipt.get('model_id') or prior_row.get('model_id')
                provider_name = receipt.get('provider') or prior_row.get('provider')
                if model_id:
                    row['model_id'] = model_id
                if provider_name:
                    row['provider'] = provider_name
                entries.append(row)
            return entries, matched_rel
    receipt = read_receipt(matched, locked_sha256)
    row = {'path': matched_rel, 'sha256': locked_sha256, 'seed': receipt.get('seed', seed)}
    if receipt.get('model_id'):
        row['model_id'] = receipt['model_id']
    if receipt.get('provider'):
        row['provider'] = receipt['provider']
    return [row], matched_rel


def _reusable_unlocked_asset(
    root: Path,
    *,
    record: AssetRecord,
    scene_ids: list[str],
    scene_sig: str,
    scene_content_sig: str | None = None,
    width: int,
    height: int,
    prior_assets: list[dict],
    keep_selection: bool = False,
) -> dict | None:
    for prev in prior_assets:
        if prev.get('path') != record.path:
            continue
        rep_sha = prev.get('ticket_replacement_sha256')
        has_active_rep = isinstance(rep_sha, str) and bool(_HEX_SHA256.fullmatch(rep_sha))
        prev_recipe_prompt = prev.get('recipe_prompt', prev.get('prompt'))
        if prev.get('width', width) != width or prev.get('height', height) != height:
            continue
        if not has_active_rep and (prev_recipe_prompt != record.prompt or prev.get('seed') != record.seed):
            continue
        prev_candidates = prev.get('candidates') or []
        if not prev_candidates:
            continue
        if has_active_rep and (
            prev.get('needs_asset')
            or len(prev_candidates) != 1
            or not isinstance(prev_candidates[0], dict)
            or prev_candidates[0].get('sha256') != rep_sha
        ):
            continue
        valid = True
        for cand in prev_candidates:
            rel = cand.get('path') if isinstance(cand, dict) else None
            if not isinstance(rel, str):
                valid = False
                break
            try:
                cand_path = _safe_path(root, rel)
            except ValueError:
                valid = False
                break
            if not _valid_illustration_png(cand_path, width, height) or sha256_file(cand_path) != cand.get('sha256'):
                if has_active_rep:
                    src = _resolve_ticket_replacement_source(root, record.path, rep_sha, width, height)
                    if src is not None:
                        _copy_file_atomic(src, cand_path)
                        continue
                valid = False
                break
        if not valid:
            continue
        same_scenes = _same_scene_signature(
            prev, scene_sig=scene_sig, scene_content_sig=scene_content_sig,
        )
        selected = prev.get('selected') if same_scenes or keep_selection else None
        fallback = prev.get('fallback') if same_scenes else None
        if selected is not None and selected not in {c['path'] for c in prev_candidates}:
            selected = None
        entry = {
            'path': record.path,
            'prompt': prev.get('prompt', record.prompt),
            'recipe_prompt': record.prompt,
            'seed': record.seed,
            'width': width,
            'height': height,
            'round': prev.get('round', MAX_REGENERATIONS if has_active_rep else 0),
            'scenes': scene_ids,
            'scene_signature': scene_sig,
            **({'scene_content_signature': scene_content_sig} if scene_content_sig is not None else {}),
            'candidates': [dict(c) for c in prev_candidates],
            'selected': selected,
            'fallback': fallback,
        }
        if has_active_rep and selected is None and fallback is None:
            entry['ticket_replacement_sha256'] = rep_sha
        if same_scenes and prev.get('fallback_reason'):
            entry['fallback_reason'] = prev['fallback_reason']
        if same_scenes and prev.get('needs_asset') and not has_active_rep:
            entry['needs_asset'] = True
            entry['exhausted_review_count'] = prev.get('exhausted_review_count', 0)
        for key in ('source_retry', 'product_visual_request'):
            if key in prev:
                entry[key] = prev[key]
        return entry
    return None


def _candidate_out_dir(
    root: Path,
    *,
    number: int,
    round_number: int,
    claimed_paths: set[str],
    locked_hashes: set[str],
) -> Path:
    del locked_hashes  # Never overwrite any existing candidate PNG on disk.
    slot = number
    while True:
        rel_prefix = f'reviews/visual/asset-{slot:02d}/round-{round_number}/'
        out_dir = root / 'reviews/visual' / f'asset-{slot:02d}' / f'round-{round_number}'
        existing = (
            [p for p in out_dir.glob('candidate-*.png') if p.is_file() or p.is_symlink()]
            if out_dir.is_dir() else []
        )
        if not existing and not any(path.startswith(rel_prefix) for path in claimed_paths):
            return out_dir
        slot += 1


def _disk_receipt_index(root: Path) -> dict[str, list[tuple[Path, str, dict]]]:
    """Index revision-internal candidate PNGs that carry a valid matching .flux.json receipt."""
    visual_dir = root / 'reviews/visual'
    if not visual_dir.is_dir():
        return {}
    resolved_root = root.resolve()
    by_recipe: dict[str, list[tuple[Path, str, dict]]] = {}
    for cand_path in sorted(visual_dir.glob('asset-*/round-*/candidate-*.png')):
        if cand_path.is_symlink() or not cand_path.is_file():
            continue
        if not cand_path.with_suffix('.flux.json').is_file():
            continue
        if not cand_path.resolve().is_relative_to(resolved_root):
            continue
        digest = sha256_file(cand_path)
        receipt = read_receipt(cand_path, digest)
        if receipt:
            by_recipe.setdefault(receipt['recipe_sha256'], []).append((cand_path, digest, receipt))
    return by_recipe


def _recover_disk_candidates(
    root: Path,
    *,
    prompt: str,
    width: int,
    height: int,
    base_seed: int,
    stride: int,
    round_number: int,
    provider,
    disk_index: Mapping[str, list[tuple[Path, str, dict]]],
    assigned_paths: set[str],
    asset_path: str | None = None,
    scenes: Iterable[str] = (),
    rejection_history: _RejectionHistory | None = None,
) -> dict[int, tuple[Path, str, dict, int]]:
    """Recover valid on-disk candidate PNGs whose .flux.json receipt matches the asset recipe."""
    if not disk_index:
        return {}
    candidates_by_offset: dict[int, list[tuple[Path, str, dict, int]]] = {}
    for offset in range(stride):
        cand_seed = (base_seed + offset) % 2**63
        expected_recipe = provider.illustration_recipe_hash(prompt, width, height, cand_seed)
        matches: list[tuple[Path, str, dict, int]] = []
        for cand_path, digest, receipt in disk_index.get(expected_recipe, ()):
            rel = cand_path.relative_to(root).as_posix()
            if rel in assigned_paths:
                continue
            if (
                rejection_history is not None
                and asset_path is not None
                and rejection_history.is_candidate_rejected(
                    asset_path, scenes, cand_path=rel, cand_sha256=digest,
                )
            ):
                continue
            if not receipt_matches_provider(receipt, provider, expected_recipe):
                continue
            receipt_seed = receipt.get('seed')
            if isinstance(receipt_seed, int) and receipt_seed != cand_seed:
                continue
            if not _valid_illustration_png(cand_path, width, height):
                continue
            matches.append((cand_path, digest, receipt, cand_seed))
        if matches:
            candidates_by_offset[offset] = matches
    if not candidates_by_offset:
        return {}
    dir_counts: dict[Path, int] = {}
    for matches in candidates_by_offset.values():
        for cand_path, _, _, _ in matches:
            dir_counts[cand_path.parent] = dir_counts.get(cand_path.parent, 0) + 1
    preferred_round = f'round-{round_number}'
    recovered: dict[int, tuple[Path, str, dict, int]] = {}
    for offset, matches in sorted(candidates_by_offset.items()):
        recovered[offset] = max(
            matches,
            key=lambda item: (
                item[0].parent.name == preferred_round,
                dir_counts.get(item[0].parent, 0),
                item[0].stat().st_mtime_ns,
                item[0].as_posix(),
            ),
        )
    return recovered


def _candidate_row(
    root: Path,
    candidate: Path,
    *,
    seed: int,
    provider,
    generation_stamp: str | None,
    replacement_sha: str | None = None,
    digest: str | None = None,
    receipt: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    file_digest = digest or sha256_file(candidate)
    row: dict[str, Any] = {
        'path': candidate.relative_to(root).as_posix(),
        'sha256': file_digest,
        'seed': seed,
    }
    if replacement_sha:
        row['ticket_replacement'] = True
    elif generation_stamp is not None or receipt:
        active_receipt = dict(receipt) if receipt is not None else read_receipt(candidate, file_digest)
        if generation_stamp is not None or active_receipt.get('model_id'):
            row['model_id'] = active_receipt.get('model_id', provider.MODEL_ID)
        if active_receipt.get('provider'):
            row['provider'] = active_receipt['provider']
    return row


def _enrich_invalid_illustration_incident(
    root: Path,
    asset: Mapping[str, Any],
    incident: incidents.Incident,
) -> incidents.Incident:
    scenes = list(asset.get('scenes') or ())
    asset_path = str(asset.get('path') or '')
    target = incidents.Target(
        file=asset_path or 'assets/asset-manifest.yaml',
        scene=scenes[0] if len(scenes) == 1 else None,
    )
    details = {
        **(incident.details or {}),
        'asset': asset_path,
        'scenes': scenes,
        'missing': [asset_path] if asset_path else [],
        'prompt': asset.get('prompt', ''),
    }
    scene_label = ', '.join(scenes) if scenes else 'chưa rõ cảnh'
    return replace(
        incident,
        revision=incident.revision or root.name,
        target=target,
        klass='content_quality',
        message=f'Không tạo được ảnh hợp lệ cho {asset_path} (cảnh {scene_label}): {incident.message}',
        details=details,
    )


def _next_review_count(root: Path, prior: dict) -> int:
    prior_count = prior.get('review_count', 0) if isinstance(prior, dict) else 0
    if not isinstance(prior_count, int):
        prior_count = 0
    visual_dir = root / 'reviews/visual'
    highest_archived = 0
    if visual_dir.is_dir():
        for archive in visual_dir.glob('review-[0-9][0-9].yaml'):
            try:
                highest_archived = max(highest_archived, int(archive.stem.split('-', 1)[1]) + 1)
            except ValueError:
                continue
    return max(prior_count, highest_archived)


def queue_ticket_replacements(
    root: Path,
    replacements: dict[str, str | None],
    *,
    force: bool = False,
) -> None:
    """Queue replacement PNGs for ticket-covered assets and preserve SHA-addressed backups."""
    for asset_path, sha in replacements.items():
        if isinstance(sha, str) and _HEX_SHA256.fullmatch(sha):
            official = _safe_path(root, asset_path)
            if official.is_file() and sha256_file(official) == sha:
                store_ticket_replacement_png(root, official, sha)
    index = _safe_path(root, CANDIDATES)
    if not index.is_file():
        return
    prior_index_sha = sha256_file(index)
    prior = read_yaml(index)
    updated = False
    invalidate_sheet = False
    for asset in prior['assets']:
        if asset.get('locked') or asset['path'] not in replacements:
            continue
        if not force and not asset.get('needs_asset'):
            continue
        sha = replacements[asset['path']]
        asset['ticket_replacement_sha256'] = sha
        if force:
            cands = asset.get('candidates') or []
            if (sha is None or asset.get('needs_asset') or asset.get('selected') or asset.get('fallback')
                    or [c.get('sha256') for c in cands if isinstance(c, dict)] != [sha]):
                asset['candidates'] = []
                asset['selected'] = None
                asset['fallback'] = None
                asset['round'] = max(int(asset.get('round', 0)), MAX_REGENERATIONS)
                for key in ('needs_asset', 'exhausted_review_count', 'fallback_reason', 'product_visual_request'):
                    asset.pop(key, None)
                invalidate_sheet = True
        updated = True
    if invalidate_sheet:
        if _carryover_unprocessed_report_selections(
            root,
            prior,
            prior['assets'],
            prior_index_sha=prior_index_sha,
            skip_paths=set(replacements),
        ):
            _sync_selected_official_pngs(root, prior['assets'])
        for key in ('contact_sheet', 'contact_sheets', 'review_sha256', 'stale_review_count'):
            prior.pop(key, None)
        if (root / REPORT).is_file():
            old = root / REPORT
            (root / 'reviews/visual').mkdir(parents=True, exist_ok=True)
            _replace_atomic_with_retry(old, root / 'reviews/visual' / f'stale-review-{sha256_file(old)}.yaml')
    if updated:
        write_yaml_atomic(index, prior)


def allowed_unreferenced_assets(root: Path) -> set[str]:
    """Return normalized POSIX paths for retired/exhausted illustrations allowed to be unreferenced."""
    allowed: set[str] = set()
    candidates_path = root / CANDIDATES
    if candidates_path.is_file():
        try:
            data = read_yaml(candidates_path)
            if isinstance(data, dict):
                for asset in data.get('assets') or ():
                    if (
                        isinstance(asset, dict)
                        and asset.get('needs_asset') is True
                        and isinstance(asset.get('path'), str)
                        and asset['path'].strip()
                    ):
                        allowed.add(PurePosixPath(asset['path']).as_posix())
                for rel in data.get('retired_needs_assets') or ():
                    if isinstance(rel, str) and rel.strip():
                        allowed.add(PurePosixPath(rel).as_posix())
        except (OSError, TypeError, ValueError, yaml.YAMLError):
            pass
    retired_path = root / RETIRED_NEEDS_ASSETS
    if retired_path.is_file():
        try:
            retired_data = read_yaml(retired_path)
            if isinstance(retired_data, dict):
                for rel in retired_data.get('assets') or ():
                    if isinstance(rel, str) and rel.strip():
                        allowed.add(PurePosixPath(rel).as_posix())
        except (OSError, TypeError, ValueError, yaml.YAMLError):
            pass
    return allowed


def _sync_retired_needs_assets(
    root: Path,
    *,
    retired: Iterable[str],
    referenced: set[str],
) -> None:
    """Persist retired needs_asset paths and drop any that were re-referenced."""
    retired_path = root / RETIRED_NEEDS_ASSETS
    existing: set[str] = set()
    if retired_path.is_file():
        try:
            data = read_yaml(retired_path)
        except (OSError, TypeError, ValueError, yaml.YAMLError):
            data = {}
        if isinstance(data, dict):
            existing = {
                PurePosixPath(rel).as_posix()
                for rel in (data.get('assets') or ())
                if isinstance(rel, str) and rel.strip()
            }
    normalized_retired = {
        PurePosixPath(rel).as_posix()
        for rel in retired
        if isinstance(rel, str) and rel.strip()
    }
    updated = (existing | normalized_retired) - referenced
    if updated:
        write_yaml_atomic(retired_path, {'assets': sorted(updated)})
    else:
        retired_path.unlink(missing_ok=True)


def manifest_for_storyboard(root: Path, board: Storyboard, manifest: AssetManifest) -> AssetManifest:
    """Return an in-memory manifest excluding unreferenced retired/needs_asset decorative illustrations."""
    referenced = {PurePosixPath(ref.path).as_posix() for scene in board.scenes for ref in scene.visual_assets}
    allowed = allowed_unreferenced_assets(root)
    if not allowed:
        return manifest
    filtered = tuple(
        a
        for a in manifest.assets
        if not (
            PurePosixPath(a.path).as_posix() not in referenced
            and PurePosixPath(a.path).as_posix() in allowed
            and not a.semantic
            and a.storyboard_role != 'brand'
            and a.kind is AssetKind.ILLUSTRATION
        )
    )
    if len(filtered) == len(manifest.assets):
        return manifest
    return manifest.model_copy(update={'assets': filtered})


def _advance_past_rejected_recipes(
    asset: dict[str, Any],
    *,
    width: int,
    height: int,
    count: int,
    stride: int,
    provider,
    rejection_history: _RejectionHistory,
) -> int:
    """Advance ``asset['round']`` if the current-provider recipe at ``base_seed`` was already rejected."""
    while asset['round'] < MAX_REGENERATIONS:
        base_seed = (asset['seed'] + asset['round'] * stride) % 2**63
        if not any(
            rejection_history.is_recipe_rejected(
                asset['path'],
                asset['scenes'],
                provider.illustration_recipe_hash(
                    asset['prompt'], width, height, (base_seed + offset) % 2**63,
                ),
            )
            for offset in range(count)
        ):
            return base_seed
        asset['round'] += 1
    return (asset['seed'] + asset['round'] * stride) % 2**63


def _refresh_rejected_and_legacy_candidates(
    root: Path,
    data: dict[str, Any],
    *,
    by_path: Mapping[str, AssetRecord],
    width: int,
    height: int,
    provider,
    generation_stamp: str | None,
    rejection_history: _RejectionHistory,
    source_retries: Mapping[str, str],
) -> tuple[bool, dict[str, list[str]], dict[str, list[tuple[Path, str, dict]]] | None]:
    """Never keep rejected candidates; upgrade rejected/legacy unselected assets from disk with 0 draws."""
    assets = data.get('assets') or ()
    assigned_paths = {
        c['path']
        for item in assets
        for c in item.get('candidates', ())
        if isinstance(c, Mapping) and isinstance(c.get('path'), str)
    }
    disk_index: dict[str, list[tuple[Path, str, dict]]] | None = None
    replaced_from_disk: dict[str, list[str]] = {}
    changed_any = False

    for asset in assets:
        asset_path = asset['path']
        record = by_path[asset_path]
        if (
            record.sha256 is not None
            or asset.get('locked')
            or asset.get('fallback')
            or asset.get('needs_asset')
            or 'ticket_replacement_sha256' in asset
        ):
            continue
        cands = asset.get('candidates') or []
        if not cands or any(isinstance(c, Mapping) and c.get('ticket_replacement') for c in cands):
            continue
        selected = asset.get('selected')
        if selected:
            sel_row = next((c for c in cands if c.get('path') == selected), None)
            if sel_row is None or not rejection_history.is_candidate_rejected(
                asset_path,
                asset['scenes'],
                cand_path=sel_row.get('path'),
                cand_sha256=sel_row.get('sha256'),
            ):
                # Approved candidates (including approved legacy FLUX, 3D.61) are preserved.
                continue
            asset['selected'] = None
            changed_any = True

        kept_cands = [
            c for c in cands
            if not rejection_history.is_candidate_rejected(
                asset_path,
                asset['scenes'],
                cand_path=c.get('path'),
                cand_sha256=c.get('sha256'),
            )
        ]
        had_rejected = len(kept_cands) < len(cands)
        all_legacy_unmatched = bool(kept_cands) and not any(
            _candidate_has_current_receipt(
                root,
                c,
                prompt=asset['prompt'],
                width=width,
                height=height,
                provider=provider,
            )
            for c in kept_cands
        )
        if not had_rejected and not all_legacy_unmatched:
            continue

        count = 1 if asset_path in source_retries else candidate_count_for(provider)
        stride = max(3, count)
        base_seed = (asset['seed'] + asset['round'] * stride) % 2**63
        if disk_index is None:
            disk_index = _disk_receipt_index(root)
        recovered = _recover_disk_candidates(
            root,
            prompt=asset['prompt'],
            width=width,
            height=height,
            base_seed=base_seed,
            stride=stride,
            round_number=asset['round'],
            provider=provider,
            disk_index=disk_index,
            assigned_paths=assigned_paths,
            asset_path=asset_path,
            scenes=asset['scenes'],
            rejection_history=rejection_history,
        )
        if len(recovered) >= count:
            new_cands = [
                _candidate_row(
                    root,
                    cand_path,
                    seed=cand_seed,
                    provider=provider,
                    generation_stamp=generation_stamp,
                    digest=digest,
                    receipt=receipt,
                )
                for _, (cand_path, digest, receipt, cand_seed) in sorted(recovered.items())
            ]
            for old in cands:
                assigned_paths.discard(old['path'])
            asset['candidates'] = new_cands
            assigned_paths.update(c['path'] for c in new_cands)
            replaced_from_disk[asset_path] = [c['sha256'] for c in new_cands]
            changed_any = True
        elif had_rejected:
            for old in cands:
                if old not in kept_cands:
                    assigned_paths.discard(old['path'])
            if kept_cands and not all_legacy_unmatched:
                asset['candidates'] = kept_cands
            else:
                for old in kept_cands:
                    assigned_paths.discard(old['path'])
                asset['candidates'] = []
                _advance_past_rejected_recipes(
                    asset,
                    width=width,
                    height=height,
                    count=count,
                    stride=stride,
                    provider=provider,
                    rejection_history=rejection_history,
                )
            changed_any = True
    return changed_any, replaced_from_disk, disk_index


def ensure_candidates(
    root: Path,
    board: Storyboard,
    manifest: AssetManifest,
    *,
    generate=None,
    provider=None,
    archived_prior: Mapping[str, Any] | None = None,
) -> dict:
    spec = FORMAT_SPECS[board.format_profile]
    referenced = {PurePosixPath(ref.path).as_posix() for scene in board.scenes for ref in scene.visual_assets}
    assets = [a for a in manifest.assets if a.kind is AssetKind.ILLUSTRATION and a.path in referenced]
    path = root / CANDIDATES
    prior_exists = path.is_file()
    prior = read_yaml(path) if prior_exists else (dict(archived_prior) if isinstance(archived_prior, Mapping) else {})
    newly_retired = [
        PurePosixPath(asset['path']).as_posix()
        for asset in (prior.get('assets') or ())
        if isinstance(asset, dict)
        and asset.get('needs_asset')
        and isinstance(asset.get('path'), str)
        and PurePosixPath(asset['path']).as_posix() not in referenced
    ]
    if newly_retired or (root / RETIRED_NEEDS_ASSETS).is_file():
        _sync_retired_needs_assets(root, retired=newly_retired, referenced=referenced)
    if not assets:
        if any(isinstance(asset, dict) and asset.get('needs_asset') for asset in (prior.get('assets') or ())):
            # The last exhausted recipe was replaced. Keep the archived review rounds.
            (root / REPORT).unlink(missing_ok=True)
            path.unlink(missing_ok=True)
        return {}
    provider = provider or select_provider()
    generation_stamp = candidate_generation_stamp(provider)
    locked_sources = restore_locked_illustrations(root, board, manifest)
    by_path = {a.path: a for a in assets}
    locked_hashes = {a.sha256 for a in assets if a.sha256 is not None}
    recipes = _illustrated_recipes_hash(board, assets, spec.width, spec.height)
    prior_assets = [dict(a) for a in prior.get('assets', []) if isinstance(a, dict)] if isinstance(prior, dict) else []
    prior_index_sha = _prior_index_sha256(root, prior, prior_exists=prior_exists) if isinstance(prior, dict) and prior else None
    prior_by_path = {a['path']: a for a in prior_assets if 'path' in a}
    ticket_replacements = {a['path']: a['ticket_replacement_sha256'] for a in prior_assets
                           if 'ticket_replacement_sha256' in a}
    accepted_replacements = {
        path for path, row in prior_by_path.items()
        if any(candidate.get('ticket_replacement') for candidate in row.get('candidates', ()))
    }
    unmaterialized_replacements = (
        has_unmaterialized_ticket_replacement(root, prior) if ticket_replacements else False
    )
    provider_changed = prior.get('generation_sha256') != generation_stamp
    source_retries = {
        name: source for name, source in exhausted_source_retries(root, prior, provider).items()
        if name in by_path and by_path[name].sha256 is None
    }
    pending_source_changed = candidate_generation_changed(
        prior, generation_stamp, {a.path for a in assets if a.sha256 is None},
    )
    recipes_changed = (
        not prior_exists or prior.get('recipes_sha256') != recipes or pending_source_changed
        or unmaterialized_replacements or bool(source_retries)
    )
    if recipes_changed:
        _carryover_unprocessed_report_selections(
            root,
            prior,
            prior_assets,
            prior_index_sha=prior_index_sha,
        )
        prior_by_path = {a['path']: a for a in prior_assets if 'path' in a}
        new_shot_paths = {
            rel for scene in board.scenes for shot in scene.shots for rel in shot.asset_paths
        } & (by_path.keys() - prior_by_path.keys())
        keep_selection = bool(new_shot_paths and prior.get('review_sha256') and review_complete(root))
        new_assets: list[dict] = []
        for a in assets:
            assert a.prompt is not None and a.seed is not None
            scene_ids = [
                s.id for s in board.scenes
                if any(PurePosixPath(r.path).as_posix() == a.path for r in s.visual_assets)
            ]
            scene_sig = _asset_scene_signature(board, a.path)
            scene_content_sig = _asset_scene_content_signature(board, a.path)
            if a.sha256 is not None:
                cands, selected = _locked_candidate_entries(
                    root,
                    matched=locked_sources[a.path],
                    locked_sha256=a.sha256,
                    seed=a.seed,
                    width=spec.width,
                    height=spec.height,
                    prior_assets=prior_assets,
                )
                new_assets.append({
                    'path': a.path,
                    'prompt': a.prompt,
                    'recipe_prompt': a.prompt,
                    'seed': a.seed,
                    'width': spec.width,
                    'height': spec.height,
                    'round': 0,
                    'scenes': scene_ids,
                    'scene_signature': scene_sig,
                    'scene_content_signature': scene_content_sig,
                    'candidates': cands,
                    'selected': selected,
                    'fallback': None,
                    'locked': True,
                })
                continue
            keep_replacement = a.path in ticket_replacements or a.path in accepted_replacements
            previous = prior_by_path.get(a.path, {})
            same_recipe = (
                previous.get('recipe_prompt', previous.get('prompt')) == a.prompt
                and (previous.get('width'), previous.get('height'), previous.get('seed'))
                == (spec.width, spec.height, a.seed)
            )
            if a.path in source_retries:
                entry = {
                    **previous,
                    'prompt': previous['prompt'] if same_recipe else a.prompt,
                    'recipe_prompt': a.prompt, 'seed': a.seed,
                    'width': spec.width, 'height': spec.height,
                    'scenes': scene_ids, 'scene_signature': scene_sig,
                    'scene_content_signature': scene_content_sig,
                    'round': MAX_REGENERATIONS, 'candidates': [], 'selected': None, 'fallback': None,
                    'source_retry': source_retries[a.path],
                }
                entry.pop('needs_asset', None)
                entry.pop('exhausted_review_count', None)
                new_assets.append(entry)
                continue
            if (previous.get('needs_asset') and not keep_replacement and same_recipe
                    and previous.get('scenes') == scene_ids):
                new_assets.append({
                    **previous,
                    'scene_signature': scene_sig,
                    'scene_content_signature': scene_content_sig,
                })
                continue
            if (
                provider_changed and previous and not previous.get('candidates')
                and not (previous.get('fallback') or previous.get('needs_asset'))
                and _same_scene_signature(previous, scene_sig=scene_sig, scene_content_sig=scene_content_sig)
                and previous.get('recipe_prompt', previous.get('prompt')) == a.prompt
                and (previous.get('width'), previous.get('height'), previous.get('seed')) == (spec.width, spec.height, a.seed)
            ):
                new_assets.append({**previous, 'scene_signature': scene_sig, 'scene_content_signature': scene_content_sig})
                continue
            reused = _reusable_unlocked_asset(
                root,
                record=a,
                scene_ids=scene_ids,
                scene_sig=scene_sig,
                scene_content_sig=scene_content_sig,
                width=spec.width,
                height=spec.height,
                prior_assets=prior_assets,
                keep_selection=keep_selection,
            )
            if reused is not None:
                if provider_changed and prior.get('generation_sha256') is None and not keep_replacement:
                    for candidate in reused['candidates']:
                        candidate.setdefault('model_id', flux.MODEL_ID)
                new_assets.append(reused)
            else:
                rep_sha = ticket_replacements.get(a.path)
                has_rep_sha = isinstance(rep_sha, str) and bool(_HEX_SHA256.fullmatch(rep_sha))
                prev_round = int(prior_by_path.get(a.path, {}).get('round', 0))
                entry = {
                    'path': a.path,
                    'prompt': a.prompt,
                    'recipe_prompt': a.prompt,
                    'seed': a.seed,
                    'width': spec.width,
                    'height': spec.height,
                    'round': max(prev_round, MAX_REGENERATIONS) if has_rep_sha else 0,
                    'scenes': scene_ids,
                    'scene_signature': scene_sig,
                    'scene_content_signature': scene_content_sig,
                    'candidates': [],
                    'selected': None,
                    'fallback': None,
                }
                if has_rep_sha:
                    entry['ticket_replacement_sha256'] = rep_sha
                if 'source_retry' in previous:
                    entry['source_retry'] = previous['source_retry']
                new_assets.append(entry)
        data = {
            'recipes_sha256': recipes,
            'review_count': _next_review_count(root, prior),
            'assets': new_assets,
        }
        if generation_stamp is not None:
            data['generation_sha256'] = generation_stamp
    else:
        data = prior
        for asset in data.get('assets', ()):
            rep_sha = asset.get('ticket_replacement_sha256')
            cands = asset.get('candidates') or []
            if (isinstance(rep_sha, str) and _HEX_SHA256.fullmatch(rep_sha)
                    and len(cands) == 1 and cands[0].get('sha256') == rep_sha):
                cand_path = _safe_path(root, cands[0]['path'])
                if not cand_path.is_file() or sha256_file(cand_path) != rep_sha:
                    src = _resolve_ticket_replacement_source(root, asset['path'], rep_sha, spec.width, spec.height)
                    if src is not None:
                        _copy_file_atomic(src, cand_path)
        _check_candidates(root, {'assets': [row for row in data['assets'] if not row.get('needs_asset')]})
    report_file = root / REPORT
    pending_report = (
        unprocessed_report(root, data)
        if not recipes_changed and not any(asset.get('needs_asset') for asset in data['assets'])
        else None
    )
    pending_report_recorded = (
        pending_report is not None and _report_already_recorded_in_budget(root, pending_report)
    )
    known_indexes = _known_candidate_indexes(root, data, prior, archived_prior)
    exclude_for_precheck = (
        pending_report
        if (
            pending_report is not None
            and not pending_report_recorded
            and _report_matches_index(root, pending_report)
        )
        else None
    )
    rejection_history = _load_rejection_history(
        root,
        known_indexes=known_indexes,
        exclude_report=exclude_for_precheck,
    )
    refreshed_candidates, replaced_from_disk, disk_index = _refresh_rejected_and_legacy_candidates(
        root,
        data,
        by_path=by_path,
        width=spec.width,
        height=spec.height,
        provider=provider,
        generation_stamp=generation_stamp,
        rejection_history=rejection_history,
        source_retries=source_retries,
    )
    archived_review = False
    if refreshed_candidates:
        if not recipes_changed:
            _carryover_unprocessed_report_selections(
                root,
                prior,
                data['assets'],
                prior_index_sha=prior_index_sha,
                known_indexes=known_indexes,
            )
        data.pop('contact_sheet', None)
        data.pop('contact_sheets', None)
        data.pop('review_sha256', None)
        data.pop('stale_review_count', None)
        _archive_changed_review(root)
        archived_review = True
    elif not recipes_changed and not any(asset.get('needs_asset') for asset in data['assets']):
        submitted = pending_report
        if (
            submitted is not None
            and not has_current_contact_sheet(root, data)
        ):
            (root / 'reviews/visual').mkdir(parents=True, exist_ok=True)
            _replace_atomic_with_retry(
                submitted,
                root / 'reviews/visual' / f'premature-review-{sha256_file(submitted)}.yaml',
            )
        if (not data.get('stale_review_count') and report_file.is_file()
                and data.get('review_sha256') == sha256_file(report_file)):
            mismatches = _report_selection_mismatches(data, read_yaml(report_file))
            if mismatches:
                _archive_stale_selection(root, data, mismatches)
        _consume_report(root, data, board, rejection_history=rejection_history)
    exhausted = [asset for asset in data['assets'] if asset.get('needs_asset')]
    if exhausted and not source_retries:
        for asset in exhausted:
            asset.setdefault('exhausted_review_count', data['review_count'])
        if recipes_changed:
            for asset in data['assets']:
                if (asset['path'] in ticket_replacements
                        and not asset.get('locked')
                        and not asset.get('needs_asset')):
                    asset.setdefault('ticket_replacement_sha256', ticket_replacements[asset['path']])
        if recipes_changed and not archived_review:
            _archive_changed_review(root)
        if not prior_exists or read_yaml(path) != data:
            write_yaml_atomic(path, data)
        _raise_exhausted(root, exhausted)
    if not prior_exists and all(a.sha256 is not None for a in assets):
        return data
    assigned_paths = {
        c['path'] for item in data['assets'] for c in item.get('candidates', []) if isinstance(c, dict) and 'path' in c
    }
    claimed_paths = set(assigned_paths)
    if ticket_replacements or any('ticket_replacement_sha256' in item for item in data['assets']):
        # Keep old candidate images available to the archived rejection reports.
        claimed_paths.update(
            p.relative_to(root).as_posix()
            for p in (root / 'reviews/visual').glob('asset-*/round-*/candidate-*.png')
        )
    if provider_changed or source_retries:
        prior_cand_paths = {c['path'] for item in prior_assets for c in item.get('candidates', ())}
        claimed_paths.update(prior_cand_paths)
        if source_retries:
            assigned_paths.update(prior_cand_paths)
    numbered_assets = list(enumerate(data['assets']))
    if source_retries:
        numbered_assets.sort(key=lambda item: item[1]['path'] not in source_retries)
    for number, asset in numbered_assets:
        record = by_path[asset['path']]
        if record.sha256 is not None or asset.get('needs_asset'):
            # Locked files are restored above; exhausted rows still require a separate replacement.
            continue
        replacement_sha = asset.get('ticket_replacement_sha256')
        if not asset['candidates']:
            count = 1 if asset['path'] in source_retries else candidate_count_for(provider)
            stride = max(3, count)
            base_seed = (asset['seed'] + asset['round'] * stride) % 2**63
            candidates: list[dict[str, Any]] = []
            if isinstance(replacement_sha, str) and _HEX_SHA256.fullmatch(replacement_sha):
                out_dir = _candidate_out_dir(
                    root,
                    number=number,
                    round_number=asset['round'],
                    claimed_paths=claimed_paths,
                    locked_hashes=locked_hashes,
                )
                source = _resolve_ticket_replacement_source(
                    root, record.path, replacement_sha, spec.width, spec.height,
                )
                if source is None:
                    raise ValueError(
                        f'Missing valid ticket replacement PNG ({replacement_sha}) for {record.path}'
                    )
                candidate = out_dir / 'candidate-1.png'
                _copy_file_atomic(source, candidate)
                candidates = [
                    _candidate_row(
                        root, candidate, seed=base_seed, provider=provider,
                        generation_stamp=generation_stamp, replacement_sha=replacement_sha,
                    )
                ]
            else:
                if disk_index is None:
                    disk_index = _disk_receipt_index(root)
                recovered = _recover_disk_candidates(
                    root,
                    prompt=asset['prompt'],
                    width=spec.width,
                    height=spec.height,
                    base_seed=base_seed,
                    stride=stride,
                    round_number=asset['round'],
                    provider=provider,
                    disk_index=disk_index,
                    assigned_paths=assigned_paths,
                    asset_path=asset['path'],
                    scenes=asset['scenes'],
                    rejection_history=rejection_history,
                )
                if len(recovered) < count:
                    prev_round = asset['round']
                    base_seed = _advance_past_rejected_recipes(
                        asset,
                        width=spec.width,
                        height=spec.height,
                        count=count,
                        stride=stride,
                        provider=provider,
                        rejection_history=rejection_history,
                    )
                    if asset['round'] != prev_round:
                        recovered = _recover_disk_candidates(
                            root,
                            prompt=asset['prompt'],
                            width=spec.width,
                            height=spec.height,
                            base_seed=base_seed,
                            stride=stride,
                            round_number=asset['round'],
                            provider=provider,
                            disk_index=disk_index,
                            assigned_paths=assigned_paths,
                            asset_path=asset['path'],
                            scenes=asset['scenes'],
                            rejection_history=rejection_history,
                        )
                try:
                    if len(recovered) >= count:
                        candidates = [
                            _candidate_row(
                                root, cand_path, seed=cand_seed, provider=provider,
                                generation_stamp=generation_stamp, digest=digest, receipt=receipt,
                            )
                            for _, (cand_path, digest, receipt, cand_seed) in sorted(recovered.items())
                        ]
                    elif recovered:
                        missing_offsets = [i for i in range(count) if i not in recovered]
                        shared_dirs = {item[0].parent for item in recovered.values()}
                        shared_dir = next(iter(shared_dirs)) if len(shared_dirs) == 1 else None
                        if shared_dir is not None and all(
                            not (shared_dir / f'candidate-{i + 1}.png').exists()
                            and not (shared_dir / f'candidate-{i + 1}.png').is_symlink()
                            and (shared_dir / f'candidate-{i + 1}.png').relative_to(root).as_posix() not in claimed_paths
                            for i in missing_offsets
                        ):
                            target_dir = shared_dir
                        else:
                            target_dir = _candidate_out_dir(
                                root,
                                number=number,
                                round_number=asset['round'],
                                claimed_paths=claimed_paths,
                                locked_hashes=locked_hashes,
                            )
                        generator = generate or provider.generate_illustration
                        by_offset: dict[int, dict[str, Any]] = {
                            offset: _candidate_row(
                                root, cand_path, seed=cand_seed, provider=provider,
                                generation_stamp=generation_stamp, digest=digest, receipt=receipt,
                            )
                            for offset, (cand_path, digest, receipt, cand_seed) in recovered.items()
                        }
                        for offset in missing_offsets:
                            cand_seed = (base_seed + offset) % 2**63
                            generated = generator(
                                asset['prompt'],
                                out=target_dir / f'candidate-{offset + 1}.png',
                                width=spec.width,
                                height=spec.height,
                                seed=cand_seed,
                            )
                            by_offset[offset] = _candidate_row(
                                root, generated, seed=cand_seed, provider=provider,
                                generation_stamp=generation_stamp,
                            )
                        candidates = [by_offset[offset] for offset in sorted(by_offset)]
                    else:
                        out_dir = _candidate_out_dir(
                            root,
                            number=number,
                            round_number=asset['round'],
                            claimed_paths=claimed_paths,
                            locked_hashes=locked_hashes,
                        )
                        if asset['path'] in source_retries:
                            generator = generate or provider.generate_illustration
                            paths = (generator(
                                asset['prompt'], out=out_dir / 'candidate-1.png', width=spec.width, height=spec.height,
                                seed=base_seed,
                            ),)
                        else:
                            paths = provider.generate_candidates(
                                asset['prompt'],
                                out_dir=out_dir,
                                width=spec.width,
                                height=spec.height,
                                seed=base_seed,
                                generate=generate,
                                count=count,
                            )
                        candidates = [
                            _candidate_row(
                                root, candidate, seed=(base_seed + i) % 2**63, provider=provider,
                                generation_stamp=generation_stamp,
                            )
                            for i, candidate in enumerate(paths)
                        ]
                except incidents.IncidentError as error:
                    if error.incident.code == ILLUSTRATION_INVALID_CODE:
                        raise incidents.RuntimeIncidentError(
                            _enrich_invalid_illustration_incident(root, asset, error.incident)
                        ) from error
                    raise
            asset['candidates'] = candidates
            new_paths = [c['path'] for c in asset['candidates']]
            claimed_paths.update(new_paths)
            assigned_paths.update(new_paths)
            data.pop('contact_sheet', None)
            data.pop('contact_sheets', None)
            if recipes_changed and not archived_review:
                _archive_changed_review(root)
                archived_review = True
            write_yaml_atomic(path, data)
    for asset in data['assets']:
        if not (asset.get('locked') or asset.get('fallback') or asset.get('needs_asset')):
            source = _safe_path(root, asset.get('selected') or asset['candidates'][0]['path'])
            destination = _safe_path(root, asset['path'])
            if not destination.is_file() or sha256_file(destination) != sha256_file(source):
                _copy_file_atomic(source, destination)
    if recipes_changed and not archived_review:
        _archive_changed_review(root)
    if (source_retries and not exhausted and review_budget.enabled(root)
            and review_budget.review_budget_status(root, 'visual')['exhausted']):
        key = canonical_json_hash(source_retries)
        review_budget.grant_extra_round(
            root, 'visual', source='illustration_source_change',
            issue_key=key, grant_id=f'illustration_source_change:{key}',
        )
    if (replaced_from_disk and not exhausted and review_budget.enabled(root)
            and review_budget.review_budget_status(root, 'visual')['exhausted']):
        key = canonical_json_hash(replaced_from_disk)
        review_budget.grant_extra_round(
            root, 'visual',
            source=review_budget.DISK_REPLACEMENT_GRANT_SOURCE,
            issue_key=key,
            grant_id=f'{review_budget.DISK_REPLACEMENT_GRANT_SOURCE}:{key}',
        )
    if not path.is_file() or read_yaml(path) != data:
        write_yaml_atomic(path, data)
    if exhausted:
        _raise_exhausted(root, exhausted)
    return data


def _raise_exhausted(root: Path, exhausted: list[dict]) -> None:
    scenes = sorted({scene for asset in exhausted for scene in asset['scenes']})
    code = ('needs_new_visual.exhausted' if any(asset.get('product_visual_request') for asset in exhausted)
            else EXHAUSTED_CODE)
    raise incidents.IncidentError(incidents.Incident(
        revision=root.name, station='produce', code=code,
        target=incidents.Target(file='storyboard/storyboard.yaml', scene=scenes[0] if len(scenes) == 1 else None),
        input_hash='', klass='content_quality', message=f'{code}: {", ".join(scenes)}', evidence=(CANDIDATES,),
    ))


def _archive_changed_review(root: Path) -> None:
    old = root / REPORT
    if old.is_file():
        archive = root / 'reviews/visual' / f'stale-review-{sha256_file(old)}.yaml'
        archive.parent.mkdir(parents=True, exist_ok=True)
        _replace_atomic_with_retry(old, archive)


def exhausted_asset_evidence(root: Path) -> list[dict]:
    index = root / CANDIDATES
    if not index.is_file():
        return []
    evidence = []
    for asset in read_yaml(index)['assets']:
        if not asset.get('needs_asset'):
            continue
        count = asset['exhausted_review_count']
        rejections = []
        for number in range(max(0, count - asset['round'] - 1), count):
            archive = f'reviews/visual/review-{number:02d}.yaml'
            if not (root / archive).is_file():
                continue
            for row in read_yaml(root / archive)['scenes']:
                if row['scene'] in asset['scenes'] and row['decision'] == 'reject':
                    rejections.append({
                        'report': archive, 'scene': row['scene'], 'reason': row['reason'],
                        'layout_issues': row['layout_issues'], 'style_issues': row.get('style_issues', []),
                    })
        evidence.append({
            'asset': asset['path'], 'scenes': asset['scenes'], 'last_prompt': asset['prompt'],
            'rejections': rejections,
        })
    return evidence


def visual_identity(root: Path) -> dict:
    if (root / CANDIDATES).is_file():
        _check_candidates(root, read_yaml(root / CANDIDATES))
    return {relative: sha256_file(root / relative) for relative in (CANDIDATES, REPORT)
            if (root / relative).is_file()}


def apply_visual_fallbacks(root: Path, board: Storyboard) -> Storyboard:
    if not (root / CANDIDATES).is_file():
        return board
    fallback = {scene: _fallback_subject(board, a['scenes']) for a in read_yaml(root / CANDIDATES)['assets']
                if a.get('fallback') for scene in a['scenes']}
    if None in fallback.values():
        raise ValueError('Visual fallback requires a supported topic-specific SVG overview')
    return board.model_copy(update={'scenes': tuple(
        scene.model_copy(update={
            'visual': 'anatomy_animation', 'visual_assets': (),
            'anatomy': SceneAnatomy(subject=fallback[scene.id], state='normal', severity=0,
                                   motion='overview'),
            'beats': tuple(SceneBeat(at=frame / 30, start_frame=frame,
                                    focus=('foot' if fallback[scene.id] == 'gout_foot_overview' else 'fluid')
                                    if i % 2 == 0 else None)
                           for i, frame in enumerate(range(0, scene.duration_frames, 120))),
            'labels': (), 'annotations': (),
        }) if scene.id in fallback else scene for scene in board.scenes
    )})


def _run_contact_sheet_batch(
    video: Path,
    batch: list[int],
    pattern: Path,
    *,
    runner,
) -> list[Path]:
    expression = '+'.join(f'eq(n\\,{frame})' for frame in batch)
    expected_count = math.ceil(len(batch) / 25)
    try:
        result = run_with_deadline([
            'ffmpeg', '-hide_banner', '-loglevel', 'error', '-y', '-i', str(video),
            '-vf', f'select={expression},scale=384:-1,tile=5x5', '-vsync', 'vfr',
            '-frames:v', str(expected_count), str(pattern),
        ], timeout=CONTACT_SHEET_TIMEOUT, runner=runner, capture_output=True, text=True, check=False)
    except subprocess.TimeoutExpired as error:
        for partial in pattern.parent.glob(pattern.name.replace('%03d', '*')):
            partial.unlink(missing_ok=True)
        raise incidents.RuntimeIncidentError(incidents.Incident(
            '', 'produce', 'visual_review.contact_sheet_timeout',
            incidents.Target(file='renders/contact-sheet.png'), '', 'transient',
            f'Visual review contact sheet {timeout_diagnostic(error)}',
        )) from error
    paths = sorted(pattern.parent.glob(pattern.name.replace('%03d', '*')))
    if result.returncode or len(paths) != expected_count:
        klass = 'transient' if result.returncode in {3221225477, 3221226505, -1073741819, -1073740791} else 'code_defect'
        raise incidents.RuntimeIncidentError(incidents.Incident(
            '', 'produce', 'visual_review.contact_sheet_failed',
            incidents.Target(file='renders/contact-sheet.png'), '', klass,
            f'Visual review contact sheet failed: {result.stderr}',
            details={'returncode': result.returncode},
        ))
    return paths


def prepare_contact_sheet(root: Path, *, runner=None, final: bool = False) -> None:
    """FFmpeg samples each scene and beat; final sheets bind to the selected render."""
    runner = runner or subprocess.run
    index_path = root / CANDIDATES
    if not index_path.is_file():
        return
    rendered = json.loads((root / 'renders/render-input.json').read_text(encoding='utf-8'))
    frames = {0}
    for scene in rendered['scenes']:
        start, duration = scene['start_frame'], scene['duration_frames']
        frames.add(start + duration // 2)
        frames.update(start + min(duration-1, b['start_frame'] + round(.3*rendered['fps']))
                      for b in scene.get('beats', []) if b.get('start_frame') is not None)
    # A short opening illustration always receives its own frame, independent of duration.
    ordered = sorted(frames)
    prefix = 'final-contact-sheet' if final else 'contact-sheet'
    visual_dir = root / 'reviews/visual'
    visual_dir.mkdir(parents=True, exist_ok=True)
    for old in visual_dir.glob(f'{prefix}-*.jpg'):
        old.unlink()
    video = root / 'renders/video.mp4'
    # Keep every FFmpeg select expression <= 50 terms (exactly 2 5x5 sheets) to prevent
    # av_expr_parse recursion/memory failures on long videos.
    if len(ordered) <= _FFMPEG_SELECT_BATCH_SIZE:
        paths = _run_contact_sheet_batch(
            video, ordered, visual_dir / f'{prefix}-%03d.jpg', runner=runner,
        )
    else:
        paths = []
        sheet_index = 1
        with TemporaryDirectory(prefix=f'.{prefix}-', dir=visual_dir) as temp_dir:
            for batch_index, offset in enumerate(range(0, len(ordered), _FFMPEG_SELECT_BATCH_SIZE)):
                batch_dir = Path(temp_dir) / f'batch-{batch_index:03d}'
                batch_dir.mkdir(parents=True, exist_ok=True)
                batch_paths = _run_contact_sheet_batch(
                    video,
                    ordered[offset:offset + _FFMPEG_SELECT_BATCH_SIZE],
                    batch_dir / f'{prefix}-%03d.jpg',
                    runner=runner,
                )
                for batch_path in batch_paths:
                    destination = visual_dir / f'{prefix}-{sheet_index:03d}.jpg'
                    _replace_atomic_with_retry(batch_path, destination)
                    paths.append(destination)
                    sheet_index += 1
    sheets = [{'path': p.relative_to(root).as_posix(), 'sha256': sha256_file(p)} for p in paths]
    if final:
        from healthvideo.visuals.illustration_variants import CUTOUT_PREVIEW

        has_cutouts = any(
            isinstance(variant, dict) and variant.get('cutout')
            for variant in (rendered.get('illustration_variants') or {}).values()
        )
        preview = root / CUTOUT_PREVIEW
        if has_cutouts and preview.is_file():
            sheets.append({'path': CUTOUT_PREVIEW, 'sha256': sha256_file(preview)})
        write_yaml_atomic(root / 'reviews/visual/final-contact-sheets.yaml', {
            'render_sha256': sha256_file(root / 'renders/video.mp4'),
            'render_manifest_sha256': sha256_file(root / 'renders/render-manifest.json'),
            'sheets': sheets, 'sample_frames': sorted(frames),
        })
        return
    data = read_yaml(index_path)
    data['contact_sheet'] = sheets[0]
    data['contact_sheets'] = sheets
    data['sample_frames'] = sorted(frames)
    write_yaml_atomic(index_path, data)
