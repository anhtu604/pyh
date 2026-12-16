"""Incremental scene checkpoints, with the unchanged final storyboard contract."""

from dataclasses import asdict, replace
from pathlib import Path

import yaml
from pydantic import BaseModel, ValidationError

from healthvideo.domain.hook_outro import narration_matches_script
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.domain.script import Script
from healthvideo.domain.storyboard import Scene, Storyboard
from healthvideo.storage.files import (
    canonical_json_hash,
    read_yaml,
    sha256_file,
    write_yaml_atomic,
)
from healthvideo.storage.project_layout import resolve_project_layout
from healthvideo.storage.revision_lock import revision_lock
from healthvideo.workflows import incidents
from healthvideo.workflows.gate_review import MEDICAL_APPROVAL_ARTIFACT

PART_FIELDS = {
    'script_sha256',
    'input_hash',
    'contract_version',
    'status',
    'missing',
    'validation_error',
    'rework_request',
}
METADATA = 'storyboard/parts-metadata.yaml'
CHECKPOINT_FILE = 'storyboard/parts-checkpoint.yaml'
CONTRACT_VERSION = 1
_PRE_ANATOMY3D_CONTRACT_VERSION = 1
_PRE_GATE_STATES = frozenset({WorkflowState.DRAFT_READY, WorkflowState.NEEDS_MEDICAL_REVISION})


def checkpoint_input_hash(artifact_root: Path) -> str:
    """Return canonical input hash bound to direct storyboard inputs and contract version."""
    from healthvideo.workflows.storyboard_design import storyboard_input_hash

    return storyboard_input_hash(artifact_root)


def _legacy_checkpoint_input_hash(artifact_root: Path) -> str:
    """Recompute the checkpoint hash used before the 3D catalog was added."""
    from healthvideo.workflows.storyboard_design import _STORYBOARD_INPUT_FILES

    files = {
        rel: sha256_file(artifact_root / rel)
        for rel in _STORYBOARD_INPUT_FILES
        if (artifact_root / rel).is_file()
    }
    return canonical_json_hash({'contract_version': _PRE_ANATOMY3D_CONTRACT_VERSION, 'files': files})


def load_checkpoint(artifact_root: Path) -> dict:
    """Read persisted per-part checkpoint metadata, or empty dict when absent/invalid."""
    path = artifact_root / CHECKPOINT_FILE
    if not path.is_file():
        return {}
    try:
        data = read_yaml(path)
    except (OSError, TypeError, ValueError, yaml.YAMLError):
        return {}
    return dict(data) if isinstance(data, dict) else {}


def _can_migrate(root: Path) -> bool:
    if (root / 'storyboard/parts').is_dir() or not (root / 'storyboard/storyboard.yaml').is_file():
        return False
    if not (root / 'script/script.yaml').is_file():
        return False
    try:
        project_dir = root.parents[1]
    except IndexError:
        return False
    if not (project_dir / 'project.yaml').is_file():
        return False
    try:
        layout = resolve_project_layout(project_dir)
        if layout.manifest.state not in _PRE_GATE_STATES:
            return False
        board = read_yaml(root / 'storyboard/storyboard.yaml')
        if not isinstance(board, dict) or not isinstance(board.get('scenes'), list):
            return False
        return len(board['scenes']) == len(_lines(root))
    except (OSError, ValueError, TypeError, AttributeError, yaml.YAMLError):
        return False


