"""Build before/after QA sheets for upscaled and cut-out illustrations (Pillow only).

  python tools/imgtools/compare.py upscale --source in.png --out sheet.png \
      --variant x4plus=up1.png --variant anime=up2.png --region face:420,300,220,240
  python tools/imgtools/compare.py cutout --source in.png --cutout cut.png --out sheet.png \
      --region hair:340,230,300,260

Regions are given in source pixels. Upscale crops are shown 1:1 at the variants' scale next to
a plain Lanczos resize of the source (what zooming the original would show). Cutouts are
composited on the channel colours from profiles/brand.vi.yaml to expose halos.
"""

import argparse
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

BRAND = {"navy": "#12304A", "teal": "#18A6A6", "yellow": "#F4B942", "off_white": "#F7F4EC", "night": "#0A1C2E"}
LABEL_HEIGHT = 34


def _font(size: int = 20):
    for name in ("arial.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _region(text: str) -> tuple[str, tuple[int, int, int, int]]:
    name, box = text.split(":", 1)
    x, y, w, h = (int(part) for part in box.split(","))
    return name, (x, y, w, h)


def _labelled(image: Image.Image, label: str) -> Image.Image:
    tile = Image.new("RGB", (image.width, image.height + LABEL_HEIGHT), "white")
    tile.paste(image.convert("RGB"), (0, LABEL_HEIGHT))
    ImageDraw.Draw(tile).text((6, 6), label, fill="black", font=_font())
    return tile


def _grid(rows: list[list[Image.Image]], gap: int = 8) -> Image.Image:
    widths = [max(row[i].width for row in rows) for i in range(len(rows[0]))]
    heights = [max(tile.height for tile in row) for row in rows]
    sheet = Image.new("RGB", (sum(widths) + gap * (len(widths) + 1), sum(heights) + gap * (len(rows) + 1)), "#888888")
    y = gap
    for row, height in zip(rows, heights):
        x = gap
        for tile, width in zip(row, widths):
            sheet.paste(tile, (x, y))
            x += width + gap
        y += height + gap
    return sheet


def upscale_sheet(source: Path, variants: list[tuple[str, Path]], regions, out: Path) -> None:
    with Image.open(source) as original:
        original = original.convert("RGB")
    opened = [(name, Image.open(path).convert("RGB")) for name, path in variants]
    size = opened[0][1].size
    factor = size[0] / original.width
    baseline = original.resize(size, Image.LANCZOS)
    rows = []
    for region_name, (x, y, w, h) in regions:
        box = tuple(round(v * factor) for v in (x, y, x + w, y + h))
        row = [_labelled(baseline.crop(box), f"{region_name}: Lanczos (gốc)")]
        row += [_labelled(image.crop(box), name) for name, image in opened]
        rows.append(row)
    _grid(rows).save(out)


def _composite(cutout: Image.Image, colour: str) -> Image.Image:
    background = Image.new("RGBA", cutout.size, colour)
    return Image.alpha_composite(background, cutout).convert("RGB")


def cutout_sheet(source: Path, cutout_path: Path, regions, out: Path, preview_width: int = 960) -> None:
    cutout = Image.open(cutout_path).convert("RGBA")
    scale = preview_width / cutout.width
    preview = (preview_width, round(cutout.height * scale))
    rows = [[
        _labelled(Image.open(source).convert("RGB").resize(preview, Image.LANCZOS), "gốc"),
        _labelled(_composite(cutout, BRAND["navy"]).resize(preview, Image.LANCZOS), "trên navy #12304A"),
        _labelled(_composite(cutout, BRAND["teal"]).resize(preview, Image.LANCZOS), "trên teal #18A6A6"),
    ]]
    for region_name, (x, y, w, h) in regions:
        box = (x, y, x + w, y + h)
        rows.append([
            _labelled(_composite(cutout, colour).crop(box), f"{region_name} 100% · {name}")
            for name, colour in (("navy", BRAND["navy"]), ("yellow", BRAND["yellow"]), ("off_white", BRAND["off_white"]))
        ])
    _grid(rows).save(out)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    up = sub.add_parser("upscale")
    up.add_argument("--source", required=True, type=Path)
    up.add_argument("--variant", action="append", required=True, help="label=path.png")
    cut = sub.add_parser("cutout")
    cut.add_argument("--source", required=True, type=Path)
    cut.add_argument("--cutout", required=True, type=Path)
    for command in (up, cut):
        command.add_argument("--region", action="append", default=[], help="name:x,y,w,h in source pixels")
        command.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    regions = [_region(text) for text in args.region]
    args.out.parent.mkdir(parents=True, exist_ok=True)
    if args.mode == "upscale":
        variants = [(label, Path(path)) for label, path in (item.split("=", 1) for item in args.variant)]
        upscale_sheet(args.source, variants, regions, args.out)
    else:
        cutout_sheet(args.source, args.cutout, regions, args.out)
    print(args.out)


if __name__ == "__main__":
    main()
