"""Doctor feedback memory: every review comment becomes a standing standard for agents.

Entries live in ``profiles/doctor-feedback.yaml`` (versioned in Git, no secrets) and are
rendered into every agent prompt so later topics follow the same corrections.
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

from healthvideo.storage.files import read_yaml, write_yaml_atomic

FEEDBACK_FILE = Path('profiles') / 'doctor-feedback.yaml'
KINDS = frozenset({'reject', 'reopen', 'approve_note', 'comment'})
PROMPT_CHAR_BUDGET = 14_000
_FEEDBACK_LINE_CHARS = 260
_SAMPLE_REWRITE_RE = re.compile(
    r'\n*(?:---\s*\n+)?#{2,3}\s*(?:\d+\.\s*)?Bản viết lại mẫu\b.*',
    re.IGNORECASE | re.DOTALL,
)
_SCRIPT_STEPS = frozenset({'research', 'draft', 'revise_medical', 'script_review'})
_STEP_STANDARD_STAGES: dict[str, frozenset[int]] = {
    'draft': frozenset({1}),
    'revise_medical': frozenset({1}),
    'script_review': frozenset({1}),
    'storyboard_design': frozenset({2, 3}),
    'visual_review': frozenset({2}),
    'voice_prep': frozenset({2}),
    'product_review': frozenset({2, 3, 4}),
    'revise_product': frozenset({2, 3}),
    'revise_production': frozenset({2, 3}),
    'shorts_plan': frozenset({4}),
    'posts': frozenset({4}),
}
_STYLE_SPEC_STEPS = frozenset({
    'storyboard_design',
    'visual_review',
    'product_review',
    'revise_product',
    'revise_production',
    'shorts_plan',
})
_STEP_FEEDBACK_GATES: dict[str, frozenset[str]] = {
    'research': frozenset({'medical', 'tram-04', 'tram-05', 'general', ''}),
    'draft': frozenset({'medical', 'tram-04', 'tram-05', 'general', ''}),
    'revise_medical': frozenset({'medical', 'tram-04', 'tram-05', 'general', ''}),
    'script_review': frozenset({'medical', 'tram-04', 'tram-05', 'general', ''}),
    'voice_prep': frozenset({'tram-09', 'video', 'general', ''}),
    'storyboard_design': frozenset({'video', 'tram-12', 'tram-produce', 'general', ''}),
    'visual_review': frozenset({'video', 'tram-12', 'tram-produce', 'general', ''}),
    'product_review': frozenset({'video', 'tram-12', 'tram-produce', 'general', ''}),
    'revise_product': frozenset({'video', 'tram-12', 'tram-produce', 'general', ''}),
    'revise_production': frozenset({'video', 'tram-12', 'tram-produce', 'general', ''}),
    'shorts_plan': frozenset({'video', 'tram-12', 'general', ''}),
    'posts': frozenset({'video', 'tram-12', 'general', ''}),
}
KIND_LABELS = {
    'reject': 'Từ chối, yêu cầu sửa',
    'reopen': 'Mở lại cổng',
    'approve_note': 'Ghi chú khi duyệt',
    'comment': 'Góp ý',
}


def feedback_path(root: Path) -> Path:
    return root / FEEDBACK_FILE


def load(root: Path) -> list[dict]:
    path = feedback_path(root)
    if not path.is_file():
        return []
    entries = read_yaml(path).get('entries', [])
    return [entry for entry in entries if isinstance(entry, dict)] if isinstance(entries, list) else []


def record(root: Path, *, slug: str, gate: str, revision: str, kind: str, text: str = '',
           items: list[dict] | None = None, reviewer: str = '', at: datetime | None = None) -> dict | None:
    """Append one feedback entry; returns None when there is nothing to remember."""
    if kind not in KINDS:
        raise ValueError(f'Loại góp ý không hợp lệ: {kind}')
    clean_items = [
        {'target': str(item.get('target', '')).strip()[:40], 'text': str(item.get('text', '')).strip()}
        for item in items or [] if str(item.get('text', '')).strip()
    ]
    text = text.strip()
    if not text and not clean_items:
        return None
    entry = {
        'at': (at or datetime.now().astimezone()).isoformat(timespec='seconds'),
        'slug': slug, 'gate': gate, 'revision': revision, 'kind': kind,
        'reviewer': reviewer, 'text': text, 'items': clean_items,
    }
    entries = load(root)
    entries.append(entry)
    write_yaml_atomic(feedback_path(root), {'version': 1, 'entries': entries})
    return entry


def compose_reason(general: str, items: list[dict]) -> str:
    """Join a general note and per-item comments into one rejection reason."""
    parts = [general.strip()] if general.strip() else []
    parts.extend(f"- {item['target']}: {item['text']}" if item.get('target') else f"- {item['text']}"
                 for item in items if str(item.get('text', '')).strip())
    return '\n'.join(parts)


def remember(project_dir: Path, *, gate: str, revision: str, kind: str, text: str,
             reviewer: str, at: datetime | None = None) -> None:
    """Record a gate decision's text for the project's factory root; never raises on I/O."""
    import logging

    try:
        root = project_dir.resolve().parents[1]
        record(root, slug=project_dir.name, gate=gate, revision=revision, kind=kind,
               text=text, reviewer=reviewer, at=at)
    except (OSError, ValueError, IndexError):
        logging.getLogger(__name__).warning('Không ghi được góp ý của bác sĩ vào %s', FEEDBACK_FILE)


def _entry_markdown(entry: dict) -> str:
    head = f"- [{entry.get('at', '')[:10]} · {entry.get('slug', '')} · cổng {entry.get('gate', '')} · " \
           f"{KIND_LABELS.get(entry.get('kind', ''), entry.get('kind', ''))}]"
    lines = [head]
    if entry.get('text'):
        lines.extend(f'  {row}' for row in str(entry['text']).splitlines() if row.strip())
    for item in entry.get('items', []):
        target = f"{item['target']}: " if item.get('target') else ''
        lines.append(f"  - {target}{item['text']}")
    return '\n'.join(lines)


def _condense_text(text: str, *, max_chars: int = _FEEDBACK_LINE_CHARS) -> tuple[str, bool]:
    """Strip sample-rewrite blocks and collapse to one concise line without dropping the rule."""
    stripped = _SAMPLE_REWRITE_RE.sub('', text).strip()
    condensed = stripped != text.strip()
    one_line = ' '.join(stripped.split())
    if len(one_line) <= max_chars:
        return one_line, condensed
    cut = one_line[: max_chars - 1].rstrip()
    space = cut.rfind(' ')
    if space >= int(len(cut) * 0.8):
        cut = cut[:space].rstrip()
    return f'{cut}…', True


def _entry_oneline(entry: dict) -> tuple[str, bool]:
    head = (
        f"- [{entry.get('at', '')[:10]} · {entry.get('slug', '')} · cổng {entry.get('gate', '')} · "
        f"{KIND_LABELS.get(entry.get('kind', ''), entry.get('kind', ''))}]"
    )
    parts: list[str] = []
    if entry.get('text'):
        parts.append(str(entry['text']).strip())
    for item in entry.get('items', []):
        target = f"{item['target']}: " if item.get('target') else ''
        text = str(item.get('text', '')).strip()
        if text:
            parts.append(f'{target}{text}')
    body, condensed = _condense_text('; '.join(parts))
    return (f'{head} {body}' if body else head), condensed


def _feedback_relevant(entry: dict, *, slug: str | None, step: str) -> bool:
    entry_slug = entry.get('slug')
    if entry_slug != 'chung' and (slug is None or entry_slug != slug):
        return False
    if entry.get('kind') == 'approve_note' or entry.get('gate') == 'tram-repair':
        return False
    gate = str(entry.get('gate') or '')
    if entry_slug != 'chung':
        return gate in _STEP_FEEDBACK_GATES.get(step, frozenset({'general', ''}))
    if step not in _SCRIPT_STEPS:
        if gate == 'medical':
            return False
        text_head = str(entry.get('text') or '').lstrip().lower()
        if text_head.startswith(('giọng kịch bản', 'nguyên tắc viết kịch bản')):
            return False
    return True


def prompt_block(root: Path, *, slug: str | None = None, step: str | None = None) -> str:
    """Markdown block of standing standards, newest first.

    When ``step`` is None, preserves the legacy full block capped by ``PROMPT_CHAR_BUDGET``.
    When ``step`` is provided, filters standards and feedback to those belonging to ``step``,
    keeping every relevant doctor feedback entry condensed to one line (never dropping rules).
    """
    from healthvideo.workflows.factory_standards import (
        accepted_standards,
        pinned_style_spec,
        style_spec_pin,
    )

    all_feedback = load(root)
    accepted = accepted_standards(root)
    style_spec: dict[str, str] | None = style_spec_pin(root)
    if slug is not None:
        projects = (root / 'projects').resolve()
        project = (projects / slug).resolve()
        if project.parent != projects:
            raise ValueError('Project slug ngoài thư mục projects.')
        manifest = project / 'project.yaml'
        if manifest.is_file():
            revision = str(read_yaml(manifest)['active_revision'])
            snapshot = (project / 'revisions' / revision / 'workflow/standards.yaml').resolve()
            if not snapshot.is_relative_to(project):
                raise ValueError('Standards snapshot ngoài project.')
            if snapshot.is_file():
                snapshot_data = read_yaml(snapshot)
                accepted = {entry['stage']: entry for entry in snapshot_data.get('standards', [])}
                style_spec = pinned_style_spec(snapshot.parents[1])

    header = (
        '## Chuẩn của bác sĩ\n'
        'Chuẩn đã nghiệm thu áp dụng toàn kênh. Góp ý chỉ áp dụng đúng chủ đề; '
        'ghi chú chung áp dụng toàn kênh. Không suy rộng góp ý của chủ đề khác.\n'
    )

    if step is not None:
        allowed_stages = _STEP_STANDARD_STAGES.get(step, frozenset())
        relevant_stages = {
            stage: entry for stage, entry in accepted.items() if stage in allowed_stages
        }
        include_style = style_spec is not None and step in _STYLE_SPEC_STEPS
        entries = [entry for entry in all_feedback if _feedback_relevant(entry, slug=slug, step=step)]
        if not include_style and not relevant_stages and not entries:
            return ''
        body: list[str] = []
        any_condensed = False
        if include_style and style_spec is not None:
            body.append(
                f"- Chuẩn phong cách PYH: `{style_spec['path']}` (sha256: `{style_spec['sha256']}`)"
            )
        for stage, entry in sorted(relevant_stages.items()):
            raw_text = str(entry.get('text') or '')
            clean_text = _SAMPLE_REWRITE_RE.sub('', raw_text).strip()
            if clean_text != raw_text.strip():
                any_condensed = True
            body.append(f"- Giai đoạn {stage} · v{entry['version']}: {clean_text}")
        for entry in reversed(entries):
            line, condensed = _entry_oneline(entry)
            any_condensed = any_condensed or condensed
            body.append(line)
        if any_condensed:
            body.append(
                f'- (Một số mục đã rút gọn ví dụ/bản mẫu; xem đầy đủ tại `{FEEDBACK_FILE.as_posix()}`.)'
            )
        return header + '\n'.join(body) + '\n'

    entries = [entry for entry in all_feedback if entry.get('slug') == 'chung'
               or (slug is not None and entry.get('slug') == slug)]
    if not entries and not accepted and style_spec is None:
        return ''
    body = []
    used = len(header)
    if style_spec is not None:
        chunk = f"- Chuẩn phong cách PYH: `{style_spec['path']}` (sha256: `{style_spec['sha256']}`)"
        body.append(chunk)
        used += len(chunk) + 1
    for stage, entry in sorted(accepted.items()):
        chunk = f"- Giai đoạn {stage} · v{entry['version']}: {entry['text']}"
        body.append(chunk)
        used += len(chunk) + 1
    for entry in reversed(entries):
        chunk = _entry_markdown(entry)
        if used + len(chunk) > PROMPT_CHAR_BUDGET:
            body.append(f'- … còn {len(entries) - len(body)} góp ý cũ hơn trong `{FEEDBACK_FILE.as_posix()}`.')
            break
        body.append(chunk)
        used += len(chunk) + 1
    return header + '\n'.join(body) + '\n'