def migrate(root: Path) -> None:
    """Split a pre-gate 1-to-1 monolithic storyboard into scene parts once."""
    with revision_lock(root):
        if (root / 'storyboard/parts').is_dir():
            return
        board = read_yaml(root / 'storyboard/storyboard.yaml')
        scenes = board.get('scenes') if isinstance(board, dict) else None
        lines = _lines(root)
        if not isinstance(board, dict) or not isinstance(scenes, list) or len(scenes) != len(lines):
            raise ValueError('Storyboard không ánh xạ 1-1 theo thứ tự với kịch bản.')
        hashes = script_hashes(root)
        write_yaml_atomic(root / METADATA, {k: v for k, v in board.items() if k != 'scenes'})
        for (scene_id, line), raw_scene in zip(lines.items(), scenes, strict=True):
            part = (
                {k: v for k, v in raw_scene.items() if k not in PART_FIELDS}
                if isinstance(raw_scene, dict)
                else {}
            )
            part['id'] = scene_id
            part['script_sha256'] = hashes[scene_id]
            mismatches = []
            if part.get('script_line_id') != line.id:
                mismatches.append('script_line_id')
            if not narration_matches_script(part.get('narration'), line.text):
                mismatches.append('narration')
            if part.get('claim_id') != line.claim_id:
                mismatches.append('claim_id')
            if part.get('clip_only') != line.clip_id:
                mismatches.append('clip_only')
            if mismatches:
                part['status'] = 'invalid'
                part['validation_error'] = 'không khớp dòng kịch bản: ' + ', '.join(mismatches)
            else:
                try:
                    _validate_part_scene(part, root, scene_id)
                except (ValueError, TypeError) as exc:
                    part['status'] = 'invalid'
                    part['validation_error'] = str(exc)
                else:
                    part['status'] = 'ok'
            write_yaml_atomic(root / f'storyboard/parts/{scene_id}.yaml', part)


def enabled(root: Path) -> bool:
    """Enable scene parts for new boards, existing parts, or pre-gate 1-to-1 legacy boards."""
    if (root / 'storyboard/parts').is_dir() or not (root / 'storyboard/storyboard.yaml').is_file():
        return True
    if _can_migrate(root):
        migrate(root)
        return True
    return False


def _lines(root: Path) -> dict:
    script = Script.model_validate(read_yaml(root / 'script/script.yaml'))
    if not script.lines or len({line.id for line in script.lines}) != len(script.lines):
        raise ValueError('Kịch bản cần các dòng có ID duy nhất và không rỗng.')
    # validate_hook_outro aligns scene and script line one-to-one in script order,
    # including the separate clip hook/outro lines. New parts use stable positional IDs.
    return {f'S{index:02}': line for index, line in enumerate(script.lines, 1)}


def script_hashes(artifact_root: Path) -> dict[str, str]:
    return {scene_id: canonical_json_hash([line.model_dump(mode='json')])
            for scene_id, line in _lines(artifact_root).items()}


def _scene(data: dict) -> dict:
    return {key: value for key, value in data.items() if key not in PART_FIELDS}


class _PartScenes(BaseModel):
    # Match the full storyboard's error locations without applying whole-board rules.
    scenes: tuple[Scene]


def _validate_part_scene(data: dict, root: Path, scene_id: str) -> Scene:
    raw_scenes = [_scene(data)]
    try:
        scene = _PartScenes.model_validate({'scenes': raw_scenes}).scenes[0]
    except ValidationError as exc:
        from healthvideo.workflows.storyboard_design import (
            _localized_storyboard_failure,
        )

        failure = _localized_storyboard_failure(
            root.name, f'storyboard/parts/{scene_id}.yaml', exc,
            scene_ids={scene_id}, raw_scenes=raw_scenes,
        )
        raise ValueError(failure.message) from exc
    if scene.shots:
        from healthvideo.domain.quality_standards import scene_r5_shot_findings

        findings = scene_r5_shot_findings(scene)
        if findings:
            raise ValueError(
                '\n'.join(f"Scene {scene.id} shot {f['shot']}: {f['message']}" for f in findings)
            )
    return scene


