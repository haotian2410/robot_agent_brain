#!/bin/bash
set -eu
source "$(dirname "$0")/env.sh"
if [[ ! -e "$R/logs/27b.module.done" ]]; then
    python -u "$D/experiment.py" DE test >>"$R/logs/test27.log" 2>&1
    python -u "$D/experiment.py" DE blind >>"$R/logs/blind27.log" 2>&1
    python -u "$D/experiment.py" C test >>"$R/logs/testC.log" 2>&1
    python -u "$D/experiment.py" C blind >>"$R/logs/blindC.log" 2>&1
    python "$D/checks.py" CDE > "$R/logs/checked27.log" 2>&1
    date -Is > "$R/logs/27b.module.done"
fi
if [[ -e "$R/runtime/18127.pid" ]];then
    bash "$D/queue.sh" 27b >>"$R/logs/queue.log" 2>&1
fi
bash "$D/queue.sh" F G HI >>"$R/logs/queue.log" 2>&1
python "$D/checks.py" FGHI >>"$R/logs/queue.log" 2>&1
date -Is > "$R/logs/all.module.done"
