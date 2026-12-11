import errno
import gc
import inspect
import json
import logging
import os
import re
import shutil
import subprocess
import sys
from base64 import urlsafe_b64encode
from collections.abc import Callable, Mapping
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from functools import partial
from itertools import accumulate, pairwise
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory, mkdtemp
from typing import Any, NoReturn
from uuid import uuid4

import yaml

from healthvideo.anatomy3d import run as anatomy3d_run
from healthvideo.anatomy3d.catalog import load_catalog
from healthvideo.anatomy3d.qa import AnatomyQAError
from healthvideo.assets import (
    evidence_asset_hashes,
    referenced_evidence_assets,
    referenced_storyboard_assets,
)
from healthvideo.audio import tts_qa
from healthvideo.audio.align import align_lines, alignment_identity, pronunciation_qa
from healthvideo.audio.music import (
    DEFAULT_MOOD,
    DUCK_DB,
    MIX_VERSION,
    MODEL_ID,
    MUSIC_DB,
    MUSIC_SECONDS,
    MUSIC_SEED,
    mix_with_ducking,
    shared_repo_root,
)
from healthvideo.audio.music import (
    generate_music as _generate_music,
)
from healthvideo.audio.sfx import (
    SFX_ROOT,
    mix_sfx,
    resolve_sfx,
    sfx_identity,
    sfx_rights,
)
from healthvideo.domain.asset_manifest import (
    AssetKind,
    AssetManifest,
    AssetRecord,
    load_asset_manifest,
)
from healthvideo.domain.brand import load_brand_profile
from healthvideo.domain.clip_plan import CTA_FRAMES, MAX_CLIP_FRAMES
from healthvideo.domain.format_profile import FORMAT_SPECS
from healthvideo.domain.gate_review import GateApprovalRecord, GateKind
from healthvideo.domain.hook_outro import validate_hook_outro
from healthvideo.domain.license_ledger import LicenseEntry, LicenseLedger
from healthvideo.domain.long_form import (
    long_form_scenes,
    long_form_script,
    long_form_storyboard,
)
from healthvideo.domain.project_v2 import ProjectManifestV2, WorkflowState
from healthvideo.domain.quality_standards import (
    render_input_presentation_findings,
    validate_r5_contract,
)
from healthvideo.domain.script import Script
from healthvideo.domain.state_graph import TransitionContext, transition_v2
from healthvideo.domain.storyboard import (
    ANATOMY3D_CATALOG_PATH,
    SUPPORTED_ANATOMY_SUBJECTS,  # noqa: F401 - compatibility export
    Anatomy3DProjectedAnchors,
    Anatomy3DRenderProps,
    Anatomy3DSpec,
    Scene,
    Storyboard,
    anatomy3d_narration_lines,
    anatomy3d_render_props,
    validate_anatomy_subjects,
    validate_style_a_mascot_poses,
)
from healthvideo.domain.visual_budget import validate_visual_budget
from healthvideo.env import child_env
from healthvideo.process import (
    prepare_subprocess_argv,
    run_with_deadline,
    timeout_diagnostic,
)
from healthvideo.render import remotion as remotion_module
from healthvideo.render.beats import resolve_scene_beats
from healthvideo.render.chapters import render_long_form
from healthvideo.render.chunked import render_chunked
from healthvideo.render.frame_qa import measure_frame_qa
from healthvideo.render.input import (
    R5RevisionAsset,
    audio_timing_qa,
    build_render_input,
    validate_render_inputs,
    with_illustration_variants,
    with_shot_illustrations,
)
from healthvideo.render.openmontage import require_preview_renderer, selected_renderer
from healthvideo.render.quality import (
    measure_r5_quality,
    resolve_r5_shots,
)
from healthvideo.render.remotion import (
    active_bundle,
    build_render_argv,
    default_windows_gl_options,
    raise_for_render_failure,
    render_gl_fallback_argv,
    renderer_identity,
    snapshot_render_logs,
)
from healthvideo.render.run import (
    OUTPUT_NAME,
    PRODUCTION_ARTIFACT,
    RENDER_INPUT_NAME,
    is_mp4_container,
    probe_video_streams,
)
from healthvideo.render.thumbnail import render_optional_thumbnail
from healthvideo.render.timing import (
    PAD_FRAMES,
    TIMING_POLICY_VERSION,
    concat_scene_audio,
    restore_timed_storyboard,
    retime_storyboard,
)
from healthvideo.render.word_timing import apply_alignment
from healthvideo.render.word_timing import read_alignment as _read_alignment
from healthvideo.storage.files import (
    AgentEncodingError,
    canonical_json_hash,
    read_agent_yaml,
    read_yaml,
    replace_directory_atomic,
    rmtree_long_path,
    sha256_file,
    write_yaml_atomic,
)
from healthvideo.storage.project_layout import ProjectLayout, resolve_project_layout
from healthvideo.telemetry import station_span
from healthvideo.tts import pronunciation as pronunciation_module
from healthvideo.tts.audio_checks import inspect_wav
from healthvideo.tts.base import TTSProvider, TTSRequest, provider_identity
from healthvideo.tts.normalize import normalize_master_wav
from healthvideo.tts.pronunciation import (
    apply_pronunciation,
    load_pronunciation_lexicon,
    pronunciation_hash,
)
from healthvideo.visuals import flux, nano_banana
from healthvideo.visuals.flux import validate_illustration_png
from healthvideo.visuals.illustration import (
    candidate_generation_stamp,
    illustration_provider_name,
    license_provenance,
    read_receipt,
    select_provider,
)
from healthvideo.visuals.illustration_variants import (
    PostprocessSettings,
    load_postprocess_settings,
    postprocess_illustrations,
    select_illustration_variants,
    variant_files,
)
from healthvideo.visuals.nano_banana import IllustrationProviderBlocked
from healthvideo.visuals.postprocess import PostprocessError
from healthvideo.workflows.factory_standards import pinned_style_spec, style_a_active
from healthvideo.workflows.gate_review import (
    MEDICAL_APPROVAL_ARTIFACT,
    R5_QUALITY_REPORT,
    is_presentation_warning,
    load_r5_revision_assets,
    refresh_presentation_warnings,
    require_current_approval,
    sync_revision_post_chapters,
    validate_r5_render_report,
    validate_rendered_r5_quality,
)
from healthvideo.workflows.incidents import (
    ANATOMY3D_LAYOUT_CODE,
    ILLUSTRATION_ACCOUNT_FIELD,
    Incident,
    IncidentError,
    RuntimeIncidentError,
    Target,
    ValidationIncidentError,
    encoding_error,
    extract_scene_ids,
    incident_by_key,
    validation_error,
)
from healthvideo.workflows.long_form import (
    CLIP_PLAN_ARTIFACT,
    _resolve_effective_clip_plan,
    load_clip_scenes,
    render_clips,
)
from healthvideo.workflows.shorts_plan import revision_tx_lock
from healthvideo.workflows.visual_assets import (
    BRAND_PROFILE_PATH,
    recover_chart_asset_binding,
)
from healthvideo.workflows.visual_review import (
    CANDIDATES,
    _illustrated_recipes_hash,
    apply_visual_fallbacks,
    candidate_generation_changed,
    ensure_candidates,
    exhausted_source_retries,
    has_current_contact_sheet,
    has_unmaterialized_ticket_replacement,
    manifest_for_storyboard,
    prepare_contact_sheet,
    restore_locked_illustrations,
    restore_ticket_replacements,
    review_complete,
    unprocessed_report,
    visual_identity,
)
from healthvideo.workflows.visual_review import (
    REPORT as VISUAL_REVIEW_REPORT,
)

Runner = Callable[[list[str]], int]
LOGGER = logging.getLogger(__name__)
POSTPROCESS_REPORT = "reviews/visual/postprocess.json"
AUTHOR_PROFILE_PATH = (
    Path(__file__).resolve().parents[3] / "profiles" / "author-voice.vi.yaml"
)
V2_RENDER_MANIFEST_NAME = "render-manifest.json"
V2_VIDEO_QA_ARTIFACT = "reviews/video-qa.json"
CHAPTER_CACHE_DIRECTORY = "renders-cache"


def _run_generator(engine: str, target: Target, argv: list[str], *, timeout=None, check=False, **kwargs):
    def failure(code: str, message: str, *, transient: bool = False) -> RuntimeIncidentError:
        return RuntimeIncidentError(Incident(
            "", "produce", f"{engine}.{code}", target, "", "transient" if transient else "code_defect", message,
        ))

    try:
        result = (subprocess.run(argv, check=check, **kwargs) if timeout is None else
                  run_with_deadline(argv, timeout=timeout, runner=subprocess.run, check=check, **kwargs))
    except subprocess.TimeoutExpired as error:
        raise failure("timeout", f"{engine} {timeout_diagnostic(error)}", transient=True) from error
    except OSError as error:
        if error.errno == errno.ENOMEM or getattr(error, "winerror", None) == 1455:
            raise failure("resource_unavailable", f"{engine} could not start: {error}", transient=True) from error
        raise failure("launch_failed", f"{engine} could not start: {error}") from error
    if result.returncode:
        detail = (result.stderr or result.stdout or "no diagnostic output").strip()
        resources = result.returncode in {3221225477, 3221226505, -1073741819, -1073740791}
        raise failure(
            "resource_unavailable" if resources else "failed",
            f"{engine} failed (exit {result.returncode}): {detail[-4000:]}", transient=resources,
        )
    return result


generate_music = partial(
    _generate_music, runner=partial(_run_generator, "music", Target(file="audio/music.wav")),
)


def generate_illustration(prompt: str, **kwargs) -> Path:
    provider = select_provider()
    if illustration_provider_name(provider) == "flux":
        kwargs["runner"] = partial(_run_generator, "flux", Target(file="assets/asset-manifest.yaml"))
    return provider.generate_illustration(prompt, **kwargs)


def _accepts_asr_lexicon(fn: Callable[..., Any]) -> bool:
    try:
        parameters = inspect.signature(fn).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(
        (
            param.name == "asr_lexicon"
            and param.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
        )
        or param.kind is inspect.Parameter.VAR_KEYWORD
        for param in parameters
    )


def _is_real_render_runner(runner: Any) -> bool:
    if os.environ.get("PYH_REMOTION_PREBUNDLE") == "1":
        return True
    mod_name = getattr(runner, "__module__", "")
    if mod_name not in {"healthvideo.cli", "healthvideo.workflows.factory_deps"}:
        return False
    mod = sys.modules.get(mod_name)
    if mod is None:
        return True
    mod_run = getattr(getattr(mod, "subprocess", None), "run", None)
    mod_pnpm = getattr(mod, "resolve_pnpm_argv", None)
    return (
        getattr(mod_run, "__module__", "") == "subprocess"
        and getattr(mod_run, "__name__", "") == "run"
        and getattr(mod_pnpm, "__module__", "") == "healthvideo.process"
        and getattr(mod_pnpm, "__name__", "") == "resolve_pnpm_argv"
    )


def _ensure_contact_sheet(artifact_root: Path) -> None:
    if not (artifact_root / CANDIDATES).is_file():
        return
    reviewed = review_complete(artifact_root)
    if not reviewed or not has_current_contact_sheet(artifact_root):
        prepare_contact_sheet(artifact_root)
    if reviewed:
        prepare_contact_sheet(artifact_root, final=True)


def _visual_review_report_error(
    revision: str,
    report_path: Path,
    message: str,
    *,
    details: dict[str, Any] | None = None,
) -> ValidationIncidentError:
    """Wrap visual-review report validation failures as deterministic_data."""
    report_hash = sha256_file(report_path) if report_path.is_file() else ""
    return ValidationIncidentError(
        Incident(
            revision=revision,
            station="produce",
            code="visual_review.invalid_report",
            target=Target(file=VISUAL_REVIEW_REPORT),
            input_hash=report_hash,
            klass="deterministic_data",
            message=message,
            evidence=(VISUAL_REVIEW_REPORT, CANDIDATES),
            details=details,
        )
    )


def _safe_visual_review_path(root: Path, relative: str) -> Path | None:
    if not isinstance(relative, str) or not relative.strip():
        return None
    rel = PurePosixPath(relative)
    if (
        rel.is_absolute()
        or "\\" in relative
        or ".." in rel.parts
        or (rel.parts and ":" in rel.parts[0])
    ):
        return None
    path = root.joinpath(*rel.parts)
    if not path.resolve().is_relative_to(root.resolve()):
        return None
    return path


