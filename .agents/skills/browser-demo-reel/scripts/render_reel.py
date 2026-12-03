#!/usr/bin/env python3
# /// script
# requires-python = ">=3.12"
# dependencies = [
#   "imageio-ffmpeg>=0.6.0",
#   "pillow>=11.0.0",
# ]
# ///
"""Trim, speed-adjust, and annotate browser MP4 recordings into a crisp demo reel.

Run via:
    uv run .agents/skills/browser-demo-reel/scripts/render_reel.py ...
"""

from __future__ import annotations

import argparse
import importlib
import json
import re
import shutil
import subprocess
import tempfile
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

DEFAULT_FONT_SANS_CANDIDATES: tuple[str, ...] = (
    "/usr/share/fonts/google-noto-vf/NotoSans[wght].ttf",
    "/usr/share/fonts/adwaita-sans-fonts/AdwaitaSans-Regular.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/TTF/DejaVuSans.ttf",
)

DEFAULT_FONT_MONO_CANDIDATES: tuple[str, ...] = (
    "/usr/share/fonts/google-noto-vf/NotoSansMono[wght].ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    "/usr/share/fonts/TTF/DejaVuSansMono.ttf",
)

_HEX_RE = re.compile(r"^#?([0-9a-fA-F]{6})$")
_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")


@dataclass(frozen=True, slots=True)
class Segment:
    """One timed, speed-adjusted clip with bottom-bar annotation metadata."""

    start: float
    end: float
    speed: float
    step_label: str
    title: str
    subtitle: str
    accent: tuple[int, int, int]
    right_badge: str
    hold_end: float = 0.0

    @property
    def output_duration(self) -> float:
        return (self.end - self.start) / self.speed + self.hold_end


def _parse_accent(value: object) -> tuple[int, int, int]:
    if isinstance(value, str):
        match = _HEX_RE.match(value.strip())
        if match:
            hex_str = match.group(1)
            return (
                int(hex_str[0:2], 16),
                int(hex_str[2:4], 16),
                int(hex_str[4:6], 16),
            )
    if (
        isinstance(value, list | tuple)
        and len(value) == 3
        and all(isinstance(v, int) for v in value)
    ):
        return (int(value[0]), int(value[1]), int(value[2]))
    return (56, 189, 248)


def _find_font(candidates: Sequence[str]) -> str | None:
    for path in candidates:
        if Path(path).is_file():
            return path
    return None


def _load_font(
    candidates: Sequence[str], size: int, weight: int = 400
) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    font_path = _find_font(candidates)
    if font_path is None:
        return ImageFont.load_default()
    font = ImageFont.truetype(font_path, size)
    with suppress(Exception):
        font.set_variation_by_axes([weight, 100])
    return font


def _resolve_ffmpeg() -> str:
    """Return a usable `ffmpeg` executable from PATH or `imageio_ffmpeg`."""
    system_ffmpeg = shutil.which("ffmpeg")
    if system_ffmpeg:
        return system_ffmpeg
    try:
        mod = importlib.import_module("imageio_ffmpeg")
    except ModuleNotFoundError as exc:
        raise RuntimeError(
            "ffmpeg not found. Run this script via `uv run "
            ".agents/skills/browser-demo-reel/scripts/render_reel.py ...`."
        ) from exc
    exe = mod.get_ffmpeg_exe()
    if not isinstance(exe, str) or not exe:
        raise RuntimeError("imageio_ffmpeg did not return an ffmpeg executable path.")
    return exe


