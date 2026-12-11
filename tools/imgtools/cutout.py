"""Cut out the foreground of PNGs with rembg; write RGBA PNGs and print one JSON line per image.

Run with cache/imgtools-venv python:
  python tools/imgtools/cutout.py --input in.png --output out.png --models-dir cache/models/rembg
  python tools/imgtools/cutout.py --batch batch.json --models-dir cache/models/rembg

``batch.json`` is a list of ``{"input": ..., "output": ...}``; the model loads once for the whole
batch (birefnet takes 5-18 s cold, ~1.3 s per image after that). A failing image prints a JSON
line with ``error`` and the batch continues; only a model/session failure exits non-zero.
"""

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import GpuMemoryPoller, Timer, emit, fail

SOLID, CLEAR = 250, 4
MODELS = ("isnet-general-use", "u2net", "birefnet-general", "birefnet-general-lite", "isnet-anime")


def _cut(session, remove, Image, source: Path, output: Path, args) -> dict:
    with Image.open(source) as opened:
        opened.load()
        image = opened.convert("RGB")
    with Timer() as infer:
        result = remove(image, session=session, alpha_matting=args.alpha_matting,
                        post_process_mask=args.post_process_mask)
    result = result.convert("RGBA")
    # rembg scales the mask to 0..254 for solid foreground; snap near-solid/near-clear values so
    # the figure is fully opaque and the background fully clear when composited.
    result.putalpha(result.getchannel("A").point(lambda v: 255 if v >= SOLID else 0 if v <= CLEAR else v))
    output.parent.mkdir(parents=True, exist_ok=True)
    result.save(output, format="PNG")
    histogram = result.getchannel("A").histogram()
    total = result.width * result.height
    return {
        "input_size": list(image.size), "output_size": list(result.size), "inference_seconds": infer.seconds,
        "alpha_coverage": round(sum(histogram[128:]) / total, 4),
        "alpha_partial": round(sum(histogram[1:255]) / total, 4),
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--batch", type=Path, help="JSON list of {input, output}; one model load")
    parser.add_argument("--model", default="birefnet-general", choices=MODELS)
    parser.add_argument("--models-dir", required=True, type=Path)
    parser.add_argument("--cpu", action="store_true", help="Force CPUExecutionProvider")
    parser.add_argument("--alpha-matting", action="store_true", help="Refine edges with pymatting (slower)")
    parser.add_argument("--post-process-mask", action="store_true")
    args = parser.parse_args(argv)
    if args.batch is None and (args.input is None or args.output is None):
        parser.error("--input and --output are required unless --batch is given")
    if args.batch is not None:
        try:
            items = [(Path(row["input"]), Path(row["output"]))
                     for row in json.loads(args.batch.read_text(encoding="utf-8"))]
        except (OSError, ValueError, TypeError, KeyError) as error:
            fail(f"invalid batch file {args.batch}: {error}")
    else:
        items = [(args.input, args.output)]

    # rembg reads U2NET_HOME at import time; weights must live under cache/models/rembg.
    os.environ["U2NET_HOME"] = str(args.models_dir)
    args.models_dir.mkdir(parents=True, exist_ok=True)
    import onnxruntime

    if not args.cpu and hasattr(onnxruntime, "preload_dlls"):
        onnxruntime.preload_dlls()  # CUDA/cuDNN DLLs from the nvidia-* wheels in this venv
    from PIL import Image
    from rembg import new_session, remove

    providers = ["CPUExecutionProvider"] if args.cpu else ["CUDAExecutionProvider", "CPUExecutionProvider"]
    with GpuMemoryPoller() as gpu, Timer() as timer:
        try:
            session = new_session(args.model, providers=providers)
        except Exception as error:  # noqa: BLE001 - surface any loader failure as a clean diagnostic
            fail(f"rembg session failed for {args.model}: {type(error).__name__}: {error}")
        used = list(session.inner_session.get_providers())
        if not args.cpu and used[:1] != ["CUDAExecutionProvider"]:
            sys.stderr.write(f"warning: CUDA provider unavailable, running on {used}\n")
        reports = []
        for source, output in items:
            try:
                reports.append((source, output, _cut(session, remove, Image, source, output, args)))
            except Exception as error:  # noqa: BLE001 - one bad image must not drop the rest of the batch
                if args.batch is None:
                    fail(f"rembg failed for {source}: {type(error).__name__}: {error}")
                reports.append((source, output, {"error": f"{type(error).__name__}: {error}"}))
    common = {"tool": "rembg", "model": args.model, "providers": used, "alpha_matting": args.alpha_matting,
              "seconds": timer.seconds, "batch_size": len(items), **gpu.report()}
    for source, output, report in reports:
        emit({**common, "input": str(source), "output": str(output), **report})


if __name__ == "__main__":
    main()
