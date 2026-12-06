<script lang="ts">
  import type { AskUserPrompt } from '@ara/ui/protocol/events';

  let { prompt, busy = false, error = '', onAnswer }: {
    prompt: AskUserPrompt;
    busy?: boolean;
    error?: string;
    onAnswer: (answers: Record<string, string[]>, customAnswers: Record<string, string>, cancelled: boolean) => void;
  } = $props();
  const uid = $props.id();
  let answers = $state<Record<string, string[]>>({});
  let custom = $state<Record<string, string>>({});
  let other = $state<Record<string, boolean>>({});

  function select(key: string, option: string, multi: boolean, checked: boolean) {
    if (!multi) {
      other = { ...other, [key]: false };
      answers = { ...answers, [key]: [option] };
    } else {
      const current = Object.hasOwn(answers, key) ? answers[key] : [];
      answers = { ...answers, [key]: checked ? [...current, option] : current.filter((value) => value !== option) };
    }
  }

  function submit(cancelled: boolean) {
    const selected = Object.fromEntries(Object.entries(answers).filter(([, values]) => values.length));
    const customAnswers = Object.fromEntries(Object.entries(custom).filter(([key, value]) => other[key] && value.trim()));
    onAnswer(cancelled ? {} : selected, cancelled ? {} : customAnswers, cancelled);
  }
</script>

<form class="ask-user" aria-labelledby={`${uid}-title`} onsubmit={(event) => { event.preventDefault(); submit(false); }}>
  <h3 id={`${uid}-title`}>{prompt.approval_tool ? `Approve ${prompt.approval_tool}` : 'Ara has a question'}</h3>
  {#each prompt.questions as question, index (index)}
    {@const key = question.header || question.question}
    <fieldset disabled={busy}>
      <legend>{question.question}</legend>
      {#each question.options as option, optionIndex (optionIndex)}
        {@const id = `${uid}-${index}-${optionIndex}`}
        <div class="choice">
          <input {id} type={question.multi_select ? 'checkbox' : 'radio'} name={`${uid}-${index}`}
            checked={Object.hasOwn(answers, key) && answers[key].includes(option.label)}
            aria-describedby={option.description ? `${id}-desc` : undefined}
            onchange={(event) => select(key, option.label, Boolean(question.multi_select), event.currentTarget.checked)} />
          <div><label for={id}>{option.label}</label>
            {#if option.description}<p id={`${id}-desc`}>{option.description}</p>{/if}
          </div>
        </div>
      {/each}
      {#if !prompt.approval_tool}
        {@const id = `${uid}-${index}-other`}
        <div class="choice">
          <input {id} type={question.multi_select ? 'checkbox' : 'radio'} name={`${uid}-${index}`}
            checked={other[key] === true} onchange={(event) => {
              other = { ...other, [key]: event.currentTarget.checked };
              if (!question.multi_select) answers = { ...answers, [key]: [] };
            }} />
          <label for={id}>Other…</label>
        </div>
        {#if other[key] === true}
          <label for={`${id}-answer`}>Your answer</label>
          <input id={`${id}-answer`} type="text" value={Object.hasOwn(custom, key) ? custom[key] : ''}
            oninput={(event) => { custom = { ...custom, [key]: event.currentTarget.value }; }} required />
        {/if}
      {/if}
    </fieldset>
  {/each}
  {#if error}<p class="console-error" role="alert">{error}</p>{/if}
  <footer>
    <button type="button" class="console-button" disabled={busy} onclick={() => submit(true)}>Skip</button>
    <button type="submit" class="console-button primary" disabled={busy}>Submit</button>
  </footer>
</form>

<style>
  .ask-user { margin: var(--sp-2) var(--sp-3); padding: var(--sp-3); border: 1px solid var(--accent); border-radius: var(--r-md); background: var(--surface-raised); max-block-size: 48%; overflow-y: auto; }
  h3 { margin: 0; font-size: var(--text-sm); }
  fieldset { border: 0; margin: var(--sp-2) 0; padding: 0; min-inline-size: 0; }
  legend { padding: 0; font-size: var(--text-sm); margin-block-end: var(--sp-1); }
  .choice { display: flex; align-items: start; gap: var(--sp-2); padding-block: var(--sp-1); }
  label, p { font-size: var(--text-xs); }
  p { color: var(--text-muted); margin: 0; }
  footer { display: flex; justify-content: end; gap: var(--sp-2); }
</style>
