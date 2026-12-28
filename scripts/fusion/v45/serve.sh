#!/usr/bin/env bash
set -eu
: "${R:?choose an isolated run directory}"
umask 077
mkdir -p "$R"/{runtime,logs}
extra=()
case "$1" in
 embed) port=8150 ;;
 06) port=8156; f="$HOME/models/fusion-router/Qwen3-0.6B-Q8_0.gguf"; cfg=(--ctx-size 16384 --parallel 6 -ngl 99) ;;
 4b) port=8154; f="$R/downloads/Qwen3.5-4B.gguf"; cfg=(--ctx-size 16384 --parallel 6 -ngl 99) ;;
 27b) port=8157; f="$HOME/models/qwen3.8-27b/Qwen3.8-27B-UD-Q4_K_M.gguf"; cfg=(--ctx-size 16384 --parallel 2 -ngl 99 --mmproj "$HOME/models/qwen3.8-27b/mmproj-BF16.gguf") ;;
 *) exit 1;;
esac
python -c 'import socket,sys;socket.socket().bind(("127.0.0.1",int(sys.argv[1])))' "$port"
echo $$ > "$R/runtime/$port.pid"
exec > "$R/logs/serve-$port-$(date +%s).log" 2>&1
if [[ $1 == embed ]]; then
  export FUSION_PORT=$port
  exec bash "$(dirname "$0")/../start_router.sh" 0.6 readout
fi
exec "$HOME/llama.cpp/build/bin/llama-server" -m "$f" --alias "v45-$1" --host 127.0.0.1 --port "$port" --threads 6 --threads-batch 8 --reasoning off --jinja --kv-unified --fit off --no-context-shift --no-webui --cache-ram 0 --flash-attn on "${cfg[@]}"
