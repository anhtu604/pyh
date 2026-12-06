from pathlib import Path

import pytest
from pydantic import ValidationError

from healthvideo.domain.storyboard import (
    EvidenceHighlight,
    Scene,
    Storyboard,
    VisualAssetRef,
)
from healthvideo.render.input import audio_timing_qa, build_render_input


def test_legacy_render_fixture_bytes_and_hash():
    import hashlib
    from pathlib import Path

    from healthvideo.storage.files import read_yaml

    fixture = Path(__file__).parents[1] / "fixtures/golden-project-v2/revisions/001/storyboard/storyboard.yaml"
    board = Storyboard.model_validate(read_yaml(fixture))
    payload = build_render_input(board, "audio/narration.wav").model_dump_json().encode()
    assert len(payload) == 22386
    assert hashlib.sha256(payload).hexdigest() == "02b5c84cef8ffbf1a017f6a214568b76980a29af11cc2647ff3907fee1e1c0ea"


def test_render_input_carries_authored_r5_data_without_legacy_caption_rhythm():
    from tests.domain.test_quality_standards import contract_payload, shot_payload

    board = Storyboard(title="R5", quality_profile="r5_v1", r5_contract=contract_payload(),
                       scenes=[Scene(id="S1", start_frame=0, duration_frames=600,
                                     narration="Synthetic.", visual="whiteboard",
                                     on_screen_text="Synthetic.", shots=[{**shot_payload(), "asset_paths": []}])])
    from healthvideo.render.quality import resolve_r5_shots

    board = resolve_r5_shots(board)
    result = build_render_input(board, "audio/narration.wav")
    assert result.quality_profile == "r5_v1"
    assert result.r5_contract == board.r5_contract
    assert result.scenes[0].shots == board.scenes[0].shots
    assert result.scenes[0].words == ()


@pytest.mark.parametrize("frames", [600, 5401])
def test_static_content_duration_rejected_over_six_seconds(frames: int) -> None:
    board = Storyboard(title="variable", scenes=(Scene(
        id="S01", start_frame=0, duration_frames=frames,
        narration="content", visual="whiteboard", on_screen_text="Synthetic illustration.",
    ),))
    with pytest.raises(ValueError, match="visual gap"):
        build_render_input(board, "audio/narration.wav")


def test_audio_timing_guard_uses_integer_frame_boundary() -> None:
    assert audio_timing_qa(1000, 30) == {
        "audio_duration_ms": 1000,
        "composition_duration_ms": 1000,
        "trailing_visual_ms": 0,
        "max_scene_drift_ms": 0,
    }
    with pytest.raises(ValueError, match="exceeds"):
        audio_timing_qa(1034, 30)


def test_audio_timing_blocks_silent_tail() -> None:
    with pytest.raises(ValueError, match="trailing"):
        audio_timing_qa(1000, 90)


def test_audio_timing_checks_speech_end_inside_a_padded_wav() -> None:
    with pytest.raises(ValueError, match="trailing"):
        audio_timing_qa(11300, 339, timing_record={"audio_alignment": [
            {"scene_id": "spoken", "audio_start_ms": 0, "video_start_ms": 0, "speech_end_ms": 1000},
            {"scene_id": "silent", "audio_start_ms": 1300, "video_start_ms": 1300, "speech_end_ms": None},
        ]})


def test_audio_timing_exempts_only_explicit_intentional_cta() -> None:
    result = audio_timing_qa(4300, 129, timing_record={
        "intentional_tail_frames": 90,
        "audio_alignment": [
            {"scene_id": "spoken", "audio_start_ms": 0, "video_start_ms": 0, "speech_end_ms": 1000},
            {"scene_id": "CTA", "audio_start_ms": 1300, "video_start_ms": 1300, "speech_end_ms": None},
        ],
    })
    assert result["trailing_visual_ms"] == 300


def test_audio_timing_blocks_scene_drift() -> None:
    with pytest.raises(ValueError, match="drift"):
        audio_timing_qa(1000, 30, timing_record={"audio_alignment": [
            {"scene_id": "S01", "audio_start_ms": 121, "video_start_ms": 0, "speech_end_ms": 1000},
        ]})


