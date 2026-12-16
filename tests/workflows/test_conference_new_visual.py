"""Tests for Brief 3D.22: needs_new_visual routing, V2 recovery, V3 3D topic check, and guardrails."""

from __future__ import annotations

import json
import os
import time
from datetime import date
from pathlib import Path

import pytest
from PIL import Image

from healthvideo.agents import AgentResult
from healthvideo.domain.hook_outro import OUTRO_TEXT
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.domain.quality_standards import (
    anatomy_topic_mismatch_findings,
    validate_r5_contract,
)
from healthvideo.domain.queue import QueueEntry
from healthvideo.domain.script import Script
from healthvideo.domain.storyboard import Storyboard
from healthvideo.render.quality import measure_r5_quality, validate_r5_quality
from healthvideo.storage.files import read_yaml, sha256_file, write_yaml_atomic
from healthvideo.storage.project_layout import resolve_project_layout
from healthvideo.storage.queue import add_to_queue
from healthvideo.workflows import case_conference as cc
from healthvideo.workflows import (
    conference_run,
    decision,
    doctor_questions,
    gate_review,
    holds,
    incidents,
    product_review,
    repair_service,
    runner,
    visual_review,
)
from healthvideo.workflows.produce import _ensure_v2_medical_approval_current
from tests.helpers import (
    align_fixture_script,
    create_v2_project_fixture,
    legacy_doctor_question,
)
from tests.test_flux import illustration_record

BOARD = "storyboard/storyboard.yaml"
SKIN_NEEDLE_NARRATION = "Lớp ngoài của da gọi là biểu bì.\nĐầu kim xuyên qua da tới trung bì."
ESOPHAGUS_NARRATION = "Xương cá mắc ở chỗ hẹp thực quản.\nVị trí ngay gần cung động mạch chủ."
LIVER_NARRATION = "Đây là lá gan.\nNhìn vào mạch máu."


def _write_png(path: Path, color: tuple[int, int, int] = (230, 235, 240)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 64), color).save(path, format="PNG")


def _write_parts(revision: Path, board: dict) -> None:
    for scene in board["scenes"]:
        write_yaml_atomic(revision / f"storyboard/parts/{scene['id']}.yaml", {**scene, "status": "ok"})


def _write_render(
    project: Path,
    revision: Path,
    *,
    version: int = 1,
    pending: bool = True,
    stale: bool = False,
) -> str:
    (revision / "renders").mkdir(parents=True, exist_ok=True)
    pron_sha = product_review.current_pronunciation_sha256(revision) or "pron-sha"
    manifest_path = revision / product_review.RENDER_MANIFEST
    manifest_path.write_text(
        json.dumps(
            {
                "version": version,
                "input_hash": f"{version:064d}",
                "pronunciation_sha256": pron_sha,
            }
        ),
        encoding="utf-8",
    )
    video_path = revision / "renders/video.mp4"
    video_path.write_bytes(f"rendered-mp4-v{version}".encode())
    if pending:
        product_review.hold(revision, f"{version:064d}")
    else:
        (revision / product_review.PENDING).unlink(missing_ok=True)
    t_source_ns = time.time_ns() - 600_000_000_000
    t_render_ns = time.time_ns() - 60_000_000_000
    if stale:
        t_source_ns, t_render_ns = t_render_ns, t_source_ns
    for path in [*revision.rglob("*.yaml"), project / "project.yaml"]:
        if path.is_file():
            os.utime(path, ns=(t_source_ns, t_source_ns))
    for path in (video_path, manifest_path):
        os.utime(path, ns=(t_render_ns, t_render_ns))
    return product_review.render_hash(project)


def _register_illustration(
    revision: Path,
    rel_path: str,
    *,
    prompt: str = "Bát cơm trắng trên bàn ăn tối giản.",
    scenes: list[str],
    round_no: int = 1,
    locked: bool = False,
) -> tuple[dict, dict]:
    _write_png(revision / rel_path)
    cand_rel = rel_path.replace("assets/illustrations/", "assets/illustrations/candidates/").replace(
        ".png", "-1.png"
    )
    _write_png(revision / cand_rel, (210, 220, 230))
    manifest_path = revision / "assets/asset-manifest.yaml"
    manifest = read_yaml(manifest_path)
    manifest["assets"].append(
        {
            **illustration_record(),
            "path": rel_path,
            "prompt": prompt,
            "classification_reason": "Decorative illustration",
        }
    )
    write_yaml_atomic(manifest_path, manifest)
    asset_entry = {
        "path": rel_path,
        "scenes": scenes,
        "round": round_no,
        "prompt": prompt,
        "candidates": [{"path": cand_rel, "sha256": sha256_file(revision / cand_rel)}],
        "selected": cand_rel,
        "locked": locked,
    }
    return manifest, asset_entry


def _write_visual_complete(revision: Path, board: dict, candidates_assets: list[dict]) -> None:
    from healthvideo.domain.asset_manifest import AssetKind, load_asset_manifest

    manifest = load_asset_manifest(revision / "assets/asset-manifest.yaml").assets
    sb_model = Storyboard.model_validate(board, context={"allow_legacy_render_parity": True})
    refs = {ref.path for scene in sb_model.scenes for ref in scene.visual_assets}
    illustrations = [a for a in manifest if a.kind is AssetKind.ILLUSTRATION and a.path in refs]
    recipes_sha = visual_review._illustrated_recipes_hash(sb_model, illustrations, 1080, 1920)
    sheet_rel = "reviews/visual/contact-sheet.png"
    _write_png(revision / sheet_rel)
    write_yaml_atomic(
        revision / visual_review.CANDIDATES,
        {
            "recipes_sha256": recipes_sha,
            "contact_sheet": {"path": sheet_rel, "sha256": sha256_file(revision / sheet_rel)},
            "assets": candidates_assets,
        },
    )
    review_scenes = []
    inspected = [sheet_rel]
    for item in candidates_assets:
        inspected.append(item["selected"])
        for sid in item["scenes"]:
            review_scenes.append(
                {
                    "scene": sid,
                    "decision": "select",
                    "selected": item["selected"],
                    "reason": "Hình trang trí đạt chuẩn.",
                    "layout_issues": [],
                }
            )
    write_yaml_atomic(
        revision / visual_review.REPORT,
        {
            "candidate_index_sha256": sha256_file(revision / visual_review.CANDIDATES),
            "inspected_images": inspected,
            "scenes": review_scenes,
        },
    )
    cand_data = read_yaml(revision / visual_review.CANDIDATES)
    cand_data["review_sha256"] = sha256_file(revision / visual_review.REPORT)
    write_yaml_atomic(revision / visual_review.CANDIDATES, cand_data)
    assert visual_review.review_complete(revision)


