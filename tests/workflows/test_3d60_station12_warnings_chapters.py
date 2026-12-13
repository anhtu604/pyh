"""Regression tests for 3D.60: Trạm 12 exhausted -> video gate warnings + post-TTS chapter sync."""

from __future__ import annotations

import json
import shutil
from datetime import UTC, datetime
from pathlib import Path

import pytest
from PIL import Image

from healthvideo.approver_pin import set_pin
from healthvideo.domain.posts import (
    chapter_timestamps_from_timing,
    format_chapter_timestamp,
    has_synced_chapter_timestamps,
    is_chapter_timestamp_issue,
    sync_youtube_description_chapters,
)
from healthvideo.domain.project_v2 import ProjectManifestV2, WorkflowState
from healthvideo.domain.queue import QueueEntry
from healthvideo.storage.files import (
    canonical_json_hash,
    read_yaml,
    sha256_file,
    write_yaml_atomic,
)
from healthvideo.workflows import (
    auto_resolution,
    dashboard,
    dashboard_operations,
    decision,
    factory,
    gate_review,
    holds,
    incidents,
    produce,
    product_review,
    repair_service,
    review_budget,
    review_frames,
    rework,
    runner,
)
from tests.workflows.test_3d50_video_qa_before_gate import _setup_production_in_progress