def test_audio_timing_accepts_limits() -> None:
    result = audio_timing_qa(1000, 75, timing_record={"audio_alignment": [
        {"scene_id": "S01", "audio_start_ms": 120, "video_start_ms": 0, "speech_end_ms": 1000},
    ]})
    assert result["trailing_visual_ms"] == 1500
    assert result["max_scene_drift_ms"] == 120


def valid_highlight_scene(**overrides: object) -> Scene:
    values: dict[str, object] = {
        "id": "S01",
        "start_frame": 0,
        "duration_frames": 150,
        "narration": "Một nghiên cứu cho thấy giảm muối có thể hạ huyết áp.",
        "source_marker": "[1]",
        "visual": "evidence_highlight",
        "evidence_highlight": EvidenceHighlight(
            image="assets/paper-r01.png",
            quote="giảm huyết áp tâm thu",
            x=0.12,
            y=0.42,
            width=0.64,
            height=0.08,
        ),
    }
    values.update(overrides)
    return Scene(**values)


def test_build_render_input_keeps_evidence_highlight_in_vertical_contract() -> None:
    board = Storyboard(title="Muối", scenes=[valid_highlight_scene()])

    result = build_render_input(board, audio_file="audio/narration.wav")

    assert result.width == 1080
    assert result.height == 1920
    assert result.fps == 30
    assert result.scenes[0].evidence_highlight.quote == "giảm huyết áp tâm thu"


def test_cropped_highlight_keeps_source_page_coordinates_in_render_input() -> None:
    highlight = EvidenceHighlight(
        image="assets/paper-crop.png",
        quote="nguyên văn",
        source_id="R01",
        page=3,
        x=0.4,
        y=0.4,
        width=0.1,
        height=0.1,
        crop_x=0.35,
        crop_y=0.35,
        crop_width=0.2,
        crop_height=0.2,
        crop_pixel_width=200,
        crop_pixel_height=200,
    )
    board = Storyboard(
        title="Muối", scenes=[valid_highlight_scene(evidence_highlight=highlight)]
    )
    rendered = build_render_input(board, audio_file="audio/narration.wav")
    assert rendered.scenes[0].evidence_highlight == highlight
    assert rendered.scenes[0].evidence_highlight.page == 3


@pytest.mark.parametrize(
    "changes",
    [
        {"source_id": "R01"},
        {"page": 1},
        {"source_id": "R01", "page": 0},
        {"source_id": "R01", "page": 1, "crop_x": 0.3},
        {
            "source_id": "R01",
            "page": 1,
            "crop_x": 0.3,
            "crop_y": 0.3,
            "crop_width": 0.2,
            "crop_height": 0.2,
        },
        {
            "source_id": "R01",
            "page": 1,
            "crop_x": 0.6,
            "crop_y": 0.3,
            "crop_width": 0.2,
            "crop_height": 0.3,
            "crop_pixel_width": 200,
            "crop_pixel_height": 300,
        },
    ],
)
def test_highlight_rejects_incomplete_provenance_or_outside_crop(
    changes: dict[str, object],
) -> None:
    values = {
        "image": "assets/crop.png",
        "quote": "q",
        "x": 0.4,
        "y": 0.4,
        "width": 0.1,
        "height": 0.1,
    }
    values.update(changes)
    with pytest.raises(ValidationError):
        EvidenceHighlight(**values)


@pytest.mark.parametrize(
    ("field", "value"),
    [("start_frame", -1), ("duration_frames", 0)],
)
def test_scene_rejects_invalid_frame_bounds(field: str, value: int) -> None:
    with pytest.raises(ValidationError, match="S01"):
        valid_highlight_scene(**{field: value})


def test_highlight_rejects_bounds_outside_normalized_canvas() -> None:
    with pytest.raises(ValidationError, match=r"x \+ width"):
        EvidenceHighlight(
            image="assets/paper-r01.png",
            quote="giảm huyết áp tâm thu",
            x=0.5,
            y=0.42,
            width=0.64,
            height=0.08,
        )