def _preflight_visual_review_report(
    root: Path,
    *,
    telemetry_root: Path,
    project: ProjectManifestV2,
    storyboard: Storyboard,
    manifest: AssetManifest,
    provider: Any,
) -> None:
    """Validate unprocessed visual-review reports before GPU/candidate work."""
    referenced = {
        PurePosixPath(ref.path).as_posix()
        for scene in storyboard.scenes
        for ref in scene.visual_assets
    }
    illustrations = [
        asset
        for asset in manifest.assets
        if asset.kind is AssetKind.ILLUSTRATION and asset.path in referenced
    ]
    if not illustrations:
        return
    visual_index = root / CANDIDATES
    if not visual_index.is_file():
        return
    pending = read_yaml(visual_index)
    if not isinstance(pending, dict):
        return
    report_path = unprocessed_report(root, pending)
    if report_path is None:
        return
    if not has_current_contact_sheet(root, pending):
        return
    raw_assets = pending.get("assets") or ()
    if any(isinstance(asset, Mapping) and asset.get("needs_asset") for asset in raw_assets):
        return

    spec = FORMAT_SPECS[storyboard.format_profile]
    recipes = _illustrated_recipes_hash(storyboard, illustrations, spec.width, spec.height)
    generation_stamp = candidate_generation_stamp(provider)
    unlocked_paths = {asset.path for asset in illustrations if asset.sha256 is None}
    by_path = {asset.path: asset for asset in illustrations}
    source_retries = {
        name: source
        for name, source in exhausted_source_retries(root, pending, provider).items()
        if name in by_path and by_path[name].sha256 is None
    }
    if (
        pending.get("recipes_sha256") != recipes
        or candidate_generation_changed(pending, generation_stamp, unlocked_paths)
        or has_unmaterialized_ticket_replacement(root, pending)
        or bool(source_retries)
    ):
        return

    try:
        report = read_agent_yaml(report_path)
    except AgentEncodingError as error:
        raise encoding_error("produce", VISUAL_REVIEW_REPORT, error) from error
    except (yaml.YAMLError, ValueError, TypeError) as error:
        raise _visual_review_report_error(
            project.active_revision,
            report_path,
            f"Invalid visual review report: {error}",
        ) from error
    if not isinstance(report, dict):
        raise _visual_review_report_error(
            project.active_revision,
            report_path,
            "Invalid visual review report: top-level mapping required",
        )
    if report.get("candidate_index_sha256") != sha256_file(visual_index):
        raise _visual_review_report_error(
            project.active_revision,
            report_path,
            "Visual review does not match current candidate index",
        )

    raw_sheets = pending.get("contact_sheets") or [pending.get("contact_sheet")]
    sheet_paths = {
        sheet["path"]
        for sheet in raw_sheets
        if isinstance(sheet, Mapping) and isinstance(sheet.get("path"), str) and sheet["path"].strip()
    }
    assets = [asset for asset in raw_assets if isinstance(asset, Mapping)]
    known_images = {
        cand["path"]
        for asset in assets
        for cand in asset.get("candidates", ())
        if isinstance(cand, Mapping) and isinstance(cand.get("path"), str)
    } | sheet_paths
    stale = bool(pending.get("stale_review_count"))
    pending_assets = [
        asset
        for asset in assets
        if stale or (not asset.get("selected") and not asset.get("fallback"))
    ]
    required_images = {
        cand["path"]
        for asset in pending_assets
        for cand in asset.get("candidates", ())
        if isinstance(cand, Mapping) and isinstance(cand.get("path"), str)
    } | sheet_paths

    raw_inspected = report.get("inspected_images")
    if not isinstance(raw_inspected, list) or any(
        not isinstance(item, str) or _safe_visual_review_path(root, item) is None
        for item in raw_inspected
    ):
        raise _visual_review_report_error(
            project.active_revision,
            report_path,
            "Agent must inspect all candidates and the rendered contact sheet",
        )
    inspected_set = set(raw_inspected)

    top_blocking = bool(report.get("blocking_safety"))
    raw_scenes = report.get("scenes", [])
    flagged_rows = (
        [row for row in raw_scenes if isinstance(row, Mapping) and row.get("blocking_safety")]
        if isinstance(raw_scenes, list)
        else []
    )
    if top_blocking or flagged_rows:
        observed = {
            rel
            for rel in (inspected_set & known_images)
            if (cand_path := _safe_visual_review_path(root, rel)) is not None and cand_path.is_file()
        }
        if not observed:
            missing = sorted(required_images - inspected_set)
            raise _visual_review_report_error(
                project.active_revision,
                report_path,
                "Agent must inspect all candidates and the rendered contact sheet",
                details={"missing_count": len(missing), "missing_sample": missing[:10]},
            )
        valid_scenes = {scene.id for scene in storyboard.scenes}
        flagged_scenes: list[str] = []
        for row in flagged_rows:
            scene_id = row.get("scene")
            if isinstance(scene_id, str) and scene_id.strip() and scene_id.strip() not in flagged_scenes:
                flagged_scenes.append(scene_id.strip())
        if not flagged_scenes:
            for field in ("blocking_reason", "review_note", "reason"):
                for scene_id in extract_scene_ids(report.get(field), valid=valid_scenes):
                    if scene_id not in flagged_scenes:
                        flagged_scenes.append(scene_id)
        reason_parts: list[str] = []
        for candidate_text in (
            report.get("blocking_reason"),
            report.get("reason"),
            *(row.get("reason") or row.get("blocking_reason") for row in flagged_rows),
        ):
            if isinstance(candidate_text, str):
                cleaned = " ".join(candidate_text.split()).strip()
                if cleaned and cleaned not in reason_parts:
                    reason_parts.append(cleaned)
        if not reason_parts and isinstance(report.get("review_note"), str):
            cleaned = " ".join(report["review_note"].split()).strip()
            if cleaned:
                reason_parts.append(cleaned)
        summary = "; ".join(reason_parts) or (
            "Báo cáo visual_review gắn blocking_safety: true; cần bác sĩ kiểm tra an toàn y khoa."
        )
        review_status = str(report.get("review_status") or "").strip()
        failure = Incident(
            revision=project.active_revision,
            station="produce",
            code="medical_content",
            target=Target(file=VISUAL_REVIEW_REPORT),
            input_hash=sha256_file(report_path),
            klass="doctor_decision",
            message=f"blocking_safety: {summary}; cần bác sĩ kiểm tra hình và nội dung y khoa",
            evidence=(VISUAL_REVIEW_REPORT,),
            details={
                "blocking_safety": True,
                "requires_doctor": "safety",
                "scenes": flagged_scenes,
                **({"review_status": review_status} if review_status else {}),
            },
        )
        context = (
            [
                {
                    "code": "blocking_safety",
                    "location": str(row.get("scene") or VISUAL_REVIEW_REPORT),
                    "summary": str(row.get("reason") or row.get("blocking_reason") or summary),
                    "file": VISUAL_REVIEW_REPORT,
                }
                for row in flagged_rows
            ]
            if flagged_rows
            else [
                {
                    "code": "blocking_safety",
                    "location": ", ".join(flagged_scenes) or VISUAL_REVIEW_REPORT,
                    "summary": summary,
                    "file": VISUAL_REVIEW_REPORT,
                }
            ]
        )
        from healthvideo.workflows import doctor_questions

        doctor_questions.ask(
            telemetry_root,
            project.slug,
            station="visual_review",
            kind="medical_content",
            question=f"Cảnh báo an toàn y khoa khi duyệt hình (revision {project.active_revision}): {summary}",
            context=context,
            options=[
                {
                    "id": "reopen_for_writer",
                    "action": "revise_script",
                    "label": "Mở lại để sửa kịch bản",
                    "detail": (
                        "Mở lại cổng y khoa về bước Biên kịch. "
                        "Sửa lời dựa trên bằng chứng hiện có và nộp lại."
                    ),
                },
                {
                    "id": "reopen_for_evidence",
                    "action": "reassess_evidence",
                    "label": "Mở lại để rà bằng chứng",
                    "detail": (
                        "Mở lại cổng y khoa về bước Nghiên cứu. "
                        "Rà lại nguồn trước khi sửa claim và nộp lại."
                    ),
                },
            ],
            allow_free_text=False,
            incident=failure,
        )
        raise ValidationIncidentError(failure)

    if not required_images.issubset(inspected_set):
        missing = sorted(required_images - inspected_set)
        raise _visual_review_report_error(
            project.active_revision,
            report_path,
            "Agent must inspect all candidates and the rendered contact sheet",
            details={"missing_count": len(missing), "missing_sample": missing[:10]},
        )


def _classify_visual_review_report_error(
    artifact_root: Path,
    revision: str,
    error: Exception,
) -> IncidentError | None:
    """Convert visual_review report-consumption ValueError/TypeError into structured incidents."""
    if isinstance(error, IncidentError):
        return None
    if isinstance(error, AgentEncodingError):
        return encoding_error("produce", VISUAL_REVIEW_REPORT, error)
    if not isinstance(error, (ValueError, TypeError, yaml.YAMLError)):
        return None
    report_path = artifact_root / VISUAL_REVIEW_REPORT
    if not report_path.is_file():
        return None
    tb = error.__traceback__
    while tb is not None:
        frame = tb.tb_frame
        if (
            frame.f_globals.get("__name__") == "healthvideo.workflows.visual_review"
            and frame.f_code.co_name in {
                "_consume_report",
                "validate_style_issues",
                "_report_selection_mismatches",
                "_archive_stale_selection",
            }
        ):
            return _visual_review_report_error(revision, report_path, str(error))
        tb = tb.tb_next
    return None


def _r5_runtime_incident_error(
    error: IncidentError, *, revision: str, input_hash: str
) -> IncidentError:
    return IncidentError(replace(error.incident, revision=revision, input_hash=input_hash))


def _gpu_fallback_runner(base_runner: Runner) -> Runner:
    def run(argv: list[str]) -> int:
        code = base_runner(argv)
        if code != 0:
            fallback = render_gl_fallback_argv(argv)
            if fallback is not None:
                return base_runner(fallback)
        return code
    return run


def _telemetry_root(project_dir: Path) -> Path:
    return project_dir.parent.parent if project_dir.parent.name == "projects" else project_dir.parent


@contextmanager
def _gpu_mutex(telemetry_root: Path):
    from healthvideo.workflows.runner import gpu_mutex

    with gpu_mutex(telemetry_root):
        yield


def _effective_clip_plan_payload(revision: Path) -> tuple[dict[str, Any], bool]:
    """Return canonical clip-plan payload for ``input_hash`` under ``revision_tx_lock``."""
    with revision_tx_lock(revision):
        plan, from_shorts = _resolve_effective_clip_plan(revision)
        if from_shorts:
            return {"source": "shorts_plan", "plan": plan.model_dump(mode="json")}, True
        return read_yaml(revision / CLIP_PLAN_ARTIFACT), False


def _build_v2_input_hash(
    *,
    script: Script,
    approved_storyboard: Storyboard,
    author_profile: dict[str, Any],
    provider_name: str,
    asset_hashes: dict[str, str],
    renderer_identity_data: dict[str, Any],
    pronunciation_sha256: str,
    provider_identity_data: dict[str, Any],
    music_settings: dict[str, Any] | None,
    sfx_identity_data: Any,
    visual_identity_data: dict[str, Any],
    style_spec: dict[str, Any] | None,
    clip_payload: dict[str, Any] | None,
    clip_brand: Any,
    r5_assets: tuple[R5RevisionAsset, ...] = (),
) -> str:
    return canonical_json_hash(
        {
            "production": _input_hash(
                script,
                approved_storyboard,
                author_profile,
                provider_name,
                asset_hashes,
                renderer_identity_data,
            ),
            "timing_policy": TIMING_POLICY_VERSION,
            "pronunciation_sha256": pronunciation_sha256,
            "provider_identity": provider_identity_data,
            "renderer_identity": renderer_identity_data,
            "music": music_settings,
            "alignment": alignment_identity(),
            "sfx": sfx_identity_data,
            "visual_review": visual_identity_data,
            **({"style_spec": style_spec} if style_spec is not None else {}),
            **(
                {"r5_assets": [asset.model_dump(mode="json") for asset in r5_assets]}
                if approved_storyboard.quality_profile == "r5_v1"
                else {}
            ),
            **(
                {
                    "clip_plan": clip_payload,
                    "clip_brand": clip_brand.model_dump(mode="json"),
                }
                if clip_payload is not None and clip_brand is not None
                else {}
            ),
        }
    )


def tts_cache_key(tts: TTSProvider, request: TTSRequest) -> str:
    """Compute the deterministic line-audio cache key from post-pronunciation request and provider."""
    return canonical_json_hash({
        "request": request.model_dump(mode="json"),
        "provider": provider_identity(tts),
    })


def _synthesize_cached_line(
    tts: TTSProvider, request: TTSRequest, output: Path, *, cache_dir: Path,
    force: bool = False,
) -> None:
    """Retain paid line requests even when a later render fails."""
    identity = provider_identity(tts)
    if identity["provider"] not in {"vibi_minimax", "voicestudio"}:
        tts.synthesize(request, output)
        return
    key = tts_cache_key(tts, request)
    cached = cache_dir / f"{key}.wav"
    receipt = cached.with_suffix(".json")
    if not force and receipt.is_file():
        try:
            metadata = read_yaml(receipt)
        except (OSError, ValueError):
            metadata = None
        if (identity['provider'] == 'vibi_minimax' and isinstance(metadata, dict)
                and metadata.get('provider') != identity):
            raise ValueError('Bản đăng cần WAV Vibi; cache có backend khác Vibi.')
    try:
        metadata = read_yaml(receipt)
        if (not force and metadata.get('provider') == identity
                and metadata.get('request') == request.model_dump(mode='json')
                and metadata.get("sha256") == sha256_file(cached)):
            inspect_wav(cached, require_signal=getattr(tts, "require_signal", False))
            shutil.copyfile(cached, output)
            return
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    result = tts.synthesize(request, output)
    if result.provider != identity['provider']:
        output.unlink(missing_ok=True)
        raise ValueError('Bản đăng cần WAV Vibi; kết quả TTS có backend khác Vibi.'
                         if identity['provider'] == 'vibi_minimax' else 'Backend TTS không khớp.')
    try:
        inspect_wav(output, require_signal=getattr(tts, "require_signal", False))
    except ValueError as error:
        output.unlink(missing_ok=True)
        raise RuntimeError(f"TTS provider returned invalid audio: {error}") from None
    cache_dir.mkdir(parents=True, exist_ok=True)
    temporary = cached.with_suffix(".tmp")
    shutil.copyfile(output, temporary)
    os.replace(temporary, cached)
    _write_json_atomic(receipt, {"sha256": sha256_file(cached),
                                 "request": request.model_dump(mode="json"),
                                 "provider": provider_identity(tts)})


def _music_mood(root: Path) -> str:
    path = root / "script/outline.yaml"
    if path.is_file():
        outline = read_yaml(path)
        moods = [outline.get("mood"), *(
            chapter.get("mood") for chapter in outline.get("chapters", [])
        )]
        specified = list(dict.fromkeys(mood.strip() for mood in moods
                                      if isinstance(mood, str) and mood.strip()))
        if specified:
            return "; ".join(specified)
    return DEFAULT_MOOD


def _prepare_illustrations(
    root: Path,
    storyboard: Storyboard,
    manifest: AssetManifest,
    *,
    generate: bool,
    archived_prior: Mapping[str, Any] | None = None,
    provider=None,
    postprocess_queue: list[AssetRecord] | None = None,
) -> list[LicenseEntry]:
    """Materialize reviewed decorative recipes without changing any medical artifact.

    ``postprocess_queue`` (optional) receives each illustration whose file is the reviewed choice
    (locked, or the visual-review ``selected`` candidate) so the caller can post-process it
    (3D.57); unreviewed candidates copied in for a first draft render are never queued.
    """
    spec = FORMAT_SPECS[storyboard.format_profile]
    references = {PurePosixPath(ref.path).as_posix() for scene in storyboard.scenes for ref in scene.visual_assets}
    rights = []
    locked_sources = {}
    if generate:
        locked_sources = restore_locked_illustrations(root, storyboard, manifest)
        restore_ticket_replacements(root, storyboard, manifest)
    illustrations = [a for a in manifest.assets if a.kind is AssetKind.ILLUSTRATION and a.path in references]
    if not illustrations:
        # Retire exhausted recipes removed from the board.
        if generate:
            ensure_candidates(root, storyboard, manifest, archived_prior=archived_prior)
        return rights
    provider = provider or select_provider()
    index = (
        ensure_candidates(
            root, storyboard, manifest, generate=generate_illustration, archived_prior=archived_prior, provider=provider,
        )
        if generate else read_yaml(root / CANDIDATES) if (root / CANDIDATES).is_file() else {}
    )
    candidate_rows = {
        row["path"]: row for row in index.get("assets", ())
        if isinstance(row, dict) and isinstance(row.get("path"), str)
    }
    for asset in illustrations:
        path = root.joinpath(*Path(asset.path).parts)
        assert asset.prompt is not None and asset.seed is not None
        if asset.sha256 is not None:
            # Locked illustrations must never be regenerated or overwritten by another candidate.
            if not path.is_file():
                if not generate:
                    continue
                raise ValueError(f"Generated illustration sha256 mismatch: {asset.path}")
            validate_illustration_png(path, spec.width, spec.height)
            digest = sha256_file(path)
            if asset.sha256 != digest:
                raise ValueError(f"Generated illustration sha256 mismatch: {asset.path}")
            if postprocess_queue is not None:
                postprocess_queue.append(asset)
            provenance = read_receipt(path, digest)
            if not provenance and asset.path in locked_sources:
                provenance = read_receipt(locked_sources[asset.path], digest)
            model_id = provenance.get("model_id", flux.MODEL_ID)
        else:
            recipe_hash = provider.illustration_recipe_hash(asset.prompt, spec.width, spec.height, asset.seed)
            previous = read_receipt(path, sha256_file(path)) if path.is_file() else {}
            row = candidate_rows.get(asset.path)
            needs_generation = not path.is_file() or (row is None and previous.get("recipe_sha256") != recipe_hash)
            legacy_receipt = False
            if not generate and needs_generation and path.is_file():
                for legacy in (flux, nano_banana):
                    if previous.get("model_id", flux.MODEL_ID) != legacy.MODEL_ID:
                        continue
                    legacy_hash = legacy.illustration_recipe_hash(asset.prompt, spec.width, spec.height, asset.seed)
                    if previous.get("recipe_sha256") == legacy_hash:
                        legacy_receipt = legacy is flux
                        needs_generation = False
            # The shared resolver has already checked path/symlink safety and label policy.
            if needs_generation:
                if not generate:
                    if not path.is_file():
                        continue
                    raise ValueError(f"Production requires current illustration recipe provenance: {asset.path}")
                generate_illustration(asset.prompt, out=path, width=spec.width, height=spec.height, seed=asset.seed)
            validate_illustration_png(path, spec.width, spec.height)
            digest = sha256_file(path)
            provenance = read_receipt(path, digest)
            selected = next((c for c in (row or {}).get("candidates", ()) if c["sha256"] == digest), None)
            reviewed = next((c for c in (row or {}).get("candidates", ())
                             if row.get("selected") and c["path"] == row["selected"]), None)
            if postprocess_queue is not None and (row is None or (reviewed and reviewed["sha256"] == digest)):
                postprocess_queue.append(asset)
            generated = read_receipt(root / selected["path"], digest) if selected else {}
            if generated:
                provenance = {
                    "generation_recipe_sha256": generated["recipe_sha256"],
                    **{key: generated[key] for key in ("model_id", "provider", "seed", "refs_ignored") if key in generated},
                }
            replacement = bool(selected and selected.get("ticket_replacement"))
            legacy_source = legacy_receipt or bool(index and index.get("generation_sha256") is None)
            default_model = flux.MODEL_ID if legacy_source else provider.MODEL_ID
            candidate_model = (selected or {}).get("model_id", None if replacement else default_model)
            model_id = provenance.get("model_id", candidate_model)
            if generate and (needs_generation or row is not None):
                _write_json_atomic(path.with_suffix(".flux.json"), {
                    **provenance, "recipe_sha256": recipe_hash, "sha256": digest,
                    "model_id": model_id, "seed": provenance.get("seed", selected["seed"] if selected else asset.seed),
                })
        rights.append(LicenseEntry(
            path=asset.path, creator=asset.creator, revision=asset.revision, sha256=digest,
            **license_provenance(model_id),
        ))
    return rights


