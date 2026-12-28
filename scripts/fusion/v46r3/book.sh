#!/usr/bin/env bash
set -euo pipefail
unset DISPLAY
source "$(dirname "$0")/env.sh"
DEPS="$HOME/.cache/codex-runtimes/codex-primary-runtime/dependencies/node"
wd="$F/round3/workbook"
mkdir -p "$wd"
test -L "$wd/node_modules" || ln -s "$DEPS/node_modules" "$wd/node_modules"
cp "$X/results.mjs" "$wd/"
"$DEPS/bin/node" "$wd/results.mjs" "$@"
