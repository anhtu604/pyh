"""Unit tests for FIX.LIVE9: console hiding, storyboard scene unlocking, and visual replacement routing."""

from __future__ import annotations

import sys
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path

import pytest
from PIL import Image

from healthvideo.agents import AgentResult
from healthvideo.domain.hook_outro import OUTRO_TEXT
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.domain.queue import QueueEntry
from healthvideo.domain.storyboard import (
    Storyboard,
    StoryboardSceneError,
    validate_anatomy_subjects,
    validate_style_a_mascot_poses,
)
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.workflows import (
    app_update,
    decision,
    factory,
    holds,
    incidents,
    production_retry,
    repair_service,
    runner,
    storyboard_design,
    storyboard_parts,
    telegram_bot,
    visual_review,
)
from tests.helpers import create_v2_project_fixture


def test_repair_service_main_installs_hide_child_consoles_without_spawning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(repair_service, "hide_child_consoles", lambda **_: calls.append("repair_main"))
    monkeypatch.setattr(sys, "argv", ["repair_service", "--root", str(tmp_path)])

    @contextmanager
    def already_running(_path: Path):
        raise factory.FactoryAlreadyRunning("fixture lock")
        yield

    monkeypatch.setattr(factory, "FactoryLock", already_running)
    repair_service.main()
    assert calls == ["repair_main"]


def test_background_python_entrypoints_install_hide_child_consoles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    monkeypatch.setattr(repair_service, "hide_child_consoles", lambda **_: calls.append("repair_ensure"))
    monkeypatch.setattr(factory, "running_pid", lambda _root: 4242)
    assert repair_service.ensure_background(tmp_path) == 4242

    monkeypatch.setattr(app_update, "hide_child_consoles", lambda **_: calls.append("app_update_main"))
    monkeypatch.setattr(app_update, "run_update_job", lambda _job: True)
    assert app_update.main(["--job", str(tmp_path / "job.json")]) == 0

    monkeypatch.setattr(factory, "hide_child_consoles", lambda **_: calls.append("factory_start"))
    monkeypatch.setattr(factory, "running_pid", lambda _root: 5151)
    monkeypatch.setattr("healthvideo.omniroute.ensure_ready", lambda _root: None)
    assert factory.start_background(tmp_path) == 5151

    monkeypatch.setattr(telegram_bot, "hide_child_consoles", lambda **_: calls.append("telegram_start"))
    monkeypatch.setattr(telegram_bot, "_ensure_env_loaded", lambda _root: None)
    monkeypatch.setattr("healthvideo.workflows.telegram.configured", lambda: True)
    monkeypatch.setattr(telegram_bot, "running_pid", lambda _root: 6161)
    assert telegram_bot.start_background(tmp_path) == 6161

    assert calls == ["repair_ensure", "app_update_main", "factory_start", "telegram_start"]


