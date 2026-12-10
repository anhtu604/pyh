"""Storyboard & visual asset validation step for Storyboard Director (`storyboard_design`)."""

from __future__ import annotations

import json
import re
import shutil
from collections.abc import Mapping, Sequence
from dataclasses import replace
from difflib import get_close_matches
from pathlib import Path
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
from healthvideo.domain.hook_outro import CHANNEL_OUTRO_TEXT, OUTRO_TEXT
from healthvideo.domain.outline import Outline, validate_outline
from healthvideo.domain.project_v2 import ProjectManifestV2, WorkflowState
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
from healthvideo.workflows.draft import _project, _validate, validate_estimated_layout
from healthvideo.workflows.factory_standards import style_a_active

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
    if storyboard.format_profile == "youtube_long" and clip_path.is_file():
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


def r5_contract_findings(
    revision_root: Path | None,
    *,
    storyboard_raw: bytes | Mapping[str, Any] | None = None,
    asset_manifest_raw: bytes | Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Run the exact same R5 storyboard contract check as ``produce`` and return structured findings."""
    if not isinstance(revision_root, Path):
        return []
    from healthvideo.domain.asset_manifest import load_asset_manifest
    from healthvideo.domain.long_form import long_form_script, long_form_storyboard
    from healthvideo.domain.quality_standards import validate_r5_contract
    from healthvideo.render.input import with_shot_illustrations

    script_path = revision_root / "script/script.yaml"
    sb_path = revision_root / "storyboard/storyboard.yaml"
    if not script_path.is_file() or (storyboard_raw is None and not sb_path.is_file()):
        return []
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
        return []
    if storyboard.quality_profile != "r5_v1":
        return []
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
    try:
        validate_r5_contract(long_form_storyboard(storyboard), long_form_script(script))
    except incidents.IncidentError as exc:
        raw_findings = (exc.incident.details or {}).get("findings") or ()
        findings = [dict(row) for row in raw_findings if isinstance(row, Mapping)]
        return findings or _parse_r5_contract_text_findings(exc.incident.message)
    except ValueError as exc:
        return _parse_r5_contract_text_findings(str(exc))
    return []


def r5_contract_scenes(findings: Sequence[Mapping[str, Any]]) -> list[str]:
    """Return sorted unique scene IDs affected by ``findings``."""
    scenes: set[str] = set()
    for row in findings:
        for sid in row.get("scenes") or ():
            if isinstance(sid, str) and sid.strip():
                scenes.add(sid.strip())
    return sorted(scenes)


def format_r5_contract_findings(
    findings: Sequence[Mapping[str, Any]],
    *,
    max_chars: int = 2400,
) -> str:
    """Group R5 contract findings by scene and rule with a bounded summary length."""
    if not findings:
        return ""
    by_scene: dict[str, dict[str, tuple[list[str], str]]] = {}
    for row in findings:
        rule = str(row.get("rule") or "r5.contract").strip()
        msg = " ".join(str(row.get("message") or "").split()).strip()
        shot = str(row.get("shot") or "").strip()
        if not msg:
            continue
        for sid in row.get("scenes") or ():
            if not isinstance(sid, str) or not sid.strip():
                continue
            scene_groups = by_scene.setdefault(sid.strip(), {})
            if rule not in scene_groups:
                scene_groups[rule] = ([], msg)
            shots, _first_msg = scene_groups[rule]
            if shot and shot != "*" and shot not in shots:
                shots.append(shot)
    if not by_scene:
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

    emitted: list[str] = []
    used = 0
    remaining_idx = len(scene_lines)
    for idx, (_sid, line, _rules) in enumerate(scene_lines):
        projected = used + len(line) + (1 if emitted else 0)
        reserve = 260 if idx < len(scene_lines) - 1 else 0
        if emitted and projected + reserve > max_chars:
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
    return "\n".join(emitted)
