#!/usr/bin/env bash
# Run in a new shell with F pointing to the R3 experiment.
set -euo pipefail
source "$(dirname "$0")/env.sh"
mkdir -p "$F/regression/tmp"
export TMPDIR="$F/regression/tmp"
python - <<'PY'
from bench46 import existing,store
from judge46 import load
from lock_r3 import checked
from paths46 import lines,ROOT,digest
stamp=checked()
# The original audit suite consumes a turn object, R3 stores its containing session.
for row in lines(ROOT/"inputs/edits.jsonl"):
    path="edits/records/"+row["id"]+".json"
    turn,=load(ROOT/"round2/new"/path)["turns"]
    out=ROOT/"primary"/path
    token=digest([stamp,path,turn])
    if not existing(out,token):
        store(out,token,turn)
PY
run_isolated_suite() {
    local report="$1"
    shift
    python -m pytest --tb=short -q -p no:cacheprovider --junitxml="$F/regression/$report.xml" "$@"
}
run_isolated_suite r3 "$X/test_r3.py"
run_isolated_suite revision "$X2/test_revision.py"
run_isolated_suite isolated "$L"/test_*46.py
run_isolated_suite related \
    brain_tests/test_bootstrap_scene_edits.py \
    brain_tests/test_context_v3_{boundaries,checkpoints,contracts,edit_authority,grants,proposal,revise,safety_audit,selection_evidence}.py \
    brain_tests/test_direct_robot_router.py brain_tests/test_fusion_route_readout.py \
    brain_tests/test_scene_edit_{audit,contract,regressions_v2,selection_counts}.py \
    brain_tests/test_v42_light.py brain_tests/test_v4_planner.py
