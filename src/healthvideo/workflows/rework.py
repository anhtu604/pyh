"""Bind editable nodes and their baseline to the doctor's confirmed request."""

import re
import unicodedata
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml

from healthvideo.domain.gate_review import GateKind
from healthvideo.domain.queue import SERIES_DISTRIBUTION, TIKTOK_FULL_DISTRIBUTION
from healthvideo.storage.files import canonical_json_hash, read_yaml, write_yaml_atomic
from healthvideo.storage.project_layout import resolve_project_layout
from healthvideo.workflows import (
    change_request,
    doctor_questions,
    incidents,
    scoped_review,
)
from healthvideo.workflows.create_project_v2 import revision_distribution

PLAN = 'reviews/scoped-medical-rework.yaml'
COLLECTIONS = {'script/script.yaml': 'lines', 'storyboard/storyboard.yaml': 'scenes',
               'script/outline.yaml': 'chapters', 'script/clip-plan.yaml': 'clips',
               'assets/asset-manifest.yaml': 'assets'}
STORYBOARD_PLAN = 'reviews/storyboard-rework.yaml'
_CLIP_PLAN = 'script/clip-plan.yaml'
CLIP_SCENE_FIELDS = ('first_scene_id', 'last_scene_id', 'hook_scene_id', 'outro_scene_id')
_LINE_ID_NUM_RE = re.compile(r'^([A-Za-z][A-Za-z0-9_-]*?)(\d+)$')
_INSERT_VERB_RE = r'(?:chèn|thêm|bổ\s+sung|tạo\s+thêm|đặt\s+thêm|prepend|insert)'
_OPENING_POS_RE = (
    r'(?:đầu\s+bản\s+dài'
    r'|(?:ở\s+)?đầu\s+kịch\s+bản'
    r'|dòng\s+đầu(?:\s+tiên)?(?:\s+(?:của\s+)?(?:bản\s+dài|kịch\s+bản))?'
    r'|cảnh\s+đầu(?:\s+tiên)?(?:\s+(?:của\s+)?(?:bản\s+dài|kịch\s+bản))?'
    r'|(?:dòng|cảnh)\s+mở\s+đầu)'
)
_NON_INSERT_BEFORE_WORDS = frozenset({
    'lần', 'vòng', 'xem', 'như', 'bản', 'phần', 'bước', 'đoạn', 'câu', 'đọc',
})


def _discard_series_clip_scope(root: Path, plan: dict) -> dict:
    if revision_distribution(root) in {SERIES_DISTRIBUTION, TIKTOK_FULL_DISTRIBUTION}:
        # Older scoped requests may have captured a clip input that series / tiktok_full never use.
        for key in ('scope', 'snapshot'):
            plan.get(key, {}).pop(_CLIP_PLAN, None)
    return plan


def _storyboard_plan(root: Path) -> dict:
    path = root / STORYBOARD_PLAN
    if not path.is_file():
        return {}
    plan = read_yaml(path)
    if plan.get('script_sha256') != canonical_json_hash(read_yaml(root / 'script/script.yaml')):
        path.unlink()
        return {}
    return _discard_series_clip_scope(root, plan)


def _locate_storyboard_scenes(root: Path, board_raw: str, error_text: str) -> list[str]:
    try:
        board_data = yaml.safe_load(board_raw)
    except yaml.YAMLError:
        return []
    if not isinstance(board_data, dict) or not isinstance(board_data.get('scenes'), list):
        return []
    script_path = root / 'script/script.yaml'
    if not script_path.is_file():
        return []
    try:
        script_data = read_yaml(script_path)
    except (OSError, TypeError, ValueError, yaml.YAMLError):
        return []
    if not isinstance(script_data, dict) or not isinstance(script_data.get('lines'), list):
        return []
    lines = [line for line in script_data['lines'] if isinstance(line, dict)]
    scenes = [scene for scene in board_data['scenes'] if isinstance(scene, dict)]

    found: list[str] = []
    for line, scene in zip(lines, scenes):
        if scene.get('script_line_id') != line.get('id') or scene.get('narration') != line.get('text'):
            scene_id = str(scene.get('id') or '')
            if scene_id and scene_id not in found:
                found.append(scene_id)

    line_to_scenes: dict[str, list[str]] = {}
    for scene in scenes:
        scene_id = str(scene.get('id') or '')
        line_id = str(scene.get('script_line_id') or '')
        if scene_id and line_id:
            line_to_scenes.setdefault(line_id, []).append(scene_id)
    for line, scene in zip(lines, scenes):
        scene_id = str(scene.get('id') or '')
        line_id = str(line.get('id') or '')
        if scene_id and line_id and scene_id not in line_to_scenes.get(line_id, []):
            line_to_scenes.setdefault(line_id, []).append(scene_id)

    mentioned: list[str] = []
    for token in re.findall(r'(?<!\w)N\d+(?!\w)', error_text):
        if token not in mentioned:
            mentioned.append(token)
    for line in lines:
        line_id = str(line.get('id') or '')
        if (
            line_id
            and line_id not in mentioned
            and re.search(r'(?<!\w)' + re.escape(line_id) + r'(?!\w)', error_text)
        ):
            mentioned.append(line_id)
    for line_id in mentioned:
        for scene_id in line_to_scenes.get(line_id, []):
            if scene_id not in found:
                found.append(scene_id)
    return found


