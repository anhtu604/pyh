"""3D.57 Real-ESRGAN / rembg post-processing, with a simulated subprocess (no GPU)."""

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image

from healthvideo.process import run_bounded
from healthvideo.visuals import postprocess
from healthvideo.visuals.postprocess import (
    IMGTOOLS_PYTHON_ENV,
    PostprocessError,
    cutout_illustration,
    receipt_path,
    upscale_illustration,
)
from healthvideo.workflows import doctor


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


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "assets/illustrations/scene.png"
    path.parent.mkdir(parents=True)
    Image.new("RGB", (192, 108), "#F7F4EC").save(path)
    return path


class FakeTool:
    """Stands in for run_bounded: writes the PNG the real tool script would write."""

    def __init__(self, *, size=None, mode="RGB", returncode=0, stderr="", raises=None, opaque=False):
        self.size, self.mode, self.returncode, self.stderr = size, mode, returncode, stderr
        self.raises, self.opaque, self.calls = raises, opaque, []

    def __call__(self, argv, *, timeout, **kwargs):
        self.calls.append({"argv": argv, "timeout": timeout, **kwargs})
        if self.raises is not None:
            raise self.raises
        output = Path(argv[argv.index("--output") + 1])
        stdout = ""
        if self.returncode == 0:
            with Image.open(argv[argv.index("--input") + 1]) as image:
                width, height = image.size
            size = self.size or (max(int(argv[argv.index("--min-width") + 1]), width), None)
            if size[1] is None:
                size = (size[0], round(size[0] * height / width))
            picture = Image.new(self.mode, size, (24, 166, 166, 255) if self.mode == "RGBA" else "#18A6A6")
            if self.mode == "RGBA" and not self.opaque:
                picture.putpixel((0, 0), (0, 0, 0, 0))
            picture.save(output)
            stdout = "loading\n" + json.dumps({"model": argv[argv.index("--model") + 1], "seconds": 1.5,
                                                "vram_peak_mib": 2048, "output_size": list(size)})
        return subprocess.CompletedProcess(argv, self.returncode, stdout, self.stderr)


def _cutout_tool(**kwargs):
    tool = FakeTool(mode="RGBA", **kwargs)
    original = tool.__call__

    def call(argv, **options):
        with Image.open(argv[argv.index("--input") + 1]) as image:
            tool.size = image.size
        return original([*argv, "--min-width", "0"], **options)

    return tool, call


def test_upscale_writes_aspect_kept_png_and_receipt_without_touching_source(repo, source, tmp_path):
    digest = _sha(source)
    out = tmp_path / "out/scene.upscaled.png"
    tool = FakeTool()
    result = upscale_illustration(source, out, min_width=2560, runner=tool, repo=repo)
    assert not result.cached and result.path == out
    with Image.open(out) as image:
        assert image.size == (2560, 1440)
    receipt = json.loads(receipt_path(out, "upscale").read_text(encoding="utf-8"))
    assert receipt["sha256"] == _sha(out) and receipt["source_sha256"] == digest
    assert receipt["model"] == postprocess.UPSCALE_MODEL and receipt["params"]["min_width"] == 2560
    assert receipt["tool"]["seconds"] == 1.5 and receipt["tool"]["vram_peak_mib"] == 2048
    assert receipt["cache_hit"] is False and receipt["source"] == "scene.png"
    assert _sha(source) == digest
    call = tool.calls[0]
    assert call["shell"] is False and call["timeout"] == postprocess.UPSCALE_TIMEOUT
    assert call["creationflags"] == getattr(subprocess, "CREATE_NO_WINDOW", 0)
    assert call["argv"][0].endswith("python.exe") and "tools" in Path(call["argv"][3]).parts


def test_second_run_is_a_cache_hit_keyed_by_input_bytes_and_model(repo, source, tmp_path):
    tool = FakeTool()
    upscale_illustration(source, tmp_path / "a.png", runner=tool, repo=repo)
    again = upscale_illustration(source, tmp_path / "b.png", runner=tool, repo=repo)
    assert again.cached and again.receipt["cache_hit"] is True
    assert len(tool.calls) == 1 and _sha(tmp_path / "a.png") == _sha(tmp_path / "b.png")
    for path in postprocess.realesrgan_model_files("realesrgan-x4plus", repo):
        path.write_bytes(b"x")
    upscale_illustration(source, tmp_path / "c.png", model="realesrgan-x4plus", runner=tool, repo=repo)
    assert len(tool.calls) == 2
    Image.new("RGB", (192, 108), "#12304A").save(source)  # same name, new bytes -> new key
    upscale_illustration(source, tmp_path / "d.png", runner=tool, repo=repo)
    assert len(tool.calls) == 3


def test_tampered_cache_entry_is_regenerated(repo, source, tmp_path):
    tool = FakeTool()
    upscale_illustration(source, tmp_path / "a.png", runner=tool, repo=repo, cache_dir=tmp_path / "cache")
    cached = next((tmp_path / "cache/upscale").glob("*.png"))
    Image.new("RGB", (2560, 1440), "red").save(cached)
    result = upscale_illustration(source, tmp_path / "b.png", runner=tool, repo=repo, cache_dir=tmp_path / "cache")
    assert not result.cached and len(tool.calls) == 2


