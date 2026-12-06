import json
from pathlib import Path
from subprocess import CompletedProcess

import pytest

from healthvideo.domain.gate_review import GateKind
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.domain.script import Script
from healthvideo.domain.storyboard import Scene, Storyboard
from healthvideo.render import timing
from healthvideo.render.timing import retime_storyboard
from healthvideo.storage.files import read_yaml, sha256_file, write_yaml_atomic
from healthvideo.tts.silent import WORDS_PER_SECOND, SilentTTS
from healthvideo.workflows import incidents, produce
from healthvideo.workflows.draft import submit_medical_review
from healthvideo.workflows.gate_review import approve_gate
from tests.helpers import align_fixture_script, reviewed_r5_lexicon_fixture
from tests.workflows.test_produce import (
    V2_REVIEWED_AT,
    _r5_alignment,
    _r5_project,
    _write_synthetic_output,
)

FIXTURE_PATH = Path(__file__).resolve().parents[1] / "fixtures/3d27_item2/anatomy_scene.yaml"
BUNDLE_FILES = ("clip.mp4", "projected_anchors.json", "qa.json")


def _load_fixture():
    data = read_yaml(FIXTURE_PATH)
    scene = Scene.model_validate(data["scene"])
    return data, scene


def _expected_cache_dir(cache_root: Path, data: dict, scene: Scene) -> tuple[Path, tuple[int, ...]]:
    starts = (0, data["timing"]["second_line_frame"])
    key = produce._anatomy3d_key(
        scene,
        starts,
        spoken_text=data["script_line"]["text"],
        audio_ms=data["timing"]["audio_ms"],
        identity=data["identity"],
    )
    return cache_root / key, starts


def _write_valid_bundle(bundle: Path, scene: Scene, *, qa_passed: bool = True, write_hashes: bool = True) -> None:
    bundle.mkdir(parents=True, exist_ok=True)
    frames = list(range(1, scene.duration_frames + 1))
    (bundle / "clip.mp4").write_bytes(b"cached-mp4")
    (bundle / "qa.json").write_text(
        json.dumps({"passed": qa_passed, "rendered_frames": frames, "sources_used": ["hubmap"]}),
        encoding="utf-8",
    )
    anchors = [label.anchor for label in scene.anatomy3d.labels]
    (bundle / "projected_anchors.json").write_text(
        json.dumps({
            "fps": 30,
            "width": 1920,
            "height": 1080,
            "frames": {str(frame): {anchor: [960, 540] for anchor in anchors} for frame in frames},
        }),
        encoding="utf-8",
    )
    if write_hashes:
        (bundle / "hashes.json").write_text(
            json.dumps({name: sha256_file(bundle / name) for name in BUNDLE_FILES}),
            encoding="utf-8",
        )


@pytest.fixture
def mock_anatomy_tools(monkeypatch):
    jobs: list[dict] = []
    original_run = produce.subprocess.run
    original_which = produce.shutil.which

    def run(argv, *args, **kwargs):
        if argv[0] not in {"blender", "ffmpeg"}:
            return original_run(argv, *args, **kwargs)
        if argv[0] == "blender":
            request = json.loads(Path(argv[-1]).read_text(encoding="utf-8"))
            jobs.append(request)
            out = Path(request["out_dir"])
            out.mkdir(exist_ok=True)
            frames = list(range(1, request["frames"] + 1))
            for frame in frames:
                (out / f"{frame:04d}.png").write_bytes(b"png")
            (out / "qa.json").write_text(
                json.dumps({"passed": True, "rendered_frames": frames, "sources_used": ["hubmap"]}),
                encoding="utf-8",
            )
            (out / "projected_anchors.json").write_text(
                json.dumps({
                    "fps": 30,
                    "width": 1920,
                    "height": 1080,
                    "frames": {
                        str(frame): {anchor: [960, 540] for anchor in request["params"]["anchors"]}
                        for frame in frames
                    },
                }),
                encoding="utf-8",
            )
        else:
            Path(argv[-1]).write_bytes(b"rebuilt-mp4")
        return CompletedProcess(argv, 0)

    monkeypatch.setattr(produce.subprocess, "run", run)
    monkeypatch.setattr(
        produce.shutil,
        "which",
        lambda name: name if name in {"blender", "ffmpeg"} else original_which(name),
    )
    return jobs


def _render_fixture(tmp_path: Path, data: dict, scene: Scene, *, reuse_public: bool = False):
    return produce._render_anatomy_scene(
        scene,
        (0, data["timing"]["second_line_frame"]),
        spoken_text=data["script_line"]["text"],
        audio_ms=data["timing"]["audio_ms"],
        revision=tmp_path / "revision",
        public_dir=tmp_path / "public",
        cache_dir=tmp_path / "cache",
        blender=Path("blender"),
        identity=data["identity"],
        reuse_public=reuse_public,
    )


