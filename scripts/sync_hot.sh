#!/usr/bin/env bash
# 热榜高频同步（建议 crontab 每 15 分钟一次）：
#   1. 只采豆瓣榜单卡片（不抓详情/短评，几分钟内完成）
#   2. ETL 刷新 dim_movie 与 ads.chart_movie
#   3. chart_sync 把名次写进 MySQL、补新片快照、登记同步时间
#
# 手动执行：bash scripts/sync_hot.sh [日期]
# 定时配置见 README「数据实时更新」一节
set -euo pipefail
cd "$(dirname "$0")/.."

DT="${DT:-${1:-$(date +%F)}}"
mkdir -p logs
LOG="logs/sync_hot_${DT}.log"
exec >> "$LOG" 2>&1
echo "===== hot sync start $(date '+%F %T') dt=$DT ====="

if [ -f .env ]; then set -a; source .env; set +a; fi

echo "--- 1/3 采集豆瓣榜单卡片 ---"
# --detail-limit 0：跳过详情与短评补全，只拉 8 个榜单的最新卡片与名次
docker compose run --rm crawler python -m datasource.sync \
  --source douban --dt "$DT" --detail-limit 0

echo "--- 2/3 ETL 刷新 ---"
docker compose --profile jobs run --rm --entrypoint python recommender -m etl.run --dt "$DT"

echo "--- 3/3 榜单名次 + 快照 + 同步时间 ---"
docker compose --profile jobs run --rm --entrypoint python recommender -m rec.chart_sync --dt "$DT"

echo "===== hot sync done $(date '+%F %T') ====="
