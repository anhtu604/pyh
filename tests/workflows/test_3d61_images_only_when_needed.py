"""Regression tests for 3D.61: skip automatic presentation-warning repairs & per-provider candidate counts."""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from PIL import Image

from healthvideo.domain.asset_manifest import AssetManifest
from healthvideo.domain.gate_review import GateKind
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.domain.storyboard import Storyboard
from healthvideo.storage.files import read_yaml, sha256_file, write_yaml_atomic
from healthvideo.storage.project_layout import resolve_project_layout
from healthvideo.visuals import flux, illustration
from healthvideo.workflows import (
    auto_resolution,
    decision,
    gate_review,
    holds,
    incidents,
    produce,
    repair_service,
    runner,
    storyboard_design,
    visual_review,
)
from tests.helpers import create_v2_project_fixture
from tests.test_flux import illustration_record

FIXTURES_3D58 = Path(__file__).resolve().parents[1] / "fixtures/3d58"
FIXTURES_3D59B = Path(__file__).resolve().parents[1] / "fixtures/3d59b"
NOW = datetime(2026, 12, 11, 9, 30, 0, tzinfo=UTC)


def _setup_cli_repo(root: Path, yaml_text: str | None = None) -> Path:
    profiles = root / "profiles"
    profiles.mkdir(parents=True, exist_ok=True)
    (profiles / "brand.vi.yaml").write_bytes((illustration.REPO_ROOT / "profiles/brand.vi.yaml").read_bytes())
    if yaml_text is not None:
        (profiles / "illustration.yaml").write_text(yaml_text, encoding="utf-8")
    return root


def _usage(root: Path) -> dict[str, int]:
    usage_path = root / "cache/illustration-usage.json"
    if not usage_path.is_file():
        return {}
    dates = json.loads(usage_path.read_text(encoding="utf-8"))
    return next(reversed(dates.values()))


def _make_board(assets: list[tuple[str, str]]) -> Storyboard:
    """Create a minimal valid Storyboard referencing ``(scene_id, asset_path)`` pairs."""
    scenes = []
    for idx, (scene_id, asset_path) in enumerate(assets):
        scenes.append({
            "id": scene_id,
            "start_frame": idx * 90,
            "duration_frames": 90,
            "narration": f"Lời thoại minh họa cho cảnh {scene_id}.",
            "visual": "whiteboard",
            "on_screen_text": f"Cảnh {scene_id}",
            "visual_assets": [{"path": asset_path, "role": "whiteboard"}],
        })
    return Storyboard.model_validate({"title": "3D.61 Fixture", "scenes": scenes})


def _make_manifest(specs: list[tuple[str, str, int]]) -> AssetManifest:
    """Create an AssetManifest from ``(path, prompt, seed)`` tuples."""
    return AssetManifest.model_validate({
        "assets": [
            {**illustration_record(), "path": path, "prompt": prompt, "seed": seed}
            for path, prompt, seed in specs
        ]
    })


def _write_visual_review_report(
    root: Path,
    decisions: dict[str, tuple[str, str | None, str | None]],
) -> None:
    """Write a valid visual-review.yaml + contact sheet for pending assets.

    ``decisions`` maps ``scene_id`` to ``(decision, selected_path_or_none, new_prompt_or_none)``.
    """
    index_path = root / visual_review.CANDIDATES
    index = read_yaml(index_path)
    contact = root / "reviews/visual/contact-sheet.jpg"
    contact.parent.mkdir(parents=True, exist_ok=True)
    contact.write_bytes(b"synthetic-contact-sheet")
    index["contact_sheet"] = {
        "path": contact.relative_to(root).as_posix(),
        "sha256": sha256_file(contact),
    }
    write_yaml_atomic(index_path, index)

    inspected = [index["contact_sheet"]["path"]]
    rows = []
    for asset in index["assets"]:
        if asset.get("selected") or asset.get("fallback"):
            continue
        inspected.extend(c["path"] for c in asset["candidates"])
        for scene_id in asset["scenes"]:
            kind, selected, new_prompt = decisions[scene_id]
            rows.append({
                "scene": scene_id,
                "decision": kind,
                "selected": selected,
                "reason": f"Kiểm thực tế cảnh {scene_id}",
                "layout_issues": [],
                "new_prompt": new_prompt,
            })
    write_yaml_atomic(root / visual_review.REPORT, {
        "candidate_index_sha256": sha256_file(index_path),
        "inspected_images": inspected,
        "scenes": rows,
    })


