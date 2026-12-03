---
name: create-formal-verification-skill
description: Create an Ara verification check and a project-local skill for a race, lifecycle protocol, or data invariant where a failure harms users and examples rarely exercise the triggering case.
---

# Create a formal verification skill

1. **Choose the target from the code.** Read the real entry point and its tests. Name one observable promise, the code that implements it, and the user harm when it breaks. Use the area the user named if they supplied one; otherwise choose the highest-risk untested promise, not the easiest one to verify.

2. **Let the question choose the tool.**
   - **Interleavings, cancellation, locks, or lifecycle protocols:** model in TLA+ under `verification/tla/<area>/` (`<Module>.tla`, `<Module>.cfg`, `view.mjs`) and check with `./verification/run-tla.sh <area>`.
   - **Deterministic Python or TypeScript transforms:** prefer a code-level verifier when one exists; otherwise property-test the real functions directly with Hypothesis (`ara-core/tests/`) or `fast-check` (`ara-web/src/`), keeping dev-only dependencies out of runtime packages and keeping CI runs fast and deterministic (e.g., ~100 examples with fixed seeds where supported). Do not hand-model a pure function in TLA+.

3. **Keep models and harnesses true to the code.**
   - **TLA+ boundaries:** map each action to one real event-loop slice from resume through the next `await` or inline return. Synchronous `put_nowait` calls share a slice with adjacent mutations; separate tasks (`create_task`, `gather`, FastMCP HTTP handlers, subprocess callbacks) create true interleavings. Model repeated direct `asyncio.Task.cancel()` at cleanup/reap awaits—`anyio.CancelScope(shield=True)` shields AnyIO cancel scopes, not repeated direct `Task.cancel()`.
   - **View compatibility:** if writing `view.mjs` for external `/statechart`, export **only** allowed names (`state`, `step`, `group`, `colors`, `title`) and treat TLA+ sequences as 1-indexed objects (`Object.values(...)`), not JS arrays.
   - **Property-test oracles:** check canonical round-trips separately from intentional library migrations; explicitly exercise boundary inputs such as Unicode line separators (`U+2028`), whitespace-padded IDs, reserved JS keys (`__proto__`, `constructor`, `prototype`), and negative/non-finite numbers.

4. **Keep findings as findings, replay live, and prove checks can fail.**
   - Run the check against the unmodified code first. Replay every TLA+ counterexample against the real code using real OS subprocesses or loopback HTTP with `asyncio.Event` gates at the exact suspension points—do not rely on mocks that resolve `wait()` instantaneously. Fix impossible steps as model drift; keep reproduced bugs as findings without weakening invariants or editing product code unless asked.
   - For every check that passes, mutate the model or code in a temporary copy (or verify against a real pre-fix bug) to confirm it fails with the expected exit code, then restore and rerun.

5. **Write the project-local skill and hand off.**
   - Write `.agents/skills/formal-verify-<area>/SKILL.md` with YAML frontmatter naming the covered files and triggers. Include: one-command run instructions, plain-English properties and user harms, exact file/function coverage and sync commit, explicit bounds and omissions, known open findings (if any), and maintenance steps. Reference external `/statechart` by name without copying its internal paths or flags.
   - Follow the new skill cold from the repository root to verify every path and command works. Point to `maintain-formal-verification-skill` for keeping the check in sync after later changes.

Adapted for Ara from Lauren Tan's [pstack skill](https://github.com/cursor/plugins/tree/main/pstack/skills/create-formal-verification-skill) in `cursor/plugins`, under the MIT license. See the [license notice](../../../verification/README.md#attribution).
