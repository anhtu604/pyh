"""Regression tests for 3D.63: never reuse rejected candidates, prefer matching disk candidates, protect visual budget."""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest
from PIL import Image

from healthvideo.domain.asset_manifest import AssetManifest
from healthvideo.domain.gate_review import GateKind
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.domain.storyboard import Storyboard
from healthvideo.storage.files import read_yaml, sha256_file, write_yaml_atomic
from healthvideo.visuals import flux, illustration
from healthvideo.workflows import (
    decision,
    gate_review,
    holds,
    review_budget,
    visual_review,
)
from tests.helpers import create_v2_project_fixture
from tests.test_flux import illustration_record

NOW = datetime(2026, 12, 11, 12, 40, 0, tzinfo=UTC)

# Compact prompts and seeds directly derived from PYH-001 revision 004.
PYH001_SPECS: dict[str, tuple[str, str, int]] = {
    "S01": (
        "assets/illustrations/rice-bowl-table.png",
        "Eye-level tabletop close-up aligned straight with a clean wooden dining table: plain ceramic bowl of brown rice, no text",
        42011,
    ),
    "S02": (
        "assets/illustrations/balanced-meal-desk.png",
        "Top-down tabletop view of a clean flat desk: plain ceramic plate with balanced food portions beside blank notebook, no text",
        42021,
    ),
    "S22": (
        "assets/illustrations/clinical-study-folders.png",
        "Top-down tabletop view of a clean flat desk: two neat parallel rows of blank unmarked clinical study folders, no text",
        42071,
    ),
    "S32": (
        "assets/illustrations/page-s32-protocol-vs-strict-diet.png",
        "Clean straight-on eye-level editorial tabletop contrast: teal clinical folder beside plain ceramic bowl, no text",
        51162,
    ),
    "S44": (
        "assets/illustrations/warm-soup-caregiver.png",
        "Eye-level tabletop scene with warm bowl of soup and ceramic spoon on clean desk, no text",
        42121,
    ),
    "S05": (
        "assets/illustrations/s05-clinical-evidence-desk.png",
        "Top-down flat-lay tabletop view of a tidy clinical research desk with neat folder stack, no text",
        52005,
    ),
}


def _setup_cli_repo(root: Path, yaml_text: str) -> Path:
    profiles = root / "profiles"
    profiles.mkdir(parents=True, exist_ok=True)
    (profiles / "brand.vi.yaml").write_bytes((illustration.REPO_ROOT / "profiles/brand.vi.yaml").read_bytes())
    (profiles / "illustration.yaml").write_text(yaml_text, encoding="utf-8")
    return root


def _usage(root: Path) -> dict[str, int]:
    path = root / "cache/illustration-usage.json"
    if not path.is_file():
        return {}
    dates = json.loads(path.read_text(encoding="utf-8"))
    return next(reversed(dates.values()))


def _make_board(
    scene_assets: list[tuple[str, str]],
    *,
    format_profile: str = "youtube_long",
) -> Storyboard:
    scenes = [
        {
            "id": scene_id,
            "chapter_id": "CH01",
            "start_frame": idx * 90,
            "duration_frames": 90,
            "narration": f"Lời thoại minh họa cho cảnh {scene_id}.",
            "visual": "whiteboard",
            "on_screen_text": f"Cảnh {scene_id}",
            "visual_assets": [{"path": asset_path, "role": "whiteboard"}],
        }
        for idx, (scene_id, asset_path) in enumerate(scene_assets)
    ]
    return Storyboard.model_validate(
        {
            "title": "PYH-001 3D.63 Fixture",
            "format_profile": format_profile,
            "chapters": [{"id": "CH01", "title": "Chương 1"}],
            "scenes": scenes,
        },
        context={"allow_legacy_render_parity": True},
    )


def _make_manifest(specs: list[tuple[str, str, int]]) -> AssetManifest:
    return AssetManifest.model_validate({
        "assets": [
            {**illustration_record(), "path": path, "prompt": prompt, "seed": seed}
            for path, prompt, seed in specs
        ]
    })


def _write_plain_png(path: Path, *, width: int, height: int, color: tuple[int, int, int]) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (width, height), color).save(path, format="PNG")
    return sha256_file(path)


def _write_receipt_png(
    path: Path,
    *,
    width: int,
    height: int,
    color: tuple[int, int, int],
    recipe_sha256: str,
    seed: int,
    provider: str = "agy_cli",
    model_id: str | None = None,
) -> str:
    digest = _write_plain_png(path, width=width, height=height, color=color)
    receipt = {
        "recipe_sha256": recipe_sha256,
        "sha256": digest,
        "seed": seed,
        "provider": provider,
        "model_id": model_id if model_id is not None else illustration.CLI_SOURCES[provider][1],
    }
    path.with_suffix(".flux.json").write_text(json.dumps(receipt), encoding="utf-8")
    return digest


def _attach_contact_sheet(rev: Path) -> dict[str, str]:
    index_path = rev / visual_review.CANDIDATES
    index = read_yaml(index_path)
    contact = rev / "reviews/visual/contact-sheet-001.jpg"
    contact.parent.mkdir(parents=True, exist_ok=True)
    contact.write_bytes(b"synthetic-contact-sheet-3d63")
    sheet = {"path": contact.relative_to(rev).as_posix(), "sha256": sha256_file(contact)}
    index["contact_sheet"] = sheet
    index["contact_sheets"] = [sheet]
    write_yaml_atomic(index_path, index)
    return sheet


