"""Invoke coding agents with quota-exhaustion failover."""

import difflib
import hashlib
import json
import logging
import math
import os
import re
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Callable, Iterator, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import sleep
from typing import Any

from healthvideo.company import REPO_ROOT, ModelSlot
from healthvideo.env import child_env
from healthvideo.failures import (
    HEADLESS_PERMISSION_PATTERNS,
    classify_failure,
)
from healthvideo.process import (
    UnsafeBatchLauncherError,
    is_same_process,
    prepare_subprocess_argv,
    process_token,
    run_with_deadline,
    terminate_process_tree,
    timeout_diagnostic,
)
from healthvideo.storage.files import (
    AGENT_UTF8_RULE,
    canonical_json_hash,
    read_yaml,
    write_text_atomic,
    write_yaml_atomic,
)
from healthvideo.workflows.incidents import (
    AGENT_ACCOUNT_FIELD,
    Incident,
    RuntimeIncidentError,
    Target,
)

RUNNING_MARKER = ".agent-running"
_LOG = logging.getLogger(__name__)
QUOTA_FILE = Path("cache/agent-quota.yaml")
ACTIVITY_FILE = Path("topics/logs/activity.jsonl")
# A CLI that does not say when its quota resets rests this long.
DEFAULT_REST = timedelta(hours=5)
# Prompts longer than this reach argv-only CLIs (agy) through a file.
MAX_ARGV_PROMPT = 8000
AGENT_TIMEOUT = 15 * 60
DEFAULT_IDLE_TIMEOUT = 300.0
IDLE_TIMEOUT_ENV = "PYH_AGENT_IDLE_TIMEOUT_S"
_SUBPROCESS_RUN = subprocess.run
STEP_TIMEOUTS = {
    'chat': 120, 'chat_deep': 300, 'posts': 600, 'feedback_inbox': 300,
    'coordinator': 120, 'coordinator_senior': 300,
    'topic_research': 600, 'channel_analytics': 600,
    'storyboard_design': 900, 'voice_prep': 300, 'shorts_plan': 600,
    'script_review': 900, 'visual_review': 900, 'product_review': 900,
    'research': 1800, 'draft': 1800, 'revise_medical': 1800,
    'revise_production': 1800, 'revise_product': 1800,
}


@dataclass(frozen=True)
class AgentCli:
    """CLI configuration for an external coding agent."""

    name: str
    argv: tuple[str, ...]
    prompt_via_stdin: bool


CODEX = AgentCli(
    "codex",
    ("codex", "exec", "--dangerously-bypass-approvals-and-sandbox", "-"),
    True,
)
AGY = AgentCli(
    "agy",
    (
        "agy",
        "-p",
        "{prompt}",
        "--mode",
        "accept-edits",
        # Headless mode cannot prompt; without this, shell tools are
        # auto-denied and the agent silently does nothing. Parity with
        # Codex's bypass flag; approval gates still need the TTY PIN.
        "--dangerously-skip-permissions",
        "--print-timeout",
        "0s",
        "--model",
        "gemini-pro-orchestrator",
    ),
    False,
)
# Claude runs headless with a fixed tool allowlist instead of bypassing permissions;
# anything outside the list is refused, and the user's hooks stay on.
CLAUDE = AgentCli(
    "claude",
    (
        "claude",
        "-p",
        "--permission-mode",
        "acceptEdits",
        "--allowedTools",
        "Read,Write,Edit,Glob,Grep,WebSearch,WebFetch,Bash(healthvideo:*),PowerShell(healthvideo:*)",
        "--model",
        "opus",
    ),
    True,
)
OMNIROUTE = AgentCli(
    'omniroute',
    ('codex', 'exec', '--dangerously-bypass-approvals-and-sandbox',
     '-c', 'model_provider="pyh_omniroute"',
     '-c', 'model_providers.pyh_omniroute.name="PYH OmniRoute"',
     '-c', 'model_providers.pyh_omniroute.wire_api="responses"',
     '-c', 'model_providers.pyh_omniroute.env_key="PYH_OMNIROUTE_API_KEY"',
     '-c', 'model_reasoning_effort="medium"', '-'),
    True,
)
AGENT_CLIS: dict[str, AgentCli] = {
    "claude": CLAUDE, "codex": CODEX, "agy": AGY, 'omniroute': OMNIROUTE,
}

QUOTA_PATTERNS: tuple[str, ...] = (
    "usage limit",
    "usage_limit_reached",
    "rate limit",
    "rate_limit_exceeded",
    "quota",
    "resource_exhausted",
    "429",
    "limit reached",
    "hit your limit",
    "hit your weekly limit",
    "weekly limit",
    "daily limit",
    "spending limit",
    # Claude CLI login without a usable plan: fail over instead of blocking the topic.
    "can't use your claude subscription",
)

PERMISSION_DENIED_PATTERNS: tuple[str, ...] = HEADLESS_PERMISSION_PATTERNS

# Provider overload (seen 2026-11-13: agy 503 "No capacity available for model ...").
BUSY_PATTERNS: tuple[str, ...] = ("no capacity available", "high traffic", "code 503", "overloaded")
BUSY_REST = timedelta(minutes=10)
MODEL_UNAVAILABLE = re.compile(
    r'model_not_found|unknown model|invalid model|unsupported model|'
    r'model[^\n]{0,180}?(?:not available|not found|not supported|does not exist)',
    re.IGNORECASE,
)
# 3D.56 (bác sĩ 2026-12-10): provider khóa tài khoản (403/ToS) thì dừng và chờ bác sĩ, không tự xoay
# sang tài khoản/CLI khác. 403 chỉ tính khi nằm trên dòng lỗi cuối của CLI (AGY_ERROR:/ERROR:), không
# tính 403 do agent tải trang web trong lúc làm việc.
ACCOUNT_BLOCK_PATTERN = re.compile(
    r'violat\w*[^\n]{0,200}terms of service|terms of service[^\n]{0,200}violat|\btos violation\b'
    r'|\baccount\b[^\n]{0,80}\b(?:locked|disabled|suspended|banned|deactivated)\b'
    r'|\b(?:locked|disabled|suspended|banned|deactivated)\b[^\n]{0,80}\baccount\b'
    r'|^[ \t]*(?:agy_error|error)\b[^\n]*(?:\b403\b|\bpermission_denied\b)',
    re.IGNORECASE | re.MULTILINE,
)
# Only the tail of a failed run holds the CLI's own terminal error.
ACCOUNT_SCAN_CHARS = 6000
ACCOUNT_BLOCK_FILE = Path("cache/agent-account-block.yaml")

SHARED_CODE_PREFIXES: tuple[str, ...] = ("src/", "video/src/", "tests/")
CODE_WRITER_ROLES: frozenset[str] = frozenset({"repair_engineer"})
AGENT_TURNS_DIR = Path("cache/agent-turns")
LAST_CODE_WRITER_FILE = "last-code-writer.json"
_GIT_OPERATION_MARKERS: tuple[str, ...] = (
    "index.lock",
    "MERGE_HEAD",
    "CHERRY_PICK_HEAD",
    "REBASE_HEAD",
    "rebase-merge",
    "rebase-apply",
)
CONTENT_SCOPE_RULE = (
    "QUY TẮC PHẠM VI BẮT BUỘC: Vai nội dung/sản xuất CHỈ được đọc/sửa tệp trong thư mục revision "
    "hiện hành của dự án (`projects/<slug>/revisions/<rev>/`). "
    "TUYỆT ĐỐI KHÔNG tạo, sửa hoặc xóa tệp trong `src/`, `video/src/` hoặc `tests/`."
)
_MAX_SNAPSHOT_BYTES = 2_000_000


@dataclass(frozen=True)
class AgentResult:
    """Outcome of a single agent CLI invocation."""

    agent: str
    ok: bool
    quota_exhausted: bool
    log_path: Path
    model: str = ""
    failure_kind: str | None = None
    used_local: bool = False
    local_data: Any = None
    timed_out: bool = False


