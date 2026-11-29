"""Literal, word-boundary-aware pronunciation resolution."""

import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml

from healthvideo.domain.pronunciation import PronunciationLexicon
from healthvideo.domain.script import strip_delivery_tags
from healthvideo.storage.files import canonical_json_hash, read_yaml, write_text_atomic
from healthvideo.storage.revision_lock import revision_lock

PRONUNCIATION_PROFILE_PATH = (
    Path(__file__).resolve().parents[3] / "profiles" / "pronunciation.vi.yaml"
)
PRONUNCIATION_HASH_SCHEME_WHOLE_FILE = "whole_file"
PRONUNCIATION_HASH_SCHEME_LEGACY_RAW = "used_raw_yaml_v1"
PRONUNCIATION_HASH_SCHEME_SPOKEN = "used_spoken_v2"


def load_pronunciation_lexicon(path: Path) -> PronunciationLexicon:
    return PronunciationLexicon.model_validate(read_yaml(path))


def pronunciation_hash(lexicon: PronunciationLexicon) -> str:
    return canonical_json_hash(lexicon.model_dump(mode="json"))


def apply_pronunciation(text: str, lexicon: PronunciationLexicon) -> str:
    if not lexicon.entries:
        return text
    choices = sorted(lexicon.entries, key=lambda entry: -len(entry.written))
    pattern = re.compile(
        r"(?<!\w)(?:" + "|".join(re.escape(e.written) for e in choices) + r")(?!\w)",
        flags=re.IGNORECASE | re.UNICODE,
    )
    mapping = {entry.written.casefold(): entry.spoken for entry in choices}
    return pattern.sub(lambda match: mapping[match.group().casefold()], text)


def _spoken_line_text(line: Mapping[str, Any]) -> str:
    delivery = line.get("delivery")
    if isinstance(delivery, str) and delivery.strip():
        return strip_delivery_tags(delivery)
    return str(line.get("text") or "").strip()


def collect_spoken_texts(revision_root: Path, script_path: Path | None = None) -> list[str]:
    """Collect synthesized spoken text only (lines, scene narrations, clip hooks/outros)."""
    texts: list[str] = []
    script_file = script_path if script_path is not None else (revision_root / "script" / "script.yaml")
    if script_file.is_file():
        script_data = read_yaml(script_file)
        if isinstance(script_data, Mapping):
            for line in script_data.get("lines") or ():
                if isinstance(line, Mapping):
                    spoken = _spoken_line_text(line)
                    if spoken:
                        texts.append(spoken)

    storyboard_file = revision_root / "storyboard" / "storyboard.yaml"
    if storyboard_file.is_file():
        board_data = read_yaml(storyboard_file)
        if isinstance(board_data, Mapping):
            for scene in board_data.get("scenes") or ():
                if not isinstance(scene, Mapping):
                    continue
                for field in ("narration", "hook_text", "outro_text"):
                    spoken = str(scene.get(field) or "").strip()
                    if spoken:
                        texts.append(spoken)

    for rel in ("posts/shorts-plan.yaml", "script/clip-plan.yaml", "storyboard/clip-plan.yaml"):
        clip_file = revision_root / rel
        if not clip_file.is_file():
            continue
        clip_data = read_yaml(clip_file)
        if not isinstance(clip_data, Mapping):
            continue
        for clip in clip_data.get("clips") or ():
            if not isinstance(clip, Mapping):
                continue
            for field in ("hook_text", "outro_text", "narration", "loop_bridge"):
                spoken = str(clip.get(field) or "").strip()
                if spoken:
                    texts.append(spoken)
    return texts


def used_pronunciation_entries(
    lexicon_path: Path,
    script_path: Path,
    *,
    revision_root: Path | None = None,
    raw_yaml: bool = False,
) -> list[dict[str, str]]:
    """Return sorted lexicon entries matched by word boundaries in spoken text (or raw YAML)."""
    if raw_yaml:
        text = script_path.read_text(encoding="utf-8")
    else:
        rev = revision_root if revision_root is not None else script_path.parent.parent
        text = "\n".join(collect_spoken_texts(rev, script_path=script_path))
    by_pair: dict[tuple[str, str], dict[str, str]] = {}
    for entry in load_pronunciation_lexicon(lexicon_path).entries:
        if re.search(
            r"(?<!\w)" + re.escape(entry.written) + r"(?!\w)",
            text,
            flags=re.IGNORECASE | re.UNICODE,
        ):
            pair = (entry.written.casefold(), entry.spoken)
            by_pair.setdefault(
                pair,
                {"written": entry.written, "key": pair[0], "spoken": entry.spoken},
            )
    return [by_pair[pair] for pair in sorted(by_pair)]


def used_pronunciation_hash(
    lexicon_path: Path,
    script_path: Path,
    *,
    revision_root: Path | None = None,
    raw_yaml: bool = False,
) -> str:
    """Hash only the entries the spoken script/clips use, ignoring YAML metadata."""
    entries = used_pronunciation_entries(
        lexicon_path, script_path, revision_root=revision_root, raw_yaml=raw_yaml,
    )
    return canonical_json_hash([[item["key"], item["spoken"]] for item in entries])


