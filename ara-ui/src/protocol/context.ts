export type ProjectMode = 'code' | 'chat';

export interface AddProjectInput {
  path?: string;
  name?: string;
  mode?: ProjectMode;
  agent?: string;
  create_dir?: boolean;
  git_init?: boolean;
}

export interface AgentChoice {
  name: string;
  description: string;
  source: string;
  readOnly: boolean;
}

export interface ContextFileEntry {
  name: string;
  sizeBytes: number;
  modifiedAt: string;
  mimeType: string;
  previewKind: 'markdown' | 'text' | 'code' | 'image' | 'download';
}

export interface ContextSnapshot {
  mode: 'chat';
  scope: 'project' | 'chat' | 'legacy_scratch';
  instructions: string;
  instructionsRevision: string;
  uploads: ContextFileEntry[];
  artifacts: ContextFileEntry[];
}
