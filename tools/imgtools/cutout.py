"""Cut out the foreground of one PNG with rembg; write an RGBA PNG and print one JSON line.

Run with cache/imgtools-venv python:
  python tools/imgtools/cutout.py --input in.png --output out.png --models-dir cache/models/rembg
"""

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import GpuMemoryPoller, Timer, emit, fail

SOLID, CLEAR = 250, 4
MODELS = ("isnet-general-use", "u2net", "birefnet-general", "birefnet-general-lite", "isnet-anime")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--model", default="birefnet-general", choices=MODELS)
    parser.add_argument("--models-dir", required=True, type=Path)
    parser.add_argument("--cpu", action="store_true", help="Force CPUExecutionProvider")
    parser.add_argument("--alpha-matting", action="store_true", help="Refine edges with pymatting (slower)")
    parser.add_argument("--post-process-mask", action="store_true")
    args = parser.parse_args(argv)

    # rembg reads U2NET_HOME at import time; weights must live under cache/models/rembg.
    os.environ["U2NET_HOME"] = str(args.models_dir)
    args.models_dir.mkdir(parents=True, exist_ok=True)
    import onnxruntime

    if not args.cpu and hasattr(onnxruntime, "preload_dlls"):
        onnxruntime.preload_dlls()  # CUDA/cuDNN DLLs from the nvidia-* wheels in this venv
    from PIL import Image
    from rembg import new_session, remove

    providers = ["CPUExecutionProvider"] if args.cpu else ["CUDAExecutionProvider", "CPUExecutionProvider"]
    with Image.open(args.input) as source:
        source.load()
        image = source.convert("RGB")
    with GpuMemoryPoller() as gpu, Timer() as timer:
        try:
            session = new_session(args.model, providers=providers)
        except Exception as error:  # noqa: BLE001 - surface any loader failure as a clean diagnostic
            fail(f"rembg session failed for {args.model}: {type(error).__name__}: {error}")
        used = list(session.inner_session.get_providers())
        if not args.cpu and used[:1] != ["CUDAExecutionProvider"]:
            sys.stderr.write(f"warning: CUDA provider unavailable, running on {used}\n")
        with Timer() as infer:
            result = remove(image, session=session, alpha_matting=args.alpha_matting,
                            post_process_mask=args.post_process_mask)
        result = result.convert("RGBA")
        # rembg scales the mask to 0..254 for solid foreground; snap near-solid/near-clear values so
        # the figure is fully opaque and the background fully clear when composited.
        result.putalpha(result.getchannel("A").point(lambda v: 255 if v >= SOLID else 0 if v <= CLEAR else v))
        args.output.parent.mkdir(parents=True, exist_ok=True)
        result.save(args.output, format="PNG")
    alpha = result.getchannel("A")
    histogram = alpha.histogram()
    total = result.width * result.height
    emit({
        "tool": "rembg", "model": args.model, "providers": used, "alpha_matting": args.alpha_matting,
        "input_size": list(image.size), "output_size": list(result.size),
        "seconds": timer.seconds, "inference_seconds": infer.seconds,
        "alpha_coverage": round(sum(histogram[128:]) / total, 4),
        "alpha_partial": round(sum(histogram[1:255]) / total, 4),
        **gpu.report(),
    })


if __name__ == "__main__":
    main()