def storyboard_failure(project: Path, files: dict[str, Path], error: ValueError) -> None:
    root = resolve_project_layout(project).artifact_root
    path = root / STORYBOARD_PLAN
    previous = _storyboard_plan(root)
    snapshot, scope = {}, {}
    for relative, file in files.items():
        if file is None or not file.is_file():
            continue
        raw = file.read_bytes().decode('utf-8')
        snapshot[relative] = raw
        try:
            data = yaml.safe_load(raw)
        except yaml.YAMLError:
            data = None
        items = data.get(COLLECTIONS[relative], []) if isinstance(data, dict) else []
        identities = [str(item.get('id') or item.get('path', '')) for item in items]
        scope[relative] = [identity for identity in identities if identity and identity in str(error)]
    if 'storyboard/storyboard.yaml' in scope and not scope['storyboard/storyboard.yaml']:
        scope['storyboard/storyboard.yaml'] = _locate_storyboard_scenes(
            root, snapshot['storyboard/storyboard.yaml'], str(error)
        )
    criterion = re.sub(r'\d+(?:\.\d+)?', '#', str(error))
    issue_id = 'storyboard-' + canonical_json_hash({'scope': scope, 'criterion': criterion})[:16]
    same_issue = previous.get('issue_id') == issue_id and previous.get('scope') == scope
    write_yaml_atomic(path, {'issue_id': issue_id, 'problem': str(error),
                            'scope': scope, 'snapshot': snapshot,
                            'script_sha256': canonical_json_hash(read_yaml(root / 'script/script.yaml')),
                            'still_open_rounds': (int(previous.get('still_open_rounds', 0)) + 1
                                                  if same_issue else 1)})


def check_storyboard(project: Path, files: dict[str, Path], *, plan: dict | None = None) -> None:
    root = resolve_project_layout(project).artifact_root
    plan = _storyboard_plan(root) if plan is None else _discard_series_clip_scope(root, plan)
    if not plan:
        return
    if plan['still_open_rounds'] >= 2:
        raise incidents.validation_error("storyboard_design", "visual_review.editorial_stop",
                    incidents.Target(file=PLAN),
                    'Storyboard cần hướng dẫn: cùng issue kẹt hai vòng; chờ bác sĩ hướng dẫn.', klass='content_quality')
    _, added_scenes, scene_shift = effective_prepend_declaration(plan)
    if not scene_shift and (root / PLAN).is_file():
        med_plan = read_yaml(root / PLAN)
        if (
            isinstance(med_plan, Mapping)
            and (med_plan.get('snapshot') or {}).get('storyboard/storyboard.yaml')
            == (plan.get('snapshot') or {}).get('storyboard/storyboard.yaml')
        ):
            _, added_scenes, scene_shift = effective_prepend_declaration(med_plan)
    for relative, before in plan['snapshot'].items():
        file = files.get(relative)
        if file is None:
            raise ValueError('Repair scope violation: omitted storyboard input')
        allowed = set(plan['scope'][relative])
        if relative == 'storyboard/storyboard.yaml' and scene_shift:
            scoped_review.check_nodes(
                before.encode('utf-8'), file.read_bytes(), allowed | added_scenes,
                COLLECTIONS[relative], allow_add_remove=added_scenes or None, id_map=scene_shift,
            )
        elif relative == _CLIP_PLAN and scene_shift:
            scoped_review.check_nodes(
                before.encode('utf-8'), file.read_bytes(), allowed, COLLECTIONS[relative],
                field_shift=(CLIP_SCENE_FIELDS, scene_shift),
            )
        else:
            scoped_review.check_nodes(
                before.encode('utf-8'), file.read_bytes(), allowed, COLLECTIONS[relative],
            )


def storyboard_context(project: Path) -> str:
    root = resolve_project_layout(project).artifact_root
    plan = _storyboard_plan(root)
    if not plan:
        return ''
    if plan['still_open_rounds'] >= 2 or not any(plan['scope'].values()):
        raise ValueError('Storyboard cần hướng dẫn: lỗi lặp hai vòng hoặc chưa xác định vị trí; '
                         'cần bác sĩ chỉ rõ hướng sửa. ' + plan['problem'])
    fragments = {}
    for relative, before in plan['snapshot'].items():
        data = yaml.safe_load(before)
        fragments[relative] = [item for item in data[COLLECTIONS[relative]]
                               if str(item.get('id') or item.get('path', '')) in plan['scope'][relative]]
    return ('Chỉ sửa issue mở, giữ nguyên từng chữ ngoài phạm vi.\n'
            + yaml.safe_dump({'issue_id': plan['issue_id'], 'problem': plan['problem'],
                              'fragments': fragments}, allow_unicode=True))


_RANGE = re.compile(r'(?<![\w])([A-Z]+)(\d+)\s*[–-]\s*(?:\1)?(\d+)(?![\w])')
_EXPLICIT_LOC_TOKEN = re.compile(r'(?<![\w])(?:L|LN|N|S)\d{1,4}(?![\w])')


