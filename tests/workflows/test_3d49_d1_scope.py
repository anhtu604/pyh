"""Regression tests for 3D.49: D1 scene attribution, pre-render visibility, post-revise gate, and FLUX request flow."""

from __future__ import annotations

import json
import os
import shutil
import struct
import zlib
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from healthvideo import agents
from healthvideo.domain.gate_review import GateApprovalRecord, GateKind
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.domain.quality_standards import (
    FrameInterval,
    QualityReport,
    QualityShotInterval,
    ShotStatistics,
)
from healthvideo.domain.queue import QueueEntry
from healthvideo.render import quality as r5_quality
from healthvideo.render import timing as timing_mod
from healthvideo.storage.files import read_yaml, sha256_file, write_yaml_atomic
from healthvideo.storage.project_layout import resolve_project_layout
from healthvideo.storage.queue import add_to_queue
from healthvideo.workflows import (
    auto_resolution,
    conference_run,
    decision,
    dev_loop,
    gate_review,
    holds,
    incidents,
    product_review,
    repair_service,
    runner,
    storyboard_design,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures/3d49"
SLUG = "hoc-xuong-ca-nuot-ngay-nam-com-to-cach-chua-meo-hay-tu-day-x"
REVISION = "002"
NOW = datetime(2026, 12, 10, 2, 30, 0, tzinfo=UTC)

ZERO_TEXT_SCENES = ("S01", "S02", "S08", "S10", "S11", "S30")
EXPECTED_D1_ORDER = ["S31", "S37", "S32", "S43", "S33", "S15"]
# 3D.52: the unified presentation contract also predicts the motion QA. S01 and S30
# were measured static in the real PYH-002 r002 render (reviews/motion-report.json);
# the contract now reports them before rendering. They are motion-only, not D1.
EXPECTED_MOTION_ONLY = {"S01", "S30"}
MOTION_RULE = "r5.motion.static_estimate"


def _minimal_png_bytes(index: int = 0) -> bytes:
    def _chunk(tag: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)

    r = (index * 53 + 11) & 0xFF
    g = (index * 97 + 23) & 0xFF
    b = (index * 193 + 37) & 0xFF
    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes([0, r, g, b, 255]))
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