def _approve_medical(project: Path) -> Path:
    revision = project / "revisions/001"
    approval_path = revision / gate_review.MEDICAL_APPROVAL_ARTIFACT
    write_yaml_atomic(
        approval_path,
        {
            "kind": "medical",
            "reviewer": "BS An",
            "reviewed_at": "2026-12-05T01:00:00Z",
            "artifact_hashes": gate_review.hash_reviewed_artifacts(gate_review.medical_reviewed_paths(revision)),
        },
    )
    manifest_path = project / "project.yaml"
    write_yaml_atomic(
        manifest_path,
        {**read_yaml(manifest_path), "state": WorkflowState.PRODUCTION_IN_PROGRESS.value},
    )
    return approval_path


def _make_r5_board(
    scene_id: str,
    narration: str,
    anatomy3d_spec: dict | None = None,
    *,
    visual: str = "anatomy_3d",
    anatomy: dict | None = None,
) -> tuple[Storyboard, Script]:
    line_id = "L09"
    hook_word = narration.split()[0]
    lines = [
        {"id": line_id, "text": narration, "delivery": {"intent": "explain"}},
        {"id": "OUTRO", "text": OUTRO_TEXT, "purpose": "outro", "delivery": {"intent": "thank"}},
    ]
    scene_payload: dict = {
        "id": scene_id,
        "start_frame": 0,
        "duration_frames": 600,
        "script_line_id": line_id,
        "narration": narration,
        "visual": visual,
    }
    if anatomy3d_spec is not None:
        scene_payload["anatomy3d"] = anatomy3d_spec
    if anatomy is not None:
        scene_payload["anatomy"] = anatomy
    if visual != "anatomy_3d":
        scene_payload["shots"] = [
            {
                "id": "SH09",
                "kind": "story",
                "tier": None,
                "component": "TakeawayCard",
                "asset_paths": [],
                "question_ids": ["Q1"],
                "start": {"kind": "scene_start"},
                "end": {"kind": "scene_end"},
                "actions": [],
                "text_windows": [
                    {
                        "kind": "takeaway",
                        "text": "Tóm tắt",
                        "start": {"kind": "scene_start"},
                        "end": {"kind": "scene_end"},
                    }
                ],
            }
        ]
    outro_tokens = OUTRO_TEXT.split()
    outro_words = [
        {
            "text": tok,
            "start_frame": round(idx * 90 / len(outro_tokens)),
            "end_frame": round((idx + 1) * 90 / len(outro_tokens)),
        }
        for idx, tok in enumerate(outro_tokens)
    ]
    outro_scene = {
        "id": "OUTRO",
        "start_frame": 600,
        "duration_frames": 90,
        "script_line_id": "OUTRO",
        "narration": OUTRO_TEXT,
        "words": outro_words,
        "visual": "brand_outro",
        "shots": [
            {
                "id": "SH_OUTRO",
                "kind": "credit",
                "tier": None,
                "component": "CreditCard",
                "asset_paths": [],
                "question_ids": ["Q2"],
                "start": {"kind": "scene_start"},
                "end": {"kind": "scene_end"},
                "actions": [],
                "text_windows": [],
            }
        ],
    }
    board = Storyboard.model_validate(
        {
            "title": "R5 Topic Test",
            "quality_profile": "r5_v1",
            "r5_contract": {
                "questions": [
                    {"id": "Q1", "text": hook_word, "hook_line_id": line_id, "answer_line_ids": [line_id]},
                    {"id": "Q2", "text": hook_word, "hook_line_id": line_id, "answer_line_ids": ["OUTRO"]},
                ],
                "blocks": [
                    {
                        "id": "B1",
                        "line_ids": [line_id, "OUTRO"],
                        "question_ids": ["Q1", "Q2"],
                        "takeaway_line_id": "OUTRO",
                        "professional_update": True,
                    }
                ],
            },
            "scenes": [scene_payload, outro_scene],
        }
    )
    script = Script.model_validate({"title": "R5 Topic Test", "language": "vi", "lines": lines})
    return board, script


# ---------------------------------------------------------------------------
# Group 1: PYH-002 fixture (PR-01, S01-S04, needs_new_visual)
# ---------------------------------------------------------------------------


