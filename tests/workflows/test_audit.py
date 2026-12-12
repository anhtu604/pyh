"""Tests for 3D.24 invariant audit, shadow dry-run, recurrence clustering, dev-loop hooks, UI, and 2D anatomy checks."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from http.client import HTTPConnection
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from healthvideo.cli import app
from healthvideo.domain.quality_standards import (
    anatomy_topic_mismatch_findings,
    scene_anatomy_topic_findings,
    validate_r5_contract,
)
from healthvideo.domain.script import Script
from healthvideo.domain.storyboard import Storyboard
from healthvideo.render.quality import measure_r5_quality
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.workflows import (
    audit,
    chat,
    dashboard,
    decision,
    dev_loop,
    holds,
    incidents,
    runner,
)

NOW = datetime(2026, 12, 6, 10, 0, 0, tzinfo=UTC)


def _seed_active_project(
    root: Path,
    slug: str = "demo-proj",
    *,
    revision: str = "001",
    state: str = "production_in_progress",
) -> Path:
    project_dir = root / "projects" / slug
    (project_dir / "revisions" / revision / "script").mkdir(parents=True, exist_ok=True)
    write_yaml_atomic(
        project_dir / "project.yaml",
        {
            "schema_version": "2.0",
            "slug": slug,
            "language": "vi",
            "content_profile": "explain_first_v1",
            "state": state,
            "active_revision": revision,
        },
    )
    (root / "topics/logs" / slug).mkdir(parents=True, exist_ok=True)
    return project_dir


def _snapshot_tree(root: Path) -> dict[str, tuple[int, str]]:
    snap: dict[str, tuple[int, str]] = {}
    for folder in ("projects", "topics"):
        base = root / folder
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if path.is_file() and not path.is_symlink():
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
                snap[path.relative_to(root).as_posix()] = (path.stat().st_mtime_ns, digest)
    return snap


def _write_question(
    root: Path,
    slug: str,
    *,
    qid: str = "dq-111122223333",
    station: str = "07",
    kind: str = "medical_content",
    options: list[dict[str, Any]] | None = None,
    created_at: str = "2026-12-06T08:00:00+00:00",
    incident_key: str = "",
) -> Path:
    path = root / "topics/logs" / slug / "doctor-question.yaml"
    write_yaml_atomic(
        path,
        {
            "id": qid,
            "station": station,
            "kind": kind,
            "revision": "001",
            "question": "Câu hỏi kiểm tra?",
            "context": [],
            "options": options
            if options is not None
            else [
                {"id": "reopen_for_writer", "action": "revise_script", "label": "Sửa kịch bản"},
                {"id": "reopen_for_evidence", "action": "reassess_evidence", "label": "Rà bằng chứng"},
            ],
            "allow_free_text": False,
            "incident_key": incident_key or ("q" * 64),
            "created_at": created_at,
            "status": "open",
            "answer": None,
        },
    )
    return path


# ---------------------------------------------------------------------------
# 1. Invariant fixtures: 1 detection test + 1 clean test per violation type
# ---------------------------------------------------------------------------


def test_audit_detects_disallowed_question_kind_and_accepts_whitelisted(tmp_path: Path) -> None:
    _seed_active_project(tmp_path, "proj-q-bad")
    _write_question(
        tmp_path,
        "proj-q-bad",
        kind="stuck_issue",
        options=[
            {"id": "opt_a", "label": "Phương án A"},
            {"id": "opt_b", "label": "Phương án B"},
        ],
    )
    bad = audit.audit_root(tmp_path, now=NOW)
    assert any(v.code == audit.CODE_QUESTION_DISALLOWED and v.slug == "proj-q-bad" for v in bad.violations)

    clean_root = tmp_path / "clean"
    _seed_active_project(clean_root, "proj-q-ok")
    _write_question(clean_root, "proj-q-ok", kind="medical_content")
    ok_rep = audit.audit_root(clean_root, now=NOW)
    assert ok_rep.ok, ok_rep.violations


def test_audit_detects_insufficient_question_options_and_accepts_two_actionable(tmp_path: Path) -> None:
    _seed_active_project(tmp_path, "proj-opt-bad")
    _write_question(
        tmp_path,
        "proj-opt-bad",
        kind="medical_content",
        options=[
            {"id": "reopen_for_writer", "action": "revise_script", "label": "Sửa kịch bản"},
            {"id": "pause_project", "label": "Tạm dừng dự án"},
        ],
    )
    bad = audit.audit_root(tmp_path, now=NOW)
    assert any(v.code == audit.CODE_QUESTION_OPTIONS and v.slug == "proj-opt-bad" for v in bad.violations)

    clean_root = tmp_path / "clean"
    _seed_active_project(clean_root, "proj-opt-ok")
    _write_question(
        clean_root,
        "proj-opt-ok",
        station="09",
        kind="pronunciation",
        options=[
            {"id": "spelling", "label": "Đánh vần"},
            {"id": "joined", "label": "Đọc liền"},
        ],
    )
    ok_rep = audit.audit_root(clean_root, now=NOW)
    assert ok_rep.ok, ok_rep.violations


def test_audit_detects_no_runnable_step_and_accepts_owned_action(tmp_path: Path) -> None:
    # Malformed awaiting_medical_review without required script/review artifact triggers decision.no_exit
    _seed_active_project(tmp_path, "proj-stalled", state="awaiting_medical_review")
    bad = audit.audit_root(tmp_path, now=NOW)
    assert any(v.code == audit.CODE_NO_RUNNABLE_STEP and v.slug == "proj-stalled" for v in bad.violations)

    clean_root = tmp_path / "clean"
    _seed_active_project(clean_root, "proj-owned", state="production_in_progress")
    # Open dev ticket provides concrete owner='dev' and exit=ticket_id
    inc = incidents.Incident("001", "produce", "r5.presentation", incidents.Target(), "h1", "code_defect")
    incidents.open_ticket(clean_root, "proj-owned", inc, cause="Đang xử lý")
    ok_rep = audit.audit_root(clean_root, now=NOW)
    assert not any(v.code == audit.CODE_NO_RUNNABLE_STEP for v in ok_rep.violations)


def test_audit_detects_l1_consumed_release_and_accepts_dispatched_release(tmp_path: Path) -> None:
    _seed_active_project(tmp_path, "proj-l1")
    inc = incidents.Incident("001", "produce", "r5.presentation", incidents.Target(), "h1", "code_defect")
    t_path = incidents.open_ticket(tmp_path, "proj-l1", inc, cause="Lỗi render")
    incidents.close_ticket(tmp_path, t_path.stem, commit="abc1234")

    # Simulate pre-3D.21 bug: used_at stamped WITHOUT dispatched_at and NO attempt >= used_at
    hp = holds.path_for(tmp_path, "proj-l1")
    with holds.edit(hp) as ledger:
        for row in ledger["journal"]["incidents"]:
            if row["key"] == inc.key():
                row["releases"][0]["used_at"] = "2026-12-06T09:00:00+00:00"
                row["releases"][0].pop("dispatched_at", None)

    bad = audit.audit_root(tmp_path, now=NOW)
    assert any(v.code == audit.CODE_L1_RELEASE_CONSUMED and v.slug == "proj-l1" for v in bad.violations)

    # Clean case: step actually dispatched/ran after used_at (dispatched_at present)
    with holds.edit(hp) as ledger:
        for row in ledger["journal"]["incidents"]:
            if row["key"] == inc.key():
                row["releases"][0]["dispatched_at"] = "2026-12-06T09:01:00+00:00"
                row["attempts"].append({"at": "2026-12-06T09:01:00+00:00", "outcome": "submitted"})

    ok_rep = audit.audit_root(tmp_path, now=NOW)
    assert not any(v.code == audit.CODE_L1_RELEASE_CONSUMED for v in ok_rep.violations)


def test_audit_detects_reopened_fault_twice_after_commit_and_accepts_single_fix(tmp_path: Path) -> None:
    _seed_active_project(tmp_path, "proj-reopen")
    t1 = tmp_path / "topics/dev-tickets/proj-reopen-01.yaml"
    write_yaml_atomic(
        t1,
        {
            "incident_key": "1" * 64,
            "slug": "proj-reopen",
            "revision": "001",
            "station": "produce",
            "code": "r5.presentation",
            "target": {"file": "storyboard/storyboard.yaml"},
            "input_hash": "ih1",
            "klass": "code_defect",
            "cause": "Lỗi 1",
            "status": "fixed",
            "opened_at": "2026-12-04T10:00:00+00:00",
            "fixed_at": "2026-12-04T11:00:00+00:00",
            "fixed_by": "1111111",
            "previous_fixes": [
                {
                    "status": "fixed",
                    "opened_at": "2026-12-03T10:00:00+00:00",
                    "fixed_at": "2026-12-03T11:00:00+00:00",
                    "fixed_by": "0000000",
                    "cause": "Lỗi 0",
                }
            ],
        },
    )
    t2 = tmp_path / "topics/dev-tickets/proj-reopen-02.yaml"
    write_yaml_atomic(
        t2,
        {
            "incident_key": "2" * 64,
            "slug": "proj-reopen",
            "revision": "001",
            "station": "produce",
            "code": "r5.presentation",
            "target": {"file": "storyboard/storyboard.yaml"},
            "input_hash": "ih2",
            "klass": "code_defect",
            "cause": "Lỗi 2",
            "status": "open",
            "opened_at": "2026-12-05T10:00:00+00:00",
            "fixed_at": None,
            "fixed_by": None,
            "previous_fixes": [],
        },
    )
    bad = audit.audit_root(tmp_path, now=NOW)
    assert any(v.code == audit.CODE_TICKET_REOPENED and v.slug == "proj-reopen" for v in bad.violations)

    # Clean case: only 1 ticket fixed once with commit
    clean_root = tmp_path / "clean"
    _seed_active_project(clean_root, "proj-reopen-ok")
    write_yaml_atomic(
        clean_root / "topics/dev-tickets/proj-reopen-ok-01.yaml",
        {
            "incident_key": "3" * 64,
            "slug": "proj-reopen-ok",
            "revision": "001",
            "station": "produce",
            "code": "r5.presentation",
            "target": {"file": "storyboard/storyboard.yaml"},
            "input_hash": "ih3",
            "klass": "code_defect",
            "cause": "Lỗi một lần",
            "status": "fixed",
            "opened_at": "2026-12-05T10:00:00+00:00",
            "fixed_at": "2026-12-05T11:00:00+00:00",
            "fixed_by": "abc1234",
            "previous_fixes": [],
        },
    )
    ok_rep = audit.audit_root(clean_root, now=NOW)
    assert not any(v.code == audit.CODE_TICKET_REOPENED for v in ok_rep.violations)


def test_audit_detects_repeated_error_24h_and_ignores_old_or_below_threshold(tmp_path: Path) -> None:
    _seed_active_project(tmp_path, "proj-repeat")
    hp = holds.path_for(tmp_path, "proj-repeat")
    inc = incidents.Incident("001", "produce", "unclassified.FileNotFoundError", incidents.Target(), "h", "code_defect", "Thiếu file")
    with holds.edit(hp) as ledger:
        ledger["journal"] = {
            "version": 1,
            "incidents": [
                {
                    "key": inc.key(),
                    "incident": {
                        "revision": "001",
                        "station": "produce",
                        "code": "unclassified.FileNotFoundError",
                        "target": {"file": None, "scene": None, "shot": None, "clip": None, "field": None},
                        "input_hash": "h",
                        "klass": "code_defect",
                        "message": "Thiếu file",
                        "evidence": [],
                    },
                    "attempts": [
                        {"at": (NOW - timedelta(hours=3)).isoformat(), "outcome": "failed", "message": "Thiếu file"},
                        {"at": (NOW - timedelta(hours=2)).isoformat(), "outcome": "failed", "message": "Thiếu file"},
                        {"at": (NOW - timedelta(hours=1)).isoformat(), "outcome": "failed", "message": "Thiếu file"},
                    ],
                    "releases": [],
                    "decision": None,
                }
            ],
        }
    bad = audit.audit_root(tmp_path, now=NOW, repeat_threshold=3)
    assert any(v.code == audit.CODE_REPEATED_ERROR_24H and v.slug == "proj-repeat" for v in bad.violations)

    # Clean: attempts older than 24h are ignored
    with holds.edit(hp) as ledger:
        ledger["journal"]["incidents"][0]["attempts"] = [
            {"at": (NOW - timedelta(hours=30)).isoformat(), "outcome": "failed"},
            {"at": (NOW - timedelta(hours=28)).isoformat(), "outcome": "failed"},
            {"at": (NOW - timedelta(hours=2)).isoformat(), "outcome": "failed"},
        ]
    ok_rep = audit.audit_root(tmp_path, now=NOW, repeat_threshold=3)
    assert not any(v.code == audit.CODE_REPEATED_ERROR_24H for v in ok_rep.violations)


def test_audit_detects_hold_without_exit_and_accepts_valid_hold(tmp_path: Path) -> None:
    _seed_active_project(tmp_path, "proj-hold")
    hp = holds.path_for(tmp_path, "proj-hold")
    holds.set_section(hp, "repair", {"revision": "001", "phase": "cooldown", "retry_after": "2026-12-06T12:00:00"})  # naive!

    bad = audit.audit_root(tmp_path, now=NOW)
    assert any(v.code == audit.CODE_HOLD_WITHOUT_EXIT and v.slug == "proj-hold" for v in bad.violations)

    holds.set_section(hp, "repair", {"revision": "001", "phase": "cooldown", "retry_after": "2026-12-06T12:00:00+00:00"})
    ok_rep = audit.audit_root(tmp_path, now=NOW)
    assert not any(v.code == audit.CODE_HOLD_WITHOUT_EXIT for v in ok_rep.violations)


# ---------------------------------------------------------------------------
# 2. Read-only guarantee & Shadow dry-run
# ---------------------------------------------------------------------------


def test_audit_root_is_strictly_read_only(tmp_path: Path) -> None:
    _seed_active_project(tmp_path, "proj-ro")
    _write_question(tmp_path, "proj-ro", kind="stuck_issue")
    before = _snapshot_tree(tmp_path)

    report = audit.audit_root(tmp_path, now=NOW)
    assert not report.ok
    assert _snapshot_tree(tmp_path) == before


def test_shadow_audit_skips_heavy_media_never_touches_live_data_and_catches_regression(tmp_path: Path) -> None:
    live = tmp_path / "live"
    wt = tmp_path / "wt"
    _seed_active_project(live, "proj-shadow", state="production_in_progress")
    inc = incidents.Incident("001", "produce", "r5.presentation", incidents.Target(), "h", "code_defect")
    incidents.open_ticket(live, "proj-shadow", inc, cause="Phiếu mở")
    # Heavy media files that must be skipped during shadow copy
    renders = live / "projects/proj-shadow/revisions/001/renders"
    renders.mkdir(parents=True, exist_ok=True)
    (renders / "video.mp4").write_bytes(b"mp4-binary")
    audio = live / "projects/proj-shadow/revisions/001/audio"
    audio.mkdir(parents=True, exist_ok=True)
    (audio / "L01.wav").write_bytes(b"wav-binary")
    cache = live / "projects/proj-shadow/cache"
    cache.mkdir(parents=True, exist_ok=True)
    (cache / "big.json").write_text("{}", encoding="utf-8")

    # Minimal repo package + profiles/anatomy library in live (clean) and wt (injects regression)
    repo_root = Path(__file__).resolve().parents[2]
    for target_root in (live, wt):
        shutil.copytree(
            repo_root / "src/healthvideo",
            target_root / "src/healthvideo",
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
        shutil.copytree(repo_root / "profiles", target_root / "profiles")
        anat_lib = target_root / "video/src/anatomy/library.json"
        anat_lib.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(repo_root / "video/src/anatomy/library.json", anat_lib)

    before = _snapshot_tree(live)

    clean_res = audit.run_shadow_audit(live, wt, now=NOW)
    assert clean_res.ok, clean_res.new_violations
    assert clean_res.master_report.ok, clean_res.master_report.violations
    assert clean_res.new_violations == ()
    assert clean_res.skipped_files >= 3
    assert _snapshot_tree(live) == before

    # Inject a regression into wt's decision.py so next_action raises RuntimeError
    wt_decision = wt / "src/healthvideo/workflows/decision.py"
    wt_decision.write_text(
        wt_decision.read_text(encoding="utf-8")
        + "\n_orig_next_action = next_action\ndef next_action(*a, **kw):\n    raise RuntimeError('injected shadow regression')\n",
        encoding="utf-8",
    )

    bad_res = audit.run_shadow_audit(live, wt, now=NOW)
    assert not bad_res.ok
    assert any(v.code == audit.CODE_SHADOW_RUNTIME_ERROR and v.slug == "proj-shadow" for v in bad_res.new_violations)
    assert _snapshot_tree(live) == before


# ---------------------------------------------------------------------------
# 3. Recurrence tracking
# ---------------------------------------------------------------------------


def test_recurrence_clusters_by_class_dedups_incident_key_and_opens_systemic_ticket(tmp_path: Path) -> None:
    _seed_active_project(tmp_path, "proj-a")
    _seed_active_project(tmp_path, "proj-b")

    # Two tickets with same (code, station, klass) within 7 days, plus one old ticket (>7d)
    for idx, (slug, at) in enumerate(
        [
            ("proj-a", (NOW - timedelta(days=1)).isoformat()),
            ("proj-b", (NOW - timedelta(days=2)).isoformat()),
            ("proj-a", (NOW - timedelta(days=10)).isoformat()),
        ]
    ):
        inc_key = f"{idx}" * 64
        write_yaml_atomic(
            tmp_path / f"topics/dev-tickets/{slug}-t{idx}.yaml",
            {
                "incident_key": inc_key,
                "slug": slug,
                "revision": "001",
                "station": "produce",
                "code": "r5.presentation",
                "target": {"file": "storyboard/storyboard.yaml"},
                "input_hash": f"ih-{idx}",
                "klass": "deterministic_data",
                "cause": f"Lỗi R5 lần {idx}",
                "status": "open",
                "opened_at": at,
            },
        )

    # Matching journal incident on proj-a sharing incident_key '0'*64 must NOT double-count
    with holds.edit(holds.path_for(tmp_path, "proj-a")) as ledger:
        ledger["journal"] = {
            "version": 1,
            "incidents": [
                {
                    "key": "0" * 64,
                    "incident": {
                        "revision": "001",
                        "station": "produce",
                        "code": "r5.presentation",
                        "target": {"file": "storyboard/storyboard.yaml"},
                        "input_hash": "ih-0",
                        "klass": "deterministic_data",
                        "message": "Duplicate incident",
                        "evidence": [],
                    },
                    "attempts": [{"at": (NOW - timedelta(days=1)).isoformat(), "outcome": "failed"}],
                    "releases": [],
                    "decision": None,
                }
            ],
        }

    # Doctor questions of same kind across 2 projects -> 1 cluster of count 2
    _write_question(tmp_path, "proj-a", qid="dq-a", station="09", kind="tts_qa", created_at=(NOW - timedelta(hours=6)).isoformat(), incident_key="a" * 64)
    _write_question(tmp_path, "proj-b", qid="dq-b", station="09", kind="tts_qa", created_at=(NOW - timedelta(hours=5)).isoformat(), incident_key="b" * 64)

    rep = audit.collect_recurrence(tmp_path, now=NOW, days=7, min_count=2)
    keys = {(c.code, c.station, c.klass): c.count for c in rep.clusters}
    assert keys[("r5.presentation", "produce", "deterministic_data")] == 2
    assert keys[("tts_qa", "09", "doctor_decision")] == 2

    opened = audit.open_systemic_tickets(tmp_path, rep)
    assert len(opened) == 2
    for path in opened:
        ticket = read_yaml(path)
        assert ticket["slug"] == "system"
        assert ticket["klass"] == "code_defect"
        assert "Phiếu hệ thống" in ticket["cause"]
        assert "Danh sách lần gặp:" in ticket["cause"]

    # Idempotent: calling again opens 0 new tickets
    assert audit.open_systemic_tickets(tmp_path, rep) == []


# ---------------------------------------------------------------------------
# 4. Dev-loop integration (dedicated store, non-blocking runner, brief, shadow)
# ---------------------------------------------------------------------------


def test_dev_loop_brief_contains_four_mandatory_requirements() -> None:
    brief = dev_loop.build_codex_brief(
        {"id": "t1", "slug": "demo", "revision": "001", "station": "produce", "code": "r5.presentation"},
        {"cause": "Sai luật", "brief": "Sửa", "files": ["src/healthvideo/domain/quality_standards.py"]},
    )
    assert "nguyên nhân gốc theo lớp lỗi" in brief
    assert "test tái hiện đúng hình dạng dữ liệu thật" in brief
    assert "vì sao không bắt được sớm hơn" in brief
    assert "luật chung có test canh gác thay cho vá một trạm" in brief


def test_guard_run_dev_loop_audit_never_blocks_runner_or_opens_dev_ticket(tmp_path: Path) -> None:
    # Realistic active project with a runnable state AND two invariant violations:
    # 1) repeated 24h error in journal, 2) closed historical ticket whose release was consumed before run.
    slug = "proj-active-inv"
    _seed_active_project(tmp_path, slug, revision="001", state="production_in_progress")
    write_yaml_atomic(
        tmp_path / "topics/queue.yaml",
        {
            "version": 1,
            "entries": [
                {"slug": slug, "title": "Dự án kiểm tra", "question": "Q?", "added": "2026-12-06"},
            ],
        },
    )
    inc_old = incidents.Incident("001", "storyboard_design", "io.validator_error", incidents.Target(), "old", "code_defect")
    old_t = incidents.open_ticket(tmp_path, slug, inc_old, cause="Lỗi cũ đã đóng")
    incidents.close_ticket(tmp_path, old_t.stem, commit="abc1234")
    hp = holds.path_for(tmp_path, slug)
    inc_rep = incidents.Incident("001", "produce", "unclassified.FileNotFoundError", incidents.Target(), "rep", "code_defect")
    with holds.edit(hp) as ledger:
        for row in ledger["journal"]["incidents"]:
            if row["key"] == inc_old.key():
                row["releases"][0]["used_at"] = (NOW - timedelta(hours=2)).isoformat()
                row["releases"][0].pop("dispatched_at", None)
        ledger["journal"]["incidents"].append(
            {
                "key": inc_rep.key(),
                "incident": {
                    "revision": "001",
                    "station": "produce",
                    "code": "unclassified.FileNotFoundError",
                    "target": {"file": None, "scene": None, "shot": None, "clip": None, "field": None},
                    "input_hash": "rep",
                    "klass": "code_defect",
                    "message": "Thiếu file",
                    "evidence": [],
                },
                "attempts": [
                    {"at": (NOW - timedelta(hours=3)).isoformat(), "outcome": "failed", "message": "Thiếu file"},
                    {"at": (NOW - timedelta(hours=2)).isoformat(), "outcome": "failed", "message": "Thiếu file"},
                    {"at": (NOW - timedelta(hours=1)).isoformat(), "outcome": "failed", "message": "Thiếu file"},
                ],
                "releases": [],
                "decision": None,
            }
        )

    assert runner._has_open_dev_ticket(tmp_path, slug, "001") is False
    tickets_before = incidents.open_tickets(tmp_path)

    report, recorded = audit.run_dev_loop_audit(tmp_path, now=NOW)
    assert len(report.violations) >= 2
    assert len(recorded["newly_opened"]) == len(report.violations)

    # Guard assertions: runner & decision are NOT blocked; no project dev ticket opened.
    assert runner._has_open_dev_ticket(tmp_path, slug, "001") is False
    assert incidents.open_tickets(tmp_path) == tickets_before
    act = decision.next_action(tmp_path, slug, now=NOW)
    assert act.kind != "await_dev"

    store = audit.load_invariants_store(tmp_path)
    assert (tmp_path / audit.INVARIANTS_STORE_FILE).is_file()
    assert len(store["items"]) == len(report.violations)
    assert all(
        item["status"] == "open"
        and item["needs_lead"] is True
        and item["count"] == 1
        and item["first_seen"] == item["last_seen"]
        for item in store["items"].values()
    )

    # Global coordinator chat received 1 summary notice; running dev_loop.run_once again does not duplicate.
    msgs_1 = chat.load(tmp_path, None)
    assert len([m for m in msgs_1 if (m.get("context") or {}).get("source") == "audit"]) == 1

    out2 = dev_loop.run_once(tmp_path, now=lambda: NOW + timedelta(minutes=15))
    assert out2.action == "idle"
    assert runner._has_open_dev_ticket(tmp_path, slug, "001") is False
    assert incidents.open_tickets(tmp_path) == tickets_before
    msgs_2 = chat.load(tmp_path, None)
    assert len([m for m in msgs_2 if (m.get("context") or {}).get("source") == "audit"]) == 1
    status_info = dev_loop.get_status(tmp_path)
    assert status_info["audit_invariants"]["open"] == len(report.violations)
    assert status_info["audit_invariants"]["needs_lead"] == len(report.violations)
    assert "Bất biến đang mở:" in dev_loop.format_status(tmp_path)


def test_invariants_store_deduplicates_on_repeat_and_auto_resolves(tmp_path: Path) -> None:
    slug = "proj-store-life"
    _seed_active_project(tmp_path, slug, revision="001", state="production_in_progress")
    hp = holds.path_for(tmp_path, slug)
    inc = incidents.Incident("001", "produce", "unclassified.FileNotFoundError", incidents.Target(), "h", "code_defect")
    with holds.edit(hp) as ledger:
        ledger["journal"] = {
            "version": 1,
            "incidents": [
                {
                    "key": inc.key(),
                    "incident": {
                        "revision": "001",
                        "station": "produce",
                        "code": "unclassified.FileNotFoundError",
                        "target": {"file": None, "scene": None, "shot": None, "clip": None, "field": None},
                        "input_hash": "h",
                        "klass": "code_defect",
                        "message": "Thiếu file",
                        "evidence": [],
                    },
                    "attempts": [
                        {"at": (NOW - timedelta(hours=3)).isoformat(), "outcome": "failed"},
                        {"at": (NOW - timedelta(hours=2)).isoformat(), "outcome": "failed"},
                        {"at": (NOW - timedelta(hours=1)).isoformat(), "outcome": "failed"},
                    ],
                    "releases": [],
                    "decision": None,
                }
            ],
        }

    # Turn 1: open with count=1
    rep1, rec1 = audit.run_dev_loop_audit(tmp_path, now=NOW)
    assert len(rep1.violations) == 1
    assert len(rec1["newly_opened"]) == 1
    key = rep1.violations[0].key()

    # Turn 2 (+1h): same violation still present -> count=2, single item, no duplicate
    t2 = NOW + timedelta(hours=1)
    rep2, rec2 = audit.run_dev_loop_audit(tmp_path, now=t2)
    assert len(rep2.violations) == 1
    assert rec2["newly_opened"] == []
    assert rec2["reopened"] == []
    store2 = audit.load_invariants_store(tmp_path)
    assert list(store2["items"].keys()) == [key]
    assert store2["items"][key]["count"] == 2
    assert store2["items"][key]["first_seen"] == NOW.isoformat(timespec="seconds")
    assert store2["items"][key]["last_seen"] == t2.isoformat(timespec="seconds")
    assert store2["items"][key]["status"] == "open"

    # Turn 3 (+30h): 24h error window expired -> violation disappears -> auto-resolved
    t3 = NOW + timedelta(hours=30)
    rep3, rec3 = audit.run_dev_loop_audit(tmp_path, now=t3)
    assert rep3.ok
    assert len(rec3["resolved"]) == 1
    store3 = audit.load_invariants_store(tmp_path)
    assert store3["items"][key]["status"] == "resolved"
    assert store3["items"][key]["resolved_at"] == t3.isoformat(timespec="seconds")
    assert store3["items"][key]["needs_lead"] is False
    assert store3["items"][key]["count"] == 2

    snap = audit.load_latest_snapshot(tmp_path)
    assert snap["available"] is True
    assert snap["ok"] is True
    assert snap["violation_count"] == 0
    assert snap["resolved_count"] == 1
    assert snap["needs_lead_count"] == 0


def test_audit_module_never_uses_nonstandard_invariant_klass_or_project_tickets() -> None:
    audit_path = Path(__file__).resolve().parents[2] / "src/healthvideo/workflows/audit.py"
    source = audit_path.read_text(encoding="utf-8")
    assert 'cast(incidents.Klass, "invariant")' not in source
    assert not hasattr(audit, "open_invariant_tickets")


def test_dev_loop_shadow_gate_blocks_merge_on_new_violations(tmp_path: Path) -> None:
    _seed_active_project(tmp_path, "men-gan", state="production_in_progress")
    key = "c" * 64
    write_yaml_atomic(
        tmp_path / "topics/dev-tickets/men-gan-cccccccccccc.yaml",
        {
            "incident_key": key,
            "slug": "men-gan",
            "revision": "001",
            "station": "shorts_plan",
            "code": "shorts.duration",
            "target": {"file": "posts/shorts-plan.yaml"},
            "input_hash": "hash-c",
            "klass": "deterministic_data",
            "cause": "Lỗi thời lượng",
            "code_version": "05fe0fd",
            "status": "open",
            "opened_at": "2026-12-06T08:00:00+00:00",
            "evidence": ["topics/logs/men-gan/diag-c.yaml"],
            "files": ["src/healthvideo/workflows/shorts_plan.py"],
        },
    )
    write_yaml_atomic(
        tmp_path / f"topics/logs/men-gan/diag-{key[:24]}.yaml",
        {
            "action": "repair",
            "klass": "code_defect",
            "cause": "Lỗi thời lượng",
            "brief": "Sửa",
            "files": ["src/healthvideo/workflows/shorts_plan.py"],
        },
    )

    from tests.workflows.test_dev_loop import FakeGitRecorder

    git = FakeGitRecorder(worktree_changed=["src/healthvideo/workflows/shorts_plan.py"])
    fake_shadow_fail = audit.ShadowAuditResult(
        ok=False,
        worktree=str(tmp_path / ".worktrees/auto-cccccccccccc"),
        master_report=audit.AuditReport(NOW.isoformat(), str(tmp_path), 1, ()),
        worktree_report=audit.AuditReport(
            NOW.isoformat(),
            str(tmp_path),
            1,
            (
                audit.Violation(
                    code=audit.CODE_NO_RUNNABLE_STEP,
                    slug="men-gan",
                    revision="001",
                    station="produce",
                    summary="Hồi quy mới",
                    fingerprint="reg-1",
                ),
            ),
        ),
        new_violations=(
            audit.Violation(
                code=audit.CODE_NO_RUNNABLE_STEP,
                slug="men-gan",
                revision="001",
                station="produce",
                summary="Hồi quy mới",
                fingerprint="reg-1",
            ),
        ),
        resolved_violations=(),
        copied_files=1,
        skipped_files=0,
    )
    blocked = dev_loop.run_once(
        tmp_path,
        now=lambda: NOW,
        runner=git,
        codex_runner=lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "ok", ""),
        verify_fn=lambda root, wt, files: (True, "ok"),
        shadow_fn=lambda root, wt: fake_shadow_fail,
    )
    assert blocked.action == "needs_lead"
    assert "Chạy khô" in blocked.reason
    assert not any(argv[:2] == ["git", "merge"] for argv in git.git_argvs())


# ---------------------------------------------------------------------------
# 5. CLI + Dashboard /api/audit + dashboard.html
# ---------------------------------------------------------------------------


def test_cli_audit_commands(tmp_path: Path) -> None:
    runner = CliRunner()
    _seed_active_project(tmp_path, "proj-cli")
    _write_question(tmp_path, "proj-cli", kind="stuck_issue")

    res = runner.invoke(app, ["audit", "--root", str(tmp_path), "--json"])
    assert res.exit_code == 1
    payload = json.loads(res.stdout)
    assert payload["violation_count"] >= 1

    rec_dry = runner.invoke(app, ["audit", "--root", str(tmp_path), "--recurrence", "--dry-run", "--json"])
    assert rec_dry.exit_code == 0
    assert json.loads(rec_dry.stdout)["opened_tickets"] == []

    bad_combo = runner.invoke(app, ["audit", "--root", str(tmp_path), "--shadow", str(tmp_path), "--recurrence"])
    assert bad_combo.exit_code != 0


def test_dashboard_api_audit_and_homepage_tile(tmp_path: Path) -> None:
    import threading

    _seed_active_project(tmp_path, "proj-dash")
    srv = dashboard.DashboardServer(tmp_path, 0, token="tok")
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        port = srv.server_address[1]
        conn = HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/api/audit", headers={"Host": f"127.0.0.1:{port}"})
        resp = conn.getresponse()
        body = json.loads(resp.read().decode("utf-8"))
        assert resp.status == 200
        assert body["available"] is False

        rep = audit.AuditReport(
            checked_at=NOW.isoformat(timespec="seconds"),
            root=str(tmp_path),
            projects_checked=1,
            violations=(
                audit.Violation(
                    code=audit.CODE_QUESTION_DISALLOWED,
                    slug="proj-dash",
                    revision="001",
                    station="07",
                    summary="Câu hỏi cũ",
                    fingerprint="fp-1",
                ),
            ),
        )
        audit.save_latest_snapshot(tmp_path, rep)
        conn.request("GET", "/api/audit", headers={"Host": f"127.0.0.1:{port}"})
        resp2 = conn.getresponse()
        body2 = json.loads(resp2.read().decode("utf-8"))
        assert resp2.status == 200
        assert body2["available"] is True
        assert body2["violation_count"] == 1
        assert body2["needs_lead_count"] == 1
        assert body2["resolved_count"] == 0
        assert body2["violations"][0]["code"] == audit.CODE_QUESTION_DISALLOWED

        # When cleared, store marks resolved and API reports 0 open + 1 resolved
        audit.save_latest_snapshot(
            tmp_path,
            audit.AuditReport(
                checked_at=(NOW + timedelta(hours=1)).isoformat(timespec="seconds"),
                root=str(tmp_path),
                projects_checked=1,
                violations=(),
            ),
        )
        conn.request("GET", "/api/audit", headers={"Host": f"127.0.0.1:{port}"})
        resp3 = conn.getresponse()
        body3 = json.loads(resp3.read().decode("utf-8"))
        assert resp3.status == 200
        assert body3["ok"] is True
        assert body3["violation_count"] == 0
        assert body3["resolved_count"] == 1
        assert body3["needs_lead_count"] == 0

        conn.request("GET", "/", headers={"Host": f"127.0.0.1:{port}"})
        html_resp = conn.getresponse()
        html_text = html_resp.read().decode("utf-8")
        assert "Kiểm bất biến" in html_text
        assert 'id="audit-card"' in html_text
        assert "/api/audit" in html_text
        conn.close()
    finally:
        srv.shutdown()
        srv.server_close()


# ---------------------------------------------------------------------------
# 6. 2D anatomy topic check calibration (PYH-006 S09-S12 + false-positive guard)
# ---------------------------------------------------------------------------


def _r5_scene_board(scene_id: str, narration: str, subject: str, *, visual: str = "anatomy_animation") -> tuple[Storyboard, Script]:
    script = Script(
        title="Test",
        lines=[
            {"id": "L1", "text": narration},
            {"id": "L2", "text": "Giải thích thêm."},
            {"id": "L3", "text": "Kết luận."},
        ],
    )
    board = Storyboard(
        title="Test",
        quality_profile="r5_v1",
        r5_contract={
            "questions": [
                {"id": "Q1", "text": "Câu hỏi một?", "hook_line_id": "L1", "answer_line_ids": ["L3"]},
                {"id": "Q2", "text": "Câu hỏi hai?", "hook_line_id": "L1", "answer_line_ids": ["L3"]},
            ],
            "blocks": [
                {
                    "id": "B1",
                    "line_ids": ["L2"],
                    "question_ids": ["Q1", "Q2"],
                    "takeaway_line_id": "L2",
                    "professional_update": True,
                }
            ],
        },
        scenes=[
            {
                "id": scene_id,
                "script_line_id": "L1",
                "start_frame": 0,
                "duration_frames": 150,
                "narration": narration,
                "visual": visual,
                "anatomy": {"subject": subject, "state": "normal", "severity": 0.0, "motion": "zoom"},
                "words": [
                    {"text": tok, "start_frame": i * 10, "end_frame": (i + 1) * 10}
                    for i, tok in enumerate(narration.split()[:12])
                ],
                "shots": [
                    {
                        "id": "SH01",
                        "kind": "mechanism",
                        "tier": "L1",
                        "component": "ScaleChain",
                        "asset_paths": [],
                        "question_ids": ["Q1"],
                        "start": {"kind": "scene_start"},
                        "end": {"kind": "scene_end"},
                        "actions": [
                            {
                                "actor": "mô",
                                "compartment": "lớp",
                                "change": "nhấn",
                                "outcome": "rõ",
                                "start": {"kind": "scene_start"},
                                "end": {"kind": "scene_end"},
                            }
                        ],
                        "text_windows": [],
                    }
                ],
            }
        ],
    )
    return board, script


@pytest.mark.parametrize(
    ("scene_id", "narration"),
    [
        ("S09", "Máu chỉ dính trên da lành; còn đầu kim có thể xuyên qua lớp ngoài của da."),
        ("S10", "Lớp ngoài của da gọi là biểu bì. Nó gồm nhiều lớp tế bào xếp lên nhau và bên trong lớp này không có mạch máu."),
        ("S11", "Sâu xuống một lớp là trung bì. Ở đây có mô liên kết và có mạch máu."),
        ("S12", "Bạn có thể hình dung mặt da như một tấm phủ nhiều lớp, bên dưới mới có những đường mạch nhỏ."),
    ],
)
def test_2d_anatomy_check_catches_pyh006_s09_to_s12_by_default(scene_id: str, narration: str) -> None:
    board, script = _r5_scene_board(scene_id, narration, "esophagus_wall_penetration", visual="anatomy_animation")
    findings = scene_anatomy_topic_findings(board.scenes[0])
    assert len(findings) == 1
    assert findings[0]["rule"] == "anatomy.topic_mismatch"
    assert len(anatomy_topic_mismatch_findings(board)) == 1

    with pytest.raises(incidents.ValidationIncidentError) as exc_contract:
        validate_r5_contract(board, script, check_visual_variety=False)
    assert "anatomy.topic_mismatch" in str(exc_contract.value) or "esophagus_wall_penetration" in str(exc_contract.value)

    report = measure_r5_quality(board)
    assert any("esophagus_wall_penetration" in issue for issue in report.issues)


def test_2d_anatomy_check_no_false_positives_on_vitc_s26_and_muscle_scenes() -> None:
    vitc_board, _ = _r5_scene_board(
        "S26",
        "Vì vậy chưa có cơ sở để ai cũng uống dự phòng hằng ngày. Lợi ích rõ hơn chỉ thấy ở nhóm vận động gắng sức ngắn hạn.",
        "intestinal_vitamin_c_absorption",
        visual="process_animation",
    )
    assert scene_anatomy_topic_findings(vitc_board.scenes[0]) == []

    muscle_board, _ = _r5_scene_board(
        "S17",
        "Có một điều còn dễ bị bỏ qua hơn: khối cơ và sức cơ có thể giảm trước khi cân nặng tụt rõ. Người béo phì vẫn có thể mất cơ.",
        "muscle_wasting_section",
        visual="timelapse",
    )
    assert scene_anatomy_topic_findings(muscle_board.scenes[0]) == []


def test_domainless_scene_cannot_borrow_another_topics_anatomy() -> None:
    # PYH-006 2026-12-12: S18 narration named no organ, so esophagus_wall_penetration
    # (fish-bone video art) passed in a needle-stick video about skin and CD4/HIV.
    board, _ = _r5_scene_board(
        "S18", "Vì vậy, đừng lấy chuyện kim có chạm mạch hay không để tự quyết định.",
        "esophagus_wall_penetration")
    scene = board.scenes[0]
    assert scene_anatomy_topic_findings(scene) == []
    flagged = scene_anatomy_topic_findings(scene, topic_domains={"cd4_hiv", "skin"})
    assert [f["rule"] for f in flagged] == ["anatomy.topic_mismatch"]
    # A video naming no domain anywhere keeps the old behaviour.
    assert anatomy_topic_mismatch_findings(board) == []


def test_airway_scene_may_draw_the_trachea() -> None:
    # PYH-007 2026-12-12: S19 ("đường khí ... hít vào ... phổi") drawing trachea and bronchus
    # was rejected as the esophagus topic and looped through three checks.
    from healthvideo.domain.storyboard import Scene

    def scene(narration: str) -> Scene:
        return Scene.model_validate({
            "id": "S19", "narration": narration, "script_line_id": "L19", "start_frame": 0,
            "duration_frames": 300,
            "visual": "anatomy_3d",
            "anatomy3d": {
                "template": "organ_zoom", "organs": ["trachea", "left_main_bronchus"],
                "zoom_chain": ["Đường dẫn khí", "Phế quản"],
                "labels": [{"anchor": "trachea", "line": 1, "text": "Khí quản"},
                           {"anchor": "left_main_bronchus", "line": 2, "text": "Phế quản"}],
            },
        })

    airway = scene("Từ đường máu, mình đổi sang đường khí. Không khí hít vào đi qua các ống dẫn vào phổi.\nMặt trong ống có lớp tế bào sống.")
    assert scene_anatomy_topic_findings(airway, topic_domains={"heart"}) == []
    unrelated = scene("Tổn thương ADN và đột biến là hai bước.\nCần phân biệt hai bước này.")
    [finding] = scene_anatomy_topic_findings(unrelated, topic_domains={"heart"})
    assert "nhóm 'esophagus/airway'" in finding["message"]