@pytest.mark.parametrize(
    ("source_marker", "highlight"),
    [(None, "present"), ("[1]", None)],
)
def test_evidence_highlight_scene_requires_source_marker_and_highlight(
    source_marker: str | None, highlight: str | None
) -> None:
    values: dict[str, object] = {"source_marker": source_marker}
    if highlight is None:
        values["evidence_highlight"] = None

    with pytest.raises(ValidationError, match="S01"):
        valid_highlight_scene(**values)


def test_scene_rejects_whitespace_only_source_marker() -> None:
    with pytest.raises(ValidationError, match="source_marker"):
        Scene(
            id="S01",
            start_frame=0,
            duration_frames=150,
            narration="Không có dấu nguồn hợp lệ.",
            source_marker="   ",
            visual="whiteboard", on_screen_text="Synthetic illustration.",
        )


def test_build_render_input_rejects_gap_with_scene_id() -> None:
    board = Storyboard(
        title="Muối",
        scenes=[
            valid_highlight_scene(duration_frames=675),
            Scene(
                id="S02",
                start_frame=700,
                duration_frames=675,
                narration="Phần kết luận.",
                visual="whiteboard", on_screen_text="Synthetic illustration.",
            ),
        ],
    )

    with pytest.raises(ValueError, match="S02"):
        build_render_input(board, audio_file="audio/narration.wav")


def test_visual_asset_ref_validates_path_role_pose_and_duplicates() -> None:
    mascot = VisualAssetRef(
        path="assets/guide.svg", role="mascot", pose="welcome"
    )
    assert mascot.pose.value == "welcome"
    with pytest.raises(ValueError):
        VisualAssetRef(path="../guide.svg", role="mascot", pose="welcome")
    with pytest.raises(ValueError, match="whiteboard.*pose"):
        VisualAssetRef(path="assets/board.svg", role="whiteboard", pose="welcome")
    with pytest.raises(ValueError, match="duplicate visual asset"):
        Scene(
            id="S01",
            start_frame=0,
            duration_frames=150,
            narration="Legacy compatible.",
            visual="whiteboard", on_screen_text="Synthetic illustration.",
            visual_assets=(mascot, mascot),
        )


def test_visual_assets_round_trip_through_render_input() -> None:
    scene = Scene(
        id="S01",
        start_frame=0,
        duration_frames=150,
        narration="Declared visual.",
        visual="whiteboard", on_screen_text="Synthetic illustration.",
        visual_assets=(
            VisualAssetRef(
                path="assets/guide.svg", role="mascot", pose="explain"
            ),
        ),
    )
    result = build_render_input(Storyboard(title="PYH", scenes=(scene,)), "audio/a.wav")
    assert result.scenes[0].visual_assets == scene.visual_assets


def test_render_input_carries_m6_5_profile_and_requires_one_chart_ref() -> None:
    scene = Scene(
        id="S01",
        start_frame=0,
        duration_frames=150,
        narration="Declared chart.",
        visual="chart",
        visual_assets=(VisualAssetRef(path="assets/chart.svg", role="chart"),),
    )
    board = Storyboard(
        title="PYH", visual_budget_profile="m6_5_v1", scenes=(scene,)
    )
    result = build_render_input(board, "audio/a.wav")
    assert result.visual_budget_profile == "m6_5_v1"

    missing = board.model_copy(
        update={"scenes": (scene.model_copy(update={"visual_assets": ()}),)}
    )
    with pytest.raises(ValidationError, match="exactly one chart"):
        build_render_input(missing, "audio/a.wav")


@pytest.mark.parametrize(
    "audio_file", ["audio\\narration.wav", "/audio/narration.wav", ".", "./"]
)
def test_build_render_input_rejects_non_posix_relative_media_paths(
    audio_file: str,
) -> None:
    board = Storyboard(title="Muối", scenes=[valid_highlight_scene()])

    with pytest.raises(ValueError, match="audio"):
        build_render_input(board, audio_file=audio_file)


