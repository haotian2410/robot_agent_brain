# Source from a bash shell with F=<absolute isolated output directory>.
set -eu
export L="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
export BASE="$(cd "$L/../../.." && pwd -P)"
cd "$BASE"
: "${F:?F should be a dedicated run under var/fusion-v46}"
[[ "$(realpath -m "$F")" == "$BASE"/var/fusion-v46/* ]] || exit 2
export F="$(realpath -m "$F")"
export V="$BASE/scripts/fusion/v45" R="$BASE/var/fusion-v45/20261226-225315"
export Q="$BASE/var/fusion-v45/20261227-024612" T="$BASE/var/fusion-v45/20261226-234132"
export HISTORY="$BASE/var/fusion-v45/20261227-002752" STANZA45_HOME="$R/stanza"
export K="$BASE/var/fusion-v3-refactor/20261221-1706/browser/p5p-20261222-1019"
export PYTHONDONTWRITEBYTECODE=1 OMP_NUM_THREADS=2 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=2
export PATH="$HOME/miniconda3/envs/robot_agent_integ/bin:$PATH"
export PYTHONPATH="$L:$F/baselines/v45:$BASE/src:$BASE/scripts/fusion" TRANSFER_ENDPOINT=8160
mkdir -p "$F/logs"
