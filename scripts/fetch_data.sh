#!/usr/bin/env bash
# 拉取真实数据并跑通 采集→ETL→推荐→缓存 全链路（不含任何虚构/硬编码数据）
#
# 用法：
#   bash scripts/fetch_data.sh                 # 默认 MovieLens 真实评分集
#   bash scripts/fetch_data.sh 2026-11-28 tmdb # 指定日期 + TMDB（需 TMDB_API_KEY）
#   bash scripts/fetch_data.sh "" both         # 两路合并：TMDB 元数据 + MovieLens 评分
set -euo pipefail
cd "$(dirname "$0")/.."

DT="${1:-$(date +%F)}"
SOURCE="${2:-${DATA_SOURCE:-movielens}}"

if [ -f .env ]; then set -a; source .env; set +a; fi

echo "[data] 1/5 同步真实数据 source=$SOURCE dt=$DT"
case "$SOURCE" in
  tmdb)
    if [ -z "${TMDB_API_KEY:-}" ]; then
      echo "[data] 错误：source=tmdb 但未配置 TMDB_API_KEY。"
      echo "       请到 https://www.themoviedb.org/settings/api 申请后写入 .env，"
      echo "       或改用 'bash scripts/fetch_data.sh $DT movielens'（无需 Key）。"
      exit 1
    fi
    ;;
esac
docker compose run --rm crawler python -m datasource.sync --source "$SOURCE" --dt "$DT"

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