def _seed_3d49_project(
    root: Path,
    *,
    with_real_timing: bool = True,
    with_s01_placeholder: bool = False,
    with_product_round: bool = False,
    state: WorkflowState = WorkflowState.PRODUCTION_IN_PROGRESS,
) -> tuple[Path, Path]:
    storyboard_design.clear_r5_analysis_cache()
    add_to_queue(
        root,
        QueueEntry(
            slug=SLUG,
            title="Hóc xương cá: đẩy xuống có phải là lấy ra?",
            question="Nắm cơm ấy lấy xương ra hay làm xương cắm sâu hơn?",
            added=date(2026, 12, 5),
        ),
    )
    project = root / "projects" / SLUG
    rev = project / "revisions" / REVISION
    rev.mkdir(parents=True, exist_ok=True)
    write_yaml_atomic(
        project / "project.yaml",
        {
            "schema_version": "2.0",
            "slug": SLUG,
            "language": "vi",
            "content_profile": "explain_first_v1",
            "active_revision": REVISION,
            "state": state.value,
        },
    )
    (rev / "storyboard").mkdir(parents=True, exist_ok=True)
    (rev / "script").mkdir(parents=True, exist_ok=True)
    (rev / "assets").mkdir(parents=True, exist_ok=True)
    (rev / "evidence").mkdir(parents=True, exist_ok=True)

    sb_data = read_yaml(FIXTURES / "storyboard.yaml")
    if with_s01_placeholder:
        ph_shots = read_yaml(FIXTURES / "s01-placeholder-shots.yaml")["shots"]
        sb_data["scenes"][0]["shots"] = ph_shots
    script_data = read_yaml(FIXTURES / "script.yaml")
    am_data = read_yaml(FIXTURES / "asset-manifest.yaml")

    svg_bytes = (
        b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
        b'<rect width="100" height="100"/></svg>\n'
    )
    for idx, asset in enumerate(am_data["assets"], start=1):
        target = rev / asset["path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        raw = svg_bytes if target.suffix == ".svg" else _minimal_png_bytes(idx)
        target.write_bytes(raw)
        if asset.get("sha256") is not None:
            asset["sha256"] = sha256_file(target)

    write_yaml_atomic(rev / "storyboard/storyboard.yaml", sb_data)
    write_yaml_atomic(rev / "script/script.yaml", script_data)
    write_yaml_atomic(rev / "assets/asset-manifest.yaml", am_data)
    shutil.copy2(FIXTURES / "ledger.yaml", rev / "evidence/ledger.yaml")
    write_yaml_atomic(rev / "workflow/standards.yaml", {"quality_standard": {"profile": "r5_v1"}})

    if with_real_timing:
        # Stored outside ``renders/``/``audio/`` because .gitignore drops those fixture dirs.
        timing = FIXTURES / "real-timing"
        (rev / "renders/audio").mkdir(parents=True, exist_ok=True)
        shutil.copy2(timing / "scene-timing.json", rev / "renders/scene-timing.json")
        shutil.copytree(timing / "alignment", rev / "renders/audio/alignment", dirs_exist_ok=True)

    med_hashes = gate_review.hash_reviewed_artifacts(
        gate_review.medical_reviewed_paths(rev),
        hash_scheme="used_spoken_v2",
        revision_root=rev,
    )
    med_record = GateApprovalRecord(
        kind=GateKind.MEDICAL,
        reviewer="doctor",
        reviewed_at=datetime(2026, 12, 5, 10, 0, 0, tzinfo=UTC),
        artifact_hashes=med_hashes,
        hash_scheme="used_spoken_v2",
        note="Đã duyệt y khoa rev 002.",
    )
    write_yaml_atomic(
        rev / gate_review.MEDICAL_APPROVAL_ARTIFACT,
        med_record.model_dump(mode="json"),
    )

    if with_product_round:
        (rev / "renders").mkdir(parents=True, exist_ok=True)
        (rev / product_review.RENDER_MANIFEST).write_text(
            json.dumps({"version": 1, "input_hash": "1" * 64}),
            encoding="utf-8",
        )
        (rev / "renders/video.mp4").write_bytes(b"mp4-placeholder")
        render_sha = product_review.render_hash(project)
        write_yaml_atomic(
            rev / product_review.LOG,
            {
                "version": 1,
                "submitted": 0,
                "rounds": [
                    {
                        "round": 1,
                        "render_sha256": render_sha,
                        "passed": False,
                        "scores": {**dict.fromkeys(product_review.CRITERIA, 8), "hinh_ro": 6},
                        "summary": "S08 cần điều chỉnh nhãn.",
                        "issues": [
                            {
                                "issue_id": "PR1-01",
                                "at": "S08",
                                "criterion": "hinh_ro",
                                "kind": "defect",
                                "problem": "Nhãn sơ đồ S08 cần tách rõ.",
                                "fix": "Tách nhãn rõ hơn trong cảnh S08.",
                                "fixable": True,
                                "edits": [],
                            }
                        ],
                        "snapshot": {
                            f"projects/{SLUG}/revisions/{REVISION}/storyboard/storyboard.yaml": (
                                (rev / "storyboard/storyboard.yaml").read_text(encoding="utf-8")
                            )
                        },
                    }
                ],
            },
        )
    return project, rev


def _add_fresh_flux_recipes(rev: Path, scenes: list[str]) -> None:
    """Attach one dedicated new FLUX recipe per scene in ``scenes`` without reusing old assets."""
    sb_path = rev / "storyboard/storyboard.yaml"
    am_path = rev / "assets/asset-manifest.yaml"
    sb = read_yaml(sb_path)
    am = read_yaml(am_path)
    by_id = {sc["id"]: sc for sc in sb["scenes"]}
    for idx, sid in enumerate(scenes, start=1):
        new_rel = f"assets/illustrations/{sid.lower()}-fresh-3d49-{idx}.png"
        am["assets"].append(
            {
                "path": new_rel,
                "kind": "illustration",
                "semantic": False,
                "classification_reason": f"Minh họa bối cảnh đời thường mới cho {sid}.",
                "sha256": None,
                "prompt": f"Clean flat 2D Vietnamese daily health illustration for {sid}, no text.",
                "seed": 62000 + idx,
                "source": "generated:flux2-klein-4b",
                "license": "Apache-2.0",
                "creator": "PYH / FLUX.2 klein 4B",
                "revision": REVISION,
                "rights_required": False,
                "storyboard_role": "whiteboard",
            }
        )
        scene = by_id[sid]
        scene["visual_assets"] = [*(scene.get("visual_assets") or []), {"path": new_rel, "role": "whiteboard"}]
        for shot in scene.get("shots") or []:
            if shot.get("kind") != "mechanism" and shot.get("component") in {"StoryShot", "TakeawayCard"}:
                shot["asset_paths"] = [new_rel]
                break
    write_yaml_atomic(am_path, am)
    write_yaml_atomic(sb_path, sb)


# ===========================================================================
# Test 1: D1 finding contains ONLY contributing scenes in descending seconds
# ===========================================================================


def test_1_d1_finding_lists_only_contributing_scenes_in_descending_order_and_bounded_message(
    tmp_path: Path,
) -> None:
    _project, rev = _seed_3d49_project(tmp_path, with_real_timing=True, with_s01_placeholder=False)

    findings = storyboard_design.r5_contract_findings(rev)
    d1_rows = [row for row in findings if row.get("rule") == "r5.d1.text_fraction"]
    assert len(d1_rows) == 1
    d1 = d1_rows[0]

    # Exact descending seconds order: S31 13.5s > S37 13.4s > S32 10.9s > S43 8.2s > S33 6.5s > S15 4.9s
    assert d1["scenes"] == EXPECTED_D1_ORDER
    for zero_scene in ZERO_TEXT_SCENES:
        assert zero_scene not in d1["scenes"]

    msg = d1["message"]
    assert "D1 text 1720/4019 (42.8%) exceeds 15%" in msg
    assert "57.3s/134.0s" in msg
    assert "trần 20.1s" in msg
    assert "cần bớt >= 37.3s" in msg
    assert "S31 13.5/13.5s" in msg
    assert "S37 13.4/13.4s" in msg
    assert "S15 4.9/9.6s" in msg
    assert "CHƯA dùng ở cảnh khác" in msg
    assert "hình lặp bị bỏ" in msg
    assert "ZoomChain" in msg and "anatomy_3d" in msg
    assert "không cắt lời đọc" in msg
    for zero_scene in ZERO_TEXT_SCENES:
        assert zero_scene not in msg

    # Incident message prefix also omits 0-second scenes
    inc = storyboard_design.r5_presentation_incident(rev)
    assert inc is not None
    header_line = inc.message.splitlines()[1]
    for zero_scene in ZERO_TEXT_SCENES:
        assert f"{zero_scene}/" not in header_line
    assert "S31/" in header_line and "S15/" in header_line

    # Bounding check: 20 contributing scenes -> finding['scenes'] keeps all 20 descending, message stays bounded
    shots = []
    intervals = []
    cursor = 0
    for idx in range(1, 21):
        dur = (100 + idx * 10)  # S20 longest, S01 shortest
        shots.append(
            QualityShotInterval(
                scene_id=f"S{idx:02d}",
                shot_id=f"S{idx:02d}_SH01",
                kind="story",
                start_frame=cursor,
                end_frame=cursor + dur,
            )
        )
        intervals.append(FrameInterval(start_frame=cursor, end_frame=cursor + dur))
        cursor += dur
    # Add one 0-second scene S99
    shots.append(
        QualityShotInterval(
            scene_id="S99", shot_id="S99_SH01", kind="mechanism", start_frame=cursor, end_frame=cursor + 300,
        )
    )
    cursor += 300
    report = QualityReport(
        estimated=False,
        denominator_frames=cursor,
        numerator_frames=sum(iv.end_frame - iv.start_frame for iv in intervals),
        shot_intervals=tuple(shots),
        source_intervals=(),
        text_union_intervals=(FrameInterval(start_frame=0, end_frame=cursor - 300),),
        story=ShotStatistics(count=20, median_seconds=4.0, p90_seconds=5.0),
        mechanism=ShotStatistics(count=1, median_seconds=10.0, p90_seconds=10.0),
    )
    with pytest.raises(incidents.ValidationIncidentError) as exc_info:
        r5_quality.validate_r5_quality(report, estimated=False)
    big_d1 = exc_info.value.incident.details["findings"][0]
    assert big_d1["scenes"] == [f"S{idx:02d}" for idx in range(20, 0, -1)]
    assert "S99" not in big_d1["scenes"]
    assert "cảnh khác" in big_d1["message"]
    assert len(big_d1["message"]) < 650


# ===========================================================================
# Test 2: Old (41-scene) and new D1 messages parse cleanly; number changes keep same fault group
# ===========================================================================


def test_2_legacy_and_new_d1_messages_parse_and_keep_stable_fault_group_across_number_changes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 2a. Legacy 41-scene text (exact live 002 failure) with two different measurements
    all_41 = [f"S{i:02d}" for i in range(1, 44) if i not in {5, 6}]
    loc_41 = ", ".join(f"{sid}/{sid}_SH01" for sid in all_41)
    old_msg_a = (
        "R5 quality failed (estimated=False):\n"
        f"Scene/shot {loc_41} frame [0,15143): "
        "D1 text 4285/15143 (28.3%) exceeds 15%; owner=storyboard_director"
    )
    old_msg_b = (
        "R5 quality failed (estimated=False):\n"
        f"Scene/shot {loc_41} frame [0,15143): "
        "D1 text 3810/15143 (25.2%) exceeds 15%; owner=storyboard_director"
    )
    parsed_old_a = incidents.legacy_incident(old_msg_a)
    parsed_old_b = incidents.legacy_incident(old_msg_b)

    assert parsed_old_a.code == "r5.presentation"
    assert parsed_old_a.target == incidents.Target(file="storyboard/storyboard.yaml")
    assert len(parsed_old_a.findings) == 1
    assert parsed_old_a.findings[0]["scenes"] == all_41
    assert parsed_old_a.findings[0]["rule"] == "r5.d1.text_fraction"
    assert parsed_old_b.findings[0]["rule"] == "r5.d1.text_fraction"
    assert parsed_old_a.identity == parsed_old_b.identity

    sig_old_a = repair_service._presentation_signature(
        {(s, parsed_old_a.findings[0]["rule"]) for s in parsed_old_a.findings[0]["scenes"]}
    )
    sig_old_b = repair_service._presentation_signature(
        {(s, parsed_old_b.findings[0]["rule"]) for s in parsed_old_b.findings[0]["scenes"]}
    )
    assert sig_old_a == sig_old_b

    # 2b. New detailed D1 message (from validate_r5_quality) with changing numbers
    new_loc = "S31/S31_SH01, S31/S31_SH02, S37/S37_SH01, S32/S32_SH01"
    new_msg_a = (
        "R5 quality failed (estimated=False):\n"
        f"Scene/shot {new_loc} frame [0,4019): "
        "D1 text 1720/4019 (42.8%) exceeds 15% (57.3s/134.0s, trần 20.1s, cần bớt >= 37.3s). "
        "Cảnh góp chữ: S31 13.5/13.5s, S37 13.4/13.4s, S32 10.9/10.9s. "
        "Cách sửa hợp lệ (không cắt lời đọc): thêm hình minh họa CHƯA dùng ở cảnh khác; owner=storyboard_director"
    )
    new_msg_b = (
        "R5 quality failed (estimated=False):\n"
        f"Scene/shot {new_loc} frame [0,4019): "
        "D1 text 1410/4019 (35.1%) exceeds 15% (47.0s/134.0s, trần 20.1s, cần bớt >= 27.0s). "
        "Cảnh góp chữ: S31 10.2/13.5s, S37 11.4/13.4s, S32 9.1/10.9s. "
        "Cách sửa hợp lệ (không cắt lời đọc): thêm hình minh họa CHƯA dùng ở cảnh khác; owner=storyboard_director"
    )
    parsed_new_a = incidents.legacy_incident(new_msg_a)
    parsed_new_b = incidents.legacy_incident(new_msg_b)

    assert parsed_new_a.code == "r5.presentation"
    assert parsed_new_a.target == incidents.Target(file="storyboard/storyboard.yaml")
    assert parsed_new_a.findings[0]["scenes"] == ["S31", "S37", "S32"]  # deduplicated & ordered
    assert parsed_new_a.findings[0]["rule"] == "r5.d1.text_fraction"
    assert parsed_new_b.findings[0]["rule"] == "r5.d1.text_fraction"
    assert parsed_new_a.identity == parsed_new_b.identity

    # Old vs new format for the same scenes produce the exact same presentation fault signature!
    old_same_scenes = (
        "R5 quality failed (estimated=False):\n"
        f"Scene/shot {new_loc} frame [0,4019): D1 text 1720/4019 (42.8%) exceeds 15%; owner=storyboard_director"
    )
    parsed_old_same = incidents.legacy_incident(old_same_scenes)
    sig_new_a = repair_service._presentation_signature(
        {(s, parsed_new_a.findings[0]["rule"]) for s in parsed_new_a.findings[0]["scenes"]}
    )
    sig_new_b = repair_service._presentation_signature(
        {(s, parsed_new_b.findings[0]["rule"]) for s in parsed_new_b.findings[0]["scenes"]}
    )
    sig_old_same = repair_service._presentation_signature(
        {(s, parsed_old_same.findings[0]["rule"]) for s in parsed_old_same.findings[0]["scenes"]}
    )
    assert sig_new_a == sig_new_b == sig_old_same

    # 2c. Budget counting on structured local_r5_dispatch_count: changing numbers (and shrinking scenes) stays in same group
    _project, _rev = _seed_3d49_project(tmp_path, with_real_timing=True)
    inc1 = incidents.Incident(
        REVISION,
        "produce",
        "r5.presentation",
        incidents.Target(file="storyboard/storyboard.yaml"),
        "hash-1",
        "deterministic_data",
        new_msg_a,
        details={"findings": [{"scenes": ["S31", "S37", "S32"], "rule": "r5.d1.text_fraction", "message": "a"}]},
    )
    inc2 = replace(
        inc1,
        input_hash="hash-2",
        message=new_msg_b,
        details={"findings": [{"scenes": ["S31", "S37"], "rule": "r5.d1.text_fraction", "message": "b"}]},
    )
    incidents.record_attempt(tmp_path, SLUG, inc1, "dispatched")
    assert incidents.local_r5_dispatch_count(tmp_path, SLUG, inc2) == 1
    incidents.record_attempt(tmp_path, SLUG, inc2, "dispatched")
    assert incidents.local_r5_dispatch_count(tmp_path, SLUG, inc2) == 2

    # Legacy repair_once budget test: changing D1 numbers hits MAX_REPAIRS=2 on the same group
    root_legacy = tmp_path / "legacy_budget"
    _proj_l, rev_l = _seed_3d49_project(root_legacy, with_real_timing=False)
    # Remove r5_v1 profile so repair_once uses the legacy blocked.txt finding directly without live override
    sb_l_path = rev_l / "storyboard/storyboard.yaml"
    sb_l = read_yaml(sb_l_path)
    sb_l["quality_profile"] = None
    write_yaml_atomic(sb_l_path, sb_l)
    logs_l = root_legacy / "topics/logs" / SLUG
    logs_l.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(repair_service, "_active", lambda *a, **kw: False)
    monkeypatch.setattr(repair_service, "_release", lambda *a, **kw: None)

    def _run_legacy(msg: str, tweak: str) -> str:
        cur = read_yaml(sb_l_path)
        cur["title"] = tweak
        write_yaml_atomic(sb_l_path, cur)
        holds.write_block(holds.path_for(root_legacy, SLUG), {"reason": msg, "mtime_ns": 1})
        return repair_service.repair_once(root_legacy, SLUG)

    assert _run_legacy(new_msg_a, "t1") == "retry_requested"
    assert _run_legacy(new_msg_b, "t2") == "retry_requested"
    # 3rd attempt with another changed D1 number MUST hit the 2-per-fault-group cap!
    new_msg_c = new_msg_b.replace("1410/4019 (35.1%)", "1200/4019 (29.9%)")
    assert _run_legacy(new_msg_c, "t3") == "exhausted"
    counts = holds.read_repair(holds.path_for(root_legacy, SLUG))["playbook_auto_counts"][
        repair_service._PRESENTATION_RETRY
    ]
    assert counts["total"] == 2
    assert list(counts["by_fault"].values()) == [2]


# ===========================================================================
# Test 3: Storyboard with BOTH placeholder actions AND D1 -> ONE brief shows both
# ===========================================================================


def test_3_placeholder_actions_and_d1_surface_together_in_one_brief_and_fallback_to_estimated(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, rev = _seed_3d49_project(
        tmp_path,
        with_real_timing=True,
        with_s01_placeholder=True,
        with_product_round=True,
    )

    findings = storyboard_design.r5_contract_findings(rev)
    rules = {row["rule"] for row in findings}
    assert "r5.placeholder_action" in rules
    assert "r5.d1.text_fraction" in rules

    scenes = storyboard_design.r5_contract_scenes(findings)
    assert set(scenes) == {"S01", *EXPECTED_D1_ORDER, *EXPECTED_MOTION_ONLY}
    for clean_scene in ("S02", "S08", "S10", "S11"):
        assert clean_scene not in scenes
    assert {r for row in findings if "S30" in (row.get("scenes") or ()) for r in [row["rule"]]} == {MOTION_RULE}

    # 3a. Normal revise_product brief (product_review.revision_notes) includes BOTH + S08 critic issue
    notes = product_review.revision_notes(project)
    assert "action giữ chỗ máy sinh" in notes
    assert "D1 text 1720/4019 (42.8%) exceeds 15%" in notes
    assert notes.count("D1 text 1720/4019") == 1  # emitted once, NOT repeated per scene!
    assert "S01" in notes and "S08" in notes and "S31" in notes
    assert "Còn 0/5 ảnh minh họa chưa dùng" in notes

    # 3b. repair_service._r5_presentation_plan triggered ONLY by S01 placeholder incident ALSO surfaces D1!
    layout = resolve_project_layout(project)
    placeholder_only_inc = incidents.Incident(
        REVISION,
        "produce",
        "r5.presentation",
        incidents.Target(file="storyboard/storyboard.yaml", scene="S01", shot="S01_SH01"),
        "ph-hash",
        "deterministic_data",
        "R5 storyboard contract failed:\n"
        "Scene S01 shot S01_SH01 frame [0,199): action giữ chỗ máy sinh; owner=storyboard_director",
        details={
            "findings": [
                {
                    "scenes": ["S01"],
                    "shot": "S01_SH01",
                    "rule": "r5.placeholder_action",
                    "message": "action giữ chỗ máy sinh",
                }
            ]
        },
    )
    plan_res = repair_service._r5_presentation_plan(layout, placeholder_only_inc)
    assert plan_res is not None
    diag, _sig = plan_res
    assert diag.delegate_role == "storyboard_director"
    assert set(diag.scenes or ()) == {"S01", *EXPECTED_D1_ORDER, *EXPECTED_MOTION_ONLY}
    assert "action giữ chỗ máy sinh" in diag.brief
    assert "D1 text 1720/4019 (42.8%) exceeds 15%" in diag.brief
    assert diag.brief.count("D1 text 1720/4019") == 1

    # 3c. Estimated timing fallback works when renders/ is missing, without TTS/network/writes
    root_est = tmp_path / "estimated_only"
    _proj_est, rev_est = _seed_3d49_project(
        root_est, with_real_timing=False, with_s01_placeholder=True,
    )
    before_files = sorted(p.relative_to(rev_est).as_posix() for p in rev_est.rglob("*"))
    est_findings = storyboard_design.r5_contract_findings(rev_est)
    after_files = sorted(p.relative_to(rev_est).as_posix() for p in rev_est.rglob("*"))
    assert before_files == after_files  # strictly read-only, no files written!
    est_rules = {row["rule"] for row in est_findings}
    assert "r5.placeholder_action" in est_rules
    assert "r5.d1.text_fraction" in est_rules

    # 3d. Hash-based cache invalidates immediately when storyboard edits happen (even with identical mtime!)
    sb_path = rev / "storyboard/storyboard.yaml"
    st = sb_path.stat()
    _add_fresh_flux_recipes(rev, ["S31", "S37", "S32"])
    os.utime(sb_path, ns=(st.st_atime_ns, st.st_mtime_ns))
    after_edit_findings = storyboard_design.r5_contract_findings(rev)
    assert not any(row.get("rule") == "r5.d1.text_fraction" for row in after_edit_findings)
    assert any(row.get("rule") == "r5.placeholder_action" for row in after_edit_findings)

    # Also verify calibrated_rate monkeypatch invalidates estimated cache
    monkeypatch.setattr(timing_mod, "calibrated_rate", lambda *a, **kw: 18.0)
    est_findings_2 = storyboard_design.r5_contract_findings(rev_est)
    assert any(row.get("rule") == "r5.d1.text_fraction" for row in est_findings_2)


# ===========================================================================
# Test 4: After revise_product still has D1 -> does NOT enter produce, routes to right role within budget
# ===========================================================================


@pytest.mark.usefixtures("fake_factory_wake")
def test_4_after_revise_product_with_remaining_d1_blocks_produce_and_reroutes_within_budget(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, rev = _seed_3d49_project(
        tmp_path, with_real_timing=True, with_s01_placeholder=True,
    )
    logs = tmp_path / "topics/logs" / SLUG
    logs.mkdir(parents=True, exist_ok=True)
    approval_path = rev / gate_review.MEDICAL_APPROVAL_ARTIFACT
    clean_s01_shots = read_yaml(FIXTURES / "storyboard.yaml")["scenes"][0]["shots"]

    # Seed initial revise_product guidance for S01 + D1 scenes (Turn 1)
    write_yaml_atomic(
        logs / "leader-guidance.yaml",
        {
            "guidance_version": 1,
            "revision": REVISION,
            "role": "storyboard_director",
            "step": "revise_product",
            "scenes": sorted({"S01", *EXPECTED_D1_ORDER}),
            "target": {"file": "storyboard/storyboard.yaml"},
            "brief": "Sửa action giữ chỗ ở S01 và lỗi D1.",
            "source": "leader-repair",
            "at": NOW.isoformat(),
        },
    )

    produce_calls: list[Path] = []
    invoked_steps: list[tuple[str, str | None]] = []

    def invoke_fix_placeholder_only(slots, prompt, *, log_dir, step, role=None, **_kwargs):
        invoked_steps.append((step, role))
        log_dir.mkdir(parents=True, exist_ok=True)
        # Agent fixes ONLY S01 placeholder actions, leaving D1 = 42.8% untouched!
        sb_path = rev / "storyboard/storyboard.yaml"
        sb = read_yaml(sb_path)
        sb["scenes"][0]["shots"] = clean_s01_shots
        write_yaml_atomic(sb_path, sb)
        return agents.AgentResult(slots[0].cli, True, False, log_dir / "turn1.log")

    def fake_produce(proj: Path) -> None:
        produce_calls.append(proj)

    deps = runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda _: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda _: None,
        python_steps={"produce": fake_produce},
        changed_code_paths=lambda _: [],
        invoke=invoke_fix_placeholder_only,
        visual_review_pending=lambda _: False,
    )

    report1 = runner.run_queue(tmp_path, deps, once=True)

    # MUST NOT enter produce!
    assert produce_calls == []
    assert len(invoked_steps) == 1
    assert invoked_steps[0][0] == "revise_product"
    assert invoked_steps[0][1] in {"storyboard_director", "fixer"}
    assert not report1.blocked

    # S01 fix was preserved and medical-approval presentation hash stayed valid
    assert "khung_hinh_dan_chuyen" not in (rev / "storyboard/storyboard.yaml").read_text(encoding="utf-8")
    approval = GateApprovalRecord.model_validate(read_yaml(approval_path))
    assert gate_review.verify_approval_hashes(rev, approval)["valid"] is True

    # Re-routed back to storyboard_director -> revise_product with ONLY the remaining D1 scenes!
    guide = read_yaml(logs / "leader-guidance.yaml")
    assert guide["role"] == "storyboard_director"
    assert guide["step"] == "revise_product"
    assert set(guide["scenes"]) == set(EXPECTED_D1_ORDER) | EXPECTED_MOTION_ONLY
    # The fixed S01 placeholder is not routed again; S01 stays only for predicted motion.
    assert "placeholder" not in guide["brief"].split("S01:", 1)[-1].split("\n", 1)[0]
    assert "D1 text 1720/4019 (42.8%) exceeds 15%" in guide["brief"]

    next_act = decision.next_action(tmp_path, SLUG, now=NOW)
    assert (next_act.kind, next_act.step, next_act.role) == ("run", "revise_product", "storyboard_director")

    # 4b. Budget cap enforcement: once 2 dispatches for this D1 group are already consumed,
    # another partial revise_product turn that STILL leaves D1 > 15% stops without calling produce or awaiting_dev.
    remaining_inc = storyboard_design.r5_presentation_incident(rev, project_dir=project)
    assert remaining_inc is not None
    # One dispatch was already recorded by reroute above; record the 2nd dispatch to hit MAX_REPAIRS=2.
    incidents.record_attempt(tmp_path, SLUG, replace(remaining_inc, input_hash="second-turn"), "dispatched")
    assert incidents.local_r5_dispatch_count(tmp_path, SLUG, remaining_inc) == 2

    # Switch guidance to a non-conference storyboard_director edit so agent can touch S33 text without triggering FLUX check
    write_yaml_atomic(
        logs / "leader-guidance.yaml",
        {
            "guidance_version": 1,
            "revision": REVISION,
            "role": "storyboard_director",
            "step": "revise_product",
            "scenes": sorted(EXPECTED_D1_ORDER),
            "target": {"file": "storyboard/storyboard.yaml"},
            "brief": "Sửa D1.",
            "source": "leader-repair",
            "at": NOW.isoformat(),
        },
    )

    def invoke_still_failing_d1(slots, prompt, *, log_dir, step, role=None, **_kwargs):
        log_dir.mkdir(parents=True, exist_ok=True)
        sb_path = rev / "storyboard/storyboard.yaml"
        sb = read_yaml(sb_path)
        for sc in sb["scenes"]:
            if sc["id"] == "S33":
                sc["on_screen_text"] = "Không cố nuốt thêm thức ăn"
        write_yaml_atomic(sb_path, sb)
        return agents.AgentResult(slots[0].cli, True, False, log_dir / "turn2.log")

    deps2 = replace(deps, invoke=invoke_still_failing_d1)
    monkeypatch.setattr(repair_service, "_active", lambda *a, **kw: False)
    report2 = runner.run_queue(tmp_path, deps2, once=True)

    assert produce_calls == []
    assert SLUG in report2.blocked
    open_t = incidents.open_tickets(tmp_path)
    assert len(open_t) == 1
    assert open_t[0]["code"] == "auto_resolution.presentation_budget.exhausted"
    assert open_t[0]["klass"] == "content_quality"
    assert dev_loop.is_doctor_decision_ticket(open_t[0]) is True
    assert decision.next_action(tmp_path, SLUG, now=NOW).kind != "await_dev"


# ===========================================================================
# Test 5: Out of unused illustrations -> routes through existing FLUX request flow, blocks reuse
# ===========================================================================


@pytest.mark.usefixtures("fake_factory_wake")
def test_5_exhausted_unused_illustrations_routes_to_flux_flow_blocks_reuse_and_passes_with_fresh_recipes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, rev = _seed_3d49_project(tmp_path, with_real_timing=True, with_s01_placeholder=False)
    layout = resolve_project_layout(project)
    logs = tmp_path / "topics/logs" / SLUG
    logs.mkdir(parents=True, exist_ok=True)

    # 5a. Inventory reports 0/5 unused illustrations and selects top everyday scenes (excluding brand_outro S43)
    inv = storyboard_design.d1_illustration_inventory(rev)
    assert inv is not None
    assert inv["total_illustrations"] == 5
    assert inv["unused_illustrations"] == []
    assert inv["exhausted_unused"] is True
    assert "S43" not in inv["eligible_scenes"]
    # S31 (13.5s) + S37 (13.4s) + S32 (10.9s) = 37.8s >= 37.3s trim needed
    assert inv["needed_scenes"] == ["S31", "S37", "S32"]

    d1_inc = storyboard_design.r5_presentation_incident(rev, project_dir=project)
    assert d1_inc is not None
    assert auto_resolution.illustration_need(layout, d1_inc) == ("S31", "S37", "S32")

    # repair_once routes D1 through existing illustration_scenes / case_conference FLUX flow!
    incidents.write_blocked(logs / "blocked.txt", d1_inc.message, d1_inc)
    monkeypatch.setattr(repair_service, "_active", lambda *a, **kw: False)
    outcome = repair_service.repair_once(tmp_path, SLUG)
    assert outcome == "retry_requested"
    assert incidents.open_tickets(tmp_path) == []

    guide = read_yaml(logs / "leader-guidance.yaml")
    assert guide["role"] == "storyboard_director"
    assert guide["step"] == "revise_product"
    assert guide["source"] == "case_conference"
    assert guide["illustration_scenes"] == ["S31", "S37", "S32"]
    assert set(guide["scenes"]) == set(EXPECTED_D1_ORDER) | EXPECTED_MOTION_ONLY
    assert conference_run.ILLUSTRATION_BRIEF in guide["brief"]
    assert "KHÔNG dùng lại ảnh đã gắn ở cảnh khác" in guide["brief"]

    # 5b. Reusing an old illustration already used in S01 MUST be rejected AND MUST NOT lower D1!
    before_files = product_review.repair_files(project)
    board_key = (rev / "storyboard/storyboard.yaml").relative_to(tmp_path).as_posix()
    reused_path = "assets/illustrations/s01-rice-ball-set-down.png"
    sb_path = rev / "storyboard/storyboard.yaml"
    sb_orig_bytes = sb_path.read_bytes()
    sb_cheat = read_yaml(sb_path)
    for sc in sb_cheat["scenes"]:
        if sc["id"] in {"S31", "S37", "S32"}:
            sc["visual_assets"] = [*(sc.get("visual_assets") or []), {"path": reused_path, "role": "whiteboard"}]
            for sh in sc["shots"]:
                if sh["component"] in {"StoryShot", "TakeawayCard"}:
                    sh["asset_paths"] = [reused_path]
                    break
    write_yaml_atomic(sb_path, sb_cheat)
    after_cheat_files = product_review.repair_files(project)

    # 1) conference_run.check_product_assignment blocks cheating without new FLUX recipes
    with pytest.raises(incidents.ValidationIncidentError, match="Thiếu recipe FLUX mới"):
        conference_run.check_product_assignment(guide, board_key, before_files, after_cheat_files)
    # 2) Even in D1 measurement itself, repeated illustrations are suppressed -> still 1720/4019 (42.8%)!
    cheat_findings = storyboard_design.r5_contract_findings(rev)
    assert any("1720/4019 (42.8%)" in row["message"] for row in cheat_findings)

    # Restore clean storyboard before valid FLUX turn
    sb_path.write_bytes(sb_orig_bytes)

    # 5c. Adding 3 dedicated new FLUX recipes (sha256: None) passes validation, clears D1, and enters produce!
    produce_calls: list[Path] = []
    prompts_seen: list[str] = []

    def invoke_add_flux(slots, prompt, *, log_dir, step, role=None, **_kwargs):
        assert (step, role) == ("revise_product", "storyboard_director")
        prompts_seen.append(prompt)
        log_dir.mkdir(parents=True, exist_ok=True)
        _add_fresh_flux_recipes(rev, ["S31", "S37", "S32"])
        return agents.AgentResult(slots[0].cli, True, False, log_dir / "flux_added.log")

    deps = runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda _: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda _: None,
        python_steps={"produce": lambda p: produce_calls.append(p)},
        changed_code_paths=lambda _: [],
        invoke=invoke_add_flux,
        visual_review_pending=lambda _: False,
    )
    runner.run_queue(tmp_path, deps, once=True)

    assert prompts_seen and "Cảnh được giao sinh ảnh: S31, S37, S32" in prompts_seen[0]
    remaining = storyboard_design.r5_contract_findings(rev)
    # D1 cleared (<= 15%); 3D.52: the same contract still predicts static pages (S01/S30
    # and the new split pages S31/S32/S37, all measured static in the real render), so
    # produce is NOT called yet: illustrations alone do not fix a held page.
    assert {row["rule"] for row in remaining} == {MOTION_RULE}
    assert set(storyboard_design.r5_contract_scenes(remaining)) == EXPECTED_MOTION_ONLY | {"S31", "S32", "S37"}
    assert produce_calls == []
    approval = GateApprovalRecord.model_validate(read_yaml(rev / gate_review.MEDICAL_APPROVAL_ARTIFACT))
    assert gate_review.verify_approval_hashes(rev, approval)["valid"] is True

    # 5d. Contrast: when project DOES have 3 unused illustrations in asset-manifest.yaml,
    # inventory reports them and does NOT force new FLUX generation.
    root_unused = tmp_path / "has_unused"
    proj_u, rev_u = _seed_3d49_project(root_unused, with_real_timing=True, with_s01_placeholder=False)
    am_u_path = rev_u / "assets/asset-manifest.yaml"
    am_u = read_yaml(am_u_path)
    for idx in range(1, 4):
        rel = f"assets/illustrations/unused-ready-{idx}.png"
        f_png = rev_u / rel
        f_png.parent.mkdir(parents=True, exist_ok=True)
        f_png.write_bytes(_minimal_png_bytes(80 + idx))
        am_u["assets"].append(
            {
                "path": rel,
                "kind": "illustration",
                "semantic": False,
                "classification_reason": f"Ảnh chưa dùng sẵn {idx}.",
                "sha256": sha256_file(f_png),
                "prompt": f"Unused illustration {idx}",
                "seed": 70000 + idx,
                "source": "generated:flux2-klein-4b",
                "license": "Apache-2.0",
                "creator": "PYH / FLUX.2 klein 4B",
                "revision": REVISION,
                "rights_required": False,
                "storyboard_role": "whiteboard",
            }
        )
    write_yaml_atomic(am_u_path, am_u)

    inv_u = storyboard_design.d1_illustration_inventory(rev_u)
    assert inv_u is not None
    assert len(inv_u["unused_illustrations"]) == 3
    assert inv_u["exhausted_unused"] is False
    assert inv_u["needed_scenes"] == []
    d1_u = storyboard_design.r5_presentation_incident(rev_u, project_dir=proj_u)
    assert d1_u is not None
    assert auto_resolution.illustration_need(resolve_project_layout(proj_u), d1_u) == ()


# ===========================================================================
# Round 2 — Test 6: Legacy playbook_auto_counts total=10 + unassigned D1 scene -> still delegates
# ===========================================================================


@pytest.mark.usefixtures("fake_factory_wake")
def test_6_legacy_total_10_still_delegates_unassigned_d1_scene_to_storyboard_director(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    legacy_counts = {
        repair_service._PRESENTATION_RETRY: {
            "total": 10,
            "by_fault": {"legacy_fault_a": 4, "legacy_fault_b": 6},
            "by_scene": {"S08": 5, "S09": 5},
        }
    }

    # 6a. Post-revise_product reroute ignores legacy total=10 when D1 scenes were never dispatched
    root_reroute = tmp_path / "reroute_total_10"
    project_r, rev_r = _seed_3d49_project(
        root_reroute, with_real_timing=True, with_s01_placeholder=True,
    )
    logs_r = root_reroute / "topics/logs" / SLUG
    logs_r.mkdir(parents=True, exist_ok=True)
    holds.write_repair(
        holds.path_for(root_reroute, SLUG),
        {
            "revision": REVISION,
            "attempts": 10,
            "phase": "resolved",
            "playbook_auto_counts": legacy_counts,
        },
    )
    clean_s01_shots = read_yaml(FIXTURES / "storyboard.yaml")["scenes"][0]["shots"]
    write_yaml_atomic(
        logs_r / "leader-guidance.yaml",
        {
            "guidance_version": 1,
            "revision": REVISION,
            "role": "storyboard_director",
            "step": "revise_product",
            "scenes": sorted({"S01", *EXPECTED_D1_ORDER}),
            "target": {"file": "storyboard/storyboard.yaml"},
            "brief": "Sửa S01 và D1.",
            "source": "leader-repair",
            "at": NOW.isoformat(),
        },
    )
    produce_calls: list[Path] = []

    def invoke_fix_s01(slots, prompt, *, log_dir, step, role=None, **_kwargs):
        log_dir.mkdir(parents=True, exist_ok=True)
        sb_path = rev_r / "storyboard/storyboard.yaml"
        sb = read_yaml(sb_path)
        sb["scenes"][0]["shots"] = clean_s01_shots
        write_yaml_atomic(sb_path, sb)
        return agents.AgentResult(slots[0].cli, True, False, log_dir / "s01_only.log")

    deps = runner.RunDeps(
        create_project=lambda *_: project_r,
        read_state=lambda _: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda _: None,
        python_steps={"produce": lambda p: produce_calls.append(p)},
        changed_code_paths=lambda _: [],
        invoke=invoke_fix_s01,
        visual_review_pending=lambda _: False,
    )
    report = runner.run_queue(root_reroute, deps, once=True)

    assert produce_calls == []
    assert not report.blocked
    assert incidents.open_tickets(root_reroute) == []
    guide_r = read_yaml(logs_r / "leader-guidance.yaml")
    assert (guide_r["role"], guide_r["step"]) == ("storyboard_director", "revise_product")
    assert set(guide_r["scenes"]) == set(EXPECTED_D1_ORDER) | EXPECTED_MOTION_ONLY
    assert decision.next_action(root_reroute, SLUG, now=NOW).step == "revise_product"

    # 6b. _repair_once also ignores legacy total=10 for unassigned D1 scene
    root_rep = tmp_path / "repair_total_10"
    project_p, rev_p = _seed_3d49_project(root_rep, with_real_timing=True, with_s01_placeholder=False)
    logs_p = root_rep / "topics/logs" / SLUG
    logs_p.mkdir(parents=True, exist_ok=True)
    holds.write_repair(
        holds.path_for(root_rep, SLUG),
        {
            "revision": REVISION,
            "attempts": 10,
            "phase": "resolved",
            "playbook_auto_counts": legacy_counts,
        },
    )
    d1_inc = storyboard_design.r5_presentation_incident(rev_p, project_dir=project_p)
    assert d1_inc is not None
    incidents.write_blocked(logs_p / "blocked.txt", d1_inc.message, d1_inc)
    monkeypatch.setattr(repair_service, "_active", lambda *a, **kw: False)

    assert repair_service.repair_once(root_rep, SLUG) == "retry_requested"
    assert incidents.open_tickets(root_rep) == []
    guide_p = read_yaml(logs_p / "leader-guidance.yaml")
    assert (guide_p["role"], guide_p["step"]) == ("storyboard_director", "revise_product")
    assert set(guide_p["scenes"]) == set(EXPECTED_D1_ORDER) | EXPECTED_MOTION_ONLY


# ===========================================================================
# Round 2 — Test 7: Exhausted D1 group (2/2) or revision (6/6) -> doctor decision, NOT code_defect/await_dev
# ===========================================================================


@pytest.mark.usefixtures("fake_factory_wake")
def test_7_exhausted_d1_budget_opens_doctor_decision_not_code_defect_in_both_repair_and_reroute(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(repair_service, "_active", lambda *a, **kw: False)

    def _assert_doctor_decision_stop(root: Path, outcome: str) -> None:
        assert outcome == "exhausted"
        assert outcome != "awaiting_dev"
        open_t = incidents.open_tickets(root)
        assert len(open_t) == 1
        ticket = open_t[0]
        assert ticket["klass"] == "content_quality"
        assert ticket["klass"] != "code_defect"
        assert ticket["code"] == "auto_resolution.presentation_budget.exhausted"
        assert ticket["files"] == []
        assert dev_loop.is_doctor_decision_ticket(ticket) is True
        assert dev_loop.select_next_ticket(root, {"tickets": {}}, now=NOW) is None
        repair_rec = holds.read_repair(holds.path_for(root, SLUG))
        assert repair_rec["phase"] == "needs_attention"
        assert "dev_ticket" not in repair_rec
        assert repair_rec.get("doctor_decision_ticket")
        assert decision.next_action(root, SLUG, now=NOW).kind != "await_dev"

    # 7a. _repair_once after 2 dispatches for the same D1 group
    root_a = tmp_path / "repair_once_d1_2"
    proj_a, rev_a = _seed_3d49_project(root_a, with_real_timing=True, with_s01_placeholder=False)
    logs_a = root_a / "topics/logs" / SLUG
    logs_a.mkdir(parents=True, exist_ok=True)
    d1_a = storyboard_design.r5_presentation_incident(rev_a, project_dir=proj_a)
    assert d1_a is not None
    incidents.record_attempt(root_a, SLUG, replace(d1_a, input_hash="d1-turn-1"), "dispatched")
    incidents.record_attempt(root_a, SLUG, replace(d1_a, input_hash="d1-turn-2"), "dispatched")
    incidents.write_blocked(logs_a / "blocked.txt", d1_a.message, replace(d1_a, input_hash="d1-turn-3"))

    _assert_doctor_decision_stop(root_a, repair_service.repair_once(root_a, SLUG))

    # 7b. reroute_r5_presentation_after_revise_product after 2 dispatches for the same D1 group
    root_b = tmp_path / "reroute_d1_2"
    proj_b, rev_b = _seed_3d49_project(root_b, with_real_timing=True, with_s01_placeholder=False)
    d1_b = storyboard_design.r5_presentation_incident(rev_b, project_dir=proj_b)
    assert d1_b is not None
    incidents.record_attempt(root_b, SLUG, replace(d1_b, input_hash="d1-turn-1"), "dispatched")
    incidents.record_attempt(root_b, SLUG, replace(d1_b, input_hash="d1-turn-2"), "dispatched")

    outcome_b = repair_service.reroute_r5_presentation_after_revise_product(
        root_b, SLUG, proj_b, replace(d1_b, input_hash="d1-turn-3"),
    )
    _assert_doctor_decision_stop(root_b, outcome_b)

    # 7c. _repair_once enforces 6-per-revision cap across local R5 handoffs (never awaiting_dev)
    root_c = tmp_path / "repair_once_rev_6"
    proj_c, rev_c = _seed_3d49_project(root_c, with_real_timing=True, with_s01_placeholder=False)
    logs_c = root_c / "topics/logs" / SLUG
    logs_c.mkdir(parents=True, exist_ok=True)
    for idx in range(1, 7):
        other_inc = incidents.Incident(
            REVISION,
            "produce",
            "r5.presentation",
            incidents.Target(file="storyboard/storyboard.yaml", scene=f"S{idx:02d}", shot=f"S{idx:02d}_SH01"),
            f"other-rev-{idx}",
            "deterministic_data",
            f"R5 quality failed (estimated=False):\nScene S{idx:02d} shot S{idx:02d}_SH01 frame [0,100): "
            f"visual gap exceeds 6s; owner=storyboard_director",
            details={
                "findings": [
                    {
                        "scenes": [f"S{idx:02d}"],
                        "shot": f"S{idx:02d}_SH01",
                        "rule": "r5.visual_gap",
                        "message": "visual gap exceeds 6s",
                    }
                ]
            },
        )
        incidents.record_attempt(root_c, SLUG, other_inc, "dispatched")
    d1_c = storyboard_design.r5_presentation_incident(rev_c, project_dir=proj_c)
    assert d1_c is not None
    incidents.write_blocked(logs_c / "blocked.txt", d1_c.message, d1_c)

    _assert_doctor_decision_stop(root_c, repair_service.repair_once(root_c, SLUG))


# ===========================================================================
# Round 2 — Test 8: Estimated-only quality findings do NOT block produce or burn budget; brief says "ước lượng"
# ===========================================================================


def test_8_estimated_only_quality_does_not_block_produce_or_consume_budget_and_labels_brief(
    tmp_path: Path,
) -> None:
    # 8a/8b/8c. No renders/scene-timing.json, no contract errors -> ONLY estimated D1 finding
    project, rev = _seed_3d49_project(
        tmp_path, with_real_timing=False, with_s01_placeholder=False, with_product_round=True,
    )
    logs = tmp_path / "topics/logs" / SLUG
    logs.mkdir(parents=True, exist_ok=True)

    est_findings = storyboard_design.r5_contract_findings(rev)
    d1_rows = [row for row in est_findings if row.get("rule") == "r5.d1.text_fraction"]
    assert len(d1_rows) == 1
    assert d1_rows[0].get("estimated") is True

    # Briefs clearly label the estimated finding with "ước lượng"
    formatted = storyboard_design.format_r5_contract_findings(est_findings, revision_root=rev)
    assert "[D1 (ước lượng)]" in formatted
    notes = product_review.revision_notes(project)
    assert "ước lượng" in notes

    # Blocking incident check returns None when ONLY estimated quality findings exist
    assert storyboard_design.r5_presentation_incident(rev, project_dir=project) is None

    # After revise_product edits S08 (leaving estimated D1 > 15%), produce IS called and budget stays 0!
    write_yaml_atomic(
        logs / "leader-guidance.yaml",
        {
            "guidance_version": 1,
            "revision": REVISION,
            "role": "storyboard_director",
            "step": "revise_product",
            "scenes": ["S08"],
            "target": {"file": "storyboard/storyboard.yaml"},
            "brief": "Chỉnh nhãn cảnh S08.",
            "source": "leader-repair",
            "at": NOW.isoformat(),
        },
    )
    produce_calls: list[Path] = []

    def invoke_edit_s08(slots, prompt, *, log_dir, step, role=None, **_kwargs):
        log_dir.mkdir(parents=True, exist_ok=True)
        sb_path = rev / "storyboard/storyboard.yaml"
        sb = read_yaml(sb_path)
        for sc in sb["scenes"]:
            if sc["id"] == "S08":
                sc["on_screen_text"] = "Đẩy cơm không lấy được xương"
        write_yaml_atomic(sb_path, sb)
        return agents.AgentResult(slots[0].cli, True, False, log_dir / "edit_s08.log")

    deps = runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda _: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda _: None,
        python_steps={"produce": lambda p: produce_calls.append(p)},
        changed_code_paths=lambda _: [],
        invoke=invoke_edit_s08,
        visual_review_pending=lambda _: False,
    )
    report = runner.run_queue(tmp_path, deps, once=True)

    assert not report.blocked
    assert produce_calls == [project]
    assert incidents.local_r5_production_revision_count(tmp_path, SLUG, REVISION) == 0
    assert holds.read_repair(holds.path_for(tmp_path, SLUG)).get("playbook_auto_counts") is None

    # 8d. Contract error without real timing STILL blocks produce (contract finding only, NOT estimated D1)
    root_contract = tmp_path / "contract_plus_estimated"
    proj_c, rev_c = _seed_3d49_project(
        root_contract, with_real_timing=False, with_s01_placeholder=True,
    )
    blocking_inc = storyboard_design.r5_presentation_incident(rev_c, project_dir=proj_c)
    assert blocking_inc is not None
    assert blocking_inc.message.startswith("R5 storyboard contract failed:")
    assert all(row.get("rule") != "r5.d1.text_fraction" for row in (blocking_inc.details or {}).get("findings") or ())
    assert all(not row.get("estimated") for row in (blocking_inc.details or {}).get("findings") or ())


# ===========================================================================
# Round 2 — Test 9: Repeated no-change revise_product with active guidance + R5 errors caps agent calls
# ===========================================================================


@pytest.mark.parametrize("scenario", ["d1_exhausted_illustrations", "contract_placeholder"])
def test_9_repeated_no_change_revise_product_with_remaining_r5_caps_agent_invocations(
    tmp_path: Path,
    scenario: str,
) -> None:
    with_placeholder = scenario == "contract_placeholder"
    project, _rev = _seed_3d49_project(
        tmp_path,
        with_real_timing=not with_placeholder,
        with_s01_placeholder=with_placeholder,
    )
    logs = tmp_path / "topics/logs" / SLUG
    logs.mkdir(parents=True, exist_ok=True)
    assigned_scenes = ["S01"] if with_placeholder else sorted(EXPECTED_D1_ORDER)
    write_yaml_atomic(
        logs / "leader-guidance.yaml",
        {
            "guidance_version": 1,
            "revision": REVISION,
            "role": "storyboard_director",
            "step": "revise_product",
            "scenes": assigned_scenes,
            "target": {"file": "storyboard/storyboard.yaml"},
            "brief": "Sửa lỗi trình bày R5 trong các cảnh được giao.",
            "source": "leader-repair",
            "at": NOW.isoformat(),
        },
    )

    invoke_calls = 0
    produce_calls: list[Path] = []

    def invoke_no_change(slots, prompt, *, log_dir, step, role=None, **_kwargs):
        nonlocal invoke_calls
        invoke_calls += 1
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / f"no_change_{invoke_calls}.log"
        log_path.write_text(
            "tokens used\n400\nTệp đã sửa: Không có. Chưa chỉnh được cảnh được giao.\n",
            encoding="utf-8",
        )
        return agents.AgentResult(slots[0].cli, True, False, log_path)

    deps = runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda _: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda _: None,
        python_steps={"produce": lambda p: produce_calls.append(p)},
        changed_code_paths=lambda _: [],
        invoke=invoke_no_change,
        visual_review_pending=lambda _: False,
    )

    for _tick in range(8):
        runner.run_queue(tmp_path, deps, once=True)

    # Strictly capped at AGENT_LOOP_LIMIT (3) — no infinite loop!
    assert invoke_calls == incidents.AGENT_LOOP_LIMIT
    assert produce_calls == []
    assert incidents.local_r5_production_revision_count(tmp_path, SLUG, REVISION) == 0
    open_t = incidents.open_tickets(tmp_path)
    assert len(open_t) == 1
    assert open_t[0]["code"] == incidents.AGENT_LOOP_CODE
    next_act = decision.next_action(tmp_path, SLUG, now=NOW)
    assert next_act.kind == "await_dev"
    assert next_act.ticket_id == open_t[0]["id"]
    block = holds.block(tmp_path, SLUG) or {}
    assert "không tìm thấy bước xử lý cho ask_about_agent_loop" not in str(block.get("reason") or "")
