---
name: browser-demo-reel
description: >-
  Record live web UI walkthroughs in the T3 Code preview browser across desktop,
  mobile, and foldable viewports (including iPhone Duo postures), trim dead air,
  speed up wait intervals, and burn in a clean non-overlapping bottom annotation
  HUD bar to produce a crisp H.264 MP4 demo reel (and optional GIF only when asked).
---

# Browser Demo Reel

Use this skill when asked to record, edit, or annotate a live walkthrough of a web app using the T3 Code preview browser (`preview_*`) and `scripts/render_reel.py`.

## Workflow

### 1. Capture the Raw Walkthrough in T3 Preview

1. Call `preview_status` first. If no reusable tab exists, call `preview_open` (`target: { kind: "environment-port", port: <port> }` for local dev servers, or `url` for public pages).
2. Set the starting viewport with `preview_resize` and theme with `preview_set_appearance`:

   | Posture | `width` | `height` | Notes |
   | --- | ---: | ---: | --- |
   | **iPhone Duo — Folded Portrait** | `466` | `678` | Single-pane outer screen |
   | **iPhone Duo — Unfolded Split** | `890` | `626` | Two-pane split across fold |
   | **iPhone Duo — Folded Landscape** | `678` | `466` | Outer screen rotated |
   | **iPhone Duo — Unfolded Portrait** | `626` | `890` | Inner screen rotated |

3. Call `preview_recording_start(tabId=...)`.
4. Drive the app cleanly using `preview_snapshot` + `preview_act` (prefer `aria-ref` or semantic selectors over coordinates) and `preview_wait_for` for async/LLM completions.
5. Call `preview_resize` mid-recording whenever demonstrating live responsive or foldable posture transitions (no reload needed).
6. Call `preview_recording_stop(tabId=...)` to obtain the raw `.mp4` path, then close any tab you opened with `t3_preview_close(tabId=...)`.

### 2. Map Exact Cut Points Visually

Never guess timestamps. Generate a labeled contact sheet from the raw MP4 and inspect it with `read_file`:

```bash
uv run .agents/skills/browser-demo-reel/scripts/render_reel.py contact-sheet \
  --input /path/to/raw-recording.mp4 \
  --output /tmp/contact_sheet.png \
  --interval 8
```

Use `--timestamps 12,24,45,60` to zoom in around specific transitions.

### 3. Write a Declarative Segment Manifest

Create a JSON manifest (see `examples/manifest.json`) listing only the active beats—drop idle setup, build waits, and dead air.

#### Pacing & Typography Rules

- **Steady chapter captions:** Keep the *same* `step_label`, `title`, and `subtitle` across consecutive sub-clips of one chapter so the viewer has ~6–10 seconds to read it instead of flashing new text every 1.5 seconds.
- **Natural interactive speed:** Keep clicks, typing, and transitions at `1.0`–`1.8`×. Reserve `4.0`–`6.0`× timelapse strictly for idle LLM/network waits.
- **End-of-beat holds:** Set `hold_end` (`1.5`–`2.5` seconds) on every payoff reveal (rendered charts, tables, search results, forked state, folded layout) so the eye can absorb both the caption and the UI.
- **Dedicated bottom HUD bar:** Render annotations in a dark bottom strip *below* the video viewport (`pad` + `overlay`) rather than floating pills on top of the app so zero UI pixels are obscured.
- **Font-safe characters:** Stick to ASCII + middle dot (`·`), hyphens (`-`), and `x` (`890x626`, `5x Timelapse`). Avoid emoji or rare Unicode arrows (`⚡`, `→`, `⑂`) that render as missing-glyph `□` boxes in system Noto fonts.

### 4. Render the Annotated MP4 (and Visually Verify)

```bash
uv run .agents/skills/browser-demo-reel/scripts/render_reel.py render \
  --input /path/to/raw-recording.mp4 \
  --manifest /path/to/manifest.json \
  --output /path/to/demo-reel.mp4 \
  --verify-sheet /tmp/verify_sheet.png
```

- **MP4 only by default:** Do **not** export a GIF unless the user explicitly asks for one (pass `--gif /path/to/demo-reel.gif` only when requested).
- **Mandatory visual check:** Open the generated `--verify-sheet` PNG with `read_file` before delivering to confirm zero missing-glyph boxes, clean centering of narrow/folded viewports, and legible contrast.

## Technical Guardrails (Built Into `render_reel.py`)

- PEP 723 inline script metadata auto-provisions `imageio-ffmpeg` and `pillow` via `uv run` with zero system `ffmpeg` install or `pyproject.toml` changes.
- Uses fast input seeking (`-ss` and `-t` *before* `-i`) so multi-minute recordings render in seconds.
- Uses `overlay=0:0:eof_action=repeat` with a single static RGBA PNG per segment (never `-loop 1` without `-shortest`, which can hang).
- Encodes H.264 `yuv420p` with `-movflags +faststart` for instant playback across browsers, macOS, and iOS.
