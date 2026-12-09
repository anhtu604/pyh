"""Regression tests for 3D.31: revise_product mid-turn validation and scene-scoped asset-manifest edits."""

from __future__ import annotations

import json
import os
import time
from datetime import date, datetime
from pathlib import Path

import pytest

from healthvideo import agents
from healthvideo.domain.asset_manifest import AssetKind
from healthvideo.domain.gate_review import GateApprovalRecord, GateKind
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.domain.queue import QueueEntry
from healthvideo.render import timing as timing_mod
from healthvideo.storage.files import read_yaml, sha256_file, write_yaml_atomic
from healthvideo.storage.queue import add_to_queue
from healthvideo.tts import pronunciation as pronunciation_module
from healthvideo.workflows import gate_review, review_budget, runner
from healthvideo.workflows import product_review as pr
from tests.helpers import write_critic_review_fixture

FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures/3d31"
SLUG = "hoc-xuong-ca-nuot-ngay-nam-com-to-cach-chua-meo-hay-tu-day-x"
PYH002_CALIBRATED_RATE = 20.389056700436864


def _minimal_png_bytes(index: int = 0) -> bytes:
    """Build a valid distinct 1x1 RGBA PNG per asset index (no duplicate bytes across fixture assets)."""
    import struct
    import zlib

    def _chunk(tag: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)

    r = (index * 53) & 0xFF
    g = (index * 97 + 17) & 0xFF
    b = (index * 193 + 41) & 0xFF
    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0)
    raw = bytes([0, r, g, b, 255])
    idat = zlib.compress(raw)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