@pytest.mark.parametrize("image", [".", "./"])
def test_build_render_input_rejects_dot_highlight_image_with_scene_id(
    image: str,
) -> None:
    board = Storyboard(
        title="Muối",
        scenes=[
            valid_highlight_scene(
                evidence_highlight=EvidenceHighlight(
                    image=image,
                    quote="giảm huyết áp tâm thu",
                    x=0.12,
                    y=0.42,
                    width=0.64,
                    height=0.08,
                )
            )
        ],
    )

    with pytest.raises(ValueError, match="Scene S01"):
        build_render_input(board, audio_file="audio/narration.wav")


def test_render_input_is_immutable() -> None:
    result = build_render_input(
        Storyboard(title="Muối", scenes=[valid_highlight_scene()]),
        audio_file="audio/narration.wav",
    )

    with pytest.raises(ValidationError):
        result.width = 720


def test_cta_logo_default_and_path_validation() -> None:
    from healthvideo.render.input import YouTubeCTA

    assert YouTubeCTA(text="YouTube").logo_path == "clips/cta/logo.svg"
    assert YouTubeCTA(text="YouTube", mascot_path="cta.png", logo_path="brand.svg").logo_path == "brand.svg"
    for path in ("../logo.svg", "/logo.svg", "C:/logo.svg", "a\\logo.svg"):
        with pytest.raises(ValueError):
            YouTubeCTA(text="YouTube", logo_path=path)


def test_r5_render_requires_real_metadata_and_resolved_shots():
    from healthvideo.render.quality import resolve_r5_shots
    from tests.render.test_quality import board, shot

    original = board([shot(0, 90)], frames=90)
    original = original.model_copy(update={"scenes": (original.scenes[0].model_copy(update={
        "shots": (original.scenes[0].shots[0].model_copy(update={"asset_paths": ("assets/cell.svg",)}),)
    }),)})
    with pytest.raises(ValueError, match="resolved"):
        build_render_input(original, "audio/a.wav")
    resolved = resolve_r5_shots(original)
    with pytest.raises(ValueError, match="SH1.*assets/cell.svg"):
        build_render_input(resolved, "audio/a.wav")
    metadata = {"id": "cell", "path": "assets/cell.svg", "title": "Cell",
                "author": "Synthetic author", "repository": "servier", "license": "CC BY 4.0",
                "license_url": "https://creativecommons.org/licenses/by/4.0/",
                "source_page": "https://smart.servier.com/smart_image/cell/", "sha256": "a" * 64}
    result = build_render_input(resolved, "audio/a.wav", r5_assets=[metadata])
    assert result.model_dump(mode="json")["r5_assets"] == [metadata]
    with pytest.raises(ValueError):
        build_render_input(resolved, "audio/a.wav", r5_assets=[{**metadata, "license": ""}])


def test_legacy_render_omits_r5_assets():
    result = build_render_input(Storyboard(title="Muối", scenes=[valid_highlight_scene()]), "audio/a.wav")
    assert "r5_assets" not in result.model_dump(mode="json")


def _clinic_render_input(tmp_path: Path):
    from healthvideo.domain.asset_manifest import AssetManifest
    from healthvideo.render.quality import resolve_r5_shots
    from healthvideo.storage.files import write_yaml_atomic
    from healthvideo.workflows.gate_review import (
        load_r5_revision_assets,
        snapshot_r5_assets,
    )
    from tests.render.test_quality import board, shot
    from tests.test_flux import illustration_record

    rice = 'assets/illustrations/dining-table-rice.png'
    clinic = 'assets/illustrations/clinic-visit-desk.png'
    original = board([
        {**shot(0, 90, id='S01_SH01', kind='story'), 'component': 'StoryShot', 'tier': None},
        {**shot(90, 180, id='S01_SH04', kind='story'), 'component': 'StoryShot', 'tier': None,
         'asset_paths': [clinic]},
    ], frames=180)
    scene = original.scenes[0].model_copy(update={
        'id': 'S01', 'visual_assets': (VisualAssetRef(path=rice, role='whiteboard'),),
    })
    original = original.model_copy(update={'scenes': (scene,)})
    manifest = AssetManifest(assets=[{**illustration_record(), 'path': path} for path in (rice, clinic)])
    write_yaml_atomic(tmp_path / 'assets/asset-manifest.yaml', manifest.model_dump(mode='json'))
    snapshot_r5_assets(tmp_path, original)
    assert not (tmp_path / 'assets/r5').exists()
    assert load_r5_revision_assets(tmp_path, original) == ()
    resolved = resolve_r5_shots(original)
    with pytest.raises(ValueError, match='S01_SH04.*missing metadata'):
        build_render_input(resolved, 'audio/narration.wav')
    return build_render_input(resolved, 'audio/narration.wav', asset_manifest=manifest)


