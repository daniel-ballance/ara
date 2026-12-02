import { WorkbenchStore } from './stores/workbench.svelte';

export {
  SCRATCH_PROJECT_ID,
  WorkbenchStore as AraStore,
  WorkbenchStore,
  type PresetChoice,
  type ThemeChoice,
} from './stores/workbench.svelte';
export { ThreadStore } from './stores/thread.svelte';

export const store = new WorkbenchStore();
