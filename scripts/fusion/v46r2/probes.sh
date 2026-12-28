#!/usr/bin/env bash
# Separate optional accuracy-only embedding process. Its timings are never
# mixed with live service measurements. No control, browser or generator.
set -euo pipefail
source "$(dirname "$0")/env.sh"
python -c 'import socket;s=socket.socket();s.bind(("127.0.0.1",8161))'
export FUSION_PORT=8161 PROBE_EMBED=http://127.0.0.1:8161/v1
bash scripts/fusion/start_router.sh 0.6 readout >"$F/logs/probe-embed.log" 2>&1 &
own=$!
stop_probe(){
    if kill -0 "$own" 2>/dev/null; then kill -TERM "$own"; fi
    wait "$own" || true
}
trap stop_probe EXIT
python - <<'PY'
import httpx,time
with httpx.Client(trust_env=False) as client:
    for i in range(80):
        try:
            if client.get('http://127.0.0.1:8161/health').is_success:
                break
        except httpx.TransportError:
            pass
        time.sleep(.25)
    else:
        raise RuntimeError('test encoder unavailable')
PY
kill -0 "$own"
python -u "$X/boundary_probes.py"
