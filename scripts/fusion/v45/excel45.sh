#!/usr/bin/env bash
# R points at a V4.5 run containing workbook.json. Optional argument: a fixture under R/runtime/.
set -euo pipefail
umask 077
: "${R:?Set R to the V4.5 experiment directory}"
R=$(realpath "$R")
export R
[[ "$R" == */var/fusion-v45/* ]] || exit 2
deps="$HOME/.cache/codex-runtimes/codex-primary-runtime/dependencies/node"
scratch="$R/runtime/excel45"
mkdir -p "$scratch"
link=$(mktemp -d "$scratch/build.XXXXXXXX")
cleanup() {
    for file in "$link/node_modules" "$link/excel45.mjs"; do
        if [ -L "$file" ]; then unlink "$file"; fi
    done
    rmdir "$link"
}
trap cleanup EXIT
ln -s "$deps/node_modules" "$link/node_modules"
ln -s "$(realpath "$(dirname "$0")/excel45.mjs")" "$link/excel45.mjs"
"$deps/bin/node" --max-old-space-size=6144 --preserve-symlinks-main "$link/excel45.mjs" "$@"
