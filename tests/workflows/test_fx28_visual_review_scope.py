"""FX.28 (2026-12-17) regression tests for visual_review scope and batching (PYH-006 / PYH-001)."""

from __future__ import annotations

import copy
import re
from datetime import UTC, datetime
from pathlib import Path
from subprocess import CompletedProcess
from typing import Any

import pytest
from PIL import Image

from healthvideo import agents, process
from healthvideo.domain.asset_manifest import AssetManifest
from healthvideo.domain.gate_review import GateKind
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.domain.quality_standards import D4_VISUAL_REVIEW_ROUNDS
from healthvideo.domain.queue import QueueEntry
from healthvideo.domain.storyboard import Storyboard
from healthvideo.storage.files import read_yaml, sha256_file, write_yaml_atomic
from healthvideo.workflows import review_budget, runner, visual_review
from healthvideo.workflows.gate_review import approve_gate
from tests.helpers import create_v2_project_fixture
from tests.test_flux import illustration_record

_PYH006_SLUG = "nghi-phoi-nhiem-hiv-rach-bao-cao-su-dam-kim-tiem-72-gio-vang"
_PYH006_CANDIDATES_REL = Path("projects") / _PYH006_SLUG / "revisions/001/reviews/visual/candidates.yaml"


def _find_pyh006_candidates_source() -> Path | None:
    """Locate PYH-006 rev 001 candidates.yaml read-only in repo or main worktree."""
    repo_root = Path(__file__).resolve().parents[2]
    direct = repo_root / _PYH006_CANDIDATES_REL
    if direct.is_file():
        return direct
    dot_git = repo_root / ".git"
    if dot_git.is_file():
        for line in dot_git.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.lower().startswith("gitdir:"):
                gitdir = Path(line.split(":", 1)[1].strip())
                if not gitdir.is_absolute():
                    gitdir = (repo_root / gitdir).resolve()
                if gitdir.parent.name == "worktrees" and gitdir.parents[1].name == ".git":
                    main_repo = gitdir.parents[2]
                    candidate = main_repo / _PYH006_CANDIDATES_REL
                    if candidate.is_file():
                        return candidate
    return None


def _load_pyh006_candidates_sample() -> dict[str, Any]:
    """Read PYH-006 rev 001 candidates.yaml (read-only), with faithful 68-asset fallback."""
    source = _find_pyh006_candidates_source()
    if source is not None:
        return copy.deepcopy(read_yaml(source))
    # Fallback matches PYH-006 rev 001 (2026-12-17): 68 assets (5 with 3 candidates, 63 with 1;
    # 67 selected + 1 pending).
    assets: list[dict[str, Any]] = []
    for idx in range(68):
        cand_count = 3 if idx < 5 else 1
        cands = [
            {
                "path": f"reviews/visual/asset-{idx:02d}/round-0/candidate-{c + 1}.png",
                "sha256": f"{idx:02x}{c:02x}" * 16,
                "seed": 62000 + idx * 10 + c,
            }
            for c in range(cand_count)
        ]
        assets.append({
            "path": f"assets/illustrations/pyh006-asset-{idx:02d}.png",
            "prompt": f"Flat 2D illustration for PYH-006 asset {idx:02d}",
            "recipe_prompt": f"Flat 2D illustration for PYH-006 asset {idx:02d}",
            "seed": 62000 + idx * 10,
            "width": 1920,
            "height": 1080,
            "round": 0,
            "scenes": [f"S{idx + 1:02d}"],
            "candidates": cands,
            "selected": None if idx == 60 else cands[0]["path"],
            "fallback": None,
        })
    return {
        "recipes_sha256": "a" * 64,
        "review_count": 10,
        "assets": assets,
    }


