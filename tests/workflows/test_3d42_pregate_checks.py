"""Offline regression and replay tests for 3D.42 pre-gate factory checks and 3D.40 fixes."""

from __future__ import annotations

import json
from collections import Counter
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from healthvideo.domain.asset_manifest import AssetManifest
from healthvideo.domain.outline import Outline
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.domain.quality_standards import (
    R5Contract,
    illustration_integrity_findings,
    render_input_presentation_findings,
    scene_r5_shot_findings,
    validate_r5_contract,
)
from healthvideo.domain.script import Script
from healthvideo.domain.storyboard import (
    Anatomy3DProjectedAnchors,
    Anatomy3DSpec,
    Scene,
    Storyboard,
)
from healthvideo.qa.script import review_script_structure
from healthvideo.qa.subtitles import parse_srt
from healthvideo.render.quality import (
    R5RuntimeStoryboard,
    measure_r5_quality,
    validate_r5_quality,
)
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.storage.project_layout import resolve_project_layout
from healthvideo.storage.queue import QueueEntry, add_to_queue
from healthvideo.workflows import (
    conference_run,
    dashboard,
    decision,
    product_review,
    repair_service,
    review_budget,
    runner,
)
from healthvideo.workflows.produce import anatomy3d_render_props
from healthvideo.workflows.subtitles import split_line_srt
from healthvideo.workflows.visual_review import validate_style_issues
from tests.helpers import create_v2_project_fixture

FIXTURES_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "3d42_pregate"
PROMPTS_DIR = Path(__file__).resolve().parents[2] / "src" / "healthvideo" / "prompts"


def _load_fixture(name: str) -> dict:
    return yaml.safe_load((FIXTURES_DIR / name).read_text(encoding="utf-8"))


def test_item1_pyh001_r004_blocks_reused_duplicate_bytes_and_mismatched_illustrations() -> None:
    vis = _load_fixture("pyh001_rev004_visuals_excerpt.yaml")
    manifest = AssetManifest.model_validate(vis["asset_manifest"])
    board = Storyboard.model_validate(vis["storyboard"])

    findings = illustration_integrity_findings(board, manifest)
    counts = Counter(f["rule"] for f in findings)

    assert counts["visual.illustration_reuse"] >= 10
    assert counts["visual.duplicate_bytes"] >= 1
    assert counts["visual.illustration_prompt_mismatch"] >= 1
    assert any(
        f["rule"] == "visual.duplicate_bytes"
        and "pr4-02-care-team-consult.png" in f["message"]
        and "dietitian-review-desk.png" in f["message"]
        for f in findings
    )


def test_item1_visual_review_blocks_select_on_anatomy_defect_and_content_mismatch() -> None:
    for code in ("style_anatomy_defect", "style_content_mismatch"):
        with pytest.raises(ValueError, match="select"):
            validate_style_issues({
                "decision": "select",
                "selected": "c1",
                "style_issues": [{"code": code, "detail": "Sơ đồ sai mạch lời đọc"}],
            })

    vr_prompt = (PROMPTS_DIR / "visual_review.md").read_text(encoding="utf-8")
    assert len(vr_prompt.splitlines()) <= 60
    assert "style_anatomy_defect" in vr_prompt
    assert "style_content_mismatch" in vr_prompt


