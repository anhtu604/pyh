import pytest
from pydantic import ValidationError

from healthvideo.domain.clip_plan import (
    CTA_FRAMES,
    FPS,
    MAX_CLIP_FRAMES,
    SERIES_MIN_FRAMES,
    ClipPlan,
    build_series_plan,
    validate_clip_plan,
)
from healthvideo.domain.evidence import EvidenceClaim
from healthvideo.domain.storyboard import Scene, Storyboard
from healthvideo.workflows.incidents import IncidentError

LAYOUT = (("S01", "CH01", 900, "C01"), ("S02", "CH02", 900, "C02"), ("S03", "CH03", 900, None),
          ("S04", "CH04", 900, None), ("S05", "CH05", 900, None), ("S06", "CH05", 900, None))


def _board(profile: str = "youtube_long") -> Storyboard:
    scenes, start = [], 0
    for scene_id, chapter, frames, claim in LAYOUT:
        scenes.append(Scene(
            id=scene_id, start_frame=start, duration_frames=frames, narration=f"Lời {scene_id}",
            visual="whiteboard", on_screen_text="Synthetic illustration.", claim_id=claim,
            words=tuple({"text": f"word{i}", "start_frame": i, "end_frame": min(frames, i+30)} for i in range(0, frames, 150)),
            chapter_id=chapter if profile == "youtube_long" else None,
        ))
        start += frames
    return Storyboard(title="PYH", scenes=tuple(scenes), format_profile=profile)


def _claim(claim_id: str, caveats: list[str]) -> EvidenceClaim:
    return EvidenceClaim(
        id=claim_id, text_public="Câu công chúng", text_technical="Mệnh đề kỹ thuật",
        type="evidence", sources=["R01"], caveat_claim_ids=caveats,
    )


CLAIMS = {"C01": _claim("C01", ["C02"]), "C02": _claim("C02", [])}

# Đọc ngày 2026-12-13 từ storyboard dự án hóc xương cá, revision 002.
# Chỉ giữ chapter_id và duration_frames của bản dài; chuẩn hóa tổng vào từng ca kiểm.
FISHBONE_CHAPTER_FRAMES = (
    (199, 263, 276, 339),
    (349, 366, 347, 359),
    (330, 340, 359, 327, 355, 369, 313),
    (336, 380, 346, 373, 367),
    (375, 420, 409, 367, 322, 403, 330, 406, 375),
    (375, 330, 394, 357, 397, 357, 352, 330, 394, 316, 316, 377, 342, 262),
)


def _series_board(seconds: int, chapters: tuple[tuple[int, ...], ...]) -> Storyboard:
    scenes = []
    source_total = sum(map(sum, chapters))
    start = source_end = 0
    for chapter_index, chapter in enumerate(chapters, 1):
        for frames in chapter:
            source_end += frames
            end = round(source_end / source_total * seconds * FPS)
            index = len(scenes) + 1
            scenes.append(Scene(
                id=f"S{index:02d}", chapter_id=f"CH{chapter_index:02d}",
                start_frame=start, duration_frames=end - start, visual="whiteboard",
                narration=f"Lời đọc mẫu cảnh {index}", on_screen_text=f"Cảnh thử {index}",
            ))
            start = end
    return Storyboard(title="Kịch bản thử bộ phần", format_profile="youtube_long", scenes=tuple(scenes))


@pytest.mark.parametrize(("seconds", "chapters", "parts"), [
    (900, FISHBONE_CHAPTER_FRAMES, 6),
    (120, FISHBONE_CHAPTER_FRAMES[:2], 1),
])
def test_series_covers_long_form_within_duration_bounds(seconds, chapters, parts):
    board = _series_board(seconds, chapters)
    plan = build_series_plan(board, {})
    assert plan == build_series_plan(board, {})
    assert len(plan.clips) == parts
    resolved = validate_clip_plan(plan, board, {}, require_style_a=True)
    assert [scene for scenes in resolved.values() for scene in scenes] == list(board.scenes)
    lengths = [sum(scene.duration_frames for scene in scenes) + CTA_FRAMES for scenes in resolved.values()]
    assert all(SERIES_MIN_FRAMES <= frames <= MAX_CLIP_FRAMES for frames in lengths)
    assert max(lengths) - min(lengths) < 40 * FPS
    for index, clip in enumerate(plan.clips, 1):
        assert (clip.series_index, clip.series_total) == (index, parts)
        assert clip.hook_scene_id is clip.outro_scene_id is None


