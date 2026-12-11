import json
import wave
from datetime import UTC, datetime
from pathlib import Path

import pytest

import healthvideo.tts.pronunciation as pronunciation_module
import healthvideo.workflows.produce as produce_workflow
from healthvideo.domain.brand import MascotPose
from healthvideo.domain.gate_review import GateKind
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.domain.script import Script
from healthvideo.storage.files import read_yaml, sha256_file, write_yaml_atomic
from healthvideo.tts.base import TTSRequest, TTSResult
from healthvideo.tts.silent import SilentTTS
from healthvideo.workflows.gate_review import (
    approve_gate,
    hash_reviewed_artifacts,
    medical_reviewed_paths,
    video_reviewed_paths,
)
from healthvideo.workflows.package import package_project
from healthvideo.workflows.produce import produce_project
from healthvideo.workflows.visual_assets import (
    create_mascot_reaction_asset,
)
from tests.helpers import (
    align_fixture_script,
    create_long_form_project_fixture,
    create_v2_project_fixture,
)

V2_REVIEWED_AT = datetime(2026, 9, 12, 8, 0, tzinfo=UTC)


def _r5_project(tmp_path, *, state: WorkflowState = WorkflowState.AWAITING_MEDICAL_REVIEW,
                monkeypatch=None):
    if monkeypatch is not None:
        # Synthetic narration deliberately contains these English anchor words.
        # Give R5 a reviewed temporary lexicon; never change the runtime profile.
        profile = tmp_path / 'r5-pronunciation.yaml'
        data = read_yaml(pronunciation_module.PRONUNCIATION_PROFILE_PATH)
        terms = ('evidence Illustrative IllustrativeVisualization mechanism Synthetic video visualizations '
                 'AnchorUniqueToken AlphaOne BetaTwo GammaThree DeltaFour EpsilonFive ZetaSix EtaSeven ThetaEight')
        known = {e['written'].casefold() for e in data['entries']}
        data['entries'].extend({'written': t, 'spoken': t, 'needs_doctor_review': False}
                               for t in terms.split() if t.casefold() not in known)
        write_yaml_atomic(profile, data)
        monkeypatch.setattr(pronunciation_module, 'PRONUNCIATION_PROFILE_PATH', profile)
    project = create_v2_project_fixture(tmp_path, state=state)
    revision = project / "revisions/001"
    data = read_yaml(revision / "storyboard/storyboard.yaml")
    script = read_yaml(revision / "script/script.yaml")
    ids = [line["id"] for line in script["lines"]]
    data["quality_profile"] = "r5_v1"
    data["r5_contract"] = {
        "questions": [{"id": f"Q{i}", "text": script["lines"][0]["text"].split()[0],
                       "hook_line_id": ids[0], "answer_line_ids": [ids[-1]]} for i in (1, 2)],
        "blocks": [{"id": "B1", "line_ids": ids, "question_ids": ["Q1", "Q2"],
                    "takeaway_line_id": ids[-1], "professional_update": True}],
    }
    for index, scene in enumerate(data["scenes"]):
        scene["shots"] = [{"id": f"SH{index}", "kind": "recap", "tier": "Tế bào",
            "component": "ScaleChain", "asset_paths": [], "question_ids": ["Q1"],
            "start": {"kind": "scene_start"}, "end": {"kind": "scene_end"},
            "actions": [], "text_windows": []}]
    write_yaml_atomic(revision / "storyboard/storyboard.yaml", data)
    return project


def _r5_alignment(monkeypatch):
    def align(wavs, scripts, *, out_dir, **kwargs):
        from healthvideo.tts.audio_checks import inspect_wav
        result = {}
        out_dir.mkdir(parents=True, exist_ok=True)
        for line, text in scripts.items():
            duration = inspect_wav(wavs[line]).duration_ms / 1000
            tokens = text.split()
            result[line] = [{"word": token, "start": i * duration / len(tokens),
                             "end": (i + 1) * duration / len(tokens), "matched": True}
                            for i, token in enumerate(tokens)]
            (out_dir / f"{line}.json").write_text(json.dumps(result[line]), encoding="utf-8")
        return result
    monkeypatch.setattr(produce_workflow, "align_lines", align)


@pytest.mark.parametrize("factor", [0.9, 1.1])
def test_r5_production_measures_after_alignment_and_binds_cache(tmp_path, monkeypatch, factor):
    from healthvideo.workflows.gate_review import validate_r5_render_report
    project = _r5_project(tmp_path, monkeypatch=monkeypatch)
    revision = project / "revisions/001"
    before = (revision / "storyboard/storyboard.yaml").read_bytes()
    approve_gate(project, GateKind.MEDICAL, reviewer="doctor", now=V2_REVIEWED_AT)
    _r5_alignment(monkeypatch)

    class VariedTTS(SilentTTS):
        def synthesize(self, request, output):
            result = super().synthesize(request, output)
            with wave.open(str(output), "rb") as stream:
                params, frames = stream.getparams(), stream.readframes(stream.getnframes())
            count = round(params.nframes * factor)
            with wave.open(str(output), "wb") as stream:
                stream.setparams(params)
                stream.writeframes((frames + bytes(count * params.sampwidth * params.nchannels))[:count * params.sampwidth * params.nchannels])
            return result

    calls = []
    def runner(argv):
        calls.append(argv)
        _write_synthetic_output(argv)
        return 0

    produce_project(project, VariedTTS(), runner, music=False)
    report = json.loads((revision / "renders/quality-report.json").read_text(encoding="utf-8"))
    assert report["quality"]["estimated"] is False
    assert report["quality"]["manual_review"] == "pending"
    assert report["render_input_sha256"]
    validate_r5_render_report(revision)
    assert (revision / "reviews/quality-report.json").read_bytes() == (revision / "renders/quality-report.json").read_bytes()
    assert (revision / "storyboard/storyboard.yaml").read_bytes() == before
    first_count = len(calls)
    produce_project(project, VariedTTS(), runner, music=False)
    assert len(calls) == first_count
    (revision / "renders/quality-report.json").write_text("{}", encoding="utf-8")
    produce_project(project, VariedTTS(), runner, music=False)
    assert len(calls) > first_count
    validate_r5_render_report(revision)


def test_r5_bad_aligned_anchor_stops_before_render(tmp_path, monkeypatch):
    from tests.helpers import submit_medical_review_fixture

    project = _r5_project(tmp_path, state=WorkflowState.DRAFT_READY, monkeypatch=monkeypatch)
    revision = project / "revisions/001"
    board_path = revision / "storyboard/storyboard.yaml"
    script_path = revision / "script/script.yaml"
    board = read_yaml(board_path)
    script = read_yaml(script_path)
    first = board["scenes"][0]
    unique_word = "AnchorUniqueToken"
    first["narration"] = f"{unique_word} {first['narration']}"
    for line in script["lines"]:
        if line["id"] == first["script_line_id"]:
            line["text"] = f"{unique_word} {line['text']}"
    first["shots"][0]["start"] = {"kind": "phrase", "line_id": first["script_line_id"],
                                    "phrase": unique_word}
    write_yaml_atomic(script_path, script)
    write_yaml_atomic(board_path, board)
    submit_medical_review_fixture(project)
    approve_gate(project, GateKind.MEDICAL, reviewer="doctor", now=V2_REVIEWED_AT)
    # Alignment is absent despite valid estimated anchors. Runtime may not estimate.
    monkeypatch.setattr(produce_workflow, "align_lines", lambda *a, **kw: {})
    with pytest.raises(ValueError, match="Whisper TTS QA blocked before render"):
        produce_project(project, SilentTTS(), lambda _: pytest.fail("render before valid anchors"), music=False)


def test_r5_overlapping_text_windows_report_union_and_speed_changes_tts_cache(tmp_path, monkeypatch):
    from healthvideo.tts.base import TTSRequest
    from healthvideo.workflows.produce import _synthesize_cached_line
    from tests.helpers import submit_medical_review_fixture

    project = _r5_project(tmp_path, state=WorkflowState.DRAFT_READY, monkeypatch=monkeypatch)
    revision = project / "revisions/001"
    board_path = revision / "storyboard/storyboard.yaml"
    script_path = revision / "script/script.yaml"
    board = read_yaml(board_path)
    script = read_yaml(script_path)
    first = board["scenes"][0]
    line_id = first["script_line_id"]
    first["narration"] = "AlphaOne BetaTwo GammaThree DeltaFour EpsilonFive ZetaSix EtaSeven ThetaEight"
    for line in script["lines"]:
        if line["id"] == line_id:
            line["text"] = first["narration"]
    for question in board["r5_contract"]["questions"]:
        question["text"] = "AlphaOne"
    first["shots"][0]["text_windows"] = [
        {"kind": "takeaway", "text": "Chốt một",
         "start": {"kind": "phrase", "line_id": line_id, "phrase": "AlphaOne"},
         "end": {"kind": "phrase", "line_id": line_id, "phrase": "GammaThree"}},
        {"kind": "question", "text": "Câu hỏi",
         "start": {"kind": "phrase", "line_id": line_id, "phrase": "BetaTwo"},
         "end": {"kind": "phrase", "line_id": line_id, "phrase": "DeltaFour"}},
    ]
    write_yaml_atomic(script_path, script)
    write_yaml_atomic(board_path, board)
    submit_medical_review_fixture(project)
    approve_gate(project, GateKind.MEDICAL, reviewer="doctor", now=V2_REVIEWED_AT)
    _r5_alignment(monkeypatch)
    produce_project(project, SilentTTS(), lambda argv: (_write_synthetic_output(argv), 0)[1], music=False)
    report = json.loads((revision / "renders/quality-report.json").read_text(encoding="utf-8"))
    sources = report["quality"]["source_intervals"]
    union = report["quality"]["text_union_intervals"]
    assert len(sources) == 2
    assert len(union) == 1
    assert report["quality"]["numerator_frames"] == union[0]["end_frame"] - union[0]["start_frame"]
    assert report["quality"]["numerator_frames"] < sum(s["end_frame"] - s["start_frame"] for s in sources)

    # Changing TTS speed must not reuse a WAV cached for another speed.
    class FakeVibiTTS(SilentTTS):
        provider_name = "vibi_minimax"

        def __init__(self, speed: float) -> None:
            super().__init__()
            self._speed = speed
            self.calls = 0

        def cache_identity(self) -> dict[str, str]:
            return {"provider": "vibi_minimax", "model_id": "speech-2.8-hd",
                    "voice_id": "anh-tu", "runtime_id": f"speed-{str(self._speed).replace('.', '_')}"}

        def synthesize(self, request, output):
            self.calls += 1
            return super().synthesize(request, output)

    cache_dir = tmp_path / "tts-cache"
    slow, fast = FakeVibiTTS(1.0), FakeVibiTTS(1.18)
    req = TTSRequest(text="Xin chào", language="vi")
    _synthesize_cached_line(slow, req, tmp_path / "a.wav", cache_dir=cache_dir)
    _synthesize_cached_line(slow, req, tmp_path / "b.wav", cache_dir=cache_dir)
    _synthesize_cached_line(fast, req, tmp_path / "c.wav", cache_dir=cache_dir)
    assert slow.calls == 1
    assert fast.calls == 1