def test_render_input_attaches_only_the_manifest_illustration_used_in_s01_sh04(tmp_path):
    data = _clinic_render_input(tmp_path).model_dump(mode='json')
    assert 'r5_assets' not in data
    scene, = data['scenes']
    assert [ref['path'] for ref in scene['visual_assets']] == [
        'assets/illustrations/dining-table-rice.png', 'assets/illustrations/clinic-visit-desk.png',
    ]
    assert scene['resolved_shots'][0]['asset_paths'] == []
    assert scene['resolved_shots'][1]['id'] == 'S01_SH04'
    assert scene['resolved_shots'][1]['asset_paths'] == [scene['visual_assets'][1]['path']]


def test_validate_render_inputs_cli_and_io_error(tmp_path: Path) -> None:
    from healthvideo.render.input import validate_render_inputs

    repo_root = Path(__file__).resolve().parents[2]
    if not (repo_root / "video" / "node_modules" / "zod").exists():
        pytest.skip("video/node_modules missing")

    valid_board = Storyboard(title="Valid", scenes=[valid_highlight_scene()])
    valid_path = tmp_path / "valid.json"
    valid_path.write_text(
        build_render_input(valid_board, "audio/narration.wav").model_dump_json(),
        encoding="utf-8",
    )
    assert validate_render_inputs([valid_path], project_root=repo_root) == []

    missing_path = tmp_path / "does-not-exist.json"
    incidents = validate_render_inputs([missing_path], revision="002", project_root=repo_root)
    assert len(incidents) == 1
    assert incidents[0].klass == "code_defect"
    assert incidents[0].code == "io.read_error"
    assert incidents[0].revision == "002"


def _stub_validator_run(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    returncode: int,
    stdout_text: str = "",
    stderr_text: str = "",
    captured: list[dict[str, object]] | None = None,
) -> tuple[Path, Path]:
    import subprocess

    from healthvideo.render import input as render_input_mod

    root = tmp_path / "repo"
    script = root / "video" / "scripts" / "validate-render-input.ts"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text("// stub\n", encoding="utf-8")
    input_path = tmp_path / "render-input.json"
    input_path.write_text("{}", encoding="utf-8")

    def fake_run_bounded(argv, *, timeout, cwd, stdout, stderr, check):
        if captured is not None:
            captured.append({"argv": list(argv), "cwd": cwd, "check": check})
        stdout.write(stdout_text.encode("utf-8"))
        stderr.write(stderr_text.encode("utf-8"))
        return subprocess.CompletedProcess(argv, returncode)

    monkeypatch.setattr(render_input_mod, "run_bounded", fake_run_bounded)
    return root, input_path