FIXTURES = Path(__file__).parents[1] / "fixtures/3d60"
SLUG = "hoc-xuong-ca-nuot-ngay-nam-com-to-cach-chua-meo-hay-tu-day-x"
NOW = datetime(2026, 12, 11, 13, 0, tzinfo=UTC)
REVIEWER = "BS Nguyễn Văn An"


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _build_pyh002_fixture(
    root: Path,
    *,
    with_contact_sheets: bool = True,
    same_render_hash: bool = True,
) -> tuple[Path, Path]:
    """Restore minimal real PYH-002 rev 002 state on top of a valid synthetic medical-approved base."""
    synthetic = _setup_production_in_progress(root / "_synthetic", long_form=True)
    syn_rev = synthetic / "revisions/001"

    project = root / "projects" / SLUG
    rev = project / "revisions/002"
    shutil.copytree(syn_rev, rev)

    # Seed outline, storyboard chapter/scene IDs (including S10 and S28), and evidence matching posts.yaml.
    outline_data = read_yaml(FIXTURES / "outline.yaml")
    write_yaml_atomic(rev / "script/outline.yaml", outline_data)

    chapter_scenes = read_yaml(FIXTURES / "chapter-scenes.yaml")["scenes"]
    syn_board = read_yaml(syn_rev / "storyboard/storyboard.yaml")
    template_scene = dict(syn_board["scenes"][0])
    syn_board["scenes"] = [
        {
            **template_scene,
            "id": row["id"],
            "chapter_id": row["chapter_id"],
            "clip_only": row["clip_only"],
            "start_frame": 0 if row["clip_only"] else idx * 300,
            "duration_frames": 300,
        }
        for idx, row in enumerate(chapter_scenes)
    ]
    write_yaml_atomic(rev / "storyboard/storyboard.yaml", syn_board)

    # Ensure ledger claims/sources cover posts.yaml so check_revision_posts passes.
    ledger = read_yaml(rev / "evidence/ledger.yaml")
    source_titles = [
        "Fish bone migration: complications, diagnostic challenges, and treatment strategies",
        "Oroesophageal Fish Bone Foreign Body.",
        "Removal of foreign bodies in the upper gastrointestinal tract in adults: European Society of Gastrointestinal Endoscopy (ESGE) Clinical Guideline.",
        "Physiology, Swallowing",
        "Esophageal Perforation Caused by an Ingested Fish Bone Leading to Aortic Pseudoaneurysm: A Rare Vascular Complication in a 54-Year-Old Patient.",
        "Retrospective observational analysis of esophageal foreign bodies: a novel characterization based on shape.",
    ]
    base_rec = dict(ledger["records"][0])
    ledger["records"] = [
        {**base_rec, "id": f"src-{idx}", "title": title}
        for idx, title in enumerate(source_titles, start=1)
    ]
    base_claim = dict(ledger["claims"][0])
    ledger["claims"] = [
        {**base_claim, "id": cid, "sources": ["src-1"]}
        for cid in ("M01", "M02", "M03", "M04", "M05", "C01", "C02", "P01")
    ]
    write_yaml_atomic(rev / "evidence/ledger.yaml", ledger)

    # Re-bind medical approval hashes to this revision's ledger/outline/storyboard.
    med_approval_path = rev / gate_review.MEDICAL_APPROVAL_ARTIFACT
    med_approval = read_yaml(med_approval_path)
    med_approval["artifact_hashes"] = gate_review.hash_reviewed_artifacts(
        gate_review.medical_reviewed_paths(rev), revision_root=rev,
    )
    write_yaml_atomic(med_approval_path, med_approval)

    # Copy real PYH-002 project manifest, posts (with buggy timestamps), timing, video-qa, budget, warnings.
    shutil.copyfile(FIXTURES / "project.yaml", project / "project.yaml")
    shutil.copyfile(FIXTURES / "posts.yaml", rev / "posts/posts.yaml")
    # Minimal required posts artifacts hashed by approve_gate(VIDEO).
    Image.new("RGB", (64, 36), (12, 68, 92)).save(rev / "posts/thumbnail.png")
    Image.new("RGB", (64, 36), (12, 68, 92)).save(rev / "posts/thumbnail-background.png")
    write_yaml_atomic(rev / "posts/license-ledger.yaml", {"revision": "002", "assets": []})
    shutil.copyfile(FIXTURES / "scene-timing.json", rev / "renders/scene-timing.json")
    pronunciation_path = rev / "reviews/pronunciation-qa.json"
    _write_json(pronunciation_path, {"passed": True, "flags": []})
    video_qa = json.loads((FIXTURES / "video-qa.json").read_text(encoding="utf-8"))
    video_qa["pronunciation"]["report_sha256"] = sha256_file(pronunciation_path)
    _write_json(rev / "reviews/video-qa.json", video_qa)
    shutil.copyfile(FIXTURES / "review-budget.yaml", rev / "reviews/review-budget.yaml")
    (rev / product_review.LOG).unlink(missing_ok=True)
    # Match video.mp4 bytes to the initial empty presentation-warnings.json hash (testing stale-cache refresh).
    video_path = rev / "renders/video.mp4"
    video_path.write_bytes(b"synthetic-pyh002-cut")
    _write_json(
        rev / gate_review.PRESENTATION_WARNINGS,
        {"video_sha256": sha256_file(video_path), "warnings": []},
    )
    _write_json(
        rev / "renders/render-manifest.json",
        {"provider": "silent", "frames": 15143},
    )
    if same_render_hash:
        rb = read_yaml(rev / review_budget.LEDGER)
        rb["stages"]["product"][-1]["recorded_result"]["render_sha256"] = product_review.render_hash(project)
        write_yaml_atomic(rev / review_budget.LEDGER, rb)

    # Keep pending product review hold as in live PYH-002 (script review already passed from syn_rev).
    product_review.hold(rev, "a" * 64)

    # Optional small synthetic contact sheets in renders/review-frames/long/.
    if with_contact_sheets:
        rf_dir = rev / "renders/review-frames/long"
        (rf_dir / "clips").mkdir(parents=True, exist_ok=True)
        sheet_w, sheet_h = 360 * 4, (203 + review_frames.LABEL_STRIP_HEIGHT) * 2
        Image.new("RGB", (sheet_w, sheet_h), (24, 96, 130)).save(rf_dir / "sheet-11.png")
        clip_w, clip_h = 360 * 3, (640 + review_frames.LABEL_STRIP_HEIGHT) * 2
        Image.new("RGB", (clip_w, clip_h), (180, 110, 40)).save(rf_dir / "clips/CL01.png")
        _write_json(
            rf_dir / "index.json",
            {
                "video_sha256": sha256_file(video_path),
                "frames": [
                    {"scene_id": "S28", "frame": 10086, "time": 336.2, "sheet": "sheet-11.png", "cell": 5},
                    {"scene_id": "S10", "frame": 3420, "time": 114.0, "sheet": "sheet-11.png", "cell": 2},
                ],
                "clip_sheets": [{"clip_id": "CL01", "path": "clips/CL01.png"}],
            },
        )

    # Copy real PYH-002 blocked.txt, holds.yaml, and open dev-ticket.
    logs = holds.path_for(root, SLUG).parent
    logs.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(FIXTURES / "blocked.txt", logs / "blocked.txt")
    shutil.copyfile(FIXTURES / "holds.yaml", logs / "holds.yaml")
    tickets_dir = root / "topics/dev-tickets"
    tickets_dir.mkdir(parents=True, exist_ok=True)
    for ticket in (FIXTURES / "tickets").glob("*.yaml"):
        shutil.copyfile(ticket, tickets_dir / ticket.name)

    shutil.rmtree(root / "_synthetic", ignore_errors=True)
    return project, rev