def test_legacy_produce_omits_r5_keys_and_quality_report(tmp_path):
    project = create_v2_project_fixture(tmp_path, state=WorkflowState.AWAITING_MEDICAL_REVIEW)
    revision = project / "revisions/001"
    approve_gate(project, GateKind.MEDICAL, reviewer="doctor", now=V2_REVIEWED_AT)
    produce_project(project, SilentTTS(), lambda argv: (_write_synthetic_output(argv), 0)[1], music=False)
    manifest = json.loads((revision / "renders/render-manifest.json").read_text(encoding="utf-8"))
    render_input = json.loads((revision / "renders/render-input.json").read_text(encoding="utf-8"))
    assert "quality_report_sha256" not in manifest
    assert not (revision / "renders/quality-report.json").exists()
    assert not (revision / "reviews/quality-report.json").exists()
    assert "quality_profile" not in render_input
    assert "r5_contract" not in render_input
    assert "r5_assets" not in render_input



def test_m64_production_records_measured_audio_and_rejects_stale_qa(tmp_path: Path) -> None:
    project = create_v2_project_fixture(tmp_path, state=WorkflowState.AWAITING_MEDICAL_REVIEW)
    revision = project / "revisions/001"
    board_path = revision / "storyboard/storyboard.yaml"
    board = read_yaml(board_path)
    write_yaml_atomic(board_path, board)
    approve_gate(project, GateKind.MEDICAL, reviewer="doctor", now=V2_REVIEWED_AT)

    def runner(argv: list[str]) -> int:
        _write_synthetic_output(argv)
        return 0

    produce_project(project, SilentTTS(), runner)
    from tests.helpers import submit_video_fixture

    submit_video_fixture(project)
    qa_path = revision / "reviews/video-qa.json"
    qa = json.loads(qa_path.read_text(encoding="utf-8"))
    assert qa["audio_duration_ms"] > 0
    timing = json.loads((revision / "renders/scene-timing.json").read_text(encoding="utf-8"))
    assert qa["composition_duration_ms"] == round(sum(
        scene["duration_frames"] for scene in timing["scenes"]
    ) * 1000 / timing["fps"])
    assert qa["composition_duration_ms"] > 0
    assert qa["trailing_visual_ms"] >= 0
    qa.pop("audio_duration_ms")
    qa_path.write_text(json.dumps(qa), encoding="utf-8")
    with pytest.raises(ValueError, match="medically_approved"):
        produce_project(project, SilentTTS(), runner)


def test_m64_production_retry_reuses_promoted_timing_qa(tmp_path: Path) -> None:
    project = create_v2_project_fixture(
        tmp_path, state=WorkflowState.AWAITING_MEDICAL_REVIEW
    )
    revision = project / "revisions/001"
    board_path = revision / "storyboard/storyboard.yaml"
    board = read_yaml(board_path)
    write_yaml_atomic(board_path, board)
    approve_gate(project, GateKind.MEDICAL, reviewer="doctor", now=V2_REVIEWED_AT)

    def runner(argv: list[str]) -> int:
        _write_synthetic_output(argv)
        return 0

    first = produce_project(project, SilentTTS(), runner)
    assert (revision / "reviews/video-qa.json").is_file()

    class NoSynthesis(SilentTTS):
        def synthesize(self, request: TTSRequest, output_path: Path) -> TTSResult:
            pytest.fail("TTS invoked on retry")

    assert produce_project(
        project,
        NoSynthesis(),
        lambda _: pytest.fail("renderer invoked on retry"),
    ) == first

    project_data = read_yaml(project / "project.yaml")
    project_data["state"] = WorkflowState.MEDICALLY_APPROVED.value
    write_yaml_atomic(project / "project.yaml", project_data)
    assert produce_project(
        project,
        NoSynthesis(),
        lambda _: pytest.fail("renderer invoked during recovery"),
    ) == first
    assert read_yaml(project / "project.yaml")["state"] == (
        WorkflowState.PRODUCTION_IN_PROGRESS.value
    )
    from tests.helpers import submit_video_fixture

    submit_video_fixture(project)
    assert read_yaml(project / "project.yaml")["state"] == (
        WorkflowState.AWAITING_VIDEO_REVIEW.value
    )

    qa_path = revision / "reviews/video-qa.json"
    qa = json.loads(qa_path.read_text(encoding="utf-8"))
    original_qa = dict(qa)
    qa["audio_duration_ms"] += 1000
    qa["trailing_visual_ms"] = max(
        0, qa["composition_duration_ms"] - qa["audio_duration_ms"]
    )
    qa_path.write_text(json.dumps(qa), encoding="utf-8")
    with pytest.raises(ValueError, match="medically_approved"):
        produce_project(project, SilentTTS(), runner)

    qa = original_qa
    qa["composition_duration_ms"] += 1000
    qa["trailing_visual_ms"] = max(
        0, qa["composition_duration_ms"] - qa["audio_duration_ms"]
    )
    qa_path.write_text(json.dumps(qa), encoding="utf-8")
    with pytest.raises(ValueError, match="medically_approved"):
        produce_project(project, SilentTTS(), runner)


def _m65_project(tmp_path: Path) -> Path:
    project = create_v2_project_fixture(
        tmp_path, state=WorkflowState.AWAITING_MEDICAL_REVIEW
    )
    revision = project / "revisions/001"
    board_path = revision / "storyboard/storyboard.yaml"
    board = read_yaml(board_path)
    highlight = dict(board["scenes"][0])
    highlight["id"] = "S02"
    whiteboard_frames, highlight_frames = 750, 250
    board["visual_budget_profile"] = "m6_5_v1"
    board["scenes"] = [
        {
            "id": "S01",
            "start_frame": 0,
            "duration_frames": whiteboard_frames,
            "narration": "Synthetic whiteboard narration advances visible captions throughout this deliberately long fixture scene for cache validation.",
            "script_line_id": "L01",
            "claim_id": "C01",
            "source_marker": "[1]",
            "visual": "whiteboard", "on_screen_text": "Synthetic illustration.",
        },
        {
            **highlight,
            "start_frame": whiteboard_frames,
            "duration_frames": highlight_frames,
        },
    ]
    highlight["script_line_id"] = "L02"
    align_fixture_script(revision, board)
    write_yaml_atomic(board_path, board)
    approve_gate(project, GateKind.MEDICAL, reviewer="doctor", now=V2_REVIEWED_AT)
    return project


class CountingSilent(SilentTTS):
    def __init__(self, project: Path | None = None) -> None:
        self.calls = 0
        self.line_frames: dict[str, int] | None = None
        if project is not None:
            root = project / "revisions/001"
            script = read_yaml(root / "script/script.yaml")
            board = read_yaml(root / "storyboard/storyboard.yaml")
            self.line_frames = {
                line["text"]: sum(s["duration_frames"] for s in board["scenes"]
                                  if s.get("script_line_id") == line["id"]) - 9
                for line in script["lines"]
            }

    def synthesize(self, request: TTSRequest, output_path: Path) -> TTSResult:
        self.calls += 1
        if self.line_frames is not None:
            frames = self.line_frames[request.text]
            assert frames > 0
            output_path.parent.mkdir(parents=True, exist_ok=True)
            with wave.open(str(output_path), "wb") as output:
                output.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
                output.writeframes(b"\0\0" * (frames * 800))
            return TTSResult(provider=self.provider_name, audio_file=output_path,
                             duration_ms=round(frames * 1000 / 30))
        return super().synthesize(request, output_path)


class NoSynthesis(SilentTTS):
    def synthesize(self, request: TTSRequest, output_path: Path) -> TTSResult:
        pytest.fail("TTS invoked while validating M6.5 cache")


def test_m65_production_revalidates_budget_before_tts_or_render(tmp_path: Path) -> None:
    project = _m65_project(tmp_path)
    revision = project / "revisions/001"
    board_path = revision / "storyboard/storyboard.yaml"
    board = read_yaml(board_path)
    board["scenes"][0]["duration_frames"] = 600
    board["scenes"][1]["start_frame"] = 600
    board["scenes"][1]["duration_frames"] = 400
    board["scenes"][2]["start_frame"] = 1000
    write_yaml_atomic(board_path, board)
    approval_path = revision / "reviews/medical-approval.yaml"
    approval = read_yaml(approval_path)
    approval["artifact_hashes"] = hash_reviewed_artifacts(
        medical_reviewed_paths(revision)
    )
    write_yaml_atomic(approval_path, approval)
    tts = CountingSilent()
    render_calls: list[list[str]] = []

    with pytest.raises(ValueError, match="visual budget failed"):
        produce_project(project, tts, lambda argv: render_calls.append(argv) or 0)

    assert tts.calls == 0 and render_calls == []
    assert read_yaml(project / "project.yaml")["state"] == "medically_approved"


