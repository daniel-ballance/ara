"""SHIM(pydantic-ai-harness): Bridge MCP `ctx.elicit()` to Harness `AskUser` answerers.
Remove when: `pydantic-ai-harness` ships a built-in `AskUser` elicitation handler for `MCPToolset`.

Why this shim exists:
  `pydantic_ai.mcp.MCPToolset` accepts `elicitation_handler=`, and
  `pydantic_ai_harness.AskUser` defines typed interactive question/answer
  models, but there is no built-in adapter translating MCP elicitation schemas
  into `AskUserRequest` / `AskUserResponse`.

What this shim provides:
  `make_ask_user_elicitation_handler(answerer)` translates an MCP elicitation
  form schema (booleans, enums, strings, numbers) into a `AskUserRequest` of
  `Question`s, invokes the Harness `AskUser` answerer, and converts the picked
  `AskUserResponse` back into FastMCP's `ElicitResult` (`accept`, `decline`,
  or `cancel`).

Note on MCP 2.0 (`2026-07-28`):
  Server-initiated `elicitation/create` requests are supported on stateful
  (`mode="legacy"` / `2025-11-25`) connections and via task `input_required`
  on `2026-07-28`. This handler works identically for both.

Remove when:
  `pydantic-ai-harness` ships a built-in `AskUser` elicitation handler for
  `MCPToolset`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from pydantic_ai_harness.ask_user import (
    AskUserRequest,
    AskUserResponse,
    Question,
    QuestionOption,
)

try:
    from fastmcp.client.elicitation import ElicitationHandler, ElicitResult
except ImportError as exc:  # pragma: no cover - guarded optional extra
    raise ImportError(
        "MCP elicitation shim requires the `mcp` extra (`fastmcp>=4.0.0`). "
        "Install with: uv sync --extra mcp"
    ) from exc

AskUserAnswererFn = Callable[[AskUserRequest], Awaitable[AskUserResponse] | AskUserResponse]


def _extract_schema(params: Any) -> dict[str, Any]:
    """Pull the JSON schema dict out of FastMCP's `ElicitRequestFormParams`."""
    raw = getattr(params, "requested_schema", None) or getattr(params, "requestedSchema", None)
    if isinstance(raw, dict):
        return raw
    if hasattr(raw, "model_dump"):
        return dict(raw.model_dump())
    return {}


def _build_question(field_name: str, prop: dict[str, Any], prompt_prefix: str) -> Question:
    """Convert one JSON-schema property into an `AskUser` `Question`."""
    title = str(prop.get("title") or field_name)[:24]
    desc = str(prop.get("description") or "").strip()
    prompt = f"{prompt_prefix} — {desc}" if desc else f"{prompt_prefix} ({field_name})"
    ptype = prop.get("type")

    if isinstance(prop.get("enum"), list) and prop["enum"]:
        options = tuple(
            QuestionOption(label=str(val), description=f"Choose {val!r}")
            for val in prop["enum"]
        )
        return Question(header=title, question=prompt, options=options, multi_select=False)

    if ptype == "boolean":
        return Question(
            header=title,
            question=prompt,
            options=(
                QuestionOption(label="Yes", description="Confirm / set true"),
                QuestionOption(label="No", description="Decline / set false"),
            ),
            multi_select=False,
        )

    default_val = prop.get("default")
    options_list = [
        QuestionOption(
            label=str(default_val) if default_val is not None else "Confirm",
            description="Accept default or type a custom value",
        ),
        QuestionOption(label="Cancel", description="Decline this request"),
    ]
    return Question(header=title, question=prompt, options=tuple(options_list), multi_select=False)


def _coerce_value(raw: str, prop: dict[str, Any]) -> Any:
    """Coerce a selected label or custom string back into the MCP schema's expected type."""
    ptype = prop.get("type")
    if ptype == "boolean":
        return raw.strip().lower() in ("yes", "true", "1", "y", "confirm")
    if ptype == "integer":
        try:
            return int(raw.strip())
        except ValueError:
            return raw
    if ptype == "number":
        try:
            return float(raw.strip())
        except ValueError:
            return raw
    return raw


def make_ask_user_elicitation_handler(answerer: AskUserAnswererFn) -> ElicitationHandler:
    """Create a FastMCP `elicitation_handler` backed by a Harness/Pax `AskUser` answerer."""

    async def _handler(
        message: str,
        response_type: type[Any] | None,
        params: Any,
        _ctx: Any,
    ) -> ElicitResult[dict[str, Any]]:
        del response_type
        schema = _extract_schema(params)
        properties = schema.get("properties")
        if not isinstance(properties, dict) or not properties:
            # Bare confirmation fallback when the server supplies no object properties.
            req = AskUserRequest(
                questions=(
                    Question(
                        header="MCP Prompt",
                        question=message,
                        options=(
                            QuestionOption(label="Accept", description="Allow the MCP server request"),
                            QuestionOption(label="Decline", description="Decline the request"),
                        ),
                        multi_select=False,
                    ),
                )
            )
            resp = answerer(req)
            if asyncio.iscoroutine(resp) or isinstance(resp, Awaitable):
                resp = await resp
            if resp.cancelled or not resp.answers:
                return ElicitResult(action="cancel")
            picked = resp.answers[0].selected[0] if resp.answers[0].selected else ""
            if picked.lower() == "accept":
                return ElicitResult(action="accept", content={})
            return ElicitResult(action="decline")

        field_order: list[tuple[str, str, dict[str, Any]]] = []
        questions: list[Question] = []
        for field_name, raw_prop in properties.items():
            prop = raw_prop if isinstance(raw_prop, dict) else {}
            q = _build_question(field_name, prop, message)
            field_order.append((field_name, q.header, prop))
            questions.append(q)

        req = AskUserRequest(questions=tuple(questions))
        resp = answerer(req)
        if asyncio.iscoroutine(resp) or isinstance(resp, Awaitable):
            resp = await resp

        if resp.cancelled:
            return ElicitResult(action="cancel")

        answers_by_header = {a.header: a for a in resp.answers}
        content: dict[str, Any] = {}
        for field_name, header, prop in field_order:
            ans = answers_by_header.get(header)
            if ans is None:
                continue
            chosen = (
                ans.custom_answer
                if ans.custom_answer is not None
                else (ans.selected[0] if ans.selected else "")
            )
            if chosen.strip().lower() == "cancel" and prop.get("type") != "boolean":
                return ElicitResult(action="decline")
            content[field_name] = _coerce_value(chosen, prop)

        return ElicitResult(action="accept", content=content)

    return _handler