class AllAgentsExhausted(RuntimeError):
    """Raised when every slot of a chain is resting or just ran out of quota."""

    def __init__(self, earliest_return: datetime | None = None) -> None:
        self.earliest_return = earliest_return
        when = earliest_return.strftime("%H:%M %d/%m") if earliest_return else "chưa rõ"
        super().__init__(f"Mọi model trong chuỗi đều hết lượt; sớm nhất trở lại: {when}")


class AgentAccountBlocked(RuntimeIncidentError):
    """A CLI account is locked (403/ToS): the chain stops and the doctor decides; no account rotation."""

    def __init__(self, cli: str, incident: Incident) -> None:
        self.cli = cli
        super().__init__(incident)


def _account_entries(root: Path) -> list[dict]:
    path = root / ACCOUNT_BLOCK_FILE
    if not path.is_file():
        return []
    return [entry for entry in read_yaml(path).get("entries") or [] if isinstance(entry, dict)]


def account_blocks(root: Path) -> list[dict]:
    """CLI accounts the factory refuses to call until the doctor confirms they are fixed."""
    return _account_entries(root)


def account_block(root: Path, cli: str) -> dict | None:
    return next((entry for entry in _account_entries(root) if entry.get("cli") == cli), None)


def record_account_block(root: Path, cli: str, *, reason: str, at: datetime, **context: str) -> dict:
    path = root / ACCOUNT_BLOCK_FILE
    with _quota_lock(path):
        existing = account_block(root, cli)
        if existing is not None:
            return existing
        entry = {"cli": cli, "blocked_at": at.isoformat(timespec="seconds"), "reason": reason, **context}
        write_yaml_atomic(path, {"version": 1, "entries": [*_account_entries(root), entry]})
        return entry


def clear_account_block(
    root: Path,
    cli: str,
    *,
    answered_at: datetime | None = None,
    blocked_at: str | None = None,
) -> bool:
    """Lift a CLI block; a newer block recorded after ``answered_at`` stays."""
    path = root / ACCOUNT_BLOCK_FILE
    if not path.is_file():
        return False
    with _quota_lock(path):
        entries = _account_entries(root)
        kept = [
            entry for entry in entries
            if entry.get("cli") != cli or (
                answered_at is not None
                and _when(entry["blocked_at"]) > answered_at
                and (blocked_at is None or entry.get("blocked_at") != blocked_at)
            )
        ]
        if len(kept) == len(entries):
            return False
        write_yaml_atomic(path, {"version": 1, "entries": kept})
        return True


def _account_reason(output: str) -> str:
    match = ACCOUNT_BLOCK_PATTERN.search(output)
    if match is None:
        return "tài khoản bị từ chối"
    start = output.rfind("\n", 0, match.start()) + 1
    end = output.find("\n", match.end())
    return output[start:end if end >= 0 else None].strip()[:300]


def _account_incident(cwd: Path, slug: str, step: str, block: dict) -> Incident:
    cli = str(block["cli"])
    manifest = cwd / "projects" / slug / "project.yaml"
    revision = str(read_yaml(manifest).get("active_revision") or "") if manifest.is_file() else ""
    message = (
        f"Tài khoản {cli} bị nhà cung cấp khóa hoặc từ chối (403/ToS): {block.get('reason') or ''}. "
        f"Xưởng đã dừng gọi {cli} và không tự chuyển tài khoản khác; bác sĩ kiểm tra tài khoản rồi xác nhận "
        f"để chạy lại."
    )
    return Incident(
        revision, step, "feedback_clarification", Target(field=AGENT_ACCOUNT_FIELD),
        canonical_json_hash([cli, block.get("blocked_at")]), "doctor_decision", message,
        evidence=(str(block["log"]),) if block.get("log") else (),
        details={"requires_doctor": "account", "cli": cli, "blocked_at": block.get("blocked_at")},
    )


def _stop_for_account(cwd: Path, slug: str, step: str, block: dict) -> AgentAccountBlocked:
    """Open (or reuse) the doctor's question for a project, then return the stop error."""
    incident = _account_incident(cwd, slug, step, block)
    if (cwd / "projects" / slug / "project.yaml").is_file():
        from healthvideo.workflows import doctor_questions

        cli = incident.details["cli"]
        try:
            doctor_questions.ask(
                cwd, slug, station=step, kind="feedback_clarification",
                question=f"{incident.message} Xác nhận sau khi đã xử lý tài khoản.",
                options=[
                    {"id": "agent_account_restored", "label": f"Tài khoản {cli} đã được mở lại"},
                    {"id": "agent_account_changed", "label": f"Bác sĩ đã đăng nhập {cli} bằng tài khoản khác"},
                ],
                allow_free_text=False, incident=incident,
            )
        except (OSError, ValueError) as error:
            _LOG.warning("Could not open the doctor question for the %s account block: %s", cli, error)
    return AgentAccountBlocked(str(block["cli"]), incident)


def argv_for(slot: ModelSlot) -> tuple[AgentCli, list[str]]:
    """Return the CLI for a slot and its argv with the slot's model flag."""
    cli = AGENT_CLIS[slot.cli]
    argv = list(cli.argv)
    if "--model" in argv:  # claude, agy
        argv[argv.index("--model") + 1] = slot.model
    else:  # codex reads the prompt from the trailing "-"
        dash = argv.index("-")
        argv[dash:dash] = ["-m", slot.model]
    return cli, argv


def _when(value: object) -> datetime:
    moment = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    return moment if moment.tzinfo else moment.astimezone()