def part_details(artifact_root: Path) -> dict[str, tuple[str, str]]:
    result = {}
    hashes = script_hashes(artifact_root)
    current_input_hash = checkpoint_input_hash(artifact_root)
    legacy_input_hash = (
        _legacy_checkpoint_input_hash(artifact_root)
        if CONTRACT_VERSION == _PRE_ANATOMY3D_CONTRACT_VERSION else None
    )
    checkpoint = load_checkpoint(artifact_root)
    checkpoint_stale = (
        checkpoint.get('contract_version') not in (None, CONTRACT_VERSION)
        or checkpoint.get('input_hash') not in (None, current_input_hash, legacy_input_hash)
    )
    for scene_id, line in _lines(artifact_root).items():
        path = artifact_root / f'storyboard/parts/{scene_id}.yaml'
        if not path.is_file():
            result[scene_id] = ('missing', 'chưa lưu cảnh')
            continue
        try:
            data = read_yaml(path)
            part_version = data.get('contract_version')
            part_hash = data.get('input_hash')
            # A pre-3D part hash binds the revision inputs but does not bind the 3D catalog.
            hash_matches = part_hash == current_input_hash or (
                part_hash is not None and part_hash == legacy_input_hash
                and data.get('visual') != 'anatomy_3d' and data.get('anatomy3d') is None
            )
            if part_version not in (None, CONTRACT_VERSION):
                raise ValueError('contract_version không khớp')
            if part_hash is not None and not hash_matches:
                raise ValueError('input_hash không khớp')
            if checkpoint_stale and (not hash_matches or part_version != CONTRACT_VERSION):
                raise ValueError('checkpoint input_hash hoặc contract_version đã thay đổi')
            if data.get('script_sha256') != hashes[scene_id]:
                raise ValueError('script_sha256 thiếu hoặc dòng kịch bản đã đổi')
            if data.get('status') == 'needs_asset':
                if not str(data.get('missing') or '').strip():
                    raise ValueError('needs_asset cần missing mô tả hình cần')
                result[scene_id] = ('needs_asset', str(data['missing']))
                continue
            if data.get('status', 'ok') != 'ok' or data.get('validation_error'):
                raise ValueError(data.get('validation_error') or 'cảnh cần sửa')
            _check_part_against_line(data, artifact_root, scene_id, line)
            result[scene_id] = ('ok', '')
        except (OSError, ValueError, TypeError, AttributeError, yaml.YAMLError) as exc:
            result[scene_id] = ('invalid', str(exc))
    return result


def _check_part_against_line(data: dict, root: Path, scene_id: str, line) -> Scene:
    """Run the part validator and bind the scene to its script line."""
    scene = _validate_part_scene(data, root, scene_id)
    if (
        scene.id != scene_id or scene.script_line_id != line.id
        or not narration_matches_script(scene.narration, line.text)
    ):
        raise ValueError('id/script_line_id/narration không khớp dòng kịch bản')
    if scene.claim_id != line.claim_id or scene.clip_only != line.clip_id:
        raise ValueError('claim_id/clip_only không khớp dòng kịch bản')
    return scene


def part_status(artifact_root: Path) -> dict[str, str]:
    return {scene_id: status for scene_id, (status, _) in part_details(artifact_root).items()}


def record_checkpoint(
    artifact_root: Path,
    *,
    timed_out: bool = False,
    previous_ok: set[str] | None = None,
) -> dict:
    """Verify completed parts, bind them to input_hash/contract_version, and track timeouts."""
    current_input_hash = checkpoint_input_hash(artifact_root)
    existing = load_checkpoint(artifact_root)
    details = part_details(artifact_root)
    ok_parts = sorted(sid for sid, (status, _) in details.items() if status == 'ok')
    prev_ok = previous_ok if previous_ok is not None else set(existing.get('verified_parts') or ())
    added_parts = sorted(set(ok_parts) - prev_ok)
    for scene_id in added_parts:
        part_path = artifact_root / f'storyboard/parts/{scene_id}.yaml'
        if part_path.is_file():
            data = read_yaml(part_path)
            if (
                isinstance(data, dict)
                and (data.get('input_hash') != current_input_hash or data.get('contract_version') != CONTRACT_VERSION)
            ):
                data['input_hash'] = current_input_hash
                data['contract_version'] = CONTRACT_VERSION
                write_yaml_atomic(part_path, data)
    prev_timeouts = int(existing.get('consecutive_timeouts_without_progress') or 0)
    consecutive_timeouts = (0 if added_parts else prev_timeouts + 1) if timed_out else 0
    payload = {
        'version': 1,
        'contract_version': CONTRACT_VERSION,
        'input_hash': current_input_hash,
        'verified_parts': ok_parts,
        'added_parts': added_parts,
        'consecutive_timeouts_without_progress': consecutive_timeouts,
    }
    write_yaml_atomic(artifact_root / CHECKPOINT_FILE, payload)
    return payload