def test_m65_production_records_visual_qa_and_reuses_valid_promoted_cache(
    tmp_path: Path,
) -> None:
    project = _m65_project(tmp_path)
    revision = project / "revisions/001"
    tts = CountingSilent(project)
    render_calls: list[list[str]] = []

    def runner(argv: list[str]) -> int:
        render_calls.append(argv)
        _write_synthetic_output(argv)
        return 0

    first = produce_project(project, tts, runner)
    qa = json.loads((revision / "reviews/video-qa.json").read_text(encoding="utf-8"))
    assert qa["visual_budget"] == {
        "profile": "m6_5_v1",
        "override_active": False,
        "mascot_frames": 0,
        "mascot_basis_points": 0,
        "warnings": [],
        "total_frames": 1000,
        "category_frames": {
            "whiteboard_svg": 750,
            "chart_crop": 250,
        },
        "category_basis_points": {
            "whiteboard_svg": 7500,
            "chart_crop": 2500,
        },
        "effective_bounds": {
            "whiteboard_svg": {"min_percent": 65, "max_percent": 75},
            "chart_crop": {"min_percent": 15, "max_percent": 25},
        },
        "passed": True,
    }
    assert produce_project(
        project, NoSynthesis(), lambda _: pytest.fail("renderer invoked on retry")
    ) == first
    project_data = read_yaml(project / "project.yaml")
    project_data["state"] = "medically_approved"
    write_yaml_atomic(project / "project.yaml", project_data)
    assert produce_project(
        project, NoSynthesis(), lambda _: pytest.fail("renderer invoked on recovery")
    ) == first
    assert tts.calls == 3 and len(render_calls) == 1


@pytest.mark.parametrize(
    "tamper",
    [
        "missing",
        "total_frames",
        "category_frames",
        "category_basis_points",
        "effective_bounds",
        "override_active",
        "profile",
        "passed",
        "extra_field",
        "total_frames_as_float",
        "override_active_as_int",
    ],
)
def test_m65_cache_rejects_each_tampered_visual_qa_field(
    tmp_path: Path, tamper: str
) -> None:
    project = _m65_project(tmp_path)
    revision = project / "revisions/001"

    def runner(argv: list[str]) -> int:
        _write_synthetic_output(argv)
        return 0

    produce_project(project, CountingSilent(project), runner)
    from tests.helpers import submit_video_fixture

    submit_video_fixture(project)
    qa_path = revision / "reviews/video-qa.json"
    qa = json.loads(qa_path.read_text(encoding="utf-8"))
    replacements = {
        "total_frames": ("total_frames", 1001),
        "override_active": ("override_active", True),
        "profile": ("profile", "explain_first_v1"),
        "passed": ("passed", False),
        "extra_field": ("rounded_percent", 75),
        "total_frames_as_float": ("total_frames", 1000.0),
        "override_active_as_int": ("override_active", 0),
    }
    if tamper == "missing":
        del qa["visual_budget"]
    elif tamper in replacements:
        field, value = replacements[tamper]
        qa["visual_budget"][field] = value
    elif tamper == "effective_bounds":
        qa["visual_budget"][tamper]["whiteboard_svg"]["min_percent"] = 64
    else:
        qa["visual_budget"][tamper]["whiteboard_svg"] += 1
    qa_path.write_text(json.dumps(qa), encoding="utf-8")
    with pytest.raises(ValueError, match="medically_approved"):
        produce_project(
            project,
            NoSynthesis(),
            lambda _: pytest.fail("renderer invoked for tampered cache"),
        )


@pytest.mark.parametrize("tampered", [False, True])
def test_m65_recovery_verifies_staged_visual_qa_before_promotion(
    tmp_path: Path, tampered: bool
) -> None:
    project = _m65_project(tmp_path)
    revision = project / "revisions/001"
    tts = CountingSilent(project)
    render_calls: list[list[str]] = []

    def runner(argv: list[str]) -> int:
        render_calls.append(argv)
        _write_synthetic_output(argv)
        return 0

    produce_project(project, tts, runner)
    promoted = revision / "reviews/video-qa.json"
    expected = json.loads(promoted.read_text(encoding="utf-8"))["visual_budget"]
    staged = revision / "renders/video-qa.json"
    qa = json.loads(promoted.read_text(encoding="utf-8"))
    if tampered:
        qa["visual_budget"]["category_frames"]["chart_crop"] = 0
    staged.write_text(json.dumps(qa), encoding="utf-8")
    promoted.unlink()
    project_data = read_yaml(project / "project.yaml")
    project_data["state"] = "medically_approved"
    write_yaml_atomic(project / "project.yaml", project_data)

    produce_project(project, tts, runner)

    assert json.loads(promoted.read_text(encoding="utf-8"))["visual_budget"] == expected
    assert (tts.calls, len(render_calls)) == ((6, 2) if tampered else (3, 1))
    assert read_yaml(project / "project.yaml")["state"] == "production_in_progress"
    from tests.helpers import submit_video_fixture

    submit_video_fixture(project)
    assert read_yaml(project / "project.yaml")["state"] == "awaiting_video_review"


def _resign_medical_approval(revision: Path) -> None:
    approval_path = revision / "reviews/medical-approval.yaml"
    approval = read_yaml(approval_path)
    approval["artifact_hashes"] = hash_reviewed_artifacts(medical_reviewed_paths(revision))
    write_yaml_atomic(approval_path, approval)


def test_v2_produce_stages_declared_mascot_asset(tmp_path: Path) -> None:
    project_dir = create_v2_project_fixture(
        tmp_path, state=WorkflowState.AWAITING_MEDICAL_REVIEW
    )
    revision = project_dir / "revisions" / "001"
    storyboard_path = revision / "storyboard" / "storyboard.yaml"
    storyboard = read_yaml(storyboard_path)
    write_yaml_atomic(storyboard_path, storyboard)
    source_asset = create_mascot_reaction_asset(
        project_dir,
        scene_id="S01",
        asset_name="pyh-welcome",
        pose=MascotPose.WELCOME,
    )
    approve_gate(
        project_dir,
        GateKind.MEDICAL,
        reviewer="BS Nguyễn Văn An",
        now=V2_REVIEWED_AT,
    )

    render_inputs: list[dict] = []

    def runner(argv: list[str]) -> int:
        props = Path(argv[argv.index("--props") + 1])
        render_inputs.append(json.loads(props.read_text(encoding="utf-8")))
        assert (props.parent / "assets" / "pyh-welcome.svg").read_bytes() == source_asset.read_bytes()
        _write_synthetic_output(argv)
        return 0

    produce_project(project_dir, SilentTTS(), runner)

    assert render_inputs[0]["scenes"][0]["visual_assets"] == [
        {"path": "assets/pyh-welcome.svg", "role": "mascot", "pose": "welcome"}
    ]
    manifest = json.loads(
        (revision / "renders" / "render-manifest.json").read_text(encoding="utf-8")
    )
    assert "assets/pyh-welcome.svg" in manifest["asset_sha256"]


def test_v2_provider_identity_changes_cache_with_same_provider_name(tmp_path: Path) -> None:
    project_dir = _v2_medically_approved_project(tmp_path)
    revision = project_dir / "revisions" / "001"
    calls: list[list[str]] = []

    class NamedSilent(SilentTTS):
        def __init__(self, voice: str) -> None:
            self.voice = voice

        def cache_identity(self) -> dict[str, str]:
            return {"provider": "silent", "voice_id": self.voice}

    def runner(argv: list[str]) -> int:
        calls.append(argv)
        _write_synthetic_output(argv)
        return 0

    produce_project(project_dir, NamedSilent("a"), runner)
    first = json.loads((revision / "renders" / "render-manifest.json").read_text(encoding="utf-8"))
    project = read_yaml(project_dir / "project.yaml")
    project["state"] = "medically_approved"
    write_yaml_atomic(project_dir / "project.yaml", project)
    produce_project(project_dir, NamedSilent("b"), runner)
    second = json.loads((revision / "renders" / "render-manifest.json").read_text(encoding="utf-8"))
    assert first["input_hash"] != second["input_hash"]
    assert second["provider_identity"]["voice_id"] == "b"
    assert len(calls) == 2


def test_v2_renderer_identity_changes_cache_and_render_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project_dir = _v2_medically_approved_project(tmp_path)
    revision = project_dir / "revisions" / "001"
    calls: list[list[str]] = []

    def runner(argv: list[str]) -> int:
        calls.append(argv)
        _write_synthetic_output(argv)
        return 0

    monkeypatch.setattr(
        produce_workflow,
        "renderer_identity",
        lambda: {"name": "remotion", "package_version": "4.0.522", "source_sha256": "a" * 64},
    )
    produce_project(project_dir, SilentTTS(), runner)
    first = json.loads((revision / "renders" / "render-manifest.json").read_text(encoding="utf-8"))
    project = read_yaml(project_dir / "project.yaml")
    project["state"] = "medically_approved"
    write_yaml_atomic(project_dir / "project.yaml", project)

    monkeypatch.setattr(
        produce_workflow,
        "renderer_identity",
        lambda: {"name": "remotion", "package_version": "4.0.523", "source_sha256": "b" * 64},
    )
    produce_project(project_dir, SilentTTS(), runner)
    second = json.loads((revision / "renders" / "render-manifest.json").read_text(encoding="utf-8"))

    assert first["input_hash"] != second["input_hash"]
    assert second["renderer_identity"] == {
        "name": "remotion",
        "package_version": "4.0.523",
        "source_sha256": "b" * 64,
    }
    assert len(calls) == 2


def test_v2_rejects_bad_staged_audio_before_render(tmp_path: Path) -> None:
    project_dir = _v2_medically_approved_project(tmp_path)
    before = (project_dir / "project.yaml").read_bytes()

    class BadTTS:
        provider_name = "bad"
        require_signal = True

        def synthesize(self, request: TTSRequest, output: Path) -> TTSResult:
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(b"not wav")
            return TTSResult(provider="bad", audio_file=output, duration_ms=1000)

    with pytest.raises(ValueError, match="WAV"):
        produce_project(project_dir, BadTTS(), lambda _: pytest.fail("render called"))
    assert (project_dir / "project.yaml").read_bytes() == before


