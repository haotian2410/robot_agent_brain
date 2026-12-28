#!/usr/bin/env bash
# Same 18 Brain suites as in the previous report. No frontend or controller.
set -euo pipefail
source "$(dirname "$0")/env.sh"
mkdir -p "$F/regression/tmp"
export TMPDIR="$F/regression/tmp"
python -m pytest -q -p no:cacheprovider \
  --junitxml="$F/regression/related.xml" \
  brain_tests/test_bootstrap_scene_edits.py \
  brain_tests/test_context_v3_{boundaries,checkpoints,contracts,edit_authority,grants,proposal,revise,safety_audit,selection_evidence}.py \
  brain_tests/test_direct_robot_router.py brain_tests/test_fusion_route_readout.py \
  brain_tests/test_scene_edit_{audit,contract,regressions_v2,selection_counts}.py \
  brain_tests/test_v42_light.py brain_tests/test_v4_planner.py