def test_storyboard_style_validators_localize_offending_scenes(tmp_path: Path) -> None:
    # 1. validate_style_a_mascot_poses: single scene vs multi-scene
    board_single = Storyboard.model_validate({
        "title": "Test",
        "format_profile": "youtube_long",
        "scenes": [
            {
                "id": "S01", "start_frame": 0, "duration_frames": 90,
                "narration": "Câu mở đầu.", "chapter_id": "CH01",
                "visual": "whiteboard", "on_screen_text": "Mở đầu",
                "mascot_pose": "welcome",
            },
            {
                "id": "S02", "start_frame": 90, "duration_frames": 90,
                "narration": "Đầu chương hai chưa có mascot.", "chapter_id": "CH02",
                "visual": "whiteboard", "on_screen_text": "Chương 2",
            },
            {
                "id": "S03", "start_frame": 180, "duration_frames": 90,
                "narration": OUTRO_TEXT, "chapter_id": "CH02",
                "visual": "brand_outro", "mascot_pose": "thumbs_up",
            },
        ],
    })
    with pytest.raises(StoryboardSceneError) as exc_single:
        validate_style_a_mascot_poses(board_single)
    assert exc_single.value.scenes == ("S02",)
    assert exc_single.value.field == "mascot_pose"
    inc_single = storyboard_design._localized_storyboard_failure(
        "001", "storyboard/storyboard.yaml", exc_single.value, scene_ids={"S01", "S02", "S03"},
    )
    assert inc_single.target.scene == "S02"
    assert inc_single.target.field == "mascot_pose"
    assert inc_single.details == {"findings": [{"scenes": ["S02"], "message": str(exc_single.value)}]}

    board_multi = board_single.model_copy(update={
        "scenes": (
            board_single.scenes[0].model_copy(update={"mascot_pose": None}),
            board_single.scenes[1],
            board_single.scenes[2],
        )
    })
    with pytest.raises(StoryboardSceneError) as exc_multi:
        validate_style_a_mascot_poses(board_multi)
    assert exc_multi.value.scenes == ("S01", "S02")
    inc_multi = storyboard_design._localized_storyboard_failure(
        "001", "storyboard/storyboard.yaml", exc_multi.value, scene_ids={"S01", "S02", "S03"},
    )
    assert inc_multi.target.scene is None
    assert inc_multi.details == {"findings": [{"scenes": ["S01", "S02"], "message": str(exc_multi.value)}]}
    assert storyboard_parts.incident_scenes(inc_multi) == ["S01", "S02"]

    # 2. validate_visual_style (disallowed visual & short visual_takeaway)
    raw_bad_style = {
        "title": "Style check",
        "visual_style": "whiteboard",
        "scenes": [
            {
                "id": "S01", "start_frame": 0, "duration_frames": 90,
                "narration": "Câu một.", "visual": "whiteboard", "on_screen_text": "Một",
            },
            {
                "id": "S02", "start_frame": 90, "duration_frames": 90,
                "narration": "Câu hai dùng giải phẫu không thuộc style whiteboard.",
                "visual": "anatomy_animation",
                "anatomy": {"subject": "immune_cell_alarm", "state": "normal", "motion": "zoom"},
                "visual_takeaway": "Tóm tắt đủ mười hai ký tự trở lên.",
            },
        ],
    }
    with pytest.raises(Exception) as exc_style:
        Storyboard.model_validate(raw_bad_style)
    inc_style = storyboard_design._localized_storyboard_failure(
        "001", "storyboard/storyboard.yaml", exc_style.value, raw_scenes=raw_bad_style["scenes"],
    )
    assert inc_style.target.scene == "S02"
    assert inc_style.target.field == "visual"

    # 3. validate_chapters (missing chapter_id)
    raw_bad_chapter = {
        "title": "Chapter check",
        "format_profile": "youtube_long",
        "scenes": [
            {
                "id": "S01", "start_frame": 0, "duration_frames": 90,
                "narration": "Câu một.", "chapter_id": "CH01",
                "visual": "whiteboard", "on_screen_text": "Một",
            },
            {
                "id": "S02", "start_frame": 90, "duration_frames": 90,
                "narration": "Câu hai thiếu chapter_id.",
                "visual": "whiteboard", "on_screen_text": "Hai",
            },
        ],
    }
    with pytest.raises(Exception) as exc_chap:
        Storyboard.model_validate(raw_bad_chapter)
    inc_chap = storyboard_design._localized_storyboard_failure(
        "001", "storyboard/storyboard.yaml", exc_chap.value, raw_scenes=raw_bad_chapter["scenes"],
    )
    assert inc_chap.target.scene == "S02"
    assert inc_chap.target.field == "chapter_id"

    # 4. validate_anatomy_subjects (unsupported subject)
    board_bad_subject = Storyboard.model_validate({
        "title": "Subject check",
        "scenes": [
            {
                "id": "S01", "start_frame": 0, "duration_frames": 90,
                "narration": "Câu một.", "visual": "whiteboard", "on_screen_text": "Một",
            },
            {
                "id": "S02", "start_frame": 90, "duration_frames": 90,
                "narration": "Câu hai.", "visual": "process_animation",
                "anatomy": {"subject": "nonexistent_subject_xyz", "state": "normal", "motion": "move"},
            },
        ],
    })
    with pytest.raises(StoryboardSceneError) as exc_subj:
        validate_anatomy_subjects(board_bad_subject)
    assert exc_subj.value.scenes == ("S02",)
    assert exc_subj.value.field == "anatomy"


