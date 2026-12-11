"""Sharpen/upscale (Real-ESRGAN) and cut out (rembg) illustrations in an isolated venv.

Both tools run as hidden, time-bounded subprocesses with ``cache/imgtools-venv`` python,
like FLUX uses ``cache/flux-venv``. Results are cached by the input bytes, the model and
the parameters, and every output gets a JSON receipt beside it. Failures raise
:class:`PostprocessError` so the caller keeps the original image: the source file is only
ever read, and the destination is replaced atomically or not at all.
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image

from healthvideo.audio.music import shared_repo_root
from healthvideo.process import run_bounded, timeout_diagnostic

IMGTOOLS_PYTHON_ENV = "HEALTHVIDEO_IMGTOOLS_PYTHON"
REPO_ROOT = Path(__file__).resolve().parents[3]
VIETNAM = timezone(timedelta(hours=7))
# Bump when the tool scripts change output for the same input/model/params.
RECIPE_VERSION = 1
# 3D.57 measurement: animevideov3 keeps the flat channel style with the fewest invented strokes and
# halos, ~2 s and ~110 MiB VRAM per 1920x1080 frame. birefnet-general is the only tested cutout model
# that keeps skin/white coat/rice that share the background colour (isnet punches holes, u2net halos);
# it peaks at ~7.3 GiB VRAM, so callers must hold the GPU lock.
UPSCALE_MODEL = "realesr-animevideov3"
UPSCALE_MODELS = ("realesrgan-x4plus", "realesrgan-x4plus-anime", "realesr-animevideov3")
CUTOUT_MODEL = "birefnet-general"
CUTOUT_MODELS = ("isnet-general-use", "u2net", "birefnet-general", "birefnet-general-lite", "isnet-anime")
UPSCALE_TIMEOUT = 300
CUTOUT_TIMEOUT = 300
# Batch cutout: one birefnet load (5-18 s cold) plus ~1.3 s inference per image; allow headroom per image.
CUTOUT_BATCH_PER_IMAGE_TIMEOUT = 30
_OUT_OF_MEMORY = re.compile(
    r"out of memory|outofmemory|vkallocatememory failed|vk_error_out_of_(?:device|host)_memory|"
    r"failed to allocate memory|cudnn_status_alloc_failed|bad_alloc|memoryerror",
    re.IGNORECASE,
)


class PostprocessError(RuntimeError):
    """A post-processing step failed; the original image is untouched and should be kept.

    ``code`` is one of ``missing_tool``, ``out_of_memory``, ``timeout``, ``failed``,
    ``invalid_output``.
    """

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class PostprocessResult:
    path: Path
    receipt: dict
    cached: bool


def imgtools_python(repo: Path = REPO_ROOT) -> Path:
    return Path(os.environ.get(
        IMGTOOLS_PYTHON_ENV, str(shared_repo_root(repo) / "cache/imgtools-venv/Scripts/python.exe")
    ))


def realesrgan_executable(repo: Path = REPO_ROOT) -> Path:
    return shared_repo_root(repo) / "cache/imgtools/realesrgan-ncnn-vulkan/realesrgan-ncnn-vulkan.exe"


def realesrgan_models(repo: Path = REPO_ROOT) -> Path:
    return shared_repo_root(repo) / "cache/models/realesrgan"


def rembg_models(repo: Path = REPO_ROOT) -> Path:
    return shared_repo_root(repo) / "cache/models/rembg"


def postprocess_cache(repo: Path = REPO_ROOT) -> Path:
    return shared_repo_root(repo) / "cache/imgtools-cache"


def realesrgan_model_files(model: str, repo: Path = REPO_ROOT) -> tuple[Path, ...]:
    models = realesrgan_models(repo)
    stems = [f"{model}-x{scale}" for scale in (2, 3, 4)] if model == "realesr-animevideov3" else [model]
    return tuple(models / f"{stem}.{suffix}" for stem in stems for suffix in ("param", "bin"))


def rembg_model_file(model: str, repo: Path = REPO_ROOT) -> Path:
    # rembg >= 2.0.9x stores weights as <U2NET_HOME>/models/<name>/<name>.onnx.
    return rembg_models(repo) / "models" / model / f"{model}.onnx"


def missing_components(repo: Path = REPO_ROOT, *, upscale_model: str = UPSCALE_MODEL,
                       cutout_model: str = CUTOUT_MODEL) -> list[str]:
    """Return what the default tools still need (empty when ready); used by ``healthvideo doctor``."""
    missing = []
    if not imgtools_python(repo).is_file():
        missing.append("cache/imgtools-venv")
    if not realesrgan_executable(repo).is_file():
        missing.append("realesrgan-ncnn-vulkan.exe")
    missing += [path.name for path in realesrgan_model_files(upscale_model, repo) if not path.is_file()]
    if not rembg_model_file(cutout_model, repo).is_file():
        missing.append(f"rembg/{cutout_model}.onnx")
    return missing


def upscale_illustration(
    src: Path, out: Path, *, min_width: int = 2560, model: str = UPSCALE_MODEL, prescale_width: int = 0,
    timeout: float = UPSCALE_TIMEOUT, runner=run_bounded, repo: Path = REPO_ROOT, cache_dir: Path | None = None,
) -> PostprocessResult:
    """Write a sharpened PNG at least ``min_width`` wide (aspect kept) to ``out``."""
    if model not in UPSCALE_MODELS:
        raise ValueError(f"Unknown Real-ESRGAN model: {model}")
    if type(min_width) is not int or min_width <= 0 or type(prescale_width) is not int or prescale_width < 0:
        raise ValueError("min_width must be a positive int and prescale_width a non-negative int")
    params = {"min_width": min_width, "prescale_width": prescale_width}

    def argv(source: Path, staged: Path) -> list[str]:
        return [
            str(imgtools_python(repo)), "-X", "utf8", str(REPO_ROOT / "tools/imgtools/upscale.py"),
            "--input", str(source), "--output", str(staged), "--model", model,
            "--min-width", str(min_width), "--prescale-width", str(prescale_width),
            "--exe", str(realesrgan_executable(repo)), "--models-dir", str(realesrgan_models(repo)),
            "--timeout", str(max(1, timeout - 10)),
        ]

    def validate(source_size: tuple[int, int], image: Image.Image) -> None:
        width, height = source_size
        expected_width = max(min_width, width)
        if image.width != expected_width or abs(image.height - expected_width * height / width) > 1:
            raise ValueError(f"expected {expected_width}px wide with the source aspect, got {image.size}")

    def ready() -> list[str]:
        missing = [] if realesrgan_executable(repo).is_file() else ["realesrgan-ncnn-vulkan.exe"]
        return missing + [p.name for p in realesrgan_model_files(model, repo) if not p.is_file()]

    return _postprocess("upscale", Path(src), Path(out), model, params, argv, validate, ready,
                        timeout=timeout, runner=runner, repo=repo, cache_dir=cache_dir)


def cutout_illustration(
    src: Path, out: Path, *, model: str = CUTOUT_MODEL, alpha_matting: bool = False,
    timeout: float = CUTOUT_TIMEOUT, runner=run_bounded, repo: Path = REPO_ROOT, cache_dir: Path | None = None,
) -> PostprocessResult:
    """Write an RGBA PNG of the same size as ``src`` with a transparent background to ``out``."""
    # Never let rembg download weights mid-production; install them first (README).
    params, validate, ready = _cutout_contract(model, alpha_matting, repo)

    def argv(source: Path, staged: Path) -> list[str]:
        command = [
            str(imgtools_python(repo)), "-X", "utf8", str(REPO_ROOT / "tools/imgtools/cutout.py"),
            "--input", str(source), "--output", str(staged), "--model", model,
            "--models-dir", str(rembg_models(repo)),
        ]
        return command + (["--alpha-matting"] if alpha_matting else [])

    return _postprocess("cutout", Path(src), Path(out), model, params, argv, validate, ready,
                        timeout=timeout, runner=runner, repo=repo, cache_dir=cache_dir)


def _cutout_contract(model: str, alpha_matting: bool, repo: Path):
    if model not in CUTOUT_MODELS:
        raise ValueError(f"Unknown rembg model: {model}")
    params = {"alpha_matting": bool(alpha_matting)}

    def validate(source_size: tuple[int, int], image: Image.Image) -> None:
        if image.size != source_size or image.mode != "RGBA":
            raise ValueError(f"expected RGBA {source_size}, got {image.mode} {image.size}")
        low, high = image.getchannel("A").getextrema()
        if high == 0 or low == 255:
            raise ValueError("cutout mask is empty or fully opaque")

    def ready() -> list[str]:
        weights = rembg_model_file(model, repo)
        return [] if weights.is_file() else [f"rembg/{weights.name}"]

    return params, validate, ready


def cutout_illustrations(
    items, *, model: str = CUTOUT_MODEL, alpha_matting: bool = False, timeout: float = CUTOUT_TIMEOUT,
    runner=run_bounded, repo: Path = REPO_ROOT, cache_dir: Path | None = None,
) -> list["PostprocessResult | PostprocessError"]:
    """Cut out several ``(src, out)`` pairs with one rembg process (one model load per video).

    Returns one entry per pair, in order: a :class:`PostprocessResult` or the
    :class:`PostprocessError` for that pair. Cache hits never start the tool; a failure of one
    image never discards the others, and the source files are only ever read.
    """
    params, validate, ready = _cutout_contract(model, alpha_matting, repo)
    cache = (cache_dir if cache_dir is not None else postprocess_cache(repo)) / "cutout"
    results: list = []
    jobs: list[tuple[int, _Job]] = []
    for index, (src, out) in enumerate(items):
        try:
            job = _prepare_job("cutout", Path(src), Path(out), model, params, validate, cache)
        except PostprocessError as error:
            results.append(error)
            continue
        if job.receipt is not None:
            results.append(_deliver(job, "cutout", job.receipt, True))
        else:
            results.append(None)
            jobs.append((index, job))
    if not jobs:
        return results
    python = imgtools_python(repo)
    missing = ([] if python.is_file() else [str(python)]) + ready()
    if missing:
        error = PostprocessError("missing_tool", f"Thiếu công cụ cutout: {', '.join(missing)}. Xem tools/imgtools/README.md.")
        for index, _ in jobs:
            results[index] = error
        return results
    total_timeout = timeout + CUTOUT_BATCH_PER_IMAGE_TIMEOUT * len(jobs)
    cache.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".cutout-batch-", dir=cache) as temporary:
        staged = {index: Path(temporary) / f"{index:04d}.png" for index, _ in jobs}
        batch = Path(temporary) / "batch.json"
        batch.write_text(json.dumps([{"input": str(job.src), "output": str(staged[index])} for index, job in jobs],
                                    ensure_ascii=False), encoding="utf-8")
        argv = [
            str(python), "-X", "utf8", str(REPO_ROOT / "tools/imgtools/cutout.py"), "--batch", str(batch),
            "--model", model, "--models-dir", str(rembg_models(repo)),
        ] + (["--alpha-matting"] if alpha_matting else [])
        try:
            completed = runner(argv, timeout=total_timeout, shell=False, check=False, capture_output=True, text=True,
                               encoding="utf-8", errors="replace",
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired as error:
            failure = PostprocessError("timeout", f"cutout quá {total_timeout}s; giữ ảnh gốc. "
                                       f"{timeout_diagnostic(error)[-1000:]}")
            for index, _ in jobs:
                results[index] = failure
            return results
        except OSError as error:
            failure = PostprocessError("missing_tool", f"Không chạy được cutout: {error}")
            for index, _ in jobs:
                results[index] = failure
            return results
        output = f"{completed.stdout or ''}\n{completed.stderr or ''}"
        if completed.returncode:
            code = _classify(completed.returncode, output)
            failure = PostprocessError(code, f"cutout thất bại ({code}, exit {completed.returncode}); giữ ảnh gốc. "
                                       f"{output.strip()[-2000:]}")
            for index, _ in jobs:
                results[index] = failure
            return results
        reports = _json_lines_by_output(completed.stdout)
        for index, job in jobs:
            report = reports.get(str(staged[index]), {})
            if report.get("error") or not staged[index].is_file():
                message = report.get("error") or "công cụ không ghi ảnh ra"
                code = "out_of_memory" if _OUT_OF_MEMORY.search(str(message)) else "failed"
                results[index] = PostprocessError(code, f"cutout thất bại ({code}) cho {job.src.name}; giữ ảnh gốc. "
                                                  f"{str(message)[-1000:]}")
                continue
            try:
                receipt = _store_staged(job, "cutout", model, params, staged[index], validate, report)
            except PostprocessError as error:
                results[index] = error
                continue
            results[index] = _deliver(job, "cutout", receipt, False)
    return results


def _json_lines_by_output(text: str) -> dict[str, dict]:
    reports = {}
    for line in (text or "").splitlines():
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict) and isinstance(value.get("output"), str):
            reports[value["output"]] = value
    return reports


def recipe_key(kind: str, source_sha256: str, model: str, params: dict) -> str:
    payload = [kind, RECIPE_VERSION, source_sha256, model, params]
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def receipt_path(image: Path, kind: str) -> Path:
    # <name>.cutout.png -> <name>.cutout.json (not <name>.cutout.cutout.json).
    stem = image.stem.removesuffix(f".{kind}")
    return image.with_name(f"{stem}.{kind}.json")


def _sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _open_png(path: Path) -> Image.Image:
    with Image.open(path) as image:
        if image.format != "PNG":
            raise ValueError(f"{path.name} is not a PNG")
        image.verify()
    image = Image.open(path)
    image.load()
    return image


def _write_atomic(target: Path, write) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".imgtools-", dir=target.parent) as temporary:
        staged = Path(temporary) / target.name
        write(staged)
        os.replace(staged, target)


def _read_cache(cached: Path, key: str, source_size, validate) -> dict | None:
    try:
        receipt = json.loads(receipt_path(cached, "receipt").read_text(encoding="utf-8"))
        if receipt.get("recipe_sha256") != key or receipt.get("sha256") != _sha256(cached):
            return None
        with _open_png(cached) as image:
            validate(source_size, image)
        return receipt
    except (OSError, ValueError, SyntaxError, TypeError, AttributeError, Image.DecompressionBombError):
        return None


def _last_json_line(text: str) -> dict:
    for line in reversed((text or "").strip().splitlines()):
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    return {}


def _classify(returncode: int, output: str) -> str:
    if _OUT_OF_MEMORY.search(output):
        return "out_of_memory"
    if "missing_tool:" in output:
        return "missing_tool"
    if returncode == 3 or output.lstrip().startswith("timeout:"):
        return "timeout"
    return "failed"


def _postprocess(kind, src, out, model, params, build_argv, validate, ready, *, timeout, runner, repo, cache_dir):
    cache = (cache_dir if cache_dir is not None else postprocess_cache(repo)) / kind
    job = _prepare_job(kind, src, out, model, params, validate, cache)
    receipt = job.receipt
    hit = receipt is not None
    if not hit:
        python = imgtools_python(repo)
        missing = ([] if python.is_file() else [str(python)]) + ready()
        if missing:
            raise PostprocessError("missing_tool", f"Thiếu công cụ {kind}: {', '.join(missing)}. "
                                   "Xem tools/imgtools/README.md.")
        cache.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix=f".{kind}-", dir=cache) as temporary:
            staged = Path(temporary) / "out.png"
            try:
                completed = runner(build_argv(src, staged), timeout=timeout, shell=False, check=False,
                                   capture_output=True, text=True, encoding="utf-8", errors="replace",
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except subprocess.TimeoutExpired as error:
                raise PostprocessError("timeout", f"{kind} quá {timeout}s; giữ ảnh gốc. "
                                       f"{timeout_diagnostic(error)[-1000:]}") from error
            except OSError as error:
                raise PostprocessError("missing_tool", f"Không chạy được {kind}: {error}") from error
            output = f"{completed.stdout or ''}\n{completed.stderr or ''}"
            if completed.returncode:
                code = _classify(completed.returncode, output)
                raise PostprocessError(code, f"{kind} thất bại ({code}, exit {completed.returncode}); giữ ảnh gốc. "
                                       f"{output.strip()[-2000:]}")
            receipt = _store_staged(job, kind, model, params, staged, validate, _last_json_line(completed.stdout))
    return _deliver(job, kind, receipt, hit)


@dataclass
class _Job:
    src: Path
    out: Path
    source_size: tuple[int, int]
    source_sha: str
    key: str
    cached: Path
    receipt: dict | None


def _prepare_job(kind, src, out, model, params, validate, cache: Path) -> _Job:
    if not src.is_file():
        raise PostprocessError("failed", f"Ảnh gốc không tồn tại: {src}")
    if out.resolve() == src.resolve():
        raise ValueError("Output must differ from the source; the original image is never overwritten")
    try:
        with _open_png(src) as image:
            source_size = image.size
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as error:
        raise PostprocessError("failed", f"Ảnh gốc không đọc được như PNG: {error}") from error
    source_sha = _sha256(src)
    key = recipe_key(kind, source_sha, model, params)
    cached = cache / f"{key}.png"
    return _Job(src, out, source_size, source_sha, key, cached, _read_cache(cached, key, source_size, validate))


def _store_staged(job: _Job, kind, model, params, staged: Path, validate, report: dict) -> dict:
    """Validate a freshly written tool output and move it into the cache with its receipt."""
    try:
        with _open_png(staged) as image:
            validate(job.source_size, image)
            output_size = list(image.size)
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as error:
        raise PostprocessError("invalid_output", f"{kind} trả ảnh không hợp lệ; giữ ảnh gốc: {error}") from error
    receipt = {
        "kind": kind, "recipe_sha256": job.key, "recipe_version": RECIPE_VERSION,
        "sha256": _sha256(staged), "source_sha256": job.source_sha, "model": model, "params": params,
        "source_size": list(job.source_size), "output_size": output_size,
        "created_at": datetime.now(VIETNAM).isoformat(timespec="seconds"),
        "tool": {name: report[name] for name in sorted(report)
                 if name not in {"input_size", "output_size", "input", "output"}},
    }
    os.replace(staged, job.cached)
    _write_atomic(receipt_path(job.cached, "receipt"),
                  lambda path: path.write_text(json.dumps(receipt, ensure_ascii=False), encoding="utf-8"))
    return receipt


def _deliver(job: _Job, kind, receipt: dict, hit: bool) -> PostprocessResult:
    _write_atomic(job.out, lambda path: shutil.copyfile(job.cached, path))
    out_receipt = {**receipt, "source": job.src.name, "cache_hit": hit}
    _write_atomic(receipt_path(job.out, kind),
                  lambda path: path.write_text(json.dumps(out_receipt, ensure_ascii=False, indent=2), encoding="utf-8"))
    return PostprocessResult(job.out, out_receipt, hit)
