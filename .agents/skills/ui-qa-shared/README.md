# ui-qa-shared

Not a skill (there's no `SKILL.md`). This folder holds infrastructure shared by:

- `../ui-qa-web/`: adversarial QA of ara-web on real iOS Simulators (via T3 Code device tools) plus the Playwright WebKit/Chromium matrix
- `../ui-qa-tui/`: adversarial QA of ara-tui in a real terminal

| Path | What it does |
|------|--------------|
| `scripts/start-ara.sh <run> [agent]` | Isolated, locked, idempotent `ara serve` on GPT-6 Luna (High) in a `systemd-run --user --scope` (or `setsid` fallback) with a seeded sandbox workspace. Writes `<run>/env`. |
| `scripts/stop-ara.sh <run>` | Stops only that run's systemd scope / server process group and its run-scoped tmux sessions. |
| `scripts/seed-workspace.sh <dir>` | The UI-hostile sandbox files (big log, long line, wide CSV, ANSI, Unicode, XSS, deep path). |
| `scripts/qa-gate.sh <run>` | Stopping gate. Writing the report is only allowed once this passes. |
| `references/common.md` | Ground-truth endpoints, severity scale, stress prompts, log format. |
| `references/report-template.md` | `REPORT.md` skeleton. |

Run dirs live in `<repo>/.qa-runs/` (gitignored). The web and TUI skills can run at the same time in
separate Codex sessions: each has its own run dir, server and port.
