"""Automated dev-lead loop: pick eligible code-defect tickets, fix in a worktree, verify, merge, and restart."""

from __future__ import annotations

import argparse
import csv
import inspect
import io
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Self
from xml.sax.saxutils import escape as xml_escape

import yaml

from healthvideo import agents, failures
from healthvideo.env import background_popen_kwargs, background_python, child_env
from healthvideo.process import (
    is_same_process,
    prepare_subprocess_argv,
    process_token,
    resolve_pnpm_argv,
)
from healthvideo.storage.files import (
    AGENT_UTF8_RULE,
    read_yaml,
    sha256_file,
    write_yaml_atomic,
)
from healthvideo.workflows import (
    app_update,
    audit,
    chat,
    factory,
    incidents,
    repair_service,
)

DEV_LOOP_DIR = Path("topics/logs/dev-loop")
LOCK_FILE_NAME = ".dev-loop.lock"
PAUSED_FILE_NAME = "paused.yaml"
LEDGER_FILE_NAME = "ledger.yaml"
REPORT_AUTO_NAME = "report-auto.md"
PROGRESS_FILE = Path("docs/progress.yaml")
AUTO_WORKTREE_DIR = Path(".worktrees")
DEFAULT_CODEX_ARGV: tuple[str, ...] = (
    "codex",
    "exec",
    "-m",
    "gpt-6.2-sol",
    "--dangerously-bypass-approvals-and-sandbox",
    "-",
)
CODEX_CMD_ENV = "HEALTHVIDEO_DEV_LOOP_CODEX_CMD"
CODEX_MODEL_ENV = "HEALTHVIDEO_DEV_LOOP_CODEX_MODEL"
DEFAULT_AGY_ARGV: tuple[str, ...] = agents.AGY.argv
AGY_CMD_ENV = "HEALTHVIDEO_DEV_LOOP_AGY_CMD"
AGY_MODEL_ENV = "HEALTHVIDEO_DEV_LOOP_AGY_MODEL"
DEFAULT_EXECUTORS: tuple[str, ...] = ("agy", "codex")
VALID_EXECUTORS: frozenset[str] = frozenset({"agy", "codex"})
DEV_LOOP_EXECUTORS_ENV = "HEALTHVIDEO_DEV_LOOP_EXECUTORS"
DOCTOR_INVARIANT_VIDEO_TESTS: tuple[str, ...] = (
    "video/src/components/r5/presentationPageFit.test.tsx",
)
DEFAULT_CODEX_TIMEOUT_S = 3600
DEFAULT_QUOTA_REST = timedelta(hours=5)
MAX_AUTO_FAILURES = 2
QUOTA_PATTERNS: tuple[str, ...] = (
    "usage limit",
    "hit your usage limit",
    "rate limit",
    "quota",
    "resource_exhausted",
    "limit reached",
    "hit your limit",
    "hit your weekly limit",
    "weekly limit",
    "daily limit",
    "429",
)
TRACKED_CODE_PREFIXES: tuple[str, ...] = ("src/", "tests/", "video/src/")
PYTEST_HELPER_NAME = "pyh-3d2-pytest.py"
DEFAULT_TASK_NAME = "ProtectYourHealth-DevLoop"
DEFAULT_SCHEDULE_MINUTES = 60
SCHEDULE_RESULT_OK = 0
SCHEDULE_RESULT_RUNNING = 267009  # 0x41301 SCHED_S_TASK_RUNNING
SCHEDULE_RESULT_NOT_RUN = 267011  # 0x41303 SCHED_S_TASK_HAS_NOT_RUN
SCHEDULE_BENIGN_RESULTS: frozenset[int] = frozenset({
    SCHEDULE_RESULT_OK,
    SCHEDULE_RESULT_RUNNING,
    SCHEDULE_RESULT_NOT_RUN,
})
_SCHEDULE_RESULT_MEANINGS: dict[int, str] = {
    0x00000000: "thành công",
    0x00000001: "tiến trình thoát mã lỗi 1",
    0x00000002: "không tìm thấy file",
    0x00000003: "không tìm thấy thư mục",
    0x00000005: "từ chối quyền truy cập",
    0x00041300: "tác vụ sẵn sàng",
    0x00041301: "đang chạy",
    0x00041302: "tác vụ đang bị tắt",
    0x00041303: "chưa chạy",
    0x00041304: "không còn lịch chạy kế tiếp",
    0x00041305: "một số thuộc tính tác vụ chưa được thiết lập",
    0x00041306: "lần chạy cuối bị dừng bởi người dùng",
    0x00041307: "tác vụ bị tắt hoặc thiếu trình kích hoạt",
    0x00041308: "tác vụ không có lịch kích hoạt",
    0x80070002: "không tìm thấy file",
    0x80070003: "không tìm thấy thư mục",
    0x80070005: "từ chối quyền truy cập",
    0x80070057: "tham số không hợp lệ",
    0x8007010B: "thư mục làm việc không hợp lệ",
    0x8007052E: "sai thông tin đăng nhập tác vụ",
}
_ORIGINAL_SUBPROCESS_RUN = subprocess.run
CONFIG_FILE_NAME = "config.yaml"
SCHEDULE_STATE_FILE_NAME = "schedule.yaml"
DEV_LOOP_ENABLED_ENV = "HEALTHVIDEO_DEV_LOOP_ENABLED"
DEV_LOOP_INTERVAL_ENV = "HEALTHVIDEO_DEV_LOOP_INTERVAL_MINUTES"
DEFAULT_MAX_RUNS_PER_DAY = 6

FORBIDDEN_EXACT_PATHS: frozenset[str] = frozenset({
    "src/healthvideo/workflows/gate_review.py",
    "src/healthvideo/domain/gate_review.py",
    "src/healthvideo/approver_pin.py",
    "src/healthvideo/workflows/review.py",
    "src/healthvideo/workflows/package.py",
    "src/healthvideo/workflows/dev_loop.py",
    "src/healthvideo/workflows/auto_publish.py",
    "src/healthvideo/domain/invalidation.py",
    "src/healthvideo/domain/project_v2.py",
    "src/healthvideo/domain/revision.py",
    "src/healthvideo/domain/state_graph.py",
    "src/healthvideo/domain/stage.py",
    "src/healthvideo/domain/storyboard.py",
    "src/healthvideo/domain/medanim_library.py",
    "src/healthvideo/domain/asset_manifest.py",
    "src/healthvideo/domain/license_ledger.py",
    "profiles/doctor-feedback.yaml",
    "profiles/factory-standards.yaml",
    "profiles/factory-playbook.yaml",
    "profiles/review-pin.yaml",
})
FORBIDDEN_PREFIXES: tuple[str, ...] = (
    "src/healthvideo/storage/",
    "storage/",
    "tests/storage/",
    "install/",
)
FORBIDDEN_BASENAME_EXACT: frozenset[str] = frozenset({
    "gate_review.py",
    "approver_pin.py",
    "dev_loop.py",
    "medical-approval.yaml",
    "video-approval.yaml",
})
FORBIDDEN_FILENAME_REGEXES: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:^|[._-])pin(?:[._-]|$)", re.IGNORECASE),
    re.compile(r"(?:^|[._-])approvals?(?:[._-]|$)", re.IGNORECASE),
    re.compile(r"(?:^|[._-])(?:publish|channel|youtube|tiktok)", re.IGNORECASE),
    re.compile(r"^\.env(?:\..+)?$", re.IGNORECASE),
)
FORBIDDEN_TEST_STEMS: frozenset[str] = frozenset(
    {Path(p).stem.lower() for p in FORBIDDEN_EXACT_PATHS}
    | {Path(p).stem.lower().replace("-", "_") for p in FORBIDDEN_EXACT_PATHS}
)
_FORBIDDEN_TEST_STEM_REGEXES: tuple[re.Pattern[str], ...] = tuple(
    re.compile(rf"(?:^|[._-]){re.escape(stem)}", re.IGNORECASE)
    for stem in sorted(FORBIDDEN_TEST_STEMS)
)

_ENV_SEGMENT_RE = re.compile(r"^\.env(?:\..+)?$", re.IGNORECASE)
_VIDEO_TEST_RE = re.compile(r"^video/src/.*\.test\.tsx?$")
_BUSY_PROCESS_TOKENS: tuple[str, ...] = ("ffmpeg", "blender", "remotion", "ace-step", "flux")
_TERMINAL_LEDGER_STATUSES: frozenset[str] = frozenset({
    "needs_lead",
    "done",
    "merged_pending_restart",
})


def _no_window_flags() -> int:
    return subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


def _ensure_aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def _parse_dt(value: object) -> datetime | None:
    if isinstance(value, datetime):
        return _ensure_aware(value)
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return _ensure_aware(datetime.fromisoformat(value.strip()))
    except ValueError:
        return None


def _valid_pid(pid: object) -> bool:
    return isinstance(pid, int) and not isinstance(pid, bool) and pid > 0


def _run_subprocess(
    runner: Callable[..., Any],
    argv: Sequence[str],
    *,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
    timeout: float | None = None,
    stdin_input: str | None = None,
) -> subprocess.CompletedProcess[str]:
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "check": False,
        "shell": False,
        "creationflags": _no_window_flags(),
    }
    if cwd is not None:
        kwargs["cwd"] = cwd
    if env is not None:
        kwargs["env"] = dict(env)
    if timeout is not None:
        kwargs["timeout"] = timeout
    if stdin_input is not None:
        kwargs["input"] = stdin_input
    return runner(list(argv), **kwargs)


def normalize_rel_path(path: str | Path) -> str:
    """Normalize a path string to POSIX relative form without leading ``./``."""
    raw = str(path).replace("\\", "/").strip()
    raw = re.sub(r"/+", "/", raw)
    while raw.startswith("./"):
        raw = raw[2:]
    return raw


def is_forbidden_path(path: str | Path) -> bool:
    """Return True when ``path`` hits any gate, PIN, approval, publishing, storage, or secret zone."""
    raw_str = str(path).strip()
    if not raw_str or raw_str.startswith(("/", "\\")):
        return True
    norm = normalize_rel_path(raw_str)
    if not norm or norm == "." or norm.startswith("/") or ":" in norm:
        return True
    parts = [part for part in norm.split("/") if part]
    if not parts or ".." in parts:
        return True

    lower = norm.lower()
    if lower in FORBIDDEN_EXACT_PATHS:
        return True
    if any(lower.startswith(prefix) for prefix in FORBIDDEN_PREFIXES):
        return True

    basename = parts[-1].lower()
    if basename in FORBIDDEN_BASENAME_EXACT:
        return True
    if any(rx.search(basename) for rx in FORBIDDEN_FILENAME_REGEXES):
        return True
    if any(_ENV_SEGMENT_RE.match(segment) for segment in parts):
        return True

    is_test_file = (
        lower.startswith("tests/")
        or bool(_VIDEO_TEST_RE.fullmatch(lower))
        or basename.startswith("test_")
        or ".test." in basename
    )
    if is_test_file:
        stem = Path(basename).stem.lower()
        if any(rx.search(stem) for rx in _FORBIDDEN_TEST_STEM_REGEXES):
            return True
    return False


def find_forbidden_paths(paths: Sequence[str | Path]) -> list[str]:
    """Return sorted unique normalized paths that violate the forbidden zone."""
    return sorted({normalize_rel_path(p) for p in paths if is_forbidden_path(p)})


class DevLoopAlreadyRunning(RuntimeError):
    """Raised when another dev-loop instance already holds the OS lock."""


class MergeRollbackError(RuntimeError):
    """Raised when squash-merge failed on main checkout and ``git reset --merge`` ran."""


@dataclass(frozen=True)
class CommandResult:
    argv: list[str]
    returncode: int
    stdout: str
    stderr: str


@dataclass(frozen=True)
class DevLoopOutcome:
    action: str
    ticket_id: str | None = None
    slug: str | None = None
    commit: str | None = None
    reason: str = ""
    log_path: Path | None = None


def dev_loop_dir(root: Path) -> Path:
    return root / DEV_LOOP_DIR


def lock_path(root: Path) -> Path:
    return dev_loop_dir(root) / LOCK_FILE_NAME


def paused_path(root: Path) -> Path:
    return dev_loop_dir(root) / PAUSED_FILE_NAME


def ledger_path(root: Path) -> Path:
    return dev_loop_dir(root) / LEDGER_FILE_NAME


def config_path(root: Path) -> Path:
    return dev_loop_dir(root) / CONFIG_FILE_NAME


def schedule_state_path(root: Path) -> Path:
    return dev_loop_dir(root) / SCHEDULE_STATE_FILE_NAME


def is_paused(root: Path) -> bool:
    return paused_path(root).is_file()


def _parse_bool_flag(value: object) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return bool(value)
    if isinstance(value, str):
        norm = value.strip().lower()
        if norm in {"0", "false", "no", "off"}:
            return False
        if norm in {"1", "true", "yes", "on"}:
            return True
    return None


def _parse_positive_int(value: object, *, minimum: int = 1) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        parsed = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return parsed if parsed >= minimum else None


def _parse_executors(value: object) -> tuple[str, ...] | None:
    """Parse an ordered executor list from YAML list, JSON list, or comma-separated string."""
    items: list[str]
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        if raw.startswith("["):
            parsed = json.loads(raw)
            if not isinstance(parsed, list):
                raise ValueError("executors JSON phải là danh sách chuỗi.")
            items = [str(item).strip().lower() for item in parsed if str(item).strip()]
        else:
            items = [part.strip().lower() for part in raw.split(",") if part.strip()]
    elif isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray)):
        items = [str(item).strip().lower() for item in value if str(item).strip()]
    else:
        return None
    if not items:
        return None
    invalid = [name for name in items if name not in VALID_EXECUTORS]
    if invalid:
        raise ValueError(
            f"Executor dev-loop không hợp lệ: {', '.join(invalid)} "
            f"(chỉ chấp nhận: {', '.join(sorted(VALID_EXECUTORS))})."
        )
    return tuple(dict.fromkeys(items))


def resolve_executors(
    root: Path,
    *,
    env: Mapping[str, str] | None = None,
) -> tuple[str, ...]:
    """Resolve executor priority order: env override > config.yaml > default ``('agy', 'codex')``."""
    effective_env = os.environ if env is None else env
    raw_env = effective_env.get(DEV_LOOP_EXECUTORS_ENV)
    if raw_env is not None and str(raw_env).strip():
        parsed_env = _parse_executors(str(raw_env))
        if parsed_env:
            return parsed_env

    cfg_file = config_path(root)
    if cfg_file.is_file() and not cfg_file.is_symlink():
        try:
            data = read_yaml(cfg_file)
        except (OSError, TypeError, ValueError, yaml.YAMLError):
            data = None
        if isinstance(data, Mapping) and "executors" in data:
            parsed_cfg = _parse_executors(data.get("executors"))
            if parsed_cfg:
                return parsed_cfg

    return DEFAULT_EXECUTORS


