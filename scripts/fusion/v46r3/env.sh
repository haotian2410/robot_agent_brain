# Source from a separate Bash shell. Never point F at any previous experiment.
set -eu
export X="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
export X2="$(cd "$X/../v46r2" && pwd -P)"
export P="$(cd "$X/../../.." && pwd -P)/var/fusion-v46/20261227-031319"
export F2="$(dirname "$P")/20261227-132002-r2"
: "${F:?an isolated folder ending with -r3 is required}"
[[ "$(dirname "$(realpath -m "$F")")" == "$(dirname "$F2")" && "$F" == *-r3 ]] || exit 2
source "$X/../v46/env.sh"
export PYTHONPATH="$X:$X2:$PYTHONPATH"
