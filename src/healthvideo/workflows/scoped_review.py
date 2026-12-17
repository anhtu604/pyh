"""Shared incremental-review protocol; no gate, score threshold or timing changes."""

import re
from collections.abc import Mapping
from copy import deepcopy
from difflib import SequenceMatcher, unified_diff
from hashlib import sha256

import yaml
from pydantic import BaseModel, ConfigDict, Field

from healthvideo.storage.files import validate_agent_text

_LINE_ENDING = re.compile(rb'\r\n|\r|\n')


def restore_line_endings(before: bytes, edited: bytes) -> bytes:
    """Restore a uniform original newline convention without changing line contents."""
    if before == edited:
        return edited
    endings = set(_LINE_ENDING.findall(before))
    if len(endings) != 1:
        return edited
    ending = endings.pop()
    return _LINE_ENDING.sub(lambda _: ending, edited)


def normalize_issue_statuses(value: object) -> object:
    """Accept an unambiguous agent row list; leave legacy mappings to Pydantic."""
    if not isinstance(value, list):
        return value
    statuses: dict[str, str] = {}
    for item in value:
        if (not isinstance(item, dict) or 'status' not in item
                or not ({'issue_id', 'id'} & item.keys())
                or item.keys() - {'issue_id', 'id', 'status'}):
            raise ValueError('issue_statuses rows require issue_id (or id) and status only')
        if 'issue_id' in item and 'id' in item and item['issue_id'] != item['id']:
            raise ValueError('issue_statuses row has conflicting issue_id and id')
        issue_id = item['issue_id'] if 'issue_id' in item else item['id']
        status = item['status']
        if not isinstance(issue_id, str) or not issue_id.strip():
            raise ValueError('issue_statuses issue_id must be a nonempty string')
        if not isinstance(status, str) or status not in {'resolved', 'still_open'}:
            raise ValueError('issue_statuses status must be resolved or still_open')
        if issue_id in statuses and statuses[issue_id] != status:
            raise ValueError(f'issue_statuses has conflicting statuses for {issue_id}')
        statuses[issue_id] = status
    return statuses


class EditScope(BaseModel):
    model_config = ConfigDict(extra='forbid')
    path: str
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)


def check_edits(before: dict[str, bytes], after: dict[str, bytes], scopes: list[dict]) -> None:
    """Only explicit original line ranges may change; creation/deletion is forbidden."""
    if before.keys() != after.keys():
        raise ValueError('Repair scope violation: file creation/deletion')
    for path, raw in before.items():
        if raw == after[path]:
            continue
        allowed = [s for s in scopes if s['path'] == path]
        old, new = raw.splitlines(keepends=True), after[path].splitlines(keepends=True)
        for tag, start, end, _, _ in SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
            if tag == 'equal':
                continue
            if not any(s['start_line'] - 1 <= start and end <= s['end_line']
                       and start < s['end_line'] for s in allowed):
                raise ValueError(f'Repair scope violation: {path}:{start + 1}-{end}')


def identify(item: dict, location: str) -> dict:
    item = dict(item)
    item['issue_id'] = item.get('issue_id') or 'I-' + sha256(
        f"{item[location]}:{item['criterion']}".encode()).hexdigest()[:16]
    return item


