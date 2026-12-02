"""Structured failures and the shared workflow decision policy."""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import yaml

from healthvideo.failures import (
    classify_failure,
    has_transient_http_status,
    is_file_contention,
)
from healthvideo.storage.files import canonical_json_hash, read_yaml, write_yaml_atomic
from healthvideo.telemetry import ACTIVITY_FILE

Klass = Literal["code_defect", "deterministic_data", "transient", "content_quality",
                "doctor_decision"]
Action = Literal["run", "skip_no_change", "wait_dependency", "route_to_owner", "ticket",
                 "ask_doctor", "retry_after"]
ReleaseReason = Literal["input_changed", "ticket_fixed", "doctor_decision", "new_evidence"]
_TRANSIENT_BACKOFF = (120, 600, 1800)
_MAX_TECHNICAL_ATTEMPTS = 2
_IDLE_DECISION_ACTIONS = frozenset({"ask_doctor", "ticket", "skip_no_change", "wait_dependency"})
_TRANSIENT_EXCEPTION_TYPES = (ConnectionError, TimeoutError, subprocess.TimeoutExpired)
_VALUE_ERROR_ENV_TRANSIENT_PATTERNS = (
    "os error 1455",
    "paging file is too small",
    "cannot allocate memory",
    "memory allocation",
    "vibi connection failed",
    "3221225477",
    "3221226505",
)


@dataclass(frozen=True)
class Target:
    file: str | None = None
    scene: str | None = None
    shot: str | None = None
    clip: str | None = None
    field: str | None = None


@dataclass(frozen=True)
class Incident:
    revision: str
    station: str
    code: str
    target: Target
    input_hash: str
    klass: Klass
    message: str = ""
    evidence: tuple[str, ...] = ()

    def key(self) -> str:
        return canonical_json_hash([*self._fault(), self.input_hash])

    def _fault(self) -> tuple:
        return self.revision, self.station, self.code, asdict(self.target)


@dataclass(frozen=True)
class Decision:
    action: Action
    reason: str
    owner_role: str | None = None
    retry_at: datetime | None = None
    missing: tuple[str, ...] = ()


class IncidentError(Exception):
    def __init__(self, incident: Incident):
        self.incident = incident
        super().__init__(incident.message or incident.code)


def normalize_legacy_reason(text: str) -> str:
    text = re.sub(r"\b(?:s\d+(?:_sh\d+)?|sh\d+|cl\d+|ch\d+)\b", "<id>", text.lower())
    text = re.sub(r"\b[0-9a-f]{12,}\b", "<h>", text)
    text = re.sub(r"\d+(?:\.\d+)?", "<n>", text)
    return " ".join(text.split())


def classify_exception(
    exc: BaseException, *, revision: str, station: str, input_hash: str = "",
) -> Incident:
    from healthvideo.workflows.production_retry import (
        _TRANSIENT_ERROR_PATTERNS,
        _sanitize_reason,
    )
    from healthvideo.workflows.review_budget import ReviewBudgetExhausted

    chain = []
    current = exc
    while current is not None and all(current is not error for error in chain):
        if isinstance(current, IncidentError):
            incident = current.incident
            if incident.code.startswith(("zod.", "component.", "scope.")):
                return replace(incident, klass="deterministic_data")
            return incident
        chain.append(current)
        current = current.__cause__ or (
            None if current.__suppress_context__ else current.__context__
        )
    reason = _sanitize_reason(chain[-1])
    text = " ".join(_sanitize_reason(error).lower() for error in chain)
    klass: Klass = "code_defect"
    if (any(isinstance(error, ReviewBudgetExhausted) for error in chain)
            or "review budget exhausted:" in text
            or "stop_and_present_to_doctor" in text):
        klass = "doctor_decision"
    elif re.search(r"zoderror|\bzod\.|\bvalidator\b|\bvalidation\b|\bscope[. :]|locked hash|"
                   r"(?:sha256|hash) mismatch", text):
        klass = "deterministic_data"
    elif (any(isinstance(error, _TRANSIENT_EXCEPTION_TYPES) for error in chain)
          or any(is_file_contention(error) for error in chain)):
        klass = "transient"
    elif any(isinstance(error, (ValueError, yaml.YAMLError)) for error in chain):
        if (has_transient_http_status(text)
                or any(pattern in text for pattern in _VALUE_ERROR_ENV_TRANSIENT_PATTERNS)):
            klass = "transient"
        else:
            klass = "deterministic_data"
    elif (has_transient_http_status(text)
          or any(pattern in text for pattern in _TRANSIENT_ERROR_PATTERNS)
          or any(classify_failure(error) == "transient" for error in chain)):
        klass = "transient"
    return Incident(revision, station, f"legacy:{normalize_legacy_reason(reason)}",
                    Target(), input_hash, klass, reason)


