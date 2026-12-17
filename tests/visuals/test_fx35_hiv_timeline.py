"""FX.35 tests: hiv_exposure_timeline registration, topic coherence, and mechanism shots."""
from pathlib import Path

import pytest

from healthvideo.domain.quality_standards import (
    _ANATOMY_DOMAINS,
    _SUBJECT_TO_DOMAIN,
    scene_anatomy_topic_findings,
    validate_r5_contract,
)
from healthvideo.domain.script import Script
from healthvideo.domain.storyboard import (
    SUPPORTED_ANATOMY_SUBJECTS,
    Scene,
    Storyboard,
    validate_anatomy_subjects,
)
from healthvideo.render.quality import measure_r5_quality
from healthvideo.visuals.anatomy_library import cue_actions

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
SUBJECT = "hiv_exposure_timeline"
EXPECTED_CUES = (
    "axis",
    "pep_window",
    "symptom_band",
    "viral_rise",
    "feeling_flat",
    "symptom_focus",
    "no_symptom",
)


def _r5_contract() -> dict:
    return {
        "questions": [
            {
                "id": "Q1",
                "text": "Vì sao không thể đợi triệu chứng rồi mới dùng PEP?",
                "hook_line_id": "N01",
                "answer_line_ids": ["N45"],
            },
            {
                "id": "Q2",
                "text": "Không có triệu chứng có loại trừ HIV không?",
                "hook_line_id": "N01",
                "answer_line_ids": ["N48"],
            },
        ],
        "blocks": [
            {
                "id": "B1",
                "line_ids": ["N45", "N48"],
                "question_ids": ["Q1", "Q2"],
                "takeaway_line_id": "N48",
                "professional_update": True,
            },
        ],
    }


def _r5_script() -> Script:
    return Script(
        title="PYH-006 timeline check",
        lines=[
            {
                "id": "N01",
                "text": (
                    "Vì sao không thể đợi triệu chứng rồi mới dùng PEP? "
                    "Không có triệu chứng có loại trừ HIV không?"
                ),
            },
            {
                "id": "N45",
                "text": (
                    "Biết mốc bảy mươi hai giờ rồi, nhiều người vẫn băn khoăn vì sao không thể đợi "
                    "xem mình có sốt hay không. Lý do là cơ thể có thể có biểu hiện muộn hơn khoảng "
                    "thời gian có thể bắt đầu thuốc PEP."
                ),
            },
            {
                "id": "N48",
                "text": (
                    "Có người không có những biểu hiện ấy. Cảm giác khỏe lúc này chưa cho biết bạn "
                    "có nhiễm HIV hay không."
                ),
            },
        ],
    )


def test_hiv_exposure_timeline_registered_in_library_and_cd4_hiv_domain() -> None:
    assert SUBJECT in SUPPORTED_ANATOMY_SUBJECTS
    assert cue_actions(REPOSITORY_ROOT, SUBJECT) == EXPECTED_CUES
    assert _SUBJECT_TO_DOMAIN[SUBJECT] == "cd4_hiv"
    assert SUBJECT in _ANATOMY_DOMAINS["cd4_hiv"]["subjects_2d"]


def _aligned_words(text: str, duration_frames: int) -> tuple[dict, ...]:
    tokens = text.split()
    total = len(tokens)
    return tuple(
        {
            "text": tok,
            "start_frame": round(idx * duration_frames / total),
            "end_frame": round((idx + 1) * duration_frames / total),
        }
        for idx, tok in enumerate(tokens)
    )


