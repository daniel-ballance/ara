import { WorkbenchStore } from './stores/workbench.svelte';

export {
  SCRATCH_PROJECT_ID,
  WorkbenchStore,
  type PresetChoice,
  type ThemeChoice,
} from './stores/workbench.svelte';
export { ThreadStore } from './stores/thread.svelte';

export const store = new WorkbenchStore();
