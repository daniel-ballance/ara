"""Pure transcript repair, turn slicing, AG-UI snapshot conversion, and HTML export."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel
from pydantic_core import to_json

if TYPE_CHECKING:
    from ag_ui.core import MessagesSnapshotEvent
    from pydantic_ai.messages import ModelMessage

    from ara.core.sessions import SessionSummary


class TurnNode(BaseModel):
    """Summary of one user turn inside a conversation (for `/tree` and turn-level fork)."""

    turn_index: int
    message_index: int
    preview: str


def sanitize_resumed_messages(messages: Sequence[ModelMessage]) -> list[ModelMessage]:
    """Close unanswered calls throughout a saved history, preserving user turn boundaries."""
    from pydantic_ai.messages import (
        SYNTHESIZED_TOOL_RETURN_METADATA_KEY,
        ModelRequest,
        RetryPromptPart,
        ToolCallPart,
        ToolReturnPart,
    )

    # Match later answers to the nearest response with the same ID, as Pydantic AI
    # does. Its full repair also merges requests, which changes Ara fork indexes.
    available: Counter[str] = Counter()
    missing: dict[int, list[ToolReturnPart]] = {}
    for index in reversed(range(len(messages))):
        message = messages[index]
        if isinstance(message, ModelRequest):
            available.update(
                part.tool_call_id for part in message.parts
                if isinstance(part, ToolReturnPart)
                or (isinstance(part, RetryPromptPart) and part.tool_name is not None)
            )
            continue
        calls = [part for part in message.parts if isinstance(part, ToolCallPart)]
        for call in calls:
            if available[call.tool_call_id] > 0:
                available[call.tool_call_id] -= 1
                continue
            missing.setdefault(index, []).append(ToolReturnPart(
                tool_name=call.tool_name,
                content="Cancelled: prior session ended before this tool call completed.",
                tool_call_id=call.tool_call_id,
                tool_kind=call.tool_kind,
                ui_visibility=call.ui_visibility,
                metadata={SYNTHESIZED_TOOL_RETURN_METADATA_KEY: True},
                timestamp=message.timestamp,
                outcome="interrupted",
            ))
        for call in calls:
            available.pop(call.tool_call_id, None)

    if not missing:
        return list(messages)

    cleaned: list[ModelMessage] = []
    pending: list[ToolReturnPart] = []
    for index, message in enumerate(messages):
        if pending:
            if isinstance(message, ModelRequest):
                cleaned.append(replace(message, parts=[*pending, *message.parts]))
                pending = []
                continue
            cleaned.append(ModelRequest(parts=pending))
        cleaned.append(message)
        pending = missing.get(index, [])
    if pending:
        cleaned.append(ModelRequest(parts=pending))
    return cleaned


def derive_title_from_text(raw: str, *, max_chars: int = 80) -> str:
    """Collapse whitespace and truncate a user prompt into a concise single-line title."""
    text = " ".join(raw.split())
    if not text:
        return ""
    return text[: max_chars - 1] + "…" if len(text) > max_chars else text


def _derive_title(messages: Sequence[ModelMessage], *, max_chars: int = 80) -> str:
    """Extract a concise single-line title from the first user prompt."""
    from pydantic_ai.messages import BinaryContent, ModelRequest, UserPromptPart

    for msg in messages:
        if isinstance(msg, ModelRequest):
            for part in msg.parts:
                if isinstance(part, UserPromptPart):
                    raw = part.content
                    if isinstance(raw, str):
                        text = derive_title_from_text(raw, max_chars=max_chars)
                    else:
                        text = derive_title_from_text(
                            " ".join(str(x) for x in raw if isinstance(x, str)),
                            max_chars=max_chars,
                        )
                        if not text:
                            media_types = [
                                getattr(x, "media_type", "")
                                for x in raw
                                if isinstance(x, BinaryContent) or hasattr(x, "media_type")
                            ]
                            if media_types:
                                kind = "Image" if any(str(m).startswith("image/") for m in media_types) else "File"
                                suffix = "attachments" if len(media_types) > 1 else "attachment"
                                text = f"{kind} {suffix}"
                    if text:
                        return text
    return "(untitled session)"


def messages_to_agui_snapshot(messages: Sequence[ModelMessage]) -> MessagesSnapshotEvent:
    """Convert Pydantic AI `ModelMessage` history into an AG-UI 1.0 `MessagesSnapshotEvent`."""
    from ag_ui.core import (
        AssistantMessage,
        FunctionCall,
        MessagesSnapshotEvent,
        TextInputContent,
        ToolCall,
        ToolMessage,
        UserMessage,
    )
    from pydantic_ai.messages import (
        AudioUrl,
        BinaryContent,
        DocumentUrl,
        ImageUrl,
        ModelRequest,
        ModelResponse,
        RetryPromptPart,
        TextPart,
        ToolCallPart,
        ToolReturnPart,
        UserPromptPart,
        VideoUrl,
    )
    # SHIM(pydantic-ai): `media_url_to_multimodal` is only exposed in private `pydantic_ai.ui.ag_ui._multimodal`.
    # Remove when: `pydantic_ai.ui.ag_ui` exports a public media-URL-to-AG-UI converter.
    from pydantic_ai.ui.ag_ui._multimodal import media_url_to_multimodal

    from ara.core.attachments import binary_content_to_agui_part

    agui_messages: list[Any] = []
    for idx, msg in enumerate(messages):
        if isinstance(msg, ModelRequest):
            user_text_chunks: list[str] = []
            user_parts: list[Any] = []
            has_multimodal = False
            for part in msg.parts:
                if isinstance(part, UserPromptPart):
                    if isinstance(part.content, str):
                        user_text_chunks.append(part.content)
                        user_parts.append(TextInputContent(text=part.content))
                    else:
                        for item in part.content:
                            if isinstance(item, str):
                                user_text_chunks.append(item)
                                user_parts.append(TextInputContent(text=item))
                            elif isinstance(item, BinaryContent):
                                has_multimodal = True
                                user_parts.append(binary_content_to_agui_part(item))
                            elif isinstance(item, (ImageUrl, AudioUrl, VideoUrl, DocumentUrl)):
                                has_multimodal = True
                                user_parts.append(media_url_to_multimodal(item))
                elif isinstance(part, ToolReturnPart):
                    content = (
                        part.content
                        if isinstance(part.content, str)
                        else to_json(part.content).decode("utf-8")
                    )
                    agui_messages.append(
                        ToolMessage(
                            id=f"resume-tool-{idx}-{part.tool_call_id}",
                            role="tool",
                            tool_call_id=part.tool_call_id,
                            content=content,
                        )
                    )
                elif isinstance(part, RetryPromptPart) and part.tool_name is not None:
                    content = (
                        part.content
                        if isinstance(part.content, str)
                        else to_json(part.content).decode("utf-8")
                    )
                    agui_messages.append(
                        ToolMessage(
                            id=f"resume-retry-{idx}-{part.tool_call_id}",
                            role="tool",
                            tool_call_id=part.tool_call_id,
                            content=f"Error: {content}",
                        )
                    )
            if has_multimodal and user_parts:
                agui_messages.append(
                    UserMessage(
                        id=f"resume-user-{idx}",
                        role="user",
                        content=user_parts,
                    )
                )
            elif user_text_chunks:
                agui_messages.append(
                    UserMessage(
                        id=f"resume-user-{idx}",
                        role="user",
                        content="\n".join(user_text_chunks),
                    )
                )
        elif isinstance(msg, ModelResponse):
            text_chunks: list[str] = []
            tool_calls: list[ToolCall] = []
            for part in msg.parts:
                if isinstance(part, TextPart) and part.content:
                    text_chunks.append(part.content)
                elif isinstance(part, ToolCallPart):
                    args_str = part.args_as_json_str()
                    tool_calls.append(
                        ToolCall(
                            id=part.tool_call_id,
                            type="function",
                            function=FunctionCall(name=part.tool_name, arguments=args_str),
                        )
                    )
            if text_chunks or tool_calls:
                agui_messages.append(
                    AssistantMessage(
                        id=f"resume-asst-{idx}",
                        role="assistant",
                        content="\n".join(text_chunks) if text_chunks else None,
                        tool_calls=tool_calls or None,
                    )
                )

    return MessagesSnapshotEvent(messages=agui_messages)


def list_user_turns(messages: Sequence[ModelMessage]) -> list[TurnNode]:
    """Enumerate user prompt turns in `messages` for `/tree` navigation & branching."""
    from pydantic_ai.messages import BinaryContent, ModelRequest, UserPromptPart

    turns: list[TurnNode] = []
    for msg_idx, msg in enumerate(messages):
        if not isinstance(msg, ModelRequest):
            continue
        texts: list[str] = []
        media_labels: list[str] = []
        for part in msg.parts:
            if isinstance(part, UserPromptPart):
                if isinstance(part.content, str):
                    texts.append(part.content)
                else:
                    for x in part.content:
                        if isinstance(x, str):
                            texts.append(x)
                        elif isinstance(x, BinaryContent):
                            media_labels.append(x.media_type)
        joined = " ".join(" ".join(texts).split()).strip()
        if not joined and media_labels:
            joined = f"[{', '.join(media_labels[:3])} attachment]"
        if joined:
            turns.append(
                TurnNode(
                    turn_index=len(turns),
                    message_index=msg_idx,
                    preview=joined[:120],
                )
            )
    return turns


def slice_messages_through_turn(
    messages: Sequence[ModelMessage], turn_index: int
) -> list[ModelMessage]:
    """Return `messages` truncated cleanly through the end of `turn_index` (inclusive)."""
    from pydantic_ai.messages import ModelRequest, RetryPromptPart, ToolReturnPart

    turns = list_user_turns(messages)
    if not turns:
        return list(messages)
    if turn_index < 0 or turn_index >= len(turns):
        raise ValueError(f"Turn index {turn_index} out of range (0..{len(turns) - 1}).")
    if turn_index + 1 < len(turns):
        end_idx = turns[turn_index + 1].message_index
        sliced = list(messages[:end_idx])
        boundary = messages[end_idx]
        if isinstance(boundary, ModelRequest):
            # A request can carry both the previous turn's tool outputs and the
            # next user prompt. Keep the outputs when cutting at that boundary.
            results = [
                part for part in boundary.parts
                if isinstance(part, ToolReturnPart)
                or (isinstance(part, RetryPromptPart) and part.tool_name is not None)
            ]
            if results:
                sliced.append(ModelRequest(parts=results, timestamp=boundary.timestamp))
    else:
        sliced = list(messages)
    return sanitize_resumed_messages(sliced)


def export_session_html(summary: SessionSummary, messages: Sequence[ModelMessage]) -> str:
    """Render a self-contained HTML transcript (light/dark via `prefers-color-scheme`)."""
    import html as _html

    from pydantic_ai.messages import (
        BinaryContent,
        ModelRequest,
        ModelResponse,
        TextPart,
        ThinkingPart,
        ToolCallPart,
        ToolReturnPart,
        UserPromptPart,
    )

    from ara.core.attachments import MODEL_NATIVE_IMAGE_MIMES, format_byte_size

    blocks: list[str] = []
    for msg in messages:
        if isinstance(msg, ModelRequest):
            for part in msg.parts:
                if isinstance(part, UserPromptPart):
                    if isinstance(part.content, str):
                        body_html_frag = f"<pre>{_html.escape(part.content)}</pre>"
                    else:
                        frags: list[str] = []
                        for item in part.content:
                            if isinstance(item, str):
                                if item.strip():
                                    frags.append(f"<pre>{_html.escape(item)}</pre>")
                            elif isinstance(item, BinaryContent):
                                if item.media_type in MODEL_NATIVE_IMAGE_MIMES:
                                    frags.append(
                                        f'<img class="attach-img" src="data:{item.media_type};base64,{item.base64}" '
                                        f'alt="Attached {item.media_type}" loading="lazy" />'
                                    )
                                else:
                                    frags.append(
                                        f'<span class="attach-badge">{_html.escape(item.media_type)} · '
                                        f"{_html.escape(format_byte_size(len(item.data)))}</span>"
                                    )
                            else:
                                frags.append(f"<pre>{_html.escape(str(item))}</pre>")
                        body_html_frag = "".join(frags)
                    blocks.append(
                        f'<article class="msg user"><header>User</header>{body_html_frag}</article>'
                    )
                elif isinstance(part, ToolReturnPart):
                    content = (
                        part.content
                        if isinstance(part.content, str)
                        else to_json(part.content).decode("utf-8")
                    )
                    blocks.append(
                        f'<details class="tool-return"><summary>Tool result · '
                        f"{_html.escape(part.tool_name)}</summary>"
                        f"<pre>{_html.escape(content[:8000])}</pre></details>"
                    )
        elif isinstance(msg, ModelResponse):
            for part in msg.parts:
                if isinstance(part, ThinkingPart) and part.content:
                    blocks.append(
                        f'<details class="thinking"><summary>Reasoning</summary>'
                        f"<pre>{_html.escape(part.content)}</pre></details>"
                    )
                elif isinstance(part, ToolCallPart):
                    args_str = part.args_as_json_str()
                    blocks.append(
                        f'<details class="tool-call"><summary>Tool call · '
                        f"{_html.escape(part.tool_name)}</summary>"
                        f"<pre>{_html.escape(args_str[:4000])}</pre></details>"
                    )
                elif isinstance(part, TextPart) and part.content:
                    blocks.append(
                        f'<article class="msg assistant"><header>Assistant</header>'
                        f"<pre>{_html.escape(part.content)}</pre></article>"
                    )

    title = _html.escape(summary.title or f"Ara Session {summary.session_id[:8]}")
    meta_bits = " · ".join(
        bit
        for bit in (
            summary.model,
            summary.agent_name,
            summary.branch,
            f"{summary.message_count} messages",
        )
        if bit
    )
    body_html = "\n".join(blocks) or "<p>Empty session.</p>"
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>{title}</title>
<style>
  :root {{ color-scheme: light dark; --bg: #0f1115; --fg: #e7e9ee; --muted: #8b949e; --card: #171a21; --border: #2a2f3a; --user: #1e2636; }}
  @media (prefers-color-scheme: light) {{ :root {{ --bg: #f8f9fb; --fg: #14171f; --muted: #5c6472; --card: #ffffff; --border: #d8dee9; --user: #eef3ff; }} }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0 auto; max-width: 56rem; padding: 2rem 1.25rem; background: var(--bg); color: var(--fg); font: 14px/1.55 ui-sans-serif, system-ui, sans-serif; }}
  header.doc {{ border-bottom: 1px solid var(--border); padding-bottom: 1rem; margin-bottom: 1.5rem; }}
  header.doc h1 {{ margin: 0 0 .35rem; font-size: 1.25rem; }}
  header.doc p {{ margin: 0; color: var(--muted); font-size: 0.85rem; }}
  article.msg, details {{ background: var(--card); border: 1px solid var(--border); border-radius: 10px; padding: .85rem 1rem; margin: .75rem 0; }}
  article.msg.user {{ background: var(--user); }}
  article.msg header {{ font-size: 0.72rem; font-weight: 600; text-transform: uppercase; letter-spacing: .04em; color: var(--muted); margin-bottom: .4rem; }}
  summary {{ cursor: pointer; color: var(--muted); font-size: 0.82rem; font-weight: 600; }}
  pre {{ margin: .35rem 0 0; white-space: pre-wrap; word-break: break-word; font: 13px/1.5 ui-monospace, SFMono-Regular, Menlo, monospace; }}
  img.attach-img {{ display: block; max-width: min(100%, 32rem); max-height: 24rem; border-radius: 8px; margin: .5rem 0; border: 1px solid var(--border); }}
  .attach-badge {{ display: inline-block; padding: .2rem .55rem; margin: .3rem .3rem .3rem 0; border-radius: 999px; border: 1px solid var(--border); font: 12px/1.3 ui-monospace, SFMono-Regular, Menlo, monospace; color: var(--muted); }}
</style>
</head>
<body>
<header class="doc"><h1>{title}</h1><p>{_html.escape(meta_bits)}</p></header>
<main>{body_html}</main>
</body>
</html>
"""
