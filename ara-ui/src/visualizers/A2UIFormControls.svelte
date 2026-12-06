<script lang="ts">
  import { isDataBinding, resolveDynamicString, resolveDynamicValue, setJsonPointer, type A2UIComponentDef, type A2UISurfaceState } from '../a2ui';

  interface Props {
    comp: A2UIComponentDef;
    surface: A2UISurfaceState;
    uid: string;
    basePath: string;
    itemIndex?: number;
    disabled: boolean;
    a11yLabel?: string;
    weightStyle?: string;
    pickerFilter: string;
    touched: boolean;
    visibleErrors: string[];
    onDataChange: (nextDataModel: Record<string, unknown>) => void;
  }

  let {
    comp, surface, uid, basePath, itemIndex, disabled, a11yLabel, weightStyle,
    pickerFilter = $bindable(), touched = $bindable(), visibleErrors, onDataChange,
  }: Props = $props();
  const kind = $derived(comp.component);
  const errId = $derived(uid + '-err');

  function writeBoundValue(bindingDef: unknown, nextVal: unknown) {
    if (!isDataBinding(bindingDef)) return;
    const nextModel = setJsonPointer(surface.dataModel, bindingDef['@path'], nextVal, basePath);
    onDataChange(nextModel);
  }
</script>

{#if kind === 'TextField'}
  {@const label = resolveDynamicString(comp.label, surface.dataModel, basePath, itemIndex)}
  {@const placeholder = resolveDynamicString(comp.placeholder, surface.dataModel, basePath, itemIndex)}
  {@const variant = resolveDynamicString(comp.variant, surface.dataModel, basePath, itemIndex) || 'shortText'}
  {@const val = resolveDynamicString(comp.value, surface.dataModel, basePath, itemIndex)}
  {@const inputId = `${uid}-tf`}
  <div class="a2ui-field" style={weightStyle}>
    {#if label}
      <label class="a2ui-field-label" for={inputId}>{label}</label>
    {/if}
    {#if variant === 'longText'}
      <textarea
        id={inputId}
        class="a2ui-input a2ui-textarea"
        value={val}
        {placeholder}
        {disabled}
        aria-invalid={visibleErrors.length > 0 ? 'true' : undefined}
        aria-describedby={visibleErrors.length > 0 ? errId : undefined}
        oninput={(e) => writeBoundValue(comp.value, e.currentTarget.value)}
        onblur={() => {
          touched = true;
        }}
      ></textarea>
    {:else}
      <input
        id={inputId}
        class="a2ui-input"
        type={variant === 'obscured' ? 'password' : 'text'}
        inputmode={variant === 'number' ? 'decimal' : undefined}
        value={val}
        {placeholder}
        {disabled}
        aria-invalid={visibleErrors.length > 0 ? 'true' : undefined}
        aria-describedby={visibleErrors.length > 0 ? errId : undefined}
        oninput={(e) => {
          writeBoundValue(comp.value, e.currentTarget.value);
        }}
        onblur={() => {
          touched = true;
        }}
      />
    {/if}
    {#if visibleErrors.length > 0}
      <p id={errId} class="a2ui-validation-err" role="alert">{visibleErrors[0]}</p>
    {/if}
  </div>

{:else if kind === 'CheckBox'}
  {@const label = resolveDynamicString(comp.label, surface.dataModel, basePath, itemIndex)}
  {@const checked = Boolean(resolveDynamicValue(comp.value, surface.dataModel, basePath, itemIndex))}
  {@const isSwitch = resolveDynamicString(comp.variant, surface.dataModel, basePath, itemIndex) === 'switch'}
  {@const cbId = `${uid}-cb`}
  <div class="a2ui-checkbox-row" style={weightStyle}>
    <input
      id={cbId}
      aria-invalid={visibleErrors.length > 0 ? 'true' : undefined}
      aria-describedby={visibleErrors.length > 0 ? errId : undefined}
      type="checkbox"
      role={isSwitch ? 'switch' : undefined}
      class="a2ui-checkbox"
      {checked}
      {disabled}
      onchange={(e) => {
        touched = true;
        writeBoundValue(comp.value, e.currentTarget.checked);
      }}
    />
    <label class="a2ui-checkbox-label" for={cbId}>{label}</label>
  </div>

  {#if visibleErrors.length > 0}
    <p id={errId} class="a2ui-validation-err" role="alert">{visibleErrors[0]}</p>
  {/if}

{:else if kind === 'ChoicePicker'}
  {@const label = resolveDynamicString(comp.label, surface.dataModel, basePath, itemIndex)}
  {@const variant =
    resolveDynamicString(comp.variant, surface.dataModel, basePath, itemIndex) ||
    'mutuallyExclusive'}
  {@const displayStyle =
    resolveDynamicString(comp.displayStyle, surface.dataModel, basePath, itemIndex) || 'checkbox'}
  {@const filterable = Boolean(comp.filterable)}
  {@const rawOpts = Array.isArray(comp.options) ? comp.options : []}
  {@const rawSelected = resolveDynamicValue(comp.value, surface.dataModel, basePath, itemIndex)}
  {@const selected = Array.isArray(rawSelected) ? rawSelected.map(String) : []}
  {@const needle = pickerFilter.trim().toLowerCase()}
  {@const options = rawOpts
    .filter((o): o is Record<string, unknown> => Boolean(o && typeof o === 'object'))
    .map((o) => ({
      label: resolveDynamicString(o.label, surface.dataModel, basePath, itemIndex) || String(o.value ?? ''),
      value: String(o.value ?? ''),
    }))}
  {@const filteredOpts = options.filter((o) => !needle || o.label.toLowerCase().includes(needle) || o.value.toLowerCase().includes(needle))}
  {#if variant === 'mutuallyExclusive' && options.length > 6}
    <div class="a2ui-field" style={weightStyle}>
      {#if label}<label class="a2ui-field-label" for={uid + '-select'}>{label}</label>{/if}
      <select
        id={uid + '-select'}
        class="a2ui-input"
        value={selected[0] ?? ''}
        aria-label={a11yLabel ?? (label ? undefined : 'Choose an option')}
        aria-invalid={visibleErrors.length > 0 ? 'true' : undefined}
        aria-describedby={visibleErrors.length > 0 ? errId : undefined}
        {disabled}
        onchange={(e) => {
          touched = true;
          writeBoundValue(comp.value, [e.currentTarget.value]);
        }}
      >
        {#if !options.some((option) => option.value === selected[0])}
          <option value="" disabled>Choose an option</option>
        {/if}
        {#each options as opt, idx (`${opt.value}-${idx}`)}
          <option value={opt.value}>{opt.label}</option>
        {/each}
      </select>
      {#if visibleErrors.length > 0}
        <p id={errId} class="a2ui-validation-err" role="alert">{visibleErrors[0]}</p>
      {/if}
    </div>
  {:else}
    <fieldset
      class="a2ui-fieldset"
      style={weightStyle}
      aria-describedby={visibleErrors.length > 0 ? errId : undefined}
    >
      {#if label}
        <legend class="a2ui-legend">{label}</legend>
      {/if}
      {#if filterable}
        <input
          type="search"
          class="a2ui-input a2ui-picker-search"
          placeholder="Filter options…"
          bind:value={pickerFilter}
          aria-label={label ? `Filter ${label}` : 'Filter options'}
        />
      {/if}
      <div class={displayStyle === 'chips' ? 'a2ui-row' : 'a2ui-choice-list'}>
        {#each filteredOpts as opt, idx (`${opt.value}-${idx}`)}
          {@const isSelected = selected.includes(opt.value)}
          {@const optId = `${uid}-opt-${idx}`}
          <label
            class={displayStyle === 'chips'
              ? `a2ui-choice-chip btn btn-sm ${isSelected ? 'btn-primary' : 'btn-secondary'}`
              : 'a2ui-choice-option'}
            data-selected={isSelected ? 'true' : undefined}
            data-disabled={disabled ? 'true' : undefined}
            for={optId}
          >
            <input
              id={optId}
              type={variant === 'mutuallyExclusive' ? 'radio' : 'checkbox'}
              name={variant === 'mutuallyExclusive' ? `${uid}-radio` : undefined}
              class={displayStyle === 'chips' ? 'sr-only' : 'a2ui-checkbox'}
              aria-invalid={visibleErrors.length > 0 ? 'true' : undefined}
              aria-describedby={visibleErrors.length > 0 ? errId : undefined}
              checked={isSelected}
              {disabled}
              onchange={() => {
                touched = true;
                const next =
                  variant === 'mutuallyExclusive'
                    ? [opt.value]
                    : isSelected
                      ? selected.filter((v) => v !== opt.value)
                      : [...selected, opt.value];
                writeBoundValue(comp.value, next);
              }}
            />
            <span class="a2ui-checkbox-label">{opt.label}</span>
          </label>
        {/each}
      </div>
      {#if visibleErrors.length > 0}
        <p id={errId} class="a2ui-validation-err" role="alert">{visibleErrors[0]}</p>
      {/if}
    </fieldset>
  {/if}

{:else if kind === 'Slider'}
  {@const label = resolveDynamicString(comp.label, surface.dataModel, basePath, itemIndex)}
  {@const minV = Number.isFinite(Number(comp.min)) ? Number(comp.min) : 0}
  {@const maxV = Number.isFinite(Number(comp.max)) ? Number(comp.max) : 100}
  {@const stepsCount = comp.steps !== undefined ? Number(comp.steps) : NaN}
  {@const stepV = Number.isFinite(stepsCount) && stepsCount >= 1 ? (maxV - minV) / stepsCount : undefined}
  {@const curV = Number(resolveDynamicValue(comp.value, surface.dataModel, basePath, itemIndex) ?? minV)}
  {@const slId = `${uid}-sl`}
  <div class="a2ui-field" style={weightStyle}>
    <div class="a2ui-slider-header">
      {#if label}<label class="a2ui-field-label" for={slId}>{label}</label>{/if}
      <span class="a2ui-slider-val mono">{Number.isFinite(curV) ? curV : minV}</span>
    </div>
    <input
      id={slId}
      aria-invalid={visibleErrors.length > 0 ? 'true' : undefined}
      aria-describedby={visibleErrors.length > 0 ? errId : undefined}
      type="range"
      class="a2ui-range"
      min={minV}
      max={maxV}
      step={stepV}
      value={Number.isFinite(curV) ? curV : minV}
      aria-label={label ? undefined : a11yLabel ?? 'Value'}
      {disabled}
      oninput={(e) => {
        touched = true;
        writeBoundValue(comp.value, Number(e.currentTarget.value));
      }}
    />
    {#if visibleErrors.length > 0}
      <p id={errId} class="a2ui-validation-err" role="alert">{visibleErrors[0]}</p>
    {/if}
  </div>

{:else if kind === 'DateTimeInput'}
  {@const label = resolveDynamicString(comp.label, surface.dataModel, basePath, itemIndex)}
  {@const enableDate = comp.enableDate !== undefined ? Boolean(comp.enableDate) : false}
  {@const enableTime = comp.enableTime !== undefined ? Boolean(comp.enableTime) : false}
  {@const inputType = enableDate && enableTime ? 'datetime-local' : enableTime ? 'time' : 'date'}
  {@const val = resolveDynamicString(comp.value, surface.dataModel, basePath, itemIndex)}
  {@const dtId = `${uid}-dt`}
  <div class="a2ui-field" style={weightStyle}>
    {#if label}<label class="a2ui-field-label" for={dtId}>{label}</label>{/if}
    <input
      id={dtId}
      aria-invalid={visibleErrors.length > 0 ? 'true' : undefined}
      aria-describedby={visibleErrors.length > 0 ? errId : undefined}
      type={inputType}
      class="a2ui-input"
      value={val}
      min={typeof comp.min === 'string' ? comp.min : undefined}
      max={typeof comp.max === 'string' ? comp.max : undefined}
      {disabled}
      oninput={(e) => {
        touched = true;
        writeBoundValue(comp.value, e.currentTarget.value);
      }}
    />
    {#if visibleErrors.length > 0}
      <p id={errId} class="a2ui-validation-err" role="alert">{visibleErrors[0]}</p>
    {/if}
  </div>
{/if}

<style>

  .a2ui-row {
    display: flex;
    flex-wrap: wrap;
    gap: var(--sp-2h);
    align-items: center;
  }

  .a2ui-row:has(> :global(.a2ui-metric)) {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(min(100%, 10rem), 1fr));
    align-items: stretch;
  }

  /* Keep 4-KPI summary strips balanced (4-up wide -> 2x2 medium -> 1-up ultra-narrow)
   * so narrow 3-pane iPad / Duo splits never cram 4 columns or orphan a 4th card. */
  .a2ui-row:has(> :global(.a2ui-metric:nth-child(4):last-child)) {
    grid-template-columns: repeat(4, minmax(0, 1fr));
  }

  @container a2ui-surface (inline-size < 38rem) {
    .a2ui-row:has(> :global(.a2ui-metric:nth-child(4):last-child)) {
      grid-template-columns: repeat(2, minmax(0, 1fr));
    }
  }

  @container a2ui-surface (inline-size < 18rem) {
    .a2ui-row:has(> :global(.a2ui-metric:nth-child(4):last-child)) {
      grid-template-columns: minmax(0, 1fr);
    }
  }

  .a2ui-row > :global(.a2ui-card) {
    flex: 1 1 15rem;
    align-self: stretch;
  }

  .a2ui-row > :global(.a2ui-metric) {
    align-self: stretch;
    min-inline-size: 0;
  }

  .a2ui-choice-chip:focus-within {
    outline: 2px solid var(--ring);
    outline-offset: 2px;
  }

  .a2ui-choice-chip:has(:disabled) {
    cursor: default;
    color: var(--text-muted);
    background: var(--surface-raised);
  }

  .a2ui-choice-chip .a2ui-checkbox-label { color: inherit; }

  .a2ui-field {
    display: flex;
    flex-direction: column;
    gap: var(--sp-1);
  }

  .a2ui-legend {
    font-size: var(--text-sm);
    font-weight: 600;
    color: var(--text);
    line-height: 1.4;
    padding: 0;
    margin: 0 0 var(--sp-2);
  }

  .a2ui-input {
    font: inherit;
    font-size: max(0.875rem, 1em);
    padding: var(--sp-1h) var(--sp-2);
    border: 1px solid var(--border);
    border-radius: var(--r-md);
    background: var(--bg);
    color: var(--text);
    inline-size: 100%;
    box-sizing: border-box;
  }

  .a2ui-input:focus-visible {
    outline: 2px solid var(--accent);
    outline-offset: 1px;
  }

  .a2ui-textarea {
    min-block-size: 4.5rem;
    resize: vertical;
  }

  .a2ui-checkbox-row {
    display: flex;
    align-items: flex-start;
    gap: var(--sp-2);
  }

  .a2ui-choice-option {
    display: flex;
    align-items: flex-start;
    gap: var(--sp-2h);
    padding: var(--sp-2h) var(--sp-3);
    border: 1px solid var(--border-faint);
    border-radius: var(--r-md);
    background: var(--surface);
    cursor: pointer;
    transition:
      border-color var(--dur-1) var(--ease-out),
      background-color var(--dur-1) var(--ease-out);
  }

  .a2ui-choice-option:hover:not([data-disabled='true']) {
    border-color: var(--border);
    background: var(--wash-hover);
  }

  .a2ui-choice-option[data-selected='true'] {
    border-color: var(--accent-border);
    background: var(--accent-surface);
  }

  .a2ui-choice-option[data-selected='true'] .a2ui-checkbox-label {
    font-weight: 500;
  }

  .a2ui-choice-option:focus-within {
    outline: 2px solid var(--ring);
    outline-offset: 1px;
  }

  .a2ui-choice-option[data-disabled='true'] {
    cursor: default;
    opacity: 0.7;
  }

  .a2ui-checkbox {
    accent-color: var(--accent);
    inline-size: 1rem;
    block-size: 1rem;
    flex-shrink: 0;
    margin: 0.15rem 0 0;
  }

  .a2ui-checkbox-label {
    font-size: var(--text-sm);
    line-height: 1.45;
    color: var(--text);
    min-inline-size: 0;
  }

  .a2ui-choice-chip {
    position: relative;
  }

  .a2ui-choice-chip .a2ui-checkbox-label {
    color: inherit;
    font-size: inherit;
    line-height: 1.3;
  }

  .a2ui-choice-chip:focus-within {
    outline: 2px solid var(--ring);
    outline-offset: 2px;
  }


  .a2ui-choice-list {
    display: flex;
    flex-direction: column;
    gap: var(--sp-1h);
  }

  .a2ui-picker-search {
    max-inline-size: 18rem;
  }

  .a2ui-slider-header {
    display: flex;
    justify-content: space-between;
    align-items: baseline;
    gap: var(--sp-2);
  }

  .a2ui-slider-val {
    font-size: var(--text-xs);
    color: var(--text-muted);
  }

  .a2ui-range {
    accent-color: var(--accent);
    inline-size: 100%;
  }

  .a2ui-validation-err {
    margin: 0;
    font-size: var(--text-xs);
    color: var(--err-text);
  }

  .a2ui-fieldset {
    border: 0;
    margin: 0;
    padding: 0;
    display: flex;
    flex-direction: column;
    min-inline-size: 0;
  }
</style>
