<script lang="ts">
  import type { AskUserPrompt, InterruptDecision, InterruptPrompt } from '../lib/types';

  interface Props {
    interrupts: InterruptPrompt[];
    askUser: AskUserPrompt | null;
    disabled?: boolean;
    onInterruptDecision: (decisions: InterruptDecision[]) => void;
    onAskUserSubmit: (
      requestId: string,
      answers: Record<string, string[]>,
      customAnswers: Record<string, string>,
      cancelled: boolean,
    ) => void;
  }

  let { interrupts, askUser, disabled = false, onInterruptDecision, onAskUserSubmit }: Props =
    $props();

  let selectedAnswers = $state<Record<string, string[]>>({});
  let customAnswers = $state<Record<string, string>>({});

  $effect(() => {
    // Reset form selections whenever a new AskUser prompt arrives.
    if (askUser?.request_id) {
      selectedAnswers = {};
      customAnswers = {};
    }
  });

  function toggleChoice(questionText: string, optionLabel: string, multi: boolean) {
    const current = selectedAnswers[questionText] ?? [];
    if (multi) {
      if (current.includes(optionLabel)) {
        selectedAnswers = {
          ...selectedAnswers,
          [questionText]: current.filter((x) => x !== optionLabel),
        };
      } else {
        selectedAnswers = {
          ...selectedAnswers,
          [questionText]: [...current, optionLabel],
        };
      }
    } else {
      selectedAnswers = {
        ...selectedAnswers,
        [questionText]: [optionLabel],
      };
    }
  }

  function approveAll(approved: boolean) {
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
      const picked = selectedAnswers[q.question] ?? [];
      const custom = (customAnswers[q.question] ?? '').trim();
      if (picked.length > 0) answers[q.question] = picked;
      if (custom) customs[q.question] = custom;
    }
    onAskUserSubmit(askUser.request_id, answers, customs, false);
  }
</script>

{#if interrupts.length > 0}
  <section class="interrupt-card" aria-label="Tool approval required">
    <div class="interrupt-header">
      <h2>Approval required</h2>
      <span class="chip" data-tone="warning">{interrupts.length} pending</span>
    </div>

    <ul class="interrupt-list">
      {#each interrupts as intr}
        <li>
          <p class="interrupt-msg">{intr.message}</p>
          {#if intr.reason}
            <p class="interrupt-reason">{intr.reason}</p>
          {/if}
        </li>
      {/each}
    </ul>

    <div class="interrupt-actions">
      <button
        type="button"
        class="btn btn-primary"
        {disabled}
        onclick={() => approveAll(true)}
      >
        Approve
      </button>
      <button
        type="button"
        class="btn btn-danger"
        {disabled}
        onclick={() => approveAll(false)}
      >
        Deny
      </button>
    </div>
  </section>
{/if}

{#if askUser}
  <section class="interrupt-card ask-card" aria-label="Question from Ara">
    <div class="interrupt-header">
      <h2>Input requested</h2>
      <span class="chip" data-tone="accent">Interactive</span>
    </div>

    <form class="ask-form" onsubmit={handleAskSubmit}>
      {#each askUser.questions as q, qIdx}
        <fieldset class="ask-fieldset">
          <legend class="ask-legend">
            {#if q.header}
              <span class="ask-badge">{q.header}</span>
            {/if}
            {q.question}
          </legend>

          {#if q.options && q.options.length > 0}
            <div class="ask-options">
              {#each q.options as opt}
                {@const checked = (selectedAnswers[q.question] ?? []).includes(opt.label)}
                <label class="ask-option">
                  <input
                    type={q.multi_select ? 'checkbox' : 'radio'}
                    name="ask-q-{qIdx}"
                    value={opt.label}
                    {checked}
                    onchange={() => toggleChoice(q.question, opt.label, Boolean(q.multi_select))}
                  />
                  <span class="ask-option-text">
                    <strong>{opt.label}</strong>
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
              value={customAnswers[q.question] ?? ''}
              oninput={(e) => {
                customAnswers = {
                  ...customAnswers,
                  [q.question]: (e.currentTarget as HTMLInputElement).value,
                };
              }}
              placeholder="Type your answer…"
            />
          </div>
        </fieldset>
      {/each}

      <div class="interrupt-actions">
        <button type="submit" class="btn btn-primary">Submit answer</button>
        <button
          type="button"
          class="btn"
          onclick={() => onAskUserSubmit(askUser.request_id, {}, {}, true)}
        >
          Dismiss
        </button>
      </div>
    </form>
  </section>
{/if}

<style>
  .interrupt-card {
    border: 1px solid color-mix(in oklab, var(--warning) 45%, var(--border));
    border-radius: var(--radius-md);
    background: var(--surface);
    padding: 0.9rem 1rem;
    display: flex;
    flex-direction: column;
    gap: 0.7rem;
    box-shadow: var(--shadow-sm);
  }

  .ask-card {
    border-color: color-mix(in oklab, var(--accent) 45%, var(--border));
  }

  .interrupt-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 0.5rem;
  }

  .interrupt-header h2 {
    font-size: 0.95rem;
    font-weight: 650;
  }

  .interrupt-list {
    list-style: none;
    margin: 0;
    padding: 0;
    display: flex;
    flex-direction: column;
    gap: 0.45rem;
  }

  .interrupt-msg {
    margin: 0;
    font-weight: 500;
  }

  .interrupt-reason {
    margin: 0.2rem 0 0;
    color: var(--fg-muted);
    font-size: 0.86rem;
  }

  .interrupt-actions {
    display: flex;
    flex-wrap: wrap;
    gap: 0.5rem;
  }

  .ask-form {
    display: flex;
    flex-direction: column;
    gap: 0.8rem;
  }

  .ask-fieldset {
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    padding: 0.7rem 0.85rem;
    margin: 0;
    display: flex;
    flex-direction: column;
    gap: 0.55rem;
  }

  .ask-legend {
    font-weight: 600;
    font-size: 0.9rem;
    padding-inline: 0.25rem;
    display: flex;
    align-items: center;
    gap: 0.45rem;
  }

  .ask-badge {
    font-size: 0.72rem;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    padding: 0.1rem 0.45rem;
    border-radius: 999px;
    background: var(--accent-soft);
    color: var(--accent);
  }

  .ask-options {
    display: flex;
    flex-direction: column;
    gap: 0.3rem;
  }

  .ask-option {
    align-items: flex-start;
    padding: 0.35rem 0.5rem;
    border-radius: var(--radius-sm);
  }

  .ask-option:hover {
    background: var(--surface-hover);
  }

  .ask-option input {
    margin-block-start: 0.2rem;
  }

  .ask-option-text {
    display: flex;
    flex-direction: column;
    gap: 0.1rem;
  }

  .ask-option-desc {
    font-size: 0.83rem;
    color: var(--fg-muted);
  }

  .ask-custom {
    display: flex;
    flex-direction: column;
    gap: 0.25rem;
  }

  .ask-custom-label {
    font-size: 0.8rem;
    color: var(--fg-muted);
  }

  .text-input {
    width: 100%;
    padding: 0.45rem 0.65rem;
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    background: var(--bg);
  }
</style>
