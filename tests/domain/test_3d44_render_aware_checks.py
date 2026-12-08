"""Tests for 3D.44 render-aware presentation checks and TS-Python parity."""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

import pytest

from healthvideo.domain.asset_manifest import AssetManifest
from healthvideo.domain.quality_standards import (
    CREDIT_DISPLAY_NAME_PATTERNS,
    KNOWN_ASSET_DISPLAY_NAMES_VI,
    R5_TIER_LABELS_VI,
    REFERENCE_DISTRIBUTION_SELECTOR_PATTERNS,
    TIER_LABEL_PATTERNS,
    format_credit_asset_name,
    illustration_integrity_findings,
    is_internal_tier_key_or_slug,
    localize_tier_label,
    render_input_presentation_findings,
    resolve_approved_tier_label,
    scene_r5_shot_findings,
    select_reference_distribution_mode,
    validate_r5_contract,
)
from healthvideo.domain.script import Script
from healthvideo.domain.storyboard import Storyboard
from healthvideo.render.quality import (
    R5RuntimeStoryboard,
    measure_r5_quality,
    screen_text_only_segments,
    validate_r5_quality,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
TS_TIER_LABELS = REPO_ROOT / "video/src/components/r5/tierLabels.ts"
TS_REF_DIST = REPO_ROOT / "video/src/components/r5/ReferenceDistribution.tsx"
TS_CREDIT_CARD = REPO_ROOT / "video/src/components/r5/CreditCard.tsx"
FIXTURE_3D44 = REPO_ROOT / "tests/fixtures/3d44/pyh001_rev004_render_input_excerpt.json"


def _extract_js_regex_literals(ts_snippet: str) -> list[tuple[str, bool]]:
    """Extract ordered (pattern, ignorecase) tuples from JS regex literals in a TS function body.

    Strips single-line comments first and unescapes JS literal forward slashes (`\\/` -> `/`).
    """
    no_comments = re.sub(r"//[^\n]*", "", ts_snippet)
    results: list[tuple[str, bool]] = []
    i = 0
    n = len(no_comments)
    while i < n:
        ch = no_comments[i]
        if ch in {"'", '"', "`"}:
            quote = ch
            i += 1
            while i < n:
                if no_comments[i] == "\\":
                    i += 2
                    continue
                if no_comments[i] == quote:
                    i += 1
                    break
                i += 1
            continue
        if ch == "/":
            prev = no_comments[:i].rstrip()
            if prev and prev[-1] in "([{,!:&|?=;\n" or prev.endswith("return"):
                j = i + 1
                in_class = False
                while j < n:
                    c = no_comments[j]
                    if c == "\\":
                        j += 2
                        continue
                    if c == "[":
                        in_class = True
                    elif c == "]":
                        in_class = False
                    elif c == "/" and not in_class:
                        break
                    j += 1
                assert j < n, "Unterminated JS regex literal"
                raw_pattern = no_comments[i + 1 : j].replace(r"\/", "/")
                k = j + 1
                while k < n and no_comments[k].isalpha():
                    k += 1
                flags = no_comments[j + 1 : k]
                results.append((raw_pattern, "i" in flags))
                i = k
                continue
        i += 1
    return results


def _extract_ts_function_body(ts_source: str, func_name: str) -> str:
    match = re.search(rf"export\s+const\s+{re.escape(func_name)}\s*=", ts_source)
    assert match is not None, f"Could not find {func_name} in TypeScript source"
    start = ts_source.index("=>", match.end())
    brace_start = ts_source.index("{", start)
    depth = 0
    for idx in range(brace_start, len(ts_source)):
        ch = ts_source[idx]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return ts_source[brace_start : idx + 1]
    raise AssertionError(f"Unbalanced braces while parsing {func_name}")


def test_ts_python_sync_tier_labels_table_and_regexes() -> None:
    ts_src = TS_TIER_LABELS.read_text(encoding="utf-8")

    # 1. Exact sync of R5_TIER_LABELS_VI table.
    table_match = re.search(
        r"export\s+const\s+R5_TIER_LABELS_VI[^=]*=\s*\{(?P<body>[^}]+)\};",
        ts_src,
        re.DOTALL,
    )
    assert table_match is not None, "R5_TIER_LABELS_VI not found in tierLabels.ts"
    ts_table = dict(
        re.findall(r"([a-zA-Z0-9_]+)\s*:\s*'([^']+)'", table_match.group("body"))
    )
    assert ts_table, "Parsed empty R5_TIER_LABELS_VI from tierLabels.ts"
    assert dict(R5_TIER_LABELS_VI) == ts_table

    # 2. Exact sync of regexes in isInternalTierKeyOrSlug and resolveApprovedTierLabel.
    is_internal_body = _extract_ts_function_body(ts_src, "isInternalTierKeyOrSlug")
    resolve_body = _extract_ts_function_body(ts_src, "resolveApprovedTierLabel")
    ts_internal_regexes = _extract_js_regex_literals(is_internal_body)
    ts_resolve_regexes = _extract_js_regex_literals(resolve_body)

    assert ts_internal_regexes == [
        TIER_LABEL_PATTERNS["non_ascii"],
        TIER_LABEL_PATTERNS["asset_ext"],
        TIER_LABEL_PATTERNS["slug"],
        TIER_LABEL_PATTERNS["lower_key"],
    ]
    assert ts_resolve_regexes == [TIER_LABEL_PATTERNS["normalize"]]


def test_ts_python_sync_reference_distribution_selector_regexes() -> None:
    ts_src = TS_REF_DIST.read_text(encoding="utf-8")
    selector_body = _extract_ts_function_body(ts_src, "selectReferenceDistributionMode")
    ts_regexes = _extract_js_regex_literals(selector_body)

    expected_in_order = [
        REFERENCE_DISTRIBUTION_SELECTOR_PATTERNS["forest_rr"],
        REFERENCE_DISTRIBUTION_SELECTOR_PATTERNS["forest_ci"],
        REFERENCE_DISTRIBUTION_SELECTOR_PATTERNS["venn_overlap"],
        REFERENCE_DISTRIBUTION_SELECTOR_PATTERNS["explicit_dist"],
        REFERENCE_DISTRIBUTION_SELECTOR_PATTERNS["explicit_dist_exclude"],
        REFERENCE_DISTRIBUTION_SELECTOR_PATTERNS["key_point_date"],
        REFERENCE_DISTRIBUTION_SELECTOR_PATTERNS["key_point_count"],
        REFERENCE_DISTRIBUTION_SELECTOR_PATTERNS["key_point_grade"],
    ]
    assert ts_regexes == expected_in_order


def test_pyh001_r004_real_render_input_has_zero_distribution_and_tier_false_positives() -> None:
    assert FIXTURE_3D44.is_file()
    assert FIXTURE_3D44.stat().st_size < 100_000, "Fixture must stay compact (<100 KB)"

    render_input = json.loads(FIXTURE_3D44.read_text(encoding="utf-8"))
    findings = render_input_presentation_findings(render_input)
    counts = Counter(f["rule"] for f in findings)

    assert counts["component.ReferenceDistribution.non_distribution_data"] == 0
    assert counts["component.ReferenceDistribution.reference_data"] == 0
    assert counts["r5.internal_tier_label"] == 0
    assert counts["r5.internal_label_text"] == 0
    assert counts["r5.credit_slug_title"] == 0

    # Verify exact selector modes across all 27 ReferenceDistribution shots in PYH-001 r004.
    mode_by_scene: dict[str, set[str]] = {}
    rd_count = 0
    for sc in render_input["scenes"]:
        for sh in sc.get("resolved_shots") or ():
            if sh.get("component") == "ReferenceDistribution":
                rd_count += 1
                mode = select_reference_distribution_mode(
                    sc.get("on_screen_text"),
                    [w["text"] for w in sh.get("text_windows") or ()],
                    sc.get("narration"),
                )
                mode_by_scene.setdefault(sc["id"], set()).add(mode)

    assert rd_count == 27
    assert mode_by_scene == {
        "S21": {"key_point_card"},
        "S22": {"key_point_card"},
        "S23": {"key_point_card"},
        "S24": {"key_point_card"},
        "S26": {"key_point_card"},
        "S27": {"forest_plot"},
        "S28": {"key_point_card"},
        "S31": {"venn_overlap"},
        "S35": {"key_point_card"},
    }

    # Verify tier localization & suppression behavior on all 7 PYH-001 r004 tier values.
    assert localize_tier_label("organ") == "Cơ quan"
    assert localize_tier_label("tissue") == "Mô"
    assert localize_tier_label("physiology") == "Sinh lý"
    for suppressed in ("pathology", "pathophysiology", "energy_protein", "deficit_risk"):
        assert is_internal_tier_key_or_slug(suppressed) is True
        assert resolve_approved_tier_label(suppressed) is None
        assert localize_tier_label(suppressed) == ""


@pytest.mark.parametrize(
    ("on_screen_text", "window_text", "narration", "expected_hint"),
    [
        # No on_screen_text + year/month date -> selector stays on 'distribution' -> blocked as date.
        (None, "Tháng 9 năm 2025", "Cập nhật tháng 9 năm 2025 mới nhất.", "TakeawayCard"),
        # Explicit 'khoảng tham chiếu' without excluded units -> selector stays on 'distribution' -> blocked as date.
        ("Khoảng tham chiếu năm 2025", "Tháng 9 năm 2025", "Cập nhật tháng 9 năm 2025.", "TakeawayCard"),
        # No on_screen_text + patient count ('bệnh nhân' not in key_point_card regex) -> 'distribution' -> blocked.
        (None, "120 bệnh nhân", "Theo dõi 120 bệnh nhân trong nhóm nghiên cứu.", "TakeawayCard"),
        # No on_screen_text + single mg dose -> 'distribution' -> blocked.
        (None, "500 mg", "Liều 500 mg mỗi lần uống.", "ngưỡng đơn lẻ"),
        # No on_screen_text + incomplete RR/KTC without low-high range -> 'distribution' -> blocked with forest plot hint.
        (None, "RR 0,85 (KTC 95%)", "RR 0,85 với KTC 95% chưa rõ ranh giới.", "forest plot"),
    ],
)
def test_true_positive_reference_distribution_blocks_non_dist_when_mode_is_distribution(
    on_screen_text: str | None,
    window_text: str,
    narration: str,
    expected_hint: str,
) -> None:
    assert (
        select_reference_distribution_mode(on_screen_text, [window_text], narration)
        == "distribution"
    )
    findings = scene_r5_shot_findings({
        "id": "S90",
        "visual": "whiteboard",
        "narration": narration,
        "on_screen_text": on_screen_text,
        "shots": [{
            "id": "SH1",
            "kind": "mechanism",
            "tier": "Lâm sàng",
            "component": "ReferenceDistribution",
            "actions": [],
            "text_windows": [{"kind": "table", "text": window_text}],
        }],
    })
    non_dist = [f for f in findings if f["rule"] == "component.ReferenceDistribution.non_distribution_data"]
    assert len(non_dist) == 1
    assert expected_hint in non_dist[0]["message"]


def test_true_positive_reference_distribution_allows_genuine_distribution_curve() -> None:
    on_screen = "Khoảng tham chiếu men gan 95%"
    window = "Phân bố chuẩn 95% | 10–40 U/L"
    narration = "Phân bố bình thường men gan ALT ở 95% người khỏe mạnh từ 10 đến 40 U/L."
    assert select_reference_distribution_mode(on_screen, [window], narration) == "distribution"
    findings = scene_r5_shot_findings({
        "id": "S91",
        "visual": "whiteboard",
        "narration": narration,
        "on_screen_text": on_screen,
        "shots": [{
            "id": "SH1",
            "kind": "mechanism",
            "tier": "clinical",
            "component": "ReferenceDistribution",
            "actions": [],
            "text_windows": [{"kind": "table", "text": window}],
        }],
    })
    assert findings == []


@pytest.mark.parametrize(
    "leaked_tier",
    [
        "Pathology",
        "Test",
        "Tầng unknown_slug_xyz",
        "Tầng servier-liver-gallbladder",
        "organ.png chú thích",
    ],
)
def test_true_positive_unlocalized_shot_tier_rendered_raw_is_blocked(leaked_tier: str) -> None:
    # Renderer fails to localize or suppress these strings, so they appear verbatim on screen.
    assert resolve_approved_tier_label(leaked_tier) == leaked_tier
    findings = scene_r5_shot_findings({
        "id": "S92",
        "visual": "whiteboard",
        "narration": "Kiểm tra tên tầng lộ khóa nội bộ.",
        "shots": [{
            "id": "SH1",
            "kind": "mechanism",
            "tier": leaked_tier,
            "component": "ScaleChain",
            "actions": [],
            "text_windows": [],
        }],
    })
    tier_errors = [f for f in findings if f["rule"] == "r5.internal_tier_label"]
    assert len(tier_errors) == 1


def test_anatomy3d_zoom_chain_accepts_localized_tiers_and_blocks_unknown_slugs() -> None:
    clean = scene_r5_shot_findings({
        "id": "S93",
        "visual": "anatomy_3d",
        "narration": "Phóng to vào gan.",
        "anatomy3d": {
            "zoom_chain": ["body", "organ", "Tế bào"],
            "labels": [{"text": "Gan"}],
        },
    })
    assert clean == []

    bad = scene_r5_shot_findings({
        "id": "S94",
        "visual": "anatomy_3d",
        "narration": "Phóng to vào gan.",
        "anatomy3d": {
            "zoom_chain": ["Cơ thể", "unknown_tier_slug", "Pathology"],
            "labels": [{"text": "Gan"}],
        },
    })
    tier_errors = [f for f in bad if f["rule"] == "r5.internal_tier_label"]
    assert len(tier_errors) == 2


def test_ts_python_sync_credit_card_display_names() -> None:
    ts_src = TS_CREDIT_CARD.read_text(encoding="utf-8")

    table_match = re.search(
        r"const\s+KNOWN_ASSET_DISPLAY_NAMES_VI[^=]*=\s*\{(?P<body>[^}]+)\};",
        ts_src,
        re.DOTALL,
    )
    assert table_match is not None, "KNOWN_ASSET_DISPLAY_NAMES_VI not found in CreditCard.tsx"
    ts_table = dict(
        re.findall(r"'([^']+)'\s*:\s*'([^']+)'", table_match.group("body"))
    )
    assert ts_table, "Parsed empty KNOWN_ASSET_DISPLAY_NAMES_VI from CreditCard.tsx"
    assert dict(KNOWN_ASSET_DISPLAY_NAMES_VI) == ts_table

    fn_body = _extract_ts_function_body(ts_src, "formatCreditAssetName")
    ts_regexes = _extract_js_regex_literals(fn_body)
    assert ts_regexes == [CREDIT_DISPLAY_NAME_PATTERNS["asset_ext"]]


def test_credit_slug_title_maps_known_assets_and_blocks_unknown_slug() -> None:
    assert (
        format_credit_asset_name(
            "reactome-muscle-R-ICO-014108",
            "reactome-muscle-r-ico-014108",
            "assets/r5/assets/reactome-muscle-R-ICO-014108.svg",
        )
        == "Hình sợi cơ vân — Reactome Icon Library"
    )
    assert (
        format_credit_asset_name(
            "servier-heart-valve",
            "servier-heart-valve",
            "assets/r5/servier-heart-valve.png",
        )
        == "servier-heart-valve"
    )

    findings = render_input_presentation_findings({
        "scenes": [],
        "r5_assets": [
            {
                "id": "servier-liver-gallbladder",
                "path": "assets/r5/servier-liver-gallbladder.png",
                "title": "servier-liver-gallbladder",
                "author": "Servier",
                "repository": "smart.servier.com",
                "license": "CC BY 4.0",
                "license_url": "https://creativecommons.org/licenses/by/4.0/",
                "source_page": "https://smart.servier.com/smart_image/liver/",
            },
            {
                "id": "servier-heart-valve",
                "path": "assets/r5/servier-heart-valve.png",
                "title": "servier-heart-valve",
                "author": "Servier",
                "repository": "smart.servier.com",
                "license": "CC BY 4.0",
                "license_url": "https://creativecommons.org/licenses/by/4.0/",
                "source_page": "https://smart.servier.com/smart_image/heart/",
            },
        ],
    })
    slug_errors = [f for f in findings if f["rule"] == "r5.credit_slug_title"]
    assert len(slug_errors) == 1
    assert "servier-heart-valve" in slug_errors[0]["message"]


def test_duplicate_bytes_only_blocks_identical_bytes_and_shared_prompt_is_warning(tmp_path: Path) -> None:
    shared_prompt = (
        "Wide medium shot across a tidy nutrition counseling table filling the lower third "
        "of the frame with a dietitian and patient reviewing a meal notebook."
    )
    ill_dir = tmp_path / "assets/illustrations"
    ill_dir.mkdir(parents=True)
    (ill_dir / "dietitian-review-desk.png").write_bytes(b"png-bytes-dietitian-unique-A")
    (ill_dir / "pr4-02-care-team-consult.png").write_bytes(b"png-bytes-care-team-unique-B")

    start = {"kind": "scene_start"}
    end = {"kind": "scene_end"}
    script = Script.model_validate({
        "title": "Tư vấn dinh dưỡng",
        "lines": [
            {"id": "N01", "text": "Bữa ăn cần đủ đạm khi gặp bác sĩ? Hỏi đội chăm sóc sớm?", "purpose": "content"},
            {"id": "N02", "text": "Gặp chuyên gia dinh dưỡng và đội chăm sóc để đánh giá bữa ăn.", "purpose": "content"},
        ],
    })
    board = Storyboard.model_validate({
        "title": "Tư vấn dinh dưỡng",
        "format_profile": "youtube_long",
        "quality_profile": "r5_v1",
        "r5_contract": {
            "questions": [
                {"id": "Q1", "text": "Bữa ăn cần đủ đạm khi gặp bác sĩ?", "hook_line_id": "N01", "answer_line_ids": ["N01"]},
                {"id": "Q2", "text": "Hỏi đội chăm sóc sớm?", "hook_line_id": "N01", "answer_line_ids": ["N02"]},
            ],
            "blocks": [
                {"id": "B1", "line_ids": ["N01", "N02"], "question_ids": ["Q1", "Q2"], "takeaway_line_id": "N02", "professional_update": True},
            ],
        },
        "scenes": [
            {
                "id": "S35",
                "chapter_id": "CH01",
                "start_frame": 0,
                "duration_frames": 120,
                "narration": script.lines[0].text,
                "script_line_id": "N01",
                "visual": "whiteboard",
                "on_screen_text": "Tư vấn dinh dưỡng",
                "shots": [{
                    "id": "S35_SH01",
                    "kind": "story",
                    "tier": None,
                    "component": "StoryShot",
                    "asset_paths": ["assets/illustrations/dietitian-review-desk.png"],
                    "question_ids": ["Q1"],
                    "start": start,
                    "end": end,
                    "actions": [],
                    "text_windows": [],
                }],
            },
            {
                "id": "S39",
                "chapter_id": "CH01",
                "start_frame": 120,
                "duration_frames": 120,
                "narration": script.lines[1].text,
                "script_line_id": "N02",
                "visual": "whiteboard",
                "on_screen_text": "Báo đội chăm sóc sớm",
                "shots": [{
                    "id": "S39_SH01",
                    "kind": "story",
                    "tier": None,
                    "component": "StoryShot",
                    "asset_paths": ["assets/illustrations/pr4-02-care-team-consult.png"],
                    "question_ids": ["Q2"],
                    "start": start,
                    "end": end,
                    "actions": [],
                    "text_windows": [],
                }],
            },
        ],
    })
    manifest = AssetManifest.model_validate({
        "assets": [
            {
                "path": "assets/illustrations/dietitian-review-desk.png",
                "kind": "illustration",
                "semantic": False,
                "source": "generated:flux2-klein-4b",
                "license": "Apache-2.0",
                "creator": "flux",
                "revision": "004",
                "seed": 1,
                "sha256": None,
                "prompt": shared_prompt,
            },
            {
                "path": "assets/illustrations/pr4-02-care-team-consult.png",
                "kind": "illustration",
                "semantic": False,
                "source": "generated:flux2-klein-4b",
                "license": "Apache-2.0",
                "creator": "flux",
                "revision": "004",
                "seed": 2,
                "sha256": None,
                "prompt": shared_prompt,
            },
        ],
    })

    # Different bytes on disk + shared prompt -> warning visual.shared_prompt, NOT visual.duplicate_bytes.
    findings = illustration_integrity_findings(board, manifest, revision_root=tmp_path)
    assert [f for f in findings if f["rule"] == "visual.duplicate_bytes"] == []
    shared = [f for f in findings if f["rule"] == "visual.shared_prompt"]
    assert len(shared) == 1
    assert shared[0]["severity"] == "warning"
    assert "hai ảnh dùng chung prompt" in shared[0]["message"]
    assert "pr4-02-care-team-consult.png" in shared[0]["message"]
    assert "dietitian-review-desk.png" in shared[0]["message"]

    # Warning must not block validate_r5_contract.
    validate_r5_contract(board, script, asset_manifest=manifest, revision_root=tmp_path)

    # Identical bytes on disk -> STILL blocked by visual.duplicate_bytes even with distinct prompts.
    (ill_dir / "pr4-02-care-team-consult.png").write_bytes(b"png-bytes-dietitian-unique-A")
    distinct_manifest = AssetManifest.model_validate({
        "assets": [
            {**manifest.assets[0].model_dump(), "prompt": "Tidy nutrition desk with blank notebook and clinician."},
            {**manifest.assets[1].model_dump(), "prompt": "Hospital care team consultation desk with stethoscope and folder."},
        ],
    })
    dup_findings = illustration_integrity_findings(board, distinct_manifest, revision_root=tmp_path)
    dups = [f for f in dup_findings if f["rule"] == "visual.duplicate_bytes"]
    assert len(dups) == 1
    assert dups[0]["severity"] == "error"
    with pytest.raises(ValueError, match="trùng nội dung/byte"):
        validate_r5_contract(board, script, asset_manifest=distinct_manifest, revision_root=tmp_path)


def test_render_aware_d1_blocks_all_text_pages_and_exempts_split_pages_and_charts() -> None:
    start = {"kind": "scene_start"}
    end = {"kind": "scene_end"}
    contract = {
        "questions": [
            {"id": "Q1", "text": "Câu hỏi 1?", "hook_line_id": "N01", "answer_line_ids": ["N01", "N02"]},
            {"id": "Q2", "text": "Câu hỏi 2?", "hook_line_id": "N01", "answer_line_ids": ["N03", "N04"]},
        ],
        "blocks": [
            {"id": "B1", "line_ids": ["N01", "N02"], "question_ids": ["Q1"], "takeaway_line_id": "N02", "professional_update": True},
            {"id": "B2", "line_ids": ["N03", "N04"], "question_ids": ["Q2"], "takeaway_line_id": "N04", "professional_update": False},
        ],
    }

    # 1. All-text-only list pages (no illustrations) -> 100% D1 -> blocked at 15% cap.
    all_text_board = R5RuntimeStoryboard.model_validate({
        "title": "Toàn trang chữ",
        "format_profile": "youtube_long",
        "quality_profile": "r5_v1",
        "estimated": True,
        "r5_contract": contract,
        "scenes": [
            {
                "id": "S01",
                "chapter_id": "CH01",
                "start_frame": 0,
                "duration_frames": 300,
                "narration": "Cập nhật 25/11/2026 về chế độ ăn trong điều trị.",
                "script_line_id": "N01",
                "visual": "whiteboard",
                "on_screen_text": "Cập nhật 25/11/2026: tổng quan mới nhất",
                "shots": [{
                    "id": "S01_SH01",
                    "kind": "story",
                    "tier": None,
                    "component": "ReferenceDistribution",
                    "asset_paths": [],
                    "question_ids": ["Q1"],
                    "start": start,
                    "end": end,
                    "actions": [],
                    "text_windows": [{"kind": "table", "text": "25/11/2026", "start": start, "end": {"kind": "phrase", "line_id": "N01", "phrase": "chế độ"}}],
                }],
            },
            {
                "id": "S02",
                "chapter_id": "CH01",
                "start_frame": 300,
                "duration_frames": 300,
                "narration": "Điểm chốt ngắn gọn cho người bệnh nhớ kỹ.",
                "script_line_id": "N02",
                "visual": "whiteboard",
                "on_screen_text": "Không tự áp đơn ăn kiêng",
                "shots": [{
                    "id": "S02_SH01",
                    "kind": "story",
                    "tier": None,
                    "component": "TakeawayCard",
                    "asset_paths": [],
                    "question_ids": ["Q1"],
                    "start": start,
                    "end": end,
                    "actions": [],
                    "text_windows": [{"kind": "takeaway", "text": "Không tự áp đơn", "start": start, "end": {"kind": "phrase", "line_id": "N02", "phrase": "người bệnh"}}],
                }],
            },
        ],
    })
    text_report = measure_r5_quality(all_text_board)
    assert text_report.numerator_frames == 600
    assert text_report.denominator_frames == 600
    segs = screen_text_only_segments(all_text_board)
    assert len(segs) == 1 and segs[0].kind == "page:list"
    with pytest.raises(ValueError, match="exceeds 15%"):
        validate_r5_quality(text_report, estimated=True)

    # 2. Split page with fresh illustration + forest plot + Venn diagram -> 0 D1 frames -> passes!
    visual_board = R5RuntimeStoryboard.model_validate({
        "title": "Bố cục có hình và biểu đồ",
        "format_profile": "youtube_long",
        "quality_profile": "r5_v1",
        "estimated": True,
        "r5_contract": contract,
        "scenes": [
            {
                "id": "S01",
                "chapter_id": "CH01",
                "start_frame": 0,
                "duration_frames": 90,
                "narration": "Bữa ăn đủ đạm và năng lượng giúp giữ khối cơ ổn định.",
                "script_line_id": "N01",
                "visual": "whiteboard",
                "on_screen_text": "Bữa ăn đủ năng lượng và đạm",
                "shots": [{
                    "id": "S01_SH01",
                    "kind": "story",
                    "tier": None,
                    "component": "StoryShot",
                    "asset_paths": ["assets/illustrations/fresh-meal.png"],
                    "question_ids": ["Q1"],
                    "start": start,
                    "end": end,
                    "actions": [],
                    "text_windows": [],
                }],
            },
            {
                "id": "S02",
                "chapter_id": "CH01",
                "start_frame": 90,
                "duration_frames": 90,
                "narration": "Đạm trên 1 gam mỗi kg mỗi ngày là mốc tham khảo.",
                "script_line_id": "N02",
                "visual": "whiteboard",
                "on_screen_text": "Đạm > 1 tới 1,5 g/kg/ngày",
                "shots": [{
                    "id": "S02_SH01",
                    "kind": "story",
                    "tier": None,
                    "component": "TakeawayCard",
                    "asset_paths": [],
                    "question_ids": ["Q1"],
                    "start": start,
                    "end": end,
                    "actions": [],
                    "text_windows": [{"kind": "takeaway", "text": "Đủ đạm mỗi ngày", "start": start, "end": {"kind": "phrase", "line_id": "N02", "phrase": "mỗi kg"}}],
                }],
            },
            {
                "id": "S03",
                "chapter_id": "CH01",
                "start_frame": 180,
                "duration_frames": 90,
                "narration": "RR 1,038 KTC 95% từ 0,844 đến 1,278 chứa vạch cân bằng 1.",
                "script_line_id": "N03",
                "visual": "whiteboard",
                "on_screen_text": "RR 1,038 (KTC 95%: 0,844–1,278) chứa mức 1",
                "shots": [{
                    "id": "S03_SH01",
                    "kind": "story",
                    "tier": None,
                    "component": "ReferenceDistribution",
                    "asset_paths": [],
                    "question_ids": ["Q2"],
                    "start": start,
                    "end": end,
                    "actions": [],
                    "text_windows": [{"kind": "table", "text": "Vạch cân bằng 1", "start": start, "end": {"kind": "phrase", "line_id": "N03", "phrase": "chứa vạch"}}],
                }],
            },
            {
                "id": "S04",
                "chapter_id": "CH01",
                "start_frame": 270,
                "duration_frames": 90,
                "narration": "Hai tổng quan có thể trùng nghiên cứu nên không cộng dồn số liệu.",
                "script_line_id": "N04",
                "visual": "whiteboard",
                "on_screen_text": "Hai tổng quan trùng nghiên cứu, không cộng dồn",
                "shots": [{
                    "id": "S04_SH01",
                    "kind": "story",
                    "tier": None,
                    "component": "ReferenceDistribution",
                    "asset_paths": [],
                    "question_ids": ["Q2"],
                    "start": start,
                    "end": end,
                    "actions": [],
                    "text_windows": [{"kind": "table", "text": "2 tổng quan", "start": start, "end": {"kind": "phrase", "line_id": "N04", "phrase": "không cộng"}}],
                }],
            },
        ],
    })
    vis_report = measure_r5_quality(visual_board)
    assert vis_report.numerator_frames == 0
    assert screen_text_only_segments(visual_board) == ()
    validate_r5_quality(vis_report, estimated=True)