def _stub_pin(root: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    pin_file = root / "doctor.pin"
    set_pin("123456", path=pin_file)
    monkeypatch.setattr(dashboard, "pin_path", lambda: pin_file)
    monkeypatch.setattr(dashboard.factory, "running_pid", lambda _: 123)
    return pin_file


def _state(project_dir: Path) -> WorkflowState:
    return ProjectManifestV2.model_validate(read_yaml(project_dir / "project.yaml")).state


def test_chapter_timestamps_sync_matches_pyh002_video_start_ms(tmp_path: Path) -> None:
    outline = read_yaml(FIXTURES / "outline.yaml")
    scenes = read_yaml(FIXTURES / "chapter-scenes.yaml")["scenes"]
    timing = json.loads((FIXTURES / "scene-timing.json").read_text(encoding="utf-8"))
    posts = read_yaml(FIXTURES / "posts.yaml")

    assert format_chapter_timestamp(0) == "00:00"
    assert format_chapter_timestamp(47133) == "00:47"
    assert format_chapter_timestamp(97567) == "01:37"
    assert format_chapter_timestamp(182433) == "03:02"
    assert format_chapter_timestamp(245100) == "04:05"
    assert format_chapter_timestamp(356433) == "05:56"
    assert format_chapter_timestamp(3661000) == "1:01:01"

    chapters = chapter_timestamps_from_timing(outline["chapters"], scenes, timing)
    assert chapters == [
        ("Nắm cơm đang được đưa tới", "00:00"),
        ("Miếng ăn đi xuống, vật sắc có thể mắc", "00:47"),
        ("Lực đi vào đầu nhọn", "01:37"),
        ("Muốn nói đến mạch máu, phải xét vị trí", "03:02"),
        ("Một ca bệnh trả lời được đến đâu", "04:05"),
        ("Bỏ mẹo đẩy, chuyển sang xử trí đúng", "05:56"),
    ]

    old_desc = posts["youtube_description"]
    assert "00:35 Miếng ăn đi xuống, vật sắc có thể mắc" in old_desc
    assert not has_synced_chapter_timestamps(old_desc, chapters)

    synced = sync_youtube_description_chapters(old_desc, chapters)
    assert "00:00 Nắm cơm đang được đưa tới" in synced
    assert "00:47 Miếng ăn đi xuống, vật sắc có thể mắc" in synced
    assert "01:37 Lực đi vào đầu nhọn" in synced
    assert "03:02 Muốn nói đến mạch máu, phải xét vị trí" in synced
    assert "04:05 Một ca bệnh trả lời được đến đâu" in synced
    assert "05:56 Bỏ mẹo đẩy, chuyển sang xử trí đúng" in synced
    assert "00:35 Miếng ăn" not in synced
    assert has_synced_chapter_timestamps(synced, chapters)
    # Idempotent and keeps all surrounding sections intact.
    assert sync_youtube_description_chapters(synced, chapters) == synced
    assert "Nguồn tham khảo:" in synced
    assert "[claim:M04]" in synced


def test_sync_revision_post_chapters_keeps_estimates_before_render_and_locks_after_approval(tmp_path: Path) -> None:
    rev = tmp_path / "rev"
    (rev / "posts").mkdir(parents=True)
    (rev / "script").mkdir(parents=True)
    (rev / "storyboard").mkdir(parents=True)
    shutil.copyfile(FIXTURES / "posts.yaml", rev / "posts/posts.yaml")
    shutil.copyfile(FIXTURES / "outline.yaml", rev / "script/outline.yaml")
    shutil.copyfile(FIXTURES / "chapter-scenes.yaml", rev / "storyboard/storyboard.yaml")

    before_bytes = (rev / "posts/posts.yaml").read_bytes()
    # Before render exists (no renders/scene-timing.json), estimates stay intact.
    assert gate_review.sync_revision_post_chapters(rev) is False
    assert (rev / "posts/posts.yaml").read_bytes() == before_bytes

    # Once renders/scene-timing.json is written, timestamps sync deterministically.
    (rev / "renders").mkdir(parents=True)
    shutil.copyfile(FIXTURES / "scene-timing.json", rev / "renders/scene-timing.json")
    assert gate_review.sync_revision_post_chapters(rev) is True
    assert gate_review.revision_post_chapters_synced(rev) is True
    assert gate_review.sync_revision_post_chapters(rev) is False

    # After video approval exists, sync must refuse to mutate posts/posts.yaml.
    shutil.copyfile(FIXTURES / "posts.yaml", rev / "posts/posts.yaml")
    stale_bytes = (rev / "posts/posts.yaml").read_bytes()
    (rev / "reviews").mkdir(parents=True)
    (rev / gate_review.VIDEO_APPROVAL_ARTIFACT).write_text("kind: video\n", encoding="utf-8")
    assert gate_review.sync_revision_post_chapters(rev) is False
    assert (rev / "posts/posts.yaml").read_bytes() == stale_bytes


@pytest.mark.parametrize("same_render_hash", [False, True], ids=["post-rebuild-pyh002", "same-render"])
def test_pyh002_exhausted_station12_reconciles_to_video_gate_with_two_warnings_and_synced_chapters(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    same_render_hash: bool,
) -> None:
    project, rev = _build_pyh002_fixture(tmp_path, same_render_hash=same_render_hash)
    _stub_pin(tmp_path, monkeypatch)

    # Confirm raw review_budget is genuinely exhausted (13/13) with PR1-03, PR1-06, PR1-07.
    with pytest.raises(review_budget.ReviewBudgetExhausted, match="stop_and_present_to_doctor") as exc_info:
        review_budget.require_available(rev, "product")
    assert exc_info.value.brief["used"] == 13
    assert exc_info.value.brief["limit"] == 13
    assert exc_info.value.brief["repeated_issues"] == ["PR1-03", "PR1-06", "PR1-07"]
    issues = auto_resolution.review_issues(rev, "product")
    assert [i["issue_id"] for i in issues] == ["PR1-03", "PR1-06", "PR1-07"]
    assert is_chapter_timestamp_issue(issues[2]) is True
    assert is_chapter_timestamp_issue(issues[0]) is False
    assert is_chapter_timestamp_issue(issues[1]) is False

    # Retire the budget stop. A rebuilt cut must go through Station 12 again.
    action = decision.prepare_action(tmp_path, SLUG)
    assert (action.kind, action.step) == ("run", "produce"), action
    assert holds.block(tmp_path, SLUG) is None
    assert not (holds.path_for(tmp_path, SLUG).with_name("blocked.txt")).exists()
    assert incidents.open_tickets(tmp_path) == []
    audit = holds.read(holds.path_for(tmp_path, SLUG), "rule_reconciliation")
    if same_render_hash:
        assert audit["002/product_review_warnings"]["action"] == "released"
        assert audit["002/product_review_warnings"]["chapters_synced"] is True
        assert set(audit["002/product_review_warnings"]["issues"]) == {"PR1-03", "PR1-06"}
    else:
        assert audit["002/product_review_recheck"]["action"] == "released"
        assert product_review.next_product_action(project, root=tmp_path) == "product_review"
        with pytest.raises(ValueError, match="kiểm định lại bản dựng hiện hành"):
            produce.submit_video(project)
        assert gate_review.video_qa_warnings(rev) == []
        latest = read_yaml(rev / product_review.LOG)["rounds"][-1]
        report = rev / product_review.REPORT
        write_yaml_atomic(report, {
            key: latest[key] for key in product_review.ProductReviewReport.model_fields if key in latest
        })
        review_budget.consume_review_budget(rev, "product", "rebuilt-cut")
        review_budget.finish_attempt(rev, "product", "rebuilt-cut", outcome="reported", detail="Fixture",
                                     report=report)
        product_review.record_review(project, product_review.render_hash(project), event_id="rebuilt-cut")
        assert product_review.next_product_action(project, root=tmp_path) == "submit_video"

    # Chapter timestamps in posts/posts.yaml are deterministically fixed.
    updated_desc = read_yaml(rev / "posts/posts.yaml")["youtube_description"]
    for expected_line in (
        "00:00 Nắm cơm đang được đưa tới",
        "00:47 Miếng ăn đi xuống, vật sắc có thể mắc",
        "01:37 Lực đi vào đầu nhọn",
        "03:02 Muốn nói đến mạch máu, phải xét vị trí",
        "04:05 Một ca bệnh trả lời được đến đâu",
        "05:56 Bỏ mẹo đẩy, chuyển sang xử trí đúng",
    ):
        assert expected_line in updated_desc

    # Trạm 12 returns submit_video (no longer raises ReviewBudgetExhausted).
    assert product_review.next_product_action(project, root=tmp_path) == "submit_video"
    produce.submit_video(project)
    assert _state(project) is WorkflowState.AWAITING_VIDEO_REVIEW
    assert decision.next_action(tmp_path, SLUG).gate == "video"
    assert factory.gate_for_project(project, ProjectManifestV2.model_validate(read_yaml(project / "project.yaml"))) == "video"

    # reviews/presentation-warnings.json contains exactly 2 warnings (PR1-03, PR1-06) in 3D.55 format
    # with source='product_review', issue_id, scene, timecode, and extracted thumbnails from review-frames.
    warnings = gate_review.video_qa_warnings(rev)
    assert len(warnings) == 2
    by_id = {w["issue_id"]: w for w in warnings}
    assert set(by_id) == {"PR1-03", "PR1-06"}
    assert by_id["PR1-03"]["source"] == "product_review"
    assert by_id["PR1-03"]["rule"] == "product_review.presentation"
    assert by_id["PR1-03"]["scene_id"] == "S28"
    assert by_id["PR1-03"]["start"] == "05:36"
    assert by_id["PR1-03"]["end"] == "05:45"
    assert by_id["PR1-03"]["image"]
    assert (rev / by_id["PR1-03"]["image"]).is_file()

    assert by_id["PR1-06"]["source"] == "product_review"
    assert by_id["PR1-06"]["rule"] == "product_review.presentation"
    assert by_id["PR1-06"]["scene_id"] == "S10"
    assert by_id["PR1-06"]["start"] == "01:54"
    assert by_id["PR1-06"]["end"] == "01:59"
    assert by_id["PR1-06"]["image"]
    assert (rev / by_id["PR1-06"]["image"]).is_file()

    # Dashboard exposes both warnings in the 3D.55 video gate box and serves their thumbnails.
    snap = dashboard.snapshot(tmp_path)
    proj_row = next(p for p in snap["projects"] if p["slug"] == SLUG)
    assert proj_row["gate"] == "video"
    assert {w["issue_id"] for w in proj_row["video_qa_warnings"]} == {"PR1-03", "PR1-06"}
    for w in proj_row["video_qa_warnings"]:
        assert w["image_url"]
        thumb = dashboard.review_sheet_file(
            project,
            ProjectManifestV2.model_validate(read_yaml(project / "project.yaml")),
            Path(w["image"]).name,
            warnings=True,
        )
        assert thumb.is_file()

    # Doctor can approve directly with PIN (wrong PIN still rejected); accepted warnings are logged.
    body = {"action": "approve", "revision": "002", "reviewer": REVIEWER}
    limiter = dashboard.PinLimiter()
    with pytest.raises(PermissionError, match="PIN"):
        dashboard.decide(tmp_path, project, {**body, "pin": "999999"}, limiter=limiter)
    dashboard.decide(tmp_path, project, {**body, "pin": "123456"}, limiter=limiter, now=lambda: NOW)
    assert _state(project) is WorkflowState.VIDEO_APPROVED
    decisions_log = tmp_path / "topics/logs/presentation-warning-decisions.jsonl"
    logged = [json.loads(line) for line in decisions_log.read_text(encoding="utf-8").splitlines()]
    assert {row["scene_id"] for row in logged} == {"S28", "S10"}
    assert all(row["rule"] == "product_review.presentation" for row in logged)


def test_doctor_can_tick_product_review_warning_for_scene_fix_at_video_gate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, rev = _build_pyh002_fixture(tmp_path)
    _stub_pin(tmp_path, monkeypatch)

    decision.prepare_action(tmp_path, SLUG)
    produce.submit_video(project)
    warnings = gate_review.video_qa_warnings(rev)
    pr1_03 = next(w for w in warnings if w["issue_id"] == "PR1-03")

    dashboard.decide(
        tmp_path,
        project,
        {
            "action": "reject",
            "revision": "002",
            "reviewer": REVIEWER,
            "pin": "123456",
            "resume": 1,
            "warning_ids": [pr1_03["id"]],
            "reason": "Sửa thẻ nguồn ESGE 2016 ở S28.",
        },
        limiter=dashboard.PinLimiter(),
        now=lambda: NOW,
    )
    assert _state(project) is WorkflowState.NEEDS_PRODUCTION_REVISION
    [rejection_file] = list((rev / "reviews/video").glob("*rejected.yaml"))
    reason = read_yaml(rejection_file)["reason"]
    assert "PR1-03" in reason
    assert rework.target_ids(project, reason)["scene_ids"] == ["S28"]


def test_regular_retry_reconciles_stuck_pyh002_to_video_gate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, rev = _build_pyh002_fixture(tmp_path)
    monkeypatch.setattr(factory, "wake_background", lambda _: None)

    result = dashboard_operations.retry_project(tmp_path, SLUG, expected_revision="002")
    assert result["state"] == "production_in_progress"
    assert incidents.open_tickets(tmp_path) == []
    assert holds.block(tmp_path, SLUG) is None
    assert product_review.next_product_action(project, root=tmp_path) == "submit_video"
    produce.submit_video(project)
    assert _state(project) is WorkflowState.AWAITING_VIDEO_REVIEW
    assert {w["issue_id"] for w in gate_review.video_qa_warnings(rev)} == {"PR1-03", "PR1-06"}


@pytest.mark.parametrize(
    "blocker_kind",
    ["blocking_safety", "requires_medical_change", "video_qa_black", "missing_video", "broken_render_issue"],
)
def test_blocking_issues_or_broken_render_still_stop_at_station12(
    tmp_path: Path,
    blocker_kind: str,
) -> None:
    project, rev = _build_pyh002_fixture(tmp_path, same_render_hash=True)
    rb = read_yaml(rev / review_budget.LEDGER)
    latest_ev = rb["stages"]["product"][-1]
    latest_rec = latest_ev["recorded_result"]

    if blocker_kind == "blocking_safety":
        latest_rec["issues"][0]["blocking_safety"] = True
        latest_ev["evidence"]["issues"] = latest_rec["issues"]
        write_yaml_atomic(rev / review_budget.LEDGER, rb)
    elif blocker_kind == "requires_medical_change":
        latest_rec["issues"][0]["requires_medical_change"] = True
        latest_ev["evidence"]["issues"] = latest_rec["issues"]
        write_yaml_atomic(rev / review_budget.LEDGER, rb)
    elif blocker_kind == "video_qa_black":
        qa = json.loads((rev / "reviews/video-qa.json").read_text(encoding="utf-8"))
        qa["frame_qa"]["long"]["issues"].append(
            {"severity": "block", "kind": "black", "at": [10.0, 12.0]}
        )
        _write_json(rev / "reviews/video-qa.json", qa)
    elif blocker_kind == "missing_video":
        (rev / "renders/video.mp4").unlink()
    elif blocker_kind == "broken_render_issue":
        latest_rec["issues"][0]["problem"] = "Cảnh S28 bị màn hình đen suốt 9 giây, bản dựng hỏng."
        latest_ev["evidence"]["issues"] = latest_rec["issues"]
        write_yaml_atomic(rev / review_budget.LEDGER, rb)

    # Reconciliation must NOT release the block or ticket.
    assert repair_service.reconcile_changed_production_rules(
        tmp_path, SLUG, repair_service.resolve_project_layout(project),
    ) is False
    assert holds.block(tmp_path, SLUG) is not None
    assert len(incidents.open_tickets(tmp_path)) == 1

    # Trạm 12 must still stop with ReviewBudgetExhausted (stop_and_present_to_doctor).
    with pytest.raises(review_budget.ReviewBudgetExhausted, match="stop_and_present_to_doctor"):
        product_review.next_product_action(project, root=tmp_path)

    # Video gate submission must still refuse.
    with pytest.raises(ValueError):
        produce.submit_video(project)
    assert _state(project) is WorkflowState.PRODUCTION_IN_PROGRESS
    assert canonical_json_hash(read_yaml(rev / "posts/posts.yaml")) == canonical_json_hash(
        read_yaml(FIXTURES / "posts.yaml")
    )


def test_runner_loop_advances_stuck_pyh002_to_video_gate_without_agent_calls(
    tmp_path: Path,
) -> None:
    """Full factory loop: stuck PYH-002 reconciles, syncs chapters, and reaches video gate with 0 agent calls."""
    project, rev = _build_pyh002_fixture(tmp_path)
    invoked: list[str] = []

    deps = runner.RunDeps(
        create_project=lambda *a: pytest.fail("project already exists"),
        read_state=lambda p: _state(p),
        reject_note=lambda _: None,
        python_steps={
            "produce": lambda _: pytest.fail("already rendered cut must not re-render"),
            "submit_video": produce.submit_video,
        },
        invoke=lambda _root, _proj, step, *_a, **_kw: invoked.append(step),
        changed_code_paths=lambda _: [],
        posts_ready=lambda _: True,
        shorts_plan_ready=lambda _: True,
        visual_review_pending=lambda _: False,
        product_review_pending=product_review.pending,
    )
    entry = QueueEntry(
        slug=SLUG,
        title="Hóc xương cá: nuốt ngay nắm cơm to",
        question="Nuốt cơm khi hóc xương cá có an toàn không?",
        added="2026-12-11",
    )
    report = runner.RunReport()
    runner._run_topic(tmp_path, deps, entry, report)

    assert invoked == []
    assert report.blocked == []
    assert SLUG in report.at_gate
    assert _state(project) is WorkflowState.AWAITING_VIDEO_REVIEW
    assert holds.block(tmp_path, SLUG) is None
    assert incidents.open_tickets(tmp_path) == []
    assert gate_review.revision_post_chapters_synced(rev) is True
    assert {w["issue_id"] for w in gate_review.video_qa_warnings(rev)} == {"PR1-03", "PR1-06"}


def test_runner_syncs_chapters_after_render_before_station12_product_review(
    tmp_path: Path,
) -> None:
    """When posts were written before render with estimated timestamps, runner syncs them before Trạm 12."""
    _project, rev = _build_pyh002_fixture(tmp_path)
    # Simulate a fresh revision before Trạm 12: clear exhausted holds/tickets and reset review budget.
    holds.clear_block(tmp_path, SLUG)
    holds.path_for(tmp_path, SLUG).unlink(missing_ok=True)
    for ticket in incidents.open_tickets(tmp_path):
        incidents.mark_ticket_obsolete(tmp_path, ticket["id"], reason="test setup")
    (rev / review_budget.LEDGER).unlink(missing_ok=True)
    (rev / product_review.LOG).unlink(missing_ok=True)
    # Remove render-timing initially so posts keeps estimated timestamps before render.
    (rev / "renders/scene-timing.json").unlink()
    assert gate_review.sync_revision_post_chapters(rev) is False
    assert "00:35 Miếng ăn đi xuống, vật sắc có thể mắc" in read_yaml(rev / "posts/posts.yaml")["youtube_description"]

    # Simulate render completing and writing renders/scene-timing.json; Trạm 12 runs next.
    shutil.copyfile(FIXTURES / "scene-timing.json", rev / "renders/scene-timing.json")
    seen_synced_at_station12: list[bool] = []

    def _fake_invoke(_root: Path, _proj: Path, step: str, *_a, **_kw) -> None:
        if step == "product_review":
            seen_synced_at_station12.append(gate_review.revision_post_chapters_synced(rev))
            # Stop after recording that Trạm 12 saw synced chapters.
            product_review.mark_submitted(rev)

    deps = runner.RunDeps(
        create_project=lambda *a: pytest.fail("project already exists"),
        read_state=lambda p: _state(p),
        reject_note=lambda _: None,
        python_steps={"produce": lambda _: pytest.fail("already held for product review")},
        invoke=_fake_invoke,
        changed_code_paths=lambda _: [],
        posts_ready=lambda _: True,
        shorts_plan_ready=lambda _: True,
        visual_review_pending=lambda _: False,
        product_review_pending=product_review.pending,
    )
    entry = QueueEntry(
        slug=SLUG,
        title="Hóc xương cá: nuốt ngay nắm cơm to",
        question="Nuốt cơm khi hóc xương cá có an toàn không?",
        added="2026-12-11",
    )
    runner._run_topic(tmp_path, deps, entry, runner.RunReport(), once=True)

    assert seen_synced_at_station12 == [True]
    desc = read_yaml(rev / "posts/posts.yaml")["youtube_description"]
    assert "00:47 Miếng ăn đi xuống, vật sắc có thể mắc" in desc
    assert "05:56 Bỏ mẹo đẩy, chuyển sang xử trí đúng" in desc
