# Browser, file and model capabilities

## Reuse a browser profile

The bundled browser starts lazily with a temporary profile. To retain logins, edit its existing `CDPBrowser` entry in a trusted custom agent profile. This example also enables Harness's `browser_drive` tool and its visible overlay.

```yaml
capabilities:
  - CDPBrowser:
      profile: qa
      defer_loading: true
      headless: false
      overlay: true
      allowed_domains: [example.com]
      driver:
        model: openai:gpt-5
        text_model: openai:gpt-5
        max_steps: 8
        max_page_chars: 5000
```

Use a driver model available to your account. The driver makes extra model requests and sends page content to the selected provider. You can also supply a single model string or use `{model: ..., settings: {...}}` for any driver model. Set `tiebreak_model` to consult a second model on uncertain choices. Omit `driver` for raw CDP alone.

`profile` accepts up to 48 lowercase ASCII letters, digits, underscores or hyphens, starting with a letter or digit. Ara binds it under the project state directory in `browser-profiles/<workspace hash>/<profile>`. This separates linked worktrees even when project state is shared. Ara rejects path traversal, existing symlinks and mixing `profile` with the native `user_data_dir`. In Python use `load_bound_agent` to provide the workspace. Unbound agents can use Harness's explicit `user_data_dir` with a new, dedicated directory.

Treat this directory like credentials. Runs in one workspace using the same name can share cookies and storage. Use different profiles across trust boundaries. Keep private-address restrictions enabled and restrict domains to what the workflow needs. Close Chrome before removing the dedicated directory to clear persistent state.

## Convert unsupported images

All five bundled agents use Harness `ConvertFiles`. When a model advertises a limited set of supported formats, Harness converts eligible raster attachments and tool results for that request. The original bytes remain in history. URLs, corrupt images, images over the pixel budget and models with unspecified image formats skip conversion. To limit decoded size and disable retention of converted bytes in memory, customize the entry.

```yaml
capabilities:
  - ConvertFiles:
      max_pixels: 12000000
      max_cached: 0
```

## Bound fallback attempts

Ara's main profile permits two passes through the model chain. The first pass counts. Pydantic AI retries eligible transient failures with backoff and respects deadlines. This can increase latency and requests during an outage. To adjust it, edit the existing `ModelFallback` entry.

```yaml
capabilities:
  - ModelFallback:
      models:
        - model: claude:claude-sonnet-5-5
          settings: {thinking: medium}
      passes: 2
      initial_delay: 1
      max_delay: 10
```

## Authorize installed capabilities

Only authorize trusted Python distributions. They execute with Ara's process permissions. A package declares its entry point in its own `pyproject.toml`.

```toml
[project.entry-points."pydantic_ai.capabilities"]
ProjectSearch = "example_search:ProjectSearch"
```

Install a wheel in Ara's environment or package overlay. Authorize the exact name and distribution in the operator's `~/.config/ara/capabilities.toml` (or the configured Ara user directory).

```toml
[capabilities]
ProjectSearch = "example-search"
```

After restart, an agent can select `ProjectSearch` by name. Ara rejects collisions with reserved names, missing or ambiguous entries, and modules shadowed outside the installation root. Use normal installed modules or packages with an `__init__.py`. Editable installs and namespace packages without a concrete top-level module are unsupported. Remove the authorization before uninstalling the package.

## Cache a document with direct Gemini

[gemini_cached.py](gemini_cached.py) uses a direct Gemini API key, creates a cache with a ten-minute lifetime by default, asks independent questions, and requests deletion even if a query fails. It sends document contents to Google and incurs provider charges. Use a model that supports caching and a document meeting its minimum token count.

```sh
uv run python examples/gemini_cached.py report.txt gemini-3.5-flash-lite 'What changed?' 'Which risks remain?' --ttl 300
```

The example uses a dedicated agent without tools. The cache owns system instructions and tool declarations, so setting `google_cached_content` on the normal agent would strip its request-level instructions and tools. The `google-ai:` Antigravity bridge uses ACP and does not expose this API.

## Evaluate a remote workspace

[remote_workspace.py](remote_workspace.py) constructs a Bedrock AgentCore profile with a scripted model and one read-only directory tool. Validate it offline with an isolated dependency.

```sh
uv run --with 'pydantic-ai-harness[bedrock-agentcore]' python examples/remote_workspace.py
```

Passing `--live --region us-east-1` starts a billable session with local AWS credentials and asks the tool to list the remote working directory. It sends no local project files. The example stops the session in a cleanup block and sets a five-minute lifetime in case cleanup fails. Credentials require permissions to start, invoke and stop a code interpreter session.

The normal Ara runtime supplies a local filesystem backend that takes precedence over workspace capabilities. Bound profiles reject `BedrockAgentCoreSandbox` to avoid silently running locally. The standalone example uses an explicit remote backend. Deploying it as a general project workspace still requires decisions about file transfer, durable session references, cleanup and permissions.