def _in_range(identity: str, note: str) -> bool:
    """An explicit range such as N01–N53 names every ID inside it (still explicit scope)."""
    match = re.fullmatch(r'([A-Z]+)(\d+)', identity)
    return bool(match) and any(
        prefix == match[1] and int(low) <= int(match[2]) <= int(high)
        for prefix, low, high in _RANGE.findall(note))


def revision_locations(revision_root: Path) -> dict[str, list[dict[str, str]]]:
    """Return real script line IDs and storyboard scene IDs with excerpts for gate UI & validation."""
    line_items: list[dict[str, str]] = []
    seen_lines: set[str] = set()
    script_path = revision_root / 'script/script.yaml'
    if script_path.is_file():
        try:
            script_data = read_yaml(script_path)
        except (OSError, TypeError, ValueError, yaml.YAMLError):
            script_data = {}
        if isinstance(script_data, Mapping):
            for line in script_data.get('lines') or ():
                if not isinstance(line, Mapping):
                    continue
                line_id = str(line.get('id') or '').strip()
                if not line_id or line_id in seen_lines:
                    continue
                seen_lines.add(line_id)
                excerpt = ' '.join(str(line.get('text') or '').split()).strip()[:120]
                line_items.append({'id': line_id, 'excerpt': excerpt})

    scene_items: list[dict[str, str]] = []
    seen_scenes: set[str] = set()
    board_path = revision_root / 'storyboard/storyboard.yaml'
    if board_path.is_file():
        try:
            board_data = read_yaml(board_path)
        except (OSError, TypeError, ValueError, yaml.YAMLError):
            board_data = {}
        if isinstance(board_data, Mapping):
            for scene in board_data.get('scenes') or ():
                if not isinstance(scene, Mapping):
                    continue
                scene_id = str(scene.get('id') or '').strip()
                if not scene_id or scene_id in seen_scenes:
                    continue
                seen_scenes.add(scene_id)
                raw_excerpt = scene.get('narration') or scene.get('on_screen_text') or ''
                excerpt = ' '.join(str(raw_excerpt).split()).strip()[:120]
                scene_items.append({'id': scene_id, 'excerpt': excerpt})

    return {'line_ids': line_items, 'scene_ids': scene_items}


def _normalize_id_list(values: Sequence[str] | None, label: str) -> list[str]:
    if values is None:
        return []
    if isinstance(values, (str, bytes)) or not isinstance(values, Sequence):
        raise TypeError(f'{label} phải là danh sách ID.')
    out: list[str] = []
    for raw in values:
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError(f'{label} chứa ID không hợp lệ.')
        ident = raw.strip()
        if ident not in out:
            out.append(ident)
    return out


def validate_gate_feedback_locations(
    revision_root: Path,
    *,
    gate: str | GateKind,
    reason: str = '',
    line_ids: Sequence[str] | None = None,
    scene_ids: Sequence[str] | None = None,
    require_location: bool = False,
) -> dict[str, list[str]]:
    """Verify every referenced line/scene ID exists in the revision before recording a rejection."""
    _ = gate
    locs = revision_locations(revision_root)
    valid_lines = [item['id'] for item in locs['line_ids']]
    valid_scenes = [item['id'] for item in locs['scene_ids']]
    valid_line_set = set(valid_lines)
    valid_scene_set = set(valid_scenes)

    explicit_lines = _normalize_id_list(line_ids, 'line_ids')
    explicit_scenes = _normalize_id_list(scene_ids, 'scene_ids')

    for ident in explicit_lines:
        if ident not in valid_line_set:
            raise ValueError(f'ID dòng không tồn tại trong kịch bản: {ident}')
    for ident in explicit_scenes:
        if ident not in valid_scene_set:
            raise ValueError(f'ID cảnh không tồn tại trong storyboard: {ident}')

    matched_lines = list(explicit_lines)
    matched_scenes = list(explicit_scenes)

    text = str(reason or '')
    for prefix, low_s, high_s in _RANGE.findall(text):
        width = max(len(low_s), len(high_s))
        low_id = f'{prefix}{low_s}'
        high_id = f'{prefix}{high_s}'
        if prefix == 'S':
            for endpoint in (low_id, high_id):
                if endpoint not in valid_scene_set and endpoint not in valid_line_set:
                    raise ValueError(f'ID cảnh không tồn tại trong storyboard: {endpoint}')
        elif prefix in {'L', 'LN', 'N'}:
            for endpoint in (low_id, high_id):
                if endpoint not in valid_line_set and endpoint not in valid_scene_set:
                    raise ValueError(f'ID dòng không tồn tại trong kịch bản: {endpoint}')
        low, high = int(low_s), int(high_s)
        for ident in valid_lines:
            m = re.fullmatch(r'([A-Z]+)(\d+)', ident)
            if m and m[1] == prefix and low <= int(m[2]) <= high and ident not in matched_lines:
                matched_lines.append(ident)
        for ident in valid_scenes:
            m = re.fullmatch(r'([A-Z]+)(\d+)', ident)
            if m and m[1] == prefix and low <= int(m[2]) <= high and ident not in matched_scenes:
                matched_scenes.append(ident)
        _ = width

    for token in _EXPLICIT_LOC_TOKEN.findall(text):
        if token in valid_line_set:
            if token not in matched_lines:
                matched_lines.append(token)
        elif token in valid_scene_set:
            if token not in matched_scenes:
                matched_scenes.append(token)
        elif token.startswith('S'):
            raise ValueError(f'ID cảnh không tồn tại trong storyboard: {token}')
        else:
            raise ValueError(f'ID dòng không tồn tại trong kịch bản: {token}')

    for ident in valid_lines:
        if ident not in matched_lines and re.search(r'(?<![\w])' + re.escape(ident) + r'(?![\w])', text):
            matched_lines.append(ident)
    for ident in valid_scenes:
        if ident not in matched_scenes and re.search(r'(?<![\w])' + re.escape(ident) + r'(?![\w])', text):
            matched_scenes.append(ident)

    if require_location and not matched_lines and not matched_scenes:
        raise ValueError('Góp ý cổng cần ghi hoặc chọn ít nhất 1 ID dòng/cảnh có thật trong revision.')

    return {'line_ids': matched_lines, 'scene_ids': matched_scenes}


