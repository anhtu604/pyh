from __future__ import annotations

import json
import os
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from healthvideo.domain.project_v2 import ProjectManifestV2, WorkflowState
from healthvideo.domain.queue import QueueEntry
from healthvideo.storage.files import write_yaml_atomic
from healthvideo.storage.queue import add_to_queue
from healthvideo.telemetry import ACTIVITY_FILE, STATION_TELEMETRY_FILE
from healthvideo.workflows import doctor_questions, incidents, runner, stall_watch
from tests.helpers import create_v2_project_fixture


def _set_mtime(path: Path, dt: datetime) -> None:
    ts = dt.timestamp()
    os.utime(path, (ts, ts))


def _enqueue(root: Path, slug: str, *, added: date = date(2026, 12, 1)) -> None:
    add_to_queue(
        root,
        QueueEntry(
            slug=slug,
            title=f"Tiêu đề {slug}",
            question="Câu hỏi y khoa?",
            doctor_note="",
            added=added,
        ),
    )


def _setup_project(
    root: Path,
    slug: str,
    *,
    state: str = "production_in_progress",
    mtime: datetime,
) -> Path:
    _enqueue(root, slug, added=mtime.date())
    project_dir = root / "projects" / slug
    project_dir.mkdir(parents=True, exist_ok=True)
    manifest = ProjectManifestV2(slug=slug, state=WorkflowState(state))
    manifest_path = project_dir / "project.yaml"
    write_yaml_atomic(manifest_path, manifest.model_dump(mode="json"))
    _set_mtime(manifest_path, mtime)
    return project_dir


def test_stalled_project_reports_dung_yen_and_truncates_blocked_reason(tmp_path: Path) -> None:
    now = datetime(2026, 12, 2, 12, 0, 0, tzinfo=UTC)
    four_hours_ago = now - timedelta(hours=4)
    _setup_project(tmp_path, "du-an-dung-yen", state="production_in_progress", mtime=four_hours_ago)

    long_first_line = "Lỗi dựng hình rất dài " + ("x" * 240)
    blocked = tmp_path / "topics" / "logs" / "du-an-dung-yen" / "blocked.txt"
    blocked.parent.mkdir(parents=True, exist_ok=True)
    blocked.write_text(f"{long_first_line}\nlog_path: C:/tmp/log.txt\n", encoding="utf-8")

    before_files = sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*"))
    result = stall_watch.stalls(tmp_path, now=now)
    after_files = sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*"))
    assert after_files == before_files

    assert len(result) == 1
    item = result[0]
    assert item["slug"] == "du-an-dung-yen"
    assert item["kind"] == "dung_yen"
    assert item["since"] == four_hours_ago.isoformat(timespec="seconds")
    assert item["station"] == "produce"
    assert len(item["reason"]) <= stall_watch.MAX_REASON_CHARS
    assert item["reason"].startswith("Lỗi dựng hình rất dài")
    assert item["hint"] == stall_watch.DOCTOR_HINT


def test_recent_successful_activity_or_produce_prevents_stall(tmp_path: Path) -> None:
    now = datetime(2026, 12, 2, 12, 0, 0, tzinfo=UTC)
    five_hours_ago = now - timedelta(hours=5)
    _setup_project(tmp_path, "co-agent-ok", state="draft_ready", mtime=five_hours_ago)
    _setup_project(tmp_path, "co-produce-ok", state="production_in_progress", mtime=five_hours_ago)

    act_path = tmp_path / ACTIVITY_FILE
    act_path.parent.mkdir(parents=True, exist_ok=True)
    act_path.write_text(
        json.dumps({
            "at": (now - timedelta(hours=1)).isoformat(timespec="seconds"),
            "slug": "co-agent-ok",
            "step": "draft",
            "event": "end",
            "ok": True,
        })
        + "\n",
        encoding="utf-8",
    )

    tel_path = tmp_path / STATION_TELEMETRY_FILE
    tel_path.write_text(
        json.dumps({
            "at": (now - timedelta(minutes=30)).isoformat(timespec="seconds"),
            "slug": "co-produce-ok",
            "station": "produce",
            "event": "end",
            "ok": True,
        })
        + "\n",
        encoding="utf-8",
    )

    assert stall_watch.stalls(tmp_path, now=now) == []


