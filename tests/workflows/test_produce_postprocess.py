"""3D.57 r2: produce post-processes only the reviewed illustration and renders the bound side image."""

import json
import subprocess
from contextlib import contextmanager
from datetime import UTC, datetime
from functools import partial
from pathlib import Path

import pytest
from PIL import Image

from healthvideo.domain.gate_review import GateKind
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.render.chapters import ChapterSpan, chapter_cache_key
from healthvideo.render.input import RenderInput, with_illustration_variants
from healthvideo.storage.files import read_yaml, sha256_file, write_yaml_atomic
from healthvideo.tts.silent import SilentTTS
from healthvideo.visuals.illustration_variants import (
    CUTOUT_PREVIEW,
    postprocess_illustrations,
)
from healthvideo.workflows import produce, visual_review
from healthvideo.workflows.gate_review import (
    approve_gate,
    hash_reviewed_artifacts,
    medical_reviewed_paths,
)
from tests.helpers import create_v2_project_fixture
from tests.test_flux import illustration_record
from tests.visuals.test_illustration_variants import (  # noqa: F401 - pytest fixture
    FakeImgTools,
    repo,
)
from tests.workflows.test_produce_illustrations import (  # noqa: F401 - pytest fixtures
    fake_contact_sheet,
    illustrated_project,
    renderer,
)
from tests.workflows.test_visual_review import submit

PARK = "assets/illustrations/park.png"


def _inject(monkeypatch, tool, repo_root, tmp_path):
    monkeypatch.setattr(produce, "postprocess_illustrations", partial(
        postprocess_illustrations, runner=tool, repo=repo_root, cache_dir=tmp_path / "imgtools-cache"))


def test_reviewed_illustration_gets_hd_side_image_used_by_the_render(illustrated_project, repo, tmp_path,  # noqa: F811
                                                                     monkeypatch):
    tool = FakeImgTools()
    _inject(monkeypatch, tool, repo, tmp_path)
    root = illustrated_project / "revisions/001"
    before = hash_reviewed_artifacts(medical_reviewed_paths(root))
    produce.produce_project(illustrated_project, SilentTTS(), renderer, music=False)
    # The first pass only copies an unreviewed candidate in for the draft render: never post-processed.
    assert tool.calls == [] and not (root / "assets/illustrations/park.hd.png").exists()
    assert "illustration_variants" not in json.loads((root / "renders/render-input.json").read_text(encoding="utf-8"))

    submit(root)
    produce.produce_project(illustrated_project, SilentTTS(), renderer, music=False)
    original = root / PARK
    with Image.open(original) as image:
        assert image.size == (1080, 1920)  # the reviewed PNG keeps its size and bytes
    entries = read_yaml(root / "renders/license-ledger.yaml")["entries"]
    assert next(e for e in entries if e["path"] == PARK)["sha256"] == sha256_file(original)
    receipt = json.loads((root / "assets/illustrations/park.hd.upscale.json").read_text(encoding="utf-8"))
    assert receipt["source_sha256"] == sha256_file(original)
    render_input = json.loads((root / "renders/render-input.json").read_text(encoding="utf-8"))
    variant = render_input["illustration_variants"][PARK]
    assert variant["hd"] == "assets/illustrations/park.hd.png" and "cutout" not in variant
    assert variant["hd_sha256"] == sha256_file(root / "renders/assets/illustrations/park.hd.png")
    assert render_input["scenes"][0]["visual_assets"][0]["path"] == PARK  # layout still names the original
    assert json.loads((root / produce.POSTPROCESS_REPORT).read_text(encoding="utf-8"))["hd"] == [PARK]
    assert before == hash_reviewed_artifacts(medical_reviewed_paths(root))
    calls = len(tool.calls)
    produce.produce_project(illustrated_project, SilentTTS(), lambda _: pytest.fail("cache missed"), music=False)
    assert len(tool.calls) == calls  # cached side image, cached render
    # Tampering with the staged HD side image invalidates the cached render.
    (root / "renders/assets/illustrations/park.hd.png").write_bytes(b"corrupted")
    rerendered = []
    produce.produce_project(illustrated_project, SilentTTS(), lambda argv: (rerendered.append(argv), renderer(argv))[1],
                            music=False)
    assert len(rerendered) == 1
    assert sha256_file(root / "renders/assets/illustrations/park.hd.png") == variant["hd_sha256"]


def test_postprocess_failure_renders_with_the_original(illustrated_project, repo, tmp_path, monkeypatch):  # noqa: F811
    _inject(monkeypatch, FakeImgTools(upscale_exit=1), repo, tmp_path)
    root = illustrated_project / "revisions/001"
    produce.produce_project(illustrated_project, SilentTTS(), renderer, music=False)
    submit(root)
    produce.produce_project(illustrated_project, SilentTTS(), renderer, music=False)
    assert (root / "renders/video.mp4").is_file()
    assert "illustration_variants" not in json.loads((root / "renders/render-input.json").read_text(encoding="utf-8"))
    report = json.loads((root / produce.POSTPROCESS_REPORT).read_text(encoding="utf-8"))
    assert report["hd"] == [] and "out_of_memory" in report["warnings"][0]


