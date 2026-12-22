#!/usr/bin/env bash
# Separate store, private dispatch workspace, unmodified compatibility services.
set -eu
umask 077
root="$(cd "$(dirname "$0")/../.." && pwd)"
: "${FUSION_RUN:?Specify an absolute fusion test run directory}"
case "$FUSION_RUN" in
  /*) ;;
  *) echo 'FUSION_RUN must be absolute' >&2;exit 2 ;;
esac
: "${FUSION_ROUTER:=Qwen3-1.7B}"
: "${FUSION_BRAIN_PORT:=8501}"
: "${FUSION_GATEWAY_PORT:=8098}"
case "$FUSION_ROUTER" in
 Qwen3-0.6B) port=8100 ;;
 Qwen3-1.7B) port=8101 ;;
 *) echo 'Unexpected FUSION_ROUTER' >&2;exit 2 ;;
esac
export ROBOT_BRAIN_OUTPUT_DIR="$FUSION_RUN/runtime/tasks"
export ROBOT_BRAIN_EXECUTION_WORKSPACE_ROOT="$FUSION_RUN/runtime/dispatch"
export ROBOT_BRAIN_FUSION_ROUTER_URL="http://127.0.0.1:$port/v1"
export ROBOT_BRAIN_FUSION_ROUTER_MODEL="$FUSION_ROUTER"
unset ROBOT_BRAIN_FUSION_ROUTER_WEIGHTS
if [[ -n "${FUSION_ROUTER_WEIGHTS:-}" ]]; then
  test -r "$FUSION_ROUTER_WEIGHTS" || { echo "Missing FUSION_ROUTER_WEIGHTS file" >&2; exit 2; }
  export OPENBLAS_NUM_THREADS="${FUSION_HEAD_THREADS:-1}"
  export ROBOT_BRAIN_FUSION_ROUTER_WEIGHTS="$(realpath "$FUSION_ROUTER_WEIGHTS")"
fi
export ROBOT_BRAIN_FUSION_EVIDENCE_DIR="$FUSION_RUN/diagnostics"
export ROBOT_BRAIN_SKILL_PLANNING_RESPONSE_FORMAT="${FUSION_SKILL_FORMAT:-json_schema}"
export ROBOT_BRAIN_EXECUTION_ENABLED="${FUSION_EXECUTION_ENABLED:-false}"
# Match the simulator's normal headless camera backend. The service may
# be launched outside the desktop environment (no usable GLX context).
export MUJOCO_GL="${MUJOCO_GL:-egl}"
src="$root/src"
if [ -n "${FUSION_VERSION_DIR:-}" ]; then
    version="$(cd "$FUSION_VERSION_DIR" && pwd)"
    test -s "$version/frozen/src/robot_agent_brain/__init__.py"
    test -s "$version/frozen/validation.txt"
    (cd "$version/frozen" && sha256sum --quiet -c validation.txt)
    # Config uses relative asset paths. Keep it in place and verify the same snapshot.
    (cd "$root" && grep '  config/' "$version/frozen/validation.txt" | sha256sum --quiet -c -)
    src="$version/frozen/src"
    printf 'Isolated Brain source %s\n' "$src"
fi
export PYTHONPATH="$src${PYTHONPATH:+:$PYTHONPATH}"
export PYTHONDONTWRITEBYTECODE=1
catalog="$FUSION_RUN/runtime/catalog"
export ROBOT_BRAIN_ASSET_GEOMETRY_CACHE="$catalog/geometry.json"
mkdir -p "$ROBOT_BRAIN_OUTPUT_DIR" "$ROBOT_BRAIN_EXECUTION_WORKSPACE_ROOT" "$catalog"
if [ ! -s "$catalog/geometry.json" ] || [ ! -s "$catalog/joints.json" ]; then
    python "$root/scripts/prepare_brain_start.py" \
      --config "$root/config/webeditor_ols_latest.json" \
      --manifest "$root/config/ols_1_0_8_latest_manifest.json" \
      --joint-inventory "$catalog/joints.json"
fi
cd "$root/.."
exec python -u -m robot_agent_brain serve --config "$root/config/webeditor_ols_latest.json" \
 --gateway-url "http://127.0.0.1:$FUSION_GATEWAY_PORT" --ols-url http://127.0.0.1:8000 \
 --joint-inventory "$catalog/joints.json" --camera-id 5 --port "$FUSION_BRAIN_PORT"