def test_item2_pyh001_r004_blocks_internal_tiers_slug_credits_and_in_scene_credit() -> None:
    vis = _load_fixture("pyh001_rev004_visuals_excerpt.yaml")
    findings = render_input_presentation_findings(vis["render_input"])
    counts = Counter(f["rule"] for f in findings)

    # 3D.44: Current renderer (8de1966 tierLabels.ts + CreditCard.tsx) localizes organ/tissue/physiology
    # to Vietnamese, suppresses internal keys (pathology/pathophysiology/energy_protein/deficit_risk),
    # and maps the 3 known PYH-001 r5_assets slugs via KNOWN_ASSET_DISPLAY_NAMES_VI.
    assert counts["r5.internal_tier_label"] == 0
    assert counts["r5.credit_slug_title"] == 0
    assert counts["r5.in_scene_credit"] >= 1
    assert counts["r5.internal_label_text"] == 0

    # Unknown slug title not in KNOWN_ASSET_DISPLAY_NAMES_VI must still fail r5.credit_slug_title.
    unknown_slug = render_input_presentation_findings({
        "scenes": [],
        "r5_assets": [{
            "id": "servier-heart-valve",
            "path": "assets/r5/servier-heart-valve.png",
            "title": "servier-heart-valve",
            "author": "Servier",
            "repository": "smart.servier.com",
            "license": "CC BY 4.0",
            "license_url": "https://creativecommons.org/licenses/by/4.0/",
            "source_page": "https://smart.servier.com/smart_image/heart/",
        }],
    })
    assert any(f["rule"] == "r5.credit_slug_title" for f in unknown_slug)

    # Actual internal tokens/slugs/filenames that render raw on screen must still fail
    # r5.internal_tier_label / r5.internal_label_text, while valid Vietnamese labels pass.
    # Note: "Test" (capitalized) is not caught by isInternalTierKeyOrSlug, so localizeTierLabel renders it raw.
    bad_labels = scene_r5_shot_findings({
        "id": "S99",
        "visual": "whiteboard",
        "narration": "Thử nghiệm nhãn.",
        "shots": [{
            "id": "SH1",
            "kind": "mechanism",
            "tier": "Test",
            "component": "ScaleChain",
            "actions": [],
            "text_windows": [
                {"kind": "scale_bar", "text": "Cơ thể → pathology → deficit_risk"},
                {"kind": "label", "text": "servier-liver-gallbladder"},
                {"kind": "label", "text": "organ.png"},
            ],
        }],
    })
    assert any(f["rule"] == "r5.internal_tier_label" for f in bad_labels)
    assert sum(1 for f in bad_labels if f["rule"] == "r5.internal_label_text") == 3

    clean_vi_labels = scene_r5_shot_findings({
        "id": "S98",
        "visual": "whiteboard",
        "narration": "Tổng hợp protein và test nhanh HIV.",
        "shots": [{
            "id": "SH1",
            "kind": "mechanism",
            "tier": "Cơ quan",
            "component": "ScaleChain",
            "actions": [],
            "text_windows": [
                {"kind": "scale_bar", "text": "Vật liệu → Tổng hợp protein → Khối cơ"},
                {"kind": "label", "text": "Gam protein"},
                {"kind": "label", "text": "Test nhanh HIV"},
            ],
        }],
    })
    assert clean_vi_labels == []

    # Missing HTTPS license / source URL on CreditCard asset must fail metadata completeness.
    incomplete = render_input_presentation_findings({
        "scenes": [],
        "r5_assets": [{
            "id": "asset-1",
            "path": "assets/r5/organ.svg",
            "title": "Giải phẫu gan",
            "author": "Servier",
            "repository": "smart.servier.com",
            "license": "CC BY 4.0",
            "license_url": "",
            "source_page": "http://insecure.example.org",
        }],
    })
    assert any(f["rule"] == "r5.credit_metadata_incomplete" for f in incomplete)


def test_item2_anatomy3d_render_props_never_injects_in_scene_credit_and_vi_labels_pass() -> None:
    spec = Anatomy3DSpec.model_validate({
        "template": "organ_zoom",
        "organs": ["liver", "gallbladder"],
        "labels": [
            {"text": "Gan", "anchor": "liver", "line": 1},
            {"text": "Túi mật", "anchor": "gallbladder", "line": 1},
        ],
        "flows": [],
        "zoom_chain": ["Cơ thể", "Cơ quan", "Tế bào"],
    })
    scene = Scene.model_validate({
        "id": "S03",
        "start_frame": 0,
        "duration_frames": 120,
        "narration": "Giải phẫu gan.",
        "script_line_id": "N01",
        "on_screen_text": "Gan và túi mật",
        "visual": "anatomy_3d",
        "anatomy3d": spec.model_dump(),
    })
    props = anatomy3d_render_props(
        scene,
        (0,),
        "anatomy3d/S03/clip.mp4",
        Anatomy3DProjectedAnchors(frames={}),
        credit=None,
    )
    assert props.credit is None

    # Diacritic-free Vietnamese words ("quan", "Gan", "Tim") must never false-trigger internal-label rules.
    assert scene_r5_shot_findings(scene) == []
    scale_scene = {
        "id": "S04",
        "visual": "whiteboard",
        "narration": "Từ cơ thể đến cơ quan và tim mạch.",
        "on_screen_text": "Gan nhiễm mỡ và Tim mạch",
        "shots": [{
            "id": "SH1",
            "kind": "mechanism",
            "tier": "Cơ quan",
            "component": "ScaleChain",
            "actions": [],
            "text_windows": [
                {"kind": "scale_bar", "text": "Cơ thể → Cơ quan → Tế bào"},
                {"kind": "label", "text": "Gan khỏe mạnh"},
            ],
        }],
    }
    assert scene_r5_shot_findings(scale_scene) == []


