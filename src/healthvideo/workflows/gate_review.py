"""Medical/video gates for revisioned v2 projects, with immutable review records."""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Mapping
from datetime import datetime
from functools import lru_cache
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any
from urllib.parse import urlsplit

import yaml

from healthvideo.approver_pin import verify_pin
from healthvideo.assets import referenced_storyboard_assets
from healthvideo.domain.asset_manifest import (
    AssetIntegrityError,
    AssetKind,
    load_asset_manifest,
    validate_asset_manifest,
)
from healthvideo.domain.evidence import EvidenceClaim, SourceRecord
from healthvideo.domain.gate_review import (
    CURRENT_HASH_SCHEME,
    LEGACY_HASH_SCHEMES,
    GateApprovalRecord,
    GateKind,
    GateRejectionRecord,
    GateReopenRecord,
)
from healthvideo.domain.hook_outro import validate_hook_outro
from healthvideo.domain.invalidation import (
    ArtifactChange,
    InvalidationLevel,
    evaluate_invalidation,
)
from healthvideo.domain.license_ledger import (
    LicenseEntry,
    LicenseLedger,
    validate_license_ledger,
)
from healthvideo.domain.long_form import long_form_scenes
from healthvideo.domain.outline import Outline, validate_outline
from healthvideo.domain.posts import (
    PostSet,
    chapter_timestamps_from_timing,
    has_synced_chapter_timestamps,
    packaging_warnings,
    sync_youtube_description_chapters,
    validate_posts,
    validate_posts_yaml_source,
)
from healthvideo.domain.project_v2 import ProjectManifestV2, WorkflowState
from healthvideo.domain.quality_standards import QualityReport, validate_r5_contract
from healthvideo.domain.queue import SERIES_DISTRIBUTION, TIKTOK_FULL_DISTRIBUTION
from healthvideo.domain.script import Script
from healthvideo.domain.state_graph import (
    _POST_MEDICAL_GATE_STATES,
    TransitionContext,
    transition_v2,
)
from healthvideo.domain.storyboard import Storyboard
from healthvideo.domain.visual_budget import validate_visual_budget
from healthvideo.render.input import (
    ILLUSTRATION_DIR,
    R5RevisionAsset,
    RenderInput,
    with_shot_illustrations,
)
from healthvideo.render.quality import (
    measure_r5_quality,
    resolve_r5_shots,
    validate_r5_quality,
)
from healthvideo.storage.files import (
    canonical_json_hash,
    read_agent_yaml,
    read_yaml,
    sha256_file,
    write_text_atomic,
    write_yaml_atomic,
)
from healthvideo.storage.immutable import write_yaml_once
from healthvideo.tts import pronunciation as pronunciation_module
from healthvideo.visuals.medanim_assets import (
    MAX_ASSET_BYTES,
    assert_safe_path,
    copy_used_assets,
    load_asset_catalog,
)
from healthvideo.workflows.citations import SceneCitationError, resolve_citations
from healthvideo.workflows.create_project_v2 import (
    DISTRIBUTION_ARTIFACT,
    revision_distribution,
)
from healthvideo.workflows.incidents import (
    Incident,
    IncidentError,
    Target,
    validation_error,
)
from healthvideo.workflows.long_form import (
    CLIP_PLAN_ARTIFACT,
    OUTLINE_ARTIFACT,
    load_clip_scenes,
)
from healthvideo.workflows.standards import remember
from healthvideo.workflows.visual_assets import recover_chart_asset_binding

MEDICAL_APPROVAL_ARTIFACT = "reviews/medical-approval.yaml"
VIDEO_APPROVAL_ARTIFACT = "reviews/video-approval.yaml"
PRONUNCIATION_SNAPSHOT_ARTIFACT = "reviews/pronunciation-snapshot.yaml"
POSTS_ARTIFACT = "posts/posts.yaml"
R5_CATALOG = "assets/r5/catalog.yaml"
R5_USED_ASSETS = "assets/r5/used-assets.yaml"
R5_LICENSE_LEDGER = "assets/r5/license-ledger.yaml"
R5_QUALITY_REPORT = "reviews/quality-report.json"
ASSET_LICENSE_LEDGER = "assets/license-ledger.yaml"


class _MissingMedicalArtifactError(IncidentError, FileNotFoundError):
    """A missing pre-gate data artifact that its owner role can repair."""


class _AssetIntegrityIncidentError(IncidentError, AssetIntegrityError):
    """An asset byte/path integrity error that the storyboard director can repair."""


def _missing_data_error(
    revision: str, code: str, target: Target, message: str,
) -> _MissingMedicalArtifactError:
    return _MissingMedicalArtifactError(
        Incident(revision, "submit_medical", code, target, "", "deterministic_data", message)
    )


def _r5_asset_paths(board: Storyboard) -> set[str]:
    return {path for scene in board.scenes for shot in scene.shots for path in shot.asset_paths}


def _r5_catalog_paths(revision_root: Path, board: Storyboard) -> set[str]:
    paths = _r5_asset_paths(board)
    manifest_path = revision_root / "assets/asset-manifest.yaml"
    if not any(path.startswith(ILLUSTRATION_DIR) for path in paths) or not manifest_path.is_file():
        return paths
    manifest = load_asset_manifest(manifest_path)
    with_shot_illustrations(board, manifest)  # Refuse a FLUX path used as a mechanism asset.
    return paths - {asset.path for asset in manifest.assets if asset.kind is AssetKind.ILLUSTRATION}


def snapshot_r5_assets(
    revision_root: Path,
    board: Storyboard,
    *,
    source_root: Path | None = None,
) -> None:
    """Pin selected catalog records/bytes and register required rights before submission.

    When ``source_root`` points to an external library directory distinct from
    ``revision_root``, selected assets are copied and verified via
    ``copy_used_assets(records, ids, source_root, revision_root)``. When assets
    are already staged in ``revision_root`` (``source_root`` is ``None`` or the
    same directory), files are verified in place without self-overwriting.
    Refuses to overwrite once medical approval exists.
    """
    used_paths = _r5_catalog_paths(revision_root, board)
    catalog_path = revision_root / R5_CATALOG
    if board.quality_profile != "r5_v1" or not (used_paths or catalog_path.is_file()):
        return
    if (revision_root / MEDICAL_APPROVAL_ARTIFACT).exists():
        raise ValueError("R5 snapshot requires reopening the medical gate")
    records = load_asset_catalog(catalog_path)
    by_path = {record.file: record for record in records}
    missing = used_paths - by_path.keys()
    if missing:
        raise ValueError(f"R5 catalog missing used asset: {min(missing)}")

    manifest_path = revision_root / "assets/asset-manifest.yaml"
    manifest = load_asset_manifest(manifest_path) if (used_paths or manifest_path.is_file()) else None
    required_paths = (
        {a.path for a in manifest.assets if a.rights_required and a.path in by_path}
        if manifest is not None
        else set()
    )
    rights_path = assert_safe_path(revision_root / ASSET_LICENSE_LEDGER)
    rev_resolved = assert_safe_path(revision_root).resolve()
    common_ledger = None
    if required_paths:
        assert manifest is not None
        existing = LicenseLedger.model_validate(read_yaml(rights_path)) if rights_path.is_file() else LicenseLedger()
        additions = []
        for path in sorted(required_paths - {entry.path for entry in existing.entries}):
            record = by_path[path]
            basis = (record.license_evidence or "").strip() or record.license_url
            if not basis:
                raise ValueError(f"R5 catalog needs license evidence or license_url for {path}")
            additions.append(LicenseEntry(
                path=path, source=record.source_page, creator=record.author, license=record.license,
                rights_basis=basis, revision=revision_root.name, sha256=record.sha256,
            ))
        if additions:
            common_ledger = LicenseLedger(entries=(*existing.entries, *additions))
            validate_license_ledger(manifest, common_ledger, revision_root.name)
            for entry in additions:
                if entry.path in used_paths:
                    continue
                asset_path = assert_safe_path(revision_root / entry.path)
                if not asset_path.resolve().is_relative_to(rev_resolved) or not asset_path.is_file():
                    raise ValueError(f"R5 asset missing or escapes revision: {entry.path}")
                if asset_path.stat().st_size > MAX_ASSET_BYTES or sha256_file(asset_path) != entry.sha256:
                    raise ValueError(f"R5 asset size/SHA-256 mismatch: {entry.path}")

    if not used_paths:
        if common_ledger is not None:
            write_yaml_atomic(rights_path, common_ledger.model_dump(mode="json"))
        return
    selected_ids = [by_path[path].id for path in sorted(used_paths)]
    if source_root is not None and assert_safe_path(source_root).resolve() != rev_resolved:
        used = copy_used_assets(records, selected_ids, source_root, revision_root)
    else:
        used = tuple(by_path[path] for path in sorted(used_paths))
        for record in used:
            asset_path = assert_safe_path(revision_root / record.file)
            if not asset_path.resolve().is_relative_to(rev_resolved) or not asset_path.is_file():
                raise ValueError(f"R5 asset missing or escapes revision: {record.file}")
            if asset_path.stat().st_size > MAX_ASSET_BYTES or sha256_file(asset_path) != record.sha256:
                raise ValueError(f"R5 asset size/SHA-256 mismatch: {record.file}")
    # Preserve the complete provenance, including evidence, acquisition date and changes.
    write_yaml_atomic(revision_root / R5_USED_ASSETS,
                      {"assets": [record.model_dump(mode="json") for record in used]})
    ledger = LicenseLedger(entries=tuple(LicenseEntry(
        path=r.file, source=r.source_page, creator=r.author, license=r.license,
        rights_basis=r.license_evidence or r.license_url or r.source_page,
        revision=revision_root.name, sha256=r.sha256,
    ) for r in used))
    write_yaml_atomic(revision_root / R5_LICENSE_LEDGER, ledger.model_dump(mode="json"))
    load_r5_revision_assets(revision_root, board)
    if common_ledger is not None:
        write_yaml_atomic(rights_path, common_ledger.model_dump(mode="json"))


def load_r5_revision_assets(revision_root: Path, board: Storyboard) -> tuple[R5RevisionAsset, ...]:
    """Read and verify the pinned snapshot only; refuse missing provenance/rights."""
    paths = _r5_catalog_paths(revision_root, board)
    if board.quality_profile != "r5_v1" or not paths:
        return ()
    records = load_asset_catalog(revision_root / R5_USED_ASSETS)
    if {r.file for r in records} != paths:
        raise ValueError("R5 used-asset snapshot differs from the approved shots")
    manifest = load_asset_manifest(revision_root / "assets/asset-manifest.yaml")
    index = {asset.path: asset for asset in manifest.assets}
    ledger = LicenseLedger.model_validate(read_yaml(revision_root / R5_LICENSE_LEDGER))
    rights = {entry.path: entry for entry in ledger.entries}
    mechanism_paths = {p for scene in board.scenes for shot in scene.shots
                       if shot.kind == "mechanism" for p in shot.asset_paths}
    result = []
    for record in records:
        path = assert_safe_path(revision_root / record.file)
        if not path.resolve().is_relative_to(revision_root.resolve()) or sha256_file(path) != record.sha256:
            raise ValueError(f"R5 asset changed: {record.file}")
        asset, right = index.get(record.file), rights.get(record.file)
        if asset is None or asset.sha256 != record.sha256 or asset.license != record.license:
            raise ValueError(f"R5 asset manifest differs from catalog: {record.file}")
        if record.file in mechanism_paths and not asset.semantic:
            raise ValueError(f"R5 mechanism asset must be semantic: {record.file}")
        if (right is None or right.sha256 != record.sha256 or right.license != record.license
                or right.creator != record.author or right.source != record.source_page
                or right.revision != revision_root.name):
            raise ValueError(f"R5 asset license ledger mismatch: {record.file}")
        result.append(R5RevisionAsset(
            id=record.id, path=record.file, title=record.attribution or Path(record.file).stem,
            author=record.author, repository=urlsplit(record.source_page).hostname,
            license=record.license, license_url=record.license_url,
            source_page=record.source_page, sha256=record.sha256,
        ))
    return tuple(result)


def r5_reviewed_paths(revision_root: Path, *, include_illustrations: bool = False) -> dict[str, Path]:
    """Byte-bind R5 source/provenance files and every shot asset, including missing ones."""
    board_path = revision_root / "storyboard/storyboard.yaml"
    if not board_path.is_file():
        return {}
    raw = read_yaml(board_path)
    if raw.get("quality_profile") != "r5_v1":
        return {}
    shot_paths = {relative for scene in raw.get("scenes", []) for shot in scene.get("shots", [])
                  for relative in shot.get("asset_paths", [])}
    catalog_paths = shot_paths
    if any(path.startswith(ILLUSTRATION_DIR) for path in shot_paths):
        board = Storyboard.model_validate(raw, context={"allow_legacy_render_parity": True})
        catalog_paths = _r5_catalog_paths(revision_root, board)
    paths = {}
    for relative in sorted(shot_paths if include_illustrations else catalog_paths):
        target = assert_safe_path(revision_root / relative)
        if not target.resolve().is_relative_to(revision_root.resolve()):
            raise ValueError("R5 asset escapes revision")
        paths[f"r5-byte:{relative}"] = target
    if catalog_paths:
        for relative in (R5_CATALOG, R5_USED_ASSETS, R5_LICENSE_LEDGER):
            paths[f"r5-byte:{relative}"] = assert_safe_path(revision_root / relative)
    for source in sorted((revision_root / "evidence").rglob("*")):
        if source.is_file():
            paths[f"r5-byte:{source.relative_to(revision_root).as_posix()}"] = assert_safe_path(source)
    return paths


