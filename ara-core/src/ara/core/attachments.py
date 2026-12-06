"""Multimodal user attachment helpers for AG-UI 1.0 & Pydantic AI in `ara-core`.

Handles:
- Converting between AG-UI 1.0 `UserMessage.content` (`str | list[InputContent]`)
  and Pydantic AI `UserPromptPart` / `BinaryContent` parts.
- Validating attachment size & count limits.
- Materializing non-model-native binary files (e.g. `.xlsx`, `.docx`, `.zip`,
  arbitrary binaries) into an operator-private attachment directory (`0600`) so
  coding agents can inspect them with workspace tools without triggering LLM
  API MIME-type rejections.
"""

from __future__ import annotations

import base64
import binascii
import mimetypes
import os
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from uuid import uuid4

from ag_ui.core import (
    AudioInputContent,
    DocumentInputContent,
    ImageInputContent,
    InputContent,
    InputContentDataSource,
    InputContentUrlSource,
    TextInputContent,
    VideoInputContent,
)

from ara.settings import get_settings

UserMessageContent = str | list[InputContent]

MAX_ATTACHMENT_BYTES = 20 * 1024 * 1024  # 20 MiB per binary attachment
MAX_TEXT_ATTACHMENT_BYTES = 128 * 1024   # 128 KiB inline text cap
MAX_ATTACHMENTS_PER_MESSAGE = 10

MODEL_NATIVE_IMAGE_MIMES: frozenset[str] = frozenset({
    "image/png",
    "image/jpeg",
    "image/webp",
    "image/gif",
})
MODEL_NATIVE_DOCUMENT_MIMES: frozenset[str] = frozenset({
    "application/pdf",
})
MODEL_NATIVE_MEDIA_PREFIXES: tuple[str, ...] = ("audio/", "video/")

_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
_SAFE_THREAD_RE = re.compile(r"[^A-Za-z0-9_-]+")

TEXT_LIKE_MIMES: frozenset[str] = frozenset({
    "application/json",
    "application/ld+json",
    "application/xml",
    "application/xhtml+xml",
    "application/javascript",
    "application/typescript",
    "application/x-yaml",
    "application/yaml",
    "application/toml",
    "application/x-sh",
    "application/sql",
    "image/svg+xml",
})
_TEXT_LIKE_MIMES = TEXT_LIKE_MIMES


def normalize_mime_type(mime_type: str | None, *, filename: str | None = None) -> str:
    """Return a clean lowercase MIME type (without parameters), guessing from `filename` if needed."""
    cleaned = (mime_type or "").split(";", 1)[0].strip().lower()
    if cleaned == "image/jpg":
        cleaned = "image/jpeg"
    if cleaned and cleaned != "application/octet-stream":
        return cleaned
    if filename:
        guessed, _ = mimetypes.guess_type(filename)
        if guessed:
            guessed = guessed.lower()
            return "image/jpeg" if guessed == "image/jpg" else guessed
    return cleaned or "application/octet-stream"


def is_model_native_mime(mime_type: str) -> bool:
    """Return True when major multimodal LLMs natively accept `mime_type` as `BinaryContent`."""
    norm = normalize_mime_type(mime_type)
    return (
        norm in MODEL_NATIVE_IMAGE_MIMES
        or norm in MODEL_NATIVE_DOCUMENT_MIMES
        or norm.startswith(MODEL_NATIVE_MEDIA_PREFIXES)
    )


def sanitize_attachment_filename(name: str | None, *, mime_type: str | None = None) -> str:
    """Sanitize an untrusted attachment filename into a safe single path segment."""
    raw = Path(name or "").name.strip()
    cleaned = _SAFE_NAME_RE.sub("_", raw).strip("._")
    if not cleaned:
        ext = mimetypes.guess_extension(normalize_mime_type(mime_type)) or ""
        if ext == ".jpe":
            ext = ".jpg"
        cleaned = f"attachment{ext}"
    return cleaned[:120]


def format_byte_size(size_bytes: int) -> str:
    """Format a byte count compactly for display (`48 KB`, `1.4 MB`)."""
    if size_bytes < 1024:
        return f"{size_bytes} B"
    if size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.0f} KB" if size_bytes >= 10 * 1024 else f"{size_bytes / 1024:.1f} KB"
    return f"{size_bytes / (1024 * 1024):.1f} MB"


def _part_filename(part: Any) -> str:
    meta = getattr(part, "metadata", None)
    if isinstance(meta, dict):
        raw = meta.get("filename") or meta.get("name")
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    source = getattr(part, "source", None)
    mime = getattr(source, "mime_type", None) or getattr(part, "mime_type", None) or ""
    return sanitize_attachment_filename(None, mime_type=mime)


