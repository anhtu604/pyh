"""Storyboard & visual asset validation step for Storyboard Director (`storyboard_design`)."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from difflib import get_close_matches
from pathlib import Path, PurePosixPath
from tempfile import mkdtemp
from typing import Any, get_args

import yaml
from pydantic import ValidationError

from healthvideo.anatomy3d.catalog import (
    KNOWN_HISTOLOGY,
    KNOWN_PARTICLES,
    KNOWN_SUB_ANCHORS,
    load_catalog,
)
from healthvideo.domain.asset_manifest import AssetManifest
from healthvideo.domain.clip_plan import ClipPlan
from healthvideo.domain.director_lint import lint_storyboard_direction
from healthvideo.domain.hook_outro import CHANNEL_OUTRO_TEXT, OUTRO_TEXT
from healthvideo.domain.outline import Outline, validate_outline
from healthvideo.domain.project_v2 import ProjectManifestV2, WorkflowState
from healthvideo.domain.quality_standards import (
    R5_STORYSHOT_SHARE_RULE,
    storyshot_share_findings,
)
from healthvideo.domain.queue import SERIES_DISTRIBUTION, TIKTOK_FULL_DISTRIBUTION
from healthvideo.domain.script import Script
from healthvideo.domain.state_graph import TransitionContext, transition_v2
from healthvideo.domain.storyboard import (
    ANATOMY3D_CATALOG_PATH,
    Anatomy3DSpec,
    Storyboard,
    StoryboardSceneError,
    validate_style_a_mascot_poses,
)
from healthvideo.storage.files import (
    canonical_json_hash,
    read_agent_yaml,
    read_yaml,
    replace_directory_atomic,
    sha256_file,
    write_text_atomic,
    write_yaml_atomic,
)
from healthvideo.storage.revision_lock import revision_lock
from healthvideo.workflows import incidents
from healthvideo.workflows.citations import SceneCitationError
from healthvideo.workflows.create_project_v2 import project_distribution
from healthvideo.workflows.draft import _project, _validate, validate_estimated_layout
from healthvideo.workflows.factory_standards import style_a_active

_LOG = logging.getLogger(__name__)
_PINNED_OUTRO_TEXTS = frozenset({CHANNEL_OUTRO_TEXT, OUTRO_TEXT})
STORYBOARD_CONTRACT_VERSION = 1
_STORYBOARD_INPUT_FILES = (
    "script/script.yaml",
    "script/outline.yaml",
    "explainer/explainer.yaml",
    "evidence/ledger.yaml",
    "workflow/standards.yaml",
    "assets/r5/catalog.yaml",
)


def _anatomy3d_keys() -> dict[str, tuple[str, ...]]:
    assets = load_catalog(ANATOMY3D_CATALOG_PATH).assets
    return {
        "template": tuple(get_args(Anatomy3DSpec.model_fields["template"].annotation)),
        "organs / flows.vessel": tuple(sorted(assets)),
        "labels.anchor": tuple(sorted(assets.keys() | KNOWN_SUB_ANCHORS)),
        "beats.histology": tuple(sorted(KNOWN_HISTOLOGY)),
        "flows.particles": tuple(sorted(KNOWN_PARTICLES)),
    }


def anatomy3d_prompt_context() -> str:
    """List the keys accepted by authored anatomy3d specs."""
    keys = _anatomy3d_keys()
    rows = [f"- `{field}` — {', '.join(values)}" for field, values in keys.items()]
    return "\n".join(["## Khóa giải phẫu 3D hợp lệ", *rows])


def medanim_library_prompt_context(project_dir: Path, *, stage: bool = True) -> str:
    """Approved, topic-matched licensed images for the storyboard_design prompt.

    Stages them into ``assets/r5/catalog.yaml`` (R5 revisions, before medical approval)
    and writes ``reviews/medanim-library.yaml``; unapproved library entries are never offered.
    """
    from healthvideo.workflows import medanim_library

    try:
        report = medanim_library.prepare_storyboard_library(
            project_dir.parent.parent, project_dir, stage=stage,
        )
    except (OSError, ValueError, TypeError, yaml.YAMLError) as exc:
        return f"## Thư viện ảnh giải phẫu có nguồn (library/medanim)\n- Chưa đọc được thư viện: {exc}"
    return medanim_library.library_prompt_block(report)


def _record_medanim_library(
    project_dir: Path, staging: Path, storyboard: Storyboard, revision: str,
) -> list[Any]:
    """Write the library step report for R5 revisions; return advisory (warn) style issues only."""
    from healthvideo.domain.script_style import StyleIssue
    from healthvideo.workflows import medanim_library
    from healthvideo.workflows.adopt_r5 import r5_active

    if not r5_active(staging):
        return []
    report_path = staging / medanim_library.MEDANIM_LIBRARY_REPORT
    try:
        report = medanim_library.build_library_report(project_dir.parent.parent, staging, revision=revision)
    except (OSError, ValueError, TypeError, yaml.YAMLError) as exc:
        report = {"schema_version": "1.0", "revision": revision, "error": f"Không đọc được thư viện: {exc}"}
    try:
        previous = read_yaml(report_path) if report_path.is_file() else {}
    except (OSError, ValueError, TypeError, yaml.YAMLError):
        previous = {}
    if isinstance(previous, dict) and previous.get("staged"):
        # Keep what the factory staged before the agent ran; this pass only re-reads.
        report["staged"] = previous["staged"]
    write_yaml_atomic(report_path, report)
    first_scene = storyboard.scenes[0].id if storyboard.scenes else "storyboard"
    issues = []
    if report.get("missing_images"):
        issues.append(StyleIssue(
            first_scene, "medanim_library_missing",
            "Chủ đề chưa có ảnh thư viện được bác sĩ duyệt; cần luồng tìm ảnh mới "
            f"(xem {medanim_library.MEDANIM_LIBRARY_REPORT}).",
            "warn",
        ))
    for item in report.get("unapproved_in_use") or []:
        scenes = item.get("scenes") or [first_scene]
        issues.append(StyleIssue(
            str(scenes[0]), "medanim_library_unapproved",
            f"Ảnh {item.get('id')} ({item.get('file')}) chưa thuộc mục thư viện bác sĩ đã duyệt; "
            f"cảnh {', '.join(map(str, scenes))}.",
            "warn",
        ))
    return issues


def storyboard_input_hash(revision: Path) -> str:
    """Hash direct revision inputs and contract version for storyboard checkpoints."""
    files = {
        rel: sha256_file(revision / rel)
        for rel in _STORYBOARD_INPUT_FILES
        if (revision / rel).is_file()
    }
    files["profiles/anatomy3d.yaml"] = sha256_file(ANATOMY3D_CATALOG_PATH)
    return canonical_json_hash({"contract_version": STORYBOARD_CONTRACT_VERSION, "files": files})


def normalize_outro(data: dict, script) -> dict:
    """Normalize the final long-form scene to nonmedical brand_outro when script ends with pinned outro."""
    if not isinstance(data, dict) or not isinstance(data.get("scenes"), list) or not data["scenes"]:
        return data
    lines = script.get("lines", []) if isinstance(script, dict) else getattr(script, "lines", [])
    main_lines = [
        line
        for line in lines
        if not (line.get("clip_id") if isinstance(line, dict) else getattr(line, "clip_id", None))
    ]
    if not main_lines:
        return data
    last_line = main_lines[-1]
    last_text = last_line.get("text") if isinstance(last_line, dict) else getattr(last_line, "text", None)
    if last_text not in _PINNED_OUTRO_TEXTS:
        return data
    scenes = data["scenes"]
    last_idx = None
    for idx in range(len(scenes) - 1, -1, -1):
        scene = scenes[idx]
        if isinstance(scene, dict) and not scene.get("clip_only"):
            last_idx = idx
            break
    if last_idx is None:
        return data
    current = scenes[last_idx]
    if (
        current.get("visual") == "brand_outro"
        and current.get("claim_id") is None
        and current.get("source_marker") is None
    ):
        return data
    updated_scenes = list(scenes)
    final_scene = dict(current)
    final_scene["visual"] = "brand_outro"
    final_scene["claim_id"] = None
    final_scene["source_marker"] = None
    updated_scenes[last_idx] = final_scene
    return {**data, "scenes": updated_scenes}


def _anatomy3d_schema_feedback(error: ValidationError, raw_scenes: list) -> list[dict]:
    """Localize authored 3D errors and suggest catalog keys for spelling errors."""
    findings = []
    keys = None
    for issue in error.errors():
        loc = issue["loc"]
        if len(loc) < 2 or loc[0] != "scenes" or not isinstance(loc[1], int):
            continue
        scene = raw_scenes[loc[1]]
        if not isinstance(scene, dict) or not isinstance(scene.get("id"), str):
            continue
        scene_id = scene["id"]
        loc = loc[2:]
        message = issue["msg"]
        if not loc:
            findings.extend(_anatomy3d_precheck_feedback(message.removeprefix("Value error, "), {scene_id}))
            continue
        if loc[0] != "anatomy3d" or "Anatomy3DRenderProps" in loc:
            continue
        field = ".".join(str(part) for part in loc if not str(part).startswith("function-after["))
        value = issue["input"]
        match = re.search(r"Unknown anatomy3d (asset|anchor|histology|particle) key: '([^']+)'", message)
        category = None
        if match and isinstance(value, dict):
            kind, value = match.groups()
            category = {
                "asset": "organs / flows.vessel", "anchor": "labels.anchor",
                "histology": "beats.histology", "particle": "flows.particles",
            }[kind]
            spec = issue["input"]
            if kind == "asset":
                if value in spec.get("organs", ()):
                    field = f"anatomy3d.organs.{spec['organs'].index(value)}"
                else:
                    field = "anatomy3d.flows.vessel"
            else:
                field = f"anatomy3d.{category}"
        elif field == "anatomy3d.template":
            category = "template"
        elif field == "anatomy3d":
            match = re.search(r"\banatomy3d\.([\w.]+)", message)
            if match:
                field = match[0]
        if category and isinstance(value, str):
            if keys is None:
                keys = _anatomy3d_keys()
            matches = get_close_matches(value, keys[category], n=1, cutoff=0.5)
            if matches:
                message += f". Khóa hợp lệ gần nhất: {matches[0]}"
        findings.append({"scenes": [scene_id], "field": field, "message": message})
    return findings


def _anatomy3d_precheck_feedback(message: str, scene_ids: set[str]) -> list[dict]:
    findings = []
    for line in message.splitlines():
        match = re.match(r"Scene (\S+): (.*)", line)
        if line.startswith("anatomy_3d chiếm "):
            scenes = [scene for scene in line.partition(": ")[2].split(", ") if scene in scene_ids]
            field = "visual"
        elif match and match[1] in scene_ids:
            scenes = [match[1]]
            reason = match[2]
            if reason.startswith("anatomy3d."):
                field = reason.split()[0]
            elif reason.startswith("anatomy3d "):
                field = "anatomy3d"
            elif reason.startswith("bậc zoom "):
                field = "anatomy3d.beats"
            elif reason.startswith("neo "):
                field = "anatomy3d.labels.text"
            elif reason.startswith("narration nhiều dòng "):
                field = "narration"
            else:
                continue
        else:
            continue
        findings.append({"scenes": scenes, "field": field, "message": line})
    return findings


def _localized_storyboard_failure(
    revision_id: str,
    path: str,
    exc: BaseException,
    *,
    scene_ids: set[str] | None = None,
    raw_scenes: list | None = None,
    prefix: str = "",
) -> incidents.Incident:
    valid_ids = set(scene_ids or ())
    if not valid_ids and isinstance(raw_scenes, list):
        valid_ids = {
            str(item["id"])
            for item in raw_scenes
            if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"]
        }
    scenes: list[str] = []
    field: str | None = None

    def add_scene(scene_id: str) -> None:
        if scene_id and (not valid_ids or scene_id in valid_ids) and scene_id not in scenes:
            scenes.append(scene_id)

    if isinstance(exc, StoryboardSceneError):
        for sid in exc.scenes:
            add_scene(sid)
        field = exc.field
    elif isinstance(exc, ValidationError):
        for issue in exc.errors():
            inner = (issue.get("ctx") or {}).get("error")
            if isinstance(inner, StoryboardSceneError):
                for sid in inner.scenes:
                    add_scene(sid)
                if field is None and inner.field:
                    field = inner.field
            loc = issue.get("loc") or ()
            if (
                len(loc) > 1
                and loc[0] == "scenes"
                and isinstance(loc[1], int)
                and isinstance(raw_scenes, list)
                and 0 <= loc[1] < len(raw_scenes)
                and isinstance(raw_scenes[loc[1]], dict)
                and isinstance(raw_scenes[loc[1]].get("id"), str)
            ):
                add_scene(raw_scenes[loc[1]]["id"])
                if field is None and len(loc) > 2:
                    field = str(loc[2])

    raw_message = str(exc) or type(exc).__name__
    if isinstance(exc, ValidationError) and isinstance(raw_scenes, list):
        findings = _anatomy3d_schema_feedback(exc, raw_scenes)
    else:
        findings = _anatomy3d_precheck_feedback(raw_message, valid_ids)
    for finding in findings:
        for scene_id in finding["scenes"]:
            add_scene(scene_id)
    if findings:
        if len({finding["field"] for finding in findings}) == 1:
            field = findings[0]["field"]
        if isinstance(exc, ValidationError):
            notes = [f"Scene {', '.join(f['scenes'])}: {f['field']}: {f['message']}" for f in findings]
            raw_message = "\n".join([*notes, raw_message])
    message = f"{prefix}{raw_message}" if prefix else raw_message
    target = incidents.Target(
        file=path,
        scene=scenes[0] if len(scenes) == 1 else None,
        field=field if len(scenes) == 1 else None,
    )
    details = {"findings": [*findings, {"scenes": list(scenes), "message": message}]} if scenes else None
    return incidents.Incident(
        revision_id,
        "storyboard_design",
        "agent.validation.storyboard",
        target,
        "",
        "deterministic_data",
        message,
        details=details,
    )


def _validate_with_style_and_layout(
    revision: Path,
    project_dir: Path,
    script: Script,
    storyboard: Storyboard,
    assets: AssetManifest,
    *,
    project: ProjectManifestV2,
    clip_plan: ClipPlan | None = None,
) -> list:
    """Run structural, Style A mascot pose, and variety/layout checks without masking one with another."""
    style_issues = _validate(
        revision, script, storyboard, assets, project=project, check_visual_variety=False,
        check_script_structure=False,
    )
    style_exc: StoryboardSceneError | None = None
    if style_a_active(revision):
        try:
            validate_style_a_mascot_poses(storyboard)
        except StoryboardSceneError as exc:
            style_exc = exc
    layout_exc: BaseException | None = None
    try:
        validate_estimated_layout(
            project_dir, script, storyboard, assets, clip_plan=clip_plan, check_visual_variety=True,
        )
    except (incidents.IncidentError, ValueError) as exc:
        layout_exc = exc
    # Motion estimates remain in presentation_contract_findings and the repair brief.
    # They do not prevent a structurally valid storyboard from reaching medical review.
    if style_exc is not None and layout_exc is not None:
        combined_findings: list[dict] = [
            {
                "scenes": list(style_exc.scenes),
                "field": style_exc.field,
                "rule": "style_a.mascot_pose",
                "message": str(style_exc),
            }
        ]
        if isinstance(layout_exc, incidents.IncidentError):
            combined_findings.extend(
                f for f in (layout_exc.incident.details or {}).get("findings") or ()
                if isinstance(f, dict)
            )
        all_scenes = list(dict.fromkeys(
            s for f in combined_findings for s in (f.get("scenes") or ()) if isinstance(s, str)
        ))
        raise incidents.validation_error(
            "storyboard_design",
            "agent.validation.storyboard",
            incidents.Target(
                file="storyboard/storyboard.yaml",
                scene=all_scenes[0] if len(all_scenes) == 1 else None,
            ),
            f"{style_exc}\n{layout_exc}",
            details={"findings": combined_findings},
        )
    if style_exc is not None:
        raise style_exc
    if layout_exc is not None:
        raise layout_exc
    return style_issues


def storyboard_failure(project_dir: Path) -> incidents.Incident | None:
    """Return the first failed storyboard check with its artifact target."""
    revision_id = ""

    def failure(path: str, message: str, *, missing: tuple[str, ...] = ()) -> incidents.Incident:
        return incidents.Incident(
            revision_id, "storyboard_design",
            "missing_inputs" if missing else "agent.validation.storyboard",
            incidents.Target(file=path), "", "deterministic_data", message,
            details={"missing": list(missing)} if missing else None,
        )

    project_file = project_dir / "project.yaml"
    if not project_file.is_file():
        return failure("project.yaml", "thiếu project.yaml", missing=("project.yaml",))
    try:
        project = _project(project_dir)
    except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
        return failure("project.yaml", f"project.yaml lỗi: {exc}")
    revision_id = project.active_revision
    revision = project_dir / "revisions" / revision_id
    required = (
        "script/script.yaml",
        "storyboard/storyboard.yaml",
        "assets/asset-manifest.yaml",
    )
    missing = tuple(rel for rel in required if not (revision / rel).is_file())
    if missing:
        return failure(missing[0], "thiếu " + ", ".join(missing), missing=missing)
    try:
        script = Script.model_validate(read_yaml(revision / required[0]))
    except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
        return failure(required[0], f"script/script.yaml lỗi: {exc}")
    raw_storyboard = None
    try:
        raw_storyboard = read_yaml(revision / required[1])
        storyboard = Storyboard.model_validate(raw_storyboard)
    except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
        raw_scenes = raw_storyboard.get("scenes") if isinstance(raw_storyboard, dict) else None
        return _localized_storyboard_failure(
            revision_id, required[1], exc, raw_scenes=raw_scenes, prefix="storyboard/storyboard.yaml lỗi: "
        )
    try:
        assets = AssetManifest.model_validate(read_yaml(revision / required[2]))
    except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
        return failure(required[2], f"assets/asset-manifest.yaml lỗi: {exc}")
    # Report this structural error before timing checks can mask its scene.
    if storyboard.quality_profile == "r5_v1":
        for scene in storyboard.scenes:
            for shot in scene.shots or ():
                if shot.component == "CreditCard" and not shot.asset_paths:
                    return incidents.Incident(
                        revision_id, "storyboard_design", "needs_asset.credit_card",
                        incidents.Target(file=required[1], scene=scene.id, shot=shot.id), "",
                        "content_quality", "CreditCard requires used asset metadata",
                    )
    try:
        _validate_with_style_and_layout(
            revision, project_dir, script, storyboard, assets, project=project,
        )
    except incidents.IncidentError as exc:
        failure = incidents.exception_incident(exc, revision=revision_id, station="storyboard_design")
        anatomy_findings = _anatomy3d_precheck_feedback(failure.message, {s.id for s in storyboard.scenes})
        if anatomy_findings:
            details = dict(failure.details or {})
            details["findings"] = [*(details.get("findings") or ()), *anatomy_findings]
            failure = replace(failure, details=details)
        return failure
    except SceneCitationError as exc:
        return incidents.Incident(
            revision_id, "storyboard_design", "agent.validation.storyboard",
            incidents.Target(file=required[1], scene=exc.scene, field=exc.field),
            "", "deterministic_data", str(exc),
        )
    except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
        return _localized_storyboard_failure(
            revision_id,
            required[1],
            exc,
            scene_ids={scene.id for scene in storyboard.scenes},
        )
    clip_path = revision / "script/clip-plan.yaml"
    if (project_distribution(project_dir) not in {SERIES_DISTRIBUTION, TIKTOK_FULL_DISTRIBUTION}
            and storyboard.format_profile == "youtube_long" and clip_path.is_file()):
        try:
            ClipPlan.model_validate(read_yaml(clip_path))
        except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
            return failure("script/clip-plan.yaml", f"script/clip-plan.yaml lỗi: {exc}")
    outline_path = revision / "script/outline.yaml"
    if outline_path.is_file():
        try:
            ledger = read_yaml(revision / "evidence/ledger.yaml")
            claim_ids = [
                str(item.get("id"))
                for item in ledger.get("claims", [])
                if isinstance(item, dict) and item.get("id")
            ]
            validate_outline(Outline.model_validate(read_yaml(outline_path)), storyboard, claim_ids)
        except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
            return failure("script/outline.yaml", f"script/outline.yaml lỗi: {exc}")
    return None


def storyboard_validation_error(project_dir: Path) -> str | None:
    failure = storyboard_failure(project_dir)
    return failure.message if failure is not None else None


def storyboard_ready(project_dir: Path) -> bool:
    """Return True when active revision has valid storyboard, asset manifest, and clip plan if required."""
    return storyboard_validation_error(project_dir) is None


def submit_storyboard_design(
    project_dir: Path,
    storyboard_file: Path,
    assets_file: Path,
    *,
    clip_plan_file: Path | None = None,
    outline_file: Path | None = None,
) -> ProjectManifestV2:
    """Validate and atomically store storyboard, asset manifest, and optional clip-plan."""
    if project_distribution(project_dir) in {SERIES_DISTRIBUTION, TIKTOK_FULL_DISTRIBUTION}:
        # Series and tiktok_full projects do not use script/clip-plan.yaml.
        clip_plan_file = None
    project = _project(project_dir)
    revision = project_dir / "revisions" / project.active_revision
    # The sibling lock survives whole-revision promotion and coordinates voice
    # saves from other CLI processes. Agent reasoning happens before this call.
    with revision_lock(revision):
        from healthvideo.workflows import rework

        files = {'storyboard/storyboard.yaml': storyboard_file, 'assets/asset-manifest.yaml': assets_file}
        if clip_plan_file is not None:
            files['script/clip-plan.yaml'] = clip_plan_file
        if outline_file is not None:
            files['script/outline.yaml'] = outline_file
        rework.check_storyboard(project_dir, files)
        try:
            result = _submit_storyboard_design(
                project_dir, storyboard_file, assets_file,
                clip_plan_file=clip_plan_file, outline_file=outline_file,
            )
        except ValueError as error:
            rework.storyboard_failure(project_dir, files, error)
            raise
        (revision / rework.STORYBOARD_PLAN).unlink(missing_ok=True)
        (revision / "storyboard/parts-checkpoint.yaml").unlink(missing_ok=True)
        return result


def _submit_storyboard_design(
    project_dir: Path,
    storyboard_file: Path,
    assets_file: Path,
    *,
    clip_plan_file: Path | None = None,
    outline_file: Path | None = None,
) -> ProjectManifestV2:
    project = _project(project_dir)
    if project.state not in {
        WorkflowState.EVIDENCE_READY,
        WorkflowState.DRAFT_READY,
        WorkflowState.NEEDS_MEDICAL_REVISION,
    }:
        raise ValueError(
            "storyboard submission requires evidence_ready, draft_ready, or needs_medical_revision"
        )
    revision = project_dir / "revisions" / project.active_revision
    script_path = revision / "script/script.yaml"
    if not script_path.is_file():
        raise ValueError("storyboard submission requires script/script.yaml first")
    script_data = read_yaml(script_path)
    script = Script.model_validate(script_data)
    raw_storyboard = read_agent_yaml(storyboard_file)
    normalized_storyboard = normalize_outro(raw_storyboard, script)
    outro_normalized = normalized_storyboard != raw_storyboard
    try:
        storyboard = Storyboard.model_validate(normalized_storyboard)
    except ValidationError as exc:
        raw_scenes = normalized_storyboard.get("scenes") if isinstance(normalized_storyboard, dict) else None
        if isinstance(raw_scenes, list) and _anatomy3d_schema_feedback(exc, raw_scenes):
            failure = _localized_storyboard_failure(
                revision.name, "storyboard/storyboard.yaml", exc, raw_scenes=raw_scenes,
            )
            raise ValueError(failure.message) from exc
        raise
    assets = AssetManifest.model_validate(read_agent_yaml(assets_file))
    clip_plan = ClipPlan.model_validate(read_agent_yaml(clip_plan_file)) if clip_plan_file else None
    outline = Outline.model_validate(read_agent_yaml(outline_file)) if outline_file else None

    staging = Path(mkdtemp(prefix=f".{revision.name}.storyboard-", dir=revision.parent))
    promoted = False
    try:
        shutil.copytree(revision, staging, dirs_exist_ok=True)
        write_yaml_atomic(
            staging / "storyboard/storyboard.yaml", storyboard.model_dump(mode="json")
        )
        write_yaml_atomic(
            staging / "assets/asset-manifest.yaml", assets.model_dump(mode="json")
        )
        if clip_plan is not None:
            write_yaml_atomic(
                staging / "script/clip-plan.yaml", clip_plan.model_dump(mode="json")
            )
        if outline is not None:
            write_yaml_atomic(
                staging / "script/outline.yaml", outline.model_dump(mode="json")
            )
        style_issues = _validate_with_style_and_layout(
            staging, project_dir, script, storyboard, assets, project=project, clip_plan=clip_plan,
        )
        style_issues = [
            *style_issues,
            *_record_medanim_library(project_dir, staging, storyboard, project.active_revision),
        ]
        if (staging / "script/outline.yaml").is_file():
            ledger = read_yaml(staging / "evidence/ledger.yaml")
            claim_ids = [
                str(item.get("id"))
                for item in ledger.get("claims", [])
                if isinstance(item, dict) and item.get("id")
            ]
            validate_outline(
                Outline.model_validate(read_yaml(staging / "script/outline.yaml")),
                storyboard,
                claim_ids,
            )
        write_text_atomic(
            staging / "reviews/style-lint.json",
            json.dumps(
                {"issues": [issue.to_dict() for issue in style_issues]},
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
        )
        try:
            director_issues = lint_storyboard_direction(storyboard)
            write_text_atomic(
                staging / "reviews/director-lint.json",
                json.dumps(
                    {"issues": [issue.to_dict() for issue in director_issues]},
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n",
            )
        except Exception:  # noqa: BLE001
            _LOG.warning(
                "director lint failed for %s/%s; continuing submission",
                project_dir.name,
                project.active_revision,
                exc_info=True,
            )
        changed = project
        if project.state is WorkflowState.EVIDENCE_READY:
            context = TransitionContext(
                active_revision=project.active_revision,
                current_input_hash=canonical_json_hash(script_data),
                validated_artifacts=frozenset({"script/script.yaml"}),
            )
            changed = transition_v2(project, WorkflowState.DRAFT_READY, context)
        from healthvideo.workflows.rework import STORYBOARD_PLAN

        if (revision / STORYBOARD_PLAN).is_file():
            # Inputs have passed the same validators above. Preserve their exact source
            # so model defaults/serialization cannot rewrite accepted sibling scenes.
            originals = {'storyboard/storyboard.yaml': storyboard_file,
                         'assets/asset-manifest.yaml': assets_file,
                         'script/clip-plan.yaml': clip_plan_file, 'script/outline.yaml': outline_file}
            for relative, original in originals.items():
                if original is None:
                    continue
                if relative == 'storyboard/storyboard.yaml' and outro_normalized:
                    write_yaml_atomic(staging / relative, normalized_storyboard)
                else:
                    (staging / relative).write_bytes(original.read_bytes())
        replace_directory_atomic(staging, revision)
        promoted = True
        if changed != project:
            write_yaml_atomic(project_dir / "project.yaml", changed.model_dump(mode="json"))
        return changed
    finally:
        if not promoted and staging.exists():
            shutil.rmtree(staging, ignore_errors=True)


_R5_SCENE_LINE_RE = re.compile(
    r"^\s*Scene\s+(S\d+|HOOK|OUTRO)(?:\s+shot\s+(\S+))?(?:\s+frame\s+\[\d+,\d+\))?:\s*(.+?)(?:;\s*owner=\S+)?\s*$"
)
_R5_ANALYSIS_CACHE_MAX = 64
# Same string as render/motion_estimate.RULE (kept literal to avoid importing the renderer model here).
MOTION_STATIC_RULE = "r5.motion.static_estimate"


@dataclass(frozen=True)
class _R5Analysis:
    findings: tuple[dict[str, Any], ...] = ()
    contract_findings: tuple[dict[str, Any], ...] = ()
    quality_findings: tuple[dict[str, Any], ...] = ()
    contract_lines: tuple[str, ...] = ()
    quality_lines: tuple[str, ...] = ()
    quality_estimated: bool = False
    quality_report: Any = None
    has_quality_findings: bool = False
    motion_report: Any = None


_R5_ANALYSIS_CACHE: dict[str, _R5Analysis] = {}


def clear_r5_analysis_cache() -> None:
    """Clear the in-memory hash-keyed R5 analysis cache (primarily for tests/benchmarks)."""
    _R5_ANALYSIS_CACHE.clear()


def _parse_r5_contract_text_findings(message: str) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    for raw_line in (message or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("R5 storyboard contract failed"):
            continue
        match = _R5_SCENE_LINE_RE.match(line)
        if not match:
            continue
        scene_id, shot_id, body = match.groups()
        findings.append({
            "scenes": [scene_id],
            "shot": shot_id if shot_id and shot_id != "*" else None,
            "rule": "r5.contract",
            "message": body.strip(),
        })
    return findings


def _raw_payload_hash(payload: bytes | Mapping[str, Any] | None, fallback_path: Path) -> str | None:
    if payload is None:
        return sha256_file(fallback_path) if fallback_path.is_file() else None
    if isinstance(payload, bytes):
        return hashlib.sha256(payload).hexdigest()
    return canonical_json_hash(payload)


def _r5_analysis_cache_key(
    revision_root: Path,
    *,
    storyboard_raw: bytes | Mapping[str, Any] | None,
    asset_manifest_raw: bytes | Mapping[str, Any] | None,
) -> tuple[str, bool] | None:
    """Return ``(cache_key, expects_real_timing)`` or ``None`` if inputs are missing."""
    script_path = revision_root / "script/script.yaml"
    sb_path = revision_root / "storyboard/storyboard.yaml"
    am_path = revision_root / "assets/asset-manifest.yaml"
    if not script_path.is_file() or (storyboard_raw is None and not sb_path.is_file()):
        return None
    try:
        script_hash = sha256_file(script_path)
        sb_hash = _raw_payload_hash(storyboard_raw, sb_path)
        am_hash = _raw_payload_hash(asset_manifest_raw, am_path)
    except (OSError, TypeError, ValueError):
        return None
    if sb_hash is None:
        return None

    renders_dir = revision_root / "renders"
    timing_path = renders_dir / "scene-timing.json"
    timing_hash: str | None = None
    alignment_hashes: dict[str, str] | None = None
    if timing_path.is_file():
        try:
            timing_hash = sha256_file(timing_path)
            align_dir = renders_dir / "audio/alignment"
            if align_dir.is_dir():
                alignment_hashes = {
                    item.name: sha256_file(item)
                    for item in sorted(align_dir.glob("*.json"))
                    if item.is_file()
                }
        except OSError:
            timing_hash = None
            alignment_hashes = None

    if timing_hash is not None and alignment_hashes:
        return (
            canonical_json_hash({
                "mode": "real",
                "revision_root": str(revision_root.resolve()),
                "script": script_hash,
                "storyboard": sb_hash,
                "manifest": am_hash,
                "timing": timing_hash,
                "alignment": alignment_hashes,
            }),
            True,
        )

    from healthvideo.render import timing as timing_mod
    from healthvideo.tts import pronunciation as pronunciation_mod

    project_dir = (
        revision_root.parents[1]
        if revision_root.parent.name == "revisions" and len(revision_root.parents) >= 2
        else revision_root
    )
    pron_path = pronunciation_mod.PRONUNCIATION_PROFILE_PATH
    try:
        pron_hash = sha256_file(pron_path) if pron_path.is_file() else None
    except OSError:
        pron_hash = None
    try:
        rate_vi = timing_mod.calibrated_rate(project_dir, "vi")
    except (OSError, TypeError, ValueError):
        rate_vi = None
    return (
        canonical_json_hash({
            "mode": "estimated",
            "revision_root": str(revision_root.resolve()),
            "script": script_hash,
            "storyboard": sb_hash,
            "manifest": am_hash,
            "pronunciation": [str(pron_path), pron_hash],
            "rate_vi": rate_vi,
        }),
        False,
    )


def _try_real_timed_quality(
    revision_root: Path,
    script: Script,
    storyboard: Storyboard,
) -> tuple[Any, bool, Storyboard] | None:
    """Measure R5 quality with saved ``produce`` timing/alignment when still matching script."""
    from healthvideo.domain.long_form import long_form_storyboard
    from healthvideo.render.beats import resolve_scene_beats
    from healthvideo.render.quality import measure_r5_quality
    from healthvideo.render.timing import PAD_FRAMES, restore_timed_storyboard
    from healthvideo.render.word_timing import apply_alignment, read_alignment

    renders_dir = revision_root / "renders"
    timing_path = renders_dir / "scene-timing.json"
    if not timing_path.is_file():
        return None
    try:
        timing_record = json.loads(timing_path.read_text(encoding="utf-8"))
        if not isinstance(timing_record, Mapping):
            return None
        if timing_record.get("fps") != 30 or timing_record.get("pad_frames") != PAD_FRAMES:
            return None
        timed = restore_timed_storyboard(storyboard, dict(timing_record))
        cached_alignment = read_alignment(renders_dir, script)
        needed_lines = {
            scene.script_line_id
            for scene in long_form_storyboard(timed).scenes
            if scene.visual != "anatomy_3d" and scene.script_line_id is not None
        }
        if any(not cached_alignment.get(line_id) for line_id in needed_lines):
            return None
        aligned = apply_alignment(timed, cached_alignment)
        beated = aligned.model_copy(
            update={"scenes": tuple(resolve_scene_beats(scene, clamp_outside=True) for scene in aligned.scenes)}
        )
        return measure_r5_quality(beated), False, beated
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
        return None


def _try_estimated_quality(
    revision_root: Path,
    script: Script,
    storyboard: Storyboard,
) -> tuple[Any, bool, Storyboard] | None:
    """Measure R5 quality via the existing estimated timing path without TTS or network."""
    from healthvideo.render.quality import R5RuntimeStoryboard, measure_r5_quality
    from healthvideo.render.timing import estimate_line_ms, retime_storyboard

    project_dir = (
        revision_root.parents[1]
        if revision_root.parent.name == "revisions" and len(revision_root.parents) >= 2
        else revision_root
    )
    try:
        line_ms = estimate_line_ms(script, project_dir)
        timed, _ = retime_storyboard(storyboard, line_ms)
        runtime = R5RuntimeStoryboard.model_validate({**timed.model_dump(), "estimated": True})
        return measure_r5_quality(runtime), True, runtime
    except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError):
        return None


def _analyze_r5_presentation(
    revision_root: Path | None,
    *,
    storyboard_raw: bytes | Mapping[str, Any] | None = None,
    asset_manifest_raw: bytes | Mapping[str, Any] | None = None,
) -> _R5Analysis:
    if not isinstance(revision_root, Path):
        return _R5Analysis()
    key_info = _r5_analysis_cache_key(
        revision_root,
        storyboard_raw=storyboard_raw,
        asset_manifest_raw=asset_manifest_raw,
    )
    cache_key = key_info[0] if key_info is not None else None
    expects_real_timing = key_info[1] if key_info is not None else False
    if cache_key is not None and cache_key in _R5_ANALYSIS_CACHE:
        return _R5_ANALYSIS_CACHE[cache_key]

    from healthvideo.domain.asset_manifest import load_asset_manifest
    from healthvideo.domain.quality_standards import validate_r5_contract
    from healthvideo.render.input import with_shot_illustrations
    from healthvideo.render.quality import validate_r5_quality

    script_path = revision_root / "script/script.yaml"
    sb_path = revision_root / "storyboard/storyboard.yaml"
    if not script_path.is_file() or (storyboard_raw is None and not sb_path.is_file()):
        return _R5Analysis()
    try:
        script = Script.model_validate(read_yaml(script_path))
        if storyboard_raw is None:
            raw_sb = read_yaml(sb_path)
        elif isinstance(storyboard_raw, bytes):
            raw_sb = yaml.safe_load(storyboard_raw)
        else:
            raw_sb = storyboard_raw
        storyboard = Storyboard.model_validate(
            raw_sb,
            context={"allow_legacy_render_parity": True},
        )
    except (OSError, TypeError, ValueError, yaml.YAMLError):
        return _R5Analysis()
    if storyboard.quality_profile != "r5_v1":
        result = _R5Analysis()
        if cache_key is not None and script.language == "vi":
            if len(_R5_ANALYSIS_CACHE) >= _R5_ANALYSIS_CACHE_MAX:
                _R5_ANALYSIS_CACHE.clear()
            _R5_ANALYSIS_CACHE[cache_key] = result
        return result

    manifest: AssetManifest | None = None
    try:
        if asset_manifest_raw is not None:
            raw_am = yaml.safe_load(asset_manifest_raw) if isinstance(asset_manifest_raw, bytes) else asset_manifest_raw
            manifest = AssetManifest.model_validate(raw_am)
        elif (revision_root / "assets/asset-manifest.yaml").is_file():
            manifest = load_asset_manifest(revision_root / "assets/asset-manifest.yaml")
    except (OSError, TypeError, ValueError, yaml.YAMLError):
        manifest = None
    if manifest is not None:
        storyboard = with_shot_illustrations(storyboard, manifest)

    merged: list[dict[str, Any]] = []
    contract_findings: list[dict[str, Any]] = []
    quality_findings: list[dict[str, Any]] = []
    seen_keys: set[tuple[Any, ...]] = set()
    contract_lines: list[str] = []
    quality_lines: list[str] = []

    def _add_finding(
        row: Mapping[str, Any],
        *,
        bucket: list[dict[str, Any]],
        estimated: bool = False,
    ) -> None:
        item = dict(row)
        if estimated:
            item["estimated"] = True
        key = (
            tuple(item.get("scenes") or ()),
            item.get("shot"),
            item.get("rule"),
            bool(item.get("global")),
        )
        if key not in seen_keys:
            seen_keys.add(key)
            merged.append(item)
            bucket.append(item)

    try:
        # 3D.52: pass the manifest so the 3D.42/3D.44 illustration checks (repeated,
        # duplicate-byte or caption-mismatched images) run in the same contract.
        from healthvideo.project_codes import is_myth_rebuttal_project

        validate_r5_contract(
            storyboard,
            script,
            asset_manifest=manifest,
            revision_root=revision_root,
            is_pb=is_myth_rebuttal_project(revision_root),
        )
    except incidents.IncidentError as exc:
        raw_findings = (exc.incident.details or {}).get("findings") or ()
        parsed = [dict(row) for row in raw_findings if isinstance(row, Mapping)]
        for row in parsed or _parse_r5_contract_text_findings(exc.incident.message):
            _add_finding(row, bucket=contract_findings)
        contract_lines.extend(
            line.strip()
            for line in (exc.incident.message or "").splitlines()[1:]
            if line.strip()
        )
    except ValueError as exc:
        for row in _parse_r5_contract_text_findings(str(exc)):
            _add_finding(row, bucket=contract_findings)
        contract_lines.extend(
            line.strip()
            for line in str(exc).splitlines()
            if line.strip() and not line.strip().startswith("R5 storyboard contract failed")
        )

    for row in storyshot_share_findings(storyboard):
        _add_finding(row, bucket=contract_findings)

    measured = _try_real_timed_quality(revision_root, script, storyboard)
    if measured is None:
        measured = _try_estimated_quality(revision_root, script, storyboard)

    quality_report = None
    quality_estimated = False
    has_quality_findings = False
    motion: dict[str, Any] | None = None
    if measured is not None:
        quality_report, quality_estimated, timed_board = measured
        try:
            validate_r5_quality(quality_report, estimated=quality_estimated)
        except incidents.IncidentError as exc:
            has_quality_findings = True
            raw_q = (exc.incident.details or {}).get("findings") or ()
            for row in raw_q:
                if isinstance(row, Mapping):
                    _add_finding(row, bucket=quality_findings, estimated=quality_estimated)
            quality_lines.extend(
                line.strip()
                for line in (exc.incident.message or "").splitlines()[1:]
                if line.strip()
            )
        except ValueError as exc:
            has_quality_findings = True
            quality_lines.extend(
                line.strip()
                for line in str(exc).splitlines()[1:]
                if line.strip()
            )
        # 3D.52 / FX2: predicted motion QA on the same timed board. Bác sĩ 2026-12-12 (1a): a long
        # static run is only a video-gate WARNING (scene + time). It is kept in the findings so the
        # gate can show it, but it does not mark quality as failed, is not written into the repair
        # brief, and never asks the storyboard director to add motion.
        from healthvideo.render.motion_estimate import (
            estimate_motion_report,
            motion_findings,
        )

        try:
            motion = estimate_motion_report(timed_board)
        except (ValueError, KeyError, TypeError):
            motion = None
        for row in motion_findings(motion) if motion else ():
            _add_finding(row, bucket=quality_findings, estimated=quality_estimated)
        if any(row.get("rule") == "r5.d1.text_fraction" for row in quality_findings):
            from healthvideo.render.quality import d1_scene_contributions

            d1_seconds = {c.scene_id: round(c.text_frames / 30, 1) for c in d1_scene_contributions(quality_report)}
            d1_percent = round(quality_report.numerator_frames * 100 / max(1, quality_report.denominator_frames), 1)
            for row in quality_findings:
                if row.get("rule") == "r5.d1.text_fraction":
                    row.update(d1_percent=d1_percent, d1_scene_seconds=d1_seconds)
    result = _R5Analysis(
        findings=tuple(merged),
        contract_findings=tuple(contract_findings),
        quality_findings=tuple(quality_findings),
        contract_lines=tuple(contract_lines),
        quality_lines=tuple(quality_lines),
        quality_estimated=quality_estimated,
        quality_report=quality_report,
        has_quality_findings=has_quality_findings,
        motion_report=motion,
    )
    cache_mode_matches = (not expects_real_timing) or (not quality_estimated)
    if cache_key is not None and cache_mode_matches and (expects_real_timing or script.language == "vi"):
        if len(_R5_ANALYSIS_CACHE) >= _R5_ANALYSIS_CACHE_MAX:
            _R5_ANALYSIS_CACHE.clear()
        _R5_ANALYSIS_CACHE[cache_key] = result
    return result


def presentation_contract_findings(
    revision_root: Path | None,
    storyboard: Storyboard | bytes | Mapping[str, Any] | None = None,
    *,
    asset_manifest: AssetManifest | bytes | Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """The single presentation contract (3D.52), measured on the storyboard before rendering.

    One list, one timed board, one cache: R5 contract, the 3D.42/3D.44 illustration
    checks, D1/D2 quality (3D.49) and the motion QA estimate. Quality and motion rows
    carry ``estimated=True`` when timing is estimated rather than the saved voice timing.
    Used by storyboard design, revise_product (3D.31), the pre-produce recheck (3D.49)
    and repair routing, so a fix cannot satisfy one criterion while breaking another.
    """
    sb_raw = storyboard.model_dump(mode="json") if isinstance(storyboard, Storyboard) else storyboard
    am_raw = asset_manifest.model_dump(mode="json") if isinstance(asset_manifest, AssetManifest) else asset_manifest
    analysis = _analyze_r5_presentation(
        revision_root,
        storyboard_raw=sb_raw,
        asset_manifest_raw=am_raw,
    )
    return [dict(row) for row in analysis.findings]


def r5_contract_findings(
    revision_root: Path | None,
    *,
    storyboard_raw: bytes | Mapping[str, Any] | None = None,
    asset_manifest_raw: bytes | Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Return findings used by callers that assemble repair assignments."""
    return [
        row for row in presentation_contract_findings(revision_root, storyboard_raw, asset_manifest=asset_manifest_raw)
        if row.get("rule") != R5_STORYSHOT_SHARE_RULE
    ]