PRESENTATION_WARNING_RULES = frozenset({
    'motion', 'r5.motion.*', 'r5.visual_gap', 'r5.d1.*', 'r5.d2.*',
    'visual.illustration_reuse', 'visual.duplicate_bytes',
    'visual.illustration_prompt_mismatch', 'visual.shared_prompt',
    'visual.asset_reuse', 'visual.storyshot_share',
    'product_review.presentation',
})
VIDEO_QA_BLOCKER_RULES = frozenset({
    'checks.output_exists', 'media_probe', 'clip_media_probes',
    'frame_qa.black', 'frame_qa.silence', 'frame_qa.true_peak',
    'errors', 'status.error', 'status.invalid', 'status.failed',
})
PRESENTATION_WARNINGS = 'reviews/presentation-warnings.json'


def is_presentation_warning(rule: object) -> bool:
    return isinstance(rule, str) and any(
        rule.startswith(entry[:-1]) if entry.endswith('.*') else rule == entry
        for entry in PRESENTATION_WARNING_RULES
    )


def presentation_warning_only(failure) -> bool:
    rows = (failure.details or {}).get('findings') or ()
    return bool(rows) and all(
        isinstance(row, Mapping) and is_presentation_warning(row.get('rule')) for row in rows
    )


def validate_rendered_r5_quality(report: QualityReport) -> list[dict[str, Any]]:
    from healthvideo.workflows.incidents import IncidentError, ValidationIncidentError

    try:
        validate_r5_quality(report, estimated=False)
    except IncidentError as error:
        rows = (error.incident.details or {}).get('findings') or []
        blockers = [row for row in rows if not is_presentation_warning(row.get('rule'))]
        if not rows:
            raise
        if blockers:
            from dataclasses import replace

            raise ValidationIncidentError(replace(
                error.incident,
                details={'findings': blockers},
                message='R5 quality failed:\n' + '\n'.join(row['message'] for row in blockers),
            )) from error
        return rows
    return []


def validate_r5_render_report(revision_root: Path, run_dir: Path | None = None) -> None:
    """Recompute the same aligned validator and bind it to the actual rendered input."""
    run_dir = run_dir or revision_root / "renders"
    approved = Storyboard.model_validate(read_yaml(revision_root / "storyboard/storyboard.yaml"))
    if approved.quality_profile != "r5_v1":
        return
    data = json.loads((run_dir / "render-input.json").read_text(encoding="utf-8"))
    manifest = json.loads((run_dir / "render-manifest.json").read_text(encoding="utf-8"))
    report_path = run_dir / "quality-report.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    render_input = RenderInput.model_validate(data)
    resolved = resolve_r5_shots(render_input)
    measured = measure_r5_quality(resolved)
    validate_rendered_r5_quality(measured)
    if (render_input.quality_profile != "r5_v1" or render_input.r5_contract != approved.r5_contract
            or canonical_json_hash(report.get("quality")) != canonical_json_hash(measured.model_dump(mode="json"))
            or report.get("input_hash") != manifest.get("input_hash")
            or report.get("renderer_identity") != manifest.get("renderer_identity")
            or report.get("render_input_sha256") != canonical_json_hash(data)
            or manifest.get("render_input_sha256") != canonical_json_hash(data)
            or manifest.get("quality_report_sha256") != sha256_file(report_path)
            or any(a.resolved_shots != b.resolved_shots for a, b in zip(render_input.scenes, resolved.scenes, strict=True))):
        raise ValueError("R5 quality report differs from current render input/renderer")
    QualityReport.model_validate(report["quality"])
    if data.get("r5_assets", []) != [a.model_dump(mode="json") for a in load_r5_revision_assets(revision_root, approved)]:
        raise ValueError("R5 rendered asset metadata differs from revision snapshot")
    illustration_paths = _r5_asset_paths(approved) - _r5_catalog_paths(revision_root, approved)
    if illustration_paths:
        expected = {(scene.id, shot.id): tuple(p for p in shot.asset_paths if p in illustration_paths)
                    for scene in long_form_scenes(approved) for shot in scene.shots
                    if illustration_paths.intersection(shot.asset_paths)}
        actual = {(scene.id, shot.id): tuple(p for p in shot.asset_paths if p in illustration_paths)
                  for scene in render_input.scenes for shot in scene.resolved_shots
                  if illustration_paths.intersection(shot.asset_paths)}
        if expected != actual:
            raise ValueError("R5 rendered shot illustrations differ from the storyboard")
    for relative in illustration_paths:
        source = assert_safe_path(revision_root / relative)
        rendered = assert_safe_path(run_dir / relative)
        expected_sha = manifest.get("asset_sha256", {}).get(relative)
        if (not source.is_file() or not rendered.is_file() or sha256_file(source) != expected_sha
                or sha256_file(rendered) != expected_sha):
            raise ValueError(f"R5 rendered illustration differs from revision: {relative}")


class _MissingPostsError(FileNotFoundError, ValueError):
    """Raised when posts/posts.yaml is missing at the video gate."""


_GATE_OPEN_STATE: dict[GateKind, WorkflowState] = {
    GateKind.MEDICAL: WorkflowState.AWAITING_MEDICAL_REVIEW,
    GateKind.VIDEO: WorkflowState.AWAITING_VIDEO_REVIEW,
}
_GATE_APPROVED_STATE: dict[GateKind, WorkflowState] = {
    GateKind.MEDICAL: WorkflowState.MEDICALLY_APPROVED,
    GateKind.VIDEO: WorkflowState.VIDEO_APPROVED,
}
_GATE_APPROVAL_ARTIFACT: dict[GateKind, str] = {
    GateKind.MEDICAL: MEDICAL_APPROVAL_ARTIFACT,
    GateKind.VIDEO: VIDEO_APPROVAL_ARTIFACT,
}
_GATE_SIDE_STATE: dict[GateKind, WorkflowState] = {
    GateKind.MEDICAL: WorkflowState.NEEDS_MEDICAL_REVISION,
    GateKind.VIDEO: WorkflowState.NEEDS_PRODUCTION_REVISION,
}
_MEDICAL_REOPENABLE_STATES: frozenset[WorkflowState] = _POST_MEDICAL_GATE_STATES | {
    WorkflowState.NEEDS_PRODUCTION_REVISION,
}


def check_revision_posts(
    revision_root: Path,
    *,
    require_medical_approval: bool = False,
    check_thumbnail_prompt: bool = True,
) -> list[str]:
    """Validate ``posts/posts.yaml`` against the revision's approved ledger and outline."""
    posts_path = revision_root / POSTS_ARTIFACT
    if not posts_path.is_file():
        return [f"{POSTS_ARTIFACT}: thiếu file bài đăng"]

    raw_text: str | None = None
    yaml_source_errors: list[str] = []
    if check_thumbnail_prompt:
        try:
            raw_text = posts_path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            raw_text = None
        if raw_text is not None:
            yaml_source_errors = validate_posts_yaml_source(raw_text)

    try:
        raw_posts = read_agent_yaml(posts_path)
        posts = PostSet.model_validate(raw_posts)
    except Exception as exc:  # noqa: BLE001
        return [*yaml_source_errors, f"{POSTS_ARTIFACT}: {exc}"]

    ledger_path = revision_root / "evidence" / "ledger.yaml"
    if not ledger_path.is_file():
        return ["evidence/ledger.yaml: thiếu sổ cái bằng chứng"]
    ledger_data = read_yaml(ledger_path)

    approval_path = revision_root / MEDICAL_APPROVAL_ARTIFACT
    if approval_path.is_file():
        try:
            approval = GateApprovalRecord.model_validate(read_yaml(approval_path))
        except Exception as exc:  # noqa: BLE001
            return [f"{MEDICAL_APPROVAL_ARTIFACT}: {exc}"]
        if approval.kind is not GateKind.MEDICAL:
            return [f"{MEDICAL_APPROVAL_ARTIFACT}: không phải bản duyệt y khoa"]
        if approval.artifact_hashes.get("evidence/ledger.yaml") != canonical_json_hash(
            ledger_data
        ):
            return [
                "evidence/ledger.yaml: không khớp với bản đã duyệt ở cổng y khoa"
            ]
    elif require_medical_approval:
        return [f"{MEDICAL_APPROVAL_ARTIFACT}: thiếu bản duyệt cổng y khoa"]

    claims = [
        EvidenceClaim.model_validate(item) for item in ledger_data.get("claims", [])
    ]
    sources = [
        SourceRecord.model_validate(item) for item in ledger_data.get("records", [])
    ]
    approved_claim_ids = {claim.id for claim in claims}
    source_labels = [source.title for source in sources]

    outline_path = revision_root / OUTLINE_ARTIFACT
    chapter_titles: list[str] = []
    if outline_path.is_file():
        outline_data = read_yaml(outline_path)
        if (
            approval_path.is_file()
            and OUTLINE_ARTIFACT in approval.artifact_hashes
            and approval.artifact_hashes.get(OUTLINE_ARTIFACT)
            != canonical_json_hash(outline_data)
        ):
            return [
                f"{OUTLINE_ARTIFACT}: không khớp với bản đã duyệt ở cổng y khoa"
            ]
        outline = Outline.model_validate(outline_data)
        chapter_titles = [chapter.title for chapter in outline.chapters]

    return validate_posts(
        posts,
        approved_claim_ids=approved_claim_ids,
        chapter_titles=chapter_titles,
        source_labels=source_labels,
        video_duration_seconds=_revision_video_duration_seconds(revision_root),
        raw_yaml=raw_text if check_thumbnail_prompt else None,
        check_thumbnail_prompt=check_thumbnail_prompt,
    )


def revision_packaging_warnings(revision_root: Path) -> list[str]:
    """Return non-blocking YouTube title/thumbnail warnings for ``posts/posts.yaml``."""
    posts_path = revision_root / POSTS_ARTIFACT
    if not posts_path.is_file():
        return []
    try:
        raw_posts = read_agent_yaml(posts_path)
        posts = PostSet.model_validate(raw_posts)
    except Exception:  # noqa: BLE001
        return []
    return packaging_warnings(posts)