def attach_locations_to_reason(
    reason: str,
    line_ids: Sequence[str] = (),
    scene_ids: Sequence[str] = (),
) -> str:
    """Prepend selected location IDs when absent from free text so rework can scope them."""
    text = str(reason or '').strip()
    missing = [
        ident for ident in [*(line_ids or ()), *(scene_ids or ())]
        if ident and not re.search(r'(?<![\w])' + re.escape(ident) + r'(?![\w])', text)
    ]
    if not missing:
        return text
    prefix = ', '.join(missing)
    return f'{prefix}: {text}' if text else prefix


def _workspace_root_and_slug(project: Path) -> tuple[Path, str]:
    layout = resolve_project_layout(project)
    pdir = layout.project_dir
    root = pdir.parent.parent if pdir.parent.name == 'projects' else pdir.parent
    raw_slug = pdir.name.strip() or str(layout.manifest.slug or 'project').strip()
    slug = raw_slug if re.fullmatch(r'^[a-z0-9-]+$', raw_slug) else re.sub(r'[^a-z0-9-]+', '-', raw_slug.lower()).strip('-') or 'project'
    return root, slug


def _legacy_location_incident(project: Path, note: str, request_hash: str) -> incidents.Incident:
    layout = resolve_project_layout(project)
    return incidents.Incident(
        revision=layout.manifest.active_revision,
        station='revise_medical',
        code='medical_feedback.missing_location',
        target=incidents.Target(file='reviews/medical'),
        input_hash=request_hash,
        klass='doctor_decision',
        message=note,
    )


def _clarified_note_from_history(root: Path, slug: str, incident_key: str) -> tuple[str | None, str | None]:
    for entry in reversed(doctor_questions.history(root, slug)):
        if entry.get('incident_key') == incident_key and entry.get('status') == 'answered':
            ans = entry.get('answer') or {}
            text = str(ans.get('text') or '').strip()
            if text:
                return text, str(entry.get('id') or '')
    return None, None


def request_legacy_location_clarification(project: Path, note: str) -> dict[str, Any]:
    """Ask the doctor ONCE (Q6 dedup via incidents.py) to clarify a legacy rejection missing IDs."""
    root, slug = _workspace_root_and_slug(project)
    layout = resolve_project_layout(project)
    request_hash = canonical_json_hash({'note': note})
    incident = _legacy_location_incident(project, note, request_hash)
    incident = incidents.Incident(incident.revision, incident.station, 'feedback_clarification',
                                  incident.target, incident.input_hash, incident.klass, incident.message)
    locs = revision_locations(layout.artifact_root)
    available = [item['id'] for item in locs['line_ids'][:8]] + [item['id'] for item in locs['scene_ids'][:6]]
    hint = ', '.join(available) if available else 'chưa có ID'
    return doctor_questions.ask(
        root,
        slug,
        station='revise_medical',
        kind='feedback_clarification',
        question=(
            'Góp ý y khoa trước đây chưa nêu rõ ID dòng hoặc cảnh cần sửa nên xưởng chưa thể định phạm vi. '
            f'Vui lòng nhập ID cần sửa (ví dụ: {hint}).'
        ),
        context=[
            {'code': 'legacy_rejection', 'location': 'reviews/medical', 'summary': note},
            {'code': 'available_ids', 'location': layout.manifest.active_revision, 'summary': hint},
        ],
        options=[
            {
                'id': 'specify_lines',
                'label': 'Bổ sung ID dòng/cảnh cần sửa',
                'detail': 'Nhập ID dòng (Lxx) hoặc cảnh (Sxx) vào ô trả lời bên dưới.',
            },
            {
                'id': 'quote_feedback_target',
                'label': 'Trích đoạn cần sửa',
                'detail': 'Dán nguyên lời đọc hoặc dòng chữ trên màn hình cần sửa.',
            },
        ],
        allow_free_text=True,
        incident=incident,
    )