def _warning_incident(revision: str = "001") -> incidents.Incident:
    findings = [
        {
            "scenes": ["S24"],
            "shot": "S24_SH05",
            "rule": "visual.illustration_reuse",
            "message": "dùng ảnh minh họa riêng cho cảnh S24; ảnh đã dùng ở S05",
        },
        {
            "scenes": ["S39", "S43"],
            "rule": "visual.duplicate_bytes",
            "message": "ảnh trùng nội dung/byte với cảnh khác",
        },
        {
            "scenes": ["S05"],
            "shot": "S05_SH02",
            "rule": "visual.illustration_prompt_mismatch",
            "message": "mô tả ảnh không khớp ý shot S05_SH02",
        },
    ]
    return incidents.Incident(
        revision,
        "produce",
        "r5.presentation",
        incidents.Target(file="storyboard/storyboard.yaml"),
        "warn-hash-3d61",
        "deterministic_data",
        "R5 storyboard contract failed:\n" + "\n".join(row["message"] for row in findings),
        details={"findings": findings},
    )


def _approved_production_project(root: Path) -> tuple[Path, Path]:
    project = create_v2_project_fixture(
        root / "projects",
        state=WorkflowState.AWAITING_MEDICAL_REVIEW,
    )
    gate_review.approve_gate(project, GateKind.MEDICAL, reviewer="doctor", now=NOW)
    manifest_path = project / "project.yaml"
    manifest = read_yaml(manifest_path)
    manifest["state"] = WorkflowState.PRODUCTION_IN_PROGRESS.value
    write_yaml_atomic(manifest_path, manifest)
    write_yaml_atomic(
        root / "topics/queue.yaml",
        {
            "version": 1,
            "entries": [{
                "slug": project.name,
                "title": "Fixture 3D.61",
                "question": "Câu hỏi test?",
                "added": date(2026, 12, 11).isoformat(),
            }],
        },
    )
    return project, project / "revisions/001"


# ===========================================================================
# 1. Presentation-warning-only projects NEVER dispatch revise_product; go to produce
# ===========================================================================


@pytest.mark.usefixtures("fake_factory_wake")
def test_duplicate_image_warnings_skip_revise_product_and_go_straight_to_produce(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, _rev = _approved_production_project(tmp_path)
    slug = project.name
    logs = tmp_path / "topics/logs" / slug
    logs.mkdir(parents=True, exist_ok=True)
    warning_inc = _warning_incident("001")

    # Simulate storyboard_design returning ONLY duplicate/reuse/mismatch warnings before produce.
    monkeypatch.setattr(storyboard_design, "r5_presentation_incident", lambda *a, **kw: warning_inc)
    monkeypatch.setattr(repair_service, "_active", lambda *a, **kw: False)

    produce_calls: list[Path] = []
    invoke_calls: list[str] = []

    deps = runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda _: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda _: None,
        python_steps={"produce": lambda p: produce_calls.append(p)},
        changed_code_paths=lambda _: [],
        invoke=lambda *_a, step, **_kw: invoke_calls.append(step),
        visual_review_pending=lambda _: False,
    )
    report = runner.run_queue(tmp_path, deps, once=True)

    assert not report.blocked
    assert invoke_calls == []
    assert produce_calls == [project]
    assert not (logs / "leader-guidance.yaml").exists()
    assert incidents.open_tickets(tmp_path) == []

    # Direct calls to repair_once, reroute, auto_resolve, and _delegate_content_fix ALSO release warnings.
    layout = resolve_project_layout(project)
    assert repair_service.reroute_r5_presentation_after_revise_product(
        tmp_path, slug, project, warning_inc,
    ) == "presentation_warning"
    assert not (logs / "leader-guidance.yaml").exists()

    resolved = auto_resolution.auto_resolve(tmp_path, slug, warning_inc)
    assert resolved == auto_resolution.Resolution()
    assert holds.read_repair(holds.path_for(tmp_path, slug)).get("presentation_warning_key") == warning_inc.key()
    assert not (logs / "leader-guidance.yaml").exists()

    plan = repair_service.Diagnosis(
        action="delegate", cause=warning_inc.message, evidence=[warning_inc.target.file],
        delegate_role="storyboard_director", brief="Sửa ảnh trùng", target=warning_inc.target,
    )
    phase, _ = repair_service._delegate_content_fix(
        tmp_path, slug, layout, plan, 0, failure=warning_inc,
    )
    assert phase == "presentation_warning"
    assert not (logs / "leader-guidance.yaml").exists()

    fresh_warning = replace(warning_inc, input_hash="fresh-warn-hash-3d61")
    incidents.write_blocked(logs / "blocked.txt", fresh_warning.message, fresh_warning)
    assert repair_service.repair_once(tmp_path, slug) == "presentation_warning"
    assert not (logs / "leader-guidance.yaml").exists()
    assert incidents.open_tickets(tmp_path) == []

    # Doctor-initiated escalation (with question_id) STILL writes guidance when doctor explicitly asks.
    doc_phase, _ = repair_service._delegate_content_fix(
        tmp_path, slug, layout, plan, 0,
        failure=warning_inc, source="doctor-escalation", question_id="dq-3d61",
    )
    assert doc_phase == "retry_requested"
    written = read_yaml(logs / "leader-guidance.yaml")
    assert written["source"] == "doctor-escalation"
    assert written["question_id"] == "dq-3d61"