def test_v2_pronunciation_is_cache_bound_and_preserves_approved_script(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project_dir = create_v2_project_fixture(
        tmp_path, state=WorkflowState.AWAITING_MEDICAL_REVIEW
    )
    revision = project_dir / "revisions" / "001"
    script_path = revision / "script" / "script.yaml"
    script_before = script_path.read_bytes()
    storyboard_path = revision / "storyboard" / "storyboard.yaml"
    storyboard = read_yaml(storyboard_path)
    write_yaml_atomic(storyboard_path, storyboard)
    profile = tmp_path / "pronunciation.vi.yaml"
    monkeypatch.setattr(pronunciation_module, "PRONUNCIATION_PROFILE_PATH", profile)
    profile.write_text(
        "schema_version: '1.0'\nlanguage: vi\nversion: '1'\n"
        "entries:\n  - written: evidence\n    spoken: proof\n",
        encoding="utf-8",
    )
    approve_gate(project_dir, GateKind.MEDICAL, reviewer="BS Nguyễn Văn An", now=V2_REVIEWED_AT)
    requests: list[TTSRequest] = []

    class SpyTTS(SilentTTS):
        def synthesize(self, request: TTSRequest, output: Path) -> TTSResult:
            requests.append(request)
            return super().synthesize(request, output)

    def fake_runner(argv: list[str]) -> int:
        _write_synthetic_output(argv)
        return 0

    approved_project = (project_dir / "project.yaml").read_bytes()
    profile.write_text(
        profile.read_text(encoding="utf-8").replace("spoken: proof", "spoken: other"),
        encoding="utf-8",
    )
    # The gate hashes only entries the script speaks; changing one reopens the medical gate.
    with pytest.raises(ValueError, match="current medical approval"):
        produce_project(project_dir, SpyTTS(), fake_runner)
    assert requests == []
    assert (project_dir / "project.yaml").read_bytes() == approved_project
    profile.write_text(
        profile.read_text(encoding="utf-8").replace("spoken: other", "spoken: proof"),
        encoding="utf-8",
    )

    first = produce_project(project_dir, SpyTTS(), fake_runner)
    first_manifest = json.loads((revision / "renders" / "render-manifest.json").read_text(encoding="utf-8"))
    assert first == revision / "renders" / "video.mp4"
    assert first_manifest["pronunciation_version"] == "1"
    assert first_manifest["pronunciation_sha256"]
    assert "proof" in requests[0].text
    assert "evidence" in script_before.decode("utf-8")
    assert script_path.read_bytes() == script_before
    assert read_yaml(project_dir / "project.yaml")["state"] == "production_in_progress"
    from tests.helpers import submit_video_fixture

    submit_video_fixture(project_dir)
    assert read_yaml(project_dir / "project.yaml")["state"] == "awaiting_video_review"

    video_approval = approve_gate(
        project_dir, GateKind.VIDEO,
        reviewer="BS Nguyễn Văn An", now=V2_REVIEWED_AT,
    )
    assert "renders/render-manifest.json" in video_approval.artifact_hashes
    assert set(video_approval.artifact_hashes) == set(video_reviewed_paths(revision))

    profile.write_text(profile.read_text(encoding="utf-8").replace("spoken: proof", "spoken: other"), encoding="utf-8")
    with pytest.raises(ValueError, match="current medical approval"):
        package_project(project_dir)
    assert len(requests) == 6


def test_v2_invalid_pronunciation_fails_before_tts_and_state_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project_dir = _v2_medically_approved_project(tmp_path)
    profile = tmp_path / "pronunciation.vi.yaml"
    profile.write_text("schema_version: '1.0'\nlanguage: en\nversion: '1'\nentries: []\n", encoding="utf-8")
    monkeypatch.setattr(pronunciation_module, "PRONUNCIATION_PROFILE_PATH", profile)
    before = (project_dir / "project.yaml").read_bytes()
    with pytest.raises(ValueError):
        produce_project(project_dir, SilentTTS(), lambda _: pytest.fail("render invoked"))
    assert (project_dir / "project.yaml").read_bytes() == before


def test_v2_produce_refuses_before_medical_approval(tmp_path: Path) -> None:
    project_dir = create_v2_project_fixture(
        tmp_path, state=WorkflowState.AWAITING_MEDICAL_REVIEW
    )
    calls: list[list[str]] = []

    with pytest.raises(ValueError, match="medically_approved|medical approval"):
        produce_project(project_dir, SilentTTS(), calls.append)

    assert calls == []


def test_v2_produce_requires_current_medical_approval(tmp_path: Path) -> None:
    project_dir = _v2_medically_approved_project(tmp_path)
    script_path = project_dir / "revisions" / "001" / "script" / "script.yaml"
    script = read_yaml(script_path)
    script["lines"][0]["text"] = "Nội dung đã đổi sau khi bác sĩ duyệt."
    write_yaml_atomic(script_path, script)
    calls: list[list[str]] = []

    with pytest.raises(ValueError, match="medical approval"):
        produce_project(project_dir, SilentTTS(), calls.append)

    assert calls == []


def test_v2_produce_uses_active_revision_and_reuses_its_cache(
    tmp_path: Path, monkeypatch
) -> None:
    project_dir = _v2_medically_approved_project(tmp_path)
    calls: list[list[str]] = []
    resolutions = 0
    real_resolve = produce_workflow.resolve_project_layout

    def counting_resolve(path: Path):
        nonlocal resolutions
        resolutions += 1
        return real_resolve(path)

    def fake_runner(argv: list[str]) -> int:
        calls.append(argv)
        _write_synthetic_output(argv)
        return 0

    monkeypatch.setattr(produce_workflow, "resolve_project_layout", counting_resolve)

    first = produce_project(project_dir, SilentTTS(), fake_runner)
    second = produce_project(project_dir, SilentTTS(), fake_runner)

    revision_root = project_dir / "revisions" / "001"
    assert first == second == revision_root / "renders" / "video.mp4"
    assert len(calls) == 1
    assert resolutions == 2
    assert (revision_root / "renders" / "render-manifest.json").is_file()
    report = json.loads((revision_root / "reviews/video-qa.json").read_text(encoding="utf-8"))
    assert report["frame_qa"] == {"long": None, "clips": {}}
    assert read_yaml(project_dir / "project.yaml")["state"] == (
        WorkflowState.PRODUCTION_IN_PROGRESS.value
    )
    from tests.helpers import submit_video_fixture

    submit_video_fixture(project_dir)
    assert read_yaml(project_dir / "project.yaml")["state"] == (
        WorkflowState.AWAITING_VIDEO_REVIEW.value
    )


@pytest.mark.parametrize("cache_source", ["reviews", "renders"])
def test_v2_fills_legacy_frame_qa_and_reuses_existing_mp4s(tmp_path, monkeypatch, cache_source):
    project = create_long_form_project_fixture(tmp_path)
    revision = project / "revisions/001"
    approve_gate(project, GateKind.MEDICAL, reviewer="BS Nguyễn Văn An", now=V2_REVIEWED_AT)
    measured = []
    blocks = False
    find_executable = produce_workflow.shutil.which
    monkeypatch.setattr(
        produce_workflow.shutil, "which",
        lambda name: "ffmpeg" if name == "ffmpeg" else find_executable(name),
    )

    def fake_render(argv):
        output = Path(argv[argv.index("--output") + 1]) if "--output" in argv else Path(argv[-1])
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b"\0\0\0\x18ftypisom")
        return 0

    monkeypatch.setattr(produce_workflow, "probe_video_streams", lambda *args, **kwargs: {"passed": True})

    def measure(path, *, ffmpeg):
        assert ffmpeg == "ffmpeg"
        measured.append(path.name)
        report = {
            "black": [], "freeze": [[1, 5]], "silence": [],
            "integrated_lufs": -14, "true_peak_db": -1,
            "issues": [{"severity": "warn", "kind": "freeze", "at": [1, 5], "message": "Static scene"}],
        }
        if blocks and path.name == "CL02.mp4":
            report["black"] = [[1, 1.6]]
            report["issues"].append(
                {"severity": "block", "kind": "black", "at": [1, 1.6], "message": "Black frames"}
            )
        return report

    monkeypatch.setattr(produce_workflow, "measure_frame_qa", measure)
    output = produce_project(project, SilentTTS(), fake_render)
    filenames = ["video.mp4", "CL01.mp4", "CL02.mp4", "CL03.mp4"]
    report_path = revision / "reviews/video-qa.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert set(report["frame_qa"]["clips"]) == {"CL01", "CL02", "CL03"}
    assert report["frame_qa"]["long"]["issues"][0]["severity"] == "warn"
    assert measured == filenames
    before = {path: path.stat().st_mtime_ns for path in output.parent.rglob("*.mp4")}

    del report["frame_qa"]
    report_path.unlink()
    source = revision / cache_source / "video-qa.json"
    source.write_text(json.dumps(report), encoding="utf-8")
    measured.clear()

    def render_on_cache_hit(_):
        pytest.fail("renderer invoked on Frame QA cache hit")

    blocks = True
    with pytest.raises(ValueError) as error:
        produce_project(project, NoSynthesis(), render_on_cache_hit)
    assert str(error.value) == "Frame QA failed:\nclips/CL02.mp4 black at 1.000000-1.600000s; owner=editor"
    assert measured == filenames
    assert "frame_qa" not in json.loads(source.read_text(encoding="utf-8"))

    blocks = False
    measured.clear()
    assert produce_project(project, NoSynthesis(), render_on_cache_hit) == output
    assert measured == filenames
    assert "frame_qa" in json.loads(report_path.read_text(encoding="utf-8"))
    assert {path: path.stat().st_mtime_ns for path in before} == before

    measured.clear()
    assert produce_project(project, NoSynthesis(), render_on_cache_hit) == output
    assert measured == []


class ExplodingTTS:
    provider_name = "exploding"

    def synthesize(self, request: TTSRequest, output: Path) -> TTSResult:
        raise RuntimeError("synthetic TTS failure")


RUN_ARTIFACT_NAMES = frozenset(
    {"audio/narration.wav", "render-input.json", "video.mp4", "manifest.json"}
)


def _run_artifacts(run_dir: Path) -> dict[str, bytes]:
    paths = tuple(path for path in run_dir.rglob("*") if path.is_file())
    return {
        path.relative_to(run_dir).as_posix(): path.read_bytes()
        for path in paths
        if path.is_file()
    }


def _write_synthetic_output(argv: list[str]) -> None:
    output = Path(argv[argv.index("--output") + 1])
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(b"synthetic-mp4")


