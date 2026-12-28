#!/usr/bin/env bash
# Copy only the sealed inputs for an isolated re-run. Never touch the old report.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd -P)"
source "$here/env.sh"
[[ "$(dirname "$F")" == "$BASE/var/fusion-v46" && ! -e "$F/freeze" && ! -e "$F/inputs" && ! -e "$F/round2" ]] || {
    printf '%s\n' "Choose an unused F under var/fusion-v46."
    exit 1
}
mkdir -p "$F"/{audit,development,ols_policy,regression}
for d in baselines classification inputs freeze; do
    cp -a --reflink=auto "$P/$d" "$F/"
done
cp -a "$L" "$F/source_v46"
cp "$P/development/development.jsonl" "$F/development.jsonl"
cp "$F/development.jsonl" "$F/development/"
cp "$P/ols_policy/inputs.json" "$F/inputs/strict.json"
cp "$F/inputs/strict.json" "$F/ols_policy/inputs.json"
git diff | sha256sum > "$F/logs/tracked.pre"
git status --short > "$F/logs/workspace.pre"
python -c 'from seal46 import check; check()'
