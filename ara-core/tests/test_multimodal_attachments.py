"""Tests for multimodal user attachments in `ara-core` (AG-UI, sessions, server, providers)."""

from __future__ import annotations

import base64
from pathlib import Path

import pytest
from ag_ui.core import (
    DocumentInputContent,
    ImageInputContent,
    InputContentDataSource,
    TextInputContent,
    UserMessage,
)
from pydantic_ai import Agent
from pydantic_ai.messages import BinaryContent, ModelMessage, ModelRequest, ModelResponse, TextPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from starlette.testclient import TestClient

from ara.core.attachments import (
    MAX_ATTACHMENTS_PER_MESSAGE,
    MAX_ATTACHMENT_BYTES,
    extract_text_from_content,
    materialize_non_native_parts,
    sanitize_attachment_filename,
)
from ara.core.server import create_agui_app
from ara.core.session import AraRuntime
from ara.core.sessions import (
    SessionStore,
    export_session_html,
    list_user_turns,
    messages_to_agui_snapshot,
)
from ara.providers._common import extract_latest_user_attachments, format_user_part

_PNG_BYTES = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
_PNG_B64 = base64.b64encode(_PNG_BYTES).decode("ascii")
_PDF_BYTES = b"%PDF-1.4\n1 0 obj<<>>endobj\n%%EOF"
_PDF_B64 = base64.b64encode(_PDF_BYTES).decode("ascii")


def test_materialize_preserves_native_and_handles_text_and_binary(tmp_path: Path) -> None:
    parts = [
        TextInputContent(text="Inspect these"),
        ImageInputContent(
            source=InputContentDataSource(type="data", value=_PNG_B64, mime_type="image/jpg"),
            metadata={"filename": "shot.jpg"},
        ),
        DocumentInputContent(
            source=InputContentDataSource(type="data", value=_PDF_B64, mime_type="application/pdf"),
            metadata={"filename": "spec.pdf"},
        ),
        DocumentInputContent(
            source=InputContentDataSource(
                type="data",
                value=base64.b64encode(b"print('hi')\n").decode("ascii"),
                mime_type="text/x-python",
            ),
            metadata={"filename": "hello.py"},
        ),
        DocumentInputContent(
            source=InputContentDataSource(
                type="data",
                value=base64.b64encode(b"PK\x03\x04\x00\x00binaryzip").decode("ascii"),
                mime_type="application/zip",
            ),
            metadata={"filename": "../../evil/archive.zip"},
        ),
    ]

    result = materialize_non_native_parts(parts, thread_id="t-1", attachments_root=tmp_path)
    assert isinstance(result, list)
    assert len(result) == 5

    # Text unchanged
    assert isinstance(result[0], TextInputContent)
    assert result[0].text == "Inspect these"

    # Native image normalized image/jpg -> image/jpeg
    assert isinstance(result[1], ImageInputContent)
    assert result[1].source.mime_type == "image/jpeg"

    # Native PDF kept
    assert isinstance(result[2], DocumentInputContent)
    assert result[2].source.mime_type == "application/pdf"

    # Text file inlined as fenced block
    assert isinstance(result[3], TextInputContent)
    assert "Attached `hello.py`" in result[3].text
    assert "print('hi')" in result[3].text

    # Non-native binary saved safely under attachments_root (no path traversal!)
    assert isinstance(result[4], TextInputContent)
    assert "archive.zip" in result[4].text
    saved_files = list((tmp_path / "t-1").glob("*-archive.zip"))
    assert len(saved_files) == 1
    assert saved_files[0].read_bytes() == b"PK\x03\x04\x00\x00binaryzip"
    assert (saved_files[0].stat().st_mode & 0o777) == 0o600


def test_materialize_enforces_limits(tmp_path: Path) -> None:
    too_many = [
        ImageInputContent(source=InputContentDataSource(type="data", value=_PNG_B64, mime_type="image/png"))
        for _ in range(MAX_ATTACHMENTS_PER_MESSAGE + 1)
    ]
    with pytest.raises(ValueError, match="Too many attachments"):
        materialize_non_native_parts(too_many, thread_id="t-limit", attachments_root=tmp_path)

    huge_b64 = base64.b64encode(b"a" * (MAX_ATTACHMENT_BYTES + 10)).decode("ascii")
    with pytest.raises(ValueError, match="exceeds maximum size"):
        materialize_non_native_parts(
            [ImageInputContent(source=InputContentDataSource(type="data", value=huge_b64, mime_type="image/png"))],
            thread_id="t-size",
            attachments_root=tmp_path,
        )


def test_sanitize_filename_strips_traversal() -> None:
    assert sanitize_attachment_filename("../../etc/passwd") == "passwd"
    assert sanitize_attachment_filename("", mime_type="image/png") == "attachment.png"