def apply_rework(root: Path) -> None:
    """Invalidate only named scenes, once per review request."""
    plan_path = root / 'reviews/storyboard-rework.yaml'
    if not plan_path.is_file() or (root / MEDICAL_APPROVAL_ARTIFACT).is_file():
        return
    plan = read_yaml(plan_path)
    if plan.get('script_sha256') != canonical_json_hash(read_yaml(root / 'script/script.yaml')):
        return
    request = canonical_json_hash(plan)
    for scene_id in plan.get('scope', {}).get('storyboard/storyboard.yaml', []):
        if scene_id not in _lines(root):
            continue
        path = root / f'storyboard/parts/{scene_id}.yaml'
        if not path.is_file():
            continue
        data = read_yaml(path)
        if data.get('rework_request') != request:
            data.update(status='invalid', validation_error=plan.get('problem', 'Cần sửa theo kiểm duyệt'),
                        rework_request=request)
            write_yaml_atomic(path, data)


def incident_scenes(failure: incidents.Incident, valid: set[str] | dict | None = None) -> list[str]:
    """Extract all localized scene IDs from an incident's target, details, and findings."""
    found: list[str] = []
    if failure.target.scene and (valid is None or failure.target.scene in valid):
        found.append(failure.target.scene)
    details = failure.details or {}
    if details.get('loop_kind') != 'no_change':
        for scene in details.get('scenes') or ():
            if isinstance(scene, str) and (valid is None or scene in valid) and scene not in found:
                found.append(scene)
    for finding in details.get('findings') or ():
        if isinstance(finding, dict):
            for scene in finding.get('scenes') or ():
                if isinstance(scene, str) and (valid is None or scene in valid) and scene not in found:
                    found.append(scene)
    return found


def invalidate_scene(
    root: Path, failure: incidents.Incident, *, scene_errors: dict[str, str] | None = None,
    post_gate: bool = False,
) -> bool:
    """Mark failed scenes, using explicit feedback when routing a blocked revision."""
    approved = (root / MEDICAL_APPROVAL_ARTIFACT).is_file()
    if approved and not (post_gate and scene_errors):
        return False
    by_id = None
    promoted: dict[str, dict] | None = None
    if scene_errors is None:
        statuses = part_status(root)
        targets = [scene for scene in incident_scenes(failure, statuses) if statuses.get(scene) == 'ok']
        if targets:
            board = read_yaml(root / 'storyboard/storyboard.yaml')
            by_id = {item['id']: item for item in board.get('scenes', ()) if isinstance(item, dict) and 'id' in item}
        scene_errors = dict.fromkeys(targets, failure.message)
    elif approved:
        # Post-gate repairs edit the promoted board through revise_product. The
        # checkpoint records the reviewed scene, so the next repair is measured
        # against what the critic actually saw (FX.19, PYH-006 2026-12-16).
        board = read_yaml(root / 'storyboard/storyboard.yaml')
        promoted = _scenes_by_id(board)
        targets = [scene_id for scene_id in promoted if scene_id in scene_errors]
    else:
        known = _lines(root)
        targets = [scene for scene in scene_errors if scene in known]
    if not targets:
        return False
    invalidated = False
    for scene in targets:
        path = root / 'storyboard/parts' / f'{scene}.yaml'
        if not path.is_file():
            continue
        part = read_yaml(path)
        if promoted is not None:
            part = {**promoted[scene],
                    **{key: value for key, value in (part or {}).items() if key in PART_FIELDS}}
        if by_id is not None:
            original = by_id.get(scene)
            # A part saved in an earlier turn may already fix the last promoted board.
            if original is None:
                continue
            if failure.target.shot and failure.target.scene == scene:
                shot_id = failure.target.shot
                previous_shot = next((shot for shot in original.get('shots') or () if shot['id'] == shot_id), None)
                current_shot = next((shot for shot in part.get('shots') or () if shot['id'] == shot_id), None)
                if previous_shot != current_shot:
                    continue
            elif Scene.model_validate(original) != Scene.model_validate(_scene(part)):
                continue
        part.update(status='invalid', validation_error=scene_errors[scene])
        write_yaml_atomic(path, part)
        invalidated = True
    return invalidated


