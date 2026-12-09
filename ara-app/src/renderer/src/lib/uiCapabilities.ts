import {
  A2UI_CLIENT_FUNCTIONS,
  OPERATIONAL_SURFACE_COMPONENTS,
  buildClientCapabilities,
  type ClientUICapabilitiesPayload,
} from '@ara/ui/catalog';
import type { AraAppBridge } from '../../../shared/ipc';

export function buildAppCapabilities(clientId: string): ClientUICapabilitiesPayload {
  return buildClientCapabilities({
    clientId,
    clientKind: 'app',
    components: OPERATIONAL_SURFACE_COMPONENTS,
    componentSpecs: [
      {
        name: 'Text',
        notes: 'Rendered as plain text without Markdown formatting in ara-app.',
      },
      {
        name: 'Image',
        fidelity: 'degraded',
        notes: 'Remote media URLs are blocked in ara-app; prefer structured metrics, tables, or diagrams.',
      },
      {
        name: 'Video',
        fidelity: 'degraded',
        notes: 'Remote media URLs are blocked in ara-app.',
      },
      {
        name: 'AudioPlayer',
        fidelity: 'degraded',
        notes: 'Remote media URLs are blocked in ara-app.',
      },
    ],
    functions: A2UI_CLIENT_FUNCTIONS,
    features: {
      markdown: false,
      remoteMedia: false,
      canvas: true,
      operationalConsole: true,
    },
  });
}

export async function syncAppCapabilities(bridge: AraAppBridge, clientId: string): Promise<void> {
  if (!clientId) return;
  try {
    await bridge.request({
      method: 'PUT',
      path: '/ui/capabilities',
      body: buildAppCapabilities(clientId),
    });
  } catch {
    // Best-effort advertisement; older servers without `/ui/capabilities` still work.
  }
}
