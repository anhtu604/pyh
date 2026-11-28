"""Read-only historical incident replay against ``healthvideo.workflows.incidents.decide``.

Copies ``topics/logs/*/doctor-questions-history.yaml`` and ``leader-repair.yaml``
from ``--root`` into a temporary directory, reconstructs legacy ``Incident`` records
with ``normalize_legacy_reason`` (``input_hash=""`` when not recorded), and replays
them through ``decide()`` + ``record_attempt()`` without writing to ``--root``.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import tempfile
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import yaml

from healthvideo.workflows import incidents, playbook
from healthvideo.workflows.production_retry import legacy_render_target

CLINICAL_KINDS = frozenset({"pronunciation", "tts_qa", "stuck_issue", "medical_gate", "video_gate"})
CLINICAL_STATIONS = frozenset({"09", "12", "medical_gate", "video_gate"})
_STATION_OUTPUTS: dict[str, set[str]] = {
    "storyboard_design": {"storyboard/storyboard.yaml", "assets/asset-manifest.yaml"},
    "research": {"evidence/expert-brief.md"},
}
_RELATIVE_ARTIFACT_RE = re.compile(
    r"\b(?:assets|posts|storyboard|script|reviews|evidence)/[\w./-]+\.(?:yaml|md|json)\b"
)


@dataclass(frozen=True)
class ReplayedQuestion:
    slug: str
    question_id: str
    created_at: str
    station: str
    kind: str
    is_clinical: bool
    incident_code: str
    incident_klass: str
    action: str
    owner_role: str | None
    missing: tuple[str, ...]
    reason: str


def _parse_revision(location: str, fallback: str = "") -> str:
    match = re.search(r"\brev\s+(\d+)\b", location)
    return match.group(1) if match else fallback


def _is_clinical_question(station: str, kind: str) -> bool:
    return kind in CLINICAL_KINDS or station in CLINICAL_STATIONS


def _extract_missing_inputs(summary: str, station: str) -> tuple[str, ...]:
    if "requires a current medical approval" in summary:
        return ("reviews/medical-approval.yaml",)
    if not re.search(r"thiếu|missing|chưa có", summary, re.IGNORECASE):
        return ()
    own_outputs = _STATION_OUTPUTS.get(station, set())
    found = _RELATIVE_ARTIFACT_RE.findall(summary)
    return tuple(dict.fromkeys(p for p in found if p not in own_outputs and ".." not in Path(p).parts))


def _build_incident(
    entry: dict[str, Any],
    *,
    default_revision: str = "",
) -> tuple[incidents.Incident, tuple[str, ...], str | None, bool]:
    station = str(entry.get("station") or "")
    kind = str(entry.get("kind") or "")
    context = entry.get("context") or []
    first_ctx = context[0] if context and isinstance(context[0], dict) else {}
    summary = str(first_ctx.get("summary") or entry.get("question") or "")
    location = str(first_ctx.get("location") or "")
    revision = _parse_revision(location, fallback=default_revision)
    clinical = _is_clinical_question(station, kind)

    if clinical:
        norm = incidents.normalize_legacy_reason(summary)
        code = f"{kind}:{norm}" if norm else kind
        incident = incidents.Incident(
            revision=revision,
            station=station or "clinical",
            code=code,
            target=incidents.Target(),
            input_hash="",
            klass="doctor_decision",
            message=summary,
        )
        return incident, (), None, True

    step_match = (
        re.search(r"agent không làm đổi trạng thái \(([a-z_]+)", summary, re.IGNORECASE)
        or re.search(r"^bước\s+([a-z_]+)", summary.strip(), re.IGNORECASE)
    )
    stage = playbook.review_budget_stage_from_detail(summary)
    mapped_station = {
        "script": "script_review",
        "product": "product_review",
        "visual": "visual_review",
    }.get(stage, step_match.group(1) if step_match else "repair")

    reason = playbook.normalize_incident_reason(summary)
    error: Exception = (
        ValueError(reason) if re.search(r"\bValueError:", summary) else RuntimeError(reason)
    )
    classified = incidents.classify_exception(error, revision=revision, station=mapped_station)
    code = f"legacy:{incidents.normalize_legacy_reason(reason)}"
    target = legacy_render_target(reason) or incidents.Target()
    klass = classified.klass
    role: str | None = None

    if target.file:
        mapped_station = "produce"
        klass = "deterministic_data"
        if "dựng lại sau sửa lỗi" in summary or "revise_production" in summary:
            role = "editor"

    missing = _extract_missing_inputs(summary, mapped_station)
    incident = incidents.Incident(
        revision=revision,
        station=mapped_station,
        code=code,
        target=target,
        input_hash="",
        klass=klass,
        message=summary,
    )
    return incident, missing, role, False


def _copy_logs_readonly(source_root: Path, temp_root: Path) -> tuple[list[str], int]:
    """Copy only history & leader-repair YAML files into ``temp_root``."""
    src_logs = source_root / "topics" / "logs"
    if not src_logs.is_dir():
        return [], 0
    slugs: list[str] = []
    leader_repair_count = 0
    for slug_dir in sorted(src_logs.iterdir()):
        if not slug_dir.is_dir():
            continue
        qh = slug_dir / "doctor-questions-history.yaml"
        lr = slug_dir / "leader-repair.yaml"
        if not qh.is_file() and not lr.is_file():
            continue
        dst_dir = temp_root / "topics" / "logs" / slug_dir.name
        dst_dir.mkdir(parents=True, exist_ok=True)
        if qh.is_file():
            shutil.copy2(qh, dst_dir / qh.name)
            slugs.append(slug_dir.name)
        if lr.is_file():
            shutil.copy2(lr, dst_dir / lr.name)
            leader_repair_count += 1
    return slugs, leader_repair_count


def _read_yaml_dict(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    return loaded if isinstance(loaded, dict) else {}


def replay_incidents(source_root: Path, *, since: str = "2026-11-20") -> dict[str, Any]:
    """Replay historical doctor questions in an isolated temporary workspace."""
    with tempfile.TemporaryDirectory(prefix="pyh-replay-") as tmp_dir:
        tmp_root = Path(tmp_dir)
        slugs, leader_repair_files = _copy_logs_readonly(source_root, tmp_root)

        replayed: list[ReplayedQuestion] = []
        leader_repair_revisions: dict[str, str] = {}

        for slug in slugs:
            lr_data = _read_yaml_dict(tmp_root / "topics" / "logs" / slug / "leader-repair.yaml")
            default_rev = str(lr_data.get("revision") or "")
            leader_repair_revisions[slug] = default_rev

            qh_data = _read_yaml_dict(
                tmp_root / "topics" / "logs" / slug / "doctor-questions-history.yaml"
            )
            entries = [
                row
                for row in (qh_data.get("entries") or [])
                if isinstance(row, dict) and str(row.get("created_at") or "") >= since
            ]
            entries.sort(key=lambda row: str(row.get("created_at") or ""))

            for entry in entries:
                incident, missing, role, is_clinical = _build_incident(
                    entry, default_revision=default_rev
                )
                decision = incidents.decide(
                    tmp_root,
                    slug,
                    incident,
                    role=role,
                    missing_inputs=missing,
                )
                if not is_clinical and decision.action in {"run", "retry_after"}:
                    incidents.record_attempt(tmp_root, slug, incident, "failed")

                replayed.append(
                    ReplayedQuestion(
                        slug=slug,
                        question_id=str(entry.get("id") or ""),
                        created_at=str(entry.get("created_at") or ""),
                        station=str(entry.get("station") or ""),
                        kind=str(entry.get("kind") or ""),
                        is_clinical=is_clinical,
                        incident_code=incident.code,
                        incident_klass=incident.klass,
                        action=decision.action,
                        owner_role=decision.owner_role,
                        missing=decision.missing,
                        reason=decision.reason,
                    )
                )

    action_counts = Counter(item.action for item in replayed)
    clinical_items = [item for item in replayed if item.is_clinical]
    falsely_blocked = [item for item in clinical_items if item.action != "ask_doctor"]
    by_clinical_kind = Counter(f"{item.station}/{item.kind}" for item in clinical_items)
    by_slug = Counter(item.slug for item in replayed)

    all_actions = (
        "ask_doctor",
        "skip_no_change",
        "route_to_owner",
        "wait_dependency",
        "ticket",
        "retry_after",
        "run",
    )
    return {
        "root": str(source_root),
        "since": since,
        "slugs_replayed": len(slugs),
        "leader_repair_files_loaded": leader_repair_files,
        "total_questions": len(replayed),
        "clinical_questions_total": len(clinical_items),
        "clinical_by_kind": dict(sorted(by_clinical_kind.items())),
        "clinical_falsely_blocked_count": len(falsely_blocked),
        "clinical_falsely_blocked": [asdict(item) for item in falsely_blocked],
        "action_counts": {action: action_counts.get(action, 0) for action in all_actions},
        "by_slug": dict(sorted(by_slug.items())),
        "ask_doctor_items": [asdict(item) for item in replayed if item.action == "ask_doctor"],
    }


def _format_text(summary: dict[str, Any]) -> str:
    counts = summary["action_counts"]
    lines = [
        f"Historical Replay (read-only) — root: {summary['root']} (since {summary['since']})",
        f"Slugs replayed: {summary['slugs_replayed']} | leader-repair.yaml loaded: {summary['leader_repair_files_loaded']}",
        f"Total historical questions replayed: {summary['total_questions']}",
        "",
        "Decision counts (lower bounds for avoided reruns):",
        f"  ask_doctor:      {counts['ask_doctor']}",
        f"  skip_no_change:  {counts['skip_no_change']}",
        f"  route_to_owner:  {counts['route_to_owner']}",
        f"  wait_dependency: {counts['wait_dependency']}",
        f"  ticket:          {counts['ticket']}",
        f"  retry_after:     {counts['retry_after']}",
        f"  run:             {counts['run']}",
        "",
        f"Known clinical questions: {summary['clinical_questions_total']} ({summary['clinical_by_kind']})",
        f"Clinical questions falsely blocked: {summary['clinical_falsely_blocked_count']}",
    ]
    if summary["clinical_falsely_blocked"]:
        for item in summary["clinical_falsely_blocked"]:
            lines.append(
                f"  BLOCKED: {item['slug']} {item['question_id']} "
                f"({item['station']}/{item['kind']}) -> {item['action']} ({item['reason']})"
            )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    default_root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(
        description="Read-only historical incident replay against incidents.decide()."
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=default_root,
        help="Repository root containing topics/logs/ (strictly read-only).",
    )
    parser.add_argument(
        "--since",
        default="2026-11-20",
        help="ISO date prefix lower bound for created_at (default: 2026-11-20).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit machine-readable JSON output.",
    )
    args = parser.parse_args(argv)
    summary = replay_incidents(args.root.resolve(), since=args.since)
    if args.as_json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(_format_text(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
