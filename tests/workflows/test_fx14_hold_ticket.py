# PB-N01 2026-12-15
from __future__ import annotations

import shutil
from dataclasses import replace
from pathlib import Path

from typer.testing import CliRunner

from healthvideo.cli import app
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.workflows import holds, incidents

runner = CliRunner()

PB_N01_SLUG = "dung-than-de-giai-doc-chua-benh-khi-nao-than-hoat-tinh-moi-co-ich"
PB_N01_INPUT_HASH = "b5a3c9abbfb6a86e72048c3c694039ebdd25098d84ec439347a180b4afcbae42"
PB_N01_MESSAGE = "FileNotFoundError: [WinError 3] The system cannot find the path specified"


def _pb_n01_incident_dict(revision: str = "002") -> dict:
    return {
        "revision": revision,
        "station": "produce",
        "code": "unclassified.FileNotFoundError",
        "target": {
            "file": None,
            "scene": None,
            "shot": None,
            "clip": None,
            "field": "shutil:copy2",
        },
        "input_hash": PB_N01_INPUT_HASH,
        "klass": "code_defect",
        "message": PB_N01_MESSAGE,
        "evidence": [],
        "details": None,
    }


def _seed_pb_n01_fixture(root: Path, *, revision: str = "002") -> incidents.Incident:
    # PB-N01 2026-12-15: rút gọn từ holds.yaml thật của dự án than hoạt tính (revision 002).
    inc_dict = _pb_n01_incident_dict(revision=revision)
    inc = incidents.incident_from_data(inc_dict)
    key = inc.key()
    write_yaml_atomic(
        root / "projects" / PB_N01_SLUG / "project.yaml",
        {"schema_version": "2.0", "slug": PB_N01_SLUG, "active_revision": revision},
    )
    write_yaml_atomic(
        holds.path_for(root, PB_N01_SLUG),
        {
            "version": 1,
            "journal": {
                "version": 1,
                "incidents": [
                    {
                        "key": key,
                        "attempts": [
                            {
                                "at": "2026-12-15T09:21:47.458733+00:00",
                                "outcome": "failed",
                                "message": PB_N01_MESSAGE,
                                "klass": "code_defect",
                                "evidence": [],
                            }
                        ],
                        "releases": [],
                        "decision": {
                            "action": "ticket",
                            "reason": "Sự cố cần dev lead xử lý kỹ thuật.",
                            "owner_role": None,
                            "retry_at": None,
                            "missing": [],
                            "attempts_count": 1,
                            "releases_count": 0,
                        },
                        "incident": inc_dict,
                    }
                ],
            },
            "production": {
                "fingerprint": key,
                "kind": "validation",
                "attempts": 1,
                "reason": PB_N01_MESSAGE,
                "retry_after": None,
                "incident": inc_dict,
                "observed_hash": PB_N01_INPUT_HASH,
            },
            "block": {
                "reason": f"bước produce lỗi: {PB_N01_MESSAGE}\n",
                "mtime_ns": 1797326624365883900,
                "incident": inc_dict,
            },
        },
    )
    return inc


def test_ticket_open_idempotent_and_close_releases_pb_n01_hold(tmp_path: Path) -> None:
    inc = _seed_pb_n01_fixture(tmp_path)
    hold_path = holds.path_for(tmp_path, PB_N01_SLUG)
    before_production = read_yaml(hold_path)["production"]
    before_block = read_yaml(hold_path)["block"]

    assert incidents.preview_decision(tmp_path, PB_N01_SLUG, inc, dispatch=True).action == "ticket"

    first = runner.invoke(app, ["ticket", "open", PB_N01_SLUG, "--root", str(tmp_path)])
    assert first.exit_code == 0, first.stdout
    ticket_id = first.stdout.strip()
    assert ticket_id == f"{PB_N01_SLUG}-{inc.key()[:12]}"
    assert len(incidents.open_tickets(tmp_path)) == 1

    # Không thả hold, không đổi production hay block khi mở phiếu.
    after_open = read_yaml(hold_path)
    assert after_open["production"] == before_production
    assert after_open["block"] == before_block

    # Gọi lần hai phải idempotent: cùng mã phiếu, vẫn chỉ có một phiếu.
    second = runner.invoke(app, ["ticket", "open", PB_N01_SLUG, "--root", str(tmp_path)])
    assert second.exit_code == 0, second.stdout
    assert second.stdout.strip() == ticket_id
    assert len(incidents.open_tickets(tmp_path)) == 1

    # Đóng phiếu bằng --commit thả được hold theo đường hiện có.
    closed = runner.invoke(
        app, ["ticket", "close", ticket_id, "--commit", "d1ddae9", "--root", str(tmp_path)],
    )
    assert closed.exit_code == 0, closed.stdout

    decision = incidents.preview_decision(tmp_path, PB_N01_SLUG, inc, dispatch=True)
    assert decision.action != "ticket"
    assert decision.action == "run"


