#!/usr/bin/env bash
# 为 ODS / Staging 外部表挂载指定 dt 的分区（只在 HDFS 目录真实存在时挂载）
set -euo pipefail
cd "$(dirname "$0")/.."

DT="${1:-$(date +%F)}"

declare -A TBL=(
  [movie]=ods.ods_movie
  [movie_credit]=ods.ods_movie_credit
  [user_rating]=ods.ods_user_rating
  [crawl_log]=ods.ods_crawl_log
  [chart]=ods.ods_movie_chart
  [rec_result]=ods.stg_rec_result
  [rec_similar]=ods.stg_rec_similar
  [eval_report]=ods.stg_eval_report
)

SQL=""
for dir in movie movie_credit user_rating crawl_log chart rec_result rec_similar eval_report; do
  case "$dir" in
    rec_result|rec_similar|eval_report) base="/warehouse/staging/$dir" ;;
    *) base="/warehouse/ods/$dir" ;;
  esac
  if docker exec mr-namenode hdfs dfs -test -d "$base/dt=$DT" 2>/dev/null; then
    SQL+="ALTER TABLE ${TBL[$dir]} ADD IF NOT EXISTS PARTITION (dt='$DT') LOCATION '$base/dt=$DT';"$'\n'
  else
    echo "[skip] $base/dt=$DT not found"
  fi
done

if [ -n "$SQL" ]; then
  echo "$SQL" | docker exec -i mr-hive-server beeline \
    -u "jdbc:hive2://localhost:10000/default;auth=noSasl" -n root
fi
echo "[ok] partitions for dt=$DT"