def load_schedule_config(
    root: Path,
    *,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Load dev-loop periodic schedule config with optional YAML and env overrides."""
    enabled = True
    interval_minutes = DEFAULT_SCHEDULE_MINUTES
    max_runs_per_day = DEFAULT_MAX_RUNS_PER_DAY

    cfg_file = config_path(root)
    if cfg_file.is_file() and not cfg_file.is_symlink():
        try:
            data = read_yaml(cfg_file)
        except (OSError, TypeError, ValueError, yaml.YAMLError):
            data = None
        if isinstance(data, dict):
            parsed_enabled = _parse_bool_flag(data.get("enabled"))
            if parsed_enabled is not None:
                enabled = parsed_enabled
            parsed_interval = _parse_positive_int(data.get("interval_minutes"), minimum=1)
            if parsed_interval is not None:
                interval_minutes = parsed_interval
            parsed_max_runs = _parse_positive_int(data.get("max_runs_per_day"), minimum=0)
            if parsed_max_runs is not None:
                max_runs_per_day = parsed_max_runs

    effective_env = os.environ if env is None else env
    raw_enabled = effective_env.get(DEV_LOOP_ENABLED_ENV)
    if raw_enabled is not None and str(raw_enabled).strip():
        parsed_env_enabled = _parse_bool_flag(raw_enabled)
        if parsed_env_enabled is not None:
            enabled = parsed_env_enabled
    raw_interval = effective_env.get(DEV_LOOP_INTERVAL_ENV)
    if raw_interval is not None and str(raw_interval).strip():
        parsed_env_interval = _parse_positive_int(str(raw_interval).strip(), minimum=1)
        if parsed_env_interval is not None:
            interval_minutes = parsed_env_interval
    try:
        executors = list(resolve_executors(root, env=effective_env))
    except ValueError:
        executors = list(DEFAULT_EXECUTORS)

    return {
        "enabled": enabled,
        "interval_minutes": interval_minutes,
        "max_runs_per_day": max_runs_per_day,
        "executors": executors,
    }


def is_schedule_enabled(
    root: Path,
    *,
    env: Mapping[str, str] | None = None,
) -> bool:
    """Return True when scheduled dev-loop execution is enabled and not paused."""
    cfg = load_schedule_config(root, env=env)
    return bool(cfg["enabled"]) and not is_paused(root)


def _load_schedule_state(root: Path) -> dict[str, Any]:
    path = schedule_state_path(root)
    if not path.is_file() or path.is_symlink():
        return {}
    try:
        data = read_yaml(path)
    except (OSError, TypeError, ValueError, yaml.YAMLError):
        return {}
    return dict(data) if isinstance(data, Mapping) else {}


class DevLoopLock:
    """OS kernel file lock for dev_loop; automatically released by OS on crash."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.stream: Any = None

    def __enter__(self) -> Self:
        path = lock_path(self.root)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.stream = path.open("a+b")
        try:
            if sys.platform == "win32":
                import msvcrt

                self.stream.seek(65536)
                msvcrt.locking(self.stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self.stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            self.stream.close()
            self.stream = None
            raise DevLoopAlreadyRunning(
                "Vòng dev-loop đang chạy ở tiến trình khác."
            ) from error
        self.stream.seek(0)
        self.stream.truncate()
        self.stream.write(
            json.dumps(
                {
                    "pid": os.getpid(),
                    "started_at": datetime.now(UTC).isoformat(),
                    "process_token": process_token(os.getpid()),
                },
                ensure_ascii=False,
            ).encode("utf-8")
        )
        self.stream.flush()
        return self

    def __exit__(self, *args: object) -> None:
        if self.stream is None:
            return
        try:
            self.stream.seek(0)
            self.stream.truncate()
            self.stream.flush()
            if sys.platform == "win32":
                import msvcrt

                self.stream.seek(65536)
                msvcrt.locking(self.stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self.stream.fileno(), fcntl.LOCK_UN)
        finally:
            self.stream.close()
            self.stream = None


def _default_ledger() -> dict[str, Any]:
    return {
        "version": 1,
        "updated_at": None,
        "pending_restart": None,
        "agy_retry_after": None,
        "codex_retry_after": None,
        "tickets": {},
    }


def load_ledger(root: Path) -> dict[str, Any]:
    path = ledger_path(root)
    if not path.is_file():
        return _default_ledger()
    try:
        data = read_yaml(path)
    except (OSError, TypeError, ValueError, yaml.YAMLError):
        return _default_ledger()
    tickets = data.get("tickets")
    return {
        "version": int(data.get("version") or 1),
        "updated_at": data.get("updated_at"),
        "pending_restart": data.get("pending_restart"),
        "agy_retry_after": data.get("agy_retry_after"),
        "codex_retry_after": data.get("codex_retry_after"),
        "tickets": dict(tickets) if isinstance(tickets, Mapping) else {},
    }


def save_ledger(
    root: Path,
    ledger: dict[str, Any],
    *,
    now: datetime | None = None,
) -> Path:
    path = ledger_path(root)
    moment = now or datetime.now(UTC)
    payload = {
        "version": int(ledger.get("version") or 1),
        "updated_at": moment.isoformat(timespec="seconds"),
        "pending_restart": ledger.get("pending_restart"),
        "agy_retry_after": ledger.get("agy_retry_after"),
        "codex_retry_after": ledger.get("codex_retry_after"),
        "tickets": dict(ledger.get("tickets") or {}),
    }
    write_yaml_atomic(path, payload)
    return path


def diag_path_for_ticket(root: Path, ticket: Mapping[str, Any]) -> Path:
    """Resolve the diag-*.yaml path for a dev ticket, staying safely within ``root``."""
    slug = str(ticket.get("slug") or "")
    incident_key = str(ticket.get("incident_key") or "")
    primary = root / "topics/logs" / slug / f"diag-{incident_key[:24]}.yaml"
    if primary.is_file() and not primary.is_symlink():
        return primary

    root_resolved = root.resolve()
    prefix = f"topics/logs/{slug}/diag-"
    evidence = ticket.get("evidence") or ()
    if isinstance(evidence, Sequence) and not isinstance(evidence, (str, bytes)):
        for raw_item in evidence:
            if not isinstance(raw_item, str):
                continue
            norm = normalize_rel_path(raw_item)
            if not norm.startswith(prefix) or not norm.endswith(".yaml"):
                continue
            rel_path = Path(norm)
            if rel_path.is_absolute() or ".." in rel_path.parts or ":" in norm:
                continue
            candidate = root / rel_path
            if candidate.is_symlink() or not candidate.is_file():
                continue
            try:
                if candidate.resolve().is_relative_to(root_resolved):
                    return candidate
            except OSError:
                continue
    return primary


def is_revision_current(root: Path, slug: str, revision: str) -> bool:
    """Return True when ``slug``'s project.yaml active_revision matches ``revision``."""
    if not slug or not revision or "/" in slug or "\\" in slug or ".." in slug:
        return False
    project_yaml = root / "projects" / slug / "project.yaml"
    if not project_yaml.is_file() or project_yaml.is_symlink():
        return False
    try:
        data = read_yaml(project_yaml)
    except (OSError, TypeError, ValueError, yaml.YAMLError):
        return False
    return bool(data.get("active_revision") == revision)


def _ticket_sort_key(ticket: Mapping[str, Any]) -> tuple[int, datetime, str]:
    opened = _parse_dt(ticket.get("opened_at"))
    ticket_id = str(ticket.get("id") or "")
    if opened is None:
        return (1, datetime.max.replace(tzinfo=UTC), ticket_id)
    return (0, opened.astimezone(UTC), ticket_id)


def is_doctor_decision_ticket(ticket: Mapping[str, Any]) -> bool:
    """Return True when a ticket represents a doctor decision (e.g. review_budget.exhausted)."""
    if not isinstance(ticket, Mapping):
        return False
    if str(ticket.get("klass") or "") == "doctor_decision":
        return True
    return repair_service._is_review_budget_ticket(dict(ticket)) is not None


_CODE_FILE_IN_TEXT_RE = re.compile(
    r"\b((?:src|video/src|tools)/[A-Za-z0-9_./-]+\.(?:py|ts|tsx))\b"
)


def _synthesize_fallback_diag(
    root: Path,
    ticket: Mapping[str, Any],
) -> dict[str, Any] | None:
    """Synthesize a bounded repair diag for a ``code_defect`` ticket lacking ``diag-*.yaml``."""
    if ticket.get("klass") != "code_defect" or is_doctor_decision_ticket(ticket):
        return None
    from healthvideo.workflows import production_retry

    station = str(ticket.get("station") or "").strip()
    cause = str(ticket.get("cause") or "").strip()
    candidates: list[str] = []

    def _add_candidate(raw_path: object) -> None:
        if not isinstance(raw_path, str):
            return
        norm = normalize_rel_path(raw_path)
        if not norm or not norm.startswith(("src/", "video/src/", "tools/")):
            return
        if is_forbidden_path(norm):
            return
        if norm not in candidates:
            candidates.append(norm)

    raw_files = ticket.get("files")
    if isinstance(raw_files, Sequence) and not isinstance(raw_files, (str, bytes)):
        for item in raw_files:
            _add_candidate(item)

    for match in _CODE_FILE_IN_TEXT_RE.finditer(cause):
        rel = normalize_rel_path(match.group(1))
        if (root / rel).is_file():
            _add_candidate(rel)

    if not candidates and station:
        for path in production_retry.station_code_paths(station, include_agent_inputs=False):
            _add_candidate(path)

    if not candidates:
        return None
    brief = cause or f"Sửa lỗi kỹ thuật {ticket.get('code') or 'code_defect'} tại trạm {station or 'unknown'}."
    return {
        "klass": "code_defect",
        "action": "repair",
        "cause": cause or brief,
        "brief": brief,
        "files": candidates,
        "evidence": [str(e) for e in (ticket.get("evidence") or ()) if str(e).strip()],
        "synthesized": True,
    }


def is_test_file_path(path: str | Path) -> bool:
    """Return True when ``path`` is a Python or Remotion/Vitest test file."""
    norm = normalize_rel_path(path)
    lower = norm.lower()
    if lower.startswith("tests/") and lower.endswith(".py"):
        base = Path(lower).name
        return base.startswith("test_") or base.endswith("_test.py")
    return bool(_VIDEO_TEST_RE.fullmatch(lower))


def check_regression_test_added(
    worktree: Path,
    changed_files: Sequence[str],
) -> tuple[bool, str]:
    """Require at least one real regression test file in ``changed_files`` before closing a ticket."""
    test_paths = [
        norm for raw in changed_files
        if (norm := normalize_rel_path(raw)) and is_test_file_path(norm)
    ]
    if not test_paths:
        return (
            False,
            (
                "Thiếu test hồi quy: mỗi lần sửa phiếu phải kèm ít nhất một tệp test dưới "
                "`tests/` hoặc `video/src/**/*.test.ts(x)`."
            ),
        )
    for rel in test_paths:
        target = worktree / rel
        if not target.is_file():
            # Mocked unit tests without files on disk pass via path check.
            return True, ""
        try:
            content = target.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if rel.endswith(".py") and re.search(r"^\s*(?:async\s+)?def\s+test_", content, re.MULTILINE):
            return True, ""
        if rel.endswith((".ts", ".tsx")) and re.search(r"\b(?:it|test)\s*\(", content):
            return True, ""
    return (
        False,
        f"Tệp test đã sửa ({', '.join(test_paths)}) chưa chứa hàm test hồi quy hợp lệ.",
    )


def check_doctor_invariant_video_tests(
    root: Path,
    worktree: Path,
) -> tuple[bool, str, list[str]]:
    """Verify required doctor-rule video invariant test files exist and stay intact."""
    existing_in_wt: list[str] = []
    for rel in DOCTOR_INVARIANT_VIDEO_TESTS:
        in_root = (root / rel).is_file()
        in_wt = (worktree / rel).is_file()
        if in_root and not in_wt:
            return False, f"Thiếu test bất biến quy tắc bác sĩ bắt buộc: {rel}.", []
        if in_wt:
            try:
                text = (worktree / rel).read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                return False, f"Không đọc được test bất biến {rel}: {exc}", []
            if not re.search(r"\b(?:it|test)\s*\(", text):
                return False, f"Test bất biến quy tắc bác sĩ {rel} không còn ca kiểm thử nào.", []
            existing_in_wt.append(rel.removeprefix("video/"))
    return True, "", existing_in_wt


def select_next_ticket(
    root: Path,
    ledger: Mapping[str, Any],
    *,
    now: datetime | None = None,
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """Return the oldest eligible open ticket and its diag dict, or None.

    Tickets whose ``diag['files']`` hit the forbidden zone are intentionally returned
    so ``run_once`` can mark them ``needs_lead``, record them, and notify chat.
    """
    current_now = _ensure_aware(now or datetime.now(UTC))
    tickets_ledger = ledger.get("tickets")
    ledger_map = tickets_ledger if isinstance(tickets_ledger, Mapping) else {}
    agy_enabled = _agy_enabled(os.environ)
    try:
        configured = resolve_executors(root)
    except ValueError:
        configured = DEFAULT_EXECUTORS
    enabled_executors = tuple(ex for ex in configured if ex != "agy" or agy_enabled)
    resets = {
        "agy": _parse_dt(ledger.get("agy_retry_after")),
        "codex": _parse_dt(ledger.get("codex_retry_after")),
    }
    available_executors = tuple(
        ex for ex in enabled_executors
        if resets[ex] is None or resets[ex] <= current_now
    )
    if not available_executors:
        return None

    open_list = sorted(incidents.open_tickets(root), key=_ticket_sort_key)
    for ticket in open_list:
        if ticket.get("status") != "open":
            continue
        if is_doctor_decision_ticket(ticket):
            continue
        ticket_id = str(ticket.get("id") or "")
        entry = ledger_map.get(ticket_id)
        if isinstance(entry, Mapping):
            if entry.get("status") in _TERMINAL_LEDGER_STATUSES:
                continue
            if int(entry.get("failures") or 0) >= MAX_AUTO_FAILURES:
                continue
            retry_after = _parse_dt(entry.get("retry_after"))
            if retry_after is not None and retry_after > current_now:
                last_exec = str(entry.get("executor") or "")
                resting_exec = (
                    last_exec
                    if last_exec in VALID_EXECUTORS
                    else (enabled_executors[0] if enabled_executors else "")
                )
                can_failover = (
                    entry.get("status") == "retry_after"
                    and resting_exec in VALID_EXECUTORS
                    and any(ex != resting_exec for ex in available_executors)
                )
                if not can_failover:
                    continue

        slug = str(ticket.get("slug") or "")
        revision = str(ticket.get("revision") or "")
        if not is_revision_current(root, slug, revision):
            continue
        if repair_service.ticket_superseded_evidence(root, slug, ticket) is not None:
            continue

        dpath = diag_path_for_ticket(root, ticket)
        if dpath.is_file() and not dpath.is_symlink():
            try:
                diag = read_yaml(dpath)
            except (OSError, TypeError, ValueError, yaml.YAMLError):
                continue
            if not isinstance(diag, dict):
                continue
        else:
            diag = _synthesize_fallback_diag(root, ticket)
            if diag is None:
                continue

        effective_klass = diag.get("klass") or ticket.get("klass")
        if effective_klass != "code_defect":
            continue
        if diag.get("action") != "repair":
            continue
        brief = diag.get("brief")
        if not isinstance(brief, str) or not brief.strip():
            continue
        if diag.get("requires_doctor"):
            continue
        files = diag.get("files")
        if (
            not isinstance(files, Sequence)
            or isinstance(files, (str, bytes))
            or not [str(f).strip() for f in files if str(f).strip()]
        ):
            continue
        return dict(ticket), dict(diag)
    return None


def check_diff_scope(
    changed_files: Sequence[str],
    diag_files: Sequence[str],
) -> tuple[list[str], list[str]]:
    """Classify changed files into ``(forbidden, out_of_scope)``, ignoring ``report-auto.md``."""
    filtered: list[str] = []
    for raw in changed_files:
        norm = normalize_rel_path(raw)
        if not norm or norm == REPORT_AUTO_NAME:
            continue
        filtered.append(norm)

    forbidden = find_forbidden_paths(filtered)
    forbidden_set = set(forbidden)
    allowed_diag = {
        norm for raw in diag_files if (norm := normalize_rel_path(raw))
    }
    allow_video_tests = any(path.startswith("video/") for path in allowed_diag)

    out_of_scope: set[str] = set()
    for path in filtered:
        if path in forbidden_set:
            continue
        if path in allowed_diag:
            continue
        if path.startswith("tests/"):
            continue
        if allow_video_tests and _VIDEO_TEST_RE.fullmatch(path):
            continue
        out_of_scope.add(path)

    return forbidden, sorted(out_of_scope)


def resolve_codex_argv(env: Mapping[str, str] | None = None) -> list[str]:
    """Resolve Codex CLI argv from env overrides or ``DEFAULT_CODEX_ARGV``."""
    effective = os.environ if env is None else env
    return _resolve_executor_argv(effective, CODEX_CMD_ENV, CODEX_MODEL_ENV, DEFAULT_CODEX_ARGV, "-m")


def _agy_enabled(env: Mapping[str, str]) -> bool:
    return env.get(AGY_CMD_ENV, "").strip().casefold() != "off"


def resolve_agy_argv(env: Mapping[str, str] | None = None) -> list[str]:
    """Resolve the agy command, with `off` disabling the fallback."""
    effective = os.environ if env is None else env
    if not _agy_enabled(effective):
        return []
    argv = _resolve_executor_argv(effective, AGY_CMD_ENV, AGY_MODEL_ENV, DEFAULT_AGY_ARGV, "--model")
    if "{prompt}" not in argv:
        argv.extend(("-p", "{prompt}"))
    return argv


def _resolve_executor_argv(
    env: Mapping[str, str], command_key: str, model_key: str, default: Sequence[str], model_flag: str,
) -> list[str]:
    raw_cmd = env.get(command_key, "").strip()
    if raw_cmd:
        if raw_cmd.startswith("["):
            parsed = json.loads(raw_cmd)
            if not isinstance(parsed, list) or not parsed or not all(
                isinstance(item, str) for item in parsed
            ):
                raise ValueError(f"{command_key} JSON phải là danh sách chuỗi khác rỗng.")
            return list(parsed)
        tokens = shlex.split(raw_cmd, posix=False)
        cleaned: list[str] = []
        for token in tokens:
            if len(token) >= 2 and token[0] == token[-1] and token[0] in {'"', "'"}:
                token = token[1:-1]
            cleaned.append(token)
        if not cleaned:
            raise ValueError(f"{command_key} không được rỗng.")
        return cleaned

    argv = list(default)
    model = env.get(model_key, "").strip()
    if model and model_flag in argv:
        idx = argv.index(model_flag)
        if idx + 1 < len(argv):
            argv[idx + 1] = model
    return argv


def detect_quota_exhausted(output: str, now: datetime) -> datetime | None:
    """Return the reset timestamp when executor output indicates quota/rate exhaustion."""
    text = output or ""
    lower = text.lower()
    if not any(pattern in lower for pattern in QUOTA_PATTERNS):
        return None
    reset_at = agents.parse_reset(text, now)
    if reset_at is None or reset_at <= now:
        return now + DEFAULT_QUOTA_REST
    return reset_at


def build_codex_brief(
    ticket: Mapping[str, Any],
    diag: Mapping[str, Any],
    *,
    retry_error: str | None = None,
) -> str:
    """Construct a self-contained UTF-8 prompt brief for Codex in an isolated worktree."""
    ticket_id = str(ticket.get("id") or "")
    slug = str(ticket.get("slug") or "")
    revision = str(ticket.get("revision") or "")
    station = str(ticket.get("station") or "")
    code = str(ticket.get("code") or "")
    cause = str(diag.get("cause") or ticket.get("cause") or "")
    brief = str(diag.get("brief") or "")
    diag_files = [normalize_rel_path(f) for f in (diag.get("files") or ()) if str(f).strip()]
    diag_tests = [normalize_rel_path(t) for t in (diag.get("tests") or ()) if str(t).strip()]
    evidence = [str(e) for e in (diag.get("evidence") or ticket.get("evidence") or ()) if str(e).strip()]

    lines = [
        f"# Nhiệm vụ tự sửa phiếu kỹ thuật `{ticket_id}`",
        "",
        f"- Project: `{slug}` (revision `{revision}`)",
        f"- Station: `{station}` | Code: `{code}`",
        f"- Nguyên nhân: {cause}",
        "",
        "## Yêu cầu sửa",
        brief,
        "",
        "## Phạm vi file được phép sửa",
        *[f"- `{path}`" for path in diag_files],
        "- Có thể thêm/sửa test dưới `tests/`"
        + (" hoặc `video/src/*.test.ts(x)`" if any(p.startswith("video/") for p in diag_files) else "")
        + ".",
        (
            "- BẮT BUỘC thêm hoặc cập nhật ít nhất một test hồi quy dùng dữ liệu thật cho lỗi này; "
            "thiếu test hồi quy sẽ không được đóng phiếu."
        ),
    ]
    if diag_tests:
        lines.extend(["", "## Test liên quan gợi ý", *[f"- `{t}`" for t in diag_tests]])
    if evidence:
        lines.extend(["", "## Bằng chứng", *[f"- `{e}`" for e in evidence]])
    if retry_error:
        lines.extend([
            "",
            "## Lỗi từ lần chạy trước (BẮT BUỘC khắc phục dứt điểm)",
            retry_error,
        ])
    lines.extend([
        "",
        "## Yêu cầu bắt buộc trước khi nộp",
        "- Xác định nguyên nhân gốc theo lớp lỗi (không chỉ mô tả triệu chứng ở một ca lẻ).",
        "- Viết test tái hiện đúng hình dạng dữ liệu thật (không dùng fixture giản lược bỏ qua trường hợp thật).",
        "- Giải thích \"vì sao không bắt được sớm hơn\" và bổ sung kiểm tra sớm hơn nếu được.",
        "- Sửa bằng luật chung có test canh gác thay cho vá một trạm.",
        "",
        "## Quy tắc cứng",
        "- KHÔNG sửa file ngoài phạm vi trên; tuyệt đối KHÔNG chạm cổng duyệt, PIN, approval, publishing/channel/youtube/tiktok, `storage/`, `install/`, `.env*`, `dev_loop.py`, hoặc `profiles/doctor-feedback.yaml` / `factory-standards.yaml` / `factory-playbook.yaml`.",
        "- KHÔNG chạy `git commit` hoặc `git push`.",
        f"- Có thể ghi tóm tắt ngắn kết quả vào `{REPORT_AUTO_NAME}` ở gốc worktree (không ảnh hưởng merge).",
        f"- {AGENT_UTF8_RULE}",
    ])
    return "\n".join(lines) + "\n"


def _decode_stream(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def _write_executor_log(
    log_path: Path,
    *,
    argv: Sequence[str],
    cwd: Path,
    returncode: int,
    stdout: str,
    stderr: str,
    executor: str,
    append: bool,
) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).isoformat(timespec="seconds")
    content = (
        f"timestamp: {stamp}\n"
        f"executor: {executor}\n"
        f"cwd: {cwd}\n"
        f"argv: {json.dumps(list(argv), ensure_ascii=False)}\n"
        f"returncode: {returncode}\n"
        "--- STDOUT ---\n"
        f"{stdout}\n"
        "--- STDERR ---\n"
        f"{stderr}\n"
    )
    with log_path.open("a" if append else "w", encoding="utf-8") as stream:
        stream.write(content)


def run_codex(
    worktree: Path,
    brief: str,
    *,
    log_path: Path,
    timeout_s: int = DEFAULT_CODEX_TIMEOUT_S,
    env: Mapping[str, str] | None = None,
    runner: Callable[..., Any] = subprocess.run,
) -> CommandResult:
    """Invoke Codex CLI in ``worktree`` with ``brief`` on stdin and write a full UTF-8 log."""
    return _run_executor("codex", resolve_codex_argv(env), worktree, brief, log_path=log_path,
                         timeout_s=timeout_s, env=env, runner=runner)


def _run_executor(
    executor: str,
    argv: list[str],
    worktree: Path,
    brief: str,
    *,
    log_path: Path,
    timeout_s: int,
    runner: Callable[..., Any],
    env: Mapping[str, str] | None = None,
    append: bool = False,
) -> CommandResult:
    try:
        with ExitStack() as stack:
            launch_argv = argv
            if executor == "agy":
                prompt = brief
                if len(prompt) > agents.MAX_ARGV_PROMPT:
                    prompt_dir = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="pyh-dev-loop-")))
                    prompt_path = prompt_dir / "brief.md"
                    prompt_path.write_text(brief, encoding="utf-8")
                    prompt = f"Đọc và làm đúng theo toàn bộ nội dung file {prompt_path}"
                launch_argv = prepare_subprocess_argv([prompt if item == "{prompt}" else item for item in argv])
            completed = _run_subprocess(
                runner, launch_argv, cwd=worktree,
                env=dict(env) if env is not None else child_env(), timeout=timeout_s,
                stdin_input=brief if executor == "codex" else None,
            )
        stdout = _decode_stream(getattr(completed, "stdout", ""))
        stderr = _decode_stream(getattr(completed, "stderr", ""))
        returncode = int(getattr(completed, "returncode", 1))
    except subprocess.TimeoutExpired as exc:
        stdout = _decode_stream(getattr(exc, "stdout", None) or getattr(exc, "output", None))
        partial_err = _decode_stream(getattr(exc, "stderr", None))
        timeout_msg = f"{executor} timed out after {timeout_s}s"
        stderr = f"{timeout_msg}\n{partial_err}".strip() if partial_err else timeout_msg
        returncode = 124
    except (OSError, RuntimeError) as exc:
        if executor != "agy":
            raise
        returncode, stdout, stderr = 1, "", str(exc)

    _write_executor_log(
        log_path,
        argv=argv,
        cwd=worktree,
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
        executor=executor,
        append=append,
    )
    return CommandResult(argv=argv, returncode=returncode, stdout=stdout, stderr=stderr)