def test_pyh_002_needs_new_visual_routes_to_storyboard_director_and_rebuilds(tmp_path: Path) -> None:
    add_to_queue(
        tmp_path,
        QueueEntry(slug="muoi-va-huyet-ap-v2", title="PYH-002", question="Q?", added=date(2026, 12, 5)),
    )
    project = create_v2_project_fixture(tmp_path / "projects")
    revision = project / "revisions/001"
    board = read_yaml(revision / BOARD)
    shared_path = "assets/illustrations/dining-table-rice.png"
    for scene in board["scenes"]:
        sid = scene["id"]
        if sid in {"S01", "S02", "S04"}:
            scene.pop("evidence_highlight", None)
            scene.pop("anatomy", None)
            scene.pop("beats", None)
            scene.update(
                visual="whiteboard",
                on_screen_text=f"Bát cơm {sid}",
                visual_assets=[{"path": shared_path, "role": "whiteboard"}],
            )
        elif sid == "S03":
            scene.pop("evidence_highlight", None)
            scene.update(
                visual="comparison",
                anatomy={"subject": "heart", "state": "normal", "motion": "Nhịp cơ chế S03"},
                beats=[{"at": 0, "focus": "overview"}, {"at": 1, "focus": None}],
            )
    write_yaml_atomic(revision / BOARD, board)
    align_fixture_script(revision, board)
    board = read_yaml(revision / BOARD)
    _write_parts(revision, board)
    _, shared_entry = _register_illustration(revision, shared_path, scenes=["S01", "S02", "S04"])
    _write_visual_complete(revision, board, [shared_entry])
    approval_path = _approve_medical(project)
    approval_before = approval_path.read_bytes()
    script_before = (revision / "script/script.yaml").read_bytes()
    render_sha = _write_render(project, revision, version=1, pending=True, stale=False)
    write_yaml_atomic(
        revision / product_review.LOG,
        {
            "rounds": [
                {
                    "round": 1,
                    "passed": False,
                    "render_sha256": render_sha,
                    "summary": "Cần chỉnh hình trình bày.",
                    "scores": dict.fromkeys(product_review.CRITERIA, 6),
                    "issues": [
                        {
                            "issue_id": "PR-01",
                            "at": "S01–S04",
                            "criterion": "hinh_khop_loi",
                            "kind": "needs_new_visual",
                            "problem": "S01, S02, S04 dùng chung bát cơm; S03 thiếu hình riêng.",
                            "fix": "Tách bố cục và đổi hình trình bày khác cho S01–S04.",
                            "fixable": False,
                        }
                    ],
                }
            ]
        },
    )

    company = decision._company()
    work = conference_run.pending(tmp_path, resolve_project_layout(project), company)
    assert work is not None and work.issue["issue_id"] == "PR-01"
    conference_run.run(
        tmp_path,
        project,
        work,
        company,
        lambda *a, **kw: pytest.fail("Không được gọi agent khi tự chuyển storyboard_director"),
    )

    assert doctor_questions.open_question(tmp_path, project.name) is None
    assert not incidents.open_tickets(tmp_path)
    action = decision.next_action(tmp_path, project.name)
    assert (action.kind, action.step, action.role) == ("run", "revise_product", "storyboard_director")
    for sid in ("S01", "S02", "S03", "S04"):
        part = read_yaml(revision / f"storyboard/parts/{sid}.yaml")
        assert part["status"] == "invalid"
        assert "PR-01" in part["validation_error"]
    assert read_yaml(revision / "storyboard/parts/S05.yaml")["status"] == "ok"
    assert approval_path.read_bytes() == approval_before
    assert (revision / "script/script.yaml").read_bytes() == script_before

    calls: list[tuple[str, str | None]] = []
    board_before = read_yaml(revision / BOARD)
    guidance_path = tmp_path / "topics/logs" / project.name / "leader-guidance.yaml"

    def invoke(slots, prompt, *, role, step, log_dir, **_kwargs):
        calls.append((step, role))
        assert (step, role) == ("revise_product", "storyboard_director")
        guide = read_yaml(guidance_path)
        assert guide["source"] == cc.STATION
        assert guide["role"] == "storyboard_director"
        assert guide["scenes"] == ["S01", "S02", "S03", "S04"]
        assert "PR-01" in prompt
        current = read_yaml(revision / BOARD)
        for scene in current["scenes"]:
            if scene["id"] == "S01":
                scene["on_screen_text"] = "Bữa cơm mở đầu riêng"
            elif scene["id"] in {"S02", "S04"}:
                scene["visual_assets"] = []
                scene["on_screen_text"] = "Minh họa tách biệt"
            elif scene["id"] == "S03":
                scene["anatomy"]["motion"] = "Chuyển động minh họa mới"
        write_yaml_atomic(revision / BOARD, current)
        return AgentResult(slots[0].cli, True, False, log_dir / "revise.log")

    def produce(path: Path) -> None:
        assert path == project
        calls.append(("produce", None))
        assert (revision / product_review.REBUILD_MARKER).is_file()
        assert not (revision / product_review.PENDING).exists()
        renewed = _ensure_v2_medical_approval_current(revision)
        assert renewed.reviewer == "BS An"
        _write_render(project, revision, version=2, pending=True, stale=False)

    deps = runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda path: resolve_project_layout(path).manifest.state,
        reject_note=lambda _: None,
        python_steps={"produce": produce},
        changed_code_paths=lambda _: [],
        invoke=invoke,
        visual_review_pending=lambda _: False,
    )
    report = runner.run_queue(tmp_path, deps, once=True)
    assert not report.blocked, holds.read(holds.path_for(tmp_path, project.name), "block")
    assert calls == [("revise_product", "storyboard_director"), ("produce", None)]

    board_after = read_yaml(revision / BOARD)
    assert board_after["scenes"][4] == board_before["scenes"][4]
    for before_sc, after_sc in zip(board_before["scenes"][:4], board_after["scenes"][:4], strict=True):
        assert after_sc["narration"] == before_sc["narration"]
        assert after_sc.get("claim_id") == before_sc.get("claim_id")

    next_act = decision.next_action(tmp_path, project.name)
    assert (next_act.step, next_act.role) == ("product_review", "product_critic")
    pending_conf = conference_run.pending(tmp_path, resolve_project_layout(project), company)
    assert pending_conf is not None
    assert "PR-01" in conference_run.review_note(pending_conf)


