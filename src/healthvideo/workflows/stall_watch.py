"""Read-only watcher for stalled or spinning queued projects."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

from healthvideo.domain.project_v2 import ProjectManifestV2, WorkflowState
from healthvideo.storage.files import read_yaml
from healthvideo.storage.queue import load_queue, queue_path
from healthvideo.telemetry import ACTIVITY_FILE, STATION_TELEMETRY_FILE
from healthvideo.workflows import doctor_questions, factory, incidents, runner

STALL_HOURS: int = 3
SPIN_HOURS: int = 6
SPIN_MIN_COUNT: int = 4
MAX_REASON_CHARS: int = 200
DOCTOR_HINT: str = "Lỗi phía xưởng, dev lead cần xem; bác sĩ không cần làm gì"

_DONE_STATES: frozenset[WorkflowState] = frozenset({
    WorkflowState.PACKAGED,
    WorkflowState.PUBLISHED_MANUAL,
})
_READ_ERRORS = (OSError, ValueError, TypeError, KeyError, yaml.YAMLError)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _parse_iso(value: object) -> datetime | None:
    if isinstance(value, datetime):
        return _as_utc(value)
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    return _as_utc(parsed)


def _truncate_reason(text: str) -> str:
    cleaned = " ".join(str(text or "").split()).strip()
    if len(cleaned) <= MAX_REASON_CHARS:
        return cleaned
    return cleaned[: MAX_REASON_CHARS - 1].rstrip() + "…"


def _first_blocked_line(root: Path, slug: str) -> str:
    blocked_path = root / "topics" / "logs" / slug / "blocked.txt"
    if not blocked_path.is_file():
        return ""
    try:
        raw = blocked_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    for line in raw.splitlines():
        stripped = line.strip()
        if stripped:
            return _truncate_reason(stripped)
    return ""


def _read_jsonl_rows(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    rows: list[dict[str, Any]] = []
    for raw in lines:
        if not raw.strip():
            continue
        try:
            item = json.loads(raw)
        except ValueError:
            continue
        if isinstance(item, dict):
            rows.append(item)
    return rows


def _index_activity(
    root: Path,
) -> tuple[dict[str, list[datetime]], dict[tuple[str, str], list[datetime]]]:
    """Index successful step completions and incident decisions from telemetry logs."""
    success_by_slug: dict[str, list[datetime]] = {}
    decisions_by_key: dict[tuple[str, str], list[datetime]] = {}

    for row in _read_jsonl_rows(root / ACTIVITY_FILE):
        slug = str(row.get("slug") or "").strip()
        if not slug:
            continue
        at_dt = _parse_iso(row.get("at"))
        if at_dt is None:
            continue
        event = row.get("event")
        if event == "end" and row.get("ok") is True:
            success_by_slug.setdefault(slug, []).append(at_dt)
        elif event == "incident_decision":
            key = str(row.get("incident_key") or "").strip()
            if key:
                decisions_by_key.setdefault((slug, key), []).append(at_dt)

    for row in _read_jsonl_rows(root / STATION_TELEMETRY_FILE):
        slug = str(row.get("slug") or "").strip()
        if not slug:
            continue
        if row.get("event") != "end" or row.get("ok") is not True:
            continue
        at_dt = _parse_iso(row.get("at"))
        if at_dt is not None:
            success_by_slug.setdefault(slug, []).append(at_dt)

    return success_by_slug, decisions_by_key


def _open_ticket_slugs(root: Path) -> set[str]:
    try:
        return {
            str(ticket.get("slug") or "").strip()
            for ticket in incidents.open_tickets(root)
            if str(ticket.get("slug") or "").strip()
        }
    except _READ_ERRORS:
        slugs: set[str] = set()
        tickets_dir = root / "topics" / "dev-tickets"
        if not tickets_dir.is_dir():
            return slugs
        for path in sorted(tickets_dir.glob("*.yaml")):
            if path.is_symlink():
                continue
            try:
                ticket = incidents.read_ticket(root, path.stem)
            except _READ_ERRORS:
                continue
            if ticket.get("status") == "open":
                slug = str(ticket.get("slug") or "").strip()
                if slug:
                    slugs.add(slug)
        return slugs


def _read_incidents_journal(root: Path, slug: str) -> list[dict[str, Any]]:
    path = root / "topics" / "logs" / slug / "incidents.yaml"
    if not path.is_file():
        return []
    data = read_yaml(path)
    if not isinstance(data, dict) or data.get("version") != 1:
        raise ValueError(f"Lịch sử sự cố không hợp lệ: {path}")
    rows = data.get("incidents")
    if not isinstance(rows, list):
        raise TypeError(f"Danh sách sự cố không hợp lệ: {path}")
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("key"), str):
            raise TypeError(f"Mục sự cố không hợp lệ: {path}")
    return rows


def _detect_spin(
    *,
    slug: str,
    active_revision: str | None,
    manifest_mtime: datetime | None,
    incident_rows: list[dict[str, Any]],
    decisions_by_key: dict[tuple[str, str], list[datetime]],
    current_now: datetime,
) -> tuple[datetime, str, str] | None:
    """Return (since_dt, station, fallback_reason) if any incident key is spinning."""
    window_start = current_now - timedelta(hours=SPIN_HOURS)
    effective_start = window_start
    if manifest_mtime is not None and window_start < manifest_mtime <= current_now:
        effective_start = manifest_mtime

    best: tuple[int, datetime, str, str] | None = None
    for row in incident_rows:
        key = str(row.get("key") or "").strip()
        if not key:
            continue
        inc = row.get("incident") if isinstance(row.get("incident"), dict) else {}
        inc_rev = str(inc.get("revision") or "").strip()
        if active_revision and inc_rev and inc_rev != active_revision:
            continue

        attempts_raw = row.get("attempts")
        attempt_times: list[datetime] = []
        if isinstance(attempts_raw, list):
            for attempt in attempts_raw:
                if not isinstance(attempt, dict):
                    continue
                at_dt = _parse_iso(attempt.get("at"))
                if at_dt is not None and effective_start <= at_dt <= current_now:
                    attempt_times.append(at_dt)

        decision_times = [
            dt
            for dt in decisions_by_key.get((slug, key), ())
            if effective_start <= dt <= current_now
        ]

        count = max(len(attempt_times), len(decision_times))
        if count < SPIN_MIN_COUNT:
            continue

        all_times = attempt_times + decision_times
        since_dt = min(all_times)
        station = str(inc.get("station") or "").strip()
        dec = row.get("decision") if isinstance(row.get("decision"), dict) else {}
        fallback_reason = str(dec.get("reason") or inc.get("code") or "").strip()
        if not fallback_reason:
            fallback_reason = f"Lặp {count} lượt cùng sự cố ({key[:8]}) trong {SPIN_HOURS} giờ"
        if best is None or count > best[0] or (count == best[0] and since_dt < best[1]):
            best = (count, since_dt, station, fallback_reason)

    if best is None:
        return None
    return best[1], best[2], _truncate_reason(best[3])


def _item(
    *,
    slug: str,
    kind: str,
    since: datetime,
    station: str,
    reason: str,
) -> dict[str, str]:
    return {
        "slug": slug,
        "kind": kind,
        "since": since.isoformat(timespec="seconds"),
        "station": station,
        "reason": _truncate_reason(reason),
        "hint": DOCTOR_HINT,
    }


def stalls(root: Path, now: datetime | None = None) -> list[dict[str, str]]:
    """Inspect queued projects (read-only) and return stalled or spinning entries."""
    root = Path(root)
    current_now = _as_utc(now) if now is not None else datetime.now(UTC)

    try:
        entries = load_queue(root)
    except _READ_ERRORS:
        return []

    if not entries:
        return []

    success_by_slug, decisions_by_key = _index_activity(root)
    ticket_slugs = _open_ticket_slugs(root)
    q_path = queue_path(root)
    queue_mtime: datetime | None = None
    if q_path.is_file():
        try:
            queue_mtime = datetime.fromtimestamp(q_path.stat().st_mtime, tz=UTC)
        except OSError:
            queue_mtime = None

    results: list[dict[str, str]] = []
    stall_delta = timedelta(hours=STALL_HOURS)

    for entry in entries:
        slug = entry.slug
        if runner.is_project_paused(root, slug):
            continue

        project_dir = root / "projects" / slug
        manifest_path = project_dir / "project.yaml"
        project: ProjectManifestV2 | None = None
        manifest_mtime: datetime | None = None

        try:
            if manifest_path.is_file():
                project = ProjectManifestV2.model_validate(read_yaml(manifest_path))
                manifest_mtime = datetime.fromtimestamp(manifest_path.stat().st_mtime, tz=UTC)
            incident_rows = _read_incidents_journal(root, slug)
        except _READ_ERRORS as exc:
            results.append(
                _item(
                    slug=slug,
                    kind="khong_doc_duoc",
                    since=current_now,
                    station="",
                    reason=f"Không đọc được dữ liệu dự án: {exc}",
                )
            )
            continue

        if project is not None and project.state in _DONE_STATES:
            continue

        default_station = (
            runner.next_step(project.state) or project.state.value
            if project is not None
            else (runner.next_step(None) or "create")
        )
        blocked_reason = _first_blocked_line(root, slug)

        # 1. Spinning detection: >= 4 decisions/attempts for the same incident key in 6h
        # without project.yaml state change.
        spin = _detect_spin(
            slug=slug,
            active_revision=project.active_revision if project is not None else None,
            manifest_mtime=manifest_mtime,
            incident_rows=incident_rows,
            decisions_by_key=decisions_by_key,
            current_now=current_now,
        )
        if spin is not None:
            since_dt, spin_station, fallback_reason = spin
            results.append(
                _item(
                    slug=slug,
                    kind="quay_vong",
                    since=since_dt,
                    station=spin_station or default_station,
                    reason=blocked_reason or fallback_reason,
                )
            )
            continue

        # 2. Stall detection exclusions: doctor gate, open doctor question, open dev ticket,
        # or future model quota wait.
        if project is not None and factory.gate_for_project(project_dir, project) is not None:
            continue
        try:
            if doctor_questions.open_question(root, slug) is not None:
                continue
        except _READ_ERRORS:
            pass
        if slug in ticket_slugs:
            continue
        quota_until = runner.waiting_until(root, slug)
        if quota_until is not None and _as_utc(quota_until) > current_now:
            continue

        progress_times: list[datetime] = [
            dt for dt in success_by_slug.get(slug, ()) if dt <= current_now
        ]
        if manifest_mtime is not None and manifest_mtime <= current_now:
            progress_times.append(manifest_mtime)
        elif manifest_mtime is None and queue_mtime is not None and queue_mtime <= current_now:
            progress_times.append(queue_mtime)

        if not progress_times:
            continue

        last_progress = max(progress_times)
        if current_now - last_progress > stall_delta:
            results.append(
                _item(
                    slug=slug,
                    kind="dung_yen",
                    since=last_progress,
                    station=default_station,
                    reason=blocked_reason or f"Không có tiến triển hơn {STALL_HOURS} giờ",
                )
            )

    return results
