<script lang="ts">
  import type { AskUserPrompt, InterruptDecision, InterruptPrompt } from '../lib/types';
  import Icon from './Icon.svelte';

  interface Props {
    interrupts: InterruptPrompt[];
    askUser: AskUserPrompt | null;
    isRunning?: boolean;
    onInterruptDecision: (decisions: InterruptDecision[]) => void;
    submittingRequestId?: string | null;
    onAskUserSubmit: (
      requestId: string,
      answers: Record<string, string[]>,
      customAnswers: Record<string, string>,
      cancelled: boolean,
    ) => void;
  }

  let {
    interrupts,
    askUser,
    isRunning = false,
    onInterruptDecision,
    submittingRequestId = null,
    onAskUserSubmit,
  }: Props = $props();

  let selectedAnswers = $state<Record<string, string[]>>({});
  let customAnswers = $state<Record<string, string>>({});

  $effect(() => {
    if (askUser?.request_id) {
      selectedAnswers = {};
      customAnswers = {};
    }
  });

  function keyFor(q: { header?: string | null; question: string }): string {
    return (q.header && q.header.trim()) || q.question;
  }

  function toggleChoice(answerKey: string, optionLabel: string, multi: boolean) {
    const current = selectedAnswers[answerKey] ?? [];
    if (multi) {
      selectedAnswers = {
        ...selectedAnswers,
        [answerKey]: current.includes(optionLabel)
          ? current.filter((x) => x !== optionLabel)
          : [...current, optionLabel],
      };
    } else {
      selectedAnswers = {
        ...selectedAnswers,
        [answerKey]: [optionLabel],
      };
    }
  }

  const submitting = $derived(Boolean(askUser && submittingRequestId === askUser.request_id));
  const approvalItems = $derived(askUser?.approval_tool
    ? [{ id: askUser.request_id, message: askUser.questions?.[0]?.question?.trim() || `Approval requested for ${askUser.approval_tool}`, reason: askUser.approval_tool }]
    : interrupts);

  function approveAll(approved: boolean) {
    if (askUser?.approval_tool) {
      onAskUserSubmit(askUser.request_id, { Approval: [approved ? 'Approve' : 'Deny'] }, {}, false);
      return;
    }
    onInterruptDecision(
      interrupts.map((intr) => ({
        interrupt_id: intr.id,
        approved,
      })),
    );
  }

  function handleAskSubmit(event: SubmitEvent) {
    event.preventDefault();
    if (!askUser) return;
    const answers: Record<string, string[]> = {};
    const customs: Record<string, string> = {};
    for (const q of askUser.questions) {
      const k = keyFor(q);
      const picked = selectedAnswers[k] ?? [];
      const custom = (customAnswers[k] ?? '').trim();
      if (picked.length > 0) answers[k] = picked;
      if (custom) customs[k] = custom;
    }
    onAskUserSubmit(askUser.request_id, answers, customs, false);
  }
</script>