def test_series_prefers_chapter_boundary_when_balanced():
    board = _series_board(300, ((100, 100, 100), (100, 100, 100)))
    assert [part.last_scene_id for part in build_series_plan(board, {}).clips] == ["S03", "S06"]


def test_series_limit_does_not_expand_excerpt_plan():
    board = _series_board(1200, ((100,) * 35,))
    parts = build_series_plan(board, {}).clips
    assert len(parts) == 7
    raw_clips = [part.model_dump(mode="json", exclude={"series_index", "series_total"}) for part in parts]
    with pytest.raises(ValidationError, match="tối đa 6 clip"):
        ClipPlan.model_validate({"clips": raw_clips})


def test_r5_vertical_clip_preserves_opt_in_and_contract():
    from healthvideo.domain.clip_plan import vertical_clip_storyboard
    from tests.render.test_quality import board, shot

    original = board([shot(0, 1800)], frames=1800)
    before = original.model_dump_json()
    result = vertical_clip_storyboard(original, original.scenes)
    assert result.quality_profile == "r5_v1"
    assert result.r5_contract == original.r5_contract
    assert result.scenes[0].shots == original.scenes[0].shots
    assert original.model_dump_json() == before


def test_vertical_full_storyboard_retimes_long_scenes_drops_clip_only_and_preserves_source():
    from healthvideo.domain.clip_plan import vertical_full_storyboard
    from healthvideo.domain.format_profile import FORMAT_SPECS, is_vertical_format
    from healthvideo.render.input import RenderInput, YouTubeCTA, build_render_input
    from healthvideo.render.motion_estimate import estimate_motion_report
    from healthvideo.render.quality import measure_r5_quality, resolve_r5_shots
    from tests.render.test_quality import board, shot

    assert FORMAT_SPECS["vertical_full"].width == 1080
    assert FORMAT_SPECS["vertical_full"].height == 1920
    assert FORMAT_SPECS["vertical_full"].min_frames == 60 * 30
    assert FORMAT_SPECS["vertical_full"].max_frames == 600 * 30
    assert is_vertical_format("vertical_clip") is True
    assert is_vertical_format("vertical_full") is True
    assert is_vertical_format("youtube_long") is False

    b1 = board([shot(0, 6000, id="SH01")], frames=6000)
    b2 = board([shot(0, 7500, id="SH02")], frames=7500)
    b3 = board([shot(0, 120, id="SH99")], frames=120)
    s1 = b1.scenes[0].model_copy(update={"id": "S01", "start_frame": 0, "chapter_id": "CH01"})
    s2 = b2.scenes[0].model_copy(update={"id": "S02", "start_frame": 6000, "chapter_id": "CH02"})
    clip_only = b3.scenes[0].model_copy(update={"id": "S99", "start_frame": 0, "chapter_id": None, "clip_only": "CL01"})
    original = b1.model_copy(update={"format_profile": "youtube_long", "scenes": (s1, s2, clip_only)})
    before = original.model_dump_json()

    vf = vertical_full_storyboard(original)
    assert original.model_dump_json() == before
    assert vf.format_profile == "vertical_full"
    assert [scene.id for scene in vf.scenes] == ["S01", "S02"]
    assert [(scene.start_frame, scene.duration_frames) for scene in vf.scenes] == [(0, 6000), (6000, 7500)]
    assert all(scene.clip_only is None for scene in vf.scenes)
    assert vf.r5_contract == original.r5_contract

    resolved = resolve_r5_shots(vf)
    # 450s (> 180s Shorts limit, <= 600s TikTok limit) must pass build_render_input.
    ri = build_render_input(resolved, "audio/narration.wav")
    assert (ri.format_profile, ri.width, ri.height, ri.youtube_cta) == ("vertical_full", 1080, 1920, None)

    # CTA validator treats vertical_full as portrait with 600s cap (not 180s).
    with_cta = RenderInput.model_validate({
        **ri.model_dump(),
        "youtube_cta": YouTubeCTA(text="Xem thêm").model_dump(),
    })
    assert with_cta.youtube_cta is not None

    # > 600s (18000 frames) is rejected for vertical_full.
    b_too_long = board([shot(0, 12001, id="SH02")], frames=12001)
    too_long_s2 = b_too_long.scenes[0].model_copy(update={"id": "S02", "start_frame": 6000, "chapter_id": "CH02"})
    too_long = vertical_full_storyboard(original.model_copy(update={"scenes": (s1, too_long_s2)}))
    with pytest.raises(ValueError, match="between 1800 and 18000 frames"):
        build_render_input(resolve_r5_shots(too_long), "audio/narration.wav")

    # quality.py and motion_estimate.py treat vertical_full as portrait identically to vertical_clip.
    vc = vf.model_copy(update={"format_profile": "vertical_clip"})
    assert measure_r5_quality(resolved) == measure_r5_quality(resolve_r5_shots(vc))
    assert estimate_motion_report(resolved) == estimate_motion_report(vc)


