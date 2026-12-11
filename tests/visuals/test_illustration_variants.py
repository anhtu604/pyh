"""3D.57 r2: .hd.png / .cutout.png side images beside selected illustrations (fake tools, no GPU)."""

import hashlib
import json
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from healthvideo.domain.asset_manifest import AssetManifest, AssetRecord
from healthvideo.render.input import (
    IllustrationVariant,
    RenderInput,
    with_illustration_variants,
)
from healthvideo.visuals import illustration_variants as variants
from healthvideo.visuals import postprocess
from healthvideo.visuals.illustration_variants import (
    PostprocessSettings,
    load_postprocess_settings,
    postprocess_illustrations,
    select_illustration_variants,
)
from healthvideo.visuals.postprocess import (
    IMGTOOLS_PYTHON_ENV,
    PostprocessError,
    cutout_illustrations,
)
from tests.test_flux import illustration_record

ON = PostprocessSettings(upscale_enabled=True, cutout_enabled=True)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    python = root / "cache/imgtools-venv/Scripts/python.exe"
    python.parent.mkdir(parents=True)
    python.write_bytes(b"")
    monkeypatch.setenv(IMGTOOLS_PYTHON_ENV, str(python))
    exe = postprocess.realesrgan_executable(root)
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"")
    for path in postprocess.realesrgan_model_files(postprocess.UPSCALE_MODEL, root):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
    weights = postprocess.rembg_model_file(postprocess.CUTOUT_MODEL, root)
    weights.parent.mkdir(parents=True)
    weights.write_bytes(b"x")
    return root


class FakeImgTools:
    """Stands in for run_bounded for both tool scripts; cutout runs in --batch mode."""

    def __init__(self, *, coverage=None, cutout_errors=(), upscale_exit=0, cutout_exit=0):
        self.coverage = coverage or {}
        self.cutout_errors, self.upscale_exit, self.cutout_exit = set(cutout_errors), upscale_exit, cutout_exit
        self.calls: list[list[str]] = []

    def scripts(self) -> list[str]:
        return [Path(argv[3]).name for argv in self.calls]

    def __call__(self, argv, *, timeout, **kwargs):
        self.calls.append(argv)
        if Path(argv[3]).name == "upscale.py":
            if self.upscale_exit:
                return subprocess.CompletedProcess(argv, self.upscale_exit, "", "vkAllocateMemory failed")
            with Image.open(argv[argv.index("--input") + 1]) as image:
                width, height = image.size
            target = max(int(argv[argv.index("--min-width") + 1]), width)
            Image.new("RGB", (target, round(target * height / width)), "#18A6A6").save(
                argv[argv.index("--output") + 1])
            return subprocess.CompletedProcess(argv, 0, json.dumps({"seconds": 1.0}), "")
        assert "--batch" in argv and "--input" not in argv
        lines = []
        for row in json.loads(Path(argv[argv.index("--batch") + 1]).read_text(encoding="utf-8")):
            name = Path(row["input"]).name
            if name in self.cutout_errors:
                lines.append({"input": row["input"], "output": row["output"], "error": "RuntimeError: boom"})
                continue
            with Image.open(row["input"]) as image:
                width, height = image.size
            share = self.coverage.get(name, 0.5)
            picture = Image.new("RGBA", (width, height), (0, 0, 0, 0))
            rows = round(height * share)
            if rows:
                picture.paste((24, 166, 166, 255), (0, 0, width, rows))
            picture.save(row["output"])
            lines.append({"input": row["input"], "output": row["output"], "alpha_coverage": share})
        return subprocess.CompletedProcess(argv, self.cutout_exit, "\n".join(map(json.dumps, lines)), "")


def _asset(name: str, *, cutout: bool = False) -> AssetRecord:
    record = {**illustration_record(), "path": f"assets/illustrations/{name}.png", "prompt": f"A {name}"}
    if cutout:
        record["cutout"] = True
    return AssetManifest.model_validate({"assets": [record]}).assets[0]


def _png(root: Path, name: str, colour: str = "#F7F4EC") -> Path:
    path = root / f"assets/illustrations/{name}.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (192, 108), colour).save(path)
    return path


def _run(root, assets, tool, repo, tmp_path, settings=ON):
    return postprocess_illustrations(root, assets, settings=settings, runner=tool, repo=repo,
                                     cache_dir=tmp_path / "cache")


def test_repo_profile_sharpens_every_illustration_and_cuts_out_marked_ones():
    settings = load_postprocess_settings()
    assert settings == PostprocessSettings(upscale_enabled=True, upscale_model="realesr-animevideov3",
                                           min_width=2560, cutout_enabled=True, cutout_model="birefnet-general")


