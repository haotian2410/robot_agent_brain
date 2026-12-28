set -eu
export D="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
export BASE="$(cd "$D/../../.." && pwd -P)"
export S="$BASE/src/robot_agent_brain"
export PRE="$BASE/var/fusion-v46/20261227-160442-guard-r3"
export W="${W:-$BASE/var/fusion-v48/20261227-201750}"
export F="${F:-$BASE/var/fusion-v46/20261227-201750-cd48-r3}"
export ORIG="$BASE/var/fusion-v47/20261227-175050"
export D47="$BASE/scripts/fusion/v47"
[[ "$F" == "$BASE"/var/fusion-v46/*-cd48-r3 && "$W" == "$BASE"/var/fusion-v48/* ]] || exit 2
source "$D/../v46r3/env.sh"
export PYTHONPATH="$D:$D47:$PYTHONPATH"