def _materialize_pyh006_in_revision(
    revision: Path,
    sample: dict[str, Any],
    *,
    contact_sheet_count: int = 4,
    clear_selections: bool = False,
    review_count: int | None = None,
) -> tuple[dict[str, Any], Storyboard]:
    """Copy PYH-006 candidate index into tmp_path revision with valid synthetic files & hashes."""
    data = copy.deepcopy(sample)
    if review_count is not None:
        data["review_count"] = review_count
    data.pop("review_sha256", None)
    data.pop("stale_review_count", None)

    scenes_by_id: dict[str, list[dict[str, str]]] = {}
    for asset_idx, asset in enumerate(data["assets"]):
        if clear_selections:
            asset["selected"] = None
            asset["fallback"] = None
            asset.pop("locked", None)
        for cand_idx, cand in enumerate(asset.get("candidates") or ()):
            cand_file = revision / cand["path"]
            cand_file.parent.mkdir(parents=True, exist_ok=True)
            cand_file.write_bytes(f"fx28-pyh006-a{asset_idx}-c{cand_idx}".encode("ascii"))
            cand["sha256"] = sha256_file(cand_file)
        for scene_id in asset.get("scenes") or ():
            scenes_by_id.setdefault(scene_id, []).append(
                {"path": asset["path"], "role": "whiteboard"}
            )

    sheets: list[dict[str, str]] = []
    for sheet_idx in range(1, contact_sheet_count + 1):
        sheet_rel = f"reviews/visual/contact-sheet-{sheet_idx:03d}.jpg"
        sheet_file = revision / sheet_rel
        sheet_file.parent.mkdir(parents=True, exist_ok=True)
        sheet_file.write_bytes(f"fx28-contact-sheet-{sheet_idx}".encode("ascii"))
        sheets.append({"path": sheet_rel, "sha256": sha256_file(sheet_file)})
    data["contact_sheet"] = sheets[0]
    data["contact_sheets"] = sheets

    write_yaml_atomic(revision / visual_review.CANDIDATES, data)

    board = Storyboard.model_validate({
        "title": "Nghi phơi nhiễm HIV 72 giờ vàng",
        "scenes": [
            {
                "id": scene_id,
                "start_frame": idx * 90,
                "duration_frames": 90,
                "narration": f"Lời thoại cảnh {scene_id} về dự phòng sau phơi nhiễm.",
                "visual": "whiteboard",
                "on_screen_text": scene_id,
                "visual_assets": visual_assets,
            }
            for idx, (scene_id, visual_assets) in enumerate(scenes_by_id.items())
        ],
    })
    return data, board


def _make_approved_project(tmp_path: Path, *, r5: bool = True) -> tuple[Path, Path, QueueEntry]:
    project = create_v2_project_fixture(
        tmp_path / "projects",
        state=WorkflowState.AWAITING_MEDICAL_REVIEW,
    )
    approve_gate(project, GateKind.MEDICAL, reviewer="Fixture", now=datetime.now(UTC))
    revision = project / "revisions/001"
    if r5:
        write_yaml_atomic(
            revision / "workflow/standards.yaml",
            {"quality_profile": "r5_v1", "quality_standard": {"profile": "r5_v1"}},
        )
    entry = QueueEntry(
        slug=project.name,
        title="Nghi phơi nhiễm HIV: 72 giờ vàng uống PEP",
        question="Thời gian tối đa để dùng PEP là bao lâu?",
        added="2026-12-17",
    )
    return project, revision, entry


def _make_runner_deps(project: Path, *, invoke) -> runner.RunDeps:
    return runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda _: WorkflowState.MEDICALLY_APPROVED,
        reject_note=lambda _: None,
        invoke=invoke,
        python_steps={"produce": lambda _: None},
        changed_code_paths=lambda _: [],
        shorts_plan_ready=lambda _: True,
        posts_ready=lambda _: True,
    )


def _generate_png(prompt: str, *, out: Path, width: int, height: int, seed: int) -> Path:
    del prompt
    out.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (width, height), (seed % 255, 24, 48)).save(out)
    return out


def _extract_inspection_section(prompt: str) -> str:
    marker = "## Danh sách ảnh cần mở ở lượt này"
    start = prompt.index(marker)
    rest = prompt[start + len(marker):]
    next_h2 = re.search(r"(?m)^## ", rest)
    return prompt[start : start + len(marker) + next_h2.start()] if next_h2 else prompt[start:]


