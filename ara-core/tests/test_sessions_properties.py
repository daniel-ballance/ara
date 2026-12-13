"""Bounded properties for real Pydantic AI session histories."""

import re
from pathlib import Path
from string import ascii_letters, digits
from tempfile import TemporaryDirectory

import pytest
from hypothesis import example, given, settings, strategies as st
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    RetryFeedbackPart,
    RetryInfo,
    RetryPromptPart,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)

from ara.core.session import USER_CANCELLED_TOOL_RETURN_CONTENT, close_user_cancelled_tool_calls
from ara.core.sessions import (
    SessionStore,
    _validate_session_id,
    messages_to_agui_snapshot,
    sanitize_resumed_messages,
    slice_messages_through_turn,
)

pytestmark = pytest.mark.filterwarnings("ignore:`RetryPromptPart` is deprecated")
bounded = settings(max_examples=100, derandomize=True, deadline=None)
sample_text = st.text(max_size=24)
session_id = st.text(alphabet=ascii_letters + digits + "_-", min_size=1, max_size=24)


@st.composite
def histories(draw, *, min_turns: int = 0, legacy_retries: bool = True) -> list[ModelMessage]:
    """Each response can be interrupted, even after some of its parallel calls answered."""
    messages: list[ModelMessage] = []
    carry = []
    for turn in range(draw(st.integers(min_turns, 5))):
        prompt = UserPromptPart(f"turn {turn}: {draw(sample_text)}")
        messages.append(ModelRequest(parts=[*carry, prompt]))
        carry = []
        for step in range(draw(st.integers(0, 3))):
            parts = [draw(st.builds(TextPart, sample_text) | st.builds(ThinkingPart, sample_text))]
            replies = []
            # IDs can be reused by a later response. Within a response, calls are distinct.
            for index, outcome in enumerate(
                draw(st.lists(st.sampled_from(("missing", "return", "retry")), max_size=3))
            ):
                call_id = f"call-{index}"
                parts.append(ToolCallPart("tool", {"step": step}, tool_call_id=call_id))
                content = draw(sample_text)
                if outcome == "return":
                    replies.append(ToolReturnPart("tool", content, tool_call_id=call_id))
                elif outcome == "retry":
                    if legacy_retries:
                        replies.append(RetryPromptPart(content, tool_name="tool", tool_call_id=call_id))
                    else:
                        replies.append(ToolReturnPart("tool", content, tool_call_id=call_id, outcome="retried"))
            messages.append(ModelResponse(parts=parts))
            if draw(st.booleans()):
                if legacy_retries:
                    replies.append(RetryPromptPart("Try again", tool_call_id="call-0"))
                else:
                    replies.append(RetryFeedbackPart(content="Try again", retry=RetryInfo(cause="model_retry")))
            if replies:
                if step == 0 and draw(st.booleans()):
                    carry = replies
                    break
                messages.append(ModelRequest(parts=replies))
    if carry:
        messages.append(ModelRequest(parts=carry))
    return messages


def prompts(messages: list[ModelMessage]) -> list[UserPromptPart]:
    return [part for message in messages for part in message.parts if isinstance(part, UserPromptPart)]


def calls(messages: list[ModelMessage]) -> list[ToolCallPart]:
    return [part for message in messages for part in message.parts if isinstance(part, ToolCallPart)]


def results(messages: list[ModelMessage]) -> list[ToolReturnPart | RetryPromptPart]:
    # Pydantic AI counts tool-bound legacy retries as results. Response-level feedback
    # has no tool name and must not consume a call even when its ID matches.
    return [
        part
        for message in messages
        for part in message.parts
        if isinstance(part, ToolReturnPart)
        or (isinstance(part, RetryPromptPart) and part.tool_name is not None)
    ]


def assert_paired(messages: list[ModelMessage]) -> None:
    pending = set()
    for message in messages:
        for call in calls([message]):
            assert call.tool_call_id not in pending, "An earlier call with this ID is still open"
            pending.add(call.tool_call_id)
        for result in results([message]):
            assert result.tool_call_id in pending, "Tool result has no preceding open call"
            pending.remove(result.tool_call_id)
    assert not pending, f"Calls missing results: {pending}"


