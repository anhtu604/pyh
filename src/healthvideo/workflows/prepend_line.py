"""Pre-gate factory operation to prepend a script line while preserving repair scope (FX.29)."""

from __future__ import annotations

import os
import shutil
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile, mkdtemp
from typing import Any

import yaml

from healthvideo.domain.clip_plan import ClipPlan
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.domain.queue import SERIES_DISTRIBUTION, TIKTOK_FULL_DISTRIBUTION
from healthvideo.domain.script import Script, ScriptLine
from healthvideo.domain.state_graph import _POST_MEDICAL_GATE_STATES
from healthvideo.storage.files import (
    _replace_with_retry,
    canonical_json_hash,
    read_agent_yaml,
    read_yaml,
    replace_directory_atomic,
    rmtree_long_path,
    validate_agent_text,
    write_text_atomic,
    write_yaml_atomic,
)
from healthvideo.storage.files import (
    replace_directory_atomic as _rollback_replace_directory,
)
from healthvideo.storage.project_layout import resolve_project_layout
from healthvideo.storage.revision_lock import revision_lock
from healthvideo.workflows import (
    change_request,
    rework,
    scoped_review,
    script_review,
    storyboard_parts,
)
from healthvideo.workflows.create_project_v2 import revision_distribution
from healthvideo.workflows.gate_review import MEDICAL_APPROVAL_ARTIFACT
from healthvideo.workflows.shorts_plan import (
    SERIES_PLAN_ARTIFACT,
    SHORTS_PLAN_ARTIFACT,
    ShortsPlan,
)
from healthvideo.workflows.storyboard_design import _STORYBOARD_INPUT_FILES

_POST_GATE_BLOCKED_STATES = _POST_MEDICAL_GATE_STATES | {WorkflowState.NEEDS_PRODUCTION_REVISION}
_ALLOWED_PREPEND_PURPOSES = frozenset({'content', 'myth_quote'})
_CLIP_PLAN_FILES = ('script/clip-plan.yaml', 'storyboard/clip-plan.yaml')
_CLIP_SCENE_FIELDS = rework.CLIP_SCENE_FIELDS
_SHORTS_SCENE_FIELDS = ('start_scene_id', 'end_scene_id', 'hook_scene_id', 'outro_scene_id')
_PARTS_VALIDATION = 'storyboard/parts-validation.yaml'


@dataclass(frozen=True)
class PrependLineResult:
    """Summary of an atomic prepend-line operation on a revision."""

    revision: str
    new_line_id: str
    before_line_id: str
    new_scene_id: str
    shifted_parts: int
    scene_shift: dict[str, str]
    updated_files: tuple[str, ...]
    script_sha256: str
    input_hash: str


def _ensure_pre_medical_gate(project_dir: Path, revision: Path, state: WorkflowState) -> None:
    if (revision / MEDICAL_APPROVAL_ARTIFACT).exists():
        raise ValueError(
            'Revision đã có duyệt y khoa còn hiệu lực; cần mở lại cổng y khoa '
            'trước khi chèn dòng ở đầu kịch bản.'
        )
    if state in _POST_GATE_BLOCKED_STATES:
        raise ValueError(
            f'Chỉ được chèn dòng đầu trước cổng y khoa (trạng thái hiện tại: {state.value}); '
            'cần mở lại cổng y khoa trước.'
        )
    _ = project_dir