@contextmanager
def _quota_lock(path: Path):
    """Serialize quota read/modify/write across factory and dashboard processes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(path.suffix + '.lock').open('a+b') as stream:
        if stream.tell() == 0:
            stream.write(b'\0')
            stream.flush()
        stream.seek(0)
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == 'nt':
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def _quota_group(cli: str, model: str) -> str | None:
    """Return the account-level quota bucket for CLIs with per-family limits."""
    lower = model.lower()
    if cli == "agy":
        if lower.startswith("gemini-"):
            return "gemini-*"
        if lower.startswith(("claude-", "gpt-")):
            return "claude-gpt-*"
        return None
    if cli == "omniroute" and lower.startswith("agy/"):
        sub = lower.removeprefix("agy/")
        if sub.startswith("gemini-"):
            return "agy/gemini-*"
        if sub.startswith(("claude-", "gpt-")):
            return "agy/claude-gpt-*"
    return None


def _account_rest_slot(slot: ModelSlot) -> ModelSlot:
    group = _quota_group(slot.cli, slot.model)
    if group is not None:
        return ModelSlot(cli=slot.cli, model=group)
    if slot.cli == "agy":
        return slot
    return ModelSlot(cli=slot.cli, model="*")


class QuotaBook:
    """Slots resting after a quota hit; ``model: '*'`` rests every model of a CLI."""

    def __init__(self, path: Path = REPO_ROOT / QUOTA_FILE) -> None:
        self.path = path

    def _entries(self) -> list[dict]:
        if not self.path.is_file():
            return []
        return list(read_yaml(self.path).get("entries") or [])

    def _until(self, slot: ModelSlot, now: datetime) -> datetime | None:
        group = _quota_group(slot.cli, slot.model)
        matches = {slot.model, "*"}
        if group is not None:
            matches.add(group)
        times = [
            _when(entry["resting_until"]) for entry in self._entries()
            if entry["cli"] == slot.cli and entry["model"] in matches
        ]
        return max((moment for moment in times if moment > now), default=None)

    def resting(self, slot: ModelSlot, now: datetime) -> bool:
        return self._until(slot, now) is not None

    def rest(self, slot: ModelSlot, until: datetime, reason: str) -> None:
        with _quota_lock(self.path):
            entries = [
                entry for entry in self._entries()
                if (entry["cli"], entry["model"]) != (slot.cli, slot.model)
            ]
            entries.append({
                "cli": slot.cli,
                "model": slot.model,
                "resting_until": until.isoformat(timespec="seconds"),
                "reason": reason,
            })
            write_yaml_atomic(self.path, {"version": 1, "entries": entries})

    def earliest_return(self, slots: Sequence[ModelSlot], now: datetime) -> datetime | None:
        times = [self._until(slot, now) for slot in slots]
        return min((moment for moment in times if moment is not None), default=None)

    def restore(self, cli: str, model: str = '*') -> frozenset[datetime]:
        """Remove exactly this quota entry; return deadlines unique to the restored CLI."""
        with _quota_lock(self.path):
            entries = self._entries()
            kept = [entry for entry in entries if (entry['cli'], entry['model']) != (cli, model)]
            if len(kept) == len(entries):
                return frozenset()
            write_yaml_atomic(self.path, {'version': 1, 'entries': kept})
            deadlines = {_when(entry['resting_until']) for entry in entries
                         if (entry['cli'], entry['model']) == (cli, model)}
            return frozenset(deadlines - {_when(entry['resting_until']) for entry in kept})

    def snapshot(self, now: datetime) -> list[dict]:
        return [entry for entry in self._entries() if _when(entry["resting_until"]) > now]


_RESET_AT = re.compile(
    r"(?:try again|resets?)(?:\s+at)?\s+(\d{1,2})(?::(\d{2})\s*(am|pm)?|\s*(am|pm))\b",
    re.IGNORECASE,
)
_RESET_IN = re.compile(
    r"(?:resets?|try again)\s+in\s+"
    r"(?=\d+\s*(?:hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)(?![a-z]))"
    r"(?:(?P<hours>\d+)\s*(?:hours?|hrs?|h)(?![a-z]))?"
    r"\s*(?:(?P<minutes>\d+)\s*(?:minutes?|mins?|m)(?![a-z]))?"
    r"\s*(?:(?P<seconds>\d+)\s*(?:seconds?|secs?|s)(?![a-z]))?",
    re.IGNORECASE,
)
_ACCOUNT = re.compile(r"\b(account|plan|weekly|subscription|session)\b", re.IGNORECASE)


def parse_reset(output: str, now: datetime) -> datetime | None:
    """Read the reset time a CLI printed; None when it gave none."""
    match = _RESET_AT.search(output)
    if match:
        hour, minute = int(match[1]), int(match[2] or 0)
        half = (match[3] or match[4] or "").lower()
        if half:
            hour = hour % 12 + (12 if half == "pm" else 0)
        if hour > 23 or minute > 59:
            return None
        moment = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        return moment if moment > now else moment + timedelta(days=1)
    match = _RESET_IN.search(output)
    if match:
        return now + timedelta(
            hours=int(match.group("hours") or 0),
            minutes=int(match.group("minutes") or 0),
            seconds=int(match.group("seconds") or 0),
        )
    return None


def _quota_reason(output: str) -> str:
    for line in reversed(output.splitlines()):
        if any(pattern in line.lower() for pattern in QUOTA_PATTERNS):
            return line.strip()[:200]
    return "hết lượt"


def _remove_job_marker(path: Path) -> bool:
    """Retry a Windows sharing/access violation without losing the agent result."""
    for delay in (0.0, 0.02, 0.05, 0.1, 0.2):
        if delay:
            sleep(delay)
        try:
            path.unlink(missing_ok=True)
            return True
        except PermissionError as error:
            if getattr(error, 'winerror', None) not in {5, 32, 33}:
                raise
    _LOG.warning("Could not remove agent status file after retry: %s", path)
    return False


class _IdleTimeoutExpired(subprocess.TimeoutExpired):
    """Raised when a CLI subprocess emits no new output within the idle window."""

    def __init__(self, cmd: Sequence[str], idle_timeout: float, output: str = "") -> None:
        super().__init__(cmd, idle_timeout, output=output)
        self.idle_timeout = idle_timeout


def _format_seconds(seconds: float) -> str:
    if float(seconds).is_integer():
        return str(int(seconds))
    return f"{seconds:.2f}".rstrip("0").rstrip(".")


def _resolve_idle_timeout(idle_timeout: float | None, timeout: float) -> float | None:
    if idle_timeout is None:
        raw = os.environ.get(IDLE_TIMEOUT_ENV, "").strip()
        if raw:
            try:
                resolved = float(raw)
            except ValueError:
                resolved = DEFAULT_IDLE_TIMEOUT
        else:
            resolved = DEFAULT_IDLE_TIMEOUT
    else:
        resolved = float(idle_timeout)
    if not math.isfinite(resolved) or resolved <= 0 or resolved >= timeout:
        return None
    return resolved


def _run_with_idle_timeout(
    argv: list[str],
    *,
    log_path: Path,
    timeout: float,
    idle_timeout: float,
    on_spawn: Callable[[int, str | None], None] | None = None,
    cwd: Path,
    stdin_input: str | None,
    env: dict[str, str],
    heartbeat_path: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a real CLI subprocess while monitoring its log file for silent hangs."""
    if not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout must be positive and finite")
    poll_interval = min(0.05, idle_timeout / 10.0) if idle_timeout < 5.0 else 0.5
    popen_kwargs: dict[str, Any] = (
        {"creationflags": subprocess.CREATE_NO_WINDOW}
        if os.name == "nt"
        else {"start_new_session": True}
    )
    child: subprocess.Popen[bytes] | None = None
    child_pid: int | None = None
    child_token: str | None = None

    def kill_tree() -> None:
        if child is None or child.poll() is not None:
            return
        if child_pid is not None and (child_token is None or is_same_process(child_pid, child_token)):
            terminate_process_tree(child_pid)
        if child.poll() is None:
            child.kill()
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass

    def heartbeat_signature() -> tuple[int, int] | None:
        if heartbeat_path is not None:
            try:
                stat = heartbeat_path.stat()
            except OSError:
                return None
            return stat.st_size, stat.st_mtime_ns
        return None

    timed_out_reason: str | None = None
    with ExitStack() as stack:
        stdin_handle = None
        if stdin_input is not None:
            stdin_file = stack.enter_context(tempfile.TemporaryFile())
            stdin_file.write(stdin_input.encode("utf-8"))
            stdin_file.flush()
            stdin_file.seek(0)
            stdin_handle = stdin_file
        log_stream = stack.enter_context(log_path.open("wb"))
        try:
            child = subprocess.Popen(
                argv,
                cwd=cwd,
                stdin=stdin_handle,
                stdout=log_stream,
                stderr=subprocess.STDOUT,
                env=env,
                shell=False,
                **popen_kwargs,
            )
            child_pid = child.pid
            child_token = process_token(child_pid) if child_pid else None
            if on_spawn is not None and child_pid:
                on_spawn(child_pid, child_token)
            started = time.monotonic()
            wall_deadline = started + timeout
            last_activity = started
            initial_stat = os.fstat(log_stream.fileno())
            last_sig = (initial_stat.st_size, initial_stat.st_mtime_ns, heartbeat_signature())
            while True:
                now_mono = time.monotonic()
                st = os.fstat(log_stream.fileno())
                sig = (st.st_size, st.st_mtime_ns, heartbeat_signature())
                if sig != last_sig:
                    last_sig = sig
                    last_activity = now_mono
                if child.poll() is not None:
                    break
                if now_mono >= wall_deadline:
                    timed_out_reason = "wall"
                    kill_tree()
                    break
                if now_mono - last_activity >= idle_timeout:
                    timed_out_reason = "idle"
                    kill_tree()
                    break
                remaining_wall = wall_deadline - now_mono
                remaining_idle = (last_activity + idle_timeout) - now_mono
                wait_s = max(0.005, min(poll_interval, remaining_wall, remaining_idle))
                try:
                    child.wait(timeout=wait_s)
                    break
                except subprocess.TimeoutExpired:
                    pass
        except BaseException:
            kill_tree()
            raise
        finally:
            if child is not None and child.poll() is None:
                kill_tree()

    partial = log_path.read_text(encoding="utf-8", errors="replace") if log_path.is_file() else ""
    if timed_out_reason == "idle":
        raise _IdleTimeoutExpired(argv, idle_timeout, output=partial)
    if timed_out_reason == "wall":
        raise subprocess.TimeoutExpired(argv, timeout, output=partial)
    return subprocess.CompletedProcess(
        argv,
        child.returncode if child is not None and child.returncode is not None else 1,
        stdout=partial,
        stderr="",
    )