def _scan_scope(root: Path, effective_note: str, *, whole_script: bool = False
                ) -> tuple[dict[str, list[str]], dict[str, str]]:
    scope: dict[str, list[str]] = {}
    snapshot: dict[str, str] = {}
    no_clip_plan = revision_distribution(root) in {SERIES_DISTRIBUTION, TIKTOK_FULL_DISTRIBUTION}
    for relative, collection in COLLECTIONS.items():
        if no_clip_plan and relative == _CLIP_PLAN:
            continue
        file = root / relative
        if not file.is_file():
            continue
        snapshot[relative] = file.read_bytes().decode('utf-8')
        items = read_yaml(file).get(collection, [])
        identities = [str(item.get('id') or item.get('path', '')) for item in items]
        if whole_script:
            scope[relative] = [identity for identity in identities if identity] if relative in {
                'script/script.yaml', 'script/outline.yaml',
            } else []
            continue
        scope[relative] = [identity for identity in identities if identity and (re.search(
            r'(?<![\w])' + re.escape(identity) + r'(?![\w])', effective_note) or _in_range(identity, effective_note))]
    return scope, snapshot


def _infer_feedback_scope(note: str, snapshot: dict[str, str]) -> list[str]:
    def words(text: str) -> list[str]:
        return re.findall(r'[^\W_]+', unicodedata.normalize('NFC', text).casefold())

    def phrase(text: str) -> str:
        return ' '.join(words(text))

    lines = yaml.safe_load(snapshot.get('script/script.yaml', '{}')).get('lines', [])
    scenes = yaml.safe_load(snapshot.get('storyboard/storyboard.yaml', '{}')).get('scenes', [])
    mentioned = set(words(note))
    locations = [item['id'] for item in [*lines, *scenes] if item['id'].casefold() in mentioned]
    if locations:
        return locations
    claim_targets = {line['id'] for line in lines if mentioned.intersection(
        str(claim).casefold() for claim in [line.get('claim_id'), *(line.get('claim_ids') or [])] if claim
    )}
    if claim_targets:
        return [line['id'] for line in lines if line['id'] in claim_targets]

    # Match complete excerpts or a unique phrase of at least five consecutive words.
    # Lines and their scenes share an identity for this comparison.
    candidates = [(line['id'], phrase(line.get('text') or '')) for line in lines]
    candidates.extend((scene.get('script_line_id') or scene['id'], phrase(str(scene.get('narration') or '')))
                      for scene in scenes)
    candidates.extend((scene['id'], phrase(str(scene.get(key) or '')))
                      for scene in scenes for key in ('on_screen_text', 'title'))
    quotes = [phrase(quote) for quote in re.findall(r'["“«]([^"”»]+)["”»]', note)]
    if quotes:
        matches = {ident for ident, text in candidates for quote in quotes
                   if len(quote.split()) >= 2 and f' {quote} ' in f' {text} '}
        if len(matches) == 1:
            return sorted(matches)
    note_words = words(note)
    tokens = set(words(note))
    note_text = f' {phrase(note)} '
    matches = {ident for ident, excerpt in candidates
               if excerpt and len(excerpt.split()) >= 3 and f' {excerpt} ' in note_text}
    if len(matches) == 1:
        return sorted(matches)
    if matches or len(tokens) < 5:
        return []
    for start in range(len(note_words) - 4):
        excerpt = ' '.join(note_words[start:start + 5])
        matches.update(ident for ident, text in candidates if f' {excerpt} ' in f' {text} ')
    return sorted(matches) if len(matches) == 1 else []


def next_prepend_line_id(existing_ids: Sequence[str]) -> str:
    """Return a clean unique ID for a line inserted before the first existing line."""
    clean = [str(item).strip() for item in existing_ids if str(item or '').strip()]
    existing = set(clean)
    if clean:
        match = _LINE_ID_NUM_RE.fullmatch(clean[0])
        if match:
            prefix, num_str = match.groups()
            num = int(num_str)
            if num >= 1:
                candidate = f'{prefix}{num - 1:0{len(num_str)}d}'
                if candidate not in existing:
                    return candidate
            width = max(2, len(num_str))
            for idx in range(26):
                candidate = f'{prefix}{0:0{width}d}{chr(ord("A") + idx)}'
                if candidate not in existing:
                    return candidate
    for idx in range(1, 1000):
        candidate = f'P{idx:02d}'
        if candidate not in existing:
            return candidate
    raise ValueError('Không thể tạo ID duy nhất cho dòng chèn đầu.')


def _first_revision_anchors(snapshot: Mapping[str, str]) -> tuple[str | None, str | None, list[str]]:
    """Return (first_long_line_id, first_long_scene_id, all_line_ids) from snapshot YAMLs."""
    all_line_ids: list[str] = []
    first_line_id: str | None = None
    first_any_line: str | None = None
    script_raw = snapshot.get('script/script.yaml')
    if script_raw:
        try:
            script_data = yaml.safe_load(script_raw)
        except yaml.YAMLError:
            script_data = None
        if isinstance(script_data, Mapping):
            for line in script_data.get('lines') or ():
                if not isinstance(line, Mapping):
                    continue
                lid = str(line.get('id') or '').strip()
                if not lid:
                    continue
                all_line_ids.append(lid)
                if first_any_line is None:
                    first_any_line = lid
                if first_line_id is None and line.get('purpose') not in {'clip_hook', 'clip_outro'}:
                    first_line_id = lid
    first_line_id = first_line_id or first_any_line

    first_scene_id: str | None = None
    first_any_scene: str | None = None
    board_raw = snapshot.get('storyboard/storyboard.yaml')
    if board_raw:
        try:
            board_data = yaml.safe_load(board_raw)
        except yaml.YAMLError:
            board_data = None
        if isinstance(board_data, Mapping):
            for scene in board_data.get('scenes') or ():
                if not isinstance(scene, Mapping):
                    continue
                sid = str(scene.get('id') or '').strip()
                if not sid:
                    continue
                if first_any_scene is None:
                    first_any_scene = sid
                if first_scene_id is None and not scene.get('clip_only'):
                    first_scene_id = sid
    first_scene_id = first_scene_id or first_any_scene
    return first_line_id, first_scene_id, all_line_ids