# ---------------------------------------------------------------------------
# Group 2: PYH-006 fixture (PR1-01, S09-S12, anatomy_animation & anatomy_3d)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("visual_kind", ["anatomy_animation", "anatomy_3d"])
def test_pyh_006_safety_needs_new_visual_routes_to_storyboard_director(
    tmp_path: Path, visual_kind: str
) -> None:
    add_to_queue(
        tmp_path,
        QueueEntry(slug="muoi-va-huyet-ap-v2", title="PYH-006", question="Q?", added=date(2026, 12, 5)),
    )
    project = create_v2_project_fixture(tmp_path / "projects")
    revision = project / "revisions/001"
    board = read_yaml(revision / BOARD)
    scenes: list[dict] = []
    frame = 0
    for idx in range(9, 13):
        sid = f"S{idx:02d}"
        dur = 150
        entry: dict = {
            "id": sid,
            "start_frame": frame,
            "duration_frames": dur,
            "script_line_id": f"L{idx:02d}",
            "narration": SKIN_NEEDLE_NARRATION,
            "claim_id": "C01",
            "source_marker": "[1]",
            "visual": visual_kind,
        }
        if visual_kind == "anatomy_animation":
            subj = "esophagus_wall_penetration" if idx < 12 else "esophagus_aortic_arch_impaction"
            entry["anatomy"] = {"subject": subj, "state": "diseased", "severity": 0.6, "motion": "Đâm kim"}
            entry["beats"] = [{"at": 0, "focus": "overview"}, {"at": 1, "focus": None}]
        else:
            entry["anatomy3d"] = {
                "template": "organ_zoom",
                "organs": ["esophagus"],
                "zoom_chain": ["Cơ thể", "Thực quản"],
                "beats": [{"line": 1, "tier": "Cơ thể"}, {"line": 2, "tier": "Thực quản"}],
                "labels": [{"line": 2, "text": "Mũi xương", "anchor": "esophagus_narrow_aortic"}],
            }
        scenes.append(entry)
        frame += dur
    scenes.append(
        {
            "id": "S13",
            "start_frame": frame,
            "duration_frames": 1500,
            "script_line_id": "L13",
            "narration": " ".join(["Hàng rào da bảo vệ cơ thể."] * 25),
            "claim_id": "C01",
            "source_marker": "[1]",
            "visual": "evidence_highlight",
            "evidence_highlight": board["scenes"][0]["evidence_highlight"],
        }
    )
    frame += 1500
    outro = {**board["scenes"][-1], "start_frame": frame}
    scenes.append(outro)
    board["scenes"] = scenes
    write_yaml_atomic(revision / BOARD, board)
    align_fixture_script(revision, board)
    board = read_yaml(revision / BOARD)
    _write_parts(revision, board)
    approval_path = _approve_medical(project)
    approval_before = approval_path.read_bytes()
    render_sha = _write_render(project, revision, version=1, pending=True, stale=False)
    write_yaml_atomic(
        revision / product_review.LOG,
        {
            "rounds": [
                {
                    "round": 1,
                    "passed": False,
                    "render_sha256": render_sha,
                    "summary": "Cần chỉnh hình trình bày.",
                    "scores": dict.fromkeys(product_review.CRITERIA, 6),
                    "issues": [
                        {
                            "issue_id": "PR1-01",
                            "at": "S09–S12",
                            "criterion": "hinh_khop_loi",
                            "kind": "needs_new_visual",
                            "blocking_safety": True,
                            "problem": "Cảnh da và kim tiêm lại hiển thị mô hình thực quản.",
                            "fix": "Đổi preset và nhãn giải phẫu khớp đúng da và kim tiêm.",
                            "fixable": False,
                        }
                    ],
                }
            ]
        },
    )

    company = decision._company()
    work = conference_run.pending(tmp_path, resolve_project_layout(project), company)
    assert work is not None and work.blocking_safety is True
    conference_run.run(
        tmp_path,
        project,
        work,
        company,
        lambda *a, **kw: pytest.fail("Không được gọi agent cho needs_new_visual không có FLUX"),
    )

    assert doctor_questions.open_question(tmp_path, project.name) is None
    assert not incidents.open_tickets(tmp_path)
    action = decision.next_action(tmp_path, project.name)
    assert (action.kind, action.step, action.role) == ("run", "revise_product", "storyboard_director")

    for sid in ("S09", "S10", "S11", "S12"):
        assert read_yaml(revision / f"storyboard/parts/{sid}.yaml")["status"] == "invalid"
    assert read_yaml(revision / "storyboard/parts/S13.yaml")["status"] == "ok"

    saved_conf = holds.read(holds.path_for(tmp_path, project.name), "conferences")[work.request.conference_id]
    decision_action = saved_conf["decision"]["action"]
    assert "Giữ nguyên lời đọc, claim và các khóa y khoa" in decision_action
    if visual_kind == "anatomy_3d":
        assert "anatomy_3d" in decision_action and "preset và nhãn 3D" in decision_action
    else:
        assert "preset và nhãn" in decision_action
    assert approval_path.read_bytes() == approval_before

    calls: list[tuple[str, str | None]] = []

    def invoke(slots, prompt, *, role, step, log_dir, **_kwargs):
        calls.append((step, role))
        assert (step, role) == ("revise_product", "storyboard_director")
        if visual_kind == "anatomy_3d":
            assert "preset và nhãn 3D" in prompt
        else:
            assert "preset và nhãn" in prompt
        current = read_yaml(revision / BOARD)
        for sc in current["scenes"]:
            if sc["id"] in {"S09", "S10", "S11", "S12"}:
                if visual_kind == "anatomy_3d":
                    sc["anatomy3d"] = {
                        "template": "organ_zoom",
                        "organs": ["skin"],
                        "zoom_chain": ["Cơ thể", "Da"],
                        "beats": [{"line": 1, "tier": "Cơ thể"}, {"line": 2, "tier": "Da"}],
                        "labels": [],
                    }
                else:
                    subj = "artery_cross_section" if sc["id"] != "S12" else "heart"
                    sc["anatomy"] = {"subject": subj, "state": "normal", "motion": "Đổi preset giải phẫu"}
                    sc["beats"] = [{"at": 0, "focus": "overview"}, {"at": 1, "focus": None}]
        write_yaml_atomic(revision / BOARD, current)
        return AgentResult(slots[0].cli, True, False, log_dir / "revise.log")

    def produce(_path: Path) -> None:
        calls.append(("produce", None))
        _ensure_v2_medical_approval_current(revision)
        _write_render(project, revision, version=2, pending=True, stale=False)

    deps = runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda path: resolve_project_layout(path).manifest.state,
        reject_note=lambda _: None,
        python_steps={"produce": produce},
        changed_code_paths=lambda _: [],
        invoke=invoke,
        visual_review_pending=lambda _: False,
    )
    report = runner.run_queue(tmp_path, deps, once=True)
    assert not report.blocked, holds.read(holds.path_for(tmp_path, project.name), "block")
    assert calls == [("revise_product", "storyboard_director"), ("produce", None)]

    next_act = decision.next_action(tmp_path, project.name)
    assert (next_act.step, next_act.role) == ("product_review", "product_critic")
    pending_conf = conference_run.pending(tmp_path, resolve_project_layout(project), company)
    assert pending_conf is not None and "PR1-01" in conference_run.review_note(pending_conf)