def test_ticket_open_falls_back_to_block_and_checks_active_revision(tmp_path: Path) -> None:
    slug = "block-only-topic"
    write_yaml_atomic(
        tmp_path / "projects" / slug / "project.yaml",
        {"schema_version": "2.0", "slug": slug, "active_revision": "002"},
    )
    stale_prod = _pb_n01_incident_dict(revision="001")
    active_block = _pb_n01_incident_dict(revision="002")
    active_block["target"]["file"] = "src/healthvideo/workflows/produce.py"
    active_inc = incidents.incident_from_data(active_block)
    write_yaml_atomic(
        holds.path_for(tmp_path, slug),
        {
            "version": 1,
            "production": {"incident": stale_prod},
            "block": {"reason": PB_N01_MESSAGE, "mtime_ns": 1, "incident": active_block},
        },
    )

    opened = runner.invoke(app, ["ticket", "open", slug, "--root", str(tmp_path)])
    assert opened.exit_code == 0, opened.stdout
    ticket_id = opened.stdout.strip()
    assert ticket_id == f"{slug}-{active_inc.key()[:12]}"
    ticket = incidents.read_ticket(tmp_path, ticket_id)
    assert ticket["files"] == ["src/healthvideo/workflows/produce.py"]


def test_ticket_open_exits_1_when_action_is_not_ticket(tmp_path: Path) -> None:
    slug = "non-ticket-hold"
    write_yaml_atomic(
        tmp_path / "projects" / slug / "project.yaml",
        {"schema_version": "2.0", "slug": slug, "active_revision": "002"},
    )
    inc = incidents.Incident(
        revision="002",
        station="produce",
        code="zod.too_small",
        target=incidents.Target(file="storyboard/storyboard.yaml"),
        input_hash="hash-1",
        klass="deterministic_data",
        message="missing shot",
    )
    incidents.record_attempt(tmp_path, slug, inc, "failed")
    with holds.edit(holds.path_for(tmp_path, slug)) as ledger:
        ledger["production"] = {
            "fingerprint": inc.key(),
            "incident": {
                "revision": inc.revision,
                "station": inc.station,
                "code": inc.code,
                "target": {"file": inc.target.file, "scene": None, "shot": None, "clip": None, "field": None},
                "input_hash": inc.input_hash,
                "klass": inc.klass,
                "message": inc.message,
                "evidence": [],
                "details": None,
            },
        }

    assert incidents.preview_decision(tmp_path, slug, inc, dispatch=True).action == "skip_no_change"
    result = runner.invoke(app, ["ticket", "open", slug, "--root", str(tmp_path)])
    assert result.exit_code == 1
    assert not incidents.open_tickets(tmp_path)


def test_ticket_open_exits_1_when_no_active_hold(tmp_path: Path) -> None:
    slug = "no-hold-topic"
    write_yaml_atomic(
        tmp_path / "projects" / slug / "project.yaml",
        {"schema_version": "2.0", "slug": slug, "active_revision": "002"},
    )
    result = runner.invoke(app, ["ticket", "open", slug, "--root", str(tmp_path)])
    assert result.exit_code == 1
    assert not incidents.open_tickets(tmp_path)


def test_classify_exception_shutil_copy2_records_traceback_and_dest_without_changing_key(
    tmp_path: Path,
) -> None:
    src = tmp_path / "source.txt"
    src.write_text("payload", encoding="utf-8")
    dst = tmp_path / "missing-dir" / "nested" / "dest.txt"

    caught: FileNotFoundError | None = None
    try:
        shutil.copy2(src, dst)
    except FileNotFoundError as exc:
        caught = exc

    assert caught is not None
    inc_with_root = incidents.classify_exception(
        caught, revision="002", station="produce", input_hash="abc", root=tmp_path,
    )
    assert inc_with_root.code == "unclassified.FileNotFoundError"
    assert inc_with_root.klass == "code_defect"
    assert any(item.startswith("shutil:copy2:") for item in inc_with_root.evidence), inc_with_root.evidence
    assert any("missing-dir/nested/dest.txt" in item for item in inc_with_root.evidence), inc_with_root.evidence
    assert any(item.startswith("message: ") for item in inc_with_root.evidence), inc_with_root.evidence

    home_str = str(Path.home().resolve(strict=False))
    for item in inc_with_root.evidence:
        assert home_str.casefold() not in item.casefold(), item

    # Khi không truyền root, đường dẫn dưới home người dùng vẫn bị ẩn bằng ~.
    inc_no_root = incidents.classify_exception(
        caught, revision="002", station="produce", input_hash="abc",
    )
    assert any(item.startswith("shutil:copy2:") for item in inc_no_root.evidence)
    assert any("missing-dir/nested/dest.txt" in item for item in inc_no_root.evidence)
    for item in inc_no_root.evidence:
        assert home_str.casefold() not in item.casefold(), item

    # Incident.key() không đổi khi có hay không có evidence.
    assert inc_with_root.key() == replace(inc_with_root, evidence=()).key()
    assert inc_no_root.key() == replace(inc_no_root, evidence=()).key()


def test_classify_exception_caps_traceback_frames_and_records_filename2(tmp_path: Path) -> None:
    src = tmp_path / "a.txt"
    dst = tmp_path / "b.txt"

    def _deep(depth: int) -> None:
        if depth > 0:
            _deep(depth - 1)
        raise OSError(2, "No such file", str(src), None, str(dst))

    caught: OSError | None = None
    try:
        _deep(8)
    except OSError as exc:
        caught = exc

    assert caught is not None
    inc = incidents.classify_exception(caught, revision="002", station="produce", root=tmp_path)
    frame_entries = [
        item for item in inc.evidence if not item.startswith(("message: ", "filename: ", "filename2: "))
    ]
    assert len(frame_entries) == 5
    assert "filename: a.txt" in inc.evidence
    assert "filename2: b.txt" in inc.evidence
    assert inc.key() == replace(inc, evidence=()).key()
