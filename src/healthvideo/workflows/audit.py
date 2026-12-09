"""Read-only invariant audit, shadow dry-run against master, and recurrence clustering."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

from healthvideo.domain.gate_review import GateApprovalRecord, GateKind
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.env import child_env
from healthvideo.storage.files import canonical_json_hash, read_yaml, write_yaml_atomic
from healthvideo.workflows import (
    chat,
    decision,
    doctor_questions,
    gate_review,
    holds,
    incidents,
)

INVARIANTS_STORE_FILE = Path("topics/logs/audit/invariants.yaml")
AUDIT_SNAPSHOT_FILE = INVARIANTS_STORE_FILE
DEFAULT_REPEAT_THRESHOLD = 3
DEFAULT_REPEAT_WINDOW_HOURS = 24
DEFAULT_RECURRENCE_DAYS = 7
DEFAULT_RECURRENCE_MIN_COUNT = 2

CODE_QUESTION_DISALLOWED = "audit.question_disallowed_kind"
CODE_QUESTION_OPTIONS = "audit.question_insufficient_options"
CODE_NO_RUNNABLE_STEP = "audit.project_no_runnable_step"
CODE_L1_RELEASE_CONSUMED = "audit.ticket_release_consumed_before_run"
CODE_TICKET_REOPENED = "audit.ticket_reopened_after_fix"
CODE_REPEATED_ERROR_24H = "audit.step_repeated_error_24h"
CODE_HOLD_WITHOUT_EXIT = "audit.hold_without_exit"
CODE_INVALID_DOCTOR_DECISION = "audit.invalid_doctor_decision_incident"
CODE_WAIT_DEPENDENCY_SATISFIED = "audit.wait_dependency_satisfied"
CODE_STALE_TICKET_OR_HOLD = "audit.stale_ticket_or_hold"
CODE_REVIEW_BUDGET_DEV_TICKET = "audit.review_budget_dev_ticket"
CODE_SHADOW_RUNTIME_ERROR = "audit.shadow_runtime_error"
CODE_DEV_LOOP_SCHEDULE_BROKEN = "audit.dev_loop_schedule_broken"

_GATE_ARTIFACTS: dict[str, GateKind] = {
    gate_review.MEDICAL_APPROVAL_ARTIFACT: GateKind.MEDICAL,
    gate_review.VIDEO_APPROVAL_ARTIFACT: GateKind.VIDEO,
}

_NON_ACTIONABLE_OPTION_IDS = frozenset({"pause_project", "drop", "drop_issue"})
_TERMINAL_STATES = frozenset({
    WorkflowState.PACKAGED,
    WorkflowState.PUBLISHED_MANUAL,
    WorkflowState.TOPIC_REJECTED,
})
_FAILURE_OUTCOMES = frozenset({"failed", "validation_rejected", "locked_output_discarded"})
_COMMIT_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")
_SHADOW_ALLOWED_EXTENSIONS = frozenset({".yaml", ".yml", ".json", ".jsonl", ".txt"})
_SHADOW_SKIP_DIRS = frozenset({
    "cache",
    "audio",
    "frames",
    "chunks",
    "clips",
    "publish",
    "media",
    ".git",
    "__pycache__",
    "node_modules",
    ".worktrees",
})
_SHADOW_MAX_FILE_BYTES = 5 * 1024 * 1024


def _no_window_flags() -> int:
    return subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


def _ensure_utc(moment: datetime) -> datetime:
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


def _parse_iso_utc(raw: object) -> datetime | None:
    if isinstance(raw, datetime):
        return _ensure_utc(raw)
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        parsed = datetime.fromisoformat(raw.strip())
    except ValueError:
        return None
    return _ensure_utc(parsed)


def _parse_aware_timestamp(raw: object) -> datetime | None:
    if isinstance(raw, datetime):
        return raw if raw.tzinfo is not None else None
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        parsed = datetime.fromisoformat(raw.strip())
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _canonical_target(target: Any) -> dict[str, Any]:
    if not isinstance(target, Mapping):
        return {}
    return {str(k): v for k, v in sorted(target.items()) if v is not None}


def _safe_read_yaml(path: Path) -> Any:
    if not path.is_file() or path.is_symlink():
        return None
    try:
        return read_yaml(path)
    except (OSError, TypeError, ValueError, yaml.YAMLError):
        return None


@dataclass(frozen=True)
class Violation:
    """Single invariant violation detected across live or shadow state."""

    code: str
    slug: str
    revision: str
    station: str
    summary: str
    fingerprint: str
    evidence: tuple[str, ...] = ()
    details: dict[str, Any] = field(default_factory=dict)

    def key(self) -> str:
        return canonical_json_hash([self.code, self.slug, self.revision, self.station, self.fingerprint])

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key(),
            "code": self.code,
            "slug": self.slug,
            "revision": self.revision,
            "station": self.station,
            "summary": self.summary,
            "fingerprint": self.fingerprint,
            "evidence": list(self.evidence),
            "details": dict(self.details),
        }


@dataclass(frozen=True)
class AuditReport:
    """Result of running read-only invariant checks on a workspace root."""

    checked_at: str
    root: str
    projects_checked: int
    violations: tuple[Violation, ...]

    @property
    def ok(self) -> bool:
        return len(self.violations) == 0

    def by_code(self) -> dict[str, int]:
        counts = Counter(v.code for v in self.violations)
        return dict(sorted(counts.items()))

    def to_dict(self) -> dict[str, Any]:
        return {
            "checked_at": self.checked_at,
            "root": self.root,
            "ok": self.ok,
            "projects_checked": self.projects_checked,
            "violation_count": len(self.violations),
            "by_code": self.by_code(),
            "violations": [v.to_dict() for v in self.violations],
        }


@dataclass(frozen=True)
class ShadowAuditResult:
    """Comparison between master and worktree code on an isolated state snapshot."""

    ok: bool
    worktree: str
    master_report: AuditReport
    worktree_report: AuditReport
    new_violations: tuple[Violation, ...]
    resolved_violations: tuple[Violation, ...]
    copied_files: int
    skipped_files: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "worktree": self.worktree,
            "copied_files": self.copied_files,
            "skipped_files": self.skipped_files,
            "master_violation_count": len(self.master_report.violations),
            "worktree_violation_count": len(self.worktree_report.violations),
            "new_violation_count": len(self.new_violations),
            "resolved_violation_count": len(self.resolved_violations),
            "new_violations": [v.to_dict() for v in self.new_violations],
            "resolved_violations": [v.to_dict() for v in self.resolved_violations],
            "master_report": self.master_report.to_dict(),
            "worktree_report": self.worktree_report.to_dict(),
        }


@dataclass(frozen=True)
class RecurrenceCluster:
    """Cluster of repeated faults grouped by (code, station, klass)."""

    code: str
    station: str
    klass: str
    count: int
    occurrences: tuple[dict[str, Any], ...]

    def key(self) -> str:
        return canonical_json_hash(["systemic", self.code, self.station, self.klass])

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key(),
            "code": self.code,
            "station": self.station,
            "klass": self.klass,
            "count": self.count,
            "occurrences": [dict(item) for item in self.occurrences],
        }


@dataclass(frozen=True)
class RecurrenceReport:
    """7-day recurrence aggregation across tickets, questions, and incident journals."""

    checked_at: str
    days: int
    min_count: int
    total_events: int
    clusters: tuple[RecurrenceCluster, ...]
    opened_tickets: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "checked_at": self.checked_at,
            "days": self.days,
            "min_count": self.min_count,
            "total_events": self.total_events,
            "cluster_count": len(self.clusters),
            "opened_tickets": list(self.opened_tickets),
            "clusters": [c.to_dict() for c in self.clusters],
        }


@dataclass(frozen=True)
class _ProjectMeta:
    slug: str
    revision: str
    state: WorkflowState | None
    terminal: bool


def _discover_projects(root: Path) -> dict[str, _ProjectMeta]:
    projects_dir = root / "projects"
    discovered: dict[str, _ProjectMeta] = {}
    if not projects_dir.is_dir():
        return discovered
    for child in sorted(projects_dir.iterdir()):
        if child.is_symlink() or not child.is_dir():
            continue
        manifest_path = child / "project.yaml"
        if not manifest_path.is_file() or manifest_path.is_symlink():
            continue
        raw = _safe_read_yaml(manifest_path)
        revision = str(raw.get("active_revision") or "") if isinstance(raw, Mapping) else ""
        raw_state = raw.get("state") if isinstance(raw, Mapping) else None
        state: WorkflowState | None = None
        if isinstance(raw_state, str):
            try:
                state = WorkflowState(raw_state)
            except ValueError:
                state = None
        discovered[child.name] = _ProjectMeta(
            slug=child.name,
            revision=revision,
            state=state,
            terminal=state in _TERMINAL_STATES,
        )
    return discovered


def _discover_question_slugs(root: Path, projects: Mapping[str, _ProjectMeta]) -> list[str]:
    slugs = set(projects.keys())
    logs_dir = root / "topics/logs"
    if logs_dir.is_dir():
        for child in sorted(logs_dir.iterdir()):
            if child.is_symlink() or not child.is_dir():
                continue
            if child.name in {"repair", "dev-loop"}:
                continue
            qpath = child / doctor_questions.QUESTION_FILE
            if qpath.is_file() and not qpath.is_symlink():
                slugs.add(child.name)
    return sorted(slugs)


def _read_all_tickets(root: Path) -> list[dict[str, Any]]:
    directory = incidents._ticket_directory(root)
    if not directory.is_dir():
        return []
    tickets: list[dict[str, Any]] = []
    for path in sorted(directory.glob("*.yaml")):
        if path.is_symlink():
            continue
        try:
            tickets.append(incidents.read_ticket(root, path.stem))
        except (OSError, TypeError, ValueError, yaml.YAMLError):
            continue
    return tickets


def _read_journal_read_only(root: Path, slug: str) -> dict[str, Any]:
    path = holds.path_for(root, slug)
    try:
        data = holds.read(path, "journal")
    except (OSError, TypeError, ValueError, yaml.YAMLError):
        return {"version": 1, "incidents": []}
    if isinstance(data, Mapping) and isinstance(data.get("incidents"), list):
        return dict(data)
    return {"version": 1, "incidents": []}


def _check_doctor_questions(
    root: Path,
    projects: Mapping[str, _ProjectMeta],
) -> list[Violation]:
    violations: list[Violation] = []
    for slug in _discover_question_slugs(root, projects):
        try:
            question = doctor_questions.open_question(root, slug)
        except ValueError:
            continue
        if question is None:
            continue
        qid = str(question.get("id") or "unknown")
        kind = str(question.get("kind") or "").strip()
        station = str(question.get("station") or "question").strip()
        revision = str(
            question.get("revision") or (projects[slug].revision if slug in projects else "")
        )
        ev = (f"topics/logs/{slug}/{doctor_questions.QUESTION_FILE}",)
        if kind not in doctor_questions.ALLOWED_KINDS:
            violations.append(
                Violation(
                    code=CODE_QUESTION_DISALLOWED,
                    slug=slug,
                    revision=revision,
                    station=station,
                    summary=f"Câu hỏi bác sĩ {qid} dùng loại ngoài danh sách trắng: {kind!r}.",
                    fingerprint=f"question:{qid}:kind:{kind}",
                    evidence=ev,
                    details={"question_id": qid, "kind": kind},
                )
            )

        raw_options = question.get("options")
        valid_by_id: dict[str, Mapping[str, Any]] = {}
        if isinstance(raw_options, Sequence) and not isinstance(raw_options, (str, bytes)):
            for opt in raw_options:
                if not isinstance(opt, Mapping):
                    continue
                opt_id = str(opt.get("id") or "").strip()
                label = str(opt.get("label") or "").strip()
                if opt_id and label and opt_id not in valid_by_id:
                    valid_by_id[opt_id] = opt

        actionable = [
            opt for opt_id, opt in valid_by_id.items() if opt_id not in _NON_ACTIONABLE_OPTION_IDS
        ]
        insufficient = len(actionable) < 2
        if kind == "medical_content":
            med_actionable = [
                opt
                for opt in actionable
                if str(opt.get("action") or "").strip() in {"revise_script", "reassess_evidence"}
            ]
            has_non_actionable = any(
                opt_id in _NON_ACTIONABLE_OPTION_IDS for opt_id in valid_by_id
            )
            if len(med_actionable) < 2 or has_non_actionable:
                insufficient = True

        if insufficient:
            violations.append(
                Violation(
                    code=CODE_QUESTION_OPTIONS,
                    slug=slug,
                    revision=revision,
                    station=station,
                    summary=(
                        f"Câu hỏi bác sĩ {qid} ({kind or 'unknown'}) có dưới 2 phương án hành động được "
                        f"({len(actionable)} phương án hợp lệ)."
                    ),
                    fingerprint=f"question:{qid}:options",
                    evidence=ev,
                    details={
                        "question_id": qid,
                        "kind": kind,
                        "actionable_option_ids": [str(o.get("id") or "") for o in actionable],
                    },
                )
            )
    return violations


def _action_snapshot(
    root: Path,
    slug: str,
    now: datetime,
    precomputed_actions: Mapping[str, Mapping[str, Any]] | None,
) -> Mapping[str, Any]:
    if precomputed_actions is not None and slug in precomputed_actions:
        return precomputed_actions[slug]
    act = decision.next_action(root, slug, now=now)
    return {
        "kind": act.kind,
        "owner": act.owner,
        "step": act.step,
        "reason": act.reason,
        "incident_code": act.incident.code if act.incident is not None else None,
        "ticket_id": act.ticket_id,
        "question_id": act.question_id,
        "gate": act.gate,
    }


def _is_no_exit_action(act: Mapping[str, Any]) -> bool:
    kind = act.get("kind")
    owner = act.get("owner")
    step = act.get("step")
    incident_code = act.get("incident_code")
    if step == "open_ticket" and incident_code == "decision.no_exit":
        return True
    if not owner:
        return True
    if kind == "run" and not step:
        return True
    return bool(kind == "await_dev" and not act.get("ticket_id"))


def _check_ownerless_or_stalled(
    root: Path,
    projects: Mapping[str, _ProjectMeta],
    now: datetime,
    precomputed_actions: Mapping[str, Mapping[str, Any]] | None,
) -> tuple[list[Violation], dict[str, Mapping[str, Any]]]:
    violations: list[Violation] = []
    actions: dict[str, Mapping[str, Any]] = {}
    for slug, meta in sorted(projects.items()):
        if meta.terminal:
            continue
        act = _action_snapshot(root, slug, now, precomputed_actions)
        actions[slug] = act
        if _is_no_exit_action(act):
            station = str(act.get("step") or "decision")
            reason = str(act.get("reason") or "Dự án không có bước kế tiếp hoặc chủ sở hữu.")
            violations.append(
                Violation(
                    code=CODE_NO_RUNNABLE_STEP,
                    slug=slug,
                    revision=meta.revision,
                    station=station,
                    summary=f"Dự án {slug} không có bước kế tiếp chạy được hoặc thiếu chủ (owner): {reason}",
                    fingerprint=f"no_runnable_step:{slug}:{meta.revision}",
                    evidence=(f"projects/{slug}/project.yaml",),
                    details={"action": dict(act)},
                )
            )
    return violations, actions


def _matching_journal_rows(
    entries: Sequence[Mapping[str, Any]],
    ticket: Mapping[str, Any],
) -> list[Mapping[str, Any]]:
    target_key = str(ticket.get("release_incident_key") or ticket.get("incident_key") or "")
    t_fault = (
        ticket.get("revision"),
        ticket.get("station"),
        ticket.get("code"),
        _canonical_target(ticket.get("target")),
    )
    rows: list[Mapping[str, Any]] = []
    seen_ids: set[int] = set()
    for row in entries:
        if not isinstance(row, Mapping):
            continue
        key = str(row.get("key") or "")
        stored = row.get("incident")
        matched = bool(target_key and key == target_key)
        if not matched and isinstance(stored, Mapping):
            s_fault = (
                stored.get("revision"),
                stored.get("station"),
                stored.get("code"),
                _canonical_target(stored.get("target")),
            )
            matched = s_fault == t_fault
        if matched and id(row) not in seen_ids:
            seen_ids.add(id(row))
            rows.append(row)
    return rows


def _check_l1_closed_ticket_release(
    root: Path,
    projects: Mapping[str, _ProjectMeta],
    tickets: Sequence[Mapping[str, Any]],
) -> list[Violation]:
    violations: list[Violation] = []
    journals_by_slug: dict[str, list[Mapping[str, Any]]] = {}

    for ticket in tickets:
        if ticket.get("status") != "fixed":
            continue
        slug = str(ticket.get("slug") or "")
        meta = projects.get(slug)
        if meta is None or meta.terminal:
            continue
        t_rev = str(ticket.get("revision") or "")
        if t_rev and meta.revision and t_rev != meta.revision:
            continue

        if slug not in journals_by_slug:
            journals_by_slug[slug] = list(_read_journal_read_only(root, slug).get("incidents", ()))
        rows = _matching_journal_rows(journals_by_slug[slug], ticket)
        if not rows:
            continue

        attempt_times = [
            dt
            for row in rows
            for attempt in row.get("attempts", ())
            if isinstance(attempt, Mapping)
            and (dt := _parse_iso_utc(attempt.get("at"))) is not None
        ]
        ticket_id = str(ticket.get("id") or "")
        source_prefix = f"{ticket_id}:"
        for row in rows:
            for release in row.get("releases", ()):
                if not isinstance(release, Mapping) or release.get("why") != "ticket_fixed":
                    continue
                src = str(release.get("source") or "")
                if src and not src.startswith(source_prefix) and src != ticket_id:
                    continue
                used_raw = release.get("used_at")
                if not used_raw or release.get("dispatched_at"):
                    continue
                used_dt = _parse_iso_utc(used_raw)
                if used_dt is None:
                    continue
                if any(dt >= used_dt for dt in attempt_times):
                    continue
                violations.append(
                    Violation(
                        code=CODE_L1_RELEASE_CONSUMED,
                        slug=slug,
                        revision=t_rev or meta.revision,
                        station=str(ticket.get("station") or "repair"),
                        summary=(
                            f"Phiếu đã đóng {ticket_id} có release bị tiêu (used_at={used_raw}) "
                            "trước khi bước chạy (thiếu dispatched_at và chưa có attempt sau used_at)."
                        ),
                        fingerprint=f"l1:{ticket_id}:{src or used_raw}",
                        evidence=(
                            f"topics/dev-tickets/{ticket_id}.yaml",
                            f"topics/logs/{slug}/holds.yaml",
                        ),
                        details={
                            "ticket_id": ticket_id,
                            "release_source": src,
                            "release_used_at": str(used_raw),
                        },
                    )
                )
                break
    return violations


def _check_reopened_tickets(
    projects: Mapping[str, _ProjectMeta],
    tickets: Sequence[Mapping[str, Any]],
) -> list[Violation]:
    grouped: dict[tuple[str, str, str, str, str], list[Mapping[str, Any]]] = {}
    for ticket in tickets:
        slug = str(ticket.get("slug") or "")
        if not slug or slug == "system" or ticket.get("status") == "obsolete":
            continue
        meta = projects.get(slug)
        if meta is None or meta.terminal:
            continue
        t_rev = str(ticket.get("revision") or "")
        if t_rev and meta.revision and t_rev != meta.revision:
            continue
        station = str(ticket.get("station") or "")
        code = str(ticket.get("code") or "")
        target_sig = canonical_json_hash(_canonical_target(ticket.get("target")))
        grouped.setdefault((slug, t_rev, station, code, target_sig), []).append(ticket)

    violations: list[Violation] = []
    for (slug, rev, station, code, target_sig), group in sorted(grouped.items()):
        cycles: list[tuple[datetime, bool, str, str]] = []
        ticket_ids: list[str] = []
        commits: list[str] = []
        for ticket in group:
            tid = str(ticket.get("id") or "")
            ticket_ids.append(tid)
            for prev in ticket.get("previous_fixes") or ():
                if not isinstance(prev, Mapping):
                    continue
                opened_dt = _parse_iso_utc(prev.get("opened_at")) or datetime.min.replace(tzinfo=UTC)
                fixed_by = str(prev.get("fixed_by") or "").strip()
                is_commit = bool(_COMMIT_SHA_RE.fullmatch(fixed_by))
                if is_commit and fixed_by not in commits:
                    commits.append(fixed_by)
                cycles.append((opened_dt, is_commit, tid, fixed_by))
            cur_opened = _parse_iso_utc(ticket.get("opened_at")) or datetime.min.replace(tzinfo=UTC)
            cur_fixed_by = str(ticket.get("fixed_by") or "").strip()
            cur_is_commit = ticket.get("status") == "fixed" and bool(_COMMIT_SHA_RE.fullmatch(cur_fixed_by))
            if cur_is_commit and cur_fixed_by not in commits:
                commits.append(cur_fixed_by)
            cycles.append((cur_opened, cur_is_commit, tid, cur_fixed_by))

        cycles.sort(key=lambda item: (item[0], item[2]))
        seen_commit_fix = False
        reopens_after_commit = 0
        for _opened_dt, is_commit, _tid, _fixed_by in cycles:
            if seen_commit_fix:
                reopens_after_commit += 1
            if is_commit:
                seen_commit_fix = True

        if reopens_after_commit >= 2:
            violations.append(
                Violation(
                    code=CODE_TICKET_REOPENED,
                    slug=slug,
                    revision=rev,
                    station=station,
                    summary=(
                        f"Cùng lỗi {station}/{code} trên {slug} mở lại {reopens_after_commit} lần "
                        f"sau commit sửa ({', '.join(commits) or 'unknown'})."
                    ),
                    fingerprint=f"reopen:{slug}:{rev}:{station}:{code}:{target_sig[:12]}",
                    evidence=tuple(f"topics/dev-tickets/{tid}.yaml" for tid in sorted(set(ticket_ids))),
                    details={
                        "reopens_after_commit": reopens_after_commit,
                        "ticket_ids": sorted(set(ticket_ids)),
                        "commits": commits,
                        "fault_code": code,
                    },
                )
            )
    return violations


def _check_repeated_errors_24h(
    root: Path,
    projects: Mapping[str, _ProjectMeta],
    now: datetime,
    *,
    repeat_threshold: int,
    window_hours: int,
) -> list[Violation]:
    cutoff = now - timedelta(hours=window_hours)
    violations: list[Violation] = []
    for slug, meta in sorted(projects.items()):
        if meta.terminal:
            continue
        journal = _read_journal_read_only(root, slug)
        buckets: dict[tuple[str, str, str], int] = {}
        latest_msg: dict[tuple[str, str, str], str] = {}
        for row in journal.get("incidents", ()):
            if not isinstance(row, Mapping):
                continue
            inc = row.get("incident")
            if not isinstance(inc, Mapping):
                continue
            rev = str(inc.get("revision") or "")
            if rev and meta.revision and rev != meta.revision:
                continue
            station = str(inc.get("station") or "")
            code = str(inc.get("code") or "")
            target_sig = canonical_json_hash(_canonical_target(inc.get("target")))
            recent = [
                a
                for a in row.get("attempts", ())
                if isinstance(a, Mapping)
                and a.get("outcome") in _FAILURE_OUTCOMES
                and (at := _parse_iso_utc(a.get("at"))) is not None
                and at >= cutoff
            ]
            if not recent:
                continue
            key = (station, code, target_sig)
            buckets[key] = buckets.get(key, 0) + len(recent)
            msg = str(recent[-1].get("message") or inc.get("message") or code).strip()
            if msg:
                latest_msg[key] = msg

        for (station, code, target_sig), count in sorted(buckets.items()):
            if count < repeat_threshold:
                continue
            detail_msg = latest_msg.get((station, code, target_sig), code)
            violations.append(
                Violation(
                    code=CODE_REPEATED_ERROR_24H,
                    slug=slug,
                    revision=meta.revision,
                    station=station,
                    summary=(
                        f"Bước {station} của {slug} lặp cùng lỗi {code} {count} lần trong "
                        f"{window_hours} giờ: {detail_msg[:180]}"
                    ),
                    fingerprint=f"repeat24h:{slug}:{meta.revision}:{station}:{code}:{target_sig[:12]}",
                    evidence=(f"topics/logs/{slug}/holds.yaml",),
                    details={"count": count, "window_hours": window_hours, "fault_code": code},
                )
            )
    return violations


def _hold_section_read_only(root: Path, slug: str, section: str) -> Any:
    path = holds.path_for(root, slug)
    try:
        return holds.read(path, section)
    except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
        return {"_read_error": str(exc)}


def _check_holds_without_exit(
    root: Path,
    projects: Mapping[str, _ProjectMeta],
    tickets: Sequence[Mapping[str, Any]],
    actions: Mapping[str, Mapping[str, Any]],
) -> list[Violation]:
    tickets_by_id = {str(t.get("id") or ""): t for t in tickets if t.get("id")}
    violations: list[Violation] = []

    for slug, meta in sorted(projects.items()):
        if meta.terminal:
            continue
        ev = (f"topics/logs/{slug}/holds.yaml",)
        act = actions.get(slug) or {}
        has_action_exit = not _is_no_exit_action(act) and act.get("kind") in {
            "wait_model",
            "ask_doctor",
            "await_dev",
            "await_gate",
        }

        raw_until = _hold_section_read_only(root, slug, "model_until")
        if isinstance(raw_until, Mapping) and "_read_error" in raw_until:
            violations.append(
                Violation(
                    code=CODE_HOLD_WITHOUT_EXIT,
                    slug=slug,
                    revision=meta.revision,
                    station="model_hold",
                    summary=f"Hold model_until của {slug} bị hỏng dữ liệu: {raw_until['_read_error']}",
                    fingerprint=f"hold:{slug}:model_until_corrupt",
                    evidence=ev,
                )
            )
        elif raw_until is not None and _parse_aware_timestamp(raw_until) is None:
            violations.append(
                Violation(
                    code=CODE_HOLD_WITHOUT_EXIT,
                    slug=slug,
                    revision=meta.revision,
                    station="model_hold",
                    summary=f"Hold model_until của {slug} thiếu hạn thoát hợp lệ (múi giờ/ISO): {raw_until!r}.",
                    fingerprint=f"hold:{slug}:model_until_invalid",
                    evidence=ev,
                )
            )

        repair = _hold_section_read_only(root, slug, "repair")
        if isinstance(repair, Mapping) and (
            not repair.get("revision") or repair.get("revision") == meta.revision
        ):
            phase = str(repair.get("phase") or "").strip()
            if phase in {"cooldown", "repair_failed"} and _parse_aware_timestamp(repair.get("retry_after")) is None:
                violations.append(
                    Violation(
                        code=CODE_HOLD_WITHOUT_EXIT,
                        slug=slug,
                        revision=meta.revision,
                        station="repair",
                        summary=f"Hold sửa lỗi phase={phase!r} của {slug} không có retry_after hợp lệ.",
                        fingerprint=f"hold:{slug}:repair:{phase}:no_retry_after",
                        evidence=ev,
                    )
                )
            if phase == "awaiting_dev":
                dev_ticket = str(repair.get("dev_ticket") or "").strip()
                tid = Path(dev_ticket).stem if dev_ticket else ""
                ticket_row = tickets_by_id.get(tid) if tid else None
                ticket_open = ticket_row is not None and ticket_row.get("status") == "open"
                if (not tid or not ticket_open) and not has_action_exit:
                    violations.append(
                        Violation(
                            code=CODE_HOLD_WITHOUT_EXIT,
                            slug=slug,
                            revision=meta.revision,
                            station="repair",
                            summary=(
                                f"Hold repair awaiting_dev của {slug} không trỏ tới phiếu đang mở "
                                f"({dev_ticket or 'thiếu dev_ticket'})."
                            ),
                            fingerprint=f"hold:{slug}:repair:awaiting_dev_no_ticket",
                            evidence=ev,
                        )
                    )

        prod = _hold_section_read_only(root, slug, "production")
        if (
            isinstance(prod, Mapping)
            and prod.get("retry_after") is not None
            and _parse_aware_timestamp(prod.get("retry_after")) is None
        ):
            violations.append(
                Violation(
                    code=CODE_HOLD_WITHOUT_EXIT,
                    slug=slug,
                    revision=meta.revision,
                    station="produce",
                    summary=f"Hold production của {slug} có retry_after không hợp lệ.",
                    fingerprint=f"hold:{slug}:production:invalid_retry_after",
                    evidence=ev,
                )
            )

        block = _hold_section_read_only(root, slug, "block")
        if isinstance(block, Mapping) and block and _is_no_exit_action(act):
            violations.append(
                Violation(
                    code=CODE_HOLD_WITHOUT_EXIT,
                    slug=slug,
                    revision=meta.revision,
                    station=str(act.get("step") or "repair"),
                    summary=f"Dự án {slug} đang có block hold nhưng không có sự kiện thoát.",
                    fingerprint=f"hold:{slug}:block_no_exit",
                    evidence=ev,
                )
            )

        dispatch_row = _hold_section_read_only(root, slug, "dispatch")
        if isinstance(dispatch_row, Mapping):
            dkind = str(dispatch_row.get("kind") or "")
            dexit = dispatch_row.get("exit")
            if dkind in {"wait_model", "ask_doctor", "await_dev", "await_gate"} and (
                not isinstance(dexit, Mapping) or not any(v for v in dexit.values())
            ):
                violations.append(
                    Violation(
                        code=CODE_HOLD_WITHOUT_EXIT,
                        slug=slug,
                        revision=meta.revision,
                        station=str(dispatch_row.get("station") or "dispatch"),
                        summary=f"Trạng thái chờ dispatch ({dkind}) của {slug} thiếu đích thoát.",
                        fingerprint=f"hold:{slug}:dispatch_empty_exit:{dkind}",
                        evidence=ev,
                    )
                )

    return violations


def _revision_matches(inc_rev: object, outer_rev: str, project_rev: str) -> tuple[bool, str]:
    rev = str(inc_rev or outer_rev or "").strip()
    if rev and project_rev and rev != project_rev:
        return False, rev
    return True, rev or project_rev


def _journal_doctor_decision_active(row: Mapping[str, Any]) -> bool:
    dec = row.get("decision")
    dec_action = str(dec.get("action") or "").strip() if isinstance(dec, Mapping) else ""
    releases = row.get("releases")
    has_releases = (
        isinstance(releases, Sequence)
        and not isinstance(releases, (str, bytes))
        and len(releases) > 0
    )
    if dec_action == "ask_doctor":
        releases_count = dec.get("releases_count") if isinstance(dec, Mapping) else None
        if isinstance(releases_count, int) and has_releases:
            return len(releases) <= releases_count
        return not has_releases
    return not dec_action and not has_releases


def _check_doctor_decision_incidents(
    root: Path,
    projects: Mapping[str, _ProjectMeta],
) -> list[Violation]:
    """Flag active-revision incidents with klass='doctor_decision' that cannot map to a valid question."""
    violations: list[Violation] = []
    seen: set[tuple[str, str, str]] = set()

    def record(
        slug: str,
        meta: _ProjectMeta,
        source: str,
        inc: Any,
        *,
        outer_rev: str = "",
        row_key: str = "",
    ) -> None:
        if not isinstance(inc, Mapping) or inc.get("klass") != "doctor_decision":
            return
        matches, rev = _revision_matches(inc.get("revision"), outer_rev, meta.revision)
        if not matches or doctor_questions.can_create_valid_question(inc):
            return
        code = str(inc.get("code") or "")
        ident = row_key or code
        dedup_key = (slug, source, ident)
        if dedup_key in seen:
            return
        seen.add(dedup_key)
        station = str(inc.get("station") or source).strip() or source
        details: dict[str, Any] = {
            "source": source,
            "incident_code": code,
            "klass": "doctor_decision",
        }
        if row_key:
            details["incident_key"] = row_key
        violations.append(
            Violation(
                code=CODE_INVALID_DOCTOR_DECISION,
                slug=slug,
                revision=rev,
                station=station,
                summary=(
                    f"Sự cố {code or 'unknown'} ({source}) của {slug} gắn klass='doctor_decision' "
                    "nhưng không ánh xạ được sang câu hỏi bác sĩ hợp lệ."
                ),
                fingerprint=f"invalid_doctor_decision:{source}:{ident}",
                evidence=(f"topics/logs/{slug}/holds.yaml",),
                details=details,
            )
        )

    for slug, meta in sorted(projects.items()):
        if meta.terminal:
            continue
        block = _hold_section_read_only(root, slug, "block")
        if isinstance(block, Mapping):
            record(slug, meta, "block", block.get("incident"))

        prod = _hold_section_read_only(root, slug, "production")
        if isinstance(prod, Mapping):
            record(slug, meta, "production", prod.get("incident"))

        repair = _hold_section_read_only(root, slug, "repair")
        if isinstance(repair, Mapping):
            repair_rev = str(repair.get("revision") or "").strip()
            if not (repair_rev and meta.revision and repair_rev != meta.revision):
                repair_inc = repair.get("incident")
                if isinstance(repair_inc, Mapping) and "klass" in repair_inc:
                    record(slug, meta, "repair.incident", repair_inc, outer_rev=repair_rev)
                diagnosis = repair.get("diagnosis")
                if isinstance(diagnosis, Mapping) and "klass" in diagnosis and diagnosis.get("code"):
                    record(slug, meta, "repair.diagnosis", diagnosis, outer_rev=repair_rev)

        journal = _read_journal_read_only(root, slug)
        for row in journal.get("incidents", ()):
            if not isinstance(row, Mapping) or not _journal_doctor_decision_active(row):
                continue
            record(
                slug,
                meta,
                "journal",
                row.get("incident"),
                row_key=str(row.get("key") or ""),
            )

    return violations


def _extract_missing_items(raw_missing: object, fallback_msg: object = None) -> list[str]:
    if isinstance(raw_missing, Sequence) and not isinstance(raw_missing, (str, bytes)):
        items = [str(item).replace("\\", "/").strip() for item in raw_missing if str(item).strip()]
        if items:
            return items
    if isinstance(fallback_msg, str) and fallback_msg.strip():
        return [fallback_msg.strip().replace("\\", "/")]
    return []


def _check_wait_dependency_satisfied(
    root: Path,
    projects: Mapping[str, _ProjectMeta],
) -> list[Violation]:
    """Flag projects stuck in wait_dependency for an existing, gate-valid artifact."""
    violations: list[Violation] = []
    for slug, meta in sorted(projects.items()):
        if meta.terminal or not meta.revision:
            continue
        revision_root = root / "projects" / slug / "revisions" / meta.revision
        if not revision_root.is_dir():
            continue
        candidates: list[tuple[str, str]] = []
        block = _hold_section_read_only(root, slug, "block")
        if isinstance(block, Mapping):
            inc = block.get("incident")
            if isinstance(inc, Mapping) and inc.get("code") == "missing_inputs":
                matches, _ = _revision_matches(inc.get("revision"), "", meta.revision)
                if matches:
                    station = str(inc.get("station") or "dispatch").strip() or "dispatch"
                    details = inc.get("details")
                    raw_missing = details.get("missing") if isinstance(details, Mapping) else None
                    for rel in _extract_missing_items(raw_missing, inc.get("message")):
                        candidates.append((station, rel))

        journal = _read_journal_read_only(root, slug)
        for row in journal.get("incidents", ()):
            if not isinstance(row, Mapping):
                continue
            dec = row.get("decision")
            if not isinstance(dec, Mapping) or dec.get("action") != "wait_dependency":
                continue
            releases = row.get("releases")
            rel_len = len(releases) if isinstance(releases, Sequence) and not isinstance(releases, (str, bytes)) else 0
            rel_count = dec.get("releases_count")
            if rel_len > (rel_count if isinstance(rel_count, int) else 0):
                continue
            attempts = row.get("attempts")
            att_len = len(attempts) if isinstance(attempts, Sequence) and not isinstance(attempts, (str, bytes)) else 0
            att_count = dec.get("attempts_count")
            if isinstance(att_count, int) and att_len > att_count:
                continue
            inc = row.get("incident")
            if not isinstance(inc, Mapping):
                continue
            matches, _ = _revision_matches(inc.get("revision"), "", meta.revision)
            if not matches:
                continue
            station = str(inc.get("station") or "dispatch").strip() or "dispatch"
            details = inc.get("details")
            raw_missing = dec.get("missing") or (details.get("missing") if isinstance(details, Mapping) else None)
            for rel in _extract_missing_items(raw_missing, inc.get("message")):
                candidates.append((station, rel))

        seen_pairs: set[tuple[str, str]] = set()
        for station, rel in candidates:
            if rel not in _GATE_ARTIFACTS or (station, rel) in seen_pairs:
                continue
            seen_pairs.add((station, rel))
            target = revision_root / rel
            if not target.is_file() or target.is_symlink():
                continue
            raw_record = _safe_read_yaml(target)
            if not isinstance(raw_record, Mapping):
                continue
            try:
                record = GateApprovalRecord.model_validate(raw_record)
            except (TypeError, ValueError):
                continue
            gate_kind = _GATE_ARTIFACTS[rel]
            if record.kind is not gate_kind:
                continue
            try:
                check = gate_review.verify_approval_hashes(revision_root, record)
            except (OSError, TypeError, ValueError, yaml.YAMLError):
                continue
            if not check.get("valid"):
                continue
            violations.append(
                Violation(
                    code=CODE_WAIT_DEPENDENCY_SATISFIED,
                    slug=slug,
                    revision=meta.revision,
                    station=station,
                    summary=(
                        f"Dự án {slug} đang ở wait_dependency cho {rel} "
                        "nhưng tệp đã tồn tại và hợp lệ theo cổng."
                    ),
                    fingerprint=f"wait_dep_valid:{slug}:{meta.revision}:{station}:{rel}",
                    evidence=(
                        f"topics/logs/{slug}/holds.yaml",
                        f"projects/{slug}/revisions/{meta.revision}/{rel}",
                    ),
                    details={
                        "missing_file": rel,
                        "gate": gate_kind.value,
                        "hash_scheme": check.get("hash_scheme"),
                    },
                )
            )
    return violations


def _check_stale_tickets_and_holds(
    root: Path,
    projects: Mapping[str, _ProjectMeta],
    tickets: Sequence[Mapping[str, Any]],
) -> list[Violation]:
    """Flag open tickets or active block holds whose target file/revision has already moved on."""
    from healthvideo.storage.project_layout import resolve_project_layout
    from healthvideo.workflows import repair_service

    violations: list[Violation] = []
    for ticket in tickets:
        if ticket.get("status") != "open":
            continue
        slug = str(ticket.get("slug") or "").strip()
        meta = projects.get(slug)
        if meta is None or meta.terminal:
            continue
        tid = str(ticket.get("id") or "")
        budget_stage = repair_service._is_review_budget_ticket(dict(ticket))
        if budget_stage is not None:
            if str(ticket.get("klass") or "") == "code_defect":
                violations.append(
                    Violation(
                        code=CODE_REVIEW_BUDGET_DEV_TICKET,
                        slug=slug,
                        revision=str(ticket.get("revision") or meta.revision),
                        station=str(ticket.get("station") or "product_review"),
                        summary=(
                            f"Phiếu dev {tid} của {slug} mang mã hết lượt chấm ({budget_stage}) với klass='code_defect'; "
                            "hết lượt chấm là quyết định của bác sĩ, không được nằm trong hàng đợi dev."
                        ),
                        fingerprint=f"review_budget_dev_ticket:{tid}:{budget_stage}",
                        evidence=(f"topics/dev-tickets/{tid}.yaml",),
                        details={"ticket_id": tid, "stage": budget_stage, "code": str(ticket.get("code") or "")},
                    )
                )
            continue
        verdict = repair_service.ticket_superseded_evidence(root, slug, ticket)
        if verdict is None:
            continue
        reason, evidence = verdict
        violations.append(
            Violation(
                code=CODE_STALE_TICKET_OR_HOLD,
                slug=slug,
                revision=str(ticket.get("revision") or meta.revision),
                station=str(ticket.get("station") or "repair"),
                summary=(
                    f"Phiếu mở {tid} của {slug} đã lỗi thời ({reason}) vì đầu vào/revision đích đã đổi."
                ),
                fingerprint=f"stale_ticket:{tid}:{reason}",
                evidence=(f"topics/dev-tickets/{tid}.yaml", *evidence),
                details={"ticket_id": tid, "reason": reason, "evidence": list(evidence)},
            )
        )

    for slug, meta in sorted(projects.items()):
        if meta.terminal:
            continue
        block = _hold_section_read_only(root, slug, "block")
        if not isinstance(block, Mapping) or not block:
            continue
        project_dir = root / "projects" / slug
        if not (project_dir / "project.yaml").is_file():
            continue
        try:
            layout = resolve_project_layout(project_dir)
        except (OSError, TypeError, ValueError, yaml.YAMLError):
            continue
        verdict = repair_service.block_superseded_evidence(layout, block)
        if verdict is None:
            continue
        reason, evidence = verdict
        block_inc = block.get("incident") if isinstance(block.get("incident"), Mapping) else {}
        station = str(block_inc.get("station") or "repair")
        violations.append(
            Violation(
                code=CODE_STALE_TICKET_OR_HOLD,
                slug=slug,
                revision=str(block_inc.get("revision") or meta.revision),
                station=station,
                summary=f"Block hold của {slug} đã lỗi thời ({reason}) so với tệp/revision hiện hành.",
                fingerprint=f"stale_block:{slug}:{station}:{reason}",
                evidence=(f"topics/logs/{slug}/holds.yaml", *evidence),
                details={"reason": reason, "evidence": list(evidence)},
            )
        )
    return violations


def _check_dev_loop_schedule(
    root: Path,
    *,
    schedule_runner: Callable[..., Any] | None = None,
) -> list[Violation]:
    """Flag a Windows Task Scheduler dev-loop task targeting ``root`` that fails to run."""
    from healthvideo.workflows import dev_loop

    sched = dev_loop.query_schedule_status(root, runner=schedule_runner)
    if not sched.get("installed") or not sched.get("matches_root") or not sched.get("broken"):
        return []
    task_name = str(sched.get("task_name") or dev_loop.DEFAULT_TASK_NAME)
    last_result = sched.get("last_result")
    meaning = str(sched.get("last_result_meaning") or "").strip()
    exec_error = str(sched.get("executable_error") or "").strip()
    if sched.get("last_result_error"):
        reason_code = str(last_result)
        summary = f"Lịch tự động {task_name} đang lỗi: Last Result={last_result} ({meaning})."
    else:
        reason_code = "invalid_executable"
        summary = f"Lịch tự động {task_name} có đường chạy không hợp lệ: {exec_error}."
    return [
        Violation(
            code=CODE_DEV_LOOP_SCHEDULE_BROKEN,
            slug="system",
            revision="",
            station="dev_loop",
            summary=summary,
            fingerprint=f"dev_loop_schedule_broken:{task_name}:{reason_code}",
            details={
                "task_name": task_name,
                "last_result": last_result,
                "last_result_meaning": meaning or None,
                "last_result_error": bool(sched.get("last_result_error")),
                "task_to_run": sched.get("task_to_run"),
                "executable": sched.get("executable"),
                "executable_error": exec_error or None,
                "working_dir": sched.get("working_dir"),
                "state": sched.get("state"),
            },
        )
    ]


def audit_root(
    root: Path,
    *,
    now: datetime | None = None,
    repeat_threshold: int = DEFAULT_REPEAT_THRESHOLD,
    window_hours: int = DEFAULT_REPEAT_WINDOW_HOURS,
    precomputed_actions: Mapping[str, Mapping[str, Any]] | None = None,
    schedule_runner: Callable[..., Any] | None = None,
) -> AuditReport:
    """Run all read-only invariant checks against live or copied state under ``root``."""
    resolved = root.resolve()
    current_now = _ensure_utc(now or datetime.now(UTC))
    projects = _discover_projects(resolved)
    tickets = _read_all_tickets(resolved)

    violations: list[Violation] = []
    violations.extend(_check_doctor_questions(resolved, projects))
    ownerless_violations, actions = _check_ownerless_or_stalled(
        resolved, projects, current_now, precomputed_actions
    )
    violations.extend(ownerless_violations)
    violations.extend(_check_l1_closed_ticket_release(resolved, projects, tickets))
    violations.extend(_check_reopened_tickets(projects, tickets))
    violations.extend(
        _check_repeated_errors_24h(
            resolved,
            projects,
            current_now,
            repeat_threshold=repeat_threshold,
            window_hours=window_hours,
        )
    )
    violations.extend(_check_holds_without_exit(resolved, projects, tickets, actions))
    violations.extend(_check_doctor_decision_incidents(resolved, projects))
    violations.extend(_check_wait_dependency_satisfied(resolved, projects))
    violations.extend(_check_stale_tickets_and_holds(resolved, projects, tickets))
    violations.extend(_check_dev_loop_schedule(resolved, schedule_runner=schedule_runner))

    dedup: dict[str, Violation] = {}
    for item in violations:
        dedup.setdefault(item.key(), item)

    ordered = tuple(
        sorted(dedup.values(), key=lambda v: (v.code, v.slug, v.station, v.fingerprint))
    )
    return AuditReport(
        checked_at=current_now.isoformat(timespec="seconds"),
        root=str(resolved),
        projects_checked=sum(1 for meta in projects.values() if not meta.terminal),
        violations=ordered,
    )


def load_invariants_store(root: Path) -> dict[str, Any]:
    """Read the dedicated invariant observation store without mutating state."""
    path = root / INVARIANTS_STORE_FILE
    data = _safe_read_yaml(path)
    if not isinstance(data, Mapping):
        return {
            "version": 1,
            "checked_at": None,
            "root": str(root.resolve()),
            "projects_checked": 0,
            "items": {},
        }
    raw_items = data.get("items")
    items: dict[str, dict[str, Any]] = {}
    if isinstance(raw_items, Mapping):
        for k, val in raw_items.items():
            if isinstance(k, str) and isinstance(val, Mapping):
                items[k] = dict(val)
    return {
        "version": int(data.get("version") or 1),
        "checked_at": data.get("checked_at"),
        "root": str(data.get("root") or root.resolve()),
        "projects_checked": int(data.get("projects_checked") or 0),
        "items": items,
    }


def record_invariants(root: Path, report: AuditReport) -> dict[str, Any]:
    """Upsert invariant observations into ``topics/logs/audit/invariants.yaml`` without opening project tickets."""
    store = load_invariants_store(root)
    items: dict[str, dict[str, Any]] = dict(store["items"])
    seen_keys: set[str] = set()
    newly_opened: list[dict[str, Any]] = []
    reopened: list[dict[str, Any]] = []
    resolved: list[dict[str, Any]] = []

    for v in report.violations:
        key = v.key()
        seen_keys.add(key)
        existing = items.get(key)
        if existing is None:
            entry = {
                **v.to_dict(),
                "first_seen": report.checked_at,
                "last_seen": report.checked_at,
                "count": 1,
                "status": "open",
                "resolved_at": None,
                "needs_lead": True,
            }
            items[key] = entry
            newly_opened.append(dict(entry))
        elif existing.get("status") == "resolved":
            entry = {
                **existing,
                **v.to_dict(),
                "first_seen": existing.get("first_seen") or report.checked_at,
                "last_seen": report.checked_at,
                "count": int(existing.get("count") or 0) + 1,
                "status": "open",
                "resolved_at": None,
                "needs_lead": True,
            }
            items[key] = entry
            reopened.append(dict(entry))
        else:
            entry = {
                **existing,
                **v.to_dict(),
                "first_seen": existing.get("first_seen") or report.checked_at,
                "last_seen": report.checked_at,
                "count": int(existing.get("count") or 0) + 1,
                "status": "open",
                "resolved_at": None,
                "needs_lead": bool(existing.get("needs_lead", True)),
            }
            items[key] = entry

    for key, existing in list(items.items()):
        if key not in seen_keys and existing.get("status") == "open":
            updated = {
                **existing,
                "status": "resolved",
                "resolved_at": report.checked_at,
                "needs_lead": False,
            }
            items[key] = updated
            resolved.append(dict(updated))

    ordered_items = dict(
        sorted(
            items.items(),
            key=lambda kv: (
                0 if kv[1].get("status") == "open" else 1,
                str(kv[1].get("code") or ""),
                str(kv[1].get("slug") or ""),
                str(kv[1].get("station") or ""),
                kv[0],
            ),
        )
    )
    payload = {
        "version": 1,
        "checked_at": report.checked_at,
        "root": report.root,
        "projects_checked": report.projects_checked,
        "items": ordered_items,
    }
    path = root / INVARIANTS_STORE_FILE
    write_yaml_atomic(path, payload)
    open_items = [dict(it) for it in ordered_items.values() if it.get("status") == "open"]
    return {
        "path": path,
        "newly_opened": newly_opened,
        "reopened": reopened,
        "resolved": resolved,
        "open_items": open_items,
        "store": payload,
    }


def save_latest_snapshot(root: Path, report: AuditReport) -> Path:
    """Persist the latest audit observations into the dedicated invariants store."""
    return record_invariants(root, report)["path"]


def load_latest_snapshot(root: Path) -> dict[str, Any]:
    """Read the latest invariant observations without mutating workspace state."""
    path = root / INVARIANTS_STORE_FILE
    data = _safe_read_yaml(path)
    if not isinstance(data, Mapping):
        return {
            "available": False,
            "checked_at": None,
            "ok": True,
            "projects_checked": 0,
            "violation_count": 0,
            "resolved_count": 0,
            "needs_lead_count": 0,
            "by_code": {},
            "violations": [],
            "resolved": [],
        }
    raw_items = data.get("items")
    open_items: list[dict[str, Any]] = []
    resolved_items: list[dict[str, Any]] = []
    if isinstance(raw_items, Mapping):
        for val in raw_items.values():
            if not isinstance(val, Mapping):
                continue
            item = dict(val)
            if item.get("status") == "resolved":
                resolved_items.append(item)
            else:
                open_items.append(item)
    open_items.sort(
        key=lambda it: (
            str(it.get("code") or ""),
            str(it.get("slug") or ""),
            str(it.get("station") or ""),
            str(it.get("key") or ""),
        )
    )
    resolved_items.sort(
        key=lambda it: (
            str(it.get("resolved_at") or ""),
            str(it.get("code") or ""),
            str(it.get("slug") or ""),
        ),
        reverse=True,
    )
    by_code = dict(sorted(Counter(str(it.get("code") or "") for it in open_items).items()))
    needs_lead_count = sum(1 for it in open_items if it.get("needs_lead"))
    return {
        "available": True,
        "checked_at": data.get("checked_at"),
        "ok": len(open_items) == 0,
        "projects_checked": int(data.get("projects_checked") or 0),
        "violation_count": len(open_items),
        "resolved_count": len(resolved_items),
        "needs_lead_count": needs_lead_count,
        "by_code": by_code,
        "violations": open_items,
        "resolved": resolved_items,
    }


def run_dev_loop_audit(
    root: Path,
    *,
    now: datetime | None = None,
    notify: bool = True,
) -> tuple[AuditReport, dict[str, Any]]:
    """Run read-only audit, update ``invariants.yaml``, and notify global chat without blocking projects."""
    report = audit_root(root, now=now)
    recorded = record_invariants(root, report)
    fresh = [*recorded["newly_opened"], *recorded["reopened"]]
    if notify and fresh:
        preview = "; ".join(
            f"[{it.get('code')}] {it.get('slug')}: {it.get('summary')}"
            for it in fresh[:3]
        )
        suffix = f" (+{len(fresh) - 3} mục khác)" if len(fresh) > 3 else ""
        text = (
            f"Kiểm bất biến ghi nhận {len(fresh)} vi phạm mới cho dev lead "
            f"(không chặn dự án): {preview}{suffix}"
        )
        chat.post_coordinator_notice(
            root,
            None,
            text,
            {
                "source": "audit",
                "new_count": len(fresh),
                "codes": sorted({str(it.get("code") or "") for it in fresh}),
            },
        )
    return report, recorded


def _should_skip_shadow_dir(name: str) -> bool:
    return name in _SHADOW_SKIP_DIRS or name.startswith(".")


def copy_state_snapshot(src_root: Path, dst_root: Path) -> tuple[int, int]:
    """Copy YAML/JSON state files from ``projects/``, ``topics/``, and ``profiles/`` to ``dst_root``."""
    resolved_src = src_root.resolve()
    copied = 0
    skipped = 0
    for folder in ("projects", "topics", "profiles"):
        base = resolved_src / folder
        if not base.is_dir() or base.is_symlink():
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            cur = Path(dirpath)
            kept: list[str] = []
            for dname in sorted(dirnames):
                sub = cur / dname
                if sub.is_symlink() or _should_skip_shadow_dir(dname):
                    skipped += 1
                    continue
                if cur.name == "logs" and dname in {"dev-loop", "audit"}:
                    skipped += 1
                    continue
                kept.append(dname)
            dirnames[:] = kept

            for fname in sorted(filenames):
                src_file = cur / fname
                if src_file.is_symlink():
                    skipped += 1
                    continue
                if fname.endswith(".lock") or fname.startswith("."):
                    skipped += 1
                    continue
                if src_file.suffix.lower() not in _SHADOW_ALLOWED_EXTENSIONS:
                    skipped += 1
                    continue
                try:
                    size = src_file.stat().st_size
                except OSError:
                    skipped += 1
                    continue
                if size > _SHADOW_MAX_FILE_BYTES:
                    skipped += 1
                    continue
                rel = src_file.relative_to(resolved_src)
                dst_file = dst_root / rel
                dst_file.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src_file, dst_file)
                copied += 1
    return copied, skipped


_SHADOW_PROBE_SCRIPT = """
import json
import sys
from datetime import datetime
from pathlib import Path
from healthvideo.storage.files import read_yaml
from healthvideo.workflows import decision