def test_single_scene_flux_regression_reopens_via_art_director(tmp_path: Path) -> None:
    project = create_v2_project_fixture(tmp_path / "projects")
    revision = project / "revisions/001"
    board = read_yaml(revision / BOARD)
    s09_asset = "assets/illustrations/s09-skin.png"
    board["scenes"][0].pop("evidence_highlight", None)
    board["scenes"][0].update(
        id="S09",
        visual="whiteboard",
        on_screen_text="Hàng rào da",
        visual_assets=[{"path": s09_asset, "role": "whiteboard"}],
    )
    write_yaml_atomic(revision / BOARD, board)
    align_fixture_script(revision, board)
    board = read_yaml(revision / BOARD)
    _, asset_entry = _register_illustration(revision, s09_asset, scenes=["S09"])
    _write_visual_complete(revision, board, [asset_entry])
    _approve_medical(project)
    render_sha = _write_render(project, revision, version=1, pending=True, stale=False)
    write_yaml_atomic(
        revision / product_review.LOG,
        {
            "rounds": [
                {
                    "round": 1,
                    "passed": False,
                    "render_sha256": render_sha,
                    "summary": "Cần chỉnh hình trình bày.",
                    "scores": dict.fromkeys(product_review.CRITERIA, 6),
                    "issues": [
                        {
                            "issue_id": "PR1-09",
                            "at": "S09",
                            "criterion": "hinh_khop_loi",
                            "kind": "needs_new_visual",
                            "problem": "Cần góc nhìn khác cho hình minh họa da ở S09.",
                            "fix": "Sinh hình trang trí góc nhìn cận hơn cho S09.",
                            "fixable": False,
                        }
                    ],
                }
            ]
        },
    )

    company = decision._company()
    work = conference_run.pending(tmp_path, resolve_project_layout(project), company)
    assert work is not None
    assert work.request.roles["art_director"].can_generate is True
    assert work.request.roles["art_director"].can_edit == [s09_asset]

    def invoke(slots, _prompt, *, role, log_dir, **_kwargs):
        folder = work.output_dir(project)
        if role == "coordinator_senior":
            write_yaml_atomic(
                folder / "record.yaml",
                {
                    "conference_id": work.request.conference_id,
                    "positions": [read_yaml(folder / f"position-{owner}.yaml") for owner in work.request.roles],
                    "decision": {
                        "kind": "assign",
                        "owner_role": "art_director",
                        "action": "Mở lại FLUX cho S09.",
                        "targets": [s09_asset],
                        "close_criteria": ["Có hình mới cho S09"],
                    },
                },
            )
        else:
            write_yaml_atomic(folder / f"position-{role}.yaml", {"role": role, "proposal": "Mở lại S09."})
        return AgentResult(slots[0].cli, True, False, log_dir / "conf.log")

    conference_run.run(tmp_path, project, work, company, invoke)
    followup = conference_run.pending(tmp_path, resolve_project_layout(project), company)
    assert followup is not None and followup.role == "art_director"
    conference_run.run(
        tmp_path,
        project,
        followup,
        company,
        lambda *a, **kw: pytest.fail("Bước mở lại FLUX không cần gọi agent"),
    )

    candidates_after = read_yaml(revision / visual_review.CANDIDATES)
    reopened, = candidates_after["assets"]
    assert reopened["path"] == s09_asset and reopened["scenes"] == ["S09"]
    assert reopened["round"] == 2
    assert reopened["candidates"] == []
    assert reopened["selected"] is None
    assert (revision / product_review.REBUILD_MARKER).is_file()

    # A fresh candidate and contact sheet alone cannot make the old cut reviewable.
    new_cand = "assets/illustrations/candidates/s09-skin-2.png"
    _write_png(revision / new_cand, (200, 210, 220))
    reopened["candidates"] = [{"path": new_cand, "sha256": sha256_file(revision / new_cand)}]
    sheet_rel = "reviews/visual/contact-sheet-r2.png"
    _write_png(revision / sheet_rel)
    candidates_after["contact_sheet"] = {"path": sheet_rel, "sha256": sha256_file(revision / sheet_rel)}
    write_yaml_atomic(revision / visual_review.CANDIDATES, candidates_after)

    assert product_review.rebuild_requested(revision)
    next_act = decision.next_action(tmp_path, project.name)
    assert (next_act.kind, next_act.step, next_act.role) == ("run", "produce", "factory")

    # The preview is ready for visual selection, before the final cut goes to the product critic.
    assert _write_render(project, revision, version=2, pending=False) != render_sha
    assert not product_review.rebuild_requested(revision)
    next_act = decision.next_action(tmp_path, project.name)
    assert (next_act.kind, next_act.step, next_act.role) == ("run", "visual_review", "art_director")


