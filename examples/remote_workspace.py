"""Offline by default. Pass --live to exercise a short-lived Bedrock AgentCore workspace."""

import asyncio

import typer
from pydantic_ai import RunContext
from pydantic_ai.agent.spec import AgentSpec
from pydantic_ai.usage import RunUsage
from pydantic_ai.models.test import TestModel
from pydantic_ai_harness import BedrockAgentCoreSandbox

from ara.agent_spec import build_agent_from_spec


async def probe(region: str, live: bool) -> None:
    spec = AgentSpec(capabilities=[
        {"BedrockAgentCoreSandbox": {"region_name": region, "session_timeout": 300}},
        {"FileSystem": {"read_only": True, "tools": ["list_directory"]}},
    ])
    model = TestModel(call_tools=["list_directory"])
    agent = build_agent_from_spec(spec, model=model)
    sandbox = next(c for c in agent.root_capability.capabilities if isinstance(c, BedrockAgentCoreSandbox))
    if not live:
        typer.echo(f"Configured {sandbox.code_interpreter} in {region}. No AWS session started.")
        return

    # Capture the actual backend so cleanup can also run after a failed model turn.
    backend = sandbox.get_workspace(RunContext(deps=None, model=model, usage=RunUsage()), ref=None)
    if backend is None:
        raise RuntimeError("No remote backend was available")
    try:
        result = await agent.run("List the remote directory", workspace=backend)
        if backend.ref is None:
            raise RuntimeError("No remote session was used")
        typer.echo(result.output)
    finally:
        if backend.ref is not None:
            await sandbox.destroy(backend.ref)


def main(region: str = "us-east-1", live: bool = False) -> None:
    """Validate the sandbox profile or start a billable AWS session with --live."""
    asyncio.run(probe(region, live))


if __name__ == "__main__":
    typer.run(main)
