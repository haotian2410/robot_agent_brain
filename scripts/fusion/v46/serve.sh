#!/bin/bash
# Run in foreground. This script owns no process other than the one it execs.
source "$(dirname "$0")/env.sh"
case "$1" in embed) port=8160;; planner|vision) port=8167;; *) exit 2;; esac
python -c 'import socket,sys;s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(("127.0.0.1",int(sys.argv[1])))' "$port"
echo $$ >"$F/logs/$port.owner"
if [[ "$1" == embed ]]; then
    export FUSION_PORT=$port
    exec bash scripts/fusion/start_router.sh 0.6 readout
fi
free=$(nvidia-smi --query-gpu=memory.free --format=csv,noheader,nounits | head -1)
[[ $free -gt 19800 ]] || { echo "Insufficient free GPU memory: $free"; exit 1; }
extra=()
if [[ "$1" == vision ]]; then
    extra=(--mmproj "$HOME/models/qwen3.8-27b/mmproj-BF16.gguf")
fi
exec "$HOME/llama.cpp/build/bin/llama-server" -m "$HOME/models/qwen3.8-27b/Qwen3.8-27B-UD-Q4_K_M.gguf" \
    "${extra[@]}" --host 127.0.0.1 --port "$port" --alias v46-27b --threads 6 --threads-batch 8 --reasoning off --jinja \
    --kv-unified --fit off --no-context-shift --no-webui --cache-ram 0 --flash-attn on \
    --ctx-size 32768 --parallel 3 -ngl 99