def test_stall_exclusions_question_ticket_quota_and_gate(tmp_path: Path) -> None:
    now = datetime(2026, 12, 2, 12, 0, 0, tzinfo=UTC)
    old = now - timedelta(hours=5)

    # 1. Open doctor question -> excluded
    _setup_project(tmp_path, "co-cau-hoi", state="production_in_progress", mtime=old)
    doctor_questions.ask(
        tmp_path,
        "co-cau-hoi",
        station="produce",
        kind="tts_qa",
        question="Cần bác sĩ chọn cách đọc?",
        options=[
            {"id": "a", "label": "Giữ nguyên"},
            {"id": "b", "label": "Đọc lại"},
        ],
        now=old,
    )

    # 2. Open dev ticket -> excluded
    _setup_project(tmp_path, "co-phieu-dev", state="production_in_progress", mtime=old)
    incidents.open_ticket(
        tmp_path,
        "co-phieu-dev",
        incidents.Incident("001", "produce", "code_err", incidents.Target(), "", "code_defect"),
        cause="Lỗi mã nguồn",
    )

    # 3. Future quota wait -> excluded
    _setup_project(tmp_path, "cho-quota", state="draft_ready", mtime=old)
    quota_future = tmp_path / "topics" / "logs" / "cho-quota" / runner.WAITING_MODEL_FILE
    quota_future.parent.mkdir(parents=True, exist_ok=True)
    quota_future.write_text((now + timedelta(minutes=45)).isoformat(), encoding="utf-8")

    # 4. Expired quota wait -> NOT excluded (should report dung_yen)
    _setup_project(tmp_path, "het-han-quota", state="draft_ready", mtime=old)
    quota_past = tmp_path / "topics" / "logs" / "het-han-quota" / runner.WAITING_MODEL_FILE
    quota_past.parent.mkdir(parents=True, exist_ok=True)
    quota_past.write_text((now - timedelta(minutes=15)).isoformat(), encoding="utf-8")

    # 5. Waiting at doctor approval gate -> excluded
    _enqueue(tmp_path, "muoi-va-huyet-ap-v2", added=old.date())
    gate_dir = create_v2_project_fixture(tmp_path / "projects", state="awaiting_medical_review")
    _set_mtime(gate_dir / "project.yaml", old)

    result = stall_watch.stalls(tmp_path, now=now)
    assert [item["slug"] for item in result] == ["het-han-quota"]
    assert result[0]["kind"] == "dung_yen"