def _extract_line_input(
    project_dir: Path,
    *,
    line: Mapping[str, Any] | ScriptLine | None,
    line_file: Path | None,
    reason: str,
) -> tuple[dict[str, Any], str]:
    if (line is None) == (line_file is None):
        raise ValueError('Cần cung cấp đúng một trong hai đầu vào: line hoặc line_file.')
    file_reason = ''
    if line_file is not None:
        raw = read_agent_yaml(line_file)
        if not isinstance(raw, Mapping):
            raise ValueError('Tệp dòng mới phải là YAML mapping.')
        if isinstance(raw.get('line'), Mapping):
            line_data = dict(raw['line'])
            file_reason = str(raw.get('reason') or '').strip()
        else:
            line_data = dict(raw)
            file_reason = str(line_data.pop('reason', '') or '').strip()
    elif isinstance(line, ScriptLine):
        line_data = line.model_dump(mode='json')
        validate_agent_text(line_data, 'line')
    else:
        assert line is not None
        if not isinstance(line, Mapping):
            raise TypeError('Dòng mới phải là mapping hoặc ScriptLine.')
        validate_agent_text(line, 'line')
        if isinstance(line.get('line'), Mapping):
            line_data = dict(line['line'])
            file_reason = str(line.get('reason') or '').strip()
        else:
            line_data = dict(line)
            file_reason = str(line_data.pop('reason', '') or '').strip()

    clean_reason = str(reason or file_reason or '').strip()
    if not clean_reason:
        pending = change_request.pending_note(project_dir)
        if pending:
            clean_reason = ' '.join(pending.split())[:240]
    if not clean_reason:
        raise ValueError('Phải ghi lý do chèn dòng (--reason) khi chưa có yêu cầu bác sĩ chờ xử lý.')
    validate_agent_text(clean_reason, 'reason')

    text = line_data.get('text')
    if not isinstance(text, str) or not text.strip():
        raise ValueError('Dòng mới cần trường text không rỗng (do agent soạn, xưởng không tự bịa).')
    purpose = str(line_data.get('purpose') or 'content').strip()
    if purpose not in _ALLOWED_PREPEND_PURPOSES:
        raise ValueError(
            f'Dòng chèn đầu bản dài chỉ nhận purpose thuộc {sorted(_ALLOWED_PREPEND_PURPOSES)} '
            f'(nhận: {purpose!r}).'
        )
    if line_data.get('clip_id') is not None:
        raise ValueError('Dòng chèn đầu bản dài không được có clip_id.')
    line_data['purpose'] = purpose
    return line_data, clean_reason


def _format_scalar(value: str, style: str | None) -> str:
    if style == "'":
        return "'" + value.replace("'", "''") + "'"
    if style == '"':
        escaped = value.replace('\\', '\\\\').replace('"', '\\"')
        return f'"{escaped}"'
    return value


def _update_yaml_scalars_in_place(
    raw_bytes: bytes,
    updates: Mapping[str, str],
    *,
    append_missing: Mapping[str, str] | None = None,
) -> bytes:
    """Replace selected top-level YAML scalar values in-place without disturbing other bytes."""
    text = raw_bytes.decode('utf-8')
    newline = '\r\n' if '\r\n' in text else '\n'
    doc = yaml.SafeLoader(text).get_single_node()
    if not isinstance(doc, yaml.MappingNode):
        raise TypeError('Part YAML phải là mapping cấp cao nhất.')

    replacements: list[tuple[int, int, str]] = []
    present_keys: set[str] = set()
    for k_node, v_node in doc.value:
        key = str(k_node.value)
        present_keys.add(key)
        if key not in updates:
            continue
        if not isinstance(v_node, yaml.ScalarNode):
            raise TypeError(f'Trường {key} trong part phải là scalar.')
        start, end = v_node.start_mark.index, v_node.end_mark.index
        replacements.append((start, end, _format_scalar(updates[key], v_node.style)))

    updated = text
    for start, end, replacement in sorted(replacements, key=lambda item: item[0], reverse=True):
        updated = updated[:start] + replacement + updated[end:]

    missing_lines = [
        f'{key}: {value}'
        for key, value in (append_missing or {}).items()
        if key not in present_keys
    ]
    if missing_lines:
        if updated and not updated.endswith(('\n', '\r')):
            updated += newline
        updated += newline.join(missing_lines) + newline

    parsed = yaml.safe_load(updated)
    if not isinstance(parsed, Mapping):
        raise TypeError('Part YAML sau cập nhật không hợp lệ.')
    return updated.encode('utf-8')


def _shift_clip_rows(
    rows: list[Any],
    fields: tuple[str, ...],
    scene_shift: Mapping[str, str],
) -> bool:
    changed = False
    for row in rows:
        if not isinstance(row, dict):
            continue
        for field in fields:
            current = row.get(field)
            if isinstance(current, str) and current in scene_shift:
                row[field] = scene_shift[current]
                changed = True
    return changed