def _scenes_by_id(board: object) -> dict[str, dict]:
    if isinstance(board, bytes | str):
        board = yaml.safe_load(board)
    scenes = board.get('scenes') if isinstance(board, dict) else None
    return {item['id']: item for item in scenes or ()
            if isinstance(item, dict) and isinstance(item.get('id'), str)}


def post_gate_sync(root: Path, board_before: bytes | str | dict | None) -> dict[str, dict]:
    """Validate the part checkpoints of scenes a post-gate repair changed (FX.19).

    After the medical gate the promoted ``storyboard.yaml`` is the product and
    ``revise_product`` edits it directly. ``assemble`` refuses to rebuild that board
    from parts while the approval is on file, and a rebuild would also revert
    accepted repairs in scenes whose checkpoint is older than the board. Here the
    direction is reversed: each changed scene is copied into its part and checked
    with the same part validator; a passing part becomes ``status: ok``.

    Returns the validated parts to write after the repair is accepted. Raises an
    owned validation incident when a changed scene fails the part validator.
    """
    board_path = root / 'storyboard/storyboard.yaml'
    if (board_before is None or not board_path.is_file()
            or not (root / MEDICAL_APPROVAL_ARTIFACT).is_file()
            or not (root / 'storyboard/parts').is_dir()):
        return {}
    before = _scenes_by_id(board_before)
    after = _scenes_by_id(read_yaml(board_path))
    lines = _lines(root)
    hashes = script_hashes(root)
    current_input_hash = checkpoint_input_hash(root)
    updates: dict[str, dict] = {}
    errors: dict[str, str] = {}
    for scene_id, scene in after.items():
        path = root / f'storyboard/parts/{scene_id}.yaml'
        if scene_id not in lines or before.get(scene_id) == scene or not path.is_file():
            continue
        part = read_yaml(path)
        kept = {key: value for key, value in (part if isinstance(part, dict) else {}).items()
                if key in PART_FIELDS and key not in {'status', 'validation_error', 'missing'}}
        candidate = {**scene, **kept, 'script_sha256': hashes[scene_id],
                     'input_hash': current_input_hash, 'contract_version': CONTRACT_VERSION, 'status': 'ok'}
        try:
            _check_part_against_line(candidate, root, scene_id, lines[scene_id])
        except (ValueError, TypeError) as exc:
            errors[scene_id] = str(exc)
            continue
        updates[scene_id] = candidate
    if errors:
        first = next(iter(errors))
        raise incidents.validation_error(
            'revise_product', 'storyboard_parts.post_gate_invalid',
            incidents.Target(file=f'storyboard/parts/{first}.yaml', scene=first),
            'Cảnh đã sửa chưa qua kiểm part, chưa dựng:\n'
            + '\n'.join(f'- {scene_id}: {error}' for scene_id, error in errors.items()),
            details={'owner_role': 'storyboard_director', 'scenes': list(errors)},
        )
    return updates


def apply_post_gate_sync(root: Path, updates: dict[str, dict]) -> None:
    """Write the parts validated by ``post_gate_sync`` once the repair is accepted."""
    for scene_id, data in updates.items():
        write_yaml_atomic(root / f'storyboard/parts/{scene_id}.yaml', data)


def prompt_context(root: Path) -> str:
    apply_rework(root)
    details = part_details(root)
    hashes = script_hashes(root)
    lines = _lines(root)
    pending = {scene_id: {'status': status, 'reason': reason, 'script_line_id': lines[scene_id].id,
                          'script_sha256': hashes[scene_id]}
               for scene_id, (status, reason) in details.items() if status != 'ok'}
    locked = [scene_id for scene_id, (status, _) in details.items() if status == 'ok']
    error_path = root / 'storyboard/parts-validation.yaml'
    return ('## Phân cảnh từng phần\n'
            'Hợp đồng riêng của lượt này thay thế yêu cầu ghi storyboard cuối và chạy submit bên trên. '
            'Code preflight đã kiểm đầu vào; không kiểm lại provenance catalog đã có.\n'
            'Chỉ làm các cảnh chưa đạt dưới đây. Cảnh đã khoá, không sửa: ' + ', '.join(locked)
            + '\nGhi ngay từng cảnh vào storyboard/parts/<scene_id>.yaml: các trường Scene cùng '
            'script_sha256 được cấp; status: ok khi xong, bỏ validation_error/missing đã giải quyết. '
            'Thiếu hình: status: needs_asset, missing: mô tả cụ thể; lưu rồi tiếp tục cảnh khác. '
            'Giữ rework_request nếu đã có. Không sửa script để khớp hình. '
            'Ghi trường cấp Storyboard (không scenes) vào storyboard/parts-metadata.yaml; '
            'Python ghép và kiểm storyboard cuối. Không gọi lệnh submit storyboard trong chế độ parts.\n'
            + yaml.safe_dump({'pending': pending}, allow_unicode=True, sort_keys=False)
            + ('\nLỗi ghép cần xử lý: ' + str(read_yaml(error_path)) if error_path.is_file() else ''))