@pytest.mark.parametrize(
    ("returncode", "stdout_text"),
    [
        (0, ""),
        (0, "   \n"),
        (0, "not json"),
        (0, "[]"),
        (0, '{"issues": []}'),
        (0, '{"ok": 1, "issues": []}'),
        (0, '{"ok": true, "issues": ["bad"]}'),
        (0, '{"ok": false, "issues": []}'),
        (0, '{"ok": false, "issues": [{"code": "zod.too_small", "message": "bad"}]}'),
        (0, '{"ok": true, "issues": [{"code": "zod.too_small", "message": "bad"}]}'),
        (1, '{"ok": true, "issues": []}'),
        (1, '{"ok": false, "issues": []}'),
        (1, '{"ok": false, "issues": ["not-a-dict"]}'),
        (2, '{"ok": true, "issues": []}'),
        (2, '{"ok": false, "issues": []}'),
        (2, "malformed stdout"),
        (3, '{"ok": false, "issues": [{"code": "zod.too_small", "message": "bad"}]}'),
    ],
)
def test_validate_render_inputs_reports_code_defect_on_invalid_or_contradictory_protocol(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, returncode: int, stdout_text: str
) -> None:
    from healthvideo.render.input import validate_render_inputs
    from healthvideo.workflows.incidents import Target

    root, input_path = _stub_validator_run(
        monkeypatch, tmp_path, returncode=returncode, stdout_text=stdout_text
    )
    incidents = validate_render_inputs(
        [input_path], revision="002", station="produce", input_hash="h1", project_root=root
    )
    assert len(incidents) == 1
    assert incidents[0].klass == "code_defect"
    assert incidents[0].code == "io.validator_error"
    assert incidents[0].target == Target(file="video/scripts/validate-render-input.ts")
    assert (incidents[0].revision, incidents[0].station, incidents[0].input_hash) == ("002", "produce", "h1")


def test_validate_render_inputs_verified_ok_and_v2_exit_1_2_issue_lists(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import json

    from healthvideo.render.input import validate_render_inputs
    from healthvideo.workflows.incidents import Target

    captured: list[dict[str, object]] = []
    root, input_path = _stub_validator_run(
        monkeypatch, tmp_path / "ok", returncode=0,
        stdout_text='{"ok": true, "issues": []}\n',
        stderr_text="ExperimentalWarning: Type Stripping\n",
        captured=captured,
    )
    assert validate_render_inputs([input_path], project_root=root) == []
    argv = captured[0]["argv"]
    assert isinstance(argv, list) and Path(argv[0]).stem.lower() == "node"
    assert argv[1:] == [
        "--experimental-strip-types",
        str(root.resolve() / "video" / "scripts" / "validate-render-input.ts"),
        str(input_path),
    ]
    assert captured[0]["cwd"] == str(root.resolve()) and captured[0]["check"] is False

    issues = [
        {"file": "render-input.json", "path": "scenes.0.source_card.journal", "scene_id": "S21",
         "shot_id": None, "clip_id": None, "code": "zod.too_small", "message": "too small"},
        {"file": "CL01.render-input.json", "path": "scenes.2.resolved_shots.1", "scene_id": "S43",
         "shot_id": "SH02", "clip_id": "CL01", "code": "component.CreditCard.missing_assets",
         "message": "missing r5_assets"},
        {"file": "CL01.render-input.json", "scene_id": "S43", "shot_id": "SH03",
         "code": "component.CreditCard.missing_asset_metadata", "message": "asset assets/cell.svg: missing metadata"},
    ]
    root1, p1 = _stub_validator_run(
        monkeypatch, tmp_path / "exit1", returncode=1, stdout_text=json.dumps({"ok": False, "issues": issues})
    )
    inc1 = validate_render_inputs([p1], revision="002", station="storyboard_design", project_root=root1)
    assert [(i.klass, i.code) for i in inc1] == [
        ("deterministic_data", "zod.too_small"),
        ("content_quality", "needs_asset.credit_card"),
        ("deterministic_data", "component.CreditCard.missing_asset_metadata"),
    ]
    assert inc1[1].target == Target(
        file="storyboard/storyboard.yaml", scene="S43", shot="SH02", clip="CL01", field="scenes.2.resolved_shots.1"
    )

    exit2 = [
        issues[1],
        {"file": "missing.json", "path": "", "scene_id": None, "shot_id": None, "clip_id": None,
         "code": "io.read_error", "message": "ENOENT"},
    ]
    root2, p2 = _stub_validator_run(
        monkeypatch, tmp_path / "exit2", returncode=2, stdout_text=json.dumps({"ok": False, "issues": exit2})
    )
    inc2 = validate_render_inputs([p2], revision="002", station="produce", project_root=root2)
    assert [(i.klass, i.code) for i in inc2] == [
        ("code_defect", "component.CreditCard.missing_assets"),
        ("code_defect", "io.read_error"),
    ]
    assert inc2[1].target == Target(file="missing.json")