def test_item3_reference_distribution_blocks_non_dist_and_allows_real_distribution() -> None:
    vis = _load_fixture("pyh001_rev004_visuals_excerpt.yaml")
    findings = render_input_presentation_findings(vis["render_input"])
    non_dist = [f for f in findings if f["rule"] == "component.ReferenceDistribution.non_distribution_data"]
    # 3D.44: Current renderer (8de1966 ReferenceDistribution.tsx selectReferenceDistributionMode)
    # renders PYH-001 r004 S21-S24/S26/S28/S35 as key_point_card (paged text list), S27 as forest_plot,
    # and S31 as venn_overlap — never as a bell curve — so 0 non_distribution_data findings are raised.
    assert len(non_dist) == 0

    # True positives: when selectReferenceDistributionMode stays in 'distribution' mode (bell curve),
    # non-distribution data (dates, counts, single doses, incomplete RR/KTC, overlap comparisons) is blocked.
    dist_non_dist = scene_r5_shot_findings({
        "id": "S24",
        "visual": "whiteboard",
        "narration": "Cập nhật tháng 9 năm 2025 trên 120 bệnh nhân, liều 500 mg, RR 0,85 KTC 95%, tổng quan số 2.",
        "shots": [
            {
                "id": "SH_DATE",
                "kind": "story",
                "component": "ReferenceDistribution",
                "actions": [],
                "text_windows": [{"kind": "table", "text": "Tháng 9 năm 2025"}],
            },
            {
                "id": "SH_CNT",
                "kind": "story",
                "component": "ReferenceDistribution",
                "actions": [],
                "text_windows": [{"kind": "table", "text": "120 bệnh nhân"}],
            },
            {
                "id": "SH_DOSE",
                "kind": "story",
                "component": "ReferenceDistribution",
                "actions": [],
                "text_windows": [{"kind": "table", "text": "500 mg"}],
            },
            {
                "id": "SH_RR",
                "kind": "story",
                "component": "ReferenceDistribution",
                "actions": [],
                "text_windows": [{"kind": "table", "text": "RR 0,85 (KTC 95%)"}],
            },
            {
                "id": "SH_OV",
                "kind": "story",
                "component": "ReferenceDistribution",
                "actions": [],
                "text_windows": [{"kind": "table", "text": "Tổng quan số 2"}],
            },
        ],
    })
    joined = "\n".join(f["message"] for f in dist_non_dist)
    assert len(dist_non_dist) == 5
    for sample in ("Tháng 9 năm 2025", "120 bệnh nhân", "500 mg"):
        assert sample in joined
    assert "TakeawayCard" in joined
    assert any("forest plot" in f["message"] for f in dist_non_dist)
    assert any("hai vòng tròn giao nhau" in f["message"] for f in dist_non_dist)

    # Genuine biological distribution / reference band passes cleanly.
    ok_findings = scene_r5_shot_findings({
        "id": "S10",
        "visual": "whiteboard",
        "narration": "Phân bố bình thường men gan ALT ở 95% người khỏe mạnh từ 10 đến 40 U/L.",
        "shots": [{
            "id": "SH_DIST",
            "kind": "mechanism",
            "tier": "Lâm sàng",
            "component": "ReferenceDistribution",
            "actions": [],
            "text_windows": [{"kind": "table", "text": "Phân bố chuẩn 95% | 10–40 U/L"}],
        }],
    })
    assert ok_findings == []


def test_item1_to_3_pyh003_rev001_verbatim_no_false_positives() -> None:
    vis003 = _load_fixture("pyh003_rev001_visuals_excerpt.yaml")
    board = Storyboard.model_validate(vis003["storyboard"])
    manifest = AssetManifest.model_validate(vis003["asset_manifest"])

    # Disk SHA-256 digests on PYH-003 r001 illustrations are all distinct.
    disk_hashes = vis003["disk_illustration_sha256"]
    assert len(disk_hashes) == len(set(disk_hashes.values())) == 6

    findings = illustration_integrity_findings(board, manifest)
    counts = Counter(f["rule"] for f in findings)
    assert counts["visual.duplicate_bytes"] == 0
    assert counts["visual.illustration_prompt_mismatch"] == 0
    # S31 genuinely reuses clinic-preparation.png already used at S46.
    assert counts["visual.illustration_reuse"] == 1
    assert findings[0]["scenes"] == ["S31"]

    shot_findings = [f for scene in board.scenes for f in scene_r5_shot_findings(scene)]
    assert shot_findings == []
    assert render_input_presentation_findings(vis003["render_input"]) == []


