#!/usr/bin/env bash
# Seed a disposable git workspace with files chosen to stress UI rendering
# (diffs, highlighting, long lines, unicode, big outputs). Safe to delete.
set -euo pipefail
WS="${1:?usage: seed-workspace.sh <dir>}"
mkdir -p "$WS/src" "$WS/docs" "$WS/data" "$WS/deep/a/b/c/d/e/f"
cd "$WS"

cat > src/app.py <<'EOF'
"""Tiny app the agent under test can read, edit, and break."""


def greet(name: str) -> str:
    return f"Hello, {name}!"


def total(values: list[float]) -> float:
    result = 0.0
    for v in values:
        result += v
    return result


if __name__ == "__main__":
    print(greet("world"), total([1, 2, 3]))
EOF

cat > src/widget.ts <<'EOF'
export interface Widget { id: string; label: string; tags?: string[] }
export const render = (w: Widget): string => `<div data-id="${w.id}">${w.label}</div>`;
EOF

cat > src/styles.css <<'EOF'
:root { --accent: #7c3aed; }
.card { display: grid; grid-template-columns: repeat(auto-fill, minmax(12rem, 1fr)); }
EOF

cat > docs/unicode.md <<'EOF'
# Ünïcödé torture

- CJK: 漢字かなカナ한국어 — 全角スペース「　」
- RTL: עברית ومرحبا بالعالم (mixed ltr → rtl ← ltr)
- Emoji ZWJ: 👩‍👩‍👧‍👦 🏳️‍🌈 🧑🏽‍💻 1️⃣
- Combining: Z̴̡̛̜̗a̷̗͎l̵̩̓g̶̙̈o̷̡͆
- Zero-width: a​b‌c‍d﻿e (zero-width space/non-joiner/joiner/BOM)
- Lookalikes: раураl.com vs paypal.com
EOF

python3 - <<'EOF'
import random
random.seed(7)
with open("data/long_line.txt", "w") as f:
    f.write("x" * 20000 + "\n")
with open("data/wide.csv", "w") as f:
    f.write(",".join(f"col_{i}" for i in range(120)) + "\n")
    for r in range(400):
        f.write(",".join(str(random.randint(0, 10**9)) for _ in range(120)) + "\n")
with open("data/big.log", "w") as f:
    for i in range(30000):
        f.write(f"2026-12-02T10:{i//600%60:02d}:{i%60:02d}Z INFO worker-{i%17} processed item {i}\n")
with open("data/ansi.txt", "w") as f:
    f.write("\x1b[31mred\x1b[0m \x1b[1;32mbold green\x1b[0m \x1b[7mreverse\x1b[0m\n")
    f.write("\x1b]0;HIJACKED TITLE\x07title escape\n")
    f.write("\x1b[2J\x1b[Hclear-screen escape\n")
    f.write("carriage\rreturn and back\bspace and bell\x07\n")
EOF

printf 'nested\n' > deep/a/b/c/d/e/f/file_with_a_really_really_long_name_to_test_truncation_in_paths.txt
printf '<script>alert("xss in file")</script>\n<img src=x onerror=alert(1)>\n' > docs/xss.html

git init -q
git add -A
git -c user.name=qa -c user.email=qa@example.invalid commit -qm "seed QA workspace"
echo "Seeded $WS" >&2