def _now() -> datetime:
    return datetime.now(UTC)


def submitted_after(root: Path, slug: str, revision: str, station: str, since: datetime) -> bool:
    """Look for an accepted submission from this revision after another journal event."""
    for row in _read_journal(_logs(root, slug) / "incidents.yaml")["incidents"]:
        incident = row.get("incident") or {}
        if (incident.get("revision") == revision and incident.get("station") == station
                and any(attempt["outcome"] == "submitted" and datetime.fromisoformat(attempt["at"]) >= since
                        for attempt in row["attempts"])):
            return True
    return False


def _logs(root: Path, slug: str) -> Path:
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", slug):
        raise ValueError("Mã dự án không hợp lệ.")
    return root / "topics/logs" / slug


@contextmanager
def _lock(path: Path, *, wait: bool = True) -> Iterator[bool]:
    from healthvideo.workflows.factory import FactoryAlreadyRunning, FactoryLock

    deadline = time.monotonic() + (5 if wait else 0)
    with ExitStack() as stack:
        while True:
            try:
                stack.enter_context(FactoryLock(path))
                break
            except FactoryAlreadyRunning:
                if time.monotonic() >= deadline:
                    if wait:
                        raise
                    yield False
                    return
                time.sleep(0.02)
        yield True


@contextmanager
def _journal(root: Path, slug: str) -> Iterator[dict[str, dict]]:
    path = _logs(root, slug) / "incidents.yaml"
    with _lock(path.parent / ".incidents-lock"):
        data = _read_journal(path)
        entries = {item["key"]: item for item in data["incidents"]}
        yield entries
        updated = list(entries.values())
        # Nested records are mutated in place, so compare against the persisted bytes.
        if updated and _read_journal(path)["incidents"] != updated:
            write_yaml_atomic(path, {**data, "incidents": updated})


def _read_journal(path: Path) -> dict:
    if not path.is_file():
        return {"version": 1, "incidents": []}
    try:
        data = read_yaml(path)
        entries = data["incidents"]
        if data.get("version") != 1 or not isinstance(entries, list) or any(
                not isinstance(row, dict) or not isinstance(row.get("key"), str)
                or not isinstance(row.get("attempts"), list)
                or not isinstance(row.get("releases"), list) for row in entries):
            raise ValueError("invalid incident rows")
        return data
    except (KeyError, TypeError, ValueError, yaml.YAMLError) as error:
        raise ValueError(f"Lịch sử sự cố không hợp lệ: {path}") from error


def _entry(entries: dict[str, dict], incident: Incident) -> dict:
    key = incident.key()
    entry = entries.setdefault(key, {"key": key, "attempts": [], "releases": [],
                                     "decision": None})
    evidence = (entry.get("incident") or {}).get("evidence", [])
    entry["incident"] = {**asdict(incident),
                         "evidence": sorted(set(evidence).union(incident.evidence))}
    return entry


def _record_attempt_at(root: Path, slug: str, incident: Incident, outcome: str, at: datetime) -> None:
    with _journal(root, slug) as entries:
        entry = _entry(entries, incident)
        entry["attempts"].append({"at": at.isoformat(), "outcome": outcome})
        if outcome == "failed":
            for release in entry["releases"]:
                if datetime.fromisoformat(release["at"]) <= at:
                    release.setdefault("used_at", at.isoformat())


