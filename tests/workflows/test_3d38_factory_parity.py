"""Regression tests for 3D.38: factory parity (3D.35, 3D.37, and 4 PYH-001 production bugs)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from PIL import Image
from typer.testing import CliRunner

from healthvideo import cli
from healthvideo.domain.gate_review import GateApprovalRecord, GateKind
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.domain.quality_standards import (
    scene_r5_shot_findings,
    validate_r5_contract,
)
from healthvideo.domain.queue import QueueEntry
from healthvideo.domain.script import Script
from healthvideo.domain.storyboard import Scene, Storyboard
from healthvideo.render import quality as r5_quality
from healthvideo.storage.files import read_yaml, sha256_file, write_yaml_atomic
from healthvideo.storage.queue import _serialize_entry, queue_path
from healthvideo.workflows import (
    dashboard,
    gate_review,
    holds,
    produce,
    repair_service,
    runner,
    storyboard_parts,
)
from healthvideo.workflows import product_review as pr
from tests.brand_artwork import png_bytes
from tests.helpers import (
    create_v2_project_fixture,
    write_block_fixture,
    write_critic_review_fixture,
    write_posts_fixture,
)
from tests.workflows.test_produce import _r5_alignment

FIXTURES_DIR = Path(__file__).resolve().parents[1] / "fixtures/3d38_parity"
NOW = datetime(2026, 12, 6, 12, 0, 0, tzinfo=UTC)


def _load_excerpt(name: str) -> dict[str, Any]:
    return read_yaml(FIXTURES_DIR / name)


def _make_r5_board_and_script(excerpt: dict[str, Any], *, scenes: list[dict[str, Any]] | None = None) -> tuple[Storyboard, Script]:
    selected_scenes = scenes if scenes is not None else list(excerpt["scenes"])
    script = Script.model_validate({
        "schema_version": "1.0",
        "title": f"Fixture {excerpt['source']}",
        "language": "vi",
        "format_profile": "explain_first_v1",
        "lines": excerpt["script_lines"],
    })
    board = Storyboard.model_validate({
        "title": f"Fixture {excerpt['source']}",
        "quality_profile": "r5_v1",
        "r5_contract": excerpt["r5_contract"],
        "scenes": selected_scenes,
    })
    return board, script


def _seed_pyh001_real_project(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    with_illustration: bool = False,
    state: WorkflowState = WorkflowState.AWAITING_MEDICAL_REVIEW,
) -> tuple[Path, Path]:
    # A 6-scene excerpt has higher card density than the full 51-scene video; keep real r5_v1
    # contract validation active while bypassing whole-video D1/D2 ratio thresholds.
    monkeypatch.setattr(r5_quality, "validate_r5_quality", lambda *a, **k: None)
    monkeypatch.setattr(produce, "validate_rendered_r5_quality", lambda *a, **k: [])
    ex = _load_excerpt("pyh001_rev004_excerpt.yaml")
    project = create_v2_project_fixture(root / "projects", state=state)
    rev = project / "revisions/001"
    scenes = json.loads(json.dumps(ex["scenes"]))
    kept_lines = {s["script_line_id"] for s in scenes if s.get("script_line_id")}
    lines = [dict(line) for line in ex["script_lines"] if line["id"] in kept_lines]

    manifest = json.loads(json.dumps(ex["asset_manifest"]))
    sha_by_path: dict[str, str] = {}
    for ill_idx, item in enumerate(manifest["assets"]):
        p = rev / item["path"]
        p.parent.mkdir(parents=True, exist_ok=True)
        if p.suffix.lower() == ".png":
            if item["kind"] == "illustration":
                Image.new("RGB", (1920, 1080), (240 + ill_idx % 10, 244, 236)).save(p)
            else:
                p.write_bytes(png_bytes())
        else:
            p.write_text('<svg xmlns="http://www.w3.org/2000/svg"/>', encoding="utf-8")
        digest = sha256_file(p)
        sha_by_path[item["path"]] = digest
        if item.get("sha256") is not None:
            item["sha256"] = digest

    attribution_map = {
        "servier-liver-gallbladder": "Giải phẫu gan và túi mật",
        "servier-kidney-section": "Mặt cắt thận",
        "reactome-muscle-r-ico-014108": "Cơ xương",
    }
    catalog_data = json.loads(json.dumps(ex["r5_catalog"]))
    for entry in catalog_data.get("assets", []):
        if entry["file"] in sha_by_path:
            entry["sha256"] = sha_by_path[entry["file"]]
        if not entry.get("attribution") and entry["id"] in attribution_map:
            entry["attribution"] = attribution_map[entry["id"]]
    write_yaml_atomic(rev / gate_review.R5_CATALOG, catalog_data)

    if not with_illustration:
        manifest["assets"] = [a for a in manifest["assets"] if a["kind"] != "illustration"]
        for s in scenes:
            s["visual_assets"] = [
                a for a in (s.get("visual_assets") or [])
                if not a["path"].startswith("assets/illustrations/")
            ]
            for sh in s.get("shots") or []:
                if sh["component"] == "StoryShot":
                    sh["asset_paths"] = ["assets/r5/servier-liver-gallbladder.png"]
    else:
        manifest["assets"] = [
            a for a in manifest["assets"]
            if a["path"] != "assets/illustrations/balanced-meal-desk.png"
        ]
        for s in scenes:
            s["visual_assets"] = [
                a for a in (s.get("visual_assets") or [])
                if a["path"] != "assets/illustrations/balanced-meal-desk.png"
            ]
            for sh in s.get("shots") or []:
                if sh["component"] == "StoryShot" and "assets/illustrations/balanced-meal-desk.png" in sh.get("asset_paths", []):
                    sh["asset_paths"] = ["assets/illustrations/rice-bowl-table.png"]

    referenced_paths = {
        a["path"] for s in scenes for a in (s.get("visual_assets") or [])
    } | {
        p for s in scenes for sh in (s.get("shots") or []) for p in (sh.get("asset_paths") or [])
    }
    manifest["assets"] = [a for a in manifest["assets"] if a["path"] in referenced_paths]

    # Ensure contiguous start_frame offsets for the 6-scene excerpt and matching r5_contract.
    cursor = 0
    for idx, s in enumerate(scenes, 1):
        s["id"] = f"S{idx:02d}"
        s["start_frame"] = cursor
        cursor += s["duration_frames"]
        s["chapter_id"] = "CH01" if idx <= 2 else "CH02"

    r5_contract = {
        "questions": [
            {
                "id": "Q1",
                "text": ex["r5_contract"]["questions"][0]["text"],
                "hook_line_id": "N01",
                "answer_line_ids": ["N08", "N33"],
            },
            {
                "id": "Q2",
                "text": ex["r5_contract"]["questions"][1]["text"],
                "hook_line_id": "N02",
                "answer_line_ids": ["N19"],
            },
            {
                "id": "Q3",
                "text": ex["r5_contract"]["questions"][2]["text"],
                "hook_line_id": "N02",
                "answer_line_ids": ["N33"],
            },
        ],
        "blocks": [
            {
                "id": "B1",
                "line_ids": ["N01", "N02", "N08"],
                "question_ids": ["Q1"],
                "takeaway_line_id": "N08",
                "professional_update": False,
            },
            {
                "id": "B2",
                "line_ids": ["N19"],
                "question_ids": ["Q2"],
                "takeaway_line_id": "N19",
                "professional_update": False,
            },
            {
                "id": "B3",
                "line_ids": ["N33"],
                "question_ids": ["Q3"],
                "takeaway_line_id": "N33",
                "professional_update": True,
            },
        ],
    }

    script_data = {
        "schema_version": "1.0",
        "title": "PYH-001 gạo lứt muối mè",
        "language": "vi",
        "format_profile": "explain_first_v1",
        "lines": lines,
    }
    board_data = {
        "title": "PYH-001 gạo lứt muối mè",
        "quality_profile": "r5_v1",
        "r5_contract": r5_contract,
        "scenes": scenes,
    }
    write_yaml_atomic(rev / "evidence/ledger.yaml", ex["evidence_ledger"])
    write_yaml_atomic(rev / "script/script.yaml", script_data)
    write_yaml_atomic(rev / "storyboard/storyboard.yaml", board_data)
    write_yaml_atomic(rev / "assets/asset-manifest.yaml", manifest)
    write_yaml_atomic(rev / "assets/license-ledger.yaml", {"schema_version": "2.0", "entries": []})
    write_yaml_atomic(
        rev / "script/outline.yaml",
        {
            "schema_version": "1.0",
            "title": "PYH-001 gạo lứt muối mè",
            "chapters": [
                {"id": "CH01", "title": "Mở đầu", "goal": "Đặt câu hỏi", "claim_ids": [], "target_seconds": 30},
                {"id": "CH02", "title": "Chốt ý", "goal": "Tổng kết", "claim_ids": [], "target_seconds": 30},
            ],
        },
    )
    gate_review.snapshot_r5_assets(rev, Storyboard.model_validate(board_data))
    write_posts_fixture(rev)
    write_critic_review_fixture(project)
    return project, rev


# ---------------------------------------------------------------------------
# Item 1 (3D.35): Placeholder actions, internal codes, and clean PYH-001 pass
# ---------------------------------------------------------------------------


def test_placeholder_actions_blocked_across_contract_parts_and_validate_step(tmp_path: Path) -> None:
    ex2 = _load_excerpt("pyh002_rev002_excerpt.yaml")
    s01 = next(s for s in ex2["scenes"] if s["id"] == "S01")
    board, script = _make_r5_board_and_script(ex2, scenes=[s01])

    with pytest.raises(ValueError) as exc_info:
        validate_r5_contract(board, script)
    msg = str(exc_info.value)
    assert "khung_hinh_dan_chuyen" in msg
    assert "canh_S01_1" in msg
    assert "chuyen_nhip_y_1" in msg
    assert "lam_ro_y_chinh_1" in msg
    assert "thay bằng chủ thể, vùng/bộ phận" in msg

    # Earlier per-part check rejects the placeholder scene immediately.
    with pytest.raises(ValueError, match="khung_hinh_dan_chuyen"):
        storyboard_parts._validate_part_scene(s01, tmp_path / "revisions/001", "S01")

    # runner.validate_step_outputs (used by `healthvideo validate --step storyboard_design`) sees it via parts & full board.
    project = create_v2_project_fixture(tmp_path / "projects", state=WorkflowState.DRAFT_READY)
    rev = project / "revisions/001"
    part_script = Script.model_validate({
        "schema_version": "1.0",
        "title": "PYH-002 part check",
        "language": "vi",
        "format_profile": "explain_first_v1",
        "lines": [next(line for line in ex2["script_lines"] if line["id"] == "N01")],
    })
    write_yaml_atomic(rev / "script/script.yaml", part_script.model_dump(mode="json"))
    (rev / "storyboard/storyboard.yaml").unlink(missing_ok=True)
    part_payload = {
        **s01,
        "script_sha256": storyboard_parts.script_hashes(rev)["S01"],
        "status": "ok",
    }
    write_yaml_atomic(rev / "storyboard/parts/S01.yaml", part_payload)
    errors = runner.validate_step_outputs(tmp_path, project.name, "storyboard_design")
    assert any("khung_hinh_dan_chuyen" in err for err in errors)


def test_internal_codes_blocked_on_real_pyh004_and_medical_tokens_allowed() -> None:
    ex4 = _load_excerpt("pyh004_rev001_excerpt.yaml")
    board, script = _make_r5_board_and_script(ex4)

    with pytest.raises(ValueError) as exc_info:
        validate_r5_contract(board, script)
    msg = str(exc_info.value)
    for code in ("Q1", "Q2", "Q3", "Q4"):
        assert code in msg
    assert "khung_hinh_chot_y" in msg
    assert "bỏ mã nội bộ khỏi chữ trên màn hình" in msg

    # Also verify C01/S05/N03/SH02 are blocked while legitimate medical tokens (CD4, CoQ10, Vitamin C, B12, D3) pass.
    base_scene = ex4["scenes"][0]
    for bad_text, expected_code in [
        ("Bằng chứng C01 mới", "C01"),
        ("Xem lại S05", "S05"),
        ("Theo lời N03", "N03"),
        ("Chuyển SH02", "SH02"),
    ]:
        mut = json.loads(json.dumps(base_scene))
        mut["shots"] = [{
            **mut["shots"][0],
            "actions": [{
                **mut["shots"][0]["actions"][0],
                "actor": "vien_c_sui",
                "compartment": "coc_nuoc",
                "change": "sui_bot_hoa_tan",
                "outcome": "hien_cau_hoi_chinh",
            }],
            "text_windows": [{**mut["shots"][0]["text_windows"][0], "text": bad_text}],
        }]
        findings = scene_r5_shot_findings(Scene.model_validate(mut))
        assert any(f["rule"] == "r5.internal_code_text" and expected_code in f["message"] for f in findings)

    for ok_text in ("Tế bào CD4 bảo vệ", "CoQ10 và Vitamin C", "Vitamin B12 và D3"):
        mut = json.loads(json.dumps(base_scene))
        mut["shots"] = [{
            **mut["shots"][0],
            "actions": [{
                **mut["shots"][0]["actions"][0],
                "actor": "te_bao_cd4",
                "compartment": "hang_rao_mien_dich",
                "change": "kich_hoat_dap_ung",
                "outcome": "neu_ten_chi_so_dung",
            }],
            "text_windows": [{**mut["shots"][0]["text_windows"][0], "text": ok_text}],
        }]
        findings = scene_r5_shot_findings(Scene.model_validate(mut))
        assert not findings, f"Unexpected finding for {ok_text!r}: {findings}"


def test_clean_real_pyh001_rev004_excerpt_passes() -> None:
    ex1 = _load_excerpt("pyh001_rev004_excerpt.yaml")
    board, script = _make_r5_board_and_script(ex1)
    validate_r5_contract(board, script)


# ---------------------------------------------------------------------------
# Item 2: ReferenceDistribution requires numeric data + prompt sync
# ---------------------------------------------------------------------------


def test_reference_distribution_data_rule_on_real_pyh002_and_pyh006() -> None:
    ex2 = _load_excerpt("pyh002_rev002_excerpt.yaml")
    ex6 = _load_excerpt("pyh006_rev001_excerpt.yaml")

    s30 = Scene.model_validate(next(s for s in ex2["scenes"] if s["id"] == "S30"))
    s31 = Scene.model_validate(next(s for s in ex2["scenes"] if s["id"] == "S31"))
    s32 = Scene.model_validate(next(s for s in ex2["scenes"] if s["id"] == "S32"))
    s02 = Scene.model_validate(next(s for s in ex6["scenes"] if s["id"] == "S02"))
    s05 = Scene.model_validate(next(s for s in ex6["scenes"] if s["id"] == "S05"))

    def rd_errors(scene: Scene) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for f in scene_r5_shot_findings(scene):
            if f["rule"] == "component.ReferenceDistribution.reference_data":
                out.setdefault(f["shot"], []).append(f["message"])
        return out

    # S30 has "2 giờ" and "6 giờ" in narration: SH02 ("Trong 2 giờ") and SH03 ("Mốc 6 giờ") pass; SH01/SH04 fail.
    s30_errs = rd_errors(s30)
    assert "S30_SH02" not in s30_errs
    assert "S30_SH03" not in s30_errs
    assert "S30_SH01" in s30_errs and "TakeawayCard" in s30_errs["S30_SH01"][0]
    assert "S30_SH04" in s30_errs

    # S31 narration says spoken "sáu giờ"; SH01 ("Mốc 6 giờ") matches spoken "sáu" -> passes; SH02/SH04 fail.
    s31_errs = rd_errors(s31)
    assert "S31_SH01" not in s31_errs
    assert "S31_SH02" in s31_errs
    assert "S31_SH04" in s31_errs

    # S32 narration has no numbers at all -> all RD shots fail and suggest TakeawayCard/StoryShot/ScaleChain.
    s32_errs = rd_errors(s32)
    assert set(s32_errs) == {"S32_SH01", "S32_SH02", "S32_SH03", "S32_SH04"}
    assert all("StoryShot" in msgs[0] and "ScaleChain" in msgs[0] for msgs in s32_errs.values())

    # PYH-006: S02 has no numbers -> fails; S05 has 24/72 -> both S05_SH01 and S05_SH02 pass RD rule.
    assert set(rd_errors(s02)) == {"S02_SH01", "S02_SH02"}
    assert rd_errors(s05) == {}


def test_storyboard_prompts_reflect_updated_component_and_metadata_rules() -> None:
    runner_block = runner._r5_prompt_block("storyboard_design", "pyh-test")
    prompt_md = Path("src/healthvideo/prompts/storyboard_design.md").read_text(encoding="utf-8")

    for text in (runner_block, prompt_md):
        assert "ReferenceDistribution" in text
        assert "TakeawayCard" in text
        assert "StoryShot" in text
        assert "không chỉ gắn mỗi mascot" in text
        assert "Cấm đặt thông tin nghiên cứu" in text
        assert "mã nội bộ" in text
        assert "khung_hinh_dan_chuyen" in text


# ---------------------------------------------------------------------------
# Item 3 (3D.37): Consecutive presentation hash syncs find baseline
# ---------------------------------------------------------------------------


def test_consecutive_presentation_drift_syncs_and_blocks_locked_medical_edit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, rev = _seed_pyh001_real_project(tmp_path, monkeypatch)
    gate_review.approve_gate(project, GateKind.MEDICAL, reviewer="BS Duyệt", now=NOW)
    manifest_data = read_yaml(project / "project.yaml")
    manifest_data["state"] = WorkflowState.PRODUCTION_IN_PROGRESS.value
    write_yaml_atomic(project / "project.yaml", manifest_data)

    sb_path = rev / "storyboard/storyboard.yaml"
    approval_path = rev / gate_review.MEDICAL_APPROVAL_ARTIFACT

    # Round 1: save repair checkpoint, edit presentation-only field, sync via recover_presentation_approval_drift.
    pr.save_repair_checkpoint(project, pr.repair_files(project))
    sb1 = read_yaml(sb_path)
    sb1["scenes"][0]["shots"][0]["actions"][0]["outcome"] = "mo_chu_de_vong_1"
    write_yaml_atomic(sb_path, sb1)

    res1 = pr.recover_presentation_approval_drift(project)
    assert res1["status"] == "synced"
    baselines_path = rev / pr.PRESENTATION_BASELINES
    assert baselines_path.is_file()
    hash_after_r1 = read_yaml(approval_path)["artifact_hashes"]["storyboard/storyboard.yaml"]

    # Round 2: NO repair-checkpoint saved! Edit presentation again -> must STILL sync via persisted baseline.
    sb2 = read_yaml(sb_path)
    sb2["scenes"][0]["shots"][0]["actions"][0]["outcome"] = "mo_chu_de_vong_2"
    write_yaml_atomic(sb_path, sb2)

    res2 = pr.recover_presentation_approval_drift(project)
    assert res2["status"] == "synced"
    hash_after_r2 = read_yaml(approval_path)["artifact_hashes"]["storyboard/storyboard.yaml"]
    assert hash_after_r2 != hash_after_r1
    assert gate_review.verify_approval_hashes(
        rev, GateApprovalRecord.model_validate(read_yaml(approval_path)),
    )["valid"] is True

    # Round 3: locked medical field tampered -> MUST stay blocked, approval hashes untouched.
    approval_before_r3 = approval_path.read_bytes()
    sb3 = read_yaml(sb_path)
    sb3["scenes"][0]["narration"] = "Lời đọc y khoa bị sửa trái phép."
    write_yaml_atomic(sb_path, sb3)

    res3 = pr.recover_presentation_approval_drift(project)
    assert res3["status"] == "needs_revise_product"
    assert approval_path.read_bytes() == approval_before_r3


# ---------------------------------------------------------------------------
# Item 4: CLI `produce` syncs presentation drift via shared helper
# ---------------------------------------------------------------------------


def test_cli_produce_syncs_presentation_drift_like_runner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, rev = _seed_pyh001_real_project(tmp_path, monkeypatch)
    gate_review.approve_gate(project, GateKind.MEDICAL, reviewer="BS Duyệt", now=NOW)
    manifest_data = read_yaml(project / "project.yaml")
    manifest_data["state"] = WorkflowState.PRODUCTION_IN_PROGRESS.value
    write_yaml_atomic(project / "project.yaml", manifest_data)

    # Seed baseline with round-1 checkpoint sync, then make a second presentation-only edit without syncing.
    sb_path = rev / "storyboard/storyboard.yaml"
    approval_path = rev / gate_review.MEDICAL_APPROVAL_ARTIFACT
    pr.save_repair_checkpoint(project, pr.repair_files(project))
    sb1 = read_yaml(sb_path)
    sb1["scenes"][0]["shots"][0]["actions"][0]["outcome"] = "mo_chu_de_round_1"
    write_yaml_atomic(sb_path, sb1)
    assert pr.recover_presentation_approval_drift(project)["status"] == "synced"

    sb2 = read_yaml(sb_path)
    sb2["scenes"][0]["shots"][0]["actions"][0]["outcome"] = "mo_chu_de_cli_round_2"
    write_yaml_atomic(sb_path, sb2)

    from healthvideo.workflows import voice_prep

    monkeypatch.setattr(voice_prep, "narration_pronunciation_candidates", lambda *a, **k: {"terms": []})
    _r5_alignment(monkeypatch)
    monkeypatch.setattr(produce, "mix_sfx", lambda voice, events, *, out, **k: out.parent.mkdir(parents=True, exist_ok=True) or out.write_bytes(voice.read_bytes()) and out)
    monkeypatch.setattr(produce, "_is_real_render_runner", lambda *_: False)
    monkeypatch.setattr(produce, "_measure_production_frame_qa", lambda *a, **k: {"long": None, "clips": {}})
    monkeypatch.setattr(produce, "validate_r5_render_report", lambda *a, **k: None)
    monkeypatch.setattr(produce, "render_optional_thumbnail", lambda *a, **k: None)

    def fake_render(argv: list[str]) -> int:
        out = Path(argv[argv.index("--output") + 1]) if "--output" in argv else Path(argv[-1])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"synthetic-mp4")
        return 0

    monkeypatch.setattr(cli, "run_render_argv", fake_render)

    runner_cli = CliRunner()
    # dry-run must NOT mutate medical-approval.yaml
    approval_before_dry = approval_path.read_bytes()
    dry_res = runner_cli.invoke(cli.app, ["produce", str(project), "--dry-run", "--no-music"])
    assert dry_res.exit_code == 1  # dry-run does not sync stale approval
    assert approval_path.read_bytes() == approval_before_dry

    # Real CLI produce syncs presentation drift and renders cleanly.
    res = runner_cli.invoke(cli.app, ["produce", str(project), "--tts", "silent", "--no-music"])
    assert res.exit_code == 0, res.output
    assert "Synced presentation approval hashes" in res.output
    assert "Rendered video:" in res.output
    assert (rev / "renders/video.mp4").is_file()

    # Tamper a locked medical field -> CLI refuses with current medical approval error.
    sb3 = read_yaml(sb_path)
    sb3["scenes"][0]["narration"] = "Nội dung y khoa bị đổi."
    write_yaml_atomic(sb_path, sb3)
    bad_res = runner_cli.invoke(cli.app, ["produce", str(project), "--tts", "silent", "--no-music"])
    assert bad_res.exit_code == 1
    assert "Production requires a current medical approval" in bad_res.output


# ---------------------------------------------------------------------------
# Item 5: Pending candidates skipped on identical inputs, archived on change
# ---------------------------------------------------------------------------


def test_produce_pending_candidates_skip_vs_archive_on_input_or_code_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, rev = _seed_pyh001_real_project(tmp_path, monkeypatch, with_illustration=True)
    gate_review.approve_gate(project, GateKind.MEDICAL, reviewer="BS Duyệt", now=NOW)

    from healthvideo.workflows import voice_prep

    monkeypatch.setattr(voice_prep, "narration_pronunciation_candidates", lambda *a, **k: {"terms": []})
    _r5_alignment(monkeypatch)
    monkeypatch.setattr(produce, "mix_sfx", lambda voice, events, *, out, **k: out.parent.mkdir(parents=True, exist_ok=True) or out.write_bytes(voice.read_bytes()) and out)
    monkeypatch.setattr(produce, "_is_real_render_runner", lambda *_: False)
    monkeypatch.setattr(produce, "_measure_production_frame_qa", lambda *a, **k: {"long": None, "clips": {}})
    monkeypatch.setattr(produce, "validate_r5_render_report", lambda *a, **k: None)
    monkeypatch.setattr(produce, "render_optional_thumbnail", lambda *a, **k: None)

    def fake_gen(prompt: str, *, out: Path, width: int, height: int, seed: int) -> Path:
        out.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (width, height), (247, 244, 236)).save(out)
        return out

    monkeypatch.setattr(produce, "generate_illustration", fake_gen, raising=False)
    monkeypatch.setattr(
        produce,
        "prepare_contact_sheet",
        lambda root, **_k: write_yaml_atomic(
            root / produce.CANDIDATES,
            {
                **read_yaml(root / produce.CANDIDATES),
                "contact_sheet": {
                    "path": "reviews/visual/contact-sheet-001.jpg",
                    "sha256": "a" * 64,
                },
            },
        ),
    )

    render_calls: list[int] = []
    source_sha = {"value": "code-v1"}
    monkeypatch.setattr(
        produce,
        "renderer_identity",
        lambda: {"name": "remotion", "package_version": "4.0.522", "source_sha256": source_sha["value"]},
    )

    def fake_render(argv: list[str]) -> int:
        render_calls.append(len(render_calls) + 1)
        out = Path(argv[argv.index("--output") + 1]) if "--output" in argv else Path(argv[-1])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(f"mp4-build-{len(render_calls)}".encode())
        return 0

    monkeypatch.setattr(cli, "run_render_argv", fake_render)
    runner_cli = CliRunner()

    # Build #1: renders video and creates pending candidates.yaml with contact_sheet.
    r1 = runner_cli.invoke(cli.app, ["produce", str(project), "--tts", "silent", "--no-music"])
    assert r1.exit_code == 0, r1.output
    assert "Rendered video:" in r1.output
    assert len(render_calls) == 1
    cand_path = rev / produce.CANDIDATES
    assert cand_path.is_file()
    cand_bytes_1 = cand_path.read_bytes()

    # Build #2 with unchanged inputs & code: skips render cleanly, preserves candidates.yaml, reports clearly.
    r2 = runner_cli.invoke(cli.app, ["produce", str(project), "--tts", "silent", "--no-music"])
    assert r2.exit_code == 0, r2.output
    assert "Skipped render (pending visual review)" in r2.output
    assert "Rendered video:" not in r2.output
    assert len(render_calls) == 1
    assert cand_path.read_bytes() == cand_bytes_1

    # Build #3 after storyboard presentation edit: archives old candidates.yaml (NOT deleted!) and re-renders.
    pr.save_repair_checkpoint(project, pr.repair_files(project))
    sb_path = rev / "storyboard/storyboard.yaml"
    sb = read_yaml(sb_path)
    sb["scenes"][0]["shots"][0]["actions"][0]["outcome"] = "mo_chu_de_moi"
    write_yaml_atomic(sb_path, sb)

    r3 = runner_cli.invoke(cli.app, ["produce", str(project), "--tts", "silent", "--no-music"])
    assert r3.exit_code == 0, r3.output
    assert "Archived stale visual candidates:" in r3.output
    assert "Rendered video:" in r3.output
    assert len(render_calls) == 2
    archived_files = sorted((rev / "reviews/visual/archive").glob("candidates-*.yaml"))
    assert len(archived_files) == 1
    assert archived_files[0].read_bytes() == cand_bytes_1

    # Build #4 after shared render code change (renderer_identity source_sha256): archives & re-renders again.
    cand_bytes_2 = cand_path.read_bytes()
    source_sha["value"] = "code-v2"
    r4 = runner_cli.invoke(cli.app, ["produce", str(project), "--tts", "silent", "--no-music"])
    assert r4.exit_code == 0, r4.output
    assert "Archived stale visual candidates:" in r4.output
    assert "Rendered video:" in r4.output
    assert len(render_calls) == 3
    archived_files_2 = sorted((rev / "reviews/visual/archive").glob("candidates-*.yaml"))
    assert len(archived_files_2) == 2
    assert any(p.read_bytes() == cand_bytes_2 for p in archived_files_2)


# ---------------------------------------------------------------------------
# Item 6: Stale repair/block incidents close when their condition is resolved
# ---------------------------------------------------------------------------


def test_stale_medical_approval_incident_clears_after_hash_sync_and_logs_activity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    ex1 = _load_excerpt("pyh001_rev004_excerpt.yaml")
    project, rev = _seed_pyh001_real_project(tmp_path, monkeypatch)
    gate_review.approve_gate(project, GateKind.MEDICAL, reviewer="BS Duyệt", now=NOW)
    manifest_data = read_yaml(project / "project.yaml")
    manifest_data["state"] = WorkflowState.PRODUCTION_IN_PROGRESS.value
    write_yaml_atomic(project / "project.yaml", manifest_data)
    write_yaml_atomic(
        queue_path(tmp_path),
        {
            "version": 1,
            "entries": [_serialize_entry(QueueEntry(slug=project.name, title="PYH-001", question="Q?", added=NOW.date()))],
        },
    )

    # First induce genuine approval drift so medical-approval is NOT current.
    pr.save_repair_checkpoint(project, pr.repair_files(project))
    sb_path = rev / "storyboard/storyboard.yaml"
    sb = read_yaml(sb_path)
    sb["scenes"][0]["shots"][0]["actions"][0]["outcome"] = "mo_chu_de_drifted"
    write_yaml_atomic(sb_path, sb)

    holds_path = holds.path_for(tmp_path, project.name)
    real_repair = dict(ex1["holds_repair"])
    real_repair["revision"] = "001"
    real_repair["phase"] = "needs_attention"
    real_repair["attempts"] = 6
    real_repair["attempts_before_incident"] = 5
    real_repair["incident"] = {
        "state": "production_in_progress",
        "reason": "Production requires a current medical approval",
    }
    real_repair["incident_key"] = ex1["journal_medical_approval_incident"]["key"]
    holds.write_repair(holds_path, real_repair)
    write_block_fixture(holds_path.with_name("blocked.txt"), "Production requires a current medical approval")

    monkeypatch.setattr(repair_service, "_active", lambda *_: False)
    monkeypatch.setattr(repair_service, "_repair_attempt_live", lambda *_: False)

    # Condition STILL fails -> reconcile_stale_repair_incident must NOT clear the incident.
    assert repair_service.reconcile_stale_repair_incident(tmp_path, project.name) is None
    assert holds.read_repair(holds_path)["phase"] == "needs_attention"
    assert holds.block(tmp_path, project.name) is not None

    # Sync presentation drift -> `_ensure_v2_medical_approval_current` now passes.
    assert pr.recover_presentation_approval_drift(project)["status"] == "synced"

    # Next repair_once reconciles and closes the stale incident cleanly + writes activity.jsonl.
    outcome = repair_service.repair_once(
        tmp_path, project.name, invoke=lambda *a, **k: pytest.fail("must not diagnose resolved incident"),
    )
    assert outcome == "idle"
    updated_repair = holds.read_repair(holds_path)
    assert updated_repair["phase"] == "resolved"
    assert updated_repair["attempts"] == 6
    assert "incident" not in updated_repair
    assert holds.block(tmp_path, project.name) is None

    activity_lines = [
        json.loads(line)
        for line in (tmp_path / "topics/logs/activity.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert any(
        row.get("event") == "stale_incident_resolved"
        and row.get("slug") == project.name
        and row.get("cleared_repair") is True
        and row.get("cleared_block") is True
        for row in activity_lines
    )

    # Dashboard no longer reports project as blocked or under active repair.
    assert dashboard._project_repair_summary(tmp_path, project.name, {}) is None
    handler = dashboard.project_handler(
        tmp_path,
        project.name,
        gate=None,
        paused=False,
        blocked_note="",
        running_jobs=[],
    )
    assert handler["kind"] == "idle"


def test_runner_turn_reconciles_stale_repair_incident_and_allows_progress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    ex1 = _load_excerpt("pyh001_rev004_excerpt.yaml")
    project, _rev = _seed_pyh001_real_project(tmp_path, monkeypatch)
    gate_review.approve_gate(project, GateKind.MEDICAL, reviewer="BS Duyệt", now=NOW)
    manifest_data = read_yaml(project / "project.yaml")
    manifest_data["state"] = WorkflowState.PRODUCTION_IN_PROGRESS.value
    write_yaml_atomic(project / "project.yaml", manifest_data)
    write_yaml_atomic(
        queue_path(tmp_path),
        {
            "version": 1,
            "entries": [_serialize_entry(QueueEntry(slug=project.name, title="PYH-001", question="Q?", added=NOW.date()))],
        },
    )

    holds_path = holds.path_for(tmp_path, project.name)
    real_repair = dict(ex1["holds_repair"])
    real_repair["revision"] = "001"
    real_repair["attempts"] = 6
    real_repair["incident"] = {
        "state": "production_in_progress",
        "reason": "Production requires a current medical approval",
    }
    holds.write_repair(holds_path, real_repair)
    write_block_fixture(holds_path.with_name("blocked.txt"), "Production requires a current medical approval")

    monkeypatch.setattr(repair_service, "_repair_attempt_live", lambda *_: False)
    produced: list[str] = []
    deps = runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda _: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda _: None,
        python_steps={"produce": lambda p: produced.append(p.name)},
        changed_code_paths=lambda _: [],
        invoke=lambda *a, **k: pytest.fail("unexpected agent call"),
        visual_review_pending=lambda _: False,
        product_review_pending=lambda _: False,
    )
    report = runner.run_queue(tmp_path, deps, once=True)
    assert report.blocked == []
    assert produced == [project.name]
    assert holds.read_repair(holds_path)["phase"] == "resolved"
    assert holds.block(tmp_path, project.name) is None