def test_storyboard_parts_unlocks_style_a_mascot_scene_and_preserves_fix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = create_v2_project_fixture(tmp_path / "projects", state=WorkflowState.DRAFT_READY)
    rev = project / "revisions/001"
    write_yaml_atomic(rev / "script/script.yaml", {
        "title": "Test",
        "language": "vi",
        "lines": [
            {"id": "L01", "purpose": "content", "text": "Mở đầu về chỉ số."},
            {"id": "L02", "purpose": "content", "text": "Sang chương hai giải thích cơ chế."},
            {"id": "L03", "purpose": "outro", "text": OUTRO_TEXT},
        ],
    })
    write_yaml_atomic(rev / "assets/asset-manifest.yaml", {"assets": []})
    write_yaml_atomic(rev / "storyboard/parts-metadata.yaml", {
        "title": "Test",
        "format_profile": "youtube_long",
    })
    hashes = storyboard_parts.script_hashes(rev)
    parts_data = [
        {
            "id": "S01", "script_line_id": "L01", "narration": "Mở đầu về chỉ số.",
            "chapter_id": "CH01", "start_frame": 0, "duration_frames": 90,
            "visual": "whiteboard", "on_screen_text": "Mở đầu",
            "mascot_pose": "welcome", "script_sha256": hashes["S01"], "status": "ok",
        },
        {
            "id": "S02", "script_line_id": "L02", "narration": "Sang chương hai giải thích cơ chế.",
            "chapter_id": "CH02", "start_frame": 90, "duration_frames": 90,
            "visual": "whiteboard", "on_screen_text": "Chương hai",
            "script_sha256": hashes["S02"], "status": "ok",
        },
        {
            "id": "S03", "script_line_id": "L03", "narration": OUTRO_TEXT,
            "chapter_id": "CH02", "start_frame": 180, "duration_frames": 90,
            "visual": "brand_outro", "mascot_pose": "thumbs_up",
            "script_sha256": hashes["S03"], "status": "ok",
        },
    ]
    for item in parts_data:
        write_yaml_atomic(rev / f"storyboard/parts/{item['id']}.yaml", item)

    monkeypatch.setattr(storyboard_design, "_validate", lambda *_a, **_kw: [])
    monkeypatch.setattr(storyboard_design, "style_a_active", lambda _rev: True)
    monkeypatch.setattr(storyboard_design, "validate_estimated_layout", lambda *_a, **_kw: None)

    # First assembly catches missing mascot_pose on S02 and unlocks ONLY S02.
    errors = storyboard_parts.assemble(rev)
    assert len(errors) == 1 and "Scene S02" in errors[0]
    assert storyboard_parts.part_status(rev) == {"S01": "ok", "S02": "invalid", "S03": "ok"}

    s01_raw = (rev / "storyboard/parts/S01.yaml").read_bytes()
    s03_raw = (rev / "storyboard/parts/S03.yaml").read_bytes()

    def invoke(slots, prompt, *, log_dir, **_kwargs):
        assert "S02:" in prompt
        locked_line = prompt.split("Cảnh đã khoá, không sửa: ")[1].splitlines()[0]
        assert locked_line == "S01, S03"
        s02 = read_yaml(rev / "storyboard/parts/S02.yaml")
        s02.pop("validation_error", None)
        s02.update(mascot_pose="explain", status="ok")
        write_yaml_atomic(rev / "storyboard/parts/S02.yaml", s02)
        return AgentResult(slots[0].cli, True, False, log_dir / "sb.log")

    deps = runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda _: WorkflowState.DRAFT_READY,
        reject_note=lambda _: None,
        python_steps={},
        changed_code_paths=lambda _: [],
        invoke=invoke,
    )
    entry = QueueEntry(slug=project.name, title="Test", question="Q?", added="2026-12-04")
    outcome = runner._run_agent_invocation(
        tmp_path, deps, entry, project, runner.RunReport(),
        step="storyboard_design", brief_context="", log_dir=tmp_path / "topics/logs" / project.name,
    )
    assert outcome[0] == "ok"
    assert (rev / "storyboard/parts/S01.yaml").read_bytes() == s01_raw
    assert (rev / "storyboard/parts/S03.yaml").read_bytes() == s03_raw
    promoted = read_yaml(rev / "storyboard/storyboard.yaml")
    assert promoted["scenes"][1]["mascot_pose"] == "explain"
    assert storyboard_design.storyboard_failure(project) is None


