#!/usr/bin/env bash
# 备份 Hive Metastore / MySQL / HDFS 元数据，保留最近 7 天
set -euo pipefail
cd "$(dirname "$0")/.."
if [ -f .env ]; then
  set -a; . ./.env; set +a
fi

DT="${1:-$(date +%F)}"
BK="data/exports/backup/$DT"
mkdir -p "$BK"

echo "[backup] metastore"
docker exec mr-hive-pg pg_dumpall -U "${PG_USER:-hive}" > "$BK/metastore.sql"

echo "[backup] mysql"
docker exec mr-mysql mysqldump -uroot -p"${MYSQL_ROOT_PASSWORD:-}" \
  --single-transaction --databases "${MYSQL_DATABASE:-movie_rec}" > "$BK/mysql.sql"

echo "[backup] hdfs fsimage"
docker exec mr-namenode hdfs dfsadmin -fetchImage /tmp/fsimage >/dev/null 2>&1 || true
docker cp mr-namenode:/tmp/fsimage "$BK/fsimage" >/dev/null 2>&1 || true

find data/exports/backup -maxdepth 1 -type d -mtime +7 -exec rm -rf {} +
echo "[backup] done $BK $(du -sh "$BK" | cut -f1)"