def assert_preserves_tool_history(original: list[ModelMessage], repaired: list[ModelMessage]) -> None:
    assert calls(repaired) == calls(original)
    remaining = results(repaired)
    for result in results(original):
        remaining.remove(result)
    assert all(isinstance(part, ToolReturnPart) for part in remaining)


@bounded
@given(histories())
def test_resume_repairs_every_call(messages):
    repaired = sanitize_resumed_messages(messages)
    assert_paired(repaired)
    assert_preserves_tool_history(messages, repaired)
    assert sanitize_resumed_messages(repaired) == repaired


@bounded
@given(histories())
def test_cancel_repairs_every_call(messages):
    repaired = close_user_cancelled_tool_calls(messages)
    assert_paired(repaired)
    assert_preserves_tool_history(messages, repaired)
    assert close_user_cancelled_tool_calls(repaired) == repaired


@bounded
@given(histories())
def test_cancel_labels_only_new_results(messages):
    repaired = close_user_cancelled_tool_calls(messages)
    remaining = results(repaired)
    for original in results(messages):
        remaining.remove(original)
    assert all(
        isinstance(part, ToolReturnPart) and part.content == USER_CANCELLED_TOOL_RETURN_CONTENT
        for part in remaining
    )


@bounded
@given(histories(min_turns=1), st.data())
def test_slice_preserves_exact_turn_prefix(messages, data):
    turns = [i for i, message in enumerate(messages) if prompts([message])]
    index = data.draw(st.integers(0, len(turns) - 1), label="turn_index")
    stop = turns[index + 1] if index + 1 < len(turns) else len(messages)
    sliced = slice_messages_through_turn(messages, index)
    assert prompts(sliced) == prompts(messages)[: index + 1]
    assert sum(bool(prompts([message])) for message in sliced) == index + 1
    assert_paired(sliced)
    assert calls(sliced) == calls(messages[:stop])


@bounded
@given(sample_text, sample_text)
def test_slice_preserves_result_shared_with_next_prompt(content, next_prompt):
    result = ToolReturnPart("tool", content, tool_call_id="call")
    messages = [
        ModelRequest(parts=[UserPromptPart("first")]),
        ModelResponse(parts=[ToolCallPart("tool", {}, tool_call_id="call")]),
        ModelRequest(parts=[result, UserPromptPart(f"next: {next_prompt}")]),
    ]
    sliced = slice_messages_through_turn(messages, 0)
    assert results(sliced) == [result]
    assert prompts(sliced) == prompts(messages)[:1]


@bounded
@given(histories())
def test_snapshot_projects_user_turns_and_tool_links(messages):
    snapshot = messages_to_agui_snapshot(messages).messages
    assert len({message.id for message in snapshot}) == len(snapshot)
    assert [message.content for message in snapshot if message.role == "user"] == [
        prompt.content for prompt in prompts(messages)
    ]
    assert [call.id for message in snapshot if message.role == "assistant"
            for call in (message.tool_calls or [])] == [
        call.tool_call_id for call in calls(messages)
    ]
    assert [message.tool_call_id for message in snapshot if message.role == "tool"] == [
        part.tool_call_id for part in results(messages)
    ]


@bounded
@given(session_id)
def test_session_id_accepts_valid_ids(value):
    assert _validate_session_id(value) == value


invalid_chars = st.sampled_from(
    [".", "/", "\\", "*", "?", "[", "]", "\x00", "\x1f", " ", "\t", "\n", "\u2003"]
)
invalid_ids = sample_text.filter(lambda text: re.fullmatch(r"[A-Za-z0-9_-]+", text) is None)


@bounded
@given(
    invalid_ids
    | st.tuples(invalid_chars, session_id).map("".join)
    | st.tuples(session_id, invalid_chars).map("".join)
)
def test_session_id_rejects_invalid_ids(value):
    with pytest.raises(ValueError, match="Invalid session id"):
        _validate_session_id(value)