def record_attempt(root: Path, slug: str, incident: Incident, outcome: str) -> None:
    _record_attempt_at(root, slug, incident, outcome, _now())


def incident_from_data(data: dict) -> Incident:
    return Incident(**{**data, "target": Target(**data["target"]),
                       "evidence": tuple(data.get("evidence", ()))})


def record_evidence(root: Path, slug: str, incident: Incident) -> None:
    with _journal(root, slug) as entries:
        _entry(entries, incident)


def incident_by_key(root: Path, slug: str, key: str) -> Incident | None:
    path = _logs(root, slug) / "incidents.yaml"
    for entry in _read_journal(path)["incidents"]:
        if entry["key"] == key and entry.get("incident"):
            return incident_from_data(entry["incident"])
    return None


def attempts_for(root: Path, slug: str, key: str) -> list[dict]:
    path = _logs(root, slug) / "incidents.yaml"
    return next((row["attempts"] for row in _read_journal(path)["incidents"] if row["key"] == key), [])


def record_release(root: Path, slug: str, incident_key: str, why: ReleaseReason) -> None:
    with _journal(root, slug) as entries:
        entry = entries.setdefault(incident_key, {"key": incident_key, "incident": None,
                                                  "attempts": [], "releases": [], "decision": None})
        entry["releases"].append({"at": _now().isoformat(), "why": why})


def _scope_decision(root: Path, slug: str, incident: Incident, role: str | None,
                    writable: Callable[[Target], bool] | None) -> Decision | None:
    path = (incident.target.file or "").replace("\\", "/")
    if path.startswith("/") or ":" in path or ".." in Path(path).parts:
        return Decision("ticket", "Đường dẫn đích nằm ngoài phạm vi sửa được.")
    denied = writable is not None and not writable(incident.target)
    if path.startswith(("src/", "video/", "tools/")) and (denied or incident.klass != "code_defect"):
        return Decision("ticket", "Đích sửa thuộc mã nguồn của xưởng.")
    if (writable is not None or role is not None) and path.startswith(("script/", "evidence/", "explainer/")):
        approval = (root / "projects" / slug / "revisions" / incident.revision
                    / "reviews/medical-approval.yaml")
        if approval.is_file():
            return Decision("ask_doctor", "Đích sửa thuộc nội dung đã khóa ở cổng y khoa.")
    owner = None
    if path.startswith("storyboard/"):
        owner = "storyboard_director"
    elif path.startswith("script/"):
        owner = "writer"
    elif path == "posts/shorts-plan.yaml":
        owner = "editor"
    if denied or (writable is None and role is not None and owner and role != owner):
        if owner and role != owner:
            return Decision("route_to_owner", "Chuyển sự cố đến vai có quyền sửa đích.", owner)
        return Decision("ticket", "Chưa có vai được cấp quyền sửa đích này.")
    return None


def _production_ticket_release(entry: dict) -> dict | None:
    # Older repair workers could consume the release while waking the queue.
    for item in reversed(entry["releases"]):
        if item["why"] != "ticket_fixed" or item.get("dispatched_at"):
            continue
        used = item.get("used_at")
        if not used or all(datetime.fromisoformat(attempt["at"]) < datetime.fromisoformat(used)
                           for attempt in entry["attempts"]):
            return item
    return None


def production_ticket_retry_pending(root: Path, slug: str, key: str) -> bool:
    path = _logs(root, slug) / "incidents.yaml"
    return any(entry["key"] == key and _production_ticket_release(entry)
               for entry in _read_journal(path)["incidents"])