# ---------------------------------------------------------------------------
# Group 3: V2 legacy follow-up recovery across ALL states
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("state", "has_pending", "stale_render"),
    [
        (WorkflowState.PRODUCTION_IN_PROGRESS, True, True),
        (WorkflowState.PRODUCTION_IN_PROGRESS, False, False),
        (WorkflowState.MEDICALLY_APPROVED, False, False),
        (WorkflowState.AWAITING_VIDEO_REVIEW, False, False),
        (WorkflowState.NEEDS_PRODUCTION_REVISION, False, False),
    ],
)
def test_v2_legacy_missing_flux_followup_recovers_across_states(
    tmp_path: Path, state: WorkflowState, has_pending: bool, stale_render: bool
) -> None:
    project = create_v2_project_fixture(tmp_path / "projects")
    revision = project / "revisions/001"
    board = read_yaml(revision / BOARD)
    frame = 0
    scenes = []
    for idx in range(9, 13):
        sid = f"S{idx:02d}"
        scenes.append(
            {
                "id": sid,
                "start_frame": frame,
                "duration_frames": 150,
                "script_line_id": f"L{idx:02d}",
                "narration": SKIN_NEEDLE_NARRATION,
                "claim_id": "C01",
                "source_marker": "[1]",
                "visual": "anatomy_3d",
                "anatomy3d": {
                    "template": "organ_zoom",
                    "organs": ["esophagus"],
                    "zoom_chain": ["Cơ thể", "Thực quản"],
                    "beats": [{"line": 1, "tier": "Cơ thể"}, {"line": 2, "tier": "Thực quản"}],
                    "labels": [{"line": 2, "text": "Mũi xương", "anchor": "esophagus_narrow_aortic"}],
                },
            }
        )
        frame += 150
    scenes.append(
        {
            "id": "S13",
            "start_frame": frame,
            "duration_frames": 1500,
            "script_line_id": "L13",
            "narration": " ".join(["Hàng rào da bảo vệ cơ thể."] * 25),
            "claim_id": "C01",
            "source_marker": "[1]",
            "visual": "whiteboard",
            "on_screen_text": "S13 ok",
        }
    )
    frame += 1500
    scenes.append({**board["scenes"][-1], "start_frame": frame})
    board["scenes"] = scenes
    write_yaml_atomic(revision / BOARD, board)
    align_fixture_script(revision, board)
    board = read_yaml(revision / BOARD)
    _write_parts(revision, board)
    _approve_medical(project)
    manifest_update: dict = {**read_yaml(project / "project.yaml"), "state": state.value}
    if state == WorkflowState.NEEDS_PRODUCTION_REVISION:
        manifest_update["side_state"] = {
            "type": state.value,
            "resume_state": WorkflowState.PRODUCTION_IN_PROGRESS.value,
            "reason_code": "production_revision_needed",
            "entered_at": "2026-12-05T01:00:00Z",
        }
    write_yaml_atomic(project / "project.yaml", manifest_update)

    if state == WorkflowState.MEDICALLY_APPROVED:
        render_sha = "1" * 64
        (revision / product_review.PENDING).unlink(missing_ok=True)
        (revision / product_review.RENDER_MANIFEST).unlink(missing_ok=True)
    else:
        render_sha = _write_render(project, revision, version=1, pending=has_pending, stale=stale_render)

    write_yaml_atomic(
        revision / product_review.LOG,
        {
            "rounds": [
                {
                    "round": 1,
                    "passed": False,
                    "render_sha256": render_sha,
                    "summary": "Cần chỉnh hình trình bày.",
                    "scores": dict.fromkeys(product_review.CRITERIA, 6),
                    "issues": [
                        {
                            "issue_id": "PR1-01",
                            "at": "S09–S12",
                            "criterion": "hinh_khop_loi",
                            "kind": "needs_new_visual",
                            "blocking_safety": True,
                            "problem": "Hình sai cơ quan ở S09–S12.",
                            "fix": "Đổi preset 3D đúng da.",
                            "fixable": False,
                        }
                    ],
                }
            ]
        },
    )

    slug = project.name
    cid = cc.conference_id_for(slug, "001", "PR1-01")
    prior = legacy_doctor_question(
        tmp_path,
        slug=slug,
        station="12",
        kind="case_conference",
        question="Mở phạm vi sửa S09–S12?",
        context=[{"code": "PR1-01", "location": "S09–S12", "summary": "Hình sai cơ quan"}],
        options=[
            {"id": "opt_1", "label": "Mở phạm vi có kiểm soát", "detail": "Sửa S09–S12", "action": "request_scope"},
            {"id": "opt_2", "label": "Tạm dừng dự án", "detail": "Giữ bản hiện tại", "action": "pause"},
        ],
        allow_free_text=True,
        fingerprint=cid,
        signature=f"case_conference:{cid}",
    )
    doctor_questions.answer(tmp_path, slug, prior["id"], option_id="opt_1", text="Sửa trực tiếp cảnh sai.")
    followup_text = (
        "Chưa mở được phạm vi sửa. needs_new_visual (S09, S10, S11, S12): "
        "cảnh S09 thiếu một recipe FLUX trang trí có thể mở lại."
    )
    followup_sig = f"case_conference:{cid}:followup:{prior['id']}"
    followup = legacy_doctor_question(
        tmp_path,
        slug=slug,
        station="12",
        kind="case_conference",
        question=followup_text,
        context=[{"code": "PR1-01", "location": "S09–S12", "summary": "Hình sai cơ quan"}],
        options=[
            {"id": "dev", "label": "Chuyển dev lead xử lý", "detail": "Mở phiếu dev", "action": "open_dev_ticket"},
            {"id": "opt_1", "label": "Tạm dừng dự án", "detail": "Chờ xem lại", "action": "pause"},
        ],
        allow_free_text=True,
        fingerprint=cid,
        signature=followup_sig,
        incident=incidents.Incident("001", "12", "case_conference", incidents.Target(), followup_sig, "doctor_decision"),
    )
    holds.set_section(
        holds.path_for(tmp_path, slug),
        "conferences",
        {
            cid: {
                "revision": "001",
                "requester": "product_critic",
                "issue_id": "PR1-01",
                "round": 1,
                "trigger": "needs_new_visual",
                "status": "question",
                "escalation_reason": followup_text,
                "question": followup,
            }
        },
    )

    decision.prepare_action(tmp_path, slug)

    assert doctor_questions.open_question(tmp_path, slug) is None
    superseded = next(row for row in doctor_questions.history(tmp_path, slug) if row["id"] == followup["id"])
    assert superseded["status"] == "superseded"
    assert (superseded.get("superseded_reason") or "").strip()

    for sid in ("S09", "S10", "S11", "S12"):
        assert read_yaml(revision / f"storyboard/parts/{sid}.yaml")["status"] == "invalid"
    assert read_yaml(revision / "storyboard/parts/S13.yaml")["status"] == "ok"

    saved_conf = holds.read(holds.path_for(tmp_path, slug), "conferences")[cid]
    assert saved_conf["status"] == "ready"
    assert saved_conf["decision"]["owner_role"] == "storyboard_director"

    if state in {WorkflowState.PRODUCTION_IN_PROGRESS, WorkflowState.MEDICALLY_APPROVED}:
        next_act = decision.next_action(tmp_path, slug)
        assert (next_act.kind, next_act.step, next_act.role) == ("run", "revise_product", "storyboard_director")


