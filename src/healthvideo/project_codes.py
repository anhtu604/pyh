"""Persistent, human-readable project codes independent of revision and title."""

import re
import threading
from pathlib import Path

import yaml

from healthvideo.agents import _quota_lock
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.storage.queue import load_queue

_LOCK = threading.Lock()


def _read_codes(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    try:
        data = read_yaml(path)
        codes = data.get('codes')
        if data.get('version') != 1 or not isinstance(codes, dict):
            raise ValueError('Invalid project-code registry')
        for slug, code in codes.items():
            if (not isinstance(slug, str) or not slug or not isinstance(code, str)
                    or not (_series_code(code) or (re.fullmatch(r'PYH-[0-9]{3,}', code)
                            and int(code[4:]) >= 1 and code == f'PYH-{int(code[4:]):03d}'))):
                raise ValueError('Invalid project-code mapping')
        if len(set(codes.values())) != len(codes):
            raise ValueError('Duplicate project-code mapping')
        return dict(codes)
    except (TypeError, yaml.YAMLError) as exc:
        raise ValueError('Invalid project-code registry') from exc


_PB_SERIES_CODE_RE = re.compile(r'PB-[DN][0-9]{2,}')


def _series_code(code: str) -> bool:
    """Series codes set by hand, e.g. PB-D01 (long) or PB-N01 (short); never auto-allocated."""
    return re.fullmatch(r'[A-Z]{2,4}-[DN][0-9]{2,}', code) is not None


def is_myth_rebuttal_code(code: str | None) -> bool:
    """Return True when ``code`` belongs to the PB myth-rebuttal series (``PB-[DN]\\d{2,}``)."""
    return isinstance(code, str) and _PB_SERIES_CODE_RE.fullmatch(code) is not None


def is_myth_rebuttal_series(root: Path, slug: str) -> bool:
    """Return True when ``slug`` maps to a ``PB-[DN]\\d{2,}`` code in ``topics/project-codes.yaml``.

    Read-only: never mutates the registry or allocates codes.
    """
    if not slug:
        return False
    codes = _read_codes(root / 'topics/project-codes.yaml')
    return is_myth_rebuttal_code(codes.get(slug))


def is_myth_rebuttal_project(project_dir: Path) -> bool:
    """Check PB series membership from a project directory or a revision/staging directory."""
    resolved = project_dir
    if resolved.parent.name == 'revisions' and len(resolved.parents) >= 2:
        resolved = resolved.parents[1]
    root = resolved.parent.parent if resolved.parent.name == 'projects' else resolved.parent
    return is_myth_rebuttal_series(root, resolved.name)


def project_codes(root: Path) -> dict[str, str]:
    """Allocate codes once; retain retired entries and never reuse their numbers."""
    path = root / 'topics/project-codes.yaml'
    with _LOCK, _quota_lock(root / 'cache/project-codes'):
        codes = _read_codes(path)
        projects = sorted(p.parent.name for p in (root / 'projects').glob('*/project.yaml'))
        try:
            queued = [entry.slug for entry in sorted(load_queue(root),
                                                    key=lambda entry: (entry.added, entry.slug))]
        except (OSError, ValueError, TypeError, yaml.YAMLError):
            # A broken queue must not hide codes of existing projects.
            queued = []
        number = max((int(code[4:]) for code in codes.values() if not _series_code(code)), default=0)
        changed = False
        for slug in dict.fromkeys([*queued, *projects]):
            if slug not in codes:
                number += 1
                codes[slug] = f'PYH-{number:03d}'
                changed = True
        if changed:
            write_yaml_atomic(path, {'version': 1, 'codes': codes})
        return codes