def _postprocess_settings() -> PostprocessSettings:
    """profiles/illustration.yaml postprocess; a broken block disables side images, never the render."""
    try:
        return load_postprocess_settings()
    except (OSError, ValueError, TypeError) as error:
        LOGGER.warning("3D.57 postprocess off: %s", error)
        return PostprocessSettings()


def _postprocess_selected_illustrations(
    root: Path, selected: list[AssetRecord], settings: PostprocessSettings, telemetry_root: Path,
) -> None:
    """Write .hd.png/.cutout.png beside the selected illustrations; failures only warn."""
    if not selected or not settings.enabled:
        return
    try:
        with _gpu_mutex(telemetry_root):
            report = postprocess_illustrations(root, selected, settings=settings, log=LOGGER.warning)
    except (OSError, ValueError, PostprocessError) as error:
        # PostprocessError is handled per image inside; anything else here must not block rendering.
        LOGGER.warning("3D.57 postprocess skipped: %s", error)
        report = None
    payload = ({"hd": report.hd, "cutout": report.cutout, "warnings": report.warnings}
               if report is not None else {"hd": [], "cutout": [], "warnings": ["postprocess skipped"]})
    try:
        _write_json_atomic(root / POSTPROCESS_REPORT, payload)
    except OSError as error:
        LOGGER.warning("3D.57 postprocess report not written: %s", error)


def _anatomy3d_identity(blender: Path) -> dict[str, str]:
    package = anatomy3d_run.PACKAGE_DIR
    return {
        "code": canonical_json_hash({
            path.relative_to(package).as_posix(): sha256_file(path)
            for path in sorted(package.rglob("*.py"))
        }),
        "catalog": sha256_file(ANATOMY3D_CATALOG_PATH),
        "blender": anatomy3d_run.blender_version(blender),
    }


def _anatomy3d_key(
    scene: Scene, starts: tuple[int, ...], *, spoken_text: str, audio_ms: int,
    identity: Mapping[str, str],
) -> str:
    spec = scene.anatomy3d
    assert isinstance(spec, Anatomy3DSpec)
    return canonical_json_hash({
        "contract": 1, "fps": 30,
        "anatomy3d": spec.model_dump(mode="json", exclude={"labels": {"__all__": {"text"}}}),
        "timing": {"duration_frames": scene.duration_frames, "starts": starts, "audio_ms": audio_ms},
        "spoken_text": spoken_text,
        "identity": dict(identity),
    })


