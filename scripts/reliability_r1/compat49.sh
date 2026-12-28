#!/usr/bin/env bash
# Source after fixtures.sh. Run the additional policy in its own sandbox.
set -euo pipefail
: "$RR" "$R1_SOURCE" "$R1_RUN"
snapshot=${R1_CD49:-20261227-215640}
[[ "$snapshot" =~ ^[0-9]{8}-[0-9]{6}$ ]]
suffix=-"$snapshot"
if [[ "$snapshot" == 20261227-205710 ]]; then suffix=""; fi
export CD49_BASE="$R1_SOURCE/var/fusion-v49/$snapshot"
export D48="$D" D="$RR/integration/v49$suffix" PREV48="$BASE/var/fusion-v48/20261227-201750"
export W="$BASE/var/fusion-v49/$R1_RUN$suffix" F="$BASE/var/fusion-v46/$R1_RUN$suffix-cd49-r3"
[[ "$BASE" != "$R1_SOURCE" && "$W" == "$BASE/var/fusion-v49/r1-"* ]]
if [[ ! -e "$D" ]]; then
    mkdir -p "$D"
    rsync -a --exclude __pycache__ --exclude .ruff_cache "$BASE/scripts/fusion/v49/" "$D/"
fi
if [[ -f "$CD49_BASE/audit/delivered.sha256" ]]; then
    (cd "$D" && sha256sum -c --quiet "$CD49_BASE/audit/delivered.sha256")
fi
if [[ ! -e "$F/.fixtures49" ]]; then
    mkdir -p "$F/logs" "$W"/{extension,logs,audit} "$PREV48"/{guard,extension} "$PRE"/baselines "$ORIG"/audit
    cp -p "$pbase"/baselines/robot.jsonl "$PRE/baselines/"
    cp -p "$old"/fastreg/summary.json "$ORIG"/fastreg/
    cp -p "$old"/audit/full.json "$ORIG"/audit/
    cp -p "$wbase"/report.json "$PREV48/"
    cp -p "$wbase"/extension/replies48.json "$PREV48/extension/"
    rsync -a --exclude '*.sqlite*' --exclude __pycache__ "$fbase"/{baselines,classification,development,freeze,inputs,ols_policy,round2,round3} "$F/"
    rsync -a --exclude runtime "$wbase"/guard/{fastreg,confirmation} "$PREV48/guard/"
    mkdir -p "$PREV48/guard/cases"
    cp -p "$wbase/guard/cases/V075.json" "$PREV48/guard/cases/"
    cp -p "$CD49_BASE"/extension/{manifest,cases}.json "$W/extension/"
    ln -s "$(realpath --relative-to="$W" "$F")" "$W/raw"
    touch "$F/.fixtures49"
fi
if [[ ! -f "$PREV48/.receipts-ready" ]]; then
    # The cross-version scoring fixture also revalidates the historical
    # receipts. Never copy its live database or the model credentials.
    mkdir -p "$PREV48/raw"
    rsync -a --include='*/' --include='receipt.json' --include='current.json' --exclude='*' --prune-empty-dirs "$wbase/raw/" "$PREV48/raw/"
    rsync -a "$wbase/guard"/{cases,live} "$PREV48/guard/"
    cp -p "$wbase/verified.json" "$PREV48/"
    touch "$PREV48/.receipts-ready"
fi
export PYTHONPATH="$D:$D48:$D47:$X:$X2:$L:$F/baselines/v45:$BASE/src:$BASE/scripts/fusion:$here:$BASE/brain_tests"