root = Path(sys.argv[1]).resolve()
now = datetime.fromisoformat(sys.argv[2])
projects_dir = root / "projects"
actions = {}
errors = []

if projects_dir.is_dir():
    for child in sorted(projects_dir.iterdir()):
        if child.is_symlink() or not child.is_dir():
            continue
        manifest = child / "project.yaml"
        if not manifest.is_file():
            continue
        slug = child.name
        rev = ""
        try:
            raw = read_yaml(manifest)
            if isinstance(raw, dict):
                rev = str(raw.get("active_revision") or "")
        except Exception:
            pass
        try:
            decision.next_action(root, slug, now=now)
            act = decision.prepare_action(root, slug, now=now)
            act_after = decision.next_action(root, slug, now=now)
            chosen = act_after if act_after.kind == act.kind else act
            actions[slug] = {
                "kind": chosen.kind,
                "owner": chosen.owner,
                "step": chosen.step,
                "reason": chosen.reason,
                "incident_code": chosen.incident.code if chosen.incident is not None else None,
                "ticket_id": chosen.ticket_id,
                "question_id": chosen.question_id,
                "gate": chosen.gate,
            }
        except Exception as exc:
            errors.append({
                "slug": slug,
                "revision": rev,
                "error": f"{type(exc).__name__}: {exc}",
            })

