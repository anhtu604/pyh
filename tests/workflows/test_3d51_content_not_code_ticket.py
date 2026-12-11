"""Regression tests for 3D.51: visual/asset/presentation errors never become code_defect tickets."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from healthvideo.domain.gate_review import GateKind
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.workflows import (
    auto_resolution,
    decision,
    dev_loop,
    gate_review,
    holds,
    incidents,
    repair_service,
)
from tests.helpers import create_v2_project_fixture, write_critic_review_fixture

FIXTURES_DIR = Path(__file__).parents[1] / "fixtures/3d51"
NOW = datetime(2026, 12, 10, 9, 0, 0, tzinfo=UTC)

PYH002_SLUG = "hoc-xuong-ca-nuot-ngay-nam-com-to-cach-chua-meo-hay-tu-day-x"
PYH002_TICKET_ID = f"{PYH002_SLUG}-e24c2561e2e2"
PYH001_SLUG = "an-gao-lut-muoi-me-de-bo-doi-ung-thu-tu-chua-lanh-hay-tu-day"
PYH001_TICKET_ID = f"{PYH001_SLUG}-e351817a6faa"


def _seed_production_project(
    root: Path,
    slug: str,
    revision: str,
    scene_ids: list[str],
) -> Path:
    project = create_v2_project_fixture(
        root / "projects",
        state=WorkflowState.AWAITING_MEDICAL_REVIEW,
    )
    if project.name != slug:
        renamed = project.with_name(slug)
        project.rename(renamed)
        project = renamed
    manifest_path = project / "project.yaml"
    manifest = read_yaml(manifest_path)
    manifest["slug"] = slug
    write_yaml_atomic(manifest_path, manifest)

    write_critic_review_fixture(project)
    gate_review.approve_gate(
        project,
        GateKind.MEDICAL,
        reviewer="BS An",
        now=datetime(2026, 12, 1, tzinfo=UTC),
    )
    if revision != "001":
        (project / "revisions/001").rename(project / "revisions" / revision)

    rev = project / "revisions" / revision
    board = read_yaml(rev / auto_resolution.BOARD)
    existing = {row["id"] for row in board.get("scenes", []) if isinstance(row, dict)}
    template = dict(board["scenes"][0])
    for sid in scene_ids:
        if sid not in existing:
            board["scenes"].append({**template, "id": sid})
            existing.add(sid)
    write_yaml_atomic(rev / auto_resolution.BOARD, board)
    approval_path = rev / "reviews/medical-approval.yaml"
    approval = read_yaml(approval_path)
    updated_hashes = gate_review.hash_reviewed_artifacts(
        {auto_resolution.BOARD: rev / auto_resolution.BOARD},
        hash_scheme=approval.get("hash_scheme"),
        revision_root=rev,
    )
    approval["artifact_hashes"][auto_resolution.BOARD] = updated_hashes[auto_resolution.BOARD]
    write_yaml_atomic(approval_path, approval)

    manifest = read_yaml(manifest_path)
    manifest["slug"] = slug
    manifest["active_revision"] = revision
    manifest["state"] = WorkflowState.PRODUCTION_IN_PROGRESS.value
    write_yaml_atomic(manifest_path, manifest)
    return project


def _assert_library_and_manifest_permissions(brief: str) -> None:
    assert "library/medanim/" in brief
    assert "video/src/anatomy/library.json" in brief
    assert "assets/asset-manifest.yaml" in brief
    assert "agy_cli → codex_cli" in brief
    assert "profiles/illustration.yaml" in brief
    assert "Không gọi lại FLUX" not in brief


# ---------------------------------------------------------------------------
# (a) PYH-002: needs_asset.visual_exhausted -> delegate storyboard_director, no code_defect
# ---------------------------------------------------------------------------


def test_a_pyh002_visual_exhausted_delegates_storyboard_director_with_library_scope(
    tmp_path: Path,
) -> None:
    ticket_data = read_yaml(FIXTURES_DIR / "pyh002-ticket-e24c2561e2e2.yaml")
    _seed_production_project(tmp_path, PYH002_SLUG, "002", ["S30", "S35", "S44", "S45"])

    failure = incidents.Incident(
        revision="002",
        station="produce",
        code="needs_asset.visual_exhausted",
        target=incidents.Target(**ticket_data["target"]),
        input_hash=ticket_data["input_hash"],
        klass="content_quality",
        message=ticket_data["cause"],
        evidence=tuple(ticket_data["evidence"]),
        details={"scenes": ["S30", "S35", "S44", "S45"]},
    )
    res = auto_resolution.auto_resolve(tmp_path, PYH002_SLUG, failure)

    assert res.role == "storyboard_director"
    assert res.ticket_id is None
    assert not any(t.get("klass") == "code_defect" for t in incidents.open_tickets(tmp_path))

    guide = read_yaml(tmp_path / "topics/logs" / PYH002_SLUG / "leader-guidance.yaml")
    assert guide["role"] == "storyboard_director"
    assert guide["step"] == "revise_product"
    assert sorted(guide["scenes"]) == ["S30", "S35", "S44", "S45"]
    _assert_library_and_manifest_permissions(guide["brief"])


@pytest.mark.usefixtures("fake_factory_wake")
def test_a_content_quality_hold_without_role_converts_to_storyboard_director_in_repair_once(
    tmp_path: Path,
    monkeypatch,
) -> None:
    diag_data = read_yaml(FIXTURES_DIR / "pyh001-diag-1499edab1a28d05f5642e81a.yaml")
    _seed_production_project(tmp_path, PYH001_SLUG, "004", ["S05", "S07", "S39", "S43", "S45"])
    logs = tmp_path / "topics/logs" / PYH001_SLUG
    logs.mkdir(parents=True, exist_ok=True)

    failure = incidents.Incident(
        revision="004",
        station="produce",
        code="video_qa.motion",
        target=incidents.Target(file="storyboard/storyboard.yaml"),
        input_hash="fixture-hold-content",
        klass="content_quality",
        message="Lỗi trình bày ở S39, S43, S45.",
        evidence=("reviews/video-qa.json",),
    )
    incidents.write_blocked(logs / "blocked.txt", failure.message, failure)
    hold_plan = repair_service.Diagnosis.model_validate({
        **diag_data,
        "action": "hold",
        "delegate_role": None,
        "code": "video_qa.motion",
        "target": {"file": "storyboard/storyboard.yaml", "scene": "S39"},
        "scenes": ["S39", "S43", "S45"],
    })
    monkeypatch.setattr(repair_service, "_active", lambda *_: False)
    monkeypatch.setattr(repair_service, "_diagnose_once", lambda *a, **kw: hold_plan)
    monkeypatch.setattr(repair_service, "_try_apply_playbook", lambda *a, **kw: None)

    outcome = repair_service.repair_once(tmp_path, PYH001_SLUG)
    assert outcome == "retry_requested"
    assert not incidents.open_tickets(tmp_path)

    guide = read_yaml(logs / "leader-guidance.yaml")
    assert guide["role"] == "storyboard_director"
    assert guide["step"] == "revise_product"
    assert sorted(guide["scenes"]) == ["S39", "S43", "S45"]
    _assert_library_and_manifest_permissions(guide["brief"])


# ---------------------------------------------------------------------------
# (b) PYH-001: owner.unlocated_target on duplicate asset S39/S43/S45 -> delegate, no code ticket
# ---------------------------------------------------------------------------


def test_b_pyh001_unlocated_target_duplicate_asset_delegates_storyboard_director(
    tmp_path: Path,
    monkeypatch,
) -> None:
    ticket_data = read_yaml(FIXTURES_DIR / "pyh001-ticket-e351817a6faa.yaml")
    _seed_production_project(tmp_path, PYH001_SLUG, "004", ["S39", "S43", "S45"])

    failure = incidents.Incident(
        revision="004",
        station="revise_product",
        code=incidents.AGENT_LOOP_CODE,
        target=incidents.Target(**ticket_data["target"]),
        input_hash=ticket_data["input_hash"],
        klass="code_defect",
        message=ticket_data["cause"].split("\n\nĐịnh tuyến:")[0],
        evidence=tuple(ticket_data["evidence"]),
    )
    monkeypatch.setattr(incidents, "repeated_agent_fault", lambda *_: failure)

    loop_action = decision.agent_loop_action(tmp_path, PYH001_SLUG, "004", "revise_product")
    assert loop_action is not None
    assert loop_action.step == "ask_about_agent_loop"

    res = auto_resolution.auto_resolve(tmp_path, PYH001_SLUG, failure)
    assert res.role == "storyboard_director"
    assert res.ticket_id is None
    assert not any(t.get("klass") == "code_defect" for t in incidents.open_tickets(tmp_path))

    guide = read_yaml(tmp_path / "topics/logs" / PYH001_SLUG / "leader-guidance.yaml")
    assert guide["role"] == "storyboard_director"
    assert guide["step"] == "revise_product"
    assert sorted(guide["scenes"]) == ["S39", "S43", "S45"]
    _assert_library_and_manifest_permissions(guide["brief"])


# ---------------------------------------------------------------------------
# (c) Reconciling both real open code_defect tickets -> closed & delegated
# ---------------------------------------------------------------------------


def test_c_reconcile_delegated_dev_tickets_clears_real_pyh002_ticket(tmp_path: Path) -> None:
    ticket_data = read_yaml(FIXTURES_DIR / "pyh002-ticket-e24c2561e2e2.yaml")
    diag_data = read_yaml(FIXTURES_DIR / "pyh002-diag-973ae19f0a6247fd1a8c2277.yaml")
    _seed_production_project(tmp_path, PYH002_SLUG, "002", ["S30", "S35", "S44", "S45"])

    write_yaml_atomic(tmp_path / "topics/dev-tickets" / f"{PYH002_TICKET_ID}.yaml", ticket_data)
    logs = tmp_path / "topics/logs" / PYH002_SLUG
    write_yaml_atomic(logs / "diag-973ae19f0a6247fd1a8c2277.yaml", diag_data)

    # Read-only next_action must not stay blocked on await_dev for this misfiled ticket.
    pre_action = decision.next_action(tmp_path, PYH002_SLUG, now=NOW)
    assert not (pre_action.kind == "await_dev" and pre_action.ticket_id == PYH002_TICKET_ID)

    rows = repair_service.reconcile_delegated_dev_tickets(tmp_path, slug=PYH002_SLUG)
    assert len(rows) == 1
    assert rows[0]["ticket_id"] == PYH002_TICKET_ID
    assert rows[0]["action"] == "delegated"
    assert rows[0]["delegate_role"] == "storyboard_director"
    assert sorted(rows[0]["scenes"]) == ["S30", "S35", "S44", "S45"]

    closed = incidents.read_ticket(tmp_path, PYH002_TICKET_ID)
    assert closed["status"] == "superseded"
    assert "không phải lỗi mã" in str(closed.get("superseded_reason") or "")

    guide = read_yaml(logs / "leader-guidance.yaml")
    assert guide["role"] == "storyboard_director"
    assert guide["step"] == "revise_product"
    assert sorted(guide["scenes"]) == ["S30", "S35", "S44", "S45"]
    _assert_library_and_manifest_permissions(guide["brief"])

    next_act = decision.next_action(tmp_path, PYH002_SLUG, now=NOW)
    assert (next_act.kind, next_act.step, next_act.role) == ("run", "revise_product", "storyboard_director")


def test_c_reconcile_delegated_dev_tickets_clears_real_pyh001_ticket(tmp_path: Path) -> None:
    ticket_data = read_yaml(FIXTURES_DIR / "pyh001-ticket-e351817a6faa.yaml")
    _seed_production_project(tmp_path, PYH001_SLUG, "004", ["S39", "S43", "S45"])

    write_yaml_atomic(tmp_path / "topics/dev-tickets" / f"{PYH001_TICKET_ID}.yaml", ticket_data)
    logs = tmp_path / "topics/logs" / PYH001_SLUG
    logs.mkdir(parents=True, exist_ok=True)

    # Even without a matching diag-*.yaml for e351817a6faa, next_action must not stall on await_dev.
    pre_action = decision.next_action(tmp_path, PYH001_SLUG, now=NOW)
    assert not (pre_action.kind == "await_dev" and pre_action.ticket_id == PYH001_TICKET_ID)

    rows = repair_service.reconcile_delegated_dev_tickets(tmp_path, slug=PYH001_SLUG)
    assert len(rows) == 1
    assert rows[0]["ticket_id"] == PYH001_TICKET_ID
    assert rows[0]["action"] == "delegated"
    assert rows[0]["delegate_role"] == "storyboard_director"
    assert sorted(rows[0]["scenes"]) == ["S39", "S43", "S45"]

    closed = incidents.read_ticket(tmp_path, PYH001_TICKET_ID)
    assert closed["status"] == "superseded"
    assert "không phải lỗi mã" in str(closed.get("superseded_reason") or "")

    guide = read_yaml(logs / "leader-guidance.yaml")
    assert guide["role"] == "storyboard_director"
    assert guide["step"] == "revise_product"
    assert sorted(guide["scenes"]) == ["S39", "S43", "S45"]
    _assert_library_and_manifest_permissions(guide["brief"])

    next_act = decision.next_action(tmp_path, PYH001_SLUG, now=NOW)
    assert (next_act.kind, next_act.step, next_act.role) == ("run", "revise_product", "storyboard_director")


# ---------------------------------------------------------------------------
# (d) Real code defects still open code_defect tickets
# ---------------------------------------------------------------------------


def test_d_real_code_defect_still_opens_code_defect_ticket(tmp_path: Path) -> None:
    slug = "real-code-bug"
    _seed_production_project(tmp_path, slug, "001", ["S01"])
    failure = incidents.Incident(
        revision="001",
        station="produce",
        code="unclassified.RuntimeError",
        target=incidents.Target(field="healthvideo.workflows.produce:render_scene"),
        input_hash="code-bug-hash",
        klass="code_defect",
        message="RuntimeError: unexpected None in render_scene",
        evidence=("src/healthvideo/workflows/produce.py",),
    )

    res = auto_resolution.auto_resolve(tmp_path, slug, failure)
    assert res.role is None
    assert res.ticket_id is not None
    assert res.doctor_decision is False

    ticket = incidents.read_ticket(tmp_path, res.ticket_id)
    assert ticket["klass"] == "code_defect"
    assert ticket["status"] == "open"

    act = decision.next_action(tmp_path, slug, now=NOW)
    assert act.kind == "await_dev"
    assert act.ticket_id == res.ticket_id


# ---------------------------------------------------------------------------
# (e) Exhausted budget never becomes a code_defect ticket
# ---------------------------------------------------------------------------


def test_e_exhausted_visual_budget_never_becomes_code_defect_ticket(tmp_path: Path) -> None:
    ticket_data = read_yaml(FIXTURES_DIR / "pyh002-ticket-e24c2561e2e2.yaml")
    diag_data = read_yaml(FIXTURES_DIR / "pyh002-diag-973ae19f0a6247fd1a8c2277.yaml")
    _seed_production_project(tmp_path, PYH002_SLUG, "002", ["S30", "S35", "S44", "S45"])

    write_yaml_atomic(tmp_path / "topics/dev-tickets" / f"{PYH002_TICKET_ID}.yaml", ticket_data)
    logs = tmp_path / "topics/logs" / PYH002_SLUG
    write_yaml_atomic(logs / "diag-973ae19f0a6247fd1a8c2277.yaml", diag_data)

    # Simulate exhausted presentation repair budget (6/6) for this revision.
    hold_path = holds.path_for(tmp_path, PYH002_SLUG)
    holds.write_repair(
        hold_path,
        {
            "revision": "002",
            "attempts": 0,
            "phase": "awaiting_dev",
            "dev_ticket": f"topics/dev-tickets/{PYH002_TICKET_ID}.yaml",
            "playbook_auto_counts": {
                repair_service._PRESENTATION_RETRY: repair_service._MAX_PRESENTATION_REPAIRS_PER_REVISION,
            },
        },
    )

    rows = repair_service.reconcile_delegated_dev_tickets(tmp_path, slug=PYH002_SLUG)
    assert len(rows) == 1
    assert rows[0]["action"] == "doctor_decision"
    assert incidents.read_ticket(tmp_path, PYH002_TICKET_ID)["status"] == "obsolete"

    dd_tid = rows[0]["doctor_decision_ticket"]
    assert dd_tid
    dd_ticket = incidents.read_ticket(tmp_path, dd_tid)
    assert dd_ticket["klass"] == "content_quality"
    assert dev_loop.is_doctor_decision_ticket(dd_ticket) is True
    assert not any(t.get("klass") == "code_defect" for t in incidents.open_tickets(tmp_path))
    assert decision.next_action(tmp_path, PYH002_SLUG, now=NOW).kind != "await_dev"



def test_exhausted_warning_releases_existing_ticket_without_creating_another(tmp_path: Path) -> None:
    project = _seed_production_project(tmp_path, PYH002_SLUG, "002", ["S30", "S35"])
    failure = incidents.Incident(
        revision="002", station="produce", code="r5.presentation",
        target=incidents.Target(file="storyboard/storyboard.yaml", scene="S30"),
        input_hash="1" * 64, klass="deterministic_data",
        message="R5 storyboard contract failed:\nẢnh cảnh S30 bị trùng.",
        details={"findings": [{
            "rule": "visual.duplicate_bytes", "scenes": ["S30"], "message": "Ảnh cảnh S30 bị trùng.",
        }]},
    )
    path = incidents.open_ticket(tmp_path, PYH002_SLUG, failure, cause=failure.message, files=())
    from healthvideo.workflows import auto_resolution

    result = auto_resolution.auto_resolve(
        tmp_path, PYH002_SLUG, failure, infer_owner=False, presentation_budget_exhausted=True,
    )
    assert result.ticket_id is None and not result.doctor_decision
    assert incidents.read_ticket(tmp_path, path.stem)["status"] == "obsolete"
    assert incidents.open_tickets(tmp_path) == []
    record = holds.read_repair(holds.path_for(tmp_path, project.name))
    assert record["phase"] == "retry_requested"
    assert record["presentation_warning_key"] == failure.key()
