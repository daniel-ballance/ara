<script lang="ts">
  interface JsonSchemaProperty {
    type?: string | string[];
    title?: string;
    description?: string;
    enum?: unknown[];
    default?: unknown;
    minimum?: number;
    maximum?: number;
    minLength?: number;
    maxLength?: number;
    pattern?: string;
  }

  interface Props {
    title?: string;
    description?: string;
    revision?: number;
    inputSchema: Record<string, unknown>;
    values: Record<string, unknown>;
    submitLabel?: string;
    hasAction?: boolean;
    disabled?: boolean;
    style?: string;
    ariaLabel?: string;
    onValuesChange?: (nextValues: Record<string, unknown>) => void;
    onSubmit?: (values: Record<string, unknown>) => void;
  }

  let {
    title = '',
    description = '',
    revision,
    inputSchema,
    values,
    submitLabel = 'Submit',
    hasAction = false,
    disabled = false,
    style,
    ariaLabel,
    onValuesChange,
    onSubmit,
  }: Props = $props();

  const uid = $props.id();
  const titleId = $derived(`${uid}-title`);
  let formEl: HTMLFormElement | undefined = $state();
  let fieldErrors = $state<Record<string, string>>({});
  let jsonDrafts = $state<Record<string, string>>({});

  const requiredSet = $derived(
    new Set(
      Array.isArray(inputSchema?.required)
        ? (inputSchema.required as unknown[]).filter((x): x is string => typeof x === 'string')
        : [],
    ),
  );

  const fields = $derived.by(() => {
    const propsObj =
      inputSchema?.properties && typeof inputSchema.properties === 'object'
        ? (inputSchema.properties as Record<string, JsonSchemaProperty>)
        : {};
    return Object.entries(propsObj).map(([name, spec]) => {
      const rawType = Array.isArray(spec.type) ? spec.type[0] : spec.type;
      const enumVals = Array.isArray(spec.enum) ? spec.enum.map(String) : null;
      return {
        name,
        label: spec.title || name,
        description: spec.description || '',
        type: rawType || 'string',
        enumVals,
        required: requiredSet.has(name),
        min: typeof spec.minimum === 'number' ? spec.minimum : undefined,
        max: typeof spec.maximum === 'number' ? spec.maximum : undefined,
        minLength: typeof spec.minLength === 'number' ? spec.minLength : undefined,
        maxLength: typeof spec.maxLength === 'number' ? spec.maxLength : undefined,
        pattern: typeof spec.pattern === 'string' ? spec.pattern : undefined,
      };
    });
  });

  function clearError(name: string) {
    if (Object.prototype.hasOwnProperty.call(fieldErrors, name)) {
      const next = { ...fieldErrors };
      delete next[name];
      fieldErrors = next;
    }
  }

  function updateField(name: string, nextVal: unknown) {
    clearError(name);
    if (!onValuesChange) return;
    const base = values && typeof values === 'object' ? values : {};
    onValuesChange({ ...base, [name]: nextVal });
  }

  function validateField(field: (typeof fields)[number], rawVal: unknown): string | null {
    if (field.required) {
      if (rawVal === undefined || rawVal === null || rawVal === '') {
        return `${field.label} is required.`;
      }
    }
    if (rawVal === undefined || rawVal === null || rawVal === '') return null;
    if (field.type === 'integer' || field.type === 'number') {
      const num = typeof rawVal === 'number' ? rawVal : Number(rawVal);
      if (!Number.isFinite(num)) return `${field.label} must be a valid number.`;
      if (field.type === 'integer' && !Number.isInteger(num)) {
        return `${field.label} must be a whole number.`;
      }
      if (field.min !== undefined && num < field.min) return `Must be at least ${field.min}.`;
      if (field.max !== undefined && num > field.max) return `Must be at most ${field.max}.`;
    }
    if (field.type === 'string' && typeof rawVal === 'string') {
      if (field.minLength !== undefined && rawVal.length < field.minLength) {
        return `Must be at least ${field.minLength} characters.`;
      }
      if (field.maxLength !== undefined && rawVal.length > field.maxLength) {
        return `Must be at most ${field.maxLength} characters.`;
      }
      if (field.pattern) {
        try {
          if (!new RegExp(field.pattern).test(rawVal)) return `Invalid format for ${field.label}.`;
        } catch {
          // Ignore malformed schema regex client-side; server still validates.
        }
      }
    }
    return null;
  }

  function handleBlur(field: (typeof fields)[number]) {
    const err = validateField(field, values?.[field.name]);
    if (err) {
      fieldErrors = { ...fieldErrors, [field.name]: err };
    } else {
      clearError(field.name);
    }
  }

  function jsonTextFor(name: string): string {
    if (Object.prototype.hasOwnProperty.call(jsonDrafts, name)) return jsonDrafts[name];
    const current = values?.[name];
    if (current === undefined || current === null) return '';
    return typeof current === 'string' ? current : JSON.stringify(current, null, 2);
  }

  function handleJsonInput(name: string, text: string) {
    jsonDrafts = { ...jsonDrafts, [name]: text };
    clearError(name);
    if (!text.trim()) {
      updateField(name, undefined);
      return;
    }
    try {
      const parsed = JSON.parse(text);
      updateField(name, parsed);
    } catch {
      // Wait for blur/submit to report parse error so typing stays smooth.
    }
  }

  function handleJsonBlur(field: (typeof fields)[number]) {
    const draft = jsonDrafts[field.name];
    if (draft !== undefined && draft.trim() !== '') {
      try {
        const parsed = JSON.parse(draft);
        updateField(field.name, parsed);
      } catch {
        fieldErrors = { ...fieldErrors, [field.name]: `${field.label} must be valid JSON.` };
        return;
      }
    }
    handleBlur(field);
  }

  function handleSubmit(e: SubmitEvent) {
    e.preventDefault();
    if (disabled) return;
    const errors: Record<string, string> = {};
    for (const field of fields) {
      if ((field.type === 'array' || field.type === 'object') && jsonDrafts[field.name]?.trim()) {
        try {
          JSON.parse(jsonDrafts[field.name]);
        } catch {
          errors[field.name] = `${field.label} must be valid JSON.`;
          continue;
        }
      }
      const err = validateField(field, values?.[field.name]);
      if (err) errors[field.name] = err;
    }
    fieldErrors = errors;
    const firstErrField = Object.keys(errors)[0];
    if (firstErrField) {
      const badEl = formEl?.querySelector<HTMLElement>(`[name="${CSS.escape(firstErrField)}"]`);
      badEl?.focus();
      return;
    }
    onSubmit?.(values ?? {});
  }