def _dump_preserving_endings(before_bytes: bytes, data: Mapping[str, Any]) -> bytes:
    dumped = yaml.safe_dump(dict(data), allow_unicode=True, sort_keys=False).encode('utf-8')
    return scoped_review.restore_line_endings(before_bytes, dumped)


def _copy_if_file(src: Path, dst: Path) -> None:
    if src.is_file():
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)


def _commit_bytes_atomic(path: Path, data: bytes) -> None:
    """Write raw UTF-8 bytes atomically via write_text_atomic (preserves CRLF/LF)."""
    text = data.decode('utf-8')
    if '\r\n' not in text:
        write_text_atomic(path, text)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with NamedTemporaryFile(
            'wb',
            prefix=f'.{path.name}.',
            suffix='.tmp',
            dir=path.parent,
            delete=False,
        ) as stream:
            temporary_path = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        _replace_with_retry(temporary_path, path)
        temporary_path = None
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def _rollback_file_bytes(path: Path, raw: bytes | None) -> None:
    """Restore a single file to its pre-commit bytes (or unlink if newly created)."""
    if raw is None:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with NamedTemporaryFile(
            'wb',
            prefix=f'.{path.name}.rollback-',
            suffix='.tmp',
            dir=path.parent,
            delete=False,
        ) as stream:
            temporary_path = Path(stream.name)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        _replace_with_retry(temporary_path, path)
        temporary_path = None
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def _stage_revision_subset(revision: Path, staging: Path) -> None:
    """Copy only the lightweight YAML inputs/parts needed to stage and hash the prepend."""
    files_to_copy = (
        *_STORYBOARD_INPUT_FILES,
        'assets/asset-manifest.yaml',
        'storyboard/storyboard.yaml',
        storyboard_parts.METADATA,
        storyboard_parts.CHECKPOINT_FILE,
        *_CLIP_PLAN_FILES,
        SHORTS_PLAN_ARTIFACT,
        SERIES_PLAN_ARTIFACT,
        rework.PLAN,
        script_review.LOG,
        rework.STORYBOARD_PLAN,
    )
    for rel in files_to_copy:
        _copy_if_file(revision / rel, staging / rel)
    parts_src = revision / 'storyboard/parts'
    if parts_src.is_dir():
        shutil.copytree(parts_src, staging / 'storyboard/parts', dirs_exist_ok=True)


def _capture_pre_prepend_snapshot(revision: Path) -> dict[str, str]:
    no_clip_plan = revision_distribution(revision) in {SERIES_DISTRIBUTION, TIKTOK_FULL_DISTRIBUTION}
    snapshot: dict[str, str] = {}
    for relative in rework.COLLECTIONS:
        if no_clip_plan and relative == 'script/clip-plan.yaml':
            continue
        file = revision / relative
        if file.is_file():
            snapshot[relative] = file.read_bytes().decode('utf-8')
    return snapshot


