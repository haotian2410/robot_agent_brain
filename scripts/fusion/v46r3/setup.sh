#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/env.sh"
[[ ! -e "$F/round2" && ! -e "$F/round3" && ! -e "$F/inputs" ]]
(cd "$F2"; sha256sum -c --quiet SHA256SUMS)
diff -qr -x __pycache__ "$X2" "$F2/round2/sources"
for d in baselines classification freeze inputs ols_policy development; do cp -a --reflink=auto "$F2/$d" "$F/"; done
mkdir -p "$F"/{round2,round3/{training,audit,dev},audit,regression}
for d in "$F2"/round2/{frozen,training,holdout.json,holdout.jsonl,supplement.json,supplement.jsonl,freeze.json,initialization_fix.json}; do cp -a --reflink=auto "$d" "$F/round2/"; done
cp -a "$L" "$F/source_v46"; cp -a "$X2" "$F/source_r2"
cp -p "$F2"/{SHA256SUMS,report.json,report.md} "$F/round2/"
cp -p "$F2/development.jsonl" "$F/"
python -c 'from locked_r2 import checked; print("Verified V4.6-R2",checked())'
