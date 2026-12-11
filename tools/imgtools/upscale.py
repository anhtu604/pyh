"""Upscale one PNG with the official realesrgan-ncnn-vulkan binary; print one JSON line.

Run with cache/imgtools-venv python:
  python tools/imgtools/upscale.py --input in.png --output out.png [--model realesr-animevideov3]
"""

import argparse
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import CREATE_NO_WINDOW, GpuMemoryPoller, Timer, emit, fail

# Native scales shipped in the official 20220424 Windows release.
MODEL_SCALES = {
    "realesrgan-x4plus": (4,),
    "realesrgan-x4plus-anime": (4,),
    "realesr-animevideov3": (2, 3, 4),
}


def pick_scale(model: str, width: int, target_width: int) -> int:
    scales = MODEL_SCALES[model]
    for scale in scales:
        if width * scale >= target_width:
            return scale
    return scales[-1]


def model_files(models: Path, model: str, scale: int) -> tuple[Path, Path]:
    stem = f"{model}-x{scale}" if model == "realesr-animevideov3" else model
    return models / f"{stem}.param", models / f"{stem}.bin"


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--model", default="realesr-animevideov3", choices=sorted(MODEL_SCALES))
    parser.add_argument("--min-width", type=int, default=2560)
    parser.add_argument("--prescale-width", type=int, default=0,
                        help="Lanczos-downscale wider inputs to this width first (undo a crude pre-upscale); 0=off")
    parser.add_argument("--exe", required=True, type=Path)
    parser.add_argument("--models-dir", required=True, type=Path)
    parser.add_argument("--tile", type=int, default=0, help="0=auto; smaller tiles use less VRAM")
    parser.add_argument("--gpu", default="auto")
    parser.add_argument("--timeout", type=float, default=600)
    args = parser.parse_args(argv)

    if not args.exe.is_file():
        fail(f"missing_tool: realesrgan-ncnn-vulkan not found at {args.exe}")
    with Image.open(args.input) as source:
        source.load()
        has_alpha = "A" in source.getbands()
        image = source.convert("RGBA" if has_alpha else "RGB")
    width, height = image.size
    target_width = max(args.min_width, width)
    target_height = round(target_width * height / width)
    if args.prescale_width and width > args.prescale_width:
        work = image.resize((args.prescale_width, round(args.prescale_width * height / width)), Image.LANCZOS)
    else:
        work = image
    scale = pick_scale(args.model, work.width, target_width)
    param, weights = model_files(args.models_dir, args.model, scale)
    if not param.is_file() or not weights.is_file():
        fail(f"missing_tool: model files not found: {param.name}, {weights.name} in {args.models_dir}")

    with TemporaryDirectory(prefix="pyh-upscale-") as temporary, GpuMemoryPoller() as gpu, Timer() as timer:
        staged_in, staged_out = Path(temporary) / "in.png", Path(temporary) / "out.png"
        work.save(staged_in)
        command = [
            str(args.exe), "-i", str(staged_in), "-o", str(staged_out), "-n", args.model,
            "-s", str(scale), "-m", str(args.models_dir), "-t", str(args.tile), "-f", "png",
        ]
        if args.gpu != "auto":
            command += ["-g", args.gpu]
        try:
            completed = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                       timeout=args.timeout, check=False, creationflags=CREATE_NO_WINDOW)
        except subprocess.TimeoutExpired:
            fail(f"timeout: realesrgan-ncnn-vulkan exceeded {args.timeout}s", code=3)
        log = (completed.stderr or "") + (completed.stdout or "")
        if completed.returncode or not staged_out.is_file():
            fail(f"realesrgan failed (exit {completed.returncode}): {log[-3000:]}")
        with Image.open(staged_out) as upscaled:
            upscaled.load()
            raw_size = upscaled.size
            result = upscaled.convert("RGBA" if has_alpha else "RGB")
        if result.size != (target_width, target_height):
            result = result.resize((target_width, target_height), Image.LANCZOS)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        result.save(args.output, format="PNG")

    emit({
        "tool": "realesrgan-ncnn-vulkan", "model": args.model, "scale": scale,
        "input_size": [width, height], "work_size": list(work.size), "raw_size": list(raw_size),
        "output_size": [target_width, target_height], "seconds": timer.seconds,
        "aspect_error": round(abs(target_width / target_height - width / height), 5),
        "lanczos_resize": raw_size != (target_width, target_height), "tile": args.tile,
        **gpu.report(),
    })


if __name__ == "__main__":
    main()
