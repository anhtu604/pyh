"""Validate an agent-authored v2 draft and submit it to the medical gate."""

from __future__ import annotations

import json
import shutil
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp
from urllib.parse import urlsplit

import yaml

from healthvideo.assets import referenced_storyboard_assets
from healthvideo.domain.asset_manifest import (
    AssetKind,
    AssetManifest,
    load_asset_manifest,
    validate_asset_manifest,
)
from healthvideo.domain.clip_plan import (
    ClipPlan,
    resolve_series_scenes,
    validate_clip_plan,
    validate_clip_script,
    vertical_clip_storyboard,
    vertical_full_storyboard,
)
from healthvideo.domain.evidence import EvidenceClaim
from healthvideo.domain.explainer import scene_visual_matches_layer
from healthvideo.domain.format_profile import FORMAT_SPECS
from healthvideo.domain.hook_outro import validate_hook_outro
from healthvideo.domain.long_form import CLIP_PURPOSES, long_form_scenes
from healthvideo.domain.mascot_usage import lint_mascot_usage
from healthvideo.domain.outline import Outline
from healthvideo.domain.project_v2 import ProjectManifestV2, WorkflowState
from healthvideo.domain.queue import SERIES_DISTRIBUTION, TIKTOK_FULL_DISTRIBUTION
from healthvideo.domain.script import Script
from healthvideo.domain.script_style import StyleIssue, lint_script_style
from healthvideo.domain.state_graph import TransitionContext, transition_v2
from healthvideo.domain.storyboard import (
    Anatomy3DProjectedAnchors,
    Anatomy3DRenderProps,
    Anatomy3DSpec,
    Storyboard,
    anatomy3d_render_props,
    estimated_anatomy3d_line_frames,
    validate_anatomy_subjects,
)
from healthvideo.domain.visual_budget import validate_visual_budget
from healthvideo.project_codes import is_myth_rebuttal_project
from healthvideo.qa.script import review_script, review_script_structure
from healthvideo.render.input import (
    R5RevisionAsset,
    build_render_input,
    validate_render_inputs,
    with_shot_illustrations,
)
from healthvideo.storage.explainer import read_explainer
from healthvideo.storage.files import (
    canonical_json_hash,
    read_agent_yaml,
    read_yaml,
    replace_directory_atomic,
    write_text_atomic,
    write_yaml_atomic,
)
from healthvideo.workflows.citations import resolve_citations
from healthvideo.workflows.create_project_v2 import (
    project_distribution,
    revision_distribution,
)
from healthvideo.workflows.incidents import IncidentError, Target, validation_error
from healthvideo.workflows.visual_review import manifest_for_storyboard


def _anatomy3d_estimated_layout(
    timed: Storyboard, script: Script, line_ms: dict[str, int], errors: list[str],
) -> dict[str, Anatomy3DRenderProps]:
    """Check anatomy timing and prepare the shape expected by the TS precheck."""
    from itertools import groupby, pairwise

    long_scenes = long_form_scenes(timed)
    total = sum(scene.duration_frames for scene in long_scenes)
    anatomy = [scene for scene in long_scenes if scene.visual == "anatomy_3d"]
    anatomy_frames = sum(scene.duration_frames for scene in anatomy)
    if anatomy_frames * 100 > total * 35:
        errors.append(f"anatomy_3d chiếm {anatomy_frames / total:.1%}, vượt 35%: "
                      + ", ".join(scene.id for scene in anatomy))
    terms: dict[str, tuple[str, str]] = {}
    script_lines = {line.id: line.text.split() for line in script.lines}
    previews = {}
    for scene in timed.scenes:
        spec = scene.anatomy3d
        if not isinstance(spec, Anatomy3DSpec):
            continue
        starts = estimated_anatomy3d_line_frames(scene, line_ms[scene.script_line_id])
        if len(starts) > 1 and (
            scene.narration.split() != script_lines[scene.script_line_id]
            or sum(other.script_line_id == scene.script_line_id for other in timed.scenes) != 1
        ):
            errors.append(f"Scene {scene.id}: narration nhiều dòng phải khớp toàn bộ lời đọc "
                          f"{scene.script_line_id} dành riêng cho cảnh này")
        zooms = [
            (starts[next(group).line - 1], tier)
            for tier, group in groupby(spec.zoom_beats(), key=lambda beat: beat.tier)
        ]
        unused = [tier for tier in spec.zoom_chain if all(t != tier for _, t in zooms)]
        if unused:
            errors.append(f"Scene {scene.id}: anatomy3d.zoom_chain thiếu mốc cho {', '.join(unused)}")
        for (start, tier), (end, _) in pairwise([*zooms, (scene.duration_frames, "")]):
            if end - start < 60:
                errors.append(f"Scene {scene.id}: bậc zoom {tier!r} chỉ có {(end - start) / 30:.2f} s "
                              "ước lượng, cần ít nhất 2 s")
        if len(spec.labels) > 2:
            errors.append(f"Scene {scene.id}: anatomy3d.labels tối đa 2 nhãn cùng lúc "
                          "vì mỗi nhãn hiển thị tới hết cảnh")
        for label in spec.labels:
            text, origin = terms.setdefault(label.anchor, (label.text, scene.id))
            if text != label.text:
                errors.append(f"Scene {scene.id}: neo {label.anchor!r} dùng {label.text!r}, "
                              f"khác {text!r} ở Scene {origin}; dùng cùng một thuật ngữ")
        previews[scene.id] = anatomy3d_render_props(
            scene, starts, "anatomy3d/precheck.mp4", Anatomy3DProjectedAnchors(),
        )
    return previews


