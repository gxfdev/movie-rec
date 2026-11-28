#!/usr/bin/env bash
# 拉取真实数据并跑通 采集→ETL→推荐→缓存 全链路（不含任何虚构/硬编码数据）
#
# 数据由代码直接抓取，**不需要任何 API Key**：
#   默认 douban —— 豆瓣移动端公开接口，影片元数据 + 真实用户星级
#   可选 movielens —— GroupLens 公开数据集（HTTP 直接下载）
#   可选 tmdb —— 需 Key，仅在想要 TMDB 海报/多语言时使用
#
# 用法：
#   bash scripts/fetch_data.sh                      # 默认豆瓣，无需 Key
#   bash scripts/fetch_data.sh 2026-11-28 movielens # 指定日期 + 数据源
#   bash scripts/fetch_data.sh "" douban 500        # 只采 500 部（默认 2000）
set -euo pipefail
cd "$(dirname "$0")/.."

DT="${1:-$(date +%F)}"
SOURCE="${2:-${DATA_SOURCE:-douban}}"
LIMIT="${3:-${DOUBAN_LIMIT:-2000}}"

if [ -f .env ]; then set -a; source .env; set +a; fi

echo "[data] 1/5 同步真实数据 source=$SOURCE dt=$DT"

if [ "$SOURCE" = "tmdb" ] && [ -z "${TMDB_API_KEY:-}" ]; then
  echo "[data] 错误：source=tmdb 需要 TMDB_API_KEY，但你不需要这么做——"
  echo "       默认源 douban 完全免费且无需注册：bash scripts/fetch_data.sh $DT douban"
  exit 1
fi

EXTRA=()
case "$SOURCE" in
  douban|both) EXTRA=(--limit "$LIMIT") ;;
esac

docker compose run --rm crawler python -m datasource.sync --source "$SOURCE" --dt "$DT" "${EXTRA[@]}"

echo "[data] 2/5 挂载 HDFS 分区"
bash scripts/load_partitions.sh "$DT"

echo "[data] 3/5 ETL 清洗（ODS → DWD/DWS）"
docker compose --profile jobs run --rm --entrypoint python recommender \
  -m etl.run --dt "$DT"

echo "[data] 4/5 推荐计算 + ADS 装载"
docker compose --profile jobs run --rm --entrypoint python recommender \
  -m rec.train --dt "$DT"

echo "[data] 5/5 刷新 Redis 缓存"
docker compose --profile jobs run --rm --entrypoint python recommender \
  -m rec.warm_cache --dt "$DT"

echo "[data] 完成。打开 http://localhost:${WEB_PORT:-8080}/ 查看真实数据效果"
echo ""
echo "[data] 想看个性化推荐效果，取一个真实活跃用户："
echo "  docker exec -it mr-hive-server beeline \\"
echo "    -u 'jdbc:hive2://localhost:10000/default;auth=noSasl' -n root \\"
echo "    -e 'select user_hash, count(*) c from dwd.fact_user_rating group by user_hash order by c desc limit 5'"
echo "  然后调用： curl 'http://127.0.0.1:8000/api/v1/recommend?user_id=<user_hash>&size=10'"