def test_cutout_asset_acquires_gpu_mutex_and_joins_final_contact_sheet(repo, tmp_path, monkeypatch):  # noqa: F811
    project = create_v2_project_fixture(tmp_path, state=WorkflowState.AWAITING_MEDICAL_REVIEW)
    root = project / "revisions/001"
    manifest = read_yaml(root / "assets/asset-manifest.yaml")
    manifest["assets"].append(illustration_record(cutout=True))
    write_yaml_atomic(root / "assets/asset-manifest.yaml", manifest)
    board = read_yaml(root / "storyboard/storyboard.yaml")
    board["scenes"][0]["visual_assets"] = [{"path": PARK, "role": "whiteboard"}]
    write_yaml_atomic(root / "storyboard/storyboard.yaml", board)
    approve_gate(project, GateKind.MEDICAL, reviewer="doctor", now=datetime(2026, 10, 23, tzinfo=UTC))

    tool = FakeImgTools()
    gpu_locks: list[Path] = []
    real_mutex = produce._gpu_mutex

    @contextmanager
    def spy_mutex(telemetry_root: Path):
        gpu_locks.append(telemetry_root)
        with real_mutex(telemetry_root):
            yield

    monkeypatch.setattr(produce, "_gpu_mutex", spy_mutex)
    _inject(monkeypatch, tool, repo, tmp_path)

    produce.produce_project(project, SilentTTS(), renderer, music=False)
    assert tool.calls == []
    submit(root)
    locks_before = len(gpu_locks)
    produce.produce_project(project, SilentTTS(), renderer, music=False)
    assert len(gpu_locks) > locks_before
    assert tool.scripts() == ["upscale.py", "cutout.py"]
    render_input = json.loads((root / "renders/render-input.json").read_text(encoding="utf-8"))
    variant = render_input["illustration_variants"][PARK]
    assert variant["cutout"] == "assets/illustrations/park.cutout.png"
    assert variant["cutout_sha256"] == sha256_file(root / "renders/assets/illustrations/park.cutout.png")
    preview = root / CUTOUT_PREVIEW
    assert preview.is_file()
    with Image.open(preview) as sheet:
        # Top-left corner of the navy-composited preview shows channel navy #12304A.
        assert sheet.getpixel((0, 0)) == (0x12, 0x30, 0x4A)

    # Real prepare_contact_sheet(final=True) appends the cutout-on-navy preview sheet when cutouts are used.
    def fake_ffmpeg(argv, **_kwargs):
        out = Path(argv[-1].replace("%03d", "001"))
        Image.new("RGB", (32, 32), "#F7F4EC").save(out)
        return subprocess.CompletedProcess(argv, 0, "", "")

    visual_review.prepare_contact_sheet(root, runner=fake_ffmpeg, final=True)
    final_sheets = read_yaml(root / "reviews/visual/final-contact-sheets.yaml")["sheets"]
    assert final_sheets[-1] == {"path": CUTOUT_PREVIEW, "sha256": sha256_file(preview)}


def test_chapter_cache_key_binds_illustration_variants_without_changing_legacy_keys():
    base = RenderInput.model_validate({
        "title": "Long", "audio_file": "audio/narration.wav", "format_profile": "youtube_long",
        "width": 1920, "height": 1080,
        "scenes": [{"id": "S01", "chapter_id": "CH01", "start_frame": 0, "duration_frames": 90,
                    "narration": "Park", "visual": "whiteboard", "on_screen_text": "Synthetic.",
                    "visual_assets": [{"path": PARK, "role": "whiteboard"}]}],
    })
    span = ChapterSpan("CH01", 0, 90)
    hashes = {PARK: "1" * 64}
    renderer_id = {"renderer": "remotion"}
    key_plain = chapter_cache_key(base, span, hashes, renderer_id)
    with_hd = with_illustration_variants(base, {PARK: {"hd": "assets/illustrations/park.hd.png", "hd_sha256": "a" * 64}})
    with_cut = with_illustration_variants(base, {PARK: {"hd": "assets/illustrations/park.hd.png", "hd_sha256": "a" * 64,
                                                        "cutout": "assets/illustrations/park.cutout.png",
                                                        "cutout_sha256": "b" * 64}})
    assert chapter_cache_key(with_hd, span, hashes, renderer_id) != key_plain
    assert chapter_cache_key(with_cut, span, hashes, renderer_id) != chapter_cache_key(with_hd, span, hashes, renderer_id)