def validate_estimated_layout(
    project_dir: Path, script: Script, storyboard: Storyboard,
    assets: AssetManifest | None = None, *, clip_plan: ClipPlan | None = None,
    claims: dict[str, EvidenceClaim] | None = None,
    check_visual_variety: bool = False,
) -> Storyboard:
    """Pre-gate timing check; source artifacts stay immutable, draft audio may be cached."""
    from healthvideo.render.beats import resolve_scene_beats, visual_rhythm_qa
    from healthvideo.render.timing import (
        calibrated_rate,
        estimate_line_ms,
        retime_storyboard,
    )
    from healthvideo.render.word_timing import entrance_timing_qa

    revision = project_dir / 'revisions' / _project(project_dir).active_revision if (
        project_dir / 'project.yaml').is_file() else None
    shot_paths = {path for scene in storyboard.scenes for shot in scene.shots for path in shot.asset_paths}
    if storyboard.quality_profile == 'r5_v1' and shot_paths:
        if assets is None and revision is not None and (revision / 'assets/asset-manifest.yaml').is_file():
            assets = load_asset_manifest(revision / 'assets/asset-manifest.yaml')
        storyboard = with_shot_illustrations(storyboard, assets)
    illustration_paths = {asset.path for asset in assets.assets if asset.kind is AssetKind.ILLUSTRATION} if assets else set()
    if revision is not None and assets is not None:
        from healthvideo.workflows.produce import staging_path_errors

        long_paths = staging_path_errors(revision, [asset.path for asset in assets.assets])
        if long_paths:
            raise ValueError(long_paths[0])

    measured = None
    # The draft voice is another speaker; once the published voice has receipts its rate wins.
    if storyboard.quality_profile == 'r5_v1' and calibrated_rate(project_dir, script.language) is None:
        from healthvideo.workflows.voice_preview import draft_line_ms

        measured = draft_line_ms(project_dir, script)
    line_ms = measured if measured is not None else estimate_line_ms(script, project_dir)
    timed, _ = retime_storyboard(storyboard, line_ms)
    errors: list[str] = []
    anatomy_previews = _anatomy3d_estimated_layout(timed, script, line_ms, errors)
    distribution = project_distribution(project_dir)
    is_series = distribution == SERIES_DISTRIBUTION
    is_tiktok_full = distribution == TIKTOK_FULL_DISTRIBUTION
    use_vertical_full = is_tiktok_full and timed.format_profile == 'youtube_long'
    check_board = timed
    if use_vertical_full:
        try:
            check_board = vertical_full_storyboard(timed)
        except ValueError as error:
            errors.append(f'{error}; owner=storyboard_director')
        vf_spec = FORMAT_SPECS['vertical_full']
        vf_frames = sum(scene.duration_frames for scene in long_form_scenes(timed))
        if not vf_spec.min_frames <= vf_frames <= vf_spec.max_frames:
            errors.append(
                f'vertical_full total duration {vf_frames} frames ({vf_frames / 30:.1f}s) '
                f'must be between {vf_spec.min_frames} and {vf_spec.max_frames} frames '
                f'({vf_spec.min_frames // 30}–{vf_spec.max_frames // 30}s); owner=writer'
            )
    r5_findings: list[dict] = []
    is_pb = is_myth_rebuttal_project(project_dir)
    if storyboard.quality_profile == 'r5_v1':
        from healthvideo.domain.quality_standards import (
            pb_storyboard_findings,
            validate_r5_contract,
        )
        from healthvideo.render.quality import (
            R5RuntimeStoryboard,
            measure_r5_quality,
            resolve_r5_shots,
            validate_r5_quality,
        )

        check_board = R5RuntimeStoryboard.model_validate({**check_board.model_dump(), 'estimated': True})
        if not use_vertical_full:
            timed = check_board
        try:
            validate_r5_contract(
                check_board,
                script,
                check_visual_variety=check_visual_variety,
                asset_manifest=assets,
                revision_root=revision,
                is_pb=is_pb,
            )
        except IncidentError as error:
            r5_findings.extend(
                f for f in (error.incident.details or {}).get('findings') or () if isinstance(f, dict)
            )
            errors.append(str(error))
        except ValueError as error:
            errors.append(f'{error}; owner=storyboard_director')
        report = measure_r5_quality(check_board)
        try:
            validate_r5_quality(report, estimated=True)
        except ValueError as error:
            errors.append(str(error))
        # Estimates miss the real voice by up to ~10% per line: both per-shot rhythm
        # and overall D1/D2 thresholds must still hold at +-10% speed.
        seen = set(report.issues)
        for factor in (0.9, 1.1):
            scaled, _ = retime_storyboard(storyboard, {k: round(v * factor) for k, v in line_ms.items()})
            if use_vertical_full:
                try:
                    scaled = vertical_full_storyboard(scaled)
                except ValueError:
                    pass
            scaled = R5RuntimeStoryboard.model_validate({**scaled.model_dump(), 'estimated': True})
            scaled_report = measure_r5_quality(scaled)
            extra = [i for i in scaled_report.issues if i not in seen]
            seen.update(extra)
            if extra:
                errors.append('R5 rhythm fails if the real voice is 10% faster/slower '
                              '(giọng thật nhanh/chậm 10%): keep each step 3.3-5.4s:\n' + '\n'.join(extra))
            try:
                validate_r5_quality(scaled_report.model_copy(update={'issues': ()}), estimated=True)
            except ValueError as error:
                threshold_lines = [
                    line for line in str(error).splitlines()[1:]
                    if line not in seen
                ]
                seen.update(threshold_lines)
                if threshold_lines:
                    errors.append(
                        'R5 quality thresholds fail if the real voice is 10% faster/slower '
                        '(giọng thật nhanh/chậm 10%):\n' + '\n'.join(threshold_lines)
                    )
        if not report.issues:
            try:
                check_board = resolve_r5_shots(check_board)
                if not use_vertical_full:
                    timed = check_board
                if is_pb and not r5_findings:
                    for finding in pb_storyboard_findings(check_board, script):
                        r5_findings.append(finding)
                        sid = finding['scenes'][0] if finding.get('scenes') else '*'
                        shot_ref = finding.get('shot') or '*'
                        errors.append(
                            f'Scene {sid} shot {shot_ref} frame [0,0): {finding["message"]}; owner=storyboard_director'
                        )
            except ValueError as error:
                errors.append(str(error))
    try:
        validate_visual_budget(check_board, assets, margin_percent=1)
    except ValueError as error:
        errors.append(str(error) + '; scenes: ' + ', '.join(
            f'{s.id}={s.duration_frames} frames ({s.visual})' for s in check_board.scenes))
    for scene in check_board.scenes:
        if storyboard.quality_profile == 'r5_v1':
            continue  # Same frame measurement above is reused after TTS.
        try:
            resolved = resolve_scene_beats(scene)
            entrance_timing_qa(resolved)
            visual_rhythm_qa(resolved)
        except ValueError as error:
            errors.append(f'{error}; scene duration={scene.duration_frames} frames; '
                          f'entrances={[e.start_frame for e in scene.entrances]}')
    used_assets = shot_paths - illustration_paths
    catalog_records = ()
    if storyboard.quality_profile == 'r5_v1' and used_assets and revision is not None:
        # submit_medical snapshots only catalogued assets; fail here with a fix the agent can apply.
        from healthvideo.visuals.medanim_assets import load_asset_catalog

        catalog = revision / 'assets/r5/catalog.yaml'
        try:
            catalog_records = load_asset_catalog(catalog) if catalog.is_file() else ()
        except (ValueError, yaml.YAMLError) as error:
            raise validation_error(
                'storyboard_design',
                'needs_asset.r5_catalog',
                Target(file='storyboard/storyboard.yaml', field='assets/r5/catalog.yaml'),
                f'{error}. Kiểm tra nguồn, giấy phép và tệp ảnh trong assets/r5/catalog.yaml '
                'cùng assets/asset-manifest.yaml và assets/license-ledger.yaml.',
                revision=revision.name,
            ) from error
        known = {record.file for record in catalog_records}
        # Name every scene: storyboard parts reopen only scenes the error mentions.
        for scene in timed.scenes:
            for shot in scene.shots:
                for path in shot.asset_paths:
                    if path not in known and path not in illustration_paths:
                        errors.append(f'Scene {scene.id} shot {shot.id}: R5 asset_path {path} is not registered '
                                      'in assets/r5/catalog.yaml (stage licensed assets with `healthvideo step '
                                      'stage-r5-assets`, or drop asset_paths and use the scene mascot for '
                                      'StoryShot); owner=storyboard_director')
    if is_series or is_tiktok_full:
        clip_plan = None
    resolved_clips: dict[str, tuple] = {}
    if timed.format_profile == 'youtube_long':
        if revision is not None and not (revision / 'script/outline.yaml').is_file():
            # The medical gate reads the outline; fail here so the writer adds it, not at approval.
            errors.append('youtube_long requires script/outline.yaml (writer: `healthvideo step draft-script '
                          '<project> --script script/script.yaml --outline <file>`, script unchanged); owner=writer')
        if not is_series and not is_tiktok_full and clip_plan is None:
            if revision is None or not (revision / 'script/clip-plan.yaml').is_file():
                # The storyboard director writes it in storyboard_design; say so instead of crashing.
                # Keep going so the failure still names the R5 scenes: an early bare ValueError
                # unlocked no storyboard part and looped (PYH-007 2026-12-12).
                errors.append('youtube_long requires script/clip-plan.yaml written in storyboard_design; '
                              'owner=storyboard_director')
            else:
                clip_plan = ClipPlan.model_validate(read_yaml(revision / 'script/clip-plan.yaml'))
        if is_series and revision is not None:
            from healthvideo.workflows.shorts_plan import plan_series_for_timing

            clip_plan = plan_series_for_timing(revision, timed)
            resolved_clips = resolve_series_scenes(clip_plan, timed)
    if timed.format_profile == 'youtube_long' and clip_plan is not None and not is_series and not is_tiktok_full:
        if claims is None:
            ledger = read_yaml(revision / 'evidence/ledger.yaml') if revision else {}
            claims = {item.id: item for item in (
                EvidenceClaim.model_validate(data) for data in ledger.get('claims', []))}
        for clip in clip_plan.clips:
            try:
                resolved = validate_clip_plan(
                    ClipPlan(clips=(clip,)), timed, claims, script=script
                )
                resolved_clips[clip.id] = resolved[clip.id]
            except IncidentError as error:
                raise IncidentError(
                    replace(
                        error.incident,
                        revision=revision.name if revision is not None else '',
                        station='storyboard_design',
                    )
                ) from error
            except ValueError as error:
                errors.append(str(error))
    if errors:
        message = 'Estimated layout precheck failed:\n' + '\n'.join(errors)
        if r5_findings:
            from healthvideo.workflows import incidents

            unique_scenes = list(dict.fromkeys(
                s for f in r5_findings for s in (f.get('scenes') or ()) if isinstance(s, str)
            ))
            single_shot = r5_findings[0].get('shot') if len(r5_findings) == 1 else None
            raise incidents.validation_error(
                'storyboard_design',
                'r5.presentation',
                incidents.Target(
                    file='storyboard/storyboard.yaml',
                    scene=unique_scenes[0] if len(unique_scenes) == 1 else None,
                    shot=single_shot,
                ),
                message,
                details={'findings': r5_findings},
            )
        raise ValueError(message)

    r5_assets: tuple[R5RevisionAsset, ...] = ()
    if timed.quality_profile == 'r5_v1' and used_assets:
        if catalog_records:
            try:
                r5_assets = tuple(
                    R5RevisionAsset(
                        id=record.id,
                        path=record.file,
                        title=record.attribution or Path(record.file).stem,
                        author=record.author,
                        repository=urlsplit(record.source_page).hostname or 'unknown',
                        license=record.license,
                        license_url=record.license_url,
                        source_page=record.source_page,
                        sha256=record.sha256,
                    )
                    for record in catalog_records
                    if record.file in used_assets
                )
            except ValueError as error:
                raise validation_error(
                    'storyboard_design',
                    'needs_asset.r5_catalog',
                    Target(file='storyboard/storyboard.yaml', field='assets/r5/catalog.yaml'),
                    f'{error}. Kiểm tra nguồn, giấy phép và tệp ảnh trong assets/r5/catalog.yaml '
                    'cùng assets/asset-manifest.yaml và assets/license-ledger.yaml.',
                    revision=revision.name if revision is not None else '',
                ) from error
        elif revision is None:
            r5_assets = tuple(
                R5RevisionAsset(
                    id=f'asset-{idx}',
                    path=path,
                    title=Path(path).stem or f'asset-{idx}',
                    author='Synthetic precheck',
                    repository='example.org',
                    license='CC0',
                    license_url=None,
                    source_page='https://example.org/asset',
                    sha256='0' * 64,
                )
                for idx, path in enumerate(sorted(used_assets))
            )

    with TemporaryDirectory(prefix='pyh-precheck-') as tmp_dir:
        tmp = Path(tmp_dir)
        paths_to_validate: list[Path] = []
        def with_anatomy_previews(board: Storyboard) -> Storyboard:
            if not anatomy_previews:
                return board
            return board.model_copy(update={"scenes": tuple(
                scene.model_copy(update={"anatomy3d": anatomy_previews[scene.id]})
                if scene.id in anatomy_previews else scene for scene in board.scenes
            )})

        long_input = build_render_input(
            with_anatomy_previews(check_board if use_vertical_full else timed),
            'audio/placeholder.wav', r5_assets=r5_assets, asset_manifest=assets,
        )
        if timed.quality_profile == 'r5_v1':
            from healthvideo.domain.quality_standards import (
                render_input_presentation_findings,
            )
            from healthvideo.workflows import incidents as wf_incidents

            pres_findings = render_input_presentation_findings(long_input)
            if pres_findings:
                first_p = pres_findings[0]
                p_scenes = [s for s in (first_p.get('scenes') or ()) if isinstance(s, str)]
                raise wf_incidents.validation_error(
                    'storyboard_design',
                    'r5.presentation',
                    wf_incidents.Target(
                        file='storyboard/storyboard.yaml',
                        scene=p_scenes[0] if len(p_scenes) == 1 else None,
                        shot=first_p.get('shot'),
                    ),
                    "R5 presentation check failed:\n" + "\n".join(
                        f"Scene {','.join(f.get('scenes') or ['*'])} shot {f.get('shot') or '*'}: "
                        f"{f['message']}; owner=storyboard_director"
                        for f in pres_findings
                    ),
                    details={'findings': pres_findings},
                )
        long_path = tmp / ('vertical-full.render-input.json' if use_vertical_full else 'long-form.render-input.json')
        long_path.write_text(
            json.dumps(long_input.model_dump(mode='json'), ensure_ascii=False),
            encoding='utf-8',
        )
        paths_to_validate.append(long_path)
        if timed.format_profile == 'youtube_long' and clip_plan is not None:
            by_path = {asset.path: asset for asset in r5_assets}
            for clip in clip_plan.clips:
                scenes = resolved_clips[clip.id]
                clip_board = vertical_clip_storyboard(timed, scenes)
                selected_paths = {
                    path for scene in scenes for shot in scene.shots for path in shot.asset_paths
                }
                clip_r5_assets = tuple(
                    by_path[path] for path in sorted(selected_paths) if path in by_path
                )
                clip_input = build_render_input(
                    with_anatomy_previews(clip_board), f'audio/clips/{clip.id}.wav',
                    r5_assets=clip_r5_assets, asset_manifest=assets,
                )
                clip_payload = {**clip_input.model_dump(mode='json'), 'clip_id': clip.id}
                clip_path = tmp / f'{clip.id}.render-input.json'
                clip_path.write_text(
                    json.dumps(clip_payload, ensure_ascii=False),
                    encoding='utf-8',
                )
                paths_to_validate.append(clip_path)
        incidents = validate_render_inputs(
            paths_to_validate,
            revision=revision.name if revision is not None else '',
            station='storyboard_design',
        )
        if incidents:
            first = incidents[0]
            target = (
                replace(first.target, file='storyboard/storyboard.yaml')
                if first.klass == 'deterministic_data'
                else first.target
            )
            message = first.message
            if len(incidents) > 1:
                extra_msg = '; '.join(item.message for item in incidents[1:4])
                message = f'{message} (+{len(incidents) - 1} more: {extra_msg})'
            raise IncidentError(replace(first, target=target, message=message))

    return timed