def invoke(
    agent: AgentCli,
    prompt: str,
    *,
    cwd: Path,
    log_dir: Path,
    runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    timeout: float = AGENT_TIMEOUT,
    idle_timeout: float | None = None,
    job_id: str | None = None,
    meta: dict | None = None,
) -> AgentResult:
    """Invoke a single agent CLI and capture its output to a UTF-8 log file."""
    if AGENT_UTF8_RULE not in prompt:
        prompt += '\n\n## Ghi tệp kết quả UTF-8\n' + AGENT_UTF8_RULE + '\n'
    log_dir.mkdir(parents=True, exist_ok=True)
    actual_job_id = job_id or uuid.uuid4().hex
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")
    log_path = log_dir / f"{timestamp}-{agent.name}.log"
    if agent.prompt_via_stdin:
        argv = list(agent.argv)
        stdin_input: str | None = prompt
    else:
        if len(prompt) > MAX_ARGV_PROMPT:
            # Windows caps a command line at 32,767 chars; long prompts go through a file.
            prompt_path = (log_dir / f"{timestamp}-{agent.name}-prompt.md").resolve()
            prompt_path.write_text(prompt, encoding="utf-8")
            prompt = f"Đọc và làm đúng theo toàn bộ nội dung file {prompt_path}"
        argv = [prompt if token == "{prompt}" else token for token in agent.argv]
        stdin_input = None

    env = child_env()
    # Override inherited opt-outs for every agent and its Python descendants.
    for key in list(env):
        if key.upper() in {'PYTHONUTF8', 'PYTHONIOENCODING'}:
            del env[key]
    env.update(PYTHONUTF8='1', PYTHONIOENCODING='utf-8')
    credentials: dict[str, str] = {}
    marker = log_dir / RUNNING_MARKER
    job_file = log_dir / f".job-{actual_job_id}.json"
    cancel_file = log_dir / f".cancelled-{actual_job_id}"
    started_at = datetime.now(UTC).isoformat()
    identity = {'job_id': actual_job_id, 'pid': os.getpid(),
                'process_token': process_token(os.getpid()), 'started_at': started_at}
    write_text_atomic(marker, f"{agent.name}\n{started_at}\n{json.dumps(identity)}\n")

    def on_spawn(child_pid: int, child_token: str | None) -> None:
        payload = {
            **identity,
            'agent': agent.name,
            'child_pid': child_pid,
            'child_process_token': child_token,
            **(meta or {}),
        }
        write_text_atomic(job_file, json.dumps(payload, ensure_ascii=False))

    try:
        if agent.name == 'omniroute':
            from healthvideo.omniroute import agent_environment

            config, credentials = agent_environment(cwd)
            env.update(credentials)
            dash = argv.index('-')
            argv[dash:dash] = ['-c', 'model_providers.pyh_omniroute.base_url='
                              + json.dumps(config.base_url)]
        prepared_argv = prepare_subprocess_argv(argv)
        effective_idle_timeout = _resolve_idle_timeout(idle_timeout, timeout)
        if runner is _SUBPROCESS_RUN and effective_idle_timeout is not None:
            with ExitStack() as stack:
                heartbeat_path = None
                if agent.name == 'agy':
                    # Agy print mode flushes its answer at turn end, even while tools run.
                    heartbeat_dir = stack.enter_context(tempfile.TemporaryDirectory(prefix='pyh-agy-'))
                    heartbeat_path = Path(heartbeat_dir) / 'cli.log'
                    prepared_argv.extend(['--log-file', str(heartbeat_path)])
                completed = _run_with_idle_timeout(
                    prepared_argv,
                    log_path=log_path,
                    timeout=timeout,
                    idle_timeout=effective_idle_timeout,
                    on_spawn=on_spawn,
                    cwd=cwd,
                    stdin_input=stdin_input,
                    env=env,
                    heartbeat_path=heartbeat_path,
                )
        else:
            completed = run_with_deadline(
                prepared_argv,
                timeout=timeout,
                runner=runner,
                on_spawn=on_spawn,
                cwd=cwd,
                input=stdin_input,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
            )
    except Exception as exc:  # noqa: BLE001 -- persist unexpected tool failures; never catch Ctrl+C.
        if isinstance(exc, _IdleTimeoutExpired):
            idle_label = _format_seconds(exc.idle_timeout)
            partial = (
                exc.output.decode("utf-8", errors="replace")
                if isinstance(exc.output, bytes)
                else exc.output or ""
            )
            prefix = f"CLI không xuất dữ liệu mới trong {idle_label}s (treo im lặng)"
            detail = f"{prefix}\n{partial}" if partial else prefix
        elif isinstance(exc, subprocess.TimeoutExpired):
            detail = timeout_diagnostic(exc)
        else:
            detail = str(exc)
        for secret in credentials.values():
            detail = detail.replace(secret, '[redacted]')
        exc_name = "TimeoutExpired" if isinstance(exc, _IdleTimeoutExpired) else type(exc).__name__
        log_path.write_text(f"{exc_name}: {detail}\n", encoding="utf-8")
        was_cancelled = cancel_file.is_file()
        _remove_job_marker(cancel_file)
        kind = ('cancelled' if was_cancelled
                else 'configuration' if isinstance(exc, UnsafeBatchLauncherError)
                or (agent.name == 'omniroute' and isinstance(exc, ValueError))
                else classify_failure(exc))
        return AgentResult(
            agent=agent.name,
            ok=False,
            quota_exhausted=False,
            log_path=log_path,
            failure_kind=kind,
            timed_out=isinstance(exc, subprocess.TimeoutExpired),
        )
    finally:
        # Keep the child identity available if the running marker survives.
        if _remove_job_marker(marker):
            _remove_job_marker(job_file)

    was_cancelled = cancel_file.is_file()
    _remove_job_marker(cancel_file)
    output = f"{completed.stdout or ''}{completed.stderr or ''}"
    for secret in credentials.values():
        output = output.replace(secret, '[redacted]')
    log_path.write_text(output, encoding="utf-8")
    if was_cancelled:
        return AgentResult(
            agent=agent.name,
            ok=False,
            quota_exhausted=False,
            log_path=log_path,
            failure_kind='cancelled',
        )
    lower_output = output.lower()
    permission_denied = any(
        pattern in lower_output for pattern in PERMISSION_DENIED_PATTERNS
    )
    ok = completed.returncode == 0 and not permission_denied
    diagnostic = output.replace(prompt, "")[-ACCOUNT_SCAN_CHARS:] if not ok else ""
    account_blocked = bool(diagnostic) and ACCOUNT_BLOCK_PATTERN.search(diagnostic) is not None
    quota_exhausted = (not ok) and not account_blocked and any(
        pattern.lower() in lower_output for pattern in QUOTA_PATTERNS
    )
    failure_kind = (
        None if ok
        else 'account_blocked' if account_blocked
        else 'configuration' if permission_denied
        else 'transient' if not lower_output.strip()
        else classify_failure(lower_output)
    )
    return AgentResult(
        agent=agent.name,
        ok=ok,
        quota_exhausted=quota_exhausted,
        log_path=log_path,
        failure_kind=failure_kind,
    )


def _no_window_flags() -> int:
    return subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


def _normalize_shared_path(raw: str) -> str:
    norm = raw.replace("\\", "/").strip()
    while norm.startswith("./"):
        norm = norm[2:]
    return norm


def _run_git(
    git_runner: Callable[..., Any],
    root: Path,
    argv: Sequence[str],
    *,
    text: bool = True,
) -> Any:
    kwargs: dict[str, Any] = {
        "cwd": root,
        "capture_output": True,
        "check": False,
        "shell": False,
        "creationflags": _no_window_flags(),
    }
    if text:
        kwargs["text"] = True
        kwargs["encoding"] = "utf-8"
        kwargs["errors"] = "replace"
    return git_runner(list(argv), **kwargs)


