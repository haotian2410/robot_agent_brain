# Run in a separate process from web services and the V4.6 baseline.
set -eu
export X="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
export P="$(cd "$X/../../.." && pwd -P)/var/fusion-v46/20261227-031319"
: "${F:?set F to a fresh absolute output path under var/fusion-v46}"
[[ "$(realpath -m "$F")" != "$P" && "$(realpath -m "$F")" != "$P-history45" ]] || exit 2
source "$X/../v46/env.sh"
export PYTHONPATH="$X:$PYTHONPATH"

