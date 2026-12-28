#!/usr/bin/env bash
# Start one loopback-only text classifier alongside the main multimodal model.
set -eu
case "${1:-}" in
  0.6) port=8100; sha=9465e63a22add5354d9bb4b99e90117043c7124007664907259bd16d043bb031 ;;
  1.7) port=8101; sha=061b54daade076b5d3362dac252678d17da8c68f07560be70818cace6590cb1a ;;
  *) echo "usage: start_router.sh 0.6|1.7" >&2;exit 2 ;;
esac
case "${2:-chat}" in
  chat) mode=(--parallel 1 --reasoning off --jinja) ;;
  readout) mode=(--embedding --pooling last --parallel 16 --batch-size 2048 --ubatch-size 2048) ;;
  *) echo 'Select chat or readout' >&2;exit 2 ;;
esac
port=${FUSION_PORT:-$port}
file="${FUSION_MODEL_DIR:-$HOME/models/fusion-router}/Qwen3-${1}B-Q8_0.gguf"
printf '%s  %s\n' "$sha" "$file" | sha256sum --check -
# Optional affinity for repeatable measurement alongside software WebGL.
# Do not assume that core IDs have the same topology across machines.
if [ -n "${FUSION_ROUTER_CPUSET:-}" ]; then
  taskset -pc "$FUSION_ROUTER_CPUSET" "$$"
fi
exec env CUDA_VISIBLE_DEVICES='' "${LLAMA_SERVER:-$HOME/llama.cpp/build/bin/llama-server}" -m "$file" --alias "Qwen3-${1}B" \
  --host 127.0.0.1 --port "$port" --threads 6 --threads-batch 8 "${mode[@]}" --ctx-size 16384 \
  -ngl 0 --device none --no-context-shift --no-webui \
  --cache-ram 0
