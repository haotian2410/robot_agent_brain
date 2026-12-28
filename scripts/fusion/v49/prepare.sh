#!/usr/bin/env bash
# Fresh run only. W and F must both point to new sibling experiment paths.
set -euo pipefail
: "${W:?choose new var/fusion-v49/<stamp>}"
: "${F:?choose new var/fusion-v46/<stamp>-cd49-r3}"
[[ ! -e "$W" && ! -e "$F" ]]
source "$(dirname "$0")/env.sh"
mkdir -p "$W"/{audit,logs,backup,frozen,checks}
git status --short > "$W/backup/status"
git rev-parse HEAD > "$W/backup/head"
git diff --no-ext-diff --binary | sha256sum > "$W/backup/tracked"
(cd "$PRE" && sha256sum -c --quiet SHA256SUMS)
bash "$X/setup.sh"
mkdir -p "$F/round3/datasets"
cp -p "$PRE"/round3/training/* "$F/round3/training/"
cp -p "$PRE"/round3/lock.json "$F/round3/"
for name in transitions spoken contrast cautions; do
    cp -p "$PRE/round3/datasets/$name.json" "$F/round3/datasets/"
    cp -p "$PRE/inputs/$name.jsonl" "$F/inputs/"
done
cp --update=none "$PRE"/inputs/scenes/*.json "$F/inputs/scenes/"
python -c 'from lock_r3 import checked, dataset;print(checked());print(len(dataset("transitions")))'
(cd "$D47"; sha256sum -c --quiet "$ORIG/audit/sources.sha256")
(cd "$D48"; sha256sum -c --quiet "$PREV48/audit/final.sha256")
mkdir -p "$W/extension"
cp "$ORIG"/extension/{manifest,cases}.json "$W/extension"
ln -s "$(realpath --relative-to="$W" "$F")" "$W/raw"