def test_reconcile_retires_stale_0917_warning_guidance_and_routes_to_produce(tmp_path: Path) -> None:
    """Exact PYH-001 09:17 fixture (duplicate/reuse warnings) retires automatically on dispatch."""
    project, _ = _approved_production_project(tmp_path)
    slug = project.name
    # Rename active revision to 004 to match tests/fixtures/3d59b/leader-guidance-001-0917.yaml.
    (project / "revisions/001").rename(project / "revisions/004")
    proj_yaml = read_yaml(project / "project.yaml")
    proj_yaml["active_revision"] = "004"
    write_yaml_atomic(project / "project.yaml", proj_yaml)

    fixture_guide = read_yaml(FIXTURES_3D59B / "leader-guidance-001-0917.yaml")
    origin = fixture_guide["origin"]
    origin_failure = replace(
        _warning_incident("004"),
        target=incidents.Target(**origin["target"]),
        input_hash=origin["observed_hash"],
    )
    assert origin_failure.key() == origin["incident_key"]
    incidents.record_evidence(tmp_path, slug, origin_failure)
    logs = tmp_path / "topics/logs" / slug
    logs.mkdir(parents=True, exist_ok=True)
    guide_path = logs / "leader-guidance.yaml"
    write_yaml_atomic(guide_path, fixture_guide)

    action = decision.prepare_action(tmp_path, slug, now=NOW)
    assert (action.kind, action.step) == ("run", "produce")
    assert not guide_path.exists()
    assert incidents.open_tickets(tmp_path) == []

    # Doctor-escalated guidance (source='doctor-escalation' + question_id) is NEVER auto-retired.
    doctor_guide = {
        k: v for k, v in fixture_guide.items() if k != "origin"
    } | {"source": "doctor-escalation", "question_id": "dq-3d61"}
    write_yaml_atomic(guide_path, doctor_guide)
    doctor_action = decision.prepare_action(tmp_path, slug, now=NOW)
    assert (doctor_action.kind, doctor_action.step) == ("run", "revise_product")
    assert guide_path.exists()


def test_real_blocker_still_delegates_and_excludes_warning_scenes(tmp_path: Path) -> None:
    """Mixed real blocker + presentation warning repairs ONLY the real blocker scene."""
    project, _ = _approved_production_project(tmp_path)
    layout = resolve_project_layout(project)
    mixed = incidents.Incident(
        "001",
        "produce",
        "r5.presentation",
        incidents.Target(file="storyboard/storyboard.yaml"),
        "mixed-hash",
        "deterministic_data",
        "R5 storyboard contract failed:\n"
        "Scene S01 shot S01_SH01 frame [0,90): action giữ chỗ máy sinh; owner=storyboard_director\n"
        "Scene S02 shot S02_SH01 frame [90,180): ảnh trùng lặp với S01; owner=storyboard_director",
        details={
            "findings": [
                {
                    "scenes": ["S01"],
                    "shot": "S01_SH01",
                    "rule": "r5.placeholder_action",
                    "message": "action giữ chỗ máy sinh",
                },
                {
                    "scenes": ["S02"],
                    "shot": "S02_SH01",
                    "rule": "visual.illustration_reuse",
                    "message": "dùng ảnh minh họa riêng cho cảnh S02; ảnh đã dùng ở S01",
                },
            ]
        },
    )
    plan_res = repair_service._r5_presentation_plan(layout, mixed)
    assert plan_res is not None
    diag, _ = plan_res
    assert diag.delegate_role == "storyboard_director"
    assert list(diag.scenes or ()) == ["S01"]
    assert "action giữ chỗ máy sinh" in diag.brief
    assert "visual.illustration_reuse" not in diag.brief
    assert "S02" not in diag.brief