def test_missing_cache_dir_auto_rebuilds_and_succeeds(tmp_path, mock_anatomy_tools):
    data, scene = _load_fixture()
    cached, _ = _expected_cache_dir(tmp_path / "cache", data, scene)
    assert not cached.exists()

    props = _render_fixture(tmp_path, data, scene)

    assert len(mock_anatomy_tools) == 1
    assert (tmp_path / "public" / props.clipSrc).read_bytes() == b"rebuilt-mp4"
    assert (tmp_path / "revision/render/anatomy3d/S03.mp4").read_bytes() == b"rebuilt-mp4"
    assert (cached / "hashes.json").is_file()


@pytest.mark.parametrize("mode", [
    "missing_hashes",
    "missing_clip",
    "missing_qa",
    "empty_clip",
    "cache_is_file",
    "stale_superseded",
])
def test_partial_or_non_dir_cache_auto_rebuilds_and_succeeds(tmp_path, mock_anatomy_tools, mode):
    data, scene = _load_fixture()
    cache_root = tmp_path / "cache"
    cached, _ = _expected_cache_dir(cache_root, data, scene)

    if mode == "cache_is_file":
        cache_root.mkdir(parents=True, exist_ok=True)
        cached.write_text("not-a-directory", encoding="utf-8")
    elif mode == "stale_superseded":
        _write_valid_bundle(cached, scene, write_hashes=False)
        for index in (1, 2):
            stale = cache_root / f".{cached.name}.superseded-{index}"
            stale.mkdir(parents=True)
            (stale / "leftover.txt").write_text("stale", encoding="utf-8")
    else:
        _write_valid_bundle(cached, scene, write_hashes=mode != "missing_hashes")
        if mode == "missing_clip":
            (cached / "clip.mp4").unlink()
        elif mode == "missing_qa":
            (cached / "qa.json").unlink()
        elif mode == "empty_clip":
            (cached / "clip.mp4").write_bytes(b"")

    props = _render_fixture(tmp_path, data, scene)

    assert len(mock_anatomy_tools) == 1
    assert (tmp_path / "public" / props.clipSrc).read_bytes() == b"rebuilt-mp4"
    assert (cached / "hashes.json").is_file()
    assert not list(cache_root.glob(f".{cached.name}.superseded-*"))


@pytest.mark.parametrize("corruption", ["invalid_json", "not_a_dict", "checksum_mismatch", "qa_failed"])
def test_corrupt_cache_auto_rebuilds_and_succeeds(tmp_path, mock_anatomy_tools, corruption):
    data, scene = _load_fixture()
    cached, _ = _expected_cache_dir(tmp_path / "cache", data, scene)
    _write_valid_bundle(cached, scene, qa_passed=corruption != "qa_failed")

    if corruption == "invalid_json":
        (cached / "hashes.json").write_text("{broken json", encoding="utf-8")
    elif corruption == "not_a_dict":
        (cached / "hashes.json").write_text("[]", encoding="utf-8")
    elif corruption == "checksum_mismatch":
        (cached / "clip.mp4").write_bytes(b"tampered-mp4")

    props = _render_fixture(tmp_path, data, scene)

    assert len(mock_anatomy_tools) == 1
    assert (tmp_path / "public" / props.clipSrc).read_bytes() == b"rebuilt-mp4"
    assert json.loads((cached / "hashes.json").read_text(encoding="utf-8"))["clip.mp4"] == sha256_file(
        cached / "clip.mp4"
    )


def test_cache_deleted_between_validation_and_copy_rebuilds_once(tmp_path, monkeypatch, mock_anatomy_tools):
    data, scene = _load_fixture()
    cached, _ = _expected_cache_dir(tmp_path / "cache", data, scene)
    _write_valid_bundle(cached, scene)

    original_validate = produce._validate_anatomy3d_cache

    def validate_then_evict(cache_path, *args, **kwargs):
        result = original_validate(cache_path, *args, **kwargs)
        assert result is not None
        (cache_path / "clip.mp4").unlink()
        return result

    monkeypatch.setattr(produce, "_validate_anatomy3d_cache", validate_then_evict)

    props = _render_fixture(tmp_path, data, scene)

    assert len(mock_anatomy_tools) == 1
    assert (tmp_path / "public" / props.clipSrc).read_bytes() == b"rebuilt-mp4"


@pytest.mark.parametrize("missing", ["clip.mp4", "qa.json", "projected_anchors.json", "empty_clip"])
def test_reuse_public_missing_or_empty_raises_classified_cache_missing(
    tmp_path, mock_anatomy_tools, missing,
):
    data, scene = _load_fixture()
    props = _render_fixture(tmp_path, data, scene)
    public_bundle = (tmp_path / "public" / props.clipSrc).parent
    assert len(mock_anatomy_tools) == 1

    if missing == "empty_clip":
        (public_bundle / "clip.mp4").write_bytes(b"")
    else:
        (public_bundle / missing).unlink()

    with pytest.raises(incidents.ValidationIncidentError) as caught:
        _render_fixture(tmp_path, data, scene, reuse_public=True)

    incident = incidents.classify_exception(caught.value, revision="001", station="produce")
    assert incident.code == "anatomy3d.cache_missing"
    assert incident.klass == "deterministic_data"
    assert incident.target.scene == "S03"
    assert len(mock_anatomy_tools) == 1


