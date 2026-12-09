"""Real-data regression and invariant tests for 3D.46 autonomy gaps 1-4."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from healthvideo import agents, failures
from healthvideo.company import Company
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.workflows import (
    audit,
    auto_resolution,
    chat,
    decision,
    dev_loop,
    holds,
    incidents,
    product_review,
    repair_service,
    review_budget,
    runner,
    visual_evidence,
)
from tests.helpers import create_v2_project_fixture
from tests.workflows.test_dev_loop import FakeGitRecorder

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures/3d46"
NOW = datetime(2026, 12, 9, 12, 0, 0, tzinfo=UTC)


def _seed_project(
    root: Path,
    slug: str,
    *,
    revision: str = "001",
    state: WorkflowState = WorkflowState.PRODUCTION_IN_PROGRESS,
) -> Path:
    project = root / "projects" / slug
    rev = project / "revisions" / revision
    rev.mkdir(parents=True, exist_ok=True)
    write_yaml_atomic(
        project / "project.yaml",
        {
            "schema_version": "2.0",
            "slug": slug,
            "language": "vi",
            "content_profile": "explain_first_v1",
            "active_revision": revision,
            "state": state.value,
        },
    )
    return project


def _production_fixture_project(root: Path) -> Path:
    project = create_v2_project_fixture(root / "projects", state=WorkflowState.DRAFT_READY)
    manifest = project / "project.yaml"
    write_yaml_atomic(manifest, {**read_yaml(manifest), "state": WorkflowState.PRODUCTION_IN_PROGRESS.value})
    return project


# ===========================================================================
# Gap 1: Stale tickets/holds supersede cleanly once target input changes
# ===========================================================================


def test_gap1_real_ticket_4f2e2da03f99_holds_while_unchanged_and_supersedes_after_target_edit(
    tmp_path: Path,
) -> None:
    ticket_data = read_yaml(FIXTURES / "gap1/ticket_4f2e2da03f99.yaml")
    slug = str(ticket_data["slug"])
    rev_id = str(ticket_data["revision"])
    ticket_id = f"{slug}-{str(ticket_data['incident_key'])[:12]}"
    project = _seed_project(tmp_path, slug, revision=rev_id, state=WorkflowState.PRODUCTION_IN_PROGRESS)
    rev = project / "revisions" / rev_id
    sb_path = rev / "storyboard/storyboard.yaml"
    sb_path.parent.mkdir(parents=True, exist_ok=True)
    sb_path.write_text("schema_version: 2\nscenes: []\n", encoding="utf-8")

    # Set storyboard mtime BEFORE ticket opened_at (2026-12-07T02:59:56+00:00)
    opened_dt = datetime.fromisoformat(str(ticket_data["opened_at"]))
    older_ts = (opened_dt - timedelta(minutes=10)).timestamp()
    os.utime(sb_path, (older_ts, older_ts))

    write_yaml_atomic(tmp_path / "topics/dev-tickets" / f"{ticket_id}.yaml", ticket_data)
    holds.write_block(
        holds.path_for(tmp_path, slug),
        {
            "reason": str(ticket_data["cause"]),
            "mtime_ns": int(opened_dt.timestamp() * 1_000_000_000),
            "incident": {
                "revision": rev_id,
                "station": ticket_data["station"],
                "code": ticket_data["code"],
                "target": ticket_data["target"],
                "input_hash": ticket_data["input_hash"],
                "klass": ticket_data["klass"],
                "message": ticket_data["cause"],
            },
        },
    )

    # 1. While storyboard.yaml has NOT changed after opened_at, ticket MUST stay active (never falsely released!)
    assert repair_service.ticket_superseded_evidence(tmp_path, slug, ticket_data) is None
    act_before = decision.next_action(tmp_path, slug, now=NOW)
    assert act_before.kind == "await_dev"
    assert act_before.ticket_id == ticket_id
    assert runner._has_open_dev_ticket(tmp_path, slug, rev_id, project_dir=project) is True

    rep_before = audit.audit_root(tmp_path, now=NOW)
    assert not any(v.code == audit.CODE_STALE_TICKET_OR_HOLD for v in rep_before.violations)

    # 2. Target storyboard.yaml is edited later (e.g. external fix / 3D.45 rebuild)
    sb_path.write_text("schema_version: 2\nscenes:\n  - id: S01\n", encoding="utf-8")
    newer_ts = (opened_dt + timedelta(hours=2)).timestamp()
    os.utime(sb_path, (newer_ts, newer_ts))

    # Recurrence detection: audit immediately flags stale ticket + stale block hold
    rep_stale = audit.audit_root(tmp_path, now=NOW)
    stale_violations = [v for v in rep_stale.violations if v.code == audit.CODE_STALE_TICKET_OR_HOLD]
    assert len(stale_violations) >= 2  # both stale ticket and stale block

    # Read-only next_action no longer stays stuck in await_dev
    act_after = decision.next_action(tmp_path, slug, now=NOW)
    assert act_after.kind != "await_dev"
    assert runner._has_open_dev_ticket(tmp_path, slug, rev_id, project_dir=project) is False

    # Reconcile via worker boundary (prepare_action) marks ticket superseded with reason + evidence and clears block
    decision.prepare_action(tmp_path, slug, now=NOW)
    updated = incidents.read_ticket(tmp_path, ticket_id)
    assert updated["status"] == "superseded"
    assert updated["superseded_reason"] == "target_file_changed"
    assert any("storyboard/storyboard.yaml" in item for item in updated["superseded_evidence"])
    assert holds.block(tmp_path, slug) is None

    # Closed-ticket contract refuses to overwrite superseded ticket as 'fixed'
    with pytest.raises(ValueError, match="superseded"):
        incidents.close_ticket(tmp_path, ticket_id, commit="122102e")


def test_gap1_new_ticket_records_target_sha256_and_supersedes_without_mtime_change(
    tmp_path: Path,
) -> None:
    slug = "pyh-sha-check"
    project = _seed_project(tmp_path, slug, revision="001")
    sb_path = project / "revisions/001/storyboard/storyboard.yaml"
    sb_path.parent.mkdir(parents=True, exist_ok=True)
    sb_path.write_text("scenes: [a]\n", encoding="utf-8")
    fixed_ts = (NOW - timedelta(hours=1)).timestamp()
    os.utime(sb_path, (fixed_ts, fixed_ts))

    failure = incidents.Incident(
        revision="001",
        station="revise_product",
        code="decision.agent_loop",
        target=incidents.Target(file="storyboard/storyboard.yaml"),
        input_hash="a" * 64,
        klass="code_defect",
        message="Loop test.",
    )
    tpath = incidents.open_ticket(tmp_path, slug, failure, cause="Loop test.")
    opened = incidents.read_ticket(tmp_path, tpath.stem)
    assert opened.get("target_sha256")
    assert repair_service.ticket_superseded_evidence(tmp_path, slug, opened) is None

    # Change content while keeping exact same mtime -> sha256 still detects change!
    sb_path.write_text("scenes: [b]\n", encoding="utf-8")
    os.utime(sb_path, (fixed_ts, fixed_ts))
    verdict = repair_service.ticket_superseded_evidence(tmp_path, slug, opened)
    assert verdict is not None
    reason, evidence = verdict
    assert reason == "target_file_changed"
    assert any("sha256" in e for e in evidence)


# ===========================================================================
# Gap 2: Full-res unobstructed frame evidence & source text verification
# ===========================================================================


def _setup_pyh001_round6_project(tmp_path: Path, review_payload: dict[str, Any]) -> tuple[Path, Path, str]:
    project = _production_fixture_project(tmp_path)
    rev = project / "revisions/001"
    renders = rev / "renders"
    renders.mkdir(parents=True, exist_ok=True)
    shutil.copy2(FIXTURES / "gap2/render_input_subset.json", renders / "render-input.json")
    (renders / "render-manifest.json").write_text(json.dumps({"version": 4, "round": 6}), encoding="utf-8")
    (renders / "video.mp4").write_bytes(b"real-video-placeholder" * 100)
    render_sha = product_review.render_hash(project)
    product_review.hold(rev, render_sha)
    if not (rev / review_budget.LEDGER).is_file():
        write_yaml_atomic(rev / review_budget.LEDGER, {"version": 1, "stages": {"product": []}})
    report_path = rev / product_review.REPORT
    write_yaml_atomic(report_path, review_payload)
    review_budget.consume_review_budget(rev, "product", "evt-r6-test")
    review_budget.finish_attempt(
        rev, "product", "evt-r6-test", outcome="ok", detail="critic report written", report=report_path,
    )
    return project, rev, render_sha


def _archive_frame_extractor(video_path: Path, seconds: float, dest: Path, *, scene_id: str | None = None) -> Path:
    del video_path
    frames_dir = FIXTURES / "gap2/frames"
    mapping = {
        "S04": "S04.png",
        "S11": "S11.png",
        "S12": "S11.png",
        "S13": "S14.png",
        "S14": "S14.png",
        "S17": "S17.png",
        "S18": "S18.png",
        "S34": "S34.png",
        "S38": "S38.png",
        "S41": "S41_43.png",
        "S42": "S41_43.png",
        "S43": "S41_43.png",
        "S49": "S49_50.png",
        "S50": "S49_50.png",
    }
    name = mapping.get(scene_id or "")
    if name is None:
        if 420 <= seconds <= 455:
            name = "S41_43.png"
        else:
            name = "S04.png"
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(frames_dir / name, dest)
    return dest


def test_gap2_real_round6_demotes_all_false_positives_and_keeps_real_s41_43_overflow(
    tmp_path: Path,
) -> None:
    r6 = read_yaml(FIXTURES / "gap2/round6_review.yaml")
    project, rev, render_sha = _setup_pyh001_round6_project(tmp_path, r6)

    # S34, S38, S49_50 are PresentationPage stacked-card layouts -> refuted deterministically by pixel.
    # S04, S11-14, S17-18 are anatomy/mechanism diagrams (non-card) -> pixel returns inconclusive -> bulk model.
    model_called_for: list[str] = []

    def stub_bulk_verifier(issue, frames, slots):
        assert slots, "Expected tier: bulk slots"
        assert frames and all(Path(f).is_file() for f in frames)
        model_called_for.append(str(issue["issue_id"]))
        return "refuted", "Đã kiểm ảnh full-res 1080p: toàn bộ nhãn sơ đồ nằm trọn trong khung hình."

    budget_before = review_budget.review_budget_status(rev, "product")["used"]
    entry = product_review.record_review(
        project,
        render_sha,
        event_id="evt-r6-test",
        frame_extractor=_archive_frame_extractor,
        model_verifier=stub_bulk_verifier,
    )
    status_after = review_budget.review_budget_status(rev, "product")

    # Verification NEVER adds any review_budget event beyond the critic's single round!
    assert budget_before == 0
    assert status_after["used"] == 1
    assert len(status_after["events"]) == 1

    # Exactly the 3 non-card diagram claims (PR4-01 S04, PR4-02 S11-14, PR4-03 S17-18) used the model;
    # the 3 PresentationPage card claims (PR4-04 S34, PR4-05 S38, PR4-07 S49-50) and S41-43 were decided by pixel!
    assert set(model_called_for) == {"PR4-01", "PR4-02", "PR4-03"}

    checks_by_id = {row["issue_id"]: row for row in entry["visual_evidence_checks"]}
    for pid in ("PR4-04", "PR4-05", "PR4-07"):
        assert checks_by_id[pid]["status"] == "refuted"
        assert checks_by_id[pid]["method"] == "pixel"
        assert checks_by_id[pid]["used_model_verifier"] is False
    for pid in ("PR4-01", "PR4-02", "PR4-03"):
        assert checks_by_id[pid]["status"] == "refuted"
        assert checks_by_id[pid]["method"] == "bulk_model"
        assert checks_by_id[pid]["used_model_verifier"] is True

    # All 6 false-positive clipping issues from Round 6 are demoted to unverified_checks
    demoted_ids = {item["issue_id"] for item in entry["unverified_checks"]}
    assert {"PR4-01", "PR4-02", "PR4-03", "PR4-04", "PR4-05", "PR4-07"} <= demoted_ids
    for item in entry["unverified_checks"]:
        if item["issue_id"] in {"PR4-01", "PR4-02", "PR4-03", "PR4-04", "PR4-05", "PR4-07"}:
            assert item["kind"] == "unverified"
            assert item.get("evidence_frames")
            assert item.get("verification_note")

    # Real S41-S43 overflow (PR4-06) MUST remain blocking with full-res evidence + refuted typo note!
    remaining_by_id = {item["issue_id"]: item for item in entry["issues"]}
    assert "PR4-06" in remaining_by_id
    pr406 = remaining_by_id["PR4-06"]
    assert pr406["kind"] == "defect"
    assert pr406.get("evidence_frames")
    assert "listBox" in pr406.get("verification_note", "")
    assert "vẫn hụt" in pr406.get("verification_note", "")
    assert checks_by_id["PR4-06"]["method"] == "pixel"
    assert checks_by_id["PR4-06"]["used_model_verifier"] is False
    assert entry["passed"] is False


def test_gap2_false_positives_and_standalone_van_hut_typo_do_not_block(tmp_path: Path) -> None:
    r6 = read_yaml(FIXTURES / "gap2/round6_review.yaml")
    # Keep ONLY the 6 clean false-positive scenes + add a standalone false 'vân hụt' typo claim (no clipping)
    false_only_issues = [
        item for item in r6["issues"]
        if item["issue_id"] in {"PR4-01", "PR4-02", "PR4-03", "PR4-04", "PR4-05", "PR4-07"}
    ]
    false_only_issues.append(
        {
            "at": "S41",
            "criterion": "hinh_ro",
            "kind": "defect",
            "problem": "Sai chính tả trên hình 'tăng món mà khẩu phần vân hụt.' (đúng là 'vẫn hụt').",
            "fix": "Sửa dấu ngã thành 'vẫn hụt'.",
            "fixable": True,
            "issue_id": "PR4-TYPO-FALSE",
            "blocking_safety": False,
            "edits": [],
        }
    )
    report = {**r6, "issues": false_only_issues}
    project, _rev, render_sha = _setup_pyh001_round6_project(tmp_path, report)

    entry = product_review.record_review(
        project,
        render_sha,
        event_id="evt-r6-test",
        frame_extractor=_archive_frame_extractor,
        model_verifier=lambda issue, frames, slots: ("refuted", "Nhãn sơ đồ đầy đủ trên ảnh full-res."),
    )
    assert entry["issues"] == []
    demoted_by_id = {item["issue_id"]: item for item in entry["unverified_checks"]}
    assert "PR4-TYPO-FALSE" in demoted_by_id
    assert "vẫn hụt" in demoted_by_id["PR4-TYPO-FALSE"]["verification_note"]
    checks_by_id = {row["issue_id"]: row for row in entry["visual_evidence_checks"]}
    assert checks_by_id["PR4-TYPO-FALSE"]["method"] == "source_text"
    # Even though critic gave hinh_ro=6, all hinh_ro claims were explicitly refuted -> MUST PASS!
    assert entry["passed"] is True
    assert product_review.next_product_action(project, root=tmp_path) == "submit_video"


def test_gap2_r2_non_card_anatomy_blur_stays_blocking_without_model_or_slots_or_frames(
    tmp_path: Path,
) -> None:
    # Verify non-card diagram frames return inconclusive (NEVER clean) from detect_frame_clipping
    for non_card in ("S04.png", "S11.png", "S14.png", "S17.png", "S18.png"):
        res = visual_evidence.detect_frame_clipping(FIXTURES / "gap2/frames" / non_card)
        assert res.status == "inconclusive", f"{non_card} must be inconclusive, got {res}"
        assert res.recognized_layout is False
    for pres_clean in ("S34.png", "S38.png", "S49_50.png"):
        res = visual_evidence.detect_frame_clipping(FIXTURES / "gap2/frames" / pres_clean)
        assert res.status == "clean" and res.recognized_layout is True

    blur_report = {
        "scores": {**dict.fromkeys(product_review.CRITERIA, 8), "hinh_ro": 6},
        "summary": "Nhãn giải phẫu bị sai và hình mờ.",
        "issues": [
            {
                "at": "S04@00:40",
                "criterion": "hinh_ro",
                "kind": "defect",
                "problem": "Nhãn giải phẫu sai và hình mờ khó đọc trên sơ đồ S04.",
                "fix": "Sửa nhãn giải phẫu và tăng độ nét hình S04.",
                "fixable": True,
                "issue_id": "PR-ANAT-BLUR",
                "blocking_safety": False,
                "edits": [],
            }
        ],
        "checked": ["S04"],
        "decisions": [],
        "overall": "Chưa đạt.",
    }

    # Case 1: No model verifier enabled -> MUST stay blocking (fail-closed)
    p1, _r1, sha1 = _setup_pyh001_round6_project(tmp_path / "case_no_model", blur_report)
    e1 = product_review.record_review(
        p1,
        sha1,
        event_id="evt-r6-test",
        frame_extractor=_archive_frame_extractor,
        enable_model_verifier=False,
    )
    assert e1["passed"] is False
    assert len(e1["issues"]) == 1 and e1["issues"][0]["issue_id"] == "PR-ANAT-BLUR"
    assert e1["issues"][0]["kind"] == "defect"
    assert e1["issues"][0].get("verification_note")
    assert e1["visual_evidence_checks"][0]["status"] == "unconfirmed"
    assert e1["visual_evidence_checks"][0]["method"] == "pixel_inconclusive_no_model"

    # Case 2: No tier: bulk slots in company config -> MUST stay blocking (fail-closed)
    p2, _r2, sha2 = _setup_pyh001_round6_project(tmp_path / "case_no_slots", blur_report)
    e2 = product_review.record_review(
        p2,
        sha2,
        event_id="evt-r6-test",
        frame_extractor=_archive_frame_extractor,
        company=Company(tiers={}, roles={}),
    )
    assert e2["passed"] is False
    assert len(e2["issues"]) == 1 and e2["issues"][0]["kind"] == "defect"
    assert e2["visual_evidence_checks"][0]["method"] == "no_bulk_slots"

    # Case 3: No frames could be extracted -> MUST stay blocking (fail-closed)
    p3, _r3, sha3 = _setup_pyh001_round6_project(tmp_path / "case_no_frames", blur_report)
    e3 = product_review.record_review(
        p3,
        sha3,
        event_id="evt-r6-test",
        frame_extractor=lambda *a, **kw: None,
    )
    assert e3["passed"] is False
    assert len(e3["issues"]) == 1 and e3["issues"][0]["kind"] == "defect"
    assert e3["issues"][0].get("verification_note")
    assert e3["visual_evidence_checks"][0]["status"] == "unconfirmed"
    assert e3["visual_evidence_checks"][0]["method"] == "none"


def test_gap2_r2_model_verifier_refuted_demotes_while_unconfirmed_and_error_keep_blocking(
    tmp_path: Path,
) -> None:
    blur_report = {
        "scores": {**dict.fromkeys(product_review.CRITERIA, 8), "hinh_ro": 6},
        "summary": "Nhãn giải phẫu bị sai và hình mờ.",
        "issues": [
            {
                "at": "S04@00:40",
                "criterion": "hinh_ro",
                "kind": "defect",
                "problem": "Nhãn giải phẫu sai và hình mờ khó đọc trên sơ đồ S04.",
                "fix": "Sửa nhãn giải phẫu và tăng độ nét hình S04.",
                "fixable": True,
                "issue_id": "PR-ANAT-BLUR",
                "blocking_safety": False,
                "edits": [],
            }
        ],
        "checked": ["S04"],
        "decisions": [],
        "overall": "Chưa đạt.",
    }

    # 1. Model returns refuted -> demoted to unverified (passes!)
    p_ref, _r, sha_ref = _setup_pyh001_round6_project(tmp_path / "refuted", blur_report)
    e_ref = product_review.record_review(
        p_ref,
        sha_ref,
        event_id="evt-r6-test",
        frame_extractor=_archive_frame_extractor,
        model_verifier=lambda issue, frames, slots: ("refuted", "Ảnh full-res sắc nét, nhãn giải phẫu đúng."),
    )
    assert e_ref["passed"] is True
    assert e_ref["issues"] == []
    assert e_ref["unverified_checks"][0]["issue_id"] == "PR-ANAT-BLUR"
    assert e_ref["visual_evidence_checks"][0]["status"] == "refuted"

    # 2. Model returns unconfirmed -> MUST stay blocking (fail-closed!)
    p_unc, _r, sha_unc = _setup_pyh001_round6_project(tmp_path / "unconfirmed", blur_report)
    e_unc = product_review.record_review(
        p_unc,
        sha_unc,
        event_id="evt-r6-test",
        frame_extractor=_archive_frame_extractor,
        model_verifier=lambda issue, frames, slots: ("unconfirmed", "Không đọc chắc chắn được chi tiết nhãn nhỏ."),
    )
    assert e_unc["passed"] is False
    assert len(e_unc["issues"]) == 1 and e_unc["issues"][0]["kind"] == "defect"
    assert "unconfirmed" in e_unc["issues"][0]["verification_note"]
    assert e_unc["visual_evidence_checks"][0]["status"] == "unconfirmed"

    # 3. Model raises exception -> MUST stay blocking (fail-closed!)
    def exploding_verifier(issue, frames, slots):
        raise RuntimeError("verifier crash")

    p_err, _r, sha_err = _setup_pyh001_round6_project(tmp_path / "error", blur_report)
    e_err = product_review.record_review(
        p_err,
        sha_err,
        event_id="evt-r6-test",
        frame_extractor=_archive_frame_extractor,
        model_verifier=exploding_verifier,
    )
    assert e_err["passed"] is False
    assert len(e_err["issues"]) == 1 and e_err["issues"][0]["kind"] == "defect"
    assert "verifier crash" in e_err["issues"][0]["verification_note"]
    assert e_err["visual_evidence_checks"][0]["method"] == "bulk_model_error"


@pytest.mark.parametrize(
    ("model_output", "agent_ok", "expect_passed", "expect_status"),
    [
        ('{"verdict": "refuted", "reason": "Ảnh full-res rõ nét, nhãn đúng."}', True, True, "refuted"),
        ('{"verdict": "unconfirmed", "reason": "Không đủ chắc chắn."}', True, False, "unconfirmed"),
        ("không phải json hợp lệ", True, False, "unconfirmed"),
        ('{"verdict": "refuted", "reason": "ignored because ok=False"}', False, False, "unconfirmed"),
    ],
)
def test_gap2_r2_production_path_invokes_agents_invoke_with_bulk_slot_and_images(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    model_output: str,
    agent_ok: bool,
    expect_passed: bool,
    expect_status: str,
) -> None:
    bulk_slots = visual_evidence.lightweight_verifier_slots()
    assert bulk_slots, "Expected real tier: bulk slots in profiles/company.yaml"

    report = {
        "scores": {**dict.fromkeys(product_review.CRITERIA, 8), "hinh_ro": 6},
        "summary": "Kiểm đường production gọi agents.invoke với slot bulk.",
        "issues": [
            {
                "at": "S04@00:40",
                "criterion": "hinh_ro",
                "kind": "defect",
                "problem": "Nhãn giải phẫu sai và hình mờ trên cảnh S04.",
                "fix": "Sửa nhãn giải phẫu S04.",
                "fixable": True,
                "issue_id": "PR-PROD-BULK",
                "blocking_safety": False,
                "edits": [],
            }
        ],
        "checked": ["S04"],
        "decisions": [],
        "overall": "Chưa đạt.",
    }
    project, rev, render_sha = _setup_pyh001_round6_project(tmp_path, report)
    budget_before = review_budget.review_budget_status(rev, "product")["used"]
    invoked_calls: list[dict[str, Any]] = []

    def fake_agents_invoke(cli, prompt, *, cwd, log_dir, timeout=120.0, meta=None, **kwargs):
        log_dir.mkdir(parents=True, exist_ok=True)
        log_file = log_dir / f"verify-{len(invoked_calls)}.log"
        log_file.write_text(model_output, encoding="utf-8")
        invoked_calls.append({"cli": cli, "prompt": prompt, "cwd": cwd, "meta": meta or {}})
        return agents.AgentResult(
            agent=cli.name,
            ok=agent_ok,
            quota_exhausted=False,
            log_path=log_file,
            model=(meta or {}).get("model", ""),
            failure_kind=None if agent_ok else "agent_error",
        )

    monkeypatch.setattr(agents, "invoke", fake_agents_invoke)

    # Production call: model_verifier=None -> automatically runs invoke_bulk_model_verifier via agents.invoke!
    entry = product_review.record_review(
        project,
        render_sha,
        event_id="evt-r6-test",
        frame_extractor=_archive_frame_extractor,
    )

    assert invoked_calls, "Production record_review must invoke agents.invoke with tier: bulk slot"
    first_call = invoked_calls[0]
    assert first_call["meta"]["tier"] == "bulk"
    assert first_call["cli"].name == bulk_slots[0].cli
    assert bulk_slots[0].model in first_call["cli"].argv
    assert first_call["meta"]["frames"]
    assert all(Path(f).is_file() and str(Path(f).resolve()) in first_call["prompt"] for f in first_call["meta"]["frames"])

    # Never spends any extra review_budget event!
    status_after = review_budget.review_budget_status(rev, "product")
    assert budget_before == 0 and status_after["used"] == 1 and len(status_after["events"]) == 1

    assert entry["passed"] is expect_passed
    check = entry["visual_evidence_checks"][0]
    assert check["used_model_verifier"] is True
    assert check["status"] == expect_status
    if expect_passed:
        assert entry["issues"] == []
    else:
        assert len(entry["issues"]) == 1 and entry["issues"][0]["kind"] == "defect"
        assert entry["issues"][0].get("verification_note")


def test_gap2_extract_fullres_frame_uses_unobstructed_ffmpeg_argv(tmp_path: Path) -> None:
    video = tmp_path / "video.mp4"
    video.write_bytes(b"0" * 4096)
    dest = tmp_path / "out/frame.png"
    captured: list[list[str]] = []

    def fake_run(argv, **kwargs):
        captured.append(list(argv))
        shutil.copy2(FIXTURES / "gap2/frames/S41_43.png", Path(argv[-1]))
        return subprocess.CompletedProcess(argv, 0, "", "")

    saved = visual_evidence.extract_fullres_frame(video, 446.3, dest, runner=fake_run)
    assert saved == dest and dest.is_file()
    assert captured
    argv = captured[0]
    assert argv[0] == "ffmpeg"
    assert "-ss" in argv and "446.300" in argv
    assert "-frames:v" in argv and "1" in argv
    assert "-vf" not in argv and "drawtext" not in " ".join(argv)
    # Deterministic pixel check confirms real S41_43 clipping on the extracted frame
    res = visual_evidence.detect_frame_clipping(saved)
    assert res.clipped is True and res.status == "confirmed"


# ===========================================================================
# Gap 3: dev_loop classification, ticket selection, agy argv, acceptance gates
# ===========================================================================


def test_gap3_real_open_tickets_classify_review_budget_and_select_code_defect_without_diag(
    tmp_path: Path,
) -> None:
    tickets_dir = tmp_path / "topics/dev-tickets"
    tickets_dir.mkdir(parents=True, exist_ok=True)
    for src_ticket in sorted((FIXTURES / "gap3").glob("*.yaml")):
        if src_ticket.name == "schedule.yaml":
            continue
        shutil.copy2(src_ticket, tickets_dir / src_ticket.name)
        data = read_yaml(src_ticket)
        _seed_project(tmp_path, str(data["slug"]), revision=str(data["revision"]))

    # Copy real schedule.yaml from 2026-12-06
    sched_dest = dev_loop.schedule_state_path(tmp_path)
    sched_dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(FIXTURES / "gap3/schedule.yaml", sched_dest)

    # 1. review_budget ticket is classified as doctor decision and caught by audit recurrence check
    budget_tid = "uong-1-vien-c-sui-moi-ngay-tang-de-khang-hay-tu-nuoi-soi-can-45c13deabcc3"
    fishbone_tid = "hoc-xuong-ca-nuot-ngay-nam-com-to-cach-chua-meo-hay-tu-day-x-efa322862886"
    hiv_tid = "nghi-phoi-nhiem-hiv-rach-bao-cao-su-dam-kim-tiem-72-gio-vang-85b0b80c1f82"

    budget_ticket = incidents.read_ticket(tmp_path, budget_tid)
    assert dev_loop.is_doctor_decision_ticket(budget_ticket) is True
    assert dev_loop.is_doctor_decision_ticket(incidents.read_ticket(tmp_path, fishbone_tid)) is False

    rep = audit.audit_root(tmp_path, now=NOW)
    assert any(
        v.code == audit.CODE_REVIEW_BUDGET_DEV_TICKET and v.details.get("ticket_id") == budget_tid
        for v in rep.violations
    )

    # 2. select_next_ticket skips review_budget + deterministic_data and picks fishbone code_defect
    #    even though diag-*.yaml was missing!
    picked = dev_loop.select_next_ticket(tmp_path, {"tickets": {}}, now=NOW)
    assert picked is not None
    picked_ticket, picked_diag = picked
    assert picked_ticket["id"] == fishbone_tid
    assert picked_diag["klass"] == "code_defect"
    assert picked_diag["action"] == "repair"
    assert picked_diag["files"]
    assert all(not dev_loop.is_forbidden_path(f) for f in picked_diag["files"])

    # 3. get_status & format_status clearly report queue and excluded categories
    status = dev_loop.get_status(tmp_path)
    assert status["next_ticket"] == fishbone_tid
    assert budget_tid in status["doctor_decision_tickets"]
    assert hiv_tid in status["non_code_defect_tickets"]
    formatted = dev_loop.format_status(tmp_path)
    assert fishbone_tid in formatted
    assert "quyết định bác sĩ=1" in formatted

    # 4. Schedule resumes spawning instead of stopping at no_eligible_ticket
    spawned: list[list[str]] = []

    class _Proc:
        pid = 43210

    sched_res = dev_loop.maybe_start_scheduled(
        tmp_path,
        now=NOW,
        spawner=lambda cmd, cwd, env: (spawned.append(cmd), _Proc())[1],
    )
    assert sched_res["started"] is True
    assert sched_res["reason"] == "spawned"
    assert len(spawned) == 1


def test_gap3_auto_resolve_review_budget_exhausted_never_marks_code_defect(tmp_path: Path) -> None:
    project = _production_fixture_project(tmp_path)
    rev = project / "revisions/001"
    ledger = read_yaml(rev / review_budget.LEDGER) if (rev / review_budget.LEDGER).is_file() else {"version": 1, "stages": {}}
    ledger.setdefault("stages", {})["product"] = [
        {"event_id": f"r{i}", "recorded_result": {"round": i, "passed": False}}
        for i in range(1, 11)
    ]
    write_yaml_atomic(rev / review_budget.LEDGER, ledger)

    failure = incidents.Incident(
        revision="001",
        station="product_review",
        code="review_budget.exhausted.product",
        target=incidents.Target(file=review_budget.LEDGER, field="product"),
        input_hash="b" * 64,
        klass="content_quality",
        message="Review budget exhausted: product; 10/10.",
    )
    res = auto_resolution.auto_resolve(
        tmp_path,
        project.name,
        failure,
        stage="product",
        infer_owner=False,
        files=("projects/foo/posts.yaml",),
    )
    assert res.doctor_decision is True
    assert res.ticket_id
    ticket = incidents.read_ticket(tmp_path, res.ticket_id)
    assert ticket["klass"] == "content_quality"  # NEVER code_defect!
    assert ticket["files"] == []
    assert dev_loop.is_doctor_decision_ticket(ticket) is True
    assert dev_loop.select_next_ticket(tmp_path, {"tickets": {}}, now=NOW) is None


def test_gap3_agy_argv_synced_and_forbidden_zone_remains_locked() -> None:
    assert dev_loop.DEFAULT_AGY_ARGV == agents.AGY.argv
    assert "--dangerously-skip-permissions" in dev_loop.DEFAULT_AGY_ARGV
    assert "--dangerously-skip-permissions" in dev_loop.resolve_agy_argv({})
    for sensitive in (
        "src/healthvideo/workflows/gate_review.py",
        "src/healthvideo/approver_pin.py",
        "src/healthvideo/workflows/package.py",
        "src/healthvideo/workflows/auto_publish.py",
        "src/healthvideo/workflows/dev_loop.py",
        "medical-approval.yaml",
        "video-approval.yaml",
    ):
        assert dev_loop.is_forbidden_path(sensitive) is True


def test_gap3_acceptance_gate_requires_regression_test_and_runs_video_invariants_sequentially(
    tmp_path: Path,
) -> None:
    wt = tmp_path / "wt"
    (wt / "src/healthvideo/workflows").mkdir(parents=True, exist_ok=True)
    (wt / "src/healthvideo/workflows/shorts_plan.py").write_text("# fix\n", encoding="utf-8")

    # 1. Missing regression test -> rejected immediately
    ok_missing, msg_missing = dev_loop.verify_worktree(
        tmp_path,
        wt,
        ["src/healthvideo/workflows/shorts_plan.py"],
        require_regression_test=True,
    )
    assert ok_missing is False
    assert "Thiếu test hồi quy" in msg_missing

    # 2. Empty test file with no test function -> rejected
    empty_test = wt / "tests/workflows/test_empty_fix.py"
    empty_test.parent.mkdir(parents=True, exist_ok=True)
    empty_test.write_text("# placeholder without tests\n", encoding="utf-8")
    ok_empty, msg_empty = dev_loop.verify_worktree(
        tmp_path,
        wt,
        ["src/healthvideo/workflows/shorts_plan.py", "tests/workflows/test_empty_fix.py"],
        require_regression_test=True,
    )
    assert ok_empty is False
    assert "chưa chứa hàm test" in msg_empty

    # 3. Video changes with real doctor-invariant presentationPageFit.test.tsx run strictly sequentially
    (tmp_path / "video/node_modules").mkdir(parents=True, exist_ok=True)
    inv_rel = "video/src/components/r5/presentationPageFit.test.tsx"
    for base in (tmp_path, wt):
        inv_file = base / inv_rel
        inv_file.parent.mkdir(parents=True, exist_ok=True)
        inv_file.write_text("import { it, expect } from 'vitest';\nit('fits', () => expect(true).toBe(true));\n", encoding="utf-8")
    (wt / "video/src/components/r5/PresentationPage.tsx").write_text("export const x = 1;\n", encoding="utf-8")

    steps: list[str] = []

    def fake_runner(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if argv[:2] == ["cmd", "/c"] and len(argv) > 2:
            if argv[2] == "mklink":
                steps.append("mklink")
            elif argv[2] == "rmdir":
                steps.append("rmdir")
        elif "-m" in argv and "pytest" in argv or (len(argv) > 1 and Path(argv[1]).name == dev_loop.PYTEST_HELPER_NAME):
            steps.append("pytest")
        elif "-m" in argv and "ruff" in argv:
            steps.append("ruff")
        elif any("presentationPageFit.test.tsx" in a for a in argv):
            steps.append("vitest_doctor_invariant")
        elif "typecheck" in argv:
            steps.append("tsc_noEmit")
        elif "test" in argv:
            steps.append("vitest_all")
        return subprocess.CompletedProcess(argv, 0, "ok\n", "")

    ok_video, _ = dev_loop.verify_worktree(
        tmp_path,
        wt,
        ["video/src/components/r5/PresentationPage.tsx", inv_rel],
        runner=fake_runner,
        require_regression_test=True,
    )
    assert ok_video is True
    assert steps == [
        "pytest",
        "ruff",
        "mklink",
        "vitest_all",
        "vitest_doctor_invariant",
        "tsc_noEmit",
        "rmdir",
    ]

    # 4. Removing doctor-invariant test fails the gate before running pnpm
    (wt / inv_rel).unlink()
    ok_deleted, msg_deleted = dev_loop.verify_worktree(
        tmp_path,
        wt,
        ["video/src/components/r5/PresentationPage.tsx", "tests/workflows/test_real.py"],
        runner=fake_runner,
        require_regression_test=False,
    )
    assert ok_deleted is False
    assert "presentationPageFit.test.tsx" in msg_deleted


# ===========================================================================
# Gap 4: Headless agent exit-0 auto-denied / permission denial -> configuration
# ===========================================================================


@pytest.mark.parametrize("fixture_name", ["agy-3d45.err", "agy-3d45c.out"])
def test_gap4_real_agy_3d45_logs_classified_as_configuration_even_on_exit_zero(
    tmp_path: Path,
    fixture_name: str,
) -> None:
    raw_log = (FIXTURES / "gap4" / fixture_name).read_text(encoding="utf-8")
    assert failures.is_permission_or_env_denial(raw_log) is True
    # Even when echoed argv includes '--print-timeout', must classify as 'configuration', NEVER 'transient'!
    assert failures.classify_failure(raw_log) == "configuration"
    hint = failures.environment_remediation_hint(raw_log)
    assert "--dangerously-skip-permissions" in hint

    def fake_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            argv,
            0,
            raw_log if fixture_name.endswith(".out") else "",
            raw_log if fixture_name.endswith(".err") else "",
        )

    res = agents.invoke(
        agents.AGY,
        "test prompt",
        cwd=tmp_path,
        log_dir=tmp_path / "logs",
        runner=fake_run,
    )
    assert res.ok is False
    assert res.failure_kind == "configuration"


@pytest.mark.parametrize(
    ("cli", "output"),
    [
        (agents.CODEX, "Tool call rejected: approval required in non-interactive sandbox."),
        (agents.CLAUDE, "Error: permission denied — tool execution was auto-denied in headless mode."),
    ],
)
def test_gap4_codex_and_claude_permission_denials_on_exit_zero_fail_as_configuration(
    tmp_path: Path,
    cli: agents.AgentCli,
    output: str,
) -> None:
    def fake_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, output, "")

    res = agents.invoke(cli, "test", cwd=tmp_path, log_dir=tmp_path / "logs", runner=fake_run)
    assert res.ok is False
    assert res.failure_kind == "configuration"


def test_gap4_runner_incident_dev_loop_immediate_needs_lead_and_audit_recurrence(
    tmp_path: Path,
) -> None:
    err_log = (FIXTURES / "gap4/agy-3d45.err").read_text(encoding="utf-8")
    log_path = tmp_path / "agy-run.log"
    log_path.write_text(err_log, encoding="utf-8")
    slug = "men-gan"
    project = _seed_project(tmp_path, slug, revision="001")

    # 1. runner creates structured agent.environment_permission incident with remediation hint
    result = agents.AgentResult(
        agent="agy",
        ok=False,
        quota_exhausted=False,
        log_path=log_path,
        failure_kind="configuration",
    )
    inc = runner._failure_incident_from_result(project, "revise_product", "f" * 64, result)
    assert inc.code == "agent.environment_permission"
    assert inc.klass == "code_defect"
    assert inc.details and inc.details.get("failure_kind") == "configuration"
    assert "--dangerously-skip-permissions" in inc.message
    assert inc.details.get("remediation")

    # 2. dev_loop.run_once marks immediate needs_lead on exit-0 auto-denied (NO blind round-2 retry!)
    ticket_id = f"{slug}-aaaaaaaaaaaa"
    write_yaml_atomic(
        tmp_path / "topics/dev-tickets" / f"{ticket_id}.yaml",
        {
            "id": ticket_id,
            "slug": slug,
            "revision": "001",
            "station": "shorts_plan",
            "code": "shorts.duration",
            "klass": "code_defect",
            "status": "open",
            "cause": "Fix bug.",
            "incident_key": "a" * 64,
            "opened_at": "2026-12-06T09:00:00+00:00",
            "files": ["src/healthvideo/workflows/shorts_plan.py"],
        },
    )
    write_yaml_atomic(
        tmp_path / "topics/logs" / slug / f"diag-{'a' * 24}.yaml",
        {
            "klass": "code_defect",
            "action": "repair",
            "brief": "Fix shorts_plan.",
            "files": ["src/healthvideo/workflows/shorts_plan.py"],
        },
    )
    git = FakeGitRecorder(worktree_changed=[])
    codex_calls = 0
    agy_calls = 0

    def codex_quota(argv, **kwargs):
        nonlocal codex_calls
        codex_calls += 1
        return subprocess.CompletedProcess(argv, 1, "", "You've hit your usage limit")

    def agy_auto_denied_exit_zero(argv, **kwargs):
        nonlocal agy_calls
        agy_calls += 1
        return subprocess.CompletedProcess(argv, 0, "", err_log)

    outcome = dev_loop.run_once(
        tmp_path,
        now=lambda: NOW,
        runner=git,
        codex_runner=codex_quota,
        agy_runner=agy_auto_denied_exit_zero,
    )
    assert outcome.action == "needs_lead"
    assert "--dangerously-skip-permissions" in outcome.reason
    assert agy_calls == 1  # NO blind retry!
    assert codex_calls == 0  # R3-1: agy runs first and permission denial NEVER burns Codex!
    notices = [m["text"] for m in chat.load(tmp_path, slug) if m["who"] == "coordinator"]
    assert any("--dangerously-skip-permissions" in n for n in notices)

    # 3. Recurrence detection: repeated agent.environment_permission incidents cluster in audit
    for i in range(2):
        ev = runner._failure_incident_from_result(project, "revise_product", f"{i}" * 64, result)
        incidents._record_attempt_at(tmp_path, slug, ev, "failed", NOW - timedelta(minutes=10 - i))
    rec = audit.collect_recurrence(tmp_path, now=NOW)
    assert any(
        c.code == "agent.environment_permission" and c.count >= 2
        for c in rec.clusters
    )


# ===========================================================================
# Round 3 (R3-1, R3-2, R3-3)
# ===========================================================================


def _seed_dev_loop_ticket(root: Path) -> str:
    src = FIXTURES / "gap3/hoc-xuong-ca-nuot-ngay-nam-com-to-cach-chua-meo-hay-tu-day-x-efa322862886.yaml"
    data = read_yaml(src)
    slug = str(data["slug"])
    rev = str(data["revision"])
    _seed_project(root, slug, revision=rev)
    tid = src.stem
    dest = root / "topics/dev-tickets" / src.name
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dest)
    # Seed explicit bounded diag pointing to a clean non-forbidden workflow file
    write_yaml_atomic(
        root / "topics/logs" / slug / f"diag-{str(data['incident_key'])[:24]}.yaml",
        {
            "klass": "code_defect",
            "action": "repair",
            "brief": "Sửa lỗi định tuyến revise_product.",
            "files": ["src/healthvideo/workflows/shorts_plan.py"],
        },
    )
    return tid


def test_r3_1_default_executors_agy_first_and_configurable_via_config_and_env(
    tmp_path: Path,
) -> None:
    assert dev_loop.DEFAULT_EXECUTORS == ("agy", "codex")
    assert dev_loop.DEFAULT_AGY_ARGV == agents.AGY.argv
    assert dev_loop.resolve_executors(tmp_path, env={}) == ("agy", "codex")

    # Config file override
    write_yaml_atomic(dev_loop.config_path(tmp_path), {"executors": ["codex", "agy"]})
    assert dev_loop.resolve_executors(tmp_path, env={}) == ("codex", "agy")

    # Env var takes precedence over config.yaml
    assert dev_loop.resolve_executors(
        tmp_path, env={dev_loop.DEV_LOOP_EXECUTORS_ENV: "agy"}
    ) == ("agy",)
    assert dev_loop.resolve_executors(
        tmp_path, env={dev_loop.DEV_LOOP_EXECUTORS_ENV: "agy,codex"}
    ) == ("agy", "codex")

    # Earlier check: invalid executor name raises ValueError
    with pytest.raises(ValueError, match="Executor dev-loop không hợp lệ"):
        dev_loop.resolve_executors(
            tmp_path, env={dev_loop.DEV_LOOP_EXECUTORS_ENV: "unknown_cli"}
        )

    # Default run_once runs agy FIRST and NEVER calls codex when agy succeeds
    run_root = tmp_path / "default_run"
    _seed_dev_loop_ticket(run_root)
    git = FakeGitRecorder(
        worktree_changed=[
            "src/healthvideo/workflows/shorts_plan.py",
            "tests/workflows/test_shorts_plan.py",
        ]
    )
    calls: list[str] = []

    def agy_ok(argv, **kwargs):
        calls.append("agy")
        assert "--dangerously-skip-permissions" in argv
        assert argv[argv.index("--model") + 1] == "gemini-pro-orchestrator"
        return subprocess.CompletedProcess(argv, 0, "patched by agy", "")

    def codex_never(argv, **kwargs):
        calls.append("codex")
        return subprocess.CompletedProcess(argv, 0, "patched by codex", "")

    outcome = dev_loop.run_once(
        run_root,
        now=lambda: NOW,
        runner=git,
        agy_runner=agy_ok,
        codex_runner=codex_never,
        verify_fn=lambda root, wt, files: (True, "ok"),
        idle_fn=lambda root: (True, None),
        restart_fn=lambda root: (True, "ok"),
        shadow_fn=lambda root, wt: type("ShadowOk", (), {"ok": True})(),
        require_regression_test=True,
    )
    assert outcome.action == "merged_and_closed"
    assert calls == ["agy"]
    assert "agy -> codex" in dev_loop.format_status(run_root)


def test_r3_1_agy_quota_or_failure_falls_back_to_codex_while_permission_denial_never_burns_codex(
    tmp_path: Path,
) -> None:
    err_log = (FIXTURES / "gap4/agy-3d45.err").read_text(encoding="utf-8")

    # Case A: agy hits quota -> falls back to codex and closes ticket
    root_quota = tmp_path / "quota"
    _seed_dev_loop_ticket(root_quota)
    git_q = FakeGitRecorder(
        worktree_changed=[
            "src/healthvideo/workflows/shorts_plan.py",
            "tests/workflows/test_shorts_plan.py",
        ]
    )
    calls_q: list[str] = []
    out_q = dev_loop.run_once(
        root_quota,
        now=lambda: NOW,
        runner=git_q,
        agy_runner=lambda argv, **kw: (calls_q.append("agy"), subprocess.CompletedProcess(argv, 1, "", "RESOURCE_EXHAUSTED"))[1],
        codex_runner=lambda argv, **kw: (calls_q.append("codex"), subprocess.CompletedProcess(argv, 0, "codex fixed", ""))[1],
        verify_fn=lambda root, wt, files: (True, "ok"),
        idle_fn=lambda root: (True, None),
        restart_fn=lambda root: (True, "ok"),
        shadow_fn=lambda root, wt: type("ShadowOk", (), {"ok": True})(),
        require_regression_test=True,
    )
    assert out_q.action == "merged_and_closed"
    assert calls_q == ["agy", "codex"]
    assert dev_loop.load_ledger(root_quota)["agy_retry_after"] is not None

    # Case B: agy fails (rc=1, not quota) -> falls back to codex and closes ticket
    root_fail = tmp_path / "fail"
    _seed_dev_loop_ticket(root_fail)
    git_f = FakeGitRecorder(
        worktree_changed=[
            "src/healthvideo/workflows/shorts_plan.py",
            "tests/workflows/test_shorts_plan.py",
        ]
    )
    calls_f: list[str] = []
    out_f = dev_loop.run_once(
        root_fail,
        now=lambda: NOW,
        runner=git_f,
        agy_runner=lambda argv, **kw: (calls_f.append("agy"), subprocess.CompletedProcess(argv, 1, "", "internal error"))[1],
        codex_runner=lambda argv, **kw: (calls_f.append("codex"), subprocess.CompletedProcess(argv, 0, "codex fixed", ""))[1],
        verify_fn=lambda root, wt, files: (True, "ok"),
        idle_fn=lambda root: (True, None),
        restart_fn=lambda root: (True, "ok"),
        shadow_fn=lambda root, wt: type("ShadowOk", (), {"ok": True})(),
        require_regression_test=True,
    )
    assert out_f.action == "merged_and_closed"
    assert calls_f == ["agy", "codex"]

    # Case C: agy hits permission denial (real agy-3d45.err on exit 0) -> immediate needs_lead, 0 codex calls!
    root_perm = tmp_path / "perm"
    _seed_dev_loop_ticket(root_perm)
    git_p = FakeGitRecorder(worktree_changed=[])
    calls_p: list[str] = []
    out_p = dev_loop.run_once(
        root_perm,
        now=lambda: NOW,
        runner=git_p,
        agy_runner=lambda argv, **kw: (calls_p.append("agy"), subprocess.CompletedProcess(argv, 0, "", err_log))[1],
        codex_runner=lambda argv, **kw: (calls_p.append("codex"), subprocess.CompletedProcess(argv, 0, "should not run", ""))[1],
    )
    assert out_p.action == "needs_lead"
    assert calls_p == ["agy"]
    assert "--dangerously-skip-permissions" in out_p.reason


def test_r3_2_run_queue_and_dev_loop_sweep_real_45c13deabcc3_on_paused_project_without_unpausing(
    tmp_path: Path,
) -> None:
    from datetime import date

    from healthvideo.domain.queue import QueueEntry
    from healthvideo.storage.queue import add_to_queue

    src_ticket = FIXTURES / "gap3/uong-1-vien-c-sui-moi-ngay-tang-de-khang-hay-tu-nuoi-soi-can-45c13deabcc3.yaml"
    ticket_data = read_yaml(src_ticket)
    slug = str(ticket_data["slug"])
    rev_id = str(ticket_data["revision"])
    tid = src_ticket.stem

    def _setup_paused_case(base: Path) -> Path:
        add_to_queue(base, QueueEntry(slug=slug, title="C sủi", question="C sủi?", added=date(2026, 12, 1)))
        project = _seed_project(base, slug, revision=rev_id, state=WorkflowState.PRODUCTION_IN_PROGRESS)
        rev = project / "revisions" / rev_id
        # Exhausted review budget (10/10, 0 grants)
        write_yaml_atomic(
            rev / review_budget.LEDGER,
            {
                "version": 1,
                "stages": {
                    "product": [
                        {"event_id": f"e{i}", "recorded_result": {"round": i, "passed": False}}
                        for i in range(1, 11)
                    ]
                },
            },
        )
        # Pause the project explicitly
        paused_file = base / "topics/logs" / slug / runner.PAUSED_FILE
        write_yaml_atomic(paused_file, {"paused_at": "2026-12-06T10:00:00+00:00", "by": "doctor"})
        # Copy real misclassified ticket 45c13deabcc3
        dest = base / "topics/dev-tickets" / src_ticket.name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_ticket, dest)
        return project

    # 1. Factory run_queue(once=True) sweeps 45c13deabcc3 even though project is paused
    r_factory = tmp_path / "factory_run"
    proj_f = _setup_paused_case(r_factory)
    assert any(v.code == audit.CODE_REVIEW_BUDGET_DEV_TICKET for v in audit.audit_root(r_factory, now=NOW).violations)
    assert runner.is_project_paused(r_factory, slug) is True

    deps = runner.RunDeps(
        create_project=lambda *a, **kw: proj_f,
        read_state=lambda p: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda p: None,
        python_steps={},
        changed_code_paths=lambda p: [],
        invoke=lambda *a, **kw: pytest.fail("Paused project must not invoke any agent"),
    )
    runner.run_queue(r_factory, deps, once=True)

    t_after_f = incidents.read_ticket(r_factory, tid)
    assert t_after_f["status"] == "obsolete"  # NOT 'fixed', NOT 'open'
    assert t_after_f.get("fixed_at") is None
    assert "bác sĩ" in str(t_after_f.get("obsolete_reason") or "").lower()
    assert incidents.open_tickets(r_factory) == []
    assert runner.is_project_paused(r_factory, slug) is True  # NEVER unpaused!
    assert review_budget.review_budget_status(proj_f / "revisions" / rev_id, "product")["grants"] == []  # NO extra rounds!
    assert not any(v.code == audit.CODE_REVIEW_BUDGET_DEV_TICKET for v in audit.audit_root(r_factory, now=NOW).violations)

    # 2. dev_loop.run_once ALSO sweeps 45c13deabcc3 on paused project without unpausing
    r_dev = tmp_path / "dev_run"
    proj_d = _setup_paused_case(r_dev)
    outcome = dev_loop.run_once(r_dev, now=lambda: NOW, runner=FakeGitRecorder())
    assert outcome.action == "idle"
    t_after_d = incidents.read_ticket(r_dev, tid)
    assert t_after_d["status"] == "obsolete"
    assert runner.is_project_paused(r_dev, slug) is True
    assert review_budget.review_budget_status(proj_d / "revisions" / rev_id, "product")["grants"] == []
    assert not any(v.code == audit.CODE_REVIEW_BUDGET_DEV_TICKET for v in audit.audit_root(r_dev, now=NOW).violations)


def test_r3_3_real_pyh001_wait_dependency_clears_when_medical_approval_valid_without_touching_gate_or_state(
    tmp_path: Path,
) -> None:
    from healthvideo.domain.gate_review import GateApprovalRecord, GateKind
    from healthvideo.workflows import gate_review, script_review

    fx = read_yaml(FIXTURES / "r3/pyh001_wait_dependency.yaml")
    slug = str(fx["slug"])
    proj_meta = fx["project"]
    rev_id = str(proj_meta["active_revision"])
    wait_row = fx["wait_dependency_journal_row"]

    project = _seed_project(
        tmp_path,
        slug,
        revision=rev_id,
        state=WorkflowState.AWAITING_VIDEO_REVIEW,
    )
    rev = project / "revisions" / rev_id

    # Seed minimal valid medical-reviewed artifacts + valid medical-approval.yaml (used_spoken_v2)
    write_yaml_atomic(
        rev / "script/script.yaml",
        {
            "schema_version": 1,
            "title": "Gạo lứt muối mè",
            "lines": [{"id": "N01", "text": "Lời đọc đã duyệt.", "claim_ids": ["C01"]}],
        },
    )
    write_yaml_atomic(
        rev / "evidence/ledger.yaml",
        {
            "schema_version": 1,
            "claims": [{"id": "C01", "text": "Khẳng định đã duyệt.", "sources": ["S01"]}],
            "records": [{"id": "S01", "title": "Nguồn chuẩn", "url": "https://example.org/s01"}],
        },
    )
    write_yaml_atomic(
        rev / "storyboard/storyboard.yaml",
        {
            "schema_version": 2,
            "scenes": [
                {
                    "id": "S01",
                    "script_line_id": "N01",
                    "narration": "Lời đọc đã duyệt.",
                    "visual": "whiteboard",
                }
            ],
        },
    )
    write_yaml_atomic(rev / "renders/render-manifest.json", {"version": 4})
    med_hashes = gate_review.hash_reviewed_artifacts(gate_review.medical_reviewed_paths(rev))
    med_record = GateApprovalRecord(
        kind=GateKind.MEDICAL,
        reviewer="doctor",
        reviewed_at=datetime(2026, 12, 5, 10, 0, 0, tzinfo=UTC),
        artifact_hashes=med_hashes,
        hash_scheme="used_spoken_v2",
        note="Đã duyệt y khoa.",
    )
    med_path = rev / gate_review.MEDICAL_APPROVAL_ARTIFACT
    write_yaml_atomic(med_path, med_record.model_dump(mode="json"))

    # Also mark script + video review passed so next_action stays cleanly at await_gate (video)
    write_yaml_atomic(
        rev / script_review.LOG,
        {
            "version": 1,
            "submitted": 1,
            "rounds": [
                {
                    "round": 1,
                    "script_sha256": script_review.script_hash(project),
                    "passed": True,
                    "scores": dict.fromkeys(script_review.CRITERIA, 8),
                    "issues": [],
                    "summary": "Đạt.",
                }
            ],
        },
    )
    write_yaml_atomic(
        rev / product_review.LOG,
        {
            "version": 1,
            "submitted": 1,
            "rounds": [
                {
                    "round": 1,
                    "render_sha256": product_review.render_hash(project),
                    "passed": True,
                    "scores": dict.fromkeys(product_review.CRITERIA, 8),
                    "issues": [],
                    "summary": "Đạt.",
                }
            ],
        },
    )

    # Seed exact real wait_dependency journal row from PYH-001 rev 004 into holds.yaml
    holds_file = holds.path_for(tmp_path, slug)
    holds.set_section(holds_file, "journal", {"version": 1, "incidents": [wait_row]})

    project_yaml_before = (project / "project.yaml").read_bytes()
    med_approval_before = med_path.read_bytes()

    # 1. BEFORE: audit detects exact CODE_WAIT_DEPENDENCY_SATISFIED on PYH-001 rev 004 shorts_plan
    rep_before = audit.audit_root(tmp_path, now=NOW)
    wait_viols = [v for v in rep_before.violations if v.code == audit.CODE_WAIT_DEPENDENCY_SATISFIED]
    assert len(wait_viols) == 1
    assert wait_viols[0].station == "shorts_plan"
    assert wait_viols[0].details["missing_file"] == "reviews/medical-approval.yaml"

    # 2. Fail-closed guard: if medical-approval.yaml has invalid/tampered hash, MUST NOT clear!
    tampered_path = tmp_path / "tampered_check"
    shutil.copytree(tmp_path / "projects", tampered_path / "projects")
    shutil.copytree(tmp_path / "topics", tampered_path / "topics")
    bad_med = tampered_path / "projects" / slug / "revisions" / rev_id / gate_review.MEDICAL_APPROVAL_ARTIFACT
    bad_data = read_yaml(bad_med)
    bad_data["artifact_hashes"]["script/script.yaml"] = "0" * 64
    write_yaml_atomic(bad_med, bad_data)
    assert repair_service.reconcile_satisfied_wait_dependencies(tampered_path, slug) == []

    # 3. Reconcile via Round 1 stale-reconciliation mechanism clears the satisfied wait_dependency
    result = repair_service.reconcile_stale_repair_incident(tmp_path, slug)
    assert result is not None
    assert wait_row["key"] in result["cleared_wait_dependencies"]

    # Audit is now clean of CODE_WAIT_DEPENDENCY_SATISFIED
    rep_after = audit.audit_root(tmp_path, now=NOW)
    assert not any(v.code == audit.CODE_WAIT_DEPENDENCY_SATISFIED for v in rep_after.violations)

    # Journal row retains history with explicit release, reason, and evidence
    journal_after = incidents._read_journal(tmp_path / "topics/logs" / slug / "incidents.yaml")
    updated_row = next(r for r in journal_after["incidents"] if r["key"] == wait_row["key"])
    assert len(updated_row["releases"]) == 1
    assert updated_row["releases"][0]["why"] == "input_changed"
    assert updated_row["decision"]["resolved_reason"] == "dependency_satisfied"
    assert any("reviews/medical-approval.yaml" in ev and "valid" in ev for ev in updated_row["decision"]["resolved_evidence"])

    # State, gate approval file, and next_action MUST remain completely untouched!
    assert (project / "project.yaml").read_bytes() == project_yaml_before
    assert med_path.read_bytes() == med_approval_before
    act = decision.next_action(tmp_path, slug, now=NOW)
    assert act.kind == "await_gate" and act.gate == "video"

    # 4. Earlier check: dispatching shorts_plan once inputs exist immediately clears prior wait_dependency
    early_root = tmp_path / "early_dispatch"
    _seed_project(early_root, slug, revision=rev_id, state=WorkflowState.MEDICALLY_APPROVED)
    wait_inc = incidents.Incident(
        revision=rev_id,
        station="shorts_plan",
        code="missing_inputs",
        target=incidents.Target(file="posts/shorts-plan.yaml"),
        input_hash="1" * 64,
        klass="deterministic_data",
        message="reviews/medical-approval.yaml",
    )
    d_wait = incidents.dispatch_decide(
        early_root, slug, wait_inc, missing_inputs=("reviews/medical-approval.yaml",), now=NOW,
    )
    assert d_wait.action == "wait_dependency"
    run_inc = incidents.Incident(
        revision=rev_id,
        station="shorts_plan",
        code="dispatch",
        target=incidents.Target(file="posts/shorts-plan.yaml"),
        input_hash="2" * 64,
        klass="deterministic_data",
        message="run shorts_plan",
    )
    d_run = incidents.dispatch_decide(early_root, slug, run_inc, now=NOW + timedelta(seconds=5))
    assert d_run.action == "run"
    early_journal = incidents._read_journal(early_root / "topics/logs" / slug / "incidents.yaml")
    old_wait = next(r for r in early_journal["incidents"] if r["key"] == wait_inc.key())
    assert len(old_wait["releases"]) == 1
    assert old_wait["decision"]["resolved_reason"] == "station_dispatched"


# ===========================================================================
# Round 4 — Clear awaiting_dev holds & blocks atomically when tickets close
# ===========================================================================


def test_r4_real_pyh006_sweep_and_reconcile_clear_awaiting_dev_dispatch_and_block_without_unpausing(
    tmp_path: Path,
) -> None:
    """Real 006 holds + ticket 45c13deabcc3: run_queue & dev_loop leave 0 hold_without_exit and stay paused."""
    from datetime import date

    from healthvideo.domain.queue import QueueEntry
    from healthvideo.storage.queue import add_to_queue

    src_ticket = FIXTURES / "gap3/uong-1-vien-c-sui-moi-ngay-tang-de-khang-hay-tu-nuoi-soi-can-45c13deabcc3.yaml"
    fx = read_yaml(FIXTURES / "r4/pyh006_awaiting_dev_holds.yaml")
    slug = str(fx["slug"])
    rev_id = str(fx["revision"])
    tid = src_ticket.stem

    def _setup_real_006(base: Path, *, already_obsolete: bool = False) -> tuple[Path, Path, Path]:
        add_to_queue(base, QueueEntry(slug=slug, title="C sủi", question="C sủi?", added=date(2026, 11, 25)))
        project = _seed_project(base, slug, revision=rev_id, state=WorkflowState.PRODUCTION_IN_PROGRESS)
        rev = project / "revisions" / rev_id
        write_yaml_atomic(
            rev / review_budget.LEDGER,
            {
                "version": 1,
                "stages": {
                    "product": [
                        {"event_id": f"e{i}", "recorded_result": {"round": i, "passed": False}}
                        for i in range(1, 11)
                    ]
                },
            },
        )
        logs_dir = base / "topics/logs" / slug
        logs_dir.mkdir(parents=True, exist_ok=True)
        paused_file = logs_dir / runner.PAUSED_FILE
        write_yaml_atomic(paused_file, fx["paused"])
        # Seed exact real holds.yaml sections (repair awaiting_dev + dispatch await_dev + block) + blocked.txt
        hold_path = holds.path_for(base, slug)
        with holds.edit(hold_path) as ledger:
            ledger["repair"] = dict(fx["repair"])
            ledger["block"] = dict(fx["block"])
            ledger["dispatch"] = dict(fx["dispatch"])
        blocked_txt = logs_dir / "blocked.txt"
        assert blocked_txt.is_file()

        ticket_data = read_yaml(src_ticket)
        if already_obsolete:
            ticket_data["status"] = "obsolete"
            ticket_data["obsolete_at"] = "2026-12-09T16:42:45.990918+00:00"
            ticket_data["obsolete_reason"] = "Hết lượt chấm là quyết định của bác sĩ; không dùng phiếu kỹ thuật."
        dest = base / "topics/dev-tickets" / src_ticket.name
        write_yaml_atomic(dest, ticket_data)
        return project, paused_file, blocked_txt

    def _assert_clean_and_paused(base: Path, project: Path, paused_before: bytes, blocked_txt: Path) -> None:
        t_after = incidents.read_ticket(base, tid)
        assert t_after["status"] == "obsolete"
        assert t_after.get("fixed_at") is None
        assert incidents.open_tickets(base) == []

        hp = holds.path_for(base, slug)
        repair_after = holds.read_repair(hp)
        assert repair_after["phase"] == "resolved"
        assert "dev_ticket" not in repair_after
        assert repair_after["attempts"] == fx["repair"]["attempts"]
        assert repair_after["playbook_auto_counts"] == fx["repair"]["playbook_auto_counts"]
        assert holds.read(hp, "dispatch") is None
        assert holds.block(base, slug) is None
        assert not blocked_txt.exists()

        # Paused file and review budget MUST be untouched (no extra rounds, never unpaused)
        assert runner.is_project_paused(base, slug) is True
        assert (base / "topics/logs" / slug / runner.PAUSED_FILE).read_bytes() == paused_before
        budget_status = review_budget.review_budget_status(project / "revisions" / rev_id, "product")
        assert budget_status["used"] == 10
        assert budget_status["grants"] == []

        # Audit invariant: ZERO hold_without_exit and ZERO review_budget_dev_ticket
        rep = audit.audit_root(base, now=NOW)
        assert not any(v.code == audit.CODE_HOLD_WITHOUT_EXIT for v in rep.violations)
        assert not any(v.code == audit.CODE_REVIEW_BUDGET_DEV_TICKET for v in rep.violations)

    # Case 1: Open 45c13deabcc3 + real 006 holds -> run_queue sweeps ticket AND clears holds/block atomically
    r_open = tmp_path / "open_run"
    proj_o, paused_o, blocked_o = _setup_real_006(r_open, already_obsolete=False)
    paused_bytes_o = paused_o.read_bytes()
    rep_before_o = audit.audit_root(r_open, now=NOW)
    assert any(v.code == audit.CODE_REVIEW_BUDGET_DEV_TICKET for v in rep_before_o.violations)

    deps_o = runner.RunDeps(
        create_project=lambda *a, **kw: proj_o,
        read_state=lambda p: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda p: None,
        python_steps={},
        changed_code_paths=lambda p: [],
        invoke=lambda *a, **kw: pytest.fail("Paused 006 must never invoke any agent"),
    )
    runner.run_queue(r_open, deps_o, once=True)
    _assert_clean_and_paused(r_open, proj_o, paused_bytes_o, blocked_o)

    # Case 2: Already-obsolete 45c13deabcc3 + dangling awaiting_dev hold (exact post-R3 live 006 state)
    r_post_r3 = tmp_path / "post_r3_dangling"
    proj_p, paused_p, blocked_p = _setup_real_006(r_post_r3, already_obsolete=True)
    paused_bytes_p = paused_p.read_bytes()
    rep_before_p = audit.audit_root(r_post_r3, now=NOW)
    assert any(
        v.code == audit.CODE_HOLD_WITHOUT_EXIT and v.slug == slug
        for v in rep_before_p.violations
    )

    deps_p = runner.RunDeps(
        create_project=lambda *a, **kw: proj_p,
        read_state=lambda p: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda p: None,
        python_steps={},
        changed_code_paths=lambda p: [],
        invoke=lambda *a, **kw: pytest.fail("Paused 006 must never invoke any agent"),
    )
    runner.run_queue(r_post_r3, deps_p, once=True)
    _assert_clean_and_paused(r_post_r3, proj_p, paused_bytes_p, blocked_p)

    # Case 3: dev_loop.run_once also leaves 0 hold_without_exit and 0 review_budget_dev_ticket
    r_dev = tmp_path / "dev_run"
    proj_d, paused_d, blocked_d = _setup_real_006(r_dev, already_obsolete=False)
    paused_bytes_d = paused_d.read_bytes()
    out = dev_loop.run_once(r_dev, now=lambda: NOW, runner=FakeGitRecorder())
    assert out.action == "idle"
    _assert_clean_and_paused(r_dev, proj_d, paused_bytes_d, blocked_d)


def test_r4_shared_clear_ticket_holds_cleans_superseded_and_fixed_paths_atomically(
    tmp_path: Path,
) -> None:
    """Single shared cleanup cleans repair/dispatch/block on superseded (R1) and awaiting_dev/dispatch on fixed."""
    slug = "nghi-phoi-nhiem-hiv-rach-bao-cao-su-dam-kim-tiem-72-gio-vang"

    # 1. Superseded path (Round 1): reconcile_superseded_tickets clears ticket + repair + dispatch + block + blocked.txt
    r_sup = tmp_path / "superseded_path"
    proj_s = _seed_project(r_sup, slug, revision="001", state=WorkflowState.PRODUCTION_IN_PROGRESS)
    sb_file = proj_s / "revisions/001/storyboard/storyboard.yaml"
    write_yaml_atomic(sb_file, {"schema_version": 2, "scenes": [{"id": "S01", "narration": "v1"}]})
    inc_s = incidents.Incident(
        revision="001",
        station="storyboard_design",
        code="r5.presentation",
        target=incidents.Target(file="storyboard/storyboard.yaml", scene="S01"),
        input_hash="a" * 64,
        klass="code_defect",
        message="Lỗi cũ đã thay file",
    )
    t_path_s = incidents.open_ticket(r_sup, slug, inc_s, cause="Lỗi cũ đã thay file")
    t_id_s = t_path_s.stem
    # Modify target storyboard file after opening ticket -> target_sha256 diverges -> triggers superseding
    write_yaml_atomic(sb_file, {"schema_version": 2, "scenes": [{"id": "S01", "narration": "v2-updated"}]})

    hp_s = holds.path_for(r_sup, slug)
    with holds.edit(hp_s) as ledger:
        ledger["repair"] = {
            "revision": "001",
            "attempts": 3,
            "phase": "awaiting_dev",
            "dev_ticket": f"topics/dev-tickets/{t_id_s}.yaml",
            "incident_key": inc_s.key(),
            "playbook_auto_counts": {"k": 1},
        }
        ledger["dispatch"] = {
            "incident_key": inc_s.key(),
            "station": "storyboard_design",
            "fingerprint": "a" * 64,
            "owner": "dev",
            "kind": "await_dev",
            "exit": {"ticket": t_id_s},
            "reason": "Chờ dev",
        }
        ledger["block"] = {
            "reason": "Chờ dev lead sửa code: Lỗi cũ đã thay file\n",
            "mtime_ns": 1,
            "incident": {
                "revision": "001",
                "station": "storyboard_design",
                "code": "r5.presentation",
                "target": {"file": "storyboard/storyboard.yaml", "scene": "S01", "shot": None, "clip": None, "field": None},
                "input_hash": "a" * 64,
                "klass": "code_defect",
                "message": "Lỗi cũ đã thay file",
                "evidence": [],
            },
        }
    blocked_s = r_sup / "topics/logs" / slug / "blocked.txt"
    assert blocked_s.is_file()

    rows = repair_service.reconcile_superseded_tickets(r_sup, slug)
    assert len(rows) == 1 and rows[0]["ticket_id"] == t_id_s
    assert incidents.read_ticket(r_sup, t_id_s)["status"] == "superseded"
    repair_s = holds.read_repair(hp_s)
    assert repair_s["phase"] == "resolved"
    assert "dev_ticket" not in repair_s
    assert t_id_s in repair_s["superseded_tickets"]
    assert repair_s["playbook_auto_counts"] == {"k": 1}
    assert holds.read(hp_s, "dispatch") is None
    assert holds.block(r_sup, slug) is None
    assert not blocked_s.exists()
    rep_s = audit.audit_root(r_sup, now=NOW)
    assert not any(v.code == audit.CODE_HOLD_WITHOUT_EXIT for v in rep_s.violations)
    assert not any(v.code == audit.CODE_STALE_TICKET_OR_HOLD for v in rep_s.violations)

    # 2. Fixed path: close_ticket clears awaiting_dev + dispatch in the same operation (0 hold_without_exit)
    r_fix = tmp_path / "fixed_path"
    _seed_project(r_fix, slug, revision="001", state=WorkflowState.PRODUCTION_IN_PROGRESS)
    inc_f = incidents.Incident(
        revision="001",
        station="produce",
        code="remotion.render_failed",
        target=incidents.Target(file="renders"),
        input_hash="b" * 64,
        klass="code_defect",
        message="Lỗi render",
    )
    t_path_f = incidents.open_ticket(r_fix, slug, inc_f, cause="Lỗi render")
    t_id_f = t_path_f.stem
    hp_f = holds.path_for(r_fix, slug)
    with holds.edit(hp_f) as ledger:
        ledger["repair"] = {
            "revision": "001",
            "attempts": 2,
            "phase": "awaiting_dev",
            "dev_ticket": f"topics/dev-tickets/{t_id_f}.yaml",
            "incident_key": inc_f.key(),
        }
        ledger["dispatch"] = {
            "incident_key": inc_f.key(),
            "station": "produce",
            "fingerprint": "b" * 64,
            "owner": "dev",
            "kind": "await_dev",
            "exit": {"ticket": t_id_f},
            "reason": "Chờ dev",
        }

    incidents.close_ticket(r_fix, t_id_f, commit="abc1234")
    repair_f = holds.read_repair(hp_f)
    assert repair_f["phase"] == "retry_requested"
    assert "dev_ticket" not in repair_f
    assert repair_f["resolved_ticket"] == t_id_f
    assert holds.read(hp_f, "dispatch") is None
    rep_f = audit.audit_root(r_fix, now=NOW)
    assert not any(v.code == audit.CODE_HOLD_WITHOUT_EXIT for v in rep_f.violations)
