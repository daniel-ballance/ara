# Reasoning, model instructions and structured workflows

## Choose effort per request

Choose **Adaptive** in the web or terminal effort picker, or enter `/effort adaptive`. Ara asks for high effort at turn start, after a failed tool call or on retry feedback. A request following only successful tool results gets low effort. This applies to the next request, so the call that reads a file might use high effort and the request that sees its results might use low effort.

Use `/effort medium` to keep a fixed level or `/effort default` to return to the model or agent policy. The existing `auto` alias still means default. Clients can select a level for one run with `forwardedProps.ara.reasoningEffort` without changing later runs.

Models that lack configurable thinking may ignore effort. A Claude Code or Google Antigravity tool return resumes the existing SDK turn, so the backend may keep its current effort until the next prompt. Provider-specific effort settings may also take precedence.

## Configure a profile

To set a default policy for an agent, add these capabilities to its YAML. The explicit effort selected in Ara takes precedence over the profile's adaptive policy.

```yaml
capabilities:
  - AdaptiveReasoning:
      deliberate: high
      routine: low
  - ModelInstructions:
      instructions:
        "chatgpt:gpt-*": "Include a short verification checklist after code changes."
        "claude-*": "Group review findings by severity."
        "*": "Cite file paths when explaining code."
```

The first matching instruction wins. A pattern with a colon matches a provider-qualified model ID. Other patterns match model names. Put specific patterns first and a catch-all last. Pydantic AI evaluates the mapping for each model attempted by the `ModelFallback` capability.

## Request structured workflow results

The bundled `ara` agent enables per-call schemas on its read-only `researcher` and `reviewer`. The `worker` keeps its declared output. Other workflow entries opt in individually.

```yaml
capabilities:
  - DynamicWorkflow:
      inherit_model: true
      agents:
        - name: reviewer
          description: Review code for regressions.
          read_only: true
          allow_output_schema: true
```

A `run_workflow` script can then request a validated object and read its fields directly.

```python
review = await reviewer(
    task="Count the regressions in the supplied diff.",
    output_schema={
        "type": "object",
        "properties": {"count": {"type": "integer", "minimum": 0}},
        "required": ["count"],
        "additionalProperties": False,
    },
)
review["count"]
```

Harness validates each result and can ask the child to retry an invalid answer. Omitting `output_schema` uses the child’s ordinary output type. Supplying it replaces that type for the call. Leave the option disabled for children whose declared output contract must always apply.

## Combine reviews

Ask the bundled Ara agent to use its [parallel-review skill](../ara-core/src/ara/skills/parallel-review/SKILL.md) on a named diff. Two read-only reviewers inspect correctness and failure handling concurrently. The workflow validates findings, combines exact location and normalized text matches, keeps both suggested tests, and sorts by priority. It returns a Canvas table for clients that advertise one. The agent verifies findings before presenting them. A single reviewer failure leaves the review incomplete.

The [live effort and recall benchmark](../benchmarks/compaction.md#live-provider-sample) includes the commands, raw measurements and limitations.
