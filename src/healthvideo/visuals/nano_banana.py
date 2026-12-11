"""Generate and cache Nano Banana 3 illustrations through local OmniRoute."""

import base64
import json
import shutil
import time
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from PIL import Image, ImageOps

from healthvideo import omniroute
from healthvideo.domain.brand import BrandColors
from healthvideo.storage.files import (
    canonical_json_hash,
    read_yaml,
    sha256_file,
    write_text_atomic,
)
from healthvideo.storage.revision_lock import revision_lock
from healthvideo.visuals import flux
from healthvideo.workflows.incidents import Incident, RuntimeIncidentError, Target

MODEL_ID = "antigravity/gemini-nano-banana-3"
REPO_ROOT = Path(__file__).resolve().parents[3]
REQUEST_SIZE = "1792x1024"
RETRY_DELAYS = (5, 15, 45)
_CAPACITY = "no capacity available for model"
_ACCOUNT_BLOCK = "this service has been disabled in this account for violation of terms of service"


class IllustrationProviderBlocked(RuntimeError):
    def __init__(self, source: str = "OmniRoute") -> None:
        self.source = source
        super().__init__(f"Tài khoản tạo ảnh trên {source} bị khóa, cần đổi tài khoản.")


class _NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


urlopen = build_opener(ProxyHandler({}), _NoRedirects()).open


def styled_prompt(prompt: str, root: Path) -> str:
    brand = read_yaml(root / "profiles/brand.vi.yaml")
    colors = BrandColors.model_validate(brand["colors"]).model_dump()
    palette = ", ".join(f"{name.replace('_', ' ')} {value}" for name, value in colors.items())
    return (
        f"{prompt}\n\nPYH illustration style: flat hand-drawn artwork with navy outlines. "
        f"Brand palette: {palette}. Use an off-white background. "
        "Draw anatomically correct hands with five digits each, including the thumb. "
        "No text, letters, numbers, logos, or watermarks."
    )


def illustration_recipe_hash(
    prompt: str, width: int, height: int, seed: int, refs: tuple[Path, ...] = (),
) -> str:
    # The endpoint does not use reference images or a seed. Seed still partitions the cache.
    return _recipe_hash(styled_prompt(prompt, REPO_ROOT), width, height, seed)


def _recipe_hash(prompt: str, width: int, height: int, seed: int) -> str:
    return canonical_json_hash([prompt, width, height, seed, MODEL_ID, REQUEST_SIZE, "center-fit-v1"])


def generate_candidates(
    prompt: str, *, out_dir: Path, width: int, height: int, seed: int, generate=None,
    count: int = 3,
) -> tuple[Path, ...]:
    return flux.generate_candidates(
        prompt, out_dir=out_dir, width=width, height=height, seed=seed,
        generate=generate or generate_illustration, count=count,
    )


def _request_png(prompt: str) -> bytes:
    config, environment = omniroute.agent_environment(REPO_ROOT)
    key = environment["PYH_OMNIROUTE_API_KEY"]
    if any(ord(char) < 33 or ord(char) > 126 for char in key):
        raise ValueError("Khóa OmniRoute có ký tự không hợp lệ.")
    omniroute.ensure_ready(REPO_ROOT)
    request = Request(
        config.base_url.rstrip("/") + "/images/generations",
        data=json.dumps({"model": MODEL_ID, "prompt": prompt, "n": 1, "size": REQUEST_SIZE}).encode("utf-8"),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        method="POST",
    )
    for attempt in range(len(RETRY_DELAYS) + 1):
        try:
            with urlopen(request, timeout=90) as response:
                payload = json.load(response)
            error_message = str(payload.get("error", "")).casefold()
            if _ACCOUNT_BLOCK in error_message:
                raise IllustrationProviderBlocked()
            if _CAPACITY not in error_message:
                return base64.b64decode(payload["data"][0]["b64_json"], validate=True)
        except HTTPError as error:
            with error:
                body = error.read(65536).decode("utf-8", errors="replace").casefold()
            if error.code == 403 or _ACCOUNT_BLOCK in body:
                raise IllustrationProviderBlocked() from None
            if _CAPACITY not in body and error.code not in {408, 504}:
                raise RuntimeError(f"OmniRoute tạo ảnh thất bại (HTTP {error.code}).") from None
        except URLError as error:
            timed_out = isinstance(error.reason, TimeoutError)
            if not timed_out:
                raise ConnectionError("Không kết nối được với OmniRoute để tạo ảnh.") from None
        except TimeoutError:
            pass
        except (AttributeError, KeyError, IndexError, TypeError, ValueError):
            raise RuntimeError("OmniRoute trả dữ liệu ảnh không hợp lệ.") from None
        if attempt < len(RETRY_DELAYS):
            time.sleep(RETRY_DELAYS[attempt])
    raise RuntimeIncidentError(Incident(
        "", "produce", "illustration.provider_unavailable", Target(), "", "transient",
        "OmniRoute tạo ảnh hết công suất hoặc quá thời gian sau bốn lần gọi.",
    ))