# ===========================================================================
# 2. Per-provider candidates_per_image config & mocked CLI generation counts
# ===========================================================================


def test_candidates_per_image_profile_defaults_overrides_and_validation(tmp_path: Path) -> None:
    # Real repo profile keeps daily_limit: 90 and sets 1 for CLI/nano_banana, 3 for flux.
    repo_settings = read_yaml(illustration.REPO_ROOT / "profiles/illustration.yaml")
    assert repo_settings["daily_limit"] == 90
    assert repo_settings["candidates_per_image"] == {
        "agy_cli": 1,
        "codex_cli": 1,
        "nano_banana": 1,
        "flux": 3,
    }
    repo_provider = illustration.select_provider(illustration.REPO_ROOT)
    assert repo_provider.candidate_count == 1
    assert illustration.candidate_count_for(illustration.select_provider(illustration.REPO_ROOT, name="flux")) == 3
    assert illustration.candidate_count_for(illustration.select_provider(illustration.REPO_ROOT, name="codex_cli")) == 1
    assert illustration.candidate_count_for(illustration.select_provider(illustration.REPO_ROOT, name="nano_banana")) == 1

    # Scalar override applies to all providers; partial dict merges onto defaults.
    _setup_cli_repo(tmp_path, "candidates_per_image: 2\n")
    assert illustration.select_provider(tmp_path).candidate_count == 2
    assert illustration.select_provider(tmp_path, name="flux").candidate_count == 2

    (tmp_path / "profiles/illustration.yaml").write_text("candidates_per_image: {agy_cli: 2}\n", encoding="utf-8")
    assert illustration.select_provider(tmp_path, name="agy_cli").candidate_count == 2
    assert illustration.select_provider(tmp_path, name="codex_cli").candidate_count == 1
    assert illustration.select_provider(tmp_path, name="flux").candidate_count == 3

    # Recipe hash & candidate_generation_stamp do NOT depend on candidates_per_image (cache stays intact).
    stamp_two = illustration.candidate_generation_stamp(illustration.select_provider(tmp_path))
    recipe_two = illustration.select_provider(tmp_path).illustration_recipe_hash("A teacup", 64, 64, 7)
    (tmp_path / "profiles/illustration.yaml").write_text("candidates_per_image: {agy_cli: 1}\n", encoding="utf-8")
    assert illustration.candidate_generation_stamp(illustration.select_provider(tmp_path)) == stamp_two
    assert illustration.select_provider(tmp_path).illustration_recipe_hash("A teacup", 64, 64, 7) == recipe_two

    # Invalid configs fail closed with ValueError.
    for bad in (
        "candidates_per_image: 0\n",
        "candidates_per_image: -2\n",
        "candidates_per_image: true\n",
        "candidates_per_image: {agy_cli: 0}\n",
        "candidates_per_image: {unknown_source: 1}\n",
        "candidates_per_image: [1]\n",
    ):
        (tmp_path / "profiles/illustration.yaml").write_text(bad, encoding="utf-8")
        with pytest.raises(ValueError, match="candidates_per_image"):
            illustration.select_provider(tmp_path)


