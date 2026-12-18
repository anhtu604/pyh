"""Tests for FX.39 storyboard direction lint (advisory warnings only)."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from pathlib import Path

import pytest

from healthvideo.commands import operator as operator_cmd
from healthvideo.domain.director_lint import DirectorIssue, lint_storyboard_direction
from healthvideo.domain.project_v2 import ProjectManifestV2
from healthvideo.domain.quality_standards import (
    R5Action,
    R5Anchor,
    R5Block,
    R5Contract,
    R5Question,
    R5Shot,
    R5TextWindow,
)
from healthvideo.domain.storyboard import (
    Scene,
    SceneAnatomy,
    SceneSFX,
    Storyboard,
    TextEntrance,
)
from healthvideo.storage.files import read_yaml, write_text_atomic, write_yaml_atomic
from healthvideo.workflows.create_project_v2 import create_project_v2
from healthvideo.workflows.dashboard import review_bundle
from healthvideo.workflows.gate_review import (
    hash_reviewed_artifacts,
    medical_reviewed_paths,
    video_reviewed_paths,
)


def _r5_contract() -> R5Contract:
    return R5Contract(
        questions=(
            R5Question(id="Q1", text="Câu hỏi 1", hook_line_id="L01", answer_line_ids=("L01",)),
            R5Question(id="Q2", text="Câu hỏi 2", hook_line_id="L02", answer_line_ids=("L02",)),
        ),
        blocks=(
            R5Block(
                id="B1",
                line_ids=("L01", "L02"),
                question_ids=("Q1", "Q2"),
                takeaway_line_id="L02",
                professional_update=True,
            ),
        ),
    )


def _story_board(
    scenes: tuple[Scene, ...],
    *,
    title: str = "Men gan tăng: đọc đúng tờ phiếu",
    r5: bool = False,
    format_profile: str = "youtube_long",
) -> Storyboard:
    return Storyboard(
        title=title,
        format_profile=format_profile,  # type: ignore[arg-type]
        quality_profile="r5_v1" if r5 else None,
        r5_contract=_r5_contract() if r5 else None,
        scenes=scenes,
    )


def _scene_start() -> R5Anchor:
    return R5Anchor(kind="scene_start")


def _scene_end() -> R5Anchor:
    return R5Anchor(kind="scene_end")


def test_director_issue_to_dict_and_warn_severity() -> None:
    issue = DirectorIssue(scene_id="S03", rule="type_budget", message="Quá 2 cụm.")
    assert issue.severity == "warn"
    assert issue.to_dict() == {
        "scene_id": "S03",
        "rule": "type_budget",
        "message": "Quá 2 cụm.",
        "severity": "warn",
    }


def test_title_card_opening_positive_same_title() -> None:
    board = _story_board(
        title="Men gan tăng: đọc đúng tờ phiếu",
        scenes=(
            Scene(
                id="S01",
                start_frame=0,
                duration_frames=90,
                narration="Thấy ALT tăng trên tờ phiếu xét nghiệm, khoan mua thuốc bổ gan.",
                on_screen_text="  MEN GAN TĂNG:   đọc đúng tờ phiếu ",
                chapter_id="CH01",
                visual="whiteboard",
            ),
        ),
    )
    issues = lint_storyboard_direction(board)
    assert [(i.scene_id, i.rule, i.severity) for i in issues] == [
        ("S01", "title_card_opening", "warn")
    ]


@pytest.mark.parametrize(
    "narration",
    [
        "Xin chào mọi người, hôm nay xem tờ phiếu men gan.",
        "Chào các bạn! Mình cùng tìm hiểu về men gan tăng.",
        "Chào mừng đến với kênh sức khỏe dự phòng.",
        "Hôm nay chúng ta nói về than hoạt tính.",
    ],
)
def test_title_card_opening_positive_greeting(narration: str) -> None:
    board = _story_board(
        scenes=(
            Scene(
                id="S01",
                start_frame=0,
                duration_frames=90,
                narration=narration,
                on_screen_text="ALT, AST tăng có nghĩa gì?",
                chapter_id="CH01",
                visual="whiteboard",
            ),
        ),
    )
    issues = lint_storyboard_direction(board)
    assert [(i.scene_id, i.rule, i.severity) for i in issues] == [
        ("S01", "title_card_opening", "warn")
    ]


def test_title_card_opening_negative_visual_hook() -> None:
    board = _story_board(
        scenes=(
            Scene(
                id="C01",
                start_frame=0,
                duration_frames=90,
                narration="Xin chào từ clip phụ.",
                on_screen_text="Men gan tăng: đọc đúng tờ phiếu",
                clip_only="CL01",
                visual="whiteboard",
            ),
            Scene(
                id="S01",
                start_frame=0,
                duration_frames=90,
                narration="Thấy ALT, AST tăng, khoan vội mua đồ mát gan.",
                on_screen_text="Khoan vội mua đồ mát gan",
                chapter_id="CH01",
                visual="whiteboard",
            ),
        ),
    )
    rules = [i.rule for i in lint_storyboard_direction(board)]
    assert "title_card_opening" not in rules


@pytest.mark.parametrize(
    "text",
    [
        "Dòng 1\nDòng 2\nDòng 3",
        "Ý một • Ý hai • Ý ba",
        "Men gan tăng; khoan mua mát gan; tìm nguyên nhân",
        "Cụm 1 | Cụm 2 | Cụm 3",
    ],
)
def test_type_budget_positive(text: str) -> None:
    board = _story_board(
        scenes=(
            Scene(
                id="S02",
                start_frame=0,
                duration_frames=90,
                narration="Giải thích nguyên nhân tăng men gan.",
                on_screen_text=text,
                chapter_id="CH01",
                visual="whiteboard",
            ),
        ),
    )
    issues = [i for i in lint_storyboard_direction(board) if i.rule == "type_budget"]
    assert [(i.scene_id, i.rule, i.severity) for i in issues] == [
        ("S02", "type_budget", "warn")
    ]


@pytest.mark.parametrize(
    "text",
    [
        "ALT tăng gấp 3 lần",
        "ALT tăng gấp 3 lần\nTìm nguyên nhân trước",
        "ALT tăng; cần tìm nguyên nhân",
        "Cụm chính | Dòng phụ ngắn",
    ],
)
def test_type_budget_negative(text: str) -> None:
    board = _story_board(
        scenes=(
            Scene(
                id="S02",
                start_frame=0,
                duration_frames=90,
                narration="Giải thích nguyên nhân tăng men gan.",
                on_screen_text=text,
                chapter_id="CH01",
                visual="whiteboard",
            ),
        ),
    )
    issues = [i for i in lint_storyboard_direction(board) if i.rule == "type_budget"]
    assert issues == []


def test_punch_without_sfx_positive_and_negative() -> None:
    takeaway_shot = R5Shot(
        id="S02_SH01",
        kind="recap",
        tier=None,
        component="TakeawayCard",
        asset_paths=(),
        question_ids=("Q1",),
        start=_scene_start(),
        end=_scene_end(),
        actions=(),
        text_windows=(
            R5TextWindow(
                kind="takeaway",
                text="Ăn kiêng chưa phải cách chữa ung thư.",
                start=_scene_start(),
                end=_scene_end(),
            ),
        ),
    )
    label_shot = R5Shot(
        id="S01_SH01",
        kind="story",
        tier=None,
        component="StoryShot",
        asset_paths=(),
        question_ids=("Q1",),
        start=_scene_start(),
        end=_scene_end(),
        actions=(),
        text_windows=(
            R5TextWindow(
                kind="label",
                text="Gan và túi mật",
                start=_scene_start(),
                end=_scene_end(),
            ),
        ),
    )

    board_missing_sfx = _story_board(
        r5=True,
        scenes=(
            Scene(
                id="S01",
                start_frame=0,
                duration_frames=90,
                narration="Giới thiệu cơ chế hấp phụ trong lòng ruột.",
                on_screen_text="Lòng ruột",
                chapter_id="CH01",
                visual="whiteboard",
                shots=(label_shot,),
            ),
            Scene(
                id="S02",
                start_frame=90,
                duration_frames=90,
                narration="Ăn kiêng chưa phải cách chữa ung thư.",
                on_screen_text="Chốt ý chính",
                chapter_id="CH01",
                visual="whiteboard",
                shots=(takeaway_shot,),
            ),
        ),
    )
    issues = [i for i in lint_storyboard_direction(board_missing_sfx) if i.rule == "punch_without_sfx"]
    assert [(i.scene_id, i.rule, i.severity) for i in issues] == [
        ("S02", "punch_without_sfx", "warn")
    ]

    board_with_sfx = board_missing_sfx.model_copy(
        update={
            "scenes": (
                board_missing_sfx.scenes[0],
                board_missing_sfx.scenes[1].model_copy(
                    update={"sfx": (SceneSFX(id="chime-warm", at="start"),)}
                ),
            )
        }
    )
    issues_with_sfx = [
        i for i in lint_storyboard_direction(board_with_sfx) if i.rule == "punch_without_sfx"
    ]
    assert issues_with_sfx == []


def test_long_static_positive_and_negative_legacy() -> None:
    board = _story_board(
        scenes=(
            Scene(
                id="S01",
                start_frame=0,
                duration_frames=180,
                narration="Cảnh kể chuyện dài 6 giây đứng yên hoàn toàn.",
                on_screen_text="Đứng yên 6 giây",
                chapter_id="CH01",
                visual="whiteboard",
            ),
            Scene(
                id="S02",
                start_frame=180,
                duration_frames=150,
                narration="Cảnh đúng 5 giây không bị cảnh báo.",
                on_screen_text="Đúng 5 giây",
                chapter_id="CH01",
                visual="whiteboard",
            ),
            Scene(
                id="S03",
                start_frame=330,
                duration_frames=210,
                narration="Cảnh 7 giây có chữ xuất hiện ở giây thứ 2.",
                on_screen_text="Ý 1; Ý 2",
                entrances=(
                    TextEntrance(text="Ý 1", start_frame=0),
                    TextEntrance(text="Ý 2", start_frame=60),
                ),
                chapter_id="CH01",
                visual="whiteboard",
            ),
        ),
    )
    issues = [i for i in lint_storyboard_direction(board) if i.rule == "long_static"]
    assert [(i.scene_id, i.rule, i.severity) for i in issues] == [
        ("S01", "long_static", "warn")
    ]


def test_long_static_negative_r5_phrase_action() -> None:
    shot_with_phrase = R5Shot(
        id="S01_SH01",
        kind="story",
        tier=None,
        component="StoryShot",
        asset_paths=(),
        question_ids=("Q1",),
        start=_scene_start(),
        end=_scene_end(),
        actions=(
            R5Action(
                actor="Mũi kim",
                compartment="Mặt da",
                change="xuyên qua lớp ngoài",
                outcome="Mở lối vào dưới da",
                start=R5Anchor(kind="phrase", line_id="L01", phrase="xuyên qua"),
                end=_scene_end(),
            ),
        ),
        text_windows=(),
    )
    board = _story_board(
        r5=True,
        scenes=(
            Scene(
                id="S01",
                start_frame=0,
                duration_frames=180,
                script_line_id="L01",
                narration="Đầu kim có thể xuyên qua lớp ngoài của da.",
                on_screen_text="Hàng rào da",
                chapter_id="CH01",
                visual="whiteboard",
                shots=(shot_with_phrase,),
            ),
        ),
    )
    issues = [i for i in lint_storyboard_direction(board) if i.rule == "long_static"]
    assert issues == []


def test_real_data_fixture_type_budget_men_gan_s01() -> None:
    # 2026-12-18 FX.39, dữ liệu thật thay-men-gan-tang-lien-voi-mua-thuoc-bo-gan-mat-gan-uong-coi/S01
    board = _story_board(
        title="Men gan tăng: đọc đúng tờ phiếu trước khi mua thuốc bổ gan",
        scenes=(
            Scene(
                id="S01",
                start_frame=0,
                duration_frames=654,
                narration=(
                    "Thấy ALT, AST tăng, khoan vội mua đồ mát gan bạn nhé. "
                    "Hai con số ấy có thể tăng khi gan bị tổn thương, để men bên trong các tế bào thoát ra máu."
                ),
                on_screen_text="Men gan tăng; khoan mua mát gan; tìm nguyên nhân",
                chapter_id="CH01",
                visual="anatomy_animation",
                anatomy=SceneAnatomy(
                    subject="hepatocyte_sinusoid_unit",
                    state="diseased",
                    severity=0.4,
                    motion="enzyme_leak",
                ),
                visual_takeaway="Tế bào gan tổn thương làm men thoát ra dòng máu.",
            ),
        ),
    )
    issues = lint_storyboard_direction(board)
    assert [(i.scene_id, i.rule, i.severity) for i in issues] == [
        ("S01", "type_budget", "warn")
    ]


def test_real_data_fixture_long_static_hiv_s02() -> None:
    # 2026-12-18 FX.39, dữ liệu thật nghi-phoi-nhiem-hiv-rach-bao-cao-su-dam-kim-tiem-72-gio-vang/S02
    board = _story_board(
        title="Rách bao hoặc dẫm kim tiêm: Khi nào cần thuốc dự phòng HIV?",
        r5=True,
        scenes=(
            Scene(
                id="S02",
                start_frame=0,
                duration_frames=169,
                script_line_id="L01",
                narration="Bạn có thể đang lo một chuyện. Vi rút có vào cơ thể qua chỗ vừa tiếp xúc không?",
                on_screen_text="Hàng rào bề mặt da → Vị trí tiếp xúc",
                chapter_id="CH01",
                visual="whiteboard",
                shots=(
                    R5Shot(
                        id="S02_SH01",
                        kind="story",
                        tier=None,
                        component="StoryShot",
                        asset_paths=("assets/r5/servier-skin-cross-section.png",),
                        question_ids=("Q1",),
                        start=_scene_start(),
                        end=_scene_end(),
                        actions=(
                            R5Action(
                                actor="Hàng rào bề mặt da",
                                compartment="Vị trí tiếp xúc",
                                change="surface",
                                outcome="Hàng rào bề mặt da và niêm mạc là lớp chắn đầu tiên.",
                                start=_scene_start(),
                                end=_scene_end(),
                            ),
                        ),
                        text_windows=(
                            R5TextWindow(
                                kind="label",
                                text="Hàng rào bề mặt",
                                start=_scene_start(),
                                end=_scene_end(),
                            ),
                        ),
                    ),
                ),
            ),
        ),
    )
    issues = lint_storyboard_direction(board)
    assert [(i.scene_id, i.rule, i.severity) for i in issues] == [
        ("S02", "long_static", "warn")
    ]


def test_director_lint_json_excluded_from_gate_hashes(tmp_path: Path) -> None:
    project_dir = create_project_v2(
        tmp_path,
        "fx39-hash-check",
        "Kiểm hash cổng",
        now=datetime(2026, 12, 18, 10, 0, tzinfo=UTC),
    )
    rev = project_dir / "revisions" / "001"
    write_yaml_atomic(rev / "evidence/ledger.yaml", {"claims": [], "records": []})
    write_yaml_atomic(rev / "script/script.yaml", {"title": "Kiểm hash cổng", "lines": []})
    write_yaml_atomic(
        rev / "storyboard/storyboard.yaml",
        {"title": "Kiểm hash cổng", "format_profile": "vertical_clip", "scenes": []},
    )
    write_yaml_atomic(rev / "assets/asset-manifest.yaml", {"assets": []})
    write_text_atomic(rev / "renders/render-manifest.json", "{}\n")
    (rev / "renders/video.mp4").write_bytes(b"fake-mp4")

    director_path = rev / "reviews/director-lint.json"
    write_text_atomic(
        director_path,
        json.dumps({"issues": [{"scene_id": "S01", "rule": "type_budget", "message": "a", "severity": "warn"}]}),
    )

    med_paths = medical_reviewed_paths(rev)
    vid_paths = video_reviewed_paths(rev)
    assert "reviews/director-lint.json" not in med_paths
    assert "reviews/director-lint.json" not in vid_paths
    assert all(path.name != "director-lint.json" for path in med_paths.values())
    assert all(path.name != "director-lint.json" for path in vid_paths.values())

    med_before = hash_reviewed_artifacts(med_paths, revision_root=rev)
    vid_before = hash_reviewed_artifacts(vid_paths, revision_root=rev)

    write_text_atomic(
        director_path,
        json.dumps({"issues": [{"scene_id": "S09", "rule": "long_static", "message": "changed", "severity": "warn"}]}),
    )

    med_after = hash_reviewed_artifacts(medical_reviewed_paths(rev), revision_root=rev)
    vid_after = hash_reviewed_artifacts(video_reviewed_paths(rev), revision_root=rev)
    assert med_after == med_before
    assert vid_after == vid_before


def test_operator_echo_and_dashboard_expose_director_lint(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    root = tmp_path
    project_dir = create_project_v2(
        root / "projects",
        "fx39-ui-check",
        "Kiểm UI cảnh báo",
        now=datetime(2026, 12, 18, 10, 0, tzinfo=UTC),
    )
    project = ProjectManifestV2.model_validate(read_yaml(project_dir / "project.yaml"))
    rev = project_dir / "revisions" / "001"
    payload = {
        "issues": [
            {
                "scene_id": "S03",
                "rule": "type_budget",
                "message": "on_screen_text có 3 cụm/dòng (> 2).",
                "severity": "warn",
            }
        ]
    }
    write_text_atomic(rev / "reviews/director-lint.json", json.dumps(payload, ensure_ascii=False))

    operator_cmd._echo_director_lint(project_dir, "001")
    out = capsys.readouterr().out
    assert "warn [S03] (type_budget): on_screen_text có 3 cụm/dòng (> 2)." in out

    script_tab = review_bundle(root, project_dir, project, tab="script")
    assert script_tab["director_lint"] == payload

    full_bundle = review_bundle(root, project_dir, project)
    assert full_bundle["director_lint"] == payload


def test_submit_storyboard_writes_director_lint_and_tolerates_lint_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from healthvideo.workflows import draft, storyboard_design
    from healthvideo.workflows.draft import submit_draft
    from tests.workflows.test_draft import SOURCE, _evidence_ready

    monkeypatch.setattr(draft, "validate_render_inputs", lambda *_a, **_kw: [])
    project = _evidence_ready(tmp_path)
    submit_draft(
        project,
        SOURCE / "script/script.yaml",
        SOURCE / "storyboard/storyboard.yaml",
        SOURCE / "assets/asset-manifest.yaml",
    )
    rev = project / "revisions/001"
    board_data = read_yaml(rev / "storyboard/storyboard.yaml")
    board_data["scenes"][0]["on_screen_text"] = "Ý một; Ý hai; Ý ba"
    board_file = tmp_path / "board-warn.yaml"
    write_yaml_atomic(board_file, board_data)

    changed = storyboard_design.submit_storyboard_design(
        project,
        board_file,
        rev / "assets/asset-manifest.yaml",
    )
    assert changed.state.value == "draft_ready"
    director_path = rev / "reviews/director-lint.json"
    assert director_path.is_file()
    saved = json.loads(director_path.read_text(encoding="utf-8"))
    assert any(
        item["scene_id"] == board_data["scenes"][0]["id"]
        and item["rule"] == "type_budget"
        and item["severity"] == "warn"
        for item in saved["issues"]
    )

    def _boom(_storyboard: Storyboard) -> list[DirectorIssue]:
        raise RuntimeError("simulated director lint failure")

    monkeypatch.setattr(storyboard_design, "lint_storyboard_direction", _boom)
    with caplog.at_level(logging.WARNING, logger="healthvideo.workflows.storyboard_design"):
        changed2 = storyboard_design.submit_storyboard_design(
            project,
            board_file,
            rev / "assets/asset-manifest.yaml",
        )
    assert changed2.state.value == "draft_ready"
    assert any("director lint failed" in rec.getMessage() for rec in caplog.records)
