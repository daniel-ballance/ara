"""Cross-platform OS clipboard and pasted-file helpers for `ara-tui`.

Supports reading screenshots (images), copied file lists (Finder / Nautilus /
Dolphin / Explorer), and plain text from the OS clipboard across:
  - macOS (`osascript -l JavaScript` via AppKit `NSPasteboard` — zero extra deps)
  - Linux Wayland (`wl-paste`)
  - Linux X11 (`xclip`, with `xsel` text fallback)
  - Windows & WSL (`powershell.exe` / `powershell` + `System.Windows.Forms.Clipboard`)

Also parses local file paths / `file://` URIs delivered via terminal bracketed
paste (`events.Paste`) so Shift+Right-Click > Paste or drag-and-drop works too.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import unquote, urlparse
from uuid import uuid4

from ag_ui.core import (
    AudioInputContent,
    DocumentInputContent,
    ImageInputContent,
    InputContent,
    InputContentDataSource,
    TextInputContent,
    VideoInputContent,
)
from pydantic import BaseModel, Field

from ara.core.attachments import (
    MAX_ATTACHMENT_BYTES,
    MAX_TEXT_ATTACHMENT_BYTES,
    MODEL_NATIVE_IMAGE_MIMES,
    UserMessageContent,
    format_byte_size,
    normalize_mime_type,
)

AttachmentKind = Literal["image", "text", "document", "audio", "video"]

_COMMAND_TIMEOUT_S = 5.0
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")

_TEXT_EXTENSIONS: frozenset[str] = frozenset({
    ".txt", ".md", ".markdown", ".rst", ".py", ".pyi", ".ts", ".tsx", ".js",
    ".jsx", ".mjs", ".cjs", ".json", ".jsonl", ".yaml", ".yml", ".toml", ".ini",
    ".cfg", ".conf", ".env", ".csv", ".tsv", ".html", ".htm", ".css", ".scss",
    ".xml", ".svg", ".sql", ".sh", ".bash", ".zsh", ".fish", ".rs", ".go", ".c",
    ".h", ".cpp", ".hpp", ".java", ".kt", ".rb", ".php", ".swift", ".svelte",
    ".vue", ".dockerfile", ".makefile", ".log", ".diff", ".patch",
})

_TEXT_MIMES: frozenset[str] = frozenset({
    "application/json",
    "application/ld+json",
    "application/xml",
    "application/xhtml+xml",
    "application/javascript",
    "application/typescript",
    "application/yaml",
    "application/x-yaml",
    "application/toml",
    "application/sql",
    "application/x-sh",
    "image/svg+xml",
})

# JXA script using built-in macOS AppKit `NSPasteboard` to read files, images (converting
# TIFF screenshots cleanly to PNG), or plain text in a single subprocess call.
_MACOS_JXA_CLIPBOARD_SCRIPT = r"""
ObjC.import('AppKit');
ObjC.import('Foundation');