def test_requeue_assets_and_active_guard_prevent_no_exit_and_clean_old_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = create_v2_project_fixture(tmp_path / "projects")
    manifest_file = project / "project.yaml"
    write_yaml_atomic(manifest_file, {**read_yaml(manifest_file), "state": WorkflowState.PRODUCTION_IN_PROGRESS.value})
    slug = project.name
    rev = project / "revisions/001"
    asset_rel = "assets/illustrations/sample.png"
    png_path = rev / asset_rel
    png_path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 64), (10, 20, 30)).save(png_path)
    write_yaml_atomic(rev / "assets/asset-manifest.yaml", {
        "assets": [{
            "path": asset_rel,
            "kind": "illustration",
            "semantic": False,
            "rights_required": False,
            "source": "generated:flux2-klein-4b",
            "license": "Apache-2.0",
            "creator": "flux2-klein-4b",
            "revision": "001",
            "prompt": "flat icon",
            "seed": 7,
        }],
    })
    write_yaml_atomic(rev / visual_review.CANDIDATES, {
        "recipes_sha256": "abc",
        "review_count": 3,
        "assets": [{
            "path": asset_rel, "prompt": "flat icon", "recipe_prompt": "flat icon",
            "seed": 7, "width": 64, "height": 64, "round": 2, "scenes": ["S01"],
            "scene_signature": "sig", "candidates": [{"path": asset_rel, "sha256": sha256(png_path.read_bytes()).hexdigest(), "seed": 7}],
            "selected": None, "fallback": None, "needs_asset": True, "exhausted_review_count": 3,
        }],
    })

    # Open and close an asset ticket with a new replacement PNG.
    exhausted_inc = incidents.Incident(
        "001", "produce", visual_review.EXHAUSTED_CODE,
        incidents.Target(file="storyboard/storyboard.yaml", scene="S01"), "hash-1", "content_quality",
        message="needs_asset.visual_exhausted: S01",
    )
    ticket_path = incidents.open_ticket(tmp_path, slug, exhausted_inc, cause=f"Thay {asset_rel}")
    Image.new("RGB", (64, 64), (80, 90, 100)).save(png_path)
    incidents.close_ticket(tmp_path, ticket_path.stem, assets=True)

    # Inject stale repair needs_attention, repair guidance, and an erroneous no_exit ticket.
    holds_path = holds.path_for(tmp_path, slug)
    holds.write_repair(holds_path.parent / repair_service.REPORT, {
        "revision": "001",
        "attempts": 4,
        "phase": "needs_attention",
        "needs_asset_counts": {"k1": 1},
        "needs_asset_scenes": ["S01"],
        "needs_asset_missing": [asset_rel],
        "delegation": {"role": "storyboard_director", "step": "revise_product"},
    })
    write_yaml_atomic(holds_path.parent / "leader-guidance.yaml", {
        "guidance_version": 1, "revision": "001", "source": "repair-needs-asset",
        "step": "revise_product", "role": "storyboard_director", "brief": "stale",
    })
    no_exit_inc = incidents.Incident(
        "001", "produce", "decision.no_exit", incidents.Target(), "k-noexit", "code_defect",
        message="needs_asset.visual_exhausted: S01",
    )
    bad_ticket = incidents.open_ticket(tmp_path, slug, no_exit_inc, cause="needs_asset.visual_exhausted: S01")
    assert incidents.read_ticket(tmp_path, bad_ticket.stem)["status"] == "open"

    # Requeue cleans stale repair state, guidance, and marks the visual_exhausted no_exit ticket obsolete.
    requeued = incidents.requeue_ticket_assets(tmp_path, ticket_path.stem)
    assert requeued == [asset_rel]
    assert incidents.read_ticket(tmp_path, bad_ticket.stem)["status"] == "obsolete"
    cleaned_repair = holds.read_repair(holds_path.parent / repair_service.REPORT)
    assert "phase" not in cleaned_repair
    assert "needs_asset_scenes" not in cleaned_repair
    assert cleaned_repair.get("needs_asset_counts") == {"k1": 1}
    assert not (holds_path.parent / "leader-guidance.yaml").exists()

    # While topic is actively running in runner (e.g. mid-produce), repair_once must return 'busy'.
    monkeypatch.setattr(repair_service, "_active", lambda _r, _s=None: True)
    assert repair_service.repair_once(tmp_path, slug) == "busy"
    assert not incidents.open_tickets(tmp_path)

    # Once contact sheet is ready, next_action dispatches visual_review, never no_exit.
    sheet = rev / "reviews/visual/contact-sheet-001.jpg"
    sheet.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 64), (200, 200, 200)).save(sheet)
    cands = read_yaml(rev / visual_review.CANDIDATES)
    sheet_entry = {"path": "reviews/visual/contact-sheet-001.jpg", "sha256": sha256(sheet.read_bytes()).hexdigest()}
    cands["contact_sheet"] = sheet_entry
    cands["contact_sheets"] = [sheet_entry]
    cands["assets"][0]["candidates"] = [{
        "path": asset_rel, "sha256": sha256(png_path.read_bytes()).hexdigest(), "seed": 7,
    }]
    write_yaml_atomic(rev / visual_review.CANDIDATES, cands)
    act = decision.next_action(tmp_path, slug)
    assert (act.kind, act.step, act.role) == ("run", "visual_review", "art_director")
    assert production_retry.retry_status(tmp_path, project, WorkflowState.PRODUCTION_IN_PROGRESS)["allowed"] is True
