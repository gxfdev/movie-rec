#!/usr/bin/env bash
# 日调度：挂分区 → ETL → 推荐计算(含 ADS 装载) → 刷新 Redis 缓存
set -euo pipefail
cd "$(dirname "$0")/.."

DT="${DT:-${1:-$(date +%F)}}"
mkdir -p logs
LOG="logs/pipeline_${DT}.log"
exec >> "$LOG" 2>&1
echo "===== pipeline start $(date '+%F %T') dt=$DT ====="

bash scripts/load_partitions.sh "$DT"

echo "--- etl ---"
docker compose --profile jobs run --rm --entrypoint python recommender -m etl.run --dt "$DT"

echo "--- rec (含 ADS 装载) ---"
docker compose --profile jobs run --rm --entrypoint python recommender -m rec.train --dt "$DT"

echo "--- refresh redis ---"
docker compose --profile jobs run --rm --entrypoint python recommender -m rec.warm_cache --dt "$DT"

echo "===== pipeline done $(date '+%F %T') ====="