def test_item1_to_3_and_d1_clean_r5_pyh003_style_passes() -> None:
    def _anchor(line_id: str, phrase: str) -> dict:
        return {"kind": "phrase", "line_id": line_id, "phrase": phrase}

    start_anchor = {"kind": "scene_start"}
    end_anchor = {"kind": "scene_end"}
    script = Script.model_validate({
        "title": "Men gan tăng và thuốc bổ gan",
        "format_profile": "explain_first_v1",
        "lines": [
            {
                "id": "N01",
                "text": "ALT, AST là gì? Cần làm gì khi tờ phiếu khám sức khỏe ghi tăng men gan?",
                "purpose": "content",
            },
            {
                "id": "N02",
                "text": "Phân bố bình thường men gan ở 95% người khỏe mạnh từ 10 đến 40 U/L.",
                "purpose": "content",
            },
            {
                "id": "N03",
                "text": "Gan tổng hợp protein và xử lý thuốc trong từng tế bào gan.",
                "purpose": "content",
            },
            {
                "id": "N04",
                "text": "Ghi chép lại đơn thuốc đang dùng trước khi đi khám bác sĩ chuyên khoa.",
                "purpose": "content",
            },
        ],
    })
    board_data = {
        "title": "Men gan tăng",
        "format_profile": "youtube_long",
        "quality_profile": "r5_v1",
        "r5_contract": {
            "questions": [
                {"id": "Q1", "text": "ALT, AST là gì?", "hook_line_id": "N01", "answer_line_ids": ["N02", "N03"]},
                {"id": "Q2", "text": "Cần làm gì khi tờ phiếu khám sức khỏe ghi tăng men gan?", "hook_line_id": "N01", "answer_line_ids": ["N04"]},
            ],
            "blocks": [
                {"id": "B1", "line_ids": ["N01", "N02", "N03"], "question_ids": ["Q1"], "takeaway_line_id": "N03", "professional_update": True},
                {"id": "B2", "line_ids": ["N04"], "question_ids": ["Q2"], "takeaway_line_id": "N04", "professional_update": False},
            ],
        },
        "scenes": [
            {
                "id": "S01",
                "chapter_id": "CH01",
                "start_frame": 0,
                "duration_frames": 90,
                "narration": script.lines[0].text,
                "script_line_id": "N01",
                "visual": "whiteboard",
                "on_screen_text": "Phiếu xét nghiệm men gan",
                "shots": [{
                    "id": "S01_SH01",
                    "kind": "story",
                    "tier": "Lâm sàng",
                    "component": "StoryShot",
                    "asset_paths": ["assets/illustrations/lab-slip.png"],
                    "question_ids": ["Q1"],
                    "start": start_anchor,
                    "end": end_anchor,
                    "actions": [{"actor": "Người bệnh", "compartment": "Bàn khám", "change": "Cầm phiếu", "outcome": "Đọc chỉ số", "start": start_anchor, "end": end_anchor}],
                    "text_windows": [],
                }],
            },
            {
                "id": "S02",
                "chapter_id": "CH01",
                "start_frame": 90,
                "duration_frames": 300,
                "narration": script.lines[1].text,
                "script_line_id": "N02",
                "visual": "whiteboard",
                "on_screen_text": "Khoảng tham chiếu men gan 95%",
                "shots": [{
                    "id": "S02_SH01",
                    "kind": "mechanism",
                    "tier": "Lâm sàng",
                    "component": "ReferenceDistribution",
                    "asset_paths": [],
                    "question_ids": ["Q1"],
                    "start": start_anchor,
                    "end": end_anchor,
                    "actions": [
                        {
                            "actor": "Đường cong",
                            "compartment": "Trục chuẩn",
                            "change": "Vẽ phân bố",
                            "outcome": "Hiện khoảng 95%",
                            "start": start_anchor,
                            "end": _anchor("N02", "người khỏe mạnh"),
                        },
                        {
                            "actor": "Vùng tham chiếu",
                            "compartment": "Trục chuẩn",
                            "change": "Đánh dấu ngưỡng",
                            "outcome": "Hiện mốc 10–40",
                            "start": _anchor("N02", "người khỏe mạnh"),
                            "end": end_anchor,
                        },
                    ],
                    "text_windows": [{
                        "kind": "table",
                        "text": "Phân bố chuẩn 95%",
                        "start": _anchor("N02", "Phân bố bình thường"),
                        "end": _anchor("N02", "người khỏe mạnh"),
                    }],
                }],
            },
            {
                "id": "S03",
                "chapter_id": "CH01",
                "start_frame": 390,
                "duration_frames": 900,
                "narration": script.lines[2].text,
                "script_line_id": "N03",
                "visual": "anatomy_3d",
                "anatomy3d": {
                    "template": "organ_zoom",
                    "organs": ["liver"],
                    "labels": [{"text": "Gan", "anchor": "liver", "line": 1}],
                    "flows": [],
                    "zoom_chain": ["Cơ thể", "Cơ quan", "Tế bào"],
                },
            },
            {
                "id": "S04",
                "chapter_id": "CH02",
                "start_frame": 1290,
                "duration_frames": 90,
                "narration": script.lines[3].text,
                "script_line_id": "N04",
                "visual": "whiteboard",
                "on_screen_text": "Chuẩn bị hồ sơ khi đi khám",
                "shots": [{
                    "id": "S04_SH01",
                    "kind": "story",
                    "tier": "Lâm sàng",
                    "component": "StoryShot",
                    "asset_paths": ["assets/illustrations/clinic-prep.png"],
                    "question_ids": ["Q2"],
                    "start": start_anchor,
                    "end": end_anchor,
                    "actions": [{"actor": "Tay người bệnh", "compartment": "Bàn gỗ", "change": "Đặt hồ sơ", "outcome": "Chuẩn bị khám", "start": start_anchor, "end": end_anchor}],
                    "text_windows": [],
                }],
            },
        ],
    }
    board = Storyboard.model_validate(board_data)
    manifest = AssetManifest.model_validate({
        "assets": [
            {
                "path": "assets/illustrations/lab-slip.png",
                "kind": "illustration",
                "semantic": False,
                "source": "generated:flux2-klein-4b",
                "license": "Apache-2.0",
                "creator": "flux",
                "revision": "001",
                "seed": 101,
                "sha256": "a" * 64,
                "prompt": "Adult holding an unmarked laboratory sheet and clinical report at a clean desk.",
            },
            {
                "path": "assets/illustrations/clinic-prep.png",
                "kind": "illustration",
                "semantic": False,
                "source": "generated:flux2-klein-4b",
                "license": "Apache-2.0",
                "creator": "flux",
                "revision": "001",
                "seed": 102,
                "sha256": "b" * 64,
                "prompt": "Adult hand laying a blank folded medical document and prescription on a desk before clinic visit.",
            },
        ],
    })
    render_input = {
        "scenes": [s.model_dump(mode="json") for s in board.scenes],
        "r5_assets": [{
            "id": "servier-liver",
            "path": "assets/r5/servier-liver.svg",
            "title": "Giải phẫu gan mật",
            "author": "Servier",
            "repository": "smart.servier.com",
            "license": "CC BY 4.0",
            "license_url": "https://creativecommons.org/licenses/by/4.0/",
            "source_page": "https://smart.servier.com/smart_image/liver/",
        }],
    }

    assert illustration_integrity_findings(board, manifest) == []
    assert render_input_presentation_findings(render_input) == []
    validate_r5_contract(board, script, check_visual_variety=True, asset_manifest=manifest)
    est_board = R5RuntimeStoryboard.model_validate({**board.model_dump(), "estimated": True})
    report = measure_r5_quality(est_board)
    assert report.numerator_frames / report.denominator_frames <= 0.15
    assert report.issues == ()
    validate_r5_quality(report, estimated=True)


