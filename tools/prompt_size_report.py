"""Report byte sizes of logged agent prompts (*-agy-prompt.md) by step, role, and heading."""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

_STEP_RE = re.compile(r"^#?\s*Bước:\s*.*?\(`([^`]+)`\)", re.MULTILINE)
_STEP_ALT_RE = re.compile(r"^#?\s*Bước:\s*`?([a-z0-9_]+)`?", re.MULTILINE)
_ROLE_RE = re.compile(r"^##\s+Skill của vai:\s*(.+?)\s*$", re.MULTILINE)
_HEADING_RE = re.compile(r"^(#{2,3})\s+(.+?)\s*$")
_TS_RE = re.compile(r"^(\d{8}T\d{6})\d*-agy-prompt\.md$")


@dataclass
class PromptMeasurement:
    path: Path
    slug: str
    step: str
    role: str
    total_bytes: int
    h2_bytes: dict[str, int] = field(default_factory=dict)
    h3_bytes: dict[str, int] = field(default_factory=dict)
    timestamp: datetime | None = None


def _parse_timestamp(path: Path) -> datetime | None:
    match = _TS_RE.match(path.name)
    if not match:
        return None
    try:
        return datetime.strptime(match.group(1), "%Y%m%dT%H%M%S").replace(tzinfo=UTC)
    except ValueError:
        return None


def _extract_step(text: str) -> str:
    match = _STEP_RE.search(text)
    if match:
        return match.group(1).strip()
    match = _STEP_ALT_RE.search(text)
    if match:
        return match.group(1).strip()
    first_line = text.splitlines()[0] if text.splitlines() else ""
    if "Team Lead / Điều phối viên trưởng" in first_line:
        return "chat"
    if "Hội chẩn" in text or "case_conference" in text:
        return "case_conference"
    if "repair" in first_line.lower() or "chẩn đoán" in first_line.lower():
        return "repair"
    return "unknown"


def _extract_role(text: str) -> str:
    match = _ROLE_RE.search(text)
    if match:
        return match.group(1).strip()
    return "unknown"


def measure_prompt_text(
    text: str,
    *,
    path: Path | None = None,
    slug: str = "",
    step: str | None = None,
    role: str | None = None,
) -> PromptMeasurement:
    total_bytes = len(text.encode("utf-8"))
    detected_step = step or _extract_step(text)
    detected_role = role or _extract_role(text)

    h2_sections: dict[str, int] = defaultdict(int)
    h3_sections: dict[str, int] = defaultdict(int)

    current_h2 = "(preamble)"
    current_h3: str | None = None

    for line in text.splitlines(keepends=True):
        line_bytes = len(line.encode("utf-8"))
        heading = _HEADING_RE.match(line.rstrip("\r\n"))
        if heading:
            level, title = heading.group(1), heading.group(2).strip()
            if level == "##":
                current_h2 = f"## {title}"
                current_h3 = None
                h2_sections[current_h2] += line_bytes
                continue
            if level == "###":
                current_h3 = f"### {title}"
                h2_sections[current_h2] += line_bytes
                h3_sections[current_h3] += line_bytes
                continue
        h2_sections[current_h2] += line_bytes
        if current_h3 is not None:
            h3_sections[current_h3] += line_bytes

    return PromptMeasurement(
        path=path or Path("<memory>"),
        slug=slug or (path.parent.name if path else ""),
        step=detected_step,
        role=detected_role,
        total_bytes=total_bytes,
        h2_bytes=dict(h2_sections),
        h3_bytes=dict(h3_sections),
        timestamp=_parse_timestamp(path) if path else None,
    )


def measure_prompt_file(path: Path) -> PromptMeasurement:
    text = path.read_text(encoding="utf-8", errors="replace")
    return measure_prompt_text(text, path=path, slug=path.parent.name)


def collect_measurements(logs_dir: Path, *, since_hours: float | None = None) -> list[PromptMeasurement]:
    if not logs_dir.is_dir():
        return []
    files = sorted(logs_dir.rglob("*-agy-prompt.md"))
    measurements = [measure_prompt_file(path) for path in files]
    if since_hours is not None:
        dated = [m.timestamp for m in measurements if m.timestamp is not None]
        anchor = max(dated) if dated else datetime.now(UTC)
        cutoff = anchor - timedelta(hours=since_hours)
        measurements = [
            m for m in measurements
            if (m.timestamp is not None and m.timestamp >= cutoff)
        ]
    return measurements


