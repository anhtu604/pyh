"""FX.22 tests: PB myth-rebuttal series detection, script QA, MythOpener storyboard rules, prompts, and medical gate."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from healthvideo.domain.evidence import EvidenceClaim, SourceRecord
from healthvideo.domain.explainer import (
    Explainer,
    ExplainerLayer,
    LayerVisual,
    SkippedLayer,
)
from healthvideo.domain.hook_outro import CHANNEL_OUTRO_TEXT
from healthvideo.domain.project_v2 import ProjectManifestV2
from healthvideo.domain.quality_standards import (
    R5_COMPONENT_IDS,
    R5Action,
    R5Anchor,
    R5Block,
    R5Contract,
    R5Question,
    R5Shot,
    R5TextWindow,
    pb_storyboard_findings,
    resolve_myth_stamp_frame,
    storyshot_share_findings,
    validate_pb_storyboard,
    validate_r5_contract,
)
from healthvideo.domain.queue import QueueEntry
from healthvideo.domain.script import (
    Script,
    ScriptLine,
    extract_myth_quote,
    has_myth_label,
)
from healthvideo.domain.script_style import lint_script_style
from healthvideo.domain.storyboard import (
    MascotPose,
    Scene,
    Storyboard,
    VisualAssetRef,
    validate_style_a_mascot_poses,
)
from healthvideo.project_codes import (
    is_myth_rebuttal_code,
    is_myth_rebuttal_project,
    is_myth_rebuttal_series,
)
from healthvideo.qa.script import lint_project_script, review_pb_script, review_script
from healthvideo.render.motion_estimate import estimate_motion_report, motion_findings
from healthvideo.render.quality import (
    R5RuntimeStoryboard,
    measure_r5_quality,
    resolve_r5_shots,
    screen_text_only_segments,
)
from healthvideo.storage.files import write_yaml_atomic
from healthvideo.workflows import incidents, review_html, runner


def _write_codes(root: Path, mapping: dict[str, str]) -> None:
    write_yaml_atomic(root / "topics" / "project-codes.yaml", {"version": 1, "codes": mapping})


def _pb_script(
    myth_text: str = "Mẹo truyền miệng: “Nuốt than vào là hút sạch độc trong người”",
    *,
    myth_purpose: str = "myth_quote",
    second_purpose: str = "content",
    extra_myth: bool = False,
) -> Script:
    lines = [
        ScriptLine(id="N01", text=myth_text, purpose=myth_purpose),  # type: ignore[arg-type]
        ScriptLine(
            id="N02",
            text="Khoan đã, sự thật là than hoạt tính không hút mọi chất độc trong cơ thể.",
            purpose=second_purpose,  # type: ignore[arg-type]
            claim_id="C01",
            source_marker="[1]",
        ),
        ScriptLine(
            id="N03",
            text="Vậy khi nào bác sĩ mới cân nhắc dùng than hoạt tính?",
            purpose="content",
            claim_id="C01",
            source_marker="[1]",
        ),
        ScriptLine(id="N04", text=CHANNEL_OUTRO_TEXT, purpose="outro"),
    ]
    if extra_myth:
        lines.insert(
            2,
            ScriptLine(
                id="N02B",
                text="Mẹo truyền miệng: “Uống than mỗi sáng giải độc gan”",
                purpose="myth_quote",
            ),
        )
    return Script(title="Than hoạt tính", format_profile="explain_first_v1", lines=lines)


def _explainer() -> Explainer:
    return Explainer(
        topic_question="Than hoạt tính có hút sạch độc trong người không?",
        organ_system="Đường tiêu hóa",
        layers=(
            ExplainerLayer(
                id="L1",
                layer="anatomy",
                concept="Dạ dày và ruột",
                plain_explanation="Nơi tiếp nhận chất vừa nuốt vào.",
                visual=LayerVisual(
                    kind="anatomy_animation",
                    subject="stomach_tract",
                    motion="hiện dạ dày và ruột",
                ),
                claim_ids=("C01",),
            ),
            ExplainerLayer(
                id="L2",
                layer="pathophysiology",
                concept="Hấp phụ trên bề mặt than",
                plain_explanation="Than chỉ giữ một số chất còn nằm trong lòng ruột.",
                visual=LayerVisual(
                    kind="process_animation",
                    subject="charcoal_adsorption",
                    motion="hạt bám vào lỗ xốp",
                ),
                claim_ids=("C01",),
            ),
        ),
        skipped_layers=(
            SkippedLayer(layer="physiology", reason="tập trung vào hấp phụ"),
            SkippedLayer(layer="pathology", reason="không cần mô bệnh học"),
        ),
    )


def _r5_contract() -> R5Contract:
    return R5Contract(
        questions=(
            R5Question(
                id="Q1",
                text="than hoạt tính không hút mọi chất độc",
                hook_line_id="N02",
                answer_line_ids=("N02",),
            ),
            R5Question(
                id="Q2",
                text="khi nào bác sĩ mới cân nhắc dùng than hoạt tính",
                hook_line_id="N03",
                answer_line_ids=("N03",),
            ),
        ),
        blocks=(
            R5Block(
                id="B01",
                line_ids=("N01", "N02", "N03"),
                question_ids=("Q1", "Q2"),
                takeaway_line_id="N03",
                professional_update=True,
            ),
        ),
    )


def _pb_storyboard(
    script: Script,
    *,
    bubble_text: str = "Nuốt than vào là hút sạch độc trong người",
    s01_duration: int = 110,
    s01_component: str = "MythOpener",
    s01_actions: tuple[R5Action, ...] = (),
    s01_start_frame: int = 0,
    s01_line_id: str | None = "N01",
) -> Storyboard:
    s01_windows = (
        (
            R5TextWindow(
                kind="label",
                text=bubble_text,
                start=R5Anchor(kind="scene_start"),
                end=R5Anchor(kind="scene_end"),
            ),
        )
        if bubble_text
        else ()
    )
    s01 = Scene(
        id="S01",
        start_frame=s01_start_frame,
        duration_frames=s01_duration,
        narration=script.lines[0].text,
        on_screen_text="Mẹo sai" if s01_component != "MythOpener" else None,
        script_line_id=s01_line_id,
        chapter_id="CH01",
        visual="whiteboard",
        visual_assets=(),
        shots=(
            R5Shot(
                id="S01_SH01",
                kind="story",
                tier=None,
                component=s01_component,  # type: ignore[arg-type]
                asset_paths=(),
                question_ids=("Q1",),
                start=R5Anchor(kind="scene_start"),
                end=R5Anchor(kind="scene_end"),
                actions=s01_actions,
                text_windows=s01_windows,
            ),
        ),
    )
    s02 = Scene(
        id="S02",
        start_frame=s01_start_frame + s01_duration,
        duration_frames=96,
        narration=script.lines[1].text,
        on_screen_text="Than hoạt tính không hút mọi chất độc",
        script_line_id="N02",
        chapter_id="CH01",
        claim_id="C01",
        source_marker="[1]",
        visual="whiteboard",
        visual_assets=(VisualAssetRef(path="assets/brand/explain.png", role="mascot", pose=MascotPose.EXPLAIN),),
        shots=(
            R5Shot(
                id="S02_SH01",
                kind="story",
                tier=None,
                component="StoryShot",
                asset_paths=(),
                question_ids=("Q1",),
                start=R5Anchor(kind="scene_start"),
                end=R5Anchor(kind="scene_end"),
                actions=(),
                text_windows=(),
            ),
        ),
    )
    s03 = Scene(
        id="S03",
        start_frame=s01_start_frame + s01_duration + 96,
        duration_frames=96,
        narration=script.lines[2].text,
        on_screen_text="Khi nào bác sĩ cân nhắc dùng than?",
        script_line_id="N03",
        chapter_id="CH01",
        claim_id="C01",
        source_marker="[1]",
        visual="whiteboard",
        visual_assets=(VisualAssetRef(path="assets/brand/point_up.png", role="mascot", pose=MascotPose.POINT_UP),),
        shots=(
            R5Shot(
                id="S03_SH01",
                kind="recap",
                tier=None,
                component="TakeawayCard",
                asset_paths=(),
                question_ids=("Q2",),
                start=R5Anchor(kind="scene_start"),
                end=R5Anchor(kind="scene_end"),
                actions=(),
                text_windows=(
                    R5TextWindow(
                        kind="question",
                        text="Khi nào bác sĩ cân nhắc dùng than?",
                        start=R5Anchor(kind="scene_start"),
                        end=R5Anchor(kind="scene_end"),
                    ),
                ),
            ),
        ),
    )
    s04 = Scene(
        id="S04",
        start_frame=s01_start_frame + s01_duration + 192,
        duration_frames=120,
        narration=CHANNEL_OUTRO_TEXT,
        script_line_id="N04",
        chapter_id="CH01",
        visual="brand_outro",
        visual_assets=(
            VisualAssetRef(path="assets/brand/logo.svg", role="brand"),
            VisualAssetRef(path="assets/brand/welcome.png", role="mascot", pose=MascotPose.WELCOME),
        ),
        shots=(
            R5Shot(
                id="S04_SH01",
                kind="story",
                tier=None,
                component="StoryShot",
                asset_paths=(),
                question_ids=(),
                start=R5Anchor(kind="scene_start"),
                end=R5Anchor(kind="scene_end"),
                actions=(),
                text_windows=(),
            ),
        ),
    )
    return Storyboard(
        title="Than hoạt tính",
        format_profile="youtube_long",
        quality_profile="r5_v1",
        r5_contract=_r5_contract(),
        scenes=(s01, s02, s03, s04),
    )


def test_is_myth_rebuttal_series_detection_is_readonly_and_pb_only(tmp_path: Path) -> None:
    assert is_myth_rebuttal_code("PB-N01") is True
    assert is_myth_rebuttal_code("PB-D01") is True
    assert is_myth_rebuttal_code("PB-N123") is True
    assert is_myth_rebuttal_code("PYH-001") is False
    assert is_myth_rebuttal_code("GD-D01") is False
    assert is_myth_rebuttal_code("PB-X01") is False
    assert is_myth_rebuttal_code(None) is False

    # Missing registry returns False and never creates the registry file.
    assert is_myth_rebuttal_series(tmp_path, "pb-charcoal") is False
    assert not (tmp_path / "topics" / "project-codes.yaml").exists()

    _write_codes(
        tmp_path,
        {
            "pb-charcoal": "PB-N01",
            "pb-long": "PB-D02",
            "other-series": "GD-N01",
            "standard-video": "PYH-001",
        },
    )
    assert is_myth_rebuttal_series(tmp_path, "pb-charcoal") is True
    assert is_myth_rebuttal_series(tmp_path, "pb-long") is True
    assert is_myth_rebuttal_series(tmp_path, "other-series") is False
    assert is_myth_rebuttal_series(tmp_path, "standard-video") is False
    assert is_myth_rebuttal_series(tmp_path, "unregistered") is False

    proj = tmp_path / "projects" / "pb-charcoal"
    rev = proj / "revisions" / "001"
    rev.mkdir(parents=True)
    assert is_myth_rebuttal_project(proj) is True
    assert is_myth_rebuttal_project(rev) is True
    assert is_myth_rebuttal_project(tmp_path / "projects" / "standard-video") is False


def test_myth_quote_helpers_and_pb_script_qa_pass_valid_case() -> None:
    text = "Mẹo truyền miệng: “Nuốt than vào là hút sạch độc trong người”"
    assert has_myth_label(text) is True
    assert extract_myth_quote(text) == "Nuốt than vào là hút sạch độc trong người"

    script = _pb_script(text)
    claims = [
        EvidenceClaim(
            id="C01",
            type="evidence",
            text_public="Than hoạt tính chỉ gắn một số chất trong đường tiêu hóa.",
            text_technical="Activated charcoal adsorbs selected toxins.",
            sources=["S1"],
        )
    ]
    issues = review_script(script, claims, [], explainer=_explainer(), is_pb=True)
    assert [i for i in issues if i.severity == "error"] == []
    assert lint_script_style(script) == []


def test_pb_script_qa_blocks_all_rule_violations() -> None:
    # 1. Missing myth_quote
    no_myth = _pb_script(myth_purpose="content")
    assert any(i.code == "pb_missing_myth_quote" for i in review_pb_script(no_myth))

    # 2. Multiple myth_quote lines
    multi = _pb_script(extra_myth=True)
    assert any(i.code == "pb_multiple_myth_quotes" for i in review_pb_script(multi))

    # 3. myth_quote not first line
    reordered = Script(
        title="PB",
        lines=[
            ScriptLine(id="N01", text="Mở đầu thường.", purpose="content"),
            ScriptLine(
                id="N02",
                text="Mẹo truyền miệng: “Nuốt than vào là hút sạch độc”",
                purpose="myth_quote",
            ),
            ScriptLine(id="N03", text="Phản biện.", purpose="content"),
            ScriptLine(id="N04", text=CHANNEL_OUTRO_TEXT, purpose="outro"),
        ],
    )
    assert any(i.code == "pb_myth_quote_not_first" for i in review_pb_script(reordered))

    # 4. Missing label prefix
    no_label = _pb_script("“Nuốt than vào là hút sạch độc trong người”")
    assert any(i.code == "pb_myth_quote_missing_label" for i in review_pb_script(no_label))

    # 5. Missing quotation marks
    no_quotes = _pb_script("Mẹo truyền miệng: Nuốt than vào là hút sạch độc trong người")
    assert any(i.code == "pb_myth_quote_missing_quotes" for i in review_pb_script(no_quotes))

    # 6. Estimated duration > 4 seconds
    long_myth = _pb_script(
        "Mẹo truyền miệng: “Mỗi sáng uống ba cốc nước pha đầy bột than hoạt tính và chanh nóng "
        "sẽ hút sạch toàn bộ độc tố tích tụ suốt mười năm trong gan thận”"
    )
    assert any(i.code == "pb_myth_quote_too_long" for i in review_pb_script(long_myth))

    # 7. Next line is outro (not content)
    next_outro = Script(
        title="PB",
        lines=[
            ScriptLine(
                id="N01",
                text="Mẹo truyền miệng: “Nuốt than vào là hút sạch độc”",
                purpose="myth_quote",
            ),
            ScriptLine(id="N02", text=CHANNEL_OUTRO_TEXT, purpose="outro"),
        ],
    )
    assert any(i.code == "pb_myth_quote_next_not_content" for i in review_pb_script(next_outro))

    # 8. Real person / channel name blocked, geographic/medical allowlist allowed
    named_channel = _pb_script("Mẹo truyền miệng: “Theo @bacsiMinh uống than giải độc”")
    assert any(i.code == "pb_myth_quote_named_entity" for i in review_pb_script(named_channel))

    named_person = _pb_script("Mẹo truyền miệng: “Bác sĩ Minh nói nuốt than hút sạch độc”")
    assert any(i.code == "pb_myth_quote_named_entity" for i in review_pb_script(named_person))

    allowed_geo = _pb_script("Mẹo truyền miệng: “Người Nhật Bản hay uống nước ấm mỗi sáng”")
    assert not any(i.code == "pb_myth_quote_named_entity" for i in review_pb_script(allowed_geo))

    # 9. Non-PB script with no myth_quote stays completely unaffected
    non_pb_issues = review_script(no_myth, [], [], explainer=_explainer(), is_pb=False)
    assert not any(i.code.startswith("pb_") for i in non_pb_issues)


def test_myth_quote_skips_unclaimed_number_block_and_ai_style_false_positives() -> None:
    script = _pb_script("Mẹo truyền miệng: “Uống 2 viên than là bí mật giải độc”")
    issues = review_script(script, [], [], explainer=_explainer(), is_pb=True)
    assert not any(i.code in {"dose_without_claim", "number_without_claim"} for i in issues)
    assert lint_script_style(script) == []


def test_lint_project_script_applies_pb_rules_by_project_code(tmp_path: Path) -> None:
    _write_codes(tmp_path, {"pb-topic": "PB-N01", "std-topic": "PYH-001"})
    for slug in ("pb-topic", "std-topic"):
        project_dir = tmp_path / "projects" / slug
        rev = project_dir / "revisions" / "001"
        write_yaml_atomic(
            project_dir / "project.yaml",
            ProjectManifestV2(slug=slug, active_revision="001").model_dump(mode="json"),
        )
        write_yaml_atomic(
            rev / "evidence" / "ledger.yaml",
            {
                "claims": [
                    {
                        "id": "C01",
                        "type": "evidence",
                        "text_public": "X",
                        "text_technical": "X",
                        "sources": ["S1"],
                    }
                ]
            },
        )
        write_yaml_atomic(rev / "explainer" / "explainer.yaml", _explainer().model_dump(mode="json"))
        write_yaml_atomic(
            rev / "script" / "script.yaml",
            _pb_script(myth_purpose="content").model_dump(mode="json"),
        )

    pb_issues = lint_project_script(tmp_path / "projects" / "pb-topic")
    std_issues = lint_project_script(tmp_path / "projects" / "std-topic")
    assert any(i.code == "pb_missing_myth_quote" for i in pb_issues)
    assert not any(i.code.startswith("pb_") for i in std_issues)


def test_pb_storyboard_rules_and_myth_opener_exemptions() -> None:
    assert "MythOpener" in R5_COMPONENT_IDS
    script = _pb_script()
    board = _pb_storyboard(script)
    board = board.model_copy(
        update={
            "scenes": tuple(
                scene.model_copy(update={"chapter_id": f"CH{idx:02d}"})
                for idx, scene in enumerate(board.scenes, 1)
            )
        }
    )

    # Valid PB storyboard passes contract, Style A mascot poses (no mascot on S01!), D1, StoryShot, motion.
    validate_pb_storyboard(board, script)
    validate_r5_contract(board, script, is_pb=True)
    validate_style_a_mascot_poses(board)

    runtime = R5RuntimeStoryboard.model_validate({**board.model_dump(), "estimated": True})
    resolved = resolve_r5_shots(runtime)
    assert resolve_myth_stamp_frame(resolved.scenes[0].resolved_shots[0]) == 68
    report = measure_r5_quality(runtime)
    # S01 MythOpener must NOT contribute to D1 text-only segments or D2 story statistics.
    d1_scenes = {sid for seg in screen_text_only_segments(runtime) for sid in seg.scenes}
    assert "S01" not in d1_scenes
    assert report.story.count == 2  # S02 + S04 StoryShots only; S01 MythOpener excluded
    assert not any("S01" in f.get("scenes", ()) for f in storyshot_share_findings(board))
    motion = estimate_motion_report(runtime)
    assert not any("S01" in f.get("scenes", ()) for f in motion_findings(motion))

    # Wrong component on S01 -> blocked
    bad_comp = _pb_storyboard(script, s01_component="StoryShot")
    assert any(f["rule"] == "pb.storyboard.requires_myth_opener" for f in pb_storyboard_findings(bad_comp, script))
    with pytest.raises(incidents.IncidentError, match="MythOpener"):
        validate_r5_contract(bad_comp, script, is_pb=True)

    # Bubble quote mismatch -> blocked
    bad_quote = _pb_storyboard(script, bubble_text="Uống than là hết đau bụng")
    assert any(f["rule"] == "pb.storyboard.bubble_quote_mismatch" for f in pb_storyboard_findings(bad_quote, script))

    # SAI stamp later than 4.0s (> frame 120) -> blocked
    late_stamp = _pb_storyboard(script, s01_duration=240)
    assert any(f["rule"] == "pb.storyboard.stamp_too_late" for f in pb_storyboard_findings(late_stamp, script))

    # Explicit phrase action stamping at <= 4.0s passes; > 4.0s fails
    late_action = (
        R5Action(
            actor="dau_sai",
            compartment="bong_bong_meo_sai",
            change="dong_dau_sai",
            outcome="bac_bo_meo_sai",
            start=R5Anchor(kind="phrase", line_id="N01", phrase="trong người"),
            end=R5Anchor(kind="scene_end"),
        ),
    )
    late_action_board = _pb_storyboard(script, s01_duration=165, s01_actions=late_action)
    assert any(
        f["rule"] == "pb.storyboard.stamp_too_late"
        for f in pb_storyboard_findings(late_action_board, script)
    )


@pytest.mark.parametrize(
    "step",
    ["draft", "script_review", "revise_medical", "storyboard_design", "visual_review", "product_review"],
)
def test_prompts_receive_pb_series_flag_and_rules(tmp_path: Path, step: str) -> None:
    _write_codes(tmp_path, {"pb-topic": "PB-N01", "std-topic": "PYH-001"})
    for slug in ("pb-topic", "std-topic"):
        proj = tmp_path / "projects" / slug
        write_yaml_atomic(
            proj / "project.yaml",
            ProjectManifestV2(slug=slug, active_revision="001").model_dump(mode="json"),
        )
        write_yaml_atomic(
            proj / "revisions" / "001" / "script" / "script.yaml",
            _pb_script().model_dump(mode="json"),
        )
    deps = runner.RunDeps(
        create_project=lambda root, entry: root / "projects" / entry.slug,
        read_state=lambda _p: None,  # type: ignore[arg-type,return-value]
        reject_note=lambda _p: "Sửa N02 cho rõ hơn." if step == "revise_medical" else None,
        python_steps={},
        changed_code_paths=lambda _r: [],
    )
    pb_entry = QueueEntry(slug="pb-topic", title="Than", question="Có nên uống than?", added=date(2026, 12, 16))
    std_entry = QueueEntry(slug="std-topic", title="Gan", question="Men gan tăng?", added=date(2026, 12, 16))
    pb_prompt = runner._build_step_prompt(tmp_path, deps, pb_entry, tmp_path / "projects" / "pb-topic", step)
    std_prompt = runner._build_step_prompt(tmp_path, deps, std_entry, tmp_path / "projects" / "std-topic", step)

    assert "Có (series PB — phản biện mẹo dân gian)" in pb_prompt
    assert "Có (series PB — phản biện mẹo dân gian)" not in std_prompt
    assert "Series PB" in std_prompt


def test_medical_gate_html_and_dashboard_label_myth_quote(tmp_path: Path) -> None:
    project_dir = tmp_path / "projects" / "pb-charcoal"
    rev = project_dir / "revisions" / "001"
    script = _pb_script()
    board = _pb_storyboard(script)
    board = board.model_copy(
        update={
            "scenes": tuple(
                scene.model_copy(update={"chapter_id": f"CH{idx:02d}"})
                for idx, scene in enumerate(board.scenes, 1)
            )
        }
    )
    claim = EvidenceClaim(
        id="C01",
        type="evidence",
        text_public="Than hoạt tính chỉ gắn một số chất trong đường tiêu hóa.",
        text_technical="Activated charcoal adsorbs selected toxins.",
        sources=["S1"],
    )
    source = SourceRecord(id="S1", title="Toxicology Consensus", journal="Clin Toxicol", year=2024)
    write_yaml_atomic(
        rev / "evidence" / "ledger.yaml",
        {"claims": [claim.model_dump(mode="json")], "records": [source.model_dump(mode="json")]},
    )
    write_yaml_atomic(rev / "script" / "script.yaml", script.model_dump(mode="json"))
    write_yaml_atomic(rev / "storyboard" / "storyboard.yaml", board.model_dump(mode="json"))
    write_yaml_atomic(rev / "assets" / "asset-manifest.yaml", {"schema_version": "2.0", "assets": []})
    write_yaml_atomic(
        rev / "script" / "outline.yaml",
        {
            "schema_version": "1.0",
            "title": "Than hoạt tính",
            "chapters": [
                {"id": "CH01", "title": "Mở đầu", "goal": "Phản biện", "claim_ids": ["C01"], "target_seconds": 180},
                {"id": "CH02", "title": "Cơ chế", "goal": "Hấp phụ", "claim_ids": ["C01"], "target_seconds": 180},
                {"id": "CH03", "title": "Giới hạn", "goal": "Khi nào dùng", "claim_ids": ["C01"], "target_seconds": 180},
                {"id": "CH04", "title": "Hành động", "goal": "Xử trí an toàn", "claim_ids": ["C01"], "target_seconds": 180},
            ],
        },
    )
    write_yaml_atomic(project_dir / "distribution.yaml", {"distribution": "tiktok_full"})

    html = review_html.render_medical_packet(rev)
    assert "Mẹo sai (mở đầu)" in html
    assert "Nuốt than vào là hút sạch độc trong người" in html

    ext_html = review_html._external_medical_packet(rev)
    assert "Mẹo sai (mở đầu)" in ext_html

    dashboard_html = (Path(__file__).resolve().parents[2] / "src/healthvideo/workflows/dashboard.html").read_text(
        encoding="utf-8"
    )
    assert "myth_quote" in dashboard_html
    assert "Mẹo sai (mở đầu)" in dashboard_html


def test_submit_script_draft_enforces_pb_rules_before_medical_gate(tmp_path: Path) -> None:
    from healthvideo.domain.project_v2 import WorkflowState
    from healthvideo.workflows.draft import submit_script_draft

    _write_codes(tmp_path, {"pb-charcoal": "PB-N01"})
    project_dir = tmp_path / "projects" / "pb-charcoal"
    rev = project_dir / "revisions" / "001"
    write_yaml_atomic(
        project_dir / "project.yaml",
        ProjectManifestV2(
            slug="pb-charcoal",
            state=WorkflowState.EVIDENCE_READY,
            active_revision="001",
        ).model_dump(mode="json"),
    )
    write_yaml_atomic(
        rev / "evidence" / "ledger.yaml",
        {
            "claims": [
                {
                    "id": "C01",
                    "type": "evidence",
                    "text_public": "Than hoạt tính chỉ gắn một số chất trong đường tiêu hóa.",
                    "text_technical": "Activated charcoal adsorbs selected toxins.",
                    "sources": ["S1"],
                }
            ]
        },
    )
    write_yaml_atomic(rev / "explainer" / "explainer.yaml", _explainer().model_dump(mode="json"))

    bad_script_path = tmp_path / "bad-script.yaml"
    write_yaml_atomic(bad_script_path, _pb_script(myth_purpose="content").model_dump(mode="json"))
    with pytest.raises(ValueError, match="pb_missing_myth_quote"):
        submit_script_draft(project_dir, bad_script_path)

    good_script_path = tmp_path / "good-script.yaml"
    write_yaml_atomic(good_script_path, _pb_script().model_dump(mode="json"))
    updated = submit_script_draft(project_dir, good_script_path)
    assert updated.state is WorkflowState.DRAFT_READY