def _probe_duration(ffmpeg: str, video_path: Path) -> float:
    proc = subprocess.run(
        [ffmpeg, "-i", str(video_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    match = _DURATION_RE.search(proc.stderr)
    if not match:
        raise RuntimeError(f"Could not determine duration of {video_path}")
    hours, minutes, seconds = match.groups()
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def _load_manifest(
    manifest_path: Path,
) -> tuple[int, int, int, list[Segment]]:
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not isinstance(raw.get("segments"), list):
        raise ValueError(
            "Manifest JSON must be an object containing a 'segments' list."
        )
    width = int(raw.get("width", 1280))
    height = int(raw.get("height", 900))
    bar_height = int(raw.get("bar_height", 82))
    segments: list[Segment] = []
    for idx, entry in enumerate(raw["segments"], start=1):
        start = float(entry["start"])
        end = float(entry["end"])
        speed = float(entry.get("speed", 1.0))
        hold_end = float(entry.get("hold_end", 0.0))
        if end <= start:
            raise ValueError(f"Segment {idx}: end ({end}) must be > start ({start}).")
        if speed <= 0:
            raise ValueError(f"Segment {idx}: speed ({speed}) must be > 0.")
        if hold_end < 0:
            raise ValueError(f"Segment {idx}: hold_end ({hold_end}) must be >= 0.")
        segments.append(
            Segment(
                start=start,
                end=end,
                speed=speed,
                step_label=str(entry.get("step_label", f"{idx:02d}")),
                title=str(entry["title"]),
                subtitle=str(entry.get("subtitle", "")),
                accent=_parse_accent(entry.get("accent")),
                right_badge=str(entry.get("right_badge", "")),
                hold_end=hold_end,
            )
        )
    if not segments:
        raise ValueError("Manifest must contain at least one segment.")
    return width, height, bar_height, segments


def _render_hud_overlay(
    *,
    seg: Segment,
    width: int,
    video_height: int,
    bar_height: int,
    progress_frac: float,
    out_path: Path,
) -> None:
    full_height = video_height + bar_height
    img = Image.new("RGBA", (width, full_height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    f_step = _load_font(DEFAULT_FONT_MONO_CANDIDATES, 15, weight=700)
    f_title = _load_font(DEFAULT_FONT_SANS_CANDIDATES, 22, weight=700)
    f_sub = _load_font(DEFAULT_FONT_SANS_CANDIDATES, 15, weight=400)
    f_badge = _load_font(DEFAULT_FONT_MONO_CANDIDATES, 14, weight=600)

    r, g, b = seg.accent
    bar_y = video_height

    draw.rectangle([0, bar_y, width, full_height], fill=(9, 13, 20, 255))
    draw.line([0, bar_y, width, bar_y], fill=(36, 48, 71, 255), width=2)

    pill_x0, pill_y0 = 24, bar_y + 18
    sb = draw.textbbox((0, 0), seg.step_label, font=f_step)
    sw = sb[2] - sb[0]
    pill_w, pill_h = int(sw) + 28, 30
    draw.rounded_rectangle(
        [pill_x0, pill_y0, pill_x0 + pill_w, pill_y0 + pill_h],
        radius=15,
        fill=(r, g, b, 38),
        outline=(r, g, b, 190),
        width=2,
    )
    draw.text(
        (pill_x0 + 14, pill_y0 + 5),
        seg.step_label,
        font=f_step,
        fill=(r, g, b, 255),
    )

    text_x = pill_x0 + pill_w + 18
    draw.text((text_x, bar_y + 12), seg.title, font=f_title, fill=(241, 245, 249, 255))
    if seg.subtitle:
        draw.text(
            (text_x, bar_y + 42),
            seg.subtitle,
            font=f_sub,
            fill=(148, 163, 184, 255),
        )

    if seg.right_badge:
        rb = draw.textbbox((0, 0), seg.right_badge, font=f_badge)
        rw = rb[2] - rb[0]
        rpill_w, rpill_h = int(rw) + 26, 30
        rx0 = width - rpill_w - 24
        ry0 = bar_y + 22
        draw.rounded_rectangle(
            [rx0, ry0, rx0 + rpill_w, ry0 + rpill_h],
            radius=15,
            fill=(22, 30, 46, 255),
            outline=(51, 65, 85, 255),
            width=1,
        )
        draw.text(
            (rx0 + 13, ry0 + 6),
            seg.right_badge,
            font=f_badge,
            fill=(226, 232, 240, 255),
        )

    track_y = full_height - 5
    draw.rectangle([0, track_y, width, full_height], fill=(24, 33, 50, 255))
    fill_w = max(8, int(width * max(0.0, min(1.0, progress_frac))))
    draw.rectangle([0, track_y, fill_w, full_height], fill=(r, g, b, 255))

    img.save(out_path)


def cmd_contact_sheet(args: argparse.Namespace) -> None:
    ffmpeg = _resolve_ffmpeg()
    src = Path(args.input).expanduser().resolve()
    out = Path(args.output).expanduser().resolve()
    out.parent.mkdir(parents=True, exist_ok=True)

    duration = _probe_duration(ffmpeg, src)
    if args.timestamps:
        stamps = [float(x.strip()) for x in args.timestamps.split(",") if x.strip()]
    else:
        step = max(1.0, float(args.interval))
        stamps = []
        t = max(0.0, float(args.start))
        limit = (
            min(duration - 0.2, float(args.end))
            if args.end is not None
            else duration - 0.2
        )
        while t <= limit and len(stamps) < 32:
            stamps.append(round(t, 1))
            t += step

    thumbs: list[Image.Image] = []
    with tempfile.TemporaryDirectory(prefix="reel-sheet-") as tmp:
        tmp_dir = Path(tmp)
        for idx, t in enumerate(stamps):
            frame_path = tmp_dir / f"f_{idx:03d}.png"
            subprocess.run(
                [
                    ffmpeg,
                    "-y",
                    "-ss",
                    f"{t:.2f}",
                    "-i",
                    str(src),
                    "-vframes",
                    "1",
                    "-vf",
                    f"scale={args.thumb_width}:-1",
                    str(frame_path),
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            im = Image.open(frame_path).convert("RGB")
            draw = ImageDraw.Draw(im)
            label = f"t={t:.1f}s"
            draw.rectangle([4, 4, 82, 24], fill=(0, 0, 0))
            draw.text((10, 8), label, fill=(255, 230, 100))
            thumbs.append(im)

    if not thumbs:
        raise RuntimeError("No frames extracted for contact sheet.")
    cols = max(1, int(args.cols))
    rows = (len(thumbs) + cols - 1) // cols
    tw, th = thumbs[0].size
    sheet = Image.new("RGB", (cols * tw, rows * th), (15, 15, 20))
    for i, im in enumerate(thumbs):
        sheet.paste(im, ((i % cols) * tw, (i // cols) * th))
    sheet.save(out)
    print(f"Duration: {duration:.2f}s | Frames: {len(thumbs)} | Saved: {out}")


def cmd_render(args: argparse.Namespace) -> None:
    ffmpeg = _resolve_ffmpeg()
    src = Path(args.input).expanduser().resolve()
    manifest = Path(args.manifest).expanduser().resolve()
    out_mp4 = Path(args.output).expanduser().resolve()
    out_mp4.parent.mkdir(parents=True, exist_ok=True)

    vid_w, vid_h, bar_h, segments = _load_manifest(manifest)
    full_h = vid_h + bar_h
    total_dur = sum(seg.output_duration for seg in segments)

    with tempfile.TemporaryDirectory(prefix="reel-render-") as tmp:
        tmp_dir = Path(tmp)
        clip_paths: list[Path] = []
        elapsed = 0.0

        for idx, seg in enumerate(segments, start=1):
            elapsed += seg.output_duration
            overlay_path = tmp_dir / f"ov_{idx:02d}.png"
            _render_hud_overlay(
                seg=seg,
                width=vid_w,
                video_height=vid_h,
                bar_height=bar_h,
                progress_frac=elapsed / total_dur,
                out_path=overlay_path,
            )

            clip_path = tmp_dir / f"clip_{idx:02d}.mp4"
            clip_paths.append(clip_path)

            src_dur = seg.end - seg.start
            hold_filter = (
                f",tpad=stop_mode=clone:stop_duration={seg.hold_end:.2f}"
                if seg.hold_end > 0
                else ""
            )
            filter_complex = (
                f"[0:v]setpts=PTS/{seg.speed:.4f}{hold_filter},"
                f"scale={vid_w}:{vid_h}:force_original_aspect_ratio=decrease,"
                f"pad={vid_w}:{full_h}:(ow-iw)/2:(({vid_h})-ih)/2:color=#090d14[base];"
                f"[base][1:v]overlay=0:0:eof_action=repeat,fps=30,format=yuv420p[out]"
            )
            subprocess.run(
                [
                    ffmpeg,
                    "-y",
                    "-ss",
                    f"{seg.start:.2f}",
                    "-t",
                    f"{src_dur:.2f}",
                    "-i",
                    str(src),
                    "-i",
                    str(overlay_path),
                    "-filter_complex",
                    filter_complex,
                    "-map",
                    "[out]",
                    "-c:v",
                    "libx264",
                    "-preset",
                    "veryfast",
                    "-crf",
                    str(args.crf),
                    "-r",
                    "30",
                    str(clip_path),
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

        concat_file = tmp_dir / "concat.txt"
        concat_file.write_text(
            "\n".join(f"file '{p}'" for p in clip_paths) + "\n",
            encoding="utf-8",
        )
        subprocess.run(
            [
                ffmpeg,
                "-y",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(concat_file),
                "-c:v",
                "libx264",
                "-preset",
                "medium",
                "-crf",
                str(args.crf),
                "-pix_fmt",
                "yuv420p",
                "-movflags",
                "+faststart",
                str(out_mp4),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        final_dur = _probe_duration(ffmpeg, out_mp4)

        if args.gif:
            out_gif = Path(args.gif).expanduser().resolve()
            out_gif.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(
                [
                    ffmpeg,
                    "-y",
                    "-i",
                    str(out_mp4),
                    "-vf",
                    (
                        "fps=8,scale=640:-1:flags=lanczos,split[s0][s1];"
                        "[s0]palettegen=max_colors=128:stats_mode=diff[p];"
                        "[s1][p]paletteuse=dither=bayer:bayer_scale=3"
                    ),
                    "-loop",
                    "0",
                    str(out_gif),
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            print(f"GIF: {out_gif} ({out_gif.stat().st_size / 1_000_000:.2f} MB)")

        if args.verify_sheet:
            sheet_path = Path(args.verify_sheet).expanduser().resolve()
            sheet_path.parent.mkdir(parents=True, exist_ok=True)
            count = 6
            stamps = [round(final_dur * (i + 0.5) / count, 2) for i in range(count)]
            v_thumbs: list[Image.Image] = []
            for idx, t in enumerate(stamps):
                vp = tmp_dir / f"verify_{idx}.png"
                subprocess.run(
                    [
                        ffmpeg,
                        "-y",
                        "-ss",
                        f"{t:.2f}",
                        "-i",
                        str(out_mp4),
                        "-vframes",
                        "1",
                        "-vf",
                        "scale=480:-1",
                        str(vp),
                    ],
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                v_thumbs.append(Image.open(vp).convert("RGB"))
            tw, th = v_thumbs[0].size
            sheet = Image.new("RGB", (tw * 3, th * 2), (9, 13, 20))
            for i, im in enumerate(v_thumbs):
                sheet.paste(im, ((i % 3) * tw, (i // 3) * th))
            sheet.save(sheet_path)
            print(f"Verify sheet: {sheet_path}")

    print(
        f"MP4: {out_mp4} ({out_mp4.stat().st_size / 1_000_000:.2f} MB, "
        f"{final_dur:.2f}s, {vid_w}x{full_h})"
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="render_reel.py",
        description="Contact-sheet inspection and annotated MP4 editing for browser recordings.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    cs = sub.add_parser("contact-sheet", help="Extract a labeled timestamp grid PNG.")
    cs.add_argument("--input", required=True, help="Source MP4 recording path.")
    cs.add_argument("--output", required=True, help="Destination PNG path.")
    cs.add_argument(
        "--interval", type=float, default=8.0, help="Seconds between frames."
    )
    cs.add_argument("--start", type=float, default=0.0, help="Start offset in seconds.")
    cs.add_argument("--end", type=float, default=None, help="End offset in seconds.")
    cs.add_argument(
        "--timestamps", default="", help="Comma-separated exact timestamps."
    )
    cs.add_argument("--cols", type=int, default=4, help="Grid columns (default: 4).")
    cs.add_argument(
        "--thumb-width", type=int, default=356, help="Frame width in pixels."
    )
    cs.set_defaults(func=cmd_contact_sheet)

    rd = sub.add_parser("render", help="Render trimmed, annotated MP4 from a manifest.")
    rd.add_argument("--input", required=True, help="Source MP4 recording path.")
    rd.add_argument("--manifest", required=True, help="Segment manifest JSON path.")
    rd.add_argument("--output", required=True, help="Destination MP4 path.")
    rd.add_argument(
        "--crf", type=int, default=20, help="H.264 CRF quality (default: 20)."
    )
    rd.add_argument(
        "--verify-sheet", default="", help="Optional 6-frame verification PNG path."
    )
    rd.add_argument(
        "--gif", default="", help="Optional GIF output path (only when asked)."
    )
    rd.set_defaults(func=cmd_render)

    return parser


def main(argv: Sequence[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