def test_spinning_detection_attempts_and_decisions(tmp_path: Path) -> None:
    now = datetime(2026, 12, 2, 12, 0, 0, tzinfo=UTC)
    old = now - timedelta(hours=7)

    # 1. >= 4 attempts on same incident key within 6h without state change -> quay_vong
    _setup_project(tmp_path, "quay-vong-attempts", state="production_in_progress", mtime=old)
    inc_path = tmp_path / "topics" / "logs" / "quay-vong-attempts" / "incidents.yaml"
    inc_path.parent.mkdir(parents=True, exist_ok=True)
    write_yaml_atomic(
        inc_path,
        {
            "version": 1,
            "incidents": [
                {
                    "key": "a" * 64,
                    "incident": {
                        "revision": "001",
                        "station": "produce",
                        "code": "render_fail",
                        "target": {"file": "storyboard/storyboard.yaml"},
                        "input_hash": "h1",
                        "klass": "transient",
                    },
                    "attempts": [
                        {"at": (now - timedelta(hours=4)).isoformat(), "outcome": "failed"},
                        {"at": (now - timedelta(hours=3)).isoformat(), "outcome": "failed"},
                        {"at": (now - timedelta(hours=2)).isoformat(), "outcome": "failed"},
                        {"at": (now - timedelta(hours=1)).isoformat(), "outcome": "failed"},
                    ],
                    "releases": [],
                    "decision": {"action": "run", "reason": "Thử lại lỗi tạm thời."},
                }
            ],
        },
    )

    # 2. >= 4 incident_decision events in activity.jsonl for same key in 6h -> quay_vong
    _setup_project(tmp_path, "quay-vong-decisions", state="production_in_progress", mtime=old)
    inc_dec_path = tmp_path / "topics" / "logs" / "quay-vong-decisions" / "incidents.yaml"
    inc_dec_path.parent.mkdir(parents=True, exist_ok=True)
    write_yaml_atomic(
        inc_dec_path,
        {
            "version": 1,
            "incidents": [
                {
                    "key": "b" * 64,
                    "incident": {"revision": "001", "station": "revise_product", "code": "loop"},
                    "attempts": [],
                    "releases": [],
                    "decision": {"action": "run", "reason": "Chạy lại bước sửa."},
                }
            ],
        },
    )

    # 3. Only 2 attempts + 2 decisions (max=2 < 4) and recent manifest -> NOT spinning, NOT stalled
    _setup_project(
        tmp_path,
        "khong-quay-vong",
        state="production_in_progress",
        mtime=now - timedelta(hours=1),
    )
    inc_ok_path = tmp_path / "topics" / "logs" / "khong-quay-vong" / "incidents.yaml"
    inc_ok_path.parent.mkdir(parents=True, exist_ok=True)
    write_yaml_atomic(
        inc_ok_path,
        {
            "version": 1,
            "incidents": [
                {
                    "key": "c" * 64,
                    "incident": {"revision": "001", "station": "produce", "code": "retry"},
                    "attempts": [
                        {"at": (now - timedelta(minutes=40)).isoformat(), "outcome": "failed"},
                        {"at": (now - timedelta(minutes=20)).isoformat(), "outcome": "failed"},
                    ],
                    "releases": [],
                    "decision": {"action": "run", "reason": "Thử lại."},
                }
            ],
        },
    )

    act_path = tmp_path / ACTIVITY_FILE
    act_path.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        {
            "at": (now - timedelta(hours=h)).isoformat(),
            "slug": "quay-vong-decisions",
            "step": "revise_product",
            "event": "incident_decision",
            "incident_key": "b" * 64,
            "action": "run",
        }
        for h in (5, 4, 3, 2)
    ] + [
        {
            "at": (now - timedelta(minutes=m)).isoformat(),
            "slug": "khong-quay-vong",
            "step": "produce",
            "event": "incident_decision",
            "incident_key": "c" * 64,
            "action": "run",
        }
        for m in (40, 20)
    ]
    act_path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

    result = stall_watch.stalls(tmp_path, now=now)
    by_slug = {item["slug"]: item for item in result}
    assert set(by_slug) == {"quay-vong-attempts", "quay-vong-decisions"}
    assert by_slug["quay-vong-attempts"]["kind"] == "quay_vong"
    assert by_slug["quay-vong-attempts"]["station"] == "produce"
    assert by_slug["quay-vong-attempts"]["since"] == (now - timedelta(hours=4)).isoformat(timespec="seconds")
    assert by_slug["quay-vong-decisions"]["kind"] == "quay_vong"
    assert by_slug["quay-vong-decisions"]["station"] == "revise_product"


def test_packaged_and_paused_projects_are_not_reported(tmp_path: Path) -> None:
    now = datetime(2026, 12, 2, 12, 0, 0, tzinfo=UTC)
    old = now - timedelta(hours=8)

    _setup_project(tmp_path, "da-dong-goi", state="packaged", mtime=old)
    _setup_project(tmp_path, "tam-dung", state="production_in_progress", mtime=old)
    paused_file = tmp_path / "topics" / "logs" / "tam-dung" / runner.PAUSED_FILE
    paused_file.parent.mkdir(parents=True, exist_ok=True)
    write_yaml_atomic(paused_file, {"reason": "Bác sĩ tạm dừng"})

    assert stall_watch.stalls(tmp_path, now=now) == []


def test_corrupt_project_file_records_khong_doc_duoc_without_breaking_others(tmp_path: Path) -> None:
    now = datetime(2026, 12, 2, 12, 0, 0, tzinfo=UTC)
    old = now - timedelta(hours=5)

    # Corrupt project.yaml
    _enqueue(tmp_path, "file-hong", added=old.date())
    bad_manifest = tmp_path / "projects" / "file-hong" / "project.yaml"
    bad_manifest.parent.mkdir(parents=True, exist_ok=True)
    bad_manifest.write_text("schema_version: [not: valid: yaml", encoding="utf-8")

    # Healthy stalled project after the corrupt one
    _setup_project(tmp_path, "van-bao-duoc", state="production_in_progress", mtime=old)

    result = stall_watch.stalls(tmp_path, now=now)
    by_slug = {item["slug"]: item for item in result}
    assert set(by_slug) == {"file-hong", "van-bao-duoc"}
    assert by_slug["file-hong"]["kind"] == "khong_doc_duoc"
    assert by_slug["file-hong"]["hint"] == stall_watch.DOCTOR_HINT
    assert by_slug["van-bao-duoc"]["kind"] == "dung_yen"