def test_agy_cli_generates_one_candidate_and_flux_generates_three(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _setup_cli_repo(
        tmp_path / "repo",
        "illustration_provider: [agy_cli, codex_cli]\ndaily_limit: 90\n",
    )
    cli_calls: list[str] = []

    def fake_cli(argv, *, cwd, **_kwargs):
        cli_calls.append(Path(argv[0]).stem)
        Image.new("RGB", (128, 96), (20, 140, 140)).save(cwd / illustration.IMAGE_FILENAME, format="PNG")
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(illustration.shutil, "which", lambda name: str(repo / f"{name}.exe"))
    monkeypatch.setattr(illustration, "run_bounded", fake_cli)

    board = _make_board([("S01", "assets/illustrations/tea-cup.png")])
    manifest = _make_manifest([("assets/illustrations/tea-cup.png", "Warm cup of herbal tea, no text", 100)])

    # agy_cli -> exactly 1 candidate and 1 daily usage slot.
    rev_cli = tmp_path / "rev-cli"
    rev_cli.mkdir()
    cli_provider = illustration.select_provider(repo)
    cli_index = visual_review.ensure_candidates(rev_cli, board, manifest, provider=cli_provider)
    assert len(cli_calls) == 1
    assert cli_calls == ["agy"]
    assert _usage(repo) == {"agy_cli": 1}
    assert len(cli_index["assets"][0]["candidates"]) == 1
    assert cli_index["assets"][0]["candidates"][0]["path"].endswith("round-0/candidate-1.png")
    assert cli_index["assets"][0]["candidates"][0]["seed"] == 100

    # Calling ensure_candidates again with the same recipe makes 0 additional CLI calls.
    visual_review.ensure_candidates(rev_cli, board, manifest, provider=cli_provider)
    assert len(cli_calls) == 1
    assert _usage(repo) == {"agy_cli": 1}

    # flux -> exactly 3 candidates (seeds 100, 101, 102).
    rev_flux = tmp_path / "rev-flux"
    rev_flux.mkdir()
    flux_seeds: list[int] = []

    def fake_flux_gen(prompt, *, out, width, height, seed):
        flux_seeds.append(seed)
        out.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (width, height), (seed % 255, 80, 90)).save(out, format="PNG")
        return out

    flux_provider = illustration.select_provider(repo, name="flux")
    flux_index = visual_review.ensure_candidates(
        rev_flux, board, manifest, provider=flux_provider, generate=fake_flux_gen,
    )
    assert flux_seeds == [100, 101, 102]
    assert len(flux_index["assets"][0]["candidates"]) == 3


# ===========================================================================
# 3. Rejected candidate generates 1 more candidate in next round (within limits)
# ===========================================================================


def test_rejected_cli_candidate_generates_one_more_next_round_and_respects_cache_and_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _setup_cli_repo(
        tmp_path / "repo",
        "illustration_provider: [agy_cli, codex_cli]\ndaily_limit: 2\n",
    )
    rev = tmp_path / "rev"
    rev.mkdir()
    cli_calls: list[str] = []

    def fake_cli(argv, *, cwd, **_kwargs):
        cli_calls.append(argv[2] if len(argv) > 2 else "")
        color = (30 * len(cli_calls), 120, 150)
        Image.new("RGB", (128, 96), color).save(cwd / illustration.IMAGE_FILENAME, format="PNG")
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(illustration.shutil, "which", lambda name: str(repo / f"{name}.exe"))
    monkeypatch.setattr(illustration, "run_bounded", fake_cli)

    board = _make_board([("S01", "assets/illustrations/bowl.png")])
    manifest = _make_manifest([("assets/illustrations/bowl.png", "Plain ceramic rice bowl, no text", 500)])
    provider = illustration.select_provider(repo)

    # Round 0: 1 candidate generated.
    round0 = visual_review.ensure_candidates(rev, board, manifest, provider=provider)
    assert len(cli_calls) == 1
    assert len(round0["assets"][0]["candidates"]) == 1
    round0_cand = round0["assets"][0]["candidates"][0]
    round0_sha = sha256_file(rev / round0_cand["path"])

    # Visual review rejects round 0 -> round 1 generates 1 new candidate with new_prompt & seed+3.
    _write_visual_review_report(rev, {"S01": ("reject", None, "Ceramic bowl on wooden table, no hands, no text")})
    round1 = visual_review.ensure_candidates(rev, board, manifest, provider=provider)
    assert len(cli_calls) == 2
    assert "Ceramic bowl on wooden table, no hands, no text" in cli_calls[1]
    assert _usage(repo) == {"agy_cli": 2}
    assert round1["assets"][0]["round"] == 1
    assert len(round1["assets"][0]["candidates"]) == 1
    round1_cand = round1["assets"][0]["candidates"][0]
    assert round1_cand["path"].endswith("round-1/candidate-1.png")
    assert round1_cand["seed"] == 503
    assert sha256_file(rev / round0_cand["path"]) == round0_sha

    # Approving round 1 (before any rejection of round 1) succeeds with 0 new CLI calls.
    rev_approve = tmp_path / "rev-approve"
    shutil.copytree(rev, rev_approve)
    _write_visual_review_report(rev_approve, {"S01": ("select", round1_cand["path"], None)})
    done = visual_review.ensure_candidates(rev_approve, board, manifest, provider=provider)
    assert done["assets"][0]["selected"] == round1_cand["path"]
    assert visual_review.review_complete(rev_approve) is True
    assert len(cli_calls) == 2

    # Rejecting round 1 when daily_limit (2) is spent raises ILLUSTRATION_DAILY_LIMIT_CODE.
    _write_visual_review_report(rev, {"S01": ("reject", None, "Overhead view of bowl, no text")})
    with pytest.raises(incidents.RuntimeIncidentError, match="agy_cli.*trần 2") as exc:
        visual_review.ensure_candidates(rev, board, manifest, provider=provider)
    assert exc.value.incident.code == incidents.ILLUSTRATION_DAILY_LIMIT_CODE
    assert len(cli_calls) == 2

    # Recipe cache hit in a second revision consumes 0 CLI calls even though daily_limit (2) is full.
    rev_cached = tmp_path / "rev-cached"
    rev_cached.mkdir()
    cached = visual_review.ensure_candidates(rev_cached, board, manifest, provider=provider)
    assert len(cli_calls) == 2
    assert len(cached["assets"][0]["candidates"]) == 1
    assert cached["assets"][0]["candidates"][0]["sha256"] == round0_sha