def test_item4_pyh001_r004_script_blocked_and_pyh003_r004_passes_structure_checks() -> None:
    d001 = _load_fixture("pyh001_rev004_script_outline.yaml")
    issues_001 = review_script_structure(
        Script.model_validate(d001["script"]),
        outline=Outline.model_validate(d001["outline"]),
        r5_contract=R5Contract.model_validate(d001["r5_contract"]),
    )
    blocking_001 = {issue.code for issue in issues_001 if issue.severity == "error"}
    warnings_001 = {issue.code: issue for issue in issues_001 if issue.severity == "warning"}
    assert blocking_001 == {
        "premature_negation_before_hook",
        "split_opening_question",
        "evidence_update_share_exceeded",
    }
    assert "bofu_missing_red_flags" in warnings_001
    assert "chờ bác sĩ quyết có bắt buộc không" in warnings_001["bofu_missing_red_flags"].message

    # A full-length script whose only structural finding is bofu_missing_red_flags must not be blocked.
    filler = " ".join(["Đây là câu giải thích cơ chế bình thường cho người bệnh."] * 5)
    warn_only_lines = [
        {"id": "N01", "text": "Bớt cơm có tự ổn không? Hôm nay mình cùng trả lời.", "purpose": "content"},
        *(
            {"id": f"N{idx:02d}", "text": filler, "purpose": "content"}
            for idx in range(2, 16)
        ),
        {"id": "N16", "text": "Hãy chuẩn bị hồ sơ và hỏi bác sĩ trong lần tái khám tới.", "purpose": "content"},
    ]
    warn_only_issues = review_script_structure(Script.model_validate({"title": "Test", "lines": warn_only_lines}))
    assert [i for i in warn_only_issues if i.severity == "error"] == []
    assert [i.code for i in warn_only_issues] == ["bofu_missing_red_flags"]

    d003 = _load_fixture("pyh003_rev004_script.yaml")
    issues_003 = review_script_structure(Script.model_validate(d003["script"]))
    assert issues_003 == []

    sr_prompt = (PROMPTS_DIR / "script_review.md").read_text(encoding="utf-8")
    assert len(sr_prompt.splitlines()) <= 60
    assert "TOFU" in sr_prompt and "BOFU" in sr_prompt