function readClipboard() {
  var pb = $.NSPasteboard.generalPasteboard;
  var typesObj = pb.types;
  var types = [];
  if (typesObj) {
    for (var i = 0; i < typesObj.count; i++) {
      types.push(ObjC.unwrap(typesObj.objectAtIndex(i)));
    }
  }

  // 1. Copied files from Finder / file managers
  var urls = pb.readObjectsForClassesOptions(
    $([$.NSURL]),
    $({ NSPasteboardURLReadingFileURLsOnlyKey: $(true) })
  );
  if (urls && urls.count > 0) {
    var paths = [];
    for (var j = 0; j < urls.count; j++) {
      var u = urls.objectAtIndex(j);
      if (u && u.isFileURL) {
        var p = ObjC.unwrap(u.path);
        if (p) paths.push(p);
      }
    }
    if (paths.length > 0) {
      return JSON.stringify({ kind: 'files', paths: paths });
    }
  }

  // 2. Direct PNG / JPEG / WebP / GIF image bytes
  var directTypes = [
    ['public.png', 'image/png'],
    ['public.jpeg', 'image/jpeg'],
    ['org.webmproject.webp', 'image/webp'],
    ['com.compuserve.gif', 'image/gif']
  ];
  for (var k = 0; k < directTypes.length; k++) {
    var uti = directTypes[k][0];
    var mime = directTypes[k][1];
    var rawData = pb.dataForType(uti);
    if (rawData && rawData.length > 0) {
      var b64 = ObjC.unwrap(rawData.base64EncodedStringWithOptions(0));
      return JSON.stringify({ kind: 'image', mime: mime, data: b64 });
    }
  }

  // 3. TIFF screenshots (macOS Cmd+Ctrl+Shift+4) -> convert to PNG via NSBitmapImageRep
  var tiffData = pb.dataForType('public.tiff');
  if (tiffData && tiffData.length > 0) {
    var rep = $.NSBitmapImageRep.imageRepWithData(tiffData);
    if (rep) {
      var pngData = rep.representationUsingTypeProperties($.NSBitmapImageFileTypePNG, $({}));
      if (pngData && pngData.length > 0) {
        var pngB64 = ObjC.unwrap(pngData.base64EncodedStringWithOptions(0));
        return JSON.stringify({ kind: 'image', mime: 'image/png', data: pngB64 });
      }
    }
  }

  // 4. Plain text
  var str = pb.stringForType($.NSPasteboardTypeString);
  if (str) {
    return JSON.stringify({ kind: 'text', text: ObjC.unwrap(str) });
  }
  return JSON.stringify({ kind: 'empty' });
}