# ===========================================================================
# 4. Approved/existing FLUX images are NOT redrawn when switching providers
# ===========================================================================


def test_approved_flux_images_preserved_on_provider_switch_and_only_exhausted_or_new_draw_cli(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _setup_cli_repo(tmp_path / "repo", "illustration_provider: flux\ndaily_limit: 90\n")
    rev = tmp_path / "rev"
    rev.mkdir()

    def fake_flux_gen(prompt, *, out, width, height, seed):
        out.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (width, height), ((seed * 17) % 255, 110, 90)).save(out, format="PNG")
        return out

    # Seed 2 FLUX assets: S01 approved (selected), S02 unreviewed (3 FLUX candidates on disk).
    # Plus 3rd asset patterned on tests/fixtures/3d58/002/candidates.yaml (exhausted under FLUX).
    exhausted_fixture = read_yaml(FIXTURES_3D58 / "002/candidates.yaml")["assets"][0]
    specs = [
        ("assets/illustrations/s01-approved-flux.png", "Approved calm tea scene, no text", 101),
        ("assets/illustrations/s02-pending-flux.png", "Pending kitchen table scene, no text", 202),
    ]
    board = _make_board([("S01", specs[0][0]), ("S02", specs[1][0])])
    manifest = _make_manifest(specs)
    flux_index = visual_review.ensure_candidates(rev, board, manifest, provider=flux, generate=fake_flux_gen)
    assert len(flux_index["assets"][0]["candidates"]) == 3
    assert len(flux_index["assets"][1]["candidates"]) == 3

    # Approve ONLY S01 under FLUX; leave S02 pending review.
    s01_choice = flux_index["assets"][0]["candidates"][1]["path"]
    s01_sha = flux_index["assets"][0]["candidates"][1]["sha256"]
    s02_cands_before = {c["path"]: c["sha256"] for c in flux_index["assets"][1]["candidates"]}
    # Approve S01 by writing selected directly as after a partial visual review, keeping S02 pending.
    flux_index["assets"][0]["selected"] = s01_choice
    write_yaml_atomic(rev / visual_review.CANDIDATES, flux_index)
    (rev / specs[0][0]).write_bytes((rev / s01_choice).read_bytes())

    # Switch repo config to [agy_cli, codex_cli] with mocked CLI.
    (repo / "profiles/illustration.yaml").write_text(
        "illustration_provider: [agy_cli, codex_cli]\ndaily_limit: 90\n",
        encoding="utf-8",
    )
    cli_calls: list[str] = []

    def fake_cli(argv, *, cwd, **_kwargs):
        cli_calls.append(argv[2] if len(argv) > 2 else "")
        Image.new("RGB", (128, 96), (40 + 25 * len(cli_calls), 170, 140)).save(
            cwd / illustration.IMAGE_FILENAME, format="PNG",
        )
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(illustration.shutil, "which", lambda name: str(repo / f"{name}.exe"))
    monkeypatch.setattr(illustration, "run_bounded", fake_cli)
    cli_provider = illustration.select_provider(repo)

    # 4a. Switching provider with existing approved & pending FLUX assets makes 0 CLI calls!
    switched = visual_review.ensure_candidates(rev, board, manifest, provider=cli_provider)
    assert cli_calls == []
    assert switched["assets"][0]["selected"] == s01_choice
    assert sha256_file(rev / specs[0][0]) == s01_sha
    assert {c["path"]: c["sha256"] for c in switched["assets"][1]["candidates"]} == s02_cands_before

    # Deleting the official PNG for approved S01 restores it from its FLUX candidate with 0 CLI calls!
    (rev / specs[0][0]).unlink()
    visual_review.ensure_candidates(rev, board, manifest, provider=cli_provider)
    assert cli_calls == []
    assert sha256_file(rev / specs[0][0]) == s01_sha

    # 4b. Adding a 3rd brand-new asset (from 3D.58 fixture prompt) draws ONLY that 1 new asset (1 CLI call),
    # while keeping S01 approved FLUX (Apache-2.0 provenance) and S02 FLUX candidates untouched!
    specs_plus = [
        *specs,
        (exhausted_fixture["path"], exhausted_fixture["recipe_prompt"], exhausted_fixture["seed"]),
    ]
    board_plus = _make_board([("S01", specs_plus[0][0]), ("S02", specs_plus[1][0]), ("S35", specs_plus[2][0])])
    manifest_plus = _make_manifest(specs_plus)
    expanded = visual_review.ensure_candidates(rev, board_plus, manifest_plus, provider=cli_provider)
    assert len(cli_calls) == 1
    assert expanded["assets"][0]["selected"] == s01_choice
    assert expanded["assets"][0]["candidates"][1]["model_id"] == flux.MODEL_ID
    assert {c["path"]: c["sha256"] for c in expanded["assets"][1]["candidates"]} == s02_cands_before
    assert all(c["model_id"] == flux.MODEL_ID for c in expanded["assets"][1]["candidates"])
    assert len(expanded["assets"][2]["candidates"]) == 1
    assert expanded["assets"][2]["candidates"][0]["provider"] == "agy_cli"

    # Provenance check via produce._prepare_illustrations: S01 keeps FLUX Apache-2.0, S35 records agy_cli model!
    rights = produce._prepare_illustrations(rev, board_plus, manifest_plus, generate=False, provider=cli_provider)
    by_path = {entry.path: entry for entry in rights}
    assert by_path[specs[0][0]].license == "Apache-2.0"
    assert by_path[specs[0][0]].source == "generated:flux2-klein-4b"
    assert by_path[specs_plus[2][0]].source == f"generated:{cli_provider.MODEL_ID}"

    # 4c. Rejecting pending FLUX asset S02 generates 1 CLI candidate for S02 only; S01 stays untouched!
    s35_cand = expanded["assets"][2]["candidates"][0]["path"]
    _write_visual_review_report(rev, {
        "S02": ("reject", None, "Bright clean kitchen desk, flat 2D, no text"),
        "S35": ("select", s35_cand, None),
    })
    after_reject = visual_review.ensure_candidates(rev, board_plus, manifest_plus, provider=cli_provider)
    assert len(cli_calls) == 2
    assert after_reject["assets"][0]["selected"] == s01_choice
    assert sha256_file(rev / specs[0][0]) == s01_sha
    assert after_reject["assets"][2]["selected"] == s35_cand
    assert len(after_reject["assets"][1]["candidates"]) == 1
    assert after_reject["assets"][1]["candidates"][0]["provider"] == "agy_cli"
    assert after_reject["assets"][1]["round"] == 1
    assert _usage(repo) == {"agy_cli": 2}