@bounded
@given(
    histories(legacy_retries=False),
    session_id,
    st.fixed_dictionaries({
        "title": sample_text.map(lambda value: f"Title: {value}"),
        "pinned": st.booleans(),
        "archived": st.booleans(),
        "parent_session_id": st.none() | session_id,
        "parent_turn_index": st.none() | st.integers(0, 10),
        "project_id": st.none() | session_id,
        "branch": st.none() | sample_text,
    }),
)
def test_session_persistence_round_trips(messages, sid, metadata):
    with TemporaryDirectory() as directory:
        workspace = Path(directory)
        store = SessionStore(workspace / "sessions")
        summary = store.save(
            session_id=sid, workspace_dir=workspace, agent_name="test", model="test:model",
            messages=messages, **metadata,
        )
        assert summary.model_dump(include=metadata.keys()) == {**metadata, "title": metadata["title"].strip()}
        assert summary.message_count == len(messages)
        assert store.load(sid, sanitize=False) == (summary, messages)


@bounded
@given(histories(legacy_retries=False), session_id, st.text(alphabet="a\n\r\u0085\u2028\u2029", max_size=12))
@example([], "session", "\u2028")
def test_update_meta_preserves_message_bytes(messages, sid, text):
    messages = [*messages, ModelRequest(parts=[UserPromptPart(text)])]
    with TemporaryDirectory() as directory:
        workspace = Path(directory)
        store = SessionStore(workspace)
        summary = store.save(
            session_id=sid, workspace_dir=workspace, agent_name="test", model="test:model",
            messages=messages,
        )
        file = workspace / f"{sid}.jsonl"
        _, _, body = file.read_bytes().partition(b"\n")
        updated = store.update_meta(sid, title="Updated", pinned=True)
        assert updated == summary.model_copy(update={"title": "Updated", "pinned": True})
        assert file.read_bytes().partition(b"\n")[2] == body
        assert store.load(sid, sanitize=False) == (updated, messages)


@bounded
@given(sample_text, sample_text)
def test_load_preserves_meaning_of_legacy_retries(tool_feedback, response_feedback):
    # The upstream adapter intentionally translates legacy records even for
    # sanitize=False. Only canonical history should round-trip by object equality.
    messages = [
        ModelResponse(parts=[ToolCallPart("tool", {}, tool_call_id="call")]),
        ModelRequest(parts=[
            RetryPromptPart(tool_feedback, tool_name="tool", tool_call_id="call"),
            RetryPromptPart(response_feedback),
        ]),
    ]
    with TemporaryDirectory() as directory:
        workspace = Path(directory)
        store = SessionStore(workspace)
        summary = store.save(
            session_id="session", workspace_dir=workspace, agent_name="test",
            model="test:model", messages=messages,
        )
        loaded_summary, loaded = store.load("session", sanitize=False)
        assert loaded_summary == summary
        request = loaded[-1]
        assert isinstance(request, ModelRequest)
        tool_result, feedback = request.parts
        assert isinstance(tool_result, ToolReturnPart)
        assert (tool_result.tool_call_id, tool_result.content, tool_result.outcome) == (
            "call", tool_feedback, "retried",
        )
        assert isinstance(feedback, RetryFeedbackPart)
        assert feedback.content == response_feedback


@bounded
@given(session_id, st.sampled_from(["image", "audio", "video", "document"]))
def test_snapshot_media_round_trip_preserves_identity(identifier, kind):
    from pydantic_ai.messages import AudioUrl, DocumentUrl, ImageUrl, VideoUrl
    from pydantic_ai.ui.ag_ui import AGUIAdapter

    from ara._shims.ag_ui import get_ui_message_id
    from ara.core.attachments import agui_content_to_user_content

    cls, extension = {
        "image": (ImageUrl, "png"), "audio": (AudioUrl, "wav"),
        "video": (VideoUrl, "mp4"), "document": (DocumentUrl, "pdf"),
    }[kind]
    media = cls(url=f"https://example.invalid/file.{extension}", identifier=identifier)
    request = ModelRequest(parts=[UserPromptPart(["inspect", media])])
    snapshot = messages_to_agui_snapshot([request]).messages
    user, = snapshot
    text, restored = agui_content_to_user_content(user.content)
    assert text == "inspect"
    assert isinstance(restored, cls)
    assert (restored.url, restored.identifier) == (media.url, identifier)
    loaded, = AGUIAdapter.load_messages(snapshot)
    assert get_ui_message_id(loaded) == user.id
    assert messages_to_agui_snapshot([loaded]).messages == snapshot
