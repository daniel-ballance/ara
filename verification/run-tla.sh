#!/usr/bin/env bash
set -euo pipefail

version=1.7.4
url="https://github.com/tlaplus/tlaplus/releases/download/v${version}/tla2tools.jar"
sha256=936a262061c914694dfd669a543be24573c45d5aa0ff20a8b96b23d01e050e88
java_version='java@temurin-21.0.8+9'
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
cache="${XDG_CACHE_HOME:-$HOME/.cache}/ara-tla"

shopt -s nullglob
case $# in
    0) configs=("$root"/tla/*/*.cfg) ;;
    1)
        if [[ $1 != +([a-zA-Z0-9_-]) ]]; then
            printf 'Invalid spec name: %s\n' "$1" >&2
            exit 2
        fi
        configs=("$root/tla/$1"/*.cfg)
        ;;
    *) printf 'Usage: %s [spec-name]\n' "$0" >&2; exit 2 ;;
esac
if (( ${#configs[@]} == 0 )); then
    printf 'No TLC configs found for %s\n' "${1:-all specs}" >&2
    exit 2
fi

if command -v java >/dev/null && java -version >/dev/null 2>&1; then
    java_cmd=(java)
elif command -v mise >/dev/null; then
    mise where "$java_version" >/dev/null 2>&1 || mise install "$java_version"
    java_cmd=(mise exec "$java_version" -- java)
else
    printf 'Install Java 11+ or mise to run TLC.\n' >&2
    exit 2
fi

if command -v sha256sum >/dev/null; then
    checksum=(sha256sum)
else
    checksum=(shasum -a 256)
fi
has_valid_checksum() {
    local result
    result=$("${checksum[@]}" "$1") && [[ ${result%% *} == "$sha256" ]]
}

scratch=$(mktemp -d "${TMPDIR:-/tmp}/ara-tla.XXXXXXXX")
download=''
cleanup() {
    rm -rf -- "$scratch"
    if [[ -n $download ]]; then rm -f -- "$download"; fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

mkdir -p -- "$cache"
cache=$(cd -- "$cache" && pwd)
jar="$cache/tla2tools-$version.jar"
if [[ ! -f $jar ]] || ! has_valid_checksum "$jar"; then
    download=$(mktemp "$cache/.tla2tools.XXXXXXXX")
    curl -fsSL --retry 2 "$url" -o "$download"
    if ! has_valid_checksum "$download"; then
        printf 'SHA-256 mismatch for %s\n' "$url" >&2
        exit 2
    fi
    mv -f -- "$download" "$jar"
    download=''
fi

status=0
for config in "${configs[@]}"; do
    spec_dir=$(dirname -- "$config")
    module=$(basename -- "$config" .cfg)
    work=$(mktemp -d "$scratch/spec.XXXXXXXX")
    cp -R -- "$spec_dir/." "$work/"
    printf '\nChecking %s/%s\n' "${spec_dir##*/}" "$module"
    (
        cd -- "$work"
        "${java_cmd[@]}" -Xmx512m -XX:+UseParallelGC -Djava.io.tmpdir="$work" -jar "$jar" \
            -workers 1 -fp 0 -seed 0 -metadir "$work/states" -config "$module.cfg" "$module.tla"
    ) || status=$?
done
exit "$status"
