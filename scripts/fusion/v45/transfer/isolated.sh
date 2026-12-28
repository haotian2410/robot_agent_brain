#!/usr/bin/env bash
# One isolated model lifetime, original run is always read only.
set -euo pipefail
: "${T:?set a separate output path}" "${V:?set v45 directory}" "${R:?set source directory}"
[[ "$(realpath "$T")" != "$(realpath "$R")" && "$(realpath "$T")" == */var/fusion-v45/* ]] || exit 2
case "$1" in
    embed) port=8150 ;;
    27b) port=8157 ;;
    *) exit 2 ;;
esac
R="$T" bash "$V/serve.sh" "$1" &
owner=$!
shift
cleanup() {
    if kill -0 "$owner" 2>/dev/null; then
        kill -TERM "$owner" || true
        wait "$owner" || true
    fi
}
trap cleanup EXIT
for i in {1..180}; do
    if ! kill -0 "$owner" 2>/dev/null; then exit 1; fi
    if curl --noproxy '*' --max-time 1 -fsS "http://127.0.0.1:$port/health" >/dev/null 2>&1; then
        "$@"
        exit $?
    fi
    sleep .25
done
exit 3
