"""Cheap input checks before a paid agent invocation; no retry budget is consumed."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml

from healthvideo.domain.script import Script
from healthvideo.storage.files import read_yaml
from healthvideo.storage.project_layout import resolve_project_layout
from healthvideo.visuals.medanim_assets import (
    assert_safe_path,
    copy_used_assets,
    load_asset_catalog,
    verify_asset_file,
)
from healthvideo.workflows import expert
from healthvideo.workflows.adopt_r5 import r5_active

_PREFLIGHT_STEPS = frozenset({
    'draft',
    'script_review',
    'storyboard_design',
    'voice_prep',
    'shorts_plan',
})


@dataclass(frozen=True)
class StoryboardPreflightReport:
    """Structured preflight report with R5 stage target and verified asset IDs."""

    errors: tuple[str, ...]
    stage_target: Path | None
    catalog_path: Path | None
    catalog_present: bool
    staged_asset_ids: tuple[str, ...]
    library_asset_ids: tuple[str, ...]
    verified_asset_ids: tuple[str, ...]
    declared_asset_paths: tuple[str, ...] = ()
    r5_active: bool = False
    missing_paths: tuple[str, ...] = ()

    def summary(self) -> str:
        target = str(self.stage_target) if self.stage_target is not None else ''
        catalog = str(self.catalog_path) if self.catalog_path is not None else ''
        ids = ', '.join(self.verified_asset_ids) if self.verified_asset_ids else '(chưa có)'
        return (
            f'R5 stage_target={target}; catalog={catalog}; '
            f'verified_asset_ids=[{ids}]'
        )


def _validate_script(root: Path, errors: list[str], missing: list[str]) -> None:
    script_path = root / 'script/script.yaml'
    if not script_path.is_file():
        errors.append('Thiếu đầu vào script/script.yaml trong revision hiện hành.')
        missing.append('script/script.yaml')
        return
    try:
        script = Script.model_validate(read_yaml(script_path))
        if not script.lines or len({line.id for line in script.lines}) != len(script.lines):
            raise ValueError('Các dòng script phải có ID duy nhất và không rỗng.')
    except (OSError, ValueError, TypeError, yaml.YAMLError) as exc:
        errors.append(f'Đầu vào script/script.yaml không hợp lệ: {exc}')


def _scene_shot_asset_paths(scenes: object) -> list[tuple[str, str, str]]:
    declared: list[tuple[str, str, str]] = []
    if not isinstance(scenes, list):
        return declared
    for scene in scenes:
        if not isinstance(scene, dict):
            continue
        scene_id = str(scene.get('id') or '?')
        shots = scene.get('shots')
        if not isinstance(shots, list):
            continue
        for shot in shots:
            if not isinstance(shot, dict):
                continue
            shot_id = str(shot.get('id') or '?')
            paths = shot.get('asset_paths')
            if not isinstance(paths, list):
                continue
            for item in paths:
                if isinstance(item, str) and item.strip():
                    declared.append((scene_id, shot_id, item.strip()))
    return declared


def _declared_shot_asset_paths(root: Path) -> list[tuple[str, str, str]]:
    declared: list[tuple[str, str, str]] = []
    board_path = root / 'storyboard/storyboard.yaml'
    if board_path.is_file():
        try:
            board = read_yaml(board_path)
            if isinstance(board, dict):
                declared.extend(_scene_shot_asset_paths(board.get('scenes')))
        except (OSError, TypeError, ValueError, yaml.YAMLError):
            pass
    parts_dir = root / 'storyboard/parts'
    # After the medical gate storyboard.yaml is the only source; parts/ are stale drafts
    # (PYH-001 2026-12-12: 34/53 parts lagged post-gate repairs).
    if parts_dir.is_dir() and not (root / 'reviews/medical-approval.yaml').is_file():
        for part_file in sorted(parts_dir.glob('*.yaml')):
            try:
                part = read_yaml(part_file)
                if isinstance(part, dict):
                    declared.extend(_scene_shot_asset_paths([part]))
            except (OSError, TypeError, ValueError, yaml.YAMLError):
                continue
    return declared


def _verified_library_asset_ids(repo_root: Path | None) -> tuple[str, ...]:
    if repo_root is None:
        return ()
    lib_root = repo_root / 'library/medanim'
    if lib_root.is_symlink() or not lib_root.is_dir():
        return ()
    verified: list[str] = []
    for catalog_file in sorted(lib_root.glob('*/assets.yaml')):
        if catalog_file.is_symlink() or not catalog_file.is_file():
            continue
        try:
            assert_safe_path(catalog_file)
            records = load_asset_catalog(catalog_file)
        except (OSError, ValueError, TypeError, yaml.YAMLError):
            continue
        for record in records:
            try:
                verify_asset_file(record, catalog_file.parent)
            except (OSError, ValueError):
                continue
            if record.id not in verified:
                verified.append(record.id)
    return tuple(verified)


def preflight_report(
    step: str,
    project_dir: Path,
    *,
    repo_root: Path | None = None,
    allow_missing_storyboard: bool = False,
) -> StoryboardPreflightReport:
    """Run input preflight checks and return stage target + verified R5 asset IDs."""
    resolved_repo = repo_root if repo_root is not None else (
        project_dir.parents[1] if project_dir.parent.name == 'projects' else None
    )
    if step not in _PREFLIGHT_STEPS or not (project_dir / 'project.yaml').is_file():
        return StoryboardPreflightReport(
            errors=(),
            stage_target=None,
            catalog_path=None,
            catalog_present=False,
            staged_asset_ids=(),
            library_asset_ids=(),
            verified_asset_ids=(),
        )
    errors: list[str] = []
    missing: list[str] = []
    stage_target: Path | None = None
    catalog: Path | None = None
    catalog_present = False
    staged_ids: list[str] = []
    library_ids: tuple[str, ...] = ()
    declared_paths: tuple[str, ...] = ()
    is_r5 = False
    try:
        root = resolve_project_layout(project_dir).artifact_root
        stage_target = root / 'assets/r5'
        catalog = stage_target / 'catalog.yaml'
        catalog_present = catalog.is_file()
        is_r5 = r5_active(root)
        if step == 'draft':
            if not (root / expert.EXPERT_BRIEF).is_file():
                errors.append(f'Thiếu đầu vào {expert.EXPERT_BRIEF} trong revision hiện hành.')
                missing.append(expert.EXPERT_BRIEF)
            if not (root / 'evidence/ledger.yaml').is_file():
                errors.append('Thiếu đầu vào evidence/ledger.yaml trong revision hiện hành.')
                missing.append('evidence/ledger.yaml')
            return StoryboardPreflightReport(
                errors=tuple(errors),
                stage_target=stage_target,
                catalog_path=catalog,
                catalog_present=catalog_present,
                staged_asset_ids=(),
                library_asset_ids=(),
                verified_asset_ids=(),
                r5_active=is_r5,
                missing_paths=tuple(missing),
            )
        if step == 'script_review':
            _validate_script(root, errors, missing)
            return StoryboardPreflightReport(
                errors=tuple(errors),
                stage_target=stage_target,
                catalog_path=catalog,
                catalog_present=catalog_present,
                staged_asset_ids=(),
                library_asset_ids=(),
                verified_asset_ids=(),
                r5_active=is_r5,
                missing_paths=tuple(missing),
            )
        declared = _declared_shot_asset_paths(root) if is_r5 else []
        declared_paths = tuple(dict.fromkeys(path for _, _, path in declared))
        if step in {'voice_prep', 'shorts_plan'}:
            if not (root / 'script/script.yaml').is_file():
                errors.append('Thiếu đầu vào script/script.yaml trong revision hiện hành.')
                missing.append('script/script.yaml')
            if not (root / 'storyboard/storyboard.yaml').is_file() and not allow_missing_storyboard:
                errors.append('Thiếu đầu vào storyboard/storyboard.yaml trong revision hiện hành.')
                missing.append('storyboard/storyboard.yaml')
            if is_r5 and declared and not catalog_present:
                missing.append('assets/r5/catalog.yaml')
                refs = ', '.join(f'{s}/{sh}:{p}' for s, sh, p in declared[:5])
                errors.append(
                    f'Thiếu assets/r5/catalog.yaml (đích dàn: {stage_target}) cho shot đã khai asset_paths: {refs}.'
                )
            return StoryboardPreflightReport(
                errors=tuple(errors),
                stage_target=stage_target,
                catalog_path=catalog,
                catalog_present=catalog_present,
                staged_asset_ids=(),
                library_asset_ids=(),
                verified_asset_ids=(),
                declared_asset_paths=declared_paths,
                r5_active=is_r5,
                missing_paths=tuple(missing),
            )
        _validate_script(root, errors, missing)
        if not is_r5:
            return StoryboardPreflightReport(
                errors=tuple(errors),
                stage_target=stage_target,
                catalog_path=catalog,
                catalog_present=catalog_present,
                staged_asset_ids=(),
                library_asset_ids=(),
                verified_asset_ids=(),
                declared_asset_paths=declared_paths,
                r5_active=False,
                missing_paths=tuple(missing),
            )
        library_ids = _verified_library_asset_ids(resolved_repo)
        if not catalog_present:
            # Absent R5 catalog is valid when no shot declares asset_paths; skip reading catalog.
            if declared:
                missing.append('assets/r5/catalog.yaml')
                refs = ', '.join(f'{s}/{sh}:{p}' for s, sh, p in declared[:5])
                errors.append(
                    f'Thiếu assets/r5/catalog.yaml (đích dàn: {stage_target}) cho shot đã khai asset_paths: {refs}.'
                )
            return StoryboardPreflightReport(
                errors=tuple(errors),
                stage_target=stage_target,
                catalog_path=catalog,
                catalog_present=False,
                staged_asset_ids=(),
                library_asset_ids=library_ids,
                verified_asset_ids=library_ids,
                declared_asset_paths=declared_paths,
                r5_active=True,
                missing_paths=tuple(missing),
            )
        # Give field errors an asset identity even when strict catalog loading fails.
        raw = read_yaml(catalog)
        bad_ids: set[str] = set()
        assets_raw = raw.get('assets', []) if isinstance(raw, dict) else []
        if isinstance(assets_raw, list):
            for item in assets_raw:
                if not isinstance(item, dict):
                    continue
                asset_id = str(item.get('id') or '?')
                for field in ('author', 'license', 'source_page', 'original_url', 'retrieved_at'):
                    if not str(item.get(field) or '').strip():
                        errors.append(f"Hình {asset_id}: thiếu trường {field}.")
                        bad_ids.add(asset_id)
        records = load_asset_catalog(catalog)
        # Reuse the acquisition boundary's path, size and SHA checks, offline. Revision
        # catalog paths are revision-relative (assets/r5/...), as gate_review reads them.
        with TemporaryDirectory(prefix='pyh-preflight-') as temporary:
            for record in records:
                try:
                    copy_used_assets(records, [record.id], root, Path(temporary))
                except (OSError, ValueError) as exc:
                    errors.append(f'Hình {record.id}: file/SHA-256 không hợp lệ: {exc}')
                else:
                    if record.id not in bad_ids:
                        staged_ids.append(record.id)
    except (OSError, ValueError, TypeError, AttributeError, yaml.YAMLError) as exc:
        errors.append(f'Đầu vào {step} không hợp lệ: {exc}')
    verified = tuple(dict.fromkeys((*staged_ids, *library_ids)))
    return StoryboardPreflightReport(
        errors=tuple(errors),
        stage_target=stage_target,
        catalog_path=catalog,
        catalog_present=catalog_present,
        staged_asset_ids=tuple(staged_ids),
        library_asset_ids=library_ids,
        verified_asset_ids=verified,
        declared_asset_paths=declared_paths,
        r5_active=is_r5,
        missing_paths=tuple(missing),
    )


def preflight_storyboard_assets(
    project_dir: Path,
    *,
    repo_root: Path | None = None,
) -> StoryboardPreflightReport:
    """Report exact R5 stage target path and verified asset IDs before storyboard creates shots."""
    return preflight_report('storyboard_design', project_dir, repo_root=repo_root)


def preflight(step: str, project_dir: Path, *, allow_missing_storyboard: bool = False) -> list[str]:
    return list(preflight_report(step, project_dir, allow_missing_storyboard=allow_missing_storyboard).errors)
