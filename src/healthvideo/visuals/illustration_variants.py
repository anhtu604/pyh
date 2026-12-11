"""3D.57 r2: sharpened (``.hd.png``) and cut-out (``.cutout.png``) side images for selected illustrations.

The reviewed illustration stays the source of truth: its bytes, sha256, provenance, visual
review and gate hashes never change. Side images live next to it, each with a receipt that
binds it to the exact source bytes (``source_sha256``). Rendering uses a side image only when
that binding still holds, otherwise the original. Any post-processing failure is a warning.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from PIL import Image

from healthvideo.domain.asset_manifest import AssetKind
from healthvideo.process import run_bounded
from healthvideo.storage.files import read_yaml, sha256_file
from healthvideo.visuals import postprocess
from healthvideo.visuals.postprocess import PostprocessError, receipt_path

REPO_ROOT = Path(__file__).resolve().parents[3]
SETTINGS_PATH = Path("profiles/illustration.yaml")
HD_SUFFIX = ".hd.png"
CUTOUT_SUFFIX = ".cutout.png"
# Cutouts that keep almost nothing or almost everything did not separate a subject.
MIN_ALPHA_COVERAGE = 0.02
MAX_ALPHA_COVERAGE = 0.95
CUTOUT_PREVIEW = "reviews/visual/cutout-preview.png"
PREVIEW_NAVY = "#12304A"
PREVIEW_TILE = (640, 360)


@dataclass(frozen=True)
class PostprocessSettings:
    upscale_enabled: bool = False
    upscale_model: str = postprocess.UPSCALE_MODEL
    min_width: int = 2560
    cutout_enabled: bool = False
    cutout_model: str = postprocess.CUTOUT_MODEL

    @property
    def enabled(self) -> bool:
        return self.upscale_enabled or self.cutout_enabled


def load_postprocess_settings(root: Path = REPO_ROOT) -> PostprocessSettings:
    """Read ``postprocess`` from ``profiles/illustration.yaml``; a missing block means off."""
    path = root / SETTINGS_PATH
    data = read_yaml(path) if path.is_file() else {}
    block = (data or {}).get("postprocess") or {}
    if not isinstance(block, Mapping):
        raise TypeError("profiles/illustration.yaml: postprocess phải là bảng upscale/cutout.")
    upscale = block.get("upscale") or {}
    cutout = block.get("cutout") or {}
    if not isinstance(upscale, Mapping) or not isinstance(cutout, Mapping):
        raise TypeError("profiles/illustration.yaml: postprocess.upscale/cutout phải là bảng.")
    unknown = (set(block) - {"upscale", "cutout"}) | (set(upscale) - {"enabled", "model", "min_width"}) | (
        set(cutout) - {"enabled", "model"})
    if unknown:
        raise ValueError(f"profiles/illustration.yaml: postprocess có khóa lạ: {', '.join(sorted(map(str, unknown)))}")
    settings = PostprocessSettings(
        upscale_enabled=upscale.get("enabled", False),
        upscale_model=upscale.get("model", postprocess.UPSCALE_MODEL),
        min_width=upscale.get("min_width", 2560),
        cutout_enabled=cutout.get("enabled", False),
        cutout_model=cutout.get("model", postprocess.CUTOUT_MODEL),
    )
    if type(settings.upscale_enabled) is not bool or type(settings.cutout_enabled) is not bool:
        raise ValueError("profiles/illustration.yaml: postprocess.*.enabled phải là true/false.")
    if settings.upscale_model not in postprocess.UPSCALE_MODELS:
        raise ValueError(f"profiles/illustration.yaml: model làm nét lạ: {settings.upscale_model}")
    if settings.cutout_model not in postprocess.CUTOUT_MODELS:
        raise ValueError(f"profiles/illustration.yaml: model tách nền lạ: {settings.cutout_model}")
    if type(settings.min_width) is not int or settings.min_width <= 0:
        raise ValueError("profiles/illustration.yaml: postprocess.upscale.min_width phải là số nguyên dương.")
    return settings


def hd_path(path: Path) -> Path:
    return path.with_name(f"{path.stem}{HD_SUFFIX}")


def cutout_path(path: Path) -> Path:
    return path.with_name(f"{path.stem}{CUTOUT_SUFFIX}")


def variant_relative(relative: str, suffix: str) -> str:
    """``assets/illustrations/x.png`` -> ``assets/illustrations/x<suffix>``."""
    path = PurePosixPath(relative)
    return path.with_name(f"{path.stem}{suffix}").as_posix()


def alpha_coverage(path: Path) -> float:
    """Share of pixels at least half opaque (same measure the cutout tool reports)."""
    with Image.open(path) as image:
        if image.mode != "RGBA":
            return 1.0
        histogram = image.getchannel("A").histogram()
        return sum(histogram[128:]) / (image.width * image.height)


def coverage_ok(coverage: float) -> bool:
    return MIN_ALPHA_COVERAGE <= coverage <= MAX_ALPHA_COVERAGE


@dataclass
class PostprocessReport:
    hd: list[str] = field(default_factory=list)
    cutout: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _illustrations(assets: Iterable[Any]) -> list[Any]:
    return [asset for asset in assets if asset.kind is AssetKind.ILLUSTRATION]


def postprocess_illustrations(
    root: Path, assets: Iterable[Any], *, settings: PostprocessSettings, runner=run_bounded,
    repo: Path = REPO_ROOT, cache_dir: Path | None = None, log: Callable[[str], None] | None = None,
) -> PostprocessReport:
    """Write side images for the selected illustrations of one video; never raise for tool failures.

    Upscale runs per image (light, ~2 s); cutout runs once for every ``cutout: true`` asset of the
    video so birefnet loads one time. Callers hold the GPU lock.
    """
    report = PostprocessReport()

    def warn(message: str) -> None:
        report.warnings.append(message)
        if log is not None:
            log(message)

    selected = [asset for asset in _illustrations(assets) if (root / asset.path).is_file()]
    if settings.upscale_enabled:
        for asset in selected:
            source = root / asset.path
            try:
                postprocess.upscale_illustration(
                    source, hd_path(source), min_width=settings.min_width, model=settings.upscale_model,
                    runner=runner, repo=repo, cache_dir=cache_dir,
                )
            except PostprocessError as error:
                warn(f"Làm nét {asset.path} lỗi ({error.code}); dùng ảnh gốc. {error}"[:600])
                continue
            report.hd.append(asset.path)
    flagged = [asset for asset in selected if getattr(asset, "cutout", False)]
    if settings.cutout_enabled and flagged:
        pairs = [(root / asset.path, cutout_path(root / asset.path)) for asset in flagged]
        results = postprocess.cutout_illustrations(
            pairs, model=settings.cutout_model, runner=runner, repo=repo, cache_dir=cache_dir,
        )
        for asset, (_, out), result in zip(flagged, pairs, results, strict=True):
            if isinstance(result, PostprocessError):
                warn(f"Tách nền {asset.path} lỗi ({result.code}); dùng ảnh gốc. {result}"[:600])
                continue
            coverage = alpha_coverage(out)
            if not coverage_ok(coverage):
                out.unlink(missing_ok=True)
                receipt_path(out, "cutout").unlink(missing_ok=True)
                warn(f"Tách nền {asset.path} bị bỏ: alpha_coverage {coverage:.1%} ngoài "
                     f"{MIN_ALPHA_COVERAGE:.0%}–{MAX_ALPHA_COVERAGE:.0%}; dùng ảnh gốc.")
                continue
            report.cutout.append(asset.path)
    try:
        write_cutout_preview(root, [cutout_path(root / path) for path in report.cutout])
    except OSError as error:
        warn(f"Không ghi được ảnh xem trước tách nền: {error}")
    return report


def write_cutout_preview(root: Path, cutouts: list[Path]) -> Path | None:
    """Place accepted cutouts on channel navy so a reviewer sees halos/missing parts at a glance."""
    target = root / CUTOUT_PREVIEW
    if not cutouts:
        target.unlink(missing_ok=True)
        return None
    columns = min(2, len(cutouts))
    rows = (len(cutouts) + columns - 1) // columns
    tile_w, tile_h = PREVIEW_TILE
    sheet = Image.new("RGB", (columns * tile_w, rows * tile_h), PREVIEW_NAVY)
    for index, path in enumerate(cutouts):
        with Image.open(path) as image:
            tile = image.convert("RGBA")
            tile.thumbnail(PREVIEW_TILE)
            x = (index % columns) * tile_w + (tile_w - tile.width) // 2
            y = (index // columns) * tile_h + (tile_h - tile.height) // 2
            sheet.paste(tile, (x, y), tile)
    target.parent.mkdir(parents=True, exist_ok=True)
    staged = target.with_name(f".{target.name}.tmp")
    sheet.save(staged, format="PNG")
    staged.replace(target)
    return target


def _bound_variant(source_sha: str, image: Path, kind: str) -> str | None:
    """Return the side image sha256 when its receipt binds it to the current source bytes."""
    try:
        receipt = json.loads(receipt_path(image, kind).read_text(encoding="utf-8"))
        digest = sha256_file(image)
    except (OSError, ValueError):
        return None
    if not isinstance(receipt, dict) or receipt.get("kind") != kind:
        return None
    if receipt.get("source_sha256") != source_sha or receipt.get("sha256") != digest:
        return None
    return digest


def select_illustration_variants(
    root: Path, assets: Iterable[Any], *, settings: PostprocessSettings,
) -> dict[str, dict[str, str]]:
    """Map each illustration path to the side images Remotion may use instead of it.

    ``hd`` only when its receipt's ``source_sha256`` matches the current original; ``cutout``
    only for ``cutout: true`` assets whose cutout is also bound and passes the alpha QA.
    """
    variants: dict[str, dict[str, str]] = {}
    for asset in _illustrations(assets):
        source = root / asset.path
        if not source.is_file():
            continue
        source_sha = sha256_file(source)
        entry: dict[str, str] = {}
        if settings.upscale_enabled:
            digest = _bound_variant(source_sha, hd_path(source), "upscale")
            if digest is not None:
                entry.update(hd=variant_relative(asset.path, HD_SUFFIX), hd_sha256=digest)
        if settings.cutout_enabled and getattr(asset, "cutout", False):
            image = cutout_path(source)
            digest = _bound_variant(source_sha, image, "cutout")
            try:
                accepted = digest is not None and coverage_ok(alpha_coverage(image))
            except OSError:
                accepted = False
            if accepted:
                entry.update(cutout=variant_relative(asset.path, CUTOUT_SUFFIX), cutout_sha256=digest)
        if entry:
            variants[asset.path] = entry
    return variants


def variant_files(variants: Mapping[str, Mapping[str, str]]) -> dict[str, str]:
    """``{relative side image: sha256}`` for staging and verification."""
    files = {}
    for entry in variants.values():
        for kind in ("hd", "cutout"):
            if kind in entry:
                files[entry[kind]] = entry[f"{kind}_sha256"]
    return files