def _policy(incident: Incident, entry: dict, entries: dict[str, dict], now: datetime, *,
            production_dispatch: bool = False) -> Decision:
    attempts = entry["attempts"]
    failures = [attempt for attempt in attempts if attempt["outcome"] == "failed"]
    release = next((item for item in reversed(entry["releases"]) if not item.get("used_at")), None)
    if production_dispatch and release is None:
        release = _production_ticket_release(entry)
    if release:
        release["used_at"] = now.isoformat()
        # Several approvals or evidence updates before a run coalesce into one entitlement.
        for item in entry["releases"]:
            item.setdefault("used_at", release["used_at"])
            if production_dispatch and item["why"] == "ticket_fixed":
                item.setdefault("dispatched_at", now.isoformat())
        return Decision("run", "Đã ghi nhận lý do mới cho một lượt xử lý.")
    if incident.klass == "transient" and failures:
        if len(failures) > len(_TRANSIENT_BACKOFF):
            return Decision("ticket", "Đã hết lượt thử lại lỗi tạm thời.")
        retry_at = datetime.fromisoformat(failures[-1]["at"]) + timedelta(
            seconds=_TRANSIENT_BACKOFF[len(failures) - 1]
        )
        if now < retry_at:
            return Decision("retry_after", "Chờ hết thời gian nghỉ của lỗi tạm thời.", retry_at=retry_at)
        return Decision("run", "Đã đến hạn thử lại lỗi tạm thời.")
    if incident.klass not in {"deterministic_data", "transient", "content_quality", "doctor_decision"}:
        return Decision("ticket", "Sự cố cần dev lead xử lý kỹ thuật.")
    if incident.klass == "deterministic_data":
        revision, station, code, target = incident._fault()
        related_failures = [
            attempt for related in entries.values()
            if (stored := related.get("incident"))
            and (stored["revision"], stored["station"], stored["code"], stored["target"]) ==
                (revision, station, code, target)
            and stored["klass"] == "deterministic_data"
            for attempt in related["attempts"] if attempt["outcome"] == "failed"
        ]
        if len(related_failures) >= _MAX_TECHNICAL_ATTEMPTS:
            return Decision("ticket", "Đã hết ngân sách xử lý kỹ thuật cho đích này.")
    if (failures or any(item.get("outcome") == "dispatched" for item in attempts)
            or any(item.get("used_at") for item in entry["releases"])):
        return Decision("skip_no_change", "Sự cố đã được xử lý với cùng đầu vào.")
    if incident.klass == "doctor_decision":
        return Decision("ask_doctor", "Sự cố cần quyết định chuyên môn của bác sĩ.")
    return Decision("run", "Đủ điều kiện để xử lý sự cố.")


def preview_decision(root: Path, slug: str, incident: Incident, *, now: datetime | None = None,
                     production_dispatch: bool = False) -> Decision:
    """Inspect retry eligibility without spending a release during a dashboard poll."""
    path = _logs(root, slug) / "incidents.yaml"
    entries = {item["key"]: item for item in _read_journal(path)["incidents"]}
    return _policy(incident, _entry(entries, incident), entries, now or _now(),
                   production_dispatch=production_dispatch)


def decide(root: Path, slug: str, incident: Incident, *, role: str | None = None,
           writable: Callable[[Target], bool] | None = None,
           missing_inputs: Sequence[str] = ()) -> Decision:
    return _decide(root, slug, incident, role=role, writable=writable, missing_inputs=missing_inputs)