def test_sessions_multimodal_roundtrip_snapshot_turns_and_html(tmp_path: Path) -> None:
    store = SessionStore(sessions_dir=tmp_path / "sessions")
    messages: list[ModelMessage] = [
        ModelRequest(
            parts=[
                UserPromptPart(
                    content=[
                        BinaryContent(data=_PNG_BYTES, media_type="image/png"),
                    ]
                )
            ]
        ),
        ModelResponse(parts=[TextPart(content="I see a 1x1 PNG.")]),
    ]

    summary = store.save(
        session_id="sess-img",
        workspace_dir=tmp_path,
        agent_name="ara",
        model="test",
        messages=messages,
    )
    assert summary.title == "Image attachment"

    loaded_meta, loaded_msgs = store.load("sess-img")
    assert loaded_meta.title == "Image attachment"

    turns = list_user_turns(loaded_msgs)
    assert len(turns) == 1
    assert "image/png" in turns[0].preview

    snapshot = messages_to_agui_snapshot(loaded_msgs)
    assert len(snapshot.messages) == 2
    user_msg = snapshot.messages[0]
    assert isinstance(user_msg, UserMessage)
    assert isinstance(user_msg.content, list)
    assert isinstance(user_msg.content[0], ImageInputContent)
    assert user_msg.content[0].source.mime_type == "image/png"
    assert user_msg.content[0].source.value == _PNG_B64

    html = export_session_html(loaded_meta, loaded_msgs)
    assert f"data:image/png;base64,{_PNG_B64}" in html


def test_provider_common_extracts_binary_attachments() -> None:
    msgs: list[ModelMessage] = [
        ModelRequest(
            parts=[
                UserPromptPart(
                    content=[
                        "Describe this",
                        BinaryContent(data=_PNG_BYTES, media_type="image/png"),
                    ]
                )
            ]
        )
    ]
    atts = extract_latest_user_attachments(msgs)
    assert len(atts) == 1
    assert atts[0].media_type == "image/png"
    assert atts[0].data == _PNG_BYTES

    part = msgs[0].parts[0]
    assert isinstance(part, UserPromptPart)
    flattened = format_user_part(part)
    assert "Describe this" in flattened
    assert "image/png" in flattened


def test_server_thread_run_accepts_multimodal_content(tmp_path: Path) -> None:
    seen_parts: list[object] = []

    def _model(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        for msg in messages:
            if isinstance(msg, ModelRequest):
                for part in msg.parts:
                    if isinstance(part, UserPromptPart):
                        seen_parts.append(part.content)
        return ModelResponse(parts=[TextPart(content="Saw screenshot!")])

    async def _stream_model(messages: list[ModelMessage], _info: AgentInfo):
        for msg in messages:
            if isinstance(msg, ModelRequest):
                for part in msg.parts:
                    if isinstance(part, UserPromptPart):
                        seen_parts.append(part.content)
        yield "Saw screenshot!"

    agent = Agent(FunctionModel(_model, stream_function=_stream_model), name="ara-test")
    runtime = AraRuntime(
        agent,
        workspace_dir=tmp_path,
        session_store=SessionStore(sessions_dir=tmp_path / "sessions"),
        enable_persistence=True,
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=False,
        enable_a2ui=False,
    )
    app = create_agui_app(runtime, serve_web=False)

    with TestClient(app) as client:
        health = client.get("/health")
        assert health.status_code == 200
        assert health.json().get("multimodalInput") is True

        resp = client.post(
            "/threads/thread-mm/runs",
            json={
                "content": [
                    {"type": "text", "text": "What is in this screenshot?"},
                    {
                        "type": "image",
                        "source": {
                            "type": "data",
                            "value": _PNG_B64,
                            "mimeType": "image/png",
                        },
                        "metadata": {"filename": "screenshot.png"},
                    },
                ]
            },
        )
        assert resp.status_code == 202, resp.text

        # Wait briefly for detached run completion via snapshot polling
        snap = None
        for _ in range(50):
            r = client.get("/threads/thread-mm/snapshot")
            assert r.status_code == 200
            snap = r.json()
            if snap["status"] == "idle" and snap["snapshot"]["messages"]:
                break
            import time

            time.sleep(0.05)

        assert snap is not None
        assert len(seen_parts) >= 1
        last_user = seen_parts[-1]
        assert isinstance(last_user, list)
        assert any(isinstance(x, BinaryContent) and x.media_type == "image/png" for x in last_user)

        # Snapshot preserves the image for web/TUI reload
        snap_msgs = snap["snapshot"]["messages"]
        assert snap_msgs[0]["role"] == "user"
        assert isinstance(snap_msgs[0]["content"], list)
        assert any(p.get("type") == "image" for p in snap_msgs[0]["content"])

    assert extract_text_from_content(
        [ImageInputContent(source=InputContentDataSource(type="data", value=_PNG_B64, mime_type="image/png"), metadata={"filename": "shot.png"})],
        include_attachment_fallback=True,
    ) == "[Attachment: shot.png]"