{#if approvalItems.length > 0}
  <section class="tray-card" aria-label="Tool approval required">
    <div class="tray-header">
      <span class="tray-icon" data-tone="warn">
        <Icon name="shield-alert" size={15} />
      </span>
      <h2>Approval required</h2>
      <span class="tray-count">{approvalItems.length} pending</span>
    </div>

    <!-- svelte-ignore a11y_no_noninteractive_tabindex (Keyboard users scroll long approval details here.) -->
    <section class="interrupt-list" aria-label="Approval details" tabindex="0">
      <ul>
        {#each approvalItems as intr}
          <li>
            <div class="interrupt-msg">{intr.message}</div>
            {#if intr.reason}
              <p class="interrupt-reason">{intr.reason}</p>
            {/if}
          </li>
        {/each}
      </ul>
    </section>

    <div class="tray-actions">
      <button
        type="button"
        class="btn btn-ghost btn-sm"
        disabled={submitting || (isRunning && !askUser?.approval_tool)}
        onclick={() => approveAll(false)}
      >
        Deny
      </button>
      <button
        type="button"
        class="btn btn-primary btn-sm"
        disabled={submitting || (askUser?.approval_tool ? !askUser.questions?.[0]?.question?.trim() : isRunning)}
        onclick={() => approveAll(true)}
      >
        Approve
      </button>
    </div>
  </section>
{/if}

{#if askUser && !askUser.approval_tool}
  <!-- AskUser remains answerable while a run is live (the server awaits this POST). -->
  <section class="tray-card" aria-label="Question from Ara">
    <div class="tray-header">
      <span class="tray-icon" data-tone="accent">
        <Icon name="message-circle-question" size={15} />
      </span>
      <h2>Input requested</h2>
    </div>

    <form class="ask-form" onsubmit={handleAskSubmit}>
      {#each askUser.questions as q, qIdx}
        {@const ansKey = keyFor(q)}
        <fieldset class="ask-fieldset">
          <legend class="ask-legend">
            {#if q.header}
              <span class="ask-badge">{q.header}</span>
            {/if}
            <span>{q.question}</span>
          </legend>

          {#if q.options && q.options.length > 0}
            <div class="ask-options">
              {#each q.options as opt}
                {@const checked = (selectedAnswers[ansKey] ?? []).includes(opt.label)}
                <label class="ask-option">
                  <input
                    type={q.multi_select ? 'checkbox' : 'radio'}
                    name="ask-q-{qIdx}"
                    value={opt.label}
                    {checked}
                    onchange={() => toggleChoice(ansKey, opt.label, Boolean(q.multi_select))}
                  />
                  <span class="ask-option-text">
                    <span class="ask-option-label">{opt.label}</span>
                    {#if opt.description}
                      <span class="ask-option-desc">{opt.description}</span>
                    {/if}
                  </span>
                </label>
              {/each}
            </div>
          {/if}

          <div class="ask-custom">
            <label for="ask-custom-{qIdx}" class="ask-custom-label">
              {q.options && q.options.length > 0 ? 'Or custom response' : 'Response'}
            </label>
            <input
              id="ask-custom-{qIdx}"
              type="text"
              class="text-input"
              value={customAnswers[ansKey] ?? ''}
              oninput={(e) => {
                customAnswers = {
                  ...customAnswers,
                  [ansKey]: (e.currentTarget as HTMLInputElement).value,
                };
              }}
              placeholder="Type your answer…"
            />
          </div>
        </fieldset>
      {/each}

      <div class="tray-actions">
        <button
          type="button"
          class="btn btn-ghost btn-sm"
          disabled={submitting}
          onclick={() => onAskUserSubmit(askUser.request_id, {}, {}, true)}
        >
          Dismiss
        </button>
        <button type="submit" disabled={submitting} class="btn btn-primary btn-sm">Submit</button>
      </div>
    </form>
  </section>
{/if}

<style>
  .tray-card {
    border: 1px solid var(--border);
    border-radius: var(--r-lg);
    background: var(--surface-raised);
    box-shadow: var(--shadow-float);
    padding: var(--sp-3) var(--sp-4);
    display: flex;
    flex-direction: column;
    gap: var(--sp-3);
    max-block-size: 42dvh;
    overflow-y: auto;
    overscroll-behavior-y: contain;
  }

  .tray-header {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
  }

  .tray-icon {
    display: grid;
    place-items: center;
  }

  .tray-icon[data-tone='warn'] {
    color: var(--warn);
  }

  .tray-icon[data-tone='accent'] {
    color: var(--accent);
  }

  .tray-header h2 {
    font-size: var(--text-sm);
    font-weight: 600;
  }

  .tray-count {
    margin-inline-start: auto;
    font-size: var(--text-xs);
    color: var(--text-muted);
  }

  .interrupt-list {
    max-block-size: 22dvh;
    overflow-y: auto;
  }

  .interrupt-list ul {
    display: grid;
    gap: var(--sp-2);
    list-style: none;
    margin: 0;
    padding: 0;
  }

  .interrupt-msg {
    font-family: var(--font-mono);
    font-size: var(--text-xs);
    padding: var(--sp-2) var(--sp-3);
    border-radius: var(--r-md);
    background: var(--code-bg);
    border: 1px solid var(--border-faint);
    white-space: pre-wrap;
    overflow-wrap: anywhere;
  }

  .interrupt-reason {
    margin: var(--sp-1) 0 0;
    color: var(--text-muted);
    font-size: var(--text-xs);
  }

  .tray-actions {
    display: flex;
    justify-content: flex-end;
    gap: var(--sp-2);
  }

  .ask-form {
    display: flex;
    flex-direction: column;
    gap: var(--sp-3);
  }

  .ask-fieldset {
    border: 0;
    padding: 0;
    margin: 0;
    display: flex;
    flex-direction: column;
    gap: var(--sp-2);
  }

  .ask-legend {
    font-weight: 500;
    font-size: var(--text-sm);
    padding: 0;
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: var(--sp-2);
  }

  .ask-badge {
    font-size: var(--text-2xs);
    font-weight: 600;
    padding: 0.1rem 0.45rem;
    border-radius: var(--r-full);
    background: var(--accent-surface);
    color: var(--accent-text);
  }

  .ask-options {
    display: flex;
    flex-direction: column;
    gap: var(--sp-1h);
  }

  .ask-option {
    align-items: flex-start;
    padding: var(--sp-2) var(--sp-3);
    border: 1px solid var(--border);
    border-radius: var(--r-md);
    transition:
      background-color var(--dur-1) var(--ease-out),
      border-color var(--dur-1) var(--ease-out);
  }

  .ask-option:hover {
    background: var(--wash-hover);
  }

  .ask-option:has(input:checked) {
    background: var(--accent-surface);
    border-color: var(--accent-border);
  }

  .ask-option input {
    margin-block-start: 0.2rem;
    accent-color: var(--accent);
  }

  .ask-option-text {
    display: flex;
    flex-direction: column;
    gap: 2px;
  }

  .ask-option-label {
    font-size: var(--text-sm);
    font-weight: 500;
  }

  .ask-option-desc {
    font-size: var(--text-xs);
    color: var(--text-muted);
  }

  .ask-custom {
    display: flex;
    flex-direction: column;
    gap: var(--sp-1);
  }

  .ask-custom-label {
    font-size: var(--text-xs);
    color: var(--text-muted);
  }
</style>