def _decide(root: Path, slug: str, incident: Incident, *, role: str | None = None,
            writable: Callable[[Target], bool] | None = None,
            missing_inputs: Sequence[str] = (), now: datetime | None = None,
            production_dispatch: bool = False) -> Decision:
    now = now or _now()
    with _journal(root, slug) as entries:
        entry = _entry(entries, incident)
        previous = entry.get("decision") if isinstance(entry.get("decision"), dict) else None
        if missing_inputs:
            decision = Decision("wait_dependency", "Còn thiếu đầu vào bắt buộc.",
                                missing=tuple(missing_inputs))
        else:
            decision = _scope_decision(root, slug, incident, role, writable) or _policy(
                incident, entry, entries, now, production_dispatch=production_dispatch
            )
        attempts_count = len(entry["attempts"])
        releases_count = len(entry["releases"])
        normal_produce_dispatch = (
            incident.station == "produce" and incident.code == "dispatch"
            and decision.action == "run"
            and all(attempt.get("outcome") == "submitted" for attempt in entry["attempts"])
        )
        duplicate_idle = (
            decision.action in _IDLE_DECISION_ACTIONS
            and previous is not None
            and previous.get("action") == decision.action
            and previous.get("attempts_count") == attempts_count
            and previous.get("releases_count") == releases_count
        )
        entry["decision"] = {
            **asdict(decision),
            "missing": list(decision.missing),
            "retry_at": decision.retry_at.isoformat() if decision.retry_at else None,
            "attempts_count": attempts_count,
            "releases_count": releases_count,
        }
    if not duplicate_idle and not normal_produce_dispatch:
        path = root / ACTIVITY_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps({"at": now.isoformat(), "slug": slug, "step": incident.station,
                           "event": "incident_decision", "incident_key": incident.key(),
                           "action": decision.action, "reason": decision.reason}, ensure_ascii=False)
        with path.open("ab", buffering=0) as stream:
            stream.write((line + os.linesep).encode("utf-8"))
    return decision


@contextmanager
def claim_incident(root: Path, slug: str, incident_key: str) -> Iterator[bool]:
    """Hold a process lock across the decision, work and attempt recording."""
    if not re.fullmatch(r"[0-9a-f]{64}", incident_key):
        raise ValueError("Khóa sự cố không hợp lệ.")
    _logs(root, slug)
    # Keep locks short on Windows, including in nested worktrees.
    lock_id = canonical_json_hash([slug, incident_key])[:24]
    with _lock(root / "cache/incidents" / lock_id, wait=False) as claimed:
        yield claimed


def _ticket_directory(root: Path) -> Path:
    return root / "topics/dev-tickets"


def read_ticket(root: Path, ticket_id: str) -> dict[str, Any]:
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", ticket_id):
        raise ValueError("Mã phiếu kỹ thuật không hợp lệ.")
    path = _ticket_directory(root) / f"{ticket_id}.yaml"
    if path.is_symlink():
        raise ValueError("Đường dẫn phiếu kỹ thuật không hợp lệ.")
    ticket = read_yaml(path)
    if not ticket.get("incident_key"):
        legacy = Incident(str(ticket.get("revision") or ""), str(ticket.get("station") or "repair"),
                          f"legacy:{normalize_legacy_reason(str(ticket.get('cause') or ticket_id))}",
                          Target(), "", "code_defect")
        ticket = {**asdict(legacy), **ticket, "target": asdict(legacy.target),
                  "incident_key": legacy.key(), "legacy": True}
    opened_at = ticket.get("opened_at") or ticket.get("created_at")
    if isinstance(opened_at, datetime):
        opened_at = opened_at.isoformat()
    return {**ticket, "id": ticket_id, "status": ticket.get("status") or "open",
            "opened_at": str(opened_at) if opened_at else None}


def open_tickets(root: Path) -> list[dict[str, Any]]:
    return [
        ticket for path in sorted(_ticket_directory(root).glob("*.yaml"))
        if not path.is_symlink() and (ticket := read_ticket(root, path.stem))["status"] == "open"
    ]


