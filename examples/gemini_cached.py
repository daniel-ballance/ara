"""Read a shared document with direct Gemini, using a short-lived explicit cache."""

import asyncio
from pathlib import Path

import typer
from google.genai import Client, types
from pydantic_ai.agent.spec import AgentSpec
from pydantic_ai.models.google import GoogleModel, GoogleModelSettings
from pydantic_ai.providers.google import GoogleProvider

from ara.agent_spec import build_agent_from_spec


async def answer(client: Client, model: str, document: str, questions: list[str], ttl: int) -> list[str]:
    """Keep both the source and instructions in the same Gemini resource for independent calls."""
    cache = await client.aio.caches.create(
        model=model,
        config=types.CreateCachedContentConfig(
            contents=document,
            system_instruction="Answer only from the document. Say when it lacks evidence.",
            ttl=f"{ttl}s",
        ),
    )
    if not cache.name:
        raise RuntimeError("Gemini returned an unnamed cache")
    try:
        # Cached requests omit request-level instructions and tool declarations.
        spec = AgentSpec(model_settings=GoogleModelSettings(google_cached_content=cache.name))
        agent = build_agent_from_spec(spec, model=GoogleModel(model, provider=GoogleProvider(client=client)))
        return [(await agent.run(question)).output for question in questions]
    finally:
        await client.aio.caches.delete(name=cache.name)


def main(document: Path, model: str, questions: list[str], ttl: int = typer.Option(600, min=1)) -> None:
    """Send DOCUMENT to the Gemini API and ask one or more QUESTIONS against it."""
    async def run() -> None:
        with Client() as client:
            async with client.aio:
                for result in await answer(client, model, document.read_text(), questions, ttl):
                    typer.echo(result)

    asyncio.run(run())


if __name__ == "__main__":
    typer.run(main)