def _seed_pyh002_project(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    include_semantic: bool = False,
    save_checkpoint: bool = True,
) -> tuple[Path, Path]:
    profile = tmp_path / "profiles/pronunciation.vi.yaml"
    write_yaml_atomic(
        profile,
        {
            "schema_version": "1.0",
            "language": "vi",
            "version": "3",
            "entries": [
                {"written": "ESGE", "spoken": "e-sờ-gờ-e", "needs_doctor_review": False},
                {"written": "CT", "spoken": "xi-ti", "needs_doctor_review": False},
            ],
        },
    )
    monkeypatch.setattr(pronunciation_module, "PRONUNCIATION_PROFILE_PATH", profile)
    monkeypatch.setattr(timing_mod, "calibrated_rate", lambda *a, **kw: PYH002_CALIBRATED_RATE)

    add_to_queue(
        tmp_path,
        QueueEntry(
            slug=SLUG,
            title="Hóc xương cá: đẩy xuống có phải là lấy ra?",
            question="Nắm cơm ấy lấy xương ra hay làm xương cắm sâu hơn?",
            added=date(2026, 12, 5),
        ),
    )

    project = tmp_path / "projects" / SLUG
    rev = project / "revisions/002"
    rev.mkdir(parents=True, exist_ok=True)
    write_yaml_atomic(
        project / "project.yaml",
        {
            "schema_version": "2.0",
            "slug": SLUG,
            "language": "vi",
            "content_profile": "explain_first_v1",
            "state": WorkflowState.AWAITING_MEDICAL_REVIEW.value,
            "active_revision": "002",
        },
    )

    sb = read_yaml(FIXTURE_DIR / "storyboard.yaml")
    manifest = read_yaml(FIXTURE_DIR / "asset-manifest.yaml")
    script = read_yaml(FIXTURE_DIR / "script.yaml")
    ledger = read_yaml(FIXTURE_DIR / "ledger.yaml")
    outline = read_yaml(FIXTURE_DIR / "outline.yaml")
    clip_plan = read_yaml(FIXTURE_DIR / "clip-plan.yaml")
    meta = read_yaml(FIXTURE_DIR / "medical-approval.yaml")
    guide = read_yaml(FIXTURE_DIR / "leader-guidance.yaml")

    svg_bytes = (
        b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
        b'<rect width="100" height="100"/></svg>\n'
    )
    for idx, asset in enumerate(manifest["assets"], start=1):
        target = rev / asset["path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        raw = svg_bytes if target.suffix == ".svg" else _minimal_png_bytes(idx)
        target.write_bytes(raw)
        if asset.get("sha256") is not None:
            asset["sha256"] = sha256_file(target)

    if include_semantic:
        sem_path = rev / "assets/diagrams/esophagus.svg"
        sem_path.parent.mkdir(parents=True, exist_ok=True)
        sem_path.write_bytes(svg_bytes)
        manifest["assets"].append(
            {
                "path": "assets/diagrams/esophagus.svg",
                "kind": AssetKind.MEDICAL_DIAGRAM.value,
                "semantic": True,
                "classification_reason": "Sơ đồ cơ chế thực quản.",
                "sha256": sha256_file(sem_path),
                "source": "internal:anatomy",
                "license": "PYH internal artwork",
                "creator": "Protect Your Health",
                "revision": "002",
                "rights_required": False,
                "storyboard_role": "whiteboard",
            }
        )
        s30 = next(scene for scene in sb["scenes"] if scene["id"] == "S30")
        s30["visual_assets"].append(
            {"path": "assets/diagrams/esophagus.svg", "role": "whiteboard", "pose": None}
        )

    write_yaml_atomic(rev / "storyboard/storyboard.yaml", sb)
    write_yaml_atomic(rev / "assets/asset-manifest.yaml", manifest)
    write_yaml_atomic(rev / "script/script.yaml", script)
    write_yaml_atomic(rev / "evidence/ledger.yaml", ledger)
    write_yaml_atomic(rev / "script/outline.yaml", outline)
    write_yaml_atomic(rev / "script/clip-plan.yaml", clip_plan)
    write_yaml_atomic(rev / "workflow/standards.yaml", {"quality_standard": {"profile": "r5_v1"}})
    write_yaml_atomic(
        rev / "explainer/explainer.yaml",
        {
            "schema_version": "1.0",
            "topic_question": "Nắm cơm ấy lấy xương ra, hay có thể làm xương cắm sâu hơn?",
            "organ_system": "gastrointestinal",
            "layers": [
                {
                    "id": "L1",
                    "layer": "anatomy",
                    "concept": "Vùng hẹp thực quản",
                    "plain_explanation": "Thực quản có các chỗ hẹp tự nhiên.",
                    "analogy": {
                        "text": "Một lối đi có đoạn thắt hẹp.",
                        "limits": "Không phải mọi vị trí đều sát động mạch chủ.",
                    },
                    "terms_introduced": ["thực quản"],
                    "visual": {
                        "kind": "anatomy_animation",
                        "subject": "esophagus_aortic_arch",
                        "motion": "Đánh dấu vùng hẹp thực quản.",
                        "reuse_of": None,
                    },
                    "claim_ids": ["M01"],
                },
                {
                    "id": "L2",
                    "layer": "physiology",
                    "concept": "Đường đi bình thường của thức ăn",
                    "plain_explanation": "Thức ăn đi qua thực quản xuống dạ dày.",
                    "analogy": {
                        "text": "Hàng đi qua lối vận chuyển.",
                        "limits": "Chỉ minh họa tuyến đi.",
                    },
                    "terms_introduced": [],
                    "visual": {
                        "kind": "process_animation",
                        "subject": "esophagus_aortic_arch",
                        "motion": "Minh họa tuyến đi của thức ăn.",
                        "reuse_of": "L1",
                    },
                    "claim_ids": ["M02"],
                },
                {
                    "id": "L3",
                    "layer": "pathophysiology",
                    "concept": "Đầu nhọn chịu lực khi cố đẩy",
                    "plain_explanation": "Cố nuốt thức ăn để đẩy xương có thể làm xương cắm sâu hơn.",
                    "analogy": {
                        "text": "Ép vật nhọn không giúp lấy vật ra.",
                        "limits": "Sơ đồ định tính, không gán lực.",
                    },
                    "terms_introduced": [],
                    "visual": {
                        "kind": "comparison",
                        "subject": "esophagus_aortic_arch",
                        "motion": "Đánh dấu đầu nhọn và vùng tiếp xúc.",
                        "reuse_of": "L2",
                    },
                    "claim_ids": ["M03", "M04"],
                },
                {
                    "id": "L4",
                    "layer": "pathology",
                    "concept": "Tổn thương thành thực quản và mạch lớn",
                    "plain_explanation": "Ở vị trí phù hợp, xương xuyên thành có thể làm tổn thương mạch lớn.",
                    "analogy": {
                        "text": "Vật sắc vượt khỏi lối đi.",
                        "limits": "Biến chứng phụ thuộc vị trí.",
                    },
                    "terms_introduced": ["động mạch chủ"],
                    "visual": {
                        "kind": "comparison",
                        "subject": "esophagus_aortic_arch",
                        "motion": "Minh họa nhánh xương xuyên thành.",
                        "reuse_of": "L3",
                    },
                    "claim_ids": ["M05"],
                },
            ],
            "skipped_layers": [],
        },
    )

    write_yaml_atomic(
        rev / "posts/posts.yaml",
        {
            "schema_version": "1.0",
            "youtube_titles": [
                "Hóc xương cá: nuốt nắm cơm là lấy xương ra hay đẩy xương cắm sâu hơn?",
                "Đang hóc xương cá, khoan nuốt cơm đã!",
            ],
            "youtube_description": (
                "Cố nuốt nắm cơm có thể làm xương cắm sâu hơn [claim:M04].\n\n"
                "Dừng ăn, không tự móc họng, đến cơ sở y tế để được khám và lấy xương khi cần [claim:P01].\n\n"
                "Mốc thời gian:\n"
                "00:00 Nắm cơm đang được đưa tới\n"
                "00:35 Miếng ăn đi xuống, vật sắc có thể mắc\n"
                "01:23 Lực đi vào đầu nhọn\n"
                "02:43 Muốn nói đến mạch máu, phải xét vị trí\n"
                "03:43 Một ca bệnh trả lời được đến đâu\n"
                "05:36 Bỏ mẹo đẩy, chuyển sang xử trí đúng\n\n"
                "Nguồn tham khảo:\n"
                "- Fish bone migration: complications, diagnostic challenges, and treatment strategies [claim:M04]\n"
                "- Oroesophageal Fish Bone Foreign Body. [claim:M01] [claim:M05]\n"
                "- Removal of foreign bodies in the upper gastrointestinal tract in adults: European Society of Gastrointestinal Endoscopy (ESGE) Clinical Guideline. [claim:C01]\n"
                "- Physiology, Swallowing [claim:M02]\n"
                "- [claim:C02] Esophageal Perforation Caused by an Ingested Fish Bone Leading to Aortic Pseudoaneurysm: A Rare Vascular Complication in a 54-Year-Old Patient.\n"
                "- Retrospective observational analysis of esophageal foreign bodies: a novel characterization based on shape. [claim:M03]\n"
            ),
            "youtube_tags": ["hóc xương cá", "nuốt cơm khi hóc xương cá", "sơ cứu"],
            "clip_captions": {
                "CL01": {
                    "tiktok": "Cố nuốt cơm có thể làm xương cắm sâu hơn [claim:M04]. Dừng ăn, không móc họng, đi khám [claim:P01].",
                    "shorts": "Khoan nuốt cơm! Cố đẩy có thể làm xương cắm sâu hơn [claim:M04]. Đi khám khi cần [claim:P01].",
                    "reels": "Nếu nghi mắc xương cá: dừng ăn, không móc họng, đến cơ sở y tế [claim:P01].",
                },
            },
            "facebook_post": (
                "Cố nuốt nắm cơm để đẩy xương có thể làm xương cắm sâu hơn [claim:M04]. "
                "Hãy dừng ăn, không tự móc họng và đến cơ sở y tế khi cần [claim:P01]."
            ),
            "youtube_community": "Bạn nhớ ba bước khi nghi hóc xương cá: dừng ăn, không móc họng, đi khám [claim:P01].",
        },
    )
    write_critic_review_fixture(project)
    # Seed medical-approval.yaml directly (reproducing real PYH-002 rev 002 approved on 2026-12-05
    # prior to 3D.42/3D.44 pre-gate validate_r5_contract tightening, without touching gate_review.py).
    med_hashes = gate_review.hash_reviewed_artifacts(
        gate_review.medical_reviewed_paths(rev),
        hash_scheme=str(meta.get("hash_scheme") or "used_spoken_v2"),
        revision_root=rev,
    )
    med_record = GateApprovalRecord(
        kind=GateKind.MEDICAL,
        reviewer=meta["reviewer"],
        reviewed_at=datetime.fromisoformat(meta["reviewed_at"]),
        artifact_hashes=med_hashes,
        hash_scheme=str(meta.get("hash_scheme") or "used_spoken_v2"),
        note=meta["note"],
    )
    write_yaml_atomic(rev / gate_review.MEDICAL_APPROVAL_ARTIFACT, med_record.model_dump(mode="json"))
    assert gate_review.verify_approval_hashes(rev, med_record)["valid"] is True
    manifest_data = read_yaml(project / "project.yaml")
    manifest_data["state"] = WorkflowState.PRODUCTION_IN_PROGRESS.value
    write_yaml_atomic(project / "project.yaml", manifest_data)

    (rev / "renders").mkdir(parents=True, exist_ok=True)
    pron_sha = pr.current_pronunciation_sha256(rev) or "pron-sha"
    (rev / pr.RENDER_MANIFEST).write_text(
        json.dumps({"version": 1, "input_hash": "1" * 64, "pronunciation_sha256": pron_sha}),
        encoding="utf-8",
    )
    (rev / "renders/video.mp4").write_bytes(b"rendered-mp4-v1")
    pr.hold(rev, "1" * 64)
    report_path = rev / pr.REPORT
    write_yaml_atomic(
        report_path,
        {
            "scores": {**dict.fromkeys(pr.CRITERIA, 8), "hinh_ro": 6},
            "summary": "S01_SH04 cần đổi ảnh minh họa.",
            "issues": [
                {
                    "at": "S01",
                    "criterion": "hinh_ro",
                    "problem": "Ảnh s01-clinic-walk-in.png có lỗi bàn tay.",
                    "fix": "Đổi ảnh minh họa ở S01_SH04.",
                    "fixable": True,
                }
            ],
        },
    )
    if review_budget.enabled(rev):
        review_budget.consume_review_budget(rev, "product", "fixture:product:1")
        review_budget.finish_attempt(
            rev, "product", "fixture:product:1",
            outcome="completed", detail="synthetic fixture", report=report_path,
        )
        pr.record_review(project, pr.render_hash(project), event_id="fixture:product:1")
    else:
        pr.record_review(project, pr.render_hash(project))
    t_source_ns = time.time_ns() - 600_000_000_000
    t_render_ns = time.time_ns() - 60_000_000_000
    for p in [*rev.rglob("*.yaml"), project / "project.yaml", profile]:
        if p.is_file():
            os.utime(p, ns=(t_source_ns, t_source_ns))
    for p in (rev / "renders/video.mp4", rev / pr.RENDER_MANIFEST):
        os.utime(p, ns=(t_render_ns, t_render_ns))

    write_yaml_atomic(tmp_path / "topics/logs" / SLUG / "leader-guidance.yaml", guide)
    if save_checkpoint:
        pr.save_repair_checkpoint(project, pr.repair_files(project))
    return project, rev


def _apply_s01_sh04_swap_and_manifest_prune(rev: Path) -> None:
    """Replace rejected S01_SH04 illustration with a dedicated S01 asset and prune old manifest entry."""
    new_rel = "assets/illustrations/s01-clinic-walk-in-v2.png"
    new_file = rev / new_rel
    new_file.parent.mkdir(parents=True, exist_ok=True)
    new_file.write_bytes(_minimal_png_bytes(99))

    sb_path = rev / "storyboard/storyboard.yaml"
    sb = read_yaml(sb_path)
    s01 = sb["scenes"][0]
    for ref in s01["visual_assets"]:
        if ref["path"] == "assets/illustrations/s01-clinic-walk-in.png":
            ref["path"] = new_rel
    for shot in s01["shots"]:
        if shot["id"] == "S01_SH04":
            shot["asset_paths"] = [new_rel]
    write_yaml_atomic(sb_path, sb)

    am_path = rev / "assets/asset-manifest.yaml"
    am = read_yaml(am_path)
    am["assets"] = [
        asset for asset in am["assets"]
        if asset["path"] != "assets/illustrations/s01-clinic-walk-in.png"
    ]
    am["assets"].append(
        {
            "path": new_rel,
            "kind": "illustration",
            "semantic": False,
            "classification_reason": "Minh họa bối cảnh phòng khám thay thế cho S01_SH04.",
            "sha256": sha256_file(new_file),
            "prompt": "Clean Vietnamese clinic reception desk flat 2D illustration, no distorted hands.",
            "seed": 51099,
            "source": "generated:flux2-klein-4b",
            "license": "Apache-2.0",
            "creator": "PYH / FLUX.2 klein 4B",
            "revision": "002",
            "rights_required": False,
            "storyboard_role": "whiteboard",
        }
    )
    write_yaml_atomic(am_path, am)


def test_pyh002_s01_sh04_swap_and_manifest_prune_passes_midturn_and_finalizes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """(a) Swapping S01_SH04 illustration and removing old S01 manifest entry passes validate + finalize."""
    project, rev = _seed_pyh002_project(tmp_path, monkeypatch)
    before = pr.repair_files(project)

    _apply_s01_sh04_swap_and_manifest_prune(rev)

    assert runner.validate_step_outputs(tmp_path, SLUG, "revise_product") == []
    pr.check_repair(project, before)
    pr.finalize_product_repair(project, before)

    approval = GateApprovalRecord.model_validate(read_yaml(rev / gate_review.MEDICAL_APPROVAL_ARTIFACT))
    assert gate_review.verify_approval_hashes(rev, approval)["valid"] is True


def test_pyh002_runner_turn_allows_assigned_scene_manifest_update_and_new_recipe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Full runner revise_product turn succeeds when storyboard_director updates S01 + S01 manifest."""
    project, rev = _seed_pyh002_project(tmp_path, monkeypatch, save_checkpoint=False)
    entry = QueueEntry(slug=SLUG, title="PYH-002", question="Q?", added=date(2026, 12, 5))
    logs = tmp_path / "topics/logs" / SLUG
    validate_errors_midturn: list[list[str]] = []
    prompts_seen: list[str] = []

    def invoke(slots, prompt, *, log_dir, step, **_kwargs):
        assert step == "revise_product"
        prompts_seen.append(prompt)
        log_dir.mkdir(parents=True, exist_ok=True)
        sb_path = rev / "storyboard/storyboard.yaml"
        sb = read_yaml(sb_path)
        for ref in sb["scenes"][0]["visual_assets"]:
            if ref["path"] == "assets/illustrations/s01-clinic-walk-in.png":
                ref["path"] = "assets/illustrations/s01-clinic-walk-in-v2.png"
        for shot in sb["scenes"][0]["shots"]:
            if shot["id"] == "S01_SH04":
                shot["asset_paths"] = ["assets/illustrations/s01-clinic-walk-in-v2.png"]
        write_yaml_atomic(sb_path, sb)

        am_path = rev / "assets/asset-manifest.yaml"
        am = read_yaml(am_path)
        am["assets"] = [
            asset for asset in am["assets"]
            if asset["path"] != "assets/illustrations/s01-clinic-walk-in.png"
        ]
        am["assets"].append(
            {
                "path": "assets/illustrations/s01-clinic-walk-in-v2.png",
                "kind": "illustration",
                "semantic": False,
                "classification_reason": "Minh họa bối cảnh phòng khám thay thế S01_SH04.",
                "sha256": None,
                "prompt": "Clean clinic reception desk flat 2D illustration, no hands.",
                "seed": 51099,
                "source": "generated:flux2-klein-4b",
                "license": "Apache-2.0",
                "creator": "PYH / FLUX.2 klein 4B",
                "revision": "002",
                "rights_required": False,
                "storyboard_role": "whiteboard",
            }
        )
        write_yaml_atomic(am_path, am)
        validate_errors_midturn.append(runner.validate_step_outputs(tmp_path, SLUG, "revise_product"))
        return agents.AgentResult(slots[0].cli, True, False, log_dir / "revise.log")

    deps = runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda _: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda _: None,
        python_steps={},
        changed_code_paths=lambda _: [],
        invoke=invoke,
        visual_review_pending=lambda _: False,
    )
    status, *_ = runner._run_agent_invocation(
        tmp_path, deps, entry, project, runner.RunReport(),
        step="revise_product", brief_context="", log_dir=logs,
    )

    assert status == "ok"
    assert validate_errors_midturn == [[]]
    assert prompts_seen and "Cảnh được phép sửa trong storyboard/assets: S01" in prompts_seen[0]
    rendered = runner.render_prompt(
        "revise_product",
        company=deps.company,
        role=deps.company.roles["storyboard_director"],
        project=str(project),
        title="PYH-002",
        question="Q?",
        doctor_note="",
        reject_note="",
    )
    assert "Chỉ chỉnh cách trình bày trong storyboard/storyboard.yaml" in rendered
    assert "assets/asset-manifest.yaml" in rendered
    approval = GateApprovalRecord.model_validate(read_yaml(rev / gate_review.MEDICAL_APPROVAL_ARTIFACT))
    assert gate_review.verify_approval_hashes(rev, approval)["valid"] is True


def test_pyh002_narration_change_during_swap_reports_locked_field(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """(b) Editing narration alongside S01_SH04 swap fails validate_step_outputs naming narration."""
    _project, rev = _seed_pyh002_project(tmp_path, monkeypatch)
    _apply_s01_sh04_swap_and_manifest_prune(rev)

    sb_path = rev / "storyboard/storyboard.yaml"
    sb = read_yaml(sb_path)
    sb["scenes"][0]["narration"] = "Khoan đã bạn ơi, lời đọc bị sửa trái phép trong lượt trình bày."
    write_yaml_atomic(sb_path, sb)

    errors = runner.validate_step_outputs(tmp_path, SLUG, "revise_product")
    assert any("narration" in err and "S01" in err for err in errors), errors

    script_path = rev / "script/script.yaml"
    script = read_yaml(script_path)
    script["lines"][0]["text"] = "Sửa script lõi."
    write_yaml_atomic(script_path, script)
    core_errors = runner.validate_step_outputs(tmp_path, SLUG, "revise_product")
    assert any("script/script.yaml" in err for err in core_errors), core_errors


def test_pyh002_unassigned_scene_manifest_edit_is_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """(c) Modifying or removing an unassigned scene's (S02) manifest entry is blocked."""
    project, rev = _seed_pyh002_project(tmp_path, monkeypatch)
    before = pr.repair_files(project)

    am_path = rev / "assets/asset-manifest.yaml"
    am = read_yaml(am_path)
    orig_s02_prompt = next(
        asset["prompt"] for asset in am["assets"]
        if asset["path"] == "assets/illustrations/s02-family-table-advice.png"
    )
    for asset in am["assets"]:
        if asset["path"] == "assets/illustrations/s02-family-table-advice.png":
            asset["prompt"] = "Tampered S02 prompt outside assigned S01."
    write_yaml_atomic(am_path, am)

    errors = runner.validate_step_outputs(tmp_path, SLUG, "revise_product")
    assert any("s02-family-table-advice.png" in err for err in errors), errors
    with pytest.raises(ValueError, match="Repair scope violation"):
        pr.check_repair(project, before)

    am = read_yaml(am_path)
    for asset in am["assets"]:
        if asset["path"] == "assets/illustrations/s02-family-table-advice.png":
            asset["prompt"] = orig_s02_prompt
        if asset["path"] == "assets/brand/caution.png":
            asset["license"] = "Tampered mascot license"
    write_yaml_atomic(am_path, am)

    errors_mascot = runner.validate_step_outputs(tmp_path, SLUG, "revise_product")
    assert any("caution.png" in err for err in errors_mascot), errors_mascot
    with pytest.raises(ValueError, match="Repair scope violation"):
        pr.check_repair(project, before)


def test_pyh002_semantic_and_brand_manifest_edits_are_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """(d) Modifying or removing semantic or brand manifest entries is blocked across all validators."""
    project, rev = _seed_pyh002_project(tmp_path, monkeypatch, include_semantic=True)
    before = pr.repair_files(project)
    am_path = rev / "assets/asset-manifest.yaml"
    orig_am = am_path.read_bytes()

    am = read_yaml(am_path)
    am["assets"] = [asset for asset in am["assets"] if asset["path"] != "assets/brand/pyh-logo.svg"]
    write_yaml_atomic(am_path, am)

    errors_brand = runner.validate_step_outputs(tmp_path, SLUG, "revise_product")
    assert any("pyh-logo.svg" in err for err in errors_brand), errors_brand
    with pytest.raises(ValueError, match="Repair scope violation"):
        pr.check_repair(project, before)

    am_path.write_bytes(orig_am)
    am = read_yaml(am_path)
    for asset in am["assets"]:
        if asset["path"] == "assets/diagrams/esophagus.svg":
            asset["classification_reason"] = "Tampered semantic reason"
    write_yaml_atomic(am_path, am)

    errors_sem = runner.validate_step_outputs(tmp_path, SLUG, "revise_product")
    assert any("esophagus.svg" in err or "medical artifact is locked" in err for err in errors_sem), errors_sem
    with pytest.raises(ValueError, match="Repair scope violation"):
        pr.check_repair(project, before)


def test_pyh002_ticket_efa322862886_real_scenario_cli_validate_and_scope_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Replays real ticket efa322862886 (PYH-002 rev 002): S01 swap+prune passes CLI validate; outside S01 or locked medical fields fail."""
    from typer.testing import CliRunner

    from healthvideo import cli
    from healthvideo.workflows import conference_run, incidents

    ticket = read_yaml(FIXTURE_DIR / "ticket_efa322862886.yaml")
    assert ticket["slug"] == SLUG
    assert str(ticket["revision"]) == "002"
    assert ticket["station"] == "revise_product"
    assert ticket["code"] == "decision.agent_loop"

    project, rev = _seed_pyh002_project(tmp_path, monkeypatch)
    before = pr.repair_files(project)
    approval_path = rev / gate_review.MEDICAL_APPROVAL_ARTIFACT
    approval_before = approval_path.read_bytes()

    # 1. Exact fixer edit from log 20261206T093018101194-agy.log: swap S01_SH04 + prune old manifest entry
    _apply_s01_sh04_swap_and_manifest_prune(rev)
    after_valid = pr.repair_files(project)

    cli_result = CliRunner().invoke(
        cli.app, ["validate", SLUG, "--step", "revise_product", "--root", str(tmp_path)],
    )
    assert cli_result.exit_code == 0, cli_result.output
    assert f"Đạt kiểm tra bước revise_product cho {SLUG}." in cli_result.output
    # Read-only validate MUST NOT alter medical-approval.yaml
    assert approval_path.read_bytes() == approval_before

    # conference_run.check_product_assignment accepts S01 storyboard + manifest prune without illustration_scenes
    board_key = (rev / "storyboard/storyboard.yaml").relative_to(tmp_path).as_posix()
    conf_guide = {
        "scenes": ["S01"],
        "edits": {},
        "target": {"file": "storyboard/storyboard.yaml", "scene": "S01"},
    }
    conference_run.check_product_assignment(conf_guide, board_key, before, after_valid)

    # 2. Negative guard: editing a scene OUTSIDE S01 (S02) in storyboard/storyboard.yaml MUST be blocked
    sb_path = rev / "storyboard/storyboard.yaml"
    valid_sb_bytes = sb_path.read_bytes()
    sb_tampered = read_yaml(sb_path)
    s02 = next(scene for scene in sb_tampered["scenes"] if scene["id"] == "S02")
    s02["duration_seconds"] = float(s02.get("duration_seconds") or 8.0) + 1.5
    write_yaml_atomic(sb_path, sb_tampered)

    outside_errors = runner.validate_step_outputs(tmp_path, SLUG, "revise_product")
    assert any("S02" in err for err in outside_errors), outside_errors
    with pytest.raises(ValueError, match="Repair scope violation|S02"):
        pr.check_repair(project, before)
    with pytest.raises(incidents.ValidationIncidentError):
        conference_run.check_product_assignment(conf_guide, board_key, before, pr.repair_files(project))

    # 3. Negative guard: modifying locked medical field (claim_id on S01) MUST be blocked
    sb_path.write_bytes(valid_sb_bytes)
    sb_med_tampered = read_yaml(sb_path)
    sb_med_tampered["scenes"][0]["claim_id"] = "M01"
    write_yaml_atomic(sb_path, sb_med_tampered)

    med_errors = runner.validate_step_outputs(tmp_path, SLUG, "revise_product")
    assert any("claim_id" in err and "S01" in err for err in med_errors), med_errors
    with pytest.raises(ValueError, match="claim_id"):
        pr.check_repair(project, before)

    # 4. Negative guard: modifying core locked medical file (evidence/ledger.yaml) reports core mismatch
    sb_path.write_bytes(valid_sb_bytes)
    ledger_path = rev / "evidence/ledger.yaml"
    orig_ledger = ledger_path.read_bytes()
    ledger_data = read_yaml(ledger_path)
    ledger_data["claims"][0]["text"] = "Claim bị sửa trái phép."
    write_yaml_atomic(ledger_path, ledger_data)

    core_errors = runner.validate_step_outputs(tmp_path, SLUG, "revise_product")
    assert any("evidence/ledger.yaml" in err for err in core_errors), core_errors
    ledger_path.write_bytes(orig_ledger)

    # Restoring valid S01 edit finalizes cleanly and keeps medical-approval hashes valid
    pr.check_repair(project, before)
    pr.finalize_product_repair(project, before)
    approval_after = GateApprovalRecord.model_validate(read_yaml(approval_path))
    assert gate_review.verify_approval_hashes(rev, approval_after)["valid"] is True