def test_mechanism_shot_with_hiv_exposure_timeline_passes_storyboard_and_r5_validators() -> None:
    script = _r5_script()
    n45 = script.lines[1].text
    n48 = script.lines[2].text

    board = Storyboard(
        title="FX.35 mechanism validation",
        quality_profile="r5_v1",
        r5_contract=_r5_contract(),
        scenes=(
            Scene(
                id="S45",
                script_line_id="N45",
                start_frame=0,
                duration_frames=360,
                narration=n45,
                words=_aligned_words(n45, 360),
                on_screen_text="Khung 72 giờ và biểu hiện muộn",
                visual="process_animation",
                anatomy={
                    "subject": SUBJECT,
                    "state": "diseased",
                    "severity": 0.4,
                    "motion": "Trục thời gian tách khung 72 giờ bắt đầu PEP với giai đoạn biểu hiện muộn.",
                    "cues": [
                        {"word": "mốc", "action": "axis"},
                        {"word": "bảy mươi hai giờ", "action": "pep_window"},
                        {"word": "muộn hơn", "action": "symptom_band"},
                    ],
                },
                shots=(
                    {
                        "id": "S45_SH01",
                        "kind": "mechanism",
                        "tier": "Khung 72 giờ và 2–4 tuần",
                        "component": "ScaleChain",
                        "asset_paths": (),
                        "question_ids": ("Q1",),
                        "start": {"kind": "scene_start"},
                        "end": {"kind": "scene_end"},
                        "actions": (
                            {
                                "actor": "Trục thời gian tiếp xúc",
                                "compartment": "Mốc 0 và khung 72 giờ",
                                "change": "axis",
                                "outcome": "Hiện trục thời gian không tuyến tính từ mốc tiếp xúc.",
                                "start": {"kind": "scene_start"},
                                "end": {"kind": "phrase", "line_id": "N45", "phrase": "đợi xem"},
                            },
                            {
                                "actor": "Dải khởi trị PEP",
                                "compartment": "Khung 72 giờ đầu",
                                "change": "pep_window",
                                "outcome": "Hiện dải 72 giờ ngay sau lúc tiếp xúc.",
                                "start": {"kind": "phrase", "line_id": "N45", "phrase": "đợi xem"},
                                "end": {"kind": "phrase", "line_id": "N45", "phrase": "biểu hiện"},
                            },
                            {
                                "actor": "Dải biểu hiện giống cúm",
                                "compartment": "Giai đoạn 2–4 tuần",
                                "change": "symptom_band",
                                "outcome": "Tách rõ dải 2–4 tuần ở xa bên phải sau khoảng hở.",
                                "start": {"kind": "phrase", "line_id": "N45", "phrase": "biểu hiện"},
                                "end": {"kind": "scene_end"},
                            },
                        ),
                        "text_windows": (),
                    },
                ),
            ),
            Scene(
                id="S48",
                script_line_id="N48",
                start_frame=360,
                duration_frames=180,
                narration=n48,
                words=_aligned_words(n48, 180),
                on_screen_text="Không biểu hiện vẫn chưa loại trừ",
                visual="process_animation",
                anatomy={
                    "subject": SUBJECT,
                    "state": "diseased",
                    "severity": 0.35,
                    "motion": "Làm mờ dải 2–4 tuần và giữ nguyên đường vi rút khi không có biểu hiện.",
                    "cues": [
                        {"word": "Có người không", "action": "no_symptom"},
                    ],
                },
                shots=(
                    {
                        "id": "S48_SH01",
                        "kind": "mechanism",
                        "tier": "Không biểu hiện vẫn chưa loại trừ",
                        "component": "ScaleChain",
                        "asset_paths": (),
                        "question_ids": ("Q2",),
                        "start": {"kind": "scene_start"},
                        "end": {"kind": "scene_end"},
                        "actions": (
                            {
                                "actor": "Dải biểu hiện giống cúm",
                                "compartment": "Giai đoạn 2–4 tuần",
                                "change": "no_symptom",
                                "outcome": "Dải 2–4 tuần mờ đi trong khi đường vi rút vẫn giữ.",
                                "start": {"kind": "scene_start"},
                                "end": {"kind": "scene_end"},
                            },
                        ),
                        "text_windows": (),
                    },
                ),
            ),
        ),
    )

    validate_anatomy_subjects(board)
    validate_r5_contract(board, script, check_visual_variety=True)
    for scene in board.scenes:
        assert scene_anatomy_topic_findings(scene) == []

    report = measure_r5_quality(board)
    assert report.mechanism.count == 2
    assert report.issues == ()


def test_hiv_exposure_timeline_rejects_unrelated_domain_and_invalid_mechanism_cue() -> None:
    unrelated = Scene(
        id="S99",
        start_frame=0,
        duration_frames=120,
        narration="Tinh thể axit uric lắng đọng trong khớp gây cơn gout cấp.",
        visual="process_animation",
        anatomy={
            "subject": SUBJECT,
            "state": "diseased",
            "severity": 0.5,
            "motion": "static",
        },
    )
    findings = scene_anatomy_topic_findings(unrelated)
    assert len(findings) == 1
    assert findings[0]["rule"] == "anatomy.topic_mismatch"

    script = _r5_script()
    bad_board = Storyboard(
        title="Invalid cue check",
        quality_profile="r5_v1",
        r5_contract=_r5_contract(),
        scenes=(
            Scene(
                id="S45",
                script_line_id="N45",
                start_frame=0,
                duration_frames=240,
                narration=script.lines[1].text,
                visual="process_animation",
                anatomy={
                    "subject": SUBJECT,
                    "state": "diseased",
                    "severity": 0.4,
                    "motion": "static",
                },
                shots=(
                    {
                        "id": "S45_SH01",
                        "kind": "mechanism",
                        "tier": "Khung 72 giờ và 2–4 tuần",
                        "component": "ScaleChain",
                        "asset_paths": (),
                        "question_ids": ("Q1",),
                        "start": {"kind": "scene_start"},
                        "end": {"kind": "scene_end"},
                        "actions": (
                            {
                                "actor": "Sơ đồ trục thời gian",
                                "compartment": "Khung 72 giờ",
                                "change": "nonexistent_cue",
                                "outcome": "Hành động không có trong danh sách cue.",
                                "start": {"kind": "scene_start"},
                                "end": {"kind": "scene_end"},
                            },
                        ),
                        "text_windows": (),
                    },
                ),
            ),
        ),
    )
    with pytest.raises(ValueError, match="valid cues"):
        validate_r5_contract(bad_board, script, check_visual_variety=True)