def _has_bare_before_anchor(text: str, anchor_pattern: str) -> bool:
    for match in re.finditer(rf'(?<![\w])trước\s+{anchor_pattern}', text, re.IGNORECASE):
        before_text = text[:match.start()].rstrip()
        prev_match = re.search(r'([^\W\d_]+)$', before_text)
        prev_word = prev_match.group(1).casefold() if prev_match else ''
        if prev_word in _NON_INSERT_BEFORE_WORDS:
            continue
        return True
    return False


def detect_prepend_request(
    note: str,
    snapshot: Mapping[str, str] | None = None,
) -> dict[str, Any] | None:
    """Detect an unambiguous request to insert a line/scene before the first line."""
    text = unicodedata.normalize('NFC', str(note or '')).strip()
    if not text:
        return None
    first_line_id, first_scene_id, all_line_ids = _first_revision_anchors(snapshot or {})
    if not first_line_id:
        return None

    anchor_parts = [
        r'dòng\s+đầu(?:\s+tiên)?',
        r'cảnh\s+đầu(?:\s+tiên)?',
        r'first\s+(?:line|scene)',
        re.escape(first_line_id),
    ]
    if first_scene_id:
        anchor_parts.append(re.escape(first_scene_id))
    anchor_re = '(?:' + '|'.join(anchor_parts) + r')(?![\w])'

    matched = bool(
        re.search(rf'\b(?:insert[_\s]+before|prepend(?:\s+before)?)\s+{anchor_re}', text, re.IGNORECASE)
        or re.search(
            rf'\b{_INSERT_VERB_RE}[^.\n;]{{0,80}}?(?:\btrước\s+{anchor_re}|\bbefore\s+{anchor_re})',
            text,
            re.IGNORECASE,
        )
        or _has_bare_before_anchor(text, anchor_re)
        or re.search(rf'\b{_INSERT_VERB_RE}[^.\n;]{{0,80}}?{_OPENING_POS_RE}', text, re.IGNORECASE)
        or re.search(
            rf'(?:đầu\s+bản\s+dài|(?:ở\s+)?đầu\s+kịch\s+bản)[^.\n;]{{0,40}}?\b{_INSERT_VERB_RE}\b',
            text,
            re.IGNORECASE,
        )
    )
    if not matched:
        for clause in re.split(r'[.\n;]+', text):
            if (
                re.search(rf'\b{_INSERT_VERB_RE}\b', clause, re.IGNORECASE)
                and re.search(r'(?:ở\s+)?đầu\s+(?:video|bài)(?![\w])', clause, re.IGNORECASE)
                and re.search(r'\b(?:dòng|cảnh|myth_quote|mythopener|mở\s+đầu)\b', clause, re.IGNORECASE)
            ):
                matched = True
                break
    if not matched:
        return None

    return {
        'position': 'before_first',
        'before_line_id': first_line_id,
        'before_scene_id': first_scene_id,
        'suggested_line_id': next_prepend_line_id(all_line_ids),
        'new_scene_id': 'S01',
    }


def _mentioned_only_as_prepend_anchor(note: str, ident: str) -> bool:
    """Return True when every mention of ``ident`` only anchors a prepend/keep clause."""
    token_re = re.compile(r'(?<![\w])' + re.escape(ident) + r'(?![\w])')
    if not token_re.search(note):
        return False
    # Strip explicit prepend-before or keep-unchanged references to `ident` (e.g. "trước N01/S01", "giữ nguyên N01").
    cleaned = re.sub(
        r'(?:trước|before|insert[_\s]+before|prepend(?:\s+before)?|giữ\s+nguyên(?:\s+(?:dòng|cảnh))?)'
        r'\s+(?:[A-Za-z0-9_-]+\s*/\s*)?' + re.escape(ident) + r'(?![\w])',
        '',
        note,
        flags=re.IGNORECASE,
    )
    return not token_re.search(cleaned)


def effective_prepend_declaration(plan: Mapping[str, Any]) -> tuple[set[str], set[str], dict[str, str]]:
    """Compose recorded prepend declarations into (added_lines, added_scenes, scene_shift)."""
    raw_edits = plan.get('prepend_edits')
    if not isinstance(raw_edits, list) or not raw_edits:
        return set(), set(), {}
    added_lines: set[str] = set()
    added_scenes: set[str] = set()
    scene_shift: dict[str, str] = {}
    for item in raw_edits:
        if not isinstance(item, Mapping):
            continue
        new_line = str(item.get('new_line_id') or '').strip()
        if new_line:
            added_lines.add(new_line)
        raw_shift = item.get('scene_shift')
        step_shift = (
            {str(k): str(v) for k, v in raw_shift.items() if str(k) and str(v)}
            if isinstance(raw_shift, Mapping)
            else {}
        )
        if step_shift:
            if not scene_shift:
                scene_shift = dict(step_shift)
            else:
                scene_shift = {orig: step_shift.get(curr, curr) for orig, curr in scene_shift.items()}
            added_scenes = {step_shift.get(sid, sid) for sid in added_scenes}
        new_scene = str(item.get('new_scene_id') or 'S01').strip()
        if new_scene:
            added_scenes.add(new_scene)
    return added_lines, added_scenes, scene_shift