def _revision_video_duration_seconds(revision_root: Path) -> float | None:
    """Compute rendered long-form duration in seconds from ``renders/scene-timing.json`` when present."""
    timing_path = revision_root / "renders" / "scene-timing.json"
    if not timing_path.is_file():
        return None
    try:
        timing = json.loads(timing_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(timing, Mapping):
        return None
    raw_fps = timing.get("fps")
    fps = (
        float(raw_fps)
        if isinstance(raw_fps, (int, float)) and not isinstance(raw_fps, bool) and raw_fps > 0
        else 30.0
    )
    aligned_ids = {
        str(row.get("scene_id") or "").strip()
        for row in (timing.get("audio_alignment") or ())
        if isinstance(row, Mapping) and row.get("scene_id")
    }
    max_end_s = 0.0
    for row in timing.get("scenes") or ():
        if not isinstance(row, Mapping):
            continue
        scene_id = str(row.get("scene_id") or row.get("id") or "").strip()
        if aligned_ids and scene_id not in aligned_ids:
            continue
        start_frame = row.get("start_frame")
        duration_frames = row.get("duration_frames")
        if (
            isinstance(start_frame, (int, float))
            and not isinstance(start_frame, bool)
            and isinstance(duration_frames, (int, float))
            and not isinstance(duration_frames, bool)
        ):
            end_s = (float(start_frame) + float(duration_frames)) / fps
            max_end_s = max(max_end_s, end_s)
    return max_end_s if max_end_s > 0.0 else None


def _revision_chapter_timestamps(revision_root: Path) -> list[tuple[str, str]]:
    """Compute authoritative ``(chapter_title, timestamp)`` pairs from ``renders/scene-timing.json``."""
    timing_path = revision_root / "renders" / "scene-timing.json"
    outline_path = revision_root / OUTLINE_ARTIFACT
    if not timing_path.is_file() or not outline_path.is_file():
        return []
    try:
        timing = json.loads(timing_path.read_text(encoding="utf-8"))
        outline_data = read_yaml(outline_path)
    except (OSError, ValueError, TypeError, yaml.YAMLError):
        return []
    if not isinstance(timing, Mapping) or not isinstance(outline_data, Mapping):
        return []
    outline_chapters = outline_data.get("chapters")
    if not isinstance(outline_chapters, list) or not outline_chapters:
        return []
    scenes: list[Any] = []
    render_input_path = revision_root / "renders" / "render-input.json"
    if render_input_path.is_file():
        try:
            ri = json.loads(render_input_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            ri = {}
        ri_scenes = ri.get("scenes") if isinstance(ri, Mapping) else None
        if isinstance(ri_scenes, list) and any(
            isinstance(row, Mapping) and row.get("chapter_id") for row in ri_scenes
        ):
            scenes = ri_scenes
    if not scenes:
        board_path = revision_root / "storyboard" / "storyboard.yaml"
        if board_path.is_file():
            try:
                board = read_yaml(board_path)
            except (OSError, ValueError, TypeError, yaml.YAMLError):
                board = {}
            board_scenes = board.get("scenes") if isinstance(board, Mapping) else None
            if isinstance(board_scenes, list):
                scenes = board_scenes
    if not scenes:
        return []
    return chapter_timestamps_from_timing(outline_chapters, scenes, timing)


def revision_post_chapters_synced(revision_root: Path) -> bool:
    """Return True when ``posts/posts.yaml`` chapter timestamps match ``renders/scene-timing.json``."""
    posts_path = revision_root / POSTS_ARTIFACT
    if not posts_path.is_file():
        return False
    chapters = _revision_chapter_timestamps(revision_root)
    if not chapters:
        return False
    try:
        posts = PostSet.model_validate(read_agent_yaml(posts_path))
    except (OSError, ValueError, TypeError, yaml.YAMLError):
        return False
    return has_synced_chapter_timestamps(posts.youtube_description, chapters)


def sync_revision_post_chapters(revision_root: Path) -> bool:
    """Deterministically sync YouTube chapter timestamps in ``posts/posts.yaml`` to post-TTS timing.

    Keeps estimates untouched before a render exists, refuses to mutate after video approval,
    and returns True only when ``posts/posts.yaml`` was updated.
    """
    if (revision_root / VIDEO_APPROVAL_ARTIFACT).exists():
        return False
    posts_path = revision_root / POSTS_ARTIFACT
    if not posts_path.is_file():
        return False
    chapters = _revision_chapter_timestamps(revision_root)
    if not chapters:
        return False
    try:
        raw_posts = read_agent_yaml(posts_path)
        if not isinstance(raw_posts, Mapping):
            return False
        posts = PostSet.model_validate(raw_posts)
    except (OSError, ValueError, TypeError, yaml.YAMLError):
        return False
    updated_desc = sync_youtube_description_chapters(posts.youtube_description, chapters)
    if updated_desc == posts.youtube_description:
        return False
    updated_raw = {**raw_posts, "youtube_description": updated_desc}
    PostSet.model_validate(updated_raw)
    write_yaml_atomic(posts_path, updated_raw)
    return True


def medical_reviewed_paths(revision_root: Path) -> dict[str, Path]:
    """Name the artifacts the medical gate covers; missing entries are dropped by the caller."""
    from healthvideo.workflows.external_revision import EXTERNAL, is_external

    if is_external(revision_root):
        return {
            name: path for name, path in [
                ('script/script.yaml', revision_root / 'script/script.yaml'),
                ('evidence/ledger.yaml', revision_root / 'evidence/ledger.yaml'),
                (EXTERNAL, revision_root / EXTERNAL),
                ('profiles/pronunciation.vi.yaml', pronunciation_module.PRONUNCIATION_PROFILE_PATH),
                ('external/pronunciation.vi.yaml', revision_root / 'profiles/pronunciation.vi.yaml'),
                ('reviews/script-review-log.yaml', revision_root / 'reviews/script-review-log.yaml'),
            ]
        }
    paths = {
        "evidence/ledger.yaml": revision_root / "evidence" / "ledger.yaml",
        "script/script.yaml": revision_root / "script" / "script.yaml",
        "storyboard/storyboard.yaml": revision_root / "storyboard" / "storyboard.yaml",
        "assets/asset-manifest.yaml": revision_root / "assets" / "asset-manifest.yaml",
        "profiles/pronunciation.vi.yaml": pronunciation_module.PRONUNCIATION_PROFILE_PATH,
    }
    if (revision_root / 'workflow/standards.yaml').is_file():
        paths['workflow/standards.yaml'] = revision_root / 'workflow/standards.yaml'
    distribution = revision_distribution(revision_root)
    series = distribution == SERIES_DISTRIBUTION
    tiktok_full = distribution == TIKTOK_FULL_DISTRIBUTION
    if series:
        # Bác sĩ duyệt dạng phân phối và lời đọc. Ranh giới phần được tính lại
        # từ thời lượng TTS nên chỉ bản dựng và cổng video ràng buộc ranh giới.
        paths[DISTRIBUTION_ARTIFACT] = revision_root.parent.parent / DISTRIBUTION_ARTIFACT
    # Với `tiktok_full`, cố tình KHÔNG thêm `distribution.yaml` vào hash cổng y khoa
    # và giữ `script/clip-plan.yaml` nếu tệp có sẵn giống hệt `youtube_clips`.
    # Lý do: dự án `youtube_clips` đã qua cổng y khoa (như PB-N01) đổi sang `tiktok_full`
    # thì lượt duyệt y khoa vẫn còn hiệu lực; bác sĩ xem bản dọc trọn bộ ở cổng video.
    manifest_path = paths["assets/asset-manifest.yaml"]
    storyboard_path = paths["storyboard/storyboard.yaml"]
    if (
        storyboard_path.is_file()
        and read_yaml(storyboard_path).get("format_profile") == "youtube_long"
    ):
        if series:
            paths[OUTLINE_ARTIFACT] = revision_root / OUTLINE_ARTIFACT
        elif tiktok_full:
            paths[OUTLINE_ARTIFACT] = revision_root / OUTLINE_ARTIFACT
            clip_plan_path = revision_root / CLIP_PLAN_ARTIFACT
            if clip_plan_path.is_file():
                paths[CLIP_PLAN_ARTIFACT] = clip_plan_path
        else:
            for name in (OUTLINE_ARTIFACT, CLIP_PLAN_ARTIFACT):
                paths[name] = revision_root / name
    if manifest_path.is_file():
        manifest = load_asset_manifest(manifest_path)
        rights_path = revision_root / "assets" / "license-ledger.yaml"
        if rights_path.is_file():
            paths["assets/license-ledger.yaml"] = rights_path
        for asset in manifest.assets:
            if (
                asset.semantic
                or asset.storyboard_role == "brand"
            ):
                paths[f"asset:{asset.path}"] = revision_root / asset.path
    paths.update(r5_reviewed_paths(revision_root))
    return paths


def video_reviewed_paths(revision_root: Path) -> dict[str, Path]:
    """Name the artifacts the video gate covers: render manifest, MP4, every clip, and posts."""
    renders = revision_root / "renders"
    paths = {
        "renders/render-manifest.json": renders / "render-manifest.json",
        "renders/video.mp4": renders / "video.mp4",
    }
    from healthvideo.workflows.external_revision import EXTERNAL, is_external

    if is_external(revision_root):
        paths[EXTERNAL] = revision_root / EXTERNAL
        paths['reviews/product-review-log.yaml'] = revision_root / 'reviews/product-review-log.yaml'
        paths['reviews/video-qa.json'] = revision_root / 'reviews/video-qa.json'
        thumb = revision_root / 'posts/thumbnail.png'
        if thumb.is_file():
            paths['posts/thumbnail.png'] = thumb
    board_path = revision_root / "storyboard/storyboard.yaml"
    if board_path.is_file() and read_yaml(board_path).get("quality_profile") == "r5_v1":
        paths.update(r5_reviewed_paths(revision_root, include_illustrations=True))
        for relative in ("renders/render-input.json", "renders/quality-report.json", R5_QUALITY_REPORT):
            paths[relative] = revision_root / relative
    elif revision_distribution(revision_root) == TIKTOK_FULL_DISTRIBUTION:
        paths["renders/render-input.json"] = renders / "render-input.json"
    if (revision_root / 'workflow/standards.yaml').is_file():
        paths['workflow/standards.yaml'] = revision_root / 'workflow/standards.yaml'
    from healthvideo.workflows.review_frames import imported_reviewed_paths

    paths.update(imported_reviewed_paths(revision_root))
    visual_index = revision_root / "reviews/visual/candidates.yaml"
    if visual_index.is_file():
        for relative in ("reviews/visual/candidates.yaml", "reviews/visual-review.yaml"):
            paths[relative] = revision_root / relative
        visual = read_yaml(visual_index)
        for asset in visual.get("assets", []):
            for candidate in asset.get("candidates", []):
                relative = candidate["path"]
                target = revision_root / relative
                if not target.resolve().is_relative_to(revision_root.resolve()):
                    raise ValueError("Visual review candidate path escapes revision")
                paths[relative] = target
        sheets = visual.get('contact_sheets') or ([visual['contact_sheet']] if visual.get('contact_sheet') else [])
        final_path = revision_root / 'reviews/visual/final-contact-sheets.yaml'
        if final_path.is_file():
            paths['reviews/visual/final-contact-sheets.yaml'] = final_path
            final = read_yaml(final_path)
            if final.get('render_sha256') != sha256_file(renders / 'video.mp4'):
                raise ValueError('Final visual contact sheets do not match current render')
            sheets = [*sheets, *final.get('sheets', [])]
        for sheet in sheets:
            relative = sheet["path"]
            target = revision_root / relative
            if not target.resolve().is_relative_to(revision_root.resolve()):
                raise ValueError("Visual review contact sheet escapes revision")
            if not target.is_file() or sha256_file(target) != sheet['sha256']:
                raise ValueError('Visual review contact sheet changed')
            paths[relative] = target
    for name in ('video-qa.json', 'pronunciation-qa.json'):
        path = revision_root / 'reviews' / name
        if path.is_file():
            paths[f'reviews/{name}'] = path
    manifest_path = renders / "render-manifest.json"
    if manifest_path.is_file():
        clips = json.loads(manifest_path.read_text(encoding="utf-8")).get("clips", {})
        for relative in clips.values():
            paths[f"renders/{relative}"] = renders / relative
        if json.loads(manifest_path.read_text(encoding="utf-8")).get('sfx'):
            for name in ('sfx.json', 'license-ledger.yaml'):
                paths[f'renders/{name}'] = renders / name
    posts_path = revision_root / POSTS_ARTIFACT
    if posts_path.is_file():
        paths[POSTS_ARTIFACT] = posts_path
        # Rejection/status must still be able to hash malformed post drafts.
        # Approval validates the PostSet before requiring these paths.
        if read_yaml(posts_path).get("thumbnail") is not None:
            for name in ("thumbnail.png", "thumbnail-background.png", "license-ledger.yaml"):
                paths[f"posts/{name}"] = revision_root / "posts" / name
    return paths


_REVIEWED_PATHS = {
    GateKind.MEDICAL: medical_reviewed_paths,
    GateKind.VIDEO: video_reviewed_paths,
}


def hash_reviewed_artifacts(
    paths: dict[str, Path],
    *,
    hash_scheme: str | None = CURRENT_HASH_SCHEME,
    revision_root: Path | None = None,
) -> dict[str, str]:
    """Hash whichever of `paths` exist; missing artifacts are silently omitted.

    Approve relies on the caller checking nothing is missing first; reject
    tolerates gaps, since "an asset is missing" can itself be the rejection
    reason and must not crash the audit trail.
    """
    effective_scheme = CURRENT_HASH_SCHEME if hash_scheme is None else hash_scheme
    if effective_scheme not in ({CURRENT_HASH_SCHEME} | LEGACY_HASH_SCHEMES):
        raise ValueError(f"Unsupported approval hash_scheme: {effective_scheme!r}")
    script = paths.get("script/script.yaml")
    hashes = {}
    for name, path in paths.items():
        if not path.is_file():
            continue
        if name == "profiles/pronunciation.vi.yaml":
            if effective_scheme == pronunciation_module.PRONUNCIATION_HASH_SCHEME_WHOLE_FILE:
                hashes[name] = _hash_artifact(path)
            elif script is not None and script.is_file():
                raw_yaml = effective_scheme == pronunciation_module.PRONUNCIATION_HASH_SCHEME_LEGACY_RAW
                rev = revision_root if revision_root is not None else script.parent.parent
                hashes[name] = pronunciation_module.used_pronunciation_hash(
                    path, script, revision_root=rev, raw_yaml=raw_yaml,
                )
            else:
                hashes[name] = _hash_artifact(path)
        else:
            hashes[name] = sha256_file(path) if name.startswith("r5-byte:") else _hash_artifact(path)
    return hashes


def _save_pronunciation_snapshot(
    revision_root: Path,
    paths: dict[str, Path],
    artifact_hashes: dict[str, str],
) -> Path | None:
    lexicon_path = paths.get("profiles/pronunciation.vi.yaml")
    script_path = paths.get("script/script.yaml")
    if lexicon_path is None or not lexicon_path.is_file() or script_path is None or not script_path.is_file():
        return None
    entries = pronunciation_module.used_pronunciation_entries(
        lexicon_path, script_path, revision_root=revision_root, raw_yaml=False,
    )
    snapshot_path = revision_root / PRONUNCIATION_SNAPSHOT_ARTIFACT
    snapshot_path.parent.mkdir(parents=True, exist_ok=True)
    write_yaml_atomic(
        snapshot_path,
        {
            "schema_version": "1.0",
            "hash_scheme": CURRENT_HASH_SCHEME,
            "file": "profiles/pronunciation.vi.yaml",
            "artifact_hash": artifact_hashes.get("profiles/pronunciation.vi.yaml"),
            "entries": entries,
        },
    )
    return snapshot_path


def _format_pronunciation_change(change: dict[str, str]) -> str:
    written = change.get("written", "")
    kind = change.get("change", "")
    before = change.get("before", "")
    after = change.get("after", "")
    if kind == "modified":
        return f"{written} ('{before}' -> '{after}')"
    if kind == "added":
        return f"{written} (thêm '{after}')"
    if kind == "removed":
        return f"{written} (xóa '{before}')"
    return f"{written}: '{after}'" if after else written


def verify_approval_hashes(
    revision_root: Path,
    approval: GateApprovalRecord,
) -> dict[str, object]:
    """Verify an approval against current artifacts using its own hash_scheme without mutating it."""
    paths = _REVIEWED_PATHS[approval.kind](revision_root)
    scheme = approval.hash_scheme
    if scheme is not None and scheme not in ({CURRENT_HASH_SCHEME} | LEGACY_HASH_SCHEMES):
        raise ValueError(f"Unsupported approval hash_scheme: {scheme!r}")

    if scheme is not None:
        current_hashes = hash_reviewed_artifacts(paths, hash_scheme=scheme, revision_root=revision_root)
        mismatched_files = sorted(
            key
            for key in (paths.keys() | approval.artifact_hashes.keys())
            if current_hashes.get(key) != approval.artifact_hashes.get(key)
        )
        effective_scheme = scheme
    else:
        spoken_hashes = hash_reviewed_artifacts(paths, hash_scheme=CURRENT_HASH_SCHEME, revision_root=revision_root)
        raw_hashes = hash_reviewed_artifacts(
            paths, hash_scheme=pronunciation_module.PRONUNCIATION_HASH_SCHEME_LEGACY_RAW, revision_root=revision_root,
        )
        whole_hashes = hash_reviewed_artifacts(
            paths, hash_scheme=pronunciation_module.PRONUNCIATION_HASH_SCHEME_WHOLE_FILE, revision_root=revision_root,
        )
        mismatched_files = []
        effective_scheme = "legacy"
        for key in sorted(paths.keys() | approval.artifact_hashes.keys()):
            expected_hash = approval.artifact_hashes.get(key)
            if key == "profiles/pronunciation.vi.yaml":
                if expected_hash is not None and expected_hash == whole_hashes.get(key):
                    effective_scheme = pronunciation_module.PRONUNCIATION_HASH_SCHEME_WHOLE_FILE
                    continue
                if expected_hash is not None and expected_hash == raw_hashes.get(key):
                    effective_scheme = pronunciation_module.PRONUNCIATION_HASH_SCHEME_LEGACY_RAW
                    continue
                if expected_hash is not None and expected_hash == spoken_hashes.get(key):
                    effective_scheme = CURRENT_HASH_SCHEME
                    continue
                mismatched_files.append(key)
            elif spoken_hashes.get(key) != expected_hash:
                mismatched_files.append(key)

    pronunciation_changes: list[dict[str, str]] = []
    if "profiles/pronunciation.vi.yaml" in mismatched_files:
        lexicon_path = paths.get("profiles/pronunciation.vi.yaml")
        script_path = paths.get("script/script.yaml")
        snapshot_path = revision_root / PRONUNCIATION_SNAPSHOT_ARTIFACT
        current_entries: list[dict[str, str]] = []
        if lexicon_path is not None and lexicon_path.is_file() and script_path is not None and script_path.is_file():
            raw_yaml = effective_scheme == pronunciation_module.PRONUNCIATION_HASH_SCHEME_LEGACY_RAW
            current_entries = pronunciation_module.used_pronunciation_entries(
                lexicon_path, script_path, revision_root=revision_root, raw_yaml=raw_yaml,
            )
        if snapshot_path.is_file():
            snapshot_data = read_yaml(snapshot_path)
            expected_entries = snapshot_data.get("entries", []) if isinstance(snapshot_data, dict) else []
            pronunciation_changes = pronunciation_module.diff_pronunciation_entries(
                expected_entries, current_entries,
            )
        elif current_entries:
            pronunciation_changes = [
                {
                    "written": item["written"],
                    "change": "changed",
                    "before": "",
                    "after": item["spoken"],
                }
                for item in current_entries
            ]

    valid = not mismatched_files
    message = ""
    if not valid:
        details = ", ".join(mismatched_files)
        if pronunciation_changes:
            entry_desc = "; ".join(_format_pronunciation_change(item) for item in pronunciation_changes)
            details = f"{details} — mục phát âm thay đổi: {entry_desc}"
        message = (
            f"Tệp đã duyệt y khoa ({details}) đã đổi; "
            "bác sĩ bấm \"Mở lại cổng y khoa để sửa\" trên thẻ dự án trong app (cần PIN bác sĩ)"
        )
    return {
        "valid": valid,
        "hash_scheme": effective_scheme,
        "mismatched_files": mismatched_files,
        "pronunciation_changes": pronunciation_changes,
        "message": message,
    }


def require_current_approval(
    revision_root: Path,
    kind: GateKind,
    *,
    missing_error: str,
    kind_error: str,
    stale_error: str,
    missing_exc: type[Exception] = FileNotFoundError,
) -> GateApprovalRecord:
    """Load and verify a gate approval record using ``verify_approval_hashes``."""
    approval_path = revision_root / _GATE_APPROVAL_ARTIFACT[kind]
    if not approval_path.is_file():
        raise missing_exc(missing_error)
    approval = GateApprovalRecord.model_validate(read_yaml(approval_path))
    if approval.kind is not kind:
        raise ValueError(kind_error)
    check = verify_approval_hashes(revision_root, approval)
    if not check["valid"]:
        raise ValueError(stale_error)
    return approval


def _hash_artifact(path: Path) -> str:
    if path.suffix == ".yaml":
        return canonical_json_hash(read_yaml(path))
    if path.suffix == ".json":
        return canonical_json_hash(json.loads(path.read_text(encoding="utf-8")))
    return sha256_file(path)


def _load_project(project_dir: Path) -> ProjectManifestV2:
    manifest_path = project_dir / "project.yaml"
    manifest_data = read_yaml(manifest_path)
    if manifest_data.get("schema_version") != "2.0":
        raise ValueError(
            "gate review requires project schema 2.0"
        )
    return ProjectManifestV2.model_validate(manifest_data)


def _revision_root(project_dir: Path, project: ProjectManifestV2) -> Path:
    return project_dir / "revisions" / project.active_revision


def _validated_gate_hashes(
    project_dir: Path, revision_root: Path, kind: GateKind,
) -> tuple[dict[str, Path], dict[str, str]]:
    paths = _REVIEWED_PATHS[kind](revision_root)
    missing = [name for name, path in paths.items() if not path.is_file()]
    if missing:
        ordered = sorted(missing)
        message = f"{kind.value} gate needs artifacts: {', '.join(ordered)}"
        if kind is GateKind.MEDICAL:
            if ordered == [OUTLINE_ARTIFACT]:
                raise _missing_data_error(
                    revision_root.name, "medical.missing_outline", Target(file=OUTLINE_ARTIFACT), message,
                )
            storyboard_prefixes = ("asset:", "assets/", "r5-byte:assets/", "storyboard/")
            if all(name == CLIP_PLAN_ARTIFACT or name.startswith(storyboard_prefixes) for name in ordered):
                raise _missing_data_error(
                    revision_root.name,
                    "needs_asset.missing",
                    Target(file="storyboard/storyboard.yaml", field=ordered[0]),
                    message,
                )
        raise FileNotFoundError(message)
    artifact_hashes = hash_reviewed_artifacts(
        paths, hash_scheme=CURRENT_HASH_SCHEME, revision_root=revision_root,
    )

    from healthvideo.workflows import product_review, script_review

    script_review.require_passed_review(project_dir)
    if kind is GateKind.VIDEO:
        product_review.require_passed_review(project_dir)
    return paths, artifact_hashes


def validate_medical_gate(
    project_dir: Path, revision_root: Path,
) -> tuple[dict[str, Path], dict[str, str]]:
    """Check the active medical packet before submission or approval, without a PIN."""
    from healthvideo.workflows import script_review
    from healthvideo.workflows.external_revision import is_external, validate_import

    external = is_external(revision_root)
    rev_id = revision_root.name
    if external:
        if (revision_root / 'workflow/pending-hook-outro.yaml').exists():
            raise ValueError('medical gate refuses pending hook/outro authoring')
        validate_import(revision_root)
        pronunciation_module.load_pronunciation_lexicon(pronunciation_module.PRONUNCIATION_PROFILE_PATH)
        pronunciation_module.load_pronunciation_lexicon(revision_root / 'profiles/pronunciation.vi.yaml')
    else:
        board_target = Target(file="storyboard/storyboard.yaml")
        assets_target = Target(file="storyboard/storyboard.yaml", field="assets/asset-manifest.yaml")
        rights_target = Target(file="storyboard/storyboard.yaml", field=ASSET_LICENSE_LEDGER)
        recover_chart_asset_binding(project_dir)
        if (revision_root / "workflow/pending-hook-outro.yaml").exists():
            raise validation_error(
                "submit_medical",
                "medical.pending_hook_outro",
                Target(file="storyboard/storyboard.yaml", field="workflow/pending-hook-outro.yaml"),
                "medical gate refuses pending hook/outro authoring",
                revision=rev_id,
            )
        try:
            manifest = load_asset_manifest(revision_root / "assets" / "asset-manifest.yaml")
            validate_asset_manifest(revision_root, manifest)
        except IncidentError:
            raise
        except AssetIntegrityError as error:
            raise _AssetIntegrityIncidentError(
                Incident(rev_id, "submit_medical", "needs_asset.integrity", assets_target,
                         "", "deterministic_data", str(error))
            ) from error
        except FileNotFoundError as error:
            raise _missing_data_error(rev_id, "needs_asset.manifest", assets_target, str(error)) from error
        except (ValueError, yaml.YAMLError) as error:
            raise validation_error(
                "submit_medical", "needs_asset.manifest", assets_target, str(error), revision=rev_id,
            ) from error
        hardened_highlights = [
            asset
            for asset in manifest.assets
            if asset.kind is AssetKind.EVIDENCE_HIGHLIGHT and asset.rights_required
        ]
        try:
            storyboard = Storyboard.model_validate(
                read_yaml(revision_root / "storyboard/storyboard.yaml")
            )
        except IncidentError:
            raise
        except FileNotFoundError as error:
            raise _missing_data_error(rev_id, "medical.storyboard", board_target, str(error)) from error
        except (ValueError, yaml.YAMLError) as error:
            raise validation_error(
                "submit_medical", "medical.storyboard", board_target, str(error), revision=rev_id,
            ) from error
        if storyboard.quality_profile == "r5_v1":
            r5_target = Target(file="storyboard/storyboard.yaml", field=R5_CATALOG)
            try:
                load_r5_revision_assets(revision_root, storyboard)
            except IncidentError:
                raise
            except FileNotFoundError as error:
                raise _missing_data_error(rev_id, "needs_asset.r5_catalog", r5_target, str(error)) from error
            except (ValueError, yaml.YAMLError) as error:
                raise validation_error(
                    "submit_medical", "needs_asset.r5_catalog", r5_target, str(error), revision=rev_id,
                ) from error
        try:
            validate_visual_budget(storyboard, manifest)
        except IncidentError:
            raise
        except ValueError as error:
            raise validation_error(
                "submit_medical",
                "medical.visual_budget",
                Target(file="storyboard/storyboard.yaml", field="visual_budget"),
                str(error),
                revision=rev_id,
            ) from error
        try:
            script = Script.model_validate(read_yaml(revision_root / "script/script.yaml"))
        except IncidentError:
            raise
        except (ValueError, yaml.YAMLError) as error:
            raise validation_error(
                "submit_medical",
                "medical.script",
                Target(file="script/script.yaml"),
                str(error),
                revision=rev_id,
            ) from error
        from healthvideo.domain.clip_plan import validate_clip_script
        from healthvideo.domain.quality_standards import validate_pb_storyboard
        from healthvideo.project_codes import is_myth_rebuttal_project
        from healthvideo.qa.script import review_pb_script

        is_pb = is_myth_rebuttal_project(project_dir)
        if is_pb:
            pb_script_errors = [
                issue for issue in review_pb_script(script, project_dir=project_dir)
                if issue.severity == "error"
            ]
            if pb_script_errors:
                first_pb = pb_script_errors[0]
                raise validation_error(
                    "submit_medical",
                    f"medical.{first_pb.code}",
                    Target(file="script/script.yaml"),
                    first_pb.message,
                    revision=rev_id,
                )
        distribution = revision_distribution(revision_root)
        try:
            validate_clip_script(script, storyboard, distribution=distribution)
        except IncidentError:
            raise
        except ValueError as error:
            raise validation_error(
                "submit_medical",
                "medical.clip_script",
                Target(file="storyboard/storyboard.yaml", field="clip_script"),
                str(error),
                revision=rev_id,
            ) from error
        if storyboard.quality_profile == "r5_v1":
            try:
                validate_r5_contract(storyboard, script, is_pb=is_pb)
                # Same timing source as submission (measured draft voice, else estimate); a raw
                # agent-frame check here let a submitted draft fail approval on S17 (PYH-001).
                from healthvideo.workflows.draft import validate_estimated_layout

                validate_estimated_layout(project_dir, script, storyboard, manifest)
            except IncidentError:
                raise
            except ValueError as error:
                raise validation_error(
                    "submit_medical",
                    "medical.r5_contract",
                    board_target,
                    str(error),
                    revision=rev_id,
                ) from error
        elif is_pb:
            validate_pb_storyboard(storyboard, script)
        try:
            validate_hook_outro(script, storyboard, require_brand=True, allow_line_references=True)
        except IncidentError:
            raise
        except ValueError as error:
            raise validation_error(
                "submit_medical",
                "medical.hook_outro",
                Target(file="storyboard/storyboard.yaml", field="hook_outro"),
                str(error),
                revision=rev_id,
            ) from error
        if storyboard.format_profile == "youtube_long":
            if distribution == SERIES_DISTRIBUTION:
                from healthvideo.workflows.shorts_plan import (
                    save_estimated_series_plan,
                    shorts_plan_ready,
                )

                ledger = read_yaml(revision_root / "evidence/ledger.yaml")
                outline_target = Target(file=OUTLINE_ARTIFACT)
                try:
                    outline = Outline.model_validate(read_yaml(revision_root / OUTLINE_ARTIFACT))
                    validate_outline(outline, storyboard, {claim["id"] for claim in ledger.get("claims", [])})
                except IncidentError:
                    raise
                except FileNotFoundError as error:
                    raise _missing_data_error(rev_id, "medical.outline", outline_target, str(error)) from error
                except (ValueError, yaml.YAMLError) as error:
                    raise validation_error(
                        "submit_medical", "medical.outline", outline_target, str(error), revision=rev_id,
                    ) from error
                if not shorts_plan_ready(project_dir):
                    save_estimated_series_plan(project_dir)
            elif distribution == TIKTOK_FULL_DISTRIBUTION:
                ledger = read_yaml(revision_root / "evidence/ledger.yaml")
                outline_target = Target(file=OUTLINE_ARTIFACT)
                try:
                    outline = Outline.model_validate(read_yaml(revision_root / OUTLINE_ARTIFACT))
                    validate_outline(outline, storyboard, {claim["id"] for claim in ledger.get("claims", [])})
                except IncidentError:
                    raise
                except FileNotFoundError as error:
                    raise _missing_data_error(rev_id, "medical.outline", outline_target, str(error)) from error
                except (ValueError, yaml.YAMLError) as error:
                    raise validation_error(
                        "submit_medical", "medical.outline", outline_target, str(error), revision=rev_id,
                    ) from error
                # R5 boards already ran validate_estimated_layout (on vertical_full) above;
                # run the same vertical_full pre-gate layout/visual-budget/TS checks for non-R5 too.
                if storyboard.quality_profile != "r5_v1":
                    from healthvideo.workflows.draft import validate_estimated_layout

                    try:
                        validate_estimated_layout(project_dir, script, storyboard, manifest)
                    except IncidentError:
                        raise
                    except ValueError as error:
                        raise validation_error(
                            "submit_medical", "medical.vertical_full", board_target, str(error), revision=rev_id,
                        ) from error
            else:
                clip_target = Target(file="storyboard/storyboard.yaml", field=CLIP_PLAN_ARTIFACT)
                try:
                    # The medical approval record does not exist yet while this gate is being approved.
                    load_clip_scenes(revision_root, storyboard, require_medical_approval=False)
                except IncidentError:
                    raise
                except FileNotFoundError as error:
                    missing_outline = OUTLINE_ARTIFACT in str(error)
                    raise _missing_data_error(
                        rev_id,
                        "medical.outline" if missing_outline else "medical.clip_plan",
                        Target(file=OUTLINE_ARTIFACT) if missing_outline else clip_target,
                        str(error),
                    ) from error
                except (ValueError, yaml.YAMLError) as error:
                    raise validation_error(
                        "submit_medical", "medical.clip_plan", clip_target, str(error), revision=rev_id,
                    ) from error
        try:
            referenced_storyboard_assets(revision_root, with_shot_illustrations(storyboard, manifest), manifest)
        except IncidentError:
            raise
        except FileNotFoundError as error:
            raise _missing_data_error(rev_id, "needs_asset.missing", assets_target, str(error)) from error
        except (ValueError, yaml.YAMLError) as error:
            is_license = "license ledger" in str(error).casefold()
            raise validation_error(
                "submit_medical",
                "needs_asset.license_ledger" if is_license else "medical.assets",
                rights_target if is_license else assets_target,
                str(error),
                revision=rev_id,
            ) from error
        if script.format_profile == "hook_outro_v1" or any(
            scene.source_card is not None or scene.on_screen_text is not None
            for scene in storyboard.scenes
        ):
            try:
                resolve_citations(
                    script,
                    read_yaml(revision_root / "evidence/ledger.yaml"),
                    storyboard.scenes,
                    strict_line_ids=script.format_profile == "hook_outro_v1",
                )
            except IncidentError:
                raise
            except SceneCitationError as error:
                raise validation_error(
                    "submit_medical",
                    "medical.citations",
                    Target(file="storyboard/storyboard.yaml", scene=error.scene, field=error.field),
                    str(error),
                    revision=rev_id,
                ) from error
            except ValueError as error:
                raise validation_error(
                    "submit_medical",
                    "medical.citations",
                    Target(file="storyboard/storyboard.yaml", field="citations"),
                    str(error),
                    revision=rev_id,
                ) from error
        highlight_target = Target(file="storyboard/storyboard.yaml", field="evidence_highlight")
        for asset in hardened_highlights:
            if not any(
                scene.evidence_highlight is not None
                and scene.evidence_highlight.image == asset.path
                and scene.evidence_highlight.source_id == asset.source
                and scene.evidence_highlight.page is not None
                and scene.evidence_highlight.crop_x is not None
                for scene in storyboard.scenes
            ):
                raise validation_error(
                    "submit_medical",
                    "needs_asset.highlight_provenance",
                    highlight_target,
                    "medical gate needs complete highlight crop provenance",
                    revision=rev_id,
                )
        for scene in storyboard.scenes:
            highlight = scene.evidence_highlight
            if highlight is None or highlight.crop_x is None:
                continue
            if not any(
                asset.path == highlight.image
                and asset.kind is AssetKind.EVIDENCE_HIGHLIGHT
                and asset.rights_required
                and asset.source == highlight.source_id
                for asset in hardened_highlights
            ):
                raise validation_error(
                    "submit_medical",
                    "needs_asset.highlight_provenance",
                    Target(file="storyboard/storyboard.yaml", scene=scene.id, field="evidence_highlight"),
                    "medical gate needs complete highlight crop provenance",
                    revision=rev_id,
                )
        rights_path = revision_root / ASSET_LICENSE_LEDGER
        if (
            any(
                asset.kind is AssetKind.DATA_CHART or asset.rights_required
                for asset in manifest.assets
            )
            and not rights_path.is_file()
        ):
            raise _missing_data_error(
                rev_id,
                "needs_asset.license_ledger",
                rights_target,
                "medical gate needs asset license ledger",
            )
        if rights_path.is_file():
            try:
                validate_license_ledger(
                    manifest,
                    LicenseLedger.model_validate(read_yaml(rights_path)),
                    revision_root.name,
                )
            except IncidentError:
                raise
            except (ValueError, yaml.YAMLError) as error:
                raise validation_error(
                    "submit_medical",
                    "needs_asset.license_ledger",
                    rights_target,
                    str(error),
                    revision=rev_id,
                ) from error
        pronunciation_module.load_pronunciation_lexicon(
            pronunciation_module.PRONUNCIATION_PROFILE_PATH
        )

    if external:
        script_review.require_passed_review(project_dir)
    return _validated_gate_hashes(project_dir, revision_root, GateKind.MEDICAL)


def approve_gate(
    project_dir: Path, kind: GateKind, *, reviewer: str, note: str = "", now: datetime,
    accept_pronunciation: bool = False, pronunciation_pin: str | None = None,
    pin_file: Path | None = None,
    doctor_pin: str | None = None,
) -> GateApprovalRecord:
    """Approve `kind`'s gate: validate, hash, write the record once, advance state."""
    project = _load_project(project_dir)
    revision_root = _revision_root(project_dir, project)
    pronunciation_acceptance = None
    approval_path = revision_root / _GATE_APPROVAL_ARTIFACT[kind]
    if approval_path.is_file():
        raise FileExistsError(
            f"{kind.value} gate already approved for revision {project.active_revision}"
        )

    expected = _GATE_OPEN_STATE[kind]
    if project.state is not expected:
        raise ValueError(f"{kind.value} gate requires project state {expected.value}")

    from healthvideo.workflows.external_revision import (
        is_external,
        validate_render,
    )

    external = is_external(revision_root)
    if external and (not doctor_pin or not verify_pin(doctor_pin, path=pin_file)):
        raise ValueError('Bản dựng ngoài cần PIN bác sĩ đúng để duyệt cổng')
    warnings = []
    if kind is GateKind.MEDICAL:
        paths, artifact_hashes = validate_medical_gate(project_dir, revision_root)
    else:
        if external:
            from healthvideo.workflows.produce import (
                _ensure_v2_medical_approval_current,
            )

            _ensure_v2_medical_approval_current(revision_root)
            validate_render(revision_root)
        if not external and read_yaml(revision_root / "storyboard/storyboard.yaml").get("quality_profile") == "r5_v1":
            approval = GateApprovalRecord.model_validate(read_yaml(revision_root / MEDICAL_APPROVAL_ARTIFACT))
            check = verify_approval_hashes(revision_root, approval)
            if not check["valid"]:
                raise ValueError(f"R5 video gate requires current medical approval: {check['message']}")
            validate_r5_render_report(revision_root)
            if sha256_file(revision_root / R5_QUALITY_REPORT) != sha256_file(revision_root / "renders/quality-report.json"):
                raise ValueError("R5 quality report is stale")
        pronunciation_acceptance = _check_video_qa(
            revision_root, accept_pronunciation=accept_pronunciation,
            pronunciation_pin=pronunciation_pin, pin_file=pin_file,
        )
        posts_path = revision_root / POSTS_ARTIFACT
        if not posts_path.is_file():
            raise _MissingPostsError(
                f"video gate needs artifacts: {POSTS_ARTIFACT}"
            )
        post_errors = check_revision_posts(
            revision_root,
            require_medical_approval=False,
            check_thumbnail_prompt=False,
        )
        if post_errors:
            raise ValueError(
                "video gate refuses invalid posts/posts.yaml: "
                + "; ".join(post_errors)
            )

        if external:
            from healthvideo.workflows import product_review, script_review

            script_review.require_passed_review(project_dir)
            product_review.require_passed_review(project_dir)
        paths, artifact_hashes = _validated_gate_hashes(project_dir, revision_root, kind)

    if kind is GateKind.VIDEO:
        warnings = refresh_presentation_warnings(revision_root)
    record = GateApprovalRecord(
        kind=kind,
        reviewer=reviewer,
        reviewed_at=now,
        artifact_hashes=artifact_hashes,
        hash_scheme=CURRENT_HASH_SCHEME,
        note=note,
        pronunciation_acceptance=pronunciation_acceptance,
    )
    write_yaml_once(approval_path, record.model_dump(mode="json"))
    if kind is GateKind.MEDICAL:
        _save_pronunciation_snapshot(revision_root, paths, artifact_hashes)

    context = TransitionContext(
        active_revision=project.active_revision,
        current_input_hash=canonical_json_hash(artifact_hashes),
        validated_artifacts=frozenset({_GATE_APPROVAL_ARTIFACT[kind]}),
    )
    changed = transition_v2(project, _GATE_APPROVED_STATE[kind], context)
    write_yaml_atomic(project_dir / "project.yaml", changed.model_dump(mode="json"))
    _record_presentation_decisions(project_dir, warnings, now)
    remember(project_dir, gate=kind.value, revision=project.active_revision,
             kind="approve_note", text=note, reviewer=reviewer, at=now)
    return record


def motion_qa_violations(revision_root: Path) -> list[dict[str, Any]]:
    """Return ordered per-scene motion QA violations from ``motion-report.json``."""
    report_path = revision_root / 'reviews/motion-report.json'
    if not report_path.is_file():
        fallback = revision_root / 'renders/motion-report.json'
        report_path = fallback if fallback.is_file() else report_path
    if not report_path.is_file():
        return []
    try:
        report = read_yaml(report_path)
    except (OSError, ValueError, TypeError, yaml.YAMLError):
        return []
    if not isinstance(report, Mapping):
        return []
    raw_scenes = report.get('scenes_with_violation')
    if not isinstance(raw_scenes, list) or not raw_scenes:
        return []
    ordered_scenes: list[str] = []
    seen: set[str] = set()
    for item in raw_scenes:
        if isinstance(item, str) and item and item not in seen:
            seen.add(item)
            ordered_scenes.append(item)
    if not ordered_scenes:
        return []
    limits = report.get('limits') if isinstance(report.get('limits'), Mapping) else {}
    default_limit = limits.get('default_s')
    worst_by_scene: dict[str, dict[str, Any]] = {}
    for run in report.get('static_runs') or ():
        if not isinstance(run, Mapping):
            continue
        for overlap in run.get('scene_overlaps') or ():
            if not isinstance(overlap, Mapping) or overlap.get('exceeded') is not True:
                continue
            sid = overlap.get('scene_id')
            if not isinstance(sid, str) or not sid:
                continue
            duration = float(overlap.get('duration_s') or 0.0)
            prev = worst_by_scene.get(sid)
            if prev is None or duration > float(prev.get('duration_s') or 0.0):
                worst_by_scene[sid] = {
                    'scene_id': sid,
                    'duration_s': duration,
                    'limit_s': overlap.get('limit_s', default_limit),
                    'start_s': overlap.get('start_s'),
                    'end_s': overlap.get('end_s'),
                    'visual': overlap.get('visual'),
                }
    result: list[dict[str, Any]] = []
    for sid in ordered_scenes:
        if sid in worst_by_scene:
            result.append(worst_by_scene[sid])
        else:
            result.append({
                'scene_id': sid,
                'duration_s': None,
                'limit_s': default_limit,
                'start_s': None,
                'end_s': None,
                'visual': None,
            })
    return result


def _qa_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


@lru_cache(maxsize=32)
def _render_hash(video: Path, size: int, modified: int, changed: int) -> str:
    return sha256_file(video)


def _warning_report(revision_root: Path) -> dict[str, Any]:
    video = revision_root / 'renders/video.mp4'
    report = _qa_json(revision_root / PRESENTATION_WARNINGS)
    if not report:
        return {}
    try:
        stat = video.stat()
        digest = _render_hash(video, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    except OSError:
        return {}
    return report if report.get('video_sha256') == digest else {}


def video_qa_warnings(revision_root: Path) -> list[dict[str, Any]]:
    """Read presentation evidence belonging to the current cut."""
    return _warning_report(revision_root).get('warnings', [])


def d1_text_fraction_reason(percent, limit, scene_seconds=None) -> str:
    """D1 is a whole-video ratio; each scene row names its own share (PYH-004 2026-12-12:
    30 scenes showed the identical "45,2%" line as if each scene were 45% text)."""
    text = f"Tỷ lệ chữ thuần cả video {str(percent).replace('.', ',')}%, giới hạn {limit}%."
    if isinstance(scene_seconds, int | float) and scene_seconds > 0:
        text += f" Cảnh này góp {_fmt_vi(scene_seconds)} s chữ."
    return text


def _warning_time(seconds: float) -> str:
    minutes, remaining = divmod(int(seconds), 60)
    return f'{minutes:02d}:{remaining:02d}'


def _fmt_vi(value: float, digits: int = 1) -> str:
    return f'{round(float(value), digits):g}'.replace('.', ',')


def _warning_rows(revision_root: Path, digest: str) -> list[dict[str, Any]]:
    from healthvideo.domain.quality_standards import (
        D1_MAX_TEXT_PERCENT,
        D1_MAX_TEXT_SECONDS,
        D2_ACTION_STEP_SECONDS,
        D2_LONG_SHOT_MIN_STEPS,
        D2_LONG_SHOT_SECONDS,
        D2_MECHANISM_MEDIAN_SECONDS,
        D2_STORY_MEDIAN_SECONDS,
        D2_STORY_P90_MAX_SECONDS,
        illustration_integrity_findings,
        render_input_presentation_findings,
    )
    from healthvideo.render.quality import d1_scene_contributions
    from healthvideo.workflows.incidents import IncidentError
    from healthvideo.workflows.storyboard_design import presentation_contract_findings

    data = _qa_json(revision_root / 'renders/render-input.json')
    timing = _qa_json(revision_root / 'renders/scene-timing.json')
    fps = data.get('fps') or timing.get('fps') or 30
    frames = {
        row['scene_id' if 'scene_id' in row else 'id']: (
            row['start_frame'] / fps, (row['start_frame'] + row['duration_frames']) / fps,
        )
        for row in (data.get('scenes') or timing.get('scenes') or ())
    }
    rows: list[dict[str, Any]] = []

    def add(rule: str, scene: str, reason: str, measurement: dict, start=None, end=None) -> None:
        if not isinstance(scene, str) or not re.fullmatch(r'[A-Za-z0-9_-]+', scene):
            return
        scene_start, scene_end = frames.get(scene, (None, None))
        start = scene_start if start is None else max(start, scene_start or 0)
        end = scene_end if end is None else min(end, scene_end if scene_end is not None else end)
        if start is None or end is None or start >= end:
            return
        row = {
            'rule': rule, 'scene_id': scene, 'reason': reason, 'measurement': measurement,
            'start_s': start, 'end_s': end, 'start': _warning_time(start), 'end': _warning_time(end),
        }
        if row not in rows:
            rows.append(row)

    motion = _qa_json(revision_root / 'reviews/motion-report.json') or _qa_json(
        revision_root / 'renders/motion-report.json',
    )
    rendered_motion = bool(motion) and motion.get('video_sha256', digest) == digest
    if rendered_motion:
        for item in motion_qa_violations(revision_root):
            duration, limit = item['duration_s'], item['limit_s']
            reason = 'Cảnh đứng hình quá giới hạn.'
            if duration is not None and limit is not None:
                reason = f'Đứng yên {_fmt_vi(duration)} s, giới hạn {_fmt_vi(limit)} s.'
            add('motion', item['scene_id'], reason, {'duration_s': duration, 'limit_s': limit},
                item['start_s'], item['end_s'])

    # Use real measurements wherever a rendered R5 report is available.
    findings = [
        row for row in presentation_contract_findings(revision_root)
        if is_presentation_warning(row.get('rule'))
        and not (rendered_motion and row['rule'].startswith('r5.motion.'))
    ]
    board_path = revision_root / 'storyboard/storyboard.yaml'
    manifest_path = revision_root / 'assets/asset-manifest.yaml'
    if data.get('quality_profile') == 'r5_v1' and board_path.is_file() and manifest_path.is_file():
        try:
            board = Storyboard.model_validate(read_yaml(board_path), context={'allow_legacy_render_parity': True})
            manifest = load_asset_manifest(manifest_path)
        except (OSError, TypeError, ValueError, yaml.YAMLError):
            board = None
            manifest = None
        if board is not None and manifest is not None:
            findings.extend(
                row for row in illustration_integrity_findings(board, manifest, revision_root=revision_root)
                if row.get('severity') == 'warning' and is_presentation_warning(row.get('rule'))
            )
    report = None
    if data.get('quality_profile') == 'r5_v1':
        try:
            # Runtime findings are deliberately excluded from the saved quality report.
            # Re-measure the aligned render input to retain individual D1/D2 intervals.
            report = measure_r5_quality(resolve_r5_shots(RenderInput.model_validate(data)))
            measured_findings = validate_rendered_r5_quality(report)
        except (IncidentError, ValueError):
            # Legacy evidence may predate the current render schema. Gate validation is separate.
            report = None
        else:
            findings = [row for row in findings if not row['rule'].startswith(('r5.d1.', 'r5.d2.'))]
            for index, row in enumerate(measured_findings):
                interval = (re.search(r'frame \[(\d+),(\d+)\)', report.issues[index])
                            if index < len(report.issues) else None)
                findings.append({**row, **({
                    'start_frame': int(interval[1]), 'end_frame': int(interval[2]),
                } if interval else {})})
    if data.get('quality_profile') == 'r5_v1':
        findings.extend(
            row for row in render_input_presentation_findings(data) if is_presentation_warning(row.get('rule'))
        )
    text_by_scene = {c.scene_id: c.text_frames / fps for c in d1_scene_contributions(report)} if report else {}
    labels = {
        'visual.illustration_reuse': 'Ảnh minh họa đã dùng ở cảnh khác.',
        'visual.duplicate_bytes': 'Tệp ảnh trùng nội dung với ảnh minh họa khác.',
        'visual.illustration_prompt_mismatch': 'Ảnh minh họa chưa khớp nội dung lời đọc.',
        'visual.shared_prompt': 'Các ảnh minh họa dùng chung mô tả.',
        'visual.asset_reuse': 'Cùng một tài nguyên hình xuất hiện ở nhiều cảnh.',
        'visual.storyshot_share': 'Tỷ lệ cảnh kể chuyện bằng hình vượt giới hạn.',
        'r5.visual_gap': 'Khoảng trống thay đổi hình quá 6 s.',
        'r5.d1.continuous_text': 'Chữ hiển thị liên tục quá lâu.',
        'r5.d2.long_shot': 'Cảnh cơ chế dài cần lý do và đủ bước nhân quả.',
        'r5.d2.step_duration': 'Thời lượng bước nhân quả ngoài khoảng quy định.',
        'r5.d2.step_onsets': 'Khoảng cách giữa hai bước nhân quả ngoài khoảng quy định.',
        'r5.d2.causal_gap': 'Khoảng trống giữa các chuyển động nhân quả quá dài.',
    }
    for finding in findings:
        rule = finding['rule']
        scenes = finding.get('scenes') or ()
        measurement = {'chi_tiet': finding.get('message', '')}
        reason = labels.get(rule, 'Thời lượng hiển thị chữ ngoài giới hạn.')
        if rule == 'r5.d1.text_fraction':
            percent = (round(report.numerator_frames * 100 / max(1, report.denominator_frames), 1)
                       if report else finding.get('d1_percent'))
            measurement.update(percent=percent, limit_percent=D1_MAX_TEXT_PERCENT)
            reason = d1_text_fraction_reason(percent, D1_MAX_TEXT_PERCENT)
        elif rule.endswith(('.median', '.p90')):
            kind = rule.split('.')[2]
            intervals = [shot for shot in report.shot_intervals if shot.kind == kind] if report else []
            scenes = list(dict.fromkeys(shot.scene_id for shot in intervals)) or scenes or list(frames)
            if report:
                stats = getattr(report, kind)
                if rule.endswith('.p90'):
                    measurement.update(p90_s=stats.p90_seconds, limit_s=D2_STORY_P90_MAX_SECONDS)
                    reason = (
                        f'P90 nhịp kể là {_fmt_vi(stats.p90_seconds)} s, '
                        f'giới hạn {_fmt_vi(D2_STORY_P90_MAX_SECONDS)} s.'
                    )
                else:
                    bounds = D2_STORY_MEDIAN_SECONDS if kind == 'story' else D2_MECHANISM_MEDIAN_SECONDS
                    measurement.update(median_s=stats.median_seconds, bounds_s=list(bounds))
                    reason = (
                        f'Trung vị thời lượng shot là {_fmt_vi(stats.median_seconds)} s, '
                        f'khoảng {_fmt_vi(bounds[0])}–{_fmt_vi(bounds[1])} s.'
                    )
        elif rule.startswith('r5.motion.'):
            est_dur = finding.get('estimated_static_s')
            est_lim = finding.get('limit_s')
            reason = (
                f'Ước tính đứng yên {_fmt_vi(est_dur)} s, giới hạn {_fmt_vi(est_lim)} s.'
                if est_dur is not None and est_lim is not None
                else 'Ước tính cảnh đứng hình quá giới hạn.'
            )
            measurement.update(duration_s=est_dur, limit_s=est_lim)
        elif rule == 'r5.visual_gap':
            measurement['limit_s'] = D2_ACTION_STEP_SECONDS[1]
        elif rule.startswith('r5.d1.'):
            measurement['limit_s'] = D1_MAX_TEXT_SECONDS
        elif rule == 'r5.d2.long_shot':
            measurement.update(limit_s=D2_LONG_SHOT_SECONDS, min_steps=D2_LONG_SHOT_MIN_STEPS)
        elif rule.startswith('r5.d2.'):
            measurement['bounds_s'] = list(D2_ACTION_STEP_SECONDS)
        elif rule == 'visual.illustration_reuse':
            measurement.update(min_scene_count=2, limit_scene_count=1)
        elif rule == 'visual.duplicate_bytes':
            measurement['matching_files'] = 2
        elif rule == 'visual.shared_prompt':
            measurement['matching_prompts'] = 2
        if rule.startswith('visual.'):
            raw_msg = str(finding.get('message') or '')
            asset_match = re.search(r"'([^']+)'", raw_msg)
            share_match = re.search(r'(\d+/\d+\s*\([^)]+\))\s*vượt ngưỡng\s*([^;,.]+)', raw_msg)
            if rule == 'visual.storyshot_share' and share_match:
                reason = (
                    f'Tỷ lệ StoryShot {share_match.group(1).replace(".", ",")} '
                    f'vượt ngưỡng {share_match.group(2).strip()}.'
                )
            elif asset_match:
                asset_name = Path(asset_match.group(1)).name
                base = labels.get(rule, 'Tiêu chí hình minh họa chưa đạt.').rstrip('.')
                reason = f'{base} ({asset_name}).'
        for scene in scenes:
            details = dict(measurement)
            scene_reason = reason
            if rule == 'r5.d1.text_fraction':
                details['scene_text_s'] = text_by_scene.get(scene, (finding.get('d1_scene_seconds') or {}).get(scene))
                scene_reason = d1_text_fraction_reason(percent, D1_MAX_TEXT_PERCENT, details['scene_text_s'])
            shot = next((shot for shot in (report.shot_intervals if report else ())
                         if shot.scene_id == scene and shot.shot_id == finding.get('shot')), None)
            start = shot.start_frame / fps if shot else None
            end = shot.end_frame / fps if shot else None
            if scene in frames and 'start_frame' in finding:
                start = frames[scene][0] + finding['start_frame'] / fps
                end = frames[scene][0] + finding['end_frame'] / fps
                seconds = (finding['end_frame'] - finding['start_frame']) / fps
                details['duration_s'] = round(seconds, 3)
                scene_reason = f'{scene_reason} Đo được {_fmt_vi(seconds, 2)} s.'
            if rule == 'r5.d1.text_fraction' and report and scene in frames:
                left, right = frames[scene]
                overlaps = [(max(left, section.start_frame / fps), min(right, section.end_frame / fps))
                            for section in report.text_union_intervals
                            if section.start_frame / fps < right and section.end_frame / fps > left]
                if overlaps:
                    start, end = max(overlaps, key=lambda pair: pair[1] - pair[0])
            add(rule, scene, scene_reason, details, start, end)

    # Some older QA records only retained the failed check without its scene report.
    qa = _qa_json(revision_root / 'reviews/video-qa.json')
    failed_checks = {
        key: value for key, value in qa.items()
        if is_presentation_warning(key) and isinstance(value, dict) and value.get('passed') is False
    }
    checks = qa.get('checks')
    failed_checks.update({
        key: {} for key, passed in (checks.items() if isinstance(checks, dict) else ())
        if is_presentation_warning(key) and passed is False and key not in failed_checks
    })
    existing_rules = {row['rule'] for row in rows}
    for rule, values in failed_checks.items():
        if rule not in existing_rules:
            for scene in values.get('scenes') or frames:
                add(rule, scene, labels.get(rule, 'Báo cáo QA ghi nhận tiêu chí trình bày chưa đạt.'), values)
    pr_rows, _ = _product_review_warning_rows(revision_root, frames)
    for row in pr_rows:
        if row not in rows:
            rows.append(row)
    return sorted(rows, key=lambda row: (row['start_s'], row['scene_id'], row['rule'], row.get('issue_id', '')))


def _project_dir_for_revision(revision_root: Path) -> Path | None:
    candidate = revision_root.parent.parent
    return candidate if (candidate / 'project.yaml').is_file() else None


def _product_review_warning_rows(
    revision_root: Path,
    frames: Mapping[str, tuple[float, float]],
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Convert exhausted Trạm 12 presentation-only issues into 3D.55 warning rows."""
    from healthvideo.workflows import product_review, visual_evidence

    eligible, issues = product_review.exhausted_presentation_warnings_for_revision(
        revision_root,
        project_dir=_project_dir_for_revision(revision_root),
        recover=False,
    )
    if not eligible or not issues:
        return [], {}
    rows: list[dict[str, Any]] = []
    meta_by_key: dict[str, dict[str, Any]] = {}
    for issue in issues:
        at = str(issue.get('at') or '').strip()
        issue_id = str(issue.get('issue_id') or '').strip()
        problem = str(issue.get('problem') or '').strip()
        criterion = str(issue.get('criterion') or '').strip()
        scene_ids = visual_evidence.parse_scene_ids(at)
        clip_match = re.search(r'\b(CL\d{2})\b', f'{at} {problem}')
        clip_id = clip_match.group(1) if clip_match else None
        if scene_ids:
            scene_id = scene_ids[0]
        elif clip_id:
            scene_id = clip_id
        elif at.casefold() in {'posts', 'posts/posts.yaml', 'description', 'mô tả'} or criterion == 'bai_dang':
            scene_id = 'posts'
        else:
            cleaned = re.sub(r'[^A-Za-z0-9_-]+', '_', at).strip('_')
            scene_id = cleaned or 'product'

        explicit_ts = visual_evidence.parse_timestamps_seconds(at)
        if scene_id in frames:
            scene_start, scene_end = frames[scene_id]
            if explicit_ts and scene_start <= explicit_ts[0] < scene_end:
                start_s, end_s = float(explicit_ts[0]), float(scene_end)
            else:
                start_s, end_s = float(scene_start), float(scene_end)
        elif explicit_ts:
            start_s, end_s = float(explicit_ts[0]), float(explicit_ts[0] + 5.0)
        else:
            start_s, end_s = 0.0, 0.0

        reason = f'{issue_id}: {problem}' if issue_id else problem
        measurement: dict[str, Any] = {
            'source': 'product_review',
            'issue_id': issue_id,
            'criterion': criterion,
            'at': at,
            'chi_tiet': problem,
        }
        if issue.get('fix'):
            measurement['fix'] = str(issue['fix']).strip()
        row = {
            'rule': 'product_review.presentation',
            'source': 'product_review',
            'issue_id': issue_id,
            'scene_id': scene_id,
            'reason': reason,
            'measurement': measurement,
            'start_s': start_s,
            'end_s': end_s,
            'start': _warning_time(start_s),
            'end': _warning_time(end_s),
        }
        rows.append(row)
        meta_by_key[f"{scene_id}|{row['start']}|{issue_id}"] = {
            'clip_id': clip_id,
            'evidence_frames': tuple(
                str(p) for p in (issue.get('evidence_frames') or ()) if isinstance(p, str) and p.strip()
            ),
            'problem': problem,
        }
    return rows, meta_by_key


def _save_warning_thumbnail_jpeg(image: Any, target: Path) -> bool:
    from PIL import Image

    try:
        rgb = image.convert('RGB')
        if rgb.width > 320:
            height = max(2, round(rgb.height * 320 / rgb.width))
            if height % 2:
                height += 1
            rgb = rgb.resize((320, height), Image.Resampling.LANCZOS)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_target = target.with_suffix('.jpg.tmp')
        try:
            rgb.save(tmp_target, format='JPEG', quality=85)
            os.replace(tmp_target, target)
        finally:
            tmp_target.unlink(missing_ok=True)
        return True
    except (OSError, ValueError):
        return False


def _frame_from_review_frames(
    revision_root: Path,
    row: Mapping[str, Any],
    digest: str,
    target: Path,
    *,
    allow_unverified_hash: bool,
    meta: Mapping[str, Any],
) -> bool:
    """Extract a cropped thumbnail from existing ``renders/review-frames`` contact sheets if available."""
    from PIL import Image

    from healthvideo.workflows.review_frames import (
        CLIP_SHEET_COLS,
        CLIP_SHEET_FRAME_COUNT,
        CLIP_SHEET_ROWS,
        LABEL_STRIP_HEIGHT,
        sample_keyframes,
    )

    review_dir = revision_root / 'renders' / 'review-frames' / 'long'
    if not review_dir.is_dir():
        return False

    long_index = _qa_json(review_dir / 'index.json')
    index_sha = str(long_index.get('video_sha256') or '')
    if index_sha and index_sha != digest and not allow_unverified_hash:
        return False

    scene_id = str(row.get('scene_id') or '')
    start_s = float(row.get('start_s') or 0.0)
    clip_id = meta.get('clip_id')
    if clip_id:
        clip_sheet = review_dir / 'clips' / f'{clip_id}.png'
        if clip_sheet.is_file():
            cell_idx: int | None = None
            clip_input_path = revision_root / 'renders' / 'clips' / f'{clip_id}.render-input.json'
            if clip_input_path.is_file():
                try:
                    clip_data = RenderInput.model_validate_json(clip_input_path.read_text(encoding='utf-8'))
                    clip_samples = sample_keyframes(clip_data, count=CLIP_SHEET_FRAME_COUNT)
                    for idx, sample in enumerate(clip_samples):
                        if sample.scene_id == scene_id:
                            cell_idx = idx
                            break
                except (OSError, ValueError):
                    cell_idx = None
            if cell_idx is None:
                cell_match = re.search(r'\bô\s*(\d)\b', str(meta.get('problem') or ''), re.IGNORECASE)
                if cell_match:
                    parsed = int(cell_match.group(1))
                    if 0 <= parsed < CLIP_SHEET_COLS * CLIP_SHEET_ROWS:
                        cell_idx = parsed
            try:
                with Image.open(clip_sheet) as sheet:
                    if cell_idx is not None:
                        cell_w = sheet.width // CLIP_SHEET_COLS
                        cell_h = sheet.height // CLIP_SHEET_ROWS
                        frame_h = max(1, cell_h - LABEL_STRIP_HEIGHT)
                        x = (cell_idx % CLIP_SHEET_COLS) * cell_w
                        y = (cell_idx // CLIP_SHEET_COLS) * cell_h
                        crop = sheet.crop((x, y, x + cell_w, y + frame_h))
                        if _save_warning_thumbnail_jpeg(crop, target):
                            return True
                    elif _save_warning_thumbnail_jpeg(sheet, target):
                        return True
            except (OSError, ValueError):
                pass

    best: tuple[float, Path, int] | None = None
    for sub in (review_dir, review_dir / 'hook-transitions', review_dir / 'mechanism'):
        idx_data = _qa_json(sub / 'index.json')
        if not idx_data:
            continue
        sub_sha = str(idx_data.get('video_sha256') or '')
        if sub_sha and sub_sha != digest and not allow_unverified_hash:
            continue
        for entry in idx_data.get('frames') or ():
            if not isinstance(entry, Mapping) or entry.get('scene_id') != scene_id:
                continue
            sheet_name = str(entry.get('sheet') or '')
            cell = entry.get('cell')
            if not sheet_name or not isinstance(cell, int) or not (0 <= cell < 8):
                continue
            sheet_path = sub / sheet_name
            if not sheet_path.is_file():
                continue
            dist = abs(float(entry.get('time') or 0.0) - start_s)
            if best is None or dist < best[0]:
                best = (dist, sheet_path, cell)

    if best is not None:
        _, sheet_path, cell = best
        try:
            with Image.open(sheet_path) as sheet:
                cell_w = sheet.width // 4
                cell_h = sheet.height // 2
                frame_h = max(1, cell_h - LABEL_STRIP_HEIGHT)
                x = (cell % 4) * cell_w
                y = (cell // 4) * cell_h
                crop = sheet.crop((x, y, x + cell_w, y + frame_h))
                if _save_warning_thumbnail_jpeg(crop, target):
                    return True
        except (OSError, ValueError):
            pass
    return False


def _frame_from_evidence_images(
    revision_root: Path,
    evidence_frames: tuple[str, ...],
    target: Path,
) -> bool:
    from PIL import Image

    rev_resolved = revision_root.resolve()
    for rel in evidence_frames:
        candidate = (revision_root / rel).resolve()
        if not candidate.is_relative_to(rev_resolved) or not candidate.is_file():
            continue
        try:
            with Image.open(candidate) as img:
                if _save_warning_thumbnail_jpeg(img, target):
                    return True
        except (OSError, ValueError):
            continue
    return False


def _clip_video_seek(revision_root: Path, clip_id: str, scene_id: str) -> tuple[Path, float] | None:
    from healthvideo.render.run import is_mp4_container

    clip_video = revision_root / 'renders' / 'clips' / f'{clip_id}.mp4'
    if not clip_video.is_file() or not is_mp4_container(clip_video):
        return None
    timing = _qa_json(revision_root / 'renders' / 'clips' / f'{clip_id}.scene-timing.json')
    for row in timing.get('audio_alignment') or ():
        if isinstance(row, Mapping) and row.get('scene_id') == scene_id:
            raw_ms = row.get('video_start_ms')
            if isinstance(raw_ms, (int, float)) and not isinstance(raw_ms, bool):
                return clip_video, max(0.0, float(raw_ms) / 1000.0)
    return None


def refresh_presentation_warnings(revision_root: Path) -> list[dict[str, Any]]:
    """Write the report and extract one small frame per scene/time, from this exact video."""
    from healthvideo.render.run import is_mp4_container
    from healthvideo.workflows import product_review

    video = revision_root / 'renders/video.mp4'
    if not video.is_file():
        return []
    extract_frames = is_mp4_container(video)
    pr_eligible, pr_issues = product_review.exhausted_presentation_warnings_for_revision(
        revision_root,
        project_dir=_project_dir_for_revision(revision_root),
        recover=False,
    )
    pr_fingerprint = canonical_json_hash(pr_issues) if pr_eligible else ''
    current = _warning_report(revision_root)
    if (
        current
        and str(current.get('product_review_fingerprint') or '') == pr_fingerprint
        and (not extract_frames or all(
            row.get('image') and (revision_root / row['image']).is_file() for row in current['warnings']
        ))
    ):
        return current['warnings']
    digest = sha256_file(video)
    data = _qa_json(revision_root / 'renders/render-input.json')
    timing = _qa_json(revision_root / 'renders/scene-timing.json')
    fps = data.get('fps') or timing.get('fps') or 30
    frames = {
        row['scene_id' if 'scene_id' in row else 'id']: (
            row['start_frame'] / fps, (row['start_frame'] + row['duration_frames']) / fps,
        )
        for row in (data.get('scenes') or timing.get('scenes') or ())
    }
    _, pr_meta = _product_review_warning_rows(revision_root, frames)
    rows = _warning_rows(revision_root, digest)
    images: dict[str, str | None] = {}
    for row in rows:
        issue_suffix = ''
        raw_iid = str(row.get('issue_id') or '').strip()
        if raw_iid and re.fullmatch(r'[A-Za-z0-9_-]+', raw_iid):
            issue_suffix = f'-{raw_iid}'
        filename = f"{row['scene_id']}-{row['start'].replace(':', '')}{issue_suffix}.jpg"
        target = revision_root / 'reviews' / 'warnings' / filename
        if filename not in images:
            meta = pr_meta.get(f"{row['scene_id']}|{row['start']}|{raw_iid}", {})
            extracted_path: str | None = None
            if row.get('source') == 'product_review' and _frame_from_review_frames(
                revision_root,
                row,
                digest,
                target,
                allow_unverified_hash=not extract_frames,
                meta=meta,
            ):
                extracted_path = target.relative_to(revision_root).as_posix()
            elif extract_frames:
                source_video = video
                seek_s = float(row['start_s'])
                if meta.get('clip_id'):
                    clip_seek = _clip_video_seek(revision_root, str(meta['clip_id']), str(row['scene_id']))
                    if clip_seek is not None:
                        source_video, seek_s = clip_seek
                try:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    frame = subprocess.run([
                        'ffmpeg', '-nostdin', '-v', 'error', '-ss', str(seek_s),
                        '-i', str(source_video), '-map', '0:v:0', '-frames:v', '1', '-vf',
                        'scale=320:-2', '-threads', '1', '-q:v', '4', '-f', 'image2pipe', '-vcodec', 'mjpeg', '-',
                    ], capture_output=True, check=True, timeout=20,
                        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)).stdout
                    if not frame:
                        raise ValueError('ffmpeg did not return a frame')
                    tmp_target = target.with_suffix('.jpg.tmp')
                    try:
                        tmp_target.write_bytes(frame)
                        os.replace(tmp_target, target)
                    finally:
                        tmp_target.unlink(missing_ok=True)
                except (OSError, subprocess.SubprocessError, ValueError):
                    extracted_path = None
                else:
                    extracted_path = target.relative_to(revision_root).as_posix()
            if (
                extracted_path is None
                and meta.get('evidence_frames')
                and _frame_from_evidence_images(revision_root, tuple(meta['evidence_frames']), target)
            ):
                extracted_path = target.relative_to(revision_root).as_posix()
            images[filename] = extracted_path
        row['image'] = images.get(filename)
        row['id'] = canonical_json_hash([digest, row])[:20]
    payload: dict[str, Any] = {'video_sha256': digest, 'warnings': rows}
    if pr_fingerprint:
        payload['product_review_fingerprint'] = pr_fingerprint
    write_text_atomic(revision_root / PRESENTATION_WARNINGS, json.dumps(
        payload, ensure_ascii=False, indent=2,
    ) + '\n')
    warnings_dir = revision_root / 'reviews' / 'warnings'
    if warnings_dir.is_dir():
        keep_names = {Path(row['image']).name for row in rows if row.get('image')}
        for stale in warnings_dir.glob('*.jpg'):
            if stale.name not in keep_names:
                stale.unlink(missing_ok=True)
    return rows


def _record_presentation_decisions(project_dir: Path, warnings: list[dict[str, Any]], now: datetime) -> None:
    if not warnings:
        return
    path = project_dir.parent.parent / 'topics/logs/presentation-warning-decisions.jsonl'
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [json.dumps({
        'project': project_dir.name, 'date': now.isoformat(), 'rule': row['rule'],
        'scene_id': row['scene_id'], 'measurement': row['measurement'],
    }, ensure_ascii=False) for row in warnings]
    # One append per approval, so concurrent projects cannot interleave individual rows.
    with path.open('ab', buffering=0) as stream:
        stream.write(('\n'.join(rows) + '\n').encode('utf-8'))


def video_qa_blockers(revision_root: Path) -> list[str]:
    """Return non-overridable video QA blockers (excluding doctor-acceptable pronunciation)."""
    qa_path = revision_root / 'reviews/video-qa.json'
    if not qa_path.is_file():
        return []
    try:
        qa = read_yaml(qa_path)
    except (OSError, ValueError, TypeError, yaml.YAMLError):
        return ['video QA không đọc được hoặc sai định dạng']
    if not isinstance(qa, Mapping):
        return ['video QA không đọc được hoặc sai định dạng']
    status = qa.get('status')
    # 'failed' is emitted for pronunciation blocks, whose existing doctor/PIN
    # exception remains in _check_video_qa. Every unknown or absent state fails closed.
    if not isinstance(status, str) or status not in {'render_complete', 'passed', 'failed', 'error'}:
        return ['status: video QA thiếu hoặc không hợp lệ']

    report_path = revision_root / 'reviews/pronunciation-qa.json'
    try:
        pronunciation = read_yaml(report_path) if report_path.is_file() else {}
    except (OSError, ValueError, TypeError, yaml.YAMLError):
        pronunciation = {}
    pron_flags = pronunciation.get('flags', []) if isinstance(pronunciation, Mapping) else []
    pron_blocked = any(
        isinstance(flag, Mapping) and flag.get('severity') == 'block' for flag in pron_flags
    )
    pron_qa = qa.get('pronunciation')
    if isinstance(pron_qa, Mapping) and pron_qa.get('passed') is False:
        pron_blocked = True

    blockers: list[str] = []
    warning_failed = False
    checks = qa.get('checks')
    if isinstance(checks, Mapping):
        for key, passed in checks.items():
            if passed is False:
                if is_presentation_warning(key):
                    warning_failed = True
                else:
                    blockers.append(f'checks.{key}: không đạt')
    for key, value in qa.items():
        if key != 'pronunciation' and isinstance(value, Mapping) and value.get('passed') is False:
            if is_presentation_warning(key):
                warning_failed = True
            else:
                blockers.append(f'{key}: không đạt')
    clip_probes = qa.get('clip_media_probes')
    if isinstance(clip_probes, Mapping):
        for clip_id, probe in clip_probes.items():
            if isinstance(probe, Mapping) and probe.get('passed') is False:
                blockers.append(f'clip_media_probes.{clip_id}: không đạt')
    frame_qa = qa.get('frame_qa') or {}
    if isinstance(frame_qa, Mapping):
        clips = frame_qa.get('clips') or {}
        for cut, report in [('video', frame_qa.get('long')), *(
            clips.items() if isinstance(clips, Mapping) else ()
        )]:
            if isinstance(report, Mapping):
                blockers.extend(
                    f"{cut}: {issue.get('kind')} tại {issue.get('at')}"
                    for issue in report.get('issues') or ()
                    if isinstance(issue, Mapping) and issue.get('severity') == 'block'
                )
    errors = qa.get('errors')
    if isinstance(errors, list):
        for err in errors:
            blockers.append(f'errors: {err}')
    elif errors:
        blockers.append(f'errors: {errors}')
    if status == 'error':
        blockers.append('status: video QA báo lỗi (error)')
    if status == 'failed' and not pron_blocked and not blockers and not warning_failed:
        blockers.append('status: video QA không đạt (failed)')
    return blockers


def _check_video_qa(revision_root: Path, *, accept_pronunciation: bool,
                    pronunciation_pin: str | None, pin_file: Path | None) -> str | None:
    """A doctor's listening decision covers only the exact pronunciation report."""
    qa_path = revision_root / 'reviews/video-qa.json'
    report_path = revision_root / 'reviews/pronunciation-qa.json'
    qa = read_yaml(qa_path) if qa_path.is_file() else {}
    blockers = video_qa_blockers(revision_root)
    pronunciation = read_yaml(report_path) if report_path.is_file() else {}
    manifest_path = revision_root / 'renders/render-manifest.json'
    manifest = read_yaml(manifest_path) if manifest_path.is_file() else {}
    alignment_hashes = manifest.get('alignment_sha256', {})
    if 'pronunciation-qa.json' in alignment_hashes:
        if not qa_path.is_file() or not report_path.is_file():
            raise ValueError('video QA requires the rendered pronunciation and video QA reports')
        if sha256_file(report_path) != alignment_hashes['pronunciation-qa.json']:
            raise ValueError('pronunciation QA report hash does not match render manifest')
        if manifest.get('input_hash') is not None and qa.get('input_hash') != manifest['input_hash']:
            raise ValueError('video QA input_hash does not match render manifest')
    if blockers:
        raise ValueError(f"video gate refuses failed video QA: {'; '.join(blockers)}")
    blocked = any(flag.get('severity') == 'block' for flag in pronunciation.get('flags', []))
    pronunciation_qa = qa.get('pronunciation', {}) if isinstance(qa, Mapping) else {}
    blocked = blocked or (isinstance(pronunciation_qa, Mapping) and pronunciation_qa.get('passed') is False)
    if qa:
        expected = pronunciation_qa.get('report_sha256') if isinstance(pronunciation_qa, Mapping) else None
        if expected and (not report_path.is_file() or sha256_file(report_path) != expected):
            raise ValueError('video pronunciation QA report hash does not match render')
    if not blocked:
        return None
    if not accept_pronunciation:
        raise ValueError('video gate refuses blocking pronunciation QA; bác sĩ cần đã nghe, chấp nhận')
    if not pronunciation_pin or not verify_pin(pronunciation_pin, path=pin_file):
        raise ValueError('pronunciation acceptance requires correct doctor PIN')
    if not report_path.is_file():
        raise ValueError('pronunciation acceptance requires the pronunciation QA report')
    return canonical_json_hash(pronunciation)


def reject_gate(
    project_dir: Path,
    kind: GateKind,
    *,
    reviewer: str,
    reason: str,
    resume_state: WorkflowState,
    now: datetime,
    reason_code: str | None = None,
    record_feedback: bool = True,
) -> GateRejectionRecord:
    """Reject `kind`'s gate: record why, enter the matching side state."""
    project = _load_project(project_dir)
    expected = _GATE_OPEN_STATE[kind]
    if project.state is not expected:
        raise ValueError(f"{kind.value} gate requires project state {expected.value}")

    revision_root = _revision_root(project_dir, project)
    artifact_hashes = hash_reviewed_artifacts(_REVIEWED_PATHS[kind](revision_root))
    bound_hashes = artifact_hashes or {"none": "0" * 64}

    record = GateRejectionRecord(
        kind=kind,
        reviewer=reviewer,
        reviewed_at=now,
        reason=reason,
        resume_state=resume_state,
        artifact_hashes=bound_hashes,
    )
    context = TransitionContext(
        active_revision=project.active_revision,
        current_input_hash=canonical_json_hash(bound_hashes),
        validated_artifacts=frozenset(),
    )
    changed = transition_v2(
        project,
        _GATE_SIDE_STATE[kind],
        context,
        reason_code=reason if reason_code is None else reason_code,
        resume_state=resume_state,
        entered_at=now,
    )
    timestamp = now.astimezone().strftime("%Y%m%dT%H%M%S%f")
    target_dir = revision_root / "reviews" / kind.value
    target_dir.mkdir(parents=True, exist_ok=True)
    rejection_path = target_dir / f"{timestamp}-rejected.yaml"
    counter = 1
    while rejection_path.is_file():
        rejection_path = target_dir / f"{timestamp}-rejected-{counter}.yaml"
        counter += 1

    write_yaml_once(rejection_path, record.model_dump(mode="json"))
    write_yaml_atomic(project_dir / "project.yaml", changed.model_dump(mode="json"))
    if record_feedback:
        remember(project_dir, gate=kind.value, revision=project.active_revision,
                 kind="reject", text=reason, reviewer=reviewer, at=now)
    if kind is GateKind.MEDICAL:
        from healthvideo.workflows import review_budget

        # Doctor 2026-11-27: a medical rejection asks for a rewrite, so the critic gets a
        # fresh first check + one fix round, audited against this rejection file.
        review_budget.grant_script_rewrite_rounds(
            revision_root,
            source="doctor-medical-reject",
            issue_key=f"medical-reject:{rejection_path.name}",
        )
    return record


def resume_gate(
    project_dir: Path,
    kind: GateKind,
    *,
    target: WorkflowState,
    reason_code: str | None = None,
    now: datetime,
) -> WorkflowState:
    """Exit the gate's side state back to `target` after the reviewer's note is addressed."""
    project = _load_project(project_dir)
    if target is WorkflowState.PRODUCTION_IN_PROGRESS:
        revision_root = _revision_root(project_dir, project)
        approval_path = revision_root / MEDICAL_APPROVAL_ARTIFACT
        if not approval_path.is_file():
            raise ValueError(
                "Tệp đã duyệt y khoa (storyboard, assets, script, ledger…) đã đổi; "
                "bác sĩ bấm \"Mở lại cổng y khoa để sửa\" trên thẻ dự án trong app"
            )
        approval = GateApprovalRecord.model_validate(read_yaml(approval_path))
        from healthvideo.workflows import product_review

        # A visual-only revise_production edit syncs hashes the way revise_product does (logged).
        if product_review.verify_presentation_approval_drift(revision_root, approval)["status"] == "presentation_ok":
            product_review.recover_presentation_approval_drift(project_dir)
            approval = GateApprovalRecord.model_validate(read_yaml(approval_path))
        check = verify_approval_hashes(revision_root, approval)
        if not check["valid"]:
            raise ValueError(str(check["message"]))
    context = TransitionContext(
        active_revision=project.active_revision,
        current_input_hash=canonical_json_hash(
            {"resume": target.value, "at": now.isoformat()}
        ),
        validated_artifacts=frozenset(),
        reason_code=reason_code,
    )
    changed = transition_v2(project, target, context)
    write_yaml_atomic(project_dir / "project.yaml", changed.model_dump(mode="json"))
    return changed.state


def reopen_gate(
    project_dir: Path,
    kind: GateKind,
    *,
    reviewer: str,
    reason: str,
    changed: list[str],
    resume_state: WorkflowState,
    now: datetime,
) -> GateReopenRecord:
    """Reopen medical review, preserving superseded approvals as audit history."""
    if kind is not GateKind.MEDICAL:
        raise ValueError("only the medical gate can be reopened")
    project = _load_project(project_dir)
    if project.state not in _MEDICAL_REOPENABLE_STATES:
        raise ValueError(f"medical reopen is not allowed from {project.state.value}")
    if not changed:
        raise ValueError("changed artifacts must be nonempty")
    for relative in changed:
        if (
            not relative
            or "\\" in relative
            or PurePosixPath(relative).is_absolute()
            or PureWindowsPath(relative).drive
            or ".." in PurePosixPath(relative).parts
            or not PurePosixPath(relative).parts
        ):
            raise ValueError(f"changed artifact must be a revision-relative POSIX path: {relative!r}")
    revision_root = _revision_root(project_dir, project)
    manifest = load_asset_manifest(revision_root / "assets/asset-manifest.yaml")
    decision = evaluate_invalidation(
        [ArtifactChange(Path(path), frozenset()) for path in changed], manifest
    )
    reasons = sorted(decision.reason_codes)
    if decision.level is not InvalidationLevel.MEDICAL:
        raise ValueError(
            f"change does not need medical re-review: {decision.level.name.lower()}: "
            + ",".join(reasons)
        )
    prior = GateApprovalRecord.model_validate(
        read_yaml(revision_root / MEDICAL_APPROVAL_ARTIFACT)
    )
    hashes = hash_reviewed_artifacts(medical_reviewed_paths(revision_root)) or {"none": "0" * 64}
    context = TransitionContext(
        active_revision=project.active_revision,
        current_input_hash=canonical_json_hash(hashes),
        validated_artifacts=frozenset(),
    )
    updated = transition_v2(
        project, WorkflowState.NEEDS_MEDICAL_REVISION, context,
        reason_code="medical_reopen:" + ",".join(reasons),
        resume_state=resume_state, entered_at=now,
    )
    timestamp = now.astimezone().strftime("%Y%m%dT%H%M%S%f")

    def history_path(gate: GateKind, suffix: str) -> Path:
        directory = revision_root / "reviews" / gate.value
        path = directory / f"{timestamp}-{suffix}.yaml"
        counter = 1
        while path.exists():
            path = directory / f"{timestamp}-{suffix}-{counter}.yaml"
            counter += 1
        return path

    moves = {
        gate: history_path(gate, "superseded-approval")
        for gate in GateKind
        if (revision_root / _GATE_APPROVAL_ARTIFACT[gate]).exists()
    }
    record = GateReopenRecord(
        kind=kind, reviewer=reviewer, reopened_at=now, from_state=project.state,
        reason=reason, resume_state=resume_state, changed_artifacts=changed,
        invalidation_reasons=reasons,
        superseded_approvals={gate.value: path.relative_to(revision_root).as_posix()
                              for gate, path in moves.items()},
        prior_approval_hashes=prior.artifact_hashes, artifact_hashes=hashes,
    )
    record_path = history_path(kind, "reopened")
    # ponytail: a crash between approval moves and project write keeps the old state
    # without current approval, failing closed in production; upgrade = recovery check.
    for gate, destination in moves.items():
        destination.parent.mkdir(parents=True, exist_ok=True)
        os.replace(revision_root / _GATE_APPROVAL_ARTIFACT[gate], destination)
    write_yaml_once(record_path, record.model_dump(mode="json"))
    write_yaml_atomic(project_dir / "project.yaml", updated.model_dump(mode="json"))
    remember(project_dir, gate=kind.value, revision=project.active_revision,
             kind="reopen", text=reason, reviewer=reviewer, at=now)
    return record
