set -euo pipefail
source scripts/fusion/v49/env.sh
phase=$1
out="$W/logs/$phase"
mkdir -p "$out"
for shard in 0 1;do
 python -u "$D/replay49.py" "$phase" --workers 2 --shard "$shard" > "$out/$shard.log" 2>&1 &
 jobs_list+=("$!")
done
rc=0
for job in "${jobs_list[@]}"; do wait "$job" || rc=1; done
if [[ "$rc" != 0 ]]; then tail -n 12 "$out"/*.log;exit 1;fi
if [ "$phase" = priority ];then
 python -u "$D/score49.py" --priority
else
 python -u "$D/score49.py"
fi