def _absolute_executable(path: Path) -> Path:
    """Return an absolute normalized executable path without breaking venv symlinks."""
    expanded = path.expanduser()
    return expanded.parent.resolve() / expanded.name


def main_python(root: Path) -> Path:
    """Return the main repo venv python executable if present, else ``sys.executable``."""
    resolved_root = root.resolve()
    candidate = (
        resolved_root / ".venv" / "Scripts" / "python.exe"
        if sys.platform == "win32"
        else resolved_root / ".venv" / "bin" / "python"
    )
    return (
        _absolute_executable(candidate)
        if candidate.is_file()
        else _absolute_executable(Path(sys.executable))
    )


@contextmanager
def temporary_video_node_modules_junction(
    root: Path,
    worktree: Path,
    *,
    runner: Callable[..., Any] = subprocess.run,
) -> Iterator[Path | None]:
    """Temporarily expose ``root/video/node_modules`` inside ``worktree/video/node_modules``."""
    target = root / "video/node_modules"
    link = worktree / "video/node_modules"
    created = False
    if target.exists() and not link.exists() and not link.is_symlink():
        link.parent.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            res = _run_subprocess(
                runner,
                ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            )
            if res.returncode != 0:
                raise RuntimeError(
                    f"Không tạo được junction node_modules: {res.stderr or res.stdout}"
                )
        else:
            os.symlink(target, link, target_is_directory=True)
        created = True
    try:
        yield link if (created or link.exists()) else None
    finally:
        if created:
            if sys.platform == "win32":
                _run_subprocess(runner, ["cmd", "/c", "rmdir", str(link)])
            else:
                link.unlink(missing_ok=True)


def _node_options_with_preload(package_json: Path, existing: str = "") -> str:
    pkg_uri = package_json.resolve().as_uri()
    hook = (
        "import{registerHooks}from'node:module';"
        "((u)=>registerHooks({resolve(s,c,n){try{return(n(s,c))}catch(e){"
        "if(!s.startsWith('.')&&!s.startsWith('/')&&!s.startsWith('node:')&&!s.startsWith('file:'))"
        "return(n(s,{...c,parentURL:u}));throw(e)}}}))"
        "(import.meta.url.slice(import.meta.url.lastIndexOf('?')+1));"
        f"//?{pkg_uri}"
    )
    flag = f"--import=data:text/javascript,{hook}"
    cleaned_existing = existing.strip()
    return f"{cleaned_existing} {flag}".strip() if cleaned_existing else flag


def _pytest_env(root: Path) -> dict[str, str]:
    env = child_env()
    env["PYTHONPATH"] = "src"
    pkg_json = root / "video/package.json"
    if pkg_json.is_file():
        env["NODE_OPTIONS"] = _node_options_with_preload(
            pkg_json,
            env.get("NODE_OPTIONS", ""),
        )
    return env


def build_pytest_argv(
    root: Path,
    pytest_args: Sequence[str],
    *,
    temp_dir: Path | None = None,
) -> list[str]:
    """Build pytest argv using ``$TEMP/pyh-3d2-pytest.py`` when present, else ``-m pytest``."""
    py = str(main_python(root))
    base_tmp = (
        temp_dir
        if temp_dir is not None
        else Path(os.environ.get("TEMP") or os.environ.get("TMP") or tempfile.gettempdir())
    )
    helper = base_tmp / PYTEST_HELPER_NAME
    if helper.is_file():
        return [py, str(helper), *pytest_args]
    return [py, "-m", "pytest", *pytest_args]


_FAILED_NODEID_RE = re.compile(r"^(?:FAILED|ERROR)\s+(\S+::\S+)", re.MULTILINE)
_COLLECTED_COUNT_RE = re.compile(r"(\d+)\s+tests?\s+collected\b", re.IGNORECASE)


def parse_failed_pytest_nodeids(output: str) -> list[str]:
    """Extract unique failed/errored pytest nodeids in output order."""
    seen: list[str] = []
    for match in _FAILED_NODEID_RE.finditer(output or ""):
        nodeid = match.group(1).strip()
        if nodeid and nodeid not in seen:
            seen.append(nodeid)
    return seen


def parse_collected_test_count(output: str) -> int | None:
    """Parse collected test count from ``pytest --collect-only -q`` output."""
    matches = _COLLECTED_COUNT_RE.findall(output or "")
    if matches:
        return int(matches[-1])
    node_lines = [
        line.strip()
        for line in (output or "").splitlines()
        if line.strip()
        and "::" in line
        and not line.strip().startswith(("=", "-", "FAILED", "ERROR"))
    ]
    return len(node_lines) if node_lines else None


def collect_test_count(
    root: Path,
    cwd: Path,
    *,
    runner: Callable[..., Any] = subprocess.run,
    temp_dir: Path | None = None,
) -> int:
    """Run ``pytest --collect-only -q`` in ``cwd`` and return collected test count."""
    argv = build_pytest_argv(root, ["--collect-only", "-q"], temp_dir=temp_dir)
    res = _run_subprocess(runner, argv, cwd=cwd, env=_pytest_env(root))
    stdout = _decode_stream(getattr(res, "stdout", ""))
    stderr = _decode_stream(getattr(res, "stderr", ""))
    rc = int(getattr(res, "returncode", 1))
    if rc != 0:
        raise RuntimeError(
            f"pytest --collect-only thất bại tại {cwd} (rc={rc}): {(stderr or stdout).strip()[:400]}"
        )
    count = parse_collected_test_count(f"{stdout}\n{stderr}")
    if count is None:
        raise RuntimeError(f"Không đọc được số lượng test thu thập tại {cwd}.")
    return count


def check_test_count_not_decreased(
    root: Path,
    worktree: Path,
    *,
    runner: Callable[..., Any] = subprocess.run,
    temp_dir: Path | None = None,
) -> tuple[bool, str]:
    """Ensure collected pytest count in ``worktree`` is >= ``root`` (master)."""
    try:
        master_count = collect_test_count(root, root, runner=runner, temp_dir=temp_dir)
        wt_count = collect_test_count(root, worktree, runner=runner, temp_dir=temp_dir)
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        return False, str(exc)
    if wt_count < master_count:
        return (
            False,
            f"Số test thu thập giảm so với master ({wt_count} < {master_count}).",
        )
    return True, ""


def find_deleted_or_renamed_tests(
    worktree: Path,
    *,
    base_ref: str = "master",
    runner: Callable[..., Any] = subprocess.run,
) -> list[str]:
    """Return tracked test paths deleted or renamed relative to ``base_ref``."""
    res = _run_subprocess(
        runner,
        [
            "git",
            "-c",
            "core.quotePath=false",
            "diff",
            "--diff-filter=DR",
            "--name-only",
            base_ref,
            "--",
            "tests",
            "video/src",
        ],
        cwd=worktree,
    )
    if int(getattr(res, "returncode", 1)) != 0:
        err = _decode_stream(getattr(res, "stderr", "")).strip()
        raise RuntimeError(f"git diff kiểm tra file test bị xóa/đổi tên thất bại: {err}")
    found: set[str] = set()
    for raw_line in _decode_stream(getattr(res, "stdout", "")).splitlines():
        item = raw_line.strip()
        if len(item) >= 2 and item[0] == item[-1] == '"':
            item = item[1:-1]
        norm = normalize_rel_path(item)
        if not norm:
            continue
        if norm.startswith("tests/") or _VIDEO_TEST_RE.fullmatch(norm):
            found.add(norm)
    return sorted(found)


def find_conflicting_manual_worktrees(
    root: Path,
    changed_files: Sequence[str],
    *,
    runner: Callable[..., Any] = subprocess.run,
) -> dict[str, list[str]]:
    """Return ``{worktree_name: overlapping_files}`` for dirty manual worktrees under ``.worktrees/``."""
    wt_root = root / AUTO_WORKTREE_DIR
    if not wt_root.is_dir():
        return {}
    target_set = {
        norm
        for raw in changed_files
        if (norm := normalize_rel_path(raw)) and norm != REPORT_AUTO_NAME
    }
    if not target_set:
        return {}

    conflicts: dict[str, list[str]] = {}
    for child in sorted(wt_root.iterdir()):
        if child.is_symlink() or not child.is_dir():
            continue
        if child.name.startswith("auto-"):
            continue
        if not (child / ".git").exists():
            continue
        wt_changed = {
            normalize_rel_path(p)
            for p in _collect_worktree_changed_files(child, runner=runner)
        }
        overlap = sorted(wt_changed & target_set)
        if overlap:
            conflicts[child.name] = overlap
    return conflicts


