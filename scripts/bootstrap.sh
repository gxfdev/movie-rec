#!/usr/bin/env bash
# 首次部署初始化：等待 HDFS/Hive 就绪，创建目录与四层表，随后启动在线服务
set -euo pipefail
cd "$(dirname "$0")/.."

log() { echo "[bootstrap] $*"; }

# 预先创建 bind mount 目录，避免 docker 以 root 自动创建导致权限问题
mkdir -p data/{raw,failed,state,movielens,exports} logs/{api,crawler,etl,rec,nginx}

wait_healthy() {
  # 按 compose service 名查找容器，避免 container_name 与 service 名不一致时误判
  local svc="$1" timeout="${2:-240}" elapsed=0 status cid
  while [ "$elapsed" -lt "$timeout" ]; do
    cid=$(docker compose ps -q "$svc" 2>/dev/null | head -1)
    if [ -n "$cid" ]; then
      status=$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$cid" 2>/dev/null || echo missing)
      if [ "$status" = "healthy" ]; then return 0; fi
      if [ "$status" = "unhealthy" ]; then
        log "service ${svc} unhealthy"; return 1
      fi
    fi
    sleep 5
    elapsed=$((elapsed + 5))
  done
  log "timeout waiting ${svc}"; return 1
}

log "1/5 启动 HDFS"
docker compose up -d namenode datanode
wait_healthy namenode 300
wait_healthy datanode 300

for i in $(seq 1 40); do
  if docker exec mr-namenode hdfs dfsadmin -report 2>/dev/null | grep -qE "Live datanodes \([1-9]"; then
    log "HDFS 就绪"; break
  fi
  sleep 5
done

log "2/5 创建 HDFS 目录"
docker exec mr-namenode bash -c '
  hdfs dfs -mkdir -p /warehouse/ods/{movie,movie_credit,user_rating,crawl_log,chart} \
    /warehouse/staging/{rec_result,rec_similar,eval_report} \
    /user/hive/warehouse /tmp/hive /backup
  hdfs dfs -chmod -R 777 /warehouse /user/hive /tmp/hive /backup
'

log "3/5 启动 Hive 并建表"
docker compose up -d hive-metastore-postgresql
wait_healthy hive-metastore-postgresql 180
docker compose up -d hive-metastore
wait_healthy hive-metastore 300
docker compose up -d hive-server
wait_healthy hive-server 300
docker exec -i mr-hive-server beeline \
  -u "jdbc:hive2://localhost:10000/default;auth=noSasl" -n root \
  -f /sql/01_schema.hql

log "4/5 启动业务服务"
docker compose up -d mysql redis api web crawler
wait_healthy mysql 180
wait_healthy redis 120
wait_healthy api 180
wait_healthy web 120

log "5/5 初始化完成"
echo "下一步：bash scripts/fetch_data.sh   # 拉取真实数据（默认豆瓣，无需 API Key）并跑通全链路"
echo "或：  bash scripts/healthcheck.sh  # 全栈健康检查"