def test_produce_v2_inner_rebuilds_when_reuse_public_cache_missing(tmp_path, monkeypatch, mock_anatomy_tools):
    data, _ = _load_fixture()
    project = _r5_project(tmp_path / "projects", state=WorkflowState.DRAFT_READY)
    revision = project / "revisions/001"
    board_path = revision / "storyboard/storyboard.yaml"
    board = read_yaml(board_path)
    anatomy = dict(data["scene"])
    anatomy["id"] = "S99"
    anatomy["script_line_id"] = "L3D"
    anatomy["narration"] = "Đây là hình minh họa lá gan."
    anatomy["anatomy3d"] = {
        **data["scene"]["anatomy3d"],
        "zoom_chain": ["Gan"],
        "beats": [{"line": 1, "tier": "Gan"}],
        "labels": [{"line": 1, "text": "Gan", "anchor": "liver"}],
    }
    board["scenes"].insert(-1, anatomy)
    align_fixture_script(revision, board)
    board["r5_contract"]["blocks"][0]["line_ids"].insert(-1, "L3D")
    write_yaml_atomic(board_path, board)
    reviewed_r5_lexicon_fixture(project, monkeypatch)
    monkeypatch.setattr(
        timing,
        "estimate_line_ms",
        lambda script, _: {
            line.id: max(1000, round(len(line.text.split()) / WORDS_PER_SECOND * 1000))
            for line in script.lines
        },
    )
    monkeypatch.setattr(produce.anatomy3d_run, "find_blender", lambda: Path("blender"))
    monkeypatch.setattr(produce.anatomy3d_run, "blender_version", lambda _: "Blender fixture")
    _r5_alignment(monkeypatch)
    assert submit_medical_review(project).state == WorkflowState.AWAITING_MEDICAL_REVIEW
    approve_gate(project, GateKind.MEDICAL, reviewer="doctor", now=V2_REVIEWED_AT)

    def render(argv):
        _write_synthetic_output(argv)
        return 0

    produce.produce_project(project, SilentTTS(), render, music=False)
    assert len(mock_anatomy_tools) == 1

    public_clips = list((revision / "renders/anatomy3d").glob("*/clip.mp4"))
    assert len(public_clips) == 1
    public_clips[0].unlink()
    shared_cache = tmp_path / "cache/anatomy3d/rendered"
    for entry in shared_cache.glob("*"):
        if entry.is_dir():
            (entry / "hashes.json").unlink(missing_ok=True)

    output = produce.produce_project(project, SilentTTS(), render, music=False)
    assert output.is_file()
    assert public_clips[0].read_bytes() == b"rebuilt-mp4"
    assert len(mock_anatomy_tools) == 2


def test_rebuild_failure_raising_file_not_found_is_classified_as_anatomy3d_build(tmp_path, monkeypatch):
    data, scene = _load_fixture()
    cached, _ = _expected_cache_dir(tmp_path / "cache", data, scene)
    cached.mkdir(parents=True)  # partial cache without hashes.json

    def raise_missing(*args, **kwargs):
        raise FileNotFoundError("missing blend template")

    monkeypatch.setattr(produce, "_build_anatomy3d_clip", raise_missing)

    with pytest.raises(incidents.ValidationIncidentError) as caught:
        _render_fixture(tmp_path, data, scene)

    incident = incidents.classify_exception(caught.value, revision="001", station="produce")
    assert incident.code == "anatomy3d.build"
    assert incident.klass == "code_defect"
    assert incident.target.scene == "S03"
    assert "hashes.json" not in incident.message


def test_prepare_anatomy3d_missing_timing_never_escapes_unclassified(tmp_path):
    data, _ = _load_fixture()
    board = Storyboard.model_validate({"title": "Demo", "scenes": [data["scene"]]})
    script = Script(title="Demo", lines=[data["script_line"]])
    timed, record = retime_storyboard(board, {"L03": 4700})
    record["scenes"] = []

    with pytest.raises(incidents.ValidationIncidentError) as caught:
        produce._prepare_anatomy3d(
            timed,
            script,
            record,
            {},
            revision=tmp_path / "revision",
            public_dir=tmp_path / "public",
            cache_dir=tmp_path / "cache",
            blender=Path("blender"),
            identity=data["identity"],
        )

    incident = incidents.classify_exception(caught.value, revision="001", station="produce")
    assert incident.code == "anatomy3d.build"
    assert incident.klass == "deterministic_data"
    assert incident.target.scene == "S03"
