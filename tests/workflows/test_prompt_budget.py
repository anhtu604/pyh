"""Tests for prompt size budgets, step-scoped blocks, history caps, and concise report rule."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.domain.queue import QueueEntry
from healthvideo.storage.files import write_yaml_atomic
from healthvideo.workflows import (
    factory_standards,
    guidance,
    repair_service,
    runner,
    standards,
)
from tests.helpers import create_v2_project_fixture


def _deps() -> runner.RunDeps:
    return runner.RunDeps(
        create_project=lambda root, item: root / "projects" / item.slug,
        read_state=lambda _p: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda _p: None,
        python_steps={},
        changed_code_paths=lambda _r: [],
        invoke=lambda *a, **kw: (_ for _ in ()).throw(AssertionError("must not invoke agent")),
    )


def _seed_bloat_standards(root: Path, slug: str) -> None:
    """Seed a 12 KB Stage 1 script-tone standard and noisy doctor feedback."""
    stage1_text = (
        "### 1. Đánh giá tổng quan: Vì sao kịch bản này nghe rất AI?\n"
        + ("Nhận xét giọng điệu kịch bản mẫu. " * 200)
        + "\n### 4. Bản viết lại mẫu (Thử nghiệm giọng điệu mới)\n"
        + ("N01: Khoan vắt chanh đã bạn ơi! " * 200)
    )
    write_yaml_atomic(
        root / factory_standards.STANDARDS_FILE,
        {
            "version": 1,
            "entries": [
                {
                    "id": "std-1-v1",
                    "stage": 1,
                    "version": 1,
                    "text": stage1_text,
                    "reviewer": "Bác sĩ",
                    "accepted_at": datetime.now(UTC).isoformat(),
                    "scope": "channel",
                },
            ],
        },
    )
    for idx in range(12):
        standards.record(
            root,
            slug=slug,
            gate="tram-repair",
            revision="001",
            kind="comment",
            text=f"Quyết định Trạm repair lặp #{idx}: Đề xuất giao sửa storyboard.",
        )
    standards.record(
        root,
        slug=slug,
        gate="medical",
        revision="001",
        kind="approve_note",
        text="Anh Tu Vuong Dinh",
    )
    standards.record(
        root,
        slug=slug,
        gate="medical",
        revision="001",
        kind="reject",
        text="Góp ý riêng cho cổng y khoa (không dành cho sửa hình).",
    )


def test_revise_product_prompt_caps_50kb_guidance_and_keeps_required_info(tmp_path: Path) -> None:
    project = create_v2_project_fixture(tmp_path / "projects")
    slug = project.name
    _seed_bloat_standards(tmp_path, slug)

    huge_brief = (
        "Dựng lại cảnh S01, S02, S08 đang báo needs_asset (assets/illustrations/c-glass.png) "
        "bằng asset/component đã có trong `library/medanim/` và `video/src/anatomy/library.json`.\n"
        + ("Bằng chứng duyệt hình lặp lại cho nhiều cảnh. " * 1200)
    )
    assert len(huge_brief.encode("utf-8")) > 50_000

    validation_msg = "Lỗi validate hiện hành: S01 thiếu mascot_pose hợp lệ."
    write_yaml_atomic(
        tmp_path / "topics/logs" / slug / "leader-guidance.yaml",
        {
            "guidance_version": guidance.VERSION,
            "revision": "001",
            "role": "storyboard_director",
            "step": "revise_product",
            "brief": huge_brief,
            "validation_feedback": validation_msg,
            "scenes": ["S01", "S02", "S08"],
            "at": datetime.now(UTC).isoformat(),
        },
    )

    entry = QueueEntry(slug=slug, title="C sủi", question="Uống C sủi?", added=date(2026, 12, 3))
    prompt = runner._build_step_prompt(
        tmp_path, _deps(), entry, project, "revise_product", use_fixer=True,
    )

    prompt_bytes = len(prompt.encode("utf-8"))
    assert prompt_bytes < 15_000, f"revise_product prompt too large: {prompt_bytes} bytes"
    assert "Dựng lại cảnh S01, S02, S08" in prompt
    assert f"topics/logs/{slug}/leader-guidance.yaml" in prompt
    assert validation_msg in prompt
    assert "## Quy tắc cứng" in prompt
    for rule in runner.HARD_RULES:
        assert f"- {rule}" in prompt


def test_unrelated_step_blocks_are_excluded_from_prompt(tmp_path: Path) -> None:
    project = create_v2_project_fixture(tmp_path / "projects")
    slug = project.name
    _seed_bloat_standards(tmp_path, slug)

    # Guidance belongs to `draft`, so it must NOT leak into `revise_product` or `storyboard_design`.
    write_yaml_atomic(
        tmp_path / "topics/logs" / slug / "leader-guidance.yaml",
        {
            "guidance_version": guidance.VERSION,
            "revision": "001",
            "role": "writer",
            "step": "draft",
            "brief": "Chỉ đạo riêng cho bước viết kịch bản draft.",
            "at": datetime.now(UTC).isoformat(),
        },
    )

    entry = QueueEntry(slug=slug, title="C sủi", question="Uống C sủi?", added=date(2026, 12, 3))

    for step in ("revise_product", "storyboard_design"):
        prompt = runner._build_step_prompt(
            tmp_path, _deps(), entry, project, step, use_fixer=(step == "revise_product"),
        )
        assert len(prompt.encode("utf-8")) < 15_000, f"{step} prompt too large"
        assert "Bản viết lại mẫu" not in prompt
        assert "Đánh giá tổng quan: Vì sao kịch bản này nghe rất AI?" not in prompt
        assert "Quyết định Trạm repair lặp" not in prompt
        assert "Góp ý riêng cho cổng y khoa" not in prompt
        assert "Chỉ đạo riêng cho bước viết kịch bản draft." not in prompt

    # Script step (`revise_medical`) still receives Stage 1 standard and medical gate feedback.
    script_deps = runner.RunDeps(
        create_project=lambda root, item: root / "projects" / item.slug,
        read_state=lambda _p: WorkflowState.NEEDS_MEDICAL_REVISION,
        reject_note=lambda _p: "L01: chỉnh lại giọng tự nhiên hơn.",
        python_steps={},
        changed_code_paths=lambda _r: [],
        invoke=lambda *a, **kw: (_ for _ in ()).throw(AssertionError("must not invoke agent")),
    )
    script_prompt = runner._build_step_prompt(tmp_path, script_deps, entry, project, "revise_medical")
    assert "Giai đoạn 1 · v1" in script_prompt
    assert "Góp ý riêng cho cổng y khoa" in script_prompt
    assert "Quyết định Trạm repair lặp" not in script_prompt


def test_fix_ledger_keeps_only_recent_n_entries_and_caps_size(tmp_path: Path) -> None:
    slug = "test-ledger-cap"
    for idx in range(1, 8):
        runner.record_fix_attempt(
            tmp_path,
            slug,
            revision="001",
            step="storyboard_design",
            owner_role="storyboard_director",
            scenes=[f"S{idx:02d}"],
            issues=[f"PR1-{idx:02d}"],
            outcome="rejected",
            rejection=f"Lỗi lượt {idx}: " + ("chi tiết lỗi rất dài " * 80),
        )

    block = runner._fix_ledger_prompt_block(tmp_path, slug, revision="001", step="storyboard_design")
    assert len(block.encode("utf-8")) <= runner.FIX_LEDGER_MAX_BYTES
    # Only the last 3 entries (5, 6, 7) are included; older entries (1..4) are omitted.
    for old_idx in range(1, 5):
        assert f"Lỗi lượt {old_idx}:" not in block
    for recent_idx in range(5, 8):
        assert f"Lỗi lượt {recent_idx}:" in block
    assert f"topics/logs/{slug}/fix-ledger.yaml" in block


def test_hard_rules_include_concise_final_report_rule() -> None:
    assert any(
        "ngắn gọn" in rule
        and "tệp đã sửa" in rule
        and "lệnh kiểm" in rule
        and "nội dung sản phẩm" in rule
        for rule in runner.HARD_RULES
    )


def test_old_doctor_feedback_for_revise_product_is_never_dropped(tmp_path: Path) -> None:
    project = create_v2_project_fixture(tmp_path / "projects")
    slug = project.name

    # Record an older rule (entry #1) followed by 5 newer entries for the same step.
    standards.record(
        tmp_path,
        slug=slug,
        gate="video",
        revision="001",
        kind="reject",
        text=(
            "Luật cũ bắt buộc: không gắn nhãn Ống thận lên hình gan.\n"
            "### 4. Bản viết lại mẫu\n"
            + ("Ví dụ dài không cần chép vào prompt. " * 40)
        ),
    )
    for idx in range(1, 6):
        standards.record(
            tmp_path,
            slug=slug,
            gate="tram-12",
            revision="001",
            kind="comment",
            text=f"Góp ý mới hơn #{idx} cho Trạm 12.",
        )

    entry = QueueEntry(slug=slug, title="C sủi", question="Uống C sủi?", added=date(2026, 12, 3))
    prompt = runner._build_step_prompt(
        tmp_path, _deps(), entry, project, "revise_product", use_fixer=True,
    )

    # The oldest relevant entry (outside the newest 3) MUST still be present in full rule form,
    # while its long sample-rewrite block is stripped.
    assert "Luật cũ bắt buộc: không gắn nhãn Ống thận lên hình gan." in prompt
    assert "Ví dụ dài không cần chép vào prompt." not in prompt
    for idx in range(1, 6):
        assert f"Góp ý mới hơn #{idx} cho Trạm 12." in prompt


def test_summarize_visual_evidence_deduplicates_shared_asset_rejections() -> None:
    scenes = [f"S{i:02d}" for i in range(1, 25)]
    visual_evidence = [
        {
            "asset": "assets/illustrations/effervescent-c-glass.png",
            "scenes": scenes,
            "last_prompt": "Flat 2D matte glass of fizzy water beside tube.",
            "rejections": [
                {
                    "report": f"reviews/visual/review-0{rnd}.yaml",
                    "scene": scene,
                    "reason": f"Round {rnd}: Manifest ghi nguồn FLUX; R5 không cho dùng FLUX.",
                    "layout_issues": ["Lặp ảnh ở nhiều cảnh"],
                    "style_issues": ["style_medical_art: FLUX"],
                }
                for rnd in (5, 6, 7)
                for scene in scenes
            ],
        }
    ]
    summary = repair_service._summarize_visual_evidence(visual_evidence)
    assert len(summary.encode("utf-8")) < 3_000
    assert "effervescent-c-glass.png" in summary
    assert "review-07.yaml" in summary
    assert "Round 7:" in summary
