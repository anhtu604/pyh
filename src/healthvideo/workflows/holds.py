"""Atomic per-project hold ledger with a read-only legacy import view."""

from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime
from functools import lru_cache
from pathlib import Path

import yaml

from healthvideo.storage.files import (
    canonical_json_hash,
    read_yaml,
    write_text_atomic,
    write_yaml_atomic,
)

FILE = "holds.yaml"
LEGACY = {
    "production": "production-retry.yaml",
    "agents": "agent-retry.yaml",
    "journal": "incidents.yaml",
    "model_resume": "waiting-model-step.yaml",
    "model_until": "waiting-model.txt",
    "block": "blocked.txt",
    "repair": "leader-repair.yaml",
}


def path_for(root: Path, slug: str) -> Path:
    from healthvideo.workflows.incidents import _logs

    return _logs(root, slug) / FILE


def _legacy(path: Path, section: str):
    old = path.with_name(LEGACY[section])
    if not old.is_file():
        return None
    if section == "model_until":
        return old.read_text(encoding="utf-8").strip()
    if section == "block":
        detail = old.read_text(encoding="utf-8")
        block = {"reason": detail, "mtime_ns": old.stat().st_mtime_ns}
        meta = path.with_name("blocked-incident.yaml")
        if meta.is_file():
            payload = read_yaml(meta)
            if payload["text_hash"] == canonical_json_hash(detail):
                block["incident"] = payload["incident"]
        return block
    from healthvideo.workflows.production_retry import _read_retry_yaml

    return _read_retry_yaml(old)


@lru_cache(maxsize=128)
def _read_version(path: Path, mtime_ns: int, size: int, inode: int, reader) -> dict:
    from healthvideo.workflows.production_retry import _read_retry_yaml

    return _read_retry_yaml(path)


def _load(path: Path) -> dict | None:
    from healthvideo.workflows import production_retry

    try:
        info = path.stat()
        data = _read_version(path, info.st_mtime_ns, info.st_size, info.st_ino, production_retry.read_yaml)
    except FileNotFoundError:
        return None
    if data.get("version") != 1:
        raise ValueError(f"Invalid {FILE} version in {path}")
    return data


def read(path: Path, section: str):
    data = _load(path)
    if data is None:
        return _legacy(path, section) if section in LEGACY else None
    if section in data.get("migration_errors", {}):
        raise ValueError(data["migration_errors"][section])
    return deepcopy(data.get(section))


@contextmanager
def edit(path: Path):
    from healthvideo.workflows.incidents import _lock
    from healthvideo.workflows.production_retry import (
        _retryable_os_error,
        _unlink_with_retry,
        anchor_legacy_fingerprints,
    )

    with _lock(path.with_name(".holds-lock")):
        data = _load(path)
        if data is None:
            data = {"version": 1}
            for section, name in LEGACY.items():
                try:
                    value = _legacy(path, section)
                except (KeyError, TypeError, OSError, ValueError, yaml.YAMLError) as error:
                    if isinstance(error, OSError) and _retryable_os_error(error):
                        raise
                    data.setdefault("migration_errors", {})[section] = f"Invalid {name}: {error}"
                else:
                    if value is not None:
                        data[section] = value
            anchor_legacy_fingerprints(path, data)
            before = None
        else:
            data = deepcopy(data)
            before = canonical_json_hash(data)
        old_block = deepcopy(data.get("block"))
        yield data
        if before != canonical_json_hash(data):
            write_yaml_atomic(path, data)
        new_block = data.get("block")
        if new_block != old_block:
            projection = path.with_name(LEGACY["block"])
            if new_block is None:
                _unlink_with_retry(projection)
            else:
                write_text_atomic(projection, new_block["reason"])


def set_section(path: Path, section: str, value) -> None:
    with edit(path) as data:
        data.get("migration_errors", {}).pop(section, None)
        if value is None:
            data.pop(section, None)
        else:
            data[section] = value


def read_repair(path: Path) -> dict:
    return read(path.with_name(FILE), "repair") or {}


def write_repair(path: Path, record: dict | None) -> None:
    set_section(path.with_name(FILE), "repair", record)


def repair_records(root: Path):
    logs = root / "topics/logs"
    dirs = {path.parent for name in (FILE, LEGACY["repair"]) for path in logs.glob(f"*/{name}")}
    return sorted(path / FILE for path in dirs)


def block(root: Path, slug: str) -> dict | None:
    return read(path_for(root, slug), "block")


def write_block(path: Path, value: dict | None) -> None:
    with edit(path) as data:
        data.get("migration_errors", {}).pop("block", None)
        if value is None:
            data.pop("block", None)
        else:
            data["block"] = value


def clear_block(root: Path, slug: str) -> None:
    path = path_for(root, slug)
    if path.parent.is_dir():
        write_block(path, None)


def clear_retry_holds(root: Path, slug: str, *, keep_model: bool = False) -> None:
    path = path_for(root, slug)
    if not path.parent.is_dir():
        return
    sections = ["production", "agents", "block"]
    if not keep_model:
        sections.extend(("model_until", "model_resume"))
    with edit(path) as ledger:
        for name in sections:
            ledger.pop(name, None)
            ledger.get("migration_errors", {}).pop(name, None)


def clear_quota_waits(root: Path, cli: str, deadlines: frozenset[datetime]) -> int:
    def matches(ledger: dict) -> bool:
        dispatch = ledger.get('dispatch') or {}
        wait = dispatch if dispatch.get('kind') == 'wait_model' else {}
        exit_info = wait.get('exit') or {}
        provider = wait.get('cli') or exit_info.get('cli')
        if provider:
            return provider == cli
        deadline = ledger.get('model_until') or exit_info.get('deadline')
        try:
            return datetime.fromisoformat(str(deadline)) in deadlines
        except ValueError:
            return False

    cleared = 0
    paths = set(repair_records(root))
    paths.update(path.with_name(FILE) for path in (root / 'topics/logs').glob('*/waiting-model.txt'))
    for path in sorted(paths):
        try:
            current = {name: read(path, name) for name in ('dispatch', 'model_until')}
        except (OSError, TypeError, ValueError, yaml.YAMLError):
            continue
        if not matches(current):
            continue
        with edit(path) as ledger:
            if matches(ledger):
                if (ledger.get('dispatch') or {}).get('kind') == 'wait_model':
                    ledger.pop('dispatch', None)
                ledger.pop('model_until', None)
                cleared += 1
    return cleared


def migrate(root: Path, slug: str) -> None:
    path = path_for(root, slug)
    if not path.is_file() and any(path.with_name(name).is_file() for name in LEGACY.values()):
        with edit(path):
            pass


def change_token(path: Path) -> tuple:
    """Observe edits before migration and the ledger alone after migration."""
    def token(candidate: Path) -> tuple[int, int, int] | None:
        try:
            info = candidate.stat()
        except FileNotFoundError:
            return None
        return info.st_mtime_ns, info.st_size, info.st_ino

    current = token(path)
    if current is not None:
        return (current,)
    return tuple(token(path.with_name(name)) for name in LEGACY.values())