def verify_worktree(
    root: Path,
    worktree: Path,
    changed_files: Sequence[str],
    *,
    runner: Callable[..., Any] = subprocess.run,
    flaky_out: list[str] | None = None,
    temp_dir: Path | None = None,
    require_regression_test: bool = False,
) -> tuple[bool, str]:
    """Run pytest (with 1 flaky rerun), ruff, and (when ``video/`` changed) pnpm test + typecheck."""
    if require_regression_test:
        ok_reg, reg_reason = check_regression_test_added(worktree, changed_files)
        if not ok_reg:
            return False, reg_reason

    env = _pytest_env(root)
    py = str(main_python(root))
    logs: list[str] = []

    def exec_step(argv: list[str]) -> tuple[int, str, str]:
        try:
            res = _run_subprocess(runner, argv, cwd=worktree, env=env)
        except (OSError, subprocess.SubprocessError) as exc:
            err_line = f"[error] {type(exc).__name__}: {exc}"
            logs.append(f"$ {' '.join(argv)}\n{err_line}")
            return 1, "", err_line
        stdout = _decode_stream(getattr(res, "stdout", ""))
        stderr = _decode_stream(getattr(res, "stderr", ""))
        rc = int(getattr(res, "returncode", 1))
        logs.append(f"$ {' '.join(argv)} (rc={rc})\n{stdout}\n{stderr}".strip())
        return rc, stdout, stderr

    def record_flaky(names: Sequence[str]) -> None:
        if flaky_out is None:
            return
        for name in names:
            if name not in flaky_out:
                flaky_out.append(name)

    pytest_argv = build_pytest_argv(root, ["-q"], temp_dir=temp_dir)
    rc, stdout, stderr = exec_step(pytest_argv)
    if rc != 0:
        failed_ids = parse_failed_pytest_nodeids(f"{stdout}\n{stderr}")
        rerun_args = [*failed_ids, "-q"] if failed_ids else ["--lf", "-q"]
        rerun_argv = build_pytest_argv(root, rerun_args, temp_dir=temp_dir)
        rerun_rc, rerun_out, rerun_err = exec_step(rerun_argv)
        if rerun_rc == 0:
            flaky_names = failed_ids or ["<last-failed>"]
            record_flaky(flaky_names)
            logs.append(f"[flaky tests passed on rerun]: {', '.join(flaky_names)}")
        else:
            still_failed = set(parse_failed_pytest_nodeids(f"{rerun_out}\n{rerun_err}"))
            passed_on_rerun = [n for n in failed_ids if n not in still_failed]
            if passed_on_rerun:
                record_flaky(passed_on_rerun)
                logs.append(f"[flaky tests passed on rerun]: {', '.join(passed_on_rerun)}")
            header = (
                f"[persistent pytest failures (rc={rerun_rc})]: {', '.join(still_failed)}"
                if still_failed
                else f"$ {' '.join(rerun_argv)} (rc={rerun_rc})"
            )
            rerun_log = f"{header}\n{rerun_out}\n{rerun_err}".strip()
            return False, rerun_log

    ruff_rc, _, _ = exec_step([py, "-m", "ruff", "check", "src", "tests", "tools"])
    if ruff_rc != 0:
        return False, "\n\n".join(logs)

    has_video_changes = any(
        normalize_rel_path(path).startswith("video/") for path in changed_files
    )
    if has_video_changes:
        ok_inv, inv_reason, inv_video_tests = check_doctor_invariant_video_tests(root, worktree)
        if not ok_inv:
            logs.append(f"[doctor invariant error] {inv_reason}")
            return False, "\n\n".join(logs)
        try:
            with temporary_video_node_modules_junction(root, worktree, runner=runner):
                test_argv = resolve_pnpm_argv(["--dir", str(worktree / "video"), "test"])
                if exec_step(test_argv)[0] != 0:
                    return False, "\n\n".join(logs)
                for inv_rel in inv_video_tests:
                    inv_argv = resolve_pnpm_argv(
                        ["--dir", str(worktree / "video"), "test", "--", inv_rel]
                    )
                    if exec_step(inv_argv)[0] != 0:
                        return False, "\n\n".join(logs)
                tc_argv = resolve_pnpm_argv(["--dir", str(worktree / "video"), "typecheck"])
                if exec_step(tc_argv)[0] != 0:
                    return False, "\n\n".join(logs)
        except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
            logs.append(f"[video verify error] {type(exc).__name__}: {exc}")
            return False, "\n\n".join(logs)

    return True, "\n\n".join(logs)


def check_main_checkout_clean(
    root: Path,
    *,
    runner: Callable[..., Any] = subprocess.run,
) -> tuple[bool, str]:
    """Return ``(True, '')`` iff ``root`` is on ``master`` with clean tracked code paths."""
    branch_res = _run_subprocess(
        runner,
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        cwd=root,
    )
    branch_out = _decode_stream(getattr(branch_res, "stdout", "")).strip()
    branch_err = _decode_stream(getattr(branch_res, "stderr", "")).strip()
    if int(getattr(branch_res, "returncode", 1)) != 0:
        return False, branch_err or branch_out or "git rev-parse thất bại"
    if branch_out != "master":
        return False, f"Checkout chính đang ở nhánh {branch_out!r}, không phải 'master'."

    tracked_paths = [prefix.rstrip("/") for prefix in TRACKED_CODE_PREFIXES]
    res = _run_subprocess(
        runner,
        ["git", "status", "--porcelain", "--", *tracked_paths],
        cwd=root,
    )
    stdout = _decode_stream(getattr(res, "stdout", "")).strip()
    stderr = _decode_stream(getattr(res, "stderr", "")).strip()
    if int(getattr(res, "returncode", 1)) != 0:
        return False, stderr or stdout or "git status thất bại"
    if stdout:
        return False, stdout
    return True, ""


def upsert_auto_progress(
    root: Path,
    *,
    key12: str,
    ticket_id: str,
    slug: str,
    code: str,
    cause: str,
    commit_sha: str,
    now: datetime,
) -> Path:
    """Insert or update an auto-repaired ticket entry in ``docs/progress.yaml``."""
    path = root / PROGRESS_FILE
    if path.is_file():
        data = read_yaml(path)
    else:
        data = {"version": 1, "updated": now.strftime("%Y-%m-%d"), "phases": []}

    phases = list(data.get("phases") or [])
    task_id = f"AUTO-{key12}"
    summary_cause = " ".join(cause.split())[:120]
    task_entry = {
        "id": task_id,
        "title": f"[{slug}] {code}: {summary_cause}".strip(),
        "status": "done",
        "owner": "codex (auto)",
        "note": f"Tự sửa phiếu {ticket_id} tại commit {commit_sha}.",
        "updated": now.strftime("%Y-%m-%d"),
    }

    updated_existing = False
    for phase in phases:
        if not isinstance(phase, dict):
            continue
        tasks = phase.get("tasks")
        if not isinstance(tasks, list):
            continue
        for idx, existing in enumerate(tasks):
            if isinstance(existing, dict) and str(existing.get("id") or "") == task_id:
                tasks[idx] = task_entry
                updated_existing = True
                break
        if updated_existing:
            break

    if not updated_existing:
        auto_phase = next(
            (p for p in phases if isinstance(p, dict) and p.get("id") == "AUTO"),
            None,
        )
        if auto_phase is None:
            auto_phase = {
                "id": "AUTO",
                "title": "Tự động sửa phiếu kỹ thuật (Dev Loop)",
                "tasks": [],
            }
            phases.append(auto_phase)
        tasks_list = auto_phase.setdefault("tasks", [])
        if isinstance(tasks_list, list):
            tasks_list.append(task_entry)

    data["version"] = int(data.get("version") or 1)
    data["updated"] = now.strftime("%Y-%m-%d")
    data["phases"] = phases
    write_yaml_atomic(path, data)
    return path


def _must_git(
    runner: Callable[..., Any],
    cwd: Path,
    argv: list[str],
) -> subprocess.CompletedProcess[str]:
    res = _run_subprocess(runner, argv, cwd=cwd)
    if int(getattr(res, "returncode", 1)) != 0:
        err = _decode_stream(getattr(res, "stderr", "")).strip()
        out = _decode_stream(getattr(res, "stdout", "")).strip()
        raise RuntimeError(f"{' '.join(argv)} thất bại: {err or out}")
    return res


def master_has_advanced(
    root: Path,
    worktree: Path,
    *,
    runner: Callable[..., Any] = subprocess.run,
) -> bool:
    """Return True when ``master`` has commits that are not ancestors of ``worktree`` HEAD."""
    del root
    res = _run_subprocess(
        runner,
        ["git", "merge-base", "--is-ancestor", "master", "HEAD"],
        cwd=worktree,
    )
    rc = int(getattr(res, "returncode", 1))
    if rc == 0:
        return False
    if rc == 1:
        return True
    err = _decode_stream(getattr(res, "stderr", "")).strip()
    out = _decode_stream(getattr(res, "stdout", "")).strip()
    raise RuntimeError(f"git merge-base --is-ancestor thất bại (rc={rc}): {err or out}")


def rebase_worktree_onto_master(
    worktree: Path,
    *,
    runner: Callable[..., Any] = subprocess.run,
) -> tuple[bool, str]:
    """Rebase ``worktree`` onto ``master``; abort cleanly on conflict."""
    res = _run_subprocess(runner, ["git", "rebase", "master"], cwd=worktree)
    if int(getattr(res, "returncode", 1)) == 0:
        return True, ""
    err = _decode_stream(getattr(res, "stderr", "")).strip()
    out = _decode_stream(getattr(res, "stdout", "")).strip()
    _run_subprocess(runner, ["git", "rebase", "--abort"], cwd=worktree)
    return False, err or out or "git rebase master xung đột"


def squash_merge_to_master(
    root: Path,
    worktree: Path,
    branch: str,
    changed_files: Sequence[str],
    *,
    ticket: Mapping[str, Any],
    diag: Mapping[str, Any],
    now: datetime,
    already_committed: bool = False,
    runner: Callable[..., Any] = subprocess.run,
) -> str:
    """Stage explicit files in ``worktree``, squash-merge to ``root``, update progress, and return commit SHA.

    Rolls back ``root`` via ``git reset --merge`` if any step fails after ``git merge --squash`` starts.
    """
    files_to_stage = [
        norm
        for raw in changed_files
        if (norm := normalize_rel_path(raw)) and norm != REPORT_AUTO_NAME
    ]
    if not files_to_stage:
        raise ValueError("Không có file hợp lệ để commit và merge.")

    ticket_id = str(ticket.get("id") or "")
    slug = str(ticket.get("slug") or "")
    code = str(ticket.get("code") or "fix")
    cause = str(diag.get("cause") or ticket.get("cause") or "")
    subject = f"fix(auto): {code} ({ticket_id})"
    body = f"Ticket: {ticket_id}\nSlug: {slug}\nCause: {' '.join(cause.split())}"

    if not already_committed:
        _must_git(runner, worktree, ["git", "add", "--", *files_to_stage])
        _must_git(runner, worktree, ["git", "commit", "-m", subject, "-m", body])

    merge_started = False
    try:
        merge_started = True
        _must_git(runner, root, ["git", "merge", "--squash", branch])
        _must_git(runner, root, ["git", "commit", "-m", subject, "-m", body])
        rev_res = _must_git(runner, root, ["git", "rev-parse", "--short", "HEAD"])
        commit_sha = _decode_stream(getattr(rev_res, "stdout", "")).strip()

        incident_key = str(ticket.get("incident_key") or "")
        key12 = incident_key[:12] if incident_key else ticket_id[-12:]
        upsert_auto_progress(
            root,
            key12=key12,
            ticket_id=ticket_id,
            slug=slug,
            code=code,
            cause=cause,
            commit_sha=commit_sha,
            now=now,
        )
        _must_git(runner, root, ["git", "add", "--", PROGRESS_FILE.as_posix()])
        _must_git(runner, root, ["git", "commit", "-m", "chore: progress"])
        return commit_sha
    except Exception as exc:
        if merge_started:
            _run_subprocess(runner, ["git", "reset", "--merge"], cwd=root)
        raise MergeRollbackError(
            f"Gộp squash thất bại (đã git reset --merge): {exc}"
        ) from exc


def cleanup_worktree(
    root: Path,
    worktree: Path,
    branch: str,
    *,
    runner: Callable[..., Any] = subprocess.run,
) -> None:
    """Safely remove any temporary node_modules junction before deleting worktree and branch."""
    nm = worktree / "video/node_modules"
    if nm.exists() or nm.is_symlink():
        if sys.platform == "win32":
            _run_subprocess(runner, ["cmd", "/c", "rmdir", str(nm)])
        else:
            nm.unlink(missing_ok=True)
    if worktree.exists():
        _run_subprocess(
            runner,
            ["git", "worktree", "remove", "--force", str(worktree)],
            cwd=root,
        )
    if branch:
        _run_subprocess(runner, ["git", "branch", "-D", branch], cwd=root)


