#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "pillow>=11.0.0",
# ]
# ///
"""Compose side-by-side 2- or 3-column comparison sheets (PNG + HTML) for ui-benchmark-t3."""

from __future__ import annotations

import argparse
import base64
import html
import json
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont


def safe_label(text: str) -> str:
    return (
        text.replace("\u2014", "-")
        .replace("\u2013", "-")
        .replace("\u2192", "->")
        .replace("\u00b7", "·")
    )


def load_font(size: int) -> ImageFont.ImageFont:
    candidates = [
        "/usr/share/fonts/google-noto-sans-fonts/NotoSans-SemiBold.ttf",
        "/usr/share/fonts/google-noto-sans-fonts/NotoSans-Regular.ttf",
        "/usr/share/fonts/google-noto/NotoSans-SemiBold.ttf",
        "/usr/share/fonts/google-noto/NotoSans-Regular.ttf",
        "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
    ]
    for path in candidates:
        if Path(path).is_file():
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
    return ImageFont.load_default(size=size)


def resolve_img(manifest_dir: Path, raw_path: str) -> Path:
    p = Path(raw_path)
    return p if p.is_absolute() else (manifest_dir / p)


def build_png(manifest: dict, manifest_dir: Path, output_png: Path, max_col_height: int) -> None:
    rows = manifest.get("rows", [])
    if not rows:
        raise ValueError("Manifest has no rows.")

    pad = 24
    col_gap = 20
    row_header_h = 44
    col_header_h = 34
    title_h = 56

    title_font = load_font(24)
    row_font = load_font(18)
    col_font = load_font(15)

    rendered_rows: list[tuple[str, list[tuple[str, Image.Image]]]] = []
    max_row_w = 0

    for row in rows:
        cols: list[tuple[str, Image.Image]] = []
        row_w = 0
        for col in row.get("columns", []):
            img_path = resolve_img(manifest_dir, col["path"])
            if not img_path.is_file():
                raise FileNotFoundError(f"Missing screenshot: {img_path}")
            im = Image.open(img_path).convert("RGB")
            scale = min(1.0, max_col_height / im.height)
            if scale < 1.0:
                im = im.resize((max(1, int(im.width * scale)), max(1, int(im.height * scale))), Image.Resampling.LANCZOS)
            cols.append((col.get("app", ""), im))
            row_w += im.width
        row_w += col_gap * max(0, len(cols) - 1)
        max_row_w = max(max_row_w, row_w)
        rendered_rows.append((row.get("label", row.get("id", "")), cols))

    canvas_w = max(720, max_row_w + pad * 2)
    canvas_h = pad + title_h
    for _, cols in rendered_rows:
        tallest = max((im.height for _, im in cols), default=0)
        canvas_h += row_header_h + col_header_h + tallest + pad

    canvas = Image.new("RGB", (canvas_w, canvas_h), (15, 17, 23))
    draw = ImageDraw.Draw(canvas)

    draw.text((pad, pad + 8), safe_label(manifest.get("title", "Ara Web vs T3 Code Benchmark")), fill=(242, 244, 248), font=title_font)

    y = pad + title_h
    for label, cols in rendered_rows:
        draw.line([(pad, y), (canvas_w - pad, y)], fill=(45, 50, 62), width=1)
        draw.text((pad, y + 12), safe_label(label), fill=(210, 218, 232), font=row_font)
        y += row_header_h

        x = pad
        tallest = max((im.height for _, im in cols), default=0)
        for app_name, im in cols:
            draw.text((x + 2, y + 6), safe_label(app_name), fill=(148, 163, 184), font=col_font)
            frame_y = y + col_header_h
            # Subtle 1px border around screenshot
            draw.rectangle(
                [x - 1, frame_y - 1, x + im.width, frame_y + im.height],
                outline=(52, 58, 72),
                width=1,
            )
            canvas.paste(im, (x, frame_y))
            x += im.width + col_gap
        y += col_header_h + tallest + pad

    output_png.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(output_png, format="PNG", optimize=True)


def build_html(manifest: dict, manifest_dir: Path, output_html: Path) -> None:
    parts = [
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>",
        f"<title>{html.escape(manifest.get('title', 'Benchmark'))}</title>",
        "<style>",
        "body{margin:0;padding:16px;font-family:var(--font-sans,system-ui,sans-serif);color:var(--foreground,#e6eaf2);}",
        "h2{font-size:15px;margin:20px 0 10px;padding-top:12px;border-top:1px solid var(--border,#2a3040);}",
        ".grid{display:grid;gap:12px;align-items:start;}",
        ".card{background:var(--card,#141821);border:1px solid var(--border,#2a3040);border-radius:var(--radius,10px);padding:10px;}",
        ".cap{font-size:12px;font-weight:600;color:var(--muted-foreground,#94a3b8);margin-bottom:8px;}",
        "img{display:block;width:100%;height:auto;border-radius:6px;}",
        "</style></head><body>",
    ]
    for row in manifest.get("rows", []):
        cols = row.get("columns", [])
        parts.append(f"<h2>{html.escape(row.get('label', row.get('id', '')))}</h2>")
        parts.append(f"<div class='grid' style='grid-template-columns:repeat({max(1, len(cols))},minmax(0,1fr));'>")
        for col in cols:
            img_path = resolve_img(manifest_dir, col["path"])
            b64 = base64.b64encode(img_path.read_bytes()).decode("ascii")
            parts.append(
                f"<div class='card'><div class='cap'>{html.escape(col.get('app', ''))}</div>"
                f"<img src='data:image/png;base64,{b64}' alt='{html.escape(col.get('app', ''))}'></div>"
            )
        parts.append("</div>")
    parts.append("</body></html>")
    output_html.parent.mkdir(parents=True, exist_ok=True)
    output_html.write_text("\n".join(parts), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="Render side-by-side PNG and HTML sheets for ui-benchmark-t3.")
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output-png", type=Path, required=True)
    parser.add_argument("--output-html", type=Path, default=None)
    parser.add_argument("--max-height", type=int, default=900, help="Max pixel height per screenshot tile in PNG.")
    args = parser.parse_args()

    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    manifest_dir = args.manifest.parent
    build_png(manifest, manifest_dir, args.output_png, max_col_height=args.max_height)
    print(f"Wrote {args.output_png}")
    if args.output_html:
        build_html(manifest, manifest_dir, args.output_html)
        print(f"Wrote {args.output_html}")


if __name__ == "__main__":
    main()
