#!/usr/bin/env bash
# Run from the Ara checkout. Only origin/main supplies release contents.
set -euo pipefail
umask 077
root="$HOME/.local/share/ara-web"
mkdir -p "$root/releases"
exec 9>"$root/deploy.lock"
flock -n 9 || exit 0

export GIT_TERMINAL_PROMPT=0
git fetch --quiet --no-tags --no-write-fetch-head origin +refs/heads/main:refs/remotes/origin/main
revision=$(git rev-parse --verify 'refs/remotes/origin/main^{commit}')
old=$(readlink "$root/current")
if [[ -f "$old/.ara-revision" && $(cat "$old/.ara-revision") == "$revision" ]]; then
    exit 0
fi

echo "Building origin/main $revision"
release=$(mktemp -d "$root/releases/$revision.XXXXXXXX")
activate() {
    ln -sfn "$1" "$root/current.next"
    mv -Tf "$root/current.next" "$root/current"
    systemctl --user restart ara-web.service
}

# A failed build leaves the existing process alone. A failed start restores it.
cleanup() {
    if [[ $(readlink "$root/current") == "$release" ]]; then
        echo "Restoring $old" >&2
        activate "$old"
    fi
    rm -rf -- "$release"
}
trap cleanup EXIT
git archive "$revision" | tar -x -C "$release"
(
    cd "$release"
    uv sync --locked --extra all
    ELECTRON_SKIP_BINARY_DOWNLOAD=1 pnpm install --frozen-lockfile
    ARA_BUILD_REVISION="$revision" pnpm --filter ara-web run build
    printf '%s\n' "$revision" > .ara-revision
    grep -q "$revision" ara-web/dist/index.html
)

activate "$release"
curl -fsS --retry 20 --retry-delay 1 --retry-connrefused --max-time 5 http://127.0.0.1:8000/health -o /dev/null
curl -fsS --max-time 5 http://127.0.0.1:8000/ | cmp - "$release/ara-web/dist/index.html"
trap - EXIT
echo "Serving origin/main $revision"

# Retain the previous release for recovery. Never remove the development checkout.
for path in "$root"/releases/*; do
    if [[ "$path" != "$release" && "$path" != "$old" && -f "$path/.ara-revision" ]]; then
        rm -rf -- "$path"
    fi
done