def reconcile(
    previous: dict | None, report: dict, location: str, *, closed: list[dict] | None = None,
    scope: set[str] | None = None,
) -> dict:
    """Freeze accepted work and trace unsolicited issues without failing the review."""
    report = deepcopy(report)
    report['issues'] = [identify(item, location) for item in report.get('issues', [])]
    closed_by_id = {row['issue']['issue_id']: row for row in closed or []}
    if closed_by_id:
        kept = []
        for item in report['issues']:
            closure = closed_by_id.get(item['issue_id'])
            if closure and not item.get('blocking_safety'):
                report.setdefault('dropped_issues', []).append({'issue': item, 'reason': closure['reason']})
            else:
                kept.append(item)
        report['issues'] = kept
    ids = [item['issue_id'] for item in report['issues']]
    if len(ids) != len(set(ids)):
        raise ValueError('Duplicate issue_id')
    if not previous:
        report['issue_statuses'] = {**dict.fromkeys(closed_by_id, 'resolved'),
                                    **dict.fromkeys(ids, 'still_open')}
        return report
    old = [identify(item, location) for item in previous.get('issues', [])]
    by_id = {item['issue_id']: item for item in old}
    active = {item['criterion'] for item in old} | {row['issue']['criterion'] for row in closed_by_id.values()}
    kept = []
    for item in report['issues']:
        prior = by_id.get(item['issue_id'])
        safety = bool(item.get('blocking_safety') or (prior or {}).get('blocking_safety'))
        scoped_issue = scope is not None and {item[location], *item.get('related_lines', [])} <= scope
        if prior is None and not item.get('blocking_safety') and not scoped_issue:
            report.setdefault('dropped_issues', []).append({
                'issue': item, 'reason': 'New issue outside previously open issues'})
            continue
        if prior is not None and (
            (item[location], item['criterion']) != (prior[location], prior['criterion'])
            or any(item.get(key, []) != prior.get(key, []) for key in ('related_lines', 'edits'))
        ):
            report.setdefault('dropped_issues', []).append({
                'issue': item, 'reason': 'Changed location, criterion or repair scope; kept previous issue'})
            item = deepcopy(prior)
        if safety:
            item['blocking_safety'] = True
        if item.get('blocking_safety') or scoped_issue:
            active.add(item['criterion'])
        kept.append(item)
    report['issues'] = kept
    ids = [item['issue_id'] for item in kept]
    for criterion, score in previous['scores'].items():
        if criterion not in active:
            report['scores'][criterion] = score
    affected = {str(item[location]).split('@')[0] for item in old}
    affected.update(line for item in old for line in item.get('related_lines', []))
    affected.update(scope or ())
    for decision in previous.get('decisions', []):
        if str(decision['where']).split('@')[0] in affected:
            continue
        report['decisions'] = [item for item in report.get('decisions', [])
                               if item['id'] != decision['id']]
        report['decisions'].append(deepcopy(decision))
    statuses = dict(previous.get('issue_statuses', {}))
    statuses.update({item['issue_id']: ('still_open' if item['issue_id'] in ids else 'resolved')
                     for item in old})
    statuses.update(dict.fromkeys(ids, 'still_open'))
    report['issue_statuses'] = statuses
    return report


def stuck(rounds: list[dict]) -> set[str]:
    """Two consecutive reviews with the same open issue stop the automatic loop."""
    if len(rounds) < 2:
        return set()
    return ({key for key, value in rounds[-1].get('issue_statuses', {}).items()
             if value == 'still_open'} &
            {key for key, value in rounds[-2].get('issue_statuses', {}).items()
             if value == 'still_open'})


def packet(issues: list[dict], before: dict[str, str], after: dict[str, str],
           *, context: int = 2) -> str:
    diffs = []
    for path in sorted(before.keys() | after.keys()):
        diffs.extend(unified_diff(before.get(path, '').splitlines(keepends=True),
                                  after.get(path, '').splitlines(keepends=True),
                                  fromfile=path + ':before', tofile=path + ':after', n=context))
    return ('Open issues:\n' + yaml.safe_dump(issues, allow_unicode=True, sort_keys=False)
            + '\nDiff (context is read-only):\n' + ''.join(diffs))


