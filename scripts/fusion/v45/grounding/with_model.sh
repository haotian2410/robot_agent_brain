#!/usr/bin/env bash
# Own the isolated server process and its logs. R and T remain the two prior runs.
set -euo pipefail
: "${Q:?}" "${T:?}" "${V:?}" "${R:?}"
[[ "$(realpath "$Q")" != "$(realpath "$T")" && "$(realpath "$Q")" != "$(realpath "$R")" ]] || exit 2
name=$1
shift
env T="$Q" bash "$V/transfer/isolated.sh" "$name" env T="$T" "$@"