readClipboard();
"""

_WINDOWS_PS_CLIPBOARD_SCRIPT = r"""
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
if ([System.Windows.Forms.Clipboard]::ContainsFileDropList()) {
  $list = @([System.Windows.Forms.Clipboard]::GetFileDropList())
  @{ kind = 'files'; paths = $list } | ConvertTo-Json -Compress
} elseif ([System.Windows.Forms.Clipboard]::ContainsImage()) {
  $img = [System.Windows.Forms.Clipboard]::GetImage()
  $ms = New-Object System.IO.MemoryStream
  $img.Save($ms, [System.Drawing.Imaging.ImageFormat]::Png)
  $b64 = [Convert]::ToBase64String($ms.ToArray())
  $ms.Dispose()
  $img.Dispose()
  @{ kind = 'image'; mime = 'image/png'; data = $b64 } | ConvertTo-Json -Compress
} elseif ([System.Windows.Forms.Clipboard]::ContainsText()) {
  $txt = [System.Windows.Forms.Clipboard]::GetText()
  @{ kind = 'text'; text = $txt } | ConvertTo-Json -Compress
} else {
  @{ kind = 'empty' } | ConvertTo-Json -Compress
}
"""


class ClipboardAttachment(BaseModel):
    """One staged screenshot or file attachment in `ara-tui`."""

    id: str = Field(default_factory=lambda: f"att-{uuid4().hex[:8]}")
    name: str
    mime_type: str
    kind: AttachmentKind
    size_bytes: int
    data_b64: str | None = None
    text_content: str | None = None
    source_path: str | None = None
    truncated: bool = False

    @property
    def display_label(self) -> str:
        return f"{self.name} ({format_byte_size(self.size_bytes)})"


class ClipboardPayload(BaseModel):
    """Result of reading the OS clipboard for files, screenshots, or text."""

    attachments: list[ClipboardAttachment] = Field(default_factory=list)
    text: str | None = None
    backend: str | None = None
    error: str | None = None


CommandRunner = Callable[[Sequence[str], float], tuple[int, bytes, bytes]]


def _default_run_command(argv: Sequence[str], timeout: float) -> tuple[int, bytes, bytes]:
    try:
        proc = subprocess.run(
            list(argv),
            capture_output=True,
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except (OSError, subprocess.SubprocessError) as exc:
        return 127, b"", str(exc).encode("utf-8", errors="replace")


def sniff_magic_mime(raw: bytes) -> str | None:
    """Detect common image/PDF MIME types from leading magic bytes."""
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    if raw.startswith(b"%PDF-"):
        return "application/pdf"
    return None


def _default_screenshot_name(mime_type: str, index: int = 0) -> str:
    ext = {
        "image/png": "png",
        "image/jpeg": "jpg",
        "image/webp": "webp",
        "image/gif": "gif",
    }.get(mime_type, "png")
    stamp = datetime.now().strftime("%H%M%S")
    suffix = f"-{index + 1}" if index > 0 else ""
    return f"screenshot-{stamp}{suffix}.{ext}"


def load_attachment_from_bytes(
    raw: bytes,
    *,
    name: str | None = None,
    mime_type: str | None = None,
    source_path: str | None = None,
) -> ClipboardAttachment:
    """Classify and wrap raw file/screenshot bytes into a `ClipboardAttachment`."""
    if len(raw) > MAX_ATTACHMENT_BYTES:
        label = name or "attachment"
        raise ValueError(
            f"{label} exceeds maximum size of {format_byte_size(MAX_ATTACHMENT_BYTES)}."
        )

    magic = sniff_magic_mime(raw)
    resolved_mime = normalize_mime_type(mime_type or magic, filename=name)
    if magic and resolved_mime == "application/octet-stream":
        resolved_mime = magic
    resolved_name = (name or "").strip() or _default_screenshot_name(resolved_mime)

    # 1. Native vision images
    if resolved_mime in MODEL_NATIVE_IMAGE_MIMES:
        return ClipboardAttachment(
            name=resolved_name,
            mime_type=resolved_mime,
            kind="image",
            size_bytes=len(raw),
            data_b64=base64.b64encode(raw).decode("ascii"),
            source_path=source_path,
        )

    # 2. PDF / audio / video -> native multimodal binary parts
    if resolved_mime == "application/pdf" or resolved_mime.startswith(("audio/", "video/")):
        kind: AttachmentKind = (
            "audio"
            if resolved_mime.startswith("audio/")
            else "video"
            if resolved_mime.startswith("video/")
            else "document"
        )
        return ClipboardAttachment(
            name=resolved_name,
            mime_type=resolved_mime,
            kind=kind,
            size_bytes=len(raw),
            data_b64=base64.b64encode(raw).decode("ascii"),
            source_path=source_path,
        )

    # 3. Text / code files -> inline UTF-8 text (up to 128 KiB)
    suffix = Path(resolved_name).suffix.lower()
    is_text_hint = (
        resolved_mime.startswith("text/")
        or resolved_mime in _TEXT_MIMES
        or suffix in _TEXT_EXTENSIONS
    )
    if (is_text_hint or resolved_mime == "application/octet-stream") and b"\x00" not in raw[:MAX_TEXT_ATTACHMENT_BYTES]:
        truncated = len(raw) > MAX_TEXT_ATTACHMENT_BYTES
        sample = raw[:MAX_TEXT_ATTACHMENT_BYTES]
        try:
            decoded = sample.decode("utf-8")
            ctrl = sum(1 for ch in decoded if ord(ch) < 32 and ch not in ("\n", "\r", "\t"))
            if is_text_hint or (ctrl / max(1, len(decoded)) <= 0.02):
                return ClipboardAttachment(
                    name=resolved_name,
                    mime_type=resolved_mime if is_text_hint else "text/plain",
                    kind="text",
                    size_bytes=len(raw),
                    text_content=decoded,
                    source_path=source_path,
                    truncated=truncated,
                )
        except UnicodeDecodeError:
            pass

    # 4. Arbitrary binary file -> document part (materialized on disk by `ara-core`)
    return ClipboardAttachment(
        name=resolved_name,
        mime_type=resolved_mime,
        kind="document",
        size_bytes=len(raw),
        data_b64=base64.b64encode(raw).decode("ascii"),
        source_path=source_path,
    )


def load_attachment_from_path(path: Path) -> ClipboardAttachment:
    """Read a local file on disk into a `ClipboardAttachment`."""
    resolved = path.expanduser().resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"File not found: {resolved}")
    stat = resolved.stat()
    if stat.st_size > MAX_ATTACHMENT_BYTES:
        raise ValueError(
            f"{resolved.name} ({format_byte_size(stat.st_size)}) exceeds "
            f"{format_byte_size(MAX_ATTACHMENT_BYTES)} limit."
        )
    raw = resolved.read_bytes()
    return load_attachment_from_bytes(raw, name=resolved.name, source_path=str(resolved))


def _uri_to_local_path(raw: str) -> Path | None:
    """Convert a `file://` URI into a local `Path` if well-formed."""
    parsed = urlparse(raw)
    if parsed.scheme.lower() != "file":
        return None
    if parsed.netloc and parsed.netloc.lower() not in ("localhost", "127.0.0.1"):
        return None
    decoded = unquote(parsed.path)
    if not decoded:
        return None
    # Handle Windows `file:///C:/...`
    if sys.platform == "win32" and len(decoded) >= 3 and decoded[0] == "/" and decoded[2] == ":":
        decoded = decoded[1:]
    return Path(decoded)


def _has_explicit_path_prefix(token: str) -> bool:
    """Require an explicit path prefix so bare words in text pastes never trigger file attachment."""
    return (
        token.startswith(("file://", "/", "~/", "~\\"))
        or bool(_WINDOWS_DRIVE_RE.match(token))
    )


def _resolve_candidate_file(token: str) -> Path | None:
    cleaned = token.strip()
    if not cleaned:
        return None
    if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in ("'", '"'):
        cleaned = cleaned[1:-1].strip()
    if not _has_explicit_path_prefix(cleaned):
        return None
    candidate = _uri_to_local_path(cleaned) if cleaned.startswith("file://") else Path(cleaned).expanduser()
    if candidate is None:
        return None
    try:
        if candidate.is_file():
            return candidate.resolve()
    except OSError:
        return None
    return None


def parse_uri_list(raw_text: str) -> list[Path]:
    """Parse `text/uri-list` or `x-special/gnome-copied-files` clipboard payloads into local files."""
    paths: list[Path] = []
    for line in raw_text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or stripped in ("copy", "cut"):
            continue
        resolved = _resolve_candidate_file(stripped)
        if resolved is not None and resolved not in paths:
            paths.append(resolved)
    return paths


def parse_pasted_file_paths(text: str) -> list[Path]:
    """Detect whether bracketed-paste text consists purely of existing local file path(s).

    Handles `file://` URIs, single/multi-line paths, quoted paths, and shell-escaped
    paths (e.g. `/Users/me/Screen\\ Shot.png`) sent by terminals on paste or drag-drop.
    Returns `[]` for any normal text paste.
    """
    stripped = text.strip()
    if not stripped or len(stripped) > 8192:
        return []

    # Fast path: single path or newline-separated paths/URIs (handles unescaped spaces on a single line).
    lines = [ln.strip() for ln in stripped.splitlines() if ln.strip()]
    if lines:
        line_paths: list[Path] = []
        all_lines_files = True
        for ln in lines:
            p = _resolve_candidate_file(ln)
            if p is None:
                all_lines_files = False
                break
            line_paths.append(p)
        if all_lines_files and line_paths:
            return line_paths

    # Shell-tokenized path(s): e.g. `/tmp/a\ b.png /tmp/c.pdf` or `'/tmp/a b.png'`
    try:
        tokens = shlex.split(stripped, posix=(sys.platform != "win32"))
    except ValueError:
        return []
    if not tokens:
        return []

    resolved: list[Path] = []
    for tok in tokens:
        p = _resolve_candidate_file(tok)
        if p is None:
            return []
        if p not in resolved:
            resolved.append(p)
    return resolved


def _load_paths_into_payload(paths: Sequence[Path], *, backend: str) -> ClipboardPayload:
    attachments: list[ClipboardAttachment] = []
    errors: list[str] = []
    for p in paths:
        try:
            attachments.append(load_attachment_from_path(p))
        except Exception as exc:
            errors.append(str(exc))
    return ClipboardPayload(
        attachments=attachments,
        backend=backend,
        error="; ".join(errors) if errors else None,
    )


def _read_macos_clipboard(runner: CommandRunner) -> ClipboardPayload:
    rc, stdout, stderr = runner(
        ["osascript", "-l", "JavaScript", "-e", _MACOS_JXA_CLIPBOARD_SCRIPT],
        _COMMAND_TIMEOUT_S,
    )
    if rc != 0:
        detail = stderr.decode("utf-8", errors="replace").strip()
        return ClipboardPayload(backend="macos", error=detail or "Could not read macOS clipboard")
    raw = stdout.decode("utf-8", errors="replace").strip()
    if not raw:
        return ClipboardPayload(backend="macos")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return ClipboardPayload(backend="macos", text=raw)
    kind = data.get("kind")
    if kind == "files":
        paths = [Path(p) for p in (data.get("paths") or []) if isinstance(p, str)]
        return _load_paths_into_payload([p for p in paths if p.is_file()], backend="macos")
    if kind == "image" and isinstance(data.get("data"), str):
        try:
            img_bytes = base64.b64decode(data["data"])
            att = load_attachment_from_bytes(img_bytes, mime_type=data.get("mime") or "image/png")
            return ClipboardPayload(attachments=[att], backend="macos")
        except Exception as exc:
            return ClipboardPayload(backend="macos", error=str(exc))
    if kind == "text" and isinstance(data.get("text"), str):
        return ClipboardPayload(text=data["text"], backend="macos")
    return ClipboardPayload(backend="macos")


def _read_wayland_clipboard(runner: CommandRunner) -> ClipboardPayload:
    rc, stdout, _ = runner(["wl-paste", "--list-types"], _COMMAND_TIMEOUT_S)
    if rc != 0:
        return ClipboardPayload(backend="wl-paste")
    types = {ln.strip().lower() for ln in stdout.decode("utf-8", errors="replace").splitlines() if ln.strip()}

    # 1. File list (Nautilus / Dolphin / Thunar)
    for uri_mime in ("text/uri-list", "x-special/gnome-copied-files"):
        if uri_mime in types:
            rc2, data, _ = runner(["wl-paste", "--no-newline", "--type", uri_mime], _COMMAND_TIMEOUT_S)
            if rc2 == 0 and data:
                paths = parse_uri_list(data.decode("utf-8", errors="replace"))
                if paths:
                    return _load_paths_into_payload(paths, backend="wl-paste")

    # 2. Screenshots / images
    for img_mime in ("image/png", "image/jpeg", "image/webp", "image/gif"):
        if img_mime in types:
            rc2, data, _ = runner(["wl-paste", "--type", img_mime], _COMMAND_TIMEOUT_S)
            if rc2 == 0 and data:
                try:
                    att = load_attachment_from_bytes(data, mime_type=img_mime)
                    return ClipboardPayload(attachments=[att], backend="wl-paste")
                except Exception as exc:
                    return ClipboardPayload(backend="wl-paste", error=str(exc))

    # 3. Plain text
    rc2, data, _ = runner(["wl-paste", "--no-newline"], _COMMAND_TIMEOUT_S)
    if rc2 == 0 and data:
        return ClipboardPayload(text=data.decode("utf-8", errors="replace"), backend="wl-paste")
    return ClipboardPayload(backend="wl-paste")


def _read_xclip_clipboard(runner: CommandRunner) -> ClipboardPayload:
    rc, stdout, _ = runner(
        ["xclip", "-selection", "clipboard", "-t", "TARGETS", "-o"], _COMMAND_TIMEOUT_S
    )
    if rc != 0:
        return ClipboardPayload(backend="xclip")
    raw_types = [ln.strip() for ln in stdout.decode("utf-8", errors="replace").splitlines() if ln.strip()]
    lower_map = {t.lower(): t for t in raw_types}

    # 1. File list
    for uri_mime in ("text/uri-list", "x-special/gnome-copied-files"):
        if uri_mime in lower_map:
            rc2, data, _ = runner(
                ["xclip", "-selection", "clipboard", "-t", lower_map[uri_mime], "-o"],
                _COMMAND_TIMEOUT_S,
            )
            if rc2 == 0 and data:
                paths = parse_uri_list(data.decode("utf-8", errors="replace"))
                if paths:
                    return _load_paths_into_payload(paths, backend="xclip")

    # 2. Screenshots / images
    for img_mime in ("image/png", "image/jpeg", "image/webp", "image/gif"):
        if img_mime in lower_map:
            rc2, data, _ = runner(
                ["xclip", "-selection", "clipboard", "-t", lower_map[img_mime], "-o"],
                _COMMAND_TIMEOUT_S,
            )
            if rc2 == 0 and data:
                try:
                    att = load_attachment_from_bytes(data, mime_type=img_mime)
                    return ClipboardPayload(attachments=[att], backend="xclip")
                except Exception as exc:
                    return ClipboardPayload(backend="xclip", error=str(exc))

    # 3. Plain text
    rc2, data, _ = runner(["xclip", "-selection", "clipboard", "-o"], _COMMAND_TIMEOUT_S)
    if rc2 == 0 and data:
        return ClipboardPayload(text=data.decode("utf-8", errors="replace"), backend="xclip")
    return ClipboardPayload(backend="xclip")


def _read_windows_clipboard(runner: CommandRunner, *, is_wsl: bool = False) -> ClipboardPayload:
    exe = "powershell.exe" if is_wsl else "powershell"
    rc, stdout, stderr = runner(
        [exe, "-NoProfile", "-NonInteractive", "-STA", "-Command", _WINDOWS_PS_CLIPBOARD_SCRIPT],
        _COMMAND_TIMEOUT_S,
    )
    backend = "wsl-powershell" if is_wsl else "powershell"
    if rc != 0:
        detail = stderr.decode("utf-8", errors="replace").strip()
        return ClipboardPayload(backend=backend, error=detail or "Could not read Windows clipboard")
    raw = stdout.decode("utf-8", errors="replace").strip()
    if not raw:
        return ClipboardPayload(backend=backend)
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return ClipboardPayload(backend=backend, text=raw)
    kind = data.get("kind")
    if kind == "files":
        raw_paths = data.get("paths") or []
        if isinstance(raw_paths, str):
            raw_paths = [raw_paths]
        paths: list[Path] = []
        for item in raw_paths:
            if not isinstance(item, str) or not item.strip():
                continue
            if is_wsl:
                rc_p, out_p, _ = runner(["wslpath", "-u", item], 2.0)
                if rc_p == 0 and out_p.strip():
                    p = Path(out_p.decode("utf-8", errors="replace").strip())
                    if p.is_file():
                        paths.append(p)
            else:
                p = Path(item)
                if p.is_file():
                    paths.append(p)
        return _load_paths_into_payload(paths, backend=backend)
    if kind == "image" and isinstance(data.get("data"), str):
        try:
            img_bytes = base64.b64decode(data["data"])
            att = load_attachment_from_bytes(img_bytes, mime_type=data.get("mime") or "image/png")
            return ClipboardPayload(attachments=[att], backend=backend)
        except Exception as exc:
            return ClipboardPayload(backend=backend, error=str(exc))
    if kind == "text" and isinstance(data.get("text"), str):
        return ClipboardPayload(text=data["text"], backend=backend)
    return ClipboardPayload(backend=backend)


def read_system_clipboard(
    *,
    platform: str | None = None,
    env: dict[str, str] | None = None,
    which: Callable[[str], str | None] = shutil.which,
    runner: CommandRunner = _default_run_command,
) -> ClipboardPayload:
    """Read files, screenshots, or plain text from the OS system clipboard."""
    plat = platform or sys.platform
    environ = env if env is not None else dict(os.environ)

    if plat == "darwin":
        if which("osascript"):
            return _read_macos_clipboard(runner)
        return ClipboardPayload(error="osascript is not available on macOS")

    if plat == "win32":
        if which("powershell") or which("pwsh"):
            return _read_windows_clipboard(runner, is_wsl=False)
        return ClipboardPayload(error="PowerShell is not available to read the clipboard")

    # Linux / BSD / WSL
    if environ.get("WAYLAND_DISPLAY") and which("wl-paste"):
        return _read_wayland_clipboard(runner)

    if environ.get("DISPLAY"):
        if which("xclip"):
            return _read_xclip_clipboard(runner)
        if which("xsel"):
            rc, data, _ = runner(["xsel", "--clipboard", "--output"], _COMMAND_TIMEOUT_S)
            if rc == 0 and data:
                return ClipboardPayload(text=data.decode("utf-8", errors="replace"), backend="xsel")
            return ClipboardPayload(backend="xsel")

    if (environ.get("WSL_DISTRO_NAME") or environ.get("WSL_INTEROP")) and which("powershell.exe"):
        return _read_windows_clipboard(runner, is_wsl=True)

    # Headless or missing clipboard tool — offer a clear hint.
    if environ.get("WAYLAND_DISPLAY"):
        return ClipboardPayload(error="Install `wl-clipboard` (`wl-paste`) to paste screenshots or files from the clipboard.")
    if environ.get("DISPLAY"):
        return ClipboardPayload(error="Install `xclip` to paste screenshots or files from the clipboard.")
    return ClipboardPayload(error="No system clipboard backend detected (no display session).")


async def read_system_clipboard_async() -> ClipboardPayload:
    """Run `read_system_clipboard()` on a worker thread so the TUI event loop stays responsive."""
    return await asyncio.to_thread(read_system_clipboard)


def build_tui_prompt_payload(
    text: str,
    attachments: Sequence[ClipboardAttachment],
) -> tuple[UserMessageContent, str]:
    """Build AG-UI `UserMessage.content` and plain display text from composer text + attachments."""
    blocks: list[str] = []
    cleaned = text.strip()
    if cleaned:
        blocks.append(cleaned)

    binary_attachments: list[ClipboardAttachment] = []
    for att in attachments:
        if att.kind == "text":
            ext = Path(att.name).suffix.lstrip(".").lower()
            trunc_note = " *(truncated to 128 KB)*" if att.truncated else ""
            blocks.append(
                f"Attached `{att.name}`{trunc_note}:\n```{ext}\n{att.text_content or ''}\n```"
            )
        elif att.data_b64:
            binary_attachments.append(att)

    combined_text = "\n\n".join(blocks)
    if not binary_attachments:
        return combined_text, combined_text

    parts: list[InputContent] = []
    if combined_text:
        parts.append(TextInputContent(text=combined_text))

    for att in binary_attachments:
        source = InputContentDataSource(
            type="data",
            value=att.data_b64 or "",
            mime_type=att.mime_type,
        )
        meta: dict[str, Any] = {"filename": att.name, "sizeBytes": att.size_bytes}
        if att.kind == "image":
            parts.append(ImageInputContent(source=source, metadata=meta))
        elif att.kind == "audio":
            parts.append(AudioInputContent(source=source, metadata=meta))
        elif att.kind == "video":
            parts.append(VideoInputContent(source=source, metadata=meta))
        else:
            parts.append(DocumentInputContent(source=source, metadata=meta))

    return parts, combined_text