def test_missing_block_is_off_and_bad_values_fail_loudly(tmp_path):
    assert load_postprocess_settings(tmp_path) == PostprocessSettings()
    profile = tmp_path / "profiles/illustration.yaml"
    profile.parent.mkdir()
    profile.write_text("daily_limit: 5\n", encoding="utf-8")
    assert not load_postprocess_settings(tmp_path).enabled
    for bad in ("postprocess: {upscale: {enabled: true, min_width: 0}}",
                "postprocess: {upscale: {enabled: 'yes'}}",
                "postprocess: {cutout: {enabled: true, model: magic}}",
                "postprocess: {cutout: {enabled: true, all_assets: true}}"):
        profile.write_text(bad + "\n", encoding="utf-8")
        with pytest.raises(ValueError, match="postprocess|model"):
            load_postprocess_settings(tmp_path)


def test_side_images_sit_beside_the_untouched_original_and_bind_by_source_sha(repo, tmp_path):
    root = tmp_path / "rev"
    park, person = _png(root, "park"), _png(root, "person", "#12304A")
    before = {park: _sha(park), person: _sha(person)}
    tool = FakeImgTools()
    report = _run(root, [_asset("park"), _asset("person", cutout=True)], tool, repo, tmp_path)
    assert report.warnings == [] and report.hd == [
        "assets/illustrations/park.png", "assets/illustrations/person.png"]
    assert report.cutout == ["assets/illustrations/person.png"]
    assert {path: _sha(path) for path in before} == before  # originals are only read
    with Image.open(root / "assets/illustrations/park.hd.png") as image:
        assert image.size == (2560, 1440)
    receipt = json.loads((root / "assets/illustrations/park.hd.upscale.json").read_text(encoding="utf-8"))
    assert receipt["source_sha256"] == before[park] and receipt["sha256"] == _sha(root / "assets/illustrations/park.hd.png")
    cut = json.loads((root / "assets/illustrations/person.cutout.json").read_text(encoding="utf-8"))
    assert cut["source_sha256"] == before[person] and cut["kind"] == "cutout"
    assert not (root / "assets/illustrations/park.cutout.png").exists()  # not marked cutout: true
    assert tool.scripts() == ["upscale.py", "upscale.py", "cutout.py"]
    assert (root / variants.CUTOUT_PREVIEW).is_file()

    chosen = select_illustration_variants(root, [_asset("park"), _asset("person", cutout=True)], settings=ON)
    assert chosen == {
        "assets/illustrations/park.png": {
            "hd": "assets/illustrations/park.hd.png", "hd_sha256": _sha(root / "assets/illustrations/park.hd.png")},
        "assets/illustrations/person.png": {
            "hd": "assets/illustrations/person.hd.png", "hd_sha256": _sha(root / "assets/illustrations/person.hd.png"),
            "cutout": "assets/illustrations/person.cutout.png",
            "cutout_sha256": _sha(root / "assets/illustrations/person.cutout.png")},
    }


def test_cutout_loads_the_model_once_per_video_and_reuses_the_cache(repo, tmp_path):
    root = tmp_path / "rev"
    names = ["a", "b", "c"]
    for index, name in enumerate(names):
        _png(root, name, ("#F7F4EC", "#12304A", "#F4B942")[index])
    assets = [_asset(name, cutout=True) for name in names]
    tool = FakeImgTools()
    _run(root, assets, tool, repo, tmp_path, settings=PostprocessSettings(cutout_enabled=True))
    assert tool.scripts() == ["cutout.py"]
    batch_call = tool.calls[0]
    assert batch_call[batch_call.index("--model") + 1] == postprocess.CUTOUT_MODEL
    for name in names:
        (root / f"assets/illustrations/{name}.cutout.png").unlink()
    again = _run(root, assets, tool, repo, tmp_path, settings=PostprocessSettings(cutout_enabled=True))
    assert len(tool.calls) == 1 and sorted(again.cutout) == [f"assets/illustrations/{n}.png" for n in names]


def test_batch_keeps_good_images_when_one_fails(repo, tmp_path):
    root = tmp_path / "rev"
    pairs = [(_png(root, "a"), root / "a.cutout.png"), (_png(root, "b", "#12304A"), root / "b.cutout.png")]
    results = cutout_illustrations(pairs, runner=FakeImgTools(cutout_errors={"a.png"}), repo=repo,
                                   cache_dir=tmp_path / "cache")
    assert isinstance(results[0], PostprocessError) and results[0].code == "failed"
    assert not isinstance(results[1], PostprocessError) and (root / "b.cutout.png").is_file()
    crashed = cutout_illustrations(pairs, runner=FakeImgTools(cutout_exit=1), repo=repo,
                                   cache_dir=tmp_path / "other")
    assert all(isinstance(result, PostprocessError) for result in crashed)