def test_v2_runtime_timing_is_hash_bound_and_preserves_approved_content(tmp_path):
    project = _v2_medically_approved_project(tmp_path)
    revision = project / "revisions/001"
    board_path = revision / "storyboard/storyboard.yaml"
    approved_bytes = board_path.read_bytes()
    script = read_yaml(revision / "script/script.yaml")
    requests: list[TTSRequest] = []

    class Spy(SilentTTS):
        def synthesize(self, request, output):
            requests.append(request)
            return super().synthesize(request, output)

    def runner(argv):
        _write_synthetic_output(argv)
        return 0

    produce_project(project, Spy(), runner)
    timing_path = revision / "renders/scene-timing.json"
    timing = json.loads(timing_path.read_text(encoding="utf-8"))
    manifest = json.loads((revision / "renders/render-manifest.json").read_text(encoding="utf-8"))
    assert manifest["scene_timing_sha256"] == sha256_file(timing_path)
    assert len(manifest["line_audio_sha256"]) == len(script["lines"])
    assert len(requests) == len(script["lines"])
    assert [request.delivery_beats for request in requests] == [
        (line.delivery.model_dump(mode="json"),)
        for line in Script.model_validate(script).lines
    ]
    assert board_path.read_bytes() == approved_bytes
    assert timing["scenes"][0]["duration_frames"] != 1350
    from tests.helpers import submit_video_fixture

    submit_video_fixture(project)
    timing["scenes"][0]["duration_frames"] += 1
    timing_path.write_text(json.dumps(timing), encoding="utf-8")
    with pytest.raises(ValueError, match="medically_approved"):
        produce_project(project, NoSynthesis(), lambda _: pytest.fail("render called"))


@pytest.mark.parametrize("field", ["audio_duration_ms", "composition_duration_ms",
                                   "trailing_visual_ms", "max_scene_drift_ms"])
def test_v2_all_profiles_refuse_missing_or_changed_timing_qa(tmp_path, field):
    project = _v2_medically_approved_project(tmp_path)
    revision = project / "revisions/001"

    def runner(argv):
        _write_synthetic_output(argv)
        return 0

    produce_project(project, SilentTTS(), runner)
    from tests.helpers import submit_video_fixture

    submit_video_fixture(project)
    qa_path = revision / "reviews/video-qa.json"
    original = json.loads(qa_path.read_text(encoding="utf-8"))
    for missing in (True, False):
        qa = dict(original)
        if missing:
            del qa[field]
        else:
            qa[field] += 151
        qa_path.write_text(json.dumps(qa), encoding="utf-8")
        with pytest.raises(ValueError, match="medically_approved"):
            produce_project(project, NoSynthesis(), lambda _: pytest.fail("render called"))


@pytest.mark.parametrize("fault", ["tail", "drift"])
def test_v2_fresh_timing_failure_blocks_before_render(tmp_path, monkeypatch, fault):
    project = _v2_medically_approved_project(tmp_path)
    original_project = (project / "project.yaml").read_bytes()
    real_concat = produce_workflow.concat_scene_audio

    def inject_fault(board, lines, output, *args, **kwargs):
        alignment = real_concat(board, lines, output, *args, **kwargs)
        if fault == "drift":
            alignment[0]["audio_start_ms"] += 121
        else:
            with wave.open(str(output), "rb") as stream:
                params = stream.getparams()
                data = stream.readframes(stream.getnframes() - 48000)
            with wave.open(str(output), "wb") as stream:
                stream.setparams(params)
                stream.writeframes(data)
        return alignment

    monkeypatch.setattr(produce_workflow, "concat_scene_audio", inject_fault)
    with pytest.raises(ValueError, match="silence|drift|speech end"):
        produce_project(project, SilentTTS(), lambda _: pytest.fail("render called"))
    assert (project / "project.yaml").read_bytes() == original_project
    assert not (project / "revisions/001/renders/video.mp4").exists()


def test_v2_measured_runtime_visual_budget_blocks_before_render(tmp_path):
    project = _m65_project(tmp_path)
    revision = project / "revisions/001"
    script_path = revision / "script/script.yaml"
    script = read_yaml(script_path)
    script["lines"][1]["text"] = "Synthetic long chart narration. " * 100
    write_yaml_atomic(script_path, script)
    board_path = revision / "storyboard/storyboard.yaml"
    data = read_yaml(board_path)
    data["scenes"][1]["narration"] = script["lines"][1]["text"]
    write_yaml_atomic(board_path, data)
    _resign_medical_approval(revision)
    before = (project / "project.yaml").read_bytes()
    tts = CountingSilent()
    with pytest.raises(ValueError, match="visual budget failed"):
        produce_project(project, tts, lambda _: pytest.fail("render called"))
    assert tts.calls == 3
    assert (project / "project.yaml").read_bytes() == before


def test_v2_unbound_tail_is_rejected_before_synthesis(tmp_path):
    project = _v2_medically_approved_project(tmp_path)
    revision = project / "revisions/001"
    board_path = revision / "storyboard/storyboard.yaml"
    data = read_yaml(board_path)
    data["scenes"].append({
        "id": "SILENT-TAIL", "start_frame": sum(s["duration_frames"] for s in data["scenes"]),
        "duration_frames": 300, "narration": "", "visual": "whiteboard", "on_screen_text": "Synthetic illustration.",
    })
    write_yaml_atomic(board_path, data)
    _resign_medical_approval(revision)
    before = (project / "project.yaml").read_bytes()
    tts = CountingSilent()
    with pytest.raises(ValueError, match="visual budget failed|outro|align"):
        produce_project(project, tts, lambda _: pytest.fail("render called"))
    assert tts.calls == 0
    assert (project / "project.yaml").read_bytes() == before
    assert not (revision / "renders/video.mp4").exists()


def test_v2_cache_tail_qa_uses_speech_end_despite_full_length_padded_wav(tmp_path):
    project = _v2_medically_approved_project(tmp_path)
    revision = project / "revisions/001"

    def runner(argv):
        _write_synthetic_output(argv)
        return 0

    produce_project(project, SilentTTS(), runner)
    from tests.helpers import submit_video_fixture

    submit_video_fixture(project)
    qa_path = revision / "reviews/video-qa.json"
    qa = json.loads(qa_path.read_text(encoding="utf-8"))
    assert abs(qa["composition_duration_ms"] - qa["audio_duration_ms"]) <= 1
    timing = json.loads((revision / "renders/scene-timing.json").read_text(encoding="utf-8"))
    speech_end = max(item["speech_end_ms"] or 0 for item in timing["audio_alignment"])
    assert qa["trailing_visual_ms"] == qa["composition_duration_ms"] - speech_end
    assert 300 <= qa["trailing_visual_ms"] <= 334
    qa["trailing_visual_ms"] = 0
    qa_path.write_text(json.dumps(qa), encoding="utf-8")
    with pytest.raises(ValueError, match="medically_approved"):
        produce_project(project, NoSynthesis(), lambda _: pytest.fail("render called"))


def _v2_medically_approved_project(tmp_path: Path) -> Path:
    project_dir = create_v2_project_fixture(
        tmp_path, state=WorkflowState.AWAITING_MEDICAL_REVIEW
    )
    storyboard_path = (
        project_dir / "revisions" / "001" / "storyboard" / "storyboard.yaml"
    )
    storyboard = read_yaml(storyboard_path)
    write_yaml_atomic(storyboard_path, storyboard)
    approve_gate(
        project_dir,
        GateKind.MEDICAL,
        reviewer="BS Nguyễn Văn An",
        now=V2_REVIEWED_AT,
    )
    return project_dir


def _active_run(project_dir: Path) -> Path:
    input_hash = read_yaml(project_dir / "project.yaml")["artifact_hashes"][
        "production"
    ]
    return project_dir / "renders" / input_hash


def _write_existing_production_run(project_dir: Path) -> Path:
    old_hash = "previous-run"
    project = read_yaml(project_dir / "project.yaml")
    project["artifact_hashes"]["production"] = old_hash
    write_yaml_atomic(project_dir / "project.yaml", project)
    run_dir = project_dir / "renders" / old_hash
    artifacts = {
        run_dir / "audio" / "narration.wav": b"old-audio",
        run_dir / "render-input.json": b'{"old":"input"}',
        run_dir / "manifest.json": b'{"old":"manifest"}',
        run_dir / "video.mp4": b"old-video",
    }
    for path, contents in artifacts.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(contents)
    return run_dir


def test_production_carries_alignment_and_reuses_it_on_retry(tmp_path, monkeypatch):
    from healthvideo.audio.align import map_words
    from healthvideo.tts.audio_checks import inspect_wav
    from healthvideo.workflows import produce

    project = create_v2_project_fixture(tmp_path, state=WorkflowState.AWAITING_MEDICAL_REVIEW)
    revision = project / 'revisions/001'
    # This fixture's repeated narration starts with Synthetic. Its text entrance
    # uses a different keyword so the independent front-loading QA does not fire.
    board_path = revision/'storyboard/storyboard.yaml'
    board = read_yaml(board_path)
    for scene in board['scenes']:
        if scene.get('on_screen_text'):
            scene['on_screen_text'] = 'Overview'
    write_yaml_atomic(board_path, board)
    approve_gate(project, GateKind.MEDICAL, reviewer='doctor', now=V2_REVIEWED_AT)
    calls = []

    def fake_align(line_wavs, scripts, *, out_dir):
        calls.append('align')
        result = {}
        out_dir.mkdir(parents=True)
        for line, text in scripts.items():
            tokens = text.split()
            seconds = inspect_wav(line_wavs[line]).duration_ms / 1000
            raw = [{'word': token, 'start': seconds*i/len(tokens),
                    'end': seconds*(i+1)/len(tokens), 'prob': .9} for i, token in enumerate(tokens)]
            result[line] = map_words(text, raw, duration=seconds)
            (out_dir/f'{line}.json').write_text(json.dumps(result[line]), encoding='utf-8')
        return result

    monkeypatch.setattr(produce, 'align_lines', fake_align)

    def runner(argv):
        _write_synthetic_output(argv)
        return 0

    output = produce_project(project, SilentTTS(), runner)
    rendered = read_yaml(revision/'renders/render-input.json')
    assert any(scene.get('words') for scene in rendered['scenes'])
    qa = read_yaml(revision/'reviews/pronunciation-qa.json')
    assert qa['status'] == 'aligned' and not qa['flags']
    assert all(line['match_ratio'] == 1 for line in qa['lines'])
    assert produce_project(project, SilentTTS(), lambda _: pytest.fail('render on cache hit')) == output
    assert calls == ['align']
    (revision/'reviews/pronunciation-qa.json').unlink()
    produce_project(project, SilentTTS(), lambda _: pytest.fail('render on cache hit'))
    assert read_yaml(revision/'reviews/pronunciation-qa.json') == qa
    from tests.helpers import submit_video_fixture

    submit_video_fixture(project)
    path = next((revision/'renders/audio/alignment').glob('*.json'))
    path.write_text('[]', encoding='utf-8')
    with pytest.raises(ValueError, match='medically_approved'):
        produce_project(project, SilentTTS(), runner)