def _write_review_report(
    rev: Path,
    target: Path,
    decisions: dict[str, tuple[str, str | None, str | None]],
    *,
    inspected_extra: list[str] | None = None,
    index_sha: str | None = None,
    blocking_safety_scenes: set[str] | None = None,
) -> Path:
    index_path = rev / visual_review.CANDIDATES
    index = read_yaml(index_path)
    sheet = index.get("contact_sheet") or _attach_contact_sheet(rev)
    inspected = [sheet["path"], *(inspected_extra or ())]
    rows = []
    for asset in index["assets"]:
        if asset.get("selected") or asset.get("fallback"):
            continue
        for c in asset["candidates"]:
            if c["path"] not in inspected:
                inspected.append(c["path"])
        for scene_id in asset["scenes"]:
            if scene_id not in decisions:
                continue
            kind, selected, new_prompt = decisions[scene_id]
            row = {
                "scene": scene_id,
                "decision": kind,
                "selected": selected,
                "reason": f"Kiểm ảnh cảnh {scene_id}",
                "layout_issues": ["illustration_rejected"] if kind == "reject" else [],
                "new_prompt": new_prompt,
            }
            if blocking_safety_scenes and scene_id in blocking_safety_scenes:
                row["blocking_safety"] = True
            rows.append(row)
    write_yaml_atomic(target, {
        "candidate_index_sha256": index_sha or sha256_file(index_path),
        "inspected_images": inspected,
        "scenes": rows,
    })
    return target


def _seed_exhausted_visual_budget(rev: Path, *, recorded_report: Path | None = None, count: int = 4) -> None:
    """Create a realistic 4/4 exhausted visual budget (3 base + 1 auto grant, matching PYH-001 19:34)."""
    events = []
    for idx in range(count - 1):
        events.append({
            "event_id": f"hist-{idx}",
            "consumed_at": f"2026-12-0{idx + 5}T10:00:00+00:00",
            "report_sha256": f"{idx + 1}" * 64,
            "input_sha256": f"{idx + 2}" * 64,
            "recorded_result": {"passed": False, "issues": [{"issue_id": f"old-{idx}", "scene": "S99"}]},
            "evidence": {"passed": False, "issues": [{"issue_id": f"old-{idx}", "scene": "S99"}]},
        })
    last_report_sha = sha256_file(recorded_report) if recorded_report and recorded_report.is_file() else "9" * 64
    last_input_sha = (
        sha256_file(rev / visual_review.CANDIDATES)
        if (rev / visual_review.CANDIDATES).is_file()
        else "8" * 64
    )
    events.append({
        "event_id": "event-1933",
        "consumed_at": "2026-12-11T12:17:25+00:00",
        "report_sha256": last_report_sha,
        "report_path": visual_review.REPORT,
        "input_sha256": last_input_sha,
        "recorded_result": {"passed": False, "issues": [{"issue_id": "recheck-s02", "scene": "S02"}]},
        "evidence": {"passed": False, "issues": [{"issue_id": "recheck-s02", "scene": "S02"}]},
    })
    write_yaml_atomic(rev / review_budget.LEDGER, {
        "version": 1,
        "stages": {"visual": events},
        "grants": {
            "visual": [{
                "grant_id": "auto:visual:prior:3",
                "extra_rounds": 1,
                "source": "auto",
                "issue_key": "prior-visual",
                "at_used": 3,
                "granted_at": "2026-12-07T02:53:33+00:00",
            }],
        },
    })


# ===========================================================================
# 1. Compact PYH-001 fixture: FLUX rejected + legacy + approved + agy on disk
# ===========================================================================


