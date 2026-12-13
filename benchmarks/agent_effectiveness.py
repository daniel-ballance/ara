"""Opt-in provider probes. Only synthetic data and a deterministic lookup tool are supplied."""

import asyncio
import re
from time import perf_counter
from typing import Annotated, Literal

import typer

from pydantic import BaseModel
from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage, ModelRequest, ModelResponse, TextPart, UserPromptPart
from pydantic_ai.models import Model, infer_model
from pydantic_ai.usage import RunUsage, UsageLimits
from pydantic_ai_harness import AdaptiveReasoning
from pydantic_ai_harness.compaction import InContextCompaction, SummarizingCompaction, compact_now

from ara.providers import is_ara_model, resolve_model


class Observation(BaseModel):
    model: str
    case: str
    seconds: float
    requests: int
    input_tokens: int
    cached: int
    output_tokens: int
    reasoning: int | None
    correct: bool | None


def report(model: Model, case: str, start: float, usage: RunUsage, correct: bool | None = None):
    result = Observation(
        model=model.model_name, case=case, seconds=round(perf_counter() - start, 2),
        requests=usage.requests, input_tokens=usage.input_tokens, cached=usage.cache_read_tokens,
        output_tokens=usage.output_tokens, reasoning=usage.details.get("reasoning_tokens"), correct=correct,
    )
    print(result.model_dump_json(), flush=True)


async def effort(model: Model, adaptive: bool, seed: int):
    agent = Agent(model, capabilities=[AdaptiveReasoning(deliberate="high", routine="low")] if adaptive else [])
    calls = []

    @agent.tool_plain
    def lookup(key: str) -> str:
        """Read the named entry from the synthetic ledger."""
        calls.append(key)
        if key == "start":
            return f"Next key is batch{seed}. Subtract 13 from its value."
        if key == f"batch{seed}":
            return str(394 + seed)
        return "Unknown key"

    start = perf_counter()
    result = await agent.run(
        "Use lookup on start, then look up the indicated key and follow the arithmetic rule. "
        "Return only the integer.",
        model_settings={} if adaptive else {"thinking": "high"},
        usage_limits=UsageLimits(request_limit=5),
    )
    correct = calls == ["start", f"batch{seed}"] and result.output.strip() == str(381 + seed)
    report(model, "adaptive" if adaptive else "fixed-high", start, result.usage, correct)


def transcript(seed: int) -> list[ModelMessage]:
    messages = []
    for i in range(8):
        rows = " ".join(f"item{j}={j * 3 + i}" for j in range(100))
        messages.extend([
            ModelRequest(parts=[UserPromptPart(
                f"Keep checkpoint {seed + i * 17} for block {i}. Acknowledge only. Inventory follows. {rows}"
            )]),
            ModelResponse(parts=[TextPart("OK")]),
        ])
    return messages


async def compact(model: Model, in_context: bool, seed: int):
    messages = transcript(seed)
    case = "in-context" if in_context else "summarize"
    agent = Agent(model)
    start = perf_counter()
    prior = await agent.run(message_history=messages[:-1])
    report(model, case + "-warm", start, prior.usage)
    question = "Return only the checkpoint numbers for blocks 0, 4 and 7 in that order."
    history = [*prior.all_messages(), ModelRequest(parts=[UserPromptPart(question)])]
    strategy = InContextCompaction() if in_context else SummarizingCompaction(keep_tokens=1400)
    usage = RunUsage()
    start = perf_counter()
    reduced = await compact_now(strategy, history, model=model, usage=usage, conversation_id=prior.conversation_id)
    if len(reduced) >= len(history):
        raise RuntimeError("Compaction did not shorten history")
    report(model, case, start, usage)
    start = perf_counter()
    answer = await agent.run(message_history=reduced, conversation_id=prior.conversation_id)
    numbers = [int(n) for n in re.findall(r"\d+", answer.output)]
    report(model, case + "-recall", start, answer.usage, numbers == [seed, seed + 68, seed + 119])


async def run(ref: str, rounds: int, case: str):
    model = resolve_model(ref) if is_ara_model(ref) else infer_model(ref)
    async with model:
        for i in range(rounds):
            for probe in (effort, compact):
                if case in ("both", probe.__name__):
                    for option in ((False, True) if i % 2 == 0 else (True, False)):
                        async with asyncio.timeout(120):
                            await probe(model, option, 7312 + i * 311)


def main(
    model: str,
    rounds: Annotated[int, typer.Option(min=1)] = 1,
    case: Literal["effort", "compact", "both"] = "both",
):
    """Run synthetic tasks against a live provider. Consumes provider quota."""
    asyncio.run(run(model, rounds, case))


if __name__ == "__main__":
    typer.run(main)