def _anatomy3d_artifacts(
    path: Path, scene: Scene, starts: tuple[int, ...],
) -> tuple[Anatomy3DProjectedAnchors, tuple[str, ...]]:
    spec = scene.anatomy3d
    assert isinstance(spec, Anatomy3DSpec)
    qa = json.loads((path / "qa.json").read_text(encoding="utf-8"))
    if not isinstance(qa, dict) or qa.get("passed") is not True:
        issues = (qa.get("failures") or qa.get("issues")) if isinstance(qa, dict) else None
        if issues:
            raise AnatomyQAError(qa, f"QA failed: {issues}")
        raise ValueError("QA failed: qa.json must report passed=true")
    frames = range(1, scene.duration_frames + 1)
    recorded = qa.get("rendered_frames")
    if recorded != list(frames) or any(type(frame) is not int for frame in recorded):
        raise ValueError(f"QA must report exactly {scene.duration_frames} frames numbered from 1")
    anchors_path = path / "projected_anchors.json"
    data = json.loads(anchors_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not {"fps", "width", "height", "frames"} <= data.keys():
        raise ValueError("projected_anchors.json must contain fps, width, height and frames")
    anchors = Anatomy3DProjectedAnchors.model_validate(data)
    if set(anchors.frames) != {str(frame) for frame in frames}:
        raise ValueError("projected_anchors.json frame keys do not match the scene")
    for label in spec.labels:
        for frame in frames:
            point = anchors.frames[str(frame)].get(label.anchor)
            if point is None:
                raise ValueError(f"projected_anchors.json is missing {label.anchor!r} at frame {frame}")
            x, y = point
            if frame > starts[label.line - 1] and not (
                .05 * anchors.width <= x <= .95 * anchors.width
                and .05 * anchors.height <= y <= .95 * anchors.height
            ):
                raise AnatomyQAError(qa, f"Anchor safe-margin failed for {label.anchor!r} at frame {frame}")
    sources = qa.get("sources_used", [])
    if not isinstance(sources, list) or any(source not in ("bodyparts3d", "hubmap", "z-anatomy") for source in sources):
        raise ValueError("qa.json sources_used must be a list of catalog source identifiers")
    return anchors, tuple(sources)


def _run_anatomy3d_command(
    argv: list[str], log_path: Path, *, timeout: int, blender: bool = False,
) -> None:
    with log_path.open("a+b") as log:
        start = log.tell()
        try:
            result = subprocess.run(
                prepare_subprocess_argv(argv), env=child_env(),
                stdout=log, stderr=subprocess.STDOUT, check=False, timeout=timeout,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise ValueError(f"{Path(argv[0]).name} failed: {error}") from error
        if not blender and not result.returncode:
            return
        end = log.seek(0, os.SEEK_END)
        log.seek(max(start, end - 16_384))
        tail = log.read(16_384).decode("utf-8", errors="replace").strip()
    # Blender may exit zero after printing a Python traceback. Its shutdown log can follow it.
    if blender:
        matches = re.findall(r"^((?:\w+\.)*(?:\w+Error|\w*Exception):[^\r\n]+)", tail, re.MULTILINE)
        if matches:
            line = matches[-1]
            if line.split(":", 1)[0].rsplit(".", 1)[-1] == "AnatomyQAError":
                raise AnatomyQAError({}, line)
            raise ValueError(line)
    if result.returncode:
        lines = tail.splitlines()
        diagnostic = next((line for line in reversed(lines) if line.startswith("Error:")), "")
        detail = f": {diagnostic or lines[-1]}" if lines else ""
        raise ValueError(f"{Path(argv[0]).name} exited {result.returncode}{detail}")


def _check_anatomy3d_paths(*paths: Path) -> None:
    if os.name != "nt":
        return
    for path in paths:
        absolute = path.absolute()
        length = len(str(absolute).encode("utf-16-le")) // 2
        if length > 240:
            raise ValueError(f"Anatomy 3D path too long ({length} characters, limit 240): {absolute}")


def _build_anatomy3d_clip(
    scene: Scene, starts: tuple[int, ...], *, blender: Path, temp: Path, log: Path,
) -> None:
    spec = scene.anatomy3d
    assert isinstance(spec, Anatomy3DSpec)
    repo = ANATOMY3D_CATALOG_PATH.parents[1]
    output = temp / "png"
    output.mkdir()
    request = temp / "input.json"
    params_payload: dict[str, Any] = {
        "organs": spec.organs, "zoom_chain": spec.zoom_chain,
        "beats": [
            {**beat.model_dump(exclude={"line"}, exclude_none=True), "frame": starts[beat.line - 1] + 1}
            for beat in spec.zoom_beats()
        ],
        "flows": [
            {**flow.model_dump(exclude={"line"}), "frame": starts[flow.line - 1] + 1}
            for flow in spec.flows
        ],
        "anchors": list(dict.fromkeys(label.anchor for label in spec.labels)),
    }
    if spec.view is not None:
        params_payload["view"] = spec.view.model_dump(mode="json")
    _write_json_atomic(request, {
        "scene": spec.template, "out_dir": str(output.resolve()),
        "frames": scene.duration_frames, "fps": 30, "repo_root": str(repo),
        "asset_root": str(shared_repo_root(repo) / "cache/anatomy3d"),
        "params": params_payload,
    })
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        raise ValueError("ffmpeg is required to encode anatomy_3d")
    log.write_bytes(b"")
    _run_anatomy3d_command(
        [str(blender), "-b", "--factory-startup", "-P", str(Path(anatomy3d_run.__file__).resolve()),
         "--", str(request.resolve())],
        log, timeout=max(600, scene.duration_frames * 20), blender=True,
    )
    _anatomy3d_artifacts(output, scene, starts)
    png_files = list(output.glob("*.png"))
    png_names = {path.name for path in png_files}
    pattern = next((
        f"{prefix}%04d.png" for prefix in ("", "frame_")
        if png_names == {f"{prefix}{i:04d}.png" for i in range(1, scene.duration_frames + 1)}
    ), None)
    if pattern is None or any(not path.is_file() or not path.stat().st_size for path in png_files):
        raise ValueError(f"expected {scene.duration_frames} consecutive PNG frames beginning at 1")
    bundle = temp / "bundle"
    bundle.mkdir()
    _run_anatomy3d_command(
        [ffmpeg, "-y", "-v", "error", "-xerror", "-framerate", "30", "-start_number", "1",
         "-i", str(output / pattern), "-frames:v", str(scene.duration_frames), "-an",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(bundle / "clip.mp4")],
        log, timeout=max(120, scene.duration_frames * 2),
    )
    if not (bundle / "clip.mp4").stat().st_size:
        raise ValueError("ffmpeg created an empty anatomy3d clip")
    for name in ("projected_anchors.json", "qa.json"):
        shutil.copyfile(output / name, bundle / name)
    _write_json_atomic(bundle / "hashes.json", {
        name: sha256_file(bundle / name) for name in ("clip.mp4", "projected_anchors.json", "qa.json")
    })


def _validate_anatomy3d_cache(
    cached: Path,
    scene: Scene,
    starts: tuple[int, ...],
    names: tuple[str, ...],
) -> tuple[Anatomy3DProjectedAnchors, tuple[str, ...]] | None:
    """Validate a cached anatomy_3d bundle and return its parsed artifacts or None."""
    try:
        if cached.is_symlink() or not cached.is_dir():
            return None
        hashes_path = cached / "hashes.json"
        if hashes_path.is_symlink() or not hashes_path.is_file() or hashes_path.stat().st_size <= 0:
            return None
        for name in names:
            entry = cached / name
            if entry.is_symlink() or not entry.is_file() or entry.stat().st_size <= 0:
                return None
        hashes = json.loads(hashes_path.read_text(encoding="utf-8"))
        if not isinstance(hashes, dict):
            return None
        if hashes != {name: sha256_file(cached / name) for name in names}:
            return None
        return _anatomy3d_artifacts(cached, scene, starts)
    except (OSError, ValueError, TypeError, AnatomyQAError):
        return None


def _rebuild_anatomy3d_cache(
    scene: Scene,
    starts: tuple[int, ...],
    *,
    cached: Path,
    cache_dir: Path,
    blender: Path,
    log: Path,
) -> tuple[Anatomy3DProjectedAnchors, tuple[str, ...]]:
    """Build a fresh anatomy_3d cache bundle in staging and promote it atomically."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    log.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=f".{scene.id}-", dir=cache_dir, ignore_cleanup_errors=True) as tmp:
        temp = Path(tmp)
        _check_anatomy3d_paths(
            temp / "png/anatomy3d-12345678/frame_9999.png",
            temp / "bundle/projected_anchors.json",
            temp / "bundle/hashes.json.tmp",
        )
        _build_anatomy3d_clip(scene, starts, blender=blender, temp=temp, log=log)
        anchors, sources_used = _anatomy3d_artifacts(temp / "bundle", scene, starts)
        for stale in cache_dir.glob(f".{cached.name}.superseded-*"):
            if stale.is_dir() and not stale.is_symlink():
                rmtree_long_path(stale)
            else:
                stale.unlink(missing_ok=True)
        if cached.is_symlink() or cached.is_file():
            cached.unlink(missing_ok=True)
        replace_directory_atomic(temp / "bundle", cached)
    return anchors, sources_used


def _copy_anatomy3d_bundle(
    cached: Path,
    public_bundle: Path,
    names: tuple[str, ...],
) -> None:
    """Copy verified anatomy_3d bundle files from cache to the public render directory."""
    public_bundle.mkdir(parents=True, exist_ok=True)
    for name in names:
        source = cached / name
        if source.is_symlink() or not source.is_file() or source.stat().st_size <= 0:
            raise FileNotFoundError(source)
        shutil.copyfile(source, public_bundle / name)


def _raise_anatomy3d_error(scene: Scene, log: Path, error: Exception) -> NoReturn:
    """Translate an anatomy_3d failure into a structured IncidentError."""
    if isinstance(error, IncidentError):
        raise error
    message = f"Scene {scene.id} anatomy_3d: {error}; log: {log}"
    if isinstance(error, AnatomyQAError):
        if re.search(r"safe.margin|framing|\blabels?\b", str(error), re.IGNORECASE):
            raise validation_error(
                "produce", ANATOMY3D_LAYOUT_CODE,
                Target(file="storyboard/storyboard.yaml", scene=scene.id, field="anatomy3d"),
                message, evidence=(str(log),), details={"findings": [{
                    "scenes": [scene.id], "rule": ANATOMY3D_LAYOUT_CODE, "message": message,
                }]},
            ) from error
        raise validation_error(
            "produce", "anatomy3d.qa", Target(scene=scene.id), message, evidence=(str(log),),
        ) from error
    raise validation_error(
        "produce", "anatomy3d.build", Target(scene=scene.id), message,
        klass="code_defect", evidence=(str(log),),
    ) from error


def _render_anatomy_scene(
    scene: Scene, starts: tuple[int, ...], *, spoken_text: str, audio_ms: int,
    revision: Path, public_dir: Path, cache_dir: Path, blender: Path,
    identity: Mapping[str, str], reuse_public: bool = False,
) -> Anatomy3DRenderProps:
    spec = scene.anatomy3d
    assert isinstance(spec, Anatomy3DSpec)
    if not re.fullmatch(r"[A-Za-z0-9_-]+", scene.id):
        raise validation_error(
            "produce", "anatomy3d.build", Target(scene=scene.id),
            f"Unsafe anatomy_3d scene ID: {scene.id!r}", klass="deterministic_data",
        )
    key = _anatomy3d_key(scene, starts, spoken_text=spoken_text, audio_ms=audio_ms, identity=identity)
    public_key = urlsafe_b64encode(bytes.fromhex(key)).decode("ascii").rstrip("=")
    # Remotion's public sync expects anatomy3d/. The full key still addresses the cache.
    relative = Path("anatomy3d") / public_key[:13]
    public_bundle = public_dir / relative
    revision_out = revision / "render/anatomy3d"
    log = revision_out / f"{scene.id}.log"
    names = ("clip.mp4", "projected_anchors.json", "qa.json")
    if reuse_public:
        if not public_bundle.is_dir():
            relative = relative.with_name(public_key)
            public_bundle = public_dir / relative
        try:
            if not public_bundle.is_dir():
                raise FileNotFoundError(public_bundle)
            for name in names:
                entry = public_bundle / name
                if entry.is_symlink() or not entry.is_file() or entry.stat().st_size <= 0:
                    raise FileNotFoundError(entry)
            anchors, _sources_used = _anatomy3d_artifacts(public_bundle, scene, starts)
        except (OSError, ValueError, AnatomyQAError) as error:
            raise validation_error(
                "produce",
                "anatomy3d.cache_missing",
                Target(scene=scene.id),
                f"Scene {scene.id}: public anatomy_3d cache missing or incomplete",
                klass="deterministic_data",
            ) from error
    else:
        cached = cache_dir / key
        revision_clip = revision_out / f"{scene.id}.mp4"
        try:
            _check_anatomy3d_paths(
                public_bundle / "projected_anchors.json",
                cached / "projected_anchors.json",
                log,
                revision_clip,
            )
        except ValueError as error:
            raise validation_error(
                "produce", "anatomy3d.build", Target(scene=scene.id), str(error),
                klass="code_defect", evidence=(str(log),),
            ) from error
        try:
            cache_dir.mkdir(parents=True, exist_ok=True)
            revision_out.mkdir(parents=True, exist_ok=True)
            validated = _validate_anatomy3d_cache(cached, scene, starts, names)
            rebuilt = False
            if validated is None:
                anchors, _sources_used = _rebuild_anatomy3d_cache(
                    scene, starts, cached=cached, cache_dir=cache_dir, blender=blender, log=log,
                )
                rebuilt = True
            else:
                anchors, _sources_used = validated
            try:
                _copy_anatomy3d_bundle(cached, public_bundle, names)
            except OSError:
                if rebuilt:
                    raise
                anchors, _sources_used = _rebuild_anatomy3d_cache(
                    scene, starts, cached=cached, cache_dir=cache_dir, blender=blender, log=log,
                )
                _copy_anatomy3d_bundle(cached, public_bundle, names)
            with TemporaryDirectory(
                prefix=f".{scene.id}-", dir=revision_out, ignore_cleanup_errors=True,
            ) as tmp:
                temporary_clip = Path(tmp) / "clip.mp4"
                _check_anatomy3d_paths(temporary_clip)
                shutil.copyfile(public_bundle / "clip.mp4", temporary_clip)
                temporary_clip.replace(revision_clip)
        except (OSError, RuntimeError, ValueError, AnatomyQAError) as error:
            _raise_anatomy3d_error(scene, log, error)
    try:
        load_catalog(ANATOMY3D_CATALOG_PATH)
    except (OSError, ValueError) as error:
        _raise_anatomy3d_error(scene, log, error)
    return anatomy3d_render_props(
        scene, starts, (relative / "clip.mp4").as_posix(), anchors,
        credit=None,
    )


def _prepare_anatomy3d(
    board: Storyboard, script: Script, timing: dict, alignment: dict[str, list[dict]],
    *, revision: Path, public_dir: Path, cache_dir: Path, blender: Path,
    identity: Mapping[str, str], reuse_public: bool = False,
) -> Storyboard:
    if not any(isinstance(scene.anatomy3d, Anatomy3DSpec) for scene in board.scenes):
        return board
    try:
        rows = {row["scene_id"]: row for row in timing["scenes"]}
    except (KeyError, TypeError) as error:
        raise validation_error(
            "produce", "anatomy3d.build", Target(),
            f"Invalid anatomy_3d timing data: {error}", klass="deterministic_data",
        ) from error
    spoken = {line.id: line.text for line in script.lines}
    scenes = []
    for scene in board.scenes:
        spec = scene.anatomy3d
        if isinstance(spec, Anatomy3DSpec):
            try:
                line_id = scene.script_line_id
                lines = anatomy3d_narration_lines(scene.narration)
                starts = (0,)
                if len(lines) > 1:
                    words = alignment.get(line_id, [])
                    if (
                        [word["word"] for word in words] != scene.narration.split()
                        or not any(word.get("matched", True) for word in words)
                    ):
                        raise ValueError(f"Scene {scene.id}: anatomy3d cannot align narration to {line_id}")
                    starts += tuple(
                        round(words[index]["start"] * 30)
                        for index in accumulate(len(line.split()) for line in lines[:-1])
                    )
                beat_frames = [starts[beat.line - 1] for beat in spec.zoom_beats()]
                if (
                    any(frame < 0 or frame >= scene.duration_frames for frame in starts)
                    or any(a >= b for a, b in pairwise(beat_frames))
                ):
                    raise ValueError(
                        f"Scene {scene.id}: anatomy3d line timing is outside scene or overlaps a zoom beat"
                    )
                props = _render_anatomy_scene(
                    scene, starts, spoken_text=spoken[line_id], audio_ms=rows[scene.id]["audio_ms"],
                    revision=revision, public_dir=public_dir, cache_dir=cache_dir, blender=blender,
                    identity=identity, reuse_public=reuse_public,
                )
                scene = scene.model_copy(update={"anatomy3d": props})
            except IncidentError:
                raise
            except (OSError, KeyError, IndexError, TypeError, ValueError) as error:
                klass = "code_defect" if isinstance(error, OSError) else "deterministic_data"
                raise validation_error(
                    "produce", "anatomy3d.build", Target(scene=scene.id),
                    f"Scene {scene.id} anatomy_3d: {error}", klass=klass,
                ) from error
        scenes.append(scene)
    return board.model_copy(update={"scenes": tuple(scenes)})


@dataclass(frozen=True)
class ProduceResult:
    """Outcome of a produce invocation, distinguishing fresh renders from skipped/cached outputs."""

    output: Path
    rendered: bool
    reason: str
    archived_candidates: Path | None = None


def sync_presentation_before_produce(project_dir: Path) -> dict[str, Any]:
    """Sync presentation-only approval hash drift before production when a v2 project exists."""
    if not (project_dir / "project.yaml").is_file():
        return {"status": "not_applicable"}
    from healthvideo.workflows import product_review

    return product_review.recover_presentation_approval_drift(project_dir)


def _archive_stale_candidates(artifact_root: Path) -> Path:
    """Move stale pending candidates.yaml into reviews/visual/archive/ without deleting it."""
    source = artifact_root / CANDIDATES
    digest = sha256_file(source)[:12]
    archive_dir = artifact_root / "reviews/visual/archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    target = archive_dir / f"candidates-{digest}.yaml"
    suffix = 1
    while target.exists():
        target = archive_dir / f"candidates-{digest}-{suffix}.yaml"
        suffix += 1
    os.replace(source, target)
    return target


def _pending_candidates_match_current_inputs(
    artifact_root: Path,
    pending: Mapping[str, Any],
    *,
    script: Script,
    storyboard: Storyboard,
    asset_manifest: AssetManifest,
    author_profile: dict[str, Any],
    provider_name: str,
    pronunciation_sha256: str,
    provider_identity_data: dict[str, Any],
    renderer_identity_data: dict[str, Any],
    music_settings: dict[str, Any] | None,
    sfx_identity_data: Any,
    style_spec: dict[str, Any] | None,
    clip_payload: dict[str, Any] | None,
    clip_brand: Any,
    r5_assets: tuple[R5RevisionAsset, ...],
) -> bool:
    """Return True only when pending candidates.yaml and renders/video.mp4 match current inputs and code."""
    from healthvideo.workflows.product_review import rebuild_requested

    if rebuild_requested(artifact_root):
        return False
    manifest_path = artifact_root / "renders" / V2_RENDER_MANIFEST_NAME
    if not manifest_path.is_file():
        return False
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(manifest, dict):
        return False
    if manifest.get("renderer_identity") != renderer_identity_data:
        return False
    spec = FORMAT_SPECS[storyboard.format_profile]
    referenced = {PurePosixPath(ref.path).as_posix() for scene in storyboard.scenes for ref in scene.visual_assets}
    ill_assets = [
        a for a in asset_manifest.assets
        if a.kind is AssetKind.ILLUSTRATION and a.path in referenced
    ]
    if (
        ill_assets
        and pending.get("recipes_sha256") != _illustrated_recipes_hash(storyboard, ill_assets, spec.width, spec.height)
    ):
        return False
    unlocked_paths = {a.path for a in ill_assets if a.sha256 is None}
    if unlocked_paths and candidate_generation_changed(
        pending, candidate_generation_stamp(select_provider()), unlocked_paths,
    ):
        return False
    try:
        asset_hashes = evidence_asset_hashes(artifact_root, storyboard)
        visual_paths = referenced_storyboard_assets(
            artifact_root,
            storyboard,
            manifest_for_storyboard(artifact_root, storyboard, asset_manifest),
        )
    except (OSError, ValueError):
        return False
    asset_hashes.update({relative: sha256_file(path) for relative, path in visual_paths.items()})
    if r5_assets:
        asset_hashes.update({asset.path: asset.sha256 for asset in r5_assets})
    manifest_visual = manifest.get("visual_review")
    visual_identity_data = dict(manifest_visual) if isinstance(manifest_visual, dict) else {}
    expected_input_hash = _build_v2_input_hash(
        script=script,
        approved_storyboard=storyboard,
        author_profile=author_profile,
        provider_name=provider_name,
        asset_hashes=asset_hashes,
        renderer_identity_data=renderer_identity_data,
        pronunciation_sha256=pronunciation_sha256,
        provider_identity_data=provider_identity_data,
        music_settings=music_settings,
        sfx_identity_data=sfx_identity_data,
        visual_identity_data=visual_identity_data,
        style_spec=style_spec,
        clip_payload=clip_payload,
        clip_brand=clip_brand,
        r5_assets=r5_assets,
    )
    return manifest.get("input_hash") == expected_input_hash


def produce_project_with_status(
    project_dir: Path,
    tts: TTSProvider,
    runner: Runner,
    *,
    dry_run: bool = False,
    music: bool = True,
    hold_for_product_review: bool = False,
) -> ProduceResult:
    """Render an approved project and return whether a fresh render ran or an existing output was reused."""
    from healthvideo.workflows.external_revision import is_external, produce_external

    layout = resolve_project_layout(project_dir)
    if is_external(layout.artifact_root):
        out = produce_external(project_dir, hold=hold_for_product_review, dry_run=dry_run)
        return ProduceResult(output=out, rendered=not dry_run, reason="dry_run" if dry_run else "rendered")
    if provider_identity(tts)['provider'] == 'voicestudio':
        raise ValueError('Bản đăng cần giọng Vibi; Voice Studio chỉ dùng nghe thử bản nháp.')
    return _produce_v2(layout, tts, runner, dry_run=dry_run, music=music,
                       hold=hold_for_product_review)


def produce_project(
    project_dir: Path,
    tts: TTSProvider,
    runner: Runner,
    *,
    dry_run: bool = False,
    music: bool = True,
    hold_for_product_review: bool = False,
) -> Path:
    """Render an approved project, reusing an output with a matching input hash.

    With ``hold_for_product_review`` the final render waits for the product critic
    instead of entering the doctor's video gate; ``submit_video`` submits it later.
    """
    return produce_project_with_status(
        project_dir,
        tts,
        runner,
        dry_run=dry_run,
        music=music,
        hold_for_product_review=hold_for_product_review,
    ).output


def _produce_v2(
    layout: ProjectLayout,
    tts: TTSProvider,
    runner: Runner,
    *,
    dry_run: bool,
    music: bool,
    hold: bool = False,
) -> ProduceResult:
    renderer = selected_renderer()
    project = layout.manifest
    assert isinstance(project, ProjectManifestV2)
    if project.state not in {
        WorkflowState.MEDICALLY_APPROVED,
        WorkflowState.PRODUCTION_IN_PROGRESS,
        WorkflowState.AWAITING_VIDEO_REVIEW,
    }:
        raise ValueError(
            "Production requires v2 project state medically_approved"
        )

    telemetry_root = _telemetry_root(layout.project_dir)
    with ExitStack() as telemetry_stack:
        if not dry_run:
            telemetry_stack.enter_context(
                station_span(
                    telemetry_root,
                    project.slug,
                    "produce",
                    revision=project.active_revision,
                    gpu=False,
                )
            )
        try:
            return _produce_v2_inner(
                layout, project, renderer, telemetry_root, tts, runner,
                dry_run=dry_run, music=music, hold=hold,
            )
        except IllustrationProviderBlocked as error:
            from healthvideo.workflows import doctor_questions

            current = doctor_questions.open_question(telemetry_root, project.slug)
            failure = Incident(
                project.active_revision, "produce", "feedback_clarification",
                Target(field=ILLUSTRATION_ACCOUNT_FIELD), uuid4().hex, "doctor_decision", str(error),
                details={"requires_doctor": "account"},
            )
            if current:
                previous = incident_by_key(telemetry_root, project.slug, current.get("incident_key", ""))
                if previous and previous.revision == failure.revision and previous.target == failure.target:
                    failure = previous
            else:
                doctor_questions.ask(
                    telemetry_root, project.slug, station="produce", kind="feedback_clarification",
                    question=f"{error} Xác nhận sau khi đã cập nhật cấu hình.",
                    options=[
                        {"id": "illustration_account_changed", "label": f"Đã đổi tài khoản {error.source}"},
                        {"id": "illustration_provider_configured", "label": "Đã đổi nguồn tạo ảnh",
                         "detail": "Dành cho trường hợp bác sĩ đã chọn nguồn khác trong profiles/illustration.yaml."},
                    ],
                    allow_free_text=False, incident=failure,
                )
            raise RuntimeIncidentError(failure) from error


def _produce_v2_inner(
    layout: ProjectLayout,
    project: ProjectManifestV2,
    renderer: Any,
    telemetry_root: Path,
    tts: TTSProvider,
    runner: Runner,
    *,
    dry_run: bool,
    music: bool,
    hold: bool = False,
) -> ProduceResult:
    recover_chart_asset_binding(layout.project_dir)
    _ensure_v2_medical_approval_current(layout.artifact_root)
    script = Script.model_validate(
        read_yaml(layout.artifact_root / "script" / "script.yaml")
    )
    storyboard = Storyboard.model_validate(
        read_yaml(layout.artifact_root / "storyboard" / "storyboard.yaml"),
        context={"allow_legacy_render_parity": True},
    )
    validate_anatomy_subjects(storyboard)
    style_spec = pinned_style_spec(layout.artifact_root)
    if style_a_active(layout.artifact_root):
        validate_style_a_mascot_poses(storyboard)
    asset_manifest = load_asset_manifest(layout.artifact_root / "assets/asset-manifest.yaml")
    storyboard = with_shot_illustrations(storyboard, asset_manifest)
    visual_budget_report = validate_visual_budget(storyboard, asset_manifest, station="produce")
    visual_budget_qa = visual_budget_report.model_dump(mode="json")
    r5_assets: tuple[R5RevisionAsset, ...] = ()
    if storyboard.quality_profile == "r5_v1":
        long_board = long_form_storyboard(storyboard)
        validate_r5_contract(long_board, long_form_script(script))
        r5_assets = load_r5_revision_assets(layout.artifact_root, storyboard)
    validate_hook_outro(
        script, storyboard, require_brand=script.format_profile == "hook_outro_v1",
        allow_line_references=True,
    )
    author_profile = read_yaml(AUTHOR_PROFILE_PATH)
    pronunciation = load_pronunciation_lexicon(
        pronunciation_module.PRONUNCIATION_PROFILE_PATH
    )
    if (layout.artifact_root / "script" / "voice-prep.yaml").is_file():
        from healthvideo.workflows.voice_prep import load_voice_prep_lexicon

        pronunciation = load_voice_prep_lexicon(layout.artifact_root, pronunciation)
    if not dry_run and storyboard.quality_profile == "r5_v1":
        from healthvideo.workflows.voice_prep import narration_pronunciation_candidates

        unknown = narration_pronunciation_candidates(script, pronunciation)['terms']
        if unknown:
            raise ValueError('Ch\u01b0a c\u00f3 c\u00e1ch \u0111\u1ecdc \u0111\u01b0\u1ee3c b\u00e1c s\u0129 duy\u1ec7t: ' + ', '.join(unknown)
                             + '. H\u00e3y x\u00e1c nh\u1eadn c\u00e1ch \u0111\u1ecdc tr\u01b0\u1edbc khi n\u1ed9p l\u1ea1i c\u1ed5ng y khoa.')
    pronunciation_sha256 = pronunciation_hash(pronunciation)
    provider_name = _provider_name(tts)
    provider_identity_data = provider_identity(tts)
    renderer_identity_data = (
        renderer.renderer_identity() if renderer.__name__.endswith('.openmontage')
        else renderer_identity()
    )
    anatomy_options = None
    if not dry_run and any(scene.visual == "anatomy_3d" for scene in storyboard.scenes):
        if renderer.__name__.endswith(".openmontage"):
            raise ValueError("anatomy_3d requires the Remotion renderer")
        blender = anatomy3d_run.find_blender()
        if blender is None:
            raise ValueError("Blender executable not found for anatomy_3d")
        try:
            anatomy_identity = _anatomy3d_identity(blender)
        except (OSError, subprocess.SubprocessError) as error:
            raise ValueError(f"Cannot identify Blender for anatomy_3d: {error}") from error
        renderer_identity_data = {**renderer_identity_data, "anatomy3d": canonical_json_hash(anatomy_identity)}
        anatomy_options = {
            "revision": layout.artifact_root,
            "cache_dir": telemetry_root / "cache/anatomy3d/rendered",
            "blender": blender,
            "identity": anatomy_identity,
        }
    clip_brand = (
        load_brand_profile(BRAND_PROFILE_PATH)
        if storyboard.format_profile == "youtube_long" else None
    )
    effective_clip_payload: dict[str, Any] | None = None
    if storyboard.format_profile == "youtube_long":
        effective_clip_payload, _ = _effective_clip_plan_payload(layout.artifact_root)
    music_settings = {
        "model_id": MODEL_ID, "mood": _music_mood(layout.artifact_root),
        "seconds": MUSIC_SECONDS, "seed": MUSIC_SEED,
        "music_db": MUSIC_DB, "duck_db": DUCK_DB, "mix_version": MIX_VERSION,
    } if music else None
    sfx_identity_data = sfx_identity(storyboard, layout.artifact_root)

    # Repeated direct `produce` calls cannot skip or implicitly accept visual review,
    # yet stale pending candidates from earlier inputs or render code must not block a rebuild.
    archived_prior: dict[str, Any] | None = None
    archived_candidates: Path | None = None
    visual_index = layout.artifact_root / CANDIDATES
    if visual_index.is_file() and not review_complete(layout.artifact_root):
        pending = read_yaml(visual_index)
        unprocessed = unprocessed_report(layout.artifact_root, pending)
        if (pending.get('contact_sheet') and not unprocessed
                and not any(asset.get('needs_asset') for asset in pending.get('assets', ()))
                and not has_unmaterialized_ticket_replacement(layout.artifact_root, pending)
                and (layout.artifact_root / 'renders' / OUTPUT_NAME).is_file()):
            require_preview_renderer(layout.artifact_root / 'renders' / V2_RENDER_MANIFEST_NAME,
                                     renderer.__name__.rsplit('.', 1)[-1])
            if _pending_candidates_match_current_inputs(
                layout.artifact_root,
                pending,
                script=script,
                storyboard=storyboard,
                asset_manifest=asset_manifest,
                author_profile=author_profile,
                provider_name=provider_name,
                pronunciation_sha256=pronunciation_sha256,
                provider_identity_data=provider_identity_data,
                renderer_identity_data=renderer_identity_data,
                music_settings=music_settings,
                sfx_identity_data=sfx_identity_data,
                style_spec=style_spec,
                clip_payload=effective_clip_payload,
                clip_brand=clip_brand,
                r5_assets=r5_assets,
            ):
                visual_identity(layout.artifact_root)
                return ProduceResult(
                    output=layout.artifact_root / 'renders' / OUTPUT_NAME,
                    rendered=False,
                    reason="pending_visual_review",
                )
            if dry_run:
                return ProduceResult(
                    output=layout.artifact_root / 'renders' / OUTPUT_NAME,
                    rendered=False,
                    reason="dry_run",
                )
            archived_prior = dict(pending) if isinstance(pending, Mapping) else None
            archived_candidates = _archive_stale_candidates(layout.artifact_root)

    # Restore/verify locked illustrations before referenced_storyboard_assets so a stale working copy
    # never triggers an unrecoverable hash error or wastes an image generation call.
    should_generate_illustrations = not dry_run and project.state is not WorkflowState.AWAITING_VIDEO_REVIEW
    if should_generate_illustrations:
        restore_locked_illustrations(layout.artifact_root, storyboard, asset_manifest)
        restore_ticket_replacements(layout.artifact_root, storyboard, asset_manifest)
    referenced_storyboard_assets(
        layout.artifact_root,
        storyboard,
        manifest_for_storyboard(layout.artifact_root, storyboard, asset_manifest),
    )
    illustration_references = {
        PurePosixPath(ref.path).as_posix()
        for scene in storyboard.scenes
        for ref in scene.visual_assets
    }
    has_illustrations = any(
        asset.kind is AssetKind.ILLUSTRATION and asset.path in illustration_references
        for asset in asset_manifest.assets
    )
    illustration_provider = select_provider() if has_illustrations else None
    illustration_station = illustration_provider_name(illustration_provider) if illustration_provider is not None else None
    uses_flux = illustration_station == "flux"
    if should_generate_illustrations:
        _preflight_visual_review_report(
            layout.artifact_root,
            telemetry_root=telemetry_root,
            project=project,
            storyboard=storyboard,
            manifest=asset_manifest,
            provider=illustration_provider,
        )
    selected_illustrations: list[AssetRecord] = []
    with ExitStack() as illustration_stack:
        if has_illustrations and should_generate_illustrations:
            if uses_flux:
                illustration_stack.enter_context(_gpu_mutex(telemetry_root))
            illustration_stack.enter_context(
                station_span(
                    telemetry_root,
                    project.slug,
                    illustration_station,
                    revision=project.active_revision,
                    gpu=uses_flux,
                )
            )
        try:
            illustration_rights = _prepare_illustrations(
                layout.artifact_root, storyboard, asset_manifest,
                generate=should_generate_illustrations, archived_prior=archived_prior, provider=illustration_provider,
                postprocess_queue=selected_illustrations,
            )
        except Exception as error:
            if archived_candidates is not None and not visual_index.is_file():
                archived_candidates.replace(visual_index)
            converted = _classify_visual_review_report_error(
                layout.artifact_root, project.active_revision, error,
            )
            if converted is not None:
                raise converted from error
            raise
    if uses_flux and should_generate_illustrations:
        gc.collect()
    postprocess_settings = _postprocess_settings()
    if should_generate_illustrations:
        # 3D.57: only the selected illustration of each asset, after FLUX/CLI and visual review are done.
        _postprocess_selected_illustrations(
            layout.artifact_root, selected_illustrations, postprocess_settings, telemetry_root,
        )
    illustration_variants = select_illustration_variants(
        layout.artifact_root,
        [asset for asset in asset_manifest.assets if asset.path in illustration_references],
        settings=postprocess_settings,
    )
    asset_hashes = evidence_asset_hashes(layout.artifact_root, storyboard)
    visual_paths = referenced_storyboard_assets(
        layout.artifact_root,
        storyboard,
        manifest_for_storyboard(layout.artifact_root, storyboard, asset_manifest),
    )
    asset_hashes.update(
        {relative: sha256_file(path) for relative, path in visual_paths.items()}
    )
    if r5_assets:
        asset_hashes.update({asset.path: asset.sha256 for asset in r5_assets})
    visual_identity_data = visual_identity(layout.artifact_root)
    input_hash = _build_v2_input_hash(
        script=script,
        approved_storyboard=storyboard,
        author_profile=author_profile,
        provider_name=provider_name,
        asset_hashes=asset_hashes,
        renderer_identity_data=renderer_identity_data,
        pronunciation_sha256=pronunciation_sha256,
        provider_identity_data=provider_identity_data,
        music_settings=music_settings,
        sfx_identity_data=sfx_identity_data,
        visual_identity_data=visual_identity_data,
        style_spec=style_spec,
        clip_payload=effective_clip_payload,
        clip_brand=clip_brand,
        r5_assets=r5_assets,
    )
    approved_storyboard = storyboard
    final_scene = long_form_scenes(storyboard)[-1]
    final_frame = final_scene.start_frame + final_scene.duration_frames
    require_timing = True
    renders_dir = layout.artifact_root / "renders"
    output = renders_dir / OUTPUT_NAME
    cache_valid = _v2_run_is_valid(
        renders_dir, input_hash, provider_name, asset_hashes,
        pronunciation_sha256=pronunciation_sha256,
        provider_identity=provider_identity_data,
        renderer_identity=renderer_identity_data,
        music_settings=music_settings,
        require_timing=False,
    )
    if cache_valid:
        try:
            timing_record = json.loads((renders_dir / "scene-timing.json").read_text(encoding="utf-8"))
            if timing_record["fps"] != 30 or timing_record["pad_frames"] != PAD_FRAMES:
                raise ValueError("Cached scene timing uses another timing policy")
            storyboard = restore_timed_storyboard(approved_storyboard, timing_record)
            visual_budget_report = validate_visual_budget(storyboard, asset_manifest, station="produce")
            visual_budget_qa = visual_budget_report.model_dump(mode="json")
            final_scene = long_form_scenes(storyboard)[-1]
            final_frame = final_scene.start_frame + final_scene.duration_frames
            cached_alignment = _read_alignment(renders_dir, script)
            storyboard = apply_alignment(storyboard, cached_alignment)
            storyboard = storyboard.model_copy(update={"scenes": tuple(
                resolve_scene_beats(scene, clamp_outside=True) for scene in storyboard.scenes
            )})
            if storyboard.quality_profile == "r5_v1":
                storyboard = resolve_r5_shots(storyboard)
                validate_rendered_r5_quality(measure_r5_quality(storyboard))
            storyboard = apply_visual_fallbacks(layout.artifact_root, storyboard)
            if anatomy_options is not None:
                storyboard = _prepare_anatomy3d(
                    storyboard, script, timing_record, cached_alignment,
                    public_dir=renders_dir, reuse_public=True, **anatomy_options,
                )
            expected_input = with_illustration_variants(build_render_input(
                storyboard, audio_file="audio/narration.wav", r5_assets=r5_assets,
            ), illustration_variants).model_dump(mode="json")
            cached_input = json.loads((renders_dir / RENDER_INPUT_NAME).read_text(encoding="utf-8"))
            cache_valid = canonical_json_hash(expected_input) == canonical_json_hash(cached_input)
            if cache_valid and storyboard.quality_profile == "r5_v1":
                validate_r5_render_report(layout.artifact_root, renders_dir)
        except (OSError, ValueError, KeyError, TypeError, AnatomyQAError):
            cache_valid = False
    promoted_qa_valid = False
    if cache_valid:
        # Validate render provenance independently so older QA can be measured in place.
        promoted_qa_valid = _v2_video_qa_is_valid(
            layout.artifact_root,
            input_hash,
            require_timing=require_timing,
            final_frame=final_frame,
            expected_visual_budget=visual_budget_qa,
            require_frame_qa=False,
        )
        cache_valid = promoted_qa_valid or _production_qa_is_valid(
            renders_dir / "video-qa.json",
            renders_dir,
            final_frame,
            input_hash=input_hash,
            require_timing=require_timing,
            expected_visual_budget=visual_budget_qa,
        )

    if project.state is WorkflowState.AWAITING_VIDEO_REVIEW:
        if not (
            _is_active_v2_cache(project, input_hash, cache_valid)
            and promoted_qa_valid
        ):
            raise ValueError(
                "Production requires v2 project state medically_approved"
            )
        if not dry_run:
            # reviews/video-qa.json is in the video gate hash: never rewrite it while the doctor reviews.
            _promote_pronunciation_qa(layout.artifact_root, input_hash)
            _promote_r5_quality_report(layout.artifact_root)
            render_optional_thumbnail(layout.artifact_root, runner=runner, preserve_reviewed_background=True)
        return ProduceResult(output=output, rendered=False, reason="awaiting_video_review")
    if dry_run:
        return ProduceResult(output=output, rendered=False, reason="dry_run")
    from healthvideo.workflows.product_review import rebuild_requested

    if cache_valid and rebuild_requested(layout.artifact_root):
        cache_valid = False
    if cache_valid:
        qa_path = (
            layout.artifact_root / V2_VIDEO_QA_ARTIFACT
            if promoted_qa_valid else renders_dir / "video-qa.json"
        )
        _refresh_cached_frame_qa(qa_path, renders_dir, runner)
        _ensure_contact_sheet(layout.artifact_root)
        render_optional_thumbnail(layout.artifact_root, runner=runner)
        sync_revision_post_chapters(layout.artifact_root)
        _promote_v2_video_qa_if_needed(
            layout.artifact_root,
            input_hash,
            require_timing=require_timing,
            final_frame=final_frame,
            expected_visual_budget=visual_budget_qa,
        )
        write_yaml_atomic(
            layout.project_dir / "project.yaml",
            _production_project(layout, project, input_hash, hold=hold).model_dump(mode="json"),
        )
        return ProduceResult(output=output, rendered=False, reason="cache_hit")

    staging_dir = Path(
        mkdtemp(
            prefix=f".{project.slug}.produce-", dir=layout.artifact_root
        )
    )
    try:
        _copy_v2_assets(
            layout.artifact_root, staging_dir, storyboard, asset_hashes, r5_assets=r5_assets,
            illustration_variants=illustration_variants,
        )
        staged_audio = staging_dir / "audio" / "narration.wav"
        line_wavs: dict[str, Path] = {}
        line_ms: dict[str, int] = {}
        spoken_scripts: dict[str, str] = {}
        line_reports: list[dict] = []
        failed_lines: list[dict] = []
        is_r5 = storyboard.quality_profile == "r5_v1"
        from healthvideo.workflows import doctor_questions

        qa_history = doctor_questions.history(telemetry_root, project.slug) if is_r5 else []
        accepted_hashes = {row['wav_sha256'] for entry in qa_history
                           if entry.get('kind') == 'tts_qa'
                           and entry.get('answer', {}).get('option_id') == 'accept'
                           for row in entry.get('tts_lines', [])}
        usage_provider = getattr(tts, "inner", tts)
        usage_setter = getattr(usage_provider, "set_usage_path", None)
        if callable(usage_setter):
            usage_setter(layout.artifact_root / "audio/tts-usage.json")
        elif hasattr(usage_provider, "usage_path"):
            usage_provider.usage_path = layout.artifact_root / "audio/tts-usage.json"
        if len({line.id for line in script.lines}) != len(script.lines):
            raise ValueError("Script line IDs must be unique for production timing")
        with station_span(
            telemetry_root,
            project.slug,
            "tts",
            revision=project.active_revision,
            gpu=provider_name not in {"silent", "vibi_minimax"},
        ):
            for line in script.lines:
                # IDs are reviewed identifiers, but must also be safe filenames.
                if Path(line.id).name != line.id or any(c in line.id for c in "/\\:") or line.id in {".", ".."}:
                    raise ValueError(f"Unsafe script line id: {line.id}")
                line_audio = staging_dir / "audio" / "lines" / f"{line.id}.wav"
                line_audio.parent.mkdir(parents=True, exist_ok=True)
                sent_text = apply_pronunciation(
                    line.tts_text(expressive=False), pronunciation,
                )
                # Lexicon hyphens mark syllables, whereas Whisper returns separate
                # words (u-rát -> u / rát). They are not omitted or extra speech.
                spoken_scripts[line.id] = " ".join(
                    re.sub(r"\[[^\]]*\]", "", sent_text).replace("-", " ").split()
                )
                request = TTSRequest(text=sent_text, language=script.language,
                                     delivery_beats=line.delivery_beats())
                if is_r5:
                    asr_lexicon = tts_qa.equivalents(sent_text, {
                        e.written: e.spoken.replace('-', ' ') for e in pronunciation.entries})
                    qa_text = re.sub(r'(?<!\w)[A-Z](?!\w)',
                                     lambda m, mapping=asr_lexicon: mapping[m.group()], spoken_scripts[line.id])
                    terms = [e.spoken.replace('-', ' ') for e in pronunciation.entries]
                    terms += [asr_lexicon[c] for c in re.findall(r'(?<!\w)[A-Z](?!\w)', sent_text)]
                    key = canonical_json_hash({'tts': tts_cache_key(tts, request), 'line': line.id})
                    retry_id = next((entry['id'] for entry in reversed(qa_history)
                                     if entry.get('kind') == 'tts_qa'
                                     and entry.get('answer', {}).get('option_id') == 'retry'
                                     and any(row.get('request_key') == key for row in entry.get('tts_lines', []))), '')

                    def synthesize_checked(output, force, request=request):
                        _synthesize_cached_line(tts, request, output,
                                                cache_dir=layout.project_dir / 'cache/tts', force=force)

                    with _gpu_mutex(telemetry_root):
                        report, checked_wav = tts_qa.check_line(
                            line_id=line.id, text=qa_text, terms=terms,
                            # Expand letter names, retaining original Latin ITN so
                            # a synthesized Vietnamese expansion cannot block QA.
                            asr_lexicon=tts_qa.asr_equivalents(asr_lexicon),
                            cache_dir=layout.project_dir / 'cache/tts-qa', request_key=key,
                            synthesize=synthesize_checked, aligner=align_lines,
                            accepted_hashes=accepted_hashes, retry_id=retry_id)
                    shutil.copyfile(checked_wav, line_audio)
                    line_reports.append(report)
                    if report['blocked']:
                        # Kept outside staging so the doctor's listening link survives
                        # cleanup of a blocked production attempt.
                        relative = f'audio/tts-qa/{report["wav_sha256"]}.wav'
                        listen = layout.artifact_root / 'renders' / relative
                        listen.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(checked_wav, listen)
                        failed_lines.append({'line': line.id, 'text': qa_text,
                                             'wav_sha256': report['wav_sha256'], 'request_key': key,
                                             'retry_id': retry_id,
                                             'audio_url': f'/media/{project.slug}/{relative}',
                                             'audio_path': str(listen),
                                             'flags': [f for f in report['flags'] if f['severity'] == 'block']})
                else:
                    _synthesize_cached_line(tts, request, line_audio,
                                            cache_dir=layout.project_dir / 'cache/tts')
                line_wavs[line.id] = line_audio
                line_ms[line.id] = inspect_wav(
                    line_audio, require_signal=getattr(tts, "require_signal", False)
                ).duration_ms
            if failed_lines:
                report = tts_qa.aggregate(line_reports)
                report['input_hash'] = input_hash
                _write_json_atomic(layout.artifact_root / 'renders/pronunciation-qa.json', report)
                doctor_questions.ask(
                    telemetry_root, project.slug, station='09', kind='tts_qa',
                    question='Whisper còn nghi ngờ lời đọc sau một lần đọc lại. Xin nghe các dòng bên dưới.',
                    context=[{'code': row['line'], 'location': row['audio_path'],
                              'summary': row['text'] + ' | ' + '; '.join(
                                  f"{f['script_word']} → {f['heard']}" for f in row['flags'])}
                             for row in failed_lines],
                    options=[{'id': 'accept', 'label': 'Đọc đúng rồi, dùng tiếp'},
                             {'id': 'change', 'label': 'Đổi cách đọc: …',
                              'detail': 'Nhập mỗi dòng: từ = cách đọc. Đổi từ điển sẽ cần duyệt lại y khoa.'},
                             {'id': 'retry', 'label': 'Đọc lại'}],
                    fingerprint=canonical_json_hash(failed_lines), tts_lines=failed_lines)
                raise validation_error("produce", "tts_qa",
                    Target(file="renders/pronunciation-qa.json"),
                    'Whisper TTS QA blocked before render; chờ bác sĩ nghe lại.', klass='doctor_decision')
            usage_path = layout.artifact_root / "audio/tts-usage.json"
            if provider_name in {"vibi_minimax"} and usage_path.is_file():
                shutil.copyfile(usage_path, staging_dir / "audio/tts-usage.json")
        gc.collect()
        with (
            _gpu_mutex(telemetry_root),
            station_span(
                telemetry_root,
                project.slug,
                "qa",
                revision=project.active_revision,
                gpu=True,
            ),
        ):
            raw_scripts = {line.id: line.text for line in script.lines}
            alignment = align_lines(
                line_wavs, raw_scripts,
                out_dir=staging_dir / "audio/alignment",
            )
            # Caption anchors remain canonical. QA compares the actual spoken forms
            # and expands Whisper ITN tokens only on the QA pass; align_lines reuses
            # unmodified raw Whisper transcripts for the same WAV bytes.
            qa_alignment = alignment
            if spoken_scripts != raw_scripts and not is_r5:
                asr_lexicon = {
                    entry.written: entry.spoken.replace("-", " ")
                    for entry in pronunciation.entries
                }
                qa_kwargs = (
                    {"asr_lexicon": asr_lexicon}
                    if _accepts_asr_lexicon(align_lines)
                    else {}
                )
                qa_alignment = align_lines(
                    line_wavs, spoken_scripts,
                    out_dir=staging_dir / "audio/pronunciation-alignment",
                    **qa_kwargs,
                )
            pronunciation_report = pronunciation_qa(
                qa_alignment, terms=[term for entry in pronunciation.entries
                                     for term in (entry.written, entry.spoken.replace("-", " "))],
            )
            if is_r5:
                pronunciation_report = tts_qa.aggregate(line_reports)
            pronunciation_report["input_hash"] = input_hash
            _write_json_atomic(staging_dir / "pronunciation-qa.json", pronunciation_report)
        gc.collect()
        storyboard, timing_record = retime_storyboard(approved_storyboard, line_ms)
        storyboard = apply_alignment(storyboard, alignment)
        storyboard = storyboard.model_copy(update={"scenes": tuple(
            resolve_scene_beats(scene, clamp_outside=True) for scene in storyboard.scenes
        )})
        r5_quality_report = None
        if storyboard.quality_profile == "r5_v1":
            try:
                storyboard = resolve_r5_shots(storyboard)
                r5_quality_report = measure_r5_quality(storyboard)
                validate_rendered_r5_quality(r5_quality_report)
            except IncidentError as error:
                raise _r5_runtime_incident_error(
                    error,
                    revision=project.active_revision,
                    input_hash=input_hash,
                ) from error
        narration_board = long_form_storyboard(storyboard)
        narration_lines = {scene.script_line_id for scene in narration_board.scenes
                           if scene.script_line_id is not None}
        timing_record["audio_alignment"] = concat_scene_audio(
            narration_board, {line: line_wavs[line] for line in narration_lines}, staged_audio,
        )
        # Keyword-timed SFX read the alignment just written to staging, not the previous run's.
        sfx_events = resolve_sfx(narration_board, staging_dir)
        narration_scene_ids = {scene.id for scene in narration_board.scenes}
        clip_only_scenes = tuple(scene for scene in storyboard.scenes
                                 if scene.id not in narration_scene_ids)
        all_sfx_events = list(sfx_events)
        if clip_only_scenes:
            all_sfx_events.extend(resolve_sfx(
                storyboard.model_copy(update={"scenes": clip_only_scenes}), staging_dir,
            ))
        music_record = None
        generated_rights = list(illustration_rights)
        generated_visual_hashes: dict[str, str] = {}
        generated_audio_hashes: dict[str, str] = {}
        if music_settings is not None:
            # Keep the precisely timed voice for ASR and speech-only QA.
            voice_audio = staged_audio.with_name("narration-voice.wav")
            shutil.copyfile(staged_audio, voice_audio)
            music_audio = staged_audio.with_name("music.wav")
            gc.collect()
            with _gpu_mutex(telemetry_root):
                generate_music(
                    music_settings["mood"], seconds=MUSIC_SECONDS, seed=MUSIC_SEED, out=music_audio,
                )
            gc.collect()
            if sfx_events:
                mix_sfx(voice_audio, sfx_events, out=staged_audio, music=music_audio)
            else:
                mix_with_ducking(voice_audio, music_audio, out=staged_audio,
                                 music_db=MUSIC_DB, duck_db=DUCK_DB)
            music_record = {**music_settings, "sha256": sha256_file(music_audio)}
            generated_rights.append(LicenseEntry(
                path="audio/music.wav", source="generated:ace-step-1.5", creator="ACE-Step 1.5",
                license="MIT", rights_basis="Generated instrumental using MIT-licensed ACE-Step 1.5 weights",
                revision=project.active_revision, sha256=music_record["sha256"],
            ))
            generated_audio_hashes = {
                path.relative_to(staging_dir).as_posix(): sha256_file(path)
                for path in (voice_audio, music_audio, staged_audio)
            }
        elif sfx_events:
            voice_audio = staged_audio.with_name("narration-voice.wav")
            shutil.copyfile(staged_audio, voice_audio)
            mix_sfx(voice_audio, sfx_events, out=staged_audio)
            generated_audio_hashes = {
                path.relative_to(staging_dir).as_posix(): sha256_file(path)
                for path in (voice_audio, staged_audio)
            }
        if all_sfx_events:
            for entry in sfx_rights(all_sfx_events, project.active_revision):
                target = staging_dir / entry.path
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(SFX_ROOT / Path(entry.path).name, target)
                generated_audio_hashes[entry.path] = entry.sha256
                generated_rights.append(entry)
            _write_json_atomic(staging_dir / "sfx.json", all_sfx_events)
            generated_audio_hashes["sfx.json"] = sha256_file(staging_dir / "sfx.json")
        if (
            provider_name != "silent"
            and inspect_wav(staged_audio).has_signal
            and shutil.which("ffmpeg") is not None
        ):
            normalize_master_wav(
                staged_audio, staged_audio, format_profile=storyboard.format_profile,
            )
            if "audio/narration.wav" in generated_audio_hashes:
                generated_audio_hashes["audio/narration.wav"] = sha256_file(staged_audio)
        if generated_rights:
            rights = LicenseLedger(entries=tuple(generated_rights))
            ledger_path = staging_dir / "license-ledger.yaml"
            write_yaml_atomic(ledger_path, rights.model_dump(mode="json"))
            ledger_hash = sha256_file(ledger_path)
            if music_settings is not None or all_sfx_events:
                generated_audio_hashes["license-ledger.yaml"] = ledger_hash
            if illustration_rights:
                generated_visual_hashes = {entry.path: entry.sha256 for entry in illustration_rights}
                generated_visual_hashes["license-ledger.yaml"] = ledger_hash
        _write_json_atomic(staging_dir / "scene-timing.json", timing_record)
        visual_budget_report = validate_visual_budget(storyboard, asset_manifest, station="produce")
        visual_budget_qa = visual_budget_report.model_dump(mode="json")
        storyboard = apply_visual_fallbacks(layout.artifact_root, storyboard)
        if anatomy_options is not None:
            with (
                _gpu_mutex(telemetry_root),
                station_span(telemetry_root, project.slug, "anatomy3d",
                             revision=project.active_revision, gpu=True),
            ):
                storyboard = _prepare_anatomy3d(
                    storyboard, script, timing_record, alignment,
                    public_dir=staging_dir, **anatomy_options,
                )
            generated_visual_hashes.update({
                path.relative_to(staging_dir).as_posix(): sha256_file(path)
                for path in sorted((staging_dir / "anatomy3d").glob("*/*")) if path.is_file()
            })
        render_input = with_illustration_variants(build_render_input(
            storyboard, audio_file="audio/narration.wav", r5_assets=r5_assets,
        ), illustration_variants)
        if storyboard.quality_profile == "r5_v1":
            pres_findings = [
                row for row in render_input_presentation_findings(render_input)
                if not is_presentation_warning(row.get("rule"))
            ]
            if pres_findings:
                first_p = pres_findings[0]
                p_scenes = [s for s in (first_p.get("scenes") or ()) if isinstance(s, str)]
                raise validation_error(
                    "produce",
                    "r5.presentation",
                    Target(
                        file="storyboard/storyboard.yaml",
                        scene=p_scenes[0] if len(p_scenes) == 1 else None,
                        shot=first_p.get("shot"),
                    ),
                    "R5 presentation check failed:\n" + "\n".join(f["message"] for f in pres_findings),
                    details={"findings": pres_findings},
                )
        final_scene = long_form_scenes(storyboard)[-1]
        final_frame = final_scene.start_frame + final_scene.duration_frames
        audio_report = inspect_wav(staged_audio)
        timing_qa = audio_timing_qa(
            audio_report.duration_ms, final_frame, timing_record=timing_record
        )
        render_input_data = render_input.model_dump(mode="json")
        staged_render_input = staging_dir / RENDER_INPUT_NAME
        _write_json_atomic(staged_render_input, render_input_data)
        staged_output = staging_dir / OUTPUT_NAME
        chapter_parts: tuple[str, ...] = ()
        clip_outputs: dict[str, str] = {}
        if render_input.format_profile == "youtube_long":
            latest_clip_payload, _ = _effective_clip_plan_payload(layout.artifact_root)
            if latest_clip_payload != effective_clip_payload:
                effective_clip_payload = latest_clip_payload
                input_hash = _build_v2_input_hash(
                    script=script,
                    approved_storyboard=approved_storyboard,
                    author_profile=author_profile,
                    provider_name=provider_name,
                    asset_hashes=asset_hashes,
                    renderer_identity_data=renderer_identity_data,
                    pronunciation_sha256=pronunciation_sha256,
                    provider_identity_data=provider_identity_data,
                    music_settings=music_settings,
                    sfx_identity_data=sfx_identity_data,
                    visual_identity_data=visual_identity_data,
                    style_spec=style_spec,
                    clip_payload=effective_clip_payload,
                    clip_brand=clip_brand,
                    r5_assets=r5_assets,
                )
                pronunciation_report["input_hash"] = input_hash
                _write_json_atomic(staging_dir / "pronunciation-qa.json", pronunciation_report)
        r5_report_sha256: str | None = None
        if r5_quality_report is not None:
            staged_r5_report = staging_dir / "quality-report.json"
            _write_json_atomic(
                staged_r5_report,
                {
                    "quality": r5_quality_report.model_dump(mode="json"),
                    "input_hash": input_hash,
                    "renderer_identity": renderer_identity_data,
                    "render_input_sha256": canonical_json_hash(render_input_data),
                },
            )
            r5_report_sha256 = sha256_file(staged_r5_report)
        gc.collect()
        incidents = validate_render_inputs(
            [staged_render_input],
            revision=project.active_revision,
            station="produce",
            input_hash=input_hash,
        )
        if incidents:
            first = incidents[0]
            target = (
                replace(first.target, file="storyboard/storyboard.yaml")
                if first.klass == "deterministic_data"
                else first.target
            )
            raise IncidentError(replace(first, target=target))
        media_probe: dict[str, Any] | None = None
        clip_probes: dict[str, dict[str, Any]] = {}
        with (
            _gpu_mutex(telemetry_root),
            station_span(
                telemetry_root,
                project.slug,
                "render",
                revision=project.active_revision,
                gpu=True,
            ),
        ):
            if renderer.__name__.endswith('.openmontage'):
                if render_input.format_profile == 'youtube_long' and load_clip_scenes(layout.artifact_root, storyboard):
                    raise ValueError('OpenMontage chưa hỗ trợ gói clip 9:16; dùng PYH_RENDERER=remotion.')
                renderer.render(
                    staged_render_input, staged_output, staging_dir,
                    runner=runner,
                    assets=[{**asset.model_dump(mode='json'),
                             'sha256': asset_hashes.get(asset.path, asset.sha256)}
                            for asset in manifest_for_storyboard(
                                layout.artifact_root, storyboard, asset_manifest,
                            ).assets],
                )
            else:
                use_real_remotion = _is_real_render_runner(runner)
                bundle_dir: Path | None = None
                staging_token = staging_dir.name.rsplit(".produce-", 1)[1]
                staged_bundle_dir = staging_dir.with_name(f".bundle-{staging_token}")
                gl, hwaccel = default_windows_gl_options()
                use_gpu_flags = use_real_remotion or bool(os.environ.get("PYH_REMOTION_GL"))
                render_runner = _gpu_fallback_runner(runner)
                try:
                    if use_real_remotion:
                        _check_anatomy3d_paths(*(
                            staged_bundle_dir / "public" / path for path in generated_visual_hashes
                            if path.startswith("anatomy3d/")
                        ))
                        bundle_dir = remotion_module.create_bundle(
                            staging_dir, staged_bundle_dir,
                        )
                    with active_bundle(
                        bundle_dir,
                        gl=gl if use_gpu_flags else None,
                        hardware_acceleration=hwaccel if use_gpu_flags else None,
                    ):
                        if render_input.format_profile == "youtube_long":
                            clip_outputs = render_clips(
                                load_clip_scenes(layout.artifact_root, storyboard),
                                storyboard,
                                staging_dir,
                                line_wavs=line_wavs,
                                runner=render_runner,
                                brand=clip_brand,
                                revision=project.active_revision,
                                sfx_events=all_sfx_events,
                                r5_assets=r5_assets,
                                illustration_variants=illustration_variants,
                            )
                            if render_input.quality_profile == "r5_v1":
                                chapter_parts = render_chunked(
                                    render_input_path=staged_render_input,
                                    render_input=render_input,
                                    public_dir=staging_dir,
                                    audio=staged_audio,
                                    output=staged_output,
                                    cache_dir=layout.artifact_root / "render-chunks",
                                    asset_hashes=asset_hashes,
                                    renderer_identity=renderer_identity_data,
                                    audio_identity={
                                        "provider": provider_identity_data,
                                        "pronunciation_sha256": pronunciation_sha256,
                                        "line_audio_sha256": {
                                            path.relative_to(staging_dir).as_posix(): sha256_file(path)
                                            for path in line_wavs.values()
                                        },
                                    },
                                    runner=render_runner,
                                    verify_media=use_real_remotion,
                                )
                            else:
                                chapter_parts = render_long_form(
                                    render_input_path=staged_render_input,
                                    render_input=render_input,
                                    public_dir=staging_dir,
                                    audio=staged_audio,
                                    output=staged_output,
                                    cache_dir=layout.project_dir / CHAPTER_CACHE_DIRECTORY,
                                    asset_hashes=asset_hashes,
                                    renderer_identity=renderer_identity_data,
                                    runner=render_runner,
                                )
                        else:
                            argv = build_render_argv(staged_render_input, staged_output, staging_dir)
                            before_logs = snapshot_render_logs()
                            exit_code = render_runner(argv)
                            if exit_code != 0:
                                raise_for_render_failure(
                                    before_logs=before_logs,
                                    revision=project.active_revision,
                                    station="produce",
                                    default_error=f"Remotion render failed with exit code {exit_code}",
                                    returncode=exit_code,
                                )
                            if not staged_output.is_file():
                                raise FileNotFoundError(
                                    f"Remotion render did not create output: {staged_output}"
                                )
                finally:
                    rmtree_long_path(staged_bundle_dir)
                    if bundle_dir is not None and bundle_dir != staged_bundle_dir:
                        rmtree_long_path(bundle_dir)
        if is_mp4_container(staged_output) or (_is_real_render_runner(runner) and shutil.which("ffprobe") is not None):
            media_probe = probe_video_streams(
                staged_output,
                expected_duration_ms=timing_qa["composition_duration_ms"],
            )
            for clip_id, rel in clip_outputs.items():
                clip_path = staging_dir / rel
                if is_mp4_container(clip_path) or (_is_real_render_runner(runner) and shutil.which("ffprobe") is not None):
                    clip_qa = json.loads((staging_dir / f"clips/{clip_id}.video-qa.json").read_text(encoding="utf-8"))
                    clip_probes[clip_id] = probe_video_streams(
                        clip_path,
                        expected_duration_ms=clip_qa["composition_duration_ms"],
                    )
        gc.collect()
        _write_json_atomic(
            staging_dir / V2_RENDER_MANIFEST_NAME,
            {
                "input_hash": input_hash,
                "visual_review": visual_identity(layout.artifact_root),
                **({"style_spec": style_spec} if style_spec is not None else {}),
                "output": OUTPUT_NAME,
                "provider": provider_name,
                "asset_sha256": dict(asset_hashes),
                "render_input_sha256": canonical_json_hash(render_input_data),
                **({"quality_report_sha256": r5_report_sha256} if r5_report_sha256 is not None else {}),
                "scene_timing_sha256": sha256_file(staging_dir / "scene-timing.json"),
                "alignment_sha256": {
                    path.relative_to(staging_dir).as_posix(): sha256_file(path)
                    for path in [staging_dir / "pronunciation-qa.json",
                                 *(staging_dir / "audio/alignment").glob("*.json"),
                                 *(staging_dir / "audio/pronunciation-alignment").glob("*.json")]
                },
                "line_audio_sha256": {
                    path.relative_to(staging_dir).as_posix(): sha256_file(path)
                    for path in line_wavs.values()
                },
                "pronunciation_version": pronunciation.version,
                "pronunciation_sha256": pronunciation_sha256,
                "provider_identity": provider_identity_data,
                "renderer_identity": renderer_identity_data,
                "music": music_record,
                "sfx": all_sfx_events,
                "generated_audio_sha256": generated_audio_hashes,
                "generated_visual_sha256": generated_visual_hashes,
                **({"chapter_parts": list(chapter_parts)} if chapter_parts else {}),
                **({"clips": clip_outputs} if clip_outputs else {}),
                **({"clip_artifact_sha256": {
                    path.relative_to(staging_dir).as_posix(): sha256_file(path)
                    for clip_id in clip_outputs
                    for path in (
                        staging_dir / f"audio/clips/{clip_id}.wav",
                        staging_dir / f"clips/{clip_id}.render-input.json",
                        staging_dir / f"clips/{clip_id}.scene-timing.json",
                        staging_dir / f"clips/{clip_id}.video-qa.json",
                    )
                }} if clip_outputs else {}),
            },
        )
        with station_span(
            telemetry_root,
            project.slug,
            "qa",
            revision=project.active_revision,
            gpu=False,
        ):
            frame_qa = _measure_production_frame_qa(staging_dir, clip_outputs, runner)
            _write_json_atomic(
                staging_dir / "video-qa.json",
                {
                    "schema_version": "2.0",
                    "status": "failed" if pronunciation_report.get("blocked") else "render_complete",
                    "input_hash": input_hash,
                    "checks": {"output_exists": True},
                    "pronunciation": {
                        "passed": not pronunciation_report.get("blocked", False),
                        "blocking_count": sum(flag.get("severity") == "block"
                                              for flag in pronunciation_report["flags"]),
                        "report_sha256": sha256_file(staging_dir / "pronunciation-qa.json"),
                    },
                    **timing_qa,
                    **(
                        {"visual_budget": visual_budget_qa}
                        if visual_budget_qa is not None
                        else {}
                    ),
                    **({"media_probe": media_probe} if media_probe is not None else {}),
                    **({"clip_media_probes": clip_probes} if clip_probes else {}),
                    "frame_qa": frame_qa,
                },
            )
            _raise_frame_qa_blocks(frame_qa, clip_outputs)
            _record_motion_qa(staging_dir, {scene.id: scene.visual for scene in render_input.scenes})
            _validate_v2_staged_run(
                staging_dir, input_hash, provider_name, asset_hashes,
                pronunciation_sha256=pronunciation_sha256,
                provider_identity=provider_identity_data,
                renderer_identity=renderer_identity_data,
                music_settings=music_settings,
                require_timing=require_timing,
                final_frame=final_frame,
                expected_visual_budget=visual_budget_qa,
            )
            if r5_quality_report is not None:
                validate_r5_render_report(layout.artifact_root, staging_dir)
        _promote_run(staging_dir, renders_dir)
        _ensure_contact_sheet(layout.artifact_root)
        render_optional_thumbnail(layout.artifact_root, runner=runner)
        sync_revision_post_chapters(layout.artifact_root)
        _promote_v2_video_qa_if_needed(
            layout.artifact_root,
            input_hash,
            require_timing=require_timing,
            final_frame=final_frame,
            expected_visual_budget=visual_budget_qa,
            replace_existing=True,
        )
        write_yaml_atomic(
            layout.project_dir / "project.yaml",
            _production_project(layout, project, input_hash, hold=hold).model_dump(mode="json"),
        )
    except Exception:
        rmtree_long_path(staging_dir)
        raise
    else:
        rmtree_long_path(staging_dir)
    return ProduceResult(
        output=output,
        rendered=True,
        reason="rendered",
        archived_candidates=archived_candidates,
    )


def _ensure_v2_medical_approval_current(revision_root: Path) -> GateApprovalRecord:
    return require_current_approval(
        revision_root,
        GateKind.MEDICAL,
        missing_error="Production requires a medical approval record for the active revision",
        kind_error="Production requires a medical approval record",
        stale_error="Production requires a current medical approval",
        missing_exc=FileNotFoundError,
    )


def _v2_run_is_valid(
    run_dir: Path,
    input_hash: str,
    provider_name: str,
    asset_hashes: Mapping[str, str],
    *,
    pronunciation_sha256: str,
    provider_identity: Mapping[str, str],
    renderer_identity: Mapping[str, str],
    music_settings: Mapping[str, Any] | None = None,
    require_timing: bool = True,
    final_frame: int | None = None,
    expected_visual_budget: Mapping[str, Any] | None = None,
) -> bool:
    required_paths = (
        run_dir / "audio" / "narration.wav",
        run_dir / RENDER_INPUT_NAME,
        run_dir / OUTPUT_NAME,
        run_dir / V2_RENDER_MANIFEST_NAME,
        run_dir / "scene-timing.json",
    )
    if not all(path.is_file() for path in required_paths):
        return False
    if require_timing and not _timing_qa_is_valid(
        run_dir / "video-qa.json", run_dir, final_frame
    ):
        return False
    if expected_visual_budget is not None and not _visual_budget_qa_is_valid(
        run_dir / "video-qa.json", expected_visual_budget
    ):
        return False
    try:
        manifest = json.loads(
            (run_dir / V2_RENDER_MANIFEST_NAME).read_text(encoding="utf-8")
        )
        render_input = json.loads(
            (run_dir / RENDER_INPUT_NAME).read_text(encoding="utf-8")
        )
    except json.JSONDecodeError:
        return False
    if not (
        manifest.get("input_hash") == input_hash
        and manifest.get("output") == OUTPUT_NAME
        and manifest.get("provider") == provider_name
        and manifest.get("asset_sha256") == dict(asset_hashes)
        and manifest.get("pronunciation_sha256") == pronunciation_sha256
        and manifest.get("provider_identity") == dict(provider_identity)
        and manifest.get("renderer_identity") == dict(renderer_identity)
        and manifest.get("scene_timing_sha256") == sha256_file(run_dir / "scene-timing.json")
        and manifest.get("render_input_sha256")
        == canonical_json_hash(render_input)
    ):
        return False
    alignment_hashes = manifest.get("alignment_sha256", {})
    if not isinstance(alignment_hashes, dict) or not all(
        (run_dir / relative).is_file() and sha256_file(run_dir / relative) == digest
        for relative, digest in alignment_hashes.items()
    ):
        return False
    line_hashes = manifest.get("line_audio_sha256")
    music_record = manifest.get("music")
    if music_settings is None:
        if music_record is not None:
            return False
    elif not isinstance(music_record, dict) or {
        key: value for key, value in music_record.items() if key != "sha256"
    } != dict(music_settings):
        return False
    generated_hashes = manifest.get("generated_audio_sha256", {})
    generated_visual_hashes = manifest.get("generated_visual_sha256", {})
    if not isinstance(generated_visual_hashes, dict) or not all(
        (run_dir / relative).is_file() and sha256_file(run_dir / relative) == digest
        for relative, digest in generated_visual_hashes.items()
    ):
        return False
    illustration_paths = {
        relative for relative in asset_hashes if relative.startswith("assets/illustrations/")
    }
    if illustration_paths and (
        {path for path in generated_visual_hashes if not path.startswith("anatomy3d/")}
        != illustration_paths | {"license-ledger.yaml"}
        or any(generated_visual_hashes[path] != asset_hashes[path] for path in illustration_paths)
    ):
        return False
    if manifest.get("music") is not None or manifest.get("sfx"):
        required_audio = {"audio/narration-voice.wav", "audio/narration.wav", "license-ledger.yaml"}
        if manifest.get("music") is not None:
            required_audio.add("audio/music.wav")
        if manifest.get("sfx"):
            required_audio.add("sfx.json")
        if not isinstance(generated_hashes, dict) or not required_audio.issubset(generated_hashes):
            return False
        if not all(
            (run_dir / relative).is_file() and sha256_file(run_dir / relative) == digest
            for relative, digest in generated_hashes.items()
        ):
            return False
        if manifest.get("music") and manifest["music"].get("sha256") != generated_hashes["audio/music.wav"]:
            return False
    if not isinstance(line_hashes, dict) or not line_hashes or not all(
        (run_dir / relative).is_file() and sha256_file(run_dir / relative) == expected
        for relative, expected in line_hashes.items()
    ):
        return False
    if not all(
        (run_dir / relative).is_file() for relative in manifest.get("clips", {}).values()
    ):
        return False
    if manifest.get("clips"):
        clip_hashes = manifest.get("clip_artifact_sha256", {})
        if not clip_hashes or not all(
            (run_dir / relative).is_file() and sha256_file(run_dir / relative) == expected
            for relative, expected in clip_hashes.items()
        ):
            return False
        if not all(_clip_qa_is_valid(run_dir, clip_id) for clip_id in manifest["clips"]):
            return False
    raw_variants = render_input.get("illustration_variants")
    if raw_variants is not None:
        if not isinstance(raw_variants, dict):
            return False
        resolved_run = run_dir.resolve()
        for variant in raw_variants.values():
            if not isinstance(variant, dict):
                return False
            for kind in ("hd", "cutout"):
                relative = variant.get(kind)
                if relative is None:
                    continue
                if not isinstance(relative, str):
                    return False
                target = (run_dir / relative).resolve()
                if (
                    not target.is_relative_to(resolved_run)
                    or not target.is_file()
                    or sha256_file(target) != variant.get(f"{kind}_sha256")
                ):
                    return False
    return all(
        (run_dir / relative).is_file()
        and sha256_file(run_dir / relative) == expected
        for relative, expected in asset_hashes.items()
    )


def _validate_v2_staged_run(
    staging_dir: Path,
    input_hash: str,
    provider_name: str,
    asset_hashes: Mapping[str, str],
    *,
    pronunciation_sha256: str,
    provider_identity: Mapping[str, str],
    renderer_identity: Mapping[str, str],
    music_settings: Mapping[str, Any] | None = None,
    require_timing: bool = True,
    final_frame: int | None = None,
    expected_visual_budget: Mapping[str, Any] | None = None,
) -> None:
    if not _v2_run_is_valid(
        staging_dir, input_hash, provider_name, asset_hashes,
        pronunciation_sha256=pronunciation_sha256,
        provider_identity=provider_identity,
        renderer_identity=renderer_identity,
        music_settings=music_settings,
        require_timing=require_timing,
        final_frame=final_frame,
        expected_visual_budget=expected_visual_budget,
    ):
        raise ValueError("Staged v2 production run is incomplete")


def _is_active_v2_cache(
    project: ProjectManifestV2, input_hash: str, cache_valid: bool
) -> bool:
    return (
        project.artifact_hashes.get(PRODUCTION_ARTIFACT) == input_hash
        and cache_valid
    )


def _promote_v2_video_qa_if_needed(
    revision_root: Path,
    input_hash: str,
    *,
    require_timing: bool = True,
    final_frame: int | None = None,
    expected_visual_budget: Mapping[str, Any] | None = None,
    replace_existing: bool = False,
) -> None:
    _promote_pronunciation_qa(revision_root, input_hash)
    _promote_motion_report(revision_root)
    _promote_r5_quality_report(revision_root)
    if not replace_existing and _v2_video_qa_is_valid(
        revision_root, input_hash, require_timing=require_timing,
        final_frame=final_frame,
        expected_visual_budget=expected_visual_budget,
    ):
        return
    source = revision_root / "renders" / "video-qa.json"
    if not source.is_file():
        raise FileNotFoundError(f"Production video QA is missing: {source}")
    try:
        data = json.loads(source.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise ValueError("Production video QA is invalid") from error
    if data.get("input_hash") != input_hash:
        raise ValueError("Production video QA does not match the active render")
    if require_timing and not _timing_qa_is_valid(
        source, revision_root / "renders", final_frame
    ):
        raise ValueError("Production video QA timing is invalid")
    if expected_visual_budget is not None and not _visual_budget_qa_is_valid(
        source, expected_visual_budget
    ):
        raise ValueError("Production visual-budget QA is invalid")
    target = revision_root / V2_VIDEO_QA_ARTIFACT
    target.parent.mkdir(parents=True, exist_ok=True)
    os.replace(source, target)


def _v2_video_qa_is_valid(
    revision_root: Path,
    input_hash: str,
    *,
    require_timing: bool = True,
    final_frame: int | None = None,
    expected_visual_budget: Mapping[str, Any] | None = None,
    require_frame_qa: bool = True,
) -> bool:
    path = revision_root / V2_VIDEO_QA_ARTIFACT
    if not path.is_file():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        renders_dir = revision_root / "renders"
        clips = _frame_qa_clips(renders_dir) if require_frame_qa else {}
    except (OSError, ValueError):
        return False
    return (
        isinstance(data, dict)
        and data.get("input_hash") == input_hash
        and (
            not require_timing
            or _timing_qa_is_valid(path, revision_root / "renders", final_frame)
        )
        and (
            expected_visual_budget is None
            or _visual_budget_qa_is_valid(path, expected_visual_budget)
        )
        and (
            not require_frame_qa
            or _frame_qa_is_current(data.get("frame_qa"), renders_dir, clips)
        )
    )


def _frame_qa_clips(run_dir: Path) -> dict[str, str]:
    manifest = json.loads((run_dir / V2_RENDER_MANIFEST_NAME).read_text(encoding="utf-8"))
    return manifest.get("clips", {})


def _frame_qa_is_current(frame_qa: Any, run_dir: Path, clips: Mapping[str, str]) -> bool:
    if not isinstance(frame_qa, dict) or "long" not in frame_qa:
        return False
    reports = frame_qa.get("clips")
    if not isinstance(reports, dict) or reports.keys() != clips.keys():
        return False
    reports_by_path = {OUTPUT_NAME: frame_qa["long"]}
    reports_by_path.update({relative: reports[key] for key, relative in clips.items()})
    ffmpeg_available = shutil.which("ffmpeg") is not None
    for relative, report in reports_by_path.items():
        if report is None:
            if ffmpeg_available and is_mp4_container(run_dir / relative):
                return False
        elif not isinstance(report, dict) or not {
            "black", "freeze", "silence", "integrated_lufs", "true_peak_db", "issues",
        }.issubset(report) or not isinstance(report["issues"], list):
            return False
    return True


def _measure_production_frame_qa(
    run_dir: Path, clips: Mapping[str, str], runner: Any,
) -> dict[str, Any]:
    ffmpeg = shutil.which("ffmpeg")
    real_runner = _is_real_render_runner(runner)

    def measure(relative: str) -> dict[str, Any] | None:
        path = run_dir / relative
        if ffmpeg and (is_mp4_container(path) or real_runner):
            return measure_frame_qa(path, ffmpeg=ffmpeg)
        return None

    return {"long": measure(OUTPUT_NAME), "clips": {key: measure(rel) for key, rel in clips.items()}}


def _raise_frame_qa_blocks(frame_qa: Mapping[str, Any], clips: Mapping[str, str]) -> None:
    errors = []
    reports = [(OUTPUT_NAME, frame_qa["long"])]
    reports.extend((rel, frame_qa["clips"][key]) for key, rel in clips.items())
    for relative, report in reports:
        if report is None:
            continue
        for issue in report["issues"]:
            if issue["severity"] == "block":
                start, end = issue["at"]
                errors.append(f"{relative} {issue['kind']} at {start:.6f}-{end:.6f}s; owner=editor")
    if errors:
        raise ValueError("Frame QA failed:\n" + "\n".join(errors))


def _refresh_cached_frame_qa(path: Path, run_dir: Path, runner: Any) -> None:
    clips = _frame_qa_clips(run_dir)
    data = json.loads(path.read_text(encoding="utf-8"))
    frame_qa = data.get("frame_qa")
    if _frame_qa_is_current(frame_qa, run_dir, clips):
        _raise_frame_qa_blocks(frame_qa, clips)
        return
    frame_qa = _measure_production_frame_qa(run_dir, clips, runner)
    _raise_frame_qa_blocks(frame_qa, clips)
    _write_json_atomic(path, {**data, "frame_qa": frame_qa})


def _production_qa_is_valid(
    path: Path,
    run_dir: Path,
    final_frame: int | None,
    *,
    input_hash: str,
    require_timing: bool,
    expected_visual_budget: Mapping[str, Any] | None,
) -> bool:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return (
        isinstance(data, dict)
        and data.get("input_hash") == input_hash
        and (not require_timing or _timing_qa_is_valid(path, run_dir, final_frame))
        and (
            expected_visual_budget is None
            or _visual_budget_qa_is_valid(path, expected_visual_budget)
        )
    )


def _visual_budget_qa_is_valid(
    path: Path, expected_visual_budget: Mapping[str, Any]
) -> bool:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    # Canonical JSON keeps 0/False and 1000/1000.0 distinct, unlike dict equality.
    return isinstance(data, dict) and canonical_json_hash(
        data.get("visual_budget")
    ) == canonical_json_hash(dict(expected_visual_budget))


def _timing_qa_is_valid(path: Path, run_dir: Path, final_frame: int | None) -> bool:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        audio_ms = data["audio_duration_ms"]
        composition_ms = data["composition_duration_ms"]
        trailing_ms = data["trailing_visual_ms"]
        measured_ms = inspect_wav(run_dir / "audio" / "narration.wav").duration_ms
        timing_record = json.loads((run_dir / "scene-timing.json").read_text(encoding="utf-8"))
        if timing_record.get("intentional_tail_frames", 0) != 0:
            return False
        expected = audio_timing_qa(measured_ms, final_frame, timing_record=timing_record)
        drift_ms = data["max_scene_drift_ms"]
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return (
        all(
            type(value) is int and value >= 0
            for value in (audio_ms, composition_ms, trailing_ms, drift_ms)
        )
        and {key: data[key] for key in expected} == expected
    )


def _clip_qa_is_valid(run_dir: Path, clip_id: str) -> bool:
    try:
        render_input = json.loads(
            (run_dir / f"clips/{clip_id}.render-input.json").read_text(encoding="utf-8")
        )
        timing = json.loads(
            (run_dir / f"clips/{clip_id}.scene-timing.json").read_text(encoding="utf-8")
        )
        scenes = render_input["scenes"]
        end = scenes[-1]["start_frame"] + scenes[-1]["duration_frames"]
        frames = end + render_input["youtube_cta"]["duration_frames"]
        if frames <= CTA_FRAMES or frames > MAX_CLIP_FRAMES or timing.get("intentional_tail_frames") != CTA_FRAMES:
            return False
        expected_alignment = [
            (scene["id"], round(scene["start_frame"] * 1000 / 30)) for scene in scenes
        ] + [(f"{clip_id}-CTA", round(end * 1000 / 30))]
        if [(row["scene_id"], row["video_start_ms"]) for row in timing["audio_alignment"]] != expected_alignment:
            return False
        measured = inspect_wav(run_dir / f"audio/clips/{clip_id}.wav").duration_ms
        expected = audio_timing_qa(measured, frames, timing_record=timing)
        recorded = json.loads(
            (run_dir / f"clips/{clip_id}.video-qa.json").read_text(encoding="utf-8")
        )
        return canonical_json_hash(recorded) == canonical_json_hash(expected)
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        return False


def _completed_v2_project(
    project: ProjectManifestV2, input_hash: str
) -> ProjectManifestV2:
    context = TransitionContext(
        active_revision=project.active_revision,
        current_input_hash=input_hash,
        validated_artifacts=frozenset(
            {
                MEDICAL_APPROVAL_ARTIFACT,
                "renders/render-manifest.json",
                V2_VIDEO_QA_ARTIFACT,
            }
        ),
    )
    producing = project
    if project.state is WorkflowState.MEDICALLY_APPROVED:
        producing = transition_v2(
            project, WorkflowState.PRODUCTION_IN_PROGRESS, context
        )
    complete = transition_v2(
        producing, WorkflowState.AWAITING_VIDEO_REVIEW, context
    )
    hashes = dict(complete.artifact_hashes)
    hashes[PRODUCTION_ARTIFACT] = input_hash
    return complete.model_copy(update={"artifact_hashes": hashes})


def submit_video(project_dir: Path) -> None:
    """Submit a held final render to the doctor's video gate after product review."""
    from healthvideo.workflows.product_review import (
        mark_submitted,
        require_passed_review,
    )

    layout = resolve_project_layout(project_dir)
    project = layout.manifest
    assert isinstance(project, ProjectManifestV2)
    if project.state is not WorkflowState.PRODUCTION_IN_PROGRESS:
        raise ValueError(f"submit_video cần production_in_progress, đang là {project.state.value}")
    input_hash = project.artifact_hashes.get(PRODUCTION_ARTIFACT)
    if not input_hash:
        raise ValueError("Chưa có bản dựng cuối để nộp bác sĩ.")
    from healthvideo.workflows import script_review

    script_review.require_passed_review(project_dir)
    require_passed_review(project_dir)
    _ensure_v2_medical_approval_current(layout.artifact_root)
    from healthvideo.workflows.external_revision import is_external, validate_render

    external = is_external(layout.artifact_root)
    if external:
        validate_render(layout.artifact_root)
    from healthvideo.workflows.gate_review import video_qa_blockers

    blockers = video_qa_blockers(layout.artifact_root)
    if blockers:
        raise ValueError(f"QA video chưa đạt, không thể mở cổng bác sĩ: {'; '.join(blockers)}")
    if not external:
        sync_revision_post_chapters(layout.artifact_root)
    refresh_presentation_warnings(layout.artifact_root)
    write_yaml_atomic(
        layout.project_dir / "project.yaml",
        _completed_v2_project(project, input_hash).model_dump(mode="json"),
    )
    mark_submitted(layout.artifact_root)


def _production_project(layout: ProjectLayout, project: ProjectManifestV2, input_hash: str,
                        *, hold: bool = False) -> ProjectManifestV2:
    from healthvideo.workflows.gate_review import video_qa_blockers
    from healthvideo.workflows.product_review import REBUILD_MARKER

    (layout.artifact_root / REBUILD_MARKER).unlink(missing_ok=True)
    blockers = video_qa_blockers(layout.artifact_root)
    if not blockers:
        refresh_presentation_warnings(layout.artifact_root)
    if not blockers and review_complete(layout.artifact_root) and not hold:
        from healthvideo.workflows import script_review
        from healthvideo.workflows.product_review import require_passed_review

        try:
            script_review.require_passed_review(layout.project_dir)
            require_passed_review(layout.project_dir)
        except ValueError:
            pass
        else:
            return _completed_v2_project(project, input_hash)
    if review_complete(layout.artifact_root):
        from healthvideo.workflows.product_review import hold as hold_for_review

        hold_for_review(layout.artifact_root, input_hash)
    # No approval transition: Python rendered candidates or the final cut and now awaits
    # agent judgement.
    producing = project
    if project.state is WorkflowState.MEDICALLY_APPROVED:
        producing = transition_v2(project, WorkflowState.PRODUCTION_IN_PROGRESS,
                                  TransitionContext(active_revision=project.active_revision,
                                                    current_input_hash=input_hash,
                                                    validated_artifacts=frozenset({MEDICAL_APPROVAL_ARTIFACT})))
    return producing.model_copy(update={'artifact_hashes': {
        **producing.artifact_hashes, PRODUCTION_ARTIFACT: input_hash,
    }})


def _provider_name(tts: TTSProvider) -> str:
    provider_name = getattr(tts, "provider_name", None)
    if not isinstance(provider_name, str) or not provider_name:
        raise ValueError("TTS provider must define a non-empty provider_name")
    return provider_name


def _input_hash(
    script: Script,
    storyboard: Storyboard,
    author_profile: Mapping[str, Any],
    provider_name: str,
    asset_hashes: Mapping[str, str],
    renderer: Mapping[str, str],
) -> str:
    payload = {
        "author_profile": dict(author_profile),
        "provider": provider_name,
        "script": script.model_dump(mode="json"),
        "storyboard": storyboard.model_dump(mode="json"),
        "evidence_assets": dict(asset_hashes),
        "renderer_identity": dict(renderer),
    }
    return canonical_json_hash(payload)


def _create_staging_directory(renders_dir: Path, slug: str) -> Path:
    renders_dir.mkdir(parents=True, exist_ok=True)
    return Path(mkdtemp(prefix=f".{slug}.produce-", dir=renders_dir))


def _copy_v2_assets(
    revision_root: Path,
    staging_dir: Path,
    storyboard: Storyboard,
    expected_hashes: Mapping[str, str],
    *,
    r5_assets: tuple[R5RevisionAsset, ...] = (),
    illustration_variants: Mapping[str, Mapping[str, str]] | None = None,
) -> None:
    paths = referenced_evidence_assets(revision_root, storyboard)
    paths.update(
        referenced_storyboard_assets(
            revision_root,
            storyboard,
            manifest_for_storyboard(
                revision_root,
                storyboard,
                load_asset_manifest(revision_root / "assets/asset-manifest.yaml"),
            ),
        )
    )
    for asset in r5_assets:
        paths[asset.path] = revision_root.joinpath(*Path(asset.path).parts)
    for relative, source in paths.items():
        destination = staging_dir.joinpath(*Path(relative).parts)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
        if sha256_file(destination) != expected_hashes[relative]:
            raise ValueError(f"Visual asset changed while staging: {relative}")
    # 3D.57 side images: bound to the render input by sha256, copied beside the originals.
    for relative, digest in variant_files(illustration_variants or {}).items():
        destination = staging_dir.joinpath(*PurePosixPath(relative).parts)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(revision_root.joinpath(*PurePosixPath(relative).parts), destination)
        if sha256_file(destination) != digest:
            raise ValueError(f"Visual asset changed while staging: {relative}")


def _promote_run(staging_dir: Path, run_dir: Path) -> None:
    """Publish a staged run with one rename, replacing an unusable run if present."""
    replace_directory_atomic(staging_dir, run_dir)


def _write_json_atomic(path: Path, data: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(f"{path.suffix}.tmp")
    try:
        with temporary.open("w", encoding="utf-8", newline="\n") as stream:
            json.dump(
                data, stream, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            )
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _record_motion_qa(run_dir: Path, visuals: Mapping[str, str]) -> None:
    """Motion is evidence only: decoder/report failures never fail production."""
    from healthvideo.render.motion_report import measure_video

    try:
        timing = json.loads((run_dir / "scene-timing.json").read_text(encoding="utf-8"))
        # The shared timing includes clip-only hooks/outros; visuals identifies the measured cut.
        cut_scenes = [row for row in timing["scenes"] if row["scene_id"] in visuals]
        if not cut_scenes or visuals.keys() - {row["scene_id"] for row in cut_scenes}:
            raise ValueError("Scene timing does not cover the measured cut")
        report = measure_video(run_dir / OUTPUT_NAME, {**timing, "scenes": cut_scenes}, visuals)
        _write_json_atomic(run_dir / "motion-report.json", report)
        summary = {"passed": report["passed"], "max_static_s": report["max_static_s"],
                   "violation_count": len(report["scenes_with_violation"])}
    except (OSError, RuntimeError, ValueError, KeyError) as error:
        summary = {"error": str(error)}
        (run_dir / "motion-report.json").unlink(missing_ok=True)
    qa_path = run_dir / "video-qa.json"
    data = json.loads(qa_path.read_text(encoding="utf-8"))
    _write_json_atomic(qa_path, {**data, "motion": summary})


def _promote_motion_report(revision_root: Path) -> None:
    source = revision_root / "renders/motion-report.json"
    target = revision_root / "reviews/motion-report.json"
    if source.is_file():
        _write_json_atomic(target, json.loads(source.read_text(encoding="utf-8")))
    else:
        target.unlink(missing_ok=True)


def _promote_pronunciation_qa(revision_root: Path, input_hash: str) -> None:
    pronunciation_source = revision_root / "renders/pronunciation-qa.json"
    if pronunciation_source.is_file():
        pronunciation_data = json.loads(pronunciation_source.read_text(encoding="utf-8"))
        if pronunciation_data.get("input_hash") != input_hash:
            raise ValueError("Pronunciation QA does not match active render")
        _write_json_atomic(revision_root / "reviews/pronunciation-qa.json", pronunciation_data)


def _promote_r5_quality_report(revision_root: Path) -> None:
    source = revision_root / "renders/quality-report.json"
    if source.is_file():
        target = revision_root / R5_QUALITY_REPORT
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_suffix(f"{target.suffix}.tmp")
        try:
            shutil.copyfile(source, temporary)
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