def test_pyh001_compact_fixture_replaces_rejected_and_legacy_flux_with_agy_disk_zero_calls(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _setup_cli_repo(
        tmp_path / "repo",
        "illustration_provider: [agy_cli, codex_cli]\ndaily_limit: 90\ncandidates_per_image: 1\n",
    )
    project = repo / "projects/pyh001-fixture"
    rev = project / "revisions/004"
    rev.mkdir(parents=True)
    write_yaml_atomic(project / "project.yaml", {
        "schema_version": "2.0",
        "slug": "pyh001-fixture",
        "active_revision": "004",
        "state": WorkflowState.PRODUCTION_IN_PROGRESS.value,
    })

    provider = illustration.select_provider(repo)
    stamp = illustration.candidate_generation_stamp(provider)
    width, height = 1920, 1080
    scenes_order = ["S01", "S02", "S22", "S32", "S44", "S05"]
    specs = [PYH001_SPECS[s] for s in scenes_order]
    board = _make_board([(s, PYH001_SPECS[s][0]) for s in scenes_order])
    manifest = _make_manifest(specs)

    # Create legacy FLUX candidates (NO .flux.json receipts) matching PYH-001 folder layout.
    flux_slots = {"S01": 0, "S02": 1, "S22": 4, "S32": 16, "S44": 9}
    flux_cands_by_scene: dict[str, list[dict]] = {}
    for s, slot in flux_slots.items():
        base = PYH001_SPECS[s][2]
        rows = []
        for off in range(3):
            p = rev / f"reviews/visual/asset-{slot:02d}/round-0/candidate-{off + 1}.png"
            sha = _write_plain_png(p, width=width, height=height, color=(30 + slot * 7, 40 + off * 20, 90))
            rows.append({
                "path": p.relative_to(rev).as_posix(),
                "sha256": sha,
                "seed": base + off,
                "model_id": flux.MODEL_ID,
            })
        flux_cands_by_scene[s] = rows

    # Create valid agy_cli candidate ALREADY indexed for S05 at asset-21/round-0/candidate-1.png
    # (mirroring the exact mixed-folder layout in PYH-001 where asset-21 also holds S02 candidate-2 & 3!).
    _s05_path, s05_prompt, s05_seed = PYH001_SPECS["S05"]
    s05_cand_path = rev / "reviews/visual/asset-21/round-0/candidate-1.png"
    s05_sha = _write_receipt_png(
        s05_cand_path,
        width=width,
        height=height,
        color=(20, 160, 160),
        recipe_sha256=provider.illustration_recipe_hash(s05_prompt, width, height, s05_seed),
        seed=s05_seed,
    )
    s05_cand_row = {
        "path": s05_cand_path.relative_to(rev).as_posix(),
        "sha256": s05_sha,
        "seed": s05_seed,
        "model_id": illustration.CLI_SOURCES["agy_cli"][1],
        "provider": "agy_cli",
    }

    # Create valid agy_cli candidates sitting on disk for ALL 5 legacy FLUX assets (interrupted batch!):
    # - S01 (approved FLUX): disk has asset-20/round-0/candidate-2.png (MUST NOT override approved FLUX!)
    # - S02 (rejected FLUX): disk has asset-21/round-0/candidate-2.png & candidate-3.png (offsets 1, 2)
    # - S22 (rejected FLUX): disk has asset-24/round-0/candidate-1..3.png (offsets 0, 1, 2)
    # - S32 (rejected in 19:33 visual-review): disk has asset-35/round-0/candidate-1..3.png
    # - S44 (unselected legacy FLUX, never rejected): disk has asset-29/round-0/candidate-1..3.png
    disk_agy_expected: dict[str, list[tuple[str, str]]] = {}
    for s, slot, offsets in (
        ("S01", 20, (1, 2)),
        ("S02", 21, (1, 2)),
        ("S22", 24, (0, 1, 2)),
        ("S32", 35, (0, 1, 2)),
        ("S44", 29, (0, 1, 2)),
    ):
        _, prompt, base_seed = PYH001_SPECS[s]
        expected_list = []
        for off in offsets:
            p = rev / f"reviews/visual/asset-{slot:02d}/round-0/candidate-{off + 1}.png"
            sha = _write_receipt_png(
                p,
                width=width,
                height=height,
                color=(10 + slot * 4, 150 + off * 15, 190),
                recipe_sha256=provider.illustration_recipe_hash(prompt, width, height, base_seed + off),
                seed=base_seed + off,
            )
            expected_list.append((p.relative_to(rev).as_posix(), sha))
        disk_agy_expected[s] = expected_list

    # Build candidates.yaml mirroring PYH-001:
    # - S01 is APPROVED legacy FLUX (3D.61 must preserve!)
    # - S02, S22, S32, S44 are UNSELECTED legacy FLUX
    # - S05 is UNSELECTED valid agy_cli
    recipes_hash = visual_review._illustrated_recipes_hash(board, list(manifest.assets), width, height)
    assets_rows = []
    for s in scenes_order:
        asset_path, prompt, seed = PYH001_SPECS[s]
        cands = [s05_cand_row] if s == "S05" else flux_cands_by_scene[s]
        selected = cands[2]["path"] if s == "S01" else None
        assets_rows.append({
            "path": asset_path,
            "prompt": prompt,
            "recipe_prompt": prompt,
            "seed": seed,
            "width": width,
            "height": height,
            "round": 0,
            "scenes": [s],
            "scene_signature": visual_review._asset_scene_signature(board, asset_path),
            "candidates": cands,
            "selected": selected,
            "fallback": None,
        })
    write_yaml_atomic(rev / visual_review.CANDIDATES, {
        "recipes_sha256": recipes_hash,
        "generation_sha256": stamp,
        "review_count": 4,
        "assets": assets_rows,
    })
    sheet = _attach_contact_sheet(rev)

    # Historical review-02.yaml (unindexed legacy report) rejecting S02 (asset-01/round-0).
    write_yaml_atomic(rev / "reviews/visual/review-02.yaml", {
        "candidate_index_sha256": "a" * 64,
        "inspected_images": [
            *(c["path"] for c in flux_cands_by_scene["S01"]),
            *(c["path"] for c in flux_cands_by_scene["S02"]),
            sheet["path"],
        ],
        "scenes": [
            {"scene": "S01", "decision": "select", "selected": flux_cands_by_scene["S01"][2]["path"], "reason": "ok", "layout_issues": []},
            {"scene": "S02", "decision": "reject", "selected": None, "reason": "abstract polygons", "layout_issues": ["style_content_mismatch"]},
        ],
    })
    # Stale review (mirroring stale-review-2ffc) rejecting S02 (asset-01) and S22 (asset-04).
    write_yaml_atomic(rev / "reviews/visual/stale-review-2ffc.yaml", {
        "candidate_index_sha256": "b" * 64,
        "inspected_images": [
            *(c["path"] for c in flux_cands_by_scene["S01"]),
            *(c["path"] for c in flux_cands_by_scene["S02"]),
            *(c["path"] for c in flux_cands_by_scene["S22"]),
            *(c["path"] for c in flux_cands_by_scene["S32"]),
            *(c["path"] for c in flux_cands_by_scene["S44"]),
            sheet["path"],
        ],
        "scenes": [
            {"scene": "S01", "decision": "select", "selected": flux_cands_by_scene["S01"][2]["path"], "reason": "ok", "layout_issues": []},
            {"scene": "S02", "decision": "reject", "selected": None, "reason": "abstract polygons", "layout_issues": ["style_content_mismatch"]},
            {"scene": "S22", "decision": "reject", "selected": None, "reason": "empty boxes", "layout_issues": ["style_content_mismatch"]},
            {"scene": "S32", "decision": "select", "selected": flux_cands_by_scene["S32"][0]["path"], "reason": "ok", "layout_issues": []},
            {"scene": "S44", "decision": "select", "selected": flux_cands_by_scene["S44"][0]["path"], "reason": "ok", "layout_issues": []},
        ],
    })
    # Recorded 19:33 visual-review.yaml rejecting S02, S22, S32 and hitting 4/4 exhausted budget!
    report_1933 = _write_review_report(
        rev,
        rev / visual_review.REPORT,
        {
            "S02": ("reject", None, "Clear ceramic plate with real food"),
            "S22": ("reject", None, "Detailed clinical study folders"),
            "S32": ("reject", None, "Plain folder beside plain bowl, no shield"),
            "S44": ("select", flux_cands_by_scene["S44"][0]["path"], None),
            "S05": ("select", s05_cand_row["path"], None),
        },
    )
    _seed_exhausted_visual_budget(rev, recorded_report=report_1933, count=4)
    assert review_budget.review_budget_status(rev, "visual")["exhausted"] is True

    # Block ALL real CLI / generator calls!
    cli_calls: list[str] = []

    def forbid_cli(*args, **kwargs):
        cli_calls.append(str(args))
        raise AssertionError("Must make 0 CLI calls when matching disk candidates exist")

    monkeypatch.setattr(illustration.shutil, "which", lambda cmd: str(repo / f"{cmd}.exe"))
    monkeypatch.setattr(illustration, "run_bounded", forbid_cli)

    # Before ensure_candidates, review_pending MUST be False so factory routes to produce first.
    assert visual_review.review_pending(project) is False

    # Run ensure_candidates: 0 calls, swaps S02/S22/S32/S44 to agy_cli disk candidates, preserves S01 & S05!
    updated = visual_review.ensure_candidates(rev, board, manifest, provider=provider)
    assert cli_calls == []
    assert _usage(repo) == {}

    by_scene = {row["scenes"][0]: row for row in updated["assets"]}

    # S01 (approved legacy FLUX) MUST remain untouched (3D.61)!
    assert by_scene["S01"]["selected"] == flux_cands_by_scene["S01"][2]["path"]
    assert [(c["path"], c["sha256"]) for c in by_scene["S01"]["candidates"]] == [
        (c["path"], c["sha256"]) for c in flux_cands_by_scene["S01"]
    ]
    assert sha256_file(rev / PYH001_SPECS["S01"][0]) == flux_cands_by_scene["S01"][2]["sha256"]

    # S02, S22, S32 (rejected FLUX) and S44 (unselected legacy FLUX) MUST all use agy_cli disk candidates!
    for s in ("S02", "S22", "S32", "S44"):
        actual = [(c["path"], c["sha256"]) for c in by_scene[s]["candidates"]]
        assert actual == disk_agy_expected[s], f"{s}: expected {disk_agy_expected[s]}, got {actual}"
        assert all(c.get("provider") == "agy_cli" for c in by_scene[s]["candidates"])
        assert by_scene[s]["selected"] is None
        assert sha256_file(rev / PYH001_SPECS[s][0]) == disk_agy_expected[s][0][1]

    # S05 (already valid agy_cli in mixed asset-21 dir) stays untouched!
    assert [(c["path"], c["sha256"]) for c in by_scene["S05"]["candidates"]] == [
        (s05_cand_row["path"], s05_cand_row["sha256"])
    ]

    # Old tainted visual-review.yaml was archived cleanly.
    assert not (rev / visual_review.REPORT).exists()
    assert len(list((rev / "reviews/visual").glob("stale-review-*.yaml"))) >= 2

    # Visual budget was granted exactly 1 bounded round (4/4 exhausted -> 4/5 available).
    budget_after = review_budget.review_budget_status(rev, "visual")
    assert (budget_after["used"], budget_after["limit"], budget_after["exhausted"]) == (4, 5, False)
    assert budget_after["grants"][-1]["source"] == review_budget.DISK_REPLACEMENT_GRANT_SOURCE

    # Idempotency: calling ensure_candidates again makes 0 calls and adds NO extra budget grant!
    visual_review.ensure_candidates(rev, board, manifest, provider=provider)
    assert cli_calls == []
    budget_repeat = review_budget.review_budget_status(rev, "visual")
    assert (budget_repeat["used"], budget_repeat["limit"], budget_repeat["exhausted"]) == (4, 5, False)
    assert len(budget_repeat["grants"]) == len(budget_after["grants"])

    # Next visual review round runs cleanly on the new agy_cli candidates and approves all!
    _attach_contact_sheet(rev)
    assert visual_review.review_pending(project) is True
    review_budget.consume_review_budget(rev, "visual", "next-clean-round")
    new_report = _write_review_report(
        rev,
        rev / visual_review.REPORT,
        {
            "S02": ("select", disk_agy_expected["S02"][0][0], None),
            "S22": ("select", disk_agy_expected["S22"][0][0], None),
            "S32": ("select", disk_agy_expected["S32"][0][0], None),
            "S44": ("select", disk_agy_expected["S44"][0][0], None),
            "S05": ("select", s05_cand_row["path"], None),
        },
    )
    review_budget.finish_attempt(rev, "visual", "next-clean-round", outcome="reported", detail="ok", report=new_report)
    final_index = visual_review.ensure_candidates(rev, board, manifest, provider=provider)
    assert cli_calls == []
    assert visual_review.review_complete(rev) is True
    assert all(row.get("selected") for row in final_index["assets"])
    # Passing visual review does NOT charge a round (used remains 4/5).
    final_budget = review_budget.review_budget_status(rev, "visual")
    assert (final_budget["used"], final_budget["limit"], final_budget["exhausted"]) == (4, 5, False)


# ===========================================================================
# 2. Rejected candidate can NEVER be reused, recovered, redrawn from cache, or selected
# ===========================================================================


def test_rejected_candidate_never_reused_recovered_or_selected_even_after_index_rebuild(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _setup_cli_repo(
        tmp_path / "repo",
        "illustration_provider: [agy_cli, codex_cli]\ndaily_limit: 20\ncandidates_per_image: 1\n",
    )
    rev = tmp_path / "rev"
    rev.mkdir()
    provider = illustration.select_provider(repo)
    asset_path, prompt, seed = PYH001_SPECS["S22"]
    board = _make_board([("S22", asset_path)])
    write_yaml_atomic(rev / "workflow/standards.yaml", {"quality_profile": "r5_v1"})
    manifest = _make_manifest([(asset_path, prompt, seed)])

    cli_calls: list[int] = []

    def fake_cli(argv, *, cwd, **_kwargs):
        cli_calls.append(len(cli_calls) + 1)
        color = (20 + 50 * len(cli_calls), 110, 170)
        Image.new("RGB", (128, 72), color).save(cwd / illustration.IMAGE_FILENAME, format="PNG")
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(illustration.shutil, "which", lambda cmd: str(repo / f"{cmd}.exe"))
    monkeypatch.setattr(illustration, "run_bounded", fake_cli)

    # Round 0 draws candidate-1 (seed 42071).
    round0 = visual_review.ensure_candidates(rev, board, manifest, provider=provider)
    assert len(cli_calls) == 1
    rejected_cand = round0["assets"][0]["candidates"][0]
    rejected_path = rejected_cand["path"]
    rejected_sha = rejected_cand["sha256"]

    # Reject round 0 in visual-review.yaml (persisted to review-00.yaml + rejected-candidates.yaml).
    _attach_contact_sheet(rev)
    review_budget.consume_review_budget(rev, "visual", "ev-0")
    rep0 = _write_review_report(rev, rev / visual_review.REPORT, {"S22": ("reject", None, "Better clinical folders, no text")})
    review_budget.finish_attempt(rev, "visual", "ev-0", outcome="reported", detail="r0", report=rep0)
    round1 = visual_review.ensure_candidates(rev, board, manifest, provider=provider)
    assert len(cli_calls) == 2
    assert round1["assets"][0]["round"] == 1
    round1_cand = round1["assets"][0]["candidates"][0]
    assert round1_cand["sha256"] != rejected_sha

    # 2a. Even if candidates.yaml is deleted (resetting round back to 0 and original prompt):
    #     rejected_cand on disk AND in cache/illustration-cli MUST NEVER be recovered or reused!
    (rev / visual_review.CANDIDATES).unlink()
    rebuilt = visual_review.ensure_candidates(rev, board, manifest, provider=provider)
    assert len(cli_calls) == 3  # Drew fresh at bumped round=1 (seed 42074), did NOT reuse rejected round 0!
    assert rebuilt["assets"][0]["round"] == 1
    rebuilt_cand = rebuilt["assets"][0]["candidates"][0]
    assert rebuilt_cand["path"] != rejected_path
    assert rebuilt_cand["sha256"] != rejected_sha

    # 2b. Even if someone copies the rejected PNG bytes into a new path and tries to select it in _consume_report:
    #     _consume_report MUST reject selecting any previously rejected sha256!
    copied = rev / "reviews/visual/asset-99/round-1/candidate-1.png"
    copied.parent.mkdir(parents=True, exist_ok=True)
    copied.write_bytes((rev / rejected_path).read_bytes())
    tampered = read_yaml(rev / visual_review.CANDIDATES)
    tampered["assets"][0]["candidates"] = [{
        "path": copied.relative_to(rev).as_posix(),
        "sha256": rejected_sha,
        "seed": 42074,
    }]
    write_yaml_atomic(rev / visual_review.CANDIDATES, tampered)
    _attach_contact_sheet(rev)
    review_budget.consume_review_budget(rev, "visual", "ev-select-rejected")
    bad_select = _write_review_report(
        rev,
        rev / visual_review.REPORT,
        {"S22": ("select", copied.relative_to(rev).as_posix(), None)},
    )
    review_budget.finish_attempt(rev, "visual", "ev-select-rejected", outcome="reported", detail="bad", report=bad_select)
    with pytest.raises(ValueError, match="previously rejected candidate"):
        visual_review._consume_report(rev, read_yaml(rev / visual_review.CANDIDATES), board)


# ===========================================================================
# 3. Unrejected legacy FLUX without valid disk match stays untouched (3D.61)
# ===========================================================================


def test_unrejected_legacy_flux_without_valid_disk_match_is_preserved_zero_calls(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _setup_cli_repo(
        tmp_path / "repo",
        "illustration_provider: [agy_cli, codex_cli]\ndaily_limit: 10\ncandidates_per_image: 1\n",
    )
    rev = tmp_path / "rev"
    rev.mkdir()
    provider = illustration.select_provider(repo)
    asset_path, prompt, seed = PYH001_SPECS["S44"]
    board = _make_board([("S44", asset_path)])
    manifest = _make_manifest([(asset_path, prompt, seed)])

    def fake_flux_gen(p, *, out, width, height, seed):
        _write_plain_png(out, width=width, height=height, color=(90, 90, 120))
        return out

    initial = visual_review.ensure_candidates(rev, board, manifest, provider=flux, generate=fake_flux_gen)
    flux_cands = [(c["path"], c["sha256"]) for c in initial["assets"][0]["candidates"]]

    # Put INVALID agy_cli files on disk (wrong size 64x64, wrong model_id) -> must NOT replace!
    recipe = provider.illustration_recipe_hash(prompt, 1920, 1080, seed)
    _write_receipt_png(
        rev / "reviews/visual/asset-29/round-0/candidate-1.png",
        width=64, height=64, color=(10, 200, 200), recipe_sha256=recipe, seed=seed,
    )
    _write_receipt_png(
        rev / "reviews/visual/asset-30/round-0/candidate-1.png",
        width=1920, height=1080, color=(10, 200, 200), recipe_sha256=recipe, seed=seed,
        provider="agy_cli", model_id="wrong-model",
    )

    monkeypatch.setattr(illustration.shutil, "which", lambda cmd: str(repo / f"{cmd}.exe"))
    monkeypatch.setattr(illustration, "run_bounded", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("no draw")))

    after = visual_review.ensure_candidates(rev, board, manifest, provider=provider)
    assert [(c["path"], c["sha256"]) for c in after["assets"][0]["candidates"]] == flux_cands
    assert _usage(repo) == {}


# ===========================================================================
# 4. Visual budget exempts recheck of already-rejected candidates; locks real failures
# ===========================================================================


def test_visual_budget_exempts_recheck_of_previously_rejected_only_and_locks_real_failures(
    tmp_path: Path,
) -> None:
    rev = tmp_path / "rev"
    rev.mkdir()
    s02_path, s02_prompt, s02_seed = PYH001_SPECS["S02"]
    board = _make_board([("S02", s02_path)])
    write_yaml_atomic(rev / "workflow/standards.yaml", {"quality_profile": "r5_v1"})
    manifest = _make_manifest([(s02_path, s02_prompt, s02_seed)])

    # Create candidate-1 (FLUX, no receipt) and mark it ALREADY rejected in stale-review-prior.yaml.
    cand_file = rev / "reviews/visual/asset-01/round-0/candidate-1.png"
    cand_sha = _write_plain_png(cand_file, width=1920, height=1080, color=(120, 60, 60))
    cand_rel = cand_file.relative_to(rev).as_posix()
    recipes_hash = visual_review._illustrated_recipes_hash(board, list(manifest.assets), 1920, 1080)
    write_yaml_atomic(rev / visual_review.CANDIDATES, {
        "recipes_sha256": recipes_hash,
        "review_count": 2,
        "assets": [{
            "path": s02_path,
            "prompt": s02_prompt,
            "recipe_prompt": s02_prompt,
            "seed": s02_seed,
            "width": 1920,
            "height": 1080,
            "round": 0,
            "scenes": ["S02"],
            "scene_signature": visual_review._asset_scene_signature(board, s02_path),
            "candidates": [{"path": cand_rel, "sha256": cand_sha, "seed": s02_seed}],
            "selected": None,
            "fallback": None,
        }],
    })
    sheet = _attach_contact_sheet(rev)
    write_yaml_atomic(rev / "reviews/visual/stale-review-prior.yaml", {
        "candidate_index_sha256": "c" * 64,
        "inspected_images": [cand_rel, sheet["path"]],
        "scenes": [{
            "scene": "S02",
            "decision": "reject",
            "selected": None,
            "reason": "Already rejected once before",
            "layout_issues": ["style_content_mismatch"],
        }],
    })

    # Seed budget at 2/3 used (1 round left).
    for idx in range(2):
        ev = f"prior-{idx}"
        review_budget.consume_review_budget(rev, "visual", ev)
        dummy = rev / f"reviews/dummy-{idx}.yaml"
        write_yaml_atomic(dummy, {"passed": False})
        review_budget.finish_attempt(rev, "visual", ev, outcome="reported", detail="hist", report=dummy)
        review_budget.record_evidence(rev, "visual", ev, {"passed": False, "issues": [{"issue_id": f"i-{idx}"}]}, result=True)
    assert review_budget.review_budget_status(rev, "visual")["used"] == 2

    # 4a. Rechecking ONLY the already-rejected candidate MUST NOT deduct the 3rd visual round!
    review_budget.consume_review_budget(rev, "visual", "recheck-ev")
    recheck_rep = _write_review_report(rev, rev / visual_review.REPORT, {"S02": ("reject", None, "Fresh food plate, no text")})
    review_budget.finish_attempt(rev, "visual", "recheck-ev", outcome="reported", detail="recheck", report=recheck_rep)
    data = read_yaml(rev / visual_review.CANDIDATES)
    visual_review._consume_report(rev, data, board)
    status_after_recheck = review_budget.review_budget_status(rev, "visual")
    assert (status_after_recheck["used"], status_after_recheck["limit"], status_after_recheck["exhausted"]) == (2, 3, False)
    assert status_after_recheck["events"][-1]["recorded_result"]["budget_exempt_reason"] == (
        review_budget.VISUAL_REJECTED_RECHECK_EXEMPT
    )

    # 4b. A REAL failure on a BRAND-NEW candidate MUST still charge budget and exhaust at 3/3!
    fresh_file = rev / "reviews/visual/asset-01/round-1/candidate-1.png"
    fresh_sha = _write_plain_png(fresh_file, width=1920, height=1080, color=(40, 140, 200))
    data["assets"][0]["candidates"] = [{
        "path": fresh_file.relative_to(rev).as_posix(),
        "sha256": fresh_sha,
        "seed": s02_seed + 3,
    }]
    write_yaml_atomic(rev / visual_review.CANDIDATES, data)
    _attach_contact_sheet(rev)

    review_budget.consume_review_budget(rev, "visual", "real-fail-ev")
    real_fail_rep = _write_review_report(rev, rev / visual_review.REPORT, {"S02": ("reject", None, "Third prompt attempt")})
    review_budget.finish_attempt(rev, "visual", "real-fail-ev", outcome="reported", detail="real", report=real_fail_rep)
    with pytest.raises(review_budget.ReviewBudgetExhausted):
        visual_review._consume_report(rev, read_yaml(rev / visual_review.CANDIDATES), board)
    status_exhausted = review_budget.review_budget_status(rev, "visual")
    assert (status_exhausted["used"], status_exhausted["limit"], status_exhausted["exhausted"]) == (3, 3, True)

    # 4c. Running ensure_candidates with NO unrejected disk replacements MUST NOT unlock the exhausted budget!
    repo = _setup_cli_repo(
        tmp_path / "repo-real-fail",
        "illustration_provider: [agy_cli]\ndaily_limit: 10\ncandidates_per_image: 1\n",
    )
    provider = illustration.select_provider(repo)
    # Give fresh_file a valid agy_cli receipt so it's a real current-provider failure with no disk replacement.
    visual_review.ensure_candidates(
        rev, board, manifest, provider=provider,
        generate=lambda p, *, out, width, height, seed: (
            _write_receipt_png(
                out, width=width, height=height, color=(88, 99, 111),
                recipe_sha256=provider.illustration_recipe_hash(p, width, height, seed), seed=seed,
            ),
            out,
        )[1],
    )
    still_exhausted = review_budget.review_budget_status(rev, "visual")
    assert (still_exhausted["used"], still_exhausted["limit"], still_exhausted["exhausted"]) == (3, 3, True)


# ===========================================================================
# 5. Stale auto-resolution visual budget guidance retires on unpause when disk replacements exist
# ===========================================================================


def test_unpause_retires_stale_auto_resolution_visual_budget_guidance_when_disk_replacements_exist(
    tmp_path: Path,
) -> None:
    repo = _setup_cli_repo(
        tmp_path / "repo",
        "illustration_provider: [agy_cli, codex_cli]\ndaily_limit: 90\ncandidates_per_image: 1\n",
    )
    project = create_v2_project_fixture(
        repo / "projects",
        state=WorkflowState.AWAITING_MEDICAL_REVIEW,
    )
    gate_review.approve_gate(project, GateKind.MEDICAL, reviewer="doctor", now=NOW)
    proj_meta = read_yaml(project / "project.yaml")
    proj_meta["state"] = WorkflowState.PRODUCTION_IN_PROGRESS.value
    write_yaml_atomic(project / "project.yaml", proj_meta)
    rev = project / "revisions/001"
    slug = project.name
    provider = illustration.select_provider(repo)
    width, height = 1920, 1080

    # Seed S02 and S22 as rejected legacy FLUX in candidates.yaml + valid agy_cli on disk.
    s02_path, s02_prompt, s02_seed = PYH001_SPECS["S02"]
    s22_path, s22_prompt, s22_seed = PYH001_SPECS["S22"]
    flux_s02 = rev / "reviews/visual/asset-01/round-0/candidate-1.png"
    flux_s22 = rev / "reviews/visual/asset-04/round-0/candidate-1.png"
    flux_s02_sha = _write_plain_png(flux_s02, width=width, height=height, color=(120, 50, 50))
    flux_s22_sha = _write_plain_png(flux_s22, width=width, height=height, color=(120, 60, 50))
    _write_receipt_png(
        rev / "reviews/visual/asset-21/round-0/candidate-2.png",
        width=width, height=height, color=(20, 150, 170),
        recipe_sha256=provider.illustration_recipe_hash(s02_prompt, width, height, s02_seed + 1),
        seed=s02_seed + 1,
    )
    _write_receipt_png(
        rev / "reviews/visual/asset-24/round-0/candidate-1.png",
        width=width, height=height, color=(30, 160, 170),
        recipe_sha256=provider.illustration_recipe_hash(s22_prompt, width, height, s22_seed),
        seed=s22_seed,
    )
    write_yaml_atomic(rev / visual_review.CANDIDATES, {
        "recipes_sha256": "f" * 64,
        "generation_sha256": illustration.candidate_generation_stamp(provider),
        "review_count": 4,
        "assets": [
            {
                "path": s02_path, "prompt": s02_prompt, "recipe_prompt": s02_prompt,
                "seed": s02_seed, "width": width, "height": height, "round": 0,
                "scenes": ["S02"], "candidates": [{"path": flux_s02.relative_to(rev).as_posix(), "sha256": flux_s02_sha, "seed": s02_seed}],
                "selected": None, "fallback": None,
            },
            {
                "path": s22_path, "prompt": s22_prompt, "recipe_prompt": s22_prompt,
                "seed": s22_seed, "width": width, "height": height, "round": 0,
                "scenes": ["S22"], "candidates": [{"path": flux_s22.relative_to(rev).as_posix(), "sha256": flux_s22_sha, "seed": s22_seed}],
                "selected": None, "fallback": None,
            },
        ],
    })

    # Write stale 19:36 auto-resolution leader-guidance.yaml (mirroring PYH-001 exactly).
    logs = holds.path_for(repo, slug).parent
    logs.mkdir(parents=True, exist_ok=True)
    guide_path = logs / "leader-guidance.yaml"
    stale_guide = {
        "guidance_version": 1,
        "revision": "001",
        "role": "storyboard_director",
        "step": "revise_product",
        "brief": "Revision 001 đã dùng hết 4/4 lượt visual theo bằng chứng hiện hành.",
        "scenes": ["S02", "S22"],
        "source": "auto-resolution",
        "at": NOW.isoformat(),
    }
    write_yaml_atomic(guide_path, stale_guide)

    action = decision.prepare_action(repo, slug, now=NOW)
    assert (action.kind, action.step) == ("run", "produce")
    assert not guide_path.exists()
    audit = holds.read(holds.path_for(repo, slug), "rule_reconciliation")
    assert audit["001/visual_disk_replacements"]["action"] == "released"
    assert audit["001/leader-guidance.yaml"]["action"] == "released"

    # Doctor-escalated guidance (with question_id) is NEVER retired automatically!
    doctor_guide = {**stale_guide, "source": "doctor-escalation", "question_id": "dq-3d63"}
    write_yaml_atomic(guide_path, doctor_guide)
    doc_action = decision.prepare_action(repo, slug, now=NOW)
    assert (doc_action.kind, doc_action.step) == ("run", "revise_product")
    assert guide_path.exists()

    # Auto-resolution guidance whose scenes are NOT all covered by disk replacements is ALSO kept!
    partial_guide = {**stale_guide, "scenes": ["S02", "S22", "S99"]}
    write_yaml_atomic(guide_path, partial_guide)
    partial_action = decision.prepare_action(repo, slug, now=NOW)
    assert (partial_action.kind, partial_action.step) == ("run", "revise_product")
    assert guide_path.exists()


def test_mixed_new_and_prior_rejected_still_charges_budget_and_blocking_safety_never_exempt(
    tmp_path: Path,
) -> None:
    rev = tmp_path / "rev"
    rev.mkdir()
    s02_path, s02_prompt, s02_seed = PYH001_SPECS["S02"]
    s05_path, s05_prompt, s05_seed = PYH001_SPECS["S05"]
    board = _make_board([("S02", s02_path), ("S05", s05_path)])
    write_yaml_atomic(rev / "workflow/standards.yaml", {"quality_profile": "r5_v1"})
    manifest = _make_manifest([(s02_path, s02_prompt, s02_seed), (s05_path, s05_prompt, s05_seed)])

    c_old = rev / "reviews/visual/asset-01/round-0/candidate-1.png"
    c_new = rev / "reviews/visual/asset-20/round-0/candidate-1.png"
    sha_old = _write_plain_png(c_old, width=1920, height=1080, color=(120, 40, 40))
    sha_new = _write_plain_png(c_new, width=1920, height=1080, color=(40, 120, 180))
    rel_old = c_old.relative_to(rev).as_posix()
    rel_new = c_new.relative_to(rev).as_posix()

    recipes_hash = visual_review._illustrated_recipes_hash(board, list(manifest.assets), 1920, 1080)
    write_yaml_atomic(rev / visual_review.CANDIDATES, {
        "recipes_sha256": recipes_hash,
        "review_count": 1,
        "assets": [
            {
                "path": s02_path, "prompt": s02_prompt, "recipe_prompt": s02_prompt,
                "seed": s02_seed, "width": 1920, "height": 1080, "round": 0,
                "scenes": ["S02"], "scene_signature": visual_review._asset_scene_signature(board, s02_path),
                "candidates": [{"path": rel_old, "sha256": sha_old, "seed": s02_seed}],
                "selected": None, "fallback": None,
            },
            {
                "path": s05_path, "prompt": s05_prompt, "recipe_prompt": s05_prompt,
                "seed": s05_seed, "width": 1920, "height": 1080, "round": 0,
                "scenes": ["S05"], "scene_signature": visual_review._asset_scene_signature(board, s05_path),
                "candidates": [{"path": rel_new, "sha256": sha_new, "seed": s05_seed}],
                "selected": None, "fallback": None,
            },
        ],
    })
    sheet = _attach_contact_sheet(rev)
    # Only S02 (rel_old) was previously rejected; S05 (rel_new) is brand new.
    write_yaml_atomic(rev / "reviews/visual/stale-review-old.yaml", {
        "candidate_index_sha256": "d" * 64,
        "inspected_images": [rel_old, sheet["path"]],
        "scenes": [{
            "scene": "S02", "decision": "reject", "selected": None,
            "reason": "old reject", "layout_issues": ["style_content_mismatch"],
        }],
    })

    # Rejecting BOTH S02 (previously rejected) AND S05 (brand new) MUST charge 1 budget round!
    review_budget.consume_review_budget(rev, "visual", "mixed-ev")
    mixed_rep = _write_review_report(rev, rev / visual_review.REPORT, {
        "S02": ("reject", None, "New meal plate"),
        "S05": ("reject", None, "New evidence desk"),
    })
    review_budget.finish_attempt(rev, "visual", "mixed-ev", outcome="reported", detail="mixed", report=mixed_rep)
    visual_review._consume_report(rev, read_yaml(rev / visual_review.CANDIDATES), board)
    status = review_budget.review_budget_status(rev, "visual")
    assert status["used"] == 1
    assert "budget_exempt_reason" not in status["events"][-1]["recorded_result"]

    # Even in review_budget directly, blocking_safety=True is NEVER exempt!
    assert review_budget._counts_as_round("visual", {
        "event_id": "safety-ev",
        "recorded_result": {
            "passed": False,
            "budget_exempt_reason": review_budget.VISUAL_REJECTED_RECHECK_EXEMPT,
            "scenes": [{"scene": "S02", "decision": "reject", "blocking_safety": True}],
            "issues": [{"issue_id": "s", "scene": "S02", "blocking_safety": True}],
        },
    }) is True