</script>

<form
  bind:this={formEl}
  class="a2ui-af"
  {style}
  aria-labelledby={title ? titleId : undefined}
  aria-label={title ? undefined : (ariaLabel ?? 'Action parameters')}
  novalidate
  onsubmit={handleSubmit}
>
  {#if title || description || revision !== undefined}
    <header class="a2ui-af-header">
      <div class="a2ui-af-head-row">
        {#if title}
          <h3 id={titleId} class="a2ui-af-title">{title}</h3>
        {/if}
        {#if revision !== undefined}
          <span class="a2ui-af-rev" title="Pinned schema revision">rev {revision}</span>
        {/if}
      </div>
      {#if description}
        <p class="a2ui-af-desc">{description}</p>
      {/if}
    </header>
  {/if}

  <div class="a2ui-af-fields">
    {#each fields as field (field.name)}
      {@const fid = `${uid}-${field.name}`}
      {@const hintId = field.description ? `${fid}-hint` : undefined}
      {@const err = fieldErrors[field.name]}
      {@const errId = err ? `${fid}-err` : undefined}
      {@const describedBy = [hintId, errId].filter(Boolean).join(' ') || undefined}
      {@const current = values?.[field.name]}

      {#if field.type === 'boolean'}
        <div class="a2ui-af-group">
          <div class="a2ui-af-check-row">
            <input
              id={fid}
              name={field.name}
              type="checkbox"
              class="a2ui-af-checkbox"
              checked={Boolean(current)}
              {disabled}
              aria-describedby={describedBy}
              aria-invalid={err ? 'true' : undefined}
              onchange={(e) => updateField(field.name, e.currentTarget.checked)}
            />
            <label for={fid} class="a2ui-af-check-label">
              {field.label}
              {#if field.required}<span class="a2ui-af-req" aria-hidden="true">*</span>{/if}
            </label>
          </div>
          {#if field.description}
            <p id={hintId} class="a2ui-af-hint">{field.description}</p>
          {/if}
          {#if err}
            <p id={errId} class="a2ui-af-err" role="alert">{err}</p>
          {/if}
        </div>

      {:else if field.enumVals && field.enumVals.length >= 2 && field.enumVals.length <= 5}
        <fieldset class="a2ui-af-fieldset" aria-describedby={describedBy}>
          <legend class="a2ui-af-label">
            {field.label}
            {#if field.required}<span class="a2ui-af-req" aria-hidden="true">*</span>{/if}
          </legend>
          <div class="a2ui-af-radios">
            {#each field.enumVals as opt, idx (opt)}
              {@const oid = `${fid}-opt-${idx}`}
              <label class="a2ui-af-radio-opt" for={oid}>
                <input
                  id={oid}
                  name={field.name}
                  type="radio"
                  class="a2ui-af-checkbox"
                  value={opt}
                  checked={String(current ?? '') === opt}
                  required={field.required}
                  {disabled}
                  onchange={() => updateField(field.name, opt)}
                />
                <span>{opt}</span>
              </label>
            {/each}
          </div>
          {#if field.description}
            <p id={hintId} class="a2ui-af-hint">{field.description}</p>
          {/if}
          {#if err}
            <p id={errId} class="a2ui-af-err" role="alert">{err}</p>
          {/if}
        </fieldset>

      {:else if field.enumVals && field.enumVals.length > 5}
        <div class="a2ui-af-group">
          <label for={fid} class="a2ui-af-label">
            {field.label}
            {#if field.required}<span class="a2ui-af-req" aria-hidden="true">*</span>{/if}
          </label>
          <select
            id={fid}
            name={field.name}
            class="a2ui-af-input"
            value={String(current ?? '')}
            required={field.required}
            {disabled}
            aria-describedby={describedBy}
            aria-invalid={err ? 'true' : undefined}
            onchange={(e) => updateField(field.name, e.currentTarget.value)}
            onblur={() => handleBlur(field)}
          >
            <option value="">Select…</option>
            {#each field.enumVals as opt (opt)}
              <option value={opt}>{opt}</option>
            {/each}
          </select>
          {#if field.description}
            <p id={hintId} class="a2ui-af-hint">{field.description}</p>
          {/if}
          {#if err}
            <p id={errId} class="a2ui-af-err" role="alert">{err}</p>
          {/if}
        </div>

      {:else if field.type === 'array' || field.type === 'object'}
        <div class="a2ui-af-group">
          <label for={fid} class="a2ui-af-label">
            {field.label}
            {#if field.required}<span class="a2ui-af-req" aria-hidden="true">*</span>{/if}
          </label>
          <textarea
            id={fid}
            name={field.name}
            class="a2ui-af-input a2ui-af-json"
            value={jsonTextFor(field.name)}
            required={field.required}
            {disabled}
            autocorrect="off"
            autocapitalize="none"
            spellcheck="false"
            aria-describedby={describedBy}
            aria-invalid={err ? 'true' : undefined}
            oninput={(e) => handleJsonInput(field.name, e.currentTarget.value)}
            onblur={() => handleJsonBlur(field)}
          ></textarea>
          {#if field.description}
            <p id={hintId} class="a2ui-af-hint">{field.description}</p>
          {/if}
          {#if err}
            <p id={errId} class="a2ui-af-err" role="alert">{err}</p>
          {/if}
        </div>

      {:else if field.type === 'integer' || field.type === 'number'}
        <div class="a2ui-af-group">
          <label for={fid} class="a2ui-af-label">
            {field.label}
            {#if field.required}<span class="a2ui-af-req" aria-hidden="true">*</span>{/if}
          </label>
          <input
            id={fid}
            name={field.name}
            type="text"
            inputmode={field.type === 'integer' ? 'numeric' : 'decimal'}
            class="a2ui-af-input"
            value={current === undefined || current === null ? '' : String(current)}
            required={field.required}
            {disabled}
            autocorrect="off"
            autocapitalize="none"
            spellcheck="false"
            aria-describedby={describedBy}
            aria-invalid={err ? 'true' : undefined}
            oninput={(e) => {
              const raw = e.currentTarget.value.trim();
              if (raw === '') {
                updateField(field.name, undefined);
              } else {
                const parsed = Number(raw);
                updateField(field.name, Number.isFinite(parsed) ? parsed : raw);
              }
            }}
            onblur={() => handleBlur(field)}
          />
          {#if field.description}
            <p id={hintId} class="a2ui-af-hint">{field.description}</p>
          {/if}
          {#if err}
            <p id={errId} class="a2ui-af-err" role="alert">{err}</p>
          {/if}
        </div>

      {:else}
        <div class="a2ui-af-group">
          <label for={fid} class="a2ui-af-label">
            {field.label}
            {#if field.required}<span class="a2ui-af-req" aria-hidden="true">*</span>{/if}
          </label>
          <input
            id={fid}
            name={field.name}
            type="text"
            class="a2ui-af-input"
            value={typeof current === 'string' ? current : current === undefined || current === null ? '' : String(current)}
            required={field.required}
            minlength={field.minLength}
            maxlength={field.maxLength}
            pattern={field.pattern}
            {disabled}
            aria-describedby={describedBy}
            aria-invalid={err ? 'true' : undefined}
            oninput={(e) => updateField(field.name, e.currentTarget.value)}
            onblur={() => handleBlur(field)}
          />
          {#if field.description}
            <p id={hintId} class="a2ui-af-hint">{field.description}</p>
          {/if}
          {#if err}
            <p id={errId} class="a2ui-af-err" role="alert">{err}</p>
          {/if}
        </div>
      {/if}
    {/each}
  </div>

  {#if hasAction}
    <div class="a2ui-af-actions">
      <button type="submit" class="btn btn-primary btn-sm" {disabled}>
        {submitLabel}
      </button>
    </div>
  {/if}
</form>

<style>
  .a2ui-af {
    display: flex;
    flex-direction: column;
    gap: var(--sp-3);
    padding: var(--sp-3h) var(--sp-4);
    border: 1px solid var(--border-faint);
    border-radius: var(--r-lg);
    background: var(--surface-raised);
    min-inline-size: 0;
  }

  .a2ui-af-header {
    display: flex;
    flex-direction: column;
    gap: var(--sp-1);
  }

  .a2ui-af-head-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-2);
    flex-wrap: wrap;
  }

  .a2ui-af-title {
    margin: 0;
    font-size: var(--text-md);
    font-weight: 600;
    color: var(--text);
  }

  .a2ui-af-rev {
    font-family: var(--font-mono);
    font-size: var(--text-2xs);
    font-weight: 600;
    padding: 0.1rem var(--sp-2);
    border-radius: var(--r-full);
    border: 1px solid var(--border);
    background: var(--surface);
    color: var(--text-muted);
  }

  .a2ui-af-desc {
    margin: 0;
    font-size: var(--text-xs);
    color: var(--text-muted);
    line-height: 1.45;
  }

  .a2ui-af-fields {
    display: flex;
    flex-direction: column;
    gap: var(--sp-3);
  }

  .a2ui-af-group {
    display: flex;
    flex-direction: column;
    gap: var(--sp-1);
  }

  .a2ui-af-fieldset {
    border: 0;
    margin: 0;
    padding: 0;
    display: flex;
    flex-direction: column;
    gap: var(--sp-1h);
  }

  .a2ui-af-label {
    font-size: var(--text-xs);
    font-weight: 600;
    color: var(--text);
    padding: 0;
  }

  .a2ui-af-req {
    color: var(--err);
    margin-inline-start: 0.15rem;
  }

  .a2ui-af-input {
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

  @media (pointer: coarse) {
    .a2ui-af-input {
      font-size: max(1rem, 1em);
      min-block-size: 2.75rem;
    }
  }

  .a2ui-af-input:focus-visible {
    outline: 2px solid var(--accent);
    outline-offset: 1px;
  }

  .a2ui-af-input[aria-invalid='true'],
  .a2ui-af-input:user-invalid {
    border-color: var(--err);
  }

  .a2ui-af-json {
    font-family: var(--font-mono);
    font-size: var(--text-xs);
    min-block-size: 4.5rem;
    resize: vertical;
  }

  .a2ui-af-check-row {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
  }

  .a2ui-af-radios {
    display: flex;
    flex-wrap: wrap;
    gap: var(--sp-2);
  }

  .a2ui-af-radio-opt {
    display: inline-flex;
    align-items: center;
    gap: var(--sp-1h);
    font-size: var(--text-sm);
    color: var(--text);
    cursor: pointer;
  }

  .a2ui-af-checkbox {
    accent-color: var(--accent);
    inline-size: 1rem;
    block-size: 1rem;
    margin: 0;
  }

  .a2ui-af-check-label {
    font-size: var(--text-sm);
    color: var(--text);
    cursor: pointer;
  }

  .a2ui-af-hint {
    margin: 0;
    font-size: var(--text-2xs);
    color: var(--text-muted);
  }

  .a2ui-af-err {
    margin: 0;
    font-size: var(--text-xs);
    color: var(--err-text, var(--err));
  }

  .a2ui-af-actions {
    display: flex;
    justify-content: flex-end;
    padding-block-start: var(--sp-1);
  }
</style>