def test_item4_split_opening_question_ignores_multi_question_update_block() -> None:
    lines = [
        {"id": f"N{idx:02d}", "text": "Câu giải thích ngắn gọn về tình huống lâm sàng.", "purpose": "content"}
        for idx in range(1, 10)
    ]
    script = Script.model_validate({"title": "Hóc xương cá", "lines": lines})
    contract_shared = R5Contract.model_validate({
        "questions": [
            {"id": "Q1", "text": "Nắm cơm có đẩy xương sâu hơn?", "hook_line_id": "N01", "answer_line_ids": ["N02"]},
            {"id": "Q2", "text": "Sao lại liên quan mạch máu?", "hook_line_id": "N01", "answer_line_ids": ["N03"]},
            {"id": "Q3", "text": "Nên làm gì ngay?", "hook_line_id": "N01", "answer_line_ids": ["N06"]},
        ],
        "blocks": [
            {"id": "B1", "line_ids": ["N01", "N02"], "question_ids": ["Q1"], "takeaway_line_id": "N02", "professional_update": False},
            {"id": "B2", "line_ids": ["N03", "N04"], "question_ids": ["Q2"], "takeaway_line_id": "N04", "professional_update": False},
            {"id": "B3", "line_ids": ["N05"], "question_ids": ["Q1", "Q2"], "takeaway_line_id": "N05", "professional_update": True},
            {"id": "B4", "line_ids": ["N06", "N07"], "question_ids": ["Q3"], "takeaway_line_id": "N07", "professional_update": False},
            {"id": "B5", "line_ids": ["N08", "N09"], "question_ids": ["Q1", "Q2", "Q3"], "takeaway_line_id": "N09", "professional_update": False},
        ],
    })
    assert not any(i.code == "split_opening_question" for i in review_script_structure(script, r5_contract=contract_shared))

    contract_split = R5Contract.model_validate({
        "questions": contract_shared.model_dump()["questions"],
        "blocks": [
            {"id": "B1", "line_ids": ["N01", "N02"], "question_ids": ["Q1"], "takeaway_line_id": "N02", "professional_update": False},
            {"id": "B2", "line_ids": ["N03", "N04"], "question_ids": ["Q2"], "takeaway_line_id": "N04", "professional_update": False},
            {"id": "B4", "line_ids": ["N05"], "question_ids": ["Q1"], "takeaway_line_id": "N05", "professional_update": True},
            {"id": "B3", "line_ids": ["N06", "N07"], "question_ids": ["Q3"], "takeaway_line_id": "N07", "professional_update": False},
            {"id": "B5", "line_ids": ["N08", "N09"], "question_ids": ["Q1", "Q2", "Q3"], "takeaway_line_id": "N09", "professional_update": False},
        ],
    })
    assert any(i.code == "split_opening_question" for i in review_script_structure(script, r5_contract=contract_split))


