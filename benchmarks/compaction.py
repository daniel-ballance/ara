"""Offline comparison of Harness compaction requests. Run with uv run python benchmarks/compaction.py."""

import asyncio

from pydantic import BaseModel
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai_harness.compaction import (
    InContextCompaction,
    SummarizingCompaction,
    compact_now,
    estimate_token_count,
)


class Measurement(BaseModel):
    strategy: str
    initial_tokens: int
    request_tokens: int
    shared_prefix_tokens: int
    compacted_tokens: int
    compacted_messages: int


def history() -> list[ModelMessage]:
    messages: list[ModelMessage] = []
    for turn in range(40):
        call_id = f"read-{turn}"
        path = f"module_{turn}.py"
        content = "".join(f"def item_{i}(): return {turn * 400 + i}\n" for i in range(400))
        messages.extend(
            [
                ModelRequest(parts=[UserPromptPart(f"Check {path} for missing items.")]),
                ModelResponse(parts=[ToolCallPart("read_file", {"path": path}, tool_call_id=call_id)]),
                ModelRequest(parts=[ToolReturnPart("read_file", content, tool_call_id=call_id)]),
                ModelResponse(parts=[TextPart(f"{path} contains 400 items.")]),
            ]
        )
    messages.append(ModelRequest(parts=[UserPromptPart("Report the final count.")]))
    return messages


async def measure(strategy: SummarizingCompaction | InContextCompaction) -> Measurement:
    messages = history()
    requests: list[list[ModelMessage]] = []

    async def summarize(sent: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        requests.append(sent)
        text = "The assistant checked 40 modules with 400 items each."
        if isinstance(strategy, InContextCompaction):
            text = f"<compaction><summary>{text}</summary></compaction>"
        return ModelResponse(parts=[TextPart(text)])

    compacted = await compact_now(strategy, messages, model=FunctionModel(summarize))
    (request,) = requests
    # The preceding request had not yet received its final assistant reply or the new prompt.
    prefix = []
    for prior, sent in zip(messages[:-2], request, strict=False):
        if prior.parts != sent.parts:
            break
        prefix.append(prior)
    return Measurement(
        strategy=strategy.strategy_id,
        initial_tokens=estimate_token_count(messages),
        request_tokens=estimate_token_count(request),
        shared_prefix_tokens=estimate_token_count(prefix),
        compacted_tokens=estimate_token_count(compacted),
        compacted_messages=len(compacted),
    )


async def main() -> None:
    for strategy in (SummarizingCompaction(keep_tokens=50_000), InContextCompaction()):
        print((await measure(strategy)).model_dump_json())


if __name__ == "__main__":
    asyncio.run(main())