@pytest.mark.parametrize("tool, code", [
    (FakeTool(returncode=1, stderr="vkAllocateMemory failed\n"), "out_of_memory"),
    (FakeTool(returncode=1, stderr="onnxruntime: CUDA failure 2: out of memory"), "out_of_memory"),
    (FakeTool(returncode=3, stderr="timeout: realesrgan-ncnn-vulkan exceeded 290s"), "timeout"),
    (FakeTool(returncode=1, stderr="Traceback ... boom"), "failed"),
    (FakeTool(raises=subprocess.TimeoutExpired(["python"], 300, output=b"half", stderr=b"")), "timeout"),
    (FakeTool(raises=FileNotFoundError("python.exe")), "missing_tool"),
    (FakeTool(size=(1920, 1080)), "invalid_output"),
])
def test_failures_keep_the_original_and_previous_output(repo, source, tmp_path, tool, code):
    digest = _sha(source)
    out = tmp_path / "scene.upscaled.png"
    Image.new("RGB", (8, 8), "#F4B942").save(out)  # an earlier good output stays in place
    previous = _sha(out)
    with pytest.raises(PostprocessError) as caught:
        upscale_illustration(source, out, runner=tool, repo=repo, cache_dir=tmp_path / "cache")
    assert caught.value.code == code
    assert _sha(source) == digest and _sha(out) == previous
    assert not receipt_path(out, "upscale").exists()
    assert list((tmp_path / "cache/upscale").iterdir()) == []


def test_missing_venv_or_weights_fail_clearly_before_running(repo, source, tmp_path, monkeypatch):
    tool = FakeTool()
    monkeypatch.setenv(IMGTOOLS_PYTHON_ENV, str(tmp_path / "nope/python.exe"))
    with pytest.raises(PostprocessError) as caught:
        upscale_illustration(source, tmp_path / "out.png", runner=tool, repo=repo)
    assert caught.value.code == "missing_tool" and "README" in str(caught.value)
    monkeypatch.setenv(IMGTOOLS_PYTHON_ENV, str(repo / "cache/imgtools-venv/Scripts/python.exe"))
    postprocess.rembg_model_file(postprocess.CUTOUT_MODEL, repo).unlink()
    with pytest.raises(PostprocessError) as caught:
        cutout_illustration(source, tmp_path / "cut.png", runner=tool, repo=repo)
    assert caught.value.code == "missing_tool" and f"{postprocess.CUTOUT_MODEL}.onnx" in str(caught.value)
    assert tool.calls == [] and not (tmp_path / "out.png").exists()


def test_output_path_equal_to_source_is_refused(repo, source):
    digest = _sha(source)
    with pytest.raises(ValueError):
        upscale_illustration(source, source, runner=FakeTool(), repo=repo)
    assert _sha(source) == digest


def test_real_timeout_kills_the_child_and_reports_timeout(repo, source, tmp_path):
    def slow(argv, *, timeout, **kwargs):
        return run_bounded([sys.executable, "-c", "import time; time.sleep(30)"], timeout=timeout, **kwargs)

    with pytest.raises(PostprocessError) as caught:
        upscale_illustration(source, tmp_path / "out.png", runner=slow, timeout=1, repo=repo)
    assert caught.value.code == "timeout" and not (tmp_path / "out.png").exists()


def test_cutout_writes_same_size_rgba_with_receipt_and_caches(repo, source, tmp_path):
    tool, call = _cutout_tool()
    out = tmp_path / "scene.cutout.png"
    first = cutout_illustration(source, out, runner=call, repo=repo)
    with Image.open(out) as image:
        assert image.mode == "RGBA" and image.size == (192, 108)
    assert first.receipt["kind"] == "cutout" and first.receipt["model"] == postprocess.CUTOUT_MODEL
    assert json.loads(receipt_path(out, "cutout").read_text(encoding="utf-8"))["sha256"] == _sha(out)
    assert "--alpha-matting" not in tool.calls[0]["argv"]
    assert cutout_illustration(source, tmp_path / "again.png", runner=call, repo=repo).cached
    assert len(tool.calls) == 1


def test_cutout_rejects_a_fully_opaque_mask(repo, source, tmp_path):
    _, call = _cutout_tool(opaque=True)
    with pytest.raises(PostprocessError) as caught:
        cutout_illustration(source, tmp_path / "cut.png", runner=call, repo=repo)
    assert caught.value.code == "invalid_output" and not (tmp_path / "cut.png").exists()


def test_doctor_reports_imgtools_as_recommended(repo, tmp_path, monkeypatch):
    ready = doctor._imgtools_check(repo)
    assert ready.ok and ready.required == "recommended" and postprocess.UPSCALE_MODEL in ready.detected
    monkeypatch.delenv(IMGTOOLS_PYTHON_ENV)
    empty = doctor._imgtools_check(tmp_path / "empty")
    assert not empty.ok and empty.required == "recommended"
    assert "cache/imgtools-venv" in empty.detected and "realesrgan-ncnn-vulkan.exe" in empty.detected
    assert not doctor.has_mandatory_failure([empty])