def fit_png(source: Path | BytesIO, path: Path, width: int, height: int) -> None:
    with Image.open(source) as image:
        if image.format != "PNG":
            raise ValueError("Expected an illustration PNG")
        image.verify()
    if isinstance(source, BytesIO):
        source.seek(0)
    with Image.open(source) as image:
        ImageOps.fit(image.convert("RGB"), (width, height), Image.Resampling.LANCZOS).save(path)
    flux.validate_illustration_png(path, width, height)


def _cached_receipt(cached: Path, metadata: Path, recipe: str, width: int, height: int, seed: int) -> dict | None:
    try:
        flux.validate_illustration_png(cached, width, height)
        receipt = json.loads(metadata.read_text(encoding="utf-8"))
        if receipt == {
            "recipe_sha256": recipe, "sha256": sha256_file(cached), "model_id": MODEL_ID, "seed": seed,
        }:
            return receipt
    except (OSError, ValueError):
        pass
    return None


def generate_illustration(
    prompt: str, *, out: Path, width: int, height: int, seed: int, refs: tuple[Path, ...] = (),
    cache_dir: Path | None = None, before_generate=None,
) -> Path:
    if (not prompt.strip() or any(type(value) is not int or value <= 0 for value in (width, height))
            or type(seed) is not int or not 0 <= seed < 2**63):
        raise ValueError("Illustration needs a nonempty prompt, positive integer dimensions and a seed in [0, 2**63)")
    styled = styled_prompt(prompt, REPO_ROOT)
    recipe = _recipe_hash(styled, width, height, seed)
    cache = cache_dir if cache_dir is not None else REPO_ROOT / "cache/nano-banana"
    cached, metadata = cache / f"{recipe}.png", cache / f"{recipe}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    with revision_lock(cached, timeout=600):
        receipt = _cached_receipt(cached, metadata, recipe, width, height, seed)
        if receipt is None:
            with TemporaryDirectory(prefix=".nano-banana-", dir=cache) as temporary:
                generated = Path(temporary) / "image.png"
                if before_generate is not None:
                    before_generate()
                data = _request_png(styled)
                try:
                    fit_png(BytesIO(data), generated, width, height)
                except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
                    raise RuntimeError("OmniRoute không trả ảnh PNG hợp lệ.") from None
                receipt = {
                    "recipe_sha256": recipe, "sha256": sha256_file(generated), "model_id": MODEL_ID, "seed": seed,
                }
                generated.replace(cached)
                write_text_atomic(metadata, json.dumps(receipt))
        with TemporaryDirectory(prefix=".illustration-", dir=out.parent) as temporary:
            staged = Path(temporary) / "image.png"
            shutil.copyfile(cached, staged)
            staged.replace(out)
            if refs:
                receipt["refs_ignored"] = len(refs)
            write_text_atomic(out.with_suffix(".flux.json"), json.dumps(receipt))
    return out