# ---------------------------------------------------------------------------
# Group 4: V3 wrong-topic 3D preset & label check
# ---------------------------------------------------------------------------


def test_v3_wrong_topic_3d_preset_and_labels_blocked_before_render(tmp_path: Path) -> None:
    project = create_v2_project_fixture(tmp_path / "projects")
    manifest_path = project / "project.yaml"
    write_yaml_atomic(
        manifest_path,
        {**read_yaml(manifest_path), "state": WorkflowState.PRODUCTION_IN_PROGRESS.value},
    )
    layout = resolve_project_layout(project)

    wrong_board, wrong_script = _make_r5_board(
        "S09",
        "Lớp ngoài của da gọi là biểu bì. Đầu kim xuyên qua da tới trung bì.",
        {
            "template": "organ_zoom",
            "organs": ["esophagus"],
            "zoom_chain": ["Cơ thể", "Thực quản"],
            "beats": [{"line": 1, "tier": "Thực quản"}],
            "labels": [
                {"line": 1, "anchor": "esophagus_narrow_aortic", "text": "Mũi xương"},
                {"line": 1, "anchor": "esophagus", "text": "Niêm mạc"},
            ],
        },
    )

    with pytest.raises(incidents.ValidationIncidentError) as contract_exc:
        validate_r5_contract(wrong_board, wrong_script, check_visual_variety=False)
    assert contract_exc.value.incident.code == "r5.presentation"
    findings = contract_exc.value.incident.details["findings"]
    assert any(
        f["scenes"] == ["S09"] and f["rule"] == "anatomy3d.topic_mismatch" for f in findings
    )
    assert "owner=storyboard_director" in str(contract_exc.value)

    report = measure_r5_quality(wrong_board)
    with pytest.raises(incidents.ValidationIncidentError) as quality_exc:
        validate_r5_quality(report, estimated=False)
    assert quality_exc.value.incident.code == "r5.presentation"
    q_findings = quality_exc.value.incident.details["findings"]
    assert any(f["scenes"] == ["S09"] and f["rule"] == "anatomy3d.topic_mismatch" for f in q_findings)

    plan_result = repair_service._r5_presentation_plan(layout, quality_exc.value.incident)
    assert plan_result is not None
    diagnosis, _ = plan_result
    assert diagnosis.action == "delegate"
    assert diagnosis.delegate_role == "storyboard_director"
    assert diagnosis.scenes == ["S09"]
    assert not incidents.open_tickets(tmp_path)

    # Foreign preset labels alone on matching organ ("skin") are still blocked.
    foreign_labels_board, foreign_labels_script = _make_r5_board(
        "S09",
        "Lớp ngoài của da gọi là biểu bì. Đầu kim xuyên qua da tới trung bì.",
        {
            "template": "organ_zoom",
            "organs": ["skin"],
            "zoom_chain": ["Cơ thể", "Da"],
            "beats": [{"line": 1, "tier": "Da"}],
            "labels": [
                {"line": 1, "anchor": "esophagus_narrow_aortic", "text": "Mũi xương"},
                {"line": 1, "anchor": "esophagus", "text": "Niêm mạc"},
            ],
        },
    )
    with pytest.raises(incidents.ValidationIncidentError) as foreign_exc:
        validate_r5_contract(foreign_labels_board, foreign_labels_script, check_visual_variety=False)
    assert foreign_exc.value.incident.code == "r5.presentation"


def test_v3_topic_coherence_positive_controls_and_2d_detection() -> None:
    esoph_board, esoph_script = _make_r5_board(
        "S09",
        "Xương cá mắc ở chỗ hẹp thực quản gần cung động mạch chủ.",
        {
            "template": "organ_zoom",
            "organs": ["esophagus"],
            "zoom_chain": ["Cơ thể", "Thực quản"],
            "beats": [{"line": 1, "tier": "Thực quản"}],
            "labels": [
                {"line": 1, "anchor": "esophagus_narrow_aortic", "text": "Chỗ hẹp"},
            ],
        },
    )
    validate_r5_contract(esoph_board, esoph_script, check_visual_variety=False)
    validate_r5_quality(measure_r5_quality(esoph_board), estimated=False)

    liver_board, liver_script = _make_r5_board(
        "S09",
        LIVER_NARRATION,
        {
            "template": "organ_zoom",
            "organs": ["liver"],
            "zoom_chain": ["Cơ thể", "Gan"],
            "beats": [{"line": 2, "tier": "Gan"}],
            "labels": [{"line": 2, "anchor": "liver", "text": "Gan"}],
        },
    )
    validate_r5_contract(liver_board, liver_script, check_visual_variety=False)
    validate_r5_quality(measure_r5_quality(liver_board), estimated=False)

    wrong_2d_board, _ = _make_r5_board(
        "S09",
        "Lớp ngoài của da gọi là biểu bì. Đầu kim xuyên qua da tới trung bì.",
        visual="anatomy_animation",
        anatomy={"subject": "esophagus_wall_penetration", "state": "diseased", "severity": 0.5, "motion": "Đâm"},
    )
    findings_2d = anatomy_topic_mismatch_findings(wrong_2d_board, include_2d=True)
    assert len(findings_2d) == 1
    assert findings_2d[0]["scenes"] == ["S09"]
    assert findings_2d[0]["rule"] == "anatomy.topic_mismatch"