def _clip(clip_id: str, first: str, last: str, **extra: str) -> dict:
    return {"id": clip_id, "title": f"Clip {clip_id}", "first_scene_id": first,
            "last_scene_id": last, **extra}


def _plan(*clips: dict) -> ClipPlan:
    if not clips:
        clips = (_clip("CL01", "S01", "S02"), _clip("CL02", "S03", "S04"),
                 _clip("CL03", "S05", "S06"))
    return ClipPlan.model_validate({"clips": list(clips)})


def _with(first: dict) -> ClipPlan:
    return _plan(first, _clip("CL02", "S03", "S04"), _clip("CL03", "S05", "S06"))


def test_valid_plan_resolves_scenes_in_order() -> None:
    resolved = validate_clip_plan(_plan(), _board(), CLAIMS)
    assert [scene.id for scene in resolved["CL01"]] == ["S01", "S02"]
    assert list(resolved) == ["CL01", "CL02", "CL03"]


def test_hook_and_outro_wrap_the_range() -> None:
    plan = _with(_clip("CL01", "S03", "S03", hook_scene_id="S02", outro_scene_id="S04"))
    resolved = validate_clip_plan(plan, _board(), CLAIMS)
    assert [scene.id for scene in resolved["CL01"]] == ["S02", "S03", "S04"]


def test_claim_without_its_caveat_is_blocked() -> None:
    plan = _with(_clip("CL01", "S01", "S01", outro_scene_id="S03"))
    with pytest.raises(ValueError, match="CL01: claim C01 requires caveat C02 in the clip"):
        validate_clip_plan(plan, _board(), CLAIMS)


def test_hook_claim_also_needs_its_caveat() -> None:
    plan = _with(_clip("CL01", "S03", "S04", hook_scene_id="S01"))
    with pytest.raises(ValueError, match="CL01: claim C01 requires caveat C02"):
        validate_clip_plan(plan, _board(), CLAIMS)


def test_claim_must_be_in_ledger() -> None:
    with pytest.raises(ValueError, match="CL01: claim C01 is not in the ledger"):
        validate_clip_plan(_plan(), _board(), {})


def test_caveat_must_be_in_ledger() -> None:
    with pytest.raises(ValueError, match="CL01: caveat C02 of claim C01 is not in the ledger"):
        validate_clip_plan(_plan(), _board(), {"C01": CLAIMS["C01"]})


def test_clip_has_no_content_window() -> None:
    # 900 frames total (810 content outside hook/outro + 90 CTA) must be accepted.
    board = _board()
    scenes = [scene.model_dump() for scene in board.scenes]
    scenes[2]["duration_frames"] = 120  # hook S03
    scenes[3]["duration_frames"] = 570  # content S04
    scenes[4]["duration_frames"] = 120  # outro S05
    start = 0
    for scene in scenes:
        scene["start_frame"] = start
        scene["words"] = [w for w in scene["words"] if w["end_frame"] <= scene["duration_frames"]]
        start += scene["duration_frames"]
    updated = Storyboard.model_validate({**board.model_dump(), "scenes": scenes})
    plan = _with(_clip("CL01", "S04", "S04", hook_scene_id="S03", outro_scene_id="S05"))
    resolved = validate_clip_plan(plan, updated, CLAIMS)
    assert sum(scene.duration_frames for scene in resolved["CL01"]) + CTA_FRAMES == 900