def prepare(project: Path, note: str, *, persist: bool = True) -> dict:
    layout = resolve_project_layout(project)
    root = layout.artifact_root
    path = root / PLAN
    request = canonical_json_hash({'note': note})
    whole_script = change_request.whole_script_requested(project, note)
    ws_root, slug = _workspace_root_and_slug(project)
    incident = _legacy_location_incident(project, note, request)
    clarified_text, clarified_qid = _clarified_note_from_history(ws_root, slug, incident.key())
    if not clarified_qid:
        new_incident = incidents.Incident(incident.revision, incident.station, 'feedback_clarification',
                                          incident.target, incident.input_hash, incident.klass)
        clarified_text, clarified_qid = _clarified_note_from_history(ws_root, slug, new_incident.key())

    if path.is_file():
        existing = _discard_series_clip_scope(root, read_yaml(path))
        if existing.get('request') == request and bool(existing.get('whole_script')) == whole_script and (
            any((existing.get('scope') or {}).values()) or bool(existing.get('prepend_edits'))
        ):
            if 'target_ids' not in existing:
                scope_map = existing.get('scope') or {}
                existing = {
                    **existing,
                    'target_ids': {
                        'line_ids': list(dict.fromkeys(scope_map.get('script/script.yaml', []))),
                        'scene_ids': list(dict.fromkeys(scope_map.get('storyboard/storyboard.yaml', []))),
                    },
                }
            return existing

    scope, snapshot = _scan_scope(root, note, whole_script=whole_script)
    effective_note = note
    used_clarification = None
    prepend_info = None if whole_script else detect_prepend_request(effective_note, snapshot)
    if prepend_info is None and not any(scope.values()) and (inferred := _infer_feedback_scope(note, snapshot)):
        effective_note = attach_locations_to_reason(note, inferred)
        scope, snapshot = _scan_scope(root, effective_note)
    if prepend_info is None and not any(scope.values()) and clarified_text:
        effective_note = f'{note}\n[Bác sĩ bổ sung vị trí ({clarified_qid})]: {clarified_text}'
        scope, snapshot = _scan_scope(root, effective_note)
        prepend_info = None if whole_script else detect_prepend_request(clarified_text, snapshot)
        if prepend_info is None and not any(scope.values()) and (inferred := _infer_feedback_scope(clarified_text, snapshot)):
            effective_note = attach_locations_to_reason(effective_note, inferred)
            scope, snapshot = _scan_scope(root, effective_note)
        if any(scope.values()) or prepend_info is not None:
            used_clarification = clarified_qid

    if prepend_info is not None:
        before_line_id = prepend_info['before_line_id']
        before_scene_id = prepend_info.get('before_scene_id')
        suggested_line_id = prepend_info['suggested_line_id']
        new_scene_id = prepend_info['new_scene_id']
        if 'script/script.yaml' in scope:
            script_scope = list(scope['script/script.yaml'])
            if before_line_id in script_scope and _mentioned_only_as_prepend_anchor(effective_note, before_line_id):
                script_scope.remove(before_line_id)
            if suggested_line_id not in script_scope:
                script_scope.insert(0, suggested_line_id)
            scope['script/script.yaml'] = script_scope
        if 'storyboard/storyboard.yaml' in scope:
            board_scope = list(scope['storyboard/storyboard.yaml'])
            if before_scene_id and before_scene_id in board_scope and _mentioned_only_as_prepend_anchor(
                effective_note, before_scene_id
            ):
                board_scope.remove(before_scene_id)
            if new_scene_id not in board_scope:
                board_scope.insert(0, new_scene_id)
            scope['storyboard/storyboard.yaml'] = board_scope

    target_ids_map = {
        'line_ids': list(dict.fromkeys(scope.get('script/script.yaml', []))),
        'scene_ids': list(dict.fromkeys(scope.get('storyboard/storyboard.yaml', []))),
    }
    line_ids = target_ids_map['line_ids']
    issues = [{'issue_id': 'medical-' + request[:12] + '-' + identity,
               'line': identity, 'criterion': 'dung_yeu_cau', 'problem': effective_note,
               'fix': 'Sửa đúng góp ý bác sĩ; giữ nguyên mọi phần khác.',
               **({'related_lines': line_ids[1:]} if whole_script else {})}
              for identity in (line_ids[:1] if whole_script else line_ids)]
    plan: dict[str, Any] = {
        'request': request,
        'scope': scope,
        'target_ids': target_ids_map,
        'snapshot': snapshot,
        'issues': issues,
        'note': effective_note,
        **({'prepend': prepend_info} if prepend_info else {}),
        **({'whole_script': True} if whole_script else {}),
        **({'legacy_note': note, 'clarified_by_question': used_clarification} if used_clarification else {}),
    }
    if persist:
        write_yaml_atomic(path, plan)
    return plan