def r5_presentation_incident(
    revision_root: Path | None,
    *,
    project_dir: Path | None = None,
    blocking_only: bool = True,
) -> incidents.Incident | None:
    """Build an R5 repair assignment from the current storyboard and timing.

    The default uses the contract and quality findings measured from saved voice timing.
    Passing blocking_only=False also includes estimated quality for repair guidance.
    The presentation warning rule set determines whether the incident can stop production.
    """
    if not isinstance(revision_root, Path):
        return None
    analysis = _analyze_r5_presentation(revision_root)
    if blocking_only:
        include_quality = analysis.has_quality_findings and not analysis.quality_estimated
        raw_findings = (
            [*analysis.contract_findings, *analysis.quality_findings]
            if include_quality
            else list(analysis.contract_findings)
        )
    else:
        include_quality = analysis.has_quality_findings
        raw_findings = list(analysis.findings)
    raw_findings = [row for row in raw_findings if not _is_video_gate_only_warning(row)]
    if not raw_findings:
        return None
    findings = [dict(row) for row in raw_findings]
    scenes = {sid for row in findings for sid in (row.get("scenes") or ()) if isinstance(sid, str) and sid.strip()}
    shots = {str(row["shot"]) for row in findings if row.get("shot")}
    is_global = any(bool(row.get("global")) for row in findings)
    single_scene = next(iter(scenes)) if not is_global and len(scenes) == 1 else None
    single_shot = next(iter(shots)) if single_scene and len(shots) == 1 else None
    target = incidents.Target(file="storyboard/storyboard.yaml", scene=single_scene, shot=single_shot)
    sb_path = revision_root / "storyboard/storyboard.yaml"
    probe = incidents.Incident(
        revision_root.name,
        "produce",
        "r5.presentation",
        target,
        "",
        "deterministic_data",
    )
    if project_dir is not None:
        from healthvideo.workflows.production_retry import _target_hash

        input_hash = _target_hash(project_dir, probe)
    else:
        input_hash = sha256_file(sb_path) if sb_path.is_file() else ""
    if include_quality:
        header = f"R5 quality failed (estimated={analysis.quality_estimated}):"
        body_lines = list(dict.fromkeys([*analysis.quality_lines, *analysis.contract_lines]))
    else:
        header = "R5 storyboard contract failed:"
        body_lines = list(dict.fromkeys(analysis.contract_lines))
    if not body_lines:
        body_lines = [str(row.get("message") or "") for row in findings if row.get("message")]
    details: dict[str, Any] = {"findings": findings}
    if is_global:
        details["global"] = True
    return incidents.Incident(
        revision=revision_root.name,
        station="produce",
        code="r5.presentation",
        target=target,
        input_hash=input_hash,
        klass="deterministic_data",
        message="\n".join([header, *body_lines]),
        evidence=("storyboard/storyboard.yaml",),
        details=details,
    )