def test_clip_single_cap() -> None:
    assert MAX_CLIP_FRAMES == 5400
    assert CTA_FRAMES == 90
    board = _board()
    scenes = [scene.model_dump() for scene in board.scenes]
    # Make S05 content = 5310 frames -> 5310 + 90 CTA = 5400 (exact cap, valid).
    scenes[4]["duration_frames"] = 5310
    start = 0
    for scene in scenes:
        scene["start_frame"] = start
        scene["words"] = [w for w in scene["words"] if w["end_frame"] <= scene["duration_frames"]]
        start += scene["duration_frames"]
    at_cap = Storyboard.model_validate({**board.model_dump(), "scenes": scenes})
    plan = _plan(_clip("CL01", "S05", "S05"))
    resolved = validate_clip_plan(plan, at_cap, CLAIMS)
    assert sum(scene.duration_frames for scene in resolved["CL01"]) + CTA_FRAMES == 5400

    # 5311 + 90 CTA = 5401 -> IncidentError(klass='deterministic_data').
    scenes[4]["duration_frames"] = 5311
    scenes[5]["start_frame"] = scenes[4]["start_frame"] + 5311
    over_cap = Storyboard.model_validate({**board.model_dump(), "scenes": scenes})
    with pytest.raises(IncidentError) as exc_info:
        validate_clip_plan(plan, over_cap, CLAIMS)
    assert exc_info.value.incident.klass == "deterministic_data"
    assert exc_info.value.incident.target.clip == "CL01"


def test_unknown_scene() -> None:
    with pytest.raises(ValueError, match="CL01: unknown scene S99"):
        validate_clip_plan(_with(_clip("CL01", "S01", "S99")), _board(), CLAIMS)


def test_reversed_range() -> None:
    with pytest.raises(ValueError, match="CL01: first scene must not come after last scene"):
        validate_clip_plan(_with(_clip("CL01", "S02", "S01")), _board(), CLAIMS)


def test_hook_inside_range() -> None:
    plan = _with(_clip("CL01", "S01", "S02", hook_scene_id="S02"))
    with pytest.raises(ValueError, match="CL01: scene S02 is already inside the clip range"):
        validate_clip_plan(plan, _board(), CLAIMS)


def test_plan_needs_one_to_six_clips() -> None:
    with pytest.raises(ValidationError):
        ClipPlan(clips=())
    with pytest.raises(ValidationError):
        _plan(*(_clip(f"CL{i:02d}", "S03", "S04") for i in range(1, 8)))


def test_clip_ids_unique() -> None:
    with pytest.raises(ValidationError, match="unique"):
        _plan(_clip("CL01", "S01", "S02"), _clip("CL01", "S03", "S04"), _clip("CL03", "S05", "S06"))


def test_clip_cannot_carry_new_wording() -> None:
    with pytest.raises(ValidationError):
        _with(_clip("CL01", "S01", "S02", narration="Câu mới chưa duyệt"))


def test_clip_plan_requires_youtube_long_storyboard() -> None:
    with pytest.raises(ValueError, match="requires a youtube_long storyboard"):
        validate_clip_plan(_plan(), _board("vertical_clip"), CLAIMS)


def test_legacy_claim_has_no_caveats() -> None:
    claim = EvidenceClaim(id="C09", text_public="a", text_technical="b", type="evidence")
    assert claim.caveat_claim_ids == []


@pytest.mark.parametrize("visual", [
    "anatomy_animation", "process_animation", "comparison", "timelapse",
])
def test_clip_plan_accepts_mechanism_scenes_and_preserves_anatomy(visual: str) -> None:
    from healthvideo.workflows.long_form import clip_render_input

    data = _board().model_dump(mode="json")
    data["scenes"][0].update(
        visual=visual,
        beats=[{"at": 0, "focus": "overview"}, {"at": 1, "focus": None}],
        anatomy={"subject": "artery_cross_section", "state": "normal",
                 "severity": 0, "motion": "Synthetic test motion"},
    )
    board = Storyboard.model_validate(data)
    claims = {**CLAIMS, "C01": EvidenceClaim(
        id="C01", type="mechanism", text_public="Synthetic mechanism statement",
        text_technical="Synthetic fixture only", sources=["R01"],
        caveat_claim_ids=["C02"], synthetic_test_record=True,
    )}
    resolved = validate_clip_plan(_plan(), board, claims)
    rendered = clip_render_input(board, resolved["CL01"], "audio/clip.wav")
    assert rendered.format_profile == "vertical_clip"
    assert rendered.scenes[0].visual == visual
    assert rendered.scenes[0].anatomy == board.scenes[0].anatomy
    assert [scene.claim_id for scene in rendered.scenes] == ["C01", "C02"]