def summarize_measurements(measurements: list[PromptMeasurement]) -> dict:
    if not measurements:
        return {"count": 0, "avg_kb": 0.0, "max_kb": 0.0, "min_kb": 0.0, "by_step": {}, "by_step_role": {}}

    sizes = [m.total_bytes for m in measurements]

    def _agg(items: list[PromptMeasurement]) -> dict:
        item_sizes = [m.total_bytes for m in items]
        h2_totals: dict[str, list[int]] = defaultdict(list)
        h3_totals: dict[str, list[int]] = defaultdict(list)
        for m in items:
            for key, val in m.h2_bytes.items():
                h2_totals[key].append(val)
            for key, val in m.h3_bytes.items():
                h3_totals[key].append(val)
        n = len(items)
        h2_summary = {
            k: {
                "count": len(vals),
                "avg_kb": round(sum(vals) / n / 1024, 2),
                "max_kb": round(max(vals) / 1024, 2),
            }
            for k, vals in sorted(h2_totals.items(), key=lambda kv: -sum(kv[1]))
        }
        h3_summary = {
            k: {
                "count": len(vals),
                "avg_kb": round(sum(vals) / n / 1024, 2),
                "max_kb": round(max(vals) / 1024, 2),
            }
            for k, vals in sorted(h3_totals.items(), key=lambda kv: -sum(kv[1]))[:10]
        }
        return {
            "count": n,
            "avg_kb": round(sum(item_sizes) / n / 1024, 2),
            "max_kb": round(max(item_sizes) / 1024, 2),
            "min_kb": round(min(item_sizes) / 1024, 2),
            "h2_sections": h2_summary,
            "h3_sections": h3_summary,
        }

    by_step_groups: dict[str, list[PromptMeasurement]] = defaultdict(list)
    by_step_role_groups: dict[str, list[PromptMeasurement]] = defaultdict(list)
    for m in measurements:
        by_step_groups[m.step].append(m)
        by_step_role_groups[f"{m.step} | {m.role}"].append(m)

    return {
        "count": len(measurements),
        "avg_kb": round(sum(sizes) / len(sizes) / 1024, 2),
        "max_kb": round(max(sizes) / 1024, 2),
        "min_kb": round(min(sizes) / 1024, 2),
        "by_step": {
            k: _agg(v)
            for k, v in sorted(by_step_groups.items(), key=lambda kv: -sum(m.total_bytes for m in kv[1]))
        },
        "by_step_role": {
            k: _agg(v)
            for k, v in sorted(by_step_role_groups.items(), key=lambda kv: -sum(m.total_bytes for m in kv[1]))
        },
        "largest": [
            {
                "path": str(m.path),
                "step": m.step,
                "role": m.role,
                "kb": round(m.total_bytes / 1024, 2),
            }
            for m in sorted(measurements, key=lambda item: -item.total_bytes)[:10]
        ],
    }


def format_report(summary: dict, *, include_roles: bool = True) -> str:
    lines = [
        (
            f"Total prompts: {summary['count']} | avg={summary['avg_kb']:.2f} KB | "
            f"max={summary['max_kb']:.2f} KB | min={summary['min_kb']:.2f} KB"
        ),
        "",
        "=== By Step ===",
    ]
    for step, info in summary["by_step"].items():
        lines.append(
            f"- {step}: n={info['count']}, avg={info['avg_kb']:.2f} KB, "
            f"max={info['max_kb']:.2f} KB, min={info['min_kb']:.2f} KB"
        )
        for h2, sec in list(info["h2_sections"].items())[:8]:
            lines.append(f"    {h2}: avg={sec['avg_kb']:.2f} KB, max={sec['max_kb']:.2f} KB (n={sec['count']})")
        if info["h3_sections"]:
            top_h3 = list(info["h3_sections"].items())[:5]
            h3_str = ", ".join(f"{k}={v['avg_kb']:.2f}KB" for k, v in top_h3)
            lines.append(f"    top ###: {h3_str}")
    if include_roles:
        lines.append("")
        lines.append("=== By Step & Role ===")
        for key, info in summary["by_step_role"].items():
            lines.append(
                f"- {key}: n={info['count']}, avg={info['avg_kb']:.2f} KB, max={info['max_kb']:.2f} KB"
            )
    if summary.get("largest"):
        lines.append("")
        lines.append("=== Largest Prompts ===")
        for item in summary["largest"][:5]:
            lines.append(f"- {item['kb']:.2f} KB | {item['step']} | {item['role']} | {item['path']}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Measure prompt sizes in topics/logs/*/*-agy-prompt.md")
    parser.add_argument(
        "--logs-dir",
        type=Path,
        default=Path("topics/logs"),
        help="Directory containing topic log folders (default: topics/logs)",
    )
    parser.add_argument(
        "--hours",
        type=float,
        default=None,
        help="Filter prompts within the last N hours from latest logged prompt",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit JSON output",
    )
    args = parser.parse_args(argv)
    measurements = collect_measurements(args.logs_dir, since_hours=args.hours)
    summary = summarize_measurements(measurements)
    if args.as_json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(format_report(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
