from collections.abc import Sequence

import pytest
from pydantic import ValidationError

from healthvideo.domain.storyboard import Scene, Storyboard, VisualAssetRef
from healthvideo.domain.visual_budget import (
    PercentRange,
    VisualBudgetOverride,
    VisualCategory,
    calculate_visual_budget,
    classify_scene_visual,
    validate_visual_budget,
)


def test_r5_does_not_require_chart_or_legacy_percentages():
    from tests.domain.test_quality_standards import contract_payload

    legacy = storyboard((("whiteboard", 90),))
    with pytest.raises(ValueError, match="visual budget failed"):
        validate_visual_budget(legacy)
    board = Storyboard(**{**legacy.model_dump(), "quality_profile": "r5_v1",
                          "r5_contract": contract_payload()})
    report = validate_visual_budget(board)
    assert report.effective_bounds == {}
    assert report.category_frames[VisualCategory.WHITEBOARD_SVG] == 90
    # This is only the legacy budget adapter, not a quality measurement.


def storyboard(
    durations: Sequence[tuple[str, int]],
    *,
    profile: str = "m6_5_v1",
    override: VisualBudgetOverride | None = None,
) -> Storyboard:
    start = 0
    scenes = []
    for index, (visual, duration) in enumerate(durations, start=1):
        scenes.append(
            Scene(
                id=f"S{index:02d}",
                start_frame=start,
                duration_frames=duration,
                narration=f"Cảnh {index}",
                visual=visual, on_screen_text="Synthetic illustration.",
            )
        )
        start += duration
    return Storyboard(
        title="Ngân sách visual",
        scenes=tuple(scenes),
        visual_budget_profile=profile,
        visual_budget_override=override,
    )


@pytest.mark.parametrize(
    ("visual", "category"),
    [
        ("whiteboard", VisualCategory.WHITEBOARD_SVG),
        ("brand_outro", VisualCategory.WHITEBOARD_SVG),
        ("chart", VisualCategory.CHART_CROP),
        ("evidence_highlight", VisualCategory.CHART_CROP),
        ("kinetic_term", VisualCategory.WHITEBOARD_SVG),
        ("stat_gauge", VisualCategory.CHART_CROP),
    ],
)
def test_classifies_every_current_primary_visual(
    visual: str, category: VisualCategory
) -> None:
    assert classify_scene_visual(visual) is category


def test_unknown_primary_visual_fails_closed() -> None:
    with pytest.raises(ValueError, match="unsupported scene visual"):
        classify_scene_visual("future_visual")


@pytest.mark.parametrize(
    "durations",
    [
        (("whiteboard", 900), ("chart", 300)),
        (("brand_outro", 900), ("chart", 300)),
        (("whiteboard", 75), ("chart", 25)),
    ],
)
def test_default_inclusive_boundaries_pass(
    durations: Sequence[tuple[str, int]],
) -> None:
    report = validate_visual_budget(storyboard(durations))

    assert report.passed is True
    assert sum(report.category_frames.values()) == report.total_frames == sum(
        duration for _, duration in durations
    )


@pytest.mark.parametrize(
    "durations",
    [
        (("whiteboard", 899), ("chart", 301)),
        (("whiteboard", 901), ("chart", 299)),
        (("whiteboard", 1799), ("chart", 601)),
    ],
)
def test_one_frame_boundary_violation_fails_without_rounding(
    durations: Sequence[tuple[str, int]],
) -> None:
    from healthvideo.workflows import incidents

    with pytest.raises(incidents.ValidationIncidentError, match="visual budget failed") as caught:
        validate_visual_budget(storyboard(durations))
    failure = incidents.classify_exception(caught.value, revision="001", station="produce")
    assert failure.code == "visual_budget.out_of_range"
    assert failure.klass == "deterministic_data"
    assert failure.target.file == "storyboard/storyboard.yaml"


def test_cross_multiplication_rejects_sub_basis_boundary_violation() -> None:
    board = storyboard((("whiteboard", 7500), ("chart", 2501)))

    report = calculate_visual_budget(board)

    assert report.category_basis_points[VisualCategory.CHART_CROP] == 2500
    assert report.passed is False
    with pytest.raises(ValueError, match="visual budget failed"):
        validate_visual_budget(board)


def test_report_uses_canonical_floor_basis_points_and_ignores_overlays() -> None:
    board = storyboard(
        (("whiteboard", 2), ("chart", 1)),
        override=VisualBudgetOverride(
            rationale="Ba frame kiểm tra phép chia nguyên.",
            whiteboard_svg=PercentRange(min_percent=60, max_percent=70),
            chart_crop=PercentRange(min_percent=30, max_percent=40),
        ),
    )
    first = board.scenes[0].model_copy(
        update={
            "visual_assets": (
                VisualAssetRef(path="assets/overlay.svg", role="whiteboard"),
            )
        }
    )
    board = board.model_copy(update={"scenes": (first, *board.scenes[1:])})

    report = validate_visual_budget(board)

    assert report.category_frames == {
        VisualCategory.WHITEBOARD_SVG: 2,
        VisualCategory.CHART_CROP: 1,
    }
    assert report.category_basis_points == {
        VisualCategory.WHITEBOARD_SVG: 6666,
        VisualCategory.CHART_CROP: 3333,
    }


def test_valid_override_replaces_all_default_ranges() -> None:
    override = VisualBudgetOverride(
        rationale="Cần nhiều chart cho dữ liệu đã khai báo.",
        whiteboard_svg=PercentRange(min_percent=50, max_percent=60),
        chart_crop=PercentRange(min_percent=40, max_percent=50),
    )
    report = validate_visual_budget(
        storyboard((("whiteboard", 55), ("chart", 45)), override=override)
    )

    assert report.override_active is True
    assert report.effective_bounds[VisualCategory.CHART_CROP] == PercentRange(
        min_percent=40, max_percent=50
    )


def test_enabled_timeline_must_be_complete_and_contiguous() -> None:
    board = storyboard((("whiteboard", 75), ("chart", 25)))
    second = board.scenes[1].model_copy(update={"start_frame": 76})
    board = board.model_copy(update={"scenes": (board.scenes[0], second)})

    with pytest.raises(ValueError, match="contiguous"):
        calculate_visual_budget(board)


@pytest.mark.parametrize(
    "override",
    [
        {
            "rationale": " ",
            "whiteboard_svg": {"min_percent": 65, "max_percent": 75},
            "chart_crop": {"min_percent": 15, "max_percent": 25},
        },
        {
            "rationale": "Sai thứ tự.",
            "whiteboard_svg": {"min_percent": 76, "max_percent": 75},
            "chart_crop": {"min_percent": 15, "max_percent": 25},
        },
        {
            "rationale": "Ngoài khoảng phần trăm.",
            "whiteboard_svg": {"min_percent": -1, "max_percent": 75},
            "chart_crop": {"min_percent": 15, "max_percent": 101},
        },
        {
            "rationale": "Không khả thi.",
            "whiteboard_svg": {"min_percent": 80, "max_percent": 90},
            "chart_crop": {"min_percent": 30, "max_percent": 40},
        },
        {
            "rationale": "Tổng maximum không đủ.",
            "whiteboard_svg": {"min_percent": 20, "max_percent": 30},
            "chart_crop": {"min_percent": 20, "max_percent": 30},
        },
    ],
)
def test_override_rejects_blank_invalid_or_infeasible_ranges(
    override: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        VisualBudgetOverride.model_validate(override)
