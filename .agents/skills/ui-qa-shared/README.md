# ui-qa-shared

Not a skill (there's no `SKILL.md`). This folder holds infrastructure shared by:

- `../ui-qa-web/`: adversarial QA of ara-web, including the Apple device/orientation matrix
- `../ui-qa-tui/`: adversarial QA of ara-tui in a real terminal

| Path | What it does |
|------|--------------|
| `scripts/start-ara.sh <run> [agent]` | Isolated, detached, idempotent `ara serve` on GPT-6 Luna (High) with a seeded sandbox workspace. Writes `<run>/env`. |
| `scripts/stop-ara.sh <run>` | Kills the server's process group and the run's tmux sessions. |
| `scripts/seed-workspace.sh <dir>` | The UI-hostile sandbox files (big log, long line, wide CSV, ANSI, Unicode, XSS, deep path). |
| `scripts/qa-gate.sh <run>` | Stopping gate. Writing the report is only allowed once this passes. |
| `references/common.md` | Ground-truth endpoints, severity scale, stress prompts, log format. |
| `references/report-template.md` | `REPORT.md` skeleton. |

Run dirs live in `<repo>/.qa-runs/` (gitignored). The web and TUI skills can run at the same time in
separate Codex sessions: each has its own run dir, server and port.