def open_ticket(root: Path, slug: str, incident: Incident, *, cause: str,
                files: Sequence[str] = ()) -> Path:
    from healthvideo.workflows import app_update

    _logs(root, slug)
    directory = _ticket_directory(root)
    key = incident.key()
    ticket_id = f"{slug}-{key[:12]}"
    path = directory / f"{ticket_id}.yaml"
    raw_hash = app_update.startup_version().get("hash")
    code_version = (str(raw_hash).strip() or None) if raw_hash else None
    with _lock(directory / ".tickets-lock"):
        existing = read_ticket(root, ticket_id) if path.is_file() else None
        if existing is None:
            existing = next((ticket for ticket in open_tickets(root)
                             if ticket.get("slug") == slug and ticket["incident_key"] == key), None)
            if existing is not None:
                path = directory / f"{existing['id']}.yaml"
        if existing and existing["incident_key"] != key:
            raise ValueError("Trùng mã phiếu kỹ thuật.")
        if existing and existing["status"] in {"open", "wontfix"}:
            payload = {k: v for k, v in existing.items() if k != "id"}
        else:
            previous_fixes = list(existing.get("previous_fixes", [])) if existing else []
            if existing:
                previous_fixes.append({k: existing.get(k)
                                       for k in ("status", "opened_at", "fixed_at", "fixed_by", "cause")})
            payload = {"incident_key": key, "slug": slug, "revision": incident.revision,
                       "station": incident.station, "code": incident.code, "target": asdict(incident.target),
                       "input_hash": incident.input_hash, "klass": incident.klass, "cause": cause,
                       "code_version": code_version,
                       "status": "open", "opened_at": _now().isoformat(), "fixed_at": None, "fixed_by": None,
                       "previous_fixes": previous_fixes}
        payload["evidence"] = sorted(set((existing or {}).get("evidence", [])).union(incident.evidence))
        payload["files"] = sorted(set((existing or {}).get("files", [])).union(files))
        write_yaml_atomic(path, payload)
    return path


def mark_ticket_obsolete(root: Path, ticket_id: str, *, reason: str = "") -> dict[str, Any]:
    """Mark an open ticket obsolete so it cannot block the project or accept commit closes."""
    directory = _ticket_directory(root)
    with _lock(directory / ".tickets-lock"):
        ticket = read_ticket(root, ticket_id)
        _logs(root, ticket.get("slug") or "")
        if ticket["status"] == "open":
            ticket["status"] = "obsolete"
            ticket["obsolete_at"] = _now().isoformat()
            if reason:
                ticket["obsolete_reason"] = reason
            write_yaml_atomic(
                directory / f"{ticket_id}.yaml",
                {k: v for k, v in ticket.items() if k != "id"},
            )
        return ticket


def _record_ticket_release(root: Path, ticket: dict[str, Any]) -> None:
    source = f"{ticket['id']}:{ticket['fixed_at']}"
    with _journal(root, ticket["slug"]) as entries:
        entry = entries.setdefault(ticket["incident_key"], {
            "key": ticket["incident_key"], "incident": None, "attempts": [], "releases": [], "decision": None,
        })
        if not any(release.get("source") == source for release in entry["releases"]):
            entry["releases"].append({"at": ticket["fixed_at"], "why": "ticket_fixed", "source": source})


def close_ticket(root: Path, ticket_id: str, *, commit: str) -> None:
    if not re.fullmatch(r"[0-9a-fA-F]{7,40}", commit):
        raise ValueError("Cần mã commit Git từ 7 đến 40 ký tự hex.")
    commit = commit.lower()
    directory = _ticket_directory(root)
    with _lock(directory / ".tickets-lock"):
        ticket = read_ticket(root, ticket_id)
        _logs(root, ticket.get("slug") or "")
        if ticket["status"] == "obsolete":
            raise ValueError("Phiếu kỹ thuật đã lỗi thời (obsolete), không thể đóng bằng commit.")
        if ticket["status"] == "open":
            opened_on = str(ticket.get("code_version") or "").lower()
            if ticket["station"] == "produce" and opened_on and (
                opened_on.startswith(commit) or commit.startswith(opened_on)
            ):
                raise ValueError("Cần commit mới để thử lại bước produce.")
            for fix in ticket.get("previous_fixes", ()):
                previous = str(fix.get("fixed_by") or "").lower()
                if previous and (previous.startswith(commit) or commit.startswith(previous)):
                    raise ValueError("Commit này đã cấp một lượt thử cho phiếu.")
            ticket.update(status="fixed", fixed_by=commit, fixed_at=_now().isoformat())
            write_yaml_atomic(directory / f"{ticket_id}.yaml", {k: v for k, v in ticket.items() if k != "id"})
        elif ticket["status"] != "fixed" or str(ticket.get("fixed_by") or "").lower() != commit:
            raise ValueError("Phiếu kỹ thuật đã đóng.")
        _record_ticket_release(root, ticket)