def target_ids(project: Path, note: str) -> dict[str, list[str]]:
    """Return structured line_ids and scene_ids targeted by a rework note."""
    plan = prepare(project, note)
    targets = plan.get('target_ids') or {}
    return {
        'line_ids': list(targets.get('line_ids') or ()),
        'scene_ids': list(targets.get('scene_ids') or ()),
    }


def context(project: Path, note: str) -> str:
    plan = prepare(project, note)
    if not any(plan['scope'].values()) and not plan.get('prepend'):
        request_legacy_location_clarification(project, note)
        raise incidents.validation_error("revise_medical", "medical_revision.missing_location",
                    incidents.Target(file='script/script.yaml'),
                    'Góp ý y khoa chưa có vị trí: cần bác sĩ chỉ rõ ID dòng/cảnh cần sửa.', klass='doctor_decision')
    scope = '\n'.join(
        f'- `{relative}`: {", ".join(identities)}'
        for relative, identities in plan['scope'].items() if identities
    )
    if plan.get('whole_script'):
        instruction = 'Bác sĩ đã xác nhận sắp lại toàn bộ kịch bản, gồm cả hook và outro của clip.'
    elif prepend := plan.get('prepend'):
        instruction = (
            f'Chèn 1 dòng mới trước dòng đầu `{prepend["before_line_id"]}` '
            f'(mã dòng mới dự kiến `{prepend["suggested_line_id"]}`, cảnh mới `{prepend["new_scene_id"]}`); '
            'giữ nguyên mọi dòng và cảnh cũ. '
            'Soạn nội dung dòng mới (không bịa) vào tệp YAML UTF-8 rồi chạy '
            f'`healthvideo step prepend-line {project} --file <tệp-dòng.yaml> --reason "<lý do>"` '
            'để dời part, cập nhật clip-plan/hash và ghi nhận phạm vi sửa.'
        )
    else:
        instruction = 'Giữ nguyên từng chữ ngoài các ID được giao.'
    return (
        f'{plan["note"]}\n\n{instruction}\n'
        f'target_ids theo file:\n{scope}\n'
        'Đọc nguyên văn các dòng cần sửa từ file hiện hành. '
        f'Phạm vi và bản chụp đối chiếu nằm ở `{PLAN}` trong revision, chỉ đọc.'
    )


def _diff_plan(root: Path, plan: Mapping[str, Any]) -> dict[str, dict[str, list[str]]]:
    _, _, scene_shift = effective_prepend_declaration(plan)
    diffs: dict[str, dict[str, list[str]]] = {}
    for relative, before in (plan.get('snapshot') or {}).items():
        after = (root / relative).read_bytes()
        before_bytes = before.encode('utf-8')
        if relative == 'storyboard/storyboard.yaml' and scene_shift:
            diffs[relative] = scoped_review.diff_nodes(
                before_bytes, after, COLLECTIONS[relative], id_map=scene_shift,
            )
        elif relative == _CLIP_PLAN and scene_shift:
            diffs[relative] = scoped_review.diff_nodes(
                before_bytes, after, COLLECTIONS[relative],
                field_shift=(CLIP_SCENE_FIELDS, scene_shift),
            )
        else:
            diffs[relative] = scoped_review.diff_nodes(before_bytes, after, COLLECTIONS[relative])
    return diffs


def _check_plan(root: Path, plan: Mapping[str, Any]) -> None:
    added_lines, added_scenes, scene_shift = effective_prepend_declaration(plan)
    for relative, before in (plan.get('snapshot') or {}).items():
        after = (root / relative).read_bytes()
        before_bytes = before.encode('utf-8')
        allowed = set((plan.get('scope') or {}).get(relative) or ())
        if relative == 'script/script.yaml':
            scoped_review.check_nodes(
                before_bytes, after, allowed | added_lines, COLLECTIONS[relative],
                allow_add_remove=added_lines or None,
            )
        elif relative == 'storyboard/storyboard.yaml' and scene_shift:
            scoped_review.check_nodes(
                before_bytes, after, allowed | added_scenes, COLLECTIONS[relative],
                allow_add_remove=added_scenes or None, id_map=scene_shift,
            )
        elif relative == _CLIP_PLAN and scene_shift:
            scoped_review.check_nodes(
                before_bytes, after, allowed, COLLECTIONS[relative],
                field_shift=(CLIP_SCENE_FIELDS, scene_shift),
            )
        else:
            scoped_review.check_nodes(before_bytes, after, allowed, COLLECTIONS[relative])


def scope_diff(project: Path) -> dict[str, dict[str, list[str]]]:
    """Return effective scope diffs per file, treating declared shifted scenes as unchanged."""
    root = resolve_project_layout(project).artifact_root
    plan = _discard_series_clip_scope(root, read_yaml(root / PLAN))
    return _diff_plan(root, plan)


def check(project: Path) -> None:
    root = resolve_project_layout(project).artifact_root
    plan = _discard_series_clip_scope(root, read_yaml(root / PLAN))
    _check_plan(root, plan)
