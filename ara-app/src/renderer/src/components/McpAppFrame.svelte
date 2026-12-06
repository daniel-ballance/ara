<script lang="ts">
  interface Props {
    title: string;
    serverName: string;
    resourceUri: string;
  }

  let { title, serverName, resourceUri }: Props = $props();

  const safeHttpUri = $derived.by(() => {
    try {
      const parsed = new URL(resourceUri);
      if (parsed.protocol === 'https:') return parsed.toString();
      if (
        parsed.protocol === 'http:' &&
        (parsed.hostname === '127.0.0.1' || parsed.hostname === 'localhost')
      ) {
        return parsed.toString();
      }
      return null;
    } catch {
      return null;
    }
  });
</script>

<div class="mcp-app-frame" data-server={serverName}>
  <div class="mcp-app-meta">
    <span class="mcp-app-badge">MCP App</span>
    <code>{serverName}</code>
    <span class="mcp-app-uri">{resourceUri}</span>
  </div>
  {#if safeHttpUri}
    <!-- Sandboxed webview enforced by main process `will-attach-webview` guard -->
    <webview
      class="mcp-webview"
      src={safeHttpUri}
      title={title}
      partition="persist:mcp-app"
    ></webview>
  {:else}
    <p class="mcp-app-blocked">
      Blocked non-allowlisted MCP App URI (only <code>https://</code> and loopback <code>http://</code> URIs are allowed).
    </p>
  {/if}
</div>

<style>
  .mcp-app-frame {
    display: flex;
    flex-direction: column;
    gap: var(--sp-2);
  }

  .mcp-app-meta {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--sp-1h);
    font-size: var(--text-2xs);
    color: var(--text-muted);
  }

  .mcp-app-badge {
    padding: 1px var(--sp-1h);
    border-radius: var(--r-full);
    background: var(--accent-surface);
    color: var(--accent);
    font-weight: 600;
    text-transform: uppercase;
  }

  .mcp-app-uri {
    font-family: var(--font-mono);
    overflow-wrap: anywhere;
  }

  .mcp-webview {
    inline-size: 100%;
    min-block-size: 20rem;
    border: 1px solid var(--border-faint);
    border-radius: var(--r-md);
    background: var(--bg);
  }

  .mcp-app-blocked {
    margin: 0;
    padding: var(--sp-3);
    border-radius: var(--r-md);
    border: 1px solid var(--warn);
    background: var(--warning-surface);
    font-size: var(--text-xs);
  }
</style>