# ---------------------------------------------------------------------------
# Group 5: Guard test (canh gác)
# ---------------------------------------------------------------------------


_GUARD_CASES = [
    (trigger, blocking_safety, requester_role, builder)
    for trigger in ("repeat_issue", "out_of_scope", "needs_new_visual")
    for blocking_safety in (True, False)
    for requester_role in ("script_critic", "product_critic", "art_director")
    for builder in ("_fallback", "_scope_record", "_ask", "_ask_again")
    if not (builder == "_scope_record" and requester_role != "product_critic")
]


@pytest.mark.parametrize(
    ("trigger", "blocking_safety", "requester_role", "builder"),
    _GUARD_CASES,
)
def test_guard_conference_routes_without_creating_a_doctor_question(
    tmp_path: Path,
    trigger: str,
    blocking_safety: bool,
    requester_role: str,
    builder: str,
) -> None:

    project = create_v2_project_fixture(tmp_path / "projects")
    slug = project.name
    company = decision._company()
    issue = {
        "issue_id": "PR-GUARD",
        "at": "S01",
        "line": "L01",
        "criterion": "hinh_khop_loi",
        "problem": "Mô tả vấn đề kiểm định.",
        "fix": "Chỉnh phần trình bày ở S01.",
        "blocking_safety": blocking_safety,
        "kind": "needs_new_visual" if trigger == "needs_new_visual" else "defect",
    }
    roles = {
        requester_role: cc.RoleCapability(),
        "storyboard_director": cc.RoleCapability(can_edit=[], can_generate=False),
    }
    request = cc.ConferenceRequest(
        slug=slug,
        revision="001",
        trigger=trigger,  # type: ignore[arg-type]
        issue=cc.ConferenceIssue(
            issue_id=issue["issue_id"],
            at="L01" if requester_role == "script_critic" else "S01",
            criterion=issue["criterion"],
            problem=issue["problem"],
            requested_fix=issue["fix"],
        ),
        requester_role=requester_role,
        roles=roles,
        locked=["script/script.yaml", "evidence/**"],
    )
    work = conference_run.Work(
        request=request,
        issue=issue,
        latest={"round": 1, "issues": [issue], "render_sha256": "current"},
        log=None,
        saved={},
        step=cc.STATION,
        role="coordinator_senior",
    )
    work.output_dir(project).mkdir(parents=True, exist_ok=True)

    if builder == "_fallback":
        record = conference_run._fallback(work, "Cần bác sĩ chọn hướng xử lý.")
        conference_run._ask(tmp_path, work, record, company=company)
    elif builder == "_scope_record":
        record = conference_run._scope_record(project, work, company)
        conference_run._ask(tmp_path, work, record, company=company)
    elif builder == "_ask":
        # Even if a record only offers drop + pause on a safety issue, _ask must inject dev exit.
        opts = [
            cc.DecisionOption(label="Bỏ issue này", effect="Đóng điểm này."),
            cc.DecisionOption(label="Tạm dừng dự án", effect="Giữ bản hiện tại."),
        ]
        record = cc.ConferenceRecord(
            conference_id=request.conference_id,
            positions=[cc.Position(role=r, proposal="Chờ chỉ đạo.") for r in roles],
            decision=cc.Decision(
                kind="ask_doctor",
                question="Bác sĩ chọn phương án nào?",
                options=opts,
                recommended=opts[0],
            ),
        )
        conference_run._ask(tmp_path, work, record, company=company)
    else:
        prior = {
            "id": "dq-prior",
            "station": "12",
            "context": [{"code": "PR-GUARD", "location": "S01", "summary": "Mô tả vấn đề"}],
        }
        conference_run._ask_again(
            tmp_path,
            work,
            prior,
            reason="Cần quyết định tiếp theo của bác sĩ.",
            allow_text=False,
            company=company,
        )

    assert doctor_questions.open_question(tmp_path, slug) is None
    tickets = incidents.open_tickets(tmp_path)
    decision_row = holds.read(holds.path_for(tmp_path, slug), 'conferences')[request.conference_id]
    if tickets:
        ticket, = tickets
        assert issue['issue_id'] in ticket['cause']
        assert decision_row['status'] == 'dev'
    else:
        assert decision_row['status'] == 'ready'
        assert decision_row['decision']['owner_role'] == 'storyboard_director'



def test_guard_validate_record_rejects_pause_only_ask_doctor() -> None:
    request = cc.ConferenceRequest(
        slug="an-com",
        revision="001",
        trigger="needs_new_visual",
        issue=cc.ConferenceIssue(
            issue_id="PR-01",
            at="S01",
            criterion="hinh_khop_loi",
            problem="Thiếu hình mới.",
            requested_fix="Đổi trình bày S01.",
        ),
        requester_role="product_critic",
        roles={
            "product_critic": cc.RoleCapability(),
            "storyboard_director": cc.RoleCapability(can_edit=[], can_generate=False),
        },
    )
    pause_only = cc.ConferenceRecord(
        conference_id=request.conference_id,
        positions=[cc.Position(role=r, proposal="Chờ.") for r in request.roles],
        decision=cc.Decision(
            kind="ask_doctor",
            question="Bác sĩ có muốn tạm dừng?",
            options=[
                cc.DecisionOption(label="Tạm dừng", effect="Dừng tạm thời."),
                cc.DecisionOption(label="Tạm dừng dự án", effect="Dừng hoàn toàn."),
            ],
        ),
    )
    errors = cc.validate_record(request, pause_only)
    assert any("Tạm dừng" in err for err in errors)
