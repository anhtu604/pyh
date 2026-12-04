"""Tests for LIVE10 Requirement 1: allow unreferencing needs_asset illustrations without touching asset-manifest.yaml."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from PIL import Image

from healthvideo.assets import referenced_storyboard_assets
from healthvideo.domain.asset_manifest import AssetManifest, load_asset_manifest
from healthvideo.domain.gate_review import GateKind
from healthvideo.domain.project_v2 import ProjectManifestV2, WorkflowState
from healthvideo.domain.state_graph import TransitionContext, transition_v2
from healthvideo.domain.storyboard import Storyboard
from healthvideo.storage.files import (
    canonical_json_hash,
    read_yaml,
    sha256_file,
    write_yaml_atomic,
)
from healthvideo.workflows import product_review as pr
from healthvideo.workflows.gate_review import approve_gate, medical_reviewed_paths
from healthvideo.workflows.visual_review import (
    CANDIDATES,
    REPORT,
    RETIRED_NEEDS_ASSETS,
    allowed_unreferenced_assets,
    ensure_candidates,
    manifest_for_storyboard,
    review_complete,
    review_pending,
)
from tests.helpers import create_v2_project_fixture, write_critic_review_fixture


def _illustration_record(**changes: object) -> dict[str, object]:
    return {
        'path': 'assets/illustrations/park.png',
        'kind': 'illustration',
        'semantic': False,
        'source': 'generated:flux2-klein-4b',
        'license': 'Apache-2.0',
        'creator': 'FLUX.2 klein 4B',
        'revision': '001',
        'prompt': 'A park without lettering',
        'seed': 42,
        'storyboard_role': 'whiteboard',
        **changes,
    }


def _write_png(path: Path, *, width: int = 1280, height: int = 720, color: tuple[int, int, int] = (10, 20, 30)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new('RGB', (width, height), color).save(path)
    return path


def _setup_approved_project_with_illustration(
    tmp_path: Path,
    *,
    needs_asset: bool,
    extra_illustrations: list[dict] | None = None,
) -> tuple[Path, str]:
    project = create_v2_project_fixture(tmp_path / 'projects', state=WorkflowState.DRAFT_READY)
    rev = project / 'revisions/001'
    sb_path = rev / 'storyboard/storyboard.yaml'
    manifest_path = rev / 'assets/asset-manifest.yaml'

    sb = read_yaml(sb_path)
    whiteboard_scene = next(s for s in sb['scenes'] if s['visual'] == 'whiteboard')
    removed_path = 'assets/illustrations/exhausted.png'
    whiteboard_scene['visual_assets'] = [{'path': removed_path, 'role': 'whiteboard'}]
    write_yaml_atomic(sb_path, sb)

    manifest_data = read_yaml(manifest_path)
    manifest_data['assets'].append(
        _illustration_record(
            path=removed_path,
            prompt='decorative exhausted park bench',
            seed=11,
            storyboard_role='whiteboard',
        )
    )
    if extra_illustrations:
        manifest_data['assets'].extend(extra_illustrations)
    write_yaml_atomic(manifest_path, manifest_data)

    write_critic_review_fixture(project)
    project_data = read_yaml(project / 'project.yaml')
    manifest_v2 = ProjectManifestV2.model_validate(project_data)
    manifest_v2 = transition_v2(
        manifest_v2,
        WorkflowState.AWAITING_MEDICAL_REVIEW,
        TransitionContext(
            active_revision='001',
            current_input_hash=canonical_json_hash(read_yaml(rev / 'script/script.yaml')),
            validated_artifacts=frozenset(
                {'script/script.yaml', 'storyboard/storyboard.yaml', 'assets/asset-manifest.yaml'}
            ),
        ),
    )
    write_yaml_atomic(project / 'project.yaml', manifest_v2.model_dump(mode='json'))
    approve_gate(project, GateKind.MEDICAL, reviewer='BS An', now=datetime(2026, 11, 7, tzinfo=UTC))

    manifest_v2 = ProjectManifestV2.model_validate(read_yaml(project / 'project.yaml'))
    manifest_v2 = transition_v2(
        manifest_v2,
        WorkflowState.PRODUCTION_IN_PROGRESS,
        TransitionContext(
            active_revision='001',
            current_input_hash='1' * 64,
            validated_artifacts=frozenset({'reviews/medical-approval.yaml'}),
        ),
    )
    write_yaml_atomic(project / 'project.yaml', manifest_v2.model_dump(mode='json'))

    render_manifest = rev / pr.RENDER_MANIFEST
    render_manifest.parent.mkdir(parents=True, exist_ok=True)
    render_manifest.write_text(json.dumps({'version': 1}), encoding='utf-8')
    pr.hold(rev, '1' * 64)

    cand_img = _write_png(rev / 'reviews/visual/asset-00/round-0/candidate-1.png')
    write_yaml_atomic(
        rev / CANDIDATES,
        {
            'recipes_sha256': '0' * 64,
            'review_count': 1,
            'assets': [
                {
                    'path': removed_path,
                    'prompt': 'decorative exhausted park bench',
                    'recipe_prompt': 'decorative exhausted park bench',
                    'seed': 11,
                    'width': 1280,
                    'height': 720,
                    'round': 2,
                    'scenes': [whiteboard_scene['id']],
                    'scene_signature': 'sig',
                    'candidates': [{'path': 'reviews/visual/asset-00/round-0/candidate-1.png', 'sha256': sha256_file(cand_img), 'seed': 11}],
                    'selected': None if needs_asset else 'reviews/visual/asset-00/round-0/candidate-1.png',
                    'fallback': None,
                    **({'needs_asset': True, 'exhausted_review_count': 1} if needs_asset else {}),
                }
            ],
        },
    )
    return project, whiteboard_scene['id']


def test_check_repair_allows_orphaning_needs_asset_illustration_without_manifest_edit(tmp_path: Path) -> None:
    project, target_sid = _setup_approved_project_with_illustration(tmp_path, needs_asset=True)
    rev = project / 'revisions/001'
    manifest_path = rev / 'assets/asset-manifest.yaml'
    manifest_bytes_before = manifest_path.read_bytes()
    medical_hashes_before = medical_reviewed_paths(rev)

    scores = {**dict.fromkeys(pr.CRITERIA, 8), 'hinh_khop_loi': 5}
    write_yaml_atomic(
        rev / pr.REPORT,
        {
            'scores': scores,
            'summary': 'Nhận xét.',
            'issues': [
                {
                    'at': target_sid,
                    'criterion': 'hinh_khop_loi',
                    'problem': 'Hình minh họa không khớp lời.',
                    'fix': 'Gỡ hình minh họa ở cảnh này.',
                    'fixable': True,
                }
            ],
        },
    )
    pr.record_review(project, pr.render_hash(project))
    before = pr.repair_files(project)

    sb_path = rev / 'storyboard/storyboard.yaml'
    edited_sb = read_yaml(sb_path)
    for scene in edited_sb['scenes']:
        if scene['id'] == target_sid:
            scene['visual_assets'] = []
    write_yaml_atomic(sb_path, edited_sb)

    pr.check_repair(project, before)
    assert manifest_path.read_bytes() == manifest_bytes_before
    assert medical_reviewed_paths(rev) == medical_hashes_before


def test_check_repair_still_rejects_orphaning_normal_brand_and_semantic_assets(tmp_path: Path) -> None:
    # 1. Normal (non-needs_asset) illustration
    project, target_sid = _setup_approved_project_with_illustration(tmp_path, needs_asset=False)
    rev = project / 'revisions/001'
    write_yaml_atomic(
        rev / pr.REPORT,
        {
            'scores': {**dict.fromkeys(pr.CRITERIA, 8), 'nhip_dung': 5},
            'summary': 'Nhận xét.',
            'issues': [
                {
                    'at': target_sid,
                    'criterion': 'nhip_dung',
                    'problem': 'Cần chỉnh hình.',
                    'fix': 'Gỡ hình.',
                    'fixable': True,
                }
            ],
        },
    )
    pr.record_review(project, pr.render_hash(project))
    before = pr.repair_files(project)

    sb_path = rev / 'storyboard/storyboard.yaml'
    edited_sb = read_yaml(sb_path)
    for scene in edited_sb['scenes']:
        if scene['id'] == target_sid:
            scene['visual_assets'] = []
    write_yaml_atomic(sb_path, edited_sb)

    with pytest.raises(ValueError, match='visual asset is not referenced by storyboard: assets/illustrations/exhausted.png'):
        pr.check_repair(project, before)

    # 2. Brand asset and semantic asset cannot be bypassed even if listed in retired-needs-assets.yaml
    rev_brand_path = 'assets/test-logo.svg'
    write_yaml_atomic(rev / RETIRED_NEEDS_ASSETS, {'assets': [rev_brand_path]})
    sb_orig = Storyboard.model_validate(read_yaml(sb_path))
    manifest_obj = load_asset_manifest(rev / 'assets/asset-manifest.yaml')
    filtered = manifest_for_storyboard(rev, sb_orig, manifest_obj)
    assert any(a.path == rev_brand_path for a in filtered.assets)

    # Brand asset unreferenced in storyboard repair still fails
    write_yaml_atomic(sb_path, {**read_yaml(sb_path), 'scenes': [{**s, 'visual_assets': [{'path': 'assets/illustrations/exhausted.png', 'role': 'whiteboard'}]} if s['id'] == target_sid else s for s in read_yaml(sb_path)['scenes']]})
    brand_project, _ = _setup_approved_project_with_illustration(tmp_path / 'brand_case', needs_asset=False)
    brand_rev = brand_project / 'revisions/001'
    write_yaml_atomic(brand_rev / RETIRED_NEEDS_ASSETS, {'assets': ['assets/test-logo.svg', 'assets/evidence-r01.svg']})
    write_yaml_atomic(
        brand_rev / pr.REPORT,
        {
            'scores': {**dict.fromkeys(pr.CRITERIA, 8), 'mo_ket': 5},
            'summary': 'Nhận xét.',
            'issues': [
                {
                    'at': 'OUTRO',
                    'criterion': 'mo_ket',
                    'problem': 'Lỗi outro.',
                    'fix': 'Chỉnh outro.',
                    'fixable': True,
                }
            ],
        },
    )
    pr.record_review(brand_project, pr.render_hash(brand_project))
    before_brand = pr.repair_files(brand_project)
    brand_sb_path = brand_rev / 'storyboard/storyboard.yaml'
    brand_sb = read_yaml(brand_sb_path)
    for scene in brand_sb['scenes']:
        if scene['id'] == 'OUTRO':
            scene['visual_assets'] = []
    write_yaml_atomic(brand_sb_path, brand_sb)
    with pytest.raises(ValueError, match='visual asset is not referenced by storyboard: assets/test-logo.svg'):
        pr.check_repair(brand_project, before_brand)


def test_ensure_candidates_retires_all_unreferenced_needs_assets_without_flux(tmp_path: Path) -> None:
    board = Storyboard.model_validate({
        'title': 'Gout',
        'scenes': [
            {
                'id': 'S01',
                'start_frame': 0,
                'duration_frames': 90,
                'narration': 'Cơ chế minh họa.',
                'visual': 'whiteboard',
                'on_screen_text': 'Gout',
                'visual_assets': [],
            }
        ],
    })
    removed = 'assets/illustrations/park.png'
    manifest = AssetManifest.model_validate({'assets': [_illustration_record(path=removed, storyboard_role='whiteboard')]})
    cand_img = _write_png(tmp_path / 'reviews/visual/asset-00/round-2/candidate-1.png')
    write_yaml_atomic(
        tmp_path / CANDIDATES,
        {
            'recipes_sha256': 'a' * 64,
            'review_count': 3,
            'assets': [
                {
                    'path': removed,
                    'prompt': 'park bench',
                    'seed': 7,
                    'width': 1280,
                    'height': 720,
                    'round': 2,
                    'scenes': ['S01'],
                    'scene_signature': 'sig',
                    'candidates': [{'path': 'reviews/visual/asset-00/round-2/candidate-1.png', 'sha256': sha256_file(cand_img), 'seed': 7}],
                    'selected': None,
                    'fallback': None,
                    'needs_asset': True,
                    'exhausted_review_count': 3,
                }
            ],
        },
    )
    write_yaml_atomic(tmp_path / REPORT, {'candidate_index_sha256': 'x'})

    # Before ensure_candidates: referenced_storyboard_assets with manifest_for_storyboard succeeds
    referenced_storyboard_assets(tmp_path, board, manifest_for_storyboard(tmp_path, board, manifest))

    def fail_generate(*args, **kwargs):
        raise AssertionError('FLUX generate must not be called when all needs_asset illustrations are unreferenced')

    result = ensure_candidates(tmp_path, board, manifest, generate=fail_generate)
    assert result == {}
    assert not (tmp_path / CANDIDATES).exists()
    assert not (tmp_path / REPORT).exists()
    assert read_yaml(tmp_path / RETIRED_NEEDS_ASSETS) == {'assets': [removed]}
    assert allowed_unreferenced_assets(tmp_path) == {removed}
    assert review_complete(tmp_path) is True

    # After ensure_candidates: referenced_storyboard_assets with manifest_for_storyboard still succeeds
    referenced_storyboard_assets(tmp_path, board, manifest_for_storyboard(tmp_path, board, manifest))

    # Project-level review_pending is False
    project_dir = tmp_path / 'proj'
    project_dir.mkdir()
    write_yaml_atomic(project_dir / 'project.yaml', {
        'schema_version': '2.0',
        'slug': 'gout',
        'language': 'vi',
        'state': WorkflowState.PRODUCTION_IN_PROGRESS.value,
        'active_revision': '001',
        'artifact_hashes': {},
    })
    (project_dir / 'revisions/001').mkdir(parents=True)
    write_yaml_atomic(project_dir / 'revisions/001' / RETIRED_NEEDS_ASSETS, {'assets': [removed]})
    assert review_pending(project_dir) is False
    assert review_complete(project_dir / 'revisions/001') is True

    # Empty candidates.yaml assets list also counts as complete and not pending
    write_yaml_atomic(project_dir / 'revisions/001' / CANDIDATES, {'assets': []})
    assert review_pending(project_dir) is False
    assert review_complete(project_dir / 'revisions/001') is True


def test_ensure_candidates_partial_retirement_keeps_selected_and_retires_unreferenced(tmp_path: Path) -> None:
    kept = 'assets/illustrations/kept.png'
    retired = 'assets/illustrations/retired.png'
    board = Storyboard.model_validate({
        'title': 'Gout',
        'scenes': [
            {
                'id': 'S01',
                'start_frame': 0,
                'duration_frames': 90,
                'narration': 'Cảnh giữ lại hình A.',
                'visual': 'whiteboard',
                'on_screen_text': 'A',
                'visual_assets': [{'path': kept, 'role': 'whiteboard'}],
            },
            {
                'id': 'S02',
                'start_frame': 90,
                'duration_frames': 90,
                'narration': 'Cảnh đã gỡ hình B.',
                'visual': 'whiteboard',
                'on_screen_text': 'B',
                'visual_assets': [],
            },
        ],
    })
    manifest = AssetManifest.model_validate({
        'assets': [
            _illustration_record(path=kept, prompt='kept scene', seed=1, storyboard_role='whiteboard'),
            _illustration_record(path=retired, prompt='retired scene', seed=2, storyboard_role='whiteboard'),
        ]
    })

    from healthvideo.domain.format_profile import FORMAT_SPECS
    from healthvideo.workflows.visual_review import _asset_scene_signature

    spec = FORMAT_SPECS[board.format_profile]
    kept_cand = _write_png(
        tmp_path / 'reviews/visual/asset-00/round-0/candidate-1.png',
        width=spec.width,
        height=spec.height,
        color=(1, 2, 3),
    )
    retired_cand = _write_png(
        tmp_path / 'reviews/visual/asset-01/round-2/candidate-1.png',
        width=spec.width,
        height=spec.height,
        color=(4, 5, 6),
    )
    _write_png(tmp_path / kept, width=spec.width, height=spec.height, color=(1, 2, 3))

    write_yaml_atomic(
        tmp_path / CANDIDATES,
        {
            'recipes_sha256': 'old-hash',
            'review_count': 2,
            'assets': [
                {
                    'path': kept,
                    'prompt': 'kept scene',
                    'recipe_prompt': 'kept scene',
                    'seed': 1,
                    'width': spec.width,
                    'height': spec.height,
                    'round': 0,
                    'scenes': ['S01'],
                    'scene_signature': _asset_scene_signature(board, kept),
                    'candidates': [{'path': 'reviews/visual/asset-00/round-0/candidate-1.png', 'sha256': sha256_file(kept_cand), 'seed': 1}],
                    'selected': 'reviews/visual/asset-00/round-0/candidate-1.png',
                    'fallback': None,
                },
                {
                    'path': retired,
                    'prompt': 'retired scene',
                    'recipe_prompt': 'retired scene',
                    'seed': 2,
                    'width': spec.width,
                    'height': spec.height,
                    'round': 2,
                    'scenes': ['S02'],
                    'scene_signature': 'old-sig',
                    'candidates': [{'path': 'reviews/visual/asset-01/round-2/candidate-1.png', 'sha256': sha256_file(retired_cand), 'seed': 2}],
                    'selected': None,
                    'fallback': None,
                    'needs_asset': True,
                    'exhausted_review_count': 2,
                },
            ],
        },
    )

    def fail_generate(*args, **kwargs):
        raise AssertionError('FLUX generate must not be called for retired B or already-selected A')

    data = ensure_candidates(tmp_path, board, manifest, generate=fail_generate)
    assert read_yaml(tmp_path / RETIRED_NEEDS_ASSETS) == {'assets': [retired]}
    assert [a['path'] for a in data['assets']] == [kept]
    assert data['assets'][0]['selected'] == 'reviews/visual/asset-00/round-0/candidate-1.png'
    assert not any(a.get('needs_asset') for a in data['assets'])
    referenced_storyboard_assets(tmp_path, board, manifest_for_storyboard(tmp_path, board, manifest))


def test_allowed_unreferenced_assets_handles_missing_or_corrupt_files_and_rereference(tmp_path: Path) -> None:
    assert allowed_unreferenced_assets(tmp_path) == set()
    (tmp_path / 'reviews/visual').mkdir(parents=True)
    (tmp_path / CANDIDATES).write_text('::invalid yaml[', encoding='utf-8')
    (tmp_path / RETIRED_NEEDS_ASSETS).write_text('- list not dict\n', encoding='utf-8')
    assert allowed_unreferenced_assets(tmp_path) == set()

    # Re-referencing a retired asset clears it from retired-needs-assets.yaml
    re_ref = 'assets/illustrations/reref.png'
    write_yaml_atomic(tmp_path / RETIRED_NEEDS_ASSETS, {'assets': [re_ref]})
    (tmp_path / CANDIDATES).unlink()
    board = Storyboard.model_validate({
        'title': 'Gout',
        'scenes': [
            {
                'id': 'S01',
                'start_frame': 0,
                'duration_frames': 90,
                'narration': 'Cảnh dùng lại hình.',
                'visual': 'whiteboard',
                'on_screen_text': 'X',
                'visual_assets': [{'path': re_ref, 'role': 'whiteboard'}],
            }
        ],
    })
    manifest = AssetManifest.model_validate({'assets': [_illustration_record(path=re_ref, storyboard_role='whiteboard')]})
    ensure_candidates(tmp_path, board, manifest, generate=lambda p, *, out, width, height, seed: _write_png(out, width=width, height=height))
    assert not (tmp_path / RETIRED_NEEDS_ASSETS).exists()