def test_style_a_vertical_clip_constraints() -> None:
    # Legacy clip omits Style A fields when dumped.
    legacy = _plan()
    assert "mascot_max_width_percent" not in legacy.model_dump(mode="json")["clips"][0]

    # Invalid Style A 9:16 values are rejected by ClipSpec.
    with pytest.raises(ValidationError):
        _with(_clip("CL01", "S01", "S02", mascot_max_width_percent=30.0))
    with pytest.raises(ValidationError):
        _with(_clip("CL01", "S01", "S02", subtitle_position="top_center"))
    with pytest.raises(ValidationError):
        _with(_clip("CL01", "S01", "S02", hook_window_seconds=2.5))

    # require_style_a=True rejects legacy clips missing the 9:16 Style A fields.
    with pytest.raises(ValueError, match="mascot_max_width_percent <= 28%"):
        validate_clip_plan(legacy, _board(), CLAIMS, require_style_a=True)

    # Valid Style A 9:16 clips pass with require_style_a=True.
    style_a_fields = {
        "mascot_max_width_percent": 26.0,
        "subtitle_position": "bottom_center",
        "hook_window_seconds": 1.8,
    }
    valid_plan = _plan(
        _clip("CL01", "S01", "S02", **style_a_fields),
        _clip("CL02", "S03", "S04", **style_a_fields),
        _clip("CL03", "S05", "S06", **style_a_fields),
    )
    resolved = validate_clip_plan(valid_plan, _board(), CLAIMS, require_style_a=True)
    assert list(resolved) == ["CL01", "CL02", "CL03"]


@pytest.mark.parametrize("subjects", [
    ("artery_cross_section",) * 3,
    ("artery_cross_section", "heart", "heart"),
    ("artery_cross_section",),
])
def test_clip_mechanism_variety(subjects: tuple[str, ...]) -> None:
    data = _board().model_dump(mode="json")
    for scene, subject in zip(data["scenes"][2:], subjects):
        scene.update(
            visual="process_animation",
            anatomy={"subject": subject, "state": "normal", "severity": 0,
                     "motion": "Synthetic test motion"},
            beats=[{"at": 0, "focus": "overview"}, {"at": 1, "focus": None}],
        )
    board = Storyboard.model_validate(data)
    plan = _plan(_clip("CL02", "S03", "S05"))
    if len(subjects) >= 2 and len(set(subjects)) < 2:
        with pytest.raises(ValueError, match="CL02:.*ít nhất 2 anatomy.subject") as error:
            validate_clip_plan(plan, board, CLAIMS)
        for scene_id in ("S03", "S04", "S05"):
            assert f"{scene_id}=artery_cross_section" in str(error.value)
    else:
        assert validate_clip_plan(plan, board, CLAIMS)["CL02"] == board.scenes[2:5]


def _board_with_hook(frames: int) -> Storyboard:
    board = _board()
    scenes = [scene.model_dump() for scene in board.scenes]
    scenes[1].update(clip_only="CL01", start_frame=0, chapter_id=None, claim_id=None, duration_frames=frames)
    scenes[1]["words"] = [w for w in scenes[1]["words"] if w["end_frame"] <= frames]
    start = 0
    for scene in scenes:
        if scene.get("clip_only") is None:
            scene["start_frame"] = start
            start += scene["duration_frames"]
    return Storyboard.model_validate({**board.model_dump(), "scenes": scenes})


def test_clip_hook_cap_is_on_speech_not_on_the_retime_pad() -> None:
    # PYH-004 2026-11-28: a 4.983 s hook became 150 + 9 pad frames and was rejected as > 5 s.
    from healthvideo.domain.clip_plan import SCENE_PAD_FRAMES
    from healthvideo.render.timing import PAD_FRAMES

    assert SCENE_PAD_FRAMES == PAD_FRAMES
    plan = _with(_clip("CL01", "S03", "S04", hook_scene_id="S02"))
    validate_clip_plan(plan, _board_with_hook(150 + PAD_FRAMES), CLAIMS)
    with pytest.raises(ValueError, match="CL01: clip-only hook exceeds 5s"):
        validate_clip_plan(plan, _board_with_hook(151 + PAD_FRAMES), CLAIMS)