def test_produce_gpu_steps_hold_gpu_mutex_and_collect_memory(tmp_path, monkeypatch):
    """Every heavy GPU stage (FLUX, Whisper QA, ACE-Step, Remotion) holds gpu_mutex & triggers gc.collect."""
    import gc
    from contextlib import contextmanager

    from PIL import Image

    from healthvideo.visuals import flux
    from healthvideo.workflows import produce
    from healthvideo.workflows import runner as runner_mod
    from tests.test_flux import illustration_record

    project = create_v2_project_fixture(tmp_path, state=WorkflowState.AWAITING_MEDICAL_REVIEW)
    revision = project / "revisions/001"
    manifest = read_yaml(revision / "assets/asset-manifest.yaml")
    manifest["assets"].append(illustration_record())
    write_yaml_atomic(revision / "assets/asset-manifest.yaml", manifest)
    board = read_yaml(revision / "storyboard/storyboard.yaml")
    board["scenes"][0]["visual_assets"] = [{"path": "assets/illustrations/park.png", "role": "whiteboard"}]
    write_yaml_atomic(revision / "storyboard/storyboard.yaml", board)
    approve_gate(project, GateKind.MEDICAL, reviewer="doctor", now=V2_REVIEWED_AT)

    mutex_depth = 0
    mutex_entries = 0
    step_depths: dict[str, int] = {}
    gc_calls = 0

    real_gpu_mutex = runner_mod.gpu_mutex

    @contextmanager
    def tracked_gpu_mutex(root):
        nonlocal mutex_depth, mutex_entries
        mutex_entries += 1
        mutex_depth += 1
        try:
            with real_gpu_mutex(root):
                yield
        finally:
            mutex_depth -= 1

    monkeypatch.setattr(runner_mod, "gpu_mutex", tracked_gpu_mutex)

    real_collect = gc.collect

    def tracked_collect(*args, **kwargs):
        nonlocal gc_calls
        gc_calls += 1
        return real_collect(*args, **kwargs)

    monkeypatch.setattr(produce.gc, "collect", tracked_collect)

    def fake_flux(prompt, *, out, width, height, seed):
        step_depths["flux"] = mutex_depth
        out.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (width, height), "green").save(out)
        return out

    def fake_align(line_wavs, scripts, *, out_dir):
        step_depths["qa"] = mutex_depth
        out_dir.mkdir(parents=True, exist_ok=True)
        return {line: [] for line in scripts}

    def fake_music(mood, *, seconds, seed, out):
        step_depths["music"] = mutex_depth
        import wave

        out.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(out), "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(24000)
            wav.writeframes(b"\x00\x00" * 2400)

    def fake_sheet(root, *, final=False):
        return None

    def fake_runner(argv):
        step_depths["render"] = mutex_depth
        _write_synthetic_output(argv)
        return 0

    monkeypatch.setattr(produce, "select_provider", lambda: flux)
    monkeypatch.setattr(produce, "generate_illustration", fake_flux, raising=False)
    monkeypatch.setattr(produce, "align_lines", fake_align)
    monkeypatch.setattr(produce, "generate_music", fake_music)
    monkeypatch.setattr(produce, "prepare_contact_sheet", fake_sheet)

    # Entering from an outer gpu_mutex on the same thread must remain reentrant and deadlock-free.
    with real_gpu_mutex(tmp_path):
        produce_project(project, SilentTTS(), fake_runner, music=True)

    assert mutex_entries == 4
    assert mutex_depth == 0
    assert step_depths == {"flux": 1, "qa": 1, "music": 1, "render": 1}
    assert gc_calls >= 5


def test_transient_failures_propagate_as_retryable_exceptions(tmp_path, monkeypatch):
    """Provider and contact-sheet incidents keep their classes through production."""
    from healthvideo.workflows import incidents, produce
    from healthvideo.workflows.production_retry import _is_transient_production_error

    project = _v2_medically_approved_project(tmp_path)

    class FailingVibiTTS(SilentTTS):
        def synthesize(self, request, output):
            raise incidents.RuntimeIncidentError(incidents.Incident(
                "", "produce", "tts.vibi.connection", incidents.Target(file="profiles/voice.yaml"),
                "", "transient", "vibi connection failed: upstream 503",
            ))

    with pytest.raises(RuntimeError, match="vibi connection failed") as exc_info:
        produce_project(project, FailingVibiTTS(), lambda _: 0, music=False)
    assert not isinstance(exc_info.value, ValueError)
    assert _is_transient_production_error(exc_info.value)

    # The contact-sheet runner passes through a structured process failure.
    cand_file = project / "revisions/001/reviews/visual/candidates.yaml"
    cand_file.parent.mkdir(parents=True, exist_ok=True)
    write_yaml_atomic(cand_file, {"assets": []})
    def fail_sheet(*args, **kwargs):
        raise incidents.RuntimeIncidentError(incidents.Incident(
            "", "produce", "visual_review.contact_sheet_failed", incidents.Target(file="renders/contact-sheet.png"),
            "", "transient", "Cannot allocate memory",
        ))

    monkeypatch.setattr(produce, "prepare_contact_sheet", fail_sheet)
    with pytest.raises(RuntimeError, match="Cannot allocate memory") as oom_info:
        produce_project(project, SilentTTS(), lambda argv: (_write_synthetic_output(argv), 0)[1], music=False)
    assert not isinstance(oom_info.value, ValueError)
    assert _is_transient_production_error(oom_info.value)


def test_remotion_bundle_outside_staging_dir_and_cleaned_on_error(tmp_path, monkeypatch):
    from healthvideo.workflows import produce

    project = _v2_medically_approved_project(tmp_path)
    seen: list[tuple[Path, Path]] = []

    def failing_bundle(public_dir: Path, out_dir: Path, **kwargs):
        seen.append((public_dir, out_dir))
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "partial.txt").write_text("leftover", encoding="utf-8")
        raise RuntimeError("simulated bundle timeout")

    monkeypatch.setenv("PYH_REMOTION_PREBUNDLE", "1")
    monkeypatch.setattr(produce.remotion_module, "create_bundle", failing_bundle)

    with pytest.raises(RuntimeError, match="simulated bundle timeout"):
        produce_project(project, SilentTTS(), lambda _: 0, music=False)

    assert len(seen) == 1
    public_dir, out_dir = seen[0]
    assert not out_dir.is_relative_to(public_dir)
    assert out_dir.parent == public_dir.parent
    assert not out_dir.exists()


def test_real_props_validated_before_remotion(tmp_path: Path, monkeypatch) -> None:
    from healthvideo.workflows import draft as draft_workflow
    from healthvideo.workflows import (
        factory,
        incidents,
        production_retry,
        repair_service,
    )
    from healthvideo.workflows.incidents import IncidentError
    from tests.helpers import write_block_fixture

    if not (Path(__file__).resolve().parents[2] / "video" / "node_modules" / "zod").exists():
        pytest.skip("video/node_modules missing")

    project = _r5_project(tmp_path / "projects", monkeypatch=monkeypatch)
    revision = project / "revisions/001"
    board_data = read_yaml(revision / "storyboard/storyboard.yaml")
    board_data["scenes"][0]["shots"][0] = {
        "id": "SH0",
        "kind": "credit",
        "tier": None,
        "component": "CreditCard",
        "asset_paths": [],
        "question_ids": ["Q1"],
        "start": {"kind": "scene_start"},
        "end": {"kind": "scene_end"},
        "actions": [],
        "text_windows": [],
    }
    write_yaml_atomic(revision / "storyboard/storyboard.yaml", board_data)
    # Simulate a legacy medical approval created before the TS precheck existed.
    with monkeypatch.context() as m:
        m.setattr(draft_workflow, "validate_estimated_layout", lambda *a, **kw: None)
        approve_gate(project, GateKind.MEDICAL, reviewer="doctor", now=V2_REVIEWED_AT)
    _r5_alignment(monkeypatch)
    monkeypatch.setattr(produce_workflow, "validate_rendered_r5_quality", lambda *a, **kw: [])

    with pytest.raises(IncidentError) as exc_info:
        produce_project(
            project,
            SilentTTS(),
            lambda _: pytest.fail("Remotion must not be invoked when real props fail validation"),
            music=False,
        )
    inc = exc_info.value.incident
    assert inc.klass == "content_quality"
    assert inc.code == "needs_asset.credit_card"
    assert inc.target.scene == "S01"
    assert inc.target.shot == "SH0"
    for _ in range(3):
        production_retry.record_failure(tmp_path, project, WorkflowState.MEDICALLY_APPROVED, exc_info.value)
    assert not incidents.open_tickets(tmp_path)
    logs = tmp_path / "topics/logs" / project.name
    write_block_fixture(logs / "blocked.txt", str(exc_info.value))
    monkeypatch.setattr(repair_service, "_active", lambda *_: False)
    monkeypatch.setattr(factory, "wake_background", lambda *_: None)
    assert repair_service.repair_once(
        tmp_path, project.name, invoke=lambda *a, **kw: pytest.fail("must not call diagnose"),
    ) == "retry_requested"
    guidance = read_yaml(logs / "leader-guidance.yaml")
    assert guidance["scenes"] == ["S01"]
    assert guidance["step"] == "revise_product"
    assert "CreditCard" in guidance["brief"]


