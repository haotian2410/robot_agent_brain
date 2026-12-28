set -eu
export D="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
export BASE="$(cd "$D/../../.." && pwd -P)"
export S="$BASE/src/robot_agent_brain"
export PRE="$BASE/var/fusion-v46/20261227-160442-guard-r3"
export W="${W:-$BASE/var/fusion-v49/20261227-215640}"
export F="${F:-$BASE/var/fusion-v46/20261227-215640-cd49-r3}"
export ORIG="$BASE/var/fusion-v47/20261227-175050"
export D48="$BASE/scripts/fusion/v48" PREV48="$BASE/var/fusion-v48/20261227-201750"
export D47="$BASE/scripts/fusion/v47"
[[ "$F" == "$BASE"/var/fusion-v46/*-cd49-r3 && "$W" == "$BASE"/var/fusion-v49/* ]] || exit 2
source "$D/../v46r3/env.sh"
export PYTHONPATH="$D:$D48:$D47:$PYTHONPATH"