def diff_pronunciation_entries(
    expected_entries: Sequence[Mapping[str, Any]],
    current_entries: Sequence[Mapping[str, Any]],
) -> list[dict[str, str]]:
    """Compare snapshot entries against current used entries by normalized written key."""
    expected_by_key = {
        str(item.get("key") or item.get("written") or "").strip().casefold(): item
        for item in expected_entries
        if isinstance(item, Mapping) and str(item.get("key") or item.get("written") or "").strip()
    }
    current_by_key = {
        str(item.get("key") or item.get("written") or "").strip().casefold(): item
        for item in current_entries
        if isinstance(item, Mapping) and str(item.get("key") or item.get("written") or "").strip()
    }
    diffs: list[dict[str, str]] = []
    for key in sorted(expected_by_key.keys() | current_by_key.keys()):
        before = expected_by_key.get(key)
        after = current_by_key.get(key)
        if before is None and after is not None:
            diffs.append({
                "written": str(after.get("written") or key),
                "change": "added",
                "before": "",
                "after": str(after.get("spoken") or ""),
            })
        elif after is None and before is not None:
            diffs.append({
                "written": str(before.get("written") or key),
                "change": "removed",
                "before": str(before.get("spoken") or ""),
                "after": "",
            })
        elif before is not None and after is not None and str(before.get("spoken") or "") != str(after.get("spoken") or ""):
            diffs.append({
                "written": str(after.get("written") or before.get("written") or key),
                "change": "modified",
                "before": str(before.get("spoken") or ""),
                "after": str(after.get("spoken") or ""),
            })
    return diffs


def save_doctor_pronunciations(path: Path, choices: Mapping[str, str], date: str) -> None:
    """Patch YAML nodes, preserving existing order, comments and unrelated formatting."""
    with revision_lock(path):
        original = path.read_bytes().decode('utf-8-sig')
        data = yaml.safe_load(original)
        PronunciationLexicon.model_validate(data)
        document = yaml.compose(original)
        sequence = next(value for key, value in document.value if key.value == 'entries')
        edits: list[tuple[int, int, str]] = []
        remaining = {term.casefold(): (term, spoken) for term, spoken in choices.items()}

        def scalar(value: object, style: str | None = None) -> str:
            return yaml.safe_dump(value, allow_unicode=True, default_style=style,
                                  default_flow_style=True, width=10000).removesuffix('...\n').rstrip('\n')

        newline = '\r\n' if '\r\n' in original else '\n'
        for node, entry in zip(sequence.value, data['entries'], strict=True):
            chosen = remaining.pop(entry['written'].casefold(), None)
            if chosen is None:
                continue
            fields = {'spoken': chosen[1], 'needs_doctor_review': False, 'note': f'Bác sĩ chọn {date}'}
            nodes = {key.value: value for key, value in node.value}
            for key, value in fields.items():
                entry[key] = value
                if key in nodes:
                    value_node = nodes[key]
                    edits.append((value_node.start_mark.index, value_node.end_mark.index,
                                  scalar(value, value_node.style if isinstance(value, str) else None)))
            missing = {key: value for key, value in fields.items() if key not in nodes}
            if missing:
                if node.flow_style:
                    # Preserve flow mappings too, inserting before their closing brace.
                    at = node.end_mark.index - 1
                    extra = ', '.join(f'{key}: {scalar(value)}' for key, value in missing.items())
                    edits.append((at, at, ', ' + extra))
                else:
                    last = node.value[-1][1].end_mark.index
                    at = original.find('\n', last)
                    at = len(original) if at < 0 else at + 1
                    indent = ' ' * node.start_mark.column
                    extra = ''.join(f'{indent}{key}: {scalar(value)}{newline}' for key, value in missing.items())
                    edits.append((at, at, (newline if at == len(original) and not original.endswith('\n') else '') + extra))
        additions = [
            {'written': term, 'spoken': spoken, 'needs_doctor_review': False, 'note': f'Bác sĩ chọn {date}'}
            for term, spoken in remaining.values()
        ]
        if additions:
            data['entries'].extend(additions)
            if sequence.flow_style:
                at = sequence.end_mark.index - 1
                extra = ', '.join(yaml.safe_dump(e, allow_unicode=True, default_flow_style=True,
                                               width=10000).strip() for e in additions)
                edits.append((at, at, (', ' if sequence.value else '') + extra))
            else:
                last = sequence.value[-1].value[-1][1].end_mark.index
                at = original.find('\n', last)
                at = len(original) if at < 0 else at + 1
                dumped = yaml.safe_dump(additions, allow_unicode=True, sort_keys=False, width=10000)
                indent = ' ' * sequence.start_mark.column
                extra = ''.join(indent + line + newline for line in dumped.splitlines())
                edits.append((at, at, (newline if at == len(original) and not original.endswith('\n') else '') + extra))
        # Stable reverse order also handles two insertions at the same boundary.
        result = original
        ordered = sorted(enumerate(edits), key=lambda item: (item[1][0], item[0]), reverse=True)
        for _, (start, end, replacement) in ordered:
            result = result[:start] + replacement + result[end:]
        PronunciationLexicon.model_validate(yaml.safe_load(result))
        if yaml.safe_load(result) != data:
            raise ValueError('Không thể lưu cách đọc mà giữ nguyên từ điển; vui lòng thử lại.')
        write_text_atomic(path, result)