def d1_illustration_inventory(
    revision_root: Path | None,
    findings: Sequence[Mapping[str, Any]] | None = None,
    *,
    storyboard_raw: bytes | Mapping[str, Any] | None = None,
    asset_manifest_raw: bytes | Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Inspect unused decorative illustrations vs everyday D1 scenes needing fresh visuals."""
    if not isinstance(revision_root, Path):
        return None
    from healthvideo.domain.asset_manifest import AssetKind, load_asset_manifest
    from healthvideo.domain.quality_standards import D1_MAX_TEXT_PERCENT
    from healthvideo.render.quality import (
        _FALLBACK_KEYPOINT_ILLUSTRATION_PATHS,
        _NON_ANATOMY_ILLUSTRATION_PREFIX,
        d1_scene_contributions,
    )
    from healthvideo.workflows.visual_review import allowed_unreferenced_assets

    analysis = _analyze_r5_presentation(
        revision_root,
        storyboard_raw=storyboard_raw,
        asset_manifest_raw=asset_manifest_raw,
    )
    active_findings = list(findings) if findings is not None else [dict(row) for row in analysis.findings]
    d1_finding = next((row for row in active_findings if row.get("rule") == "r5.d1.text_fraction"), None)
    if d1_finding is None:
        return None

    sb_path = revision_root / "storyboard/storyboard.yaml"
    am_path = revision_root / "assets/asset-manifest.yaml"
    if storyboard_raw is None and not sb_path.is_file():
        return None
    try:
        raw_sb = (
            read_yaml(sb_path)
            if storyboard_raw is None
            else (yaml.safe_load(storyboard_raw) if isinstance(storyboard_raw, bytes) else storyboard_raw)
        )
        storyboard = Storyboard.model_validate(raw_sb, context={"allow_legacy_render_parity": True})
    except (OSError, TypeError, ValueError, yaml.YAMLError):
        return None
    if storyboard.quality_profile != "r5_v1":
        return None

    manifest: AssetManifest | None = None
    try:
        if asset_manifest_raw is not None:
            raw_am = yaml.safe_load(asset_manifest_raw) if isinstance(asset_manifest_raw, bytes) else asset_manifest_raw
            manifest = AssetManifest.model_validate(raw_am)
        elif am_path.is_file():
            manifest = load_asset_manifest(am_path)
    except (OSError, TypeError, ValueError, yaml.YAMLError):
        manifest = None

    retired = allowed_unreferenced_assets(revision_root)
    all_illustrations: list[str] = []
    if manifest is not None:
        for asset in manifest.assets:
            if asset.kind is not AssetKind.ILLUSTRATION or asset.semantic or asset.storyboard_role == "brand":
                continue
            norm = PurePosixPath(asset.path).as_posix()
            if (
                norm.startswith(_NON_ANATOMY_ILLUSTRATION_PREFIX)
                and norm not in _FALLBACK_KEYPOINT_ILLUSTRATION_PATHS
                and norm not in retired
                and norm not in all_illustrations
            ):
                all_illustrations.append(norm)

    used_illustrations: set[str] = set()
    for scene in storyboard.scenes:
        for ref in scene.visual_assets:
            norm = PurePosixPath(ref.path).as_posix()
            if norm.startswith(_NON_ANATOMY_ILLUSTRATION_PREFIX):
                used_illustrations.add(norm)
        for shot in scene.shots:
            for ap in shot.asset_paths:
                norm = PurePosixPath(ap).as_posix()
                if norm.startswith(_NON_ANATOMY_ILLUSTRATION_PREFIX):
                    used_illustrations.add(norm)

    unused_illustrations = [path for path in all_illustrations if path not in used_illustrations]

    scene_by_id = {scene.id: scene for scene in storyboard.scenes}
    eligible_scenes: list[str] = []
    for sid in d1_finding.get("scenes") or ():
        if not isinstance(sid, str) or sid in eligible_scenes:
            continue
        scene = scene_by_id.get(sid)
        if scene is None or scene.visual in {"anatomy_3d", "brand_outro"}:
            continue
        if any(
            shot.kind != "mechanism" and shot.component in {"StoryShot", "TakeawayCard"}
            for shot in scene.shots
        ):
            eligible_scenes.append(sid)

    target_scenes: list[str] = []
    report = analysis.quality_report
    if report is not None and eligible_scenes:
        cap_frames = (report.denominator_frames * D1_MAX_TEXT_PERCENT) // 100
        trim_frames = max(0, report.numerator_frames - cap_frames)
        contrib_map = {item.scene_id: item.text_frames for item in d1_scene_contributions(report)}
        covered = 0
        for sid in eligible_scenes:
            if covered >= trim_frames and target_scenes:
                break
            target_scenes.append(sid)
            covered += contrib_map.get(sid, 0)
    else:
        target_scenes = list(eligible_scenes)

    deficit_scenes = (
        target_scenes[len(unused_illustrations):]
        if len(unused_illustrations) < len(target_scenes)
        else []
    )
    return {
        "total_illustrations": len(all_illustrations),
        "used_illustrations": sorted(used_illustrations & set(all_illustrations)),
        "unused_illustrations": unused_illustrations,
        "eligible_scenes": eligible_scenes,
        "needed_scenes": deficit_scenes,
        "exhausted_unused": bool(deficit_scenes),
    }


def format_d1_illustration_guidance(inventory: Mapping[str, Any] | None) -> str:
    """Format actionable inventory & FLUX illustration guidance when D1 scenes need fresh visuals."""
    if not inventory:
        return ""
    unused = list(inventory.get("unused_illustrations") or ())
    needed = list(inventory.get("needed_scenes") or ())
    total = int(inventory.get("total_illustrations") or 0)
    if inventory.get("exhausted_unused") and needed:
        from healthvideo.workflows.conference_run import ILLUSTRATION_BRIEF

        lines = [
            (
                f"- [Kho hình D1] Còn {len(unused)}/{total} ảnh minh họa chưa dùng trong "
                "assets/asset-manifest.yaml; không đủ cho các cảnh D1 cần hình mới. "
                "KHÔNG dùng lại ảnh đã gắn ở cảnh khác (hình lặp bị bỏ khi đếm D1)."
            ),
        ]
        if unused:
            preview = ", ".join(unused[:4]) + (f" (+{len(unused) - 4})" if len(unused) > 4 else "")
            lines.append(f"- [Ảnh chưa dùng sẵn có] {preview}")
        lines.append(f"- Cảnh được giao sinh ảnh: {', '.join(needed)}. {ILLUSTRATION_BRIEF}")
        return "\n".join(lines)
    if unused:
        preview = ", ".join(unused[:5]) + (f" (+{len(unused) - 5})" if len(unused) > 5 else "")
        return (
            f"- [Kho hình D1] Có {len(unused)}/{total} ảnh minh họa chưa dùng sẵn trong "
            f"assets/asset-manifest.yaml (mỗi ảnh chỉ gắn tối đa 1 cảnh, không lặp): {preview}."
        )
    return ""


def is_motion_warning(row: Mapping[str, Any]) -> bool:
    """True for the FX2 static-run estimate: a video-gate warning, never a repair target."""
    return isinstance(row, Mapping) and str(row.get("rule") or "") == MOTION_STATIC_RULE


def _is_video_gate_only_warning(row: Mapping[str, Any]) -> bool:
    return is_motion_warning(row) or (
        isinstance(row, Mapping) and str(row.get("rule") or "") == R5_STORYSHOT_SHARE_RULE
    )


def r5_contract_scenes(findings: Sequence[Mapping[str, Any]]) -> list[str]:
    """Return sorted scene IDs eligible for the repair brief."""
    scenes: set[str] = set()
    for row in findings:
        if _is_video_gate_only_warning(row):
            continue
        for sid in row.get("scenes") or ():
            if isinstance(sid, str) and sid.strip():
                scenes.add(sid.strip())
    return sorted(scenes)


PRESENTATION_CRITERIA = (
    "Hợp đồng trình bày kiểm CÙNG LÚC trên storyboard, lượt sửa bị trả lại nếu làm tăng bất kỳ tiêu chí nào "
    "ở bất kỳ cảnh nào: (1) hợp đồng R5 (shot/text_window/action); (2) ảnh không lặp, không trùng byte, "
    "khớp lời; (3) D1 chữ thuần ≤ 15% thời lượng; (4) chuẩn 1a (bác sĩ 2026-12-12): mỗi thành phần hình "
    "hiện đúng lúc lời đọc nhắc tới rồi đứng yên, không drift/loop/lắc/phóng chậm; trang giữ yên lâu chỉ là "
    "CẢNH BÁO ở cổng video, KHÔNG thêm chuyển động hay thẻ chữ để lấp; "
    "(5) D2 nhịp shot."
)


def _contract_measures(findings: Sequence[Mapping[str, Any]]) -> dict[tuple[str, str], float]:
    """(scene, criterion) -> size; larger is worse. D1 is split into per-scene text seconds."""
    out: dict[tuple[str, str], float] = {}
    for row in findings:
        if _is_video_gate_only_warning(row):
            continue
        rule = str(row.get("rule") or "r5.contract")
        if rule == "r5.d1.text_fraction":
            out[("*", rule)] = float(row.get("d1_percent") or 0)
            for sid, seconds in (row.get("d1_scene_seconds") or {}).items():
                out[(str(sid), rule)] = float(seconds)
            continue
        size = float(row.get("estimated_static_s") or 1)
        for sid in row.get("scenes") or ("*",):
            key = (str(sid), rule)
            out[key] = out.get(key, 0.0) + size
    return out


_CONTRACT_BRIEF_RE = re.compile(
    r"(?:\br5\.[a-z0-9_.]+|\bvisual\.[a-z0-9_.]+|\bcomponent\.[a-z0-9_.]+|\bD1\b|\bD2\b"
    r"|hợp đồng\s*R5|lỗi\s*R5|đứng hình|QA chuyển động|action giữ chỗ|placeholder"
    r"|trùng byte|hình lặp|ảnh lặp|lệch lời|chữ thuần|thẻ chữ)",
    re.IGNORECASE,
)


def brief_targets_presentation_contract(
    brief: str | None,
    guidance_data: Mapping[str, Any] | None = None,
) -> bool:
    """Return True when a repair turn was assigned presentation-contract faults (R5/D1/D2/motion/image-integrity)."""
    text = str(brief or "")
    if not text and isinstance(guidance_data, Mapping):
        text = str(guidance_data.get("brief") or "")
    return bool(_CONTRACT_BRIEF_RE.search(text))


def contract_regressions(
    before: Sequence[Mapping[str, Any]],
    after: Sequence[Mapping[str, Any]],
    *,
    assigned_scenes: Iterable[str] = (),
    require_improvement: bool = True,
) -> list[str]:
    """No-regression rule for a presentation repair turn (3D.52).

    Rejected when any scene gains a criterion or gets worse on one (new static run, longer
    static run, more D1 text) or, when ``require_improvement`` is True, when the assigned
    scenes did not reduce their contract faults at all. Each message names scene,
    criterion and the before/after measure.
    """
    old, new = _contract_measures(before), _contract_measures(after)
    unit = {"r5.motion.static_estimate": "s đứng hình", "r5.d1.text_fraction": "s chữ thuần"}
    problems: list[str] = []
    for (sid, rule), value in sorted(new.items()):
        prior = old.get((sid, rule))
        if prior is not None and value <= prior + 1e-9:
            continue
        label = "D1 toàn bài (%)" if (sid, rule) == ("*", "r5.d1.text_fraction") else unit.get(rule, "lỗi")
        was = "0" if prior is None else f"{prior:g}"
        problems.append(f"{sid} · {rule}: {was} → {value:g} {label}")
    assigned = {str(s) for s in assigned_scenes}
    if require_improvement and assigned:
        old_assigned = sum(v for (sid, _r), v in old.items() if sid in assigned)
        new_assigned = sum(v for (sid, _r), v in new.items() if sid in assigned)
        if old_assigned and new_assigned >= old_assigned:
            problems.append(
                f"Cảnh được giao ({', '.join(sorted(assigned))}) chưa giảm lỗi: tổng {old_assigned:g} → {new_assigned:g}"
            )
    return problems


def format_scene_measures(findings: Sequence[Mapping[str, Any]], scenes: Iterable[str]) -> str:
    """Current contract measures of the assigned scenes, for the storyboard_director brief."""
    measures = _contract_measures(findings)
    lines = [PRESENTATION_CRITERIA]
    for sid in sorted({str(s) for s in scenes}):
        parts = [f"{rule} {value:g}" for (scene, rule), value in sorted(measures.items()) if scene == sid]
        lines.append(f"- {sid}: " + ("; ".join(parts) if parts else "đạt mọi tiêu chí, giữ nguyên đạt"))
    if ("*", "r5.d1.text_fraction") in measures:
        lines.append(f"- D1 toàn bài hiện tại: {measures[('*', 'r5.d1.text_fraction')]:g}% (trần 15%)")
    return "\n".join(lines)


def format_r5_contract_findings(
    findings: Sequence[Mapping[str, Any]],
    *,
    max_chars: int = 2400,
    revision_root: Path | None = None,
    assigned_scenes: Iterable[str] = (),
) -> str:
    """Group R5 contract and quality findings with bounded summary length (no multi-scene duplication)."""
    findings = [row for row in findings if not _is_video_gate_only_warning(row)]
    if not findings:
        return ""
    aggregate_lines: list[str] = []
    seen_agg: set[tuple[str, str]] = set()
    by_scene: dict[str, dict[str, tuple[list[str], str]]] = {}

    for row in findings:
        rule = str(row.get("rule") or "r5.contract").strip()
        msg = " ".join(str(row.get("message") or "").split()).strip()
        shot = str(row.get("shot") or "").strip()
        if not msg:
            continue
        row_scenes = [
            sid.strip()
            for sid in (row.get("scenes") or ())
            if isinstance(sid, str) and sid.strip()
        ]
        unique_scenes = list(dict.fromkeys(row_scenes))
        is_estimated = bool(row.get("estimated"))
        is_aggregate = bool(row.get("global")) or rule == "r5.d1.text_fraction" or len(unique_scenes) > 1
        if is_aggregate:
            agg_key = (rule, msg, is_estimated)
            if agg_key in seen_agg:
                continue
            seen_agg.add(agg_key)
            clipped = msg[:719].rstrip() + "…" if len(msg) > 720 else msg
            if rule == "r5.d1.text_fraction":
                label = "D1 (ước lượng)" if is_estimated else "D1"
            elif row.get("global"):
                label = "Toàn bài (ước lượng)" if is_estimated else "Toàn bài"
            else:
                preview = ", ".join(unique_scenes[:6]) + (
                    f" (+{len(unique_scenes) - 6})" if len(unique_scenes) > 6 else ""
                )
                label = f"{preview} (ước lượng)" if is_estimated else preview
            aggregate_lines.append(f"- [{label}] {clipped}")
            continue
        display_msg = f"{msg} (ước lượng)" if is_estimated and "ước lượng" not in msg.casefold() else msg
        for sid in unique_scenes:
            scene_groups = by_scene.setdefault(sid, {})
            if rule not in scene_groups:
                scene_groups[rule] = ([], display_msg)
            shots, _first_msg = scene_groups[rule]
            if shot and shot != "*" and shot not in shots:
                shots.append(shot)

    if revision_root is not None and any(row.get("rule") == "r5.d1.text_fraction" for row in findings):
        d1_guide = format_d1_illustration_guidance(d1_illustration_inventory(revision_root, findings))
        if d1_guide:
            aggregate_lines.extend(d1_guide.splitlines())

    if not aggregate_lines and not by_scene:
        return ""

    scene_lines: list[tuple[str, str, set[str]]] = []
    for sid in sorted(by_scene):
        parts: list[str] = []
        rules_in_scene: set[str] = set()
        for rule, (shots, msg) in by_scene[sid].items():
            rules_in_scene.add(rule)
            if len(shots) > 1:
                shot_label = f"{len(shots)} shot ({', '.join(shots)})"
            elif len(shots) == 1:
                shot_label = shots[0]
            else:
                shot_label = ""
            if len(msg) > 220:
                msg = msg[:219].rstrip() + "…"
            parts.append(f"[{shot_label}] {msg}" if shot_label else msg)
        scene_lines.append((sid, f"- {sid}: " + "; ".join(parts), rules_in_scene))

    emitted: list[str] = list(aggregate_lines)
    used = sum(len(line) for line in emitted) + max(0, len(emitted) - 1)
    effective_max = max(max_chars, used + (520 if scene_lines else 0))
    remaining_idx = len(scene_lines)
    for idx, (_sid, line, _rules) in enumerate(scene_lines):
        projected = used + len(line) + (1 if emitted else 0)
        reserve = 260 if idx < len(scene_lines) - 1 else 0
        if emitted and projected + reserve > effective_max:
            remaining_idx = idx
            break
        emitted.append(line)
        used = projected
    if remaining_idx < len(scene_lines):
        rest_scenes = [sid for sid, _, _ in scene_lines[remaining_idx:]]
        rest_rules = sorted({rule for _, _, rset in scene_lines[remaining_idx:] for rule in rset})
        emitted.append(
            f"- Còn {len(rest_scenes)} cảnh lỗi hợp đồng R5 khác ({', '.join(rest_scenes)}): "
            f"cùng nhóm lỗi {', '.join(rest_rules)} — sửa hết toàn bộ các cảnh trong phạm vi."
        )
    # 3D.52: every criterion at once, with the current measure of each flagged/assigned scene.
    measure_scenes = list(dict.fromkeys([*(str(s) for s in assigned_scenes), *r5_contract_scenes(findings)]))
    if measure_scenes:
        emitted.append(format_scene_measures(findings, measure_scenes[:16]))
    return "\n".join(emitted)