# FX.28 (2026-12-17, PYH-006 / PYH-001): prompt chỉ liệt kê ảnh của asset còn chờ + contact sheet,
# không liệt kê ảnh ứng viên của asset đã chọn, và ghi header "Ảnh cần mở: N" ở đầu prompt agy.
def test_visual_review_prompt_lists_only_pending_and_contact_sheets_from_pyh006(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    sample = _load_pyh006_candidates_sample()
    project, revision, entry = _make_approved_project(tmp_path)
    data, _ = _materialize_pyh006_in_revision(revision, sample, contact_sheet_count=4)

    pending_assets = [a for a in data["assets"] if not a.get("selected") and not a.get("fallback")]
    selected_assets = [a for a in data["assets"] if a.get("selected")]
    assert len(data["assets"]) == 68
    assert len(pending_assets) >= 1
    assert len(selected_assets) >= 1

    deps = _make_runner_deps(project, invoke=lambda *a, **kw: pytest.fail("not invoked"))
    prompt = runner._build_step_prompt(tmp_path, deps, entry, project, "visual_review")

    expected_required = visual_review.required_inspection_paths(revision, data)
    expected_pending_cands = {c["path"] for a in pending_assets for c in a["candidates"]}
    expected_selected_cands = {c["path"] for a in selected_assets for c in a["candidates"]}
    expected_sheets = {s["path"] for s in data["contact_sheets"]}
    assert expected_required == expected_pending_cands | expected_sheets

    lines = prompt.splitlines()
    assert lines[0] == f"Ảnh cần mở: {len(expected_required)}"
    assert lines[1] == "Số lô: 1/1"
    assert "## Danh sách ảnh cần mở ở lượt này" in prompt
    assert prompt.rindex("## Quy tắc cứng") > prompt.rindex("## Danh sách ảnh cần mở ở lượt này")

    scope_section = _extract_inspection_section(prompt)
    for rel in expected_pending_cands | expected_sheets:
        assert rel in scope_section
    for rel in expected_selected_cands:
        assert rel not in scope_section
    # Outside the single YAML schema example line in visual_review.md, no selected path appears anywhere.
    yaml_example = "reviews/visual/asset-00/round-0/candidate-2.png"
    for rel in expected_selected_cands - {yaml_example}:
        assert rel not in prompt

    # Template line 9 matches scoped inspection without contradicting line 36.
    repo_root = Path(__file__).resolve().parents[2]
    template_text = (repo_root / "src/healthvideo/prompts/visual_review.md").read_text(encoding="utf-8")
    assert len(template_text.splitlines()) <= 60
    assert "TỪNG candidate" not in template_text
    assert "không mở ảnh của asset đã chọn" in template_text

    # When agy writes the long prompt file into topics/logs, the count header is at line 1.
    monkeypatch.setattr(process.shutil, "which", lambda _cmd: "C:/tools/agy.exe")
    log_dir = tmp_path / "topics/logs" / entry.slug
    agents.invoke(
        agents.AGY,
        prompt,
        cwd=tmp_path,
        log_dir=log_dir,
        runner=lambda _argv, **_kw: CompletedProcess(["agy"], 0, stdout="ok", stderr=""),
    )
    (prompt_file,) = log_dir.glob("*-agy-prompt.md")
    prompt_file_lines = prompt_file.read_text(encoding="utf-8").splitlines()
    assert prompt_file_lines[0] == f"Ảnh cần mở: {len(expected_required)}"
    assert prompt_file_lines[1] == "Số lô: 1/1"


# FX.28 (2026-12-17, PYH-006 / PYH-001): required_inspection_paths khớp tuyệt đối với yêu cầu của
# _consume_report ở cả chế độ thường (bỏ qua selected/fallback) lẫn nhánh stale_review_count.
def test_required_inspection_paths_matches_consume_report_normal_and_stale(tmp_path: Path) -> None:
    asset_selected = {**illustration_record(), "path": "assets/illustrations/s01-selected.png"}
    asset_fallback = {**illustration_record(), "path": "assets/illustrations/s02-fallback.png"}
    asset_pending = {**illustration_record(), "path": "assets/illustrations/s03-pending.png"}
    board = Storyboard.model_validate({
        "title": "Gout",
        "scenes": [
            {
                "id": "S01", "start_frame": 0, "duration_frames": 90,
                "narration": "Cảnh 1 đã chọn.", "visual": "whiteboard", "on_screen_text": "S01",
                "visual_assets": [{"path": asset_selected["path"], "role": "whiteboard"}],
            },
            {
                "id": "S02", "start_frame": 90, "duration_frames": 90,
                "narration": "Cảnh 2 dùng fallback.", "visual": "whiteboard", "on_screen_text": "S02",
                "visual_assets": [{"path": asset_fallback["path"], "role": "whiteboard"}],
            },
            {
                "id": "S03", "start_frame": 180, "duration_frames": 90,
                "narration": "Cảnh 3 còn chờ.", "visual": "whiteboard", "on_screen_text": "S03",
                "visual_assets": [{"path": asset_pending["path"], "role": "whiteboard"}],
            },
        ],
    })
    manifest = AssetManifest.model_validate({"assets": [asset_selected, asset_fallback, asset_pending]})
    data = visual_review.ensure_candidates(tmp_path, board, manifest, generate=_generate_png)

    # Mark S01 selected, S02 fallback (at exhausted round), S03 pending.
    data["assets"][0]["selected"] = data["assets"][0]["candidates"][0]["path"]
    data["assets"][1]["round"] = visual_review.MAX_REGENERATIONS
    data["assets"][1]["fallback"] = "joint_fluid_urate_to_inflammation"
    sheets = []
    for idx in (1, 2):
        rel = f"reviews/visual/contact-sheet-{idx:03d}.jpg"
        sheet_path = tmp_path / rel
        sheet_path.write_bytes(f"sheet-{idx}".encode("ascii"))
        sheets.append({"path": rel, "sha256": sha256_file(sheet_path)})
    data["contact_sheet"] = sheets[0]
    data["contact_sheets"] = sheets
    write_yaml_atomic(tmp_path / visual_review.CANDIDATES, data)

    normal_required = visual_review.required_inspection_paths(tmp_path, data)
    pending_cands = {c["path"] for c in data["assets"][2]["candidates"]}
    selected_cands = {c["path"] for c in data["assets"][0]["candidates"]}
    fallback_cands = {c["path"] for c in data["assets"][1]["candidates"]}
    sheet_paths = {s["path"] for s in sheets}
    assert normal_required == pending_cands | sheet_paths
    assert normal_required.isdisjoint(selected_cands)
    assert normal_required.isdisjoint(fallback_cands)

    index_sha = sha256_file(tmp_path / visual_review.CANDIDATES)
    pending_row = {
        "scene": "S03",
        "decision": "select",
        "selected": data["assets"][2]["candidates"][0]["path"],
        "reason": "Hình S03 rõ chủ thể và đúng lời đọc.",
        "layout_issues": [],
    }
    # Missing any single required image must fail _consume_report.
    for omitted in sorted(normal_required):
        write_yaml_atomic(tmp_path / visual_review.REPORT, {
            "candidate_index_sha256": index_sha,
            "inspected_images": sorted(normal_required - {omitted}),
            "scenes": [pending_row],
        })
        with pytest.raises(ValueError, match="inspect all candidates"):
            visual_review._consume_report(tmp_path, copy.deepcopy(data), board)

    # Exact normal_required (without selected/fallback candidates) passes _consume_report.
    write_yaml_atomic(tmp_path / visual_review.REPORT, {
        "candidate_index_sha256": index_sha,
        "inspected_images": sorted(normal_required),
        "scenes": [pending_row],
    })
    consumed_data = copy.deepcopy(data)
    assert visual_review._consume_report(tmp_path, consumed_data, board) is False
    assert consumed_data["assets"][2]["selected"] == pending_row["selected"]

    # Stale review branch: stale_review_count requires ALL assets (including selected & fallback).
    stale_data = copy.deepcopy(data)
    stale_data["stale_review_count"] = 1
    write_yaml_atomic(tmp_path / visual_review.CANDIDATES, stale_data)
    stale_index_sha = sha256_file(tmp_path / visual_review.CANDIDATES)

    stale_required = visual_review.required_inspection_paths(tmp_path, stale_data)
    assert stale_required == selected_cands | fallback_cands | pending_cands | sheet_paths

    all_scene_rows = [
        {
            "scene": "S01",
            "decision": "select",
            "selected": stale_data["assets"][0]["selected"],
            "reason": "Đối chiếu S01 giữ nguyên hình đã chọn.",
            "layout_issues": [],
        },
        {
            "scene": "S02",
            "decision": "reject",
            "selected": None,
            "reason": "Đối chiếu S02 giữ nguyên fallback.",
            "layout_issues": [],
        },
        pending_row,
    ]
    # Omitting an already-selected asset's candidate fails under stale_review_count.
    write_yaml_atomic(tmp_path / visual_review.REPORT, {
        "candidate_index_sha256": stale_index_sha,
        "inspected_images": sorted(normal_required),
        "scenes": all_scene_rows,
    })
    with pytest.raises(ValueError, match="inspect all candidates"):
        visual_review._consume_report(tmp_path, copy.deepcopy(stale_data), board)

    # Providing exact stale_required passes _consume_report.
    write_yaml_atomic(tmp_path / visual_review.REPORT, {
        "candidate_index_sha256": stale_index_sha,
        "inspected_images": sorted(stale_required),
        "scenes": all_scene_rows,
    })
    assert visual_review._consume_report(tmp_path, stale_data, board) is False
    assert "stale_review_count" not in stale_data


# FX.28 (2026-12-17, PYH-006 / PYH-001): 68 asset chờ vượt VISUAL_REVIEW_MAX_IMAGES_PER_CALL (40)
# được chia lô tuần tự trong cùng một vòng chấm, gộp thành 1 báo cáo qua _consume_report và
# ledger review_budget chỉ tăng đúng 1.
def test_batched_68_pending_assets_merges_and_consumes_as_single_round(tmp_path: Path) -> None:
    assert visual_review.VISUAL_REVIEW_MAX_IMAGES_PER_CALL == 40
    assert D4_VISUAL_REVIEW_ROUNDS == 3
    assert review_budget.MAX_AUTO_ROUNDS_PER_ISSUE == 2
    assert review_budget.MAX_AUTO_ROUNDS_PER_REVISION == 6
    assert agents.STEP_TIMEOUTS["visual_review"] == 900

    sample = _load_pyh006_candidates_sample()
    project, revision, entry = _make_approved_project(tmp_path, r5=True)
    data, board = _materialize_pyh006_in_revision(
        revision, sample, contact_sheet_count=4, clear_selections=True, review_count=0,
    )
    assert len(data["assets"]) == 68

    batches = visual_review.plan_inspection_batches(revision, data)
    # 78 candidates (5 assets * 3 + 63 assets * 1) + 4 sheets = 82 images -> 3 batches (40, 40, 10).
    assert len(batches) >= 2
    assert all(b.image_count <= visual_review.VISUAL_REVIEW_MAX_IMAGES_PER_CALL for b in batches)
    assert sum(len(b.assets) for b in batches) == 68
    assert set().union(*(b.image_paths for b in batches)) == visual_review.required_inspection_paths(
        revision, data,
    )
    assert len({a["path"] for b in batches for a in b.assets}) == 68

    # Also verify PYH-006 historical worst case (146 candidates across 68 assets + 4 sheets = 150).
    heavy_data = copy.deepcopy(data)
    for idx, asset in enumerate(heavy_data["assets"]):
        need = 3 if idx < 10 else 2  # 10*3 + 58*2 = 146 candidates
        asset["candidates"] = [
            {"path": f"reviews/visual/heavy-{idx:02d}/round-0/candidate-{c + 1}.png", "sha256": "b" * 64}
            for c in range(need)
        ]
    heavy_batches = visual_review.plan_inspection_batches(revision, heavy_data)
    assert sum(len(a["candidates"]) for a in heavy_data["assets"]) == 146
    assert len(heavy_batches) == 5
    assert all(b.image_count <= 40 for b in heavy_batches)
    assert sum(len(b.assets) for b in heavy_batches) == 68

    index_sha = sha256_file(revision / visual_review.CANDIDATES)
    assets_by_path = {a["path"]: a for a in data["assets"]}
    reject_asset_path = data["assets"][-1]["path"]
    recorded_prompts: list[str] = []

    def fake_invoke(slots, prompt, *, log_dir, step, **_kwargs):
        assert step == "visual_review"
        recorded_prompts.append(prompt)
        first_line, second_line = prompt.splitlines()[:2]
        m_img = re.fullmatch(r"Ảnh cần mở: (\d+)", first_line)
        m_batch = re.match(r"Số lô: (\d+)/(\d+)", second_line)
        assert m_img is not None and m_batch is not None
        announced_count = int(m_img.group(1))
        batch_idx = int(m_batch.group(1))
        batch_total = int(m_batch.group(2))
        assert batch_total == len(batches)
        expected_batch = batches[batch_idx - 1]
        assert announced_count == expected_batch.image_count <= 40

        # Prompt scope section must list ONLY this batch's candidates + contact sheets.
        scope_section = _extract_inspection_section(prompt)
        for rel in expected_batch.image_paths:
            assert rel in scope_section
        other_cands = {
            rel
            for other in batches
            if other.index != batch_idx
            for rel in other.candidate_paths
        }
        for rel in other_cands:
            assert rel not in scope_section

        # Write ONLY this batch's decisions to reviews/visual-review.yaml.
        batch_scenes = []
        for asset in expected_batch.assets:
            path = asset["path"]
            real_asset = assets_by_path[path]
            for scene_id in real_asset["scenes"]:
                if path == reject_asset_path:
                    batch_scenes.append({
                        "scene": scene_id,
                        "decision": "reject",
                        "selected": None,
                        "reason": "Ứng viên chưa khớp lời thoại, cần vẽ lại gọn hơn.",
                        "layout_issues": ["chủ thể quá nhỏ"],
                        "new_prompt": "Clean flat 2D desk notebook and teal pen on off-white background, no text",
                    })
                else:
                    batch_scenes.append({
                        "scene": scene_id,
                        "decision": "select",
                        "selected": real_asset["candidates"][0]["path"],
                        "reason": f"Hình {scene_id} đúng nội dung lời đọc và bảng màu PYH.",
                        "layout_issues": [],
                    })
        write_yaml_atomic(revision / visual_review.REPORT, {
            "candidate_index_sha256": index_sha,
            "inspected_images": list(expected_batch.image_paths),
            "scenes": batch_scenes,
        })
        log_dir.mkdir(parents=True, exist_ok=True)
        log_file = log_dir / f"batch-{batch_idx}.log"
        log_file.write_text(f"batch {batch_idx} ok\n", encoding="utf-8")
        return agents.AgentResult(slots[0].cli, True, False, log_file)

    deps = _make_runner_deps(project, invoke=fake_invoke)
    report = runner.RunReport()
    outcome, _, _, meta = runner._run_agent_invocation(
        tmp_path,
        deps,
        entry,
        project,
        report,
        step="visual_review",
        brief_context="",
        log_dir=tmp_path / "topics/logs" / entry.slug,
    )

    assert outcome == "ok"
    assert len(recorded_prompts) == len(batches)
    assert meta is not None and meta.get("review_event_id")

    # Budget reserved ONCE for the whole round, bound to the merged report SHA-256.
    before_consume = review_budget.review_budget_status(revision, "visual")
    assert len(before_consume["events"]) == 1
    assert before_consume["used"] == 0
    assert before_consume["events"][0]["report_sha256"] == sha256_file(revision / visual_review.REPORT)

    merged = read_yaml(revision / visual_review.REPORT)
    assert merged["candidate_index_sha256"] == index_sha
    assert set(merged["inspected_images"]) == visual_review.required_inspection_paths(revision, data)
    assert len(merged["scenes"]) == 68

    # Consume the merged report as a SINGLE round -> review_count += 1 and budget used += 1.
    has_rejections = visual_review._consume_report(revision, data, board)
    assert has_rejections is True
    assert data["review_count"] == 1
    assert (revision / "reviews/visual/review-00.yaml").is_file()
    assert not (revision / "reviews/visual/review-01.yaml").exists()

    after_consume = review_budget.review_budget_status(revision, "visual")
    assert len(after_consume["events"]) == 1
    assert after_consume["used"] == 1
    assert after_consume["limit"] == D4_VISUAL_REVIEW_ROUNDS == 3


# FX.28 (2026-12-17, PYH-006): lỗi giữa lô hoặc dừng sớm vì blocking_safety vẫn bảo toàn
# báo cáo cũ và không tính oan ngân sách review_budget.
def test_batched_visual_review_failure_and_safety_stop(tmp_path: Path) -> None:
    sample = _load_pyh006_candidates_sample()
    project, revision, entry = _make_approved_project(tmp_path, r5=True)
    data, _ = _materialize_pyh006_in_revision(
        revision, sample, contact_sheet_count=4, clear_selections=True, review_count=0,
    )
    batches = visual_review.plan_inspection_batches(revision, data)
    assert len(batches) >= 2
    index_sha = sha256_file(revision / visual_review.CANDIDATES)

    # Case 1: Batch 2 fails -> no partial report lingers, budget used remains 0.
    prior_report = revision / visual_review.REPORT
    prior_payload = {"summary": "prior-round-report"}
    write_yaml_atomic(prior_report, prior_payload)
    prior_bytes = prior_report.read_bytes()

    call_count = 0

    def fail_on_batch_two(slots, prompt, *, log_dir, **_kwargs):
        nonlocal call_count
        call_count += 1
        batch = batches[call_count - 1]
        log_dir.mkdir(parents=True, exist_ok=True)
        log_file = log_dir / f"fail-batch-{call_count}.log"
        if call_count == 2:
            log_file.write_text("TimeoutExpired: timed out after 900s\n", encoding="utf-8")
            return agents.AgentResult(slots[0].cli, False, False, log_file, failure_kind="transient", timed_out=True)
        write_yaml_atomic(prior_report, {
            "candidate_index_sha256": index_sha,
            "inspected_images": list(batch.image_paths),
            "scenes": [
                {
                    "scene": scene_id,
                    "decision": "select",
                    "selected": asset["candidates"][0]["path"],
                    "reason": "Đạt yêu cầu.",
                    "layout_issues": [],
                }
                for asset in batch.assets
                for scene_id in asset["scenes"]
            ],
        })
        log_file.write_text("batch 1 ok\n", encoding="utf-8")
        return agents.AgentResult(slots[0].cli, True, False, log_file)

    deps_fail = _make_runner_deps(project, invoke=fail_on_batch_two)
    outcome_fail, *_ = runner._run_agent_invocation(
        tmp_path,
        deps_fail,
        entry,
        project,
        runner.RunReport(),
        step="visual_review",
        brief_context="",
        log_dir=tmp_path / "topics/logs" / entry.slug,
        mark_blocked_on_failure=False,
    )
    assert outcome_fail == "blocked"
    assert call_count == 2
    assert prior_report.read_bytes() == prior_bytes
    budget_after_fail = review_budget.review_budget_status(revision, "visual")
    assert budget_after_fail["used"] == 0
    assert budget_after_fail["events"][0]["evidence"]["outcome"] == "failed"

    # Case 2: Batch 1 flags blocking_safety -> stops early without calling batch 2,
    # and _consume_report raises visual_review.editorial_stop.
    safety_project, safety_rev, safety_entry = _make_approved_project(tmp_path / "safety_case", r5=True)
    safety_data, safety_board = _materialize_pyh006_in_revision(
        safety_rev, sample, contact_sheet_count=4, clear_selections=True, review_count=0,
    )
    safety_batches = visual_review.plan_inspection_batches(safety_rev, safety_data)
    safety_sha = sha256_file(safety_rev / visual_review.CANDIDATES)
    safety_calls = 0

    def safety_on_batch_one(slots, _prompt, *, log_dir, **_kwargs):
        nonlocal safety_calls
        safety_calls += 1
        first_scene = safety_batches[0].assets[0]["scenes"][0]
        write_yaml_atomic(safety_rev / visual_review.REPORT, {
            "candidate_index_sha256": safety_sha,
            "inspected_images": list(safety_batches[0].contact_sheet_paths),
            "scenes": [{
                "scene": first_scene,
                "decision": "reject",
                "selected": None,
                "blocking_safety": True,
                "reason": "Phát hiện lỗi an toàn y khoa nghiêm trọng trên contact sheet.",
                "layout_issues": [],
            }],
        })
        log_dir.mkdir(parents=True, exist_ok=True)
        log_file = log_dir / "safety-batch-1.log"
        log_file.write_text("safety stop\n", encoding="utf-8")
        return agents.AgentResult(slots[0].cli, True, False, log_file)

    deps_safety = _make_runner_deps(safety_project, invoke=safety_on_batch_one)
    outcome_safety, *_ = runner._run_agent_invocation(
        tmp_path / "safety_case",
        deps_safety,
        safety_entry,
        safety_project,
        runner.RunReport(),
        step="visual_review",
        brief_context="",
        log_dir=tmp_path / "safety_case/topics/logs" / safety_entry.slug,
    )
    assert outcome_safety == "ok"
    assert safety_calls == 1
    with pytest.raises(Exception, match="blocking_safety"):
        visual_review._consume_report(safety_rev, safety_data, safety_board)

    # Case 3: Quota exhaustion on batch 2 unwinds reservation and leaves no partial report.
    quota_project, quota_rev, quota_entry = _make_approved_project(tmp_path / "quota_case", r5=True)
    quota_data, _ = _materialize_pyh006_in_revision(
        quota_rev, sample, contact_sheet_count=4, clear_selections=True, review_count=0,
    )
    quota_batches = visual_review.plan_inspection_batches(quota_rev, quota_data)
    quota_sha = sha256_file(quota_rev / visual_review.CANDIDATES)
    quota_calls = 0

    def quota_on_batch_two(slots, _prompt, *, log_dir, **_kwargs):
        nonlocal quota_calls
        quota_calls += 1
        batch = quota_batches[quota_calls - 1]
        log_dir.mkdir(parents=True, exist_ok=True)
        log_file = log_dir / f"quota-batch-{quota_calls}.log"
        if quota_calls == 2:
            log_file.write_text("429 quota exceeded\n", encoding="utf-8")
            return agents.AgentResult(slots[0].cli, False, True, log_file, failure_kind="quota")
        write_yaml_atomic(quota_rev / visual_review.REPORT, {
            "candidate_index_sha256": quota_sha,
            "inspected_images": list(batch.image_paths),
            "scenes": [
                {
                    "scene": scene_id,
                    "decision": "select",
                    "selected": asset["candidates"][0]["path"],
                    "reason": "Đạt yêu cầu.",
                    "layout_issues": [],
                }
                for asset in batch.assets
                for scene_id in asset["scenes"]
            ],
        })
        log_file.write_text("batch 1 ok\n", encoding="utf-8")
        return agents.AgentResult(slots[0].cli, True, False, log_file)

    deps_quota = _make_runner_deps(quota_project, invoke=quota_on_batch_two)
    outcome_quota, *_ = runner._run_agent_invocation(
        tmp_path / "quota_case",
        deps_quota,
        quota_entry,
        quota_project,
        runner.RunReport(),
        step="visual_review",
        brief_context="",
        log_dir=tmp_path / "quota_case/topics/logs" / quota_entry.slug,
    )
    assert outcome_quota == "waiting_model"
    assert quota_calls == 2
    assert not (quota_rev / visual_review.REPORT).exists()
    quota_budget = review_budget.review_budget_status(quota_rev, "visual")
    assert quota_budget["used"] == 0
    assert quota_budget["events"] == []


# FX.28 (2026-12-17, PYH-006 / PYH-001): nhánh stale_review_count trên 68 asset cũng chia lô
# theo ngưỡng 40, giữ asset dùng chung nhiều cảnh trong cùng một lô và gộp đúng cảnh nhiều ảnh.
def test_batched_stale_review_and_multi_asset_scenes(tmp_path: Path) -> None:
    sample = _load_pyh006_candidates_sample()
    project, revision, entry = _make_approved_project(tmp_path, r5=True)
    data, board = _materialize_pyh006_in_revision(
        revision, sample, contact_sheet_count=4, clear_selections=False, review_count=1,
    )
    # Force stale_review_count=1: all 68 assets (including 67 already selected) must be re-inspected.
    data["stale_review_count"] = 1
    write_yaml_atomic(revision / visual_review.CANDIDATES, data)

    stale_batches = visual_review.plan_inspection_batches(revision, data)
    assert len(stale_batches) >= 2
    assert sum(len(b.assets) for b in stale_batches) == 68
    assert all(b.image_count <= visual_review.VISUAL_REVIEW_MAX_IMAGES_PER_CALL for b in stale_batches)

    index_sha = sha256_file(revision / visual_review.CANDIDATES)
    seen_batch_indices: list[int] = []

    def invoke_stale(slots, prompt, *, log_dir, **_kwargs):
        m_batch = re.match(r"Số lô: (\d+)/(\d+)", prompt.splitlines()[1])
        assert m_batch is not None
        idx = int(m_batch.group(1))
        seen_batch_indices.append(idx)
        batch = stale_batches[idx - 1]
        assert "Báo cáo cũ lệch chỉ mục" in prompt
        # Selections JSON in stale prompt is scoped to this batch's assets.
        for asset in batch.assets:
            assert asset["path"] in prompt
        other_asset_paths = {
            a["path"]
            for other in stale_batches
            if other.index != idx
            for a in other.assets
        }
        scope_section = _extract_inspection_section(prompt)
        for other_path in other_asset_paths:
            assert other_path not in scope_section

        rows = []
        for asset in batch.assets:
            sel = asset.get("selected") or asset["candidates"][0]["path"]
            for scene_id in asset["scenes"]:
                rows.append({
                    "scene": scene_id,
                    "decision": "select",
                    "selected": sel,
                    "reason": f"Đối chiếu {scene_id} khớp ảnh trong chỉ mục hiện tại.",
                    "layout_issues": [],
                })
        write_yaml_atomic(revision / visual_review.REPORT, {
            "candidate_index_sha256": index_sha,
            "inspected_images": list(batch.image_paths),
            "scenes": rows,
        })
        log_dir.mkdir(parents=True, exist_ok=True)
        log_file = log_dir / f"stale-batch-{idx}.log"
        log_file.write_text("ok\n", encoding="utf-8")
        return agents.AgentResult(slots[0].cli, True, False, log_file)

    deps = _make_runner_deps(project, invoke=invoke_stale)
    outcome, *_ = runner._run_agent_invocation(
        tmp_path,
        deps,
        entry,
        project,
        runner.RunReport(),
        step="visual_review",
        brief_context="",
        log_dir=tmp_path / "topics/logs" / entry.slug,
    )
    assert outcome == "ok"
    assert seen_batch_indices == list(range(1, len(stale_batches) + 1))
    assert visual_review._consume_report(revision, data, board) is False
    assert "stale_review_count" not in data
    assert data["review_count"] == 2
    assert len(review_budget.review_budget_status(revision, "visual")["events"]) == 1

    # Shared asset across scenes stays in one batch; multi-asset scene merges cleanly via asset_path.
    multi_root = tmp_path / "multi"
    multi_data = {
        "assets": [
            {
                "path": "assets/illustrations/s01-a.png",
                "scenes": ["S01"],
                "round": 0,
                "candidates": [{"path": "reviews/visual/a0/c1.png", "sha256": "1" * 64}],
                "selected": None,
                "fallback": None,
            },
            {
                "path": "assets/illustrations/shared.png",
                "scenes": ["S02", "S03"],
                "round": 0,
                "candidates": [
                    {"path": "reviews/visual/a1/c1.png", "sha256": "2" * 64},
                    {"path": "reviews/visual/a1/c2.png", "sha256": "3" * 64},
                ],
                "selected": None,
                "fallback": None,
            },
            {
                "path": "assets/illustrations/s01-b.png",
                "scenes": ["S01"],
                "round": 0,
                "candidates": [{"path": "reviews/visual/a2/c1.png", "sha256": "4" * 64}],
                "selected": None,
                "fallback": None,
            },
        ],
        "contact_sheet": {"path": "reviews/visual/contact-sheet-001.jpg", "sha256": "9" * 64},
    }
    multi_batches = visual_review.plan_inspection_batches(multi_root, multi_data, max_images=3)
    assert len(multi_batches) == 3
    # Shared asset (S02, S03) never splits across batches.
    shared_batches = [b for b in multi_batches if "assets/illustrations/shared.png" in b.asset_paths]
    assert len(shared_batches) == 1
    assert shared_batches[0].assets[0]["scenes"] == ["S02", "S03"]

    merged_multi = visual_review.merge_batch_reports(
        multi_root,
        multi_data,
        multi_batches,
        [
            {
                "candidate_index_sha256": "c" * 64,
                "inspected_images": list(multi_batches[0].image_paths),
                "scenes": [{
                    "scene": "S01",
                    "asset_path": "assets/illustrations/s01-a.png",
                    "decision": "select",
                    "selected": "reviews/visual/a0/c1.png",
                    "reason": "Shot 1 đạt.",
                    "layout_issues": [],
                }],
            },
            {
                "candidate_index_sha256": "c" * 64,
                "inspected_images": list(multi_batches[1].image_paths),
                "scenes": [
                    {
                        "scene": "S02",
                        "decision": "select",
                        "selected": "reviews/visual/a1/c2.png",
                        "reason": "Ảnh chung đạt.",
                        "layout_issues": [],
                    },
                    {
                        "scene": "S03",
                        "decision": "select",
                        "selected": "reviews/visual/a1/c2.png",
                        "reason": "Ảnh chung đạt.",
                        "layout_issues": [],
                    },
                ],
            },
            {
                "candidate_index_sha256": "c" * 64,
                "inspected_images": list(multi_batches[2].image_paths),
                "scenes": [{
                    "scene": "S01",
                    "asset_path": "assets/illustrations/s01-b.png",
                    "decision": "select",
                    "selected": "reviews/visual/a2/c1.png",
                    "reason": "Shot 2 đạt.",
                    "layout_issues": [],
                }],
            },
        ],
        expected_index_sha="c" * 64,
    )
    assert len(merged_multi["scenes"]) == 4
    assert set(merged_multi["inspected_images"]) == visual_review.required_inspection_paths(
        multi_root, multi_data,
    )