def _extract_nodes(
    raw: bytes, collection: str
) -> tuple[str, dict, list[tuple[str, int, int, object]], dict[str, tuple[int, int, object]]]:
    text = raw.decode('utf-8')
    loader = yaml.SafeLoader(text)
    doc = loader.get_single_node()
    if not isinstance(doc, yaml.MappingNode):
        raise TypeError('Document root must be a YAML mapping')
    fields: dict[str, yaml.Node] = {}
    for key_node, value in doc.value:
        key = key_node.value
        if key in fields:
            raise ValueError(f'Duplicate mapping key: {key}')
        fields[key] = value
    collection_node = fields[collection]
    if not isinstance(collection_node, yaml.SequenceNode):
        raise TypeError(f'Collection {collection} must be a YAML sequence')
    nodes: list[tuple[str, int, int, object]] = []
    by_id: dict[str, tuple[int, int, object]] = {}
    for node in collection_node.value:
        if not isinstance(node, yaml.MappingNode):
            raise TypeError('Collection node must be a YAML mapping')
        node_keys: set[str] = set()
        for k_node, _ in node.value:
            if k_node.value in node_keys:
                raise ValueError(f'Duplicate node key: {k_node.value}')
            node_keys.add(k_node.value)
        parsed = loader.construct_object(node, deep=True)
        if not isinstance(parsed, dict):
            raise TypeError('Collection node must be a YAML mapping')
        identity = parsed.get('id') or parsed['path']
        if not isinstance(identity, str) or not identity:
            raise ValueError('Collection node missing identity')
        if identity in by_id:
            raise ValueError(f'Duplicate node identity: {identity}')
        start, end = node.start_mark.index, node.end_mark.index
        nodes.append((identity, start, end, parsed))
        by_id[identity] = (start, end, parsed)
    metadata = {
        key: loader.construct_object(val, deep=True)
        for key, val in fields.items()
        if key != collection
    }
    return text, metadata, nodes, by_id


def _validate_envelope(before_text: str, before_meta: dict, after_text: str, after_meta: dict) -> None:
    if ('\r\n' in before_text) != ('\r\n' in after_text):
        raise ValueError('Repair scope violation: line endings must remain exact')
    if before_meta.keys() != after_meta.keys():
        raise ValueError('Repair scope violation: unchanged metadata keys must remain exact')
    for key, value in before_meta.items():
        if value != after_meta[key]:
            raise ValueError(f'Repair scope violation: metadata {key} modified')


def _validate_id_map(id_map: Mapping[str, str] | None) -> dict[str, str]:
    if not id_map:
        return {}
    clean: dict[str, str] = {}
    seen_targets: set[str] = set()
    for src, dst in id_map.items():
        if not isinstance(src, str) or not src or not isinstance(dst, str) or not dst:
            raise ValueError('Repair scope violation: invalid node id_map')
        if dst in seen_targets:
            raise ValueError(f'Repair scope violation: duplicate mapped node id {dst}')
        seen_targets.add(dst)
        clean[src] = dst
    return clean


def _expected_node_payload(
    identity: str,
    mapped_id: str,
    b_parsed: object,
    field_shift: tuple[tuple[str, ...], Mapping[str, str]] | None,
) -> object:
    if mapped_id == identity and field_shift is None:
        return b_parsed
    if not isinstance(b_parsed, dict):
        return b_parsed
    expected = dict(b_parsed)
    if mapped_id != identity:
        expected['id'] = mapped_id
    if field_shift is not None:
        fields, shift_map = field_shift
        for key in fields:
            value = expected.get(key)
            if isinstance(value, str) and value in shift_map:
                expected[key] = shift_map[value]
    return expected


