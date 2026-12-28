# Source from any working directory. All paths below $R are experiment-only.
export D="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$D/../../.." || return 1
export R="${R:-$PWD/var/fusion-v44/20261226-131101}"
export T=$PWD/var/fusion-v42/20261224-154043 Q=$PWD/var/fusion-v43/20261224-165902
export V=$PWD/var/fusion-v4/20261222-194805 H=$PWD/var/fusion-v3-refactor/20261221-1706
export PATH="$HOME/miniconda3/envs/robot_agent_integ/bin:$PATH"
export PYTHONPATH="$PWD/src:$PWD/scripts/fusion:$D:$PWD/brain_tests:$PWD"
export OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 OMP_NUM_THREADS=1 PYTHONDONTWRITEBYTECODE=1
export NO_PROXY=127.0.0.1,localhost
umask 077
export NODE_PATH="$HOME/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules"
export PLAYWRIGHT_BROWSERS_PATH="$PWD/var/fusion-v2/20261220-1512/runtime/pw"
