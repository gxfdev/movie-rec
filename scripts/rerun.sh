#!/usr/bin/env bash
# 按 dt 重跑指定阶段：fetch | etl | rec | ads | cache
# 用法: bash scripts/rerun.sh etl 2026-11-27
#       bash scripts/rerun.sh fetch 2026-11-27 movielens
set -euo pipefail
cd "$(dirname "$0")/.."

STAGE="${1:?stage: fetch|etl|rec|ads|cache}"
DT="${2:-$(date +%F)}"
SOURCE="${3:-movielens}"

case "$STAGE" in
  fetch)
    docker compose run --rm crawler \
      python -m datasource.sync --source "$SOURCE" --dt "$DT"
    bash scripts/load_partitions.sh "$DT" ;;
  etl)
    docker compose --profile jobs run --rm --entrypoint python recommender \
      -m etl.run --dt "$DT" ;;
  rec)
    docker compose --profile jobs run --rm --entrypoint python recommender \
      -m rec.train --dt "$DT" ;;
  ads)
    docker exec -i mr-hive-server beeline \
      -u "jdbc:hive2://localhost:10000/default;auth=noSasl" -n root \
      --hivevar dt="$DT" -f /sql/03_ads_load.hql ;;
  cache)
    docker compose --profile jobs run --rm --entrypoint python recommender \
      -m rec.warm_cache --dt "$DT" ;;
  *) echo "unknown stage: $STAGE"; exit 1 ;;
esac
echo "[rerun] $STAGE $DT done"