def _project(project_dir: Path) -> ProjectManifestV2:
    data = read_yaml(project_dir / "project.yaml")
    if data.get("schema_version") != "2.0":
        raise ValueError("draft submission requires project schema 2.0")
    return ProjectManifestV2.model_validate(data)


def _validate(
    revision: Path,
    script: Script,
    storyboard: Storyboard,
    assets: AssetManifest,
    *,
    project: ProjectManifestV2,
    check_visual_variety: bool = True,
    check_script_structure: bool = True,
    submitting_medical: bool = False,
    check_estimated_layout: bool = True,
    check_referenced_assets: bool = True,
) -> list[StyleIssue]:
    _ = project
    ledger = read_yaml(revision / "evidence/ledger.yaml")
    if not script.lines or not storyboard.scenes:
        raise ValueError("draft requires nonempty script lines and storyboard scenes")
    validate_clip_script(script, storyboard, distribution=revision_distribution(revision))
    claims = [EvidenceClaim.model_validate(item) for item in ledger.get("claims", [])]
    if script.format_profile != "explain_first_v1":
        raise ValueError(
            "explain_first_v1 project requires script format_profile explain_first_v1"
        )
    if not (revision / "explainer/explainer.yaml").is_file():
        raise ValueError("explain_first_v1 requires explainer/explainer.yaml")
    explainer = read_explainer(revision)
    layers = {layer.id: layer for layer in explainer.layers}
    for scene in storyboard.scenes:
        if scene.explainer_layer_id is None:
            continue
        layer = layers.get(scene.explainer_layer_id)
        if layer is None:
            raise ValueError(
                f"Scene {scene.id}: unknown explainer layer {scene.explainer_layer_id}"
            )
        if not scene_visual_matches_layer(scene.visual, layer.visual.kind):
            raise ValueError(
                f"Scene {scene.id}: visual must match explainer layer "
                f"{layer.id}: {layer.visual.kind}"
            )
    project_root_dir = revision.parents[1] if revision.parent.name == "revisions" else revision
    is_pb = is_myth_rebuttal_project(revision)
    issues = review_script(
        script,
        claims,
        [],
        explainer=explainer,
        is_pb=is_pb,
        project_dir=project_root_dir,
    )
    if check_script_structure:
        outline_path = revision / "script/outline.yaml"
        outline_obj = Outline.model_validate(read_yaml(outline_path)) if outline_path.is_file() else None
        issues.extend(
            review_script_structure(script, outline=outline_obj, r5_contract=storyboard.r5_contract)
        )
    blocking = [issue for issue in issues if issue.code == "unknown_claim"]
    if blocking:
        raise ValueError("script references unknown claim: " + blocking[0].message)
    errors = [issue for issue in issues if issue.severity == "error"]
    if errors:
        issue = errors[0]
        message = f"script review error ({issue.code}): {issue.message}"
        if submitting_medical and issue.r5_block:
            target = ("storyboard/parts-metadata.yaml" if (revision / "storyboard/parts-metadata.yaml").is_file()
                      else "storyboard/storyboard.yaml")
            raise validation_error("submit_medical", issue.code,
                                   Target(file=target, field=f"r5_contract.blocks.{issue.r5_block}"), message)
        raise ValueError(message)
    style_issues = lint_script_style(script)
    style_blocks = [issue for issue in style_issues if issue.severity == "block"]
    if style_blocks:
        details = "; ".join(
            f"{issue.line_id} ({issue.rule}): {issue.excerpt}"
            for issue in style_blocks
        )
        raise ValueError(f"script style block: {details}")
    validate_visual_budget(storyboard, assets)
    validate_anatomy_subjects(storyboard)
    if (
        revision_distribution(revision) == TIKTOK_FULL_DISTRIBUTION
        and storyboard.format_profile == "youtube_long"
    ):
        vf_board = vertical_full_storyboard(storyboard)
        validate_visual_budget(vf_board, assets)
        validate_anatomy_subjects(vf_board)
    from healthvideo.render.beats import draft_visual_rhythm_qa

    if storyboard.quality_profile == 'r5_v1':
        if check_estimated_layout:
            validate_estimated_layout(
                revision.parents[1], script, storyboard, assets,
                check_visual_variety=check_visual_variety,
            )
        elif is_pb:
            from healthvideo.domain.quality_standards import validate_pb_storyboard

            validate_pb_storyboard(storyboard, script)
    else:
        if is_pb:
            from healthvideo.domain.quality_standards import validate_pb_storyboard

            validate_pb_storyboard(storyboard, script)
        draft_visual_rhythm_qa(long_form_scenes(storyboard))
    validate_hook_outro(script, storyboard, require_brand=True, allow_line_references=True)
    resolve_citations(
        script,
        ledger,
        storyboard.scenes,
        strict_line_ids=script.format_profile == "hook_outro_v1",
    )
    validate_asset_manifest(revision, assets)
    if check_referenced_assets:
        storyboard = with_shot_illustrations(storyboard, assets)
        referenced_storyboard_assets(
            revision,
            storyboard,
            manifest_for_storyboard(revision, storyboard, assets),
        )
    style_issues.extend(lint_mascot_usage(storyboard))
    return style_issues