def test_realtime_r5_failure_routes_deterministic_data_with_scene_and_shot(
    tmp_path: Path, monkeypatch
) -> None:
    from healthvideo.render import timing
    from healthvideo.workflows.incidents import IncidentError, decide
    from tests.helpers import write_critic_review_fixture

    if not (Path(__file__).resolve().parents[2] / "video" / "node_modules" / "zod").exists():
        pytest.skip("video/node_modules missing")

    project = _r5_project(tmp_path, monkeypatch=monkeypatch)
    revision = project / "revisions/001"
    script_data = read_yaml(revision / "script/script.yaml")
    line_ids = [line["id"] for line in script_data["lines"]]
    first_line_id = line_ids[0]
    narration = "AlphaOne BetaTwo GammaThree DeltaFour"
    script_data["lines"][0]["text"] = narration
    write_yaml_atomic(revision / "script/script.yaml", script_data)

    board_data = read_yaml(revision / "storyboard/storyboard.yaml")
    board_data["r5_contract"]["questions"][0]["text"] = "AlphaOne"
    board_data["r5_contract"]["questions"][1]["text"] = "AlphaOne"
    board_data["scenes"][0]["narration"] = narration
    board_data["scenes"][0]["shots"][0] = {
        "id": "SH_MECH",
        "kind": "mechanism",
        "tier": "Tế bào",
        "component": "ScaleChain",
        "asset_paths": [],
        "question_ids": ["Q1"],
        "start": {"kind": "scene_start"},
        "end": {"kind": "scene_end"},
        "actions": [
            {
                "actor": "cell",
                "compartment": "liver",
                "change": "swells",
                "outcome": "stress",
                "start": {"kind": "scene_start"},
                "end": {"kind": "phrase", "line_id": first_line_id, "phrase": "GammaThree"},
            },
            {
                "actor": "cell",
                "compartment": "membrane",
                "change": "leaks",
                "outcome": "release",
                "start": {"kind": "phrase", "line_id": first_line_id, "phrase": "GammaThree"},
                "end": {"kind": "scene_end"},
            },
        ],
        "text_windows": [],
    }
    write_yaml_atomic(revision / "storyboard/storyboard.yaml", board_data)
    write_critic_review_fixture(project, product=False)
    with monkeypatch.context() as m:
        m.setattr(
            timing,
            "estimate_line_ms",
            lambda *a, **kw: {lid: (9000 if lid == first_line_id else 3000) for lid in line_ids},
        )
        approve_gate(project, GateKind.MEDICAL, reviewer="doctor", now=V2_REVIEWED_AT)
    _r5_alignment(monkeypatch)

    class LongActionTTS(SilentTTS):
        def synthesize(self, request, output):
            result = super().synthesize(request, output)
            if "AlphaOne" not in request.text:
                return result
            with wave.open(str(output), "rb") as stream:
                params = stream.getparams()
                frames = stream.readframes(stream.getnframes())
            target_frames = round(14.0 * params.framerate)
            padded = (frames * ((target_frames // max(1, len(frames) // (params.sampwidth * params.nchannels))) + 2))[
                : target_frames * params.sampwidth * params.nchannels
            ]
            with wave.open(str(output), "wb") as stream:
                stream.setparams(params)
                stream.writeframes(padded)
            return result

    # 3D.55: real-time D2/visual-gap presentation findings no longer block Remotion;
    # they proceed to render and surface as presentation warnings at the video gate.
    remotion_calls: list[list[str]] = []

    def stop_at_remotion(argv: list[str]) -> int:
        remotion_calls.append(argv)
        raise RuntimeError("reached_remotion")

    with pytest.raises(RuntimeError, match="reached_remotion"):
        produce_project(project, LongActionTTS(), stop_at_remotion, music=False)
    assert len(remotion_calls) == 1

    # Non-warning real-time R5 blockers (e.g. shot outside composition) still abort before Remotion
    # and route to storyboard_director as deterministic_data with exact scene and shot.
    from healthvideo.workflows import gate_review as gate_review_mod
    from healthvideo.workflows import incidents

    def raise_non_warning_blocker(_report):
        raise IncidentError(
            incidents.Incident(
                revision="001",
                station="produce",
                code="r5.presentation",
                target=incidents.Target(file="storyboard/storyboard.yaml", scene="S01", shot="SH_MECH"),
                input_hash="",
                klass="deterministic_data",
                message="R5 quality failed:\nScene S01 shot SH_MECH: shot outside composition",
                details={"findings": [{
                    "scenes": ["S01"], "shot": "SH_MECH", "rule": "r5.shot_outside_composition",
                    "message": "shot outside composition",
                }]},
            )
        )

    monkeypatch.setattr(produce_workflow, "validate_rendered_r5_quality", raise_non_warning_blocker)
    monkeypatch.setattr(gate_review_mod, "validate_rendered_r5_quality", raise_non_warning_blocker)
    with pytest.raises(IncidentError) as exc_info:
        produce_project(
            project,
            LongActionTTS(),
            lambda _: pytest.fail("Remotion must not run on non-warning R5 blocker"),
            music=False,
        )
    inc = exc_info.value.incident
    assert inc.klass == "deterministic_data"
    assert inc.target.file == "storyboard/storyboard.yaml"
    assert inc.target.scene == "S01"
    assert inc.target.shot == "SH_MECH"

    decision = decide(tmp_path / "topics-root", project.name, inc, role="editor")
    assert decision.action == "route_to_owner"
    assert decision.owner_role == "storyboard_director"


def test_motion_qa_excludes_clip_only_scenes_from_long_cut(tmp_path, monkeypatch):
    import json

    from healthvideo.render import motion_report
    from healthvideo.workflows.produce import _record_motion_qa

    main_scene = {"scene_id": "S01", "start_frame": 0, "duration_frames": 240}
    clip_scene = {"scene_id": "S44", "start_frame": 0, "duration_frames": 96}
    (tmp_path / "scene-timing.json").write_text(
        json.dumps({"fps": 30, "scenes": [main_scene, clip_scene]}), encoding="utf8"
    )
    qa = tmp_path / "video-qa.json"
    qa.write_text("{}", encoding="utf8")

    def measure(_video, timing, visuals):
        assert timing == {"fps": 30, "scenes": [main_scene]}
        return motion_report.build_motion_report([0.0], timing, visuals, video_sha256="fixture")

    monkeypatch.setattr(motion_report, "measure_video", measure)
    _record_motion_qa(tmp_path, {"S01": "whiteboard"})
    assert json.loads(qa.read_text(encoding="utf8"))["motion"] == {
        "passed": True, "max_static_s": 0.5, "violation_count": 0,
    }
    assert (tmp_path / "motion-report.json").is_file()


def _seed_real_shape_visual_review_project(tmp_path: Path, monkeypatch):
    """Build a medically approved v2 project matching real multi-asset/multi-sheet visual_review."""
    from PIL import Image

    from healthvideo.domain.asset_manifest import AssetManifest
    from healthvideo.domain.storyboard import Storyboard
    from healthvideo.render.input import with_shot_illustrations
    from healthvideo.visuals import flux
    from healthvideo.workflows import produce as produce_mod
    from healthvideo.workflows import visual_review
    from tests.helpers import write_critic_review_fixture
    from tests.test_flux import illustration_record

    root = tmp_path
    projects_dir = root / "projects"
    project = create_v2_project_fixture(projects_dir, state=WorkflowState.AWAITING_MEDICAL_REVIEW)
    project_meta = read_yaml(project / "project.yaml")
    project_meta["slug"] = project.name
    write_yaml_atomic(project / "project.yaml", project_meta)
    revision = project / "revisions/001"

    board_data = read_yaml(revision / "storyboard/storyboard.yaml")
    board_data["scenes"][0]["visual_assets"] = [
        {"path": "assets/illustrations/rice-bowl-table.png", "role": "whiteboard"}
    ]
    board_data["scenes"][4]["visual_assets"] = [
        {"path": "assets/illustrations/balanced-meal-desk.png", "role": "whiteboard"}
    ]
    write_yaml_atomic(revision / "storyboard/storyboard.yaml", board_data)

    manifest_data = read_yaml(revision / "assets/asset-manifest.yaml")
    manifest_data["assets"].extend(
        [
            {
                **illustration_record(),
                "path": "assets/illustrations/rice-bowl-table.png",
                "prompt": "Clean ceramic bowl of brown rice beside sesame salt, no hands in frame.",
                "seed": 42011,
            },
            {
                **illustration_record(),
                "path": "assets/illustrations/balanced-meal-desk.png",
                "prompt": "Top-down flat desk with balanced meal plate and blank notebook, no hands.",
                "seed": 42021,
            },
        ]
    )
    write_yaml_atomic(revision / "assets/asset-manifest.yaml", manifest_data)

    write_critic_review_fixture(project, product=False)
    approve_gate(project, GateKind.MEDICAL, reviewer="doctor", now=V2_REVIEWED_AT)

    manifest = AssetManifest.model_validate(read_yaml(revision / "assets/asset-manifest.yaml"))
    board = with_shot_illustrations(
        Storyboard.model_validate(
            read_yaml(revision / "storyboard/storyboard.yaml"),
            context={"allow_legacy_render_parity": True},
        ),
        manifest,
    )

    def _fake_generate(prompt, *, out, width, height, seed):
        out.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (width, height), (seed % 250, 20, 40)).save(out)
        return out

    monkeypatch.setattr(produce_mod, "select_provider", lambda: flux)
    visual_review.ensure_candidates(revision, board, manifest, provider=flux, generate=_fake_generate)

    index_path = revision / visual_review.CANDIDATES
    index = read_yaml(index_path)
    sheets = []
    for num in (1, 2, 3):
        rel = f"reviews/visual/contact-sheet-{num:03d}.jpg"
        sheet_path = revision / rel
        sheet_path.parent.mkdir(parents=True, exist_ok=True)
        sheet_path.write_bytes(f"synthetic-contact-sheet-{num}".encode("ascii"))
        sheets.append({"path": rel, "sha256": sha256_file(sheet_path)})
    index["review_count"] = 4
    index["contact_sheet"] = dict(sheets[0])
    index["contact_sheets"] = sheets
    write_yaml_atomic(index_path, index)
    return root, project, revision, index


def test_produce_visual_review_early_blocking_safety_asks_doctor_before_gpu(tmp_path, monkeypatch):
    from healthvideo.workflows import (
        audit,
        decision,
        doctor_questions,
        incidents,
        production_retry,
        visual_review,
    )
    from healthvideo.workflows import produce as produce_mod

    root, project, revision, index = _seed_real_shape_visual_review_project(tmp_path, monkeypatch)
    index_path = revision / visual_review.CANDIDATES
    partial_candidates = [index["assets"][0]["candidates"][0]["path"]]
    sheet_paths = [sheet["path"] for sheet in index["contact_sheets"]]

    report_path = revision / visual_review.REPORT
    write_yaml_atomic(
        report_path,
        {
            "candidate_index_sha256": sha256_file(index_path),
            "blocking_safety": True,
            "blocking_reason": (
                "Contact sheet 001 hiển thị sơ đồ nối cơ xương, máu và khối u bằng mũi tên; "
                "hình có thể gợi khối u hút cơ, trái với lời đọc ở S05."
            ),
            "inspected_images": [*partial_candidates, *sheet_paths],
            "scenes": [],
            "review_status": "incomplete_blocked",
            "review_note": (
                "Dừng do nguy cơ an toàn y khoa ở hình cơ chế. Các ứng viên còn lại chưa được "
                "xem đầy đủ và chưa có quyết định chọn."
            ),
        },
    )

    monkeypatch.setattr(
        produce_mod,
        "ensure_candidates",
        lambda *args, **kwargs: pytest.fail("ensure_candidates must not run on blocking_safety stop"),
    )
    monkeypatch.setattr(
        produce_mod,
        "_gpu_mutex",
        lambda *args, **kwargs: pytest.fail("GPU mutex must not be acquired on blocking_safety stop"),
    )

    with pytest.raises(incidents.ValidationIncidentError, match="blocking_safety") as exc_info:
        produce_project(
            project,
            SilentTTS(),
            lambda _: pytest.fail("Remotion must not run on blocking_safety stop"),
            music=False,
        )

    exc = exc_info.value
    assert isinstance(exc, ValueError)
    inc = exc.incident
    assert inc.klass == "doctor_decision"
    assert inc.code == "medical_content"
    assert inc.target == incidents.Target(file=visual_review.REPORT)
    assert inc.input_hash == sha256_file(report_path)
    assert inc.details is not None
    assert inc.details["blocking_safety"] is True
    assert inc.details["scenes"] == ["S05"]

    question = doctor_questions.open_question(root, project.name)
    assert question is not None
    assert question["kind"] == "medical_content"
    assert question["status"] == "open"
    assert question["incident_key"] == inc.key()
    assert {opt["action"] for opt in question["options"]} == {"revise_script", "reassess_evidence"}

    production_retry.record_failure(root, project, WorkflowState.MEDICALLY_APPROVED, exc)
    assert incidents.open_tickets(root) == []
    assert decision.next_action(root, project.name).kind == "ask_doctor"
    report = audit.audit_root(root)
    assert not [
        v
        for v in report.violations
        if v.code in {audit.CODE_INVALID_DOCTOR_DECISION, audit.CODE_QUESTION_OPTIONS}
    ]


def test_produce_visual_review_scene_blocking_safety_escalates_to_doctor(tmp_path, monkeypatch):
    from healthvideo.workflows import (
        doctor_questions,
        incidents,
        production_retry,
        visual_review,
    )

    root, project, revision, index = _seed_real_shape_visual_review_project(tmp_path, monkeypatch)
    index_path = revision / visual_review.CANDIDATES
    all_candidates = [c["path"] for asset in index["assets"] for c in asset["candidates"]]
    sheet_paths = [sheet["path"] for sheet in index["contact_sheets"]]
    report_path = revision / visual_review.REPORT
    write_yaml_atomic(
        report_path,
        {
            "candidate_index_sha256": sha256_file(index_path),
            "inspected_images": [*all_candidates, *sheet_paths],
            "scenes": [
                {
                    "scene": "S01",
                    "decision": "reject",
                    "selected": None,
                    "blocking_safety": True,
                    "reason": "Hình gợi hiểu nhầm gạo lứt thay thế điều trị chuẩn.",
                    "layout_issues": [],
                    "new_prompt": "Simple ceramic bowl of rice on table, no medical claims, no text.",
                },
                {
                    "scene": "S05",
                    "decision": "select",
                    "selected": index["assets"][1]["candidates"][0]["path"],
                    "reason": "Đĩa thức ăn đủ đạm rõ ràng.",
                    "layout_issues": [],
                },
            ],
        },
    )

    with pytest.raises(incidents.ValidationIncidentError, match="blocking_safety") as exc_info:
        produce_project(project, SilentTTS(), lambda _: 0, music=False)

    inc = exc_info.value.incident
    assert inc.klass == "doctor_decision"
    assert inc.code == "medical_content"
    assert inc.details["scenes"] == ["S01"]
    question = doctor_questions.open_question(root, project.name)
    assert question is not None and question["kind"] == "medical_content"
    production_retry.record_failure(root, project, WorkflowState.MEDICALLY_APPROVED, exc_info.value)
    assert incidents.open_tickets(root) == []


@pytest.mark.parametrize("claim_safety_with_empty_inspected", [False, True])
def test_produce_visual_review_incomplete_inspection_without_safety_is_deterministic_data(
    tmp_path, monkeypatch, claim_safety_with_empty_inspected
):
    from healthvideo.workflows import (
        doctor_questions,
        incidents,
        production_retry,
        visual_review,
    )
    from healthvideo.workflows import produce as produce_mod

    root, project, revision, index = _seed_real_shape_visual_review_project(tmp_path, monkeypatch)
    index_path = revision / visual_review.CANDIDATES
    report_path = revision / visual_review.REPORT
    inspected = [] if claim_safety_with_empty_inspected else [index["assets"][0]["candidates"][0]["path"]]
    payload = {
        "candidate_index_sha256": sha256_file(index_path),
        "inspected_images": inspected,
        "scenes": [],
    }
    if claim_safety_with_empty_inspected:
        payload["blocking_safety"] = True
        payload["blocking_reason"] = "Chưa mở ảnh nào."
    write_yaml_atomic(report_path, payload)

    monkeypatch.setattr(
        produce_mod,
        "_gpu_mutex",
        lambda *args, **kwargs: pytest.fail("GPU mutex must not run when inspected_images is incomplete"),
    )

    with pytest.raises(
        incidents.ValidationIncidentError,
        match="Agent must inspect all candidates and the rendered contact sheet",
    ) as exc_info:
        produce_project(project, SilentTTS(), lambda _: 0, music=False)

    inc = exc_info.value.incident
    assert inc.klass == "deterministic_data"
    assert inc.code == "visual_review.invalid_report"
    assert inc.target == incidents.Target(file=visual_review.REPORT)
    assert inc.details is not None and inc.details["missing_count"] > 0
    assert doctor_questions.open_question(root, project.name) is None
    production_retry.record_failure(root, project, WorkflowState.MEDICALLY_APPROVED, exc_info.value)
    assert incidents.open_tickets(root) == []


def test_produce_visual_review_consume_report_errors_classified_as_deterministic_data(
    tmp_path, monkeypatch
):
    from healthvideo.workflows import incidents, production_retry, visual_review

    root, project, revision, index = _seed_real_shape_visual_review_project(tmp_path, monkeypatch)
    index_path = revision / visual_review.CANDIDATES
    all_candidates = [c["path"] for asset in index["assets"] for c in asset["candidates"]]
    sheet_paths = [sheet["path"] for sheet in index["contact_sheets"]]
    report_path = revision / visual_review.REPORT
    write_yaml_atomic(
        report_path,
        {
            "candidate_index_sha256": sha256_file(index_path),
            "inspected_images": [*all_candidates, *sheet_paths],
            "scenes": [
                {
                    "scene": "S01",
                    "decision": "select",
                    "selected": index["assets"][0]["candidates"][0]["path"],
                    "reason": "Chọn dù lỗi bàn tay để kiểm tra phân loại.",
                    "layout_issues": [],
                    "style_issues": ["style_hands: bàn tay 6 ngón"],
                },
                {
                    "scene": "S05",
                    "decision": "select",
                    "selected": index["assets"][1]["candidates"][0]["path"],
                    "reason": "Đĩa thức ăn hợp lệ.",
                    "layout_issues": [],
                },
            ],
        },
    )

    with pytest.raises(incidents.ValidationIncidentError, match="style_hands") as exc_info:
        produce_project(project, SilentTTS(), lambda _: 0, music=False)

    inc = exc_info.value.incident
    assert inc.klass == "deterministic_data"
    assert inc.code == "visual_review.invalid_report"
    assert inc.target == incidents.Target(file=visual_review.REPORT)
    production_retry.record_failure(root, project, WorkflowState.MEDICALLY_APPROVED, exc_info.value)
    assert incidents.open_tickets(root) == []


def test_produce_visual_review_candidate_tampering_not_misclassified_as_report_error(
    tmp_path, monkeypatch
):
    from healthvideo.workflows import incidents, visual_review

    _root, project, revision, index = _seed_real_shape_visual_review_project(tmp_path, monkeypatch)
    index_path = revision / visual_review.CANDIDATES
    all_candidates = [c["path"] for asset in index["assets"] for c in asset["candidates"]]
    sheet_paths = [sheet["path"] for sheet in index["contact_sheets"]]
    write_yaml_atomic(
        revision / visual_review.REPORT,
        {
            "candidate_index_sha256": sha256_file(index_path),
            "inspected_images": [*all_candidates, *sheet_paths],
            "scenes": [
                {
                    "scene": "S01",
                    "decision": "select",
                    "selected": index["assets"][0]["candidates"][0]["path"],
                    "reason": "Khớp lời đọc.",
                    "layout_issues": [],
                },
                {
                    "scene": "S05",
                    "decision": "select",
                    "selected": index["assets"][1]["candidates"][0]["path"],
                    "reason": "Khớp lời đọc.",
                    "layout_issues": [],
                },
            ],
        },
    )
    tampered = revision / index["assets"][0]["candidates"][0]["path"]
    tampered.write_bytes(b"corrupted-png-bytes")

    with pytest.raises(ValueError, match="Visual review candidate changed") as exc_info:
        produce_project(project, SilentTTS(), lambda _: 0, music=False)

    assert not isinstance(exc_info.value, incidents.IncidentError)
