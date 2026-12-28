#!/usr/bin/env bash
# Run only on experiment endpoints. Neither backend reconfigures a resident service.
set -euo pipefail
: "${V:?}" "${Q:?}" "${R:?}" "${T:?}"
[[ "$(realpath "$Q")" == */var/fusion-v45/* && "$Q" != "$T" && "$Q" != "$R" ]] || exit 2
backend=$1; tag=$2; shift 2
export PAIR_BACKEND="$backend"
[[ "$tag" =~ ^[a-z0-9_-]+$ ]] || exit 2
umask 077
mkdir -p "$Q/logs" "$Q/runtime"
now=$(date +%Y%m%d-%H%M%S)
log="$Q/logs/$tag-$backend-$now"
# A preceding paired run can leave local sockets in TIME_WAIT. Do not touch
# other listeners and do not start an expensive backend before both are free.
python - <<'PY'
import socket, time
end = time.monotonic() + 65
for port in (8150,8157):
    while True:
        try:
            with socket.socket() as s:
                s.bind(("127.0.0.1",port))
            break
        except OSError:
            with socket.socket() as s:
                if s.connect_ex(("127.0.0.1",port)) == 0 or time.monotonic()>=end:
                    raise
            time.sleep(.75)
PY
if [ "$backend" = gpu ]; then
    free=$(nvidia-smi --id=0 --query-gpu=memory.free --format=csv,noheader,nounits)
    if ((free<19800)); then echo "GPU busy ($free MiB free)" >&2; exit 3; fi
elif [ "$backend" != cpu ]; then
    exit 2
fi
printf '%s\n' "$backend" > "$log.device"
if [ "$backend" = gpu ]; then
    bash "$V/grounding/with_model.sh" embed bash "$V/grounding/with_model.sh" 27b python -m grounding.fast.bench "$tag" "$@" 2>&1 | tee "$log.log"
else
    python -c 'import socket; socket.socket().bind(("127.0.0.1",8157))'
    models="$HOME/models/qwen3.8-27b"
    env CUDA_VISIBLE_DEVICES="" "$HOME/llama.cpp/build/bin/llama-server" \
      -m "$models/Qwen3.8-27B-UD-Q4_K_M.gguf" --mmproj "$models/mmproj-BF16.gguf" \
      --alias v45-27b --host 127.0.0.1 --port 8157 --threads 8 --threads-batch 12 \
      --reasoning off --jinja --kv-unified --fit off --no-context-shift --no-webui --cache-ram 0 \
      --flash-attn on --ctx-size 16384 --parallel 2 --device none -ngl 0 --no-mmproj-offload \
      > "$log.cpu" 2>&1 &
    model=$!
    trap 'kill -TERM "$model" 2>/dev/null || true; wait "$model" || true' EXIT
    for i in {1..360}; do
        kill -0 "$model" || exit 1
        if curl --noproxy '*' --max-time 1 -fsS http://127.0.0.1:8157/health >/dev/null 2>&1; then
            bash "$V/grounding/with_model.sh" embed python -m grounding.fast.bench "$tag" "$@" 2>&1 | tee "$log.log"
            exit 0
        fi
        sleep .25
    done
    exit 3
fi
