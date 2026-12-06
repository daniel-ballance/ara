import { WorkbenchStore } from './stores/workbench.svelte';

export {
  SCRATCH_PROJECT_ID,
  WorkbenchStore,
} from './stores/workbench.svelte';

export const store = new WorkbenchStore();
