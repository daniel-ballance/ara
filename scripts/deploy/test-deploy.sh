#!/usr/bin/env bash
set -euo pipefail
# Exercise the real script against a local Git remote and simulated host commands.
deploy=$(realpath "$(dirname "$0")/deploy-main.sh")
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
export HOME="$scratch" PATH="$scratch/bin:$PATH"
root=$HOME/.local/share/ara-web
mkdir -p "$root" "$HOME/bin" "$HOME/live"
ln -s "$HOME/live" "$root/current"
git init --quiet --initial-branch main "$HOME/origin"
cd "$HOME/origin"
git config user.email test@example.invalid
git config user.name test
echo release-A > build
git add build && git commit -qm first
git clone --quiet "$HOME/origin" "$HOME/work"
cd "$HOME/work"
echo uncommitted >build
cat > "$HOME/bin/uv" <<'MOCK'
#!/bin/bash
[[ $(cat build) != 'fail-build' ]]
MOCK
cat > "$HOME/bin/pnpm" <<'MOCK'
#!/bin/bash
if [[ "$*" == *"run build"* ]]; then
    mkdir -p ara-web/dist
    echo "$ARA_BUILD_REVISION" > ara-web/dist/index.html
fi
MOCK
cat > "$HOME/bin/systemctl" <<'MOCK'
#!/bin/bash
readlink "$HOME/.local/share/ara-web/current" >> "$HOME/restarts"
MOCK
cat > "$HOME/bin/curl" <<'MOCK'
#!/bin/bash
cd "$HOME/.local/share/ara-web/current"
if [[ "$*" == *health* ]]; then
    [[ $(cat build) != 'fail-health' ]]
else
    cat ara-web/dist/index.html
fi
MOCK
chmod +x "$HOME"/bin/*
"$deploy"
a=$(readlink "$root/current")
[[ $(cat "$a/build") == release-A && $(cat build) == uncommitted ]]
"$deploy"
[[ $(wc -l < "$HOME/restarts") == 1 ]]
for name in fail-build fail-health release-B release-C; do
    echo "$name" > "$HOME/origin/build"
    git -C "$HOME/origin" commit -qam "$name"
    if [[ "$name" == fail-* ]]; then
        if "$deploy"; then exit 1; fi
        [[ $(readlink "$root/current") == "$a" ]]
    else
        "$deploy"
        [[ $(cat "$root/current/build") == "$name" ]]
    fi
done
[[ $(wc -l < "$HOME/restarts") == 5 ]]
[[ $(find "$root/releases" -maxdepth 1 -mindepth 1 -type d |wc -l) == 2 ]]
[[ $(cat build) == uncommitted ]]
echo "PASS dirty checkout, no-op, build failure, health rollback, update and retention"