print(json.dumps({"actions": actions, "errors": errors}, ensure_ascii=False))
"""


def _resolve_python_exe(root: Path, python_exe: Path | None) -> Path:
    if python_exe is not None:
        return python_exe
    candidate = (
        root / ".venv/Scripts/python.exe"
        if sys.platform == "win32"
        else root / ".venv/bin/python"
    )
    if candidate.is_file():
        return candidate
    return Path(sys.executable)


def _run_shadow_probe(
    code_root: Path,
    shadow_root: Path,
    *,
    now: datetime,
    python_exe: Path,
    runner: Callable[..., Any],
) -> tuple[dict[str, Mapping[str, Any]], list[Violation]]:
    env = child_env()
    env["PYTHONPATH"] = str((code_root / "src").resolve())
    env["PYTHONUTF8"] = "1"
    argv = [str(python_exe), "-c", _SHADOW_PROBE_SCRIPT, str(shadow_root), now.isoformat()]
    res = runner(
        argv,
        cwd=shadow_root,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        shell=False,
        timeout=120,
        creationflags=_no_window_flags(),
    )
    stdout = str(getattr(res, "stdout", "") or "").strip()
    stderr = str(getattr(res, "stderr", "") or "").strip()
    rc = int(getattr(res, "returncode", 1))
    if rc != 0 or not stdout:
        err_detail = (stderr or stdout or f"returncode={rc}")[:500]
        return {}, [
            Violation(
                code=CODE_SHADOW_RUNTIME_ERROR,
                slug="system",
                revision="",
                station="shadow",
                summary=f"Chạy khô mã tại {code_root.name} thất bại: {err_detail}",
                fingerprint=f"shadow_probe_failed:{code_root.name}",
                details={"returncode": rc, "stderr": stderr[:500]},
            )
        ]
    try:
        payload = json.loads(stdout.splitlines()[-1])
    except json.JSONDecodeError as exc:
        return {}, [
            Violation(
                code=CODE_SHADOW_RUNTIME_ERROR,
                slug="system",
                revision="",
                station="shadow",
                summary=f"Không đọc được kết quả JSON từ chạy khô {code_root.name}: {exc}",
                fingerprint=f"shadow_probe_json:{code_root.name}",
            )
        ]

    raw_actions = payload.get("actions")
    actions = dict(raw_actions) if isinstance(raw_actions, Mapping) else {}
    probe_violations: list[Violation] = []
    for err in payload.get("errors") or ():
        if not isinstance(err, Mapping):
            continue
        slug = str(err.get("slug") or "system")
        rev = str(err.get("revision") or "")
        msg = str(err.get("error") or "Lỗi chạy khô không rõ nguyên nhân.")
        probe_violations.append(
            Violation(
                code=CODE_SHADOW_RUNTIME_ERROR,
                slug=slug,
                revision=rev,
                station="shadow",
                summary=f"Lỗi chạy prepare_action/next_action trên bản sao của {slug}: {msg}",
                fingerprint=f"shadow_error:{slug}:{rev}:{canonical_json_hash(msg)[:12]}",
                evidence=(f"projects/{slug}/project.yaml",),
                details={"error": msg},
            )
        )
    return actions, probe_violations


def _append_probe_violations(report: AuditReport, extra: Sequence[Violation]) -> AuditReport:
    if not extra:
        return report
    merged: dict[str, Violation] = {v.key(): v for v in report.violations}
    for item in extra:
        merged.setdefault(item.key(), item)
    ordered = tuple(
        sorted(merged.values(), key=lambda v: (v.code, v.slug, v.station, v.fingerprint))
    )
    return AuditReport(
        checked_at=report.checked_at,
        root=report.root,
        projects_checked=report.projects_checked,
        violations=ordered,
    )


def run_shadow_audit(
    root: Path,
    worktree: Path,
    *,
    now: datetime | None = None,
    runner: Callable[..., Any] = subprocess.run,
    python_exe: Path | None = None,
) -> ShadowAuditResult:
    """Dry-run ``worktree`` code vs ``root`` (master) on an isolated copy of live state."""
    resolved_root = root.resolve()
    resolved_wt = worktree.resolve()
    if not (resolved_root / "src/healthvideo").is_dir():
        raise ValueError(f"Không tìm thấy mã nguồn Python tại master: {resolved_root}")
    if not (resolved_wt / "src/healthvideo").is_dir():
        raise ValueError(f"Không tìm thấy mã nguồn Python tại worktree: {resolved_wt}")

    current_now = _ensure_utc(now or datetime.now(UTC))
    py = _resolve_python_exe(resolved_root, python_exe)

    with tempfile.TemporaryDirectory(prefix="pyh-shadow-audit-") as tmp_str:
        tmp_dir = Path(tmp_str)
        base_copy = tmp_dir / "base"
        master_copy = tmp_dir / "master"
        wt_copy = tmp_dir / "worktree"

        copied, skipped = copy_state_snapshot(resolved_root, base_copy)
        shutil.copytree(base_copy, master_copy)
        shutil.copytree(base_copy, wt_copy)

        master_actions, master_probe_errs = _run_shadow_probe(
            resolved_root, master_copy, now=current_now, python_exe=py, runner=runner
        )
        wt_actions, wt_probe_errs = _run_shadow_probe(
            resolved_wt, wt_copy, now=current_now, python_exe=py, runner=runner
        )

        master_report = _append_probe_violations(
            audit_root(master_copy, now=current_now, precomputed_actions=master_actions),
            master_probe_errs,
        )
        wt_report = _append_probe_violations(
            audit_root(wt_copy, now=current_now, precomputed_actions=wt_actions),
            wt_probe_errs,
        )

    master_keys = {v.key() for v in master_report.violations}
    wt_keys = {v.key() for v in wt_report.violations}
    new_violations = tuple(v for v in wt_report.violations if v.key() not in master_keys)
    resolved_violations = tuple(v for v in master_report.violations if v.key() not in wt_keys)
    return ShadowAuditResult(
        ok=len(new_violations) == 0,
        worktree=str(resolved_wt),
        master_report=master_report,
        worktree_report=wt_report,
        new_violations=new_violations,
        resolved_violations=resolved_violations,
        copied_files=copied,
        skipped_files=skipped,
    )


def _normalize_ticket_code(raw_code: object) -> str:
    code = str(raw_code or "").strip()
    if code.startswith("legacy:"):
        return incidents.legacy_incident(code).code
    return code or "unknown"


def collect_recurrence(
    root: Path,
    *,
    now: datetime | None = None,
    days: int = DEFAULT_RECURRENCE_DAYS,
    min_count: int = DEFAULT_RECURRENCE_MIN_COUNT,
) -> RecurrenceReport:
    """Aggregate dev tickets, doctor questions, and journal incidents within ``days``."""
    resolved = root.resolve()
    current_now = _ensure_utc(now or datetime.now(UTC))
    cutoff = current_now - timedelta(days=days)

    raw_events: list[dict[str, Any]] = []
    seen_dedup_keys: set[tuple[str, str]] = set()

    for ticket in _read_all_tickets(resolved):
        slug = str(ticket.get("slug") or "")
        code = _normalize_ticket_code(ticket.get("code"))
        if slug == "system" or code.startswith("audit.systemic"):
            continue
        opened_dt = _parse_iso_utc(ticket.get("opened_at"))
        if opened_dt is None or opened_dt < cutoff or opened_dt > current_now:
            continue
        station = str(ticket.get("station") or "repair")
        klass = str(ticket.get("klass") or "code_defect")
        inc_key = str(ticket.get("incident_key") or "")
        if inc_key:
            seen_dedup_keys.add((slug, inc_key))
        raw_events.append({
            "source": "ticket",
            "id": str(ticket.get("id") or ""),
            "slug": slug,
            "station": station,
            "code": code,
            "klass": klass,
            "at": opened_dt.isoformat(timespec="seconds"),
            "summary": " ".join(str(ticket.get("cause") or code).split())[:180],
            "evidence": f"topics/dev-tickets/{ticket.get('id')}.yaml",
        })

    logs_dir = resolved / "topics/logs"
    if logs_dir.is_dir():
        for child in sorted(logs_dir.iterdir()):
            if child.is_symlink() or not child.is_dir() or child.name in {"repair", "dev-loop"}:
                continue
            slug = child.name
            questions: list[Mapping[str, Any]] = []
            try:
                open_q = doctor_questions.open_question(resolved, slug)
                if open_q is not None:
                    questions.append(open_q)
                questions.extend(doctor_questions.history(resolved, slug))
            except ValueError:
                questions = []
            seen_qids: set[str] = set()
            for q in questions:
                qid = str(q.get("id") or "")
                if qid and qid in seen_qids:
                    continue
                if qid:
                    seen_qids.add(qid)
                created_dt = _parse_iso_utc(q.get("created_at"))
                if created_dt is None or created_dt < cutoff or created_dt > current_now:
                    continue
                inc_key = str(q.get("incident_key") or "")
                if inc_key and (slug, inc_key) in seen_dedup_keys:
                    continue
                if inc_key:
                    seen_dedup_keys.add((slug, inc_key))
                kind = str(q.get("kind") or "question")
                station = str(q.get("station") or "question")
                raw_events.append({
                    "source": "doctor_question",
                    "id": qid,
                    "slug": slug,
                    "station": station,
                    "code": kind,
                    "klass": "doctor_decision",
                    "at": created_dt.isoformat(timespec="seconds"),
                    "summary": " ".join(str(q.get("question") or kind).split())[:180],
                    "evidence": f"topics/logs/{slug}/{doctor_questions.QUESTION_FILE}",
                })

            journal = _read_journal_read_only(resolved, slug)
            for row in journal.get("incidents", ()):
                if not isinstance(row, Mapping):
                    continue
                inc = row.get("incident")
                if not isinstance(inc, Mapping):
                    continue
                inc_key = str(row.get("key") or "")
                if inc_key and (slug, inc_key) in seen_dedup_keys:
                    continue
                recent_failures = [
                    (at, a)
                    for a in row.get("attempts", ())
                    if isinstance(a, Mapping)
                    and a.get("outcome") in _FAILURE_OUTCOMES
                    and (at := _parse_iso_utc(a.get("at"))) is not None
                    and cutoff <= at <= current_now
                ]
                if not recent_failures:
                    continue
                if inc_key:
                    seen_dedup_keys.add((slug, inc_key))
                latest_at, latest_attempt = max(recent_failures, key=lambda item: item[0])
                code = _normalize_ticket_code(inc.get("code"))
                station = str(inc.get("station") or "repair")
                klass = str(latest_attempt.get("klass") or inc.get("klass") or "deterministic_data")
                msg = str(latest_attempt.get("message") or inc.get("message") or code)
                raw_events.append({
                    "source": "incident",
                    "id": inc_key[:12] if inc_key else f"{slug}-{station}",
                    "slug": slug,
                    "station": station,
                    "code": code,
                    "klass": klass,
                    "at": latest_at.isoformat(timespec="seconds"),
                    "summary": " ".join(msg.split())[:180],
                    "evidence": f"topics/logs/{slug}/holds.yaml",
                })

    grouped: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for item in raw_events:
        grouped.setdefault((item["code"], item["station"], item["klass"]), []).append(item)

    clusters: list[RecurrenceCluster] = []
    for (code, station, klass), items in grouped.items():
        if len(items) < min_count:
            continue
        sorted_items = tuple(
            sorted(items, key=lambda it: (it["at"], it["slug"], it["id"]), reverse=True)
        )
        clusters.append(
            RecurrenceCluster(
                code=code,
                station=station,
                klass=klass,
                count=len(sorted_items),
                occurrences=sorted_items,
            )
        )
    clusters.sort(key=lambda c: (-c.count, c.code, c.station, c.klass))
    return RecurrenceReport(
        checked_at=current_now.isoformat(timespec="seconds"),
        days=days,
        min_count=min_count,
        total_events=len(raw_events),
        clusters=tuple(clusters),
    )


def open_systemic_tickets(root: Path, report: RecurrenceReport) -> list[Path]:
    """Open one systemic dev ticket per recurring cluster in ``report``."""
    opened: list[Path] = []
    existing_open_keys: set[tuple[str, str]] = {
        (str(t.get("slug") or ""), str(t.get("incident_key") or ""))
        for t in _read_all_tickets(root)
        if t.get("status") in {"open", "wontfix"}
    }
    for cluster in report.clusters:
        lines = [
            (
                f"Phiếu hệ thống: lớp lỗi ({cluster.code}, {cluster.station}, {cluster.klass}) "
                f"lặp {cluster.count} lần trong {report.days} ngày. Cần sửa bằng luật chung thay vì vá từng lần."
            ),
            "",
            "Danh sách lần gặp:",
        ]
        evidences: list[str] = []
        for occ in cluster.occurrences:
            lines.append(
                f"- [{occ['at']}] {occ['slug']} ({occ['source']} {occ['id']}): {occ['summary']}"
            )
            ev_path = str(occ.get("evidence") or "").strip()
            if ev_path and ev_path not in evidences:
                evidences.append(ev_path)
        cause = "\n".join(lines)
        inc = incidents.Incident(
            revision="system",
            station=cluster.station,
            code=f"audit.systemic.{cluster.code}",
            target=incidents.Target(field=f"{cluster.code}|{cluster.station}|{cluster.klass}"),
            input_hash=cluster.key(),
            klass="code_defect",
            message=cause,
            evidence=tuple(evidences),
        )
        key = inc.key()
        already_open = ("system", key) in existing_open_keys
        path = incidents.open_ticket(root, "system", inc, cause=cause)
        if not already_open:
            opened.append(path)
            existing_open_keys.add(("system", key))
    return opened


def format_audit_report(report: AuditReport) -> str:
    """Format a concise Vietnamese summary for CLI output."""
    if report.ok:
        return f"Audit sạch: đã kiểm {report.projects_checked} dự án đang chạy, 0 vi phạm."
    lines = [
        f"Audit phát hiện {len(report.violations)} vi phạm trên {report.projects_checked} dự án:"
    ]
    for v in report.violations:
        lines.append(f"- [{v.code}] {v.slug} (rev={v.revision or '-'}, {v.station}): {v.summary}")
    return "\n".join(lines)


def format_shadow_result(result: ShadowAuditResult) -> str:
    """Format a shadow dry-run comparison summary for CLI output."""
    header = (
        f"Shadow audit {'ĐẠT' if result.ok else 'CHẶN'}: "
        f"sao {result.copied_files} file (bỏ {result.skipped_files}); "
        f"master={len(result.master_report.violations)}, "
        f"worktree={len(result.worktree_report.violations)}, "
        f"mới={len(result.new_violations)}, "
        f"đã hết={len(result.resolved_violations)}."
    )
    if not result.new_violations:
        return header
    lines = [header, "Vi phạm mới phát sinh ở worktree:"]
    for v in result.new_violations:
        lines.append(f"- [{v.code}] {v.slug} ({v.station}): {v.summary}")
    return "\n".join(lines)


def format_recurrence_report(report: RecurrenceReport) -> str:
    """Format a recurrence clustering summary for CLI output."""
    if not report.clusters:
        return (
            f"Recurrence {report.days} ngày: kiểm {report.total_events} sự kiện, "
            f"không có lớp lỗi nào lặp >= {report.min_count} lần."
        )
    lines = [
        (
            f"Recurrence {report.days} ngày: {len(report.clusters)} lớp lỗi lặp >= {report.min_count} lần "
            f"(từ {report.total_events} sự kiện):"
        )
    ]
    for c in report.clusters:
        lines.append(f"- ({c.code}, {c.station}, {c.klass}): {c.count} lần")
    if report.opened_tickets:
        lines.append(f"Đã mở/cập nhật phiếu hệ thống: {', '.join(report.opened_tickets)}")
    return "\n".join(lines)