def _validation_error(root: Path) -> incidents.Incident | None:
    from healthvideo.workflows.storyboard_design import storyboard_failure

    return storyboard_failure(root.parents[1])


def assemble(artifact_root: Path) -> list[str]:
    """Promote only a fully validated board; retain successful parts on any failure."""
    with revision_lock(artifact_root):
        return _assemble(artifact_root)


def _assemble(artifact_root: Path) -> list[str]:
    if (artifact_root / MEDICAL_APPROVAL_ARTIFACT).is_file():
        return ['Cần bác sĩ mở lại cổng y khoa trước khi ghép lại storyboard.']
    details = part_details(artifact_root)
    if any(status != 'ok' for status, _ in details.values()):
        return [f'{scene_id}: {status}: {reason}' for scene_id, (status, reason) in details.items()
                if status != 'ok']
    root = artifact_root
    target = root / 'storyboard/storyboard.yaml'
    original = target.read_bytes() if target.is_file() else None
    data = None
    try:
        metadata_path = root / METADATA
        metadata = (read_yaml(metadata_path) if metadata_path.is_file()
                    else read_yaml(target) if target.is_file()
                    else {'title': read_yaml(root / 'script/script.yaml')['title']})
        data = dict(metadata)
        data['scenes'] = [_scene(read_yaml(root / f'storyboard/parts/{scene_id}.yaml'))
                          for scene_id in details]
        from healthvideo.workflows.storyboard_design import normalize_outro

        script = Script.model_validate(read_yaml(root / 'script/script.yaml'))
        data = normalize_outro(data, script)
        Storyboard.model_validate(data)
        write_yaml_atomic(target, data)
        failure = _validation_error(root)
        if failure:
            raise incidents.ValidationIncidentError(failure)
    except (OSError, ValueError, TypeError, yaml.YAMLError) as exc:
        if original is None:
            target.unlink(missing_ok=True)
        else:
            target.write_bytes(original)
        error = str(exc)
        if isinstance(exc, incidents.IncidentError):
            failure = exc.incident
        else:
            from healthvideo.workflows.storyboard_design import (
                _localized_storyboard_failure,
            )

            localized = _localized_storyboard_failure(
                root.name, 'storyboard/storyboard.yaml', exc,
                scene_ids=set(details), raw_scenes=data.get('scenes') if isinstance(data, dict) else None,
            )
            failure = replace(localized, code='agent.validation.storyboard_parts')
        affected = set(incident_scenes(failure, details))
        if not affected:
            # Unlock the scenes the message names; with none unlocked the next turn had
            # pending: {} and storyboard_design looped (PYH-007 2026-12-12).
            affected = set(incidents.extract_scene_ids(error, valid=set(details)))
        if isinstance(exc, ValidationError):
            for issue in exc.errors():
                loc = issue['loc']
                if len(loc) > 1 and loc[0] == 'scenes' and isinstance(loc[1], int):
                    affected.add(list(details)[loc[1]])
        for scene_id in affected:
            path = root / f'storyboard/parts/{scene_id}.yaml'
            part = read_yaml(path)
            part.update(status='invalid', validation_error=error)
            write_yaml_atomic(path, part)
        # Unlocalized errors belong to metadata/shared inputs; never unlock all scenes.
        write_yaml_atomic(root / 'storyboard/parts-validation.yaml',
                          {'error': error, 'incident': asdict(failure)})
        return [error]
    (root / 'storyboard/parts-validation.yaml').unlink(missing_ok=True)
    return []
