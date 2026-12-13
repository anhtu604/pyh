"""Workflow tests for `shorts_plan` persistence and verified mapping to `ClipPlan`."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from healthvideo.domain.gate_review import GateKind
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.domain.queue import SERIES_DISTRIBUTION, QueueEntry
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.workflows.gate_review import approve_gate
from healthvideo.workflows.shorts_plan import (
    SERIES_PLAN_ARTIFACT,
    SHORTS_PLAN_ARTIFACT,
    ShortClipSpec,
    _revision_hash,
    save_shorts_plan,
    shorts_plan_ready,
    sync_shorts_plan_to_clip_plan,
)
from tests.helpers import create_long_form_project_fixture

NOW = datetime(2026, 11, 19, 4, 0, tzinfo=UTC)
REVIEWER = "BS Nguyễn Văn An"


def test_series_shorts_plan_runs_before_gate_without_agent(tmp_path, monkeypatch):
    from healthvideo.render import timing
    from healthvideo.workflows import runner
    from healthvideo.workflows.create_project_v2 import DISTRIBUTION_ARTIFACT

    project = create_long_form_project_fixture(tmp_path / "projects")
    write_yaml_atomic(project / DISTRIBUTION_ARTIFACT, {"distribution": SERIES_DISTRIBUTION})
    manifest = read_yaml(project / "project.yaml")
    write_yaml_atomic(project / "project.yaml", {**manifest, "state": WorkflowState.DRAFT_READY.value})
    entry = QueueEntry(slug=manifest["slug"], title="Chủ đề", question="Câu hỏi", added=NOW.date())
    monkeypatch.setattr(timing, "estimate_line_ms", lambda script, _: {line.id: 20_000 for line in script.lines})
    deps = runner.RunDeps(
        create_project=lambda *_: pytest.fail("Dự án đã tồn tại"),
        read_state=lambda _: WorkflowState.DRAFT_READY,
        reject_note=lambda _: None,
        python_steps={},
        changed_code_paths=lambda _: [],
        invoke=lambda *a, **k: pytest.fail("Bộ phần không được gọi agent"),
    )
    result, *_ = runner._run_agent_invocation(
        tmp_path, deps, entry, project, runner.RunReport(), step="shorts_plan",
        brief_context="", log_dir=tmp_path / "logs",
    )
    assert result == "ok"
    revision = project / "revisions/001"
    assert shorts_plan_ready(project)
    assert (revision / SERIES_PLAN_ARTIFACT).is_file()
    assert not (revision / SHORTS_PLAN_ARTIFACT).exists()
    assert not (revision / "reviews/medical-approval.yaml").exists()


def _write_shorts(project_dir: Path, tmp_path: Path, clips: list[dict]) -> Path:
    plan_file = tmp_path / "shorts-input.yaml"
    write_yaml_atomic(
        plan_file,
        {
            "schema_version": "1.0",
            "clips": clips,
        },
    )
    return save_shorts_plan(project_dir, plan_file)


def _approved_long_form(tmp_path: Path, *, claim_on_s03: bool = False) -> Path:
    project = create_long_form_project_fixture(tmp_path)
    if claim_on_s03:
        revision = project / "revisions/001"
        sb_path = revision / "storyboard/storyboard.yaml"
        sb = read_yaml(sb_path)
        sb["scenes"][2]["claim_id"] = "C01"
        sb["scenes"][2]["source_marker"] = "[1]"
        write_yaml_atomic(sb_path, sb)
        outline_path = revision / "script/outline.yaml"
        outline = read_yaml(outline_path)
        outline["chapters"][2]["claim_ids"] = ["C01"]
        write_yaml_atomic(outline_path, outline)
        cp_path = revision / "script/clip-plan.yaml"
        cp = read_yaml(cp_path)
        cp["clips"][1]["first_scene_id"] = "S02"
        write_yaml_atomic(cp_path, cp)
    approve_gate(project, GateKind.MEDICAL, reviewer=REVIEWER, now=NOW)
    return project


def _short_clip(**updates) -> dict:
    return {
        "id": "CL01", "title": "Clip thử nghiệm", "hook_text": "Hook",
        "start_scene_id": "S01", "end_scene_id": "S02", "target_seconds": 70,
        "caption": "Caption", "safety_caveat": "Giữ cảnh báo", "safe_zone_checked": True,
        **updates,
    }


@pytest.mark.parametrize("change_word", [False, True])
def test_save_shorts_plan_checks_anatomy_3d_narration(tmp_path: Path, change_word: bool) -> None:
    project = create_long_form_project_fixture(tmp_path)
    board_path = project / "revisions/001/storyboard/storyboard.yaml"
    board = read_yaml(board_path)
    scene = board["scenes"][1]
    first, rest = scene["narration"].split(" ", 1)
    scene.update(
        visual="anatomy_3d", anatomy=None, beats=[],
        narration=f"{'Khác' if change_word else first}\n{rest}",
        anatomy3d={
            "template": "organ_zoom", "organs": ["liver"], "zoom_chain": ["Gan"],
            "beats": [{"line": 1, "tier": "Gan"}, {"line": 2, "tier": "Gan"}],
        },
    )
    write_yaml_atomic(board_path, board)
    if change_word:
        with pytest.raises(ValueError, match="S02 narration diverges from approved script"):
            _write_shorts(project, tmp_path, [_short_clip()])
    else:
        approve_gate(project, GateKind.MEDICAL, reviewer=REVIEWER, now=NOW)
        _write_shorts(project, tmp_path, [_short_clip()])
        assert shorts_plan_ready(project)


def test_save_shorts_plan_accepts_locked_94_point_8_second_clip(tmp_path: Path) -> None:
    project = create_long_form_project_fixture(tmp_path)
    revision = project / "revisions/001"
    board_path = revision / "storyboard/storyboard.yaml"
    board = read_yaml(board_path)
    board["scenes"][0]["duration_frames"] += 427
    board["scenes"][1]["start_frame"] += 427
    board["scenes"][1]["duration_frames"] += 427  # 1990 + 854 = 2844 frames including CTA.
    for scene in board["scenes"][2:]:
        scene["start_frame"] += 854
    write_yaml_atomic(board_path, board)
    approve_gate(project, GateKind.MEDICAL, reviewer=REVIEWER, now=NOW)
    clip_path = revision / "script/clip-plan.yaml"
    approval_path = revision / "reviews/medical-approval.yaml"
    locked_artifacts = clip_path.read_bytes(), approval_path.read_bytes()

    saved = _write_shorts(project, tmp_path, [_short_clip(target_seconds=95)])

    assert read_yaml(saved)["clips"][0]["target_seconds"] == 95
    mapped, = sync_shorts_plan_to_clip_plan(revision).clips
    assert (mapped.id, mapped.first_scene_id, mapped.last_scene_id) == ("CL01", "S01", "S02")
    assert (clip_path.read_bytes(), approval_path.read_bytes()) == locked_artifacts


def test_shorts_plan_rejects_range_outside_medically_locked_clip(tmp_path: Path) -> None:
    project = _approved_long_form(tmp_path)
    revision = project / "revisions/001"
    saved = _write_shorts(project, tmp_path, [_short_clip()])
    different_cut = _short_clip(end_scene_id="S03")
    with pytest.raises(ValueError, match="CL01: .*locked clip-plan"):
        _write_shorts(project, tmp_path, [different_cut])
    assert read_yaml(saved)["clips"][0]["end_scene_id"] == "S02"

    clip_path = revision / "script/clip-plan.yaml"
    changed_plan = read_yaml(clip_path)
    changed_plan["clips"][0]["last_scene_id"] = "S03"
    write_yaml_atomic(clip_path, changed_plan)
    with pytest.raises(ValueError, match="current medical approval"):
        _write_shorts(project, tmp_path, [different_cut])
    assert read_yaml(saved)["clips"][0]["end_scene_id"] == "S02"


def test_sync_shorts_plan_preserves_existing_cuts_created_before_lock_validation(tmp_path: Path) -> None:
    project = _approved_long_form(tmp_path)
    revision = project / "revisions/001"
    saved = _write_shorts(project, tmp_path, [_short_clip()])
    payload = read_yaml(saved)
    payload["clips"] = [_short_clip(end_scene_id="S03")]
    write_yaml_atomic(saved, payload)

    mapped, = sync_shorts_plan_to_clip_plan(revision).clips
    assert (mapped.first_scene_id, mapped.last_scene_id) == ("S01", "S03")


def test_sync_shorts_plan_to_clip_plan_maps_style_a_and_preserves_caveats(tmp_path: Path) -> None:
    project = _approved_long_form(tmp_path)
    revision = project / "revisions/001"
    _write_shorts(
        project,
        tmp_path,
        [
            {
                "id": "CL01",
                "title": "Muối và huyết áp chuẩn A",
                "hook_text": "Ăn mặn ảnh hưởng huyết áp ra sao?",
                "start_scene_id": "S01",
                "end_scene_id": "S02",
                "target_seconds": 70,
                "loop_bridge": "Xem tiếp phần đọc nhãn muối.",
                "caption": "Giảm muối giúp hạ huyết áp [claim:C01].",
                "safety_caveat": "Mức giảm khác nhau giữa từng người [claim:C02].",
                "safe_zone_checked": True,
                "mascot_max_width_percent": 25.0,
                "subtitle_position": "bottom_center",
                "hook_window_seconds": 1.5,
            },
            {
                "id": "CL03",
                "title": "Nêm nhạt dần",
                "hook_text": "Tập nêm nhạt không khó như bạn nghĩ.",
                "start_scene_id": "S05",
                "end_scene_id": "S06",
                "target_seconds": 83,
                "caption": "Thói quen giảm muối hằng ngày.",
                "safety_caveat": "Trao đổi bác sĩ nếu đang điều trị tăng huyết áp.",
                "safe_zone_checked": True,
            },
        ],
    )
    assert shorts_plan_ready(project) is True

    mapped = sync_shorts_plan_to_clip_plan(revision)
    assert [clip.id for clip in mapped.clips] == ["CL01", "CL03"]
    assert mapped.clips[0].first_scene_id == "S01"
    assert mapped.clips[0].last_scene_id == "S02"
    assert mapped.clips[0].mascot_max_width_percent == 25.0
    assert mapped.clips[0].subtitle_position == "bottom_center"
    assert mapped.clips[0].hook_window_seconds == 1.5
    assert mapped.clips[1].first_scene_id == "S05"
    assert mapped.clips[1].last_scene_id == "S06"
    assert mapped.clips[1].mascot_max_width_percent == 28.0
    assert mapped.clips[1].subtitle_position == "bottom_center"
    assert mapped.clips[1].hook_window_seconds == 2.0


def test_sync_shorts_plan_requires_medical_approval(tmp_path: Path) -> None:
    project = create_long_form_project_fixture(tmp_path)
    revision = project / "revisions/001"
    _write_shorts(
        project,
        tmp_path,
        [
            {
                "id": "CL01",
                "title": "Chưa duyệt cổng y khoa",
                "hook_text": "Hook ngắn",
                "start_scene_id": "S01",
                "end_scene_id": "S02",
                "target_seconds": 70,
                "caption": "Caption [claim:C01].",
                "safety_caveat": "Caveat [claim:C02].",
                "safe_zone_checked": True,
            }
        ],
    )
    with pytest.raises(ValueError, match="current medical approval"):
        sync_shorts_plan_to_clip_plan(revision)


def test_medical_gate_can_be_approved_when_shorts_plan_already_exists(tmp_path: Path) -> None:
    project = create_long_form_project_fixture(tmp_path)
    _write_shorts(
        project,
        tmp_path,
        [
            {
                "id": "CL01",
                "title": "Shorts có trước cổng y khoa",
                "hook_text": "Hook ngắn",
                "start_scene_id": "S01",
                "end_scene_id": "S02",
                "target_seconds": 70,
                "caption": "Caption [claim:C01].",
                "safety_caveat": "Caveat [claim:C02].",
                "safe_zone_checked": True,
            }
        ],
    )
    approve_gate(project, GateKind.MEDICAL, reviewer=REVIEWER, now=NOW)
    assert read_yaml(project / "project.yaml")["state"] == "medically_approved"
    assert sync_shorts_plan_to_clip_plan(project / "revisions/001").clips


def test_stale_shorts_plan_does_not_block_medical_gate_or_packet(tmp_path: Path) -> None:
    from healthvideo.workflows.review_html import render_medical_packet

    project = create_long_form_project_fixture(tmp_path)
    revision = project / "revisions/001"
    shorts = _write_shorts(
        project,
        tmp_path,
        [
            {
                "id": "CL01",
                "title": "Bản cũ",
                "hook_text": "Hook ngắn",
                "start_scene_id": "S01",
                "end_scene_id": "S02",
                "target_seconds": 70,
                "caption": "Caption [claim:C01].",
                "safety_caveat": "Caveat [claim:C02].",
                "safe_zone_checked": True,
            }
        ],
    )
    data = read_yaml(shorts)
    data["revision_hash"] = "stale-from-older-script"
    write_yaml_atomic(shorts, data)
    assert "CL01" in render_medical_packet(revision)
    approve_gate(project, GateKind.MEDICAL, reviewer=REVIEWER, now=NOW)
    assert read_yaml(project / "project.yaml")["state"] == "medically_approved"
    assert shorts_plan_ready(project) is False
    with pytest.raises(ValueError, match="revision_hash does not match"):
        sync_shorts_plan_to_clip_plan(revision)


def test_sync_shorts_plan_blocks_missing_caveat(tmp_path: Path) -> None:
    project = _approved_long_form(tmp_path, claim_on_s03=True)
    revision = project / "revisions/001"
    rev_hash = _revision_hash(revision)
    shorts_path = revision / SHORTS_PLAN_ARTIFACT
    shorts_path.parent.mkdir(parents=True, exist_ok=True)

    # S03..S04 contains C01, but misses caveat C02 (S02).
    missing_caveat_clip = {
        "id": "CL01",
        "title": "Thiếu caveat",
        "hook_text": "Hook",
        "start_scene_id": "S03",
        "end_scene_id": "S04",
        "target_seconds": 63,
        "caption": "Giảm muối [claim:C01].",
        "safety_caveat": "Mức giảm khác nhau.",
        "safe_zone_checked": True,
    }
    with pytest.raises(ValueError, match="CL01: claim C01 requires caveat C02"):
        _write_shorts(project, tmp_path, [missing_caveat_clip])
    write_yaml_atomic(
        shorts_path,
        {"schema_version": "1.0", "revision_hash": rev_hash, "clips": [missing_caveat_clip]},
    )
    with pytest.raises(ValueError, match="CL01: claim C01 requires caveat C02"):
        sync_shorts_plan_to_clip_plan(revision)


def test_save_and_sync_shorts_plan_reject_duration_over_180_seconds(tmp_path: Path) -> None:
    project = _approved_long_form(tmp_path)
    revision = project / "revisions/001"
    shorts_path = revision / SHORTS_PLAN_ARTIFACT
    too_long_clip = _short_clip(end_scene_id="S06", target_seconds=180)
    error = "CL01: duration 5590 frames exceeds maximum 5400 frames"
    with pytest.raises(ValueError, match=error):
        _write_shorts(project, tmp_path, [too_long_clip])
    assert not shorts_path.exists()
    shorts_path.parent.mkdir(parents=True, exist_ok=True)
    write_yaml_atomic(
        shorts_path,
        {"revision_hash": _revision_hash(revision), "clips": [too_long_clip]},
    )
    with pytest.raises(ValueError, match=error):
        sync_shorts_plan_to_clip_plan(revision)
    assert not shorts_plan_ready(project)
    with pytest.raises(ValidationError, match="target_seconds"):
        _write_shorts(project, tmp_path, [_short_clip(target_seconds=181)])


def test_save_shorts_plan_accepts_locked_clip_under_45_seconds(tmp_path: Path) -> None:
    project = create_long_form_project_fixture(tmp_path)
    revision = project / "revisions/001"
    clip_path = revision / "script/clip-plan.yaml"
    clip_plan = read_yaml(clip_path)
    clip_plan["clips"][2]["first_scene_id"] = "S06"  # 300 frames + 90 CTA frames.
    write_yaml_atomic(clip_path, clip_plan)
    approve_gate(project, GateKind.MEDICAL, reviewer=REVIEWER, now=NOW)

    _write_shorts(project, tmp_path, [
        _short_clip(id="CL03", start_scene_id="S06", end_scene_id="S06", target_seconds=13),
    ])
    mapped, = sync_shorts_plan_to_clip_plan(revision).clips
    assert (mapped.first_scene_id, mapped.last_scene_id) == ("S06", "S06")


def test_sync_shorts_plan_blocks_narration_drift_and_tampered_style_a(tmp_path: Path) -> None:
    project = _approved_long_form(tmp_path)
    revision = project / "revisions/001"
    _write_shorts(
        project,
        tmp_path,
        [
            {
                "id": "CL01",
                "title": "Hợp lệ ban đầu",
                "hook_text": "Hook",
                "start_scene_id": "S01",
                "end_scene_id": "S02",
                "target_seconds": 70,
                "caption": "Giảm muối [claim:C01].",
                "safety_caveat": "Mức giảm khác nhau [claim:C02].",
                "safe_zone_checked": True,
            }
        ],
    )

    # Tampering storyboard narration invalidates both medical approval and hash.
    sb_path = revision / "storyboard/storyboard.yaml"
    sb = read_yaml(sb_path)
    sb["scenes"][0]["narration"] = "Lời đọc bị tự ý sửa sau cổng y khoa."
    write_yaml_atomic(sb_path, sb)
    with pytest.raises(ValueError, match="current medical approval"):
        sync_shorts_plan_to_clip_plan(revision)

    # Even without requiring medical approval, narration drift against script.yaml is blocked.
    shorts_path = revision / SHORTS_PLAN_ARTIFACT
    shorts_data = read_yaml(shorts_path)
    shorts_data["revision_hash"] = _revision_hash(revision)
    write_yaml_atomic(shorts_path, shorts_data)
    with pytest.raises(ValueError, match="narration diverges from approved script"):
        sync_shorts_plan_to_clip_plan(revision, require_medical_approval=False)

    # Style A constraints reject out-of-spec values.
    base = shorts_data["clips"][0]
    with pytest.raises(ValidationError):
        ShortClipSpec.model_validate({**base, "mascot_max_width_percent": 35.0})
    with pytest.raises(ValidationError):
        ShortClipSpec.model_validate({**base, "subtitle_position": "top_left"})
    with pytest.raises(ValidationError):
        ShortClipSpec.model_validate({**base, "hook_window_seconds": 2.5})


@pytest.mark.parametrize("same_subject", [True, False])
def test_ready_and_diagnosis_validate_clip_semantics(tmp_path: Path, same_subject: bool) -> None:
    from healthvideo.workflows.runner import _shorts_plan_validation_problem

    project = _approved_long_form(tmp_path)
    revision = project / "revisions/001"
    board_path = revision / "storyboard/storyboard.yaml"
    board = read_yaml(board_path)
    # Three mechanisms in the whole long form do not trigger its four-subject rule.
    board["scenes"][4].update(visual="whiteboard", anatomy=None, beats=[])
    if same_subject:
        board["scenes"][3]["anatomy"]["subject"] = board["scenes"][2]["anatomy"]["subject"]
    write_yaml_atomic(board_path, board)
    # Seed a synthetic approval matching this regression fixture's artifacts.
    from healthvideo.workflows.gate_review import (
        hash_reviewed_artifacts,
        medical_reviewed_paths,
    )

    approval_path = revision / "reviews/medical-approval.yaml"
    approval = read_yaml(approval_path)
    approval["artifact_hashes"] = hash_reviewed_artifacts(medical_reviewed_paths(revision))
    write_yaml_atomic(approval_path, approval)
    target = revision / SHORTS_PLAN_ARTIFACT
    write_yaml_atomic(target, {
        "revision_hash": _revision_hash(revision),
        "clips": [{"id": "CL02", "title": "Synthetic clip", "hook_text": "Hook",
                   "start_scene_id": "S03", "end_scene_id": "S04", "target_seconds": 63,
                   "caption": "Caption", "safety_caveat": "Caveat", "safe_zone_checked": True}],
    })
    assert shorts_plan_ready(project) is (not same_subject)
    problem = _shorts_plan_validation_problem(project)
    if same_subject:
        assert "CL02" in problem
        assert "ít nhất 2 anatomy.subject" in problem
        with pytest.raises(ValueError, match="CL02"):
            save_shorts_plan(project, target)
    else:
        assert problem is None
        approval_path.unlink()
        assert shorts_plan_ready(project) is False
        assert "current medical approval" in _shorts_plan_validation_problem(project)


def test_shorts_plan_ready_missing_file(tmp_path: Path) -> None:
    project = _approved_long_form(tmp_path)
    assert shorts_plan_ready(project) is False


def test_shorts_plan_ready_read_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from healthvideo.workflows import shorts_plan

    project = _approved_long_form(tmp_path)

    def unreadable(*args, **kwargs):
        raise OSError("temporary read failure")

    monkeypatch.setattr(shorts_plan, "_project", unreadable)
    assert shorts_plan_ready(project) is False


def test_shorts_plan_waits_for_current_approval(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from healthvideo.domain.project_v2 import WorkflowState
    from healthvideo.domain.queue import QueueEntry
    from healthvideo.storage.queue import add_to_queue
    from healthvideo.workflows import runner, shorts_plan

    project = _approved_long_form(tmp_path)
    revision = project / "revisions/001"
    approval = revision / "reviews/medical-approval.yaml"
    assert shorts_plan.missing_dependencies(project) == ()

    # Missing medical approval -> missing_dependencies reports it & runner waits before invoking agent.
    approval.unlink()
    assert "reviews/medical-approval.yaml" in shorts_plan.missing_dependencies(project)

    add_to_queue(tmp_path, QueueEntry(slug=project.name, title="Test", question="Test?", added="2026-11-28"))
    calls: list[str] = []

    def unexpected_invoke(*args, **kwargs):
        calls.append(kwargs.get("step", ""))
        raise AssertionError("shorts_plan must wait for current medical approval before invoking agent")

    monkeypatch.setattr(runner, "next_step", lambda _: "shorts_plan")
    deps = runner.RunDeps(
        create_project=lambda *a: project,
        read_state=lambda _: WorkflowState.MEDICALLY_APPROVED,
        reject_note=lambda _: None,
        python_steps={},
        invoke=unexpected_invoke,
        changed_code_paths=lambda _: [],
        shorts_plan_ready=lambda _: False,
        posts_ready=lambda _: True,
        visual_review_pending=lambda _: False,
    )
    report = runner.run_queue(tmp_path, deps, once=True)
    assert calls == []
    assert report.blocked == [project.name]
    assert report.outcomes[project.name] == ["waiting_dependency"]
    blocked = (tmp_path / "topics/logs" / project.name / "blocked.txt").read_text(encoding="utf-8")
    assert "reviews/medical-approval.yaml" in blocked
