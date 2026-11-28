#!/usr/bin/env bash
# 全栈健康自检：容器、端口、依赖组件、HDFS 写入
set -uo pipefail
cd "$(dirname "$0")/.."

if [ -f .env ]; then
  set -a; . ./.env; set +a
fi
FAIL=0

check() {
  local name="$1"; shift
  if "$@" >/dev/null 2>&1; then
    echo "[OK]   $name"
  else
    echo "[FAIL] $name"; FAIL=$((FAIL + 1))
  fi
}

check "namenode-ui"  curl -fs "http://127.0.0.1:9870/"
check "datanode-ui"  curl -fs "http://127.0.0.1:9864/"
check "hive-ui"      curl -fs "http://127.0.0.1:10002/"
check "api-health"   curl -fs "http://127.0.0.1:${API_PORT:-8000}/api/v1/health"
check "web"          curl -fs "http://127.0.0.1:${WEB_PORT:-8080}/"
check "hive-beeline" docker exec mr-hive-server beeline \
        -u "jdbc:hive2://localhost:10000/default;auth=noSasl" -n root -e "select 1"
check "mysql"        docker exec mr-mysql mysqladmin ping -h127.0.0.1 -uroot \
        -p"${MYSQL_ROOT_PASSWORD:-}" --silent
check "redis"        docker exec mr-redis redis-cli -a "${REDIS_PASSWORD:-}" ping
check "hdfs-write"   docker exec mr-namenode hdfs dfs -touchz /tmp/.hc_test

echo "----- failures: $FAIL -----"
[ "$FAIL" -eq 0 ]
