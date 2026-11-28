#!/usr/bin/env bash
# 已有部署升级：重建应用镜像 -> 补建新表 -> 重采榜单（带海报与名次）-> ETL -> 推荐 -> 重启服务
#
# 适用场景：服务器上已经跑着旧版本，要把 v1.x 的「海报大量空白、首页固定推同一部片」
# 修掉。全流程幂等，重复执行只会覆盖当天数据。
#
# 用法：
#   bash scripts/upgrade.sh                 # 用今天日期
#   bash scripts/upgrade.sh 2026-11-28      # 指定分区日期
set -euo pipefail
cd "$(dirname "$0")/.."

DT="${1:-$(date +%F)}"
if [ -f .env ]; then set -a; . ./.env; set +a; fi

HIVE_URL="jdbc:hive2://localhost:10000/default;auth=noSasl"

log() { echo "[upgrade] $*"; }

log "1/6 重建应用镜像（api / crawler / web）"
docker compose build api crawler web
docker compose up -d --no-deps api crawler web

log "2/6 补建新表（IF NOT EXISTS，不影响已有数据）"
docker compose up -d hive-server
docker exec -i mr-hive-server beeline -u "$HIVE_URL" -n root -f /sql/01_schema.hql
docker exec -i mr-mysql mysql -uroot -p"${MYSQL_ROOT_PASSWORD:-}" < sql/mysql/init.sql

log "3/6 重采榜单卡片（海报与名次都在卡片里，detail-limit=0 只跑第一段，1 分钟内完成）"
docker compose run --rm crawler python -m datasource.sync \
  --source douban --dt "$DT" --limit "${DOUBAN_LIMIT:-2000}" --detail-limit 0

log "4/6 挂分区 + ETL"
bash scripts/load_partitions.sh "$DT"
docker compose --profile jobs run --rm --entrypoint python recommender -m etl.run --dt "$DT"

log "5/6 推荐 + ADS 装载（chart_movie 在这一步写进 MySQL）"
docker compose --profile jobs run --rm --entrypoint python recommender -m rec.train --dt "$DT"
docker compose --profile jobs run --rm --entrypoint python recommender -m rec.warm_cache --dt "$DT"

log "6/6 验证"
curl -fs "http://127.0.0.1:${WEB_PORT:-8080}/api/v1/stats" >/dev/null && echo "  /stats OK"
curl -fs "http://127.0.0.1:${WEB_PORT:-8080}/api/v1/chart?key=movie_real_time_hotest&size=3" \
  | head -c 200 && echo

log "完成。打开 http://<服务器IP>:${WEB_PORT:-8080}/ 查看，海报已随榜单卡片一起入库"
log "想再补短评（协同过滤原料）："
log "  docker compose run --rm crawler python -m datasource.sync --source douban --dt $DT --limit 0 --detail-limit 200"