def test_item5_unchanged_failed_render_blocked_across_entries_zero_budget(tmp_path: Path, monkeypatch) -> None:
    slug = "muoi-va-huyet-ap-v2"
    add_to_queue(tmp_path, QueueEntry(slug=slug, title="Test", question="Vì sao?", added=datetime(2026, 12, 8, tzinfo=UTC).date()))
    project = create_v2_project_fixture(tmp_path / "projects")
    write_yaml_atomic(
        project / "project.yaml",
        {**read_yaml(project / "project.yaml"), "state": WorkflowState.PRODUCTION_IN_PROGRESS.value},
    )
    rev = project / "revisions/001"
    render_dir = rev / "renders"
    render_dir.mkdir(parents=True, exist_ok=True)
    video_path = render_dir / "video.mp4"
    video_path.write_bytes(b"unchanged-cut")
    manifest_data = {
        "input_hash": "hash-1",
        "output": "renders/video.mp4",
        "scenes": [],
    }
    (render_dir / "render-manifest.json").write_text(
        json.dumps(manifest_data), encoding="utf-8",
    )
    monkeypatch.setattr(product_review, "render_is_stale", lambda *_: False)
    render_sha = product_review.render_hash(project)

    write_yaml_atomic(rev / product_review.PENDING, {"input_hash": "hash-1"})
    write_yaml_atomic(
        rev / product_review.LOG,
        {
            "version": 1,
            "submitted": 1,
            "rounds": [{
                "round": 1,
                "passed": False,
                "render_sha256": render_sha,
                "scores": {"hinh_ro": 5},
                "issues": [{"issue_id": "PR1-01", "at": "S01", "criterion": "hinh_ro", "problem": "p", "fix": "f"}],
            }],
        },
    )
    write_yaml_atomic(rev / "workflow/standards.yaml", {"quality_standard": {"profile": "r5_v1"}})
    write_yaml_atomic(rev / review_budget.LEDGER, {"version": 1, "stages": {"product": [{"event_id": "r1", "kind": "report"}]}})
    budget_before = review_budget.review_budget_status(rev, "product")["used"]
    monkeypatch.setattr(review_budget, "consume_review_budget", lambda *a, **k: pytest.fail("Budget must not be consumed"))

    # 1. next_product_action fails closed before budget check/return
    with pytest.raises(ValueError, match="Bản dựng chưa đổi"):
        product_review.next_product_action(project, root=tmp_path)

    # 2. Dashboard must not present blocked render as ready product_review
    (rev / "posts/posts.yaml").parent.mkdir(parents=True, exist_ok=True)
    write_yaml_atomic(rev / "posts/posts.yaml", {"title": "Test"})
    assert dashboard._project_pending_step(tmp_path, project, resolve_project_layout(project).manifest, "") is None

    # 3. Runner blocks before budget reservation
    deps = runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda p: resolve_project_layout(p).manifest.state,
        reject_note=lambda *_: None,
        python_steps={},
        changed_code_paths=lambda *_: [],
        invoke=lambda *a, **k: pytest.fail("Critic must not be invoked"),
        visual_review_pending=lambda *_: False,
    )
    report = runner.run_queue(tmp_path, deps, once=True)
    assert report.blocked == [slug]
    assert review_budget.review_budget_status(rev, "product")["used"] == budget_before