def submit_script_draft(
    project_dir: Path,
    script_file: Path,
    *,
    outline_file: Path | None = None,
) -> ProjectManifestV2:
    """Validate and submit only script.yaml (+ optional outline.yaml) so visual/voice prep can fan out."""
    project = _project(project_dir)
    if project.state not in {
        WorkflowState.EVIDENCE_READY,
        WorkflowState.DRAFT_READY,
        WorkflowState.NEEDS_MEDICAL_REVISION,
    }:
        raise ValueError(
            "script draft submission requires evidence_ready, draft_ready, or needs_medical_revision"
        )
    script = Script.model_validate(read_agent_yaml(script_file))
    if project_distribution(project_dir) == SERIES_DISTRIBUTION and any(
        line.purpose in CLIP_PURPOSES for line in script.lines
    ):
        raise ValueError("Dự án bộ phần chỉ dùng lời đọc bản dài, không dùng clip_hook hoặc clip_outro")
    if not script.lines:
        raise ValueError("draft requires nonempty script lines")
    if script.format_profile != "explain_first_v1":
        raise ValueError(
            "explain_first_v1 project requires script format_profile explain_first_v1"
        )
    revision = project_dir / "revisions" / project.active_revision
    if not (revision / "explainer/explainer.yaml").is_file():
        raise ValueError("explain_first_v1 requires explainer/explainer.yaml")
    outline = Outline.model_validate(read_agent_yaml(outline_file)) if outline_file else None
    staging = Path(mkdtemp(prefix=f".{revision.name}.script-", dir=revision.parent))
    promoted = False
    try:
        shutil.copytree(revision, staging, dirs_exist_ok=True)
        write_yaml_atomic(staging / "script/script.yaml", script.model_dump(mode="json"))
        if outline is not None:
            write_yaml_atomic(
                staging / "script/outline.yaml", outline.model_dump(mode="json")
            )
        ledger = read_yaml(staging / "evidence/ledger.yaml")
        claims = [EvidenceClaim.model_validate(item) for item in ledger.get("claims", [])]
        claim_ids = {claim.id for claim in claims}
        if outline is not None:
            for chapter in outline.chapters:
                unknown = [cid for cid in chapter.claim_ids if cid not in claim_ids]
                if unknown:
                    raise ValueError(
                        f"outline chapter {chapter.id} references unknown claim: {unknown[0]}"
                    )
        explainer = read_explainer(staging)
        issues = review_script(
            script,
            claims,
            [],
            explainer=explainer,
            is_pb=is_myth_rebuttal_project(project_dir),
            project_dir=project_dir,
        )
        active_outline = outline
        if active_outline is None and (staging / "script/outline.yaml").is_file():
            active_outline = Outline.model_validate(read_yaml(staging / "script/outline.yaml"))
        issues.extend(review_script_structure(script, outline=active_outline))
        blocking = [issue for issue in issues if issue.code == "unknown_claim"]
        if blocking:
            raise ValueError("script references unknown claim: " + blocking[0].message)
        errors = [issue for issue in issues if issue.severity == "error"]
        if errors:
            raise ValueError(f"script review error ({errors[0].code}): {errors[0].message}")
        style_issues = lint_script_style(script)
        style_blocks = [issue for issue in style_issues if issue.severity == "block"]
        if style_blocks:
            details = "; ".join(
                f"{issue.line_id} ({issue.rule}): {issue.excerpt}"
                for issue in style_blocks
            )
            raise ValueError(f"script style block: {details}")
        write_text_atomic(
            staging / "reviews/style-lint.json",
            json.dumps(
                {"issues": [issue.to_dict() for issue in style_issues]},
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
        )
        script_data = read_yaml(staging / "script/script.yaml")
        context = TransitionContext(
            active_revision=project.active_revision,
            current_input_hash=canonical_json_hash(script_data),
            validated_artifacts=frozenset({"script/script.yaml"}),
        )
        changed = (
            transition_v2(project, WorkflowState.DRAFT_READY, context)
            if project.state is WorkflowState.EVIDENCE_READY
            else project
        )
        replace_directory_atomic(staging, revision)
        promoted = True
        if changed != project:
            write_yaml_atomic(project_dir / "project.yaml", changed.model_dump(mode="json"))
        return changed
    finally:
        if not promoted and staging.exists():
            shutil.rmtree(staging, ignore_errors=True)


def submit_draft(
    project_dir: Path,
    script_file: Path,
    storyboard_file: Path,
    assets_file: Path,
) -> ProjectManifestV2:
    """Promote a complete validated draft without leaving partial revision files."""
    project = _project(project_dir)
    if project.state not in {WorkflowState.EVIDENCE_READY, WorkflowState.DRAFT_READY}:
        raise ValueError("draft submission requires evidence_ready or draft_ready")
    script = Script.model_validate(read_agent_yaml(script_file))
    storyboard = Storyboard.model_validate(read_agent_yaml(storyboard_file))
    assets = AssetManifest.model_validate(read_agent_yaml(assets_file))
    revision = project_dir / "revisions" / project.active_revision
    staging = Path(mkdtemp(prefix=f".{revision.name}.draft-", dir=revision.parent))
    promoted = False
    try:
        shutil.copytree(revision, staging, dirs_exist_ok=True)
        write_yaml_atomic(staging / "script/script.yaml", script.model_dump(mode="json"))
        write_yaml_atomic(
            staging / "storyboard/storyboard.yaml", storyboard.model_dump(mode="json")
        )
        write_yaml_atomic(
            staging / "assets/asset-manifest.yaml", assets.model_dump(mode="json")
        )
        style_issues = _validate(staging, script, storyboard, assets, project=project)
        write_text_atomic(
            staging / "reviews/style-lint.json",
            json.dumps(
                {"issues": [issue.to_dict() for issue in style_issues]},
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
        )
        script_data = read_yaml(staging / "script/script.yaml")
        context = TransitionContext(
            active_revision=project.active_revision,
            current_input_hash=canonical_json_hash(script_data),
            validated_artifacts=frozenset({"script/script.yaml"}),
        )
        changed = (
            transition_v2(project, WorkflowState.DRAFT_READY, context)
            if project.state is WorkflowState.EVIDENCE_READY
            else project
        )
        replace_directory_atomic(staging, revision)
        promoted = True
        write_yaml_atomic(project_dir / "project.yaml", changed.model_dump(mode="json"))
        return changed
    finally:
        if not promoted and staging.exists():
            shutil.rmtree(staging, ignore_errors=True)


def submit_medical_review(project_dir: Path) -> ProjectManifestV2:
    """Enter medical review after revalidating the active draft, without approval."""
    from healthvideo.workflows.gate_review import (
        MEDICAL_APPROVAL_ARTIFACT,
        R5_CATALOG,
        snapshot_r5_assets,
        validate_medical_gate,
    )
    from healthvideo.workflows.script_review import (
        mark_submitted,
        require_passed_review,
    )
    from healthvideo.workflows.visual_assets import recover_chart_asset_binding

    project = _project(project_dir)
    if project.state is not WorkflowState.DRAFT_READY:
        raise ValueError("medical submission requires draft_ready")
    require_passed_review(project_dir)
    revision = project_dir / "revisions" / project.active_revision
    if (revision / MEDICAL_APPROVAL_ARTIFACT).is_file():
        raise FileExistsError(f"medical gate already approved for revision {project.active_revision}")
    recover_chart_asset_binding(project_dir)
    script_data = read_yaml(revision / "script/script.yaml")
    script = Script.model_validate(script_data)
    storyboard = Storyboard.model_validate(
        read_yaml(revision / "storyboard/storyboard.yaml"),
        context={"allow_legacy_render_parity": True},
    )
    assets = AssetManifest.model_validate(read_yaml(revision / "assets/asset-manifest.yaml"))
    validate_estimated_layout(project_dir, script, storyboard, assets, check_visual_variety=True)
    _validate(
        revision,
        script,
        storyboard,
        assets,
        project=project,
        submitting_medical=True,
        check_estimated_layout=False,
        check_referenced_assets=False,
    )
    if storyboard.quality_profile == "r5_v1":
        try:
            snapshot_r5_assets(revision, storyboard)
        except (FileNotFoundError, ValueError, yaml.YAMLError) as error:
            raise validation_error(
                "submit_medical", "needs_asset.r5_catalog",
                Target(file="storyboard/storyboard.yaml", field=R5_CATALOG),
                f"{error}. Kiểm tra nguồn, giấy phép và tệp ảnh trong {R5_CATALOG} "
                "cùng assets/asset-manifest.yaml và assets/license-ledger.yaml.",
                revision=revision.name,
            ) from error
    validate_medical_gate(project_dir, revision)
    context = TransitionContext(
        active_revision=project.active_revision,
        current_input_hash=canonical_json_hash(script_data),
        validated_artifacts=frozenset(
            {"script/script.yaml", "storyboard/storyboard.yaml", "assets/asset-manifest.yaml"}
        ),
    )
    changed = transition_v2(project, WorkflowState.AWAITING_MEDICAL_REVIEW, context)
    write_yaml_atomic(project_dir / "project.yaml", changed.model_dump(mode="json"))
    mark_submitted(revision)
    return changed
