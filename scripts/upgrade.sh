#!/usr/bin/env bash
# 已有部署升级：拉新代码 -> 更新应用镜像 -> 补建新表 -> 重采榜单（海报与名次）-> ETL -> 推荐 -> 重启服务
#
# 适用场景：服务器上已经跑着旧版本，要修掉「海报大量空白」「首页固定推同一部片」「榜单名次不更新」。
# 全流程幂等，重复执行只会覆盖当天数据。
#
# 用法（在仓库目录下执行）：
#   git pull
#   bash scripts/upgrade.sh                 # 用今天日期
#   bash scripts/upgrade.sh 2026-11-28      # 指定分区日期
set -euo pipefail
cd "$(dirname "$0")/.."

DT="${1:-$(date +%F)}"
if [ -f .env ]; then set -a; . ./.env; set +a; fi

HIVE_URL="jdbc:hive2://localhost:10000/default;auth=noSasl"
WEB="http://127.0.0.1:${WEB_PORT:-8080}"

log() { echo "[upgrade] $*"; }

log "1/7 停掉还在跑的一次性任务（旧的补全任务用的是旧代码）"
docker ps --format '{{.Names}}' | grep -E '^backfill_job$|^crawl_job$' \
  | xargs -r docker rm -f >/dev/null || true

log "2/7 更新应用镜像（api / crawler / web）"
if [ -f .env ] && grep -qE '^(APP|WEB)_IMAGE=.*ghcr\.io' .env; then
  docker compose pull api crawler web
else
  docker compose build api crawler web
fi

log "3/7 补建新表（全部 IF NOT EXISTS，不动已有数据）"
docker compose up -d hive-server
docker exec -i mr-hive-server beeline -u "$HIVE_URL" -n root -f /sql/01_schema.hql
docker exec mr-namenode hdfs dfs -mkdir -p /warehouse/ods/chart /warehouse/ods/movie

log "4/7 重采榜单卡片（海报和名次都在卡片里；detail-limit=0 表示这一步只跑卡片，1 分钟左右）"
docker compose run --rm crawler python -m datasource.sync \
  --source douban --dt "$DT" --limit "${DOUBAN_LIMIT:-2000}" --detail-limit 0

log "5/7 挂分区 + ETL（影片按 crawl_time 取最新一行，简介/海报为空时回退到历史值）"
bash scripts/load_partitions.sh "$DT"
docker compose --profile jobs run --rm --entrypoint python recommender -m etl.run --dt "$DT"

log "6/7 推荐 + ADS 装载（榜单名次在这一步写进 MySQL）+ 刷新缓存"
docker compose --profile jobs run --rm --entrypoint python recommender -m rec.train --dt "$DT"
docker compose --profile jobs run --rm --entrypoint python recommender -m rec.warm_cache --dt "$DT"

log "7/7 重启在线服务并验证"
docker compose up -d --no-deps api web
sleep 6
curl -fs "$WEB/api/v1/stats" >/dev/null && echo "  /stats OK"
curl -fs "$WEB/api/v1/chart?key=movie_real_time_hotest&size=3" -o /tmp/mr_chart.json \
  && echo "  /chart OK：$(head -c 160 /tmp/mr_chart.json)"

log "完成。打开 http://<服务器IP>:${WEB_PORT:-8080}/ 查看"
log "长简介与短评是慢任务（1 部多次请求、受豆瓣配额限制），不影响页面先用："
log "  docker compose run --rm crawler python -m datasource.sync --source douban --dt $DT --detail-limit 200"
log "  docker compose run --rm --entrypoint python crawler -m datasource.backfill_intro --dt $DT"
