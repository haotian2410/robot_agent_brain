#!/bin/bash
set -eu
source "$(dirname "$0")/env.sh"
for port in 8160 8167; do
  if ss -H -lnt "sport = :$port"|grep -q .; then echo "occupied: $port";exit 1;fi
done
bash "$L/serve.sh" embed > "$W/logs/embed" 2>&1 & emb=$!
bash "$L/serve.sh" planner > "$W/logs/planner" 2>&1 & llm=$!
trap 'kill "$emb" "$llm" 2>/dev/null || true; wait || true' EXIT
for port in 8160 8167; do
    curl -fs --retry 45 --retry-delay 1 --retry-connrefused "http://127.0.0.1:$port/health"
done
echo "$emb $llm" >"$W/logs/ready"
while [[ ! -f "$W/logs/stop" ]] && kill -0 "$emb" "$llm" 2>/dev/null; do sleep 2; done
