export interface A2UIAccessibility {
  label?: unknown;
  description?: unknown;
  live?: 'off' | 'polite' | 'assertive';
  hidden?: unknown;
}

export interface A2UIComponentDef {
  id: string;
  component: string;
  '@catalogId'?: string;
  '@accessibility'?: A2UIAccessibility;
  '@metadata'?: Record<string, unknown>;
  '@checks'?: A2UICheckRule[];
  weight?: number;
  [key: string]: unknown;
}

export interface A2UICreateSurfacePayload {
  surfaceId: string;
  catalogId?: string;
  sendDataModel?: boolean;
  components?: A2UIComponentDef[];
  dataModel?: Record<string, unknown>;
  metadata?: Record<string, unknown>;
}

export interface A2UIUpdateComponentsPayload {
  surfaceId: string;
  components: A2UIComponentDef[];
}

export interface A2UIUpdateDataModelPayload {
  surfaceId: string;
  path?: string;
  value: unknown;
}

export interface A2UIDeleteSurfacePayload {
  surfaceId: string;
}

export type A2UIMessage =
  | { version?: string; createSurface: A2UICreateSurfacePayload }
  | { version?: string; updateComponents: A2UIUpdateComponentsPayload }
  | { version?: string; updateDataModel: A2UIUpdateDataModelPayload }
  | { version?: string; deleteSurface: A2UIDeleteSurfacePayload };

export interface A2UIRendererAction {
  name: string;
  surfaceId: string;
  sourceComponentId: string;
  timestamp: string;
  context: Record<string, unknown>;
  userMessage?: string;
}

export interface A2UIActionMessage {
  version: '1.0';
  action: A2UIRendererAction;
}

export interface A2UISurfaceState {
  surfaceId: string;
  catalogId: string;
  sendDataModel: boolean;
  components: Record<string, A2UIComponentDef>;
  dataModel: Record<string, unknown>;
  initialDataModel?: Record<string, unknown>;
  deleted: boolean;
}

export interface A2UICheckRule {
  condition: unknown;
  message?: string;
}

export interface A2UIChecksResult {
  valid: boolean;
  errors: string[];
}

export interface A2UITemplateChildList {
  componentId: string;
  path: string;
}