@pytest.mark.parametrize("share, kept", [(0.01, False), (0.5, True), (0.97, False)])
def test_alpha_coverage_qa_drops_cutouts_that_separate_nothing(repo, tmp_path, share, kept):
    root = tmp_path / "rev"
    _png(root, "person")
    asset = _asset("person", cutout=True)
    report = _run(root, [asset], FakeImgTools(coverage={"person.png": share}), repo, tmp_path,
                  settings=PostprocessSettings(cutout_enabled=True))
    assert (root / "assets/illustrations/person.cutout.png").exists() is kept
    assert bool(report.warnings) is not kept and ("alpha_coverage" in " ".join(report.warnings)) is not kept
    chosen = select_illustration_variants(root, [asset], settings=PostprocessSettings(cutout_enabled=True))
    assert ("cutout" in chosen.get(asset.path, {})) is kept


def test_tool_failures_only_warn_and_rendering_keeps_the_original(repo, tmp_path):
    root = tmp_path / "rev"
    _png(root, "person")
    asset = _asset("person", cutout=True)
    report = _run(root, [asset], FakeImgTools(upscale_exit=1, cutout_errors={"person.png"}), repo, tmp_path)
    assert len(report.warnings) == 2 and "out_of_memory" in report.warnings[0]
    assert report.hd == [] and report.cutout == []
    assert select_illustration_variants(root, [asset], settings=ON) == {}


def test_stale_or_tampered_side_images_are_never_selected(repo, tmp_path):
    root = tmp_path / "rev"
    original = _png(root, "park")
    asset = _asset("park")
    _run(root, [asset], FakeImgTools(), repo, tmp_path)
    assert asset.path in select_illustration_variants(root, [asset], settings=ON)
    assert select_illustration_variants(root, [asset], settings=PostprocessSettings()) == {}  # switched off
    hd = root / "assets/illustrations/park.hd.png"
    Image.new("RGB", (2560, 1440), "red").save(hd)  # bytes no longer match the receipt
    assert select_illustration_variants(root, [asset], settings=ON) == {}
    _run(root, [asset], FakeImgTools(), repo, tmp_path)
    Image.new("RGB", (192, 108), "#12304A").save(original)  # a new reviewed image, old HD left behind
    assert select_illustration_variants(root, [asset], settings=ON) == {}


def test_cutout_flag_is_optional_and_omitted_from_old_manifests():
    old = illustration_record()
    assert "cutout" not in AssetManifest.model_validate({"assets": [old]}).model_dump(mode="json")["assets"][0]
    marked = AssetManifest.model_validate({"assets": [illustration_record(cutout=True)]})
    assert marked.assets[0].cutout is True and marked.model_dump(mode="json")["assets"][0]["cutout"] is True
    with pytest.raises(ValueError):
        AssetManifest.model_validate({"assets": [illustration_record(cutout="yes")]})
    chart = {"path": "assets/chart.svg", "kind": "data_chart", "semantic": True, "sha256": "0" * 64,
             "source": "x", "license": "x", "creator": "x", "revision": "001", "cutout": True}
    with pytest.raises(ValueError, match="cutout"):
        AssetManifest.model_validate({"assets": [chart]})


def _render_input(paths: list[str]) -> RenderInput:
    return RenderInput.model_validate({
        "title": "Park", "audio_file": "audio/narration.wav", "format_profile": "vertical_clip",
        "scenes": [{"id": "S01", "start_frame": 0, "duration_frames": 90, "narration": "Park",
                    "visual": "whiteboard", "on_screen_text": "Synthetic illustration.",
                    "visual_assets": [{"path": path, "role": "whiteboard"} for path in paths]}],
    })


def test_render_input_lists_only_shown_bound_side_images():
    base = _render_input(["assets/illustrations/park.png"])
    assert "illustration_variants" not in base.model_dump(mode="json")  # old render inputs keep their hash
    entry = {"hd": "assets/illustrations/park.hd.png", "hd_sha256": "a" * 64}
    unused = {"hd": "assets/illustrations/other.hd.png", "hd_sha256": "b" * 64}
    result = with_illustration_variants(base, {"assets/illustrations/park.png": entry,
                                               "assets/illustrations/other.png": unused})
    assert result.model_dump(mode="json")["illustration_variants"] == {"assets/illustrations/park.png": entry}
    assert result.scenes == base.scenes
    assert with_illustration_variants(base, {}) is base
    with pytest.raises(ValueError, match="must be"):
        with_illustration_variants(base, {"assets/illustrations/park.png": {
            "hd": "assets/illustrations/elsewhere.png", "hd_sha256": "a" * 64}})
    with pytest.raises(ValueError):
        IllustrationVariant.model_validate({"hd": "assets/illustrations/park.hd.png"})  # sha256 required
