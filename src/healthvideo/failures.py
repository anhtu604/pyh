"""Failure policy shared by tools and workflows; retry budgets belong to callers."""

from __future__ import annotations

import re
import subprocess
from typing import Literal

FailureKind = Literal["transient", "configuration", "agent_error"]
# Five identical consecutive file-contention failures require operator attention.
# Callers persist this count per task/input, never in process-global state.
MAX_FILE_LOCK_FAILURES = 5
HEADLESS_PERMISSION_PATTERNS: tuple[str, ...] = (
    "auto-denied",
    "no output produced",
    "headless mode cannot prompt",
    "permission that headless mode cannot prompt",
    "re-run with --dangerously-skip-permissions",
    "permission denied by user",
    "tool use was rejected",
    "approval required",
    "cannot prompt for approval",
    "sandbox denied",
    "interactive prompt not allowed",
    "requires interactive approval",
)
_CONFIGURATION = (
    *HEADLESS_PERMISSION_PATTERNS,
    "permission denied", "access is denied", "unauthorized",
    "authentication failed", "not logged in", "invalid api key",
)
_TRANSIENT = (
    'văn bản bị mất dấu (mã hóa)',
    "no capacity available", "high traffic", "code 503", "overloaded",
    "connection reset", "connectionreset", "connection refused", "connection timed out",
    "network reset", "urlopen error", "timeout",
    "network error", "network is unreachable", "temporary failure", "temporary network failure", "timed out",
    "econnreset", "enotfound", "rate limit", "quota", "temporarily unavailable",
    "service unavailable",
)


def has_transient_http_status(text: str) -> bool:
    return bool(re.search(
        r"\b(?:http(?:\s+error)?|status(?:\s+code)?|code)\s*[:=]?\s*(?:429|5\d\d)\b",
        text, re.IGNORECASE,
    ))


def is_file_contention(value: BaseException | str) -> bool:
    text = str(value).lower()
    return (
        isinstance(value, OSError) and getattr(value, "winerror", None) in {5, 32, 33}
        or any(pattern in text for pattern in (
            "being used by another process", "sharing violation",
        ))
        or bool(re.search(r"\bwinerror\s+(?:5|32|33)\b", text))
        or "access is denied" in text and any(marker in text for marker in (
            "temporary", ".tmp", "rename", "renaming", "unlink", "delete", "deleting",
        ))
    )


def is_permission_or_env_denial(value: BaseException | str) -> bool:
    """Return True when a headless agent CLI silently failed due to permission/sandbox denial."""
    text = str(value).lower()
    return any(pattern in text for pattern in HEADLESS_PERMISSION_PATTERNS)


def environment_remediation_hint(value: BaseException | str) -> str:
    """Return concrete Vietnamese operator guidance for headless permission/environment failures."""
    text = str(value)
    lower = text.lower()
    if "--dangerously-skip-permissions" in lower or "permissions.allow" in lower or "auto-denied" in lower:
        return (
            "Lỗi môi trường/quyền headless (agent bị auto-denied và không tạo đầu ra). "
            "Cần kiểm tra cờ `--dangerously-skip-permissions` trong lệnh CLI hoặc thêm luật `permissions.allow` "
            "trong `settings.json`; không thử lại mù quáng."
        )
    if "sandbox" in lower or "approval" in lower:
        return (
            "Lỗi môi trường/quyền sandbox (CLI yêu cầu xác nhận tương tác trong chế độ nền). "
            "Cần kiểm tra cờ bỏ qua xác nhận của CLI (agy/codex/claude) và quyền thư mục làm việc; không thử lại mù quáng."
        )
    return (
        "Lỗi môi trường/quyền thực thi agent nền (không tạo đầu ra). "
        "Kiểm tra cấu hình quyền CLI và đăng nhập tài khoản trước khi chạy lại; không thử lại mù quáng."
    )


def classify_failure(value: BaseException | str, *, consecutive_failures: int = 1) -> FailureKind:
    """Classify without shared state; count includes the current identical failure.

    Bare access/permission denial retains configuration semantics. File contention
    takes precedence over that wording, while missing binaries stay configuration.
    """
    if isinstance(value, FileNotFoundError):
        return "configuration"
    if is_file_contention(value):
        return "configuration" if consecutive_failures >= MAX_FILE_LOCK_FAILURES else "transient"
    text = str(value).lower()
    if is_permission_or_env_denial(text):
        return "configuration"
    if (isinstance(value, (ConnectionError, TimeoutError, subprocess.TimeoutExpired))
            or has_transient_http_status(text)
            or any(pattern in text for pattern in _TRANSIENT)):
        return "transient"
    if isinstance(value, PermissionError) or any(pattern in text for pattern in _CONFIGURATION):
        return "configuration"
    return "agent_error"
