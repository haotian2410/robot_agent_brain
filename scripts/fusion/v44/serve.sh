#!/bin/bash
# Dedicated V4.4 servers. Never attach to a service from another run.
set -eu
: "${R:?}"
umask 077
name=$1; port=$2; ctx=$3; slots=$4; ngl=${5:-99}; mode=${6:-text}
file="$R/downloads/$name.gguf"
[[ "$name" != 27b ]] || file="$HOME/models/qwen3.8-27b/Qwen3.8-27B-UD-Q4_K_M.gguf"
[[ -s "$file" ]] || exit 1
extra=()
allocation=(-ngl "$ngl" --fit off)
if [[ "$ngl" == auto ]]; then allocation=(--fit on --fit-target 700 --fit-ctx "$ctx"); fi
[[ "$mode" != vision ]] || extra=(--mmproj "$HOME/models/qwen3.8-27b/mmproj-BF16.gguf")
log="$R/logs/serve-$port-$name-$(date +%s).log"
python -c 'import sys,socket; s=socket.socket();s.bind(("127.0.0.1",int(sys.argv[1])))' "$port"
echo "$$" > "$R/runtime/$port.pid"
echo "$log" > "$R/runtime/$port.log"
exec "$HOME/llama.cpp/build/bin/llama-server" -m "$file" --alias "v44-$name" --host 127.0.0.1 --port "$port" --threads 6 --threads-batch 8 --parallel "$slots" --reasoning off --jinja --ctx-size "$ctx" --kv-unified "${allocation[@]}" --no-context-shift --no-webui --cache-ram 0 --flash-attn on --log-verbosity 4 "${extra[@]}" > "$log" 2>&1