def test_3d40a_conference_honest_message_when_fix_attempted_or_unapplied(tmp_path: Path) -> None:
    root = tmp_path
    project = create_v2_project_fixture(root / "projects")
    write_yaml_atomic(
        project / "project.yaml",
        {**read_yaml(project / "project.yaml"), "state": WorkflowState.PRODUCTION_IN_PROGRESS.value},
    )
    rev = project / "revisions/001"
    board_path = rev / "storyboard/storyboard.yaml"
    write_yaml_atomic(board_path, {"scenes": [{"id": "S01", "visual": "whiteboard", "shots": [{"component": "ScaleChain"}]}]})
    write_yaml_atomic(rev / product_review.PENDING, {"input_hash": "h1"})
    log_path = rev / product_review.LOG
    latest = {
        "round": 2,
        "passed": False,
        "render_sha256": "sha",
        "issues": [{
            "issue_id": "PR1-02",
            "at": "S01",
            "criterion": "hinh_khop_loi",
            "problem": "Thiếu hình",
            "fix": "Sửa hình S01",
            "fixable": True,
            "blocking_safety": False,
        }],
    }
    write_yaml_atomic(log_path, {"rounds": [latest]})

    for status, expected_substr in (
        ("attempted", "thất bại hoặc chưa áp dụng được"),
        ("ready", "chưa được thực thi"),
    ):
        work = SimpleNamespace(
            request=SimpleNamespace(
                slug=project.name,
                revision="001",
                requester_role="product_critic",
                trigger="repeat_issue",
                conference_id="conf-1",
                issue=SimpleNamespace(issue_id="PR1-02", at="S01", problem="Thiếu hình", requested_fix="Sửa hình S01"),
                related_issues=[],
                history=[],
                roles={},
                locked=[],
            ),
            issue=latest["issues"][0],
            latest=latest,
            log=log_path,
            saved={"status": status, "round": 2, "decision": {"owner_role": "storyboard_director", "action": "Sửa", "targets": ["storyboard/storyboard.yaml:scenes.S01"], "close_criteria": ["Xong"]}},
            step="conference_followup",
            role="coordinator_senior",
            related=(),
            issues=latest["issues"],
            output_dir=lambda p: rev / "reviews/conferences/conf-1",
        )
        activity_path = root / repair_service.ACTIVITY_FILE
        activity_path.unlink(missing_ok=True)
        conference_run.run(root, project, work, decision._company(), lambda *a, **k: None)
        activity_text = activity_path.read_text(encoding="utf-8")
        assert "Issue vẫn mở sau khi giao sửa." not in activity_text
        assert expected_substr in activity_text


def test_3d40b_python_srt_avoids_splitting_vi_compounds_and_qa_warns() -> None:
    # Force a line wrap near column 42 right between "nghiên" and "cứu".
    text = "Dữ liệu này dựa trên chín nghiên cứu lâm sàng lớn."
    cues = split_line_srt(text, 0, 5000)
    for _, _, cue_text in cues:
        lines = cue_text.splitlines()
        for prev_line, next_line in pairwise(lines):
            assert not (prev_line.endswith("nghiên") and next_line.startswith("cứu"))

    bad_srt = (
        "1\n"
        "00:00:00,000 --> 00:00:03,000\n"
        "Tổng hợp từ chín nghiên\n"
        "cứu lâm sàng độc lập\n\n"
    )
    _, issues = parse_srt(bad_srt)
    assert any(issue.code == "split_vi_compound" and issue.severity == "warning" for issue in issues)


def test_3d40c_pyh001_r004_true_d1_exceeds_15_percent_including_cards_and_repeated_storyshots() -> None:
    vis = _load_fixture("pyh001_rev004_visuals_excerpt.yaml")
    reported = vis["reported_quality_summary"]
    assert reported["numerator_frames"] / reported["denominator_frames"] < 0.15

    est_board = R5RuntimeStoryboard.model_validate({**vis["storyboard"], "estimated": True})
    report = measure_r5_quality(est_board)
    assert report.numerator_frames / report.denominator_frames > 0.15

    with pytest.raises(ValueError, match="exceeds 15%"):
        validate_r5_quality(report, estimated=True)


def test_all_prompts_remain_within_60_lines() -> None:
    for prompt_file in sorted(PROMPTS_DIR.glob("*.md")):
        line_count = len(prompt_file.read_text(encoding="utf-8").splitlines())
        assert line_count <= 60, f"{prompt_file.name} has {line_count} lines (limit 60)"


def test_validate_r5_contract_blocks_pyh001_illustrations_and_presentation() -> None:
    so = _load_fixture("pyh001_rev004_script_outline.yaml")
    vis = _load_fixture("pyh001_rev004_visuals_excerpt.yaml")
    script = Script.model_validate(so["script"])
    board = Storyboard.model_validate(vis["storyboard"])
    manifest = AssetManifest.model_validate(vis["asset_manifest"])

    with pytest.raises(ValueError) as exc_info:
        validate_r5_contract(board, script, check_visual_variety=True, asset_manifest=manifest)
    rules = {f["rule"] for f in exc_info.value.incident.details["findings"]}
    assert "visual.illustration_reuse" in rules
    assert "visual.duplicate_bytes" in rules
    # 3D.44: Current renderer handles PYH-001 r004's ReferenceDistribution modes and tier labels cleanly.
    assert "component.ReferenceDistribution.non_distribution_data" not in rules
    assert "r5.internal_tier_label" not in rules