def _build_updated_rework_plan(
    revision: Path,
    staging: Path,
    *,
    prepend_entry: dict[str, Any],
    clean_reason: str,
    new_line_id: str,
    before_line_id: str,
) -> dict[str, Any]:
    plan_path = staging / rework.PLAN
    if plan_path.is_file():
        plan = rework._discard_series_clip_scope(revision, read_yaml(plan_path))
        scope = {k: list(v) for k, v in (plan.get('scope') or {}).items()}
        snapshot = dict(plan.get('snapshot') or {})
        request = str(plan.get('request') or canonical_json_hash({'note': clean_reason}))
        note = str(plan.get('note') or clean_reason)
        prepend_meta = dict(plan.get('prepend') or {})
        old_suggested = str(prepend_meta.get('suggested_line_id') or '').strip()
    else:
        snapshot = _capture_pre_prepend_snapshot(revision)
        scope = {relative: [] for relative in snapshot}
        request = canonical_json_hash({'note': clean_reason})
        note = clean_reason
        plan = {}
        prepend_meta = {}
        old_suggested = ''

    # Ensure pre-prepend baseline snapshot exists for every tracked file.
    for relative, raw in _capture_pre_prepend_snapshot(revision).items():
        snapshot.setdefault(relative, raw)
        scope.setdefault(relative, [])

    script_scope = list(scope.get('script/script.yaml') or [])
    if old_suggested and old_suggested != new_line_id and old_suggested in script_scope:
        script_scope = [new_line_id if item == old_suggested else item for item in script_scope]
    if new_line_id not in script_scope:
        script_scope.insert(0, new_line_id)
    scope['script/script.yaml'] = list(dict.fromkeys(script_scope))

    if 'storyboard/storyboard.yaml' in scope:
        board_scope = list(scope['storyboard/storyboard.yaml'])
        if 'S01' not in board_scope:
            board_scope.insert(0, 'S01')
        scope['storyboard/storyboard.yaml'] = list(dict.fromkeys(board_scope))

    target_ids_map = {
        'line_ids': list(dict.fromkeys(scope.get('script/script.yaml', []))),
        'scene_ids': list(dict.fromkeys(scope.get('storyboard/storyboard.yaml', []))),
    }
    whole_script = bool(plan.get('whole_script'))
    line_ids = target_ids_map['line_ids']
    issues = [
        {
            'issue_id': 'medical-' + request[:12] + '-' + identity,
            'line': identity,
            'criterion': 'dung_yeu_cau',
            'problem': note,
            'fix': 'Sửa đúng góp ý bác sĩ; giữ nguyên mọi phần khác.',
            **({'related_lines': line_ids[1:]} if whole_script else {}),
        }
        for identity in (line_ids[:1] if whole_script else line_ids)
    ]

    prior_edits = [dict(item) for item in (plan.get('prepend_edits') or ()) if isinstance(item, Mapping)]
    updated_prepend_meta = {
        'position': 'before_first',
        'before_line_id': prepend_meta.get('before_line_id') or before_line_id,
        'before_scene_id': prepend_meta.get('before_scene_id') or (
            'S01' if 'storyboard/storyboard.yaml' in snapshot or (staging / 'storyboard/parts').is_dir() else None
        ),
        'suggested_line_id': new_line_id,
        'new_scene_id': 'S01',
    }
    updated: dict[str, Any] = {
        **plan,
        'request': request,
        'scope': scope,
        'target_ids': target_ids_map,
        'snapshot': snapshot,
        'issues': issues,
        'note': note,
        'prepend': updated_prepend_meta,
        'prepend_edits': [*prior_edits, prepend_entry],
    }
    return updated


def _maybe_append_coordinator_edit(
    staging: Path,
    *,
    old_script_hash: str,
    new_script_hash: str,
    new_line_id: str,
    clean_reason: str,
    now_iso: str,
) -> dict[str, Any] | None:
    """Append an FX.9-compatible coordinator_edits entry when a script-review-log baseline exists."""
    log_path = staging / script_review.LOG
    if not log_path.is_file():
        return None
    log = read_yaml(log_path)
    rounds = list(log.get('rounds') or [])
    if not rounds:
        return None
    latest_round = rounds[-1]
    base_round = script_review._valid_round_number(latest_round.get('round'))
    if base_round is None:
        return None

    # Carry forward any lines already declared on the same base_round for the pre-prepend script hash.
    carried: list[str] = []
    for item in log.get('coordinator_edits') or ():
        if (
            isinstance(item, Mapping)
            and script_review._valid_round_number(item.get('base_round')) == base_round
            and item.get('script_sha256') == old_script_hash
            and isinstance(item.get('lines'), list)
        ):
            for lid in item['lines']:
                if isinstance(lid, str) and lid.strip() and lid.strip() not in carried:
                    carried.append(lid.strip())
    declared_lines = list(dict.fromkeys([*carried, new_line_id]))
    entry = {
        'lines': declared_lines,
        'reason': clean_reason,
        'at': now_iso,
        'script_sha256': new_script_hash,
        'base_round': base_round,
    }
    existing_edits = list(log.get('coordinator_edits') or [])
    return {
        **log,
        'version': int(log.get('version', 1)),
        'coordinator_edits': [*existing_edits, entry],
    }


