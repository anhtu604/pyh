"""Regression tests for 3D.52: one presentation contract, checked before rendering, no-regression repairs.

Fixtures in ``tests/fixtures/3d52`` are excerpts of real PYH-001 render inputs and the
matching ``reviews/motion-report.json`` (scenes S20-S31, times shifted to start at 0).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from healthvideo import agents
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.domain.quality_standards import R5_STORYSHOT_SHARE_RULE
from healthvideo.domain.storyboard import Storyboard
from healthvideo.render import motion_estimate, motion_report
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.workflows import product_review, runner, storyboard_design
from tests.workflows.test_3d49_d1_scope import (
    NOW,
    REVISION,
    SLUG,
    _seed_3d49_project,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures/3d52"
SLOW_DRIFT_TS = Path(__file__).resolve().parents[2] / "video/src/components/slowDrift.ts"
METRICS_TS = Path(__file__).resolve().parents[2] / "video/src/components/r5/presentationPageMetrics.ts"
PAGES_TS = Path(__file__).resolve().parents[2] / "video/src/components/r5/presentationPages.ts"
MOTION_RULE = motion_estimate.RULE


def _board(name: str) -> Storyboard:
    raw = json.loads((FIXTURES / f"{name}-render-input.json").read_text(encoding="utf-8"))
    return Storyboard.model_validate(raw, context={"allow_legacy_render_parity": True})


def _measured(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}-motion-report.json").read_text(encoding="utf-8"))


# (a) PYH-001 r004: the estimate flags exactly the scenes the real motion QA found static. FX2 (bác sĩ
# 2026-12-12, 1a) restores still pages (no build-up beats, no drift), so the default renderer equals
# the calibrated static-page baseline and every row is a non-blocking WARNING with scene + time.
def test_pyh001_r004_storyboard_is_flagged_static_where_the_real_motion_report_failed() -> None:
    board = _board("pyh001-r004")
    measured = _measured("pyh001-r004")

    baseline = motion_estimate.estimate_motion_report(board, renderer="pages_static")

    assert baseline["estimated"] is True
    assert baseline["scenes_with_violation"] == measured["scenes_with_violation"] == [
        "S21", "S23", "S25", "S28", "S30",
    ]
    findings = motion_estimate.motion_findings(baseline)
    assert [row["scenes"] for row in findings] == [[sid] for sid in measured["scenes_with_violation"]]
    for row in findings:
        assert row["rule"] == MOTION_RULE
        assert row["severity"] == "warning" and row["blocking"] is False
        assert row["limit_s"] == motion_report.STATIC_LIMIT_S
        assert row["estimated_static_s"] > motion_report.STATIC_LIMIT_S
        assert re.search(r"CẢNH BÁO \(không chặn\): cảnh S\d+ giữ yên ~\d+\.\d+s \(giây [\d.]+–[\d.]+\)", row["message"])
        assert "không thêm chuyển động" in row["message"]
        assert "Cần thay đổi hình" not in row["message"]
        # The predicted static span overlaps a measured static run of the same scene.
        sid = row["scenes"][0]
        runs = [r for r in measured["static_runs"] if sid in r["scene_ids"]]
        start, end = row["start_s"], row["end_s"]
        assert (start, end) == tuple(
            float(x) for x in re.findall(r"giây ([\d.]+)–([\d.]+)", row["message"])[0]
        )
        assert any(min(end, r["end_s"]) - max(start, r["start_s"]) > 4 for r in runs)
    # Passing scenes of the same excerpt are not flagged.
    assert not {"S20", "S22", "S24", "S26", "S27", "S29", "S31"} & set(baseline["scenes_with_violation"])

    # FX2 default renderer ("pages"): still pages, identical to the calibrated static baseline.
    current = motion_estimate.estimate_motion_report(board)
    assert current["scenes_with_violation"] == baseline["scenes_with_violation"]
    assert motion_estimate.motion_findings(current) == findings


# (b) PYH-001 r003 passed motion QA with the renderer that produced it; it is not flagged.
def test_pyh001_r003_is_not_flagged_with_the_renderer_that_produced_its_passing_video() -> None:
    board = _board("pyh001-r003")
    assert _measured("pyh001-r003")["scenes_with_violation"] == []

    report = motion_estimate.estimate_motion_report(board, renderer="shots")

    assert report["scenes_with_violation"] == []
    assert motion_estimate.motion_findings(report) == []


def test_current_page_renderer_holds_r003_pages_still_and_only_warns() -> None:
    """FX2 1a: held pages stay still; the estimate reports them as warnings, never as failures to fix."""
    board = _board("pyh001-r003")
    static_pages = motion_estimate.estimate_motion_report(board, renderer="pages_static")
    current = motion_estimate.estimate_motion_report(board, renderer="pages")
    assert current["scenes_with_violation"] == static_pages["scenes_with_violation"]
    assert current["scenes_with_violation"]
    assert all(src.startswith("page ") for sid in current["scenes_with_violation"]
               for src in current["sources"][sid])
    rows = motion_estimate.motion_findings(current)
    assert rows and all(row["severity"] == "warning" and row["blocking"] is False for row in rows)


def test_fx2_motion_estimate_warns_on_still_26s_list_page_and_static_non_pageable_scene() -> None:
    """FX2 1a: a 26s text-only list page holds still (no build-up beats) and is reported as a warning."""
    base_raw = json.loads((FIXTURES / "pyh001-r004-render-input.json").read_text(encoding="utf-8"))
    # Construct a 26s text-only list page (no illustration) by stripping S20+S21 illustrations and stretching to 780f
    list_raw = {
        **base_raw,
        "scenes": [
            {
                **base_raw["scenes"][0],
                "id": "S20",
                "start_frame": 0,
                "duration_frames": 405,
                "visual_assets": [],
                "shots": [{
                    **base_raw["scenes"][0]["shots"][0],
                    "asset_paths": [],
                    "start": {"kind": "scene_start"},
                    "end": {"kind": "scene_end"},
                    "text_windows": [],
                }],
            },
            {
                **base_raw["scenes"][1],
                "id": "S21",
                "start_frame": 405,
                "duration_frames": 375,
                "visual_assets": [],
                "shots": [{
                    **base_raw["scenes"][1]["shots"][0],
                    "component": "StoryShot",
                    "asset_paths": [],
                    "start": {"kind": "scene_start"},
                    "end": {"kind": "scene_end"},
                    "text_windows": [],
                }],
            },
        ],
    }
    list_board = Storyboard.model_validate(list_raw, context={"allow_legacy_render_parity": True})
    still_rep = motion_estimate.estimate_motion_report(list_board, renderer="pages")
    assert still_rep["passed"] is False
    assert still_rep["scenes_with_violation"]
    assert still_rep["max_static_s"] > 5.0
    alias_rep = motion_estimate.estimate_motion_report(list_board, renderer="pages_static")
    assert {**alias_rep, "renderer": "pages"} == still_rep
    warnings = motion_estimate.motion_findings(still_rep)
    assert warnings and all(row["severity"] == "warning" for row in warnings)

    # Non-pageable static ReferenceDistribution (forest plot, 10s, 1s entry) is reported too.
    forest_scene = {
        **base_raw["scenes"][7],  # S27 ReferenceDistribution
        "start_frame": 0,
        "duration_frames": 300,
        "on_screen_text": "RR 1,038 (KTC 95%: 0,844–1,278)",
        "shots": [{
            **base_raw["scenes"][7]["shots"][0],
            "component": "ReferenceDistribution",
            "start": {"kind": "scene_start"},
            "end": {"kind": "scene_end"},
            "text_windows": [{
                "kind": "label",
                "text": "RR 1,038 (KTC 95%: 0,844–1,278)",
                "claim_ids": ["C01"],
                "start": {"kind": "scene_start"},
                "end": {"kind": "scene_end"},
            }],
        }],
    }
    forest_board = Storyboard.model_validate(
        {**base_raw, "scenes": [forest_scene]},
        context={"allow_legacy_render_parity": True},
    )
    forest_rep = motion_estimate.estimate_motion_report(forest_board, renderer="pages")
    assert forest_rep["passed"] is False
    assert forest_rep["scenes_with_violation"] == ["S27"]


def test_estimate_uses_the_measured_limits_and_mirrors_the_still_renderer() -> None:
    report = motion_estimate.estimate_motion_report(_board("pyh001-r004"))
    assert report["limits"] == {
        "default_s": motion_report.STATIC_LIMIT_S, "data_s": motion_report.DATA_LIMIT_S,
        "outro_s": motion_report.OUTRO_LIMIT_S, "data_visuals": sorted(motion_report.DATA_VISUALS),
    }
    assert report["threshold"] == motion_report.STATIC_THRESHOLD
    # FX2: the TS drift module is gone and Python no longer models any drift.
    assert not SLOW_DRIFT_TS.exists()
    assert not [name for name in vars(motion_estimate) if "DRIFT" in name]
    pages_ts = PAGES_TS.read_text(encoding="utf-8")
    assert re.search(r"export const computePresentationPageBuildBeats = \([^;]*?\): PresentationPageBuildBeat\[\] => \[\];",
                     pages_ts, re.DOTALL)

    ts_metrics = METRICS_TS.read_text(encoding="utf-8")
    metric_consts = dict(re.findall(r"export const (\w+) = ([\d.]+);", ts_metrics))
    assert int(metric_consts["PRESENTATION_MAX_STATIC_GAP_FRAMES"]) == motion_estimate.PRESENTATION_MAX_STATIC_GAP_FRAMES
    assert int(metric_consts["PRESENTATION_BUILD_BEAT_RISE_FRAMES"]) == motion_estimate.PRESENTATION_BUILD_BEAT_RISE_FRAMES
    assert int(metric_consts["PRESENTATION_BUILD_BEAT_HOLD_FRAMES"]) == motion_estimate.PRESENTATION_BUILD_BEAT_HOLD_FRAMES
    assert int(metric_consts["PRESENTATION_BUILD_BEAT_SETTLE_FRAMES"]) == motion_estimate.PRESENTATION_BUILD_BEAT_SETTLE_FRAMES
    assert int(metric_consts["PRESENTATION_BUILD_BEAT_TOTAL_FRAMES"]) == motion_estimate.PRESENTATION_BUILD_BEAT_TOTAL_FRAMES


def _make_static_non_pageable_s08(sb: dict) -> dict:
    """Turn S08 (11.87s) into a single non-pageable ReferenceDistribution forest plot so it genuinely freezes >6s."""
    for scene in sb["scenes"]:
        if scene["id"] != "S08":
            continue
        scene["visual"] = "whiteboard"
        scene["anatomy"] = None
        scene["on_screen_text"] = "RR 1,038 (KTC 95%: 0,844–1,278)"
        scene["shots"] = [{
            "id": "S08_SH01",
            "kind": "story",
            "tier": None,
            "component": "ReferenceDistribution",
            "asset_paths": [],
            "question_ids": scene["shots"][0]["question_ids"],
            "start": {"kind": "scene_start"},
            "end": {"kind": "scene_end"},
            "actions": [],
            "text_windows": [{
                "kind": "label",
                "text": "RR 1,038 (KTC 95%: 0,844–1,278)",
                "claim_ids": ["E01"],
                "start": {"kind": "scene_start"},
                "end": {"kind": "scene_end"},
            }],
        }]
    return sb


def test_one_contract_on_real_pyh002_timing_reports_motion_warning_with_d1_but_not_in_brief(tmp_path: Path) -> None:
    _project, rev = _seed_3d49_project(tmp_path, with_real_timing=True)

    clean_findings = storyboard_design.presentation_contract_findings(rev)
    assert any(row["rule"] == R5_STORYSHOT_SHARE_RULE for row in clean_findings)
    assert storyboard_design.r5_contract_findings(rev) == [
        row for row in clean_findings if row["rule"] != R5_STORYSHOT_SHARE_RULE
    ]
    clean_motion = {row["scenes"][0] for row in clean_findings if row["rule"] == MOTION_RULE}

    # When a non-pageable scene (S08 ReferenceDistribution 11.87s) holds still >6s, the unified contract
    # reports r5.motion.static_estimate as a WARNING for the gate, alongside D1.
    sb_path = rev / "storyboard/storyboard.yaml"
    write_yaml_atomic(sb_path, _make_static_non_pageable_s08(read_yaml(sb_path)))

    findings = storyboard_design.presentation_contract_findings(rev)
    assert storyboard_design.r5_contract_findings(rev) == [
        row for row in findings if row["rule"] != R5_STORYSHOT_SHARE_RULE
    ]
    motion_rows = [row for row in findings if row["rule"] == MOTION_RULE]
    assert {row["scenes"][0] for row in motion_rows} == clean_motion | {"S08"}
    assert all(not row.get("estimated") for row in motion_rows)
    assert all(row["severity"] == "warning" and row["blocking"] is False for row in motion_rows)
    assert all(storyboard_design.is_motion_warning(row) for row in motion_rows)
    d1 = next(row for row in findings if row["rule"] == "r5.d1.text_fraction")
    assert d1["d1_percent"] == 42.8 and d1["d1_scene_seconds"]["S31"] > 0
    brief = storyboard_design.format_r5_contract_findings(findings, revision_root=rev)
    assert storyboard_design.PRESENTATION_CRITERIA in brief
    # FX2 (1a): holding still is never sent to the storyboard director as something to fix.
    assert "r5.motion.static_estimate" not in brief
    assert "CẢNH BÁO (không chặn)" not in brief
    assert "D1 toàn bài hiện tại: 42.8%" in brief
    assert "S08" not in storyboard_design.r5_contract_scenes(motion_rows)
    incident = storyboard_design.r5_presentation_incident(rev, blocking_only=False)
    assert incident is not None
    assert all(row["rule"] not in {MOTION_RULE, R5_STORYSHOT_SHARE_RULE} for row in incident.details["findings"])


def _swap_image_for_text_card(board: dict, scenes: set[str]) -> dict:
    for scene in board["scenes"]:
        if scene["id"] not in scenes:
            continue
        scene["visual_assets"] = [a for a in scene.get("visual_assets") or [] if a.get("role") != "whiteboard"]
        for shot in scene["shots"]:
            shot["asset_paths"] = [p for p in shot.get("asset_paths") or [] if "illustrations/" not in p]
    return board


# (c) A repair turn that swaps an image for a text card is returned with scene/criterion/numbers.
def test_image_to_text_card_swap_is_rejected_with_scene_criterion_and_before_after(tmp_path: Path) -> None:
    _project, rev = _seed_3d49_project(tmp_path, with_real_timing=True)
    sb_path = rev / "storyboard/storyboard.yaml"
    before = sb_path.read_bytes()
    manifest = (rev / "assets/asset-manifest.yaml").read_bytes()
    worse = _swap_image_for_text_card(read_yaml(sb_path), {"S30"})
    write_yaml_atomic(sb_path, worse)
    after = sb_path.read_bytes()

    with pytest.raises(ValueError, match="Presentation contract regression") as caught:
        product_review._check_presentation_contract(rev, before, after, manifest, manifest, {"S30", "S31"})

    text = str(caught.value)
    assert re.search(r"S30 · r5\.d1\.text_fraction: 0 → \d+(\.\d+)? s chữ thuần", text)
    assert re.search(r"\* · r5\.d1\.text_fraction: 42\.8 → \d+(\.\d+)? D1 toàn bài", text)
    assert "Cảnh được giao (S30, S31) chưa giảm lỗi" in text
    assert storyboard_design.PRESENTATION_CRITERIA in text


# (d) A turn that reduces the assigned errors without adding any new one is accepted.
def test_turn_that_reduces_assigned_errors_without_new_ones_is_accepted() -> None:
    before = [
        {"scenes": ["S21"], "rule": MOTION_RULE, "estimated_static_s": 8.5},
        {"scenes": ["S23"], "rule": MOTION_RULE, "estimated_static_s": 8.0},
        {"scenes": ["S01"], "rule": "r5.d1.text_fraction", "d1_percent": 20.0,
         "d1_scene_seconds": {"S21": 6.0, "S23": 4.0}},
    ]
    after = [
        {"scenes": ["S23"], "rule": MOTION_RULE, "estimated_static_s": 6.5},
        {"scenes": ["S01"], "rule": "r5.d1.text_fraction", "d1_percent": 18.0,
         "d1_scene_seconds": {"S21": 4.0, "S23": 4.0}},
    ]
    assert storyboard_design.contract_regressions(before, after, assigned_scenes={"S21", "S23"}) == []
    # FX2 (1a): a longer static run elsewhere is a gate warning, not a regression.
    still = [*after, {"scenes": ["S24"], "rule": MOTION_RULE, "estimated_static_s": 7.0}]
    assert storyboard_design.contract_regressions(before, still, assigned_scenes={"S21", "S23"}) == []
    # ...while more D1 text elsewhere still is.
    worse = [
        {"scenes": ["S01"], "rule": "r5.d1.text_fraction", "d1_percent": 18.0,
         "d1_scene_seconds": {"S21": 4.0, "S23": 4.0, "S24": 3.0}},
    ]
    assert storyboard_design.contract_regressions(before, worse, assigned_scenes={"S21", "S23"}) == [
        "S24 · r5.d1.text_fraction: 0 → 3 s chữ thuần",
    ]
    # ...and a turn that changes nothing in its assigned scenes is not accepted either.
    assert storyboard_design.contract_regressions(before, before, assigned_scenes={"S21"}) == [
        "Cảnh được giao (S21) chưa giảm lỗi: tổng 6 → 6",
    ]


def _guidance(logs: Path, scenes: list[str], *, brief: str | None = None) -> None:
    write_yaml_atomic(logs / "leader-guidance.yaml", {
        "guidance_version": 1, "revision": REVISION, "role": "storyboard_director", "step": "revise_product",
        "scenes": scenes, "target": {"file": "storyboard/storyboard.yaml"},
        "brief": brief or ("Sửa lỗi R5 / đứng hình / D1 ở cảnh " + ", ".join(scenes) + "."),
        "source": "leader-repair", "at": NOW.isoformat(),
    })


# (c) + (e) In the runner: swapping an image for a text card is rejected by the unified contract
# and returned in the same round with exact before/after measures; checkpoint is restored and
# produce is never called. Also verified via the 3D.31 mid-turn validator.
@pytest.mark.usefixtures("fake_factory_wake")
def test_runner_returns_image_to_text_card_swap_in_same_round_and_never_produces(tmp_path: Path) -> None:
    project, rev = _seed_3d49_project(tmp_path, with_real_timing=True)
    logs = tmp_path / "topics/logs" / SLUG
    logs.mkdir(parents=True, exist_ok=True)
    _guidance(logs, ["S30", "S31"])
    sb_path = rev / "storyboard/storyboard.yaml"
    am_path = rev / "assets/asset-manifest.yaml"
    original_sb = sb_path.read_bytes()
    original_am = am_path.read_bytes()
    prompts: list[str] = []
    midturn_errors: list[list[str]] = []
    produce_calls: list[Path] = []

    def invoke(slots, prompt, *, log_dir, step, role=None, **_kwargs):
        prompts.append(prompt)
        log_dir.mkdir(parents=True, exist_ok=True)
        if len(prompts) == 1:  # the cheap "fix": drop S30's illustration, leaving a text card
            board = read_yaml(sb_path)
            dropped = {a["path"] for s in board["scenes"] if s["id"] == "S30"
                       for a in s.get("visual_assets") or [] if a.get("role") == "whiteboard"}
            write_yaml_atomic(sb_path, _swap_image_for_text_card(board, {"S30"}))
            manifest = read_yaml(am_path)
            manifest["assets"] = [a for a in manifest["assets"] if a["path"] not in dropped]
            write_yaml_atomic(am_path, manifest)
            midturn_errors.append(runner.validate_step_outputs(tmp_path, SLUG, "revise_product"))
        return agents.AgentResult(slots[0].cli, True, False, log_dir / f"turn{len(prompts)}.log")

    deps = runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda _: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda _: None,
        python_steps={"produce": lambda p: produce_calls.append(p)},
        changed_code_paths=lambda _: [],
        invoke=invoke,
        visual_review_pending=lambda _: False,
    )
    runner.run_queue(tmp_path, deps, once=True)

    # First prompt already gives storyboard_director all criteria + current assigned scene measures.
    assert storyboard_design.PRESENTATION_CRITERIA in prompts[0]
    assert re.search(r"- S31: r5\.d1\.text_fraction \d+(\.\d+)?", prompts[0])
    assert "D1 toàn bài hiện tại: 42.8%" in prompts[0]
    # Mid-turn 3D.31 validator immediately flags the image->card regression too.
    assert midturn_errors and any("Presentation contract regression" in err for err in midturn_errors[0])
    # Runner restores checkpoint and returns the turn in the SAME round with before/after numbers.
    assert len(prompts) == 2
    assert "Presentation contract regression" in prompts[1], prompts[1][-1500:]
    assert re.search(r"S30 · r5\.d1\.text_fraction: 0 → \d+(\.\d+)? s chữ thuần", prompts[1])
    assert re.search(r"\* · r5\.d1\.text_fraction: 42\.8 → \d+(\.\d+)? D1 toàn bài", prompts[1])
    assert sb_path.read_bytes() == original_sb
    assert am_path.read_bytes() == original_am
    assert produce_calls == []  # (e) contract still fails (D1 + motion), so produce is never called


# (d) End-to-end: a turn that reduces assigned contract errors without introducing any new error is accepted.
def test_check_repair_accepts_turn_that_reduces_assigned_contract_error_without_regression(tmp_path: Path) -> None:
    project, rev = _seed_3d49_project(tmp_path, with_real_timing=True, with_s01_placeholder=True)
    logs = tmp_path / "topics/logs" / SLUG
    logs.mkdir(parents=True, exist_ok=True)
    _guidance(logs, ["S01"], brief="Sửa action giữ chỗ (placeholder) ở cảnh S01.")
    before = product_review.repair_files(project)
    product_review.save_repair_checkpoint(project, before)

    # Replace S01 placeholder shots with clean authored shots (no regression on D1 or motion).
    clean_s01_shots = read_yaml(Path(__file__).resolve().parents[1] / "fixtures/3d49/storyboard.yaml")["scenes"][0]["shots"]
    sb_path = rev / "storyboard/storyboard.yaml"
    sb = read_yaml(sb_path)
    sb["scenes"][0]["shots"] = clean_s01_shots
    write_yaml_atomic(sb_path, sb)

    assert runner.validate_step_outputs(tmp_path, SLUG, "revise_product") == []
    product_review.check_repair(project, before)
