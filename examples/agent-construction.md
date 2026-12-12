# Configuring agent construction

## Limit concurrent tool calls

Set a process default before starting Ara. This also works with the bundled profiles.

```sh
ARA_MAX_TOOL_CONCURRENCY=4 uv run ara serve
```

To choose a different limit for one profile, add this to its YAML.

```yaml
metadata:
  max_tool_concurrency: 2
```

Python callers can pass `max_tool_concurrency=2` to `load_agent`, `load_bound_agent` or `build_agent_from_spec`. The Python argument takes precedence over profile metadata, then the process default. Values must be positive integers. By default, Pydantic AI adds no concurrency limit.

Each run gets its own limit. Other runs, workflow children and work started inside a tool have their own execution lifetimes. A limit of two on an agent does not cap the whole service at two running tasks.

## Resolve capabilities by name

Ara supplies a Pydantic AI `CapabilityNamespace` to `Agent.from_spec`. It maps public Harness names and Ara adapters to lazy imports. It leaves Pydantic AI's built-ins in place unless an Ara adapter overrides one. YAML can use the same names inside wrappers.

```yaml
capabilities:
  - PrefixTools:
      prefix: project
      capability:
        FileSystem:
          read_only: true
          tools: [read_file, list_directory]
```

The agent sees `project_read_file` and `project_list_directory`. Workspace binding and read-only detection inspect the wrapped filesystem. YAML cannot supply an arbitrary Python import path through a capability name. Installed packages do not automatically register entry points with this namespace.

## Read-only tool declarations

Ara's MCP skill, resource and prompt readers publish `ToolAnnotations(read_only=True)`. Their shared decorator also sets the corresponding metadata flag for Harness 0.81 Code Mode speculation. Ara's MCP server authorization checks remain separate from these hints.