def prepend_script_line(
    project_dir: Path,
    *,
    line: Mapping[str, Any] | ScriptLine | None = None,
    line_file: Path | None = None,
    reason: str = '',
    now: datetime | None = None,
) -> PrependLineResult:
    """Atomically prepend one authored line before the first script line (pre-medical-gate only).

    Shifts ``storyboard/parts/S01..Sn.yaml`` to ``S02..Sn+1.yaml`` preserving all old bytes
    except scene ID and hash fields, creates a pending ``S01.yaml`` awaiting storyboard authoring,
    shifts scene references in clip-plan and related revision files, refreshes hashes via existing
    ``storyboard_parts`` helpers, and records a scope declaration so scoped review only flags the
    newly added line and scene.
    """
    layout = resolve_project_layout(project_dir)
    manifest = layout.manifest
    revision = layout.artifact_root
    _ensure_pre_medical_gate(project_dir, revision, manifest.state)
    line_data, clean_reason = _extract_line_input(
        project_dir, line=line, line_file=line_file, reason=reason,
    )

    with revision_lock(revision):
        # Re-read manifest/approval inside the revision lock.
        layout = resolve_project_layout(project_dir)
        manifest = layout.manifest
        revision = layout.artifact_root
        _ensure_pre_medical_gate(project_dir, revision, manifest.state)

        script_path = revision / 'script/script.yaml'
        if not script_path.is_file():
            raise ValueError('Revision chưa có script/script.yaml để chèn dòng đầu.')
        orig_script_bytes = script_path.read_bytes()
        orig_script_data = read_yaml(script_path)
        orig_script = Script.model_validate(orig_script_data)
        if not orig_script.lines:
            raise ValueError('script/script.yaml chưa có dòng nào.')
        existing_ids = [item.id for item in orig_script.lines]
        if len(set(existing_ids)) != len(existing_ids):
            raise ValueError('script/script.yaml có ID dòng trùng nhau.')

        before_line_id = existing_ids[0]
        raw_id = line_data.get('id')
        if raw_id is not None and str(raw_id).strip():
            new_line_id = str(raw_id).strip()
            if any(ch.isspace() for ch in new_line_id):
                raise ValueError(f'ID dòng mới không được chứa khoảng trắng: {new_line_id!r}')
            if new_line_id in set(existing_ids):
                raise ValueError(f'ID dòng mới bị trùng với dòng đã có: {new_line_id}')
        else:
            new_line_id = rework.next_prepend_line_id(existing_ids)

        new_line = ScriptLine.model_validate({**line_data, 'id': new_line_id})
        if new_line.claim_id is not None and (revision / 'evidence/ledger.yaml').is_file():
            ledger = read_yaml(revision / 'evidence/ledger.yaml')
            known_claims = {
                str(item.get('id'))
                for item in (ledger.get('claims') or ())
                if isinstance(item, Mapping) and item.get('id')
            }
            if new_line.claim_id not in known_claims:
                raise ValueError(f'Dòng mới tham chiếu claim_id không có trong ledger: {new_line.claim_id}')
        if new_line.explainer_layer_id is not None and (revision / 'explainer/explainer.yaml').is_file():
            explainer = read_yaml(revision / 'explainer/explainer.yaml')
            known_layers = {
                str(item.get('id'))
                for item in (explainer.get('layers') or ())
                if isinstance(item, Mapping) and item.get('id')
            }
            if new_line.explainer_layer_id not in known_layers:
                raise ValueError(
                    f'Dòng mới tham chiếu explainer_layer_id không tồn tại: {new_line.explainer_layer_id}'
                )

        old_count = len(orig_script.lines)
        scene_shift = {f'S{i:02}': f'S{i + 1:02}' for i in range(1, old_count + 1)}
        old_script_hash = canonical_json_hash(orig_script_data)
        now_iso = (now or datetime.now().astimezone()).isoformat()

        staging = Path(mkdtemp(prefix=f'.{revision.name}.prepend-', dir=revision.parent))
        try:
            _stage_revision_subset(revision, staging)

            # Migrate a 1-to-1 pre-gate monolithic storyboard into parts in staging first.
            created_metadata = False
            if not (staging / 'storyboard/parts').is_dir() and (staging / 'storyboard/storyboard.yaml').is_file():
                board = read_yaml(staging / 'storyboard/storyboard.yaml')
                scenes = board.get('scenes') if isinstance(board, Mapping) else None
                if not isinstance(scenes, list) or len(scenes) != old_count:
                    raise ValueError(
                        'Storyboard hiện có không ánh xạ 1-1 theo thứ tự với kịch bản; '
                        'không thể tự động dời cảnh.'
                    )
                storyboard_parts.migrate(staging)
                created_metadata = not (revision / storyboard_parts.METADATA).is_file()

            # Record pre-prepend ok parts so we verify every shifted part stays valid.
            pre_ok_parts: set[str] = set()
            if (staging / 'storyboard/parts').is_dir():
                pre_details = storyboard_parts.part_details(staging)
                pre_ok_parts = {sid for sid, (status, _) in pre_details.items() if status == 'ok'}

            # 1. Prepend the authored line to staged script/script.yaml.
            new_line_dump = new_line.model_dump(mode='json')
            updated_script_data = {
                **orig_script_data,
                'lines': [new_line_dump, *orig_script_data['lines']],
            }
            Script.model_validate(updated_script_data)
            new_script_bytes = _dump_preserving_endings(orig_script_bytes, updated_script_data)
            (staging / 'script/script.yaml').write_bytes(new_script_bytes)
            new_script_hash = canonical_json_hash(read_yaml(staging / 'script/script.yaml'))

            # 2. Recompute hashes using the existing canonical functions (no second implementation).
            new_hashes = storyboard_parts.script_hashes(staging)
            new_input_hash = storyboard_parts.checkpoint_input_hash(staging)

            # 3. Shift storyboard/parts/S01..Sn -> S02..Sn+1 preserving old bytes outside id/hash,
            #    and create a pending S01.yaml awaiting storyboard authoring.
            parts_dir = staging / 'storyboard/parts'
            parts_dir.mkdir(parents=True, exist_ok=True)
            first_chapter_id: str | None = None
            first_old_part = parts_dir / 'S01.yaml'
            if first_old_part.is_file():
                raw_first = read_yaml(first_old_part)
                if isinstance(raw_first.get('chapter_id'), str) and raw_first['chapter_id'].strip():
                    first_chapter_id = raw_first['chapter_id'].strip()
            shifted_parts = 0
            for idx in range(old_count, 0, -1):
                old_id = f'S{idx:02}'
                new_id = f'S{idx + 1:02}'
                old_part = parts_dir / f'{old_id}.yaml'
                if not old_part.is_file():
                    continue
                raw_part_bytes = old_part.read_bytes()
                parsed_part = read_yaml(old_part)
                updates: dict[str, str] = {
                    'id': new_id,
                    'script_sha256': new_hashes[new_id],
                }
                if 'input_hash' in parsed_part:
                    updates['input_hash'] = new_input_hash
                shifted_bytes = _update_yaml_scalars_in_place(
                    raw_part_bytes,
                    updates,
                    append_missing={'script_sha256': new_hashes[new_id]},
                )
                (parts_dir / f'{new_id}.yaml').write_bytes(shifted_bytes)
                old_part.unlink()
                shifted_parts += 1

            pending_reason = (
                'Cảnh mở đầu mới chèn (myth_quote, cần dùng MythOpener 3–5 giây và shot id duy nhất '
                'không trùng cảnh đã dời S02…).'
                if new_line.purpose == 'myth_quote'
                else 'Cảnh mở đầu mới chèn trước cảnh cũ (đã dời sang S02); '
                'cần soạn cảnh S01 với shot id duy nhất.'
            )
            pending_part: dict[str, Any] = {
                'schema_version': '1.0',
                'id': 'S01',
                'script_line_id': new_line_id,
                'narration': new_line.text,
                'start_frame': 0,
                'claim_id': new_line.claim_id,
                'source_marker': new_line.source_marker,
                **({'chapter_id': first_chapter_id} if first_chapter_id else {}),
                'status': 'pending',
                'validation_error': pending_reason,
                'script_sha256': new_hashes['S01'],
                'input_hash': new_input_hash,
                'contract_version': storyboard_parts.CONTRACT_VERSION,
            }
            write_yaml_atomic(parts_dir / 'S01.yaml', pending_part)

            # 4. Update storyboard/parts-checkpoint.yaml if present.
            updated_non_parts: dict[str, bytes] = {'script/script.yaml': new_script_bytes}
            if created_metadata and (staging / storyboard_parts.METADATA).is_file():
                updated_non_parts[storyboard_parts.METADATA] = (
                    staging / storyboard_parts.METADATA
                ).read_bytes()

            checkpoint_path = staging / storyboard_parts.CHECKPOINT_FILE
            if checkpoint_path.is_file():
                cp = read_yaml(checkpoint_path)
                verified = [
                    scene_shift.get(str(sid), str(sid))
                    for sid in (cp.get('verified_parts') or ())
                    if str(sid)
                ]
                added = [
                    scene_shift.get(str(sid), str(sid))
                    for sid in (cp.get('added_parts') or ())
                    if str(sid)
                ]
                cp_updated = {
                    **cp,
                    'version': int(cp.get('version', 1)),
                    'contract_version': storyboard_parts.CONTRACT_VERSION,
                    'input_hash': new_input_hash,
                    'verified_parts': sorted(dict.fromkeys(verified)),
                    'added_parts': sorted(dict.fromkeys(added)),
                    'consecutive_timeouts_without_progress': 0,
                }
                write_yaml_atomic(checkpoint_path, cp_updated)
                updated_non_parts[storyboard_parts.CHECKPOINT_FILE] = checkpoint_path.read_bytes()

            # Verify part status on staging: S01 pending (not ok) and all previously ok parts remain ok.
            post_details = storyboard_parts.part_details(staging)
            if post_details.get('S01', ('missing', ''))[0] == 'ok':
                raise ValueError('Lỗi nội bộ: part S01 mới chèn không được ở trạng thái ok.')
            broken_shifted = [
                f'{scene_shift[old_id]} ({post_details.get(scene_shift[old_id])})'
                for old_id in sorted(pre_ok_parts)
                if post_details.get(scene_shift[old_id], ('missing', ''))[0] != 'ok'
            ]
            if broken_shifted:
                raise ValueError(
                    'Part đã dời không còn hợp lệ sau làm mới hash: ' + ', '.join(broken_shifted)
                )

            # 5. Shift scene references in clip-plan and other revision files referencing scene IDs.
            clip_plan_hash: str | None = None
            for rel in _CLIP_PLAN_FILES:
                cp_file = staging / rel
                if not cp_file.is_file():
                    continue
                before_cp_bytes = cp_file.read_bytes()
                cp_data = read_yaml(cp_file)
                clips = cp_data.get('clips')
                if isinstance(clips, list) and _shift_clip_rows(clips, _CLIP_SCENE_FIELDS, scene_shift):
                    ClipPlan.model_validate(cp_data)
                    shifted_cp_bytes = _dump_preserving_endings(before_cp_bytes, cp_data)
                    cp_file.write_bytes(shifted_cp_bytes)
                    updated_non_parts[rel] = shifted_cp_bytes
                if rel == 'script/clip-plan.yaml':
                    clip_plan_hash = canonical_json_hash(read_yaml(cp_file))

            shorts_file = staging / SHORTS_PLAN_ARTIFACT
            if shorts_file.is_file():
                before_sp_bytes = shorts_file.read_bytes()
                sp_data = read_yaml(shorts_file)
                clips = sp_data.get('clips')
                if isinstance(clips, list) and _shift_clip_rows(clips, _SHORTS_SCENE_FIELDS, scene_shift):
                    ShortsPlan.model_validate(sp_data)
                    shifted_sp_bytes = _dump_preserving_endings(before_sp_bytes, sp_data)
                    shorts_file.write_bytes(shifted_sp_bytes)
                    updated_non_parts[SHORTS_PLAN_ARTIFACT] = shifted_sp_bytes

            series_file = staging / SERIES_PLAN_ARTIFACT
            if series_file.is_file():
                before_sr_bytes = series_file.read_bytes()
                sr_data = read_yaml(series_file)
                plan_block = sr_data.get('plan')
                clips = plan_block.get('clips') if isinstance(plan_block, dict) else None
                if isinstance(clips, list) and _shift_clip_rows(clips, _CLIP_SCENE_FIELDS, scene_shift):
                    ClipPlan.model_validate(plan_block)
                    shifted_sr_bytes = _dump_preserving_endings(before_sr_bytes, sr_data)
                    series_file.write_bytes(shifted_sr_bytes)
                    updated_non_parts[SERIES_PLAN_ARTIFACT] = shifted_sr_bytes

            # 6. Record scope declaration (FX.9-style) in scoped-medical-rework.yaml & script-review-log.yaml.
            prepend_entry: dict[str, Any] = {
                'at': now_iso,
                'reason': clean_reason,
                'new_line_id': new_line_id,
                'before_line_id': before_line_id,
                'new_scene_id': 'S01',
                'scene_shift': dict(scene_shift),
                'script_sha256': new_script_hash,
                'input_hash': new_input_hash,
                **({'clip_plan_sha256': clip_plan_hash} if clip_plan_hash else {}),
            }
            updated_plan = _build_updated_rework_plan(
                revision,
                staging,
                prepend_entry=prepend_entry,
                clean_reason=clean_reason,
                new_line_id=new_line_id,
                before_line_id=before_line_id,
            )
            write_yaml_atomic(staging / rework.PLAN, updated_plan)
            updated_non_parts[rework.PLAN] = (staging / rework.PLAN).read_bytes()

            updated_log = _maybe_append_coordinator_edit(
                staging,
                old_script_hash=old_script_hash,
                new_script_hash=new_script_hash,
                new_line_id=new_line_id,
                clean_reason=clean_reason,
                now_iso=now_iso,
            )
            if updated_log is not None:
                write_yaml_atomic(staging / script_review.LOG, updated_log)
                updated_non_parts[script_review.LOG] = (staging / script_review.LOG).read_bytes()

            # Verify scope check passes cleanly on staging before touching the real revision.
            rework._check_plan(staging, updated_plan)

            # Phase 2: Atomic commit to revision with full rollback on any mid-operation error.
            stale_to_unlink = [
                rel for rel in (_PARTS_VALIDATION, rework.STORYBOARD_PLAN) if (revision / rel).is_file()
            ]
            originals: dict[Path, bytes | None] = {}
            for rel in (*updated_non_parts, *stale_to_unlink):
                target = revision / rel
                originals[target] = target.read_bytes() if target.is_file() else None

            parts_target = revision / 'storyboard/parts'
            had_parts_dir = parts_target.is_dir()
            backup_parts = staging / '.backup-parts'
            if had_parts_dir:
                shutil.copytree(parts_target, backup_parts)

            parts_replaced = False
            try:
                for rel, payload in updated_non_parts.items():
                    _commit_bytes_atomic(revision / rel, payload)
                replace_directory_atomic(parts_dir, parts_target)
                parts_replaced = True
                for rel in stale_to_unlink:
                    (revision / rel).unlink(missing_ok=True)
            except BaseException:
                # Roll back every modified/created/deleted file so revision stays untouched.
                if parts_replaced:
                    if had_parts_dir and backup_parts.is_dir():
                        restore_tmp = Path(
                            mkdtemp(prefix='.parts.rollback-', dir=parts_target.parent)
                        )
                        shutil.copytree(backup_parts, restore_tmp, dirs_exist_ok=True)
                        _rollback_replace_directory(restore_tmp, parts_target)
                    elif parts_target.exists():
                        rmtree_long_path(parts_target)
                for target, raw_before in originals.items():
                    _rollback_file_bytes(target, raw_before)
                raise

            updated_files = tuple(sorted([*updated_non_parts, 'storyboard/parts/']))
            return PrependLineResult(
                revision=manifest.active_revision,
                new_line_id=new_line_id,
                before_line_id=before_line_id,
                new_scene_id='S01',
                shifted_parts=shifted_parts,
                scene_shift=scene_shift,
                updated_files=updated_files,
                script_sha256=new_script_hash,
                input_hash=new_input_hash,
            )
        finally:
            if staging.exists():
                rmtree_long_path(staging)