def _capture_shared_file(root: Path, rel: str, status: str) -> dict[str, Any]:
    target = root / rel
    if target.is_file() and not target.is_symlink():
        try:
            with target.open("rb") as fh:
                sha1 = hashlib.file_digest(fh, "sha1").hexdigest()
        except OSError:
            return {"status": status, "sha1": "missing", "content": None}
        try:
            content = target.read_bytes() if target.stat().st_size <= _MAX_SNAPSHOT_BYTES else None
        except OSError:
            content = None
        return {"status": status, "sha1": sha1, "content": content}
    return {"status": status, "sha1": "missing", "content": None}


def _prune_empty_dirs(start: Path, stop_dirs: set[Path], root_resolved: Path) -> None:
    parent = start
    while True:
        try:
            resolved = parent.resolve()
        except OSError:
            break
        if resolved in stop_dirs or not resolved.is_relative_to(root_resolved):
            break
        try:
            parent.rmdir()
        except OSError:
            break
        parent = parent.parent


def _decode_git_stdout(stdout: object, *, encoding: str = "utf-8") -> str:
    if stdout is None:
        return ""
    if isinstance(stdout, bytes):
        return stdout.decode(encoding, errors="replace")
    return str(stdout)


def _parse_iso_utc(raw: object) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        parsed = datetime.fromisoformat(raw.strip())
    except ValueError:
        return None
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def _resolve_git_dir(root: Path) -> Path | None:
    dot_git = root / ".git"
    if dot_git.is_dir():
        return dot_git.resolve()
    if dot_git.is_file():
        try:
            text = dot_git.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        for line in text.splitlines():
            if line.lower().startswith("gitdir:"):
                raw_dir = line.split(":", 1)[1].strip()
                if raw_dir:
                    candidate = Path(raw_dir)
                    if not candidate.is_absolute():
                        candidate = root / candidate
                    if candidate.is_dir():
                        return candidate.resolve()
    return None


def _git_operations_in_progress(root: Path) -> list[str]:
    git_dir = _resolve_git_dir(root)
    if git_dir is None:
        return []
    return [name for name in _GIT_OPERATION_MARKERS if (git_dir / name).exists()]


def _is_staged_status(status: str) -> bool:
    return bool(status) and status[:1] not in {" ", "?"}


