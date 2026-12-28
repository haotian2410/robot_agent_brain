#!/usr/bin/env bash
# Source in a dedicated shell. Only read frozen test fixtures from the source workspace.
set -euo pipefail
here=$(cd "$(dirname "$BASH_SOURCE")" && pwd -P)
cd "$here/../.."
[[ $R1_RUN =~ ^[a-zA-Z0-9_-]+$ && -n "$R1_SOURCE" && "$(realpath "$R1_SOURCE")" != "$PWD" ]]
export W="$PWD/var/fusion-v48/$R1_RUN" F="$PWD/var/fusion-v46/$R1_RUN-cd48-r3"
source scripts/fusion/v48/env.sh
export TRANSFER_ENDPOINT=18660 STANZA45_HOME="$R1_SOURCE/var/fusion-v45/20261226-225315/stanza"
export PYTHONPATH="$here:$PYTHONPATH:$BASE/brain_tests"
fbase="$R1_SOURCE/var/fusion-v46/20261227-201750-cd48-r3"
wbase="$R1_SOURCE/var/fusion-v48/20261227-201750"
pbase="$R1_SOURCE/var/fusion-v46/20261227-160442-guard-r3"
old="$R1_SOURCE/var/fusion-v47/20261227-175050"
if [[ ! -e "$F/.input-verified" ]]; then
    (cd "$D"; sha256sum -c --quiet "$wbase/audit/final.sha256")
    mkdir -p "$W"/{extension,audit,logs,checks} "$ORIG"/{extension,evaluation/full,fastreg} "$PRE"/{round3/audit,classification,baselines/heads,round3/training}
    rsync -a --exclude='*.sqlite*' --exclude='__pycache__' "$fbase"/{baselines,classification,development,freeze,inputs,ols_policy,round2,round3} "$F/"
    cp "$wbase"/extension/{manifest,cases}.json "$W/extension/"
    cp "$old"/extension/manifest.json "$ORIG/extension/"
    cp "$old"/evaluation/full/records.json "$ORIG/evaluation/full/"
    rsync -a --exclude='*.sqlite*' "$old"/fastreg/records "$ORIG/fastreg/"
    rsync -a "$pbase"/round3/audit/*.json "$PRE/round3/audit/"
    for file in classification/domain-paired.npz round3/training/edit.npz baselines/heads/truth.npz; do
        cp "$pbase/$file" "$PRE/$file"
    done
    # Select only the archived read-only case documents used for this comparison.
    python - "$pbase" "$PRE" <<'PY'
import json, sys, shutil
from pathlib import Path
from lock_r3 import checked
from cohort48 import selected
from fastreg48 import REFERENCE
print("R3", checked(), "cohort", len(selected()))
base, output = map(Path,sys.argv[1:])
for item in REFERENCE.glob("records/*/*.json"):
    path = Path(json.loads(item.read_bytes())["record"]["proof"])
    if path.is_absolute() or ".." in path.parts or path.suffix != ".json":
        raise ValueError("Invalid fixture")
    (output/path).parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(base/path, output/path)
PY
    touch "$F/.input-verified"
fi
if [[ ! -e "$ORIG/raw/verified/full/1/v47/records" ]]; then
   mkdir -p "$ORIG/raw/verified/full/1/v47"
   rsync -a "$old/raw/verified/full/1/v47/records" "$ORIG/raw/verified/full/1/v47/"
fi
[[ -L "$W/raw" ]] || ln -s "$(realpath --relative-to="$W" "$F")" "$W/raw"
cp -p "$wbase/test_modes48.py" "$W/checks/"
if [[ ! -e "$ORIG/raw/verified/full/services" ]]; then
    rsync -a --include='*/' --include='current.json' --include='receipt.json' --include='*/traces/**/*.json' --exclude='*' --prune-empty-dirs "$old/raw/verified/full/services" "$ORIG/raw/verified/full/"
fi