def extract_text_from_content(
    content: str | Sequence[Any] | None,
    *,
    include_attachment_fallback: bool = False,
) -> str:
    """Extract plain text from AG-UI `UserMessage.content` (`str | list[InputContent]`)."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    texts: list[str] = []
    attachment_labels: list[str] = []
    for part in content:
        if isinstance(part, str):
            if part.strip():
                texts.append(part)
        elif isinstance(part, TextInputContent):
            if part.text.strip():
                texts.append(part.text)
        elif isinstance(part, dict):
            ptype = part.get("type")
            if ptype == "text":
                t = str(part.get("text") or "")
                if t.strip():
                    texts.append(t)
            else:
                meta = part.get("metadata") if isinstance(part.get("metadata"), dict) else {}
                src = part.get("source") if isinstance(part.get("source"), dict) else {}
                fname = meta.get("filename") or meta.get("name") or src.get("mimeType") or src.get("mime_type") or ptype or "file"
                attachment_labels.append(str(fname))
        else:
            fname = _part_filename(part)
            attachment_labels.append(fname)
    if texts:
        return "\n".join(texts)
    if include_attachment_fallback and attachment_labels:
        if len(attachment_labels) == 1:
            return f"[Attachment: {attachment_labels[0]}]"
        return f"[{len(attachment_labels)} attachments: {', '.join(attachment_labels[:3])}]"
    return ""


def content_has_payload(content: str | Sequence[Any] | None) -> bool:
    """Return True if `content` has non-empty text or at least one attachment part."""
    if content is None:
        return False
    if isinstance(content, str):
        return bool(content.strip())
    for part in content:
        if isinstance(part, TextInputContent):
            if part.text.strip():
                return True
        elif isinstance(part, dict):
            if part.get("type") == "text":
                if str(part.get("text") or "").strip():
                    return True
            else:
                return True
        else:
            return True
    return False


def binary_content_to_agui_part(item: Any) -> InputContent:
    """Convert a Pydantic AI `BinaryContent` into an AG-UI 1.0 typed multimodal input part."""
    mime = normalize_mime_type(getattr(item, "media_type", None))
    data_b64 = item.base64
    source = InputContentDataSource(type="data", value=data_b64, mime_type=mime)
    major = mime.split("/", 1)[0]
    if major == "image":
        return ImageInputContent(source=source)
    if major == "audio":
        return AudioInputContent(source=source)
    if major == "video":
        return VideoInputContent(source=source)
    return DocumentInputContent(source=source)


def _decode_base64_bounded(b64_value: str) -> bytes:
    """Decode base64 data while rejecting payloads larger than `MAX_ATTACHMENT_BYTES`."""
    # Base64 expands 3 bytes -> 4 chars (+ padding/whitespace); fast-reject oversized strings.
    compact = b64_value.strip()
    if len(compact) > ((MAX_ATTACHMENT_BYTES * 4) // 3) + 16:
        raise ValueError(
            f"Attachment exceeds maximum size of {format_byte_size(MAX_ATTACHMENT_BYTES)}."
        )
    try:
        raw = base64.b64decode(compact, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError(f"Invalid base64 attachment payload: {exc}") from exc
    if len(raw) > MAX_ATTACHMENT_BYTES:
        raise ValueError(
            f"Attachment exceeds maximum size of {format_byte_size(MAX_ATTACHMENT_BYTES)}."
        )
    return raw


def _try_decode_utf8_text(raw: bytes, mime_type: str) -> str | None:
    """Return UTF-8 text when `raw` looks like a clean text/code file (no NUL bytes)."""
    if len(raw) > MAX_TEXT_ATTACHMENT_BYTES:
        return None
    if b"\x00" in raw:
        return None
    is_text_mime = mime_type.startswith("text/") or mime_type in _TEXT_LIKE_MIMES
    try:
        decoded = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if is_text_mime:
        return decoded
    # For `application/octet-stream` without NUL bytes, require printable UTF-8 ratio.
    if not decoded:
        return decoded
    ctrl_count = sum(1 for ch in decoded if ord(ch) < 32 and ch not in ("\n", "\r", "\t"))
    if ctrl_count / max(1, len(decoded)) > 0.02:
        return None
    return decoded


def _write_attachment_file(
    raw: bytes,
    *,
    filename: str,
    mime_type: str,
    thread_id: str,
    attachments_root: Path | None = None,
) -> Path:
    """Atomically persist a non-model-native binary attachment with `0600` permissions."""
    base_dir = (
        attachments_root
        if attachments_root is not None
        else get_settings().resolved_config_dir / "attachments"
    )
    safe_thread = _SAFE_THREAD_RE.sub("_", thread_id or "default")[:64] or "default"
    target_dir = base_dir / safe_thread
    target_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(target_dir, 0o700)
    except OSError:
        pass
    safe_name = sanitize_attachment_filename(filename, mime_type=mime_type)
    target = target_dir / f"{uuid4().hex[:8]}-{safe_name}"
    tmp = target.with_suffix(target.suffix + f".{uuid4().hex[:6]}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
        os.replace(tmp, target)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return target


def materialize_non_native_parts(
    content: UserMessageContent,
    *,
    thread_id: str,
    attachments_root: Path | None = None,
) -> UserMessageContent:
    """Validate multimodal parts and materialize non-model-native binary files on disk.

    Model-native parts (`image/png|jpeg|webp|gif`, `application/pdf`, `audio/*`, `video/*`)
    pass straight through as AG-UI multimodal parts so Pydantic AI sends them natively to
    vision/multimodal models. Text-like document parts inline as fenced code blocks, and
    arbitrary binary files (e.g. `.xlsx`, `.zip`, `.docx`) are saved to a private `0600`
    directory and replaced with a `TextInputContent` referencing the saved path.
    """
    if isinstance(content, str):
        return content

    non_text_count = sum(1 for part in content if not isinstance(part, TextInputContent))
    if non_text_count > MAX_ATTACHMENTS_PER_MESSAGE:
        raise ValueError(
            f"Too many attachments ({non_text_count}); maximum is {MAX_ATTACHMENTS_PER_MESSAGE} per message."
        )

    out: list[InputContent] = []
    for part in content:
        if isinstance(part, TextInputContent):
            out.append(part)
            continue

        source = getattr(part, "source", None)
        if isinstance(source, InputContentUrlSource):
            out.append(part)
            continue

        if not isinstance(source, InputContentDataSource):
            out.append(part)
            continue

        filename = _part_filename(part)
        mime = normalize_mime_type(source.mime_type, filename=filename)
        raw = _decode_base64_bounded(source.value)

        if is_model_native_mime(mime):
            # Re-wrap with canonical normalized MIME type (e.g. `image/jpg` -> `image/jpeg`).
            norm_source = (
                source
                if source.mime_type == mime
                else InputContentDataSource(type="data", value=source.value, mime_type=mime)
            )
            major = mime.split("/", 1)[0]
            meta = part.metadata if isinstance(part.metadata, dict) else None
            if major == "image":
                out.append(ImageInputContent(source=norm_source, metadata=meta))
            elif major == "audio":
                out.append(AudioInputContent(source=norm_source, metadata=meta))
            elif major == "video":
                out.append(VideoInputContent(source=norm_source, metadata=meta))
            else:
                out.append(DocumentInputContent(source=norm_source, metadata=meta))
            continue

        # Non-native MIME: try clean UTF-8 text inline first, otherwise save to disk.
        decoded_text = _try_decode_utf8_text(raw, mime)
        if decoded_text is not None:
            ext = Path(filename).suffix.lstrip(".").lower()
            out.append(
                TextInputContent(
                    text=f"Attached `{filename}`:\n```{ext}\n{decoded_text}\n```",
                )
            )
            continue

        saved = _write_attachment_file(
            raw,
            filename=filename,
            mime_type=mime,
            thread_id=thread_id,
            attachments_root=attachments_root,
        )
        out.append(
            TextInputContent(
                text=(
                    f"Attached file `{filename}` ({mime}, {format_byte_size(len(raw))}) "
                    f"saved at: `{saved}`"
                ),
            )
        )

    return out


def agui_content_to_user_content(content: UserMessageContent) -> list[Any]:
    """Convert AG-UI `UserMessage.content` to Pydantic AI `UserContent` items (for `ctx.enqueue`)."""
    if isinstance(content, str):
        return [content] if content else []
    from pydantic_ai.messages import BinaryContent

    items: list[Any] = []
    for part in content:
        if isinstance(part, TextInputContent):
            if part.text:
                items.append(part.text)
            continue
        source = getattr(part, "source", None)
        if isinstance(source, InputContentDataSource):
            mime = normalize_mime_type(source.mime_type, filename=_part_filename(part))
            raw = _decode_base64_bounded(source.value)
            items.append(BinaryContent(data=raw, media_type=mime))
        elif isinstance(source, InputContentUrlSource):
            from pydantic_ai.ui.ag_ui._multimodal import multimodal_input_to_content

            converted = multimodal_input_to_content(part)
            if converted is not None:
                items.append(converted)
    return items