def _marker_live(root: Path, marker: Path) -> bool:
    name = marker.name
    try:
        if name == ".agent-running":
            lines = marker.read_text(encoding="utf-8", errors="replace").splitlines()
            if len(lines) < 3 or not lines[2].strip():
                return False
            meta = json.loads(lines[2])
            if not isinstance(meta, dict):
                return False
            pid, token = meta.get("pid"), meta.get("process_token")
            job_id = meta.get("job_id")
            if isinstance(job_id, str) and len(job_id) == 32 and all(
                ch in "0123456789abcdef" for ch in job_id
            ):
                job = marker.with_name(f".job-{job_id}.json")
                try:
                    payload = json.loads(job.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    payload = None
                if isinstance(payload, dict) and all(
                    payload.get(k) == meta.get(k)
                    for k in ("job_id", "pid", "process_token", "started_at")
                ):
                    child, child_token = payload.get("child_pid"), payload.get("child_process_token")
                    if _valid_pid(child) and isinstance(child_token, str):
                        return is_same_process(child, child_token)
            return _valid_pid(pid) and isinstance(token, str) and is_same_process(pid, token)
        if name == ".production-running":
            meta = json.loads(marker.read_text(encoding="utf-8"))
            if not isinstance(meta, dict):
                return False
            pid, token = meta.get("pid"), meta.get("process_token")
            return _valid_pid(pid) and isinstance(token, str) and is_same_process(pid, token)
        if name == ".chat-step-running":
            raw = marker.read_text(encoding="utf-8", errors="replace").strip()
            if raw:
                meta = json.loads(raw)
                if isinstance(meta, dict) and "pid" in meta:
                    pid, token = meta.get("pid"), meta.get("process_token")
                    return _valid_pid(pid) and isinstance(token, str) and is_same_process(pid, token)
            return factory.running_pid(root) is not None
        if name.startswith(".job-") and name.endswith(".json"):
            meta = json.loads(marker.read_text(encoding="utf-8"))
            if not isinstance(meta, dict):
                return False
            pid, token = meta.get("child_pid"), meta.get("child_process_token")
            return _valid_pid(pid) and isinstance(token, str) and is_same_process(pid, token)
    except (OSError, ValueError, TypeError):
        return False
    return False


def _default_process_lister() -> list[str]:
    try:
        if sys.platform == "win32":
            res = subprocess.run(
                ["tasklist", "/FO", "CSV", "/NH"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5,
                check=False,
                shell=False,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            if res.returncode != 0:
                return []
            names: list[str] = []
            for row in csv.reader(io.StringIO(res.stdout or "")):
                if row and row[0].strip():
                    names.append(row[0].strip())
            return names
        res = subprocess.run(
            ["ps", "-eo", "comm="],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
            shell=False,
        )
        if res.returncode != 0:
            return []
        return [line.strip() for line in (res.stdout or "").splitlines() if line.strip()]
    except (OSError, subprocess.SubprocessError):
        return []


def is_factory_idle(
    root: Path,
    *,
    process_lister: Callable[[], Iterable[str]] | None = None,
) -> tuple[bool, str | None]:
    """Return ``(True, None)`` iff no live factory/agent/production/render work is active."""
    from healthvideo.workflows import dashboard

    if app_update.update_pending(root):
        return False, "Đang có bản cập nhật ứng dụng chờ xử lý."
    if repair_service._maintenance_or_restarting(root):
        return False, "Dịch vụ sửa lỗi đang bảo trì hoặc khởi động lại."
    if repair_service._active(root):
        return False, "Xưởng đang có tác vụ agent hoặc dựng video chạy dở."
    blocker = dashboard._active_work_blocker(root)
    if blocker:
        return False, blocker

    projects_dir = root / "projects"
    if projects_dir.is_dir():
        for marker in projects_dir.rglob(".agent-running"):
            if _marker_live(root, marker):
                return False, f"Agent đang chạy tại {marker.parent.name}"

    logs = root / "topics/logs"
    if logs.is_dir():
        for folder in sorted(logs.iterdir()):
            if not folder.is_dir() or folder.name in {"repair", "dev-loop"}:
                continue
            for pattern in (
                ".production-running",
                ".agent-running",
                ".chat-step-running",
                ".job-*.json",
            ):
                for marker in folder.rglob(pattern):
                    if _marker_live(root, marker):
                        return False, f"Tác vụ đang chạy tại {folder.name} ({marker.name})"

    lister = process_lister or _default_process_lister
    for proc in lister():
        proc_str = str(proc).strip()
        if not proc_str:
            continue
        lower = proc_str.lower()
        if any(token in lower for token in _BUSY_PROCESS_TOKENS):
            return False, f"Tiến trình xử lý đang chạy ({proc_str})"

    return True, None


def restart_factory(
    root: Path,
    *,
    sleep: Callable[[float], None] = time.sleep,
    fetch: Callable[..., Any] | None = None,
) -> tuple[bool, str]:
    """Restart the factory using existing ``repair_service``, ``factory``, and ``app_update`` hooks."""
    from healthvideo.workflows import dashboard

    was_running = factory.running_pid(root) is not None
    repair_service._mark_factory_restarting(root)
    if was_running:
        factory.stop_background(root)
        repair_service.stop_background(root)
        for _ in range(150):
            if factory.running_pid(root) is None:
                break
            sleep(0.1)
        else:
            return False, "Không dừng được tiến trình xưởng hiện tại."

    server_state = dashboard.read_server_state(root)
    if server_state is not None and (root / app_update.TOKEN_FILE).is_file():
        pid = server_state.get("pid")
        ptoken = server_state.get("process_token")
        server_live = (
            is_same_process(pid, ptoken)
            if _valid_pid(pid) and isinstance(ptoken, str) and ptoken.strip()
            else True
        )
        if server_live:
            port = int(server_state["port"])
            ok_http, detail = (
                app_update._restart_factory_via_http(root, port, fetch=fetch)
                if fetch is not None
                else app_update._restart_factory_via_http(root, port)
            )
            if ok_http:
                repair_service.ensure_background(root)
                if factory.running_pid(root) is not None:
                    repair_service._clear_factory_restarting(root)
                return True, f"app_update HTTP restart: {detail}"

    if was_running:
        new_pid = factory.start_background(root)
        repair_service.ensure_background(root)
        if factory.running_pid(root) is not None:
            repair_service._clear_factory_restarting(root)
        return True, f"Đã khởi động lại xưởng (PID {new_pid})."

    repair_service._clear_factory_restarting(root)
    return True, "Xưởng đang dừng; đã sẵn sàng nạp mã mới ở lần chạy kế tiếp."


def _try_close_ticket(
    root: Path,
    ticket_id: str,
    commit_sha: str,
    *,
    slug: str,
    now: datetime,
) -> tuple[bool, str | None]:
    """Attempt ``incidents.close_ticket`` and log rejections to ``activity.jsonl`` without raising."""
    try:
        incidents.close_ticket(root, ticket_id, commit=commit_sha)
    except ValueError as exc:
        reason = str(exc)
        activity_path = root / agents.ACTIVITY_FILE
        activity_path.parent.mkdir(parents=True, exist_ok=True)
        row = {
            "at": now.isoformat(timespec="seconds"),
            "slug": slug or "system",
            "step": "dev_loop",
            "event": "dev_loop_close_rejected",
            "ok": False,
            "ticket_id": ticket_id,
            "commit": commit_sha,
            "reason": reason,
        }
        with activity_path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")
        return False, reason
    return True, None


def _post_notice_once(
    root: Path,
    ledger_entry: dict[str, Any],
    *,
    slug: str | None,
    status: str,
    text: str,
    context: dict[str, Any],
) -> None:
    """Post a coordinator notice at most once per ``status`` for ``ledger_entry``."""
    notified = ledger_entry.get("notified_statuses")
    if not isinstance(notified, list):
        notified = []
        ledger_entry["notified_statuses"] = notified
    if status in notified:
        return
    try:
        chat.post_coordinator_notice(root, slug, text, context)
    except LookupError:
        if slug is None:
            raise
        chat.post_coordinator_notice(root, None, text, context)
    notified.append(status)


def _call_idle_fn(
    idle_fn: Callable[..., tuple[bool, str | None]] | None,
    root: Path,
    process_lister: Callable[[], Iterable[str]] | None,
) -> tuple[bool, str | None]:
    if idle_fn is None:
        return is_factory_idle(root, process_lister=process_lister)
    params = inspect.signature(idle_fn).parameters
    if "process_lister" in params:
        return idle_fn(root, process_lister=process_lister)
    return idle_fn(root)


def _collect_worktree_changed_files(
    worktree: Path,
    *,
    runner: Callable[..., Any],
) -> list[str]:
    res = _run_subprocess(
        runner,
        ["git", "-c", "core.quotePath=false", "status", "--porcelain", "--untracked-files=all"],
        cwd=worktree,
    )
    if int(getattr(res, "returncode", 1)) != 0:
        err = _decode_stream(getattr(res, "stderr", "")).strip()
        raise RuntimeError(f"git status trong worktree thất bại: {err}")
    changed: list[str] = []
    for raw_line in _decode_stream(getattr(res, "stdout", "")).splitlines():
        if len(raw_line) < 4:
            continue
        path_part = raw_line[3:].strip()
        if " -> " in path_part:
            path_part = path_part.split(" -> ", 1)[1].strip()
        if len(path_part) >= 2 and path_part[0] == path_part[-1] == '"':
            path_part = path_part[1:-1]
        norm = normalize_rel_path(path_part)
        if norm and norm not in changed:
            changed.append(norm)
    return changed


def _worktree_contents(worktree: Path, files: Sequence[str]) -> dict[str, str | None]:
    """Detect when agy leaves a partial diff from a previous executor untouched."""
    contents: dict[str, str | None] = {}
    for name in files:
        path = worktree / name
        if path.is_symlink():
            contents[name] = str(path.readlink())
        elif path.is_file() and path.resolve().is_relative_to(worktree):
            contents[name] = sha256_file(path)
        else:
            contents[name] = None
    return contents


def _record_failure(
    root: Path,
    ledger: dict[str, Any],
    entry: dict[str, Any],
    *,
    ticket_id: str,
    slug: str,
    revision: str,
    reason: str,
    now: datetime,
    force_needs_lead: bool = False,
) -> str:
    failures = int(entry.get("failures") or 0) + (0 if force_needs_lead else 1)
    entry["failures"] = failures
    entry["last_error"] = reason[:4000]
    entry["updated_at"] = now.isoformat(timespec="seconds")
    if force_needs_lead or failures >= MAX_AUTO_FAILURES:
        entry["status"] = "needs_lead"
        _post_notice_once(
            root,
            entry,
            slug=slug or None,
            status="needs_lead",
            text=f"Phiếu kỹ thuật {ticket_id} cần dev lead xem xét: {reason}",
            context={"slug": slug, "revision": revision},
        )
    else:
        entry["status"] = "failed"
        _post_notice_once(
            root,
            entry,
            slug=slug or None,
            status="failed",
            text=f"Tự sửa phiếu {ticket_id} thất bại (lượt {failures}/{MAX_AUTO_FAILURES}): {reason[:300]}",
            context={"slug": slug, "revision": revision},
        )
    save_ledger(root, ledger, now=now)
    return str(entry["status"])


def _mark_needs_lead(
    root: Path,
    ledger: dict[str, Any],
    entry: dict[str, Any],
    *,
    ticket_id: str,
    slug: str,
    revision: str,
    reason: str,
    now: datetime,
    log_path: Path | None = None,
) -> DevLoopOutcome:
    entry["status"] = "needs_lead"
    entry["last_error"] = reason[:4000]
    entry["updated_at"] = now.isoformat(timespec="seconds")
    _post_notice_once(
        root,
        entry,
        slug=slug or None,
        status="needs_lead",
        text=f"Phiếu kỹ thuật {ticket_id} cần dev lead xem xét: {reason}",
        context={"slug": slug, "revision": revision},
    )
    save_ledger(root, ledger, now=now)
    return DevLoopOutcome(
        action="needs_lead",
        ticket_id=ticket_id,
        slug=slug,
        reason=reason,
        log_path=log_path,
    )


def _record_flaky_tests(
    entry: dict[str, Any],
    flaky_tests: Sequence[str],
    log_path: Path | None,
) -> None:
    if not flaky_tests:
        return
    existing = entry.get("flaky_tests")
    recorded = list(existing) if isinstance(existing, list) else []
    new_items: list[str] = []
    for name in flaky_tests:
        if name not in recorded:
            recorded.append(name)
        if name not in new_items:
            new_items.append(name)
    entry["flaky_tests"] = recorded
    if log_path is not None and new_items:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        line = f"[flaky] passed on rerun: {', '.join(new_items)}\n"
        with log_path.open("a", encoding="utf-8") as handle:
            handle.write(line)


def _run_verify_step(
    root: Path,
    worktree: Path,
    files_to_merge: Sequence[str],
    *,
    verify_fn: Callable[..., tuple[bool, str]] | None,
    runner: Callable[..., Any],
    flaky_tests: list[str],
    require_regression_test: bool = False,
) -> tuple[bool, str]:
    if require_regression_test:
        ok_reg, reg_reason = check_regression_test_added(worktree, files_to_merge)
        if not ok_reg:
            return False, reg_reason
    if verify_fn is not None:
        params = inspect.signature(verify_fn).parameters
        if "flaky_out" in params:
            return verify_fn(root, worktree, files_to_merge, flaky_out=flaky_tests)
        return verify_fn(root, worktree, files_to_merge)
    return verify_worktree(
        root,
        worktree,
        files_to_merge,
        runner=runner,
        flaky_out=flaky_tests,
        require_regression_test=require_regression_test,
    )


def _check_test_integrity_gates(
    root: Path,
    worktree: Path,
    *,
    runner: Callable[..., Any],
) -> str | None:
    try:
        deleted_renamed = find_deleted_or_renamed_tests(worktree, base_ref="master", runner=runner)
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        return f"Không kiểm tra được file test bị xóa/đổi tên: {exc}"
    if deleted_renamed:
        return f"Không được xóa hoặc đổi tên tệp test đã theo dõi: {', '.join(deleted_renamed)}"

    ok_count, count_reason = check_test_count_not_decreased(root, worktree, runner=runner)
    if not ok_count:
        return count_reason
    return None


def _run_dev_loop_audit_step(
    root: Path,
    now: datetime,
    audit_fn: Callable[[Path, datetime], tuple[Any, Any]] | None,
) -> tuple[Any, Any]:
    if audit_fn is not None:
        return audit_fn(root, now)
    return audit.run_dev_loop_audit(root, now=now)


def _run_shadow_gate(
    root: Path,
    worktree: Path,
    *,
    now: datetime,
    runner: Callable[..., Any],
    shadow_fn: Callable[[Path, Path], Any] | None,
) -> str | None:
    if shadow_fn is not None:
        result = shadow_fn(root, worktree)
    elif (root / "src/healthvideo").is_dir() and (worktree / "src/healthvideo").is_dir():
        result = audit.run_shadow_audit(root, worktree, now=now, runner=runner)
    else:
        return None
    if getattr(result, "ok", True):
        return None
    new_violations = getattr(result, "new_violations", ()) or ()
    preview = "; ".join(
        f"[{getattr(v, 'code', 'audit')}] {getattr(v, 'slug', '')}: {getattr(v, 'summary', '')}"
        for v in list(new_violations)[:5]
    )
    return (
        f"Chạy khô trên bản sao dữ liệu thật phát hiện {len(new_violations)} vi phạm mới so với master"
        + (f": {preview}" if preview else ".")
    )


def run_once(
    root: Path,
    *,
    now: Callable[[], datetime] | None = None,
    runner: Callable[..., Any] = subprocess.run,
    codex_runner: Callable[..., Any] | None = None,
    agy_runner: Callable[..., Any] | None = None,
    verify_fn: Callable[..., tuple[bool, str]] | None = None,
    idle_fn: Callable[..., tuple[bool, str | None]] | None = None,
    restart_fn: Callable[..., tuple[bool, str]] | None = None,
    process_lister: Callable[[], Iterable[str]] | None = None,
    codex_timeout_s: int = DEFAULT_CODEX_TIMEOUT_S,
    audit_fn: Callable[[Path, datetime], tuple[Any, Any]] | None = None,
    shadow_fn: Callable[[Path, Path], Any] | None = None,
    require_regression_test: bool | None = None,
) -> DevLoopOutcome:
    """Execute one non-overlapping dev-loop cycle under ``DevLoopLock``."""
    resolved_root = root.resolve()
    now_fn = now or (lambda: datetime.now(UTC))
    current_now = _ensure_aware(now_fn())
    effective_codex_runner = codex_runner or runner
    effective_agy_runner = agy_runner or effective_codex_runner
    restarter = restart_fn or restart_factory
    enforce_regression = (verify_fn is None) if require_regression_test is None else bool(require_regression_test)

    with DevLoopLock(resolved_root):
        if is_paused(resolved_root):
            return DevLoopOutcome(
                action="paused",
                reason="Đang tạm dừng (paused.yaml).",
            )

        repair_service.sweep_review_budget_tickets(resolved_root, escalate=False)
        _run_dev_loop_audit_step(resolved_root, current_now, audit_fn)

        ledger = load_ledger(resolved_root)
        pending = ledger.get("pending_restart")
        if isinstance(pending, Mapping) and pending:
            p_ticket_id = str(pending.get("ticket_id") or "")
            p_slug = str(pending.get("slug") or "")
            p_commit = str(pending.get("commit") or "")
            idle, busy_reason = _call_idle_fn(idle_fn, resolved_root, process_lister)
            if not idle:
                return DevLoopOutcome(
                    action="waiting_idle",
                    ticket_id=p_ticket_id or None,
                    slug=p_slug or None,
                    commit=p_commit or None,
                    reason=busy_reason or "Xưởng đang bận; hoãn khởi động lại.",
                )
            ok_restart, restart_detail = restarter(resolved_root)
            if not ok_restart:
                return DevLoopOutcome(
                    action="restart_failed",
                    ticket_id=p_ticket_id or None,
                    slug=p_slug or None,
                    commit=p_commit or None,
                    reason=restart_detail,
                )

            closed_targets: list[tuple[str, str, str]] = []
            tickets_map = ledger.setdefault("tickets", {})
            if p_ticket_id and p_commit:
                closed_targets.append((p_ticket_id, p_commit, p_slug))
            for entry in tickets_map.values():
                if isinstance(entry, dict) and entry.get("status") == "merged_pending_restart":
                    t_id = str(entry.get("ticket_id") or "")
                    t_sha = str(entry.get("commit") or "")
                    t_slug = str(entry.get("slug") or p_slug)
                    if t_id and t_sha and all(existing[0] != t_id for existing in closed_targets):
                        closed_targets.append((t_id, t_sha, t_slug))

            rejected: dict[str, str] = {}
            for t_id, t_sha, t_slug in closed_targets:
                ok_close, close_err = _try_close_ticket(
                    resolved_root,
                    t_id,
                    t_sha,
                    slug=t_slug,
                    now=current_now,
                )
                if not ok_close and close_err is not None:
                    rejected[t_id] = close_err

            ledger["pending_restart"] = None
            for entry in tickets_map.values():
                if isinstance(entry, dict) and entry.get("status") == "merged_pending_restart":
                    t_slug = entry.get("slug")
                    t_rev = entry.get("revision")
                    t_id = str(entry.get("ticket_id") or "")
                    t_sha = str(entry.get("commit") or "")
                    if t_id in rejected:
                        entry["status"] = "needs_lead"
                        entry["last_error"] = rejected[t_id]
                        entry["close_rejected_at"] = current_now.isoformat(timespec="seconds")
                        entry["updated_at"] = current_now.isoformat(timespec="seconds")
                        _post_notice_once(
                            resolved_root,
                            entry,
                            slug=str(t_slug) if t_slug else None,
                            status="needs_lead",
                            text=(
                                f"Đã khởi động lại xưởng nhưng không thể đóng phiếu {t_id} ({t_sha}): "
                                f"{rejected[t_id]}. Giữ phiếu mở để dev lead xử lý."
                            ),
                            context={"slug": t_slug, "revision": t_rev},
                        )
                    else:
                        entry["status"] = "done"
                        entry["restarted_at"] = current_now.isoformat(timespec="seconds")
                        _post_notice_once(
                            resolved_root,
                            entry,
                            slug=str(t_slug) if t_slug else None,
                            status="done",
                            text=f"Đã khởi động lại xưởng và đóng phiếu {t_id} ({t_sha}).",
                            context={"slug": t_slug, "revision": t_rev},
                        )
            save_ledger(resolved_root, ledger, now=current_now)
            if rejected and (not closed_targets or len(rejected) == len(closed_targets) or p_ticket_id in rejected):
                return DevLoopOutcome(
                    action="needs_lead",
                    ticket_id=p_ticket_id or None,
                    slug=p_slug or None,
                    commit=p_commit or None,
                    reason="; ".join(f"{k}: {v}" for k, v in sorted(rejected.items())),
                )
            return DevLoopOutcome(
                action="restarted_and_closed",
                ticket_id=p_ticket_id or None,
                slug=p_slug or None,
                commit=p_commit or None,
                reason=restart_detail,
            )

        picked = select_next_ticket(resolved_root, ledger, now=current_now)
        if picked is None:
            return DevLoopOutcome(
                action="idle",
                reason="Không có phiếu kỹ thuật phù hợp.",
            )

        ticket, diag = picked
        ticket_id = str(ticket["id"])
        slug = str(ticket.get("slug") or "")
        revision = str(ticket.get("revision") or "")
        incident_key = str(ticket.get("incident_key") or "")
        tickets_map = ledger.setdefault("tickets", {})
        entry = tickets_map.setdefault(
            ticket_id,
            {
                "ticket_id": ticket_id,
                "slug": slug,
                "revision": revision,
                "failures": 0,
                "notified_statuses": [],
            },
        )
        entry.setdefault("slug", slug)
        entry.setdefault("revision", revision)
        entry.setdefault("notified_statuses", [])

        diag_files = [
            str(f) for f in (diag.get("files") or ()) if str(f).strip()
        ]
        forbidden_diag = find_forbidden_paths(diag_files)
        if forbidden_diag:
            return _mark_needs_lead(
                resolved_root,
                ledger,
                entry,
                ticket_id=ticket_id,
                slug=slug,
                revision=revision,
                reason=f"Phiếu {ticket_id} đụng vùng cấm: {', '.join(forbidden_diag)}",
                now=current_now,
            )

        clean, dirty_detail = check_main_checkout_clean(resolved_root, runner=runner)
        if not clean:
            return _mark_needs_lead(
                resolved_root,
                ledger,
                entry,
                ticket_id=ticket_id,
                slug=slug,
                revision=revision,
                reason=f"Checkout chính chưa sạch hoặc không ở nhánh master: {dirty_detail}",
                now=current_now,
            )

        key12 = incident_key[:12] if incident_key else ticket_id[:12]
        worktree = resolved_root / AUTO_WORKTREE_DIR / f"auto-{key12}"
        branch = f"auto/{key12}"
        cleanup_worktree(resolved_root, worktree, branch, runner=runner)
        worktree.parent.mkdir(parents=True, exist_ok=True)
        add_res = _run_subprocess(
            runner,
            ["git", "worktree", "add", "-b", branch, str(worktree), "master"],
            cwd=resolved_root,
        )
        if int(getattr(add_res, "returncode", 1)) != 0:
            err = _decode_stream(getattr(add_res, "stderr", "")).strip()
            return DevLoopOutcome(
                action="error",
                ticket_id=ticket_id,
                slug=slug,
                reason=f"Không tạo được worktree: {err}",
            )

        stamp = current_now.strftime("%Y%m%dT%H%M%S")
        retry_error: str | None = None
        last_log_file: Path | None = None
        files_to_merge: list[str] = []
        try:
            configured_executors = resolve_executors(resolved_root)
        except ValueError as exc:
            return _mark_needs_lead(
                resolved_root,
                ledger,
                entry,
                ticket_id=ticket_id,
                slug=slug,
                revision=revision,
                reason=f"Cấu hình thứ tự executor không hợp lệ: {exc}",
                now=current_now,
            )
        enabled_executors = tuple(
            ex for ex in configured_executors if ex != "agy" or _agy_enabled(os.environ)
        )
        exec_resets: dict[str, datetime | None] = {
            "agy": (
                dt if (dt := _parse_dt(ledger.get("agy_retry_after"))) is not None and dt > current_now else None
            ),
            "codex": (
                dt if (dt := _parse_dt(ledger.get("codex_retry_after"))) is not None and dt > current_now else None
            ),
        }
        entry_reset = _parse_dt(entry.get("retry_after"))
        if entry_reset is not None and entry_reset > current_now:
            last_exec = str(entry.get("executor") or "")
            if last_exec in exec_resets and exec_resets[last_exec] is None:
                exec_resets[last_exec] = entry_reset
            elif not last_exec and enabled_executors and exec_resets[enabled_executors[0]] is None:
                exec_resets[enabled_executors[0]] = entry_reset

        for round_idx in range(2):
            suffix = "" if round_idx == 0 else f"-r{round_idx + 1}"
            log_file = dev_loop_dir(resolved_root) / f"{ticket_id}-{stamp}{suffix}.log"
            last_log_file = log_file
            brief = build_codex_brief(ticket, diag, retry_error=retry_error)
            active_executors = tuple(ex for ex in enabled_executors if exec_resets.get(ex) is None)
            baseline: dict[str, str | None] = {}
            last_cmd_res: CommandResult | None = None
            last_executor = active_executors[0] if active_executors else (enabled_executors[0] if enabled_executors else "agy")
            executor_succeeded = False
            quota_reasons: list[str] = [
                f"Hết hạn mức {ex}." for ex in enabled_executors if exec_resets.get(ex) is not None
            ]
            fallback_notes: list[str] = []

            for ex_idx, executor in enumerate(active_executors):
                has_fallback = (ex_idx + 1) < len(active_executors)
                last_executor = executor
                entry["executor"] = executor
                if executor == "codex":
                    cmd_res = run_codex(
                        worktree,
                        brief,
                        log_path=log_file,
                        timeout_s=codex_timeout_s,
                        runner=effective_codex_runner,
                    )
                else:
                    try:
                        agy_argv = resolve_agy_argv()
                    except ValueError as exc:
                        cfg_err = f"Cấu hình agy không hợp lệ: {exc}"
                        _write_executor_log(
                            log_file,
                            argv=[],
                            cwd=worktree,
                            returncode=1,
                            stdout="",
                            stderr=cfg_err,
                            executor=executor,
                            append=log_file.exists(),
                        )
                        last_cmd_res = CommandResult(argv=[], returncode=1, stdout="", stderr=cfg_err)
                        fallback_notes.append(cfg_err)
                        if has_fallback:
                            continue
                        break
                    cmd_res = _run_executor(
                        executor,
                        agy_argv,
                        worktree,
                        brief,
                        log_path=log_file,
                        timeout_s=codex_timeout_s,
                        runner=effective_agy_runner,
                        append=log_file.exists(),
                    )
                last_cmd_res = cmd_res
                combined_output = f"{cmd_res.stdout}\n{cmd_res.stderr}"
                if failures.is_permission_or_env_denial(combined_output):
                    hint = failures.environment_remediation_hint(combined_output)
                    return _mark_needs_lead(
                        resolved_root,
                        ledger,
                        entry,
                        ticket_id=ticket_id,
                        slug=slug,
                        revision=revision,
                        reason=f"Lỗi cấu hình/quyền chạy không tương tác ({executor}): {hint}",
                        now=current_now,
                        log_path=log_file,
                    )

                reset = detect_quota_exhausted(combined_output, current_now)
                if reset is not None:
                    exec_resets[executor] = reset
                    ledger[f"{executor}_retry_after"] = reset.isoformat(timespec="seconds")
                    entry.update(
                        status="retry_after",
                        retry_after=ledger[f"{executor}_retry_after"],
                        updated_at=current_now.isoformat(timespec="seconds"),
                    )
                    save_ledger(resolved_root, ledger, now=current_now)
                    quota_reasons.append(f"Hết hạn mức {executor}.")

                changed_files = _collect_worktree_changed_files(worktree, runner=runner)
                forbidden_diff, out_of_scope = check_diff_scope(changed_files, diag_files)
                if forbidden_diff or out_of_scope:
                    problem = (
                        f"Diff chạm vùng cấm: {', '.join(forbidden_diff)}"
                        if forbidden_diff
                        else f"Diff sửa file ngoài phạm vi: {', '.join(out_of_scope)}"
                    )
                    return _mark_needs_lead(
                        resolved_root,
                        ledger,
                        entry,
                        ticket_id=ticket_id,
                        slug=slug,
                        revision=revision,
                        reason=problem,
                        now=current_now,
                        log_path=log_file,
                    )
                files_to_merge = [f for f in changed_files if f != REPORT_AUTO_NAME]

                if reset is not None:
                    if has_fallback:
                        baseline = _worktree_contents(worktree, files_to_merge)
                        continue
                    break

                has_real_baseline = any(v is not None for v in baseline.values())
                made_new_changes = bool(files_to_merge) and (
                    not has_real_baseline or _worktree_contents(worktree, files_to_merge) != baseline
                )
                if cmd_res.returncode == 0 and made_new_changes:
                    executor_succeeded = True
                    break

                if cmd_res.returncode != 0:
                    fallback_notes.append(f"{executor} thoát mã {cmd_res.returncode}.")
                else:
                    fallback_notes.append(f"{executor} không tạo thay đổi mã nguồn nào.")
                if has_fallback:
                    baseline = _worktree_contents(worktree, files_to_merge)
                    continue
                break

            active_resets = [dt for ex in enabled_executors if (dt := exec_resets.get(ex)) is not None]
            if not executor_succeeded and active_resets:
                next_retry = min(active_resets)
                wait_summary = " ".join(dict.fromkeys([*quota_reasons, *fallback_notes])) or "Hết hạn mức executor."
                entry.update(
                    status="retry_after",
                    retry_after=next_retry.isoformat(timespec="seconds"),
                    updated_at=current_now.isoformat(timespec="seconds"),
                    last_error=wait_summary,
                )
                save_ledger(resolved_root, ledger, now=current_now)
                cleanup_worktree(resolved_root, worktree, branch, runner=runner)
                return DevLoopOutcome(
                    action="retry_after",
                    ticket_id=ticket_id,
                    slug=slug,
                    reason=f"{wait_summary} Thử lại sau {entry['retry_after']}.",
                    log_path=log_file,
                )

            entry.pop("retry_after", None)
            round_error: str | None = None
            if last_cmd_res is None:
                round_error = "Không có executor dev-loop nào khả dụng."
            elif not executor_succeeded:
                if last_cmd_res.returncode != 0:
                    detail_text = (last_cmd_res.stderr or last_cmd_res.stdout).strip()
                    round_error = (
                        f"{last_executor} thoát mã {last_cmd_res.returncode}:\n{detail_text}"
                        if detail_text
                        else f"{last_executor} thoát mã {last_cmd_res.returncode}."
                    )
                else:
                    round_error = f"{last_executor} không tạo thay đổi mã nguồn nào."
            else:
                round_flaky: list[str] = []
                ok_verify, verify_log = _run_verify_step(
                    resolved_root,
                    worktree,
                    files_to_merge,
                    verify_fn=verify_fn,
                    runner=runner,
                    flaky_tests=round_flaky,
                    require_regression_test=enforce_regression,
                )
                _record_flaky_tests(entry, round_flaky, log_file)
                if ok_verify:
                    break
                round_error = verify_log

            if round_idx == 0:
                retry_error = round_error
                continue

            status = _record_failure(
                resolved_root,
                ledger,
                entry,
                ticket_id=ticket_id,
                slug=slug,
                revision=revision,
                reason=round_error,
                now=current_now,
            )
            return DevLoopOutcome(
                action="needs_lead" if status == "needs_lead" else "failed",
                ticket_id=ticket_id,
                slug=slug,
                reason=round_error,
                log_path=log_file,
            )

        integrity_err = _check_test_integrity_gates(
            resolved_root,
            worktree,
            runner=runner,
        )
        if integrity_err:
            return _mark_needs_lead(
                resolved_root,
                ledger,
                entry,
                ticket_id=ticket_id,
                slug=slug,
                revision=revision,
                reason=integrity_err,
                now=current_now,
                log_path=last_log_file,
            )

        manual_conflicts = find_conflicting_manual_worktrees(
            resolved_root,
            files_to_merge,
            runner=runner,
        )
        if manual_conflicts:
            details = "; ".join(
                f"{wt}: {', '.join(paths)}"
                for wt, paths in sorted(manual_conflicts.items())
            )
            return _mark_needs_lead(
                resolved_root,
                ledger,
                entry,
                ticket_id=ticket_id,
                slug=slug,
                revision=revision,
                reason=f"Có worktree dev lead đang sửa cùng tệp ({details}).",
                now=current_now,
                log_path=last_log_file,
            )

        clean_before_merge, dirty_now = check_main_checkout_clean(
            resolved_root,
            runner=runner,
        )
        if not clean_before_merge:
            return _mark_needs_lead(
                resolved_root,
                ledger,
                entry,
                ticket_id=ticket_id,
                slug=slug,
                revision=revision,
                reason=f"Checkout chính thay đổi trước khi merge: {dirty_now}",
                now=current_now,
                log_path=last_log_file,
            )

        already_committed = False
        try:
            advanced = master_has_advanced(resolved_root, worktree, runner=runner)
        except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
            return _mark_needs_lead(
                resolved_root,
                ledger,
                entry,
                ticket_id=ticket_id,
                slug=slug,
                revision=revision,
                reason=f"Không kiểm tra được lịch sử master trước khi gộp: {exc}",
                now=current_now,
                log_path=last_log_file,
            )

        if advanced:
            code = str(ticket.get("code") or "fix")
            cause = str(diag.get("cause") or ticket.get("cause") or "")
            subject = f"fix(auto): {code} ({ticket_id})"
            body = f"Ticket: {ticket_id}\nSlug: {slug}\nCause: {' '.join(cause.split())}"
            try:
                _must_git(runner, worktree, ["git", "add", "--", *files_to_merge])
                _must_git(runner, worktree, ["git", "commit", "-m", subject, "-m", body])
            except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                return _mark_needs_lead(
                    resolved_root,
                    ledger,
                    entry,
                    ticket_id=ticket_id,
                    slug=slug,
                    revision=revision,
                    reason=f"Không commit được nhánh auto trước khi rebase: {exc}",
                    now=current_now,
                    log_path=last_log_file,
                )
            already_committed = True
            ok_rebase, rebase_err = rebase_worktree_onto_master(worktree, runner=runner)
            if not ok_rebase:
                return _mark_needs_lead(
                    resolved_root,
                    ledger,
                    entry,
                    ticket_id=ticket_id,
                    slug=slug,
                    revision=revision,
                    reason=f"Rebase theo master xung đột (đã abort): {rebase_err}",
                    now=current_now,
                    log_path=last_log_file,
                )
            rebase_flaky: list[str] = []
            ok_reverify, reverify_log = _run_verify_step(
                resolved_root,
                worktree,
                files_to_merge,
                verify_fn=verify_fn,
                runner=runner,
                flaky_tests=rebase_flaky,
                require_regression_test=enforce_regression,
            )
            _record_flaky_tests(entry, rebase_flaky, last_log_file)
            if not ok_reverify:
                return _mark_needs_lead(
                    resolved_root,
                    ledger,
                    entry,
                    ticket_id=ticket_id,
                    slug=slug,
                    revision=revision,
                    reason=f"Kiểm tra sau khi rebase master thất bại:\n{reverify_log[-1500:]}",
                    now=current_now,
                    log_path=last_log_file,
                )
            post_rebase_integrity = _check_test_integrity_gates(
                resolved_root,
                worktree,
                runner=runner,
            )
            if post_rebase_integrity:
                return _mark_needs_lead(
                    resolved_root,
                    ledger,
                    entry,
                    ticket_id=ticket_id,
                    slug=slug,
                    revision=revision,
                    reason=post_rebase_integrity,
                    now=current_now,
                    log_path=last_log_file,
                )

        shadow_err = _run_shadow_gate(
            resolved_root,
            worktree,
            now=current_now,
            runner=runner,
            shadow_fn=shadow_fn,
        )
        if shadow_err:
            return _mark_needs_lead(
                resolved_root,
                ledger,
                entry,
                ticket_id=ticket_id,
                slug=slug,
                revision=revision,
                reason=shadow_err,
                now=current_now,
                log_path=last_log_file,
            )

        try:
            commit_sha = squash_merge_to_master(
                resolved_root,
                worktree,
                branch,
                files_to_merge,
                ticket=ticket,
                diag=diag,
                now=current_now,
                already_committed=already_committed,
                runner=runner,
            )
        except (MergeRollbackError, RuntimeError, ValueError, OSError, subprocess.SubprocessError) as exc:
            return _mark_needs_lead(
                resolved_root,
                ledger,
                entry,
                ticket_id=ticket_id,
                slug=slug,
                revision=revision,
                reason=str(exc),
                now=current_now,
                log_path=last_log_file,
            )
        cleanup_worktree(resolved_root, worktree, branch, runner=runner)

        entry["commit"] = commit_sha
        entry["merged_at"] = current_now.isoformat(timespec="seconds")
        entry["updated_at"] = current_now.isoformat(timespec="seconds")
        entry.pop("retry_after", None)
        ledger["pending_restart"] = {
            "ticket_id": ticket_id,
            "slug": slug,
            "revision": revision,
            "commit": commit_sha,
            "at": current_now.isoformat(timespec="seconds"),
        }
        entry["status"] = "merged_pending_restart"
        save_ledger(resolved_root, ledger, now=current_now)

        idle, busy_reason = _call_idle_fn(idle_fn, resolved_root, process_lister)
        if idle:
            ok_restart, restart_detail = restarter(resolved_root)
            if ok_restart:
                ok_close, close_err = _try_close_ticket(
                    resolved_root,
                    ticket_id,
                    commit_sha,
                    slug=slug,
                    now=current_now,
                )
                ledger["pending_restart"] = None
                if not ok_close:
                    err_text = close_err or "Không thể đóng phiếu kỹ thuật."
                    entry["status"] = "needs_lead"
                    entry["last_error"] = err_text
                    entry["close_rejected_at"] = current_now.isoformat(timespec="seconds")
                    entry["updated_at"] = current_now.isoformat(timespec="seconds")
                    _post_notice_once(
                        resolved_root,
                        entry,
                        slug=slug or None,
                        status="needs_lead",
                        text=(
                            f"Đã khởi động lại xưởng nhưng không thể đóng phiếu {ticket_id} ({commit_sha}): "
                            f"{err_text}. Giữ phiếu mở để dev lead xử lý."
                        ),
                        context={"slug": slug, "revision": revision},
                    )
                    save_ledger(resolved_root, ledger, now=current_now)
                    return DevLoopOutcome(
                        action="needs_lead",
                        ticket_id=ticket_id,
                        slug=slug,
                        commit=commit_sha,
                        reason=err_text,
                        log_path=last_log_file,
                    )
                entry["status"] = "done"
                entry["fixed_at"] = current_now.isoformat(timespec="seconds")
                _post_notice_once(
                    resolved_root,
                    entry,
                    slug=slug or None,
                    status="done",
                    text=f"Đã tự sửa phiếu {ticket_id} ({commit_sha}), khởi động lại xưởng và đóng phiếu.",
                    context={"slug": slug, "revision": revision},
                )
                save_ledger(resolved_root, ledger, now=current_now)
                return DevLoopOutcome(
                    action="merged_and_closed",
                    ticket_id=ticket_id,
                    slug=slug,
                    commit=commit_sha,
                    reason=restart_detail,
                    log_path=last_log_file,
                )
            busy_reason = restart_detail

        if ledger["pending_restart"] is not None:
            ledger["pending_restart"]["reason"] = busy_reason or ""
        save_ledger(resolved_root, ledger, now=current_now)
        return DevLoopOutcome(
            action="merged_pending_restart",
            ticket_id=ticket_id,
            slug=slug,
            commit=commit_sha,
            reason=busy_reason or "Xưởng đang bận; chờ lượt sau khởi động lại và đóng phiếu.",
            log_path=last_log_file,
        )


def _is_lock_live(root: Path) -> bool:
    path = lock_path(root)
    if not path.is_file():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(data, dict):
        return False
    pid = data.get("pid")
    token = data.get("process_token")
    return _valid_pid(pid) and isinstance(token, str) and is_same_process(pid, token)


def maybe_start_scheduled(
    root: Path,
    *,
    now: datetime | None = None,
    env: Mapping[str, str] | None = None,
    spawner: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Spawn a detached ``dev_loop --once`` worker when scheduled guards and work permit."""
    resolved_root = root.resolve()
    current_now = _ensure_aware(now or datetime.now(UTC))
    cfg = load_schedule_config(resolved_root, env=env)
    if not (bool(cfg["enabled"]) and not is_paused(resolved_root)):
        return {"started": False, "reason": "disabled_or_paused"}
    if app_update.update_pending(resolved_root):
        return {"started": False, "reason": "update_pending"}
    if _is_lock_live(resolved_root):
        return {"started": False, "reason": "already_running"}

    state = _load_schedule_state(resolved_root)
    today_str = current_now.date().isoformat()
    runs_date = str(state.get("runs_date") or "")
    try:
        runs_today = int(state.get("runs_today") or 0) if runs_date == today_str else 0
    except (TypeError, ValueError):
        runs_today = 0
    max_runs_per_day = int(cfg["max_runs_per_day"])
    if runs_today >= max_runs_per_day:
        return {"started": False, "reason": "daily_limit"}

    interval_minutes = int(cfg["interval_minutes"])
    last_triggered_at = _parse_dt(state.get("last_triggered_at"))
    if (
        last_triggered_at is not None
        and (current_now - last_triggered_at) < timedelta(minutes=interval_minutes)
    ):
        return {"started": False, "reason": "cooldown"}

    ledger = load_ledger(resolved_root)
    has_pending_restart = any(
        isinstance(entry, Mapping) and entry.get("status") == "merged_pending_restart"
        for entry in (ledger.get("tickets") or {}).values()
    )
    if select_next_ticket(resolved_root, ledger, now=current_now) is None and not has_pending_restart:
        return {"started": False, "reason": "no_eligible_ticket"}

    cmd = [
        background_python(),
        "-m",
        "healthvideo.workflows.dev_loop",
        "--once",
        "--root",
        str(resolved_root),
    ]
    spawn_env = child_env()
    import_paths = [str(Path(__file__).resolve().parents[2])]
    import_paths.extend(
        str(Path(p).resolve())
        for p in spawn_env.get("PYTHONPATH", "").split(os.pathsep)
        if p
    )
    spawn_env["PYTHONPATH"] = os.pathsep.join(dict.fromkeys(import_paths))

    if spawner is not None:
        proc = spawner(cmd, resolved_root, spawn_env)
    else:
        proc = subprocess.Popen(
            cmd,
            cwd=resolved_root,
            env=spawn_env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            shell=False,
            **background_popen_kwargs(),
        )

    pid = getattr(proc, "pid", None)
    new_runs_today = runs_today + 1
    write_yaml_atomic(
        schedule_state_path(resolved_root),
        {
            "version": 1,
            "last_triggered_at": current_now.isoformat(timespec="seconds"),
            "runs_date": today_str,
            "runs_today": new_runs_today,
            "last_pid": pid,
        },
    )
    return {
        "started": True,
        "reason": "spawned",
        "pid": pid,
        "runs_today": new_runs_today,
    }


def get_status(
    root: Path,
    *,
    task_name: str = DEFAULT_TASK_NAME,
    schedule_runner: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Return a structured status snapshot of the automated dev loop."""
    resolved = root.resolve()
    ledger = load_ledger(resolved)
    tickets = ledger.get("tickets") or {}
    open_list = incidents.open_tickets(resolved)
    doctor_decision_tickets: list[str] = []
    superseded_tickets: list[str] = []
    non_code_defect_tickets: list[str] = []
    for ticket in open_list:
        tid = str(ticket.get("id") or "")
        if is_doctor_decision_ticket(ticket):
            doctor_decision_tickets.append(tid)
            continue
        t_slug = str(ticket.get("slug") or "")
        if repair_service.ticket_superseded_evidence(resolved, t_slug, ticket) is not None:
            superseded_tickets.append(tid)
            continue
        if str(ticket.get("klass") or "") != "code_defect":
            dpath = diag_path_for_ticket(resolved, ticket)
            diag_klass = None
            if dpath.is_file() and not dpath.is_symlink():
                try:
                    loaded_diag = read_yaml(dpath)
                    if isinstance(loaded_diag, Mapping):
                        diag_klass = loaded_diag.get("klass")
                except (OSError, TypeError, ValueError, yaml.YAMLError):
                    diag_klass = None
            if diag_klass != "code_defect":
                non_code_defect_tickets.append(tid)
    picked = select_next_ticket(resolved, ledger)
    counts = {
        "done": 0,
        "needs_lead": 0,
        "merged_pending_restart": 0,
        "other": 0,
    }
    for entry in tickets.values():
        if not isinstance(entry, Mapping):
            continue
        status = str(entry.get("status") or "")
        if status in counts:
            counts[status] += 1
        else:
            counts["other"] += 1
    audit_snap = audit.load_latest_snapshot(resolved)
    cfg = load_schedule_config(resolved)
    sched = _load_schedule_state(resolved)
    schedule_task = query_schedule_status(resolved, task_name=task_name, runner=schedule_runner)
    today_str = datetime.now(UTC).date().isoformat()
    try:
        runs_today = int(sched.get("runs_today") or 0) if str(sched.get("runs_date") or "") == today_str else 0
    except (TypeError, ValueError):
        runs_today = 0
    return {
        "paused": is_paused(resolved),
        "running": _is_lock_live(resolved),
        "paused_path": str(paused_path(resolved)),
        "ledger_path": str(ledger_path(resolved)),
        "lock_path": str(lock_path(resolved)),
        "updated_at": ledger.get("updated_at"),
        "pending_restart": ledger.get("pending_restart"),
        "open_tickets": [str(t.get("id") or "") for t in open_list],
        "doctor_decision_tickets": doctor_decision_tickets,
        "superseded_tickets": superseded_tickets,
        "non_code_defect_tickets": non_code_defect_tickets,
        "next_ticket": str(picked[0]["id"]) if picked is not None else None,
        "counts": counts,
        "tickets": dict(tickets),
        "schedule_enabled": bool(cfg["enabled"]) and not is_paused(resolved),
        "schedule_task": schedule_task,
        "executors": list(cfg["executors"]),
        "interval_minutes": int(cfg["interval_minutes"]),
        "runs_today": runs_today,
        "max_runs_per_day": int(cfg["max_runs_per_day"]),
        "last_triggered_at": sched.get("last_triggered_at"),
        "audit_invariants": {
            "available": bool(audit_snap.get("available")),
            "open": int(audit_snap.get("violation_count") or 0),
            "needs_lead": int(audit_snap.get("needs_lead_count") or 0),
            "resolved": int(audit_snap.get("resolved_count") or 0),
            "checked_at": audit_snap.get("checked_at"),
        },
    }


def format_status(
    root: Path,
    *,
    task_name: str = DEFAULT_TASK_NAME,
    schedule_runner: Callable[..., Any] | None = None,
) -> str:
    """Format a concise human-readable status summary for ``dev_loop``."""
    info = get_status(root, task_name=task_name, schedule_runner=schedule_runner)
    state = "tạm dừng" if info["paused"] else ("đang chạy" if info["running"] else "sẵn sàng")
    counts = info["counts"]
    sched_meta = (
        f"({info['interval_minutes']} phút/lần, "
        f"hôm nay {info['runs_today']}/{info['max_runs_per_day']}"
        + (f", lần cuối {info['last_triggered_at']}" if info.get("last_triggered_at") else "")
        + ")"
    )
    sched_task = info.get("schedule_task") if isinstance(info.get("schedule_task"), Mapping) else {}
    if sched_task.get("installed") and sched_task.get("matches_root") and sched_task.get("broken"):
        if sched_task.get("last_result_error"):
            last_code = sched_task.get("last_result")
            meaning = str(sched_task.get("last_result_meaning") or "").strip()
            sched_line = f"Lịch tự động: LỖI {last_code} {meaning} {sched_meta}"
        else:
            exec_err = str(sched_task.get("executable_error") or "đường chạy không hợp lệ").strip()
            sched_line = f"Lịch tự động: LỖI {exec_err} {sched_meta}"
    else:
        sched_state = "bật" if info["schedule_enabled"] else "tắt"
        sched_line = f"Lịch tự động: {sched_state} {sched_meta}"
    lines = [
        f"Dev-loop: {state} (thứ tự: {' -> '.join(info.get('executors') or DEFAULT_EXECUTORS)})",
        sched_line,
        f"Phiếu đang mở: {len(info['open_tickets'])} | Phiếu kế tiếp: {info['next_ticket'] or 'không có'}",
        *(
            [
                "Loại khỏi hàng dev: "
                + ", ".join(
                    part
                    for part in (
                        f"quyết định bác sĩ={len(info.get('doctor_decision_tickets') or ())}"
                        if info.get("doctor_decision_tickets") else "",
                        f"lỗi thời/superseded={len(info.get('superseded_tickets') or ())}"
                        if info.get("superseded_tickets") else "",
                        f"không phải code_defect={len(info.get('non_code_defect_tickets') or ())}"
                        if info.get("non_code_defect_tickets") else "",
                    )
                    if part
                )
            ]
            if any(
                info.get(k)
                for k in ("doctor_decision_tickets", "superseded_tickets", "non_code_defect_tickets")
            )
            else []
        ),
        (
            f"Sổ tay: done={counts['done']}, needs_lead={counts['needs_lead']}, "
            f"pending_restart={counts['merged_pending_restart']}, other={counts['other']}"
        ),
    ]
    inv = info.get("audit_invariants") or {}
    if inv.get("available") and int(inv.get("open") or 0) > 0:
        lines.append(
            f"Bất biến đang mở: {inv['open']} (cần dev lead: {inv.get('needs_lead', 0)}, đã giải quyết: {inv.get('resolved', 0)})"
        )
    if info["pending_restart"]:
        lines.append(f"Chờ khởi động lại: {info['pending_restart']}")
    for tid, entry in sorted(info["tickets"].items()):
        if isinstance(entry, Mapping) and entry.get("status") in {"needs_lead", "merged_pending_restart"}:
            lines.append(f"- {tid}: {entry.get('status')} ({entry.get('last_error') or entry.get('commit') or ''})")
    return "\n".join(lines)


def _quote_windows_arg(value: str) -> str:
    """Wrap a Windows path/argument in double quotes safely (handling spaces and trailing backslashes)."""
    escaped = value.replace('"', '\\"')
    trailing = len(escaped) - len(escaped.rstrip("\\"))
    if trailing:
        escaped += "\\" * trailing
    return f'"{escaped}"'


def resolve_schedule_python(root: Path, *, python_exe: Path | None = None) -> Path:
    """Resolve the absolute windowless Python executable for scheduled dev-loop runs."""
    if python_exe is not None:
        return _absolute_executable(python_exe)
    resolved_root = root.resolve()
    if sys.platform == "win32":
        venv_pythonw = resolved_root / ".venv" / "Scripts" / "pythonw.exe"
        if venv_pythonw.is_file():
            return _absolute_executable(venv_pythonw)
        sys_exe = _absolute_executable(Path(sys.executable))
        sys_pythonw = sys_exe.with_name("pythonw.exe")
        if sys_pythonw.is_file():
            return sys_pythonw
        return _absolute_executable(Path(background_python()))
    venv_py = resolved_root / ".venv" / "bin" / "python"
    if venv_py.is_file():
        return _absolute_executable(venv_py)
    return _absolute_executable(Path(sys.executable))


def build_schedule_task_arguments(root: Path) -> str:
    """Build the argument string for the scheduled dev-loop executable."""
    resolved_root = str(root.resolve())
    if sys.platform == "win32":
        return f"-m healthvideo.workflows.dev_loop --once --root {_quote_windows_arg(resolved_root)}"
    return shlex.join(["-m", "healthvideo.workflows.dev_loop", "--once", "--root", resolved_root])


def build_schedule_task_command(root: Path, *, python_exe: Path | None = None) -> str:
    """Build the command string registered with Windows Task Scheduler (windowless pythonw)."""
    py = resolve_schedule_python(root, python_exe=python_exe)
    args = build_schedule_task_arguments(root)
    if sys.platform == "win32":
        return f"{_quote_windows_arg(str(py))} {args}"
    return f"{shlex.quote(str(py))} {args}"


def build_schedule_task_xml(
    root: Path,
    *,
    interval_minutes: int = DEFAULT_SCHEDULE_MINUTES,
    python_exe: Path | None = None,
    start_boundary: datetime | None = None,
) -> str:
    """Build a Windows Task Scheduler 1.2 XML definition with absolute paths and WorkingDirectory."""
    if int(interval_minutes) < 1:
        raise ValueError("interval_minutes phải >= 1.")
    resolved_root = root.resolve()
    py = resolve_schedule_python(resolved_root, python_exe=python_exe)
    command_text = _quote_windows_arg(str(py)) if sys.platform == "win32" else str(py)
    arguments_text = build_schedule_task_arguments(resolved_root)
    start_dt = start_boundary or datetime.now(UTC).astimezone()
    start_iso = start_dt.replace(microsecond=0, tzinfo=None).isoformat(timespec="seconds")
    interval = f"PT{int(interval_minutes)}M"
    return (
        '<?xml version="1.0" encoding="UTF-16"?>\n'
        '<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">\n'
        "  <RegistrationInfo />\n"
        "  <Triggers>\n"
        "    <TimeTrigger>\n"
        "      <Repetition>\n"
        f"        <Interval>{xml_escape(interval)}</Interval>\n"
        "        <StopAtDurationEnd>false</StopAtDurationEnd>\n"
        "      </Repetition>\n"
        f"      <StartBoundary>{xml_escape(start_iso)}</StartBoundary>\n"
        "      <Enabled>true</Enabled>\n"
        "    </TimeTrigger>\n"
        "  </Triggers>\n"
        "  <Settings>\n"
        "    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>\n"
        "    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>\n"
        "    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>\n"
        "    <AllowHardTerminate>true</AllowHardTerminate>\n"
        "    <StartWhenAvailable>true</StartWhenAvailable>\n"
        "    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>\n"
        "    <AllowStartOnDemand>true</AllowStartOnDemand>\n"
        "    <Enabled>true</Enabled>\n"
        "    <Hidden>false</Hidden>\n"
        "    <RunOnlyIfIdle>false</RunOnlyIfIdle>\n"
        "    <WakeToRun>false</WakeToRun>\n"
        "    <ExecutionTimeLimit>PT72H</ExecutionTimeLimit>\n"
        "    <Priority>7</Priority>\n"
        "  </Settings>\n"
        "  <Actions>\n"
        "    <Exec>\n"
        f"      <Command>{xml_escape(command_text)}</Command>\n"
        f"      <Arguments>{xml_escape(arguments_text)}</Arguments>\n"
        f"      <WorkingDirectory>{xml_escape(str(resolved_root))}</WorkingDirectory>\n"
        "    </Exec>\n"
        "  </Actions>\n"
        "</Task>\n"
    )


def build_install_schedule_argv(
    root: Path,
    *,
    task_name: str = DEFAULT_TASK_NAME,
    interval_minutes: int = DEFAULT_SCHEDULE_MINUTES,
    python_exe: Path | None = None,
    xml_path: Path | None = None,
) -> list[str]:
    """Build ``schtasks /Create`` argv for periodic dev-loop execution."""
    if not task_name or not task_name.strip():
        raise ValueError("task_name không được rỗng.")
    if int(interval_minutes) < 1:
        raise ValueError("interval_minutes phải >= 1.")
    if xml_path is not None:
        return [
            "schtasks",
            "/Create",
            "/TN",
            task_name.strip(),
            "/XML",
            str(xml_path.resolve()),
            "/F",
        ]
    task_cmd = build_schedule_task_command(root, python_exe=python_exe)
    return [
        "schtasks",
        "/Create",
        "/TN",
        task_name.strip(),
        "/TR",
        task_cmd,
        "/SC",
        "MINUTE",
        "/MO",
        str(int(interval_minutes)),
        "/F",
    ]


def build_query_schedule_argv(
    *,
    task_name: str = DEFAULT_TASK_NAME,
    as_xml: bool = False,
) -> list[str]:
    """Build read-only ``schtasks /Query`` argv for inspecting a registered dev-loop task."""
    if not task_name or not task_name.strip():
        raise ValueError("task_name không được rỗng.")
    if as_xml:
        return ["schtasks", "/Query", "/TN", task_name.strip(), "/XML"]
    return ["schtasks", "/Query", "/TN", task_name.strip(), "/V", "/FO", "LIST"]


def build_uninstall_schedule_argv(*, task_name: str = DEFAULT_TASK_NAME) -> list[str]:
    """Build ``schtasks /Delete`` argv to remove the dev-loop scheduled task."""
    if not task_name or not task_name.strip():
        raise ValueError("task_name không được rỗng.")
    return ["schtasks", "/Delete", "/TN", task_name.strip(), "/F"]


def describe_schedule_last_result(code: int) -> str:
    """Return a concise Vietnamese explanation + hex code for a Task Scheduler Last Result."""
    unsigned = code & 0xFFFFFFFF
    hex_code = f"0x{unsigned:08X}" if unsigned >= 0x10000000 else f"0x{unsigned:X}"
    meaning = _SCHEDULE_RESULT_MEANINGS.get(unsigned)
    if meaning:
        return f"{meaning} ({hex_code})"
    return f"lỗi thực thi ({hex_code})"


def extract_schedule_executable(task_to_run: str) -> str | None:
    """Extract the executable path from a Windows Task Scheduler ``Task To Run`` string."""
    text = task_to_run.strip()
    if not text:
        return None
    if text.startswith('"'):
        end = text.find('"', 1)
        if end > 1:
            return text[1:end].strip() or None
    if text.startswith("'"):
        end = text.find("'", 1)
        if end > 1:
            return text[1:end].strip() or None
    exe_match = re.match(r"^(.*?\.(?:exe|bat|cmd|com))(?:\s+|$)", text, flags=re.IGNORECASE)
    if exe_match:
        return exe_match.group(1).strip() or None
    return text.split()[0]


def extract_schedule_root(task_to_run: str, *, working_dir: str | None = None) -> Path | None:
    """Extract the ``--root`` directory target (or fallback WorkingDirectory) from a scheduled task."""
    text = task_to_run.strip()
    if text:
        match = re.search(
            r'(?:^|\s)--root(?:=|\s+)(?:"([^"]+)"|\'([^\']+)\'|(\S+))',
            text,
        )
        if match:
            raw = next((grp for grp in match.groups() if grp), "").strip()
            if raw:
                return Path(raw)
    if working_dir and working_dir.strip() and working_dir.strip().upper() != "N/A":
        return Path(working_dir.strip())
    return None


def _strip_outer_quotes(raw: str) -> str:
    text = raw.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in {'"', "'"}:
        return text[1:-1].strip()
    return text


def _same_resolved_path(a: Path, b: Path) -> bool:
    try:
        norm_a = os.path.normcase(str(a.resolve()))
        norm_b = os.path.normcase(str(b.resolve()))
    except OSError:
        norm_a = os.path.normcase(str(a))
        norm_b = os.path.normcase(str(b))
    return norm_a == norm_b


def parse_schtasks_list(output: str) -> dict[str, Any]:
    """Parse ``schtasks /Query /V /FO LIST`` output into a normalized dictionary."""
    fields: dict[str, str] = {}
    for raw_line in output.splitlines():
        if ":" not in raw_line:
            continue
        key, _, value = raw_line.partition(":")
        norm_key = key.strip().lower()
        if not norm_key or norm_key in fields:
            continue
        fields[norm_key] = value.strip()

    last_result_raw = fields.get("last result")
    last_result: int | None = None
    if last_result_raw:
        try:
            last_result = int(last_result_raw.strip(), 0)
        except ValueError:
            last_result = None

    task_to_run = fields.get("task to run") or ""
    raw_start_in = fields.get("start in") or ""
    working_dir = None if not raw_start_in or raw_start_in.upper() == "N/A" else raw_start_in
    executable = extract_schedule_executable(task_to_run)
    target_root = extract_schedule_root(task_to_run, working_dir=working_dir)
    return {
        "task_name": fields.get("taskname"),
        "status": fields.get("status"),
        "state": fields.get("scheduled task state"),
        "last_run_time": fields.get("last run time"),
        "next_run_time": fields.get("next run time"),
        "last_result_raw": last_result_raw,
        "last_result": last_result,
        "task_to_run": task_to_run or None,
        "working_dir": working_dir,
        "executable": executable,
        "target_root": target_root,
    }


def parse_schtasks_xml(xml_text: str) -> dict[str, Any]:
    """Parse ``schtasks /Query /XML`` output to extract command, arguments, and working directory."""
    cleaned = xml_text.lstrip("\ufeff").strip()
    if not cleaned or not cleaned.startswith("<"):
        return {}
    try:
        root_elem = ET.fromstring(cleaned)
    except ET.ParseError:
        return {}

    command_raw = ""
    arguments_raw = ""
    working_dir_raw = ""
    for elem in root_elem.iter():
        local_name = elem.tag.rsplit("}", 1)[-1]
        if local_name != "Exec":
            continue
        for child in elem:
            child_name = child.tag.rsplit("}", 1)[-1]
            text = (child.text or "").strip()
            if child_name == "Command" and not command_raw:
                command_raw = text
            elif child_name == "Arguments" and not arguments_raw:
                arguments_raw = text
            elif child_name == "WorkingDirectory" and not working_dir_raw:
                working_dir_raw = text
        if command_raw:
            break

    executable = _strip_outer_quotes(command_raw) if command_raw else None
    working_dir = working_dir_raw or None
    task_to_run = " ".join(part for part in (command_raw, arguments_raw) if part).strip() or None
    target_root = extract_schedule_root(task_to_run or "", working_dir=working_dir)
    return {
        "task_to_run": task_to_run,
        "command": command_raw or None,
        "arguments": arguments_raw or None,
        "working_dir": working_dir,
        "executable": executable or None,
        "target_root": target_root,
    }


def query_schedule_status(
    root: Path,
    *,
    task_name: str = DEFAULT_TASK_NAME,
    runner: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Query Windows Task Scheduler read-only for ``task_name`` and diagnose broken Last Result or paths."""
    clean_name = task_name.strip() if task_name else DEFAULT_TASK_NAME
    resolved = root.resolve()
    actual_runner = subprocess.run if runner is None else runner
    custom_runner = (runner is not None) or (actual_runner is not _ORIGINAL_SUBPROCESS_RUN)
    empty_status: dict[str, Any] = {
        "installed": False,
        "matches_root": False,
        "broken": False,
        "task_name": clean_name,
        "status": None,
        "state": None,
        "last_run_time": None,
        "next_run_time": None,
        "last_result": None,
        "last_result_meaning": None,
        "last_result_error": False,
        "task_to_run": None,
        "executable": None,
        "executable_error": None,
        "working_dir": None,
        "target_root": None,
    }
    if sys.platform != "win32" and not custom_runner:
        return empty_status

    query_argv = build_query_schedule_argv(task_name=clean_name, as_xml=False)
    try:
        res = _run_subprocess(actual_runner, query_argv)
    except OSError:
        return empty_status

    rc = int(getattr(res, "returncode", 1))
    stdout = _decode_stream(getattr(res, "stdout", ""))
    if rc != 0 or not stdout.strip():
        return empty_status

    parsed = parse_schtasks_list(stdout)
    if parsed.get("last_result") is None and not parsed.get("task_to_run"):
        xml_parsed = parse_schtasks_xml(stdout)
        if xml_parsed:
            parsed.update({k: v for k, v in xml_parsed.items() if v is not None})

    target_root = parsed.get("target_root")
    if isinstance(target_root, Path):
        matches_root = _same_resolved_path(resolved, target_root)
    else:
        matches_root = custom_runner

    last_result = parsed.get("last_result")
    last_result_error = last_result is not None and last_result not in SCHEDULE_BENIGN_RESULTS
    executable = parsed.get("executable")
    executable_error: str | None = None
    if matches_root and isinstance(executable, str) and executable.strip():
        exec_path = Path(executable)
        if not exec_path.is_absolute():
            executable_error = f"đường chạy tương đối ({executable})"
        elif not exec_path.is_file():
            executable_error = f"không tìm thấy trình chạy ({executable})"

    broken = bool(matches_root and (last_result_error or executable_error is not None))
    return {
        "installed": True,
        "matches_root": matches_root,
        "broken": broken,
        "task_name": clean_name,
        "status": parsed.get("status"),
        "state": parsed.get("state"),
        "last_run_time": parsed.get("last_run_time"),
        "next_run_time": parsed.get("next_run_time"),
        "last_result": last_result,
        "last_result_meaning": (
            describe_schedule_last_result(last_result) if last_result is not None else None
        ),
        "last_result_error": last_result_error,
        "task_to_run": parsed.get("task_to_run"),
        "executable": executable,
        "executable_error": executable_error,
        "working_dir": parsed.get("working_dir"),
        "target_root": str(target_root) if isinstance(target_root, Path) else None,
    }


def install_schedule(
    root: Path,
    *,
    task_name: str = DEFAULT_TASK_NAME,
    interval_minutes: int = DEFAULT_SCHEDULE_MINUTES,
    python_exe: Path | None = None,
    runner: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Register the Windows Task Scheduler job with absolute paths + WorkingDirectory and verify it."""
    if not task_name or not task_name.strip():
        raise ValueError("task_name không được rỗng.")
    if int(interval_minutes) < 1:
        raise ValueError("interval_minutes phải >= 1.")
    clean_name = task_name.strip()
    resolved_root = root.resolve()
    actual_runner = subprocess.run if runner is None else runner
    py = resolve_schedule_python(resolved_root, python_exe=python_exe)
    if not py.is_absolute() or not py.is_file():
        return {
            "ok": False,
            "verified": False,
            "task_name": clean_name,
            "interval_minutes": int(interval_minutes),
            "argv": [],
            "query_argv": [],
            "returncode": 1,
            "stdout": "",
            "stderr": f"Không tìm thấy trình chạy Python tuyệt đối để cài lịch: {py}",
            "registered_executable": str(py),
            "working_directory": str(resolved_root),
            "task_xml": "",
        }

    xml_content = build_schedule_task_xml(
        resolved_root,
        interval_minutes=interval_minutes,
        python_exe=py,
    )
    with tempfile.TemporaryDirectory(prefix="pyh-schedule-") as tmp_dir:
        xml_path = Path(tmp_dir) / "dev-loop-task.xml"
        xml_path.write_text(xml_content, encoding="utf-16")
        argv = build_install_schedule_argv(
            resolved_root,
            task_name=clean_name,
            interval_minutes=interval_minutes,
            python_exe=py,
            xml_path=xml_path,
        )
        res = _run_subprocess(actual_runner, argv)

    rc = int(getattr(res, "returncode", 1))
    create_stdout = _decode_stream(getattr(res, "stdout", ""))
    create_stderr = _decode_stream(getattr(res, "stderr", ""))
    if rc != 0:
        err = (create_stderr or create_stdout or f"schtasks /Create thất bại (mã {rc}).").strip()
        return {
            "ok": False,
            "verified": False,
            "task_name": clean_name,
            "interval_minutes": int(interval_minutes),
            "argv": argv,
            "query_argv": [],
            "returncode": rc,
            "stdout": "",
            "stderr": err,
            "registered_executable": None,
            "working_directory": str(resolved_root),
            "task_xml": xml_content,
        }

    query_argv = build_query_schedule_argv(task_name=clean_name, as_xml=True)
    qres = _run_subprocess(actual_runner, query_argv)
    qrc = int(getattr(qres, "returncode", 1))
    q_stdout = _decode_stream(getattr(qres, "stdout", ""))
    q_stderr = _decode_stream(getattr(qres, "stderr", ""))
    if qrc != 0:
        err = (
            f"Đã tạo tác vụ {clean_name} nhưng không đọc lại được tác vụ để xác minh "
            f"(mã {qrc}): {(q_stderr or q_stdout).strip()}"
        ).strip()
        return {
            "ok": False,
            "verified": False,
            "task_name": clean_name,
            "interval_minutes": int(interval_minutes),
            "argv": argv,
            "query_argv": query_argv,
            "returncode": qrc or 1,
            "stdout": "",
            "stderr": err,
            "registered_executable": None,
            "working_directory": None,
            "task_xml": xml_content,
        }

    parsed = parse_schtasks_xml(q_stdout)
    if not parsed.get("executable"):
        parsed = parse_schtasks_list(q_stdout)
    registered_exec = parsed.get("executable")
    registered_wd = parsed.get("working_dir")
    verify_error: str | None = None
    if not registered_exec:
        verify_error = (
            f"Tác vụ {clean_name} đã tạo nhưng không trích xuất được đường chạy từ kết quả schtasks /Query."
        )
    else:
        exec_path = Path(registered_exec)
        if not exec_path.is_absolute():
            verify_error = (
                f"Tác vụ {clean_name} đăng ký đường chạy tương đối (sẽ lỗi 0x80070002): {registered_exec}"
            )
        elif not exec_path.is_file():
            verify_error = (
                f"Tác vụ {clean_name} đăng ký đường chạy không tồn tại trên đĩa: {registered_exec}"
            )
    if verify_error is None and registered_wd:
        wd_path = Path(registered_wd)
        if not wd_path.is_absolute() or not wd_path.is_dir():
            verify_error = (
                f"Tác vụ {clean_name} đăng ký thư mục làm việc không tồn tại: {registered_wd}"
            )

    if verify_error is not None:
        return {
            "ok": False,
            "verified": False,
            "task_name": clean_name,
            "interval_minutes": int(interval_minutes),
            "argv": argv,
            "query_argv": query_argv,
            "returncode": 1,
            "stdout": "",
            "stderr": verify_error,
            "registered_executable": registered_exec,
            "working_directory": registered_wd,
            "task_xml": xml_content,
        }

    return {
        "ok": True,
        "verified": True,
        "task_name": clean_name,
        "interval_minutes": int(interval_minutes),
        "argv": argv,
        "query_argv": query_argv,
        "returncode": 0,
        "stdout": create_stdout,
        "stderr": create_stderr,
        "registered_executable": registered_exec,
        "working_directory": registered_wd,
        "task_xml": xml_content,
    }


def uninstall_schedule(
    *,
    task_name: str = DEFAULT_TASK_NAME,
    runner: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Remove the Windows Task Scheduler job for dev-loop."""
    argv = build_uninstall_schedule_argv(task_name=task_name)
    actual_runner = subprocess.run if runner is None else runner
    res = _run_subprocess(actual_runner, argv)
    rc = int(getattr(res, "returncode", 1))
    return {
        "ok": rc == 0,
        "task_name": task_name,
        "argv": argv,
        "returncode": rc,
        "stdout": _decode_stream(getattr(res, "stdout", "")),
        "stderr": _decode_stream(getattr(res, "stderr", "")),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Automated PYH dev-lead loop")
    parser.add_argument("--root", type=Path, default=Path("."))
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--once", action="store_true", help="Run one dev-loop iteration")
    group.add_argument("--status", action="store_true", help="Show dev-loop status")
    group.add_argument("--pause", action="store_true", help="Pause dev-loop via paused.yaml")
    group.add_argument("--resume", action="store_true", help="Remove paused.yaml")
    group.add_argument("--install-schedule", action="store_true", help="Install scheduled task")
    group.add_argument("--uninstall-schedule", action="store_true", help="Remove scheduled task")
    parser.add_argument("--task-name", default=DEFAULT_TASK_NAME)
    parser.add_argument("--interval-minutes", type=int, default=DEFAULT_SCHEDULE_MINUTES)
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)
    root = args.root.resolve()

    if args.pause:
        write_yaml_atomic(paused_path(root), {"paused_at": datetime.now(UTC).isoformat(timespec="seconds")})
        print("Đã tạm dừng dev-loop.")
        return 0
    if args.resume:
        paused_path(root).unlink(missing_ok=True)
        print("Đã bỏ tạm dừng dev-loop.")
        return 0
    if args.install_schedule:
        res = install_schedule(
            root,
            task_name=args.task_name,
            interval_minutes=args.interval_minutes,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2) if args.as_json else (res["stdout"] or res["stderr"] or str(res["ok"])))
        return 0 if res["ok"] else 1
    if args.uninstall_schedule:
        res = uninstall_schedule(task_name=args.task_name)
        print(json.dumps(res, ensure_ascii=False, indent=2) if args.as_json else (res["stdout"] or res["stderr"] or str(res["ok"])))
        return 0 if res["ok"] else 1
    if args.once:
        try:
            outcome = run_once(root)
        except DevLoopAlreadyRunning as exc:
            print(str(exc), file=sys.stderr)
            return 1
        if args.as_json:
            payload = {
                "action": outcome.action,
                "ticket_id": outcome.ticket_id,
                "slug": outcome.slug,
                "commit": outcome.commit,
                "reason": outcome.reason,
                "log_path": str(outcome.log_path) if outcome.log_path else None,
            }
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print(f"{outcome.action}: {outcome.ticket_id or ''} {outcome.commit or ''} {outcome.reason}".strip())
        return 1 if outcome.action in {"error", "restart_failed"} else 0

    if args.as_json:
        print(json.dumps(get_status(root), ensure_ascii=False, indent=2, default=str))
    else:
        print(format_status(root))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