def diff_nodes(
    before: bytes,
    after: bytes,
    collection: str,
    *,
    id_map: Mapping[str, str] | None = None,
    field_shift: tuple[tuple[str, ...], Mapping[str, str]] | None = None,
) -> dict[str, list[str]]:
    """Return node IDs modified, added, or removed while enforcing envelope integrity."""
    try:
        before_text, before_meta, before_nodes, _before_by_id = _extract_nodes(before, collection)
        after_text, after_meta, after_nodes, after_by_id = _extract_nodes(after, collection)
    except (yaml.YAMLError, UnicodeError, AttributeError, KeyError, TypeError, ValueError) as exc:
        raise ValueError('Repair scope violation: malformed document') from exc

    _validate_envelope(before_text, before_meta, after_text, after_meta)
    if before == after:
        return {'modified': [], 'added': [], 'removed': []}

    mapping = _validate_id_map(id_map)
    expected_after_ids = {mapping.get(identity, identity) for identity, _, _, _ in before_nodes}
    removed = [
        identity for identity, _, _, _ in before_nodes
        if mapping.get(identity, identity) not in after_by_id
    ]
    added = [identity for identity, _, _, _ in after_nodes if identity not in expected_after_ids]
    modified = []
    for identity, b_start, b_end, b_parsed in before_nodes:
        mapped_id = mapping.get(identity, identity)
        if mapped_id not in after_by_id:
            continue
        a_start, a_end, a_parsed = after_by_id[mapped_id]
        if (
            mapped_id == identity
            and field_shift is None
            and before_text[b_start:b_end] == after_text[a_start:a_end]
        ):
            continue
        expected = _expected_node_payload(identity, mapped_id, b_parsed, field_shift)
        if expected != a_parsed:
            modified.append(mapped_id)
    validate_agent_text(yaml.safe_load(after), 'repair')
    return {'modified': modified, 'added': added, 'removed': removed}


def diff_script(before: bytes, after: bytes) -> dict[str, list[str]]:
    return diff_nodes(before, after, 'lines')


def check_nodes(
    before: bytes,
    after: bytes,
    allowed: set[str],
    collection: str,
    *,
    allow_add_remove: set[str] | None = None,
    id_map: Mapping[str, str] | None = None,
    field_shift: tuple[tuple[str, ...], Mapping[str, str]] | None = None,
) -> None:
    """Compare YAML nodes by span outside explicitly editable IDs, preserving byte integrity."""
    try:
        before_text, before_meta, before_nodes, _before_by_id = _extract_nodes(before, collection)
        after_text, after_meta, after_nodes, after_by_id = _extract_nodes(after, collection)
    except (yaml.YAMLError, UnicodeError, AttributeError, KeyError, TypeError, ValueError) as exc:
        raise ValueError('Repair scope violation: malformed document') from exc

    _validate_envelope(before_text, before_meta, after_text, after_meta)
    if before == after:
        return

    mapping = _validate_id_map(id_map)
    expected_after_ids = {mapping.get(identity, identity) for identity, _, _, _ in before_nodes}
    structural_allowed = allow_add_remove or set()
    for identity, _, _, _ in before_nodes:
        mapped_id = mapping.get(identity, identity)
        if mapped_id not in after_by_id and mapped_id not in structural_allowed:
            raise ValueError(f'Repair scope violation: out-of-scope node {identity} removed')
    for identity, _, _, _ in after_nodes:
        if identity not in expected_after_ids and identity not in structural_allowed:
            raise ValueError(f'Repair scope violation: unexpected node {identity} added')
    for identity, b_start, b_end, b_parsed in before_nodes:
        mapped_id = mapping.get(identity, identity)
        if mapped_id in allowed or mapped_id not in after_by_id:
            continue
        a_start, a_end, a_parsed = after_by_id[mapped_id]
        if (
            mapped_id == identity
            and field_shift is None
            and before_text[b_start:b_end] == after_text[a_start:a_end]
        ):
            continue
        expected = _expected_node_payload(identity, mapped_id, b_parsed, field_shift)
        if expected != a_parsed:
            raise ValueError(f'Repair scope violation: out-of-scope node {mapped_id} modified')
    validate_agent_text(yaml.safe_load(after), 'repair')


def check_script(
    before: bytes,
    after: bytes,
    allowed: set[str],
    *,
    allow_add_remove: set[str] | None = None,
) -> None:
    check_nodes(before, after, allowed, 'lines', allow_add_remove=allow_add_remove)
