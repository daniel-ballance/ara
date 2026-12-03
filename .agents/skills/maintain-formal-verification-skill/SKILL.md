---
name: maintain-formal-verification-skill
description: Recheck Ara verification after edits, merges, or refactors touch covered code. Reconcile models and harnesses with source and distinguish model drift from reproduced product bugs.
---

# Maintain a formal verification skill

1. **Locate and baseline.** Read the relevant `.agents/skills/formal-verify-<area>/SKILL.md` and record its covered files, properties, bounds, and sync commit. If the area has no check yet, use `create-formal-verification-skill`. Run the recorded command before making edits to establish the baseline verdict (`./verification/run-tla.sh <area>` for TLA+, `uv run pytest` / `npm test` for property suites).

2. **Audit every change to covered code.** Diff covered files from the sync commit to the target revision. Follow renamed, split, or moved functions and check for new writers of the same guarded state (locks, registries, admission flags, task maps, queues, or persisted records). Inspect lock/await boundaries, error and repeated-cancellation paths, and whether any product promise changed intentionally (citing tests, docs, or commit messages as evidence).

3. **Update from the code, not from the result.**
   - Update the TLA+ model (`verification/tla/<area>/`) or property harness to describe the code as it is now before rerunning—never weaken a property or shape a model to force a pass.
   - Keep each TLA+ action aligned to one real event-loop slice (`await` / inline return), keep `view.mjs` limited to valid `/statechart` exports (`state`, `step`, `group`, `colors`, `title`) with 1-indexed sequence handling, and keep product fixes separate from verification-only updates unless the user asked for both.

4. **Rerun, replay failures live, and mutation-check passes.**
   - Rerun every rule (and deadlock checking for TLA+). Use external `/statechart` by name when explaining TLA+ traces.
   - For any failure, replay the counterexample step-by-step against the real code with real subprocesses/loopback HTTP and `asyncio.Event` gates. Fix impossible transitions as model drift; report reproducible traces as product bugs (naming the step sequence, user harm, and introducing commit).
   - For any passing check whose model or harness changed, mutate a temporary copy outside the repository to prove it still catches a break, then restore and rerun the checked-in files.

5. **Update the skill and verify cold.** Update coverage, bounds, omissions, and the sync commit in `.agents/skills/formal-verify-<area>/SKILL.md` (and `verification/README.md` if results changed) only after confirming fidelity at that revision. Do not advance the sync commit if a check is blocked. Follow the updated skill once from the repository root, and classify each check as **in sync**, **updated**, **bug**, or **blocked**.

Adapted for Ara from Lauren Tan's [pstack skill](https://github.com/cursor/plugins/tree/main/pstack/skills/maintain-formal-verification-skill) in `cursor/plugins`, under the MIT license. See the [license notice](../../../verification/README.md#attribution).