def active_agent_turns(
    root: Path,
    *,
    exclude_turn_id: str | None = None,
) -> list[dict[str, Any]]:
    """Return live registered agent turns under ``cache/agent-turns``, pruning dead markers."""
    turns_dir = root / AGENT_TURNS_DIR
    if not turns_dir.is_dir():
        return []
    active: list[dict[str, Any]] = []
    for marker in sorted(turns_dir.glob("turn-*.json")):
        if marker.is_symlink():
            continue
        try:
            data = json.loads(marker.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _remove_job_marker(marker)
            continue
        if not isinstance(data, dict):
            _remove_job_marker(marker)
            continue
        pid = data.get("pid")
        token = data.get("process_token")
        if not isinstance(pid, int) or pid <= 0 or not isinstance(token, str) or not is_same_process(pid, token):
            _remove_job_marker(marker)
            continue
        if exclude_turn_id and data.get("turn_id") == exclude_turn_id:
            continue
        active.append(data)
    return active


def _live_job_turns(root: Path, *, exclude_turn_id: str | None = None) -> list[dict[str, Any]]:
    logs_root = root / "topics/logs"
    if not logs_root.is_dir():
        return []
    found: list[dict[str, Any]] = []
    for job_file in sorted(logs_root.rglob(".job-*.json")):
        if job_file.is_symlink():
            continue
        try:
            data = json.loads(job_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        if exclude_turn_id and data.get("job_id") == exclude_turn_id:
            continue
        child_pid = data.get("child_pid")
        child_token = data.get("child_process_token")
        parent_pid = data.get("pid")
        parent_token = data.get("process_token")
        child_alive = (
            isinstance(child_pid, int)
            and child_pid > 0
            and isinstance(child_token, str)
            and is_same_process(child_pid, child_token)
        )
        parent_alive = (
            isinstance(parent_pid, int)
            and parent_pid > 0
            and isinstance(parent_token, str)
            and is_same_process(parent_pid, parent_token)
        )
        if not (child_alive or parent_alive):
            continue
        role = str(data.get("role") or "").strip()
        if not role:
            continue
        found.append({
            "turn_id": str(data.get("job_id") or ""),
            "role": role,
            "slug": str(data.get("slug") or ""),
            "step": str(data.get("step") or ""),
            "is_code_writer": role in CODE_WRITER_ROLES,
            "started_at": data.get("started_at"),
        })
    return found


@contextmanager
def track_agent_turn(
    root: Path,
    *,
    role: str,
    slug: str,
    step: str,
    turn_id: str | None = None,
) -> Iterator[dict[str, Any]]:
    """Register an active agent turn by PID + process_token for parallel guard coordination."""
    tid = turn_id or uuid.uuid4().hex
    started_at = datetime.now(UTC).isoformat()
    pid = os.getpid()
    token = process_token(pid)
    is_code_writer = role in CODE_WRITER_ROLES
    record: dict[str, Any] = {
        "turn_id": tid,
        "pid": pid,
        "process_token": token,
        "role": role,
        "slug": slug,
        "step": step,
        "is_code_writer": is_code_writer,
        "started_at": started_at,
    }
    turns_dir = root / AGENT_TURNS_DIR
    turns_dir.mkdir(parents=True, exist_ok=True)
    marker = turns_dir / f"turn-{tid}.json"
    last_cw_path = turns_dir / LAST_CODE_WRITER_FILE
    write_text_atomic(marker, json.dumps(record, ensure_ascii=False))
    if is_code_writer:
        write_text_atomic(last_cw_path, json.dumps({**record, "ended_at": None}, ensure_ascii=False))
    try:
        yield record
    finally:
        _remove_job_marker(marker)
        if is_code_writer:
            ended_at = datetime.now(UTC).isoformat()
            write_text_atomic(
                last_cw_path,
                json.dumps({**record, "ended_at": ended_at}, ensure_ascii=False),
            )


def _overlapping_code_writer(
    root: Path,
    *,
    started_at: str | None,
    concurrent_turns: Sequence[dict[str, Any]],
) -> list[dict[str, Any]]:
    writers: list[dict[str, Any]] = [
        dict(item)
        for item in concurrent_turns
        if item.get("is_code_writer") or str(item.get("role") or "") in CODE_WRITER_ROLES
    ]
    last_cw_path = root / AGENT_TURNS_DIR / LAST_CODE_WRITER_FILE
    start_dt = _parse_iso_utc(started_at)
    if start_dt is not None and last_cw_path.is_file() and not last_cw_path.is_symlink():
        try:
            last_cw = json.loads(last_cw_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            last_cw = None
        if isinstance(last_cw, dict):
            ended_dt = _parse_iso_utc(last_cw.get("ended_at"))
            cw_pid = last_cw.get("pid")
            cw_token = last_cw.get("process_token")
            cw_alive = (
                ended_dt is None
                and isinstance(cw_pid, int)
                and cw_pid > 0
                and isinstance(cw_token, str)
                and is_same_process(cw_pid, cw_token)
            )
            if (ended_dt is not None and ended_dt >= start_dt) or cw_alive:
                cw_tid = last_cw.get("turn_id")
                if not any(w.get("turn_id") == cw_tid and cw_tid for w in writers):
                    writers.append(last_cw)
    return writers


def _git_head_commit(
    root: Path,
    *,
    git_runner: Callable[..., Any] = subprocess.run,
) -> str | None:
    if not (root / ".git").exists():
        return None
    proc = _run_git(git_runner, root, ["git", "rev-parse", "--verify", "HEAD"])
    if getattr(proc, "returncode", 1) != 0:
        return None
    return _decode_git_stdout(getattr(proc, "stdout", "")).strip() or None


def _git_head_changed_paths(
    root: Path,
    head_before: str,
    head_after: str,
    *,
    git_runner: Callable[..., Any] = subprocess.run,
) -> set[str]:
    proc = _run_git(
        git_runner,
        root,
        ["git", "diff", "--name-only", "-z", head_before, head_after, "--", "src", "video/src", "tests"],
        text=False,
    )
    if getattr(proc, "returncode", 1) != 0:
        return set()
    raw_stdout = _decode_git_stdout(getattr(proc, "stdout", b""))
    return {
        norm
        for item in raw_stdout.split("\x00")
        if (norm := _normalize_shared_path(item)) and norm.startswith(SHARED_CODE_PREFIXES)
    }


def snapshot_shared_code(
    root: Path,
    *,
    git_runner: Callable[..., Any] = subprocess.run,
) -> dict[str, dict[str, Any]] | None:
    """Capture SHA-1 and raw bytes of dirty/untracked shared-code files before an agent turn."""
    if not (root / ".git").exists():
        return None
    proc = _run_git(
        git_runner,
        root,
        ["git", "status", "--porcelain", "-z", "--untracked-files=all", "--", "src", "video/src", "tests"],
        text=False,
    )
    if getattr(proc, "returncode", 1) != 0:
        return None
    raw_stdout = _decode_git_stdout(getattr(proc, "stdout", b""))
    records = raw_stdout.split("\x00")
    entries: dict[str, dict[str, Any]] = {}
    i = 0
    while i < len(records):
        rec = records[i]
        i += 1
        if len(rec) < 4:
            continue
        status = rec[:2]
        rel = _normalize_shared_path(rec[3:])
        candidates = [(status, rel)]
        if ("R" in status or "C" in status) and i < len(records):
            orig = _normalize_shared_path(records[i])
            i += 1
            if orig:
                candidates.append((status, orig))
        for item_status, item_path in candidates:
            if item_path.startswith(SHARED_CODE_PREFIXES):
                entries[item_path] = _capture_shared_file(root, item_path, item_status)
    return entries


def _format_untracked_diff(rel: str, raw: bytes | None, previous_raw: bytes | None = None) -> str:
    if raw is None:
        return f"--- /dev/null\n+++ b/{rel}\n(file missing)\n"
    if b"\x00" in raw or (previous_raw is not None and b"\x00" in previous_raw):
        return f"--- /dev/null\n+++ b/{rel}\nBinary file ({len(raw)} bytes)\n"
    try:
        new_text = raw.decode("utf-8")
        old_lines = (
            previous_raw.decode("utf-8").splitlines(keepends=True)
            if previous_raw is not None
            else []
        )
    except UnicodeDecodeError:
        return f"--- /dev/null\n+++ b/{rel}\nBinary file ({len(raw)} bytes)\n"
    fromfile = f"a/{rel}" if previous_raw is not None else "/dev/null"
    diff_text = "".join(
        difflib.unified_diff(
            old_lines,
            new_text.splitlines(keepends=True),
            fromfile=fromfile,
            tofile=f"b/{rel}",
        )
    )
    if diff_text and not diff_text.endswith("\n"):
        diff_text += "\n"
    return diff_text


def enforce_shared_code_guard(
    root: Path,
    before: dict[str, dict[str, Any]] | None,
    *,
    log_dir: Path,
    slug: str,
    role: str,
    step: str,
    revision: str = "",
    git_runner: Callable[..., Any] = subprocess.run,
    turn_id: str | None = None,
    turn_started_at: str | None = None,
    concurrent_before: Sequence[dict[str, Any]] = (),
    head_before: str | None = None,
) -> dict[str, Any] | None:
    """Detect, patch-log, safely revert when isolated, and ticket shared-code writes."""
    if before is None:
        return None
    after = snapshot_shared_code(root, git_runner=git_runner)
    if after is None:
        return None
    changed = sorted(
        p
        for p in set(before) | set(after)
        if (before.get(p) or {}).get("sha1") != (after.get(p) or {}).get("sha1")
    )
    if not changed:
        return None

    head_after = _git_head_commit(root, git_runner=git_runner) if head_before else None
    head_moved = bool(head_before and head_after and head_before != head_after)
    head_diff_paths = (
        _git_head_changed_paths(root, head_before, head_after, git_runner=git_runner)
        if head_moved and head_before and head_after
        else set()
    )
    if head_moved:
        # Files that left the dirty snapshot cleanly because a new commit landed on HEAD
        # were committed by git/dev-lead, not modified by this content agent.
        changed = [p for p in changed if not (p in head_diff_paths and p not in after)]
        if not changed:
            return None

    concurrent_turns: list[dict[str, Any]] = []
    seen_turns: set[tuple[str, str, str, str]] = set()
    for item in (
        *concurrent_before,
        *active_agent_turns(root, exclude_turn_id=turn_id),
        *_live_job_turns(root, exclude_turn_id=turn_id),
    ):
        if not isinstance(item, dict):
            continue
        t_role = str(item.get("role") or "").strip()
        if not t_role:
            continue
        sig = (
            str(item.get("turn_id") or ""),
            t_role,
            str(item.get("slug") or ""),
            str(item.get("step") or ""),
        )
        if sig in seen_turns:
            continue
        seen_turns.add(sig)
        concurrent_turns.append(item)

    code_writers = _overlapping_code_writer(
        root,
        started_at=turn_started_at,
        concurrent_turns=concurrent_turns,
    )
    git_ops = _git_operations_in_progress(root)
    concurrent_roles = sorted({
        str(item.get("role") or "").strip()
        for item in (*concurrent_turns, *code_writers)
        if str(item.get("role") or "").strip()
    })

    patch_chunks: list[str] = []
    tracked_changed: list[str] = []
    staged_tracked: list[str] = []
    untracked_changed: list[str] = []
    for rel in changed:
        after_status = str((after.get(rel) or {}).get("status") or "")
        before_status = str((before.get(rel) or {}).get("status") or "")
        status = after_status or before_status
        if status.strip() == "??":
            untracked_changed.append(rel)
        else:
            tracked_changed.append(rel)
            if _is_staged_status(after_status) or _is_staged_status(before_status):
                staged_tracked.append(rel)

    if tracked_changed:
        diff_res = _run_git(git_runner, root, ["git", "diff", "--", *tracked_changed])
        diff_out = _decode_git_stdout(getattr(diff_res, "stdout", ""))
        if diff_out.strip():
            patch_chunks.append(diff_out if diff_out.endswith("\n") else diff_out + "\n")
    if staged_tracked:
        cached_res = _run_git(git_runner, root, ["git", "diff", "--cached", "--", *staged_tracked])
        cached_out = _decode_git_stdout(getattr(cached_res, "stdout", ""))
        if cached_out.strip():
            patch_chunks.append(cached_out if cached_out.endswith("\n") else cached_out + "\n")
    for rel in untracked_changed:
        target = root / rel
        raw = target.read_bytes() if target.is_file() else None
        prev_raw = (before.get(rel) or {}).get("content")
        chunk = _format_untracked_diff(rel, raw, prev_raw)
        if chunk:
            patch_chunks.append(chunk)

    patch_text = "\n".join(chunk.rstrip("\n") for chunk in patch_chunks if chunk).strip()
    if patch_text:
        patch_text += "\n"
    else:
        patch_text = f"# Shared code violation by {role} at {step}: {', '.join(changed)}\n"

    log_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")
    patch_path = log_dir / f"{timestamp}-shared-code-violation.patch"
    write_text_atomic(patch_path, patch_text)

    skip_reasons: list[str] = []
    if code_writers:
        skip_reasons.append("code_writer_active")
    if git_ops:
        skip_reasons.append(f"git_operation_in_progress:{','.join(git_ops)}")

    reverted_paths: list[str] = []
    preserved_paths: list[str] = []
    if skip_reasons:
        preserved_paths = list(changed)
    else:
        root_resolved = root.resolve()
        stop_dirs = {(root / prefix.rstrip("/")).resolve() for prefix in SHARED_CODE_PREFIXES} | {root_resolved}
        for rel in changed:
            target = root / rel
            if head_moved and rel in head_diff_paths and rel in before:
                preserved_paths.append(rel)
                if "head_changed" not in skip_reasons:
                    skip_reasons.append("head_changed")
                continue
            after_status = str((after.get(rel) or {}).get("status") or "")
            before_status = str((before.get(rel) or {}).get("status") or "")
            if _is_staged_status(after_status) or _is_staged_status(before_status):
                preserved_paths.append(rel)
                if "staged_in_index" not in skip_reasons:
                    skip_reasons.append("staged_in_index")
                continue
            if rel in before:
                prev = before[rel]
                if prev.get("sha1") == "missing":
                    target.unlink(missing_ok=True)
                elif prev.get("content") is not None:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(prev["content"])
            else:
                if after_status.strip() == "??":
                    target.unlink(missing_ok=True)
                    _prune_empty_dirs(target.parent, stop_dirs, root_resolved)
                else:
                    _run_git(git_runner, root, ["git", "checkout", "--", rel])
            reverted_paths.append(rel)

    from healthvideo.workflows import incidents

    resolved_rev = revision
    if not resolved_rev and slug:
        project_yaml = root / "projects" / slug / "project.yaml"
        if project_yaml.is_file():
            try:
                resolved_rev = str(read_yaml(project_yaml).get("active_revision") or "")
            except Exception:  # noqa: BLE001
                resolved_rev = ""
    if not resolved_rev:
        resolved_rev = "unknown"

    try:
        patch_evidence = patch_path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        patch_evidence = str(patch_path)

    all_running_roles = sorted({role, *concurrent_roles})
    parallel_note = ""
    if concurrent_roles:
        parallel_note = (
            f" Lưu ý: có thể do lượt song song (các vai đang chạy: {', '.join(all_running_roles)})."
        )
    if preserved_paths and reverted_paths:
        revert_note = (
            f"Đã hoàn tác ({', '.join(reverted_paths)}); giữ nguyên ({', '.join(preserved_paths)}) "
            f"vì {', '.join(skip_reasons)}; đã lưu patch tại {patch_evidence}."
        )
    elif preserved_paths:
        revert_note = (
            f"Không hoàn tác ({', '.join(skip_reasons)}); chỉ lưu patch tại {patch_evidence}."
        )
    else:
        revert_note = f"Đã hoàn tác và lưu patch tại {patch_evidence}."

    inc = incidents.Incident(
        revision=resolved_rev,
        station=step,
        code="agent.shared_code_write",
        target=incidents.Target(file=changed[0]),
        input_hash=canonical_json_hash([role, step, resolved_rev, changed, concurrent_roles, skip_reasons]),
        klass="code_defect",
        message=(
            f"Vai {role} ở bước {step} ghi nhận thay đổi mã dùng chung ngoài phạm vi: "
            f"{', '.join(changed)}.{parallel_note}"
        ),
        evidence=(patch_evidence, *changed),
    )
    ticket_path = incidents.open_ticket(
        root,
        slug,
        inc,
        cause=(
            f"Vai nội dung {role} ở bước {step} ghi nhận thay đổi mã dùng chung ({', '.join(changed)}). "
            f"{revert_note}{parallel_note}"
        ),
        files=changed,
    )
    return {
        "paths": changed,
        "patch_path": patch_path,
        "ticket_path": ticket_path,
        "ticket_id": ticket_path.stem,
        "reverted": bool(reverted_paths) and not preserved_paths,
        "reverted_paths": reverted_paths,
        "preserved_paths": preserved_paths,
        "skip_reasons": skip_reasons,
        "concurrent_roles": concurrent_roles,
        "code_writer_overlap": bool(code_writers),
        "git_op_in_progress": bool(git_ops),
        "head_changed": bool(head_moved and not reverted_paths and "head_changed" in skip_reasons),
    }


def invoke_with_failover(
    slots: Sequence[ModelSlot],
    prompt: str,
    *,
    cwd: Path,
    log_dir: Path,
    role: str,
    slug: str,
    step: str,
    runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    now: Callable[[], datetime] = lambda: datetime.now().astimezone(),
    quota: QuotaBook | None = None,
    activity: Path | None = None,
    timeout: float | None = None,
    idle_timeout: float | None = None,
    exclude_slots: Sequence[ModelSlot] = (),
    local_task: str | None = None,
    local_schema: Any = None,
    local_config: Any = None,
    guard_shared_code: bool | None = None,
) -> AgentResult:
    """Try each non-resting slot once on quota, overload or transient tool failures.

    ``quota`` and ``activity`` default to ``cache/`` and ``topics/logs/`` under ``cwd``.
    """
    from healthvideo.telemetry import extract_cli_usage_from_log

    enforce_guard = (role not in CODE_WRITER_ROLES) if guard_shared_code is None else bool(guard_shared_code)
    if enforce_guard and CONTENT_SCOPE_RULE not in prompt:
        prompt = f"{prompt}\n\n{CONTENT_SCOPE_RULE}\n"

    quota = quota or QuotaBook(cwd / QUOTA_FILE)
    activity = activity or cwd / ACTIVITY_FILE
    deadline = timeout if timeout is not None else STEP_TIMEOUTS.get(step, AGENT_TIMEOUT)
    last_transient = None
    excluded = {slot.model_identity for slot in exclude_slots}
    candidate_slots = [slot for slot in slots if slot.model_identity not in excluded]
    if slots and excluded and not candidate_slots:
        raise ValueError("Không còn model độc lập nào cho critic sau khi loại trừ model của maker.")

    job_id = ''
    caller_token = process_token(os.getpid())

    def log(cli_name: str, model_name: str, event: str, ok: bool | None, **extra: Any) -> None:
        row = {"at": now().isoformat(timespec="seconds"), "role": role, "cli": cli_name,
               "model": model_name, "slug": slug, "step": step, "event": event, "ok": ok,
               "pid": os.getpid(), "job_id": job_id, "process_token": caller_token, **extra}
        activity.parent.mkdir(parents=True, exist_ok=True)
        with activity.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")

    if local_task is not None:
        from healthvideo.local_llm import NEVER_LOCAL_ROLES, try_local_task

        if role in NEVER_LOCAL_ROLES:
            raise ValueError(f"Vai {role!r} bị cấm tuyệt đối chạy local LLM.")
        local_attempt = try_local_task(
            root=cwd,
            task=local_task,
            prompt=prompt,
            role=role,
            schema=local_schema,
            config=local_config,
        )
        if local_attempt.ok and local_attempt.data is not None:
            log_dir.mkdir(parents=True, exist_ok=True)
            job_id = uuid.uuid4().hex
            ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")
            local_log = log_dir / f"{ts}-ollama.log"
            local_payload = {
                "model": local_attempt.model,
                "task": local_task,
                "data": local_attempt.data.model_dump(mode="json"),
                "prompt_eval_count": local_attempt.prompt_eval_count,
                "eval_count": local_attempt.eval_count,
                "eval_tok_per_s": local_attempt.eval_tok_per_s,
            }
            local_log.write_text(json.dumps(local_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            log("ollama", local_attempt.model, "start", None, used_local=True)
            local_tokens = local_attempt.total_tokens
            local_extra: dict[str, Any] = {
                "duration_s": local_attempt.total_duration_s,
                "usage_available": local_tokens is not None,
                "cli_total_tokens": local_tokens,
                "failure_kind": None,
                "used_local": True,
            }
            if local_attempt.prompt_eval_count is not None:
                local_extra["input_tokens"] = local_attempt.prompt_eval_count
            if local_attempt.eval_count is not None:
                local_extra["output_tokens"] = local_attempt.eval_count
            log("ollama", local_attempt.model, "end", True, **local_extra)
            return AgentResult(
                agent="ollama",
                ok=True,
                quota_exhausted=False,
                log_path=local_log,
                model=local_attempt.model,
                failure_kind=None,
                used_local=True,
                local_data=local_attempt.data,
            )

    for slot in candidate_slots:
        # A locked account stops the chain even while resting: never skip past it to another account.
        if (block := account_block(cwd, slot.cli)) is not None:
            log(slot.cli, slot.model, "account_blocked", False, reason=block.get("reason"))
            raise _stop_for_account(cwd, slug, step, block)
        if quota.resting(slot, now()):
            continue
        cli, argv = argv_for(slot)
        job_id = uuid.uuid4().hex
        log(slot.cli, slot.model, "start", None)
        started_mono = time.monotonic()
        result = None
        exc_failure_kind: str | None = None
        violation: dict[str, Any] | None = None
        with track_agent_turn(cwd, role=role, slug=slug, step=step, turn_id=job_id) as turn_rec:
            shared_before = snapshot_shared_code(cwd) if enforce_guard else None
            shared_head_before = _git_head_commit(cwd) if enforce_guard else None
            concurrent_before = active_agent_turns(cwd, exclude_turn_id=job_id) if enforce_guard else []
            try:
                result = invoke(
                    replace(cli, argv=tuple(argv)),
                    prompt,
                    cwd=cwd,
                    log_dir=log_dir,
                    runner=runner,
                    timeout=deadline,
                    idle_timeout=idle_timeout,
                    job_id=job_id,
                    meta={"role": role, "slug": slug, "step": step},
                )
                result = replace(result, model=slot.model)
            except KeyboardInterrupt:
                exc_failure_kind = "interrupted"
                raise
            except BaseException:
                exc_failure_kind = "agent_error"
                raise
            finally:
                duration_s = round(max(0.0, time.monotonic() - started_mono), 3)
                if enforce_guard and shared_before is not None:
                    try:
                        violation = enforce_shared_code_guard(
                            cwd,
                            shared_before,
                            log_dir=log_dir,
                            slug=slug,
                            role=role,
                            step=step,
                            turn_id=job_id,
                            turn_started_at=turn_rec["started_at"],
                            concurrent_before=concurrent_before,
                            head_before=shared_head_before,
                        )
                    except Exception as guard_exc:  # noqa: BLE001 - guard failure must not mask cleanup
                        _LOG.warning("Shared-code guard failed for %s/%s: %s", slug, step, guard_exc)
                fail_on_violation = bool(
                    violation is not None
                    and not violation.get("code_writer_overlap")
                    and not violation.get("git_op_in_progress")
                    and not violation.get("head_changed")
                )
                if fail_on_violation and result is not None:
                    result = replace(result, ok=False, failure_kind="shared_code_violation")
                if result is not None:
                    usage = extract_cli_usage_from_log(result.log_path)
                    end_extra: dict[str, Any] = {
                        "duration_s": duration_s,
                        "usage_available": usage.usage_available,
                        "cli_total_tokens": usage.cli_total_tokens,
                        "failure_kind": result.failure_kind,
                    }
                    for key_name, val in (
                        ("input_tokens", usage.input_tokens),
                        ("output_tokens", usage.output_tokens),
                        ("cached_tokens", usage.cached_tokens),
                        ("reasoning_tokens", usage.reasoning_tokens),
                    ):
                        if val is not None:
                            end_extra[key_name] = val
                else:
                    end_extra = {
                        "duration_s": duration_s,
                        "usage_available": False,
                        "cli_total_tokens": None,
                        "failure_kind": exc_failure_kind or "agent_error",
                    }
                log(slot.cli, slot.model, "end", result.ok if result is not None else False, **end_extra)
                if violation is not None:
                    log(
                        slot.cli,
                        slot.model,
                        "shared_code_violation",
                        False,
                        paths=violation["paths"],
                        patch_path=str(violation["patch_path"]),
                        ticket_id=violation["ticket_id"],
                        reverted=violation["reverted"],
                        preserved_paths=violation["preserved_paths"],
                        concurrent_roles=violation["concurrent_roles"],
                        skip_reasons=violation["skip_reasons"],
                    )
        if (
            violation is not None
            and not violation.get("code_writer_overlap")
            and not violation.get("git_op_in_progress")
            and result is not None
        ):
            return result
        if result.failure_kind == 'cancelled':
            return result
        if result.failure_kind == 'account_blocked':
            output = result.log_path.read_text(encoding="utf-8", errors="replace")
            block = record_account_block(
                cwd, slot.cli, reason=_account_reason(output[-ACCOUNT_SCAN_CHARS:]), at=now(),
                model=slot.model, role=role, slug=slug, step=step, log=str(result.log_path),
            )
            log(slot.cli, slot.model, "account_blocked", False, reason=block.get("reason"))
            raise _stop_for_account(cwd, slug, step, block)
        if not result.ok:
            output = result.log_path.read_text(encoding="utf-8", errors="replace").lower()
            if MODEL_UNAVAILABLE.search(output[-8000:]):
                log(slot.cli, slot.model, 'model_unavailable', False)
                quota.rest(slot, now() + BUSY_REST, 'model chưa khả dụng; đã chuyển model kế tiếp')
                last_transient = replace(result, failure_kind='configuration')
                continue
        if not result.ok and not result.quota_exhausted:
            if any(pattern in output for pattern in BUSY_PATTERNS):
                # Server overload is not our quota: rest briefly and try the next model.
                log(slot.cli, slot.model, "busy", False)
                quota.rest(slot, now() + BUSY_REST, "máy chủ quá tải")
                last_transient = result
                continue
            if result.failure_kind == 'transient':
                # No in-call loop/backoff: each configured slot gets one attempt.
                # Returning failure after the chain lets the queue own its durable cap.
                last_transient = result
                continue
            if slot.cli == 'omniroute' and result.failure_kind == 'configuration':
                last_transient = result
                continue
        if result.ok or not result.quota_exhausted:
            return result
        log(slot.cli, slot.model, "quota", False)
        output = result.log_path.read_text(encoding="utf-8", errors="replace")
        moment = now()
        until = parse_reset(output, moment) or moment + DEFAULT_REST
        # Quota is per CLI account (or per model-family bucket on agy).
        rested = _account_rest_slot(slot) if _ACCOUNT.search(output) else slot
        quota.rest(rested, until, _quota_reason(output))

    if last_transient is not None:
        return last_transient
    raise AllAgentsExhausted(quota.earliest_return(candidate_slots, now()))


def cancel_running_job(
    root: Path,
    *,
    job_id: str | None = None,
    slug: str | None = None,
    role: str | None = None,
    clear_retry_holds: bool = True,
) -> list[dict]:
    """Terminate verified running agent child process trees matching filters; never kill self."""
    if not any(v and str(v).strip() for v in (job_id, slug, role)):
        raise ValueError("Cần chỉ định job_id, slug hoặc role để hủy tác vụ.")
    logs_root = root / "topics" / "logs"
    if not logs_root.is_dir():
        return []
    cancelled: list[dict] = []
    for job_file in sorted(logs_root.rglob(".job-*.json")):
        try:
            data = json.loads(job_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        if job_id and data.get("job_id") != job_id:
            continue
        if slug and data.get("slug") != slug:
            continue
        if role and data.get("role") != role:
            continue
        child_pid = data.get("child_pid")
        child_token = data.get("child_process_token")
        j_id = str(data.get("job_id") or "")
        killed = False
        if isinstance(child_pid, int) and child_pid != os.getpid() and is_same_process(child_pid, child_token):
            if j_id:
                try:
                    (job_file.parent / f".cancelled-{j_id}").write_text("cancelled\n", encoding="utf-8")
                except OSError:
                    pass
            killed = terminate_process_tree(child_pid)
        _remove_job_marker(job_file)
        _remove_job_marker(job_file.parent / RUNNING_MARKER)
        t_slug = str(data.get("slug") or "")
        t_step = str(data.get("step") or "")
        if clear_retry_holds and t_slug and t_slug not in {"chung", "chat"}:
            slug_dir = logs_root / t_slug
            _remove_job_marker(slug_dir / "waiting-model.txt")
            _remove_job_marker(slug_dir / "waiting-model-step.yaml")
            if t_step:
                from healthvideo.workflows.production_retry import clear_agent_retry

                try:
                    clear_agent_retry(root, t_slug, t_step)
                except ValueError:
                    pass
        cancelled.append({
            "job_id": j_id,
            "slug": t_slug,
            "role": data.get("role"),
            "step": t_step,
            "child_pid": child_pid,
            "terminated": killed,
        })
    return cancelled
